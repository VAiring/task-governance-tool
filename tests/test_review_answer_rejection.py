"""Synthetic privacy mismatch and explicit installed recovery; no live originals."""
import json
import subprocess
import sys
import unittest
from contextlib import closing
from unittest.mock import patch

from tests.test_review_answer_pure_decoder import payload
from tests import test_review_handoff_preparation as preparation
from tests import test_review_answer_tracking_installed as tracking
from tests import test_review_answer_installed_finalization as finalization
from task_governance_tool import review_answer as answer


def legacy_summaries(value):
    return value["summary"].strip(), [f["summary"].strip() for f in value["findings"]]


LEGACY_POLICY = '''
from unittest.mock import patch
from task_governance_tool import review_answer as answer
def legacy_summaries(value):
 return value['summary'].strip(),[f['summary'].strip() for f in value['findings']]
patch.object(answer,'storage_summaries',legacy_summaries).start()
'''

OLD_REGISTRATION = r'''
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from unittest.mock import patch
from task_governance_tool import review_answer as answer,review_collected_results as results
from task_governance_tool.review_finalization import Finalizer
from task_governance_tool.session_identity import capture_caller_identity
from task_governance_tool.task_values import validation_error
def old_fields(value):return value['summary'].strip(),[f['summary'].strip() for f in value['findings']]
def reject(*args):raise validation_error('privacy_rejected','Synthetic storage-field rejection','review_receipt_summary')
service=Finalizer(Path(sys.argv[2]),sys.argv[3],capture_caller_identity())
with patch.object(answer,'storage_summaries',old_fields),patch.object(results,'_normalize',reject):
 from task_governance_tool.review_handoff_originals import submission
 old=service.journal.read()
 _,cached=submission(service.repo,old.packet_path,old.result_paths)
 (service.repo/'reviews'/'synthetic-stale-batch.json').write_bytes(cached)
 report=service.execute()
record=service.journal.read()
assert record.registration=='dispatching' and record.commit==record.completion=='not_started'
assert not record.receipt_ids
print(json.dumps(dict(registration=record.registration,commit=record.commit,completion=record.completion)))
'''

LATE_WRITER = r'''
import io,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from unittest.mock import patch
from task_governance_tool import cli,review_answer as answer
def old_fields(value):return value['summary'].strip(),[f['summary'].strip() for f in value['findings']]
class Input:buffer=io.BytesIO((Path(sys.argv[2])/'reviews'/'synthetic-stale-batch.json').read_bytes())
with patch.object(sys,'stdin',Input()),patch.object(answer,'storage_summaries',old_fields):
 raise SystemExit(cli.main(['--repo',sys.argv[2],'review','result','add',sys.argv[3],'--json']))
'''

PARTIAL_PROJECTION = r'''
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
from task_governance_tool import review_handoff_continuation as helper
from task_governance_tool.review_handoff import main
actual=helper.core.read_state
def partial(*args,**kwargs):
 return replace(actual(*args,**kwargs),heads=(SimpleNamespace(session_id=sys.argv[2]),))
with patch.object(helper.core,'read_state',partial):
 raise SystemExit(main(sys.argv[3:]))
'''

INTERRUPTED_CONTINUATION = r'''
import json,sys,subprocess
sys.path.insert(0,sys.argv[1])
from unittest.mock import patch
from task_governance_tool import review_handoff_continuation as helper
from task_governance_tool.review_handoff import main
from task_governance_tool import review_finalization as finalizer
boundary=sys.argv[2]
if boundary=='fence':owner,method=helper.TransitionRepository,'fence'
elif boundary=='admit':owner,method=helper.core,'admit'
elif boundary=='finalizer':owner,method=finalizer,'prepare_continuation'
elif boundary=='prepared':owner,method=helper.core,'prepared'
else:raise AssertionError('unknown boundary')
actual=getattr(owner,method)
def lost(*args,**kwargs):
 if boundary=='admit':
  command=sys.argv[3:];repo=command[command.index('--repo')+1];task=command[command.index('--task-id')+1]
  late=subprocess.run([sys.executable,'-I','-S','-B','-c',LATE_WRITER,sys.argv[1],repo,task],capture_output=True)
  assert late.returncode!=0,'competing old writer crossed held retirement admission'
 result=actual(*args,**kwargs)
 raise OSError('Synthetic acknowledgement interruption')
with patch.object(owner,method,lost):code=main(sys.argv[3:])
raise SystemExit(code)
'''
INTERRUPTED_CONTINUATION = "LATE_WRITER=" + repr(LATE_WRITER) + "\n" + INTERRUPTED_CONTINUATION


