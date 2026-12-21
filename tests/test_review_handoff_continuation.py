"""Public-helper composition in an isolated candidate project; no host mutation."""

from types import SimpleNamespace
from dataclasses import replace
import json
import io
import sqlite3
from subprocess import CompletedProcess, TimeoutExpired
import unittest
from unittest import mock

from tests.test_review_continuation import A, B
from tests.review_answer_fixture_support import ReviewFixture, review_fixture
from tests.review_handoff_fixture_support import physical_handoff, publish_handoff, ready_handoff, call_handoff
from task_governance_tool import review_handoff_transport as handoff_transport
from task_governance_tool import review_handoff as files, review_results, storage, review_session_transport as transport
from task_governance_tool.review_continuation_handoff_repository import read_state
from task_governance_tool.session_identity import CallerIdentity
from contextlib import closing
from task_governance_tool import review_handoff_continuation as continuation
from task_governance_tool.review_handoff_transport import HandoffError
from task_governance_tool.delegated_registration_history import observe_original_registrations
from task_governance_tool.review_handoff_originals import observe_continued_originals, observe_legacy_initial_originals, submission
from task_governance_tool.review_preparation_repository import PreparationRepository
from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
from task_governance_tool.state_paths import path_lexically_exists


class ContinuationEntryTests(unittest.TestCase):
    def test_public_parser_passes_bounded_selection_without_extra_mutation(self):
        raw = b'{"version":1,"reviewers":[]}'
        response = dict(ok=False, handoff=dict(status="unavailable"), errors=[])
        with mock.patch.object(continuation, "continue_reviews", return_value=response) as invoked, \
             mock.patch.object(files.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw))), \
             mock.patch.object(handoff_transport, "emit_json", return_value=True):
            result = files.main(["continue", "--repo", ".", "--task-id", "tg_task_" + "1" * 16,
                "--target-generation", "1", "--directory", "reviews/new"])
        self.assertEqual(result, 1)
        self.assertEqual(invoked.call_args.args[2], raw)
        self.assertEqual(invoked.call_args.args[1].target_generation, 1)

    def test_records_only_accepts_only_the_closed_manual_command_arguments(self):
        from task_governance_tool.task_record_policy import validate_record_arguments, RecordPolicyError
        args = ["--records-only", "continue", "--repo", "project", "--task-id", "tg_task_" + "1" * 16,
            "--target-generation", "1", "--directory", "reviews/new"]
        self.assertEqual(validate_record_arguments("review_handoff.py", args), "project")
        with self.assertRaises(RecordPolicyError):
            validate_record_arguments("review_handoff.py", args + ["--commit-approved"])