class RejectedAnswerValuesTests(unittest.TestCase):
    def test_storage_field_gap_rejected_before_digest_retention(self):
        for field in ("summary", "findings[].summary"):
            value = payload()
            if field == "summary":
                value["summary"] = "stdout: synthetic fixture output"
            else:
                value["findings"] = [dict(severity="medium", summary="stderr: synthetic fixture output")]
            raw = json.dumps(value).encode()
            with patch.object(answer, "storage_summaries", legacy_summaries):
                old = answer.decode_answer(raw)
            with self.subTest(field=field), self.assertRaises(answer.AnswerError) as caught:
                answer.decode_answer(raw)
            self.assertEqual(caught.exception.failure, dict(
                **{"class": "privacy_rejected"}, field=field, reason="privacy"))
            self.assertIsNone(caught.exception.observed_digest)
            self.assertFalse(caught.exception.privacy_admissible)
            original = dict(byte_length=len(raw), payload_start=old.payload_start,
                payload_length=old.payload_length, digest=old.original_digest, payload_digest=old.payload_digest)
            facts = answer.inspect_retirement_rejection(raw, original)
            self.assertEqual(facts["field"], field)
            self.assertNotIn("synthetic", json.dumps(facts))
            self.assertNotIn("digest", json.dumps(facts))
            with self.assertRaises(answer.AnswerError):
                answer.inspect_retirement_rejection(raw, {**original, "digest": "sha256:" + "0"*64})

    def test_legitimate_negative_unable_and_ordinary_pass_are_not_retireable(self):
        for verdict in ("pass", "changes_requested", "unable_to_review"):
            value = {**payload(), "verdict": verdict,
                "findings": [dict(severity="medium", summary="Check the unchanged boundary")],
                "checks": ["Inspected stdout handling"], "limitations": ["No external validation"]}
            raw = json.dumps(value).encode()
            decoded = answer.decode_answer(raw)
            self.assertEqual(decoded.payload, value)
            original = dict(byte_length=len(raw), payload_start=decoded.payload_start,
                payload_length=decoded.payload_length, digest=decoded.original_digest, payload_digest=decoded.payload_digest)
            with self.assertRaises(answer.AnswerError):
                answer.inspect_retirement_rejection(raw, original)

    def test_generic_secret_shape_and_capacity_keep_distinct_failures(self):
        cases = [(b"not json", "format_invalid"), (b" "*262145, "capacity_exceeded"),
            (json.dumps({**payload(), "summary": "Authorization: Bearer synthetic-token"}).encode(), "privacy_rejected")]
        for raw, expected in cases:
            with self.subTest(expected=expected), self.assertRaises(answer.AnswerError) as caught:
                answer.decode_answer(raw)
            self.assertEqual(caught.exception.failure["class"], expected)

    def test_replacement_audit_is_closed_and_does_not_accept_registered_sources(self):
        from task_governance_tool.review_answer_rejection_values import validate
        from tests.test_review_answer_tracking_collection import tracking_fixture
        meta, _ = tracking_fixture()
        source = dict(source_continuation_id=None, slot=1, **meta["source_identity"],
            registration=dict(state="dispatched", submission_digest="sha256:" + "c"*64, receipt_id=None),
            rejection=dict(field="summary", verdict="changes_requested", severities=["medium"]))
        audit = dict(version=1, source_continuation_id=None, sources=[source])
        self.assertEqual(validate(audit), audit)
        for changed in ({**audit, "body": "forbidden"}, {**audit, "sources": [source, source]},
            {**audit, "sources": [{**source, "rejection": None}]},
            {**audit, "sources": [{**source, "registration": dict(state="registered",
                submission_digest="sha256:" + "c"*64, receipt_id="tg_review_receipt_" + "1"*16)}]}):
            with self.assertRaises(answer.AnswerError):
                validate(changed)

    def test_binding_uses_storage_reviewer_key_privacy_before_freezing(self):
        from tests.test_review_answer_tracking_collection import tracking_fixture
        from task_governance_tool.review_answer_values import validate_binding
        meta, _ = tracking_fixture()
        binding = {**meta["binding"], "reviewer_key": "stdout: synthetic reviewer label"}
        with self.assertRaises(answer.AnswerError) as caught:
            validate_binding(binding, meta["basis"])
        self.assertEqual(caught.exception.failure["class"], "privacy_rejected")
        self.assertIsNone(caught.exception.observed_digest)

    def test_privacy_safe_semantic_failure_keeps_existing_digest_diagnostic(self):
        raw = json.dumps({**payload(), "summary": " "}).encode()
        with self.assertRaises(answer.AnswerError) as caught:
            answer.decode_answer(raw)
        self.assertTrue(caught.exception.privacy_admissible)
        self.assertEqual(caught.exception.observed_digest, answer.byte_digest(raw))

    def test_new_registration_attempt_cannot_reset_or_erase_old_attempt(self):
        from tests.test_review_answer_tracking_collection import tracking_fixture
        from task_governance_tool.review_answer_collection_repository import _forward
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
        import copy
        from task_governance_tool.review_answer_collection_repository import initial_record
        meta, _ = tracking_fixture()
        old = initial_record(meta["basis"])
        old["registration"] = dict(state="dispatched", submission_digest="sha256:"+"a"*64, receipt_id=None)
        new = copy.deepcopy(old)
        new["retired_registrations"] = [dict(continuation_id="tg_review_continuation_"+"1"*16,
                                             registration=copy.deepcopy(old["registration"]))]
        new["registration"]["submission_digest"] = "sha256:"+"b"*64
        _forward(old, new)
        for changed in (dict(new, retired_registrations=[]),
            dict(new, registration=dict(state="not_started", submission_digest=None, receipt_id=None))):
            with self.assertRaises(RepositoryError):
                _forward(new, changed)


class RejectedAnswerRepositoryTests(unittest.TestCase):
    def test_fresh_writer_accepts_absence_and_refuses_partial_registered_source(self):
        from tests.review_answer_fixture_support import review_fixture
        from task_governance_tool import storage, review_continuation as values
        from task_governance_tool.review_answer_rejection_repository import require_absent_locked
        from task_governance_tool.task_values import TaskValidationError
        with review_fixture(schema_version=31, contract=None) as fixture:
            metadata, decoded = fixture.metadata(1)
            meta2, _ = fixture.metadata(2)
            sources = [dict(source_continuation_id=None, slot=i, **meta["source_identity"],
                registration=dict(state="dispatched", submission_digest="sha256:" + "d"*64, receipt_id=None),
                rejection=dict(field="summary", verdict="pass", severities=[]) if i == 1 else None)
                for i, meta in enumerate((metadata, meta2), 1)]
            sources.sort(key=lambda s: s["reviewer_session_id"])
            audit = dict(version=1, source_continuation_id=None, sources=sources)
            selected = (values.SelectedReviewer(metadata["source_identity"]["reviewer_session_id"],
                "supplement", None, "Correct rejected summary"),)
            with closing(storage.connect_initialized(fixture.target)) as connection, connection:
                storage.begin_initialized_write(connection, fixture.target)
                require_absent_locked(connection, fixture.basis, metadata["basis"]["preparation_id"], selected, audit)
            with closing(storage.connect_initialized(fixture.target)) as connection, connection:
                fixture.add(connection, 2)  # One legitimate sibling committed: no whole-batch absence.
            with closing(storage.connect_initialized(fixture.target)) as connection, connection:
                storage.begin_initialized_write(connection, fixture.target)
                with self.assertRaises(TaskValidationError) as caught:
                    require_absent_locked(connection, fixture.basis, metadata["basis"]["preparation_id"], selected, audit)
                self.assertEqual(caught.exception.code, "review_continuation_effect_unknown")