class HandoffContinuationTests(unittest.TestCase):
    schema_version = 29

    def setUp(self):
        fixture = self.enterContext(review_fixture(schema_version=self.schema_version, contract=None))
        self.repo, self.db, self.task_id = fixture.repo, fixture.db, fixture.task_id
        self.target, self.basis = fixture.target, fixture.basis
        self.caller, self.packet = fixture.caller, fixture.packet

    def physical(self):
        physical_handoff(self, enter_context=self.enterContext)

    publish = publish_handoff

    def ready(self):
        ready_handoff(self, enter_context=self.enterContext)

    call = call_handoff

    def test_missing_legacy_locator_never_searches_or_invents_binding(self):
        self.physical()
        paths = self.resolution.paths
        self.enterContext(mock.patch.object(continuation, "resolve", return_value=self.resolution))
        self.args = SimpleNamespace(task_id=self.task_id, target_generation=self.basis["target_generation"], directory="reviews/new", records_only=False)
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="supplement", prior_receipt_id=None, reason="Missing source")])).encode()
        result = self.call()
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["code"], "review_continuation_unavailable")
        self.assertFalse((self.repo / "reviews/new").exists())

    def test_manual_prepare_has_one_selected_request_and_no_finalization_authority(self):
        self.ready()
        result = self.call()
        self.assertTrue(result["ok"], result)
        handoff = result["handoff"]
        self.assertEqual(handoff["route"], "manual")
        self.assertIn("submit_command", handoff)
        self.assertNotIn("finalization_command", handoff)
        self.assertEqual(len(handoff["review_requests"]), 1)
        self.assertEqual(handoff["review_requests"][0]["session_id"], A)
        packet = json.loads((self.repo / handoff["packet_path"]).read_bytes())
        self.assertEqual(packet["review_session_context"]["continuation_id"], handoff["continuation_id"])
        self.assertEqual(TransitionRepository(self.root / "transition.sqlite").read()[-1].phase, "prepared")

    def test_same_request_reconciles_and_returns_no_redispatch_instruction(self):
        self.ready()
        first = self.call()
        self.assertTrue(first["ok"], first)
        before = {path.relative_to(self.repo).as_posix(): path.read_bytes() for path in (self.repo / "reviews").rglob("*") if path.is_file()}
        replay = self.call()
        self.assertTrue(replay["ok"], replay)
        self.assertTrue(replay["handoff"]["replayed"])
        self.assertEqual(replay["handoff"]["continuation_id"], first["handoff"]["continuation_id"])
        self.assertEqual(replay["handoff"]["review_requests"], [])
        self.assertEqual({path.relative_to(self.repo).as_posix(): path.read_bytes() for path in (self.repo / "reviews").rglob("*") if path.is_file()}, before)

    def save_actor(self, actor, packet_path, output, *, verdict="pass"):
        raw = ReviewFixture.original(self, actor, verdict=verdict)[0]
        with mock.patch("task_governance_tool.session_identity.capture_caller_identity", return_value=CallerIdentity(actor)), \
             mock.patch("task_governance_tool.usage_lifecycle.register_reviewer"):
            result = files.save(self.repo, packet_path, output, raw)
        self.assertEqual(result["status"], "saved")
        return raw

    def submit(self, handoff):
        task, framed = continuation.assemble_submission(self.repo, handoff["packet_path"],
            [row["result_path"] for row in handoff["review_requests"]], caller=self.caller)
        decoded = transport.decode_submission(framed)
        with closing(storage.connect_initialized(self.target)) as connection, connection:
            return review_results.add_review_results(connection, self.target.project, task, decoded.document,
                database_target=self.target, caller=self.caller, session_bindings=decoded.bindings,
                continuation_identity=decoded.continuation, retained_receipt_ids=decoded.retained_receipt_ids,
                retained_originals=decoded.retained_originals)

    def register_initial_sibling(self, *, verdict="pass"):
        self.ready()
        old = self.save_actor(B, "reviews/packet.json", "reviews/b.json", verdict=verdict)
        result = self.call()
        self.assertTrue(result["ok"], result)
        handoff = result["handoff"]
        self.save_actor(A, handoff["packet_path"], handoff["review_requests"][0]["result_path"])
        outcome = self.submit(handoff)
        self.assertEqual(outcome["review_gate"]["satisfied"], verdict == "pass")
        self.assertEqual((self.repo / "reviews/b.json").read_bytes(), old)
        return outcome

    def test_complete_manual_flow_keeps_unregistered_v1_original_and_new_v2_result(self):
        self.register_initial_sibling()

    def register_previous_capture(self):
        self.ready()
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=actor, action="supplement", prior_receipt_id=None,
            reason="Missing original material") for actor in (A,B)])).encode()
        first = self.call()
        self.assertTrue(first["ok"], first)
        saved = self.save_actor(A, first["handoff"]["packet_path"], first["handoff"]["review_requests"][0]["result_path"])
        self.args.directory = "reviews/continue-2"
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="supplement", prior_receipt_id=None, reason="Continue only missing B")])).encode()
        second = self.call()
        self.assertTrue(second["ok"], second)
        self.save_actor(B, second["handoff"]["packet_path"], second["handoff"]["review_requests"][0]["result_path"])
        outcome = self.submit(second["handoff"])
        self.assertTrue(outcome["review_gate"]["satisfied"])
        self.assertEqual((self.repo / first["handoff"]["review_requests"][0]["result_path"]).read_bytes(), saved)
        return outcome

    def test_repeated_unjudged_continuation_carries_exact_old_v2_original(self):
        self.register_previous_capture()


class HistoricalManualContinuationTests(unittest.TestCase):
    schema_version = 40
    setUp = HandoffContinuationTests.setUp
    physical = HandoffContinuationTests.physical
    publish = HandoffContinuationTests.publish
    ready = HandoffContinuationTests.ready
    call = HandoffContinuationTests.call
    save_actor = HandoffContinuationTests.save_actor
    submit = HandoffContinuationTests.submit
    register_initial_sibling = HandoffContinuationTests.register_initial_sibling
    register_previous_capture = HandoffContinuationTests.register_previous_capture

    def observe_manual_registration(self, *, restored=False):
        def snapshot():
            return self.db.read_bytes(), {path: path.read_bytes() for directory in (self.root, self.repo / "reviews")
                                          for path in directory.rglob("*") if path.is_file()}

        before = snapshot()
        self.assertFalse((self.root / "finalization.sqlite").exists())
        root = PreparationRepository(self.root / "preparation.sqlite").read_current()
        transition_path = self.root / "transition.sqlite"
        requests = TransitionRepository(transition_path).read() if path_lexically_exists(transition_path) else ()
        originals = observe_legacy_initial_originals(self.repo, root)
        continued = {row.continuation_id: observe_continued_originals(self.repo, row, preparation=(self.resolution, root))
                     for row in requests if row.phase in {"prepared", "published"}}
        def observe(connection):
            return observe_original_registrations(connection, self.basis["project_id"], self.task_id,
                self.basis["target_generation"], preparation=root, request_rounds=requests, legacy_initial=originals,
                continued_originals=continued)

        with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
            if restored:
                with closing(sqlite3.connect(":memory:")) as copy:
                    copy.row_factory = sqlite3.Row
                    connection.backup(copy)
                    copy.execute("PRAGMA query_only=ON")
                    order = "SELECT rowid, review_receipt_id FROM review_receipts ORDER BY rowid"
                    self.assertEqual(list(connection.execute(order)), list(copy.execute(order)))
                    result = observe(copy)
            else:
                result = observe(connection)
        self.assertEqual(snapshot(), before)
        return result

    def register_manual_initial(self, preparation, *, approvals=(), paths=None):
        from task_governance_tool import review_answer_preparation

        with mock.patch.object(review_answer_preparation, "resolve", return_value=self.resolution):
            task, framed = submission(self.repo, preparation.packet_path,
                                      preparation.result_paths if paths is None else paths, approvals)
        decoded = transport.decode_submission(framed)
        with closing(storage.connect_initialized(self.target)) as connection, connection:
            outcome = review_results.add_review_results(connection, self.target.project, task, decoded.document,
                database_target=self.target, caller=self.caller, session_bindings=decoded.bindings,
                user_approved_reviewers=approvals)
        return tuple(row["receipt"]["review_receipt_id"] for row in outcome["receipts"])

    def assert_historical_sidecar_git_closes(self, recorded, paths, *, round_index):
        sidecar = paths[0] + ".session.json"
        later_sidecar = self.repo / (paths[-1] + ".session.json")
        ignore = self.repo / ".gitignore"
        original_ignore = ignore.read_bytes()
        base = original_ignore.replace(b"\r\n", b"\n")
        self.assertIn(b"/reviews/\n", base)
        unignored = base.replace(b"/reviews/\n", b"/reviews/**\n!/reviews/**/\n" + f"!/{sidecar}\n".encode())
        read, run = handoff_transport.read_bounded, handoff_transport.subprocess.run

        def change_git_ignore():
            ignore.write_bytes(unignored)
            for path, status in ((sidecar, 1), (paths[0], 0), (paths[-1] + ".session.json", 0)):
                self.assertEqual(run(["git", "check-ignore", "--quiet", "--", path], cwd=self.repo).returncode, status)

        self.assertEqual(recorded.rounds[round_index].state, "recorded")
        for phase, expected in (("before_read", ("unresolved", "registration_mismatch")),
                                ("before_close", ("unresolved", "registration_mismatch")),
                                ("unavailable_at_close", ("unavailable", "registration_unavailable"))):
            with self.subTest(phase=phase, sidecar=sidecar):
                later_read = False

                def read_later(path, limit):
                    nonlocal later_read
                    raw = read(path, limit)
                    if path == later_sidecar and not later_read:
                        later_read = True
                        if phase == "before_close":
                            change_git_ignore()
                    return raw

                def close_unavailable(command, *args, **kwargs):
                    if (phase == "unavailable_at_close" and "check-ignore" in command and "--stdin" in command
                            and sidecar.encode() in kwargs["input"].split(b"\0")):
                        self.assertTrue(later_read)
                        return CompletedProcess(command, 128, b"")
                    return run(command, *args, **kwargs)

                try:
                    if phase == "before_read":
                        change_git_ignore()
                    with mock.patch.object(handoff_transport, "read_bounded", side_effect=read_later), \
                         mock.patch.object(handoff_transport.subprocess, "run", side_effect=close_unavailable):
                        result = self.observe_manual_registration()
                    if phase != "before_read":
                        self.assertTrue(later_read)
                    self.assertEqual((result.state, result.reason), expected)
                    self.assertEqual(result.native_receipt_ids, recorded.native_receipt_ids)
                    self.assertFalse(result.rounds[round_index].receipt_ids)
                finally:
                    ignore.write_bytes(original_ignore)

    def test_initial_legacy_registration_uses_complete_issued_bindings_without_finalization(self):
        self.ready()
        preparation = PreparationRepository(self.root / "preparation.sqlite").read_current()
        self.assertFalse(path_lexically_exists(self.root / "transition.sqlite"))
        for actor, path in zip((A, B), preparation.result_paths, strict=True):
            self.save_actor(actor, preparation.packet_path, path)
        self.assertFalse(self.observe_manual_registration().native_receipt_ids)
        ids = self.register_manual_initial(preparation)
        self.assertEqual(len(ids), 2)
        observed = self.observe_manual_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(observed.rounds[0].receipt_ids, ids)
        self.assertEqual(observed.initial_results, tuple((rid, "pass") for rid in ids))
        self.assert_historical_sidecar_git_closes(observed, preparation.result_paths, round_index=0)
        target = preparation.result_paths[-1]
        invoke = handoff_transport.subprocess.run

        def unavailable(command, *args, **kwargs):
            if "check-ignore" in command and "--quiet" in command and command[-1] == target:
                raise TimeoutExpired(command, kwargs["timeout"])
            return invoke(command, *args, **kwargs)

        with mock.patch.object(handoff_transport.subprocess, "run", side_effect=unavailable):
            timed_out = self.observe_manual_registration()
        self.assertEqual((timed_out.state, timed_out.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(timed_out.native_receipt_ids, observed.native_receipt_ids)
        self.assertFalse(timed_out.initial_results)
        for path in (preparation.packet_path, target, target + ".session.json"):
            for code, expected in ((1, ("unresolved", "registration_mismatch")),
                                   (128, ("unavailable", "registration_unavailable"))):
                with self.subTest(path=path, git_result=code):
                    def classify(command, *args, **kwargs):
                        if "check-ignore" in command and "--quiet" in command and command[-1] == path:
                            return CompletedProcess(command, code)
                        return invoke(command, *args, **kwargs)

                    with mock.patch.object(handoff_transport.subprocess, "run", side_effect=classify):
                        failed = self.observe_manual_registration()
                    self.assertEqual((failed.state, failed.reason), expected)
                    self.assertEqual(failed.native_receipt_ids, observed.native_receipt_ids)
                    self.assertFalse(failed.initial_results)
        packet_path = self.repo / preparation.packet_path
        packet_bytes = packet_path.read_bytes()
        read = handoff_transport.read_bounded

        def lost_after_probe(path, limit):
            if path == packet_path:
                raise FileNotFoundError()
            return read(path, limit)

        with mock.patch.object(handoff_transport, "read_bounded", side_effect=lost_after_probe):
            temporarily_lost = self.observe_manual_registration()
        self.assertEqual((temporarily_lost.state, temporarily_lost.reason), ("unavailable", "registration_unavailable"))
        packet_path.unlink()
        missing_packet = self.observe_manual_registration()
        self.assertEqual((missing_packet.state, missing_packet.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing_packet.native_receipt_ids, observed.native_receipt_ids)
        packet_path.write_bytes(packet_bytes)
        for path in (target, target + ".session.json"):
            (self.repo / path).unlink()
        missing = self.observe_manual_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing.native_receipt_ids, observed.native_receipt_ids)
        self.assertFalse(missing.initial_results)

    def test_standalone_legacy_binding_does_not_displace_issued_registration(self):
        from tests.test_review_results import encode, receipt

        publish = self.publish
        prior = []

        def publish_after_standalone():
            outsider = "00000000-0000-4000-8000-000000000004"
            standalone = SimpleNamespace(packet_path="reviews/standalone-packet.json",
                                         result_paths=("reviews/standalone-result.json",))
            (self.repo / standalone.packet_path).write_bytes(self.path.read_bytes() + b"\n")
            payload = dict(self.packet["result_template"], receipts=[receipt("standalone")])
            with mock.patch("task_governance_tool.session_identity.capture_caller_identity", return_value=CallerIdentity(outsider)), \
                 mock.patch("task_governance_tool.usage_lifecycle.register_reviewer"):
                saved = files.save(self.repo, standalone.packet_path, standalone.result_paths[0], encode(payload))
            self.assertEqual(saved["status"], "saved")
            prior.extend(self.register_manual_initial(standalone))
            return publish()

        with mock.patch.object(self, "publish", side_effect=publish_after_standalone):
            self.ready()
        standalone_id, = prior
        preparation = PreparationRepository(self.root / "preparation.sqlite").read_current()
        first, second = preparation.result_paths
        self.save_actor(A, preparation.packet_path, first)
        self.save_actor(B, preparation.packet_path, second, verdict="changes_requested")
        first_id, second_id = self.register_manual_initial(preparation)
        registered = self.observe_manual_registration()
        self.assertEqual(registered.state, "recorded", registered)
        self.assertEqual(registered.rounds[0].receipt_ids, (first_id, second_id))
        self.assertEqual(registered.initial_results, ((first_id, "pass"), (second_id, "changes_requested")))
        self.assertEqual(set(registered.native_receipt_ids), {standalone_id, first_id, second_id})

        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="reassess", prior_receipt_id=second_id,
            reason="Reassess the registered initial B judgment")])).encode()
        prepared = self.call()
        self.assertTrue(prepared["ok"], prepared)
        handoff = prepared["handoff"]
        request, = handoff["review_requests"]
        self.save_actor(B, handoff["packet_path"], request["result_path"])
        outcome = self.submit(handoff)
        successor, = (row["receipt"]["review_receipt_id"] for row in outcome["receipts"])
        observed = self.observe_manual_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(tuple(row.receipt_ids for row in observed.rounds), ((first_id, second_id), (successor,)))
        self.assertEqual(set(observed.native_receipt_ids), {standalone_id, first_id, second_id, successor})
        self.assertEqual(dict(observed.effective_results), dict.fromkeys((standalone_id, first_id, successor), "pass"))

        for path in (first, first + ".session.json"):
            (self.repo / path).unlink()
        missing = self.observe_manual_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing.native_receipt_ids, observed.native_receipt_ids)
        self.assertFalse(missing.initial_results)

    def test_initial_legacy_fallback_needs_the_exact_durable_approval(self):
        from tests.test_review_results import encode, receipt

        self.ready()
        preparation = PreparationRepository(self.root / "preparation.sqlite").read_current()
        first, sibling = preparation.result_paths
        packet = json.loads((self.repo / preparation.packet_path).read_bytes())
        self.assertEqual(packet["task"]["review_tier"], 2)
        payload = packet["result_template"]
        payload["receipts"] = [receipt("approved-fallback", kind="self_review_fallback")]
        approvals = ("approved-fallback",)
        with mock.patch("task_governance_tool.session_identity.capture_caller_identity", return_value=CallerIdentity(A)), \
             mock.patch("task_governance_tool.usage_lifecycle.register_reviewer"):
            saved = files.save(self.repo, preparation.packet_path, first, encode(payload), approvals)
        self.assertEqual(saved["status"], "saved")
        self.save_actor(B, preparation.packet_path, sibling)
        self.assertEqual(self.observe_manual_registration().native_receipt_ids, ())
        with self.assertRaises(review_results.ReviewResultInputError):
            self.register_manual_initial(preparation)
        self.assertEqual(self.observe_manual_registration().native_receipt_ids, ())

        ids = self.register_manual_initial(preparation, approvals=approvals)
        observed = self.observe_manual_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(observed.initial_results, tuple((rid, "pass") for rid in ids))
        physical = observe_legacy_initial_originals(self.repo, preparation)
        self.assertEqual(physical.required_approvals, ((first, "approved-fallback"),))
        mismatch = replace(physical, required_approvals=((first, "other-fallback"),))
        with mock.patch(__name__ + ".observe_legacy_initial_originals", return_value=mismatch):
            unsupported = self.observe_manual_registration()
        self.assertEqual((unsupported.state, unsupported.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(set(unsupported.native_receipt_ids), set(ids))

    def assert_partial_reassessment(self, *, second_review_first=False):
        from task_governance_tool import review_continuation as values
        from task_governance_tool.review_continuation_repository import admit_locked
        from task_governance_tool.task_values import TaskValidationError

        self.ready()
        preparation = PreparationRepository(self.root / "preparation.sqlite").read_current()
        first, second = preparation.result_paths
        self.save_actor(A, preparation.packet_path, first)
        self.save_actor(B, preparation.packet_path, second, verdict="changes_requested")
        if second_review_first:
            (prior,) = self.register_manual_initial(preparation, paths=(second,))
            (retained,) = self.register_manual_initial(preparation, paths=(first,))
        else:
            retained, prior = self.register_manual_initial(preparation)
        before = self.observe_manual_registration()
        self.assertEqual(before.initial_results, ((retained, "pass"), (prior, "changes_requested")))

        wrong = values.SelectedReviewer(B, "reassess", retained, "The other reviewer's Receipt cannot act as prior")
        with closing(storage.connect_initialized(self.target)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(TaskValidationError):
                admit_locked(connection, basis=self.basis, preparation_id=preparation.preparation_id, route="manual",
                             selected=(wrong,), caller=self.caller)
            connection.rollback()
        self.assertEqual(self.observe_manual_registration(), before)
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="reassess",
            prior_receipt_id=prior, reason="Reassess the registered initial B judgment")])).encode()
        prepared = self.call()
        self.assertTrue(prepared["ok"], prepared)
        handoff = prepared["handoff"]
        request, = handoff["review_requests"]
        self.save_actor(request["session_id"], handoff["packet_path"], request["result_path"])
        outcome = self.submit(handoff)
        self.assertTrue(outcome["review_gate"]["satisfied"], outcome)
        (latest,) = [row["receipt"]["review_receipt_id"] for row in outcome["receipts"]]
        result = self.observe_manual_registration()
        self.assertEqual(self.observe_manual_registration(restored=True), result)
        self.assertEqual(dict(result.effective_results), dict.fromkeys((retained, latest), "pass"))
        self.assertEqual(set(result.native_receipt_ids), {prior, retained, latest})
        return result, before, latest

    def test_partial_reassessment_uses_earlier_receipts_before_its_typed_prior(self):
        result, before, latest = self.assert_partial_reassessment()
        self.assertEqual(result.state, "recorded", result)
        self.assertEqual(result.initial_results, before.initial_results)
        self.assertEqual(result.rounds[-1].receipt_ids, (latest,))

    def test_partial_reassessment_does_not_place_later_unselected_receipt(self):
        result, _before, _latest = self.assert_partial_reassessment(second_review_first=True)
        self.assertEqual((result.state, result.reason), ("unresolved", "legacy_batch_attribution_unproven"))
        self.assertFalse(result.initial_results)

    def test_later_typed_prior_does_not_resolve_an_earlier_late_initial_batch(self):
        first = self.register_initial_sibling(verdict="changes_requested")
        prior = next(row["receipt"]["review_receipt_id"] for row in first["receipts"]
                     if row["receipt"]["verdict"] == "changes_requested")
        self.assertEqual(self.observe_manual_registration().reason, "legacy_batch_attribution_unproven")
        self.args.directory = "reviews/continue-2"
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="reassess",
            prior_receipt_id=prior, reason="Continue the registered late initial reviewer")])).encode()
        prepared = self.call()
        self.assertTrue(prepared["ok"], prepared)
        handoff = prepared["handoff"]
        request, = handoff["review_requests"]
        self.save_actor(B, handoff["packet_path"], request["result_path"])
        outcome = self.submit(handoff)
        self.assertTrue(outcome["review_gate"]["satisfied"], outcome)
        observed = self.observe_manual_registration()
        self.assertEqual((observed.state, observed.reason), ("unresolved", "legacy_batch_attribution_unproven"))
        self.assertEqual(observed.rounds[1].state, "unresolved")
        self.assertFalse(observed.initial_results)
        self.assertEqual(len(observed.native_receipt_ids), 3)

    def test_typed_priors_prove_both_initial_legacy_results_before_reassessment(self):
        self.ready()
        preparation = PreparationRepository(self.root / "preparation.sqlite").read_current()
        for actor, path in zip((A, B), preparation.result_paths, strict=True):
            self.save_actor(actor, preparation.packet_path, path, verdict="changes_requested")
        initial = self.register_manual_initial(preparation)
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=actor, action="reassess",
            prior_receipt_id=prior, reason="Reassess the registered prior judgment")
            for actor, prior in zip((A, B), initial, strict=True)])).encode()
        prepared = self.call()
        self.assertTrue(prepared["ok"], prepared)
        handoff = prepared["handoff"]
        for request in handoff["review_requests"]:
            self.save_actor(request["session_id"], handoff["packet_path"], request["result_path"])
        outcome = self.submit(handoff)
        self.assertTrue(outcome["review_gate"]["satisfied"], outcome)
        latest = tuple(row["receipt"]["review_receipt_id"] for row in outcome["receipts"])

        observed = self.observe_manual_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(tuple(row.receipt_ids for row in observed.rounds), (initial, latest))
        self.assertEqual(dict(observed.initial_results), dict.fromkeys(initial, "changes_requested"))
        self.assertEqual(dict(observed.effective_results), dict.fromkeys(latest, "pass"))
        self.assertEqual(set(observed.native_receipt_ids), set(initial) | set(latest))
        self.assert_historical_sidecar_git_closes(observed, tuple(row["result_path"] for row in handoff["review_requests"]), round_index=1)

    def test_only_original_receipts_remain_when_late_initial_membership_is_unproven(self):
        outcome = self.register_initial_sibling()
        expected = {item["receipt"]["review_receipt_id"] for item in outcome["receipts"]}
        self.assertEqual(len(expected), 2)
        observed = self.observe_manual_registration()
        self.assertEqual((observed.state, observed.reason), ("unresolved", "legacy_batch_attribution_unproven"))
        self.assertEqual(set(observed.native_receipt_ids), expected)
        self.assertEqual({rid for rid, _ in observed.effective_results}, expected)
        self.assertEqual(observed.rounds[-1].state, "unresolved")
        for name in ("reviews/b.json", "reviews/b.json.session.json"):
            (self.repo / name).unlink()
        missing = self.observe_manual_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(set(missing.native_receipt_ids), expected)

    def test_unbound_receipt_cannot_fill_a_missing_legacy_original(self):
        from tests.test_review_evidence import receipt_add

        self.ready()
        standalone = receipt_add(self.db, self.repo, self.task_id, "unassigned-reviewer")
        self.assertEqual(standalone.returncode, 0, standalone.stdout)
        retained = json.loads(standalone.stdout)["data"]["receipt"]["review_receipt_id"]
        prepared = self.call()
        self.assertTrue(prepared["ok"], prepared)
        handoff = prepared["handoff"]
        request, = handoff["review_requests"]
        self.save_actor(request["session_id"], handoff["packet_path"], request["result_path"])
        outcome = self.submit(handoff)
        self.assertTrue(outcome["review_gate"]["satisfied"], outcome)
        receipt, = (row["receipt"]["review_receipt_id"] for row in outcome["receipts"])
        observed = self.observe_manual_registration()
        self.assertEqual((observed.state, observed.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual((observed.rounds[-1].state, observed.rounds[-1].receipt_ids), ("unresolved", ()))
        self.assertEqual(set(observed.native_receipt_ids), {retained, receipt})
        self.assertEqual(dict(observed.effective_results), dict.fromkeys((retained, receipt), "pass"))

    def test_selected_and_captured_originals_prove_complete_manual_registration(self):
        outcome = self.register_previous_capture()
        expected = {item["receipt"]["review_receipt_id"] for item in outcome["receipts"]}
        observed = self.observe_manual_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(set(observed.rounds[-1].receipt_ids), expected)
        capture, selected = TransitionRepository(self.root / "transition.sqlite").read()
        selected_path, = selected.result_paths
        invoke = handoff_transport.subprocess.run

        def unavailable(command, *args, **kwargs):
            if "check-ignore" in command and "--quiet" in command and command[-1] == selected_path:
                raise TimeoutExpired(command, kwargs["timeout"])
            return invoke(command, *args, **kwargs)

        with mock.patch.object(handoff_transport.subprocess, "run", side_effect=unavailable):
            timed_out = self.observe_manual_registration()
        self.assertEqual((timed_out.state, timed_out.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(set(timed_out.native_receipt_ids), expected)
        original = capture.result_paths[0]
        for path in (original, original + ".session.json"):
            (self.repo / path).unlink()
        missing = self.observe_manual_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(set(missing.native_receipt_ids), expected)


if __name__ == "__main__":
    unittest.main()