class RejectedAnswerInstalledTests(preparation.PreparationFixture):
    git = preparation.ReviewerMaterialTests.git
    committed_fixture = preparation.ReviewerMaterialTests.committed_fixture
    prepared = finalization.InstalledAnswerFinalizationTests.prepared
    finalize = finalization.InstalledAnswerFinalizationTests.finalize
    collect_public = tracking.InstalledAnswerTrackingTests.collect_public
    assert_collected = tracking.InstalledAnswerTrackingTests.assert_collected
    current_receipts = tracking.InstalledAnswerTrackingTests.current_receipts

    def invoke(self, *args, **kwargs):
        if args[0] == "prepare-finalization":
            return self.invoke_legacy_integrated(*args, **kwargs)
        return super().invoke(*args, **kwargs)

    def setUp(self):
        super().setUp()
        self.cli("setup", "--review-answer-collection", "on", "--review-wait", "off")
        self.task_id, self.handoff = self.prepared(contract=True)

    def old_batch(self, *, sibling="pass", dispatched=True):
        bad = json.dumps({**payload(), "summary": "stdout: synthetic fixture output"})
        arrivals = [tracking.arrival(1, text=bad),
                    tracking.arrival(2, text=bad) if sibling is None else tracking.arrival(2, sibling)]
        script = tracking.PUBLIC_COLLECTION.replace("sys.path.insert(0,sys.argv[1])",
            "sys.path.insert(0,sys.argv[1])\n" + LEGACY_POLICY)
        completed = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script,
            str(self.install.skill_root / "scripts"), str(self.root)],
            input=json.dumps(dict(task_id=self.task_id, arrivals=arrivals)).encode(),
            cwd=self.root, capture_output=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assert_collected(json.loads(completed.stdout), [1, 2])
        originals = {r["result_path"]: (self.root/r["result_path"]).read_bytes()
                     for r in self.handoff["review_requests"]}
        if dispatched:
            completed = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", OLD_REGISTRATION,
                str(self.install.skill_root / "scripts"), str(self.root), self.task_id],
                cwd=self.root, capture_output=True)
            self.assertEqual(completed.returncode, 0, completed.stderr or completed.stdout)
        self.assertEqual(self.current_receipts(), [])
        return originals, arrivals

    def replace_rejected(self, *, directory="reviews/replacement", enabled=True, reviewers=(1,)):
        selection = dict(version=1, reviewers=[dict(session_id=tracking.reviewer(number), action="supplement",
            prior_receipt_id=None, reason="Provide a privacy-safe judgment on the same material") for number in reviewers])
        args = ["continue", "--repo", str(self.root), "--task-id", self.task_id,
            "--target-generation", "1", "--directory", directory]
        if enabled:
            args.append("--replace-rejected-answers")
        result = self.invoke(*args, raw=json.dumps(selection).encode())
        return result, json.loads(result.stdout)

    def test_dispatched_rejection_preserves_sibling_and_finishes_once(self):
        from task_governance_tool import review_handoff_transport
        from tests.test_delegated_registration_history import observe_installed_registration

        originals, arrivals = self.old_batch()
        retired_path, captured_path = originals
        failed, _ = self.replace_rejected(enabled=False)
        self.assertNotEqual(failed.returncode, 0)
        selection = dict(version=1, reviewers=[dict(session_id=tracking.reviewer(1), action="supplement",
            prior_receipt_id=None, reason="Provide a privacy-safe judgment on the same material")])
        partial = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", PARTIAL_PROJECTION,
            str(self.install.skill_root / "scripts"), tracking.reviewer(2),
            "continue", "--repo", str(self.root), "--task-id", self.task_id,
            "--target-generation", "1", "--directory", "reviews/partial", "--replace-rejected-answers"],
            input=json.dumps(selection).encode(), cwd=self.root, capture_output=True)
        self.assertNotEqual(partial.returncode, 0)
        self.assertEqual(json.loads(partial.stdout)["errors"][0]["code"], "review_continuation_effect_unknown")
        self.assertFalse((self.root/"reviews/partial").exists())
        result, response = self.replace_rejected()
        self.assertEqual(result.returncode, 0, response)
        self.handoff = response["handoff"]
        late = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", LATE_WRITER,
            str(self.install.skill_root / "scripts"), str(self.root), self.task_id],
            cwd=self.root, capture_output=True)
        self.assertNotEqual(late.returncode, 0)
        self.assertEqual(self.current_receipts(), [])
        again, repeated = self.replace_rejected()
        self.assertEqual(again.returncode, 0, repeated)
        self.assertEqual(repeated["handoff"]["review_requests"], [])
        self.collect_public([arrivals[0]], action="arm")
        self.assert_collected(self.collect_public([tracking.arrival(1, revision=2)]), [1])
        task = self.cli("task", "show", self.task_id)["task"]
        ownership = task["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        result, report = self.finalize(self.task_id)
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(report["status"], "completed")
        observed = observe_installed_registration(self, parent)
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual([round.state for round in observed.rounds], ["replaced", "recorded"])
        self.assertEqual(len(observed.rounds[-1].receipt_ids), 2)
        self.assertEqual(observe_installed_registration(self, parent, without_preparation=True), observed)
        without_journal = observe_installed_registration(self, parent, without_finalization=True)
        self.assertEqual(without_journal, observed)
        missing_marker = observe_installed_registration(self, parent, omit_replacement_round=True)
        self.assertEqual((missing_marker.state, missing_marker.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing_marker.rounds[0].state, "unresolved")
        self.assertEqual(missing_marker.native_receipt_ids, observed.native_receipt_ids)
        invoke = review_handoff_transport.subprocess.run

        def ignore_unavailable(command, *args, **kwargs):
            if "check-ignore" in command and "--quiet" in command and command[-1] == retired_path:
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            return invoke(command, *args, **kwargs)

        with patch.object(review_handoff_transport.subprocess, "run", side_effect=ignore_unavailable):
            unavailable = observe_installed_registration(self, parent)
        self.assertEqual((unavailable.state, unavailable.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(unavailable.native_receipt_ids, observed.native_receipt_ids)
        from task_governance_tool.review_answer_rejection import observe_rejected_replacement
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from task_governance_tool.state_resolver import resolve_project_state

        scope = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        key = (parent, self.task_id, task["review_target_generation"])
        root = PreparationRepository(scope.paths.review_preparation_store(*key)).read_current(observation=True)
        transitions = TransitionRepository(scope.paths.review_continuation_store(*key)).read()
        request = transitions[-1]
        self.assertEqual(observe_rejected_replacement(self.root, scope, root, transitions, request).state, "matched")
        for path in (root.packet_path, retired_path, captured_path):
            for code, expected in ((1, "conflict"), (128, "unavailable")):
                with self.subTest(path=path, git_result=code):
                    def classify(command, *args, **kwargs):
                        if "check-ignore" in command and "--quiet" in command and command[-1] == path:
                            return subprocess.CompletedProcess(command, code)
                        return invoke(command, *args, **kwargs)

                    with patch.object(review_handoff_transport.subprocess, "run", side_effect=classify):
                        fence = observe_rejected_replacement(self.root, scope, root, transitions, request)
                    self.assertEqual(fence.state, expected)
        read = review_handoff_transport.read_bounded

        def lost_after_probe(path, limit):
            if path == self.root / retired_path:
                raise FileNotFoundError()
            return read(path, limit)

        with patch.object(review_handoff_transport, "read_bounded", side_effect=lost_after_probe):
            temporarily_lost = observe_installed_registration(self, parent)
        self.assertEqual((temporarily_lost.state, temporarily_lost.reason), ("unavailable", "registration_unavailable"))
        retired_file = self.root / retired_path
        original_absent = review_handoff_transport.original_absent
        lstat = type(retired_file).lstat
        for denied_path in (retired_file, retired_file.parent):
            with self.subTest(denied=denied_path):
                def denied_stat(path, *args, **kwargs):
                    if path == denied_path:
                        raise PermissionError()
                    return lstat(path, *args, **kwargs)

                def inspect_absence(path):
                    if path != retired_file:
                        return original_absent(path)
                    with patch.object(type(retired_file), "lstat", denied_stat):
                        return original_absent(path)

                with patch.object(review_handoff_transport, "original_absent", side_effect=inspect_absence):
                    denied = observe_installed_registration(self, parent)
                self.assertEqual((denied.state, denied.reason), ("unavailable", "registration_unavailable"))
                self.assertEqual(denied.native_receipt_ids, observed.native_receipt_ids)
        retired_file.unlink()
        missing_rejected = observe_installed_registration(self, parent)
        self.assertEqual((missing_rejected.state, missing_rejected.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing_rejected.native_receipt_ids, observed.native_receipt_ids)
        retired_file.write_bytes(originals[retired_path])
        incomplete = observe_installed_registration(self, parent, without_finalization=True, omit_healthy=True)
        self.assertEqual((incomplete.state, incomplete.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(incomplete.native_receipt_ids, observed.native_receipt_ids)
        self.assertEqual(observe_installed_registration(self, parent, without_fence=True).state, "unresolved")
        self.assertEqual(observe_installed_registration(self, parent, swap_receipts=True).state, "unresolved")
        for fault in (
            {"message_id": "unused-message-id"},
            {"turn_id": "20000000-0000-4000-8000-000000000099"},
            {"registration": {"state": "dispatched", "receipt_id": None, "submission_digest": "sha256:" + "e" * 64}},
        ):
            with self.subTest(fault=fault):
                bad_fence = observe_installed_registration(self, parent, change_fence=fault)
                self.assertEqual((bad_fence.state, bad_fence.reason), ("unresolved", "registration_mismatch"))
                self.assertEqual(bad_fence.native_receipt_ids, observed.native_receipt_ids)
                self.assertEqual(bad_fence.rounds[0].state, "unresolved")
        swapped = observe_installed_registration(self, parent, location_fault="swap")
        self.assertEqual((swapped.state, swapped.reason), ("unresolved", "registration_mismatch"))
        head = self.git("rev-parse", "HEAD")
        result, report = self.finalize(self.task_id)
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        for path, raw in originals.items():
            self.assertEqual((self.root/path).read_bytes(), raw)
        (self.root / captured_path).unlink()
        captured_missing = observe_installed_registration(self, parent)
        self.assertEqual((captured_missing.state, captured_missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(captured_missing.native_receipt_ids, observed.native_receipt_ids)

    def test_not_dispatched_replacement_keeps_negative_sibling_blocking(self):
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.state_resolver import resolve_project_state
        from tests.test_delegated_registration_history import observe_installed_registration

        originals, arrivals = self.old_batch(sibling="changes_requested", dispatched=False)
        packet = self.handoff["packet_path"]
        result, response = self.replace_rejected()
        self.assertEqual(result.returncode, 0, response)
        self.collect_public([arrivals[0]], action="arm")
        self.assert_collected(self.collect_public([tracking.arrival(1, revision=2)]), [1])
        task = self.cli("task", "show", self.task_id)["task"]
        ownership = task["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        before = self.git("rev-parse", "HEAD")
        result, report = self.finalize(self.task_id)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertEqual(report["blocking_code"], "review_required", report)
        scope = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        journal = FinalizationRepository(scope.paths.review_finalization_store(parent, self.task_id,
            task["review_target_generation"]))
        initial, successor = journal.read_rounds()
        self.assertEqual(initial.registration, "not_started")
        self.assertIsNone(successor.replaced_registration_round)
        observed = observe_installed_registration(self, parent)
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual([row.state for row in observed.rounds], ["replaced", "recorded"])
        self.assert_historical_fence_rechecks_material(parent, packet, tuple(originals), observed)
        self.assertEqual(observe_installed_registration(self, parent, without_finalization=True), observed)
        omitted = observe_installed_registration(self, parent, without_finalization=True, omit_healthy=True)
        self.assertEqual((omitted.state, omitted.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(omitted.native_receipt_ids, observed.native_receipt_ids)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        for path, raw in originals.items():
            self.assertEqual((self.root/path).read_bytes(), raw)

    def assert_historical_fence_rechecks_material(self, parent, packet, paths, healthy):
        from task_governance_tool import review_answer_rejection, review_handoff_transport
        from tests.test_delegated_registration_history import observe_installed_registration

        rejected, captured = paths
        self.assertEqual(len(healthy.native_receipt_ids), 2)
        ignore = self.root / ".gitignore"
        original_ignore = ignore.read_bytes()
        lf_ignore = original_ignore.replace(b"\r\n", b"\n")
        self.assertIn(b"/reviews/\n", lf_ignore)
        unignored = lf_ignore.replace(b"/reviews/\n", b"/reviews/**\n!/reviews/**/\n" + f"!/{rejected}\n".encode())
        original_source = review_answer_rejection._fence_source
        run = review_handoff_transport.subprocess.run
        expected_input = b"\0".join(name.encode("utf-8") for name in (packet, *paths)) + b"\0"

        for outcome in ("matched", "conflict", "unavailable"):
            with self.subTest(closing_git=outcome):
                verified = []
                checked = False

                def source(repo, resolution, root, history, item, *, current=True):
                    if not current and item["rejection"] is None and outcome == "conflict":
                        self.assertEqual(verified, [(packet, rejected)])
                        ignore.write_bytes(unignored)
                        for name, code in ((packet, 0), (rejected, 1), (captured, 0)):
                            result = run(["git", "check-ignore", "--quiet", "--", name], cwd=self.root, check=False)
                            self.assertEqual(result.returncode, code)
                    result = original_source(repo, resolution, root, history, item, current=current)
                    if not current:
                        verified.append(result[0])
                    return result

                def check_material(command, *args, **kwargs):
                    nonlocal checked
                    if (len(verified) == 2 and "check-ignore" in command and "--stdin" in command
                            and kwargs["input"] == expected_input):
                        checked = True
                        if outcome == "unavailable":
                            return subprocess.CompletedProcess(command, 128, b"")
                    return run(command, *args, **kwargs)

                try:
                    with patch.object(review_answer_rejection, "_fence_source", side_effect=source), \
                         patch.object(review_handoff_transport.subprocess, "run", side_effect=check_material):
                        observed = observe_installed_registration(self, parent)
                    self.assertEqual(verified, [(packet, rejected), (packet, captured)])
                    self.assertTrue(checked)
                    self.assertEqual(observed.native_receipt_ids, healthy.native_receipt_ids)
                    if outcome == "matched":
                        self.assertEqual(observed, healthy)
                    else:
                        expected = (("unresolved", "registration_mismatch") if outcome == "conflict"
                                    else ("unavailable", "registration_unavailable"))
                        self.assertEqual((observed.state, observed.reason), expected)
                        self.assertEqual((observed.rounds[0].state, observed.rounds[0].receipt_ids), ("unresolved", ()))
                        self.assertEqual(observed.rounds[1], healthy.rounds[1])
                        self.assertEqual(observed.effective_results, healthy.effective_results)
                finally:
                    ignore.write_bytes(original_ignore)

    def test_historical_admission_accepts_only_a_registered_replacement(self):
        from dataclasses import replace

        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool.review_answer_collection import CollectionInvalidated
        from task_governance_tool.review_continuation_repository import read_continuations
        from task_governance_tool.review_answer_handoff import service_for
        from task_governance_tool.review_handoff_originals import read_original_batch
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.storage import connect_initialized_readonly
        from task_governance_tool.task_ownership import read_basis
        from task_governance_tool.review_wait_runtime import continuation_cleanup_repository
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository

        scope = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        self.assertEqual((scope.error_code, scope.binding), (None, "matching"))
        with closing(connect_initialized_readonly(scope.target)) as connection:
            owner = read_basis(connection, project_id=scope.target.project.project_id, task_id=self.task_id)
        key = (owner.owner_session_id or owner.completion_session_id, self.task_id, 1)
        root = admission.PreparationRepository(scope.paths.review_preparation_store(*key)).read_current()
        journal = admission.FinalizationRepository(scope.paths.review_finalization_store(*key))
        transitions_path = scope.paths.review_continuation_store(*key)

        def observe(connection):
            current, rounds = journal.read_with_rounds()
            rows = read_continuations(connection, project_id=root.basis["project_id"], task_id=self.task_id)
            history = RequestRepository(scope.paths.review_wait_request_store(*key[:2])).read_round_history()
            transitions = admission._settled_continuations(self.root, scope, transitions_path, root, rounds, rows, history)
            return current, rounds, rows, transitions

        originals, arrivals = self.old_batch(sibling="changes_requested")
        result, response = self.replace_rejected()
        self.assertEqual(result.returncode, 0, response)
        with closing(connect_initialized_readonly(scope.target)) as connection:
            current, rounds, rows, transitions = observe(connection)
            self.assertEqual(rounds[0].registration, "dispatching")
            self.assertEqual((current.replaced_registration_round, rows[-1].state), (0, "prepared"))
            self.assertIsNone(transitions)
        self.collect_public([arrivals[0]], action="arm")
        self.assert_collected(self.collect_public([tracking.arrival(1, revision=2)]), [1])
        result, report = self.finalize(self.task_id)
        self.assertNotEqual(result.returncode, 0, report)
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertEqual(report["blocking_code"], "review_required", report)
        with closing(connect_initialized_readonly(scope.target)) as connection:
            current, rounds, rows, transitions = observe(connection)
            self.assertEqual(rounds[0].registration, "dispatching")
            self.assertEqual(transitions[-1].phase, "prepared")
            settled = admission.answers.observe(self.root, scope, key, root, transitions, rows, rounds)
            self.assertEqual(settled.replaced_rounds, {0})
            self.assertTrue(admission._finalization_effects_settled(current))
            effects = []
            _, qualified = admission._recorded_registrations(self.root, scope, connection, root, rounds, rows, settled, effects)
            self.assertEqual(qualified, set(current.receipt_ids))
            for effect in effects:
                effect.core_facts(connection)
            # Native committed the successor, but the local acknowledgement can
            # be lost independently of the protected rejected predecessor.
            lost_ack = replace(current, registration="dispatching", receipt_ids=())
            pending_rounds = (*rounds[:-1], lost_ack)
            after_ack_loss = admission.answers.observe(self.root, scope, key, root, transitions, rows, pending_rounds)
            recovered = []
            _, receipts = admission._recorded_registrations(
                self.root, scope, connection, root, pending_rounds, rows, after_ack_loss, recovered)
            self.assertEqual(receipts, set(current.receipt_ids))
            observed_batch = recovered[-1].core_facts(connection)[2]
            self.assertEqual(tuple(entry["receipt_id"] for entry in observed_batch), current.receipt_ids)
            self.assertEqual(observe(connection)[0], current)
            entries, successor = settled.core_facts(connection)
            self.assertEqual(len(successor), 1)
            self.assertEqual({entry["receipt_id"] for entry in entries if entry is not None}, set(current.receipt_ids))
            with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                admission.answers.observe(self.root, scope, key, root, transitions, rows,
                                          (*rounds[:-1], replace(current, replaced_registration_round=None)))
            request = RequestRepository(scope.paths.review_wait_request_store(*key[:2]))
            attempts, request_rounds = request.read_round_history()
            altered_round = replace(request_rounds[-1], packet_digest="0" * 64)
            with patch.object(RequestRepository, "read_round_history",
                              return_value=(attempts, (*request_rounds[:-1], altered_round))):
                self.assertIsNone(observe(connection)[-1])
            with patch.object(admission, "observe_retained_cleanup",
                              return_value=continuation_cleanup_repository.CleanupObservation("unknown", "test")):
                self.assertIsNone(observe(connection)[-1])
        for path, raw in originals.items():
            self.assertEqual((self.root/path).read_bytes(), raw)

        saved_sibling = root.result_paths[1]
        collector = service_for(self.root, scope, root, root.collection_bases[1], current=False, retained=True)
        collector.invalidate(2)
        with self.assertRaises(CollectionInvalidated):
            read_original_batch(self.root, root.packet_path, (saved_sibling,), preparation=(scope, root), current=False)
        original, = read_original_batch(self.root, root.packet_path, (saved_sibling,),
                                        preparation=(scope, root), current=False, historical=True)
        self.assertEqual(original.raw, originals[saved_sibling])

    def test_later_rejected_round_keeps_root_sibling_and_native_capture_history(self):
        from tests.test_delegated_registration_history import observe_installed_registration

        from dataclasses import replace
        from copy import deepcopy

        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool.review_answer_collection_repository import CollectionRepository
        from task_governance_tool.review_continuation_repository import read_continuations
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.storage import connect_initialized_readonly
        from task_governance_tool.task_ownership import read_basis

        scope = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        self.assertEqual((scope.error_code, scope.binding), (None, "matching"))
        with closing(connect_initialized_readonly(scope.target)) as connection:
            owner = read_basis(connection, project_id=scope.target.project.project_id, task_id=self.task_id)
        key = (owner.owner_session_id or owner.completion_session_id, self.task_id, 1)
        root = admission.PreparationRepository(scope.paths.review_preparation_store(*key)).read_current()
        originals, arrivals = self.old_batch()
        result, response = self.replace_rejected()
        self.assertEqual(result.returncode, 0, response)
        first_id = response["handoff"]["continuation_id"]
        self.collect_public([arrivals[0]], action="arm")
        script = tracking.PUBLIC_COLLECTION.replace("sys.path.insert(0,sys.argv[1])",
            "sys.path.insert(0,sys.argv[1])\n" + LEGACY_POLICY)
        bad = json.dumps({**payload(), "summary": "stdout: synthetic corrected fixture output"})
        completed = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", script,
            str(self.install.skill_root / "scripts"), str(self.root)],
            input=json.dumps(dict(task_id=self.task_id,
                arrivals=[tracking.arrival(1, revision=2, text=bad)])).encode(),
            cwd=self.root, capture_output=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assert_collected(json.loads(completed.stdout), [1])
        first_path = response["handoff"]["review_requests"][0]["result_path"]
        originals[first_path] = (self.root/first_path).read_bytes()
        result, response = self.replace_rejected(directory="reviews/replacement-second")
        self.assertEqual(result.returncode, 0, response)
        self.assertEqual(response["handoff"]["continuation_sequence"], 2)
        self.assertNotEqual(response["handoff"]["continuation_id"], first_id)
        self.collect_public([tracking.arrival(1, revision=2)], action="arm")
        self.assert_collected(self.collect_public([tracking.arrival(1, revision=3)]), [1])
        ownership = self.cli("task", "show", self.task_id)["task"]["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        result, report = self.finalize(self.task_id)
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(report["status"], "completed")
        observed = observe_installed_registration(self, parent)
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual([row.state for row in observed.rounds], ["replaced", "replaced", "recorded"])
        self.assertEqual(observed.rounds[1].receipt_ids, ())
        self.assertEqual(len(observed.rounds[-1].receipt_ids), 2)
        for fence_index in (0, 1):
            with self.subTest(fence_index=fence_index):
                broken = observe_installed_registration(self, parent, omit_healthy=True, fence_index=fence_index)
                self.assertEqual((broken.state, broken.reason), ("unresolved", "registration_mismatch"))
                self.assertEqual(broken.native_receipt_ids, observed.native_receipt_ids)
                self.assertNotEqual(broken.rounds[fence_index].state, "replaced")
        history = admission.RequestRepository(scope.paths.review_wait_request_store(*key[:2])).read_round_history()
        journal = admission.FinalizationRepository(scope.paths.review_finalization_store(*key))
        path = scope.paths.review_continuation_store(*key)
        with closing(connect_initialized_readonly(scope.target)) as connection:
            native = read_continuations(connection, project_id=root.basis["project_id"], task_id=self.task_id)
            self.assertEqual(tuple(record.state for record in native), ("superseded", "registered"))
            _, rounds = journal.read_with_rounds()
            transitions = admission._settled_continuations(self.root, scope, path, root, rounds, native, history)
            self.assertIsNotNone(transitions)
            settled = admission.answers.observe(self.root, scope, key, root, transitions, native, rounds)
            _, steps = settled.core_facts(connection)
            self.assertEqual(len(steps), 2)
            self.assertEqual({step[0][0]["session_id"] for step in steps}, {tracking.reviewer(2)})
            first_transition = transitions[0]
            initial_collection = scope.paths.review_answer_collection_store(*key, root.preparation_id)
            original_read = CollectionRepository.read

            def read_earlier_archive(repository):
                snapshot = original_read(repository)
                if repository.path != initial_collection:
                    return snapshot
                changed = deepcopy(snapshot)
                archived, = changed[1]["retired_registrations"]
                self.assertEqual(archived["continuation_id"], transitions[1].continuation_id)
                archived["continuation_id"] = first_transition.continuation_id
                return changed

            with patch.object(CollectionRepository, "read", autospec=True, side_effect=read_earlier_archive):
                with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                    admission.answers.observe(self.root, scope, key, root, transitions, native, rounds)
            audit = first_transition.rejected_answer_replacement
            missing_healthy = replace(first_transition, rejected_answer_replacement={
                **audit, "sources": [source for source in audit["sources"] if source["rejection"] is not None]})
            # With no earlier dispatch intent, core capture still proves that the deleted
            # healthy sibling belonged to this exact first fence.
            unrecorded = replace(rounds[0], registration="not_started", originals=())
            unlinked = replace(rounds[1], replaced_registration_round=None)
            altered = admission.answers.observe(self.root, scope, key, root,
                (missing_healthy, transitions[1]), native, (unrecorded, unlinked, rounds[2]))
            with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                altered.core_facts(connection)
        for path, raw in originals.items():
            self.assertEqual((self.root/path).read_bytes(), raw)

    def test_replacement_of_all_rejected_originals_has_no_healthy_capture(self):
        from tests.test_delegated_registration_history import observe_installed_registration

        originals, arrivals = self.old_batch(sibling=None, dispatched=False)
        result, response = self.replace_rejected(reviewers=(1, 2))
        self.assertEqual(result.returncode, 0, response)
        self.collect_public(arrivals, action="arm")
        self.assert_collected(self.collect_public([tracking.arrival(number, revision=2) for number in (1, 2)]), [1, 2])
        ownership = self.cli("task", "show", self.task_id)["task"]["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        result, report = self.finalize(self.task_id)
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(report["status"], "completed")
        observed = observe_installed_registration(self, parent, without_finalization=True)
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual([row.state for row in observed.rounds], ["replaced", "recorded"])
        self.assertEqual(observed.rounds[0].receipt_ids, ())
        self.assertEqual(len(observed.rounds[-1].receipt_ids), 2)
        for path, raw in originals.items():
            self.assertEqual((self.root / path).read_bytes(), raw)

    def test_interrupted_fence_native_admission_and_publication_reconcile_same_operation(self):
        originals, _ = self.old_batch()
        selection = dict(version=1, reviewers=[dict(session_id=tracking.reviewer(1), action="supplement",
            prior_receipt_id=None, reason="Provide a privacy-safe judgment on the same material")])
        arguments = ["continue", "--repo", str(self.root), "--task-id", self.task_id,
            "--target-generation", "1", "--directory", "reviews/replacement", "--replace-rejected-answers"]
        for boundary in ("fence", "admit", "finalizer", "prepared"):
            with self.subTest(boundary=boundary):
                result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", INTERRUPTED_CONTINUATION,
                    str(self.install.skill_root / "scripts"), boundary, *arguments],
                    input=json.dumps(selection).encode(), cwd=self.root, capture_output=True)
                self.assertNotEqual(result.returncode, 0)
                response = json.loads(result.stdout)
                # A lost fence return cannot fabricate its unacknowledged ID;
                # the same directory must discover it on the next invocation.
                self.assertEqual(response["handoff"]["status"],
                    "unavailable" if boundary == "fence" else "pending", response)
                competing, _ = self.replace_rejected(directory="reviews/competing")
                self.assertNotEqual(competing.returncode, 0)
        result, response = self.replace_rejected()
        self.assertEqual(result.returncode, 0, response)
        self.assertEqual(response["handoff"]["review_requests"], [])
        self.assertEqual(response["handoff"]["continuation_sequence"], 1)
        self.assertEqual(self.current_receipts(), [])
        for path, raw in originals.items():
            self.assertEqual((self.root/path).read_bytes(), raw)
