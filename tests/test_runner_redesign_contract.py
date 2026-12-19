"""R1 controls for the cutover. Exercise current behavior in disposable projects."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests import test_m242_runner_plan as plans
from tools.document_contract import check_document_contract

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "task-governance-tool" / "scripts"))
try:
    from task_governance_tool import verification_runner_service as runner
    from task_governance_tool.delegated_verification import _preparation_refusal
    from task_governance_tool.delegated_verification_repository import Progress, WorkerReviewGrant
    from task_governance_tool.reviews import (
        first_review_gate_error, read_review_evidence, read_review_target_authority_basis,
    )
    from task_governance_tool.storage import connect_initialized_readonly
    from task_governance_tool.verification_runner_repository import read_generation_manifest
    from task_governance_tool.verification_procedure import (
        approve_verification_procedure, decode_verification_procedure_input,
    )
    from task_governance_tool.verification_runner_selection import _terminal_runner_mode
finally:
    sys.path.pop(0)


def decision_rows(header):
    spec = (ROOT / "docs/runner-execution-specification.md").read_text(encoding="utf-8")
    table = spec.split(header, 1)[1].split("\n\n", 1)[0]
    return [tuple(cell.strip() for cell in line.strip("|").split("|"))
            for line in table.splitlines()[2:]]


class RunnerRedesignContractTests(unittest.TestCase):
    def test_authority_and_references(self):
        result = check_document_contract(ROOT)
        self.assertTrue(result.ok, result.issues)

    def test_valid_originals_can_exceed_the_combined_count_or_byte_limit(self):
        from tests.test_review_answer_failures import encode, envelope, findings
        from task_governance_tool.review_answer_transport import (
            LIMIT, decode_collected_submission, frame_collected_submission,
        )
        from task_governance_tool.review_results import ReviewResultInputError

        # Keep the finding count fixed when varying the UTF-8 payload size.
        for left, width, overflow in ((32, 490, None), (33, 0, "count"), (32, 500, "bytes")):
            with self.subTest(overflow=overflow):
                answers = [findings(left), findings(32)]
                for group in answers:
                    for item in group:
                        item["summary"] += "文" * width
                batch = envelope(*(dict(findings=group) for group in answers))
                originals = tuple(
                    decode_collected_submission(encode(dict(batch, items=[item]))).items[0]
                    for item in batch["items"]
                )
                self.assertEqual(len(encode(batch)) > LIMIT, overflow == "bytes")
                if overflow is None:
                    framed = frame_collected_submission(batch["preparation_id"], originals)
                    self.assertEqual(json.loads(framed), batch)
                else:
                    with self.assertRaises(ReviewResultInputError) as caught:
                        frame_collected_submission(batch["preparation_id"], originals)
                    self.assertEqual(caught.exception.code, "capacity_exceeded")
                    self.assertEqual(caught.exception.field, "findings" if overflow == "count" else None)

    def test_new_target_decisions_against_physical_plan_controls(self):
        # The last two columns are acceptance vectors for the future selector.
        # The first route is observed today, before any migration or reapproval.
        exact = plans.entry_payload()
        stale = plans.entry_payload(contract_revision=plans.CONTRACT_REVISION + 1)
        cases = (
            ("Unknown", dict(entries=[exact, stale]), "plan_ambiguous", "Hold", "Hold"),
            ("Inactive", dict(trusted_local=False), "disabled", "Receipt", "Hold"),
            # A procedure-only edit still matches the old physical basis.
            # The separate step comparison below rejects execution.
            ("Invalidated", dict(entries=[exact]), "runner", "Hold", "Hold"),
            ("Stale", dict(entries=[stale]), "plan_basis_mismatch", "Hold", "Hold"),
            ("Legacy", dict(entries=[exact]), "runner", "Hold", "Hold"),
            ("Absent", dict(entries=[]), "no_match", "Receipt", "Hold"),
            ("Initial", dict(entries=[]), "no_match", "Receipt", "Bind and run"),
            ("Selected", dict(entries=[exact]), "runner", "Run", "Run"),
        )
        rows = decision_rows("| Case | Condition | Manual | Automatic |")
        self.assertEqual([(case, manual, auto) for case, _, manual, auto in rows],
                         [(name, manual, auto) for name, _, _, manual, auto in cases])
        for name, inputs, expected, _, _ in cases:
            with self.subTest(case=name):
                source = plans.source_from_value(plans.plan_payload(**inputs))
                try:
                    state = plans.resolve(source).plan_state
                except plans.VerificationRunnerPlanError as exc:
                    state = exc.code
                self.assertEqual(state, expected)

    def test_unknown_verdict_cannot_release_review_but_cleanup_can_allow_a_fresh_request(self):
        # Current dispatch consumes only the original attempt's evidence.
        for status in ("pending", "cleanup_only"):
            with self.subTest(status=status):
                observed = runner.DelegatedRunnerObservation(status, "runner_state_invalid")
                self.assertEqual(_preparation_refusal(None, None, observed, check_branch=False),
                                 "verification_unknown")

        # Acceptance cases for both future entries, with that verdict still unknown.
        rows = decision_rows("| Old execution right | Process | Cleanup | Downstream effects | Fresh request |")
        self.assertCountEqual(rows, [
            ("Expired", "Never started", "Unnecessary", "Unissued", "Select"),
            ("Expired", "Stopped", "Complete", "Settled", "Select"),
            ("Expired", "Stopped", "Complete", "Only notification receipt unknown", "Select"),
            ("Unconfirmed", "Never started", "Unnecessary", "Unissued", "Hold"),
            ("Expired", "Launch unknown", "Complete", "Unissued", "Hold"),
            ("Expired", "Exit unknown", "Complete", "Unissued", "Hold"),
            ("Expired", "Stopped", "Unconfirmed", "Unissued", "Hold"),
            ("Expired", "Stopped", "Complete",
             "Review send, registration, publication or completion unresolved", "Hold"),
        ])

    def test_five_steps_need_identical_approval_and_plan_content_today(self):
        steps = [plans.step_payload_v2(step_id=f"check{i}") for i in range(5)]
        draft = dict(version=2, steps=steps)
        approval = approve_verification_procedure(
            dict(kind="inline", draft=draft), repo=ROOT, verification="Run all checks",
        )
        approved_bytes = approval.draft_bytes()
        self.assertEqual(json.loads(approved_bytes), draft)
        plan = plans.decoded_plan(version=2, entries=[])
        basis = plans.plan_basis()
        initial = plans.authoring_module.append_approved_task_entry(
            plan, basis=basis, draft=approval.draft,
        )
        existing = plans.decode_verification_runner_plan(initial)
        self.assertEqual(existing.entries[0].steps, approval.draft.steps)
        with self.assertRaises(plans.VerificationRunnerPlanError) as refused:
            plans.authoring_module.append_approved_task_entry(
                existing, basis=basis, draft=approval.draft,
            )
        self.assertEqual(refused.exception.code, "invalid_argument")
        changed = [*steps[:-1], dict(steps[-1], argv=["changed"])]
        new_approval = approve_verification_procedure(
            dict(kind="inline", draft=dict(version=2, steps=changed)),
            repo=ROOT, verification="Run all checks",
        )
        with patch.object(runner, "_read_approved_runner_procedure", return_value=new_approval):
            with self.assertRaises(runner.VerificationRunnerServiceError) as mismatch:
                runner._require_procedure_plan_match(None, None, None, existing.entries[0])
            self.assertEqual(mismatch.exception.code, "plan_procedure_mismatch")
            replacement = new_approval.draft
            updated = plans.replace_verification_runner_plan(existing, basis=basis, draft=replacement)
            runner._require_procedure_plan_match(None, None, None, updated.plan.entries[0])
        self.assertNotEqual(updated.plan.entries[0].steps, approval.draft.steps)
        self.assertEqual(approval.draft_bytes(), approved_bytes)
        self.assertEqual(updated.plan.entries[0].steps, replacement.steps)
        self.assertEqual(existing.entries[0].steps, approval.draft.steps)

    def test_basis_change_and_detach_have_distinct_new_request_outcomes(self):
        plan = plans.decoded_plan()
        original = plans.source_from_value(plans.plan_payload())
        detached = plans.detach_verification_runner_plan(plan, task_id=plans.TASK_ID)
        for change in (dict(contract_revision=plans.CONTRACT_REVISION + 1),
                       dict(verification_criterion_digest="sha256:" + "c" * 64)):
            with self.subTest(change=change):
                with self.assertRaises(plans.VerificationRunnerPlanError) as stale:
                    plans.resolve(original, **change)
                self.assertEqual(stale.exception.code, "plan_basis_mismatch")
                cleared = plans.resolve(plans.source_from_raw(detached.candidate_bytes), **change)
                self.assertEqual(cleared.plan_state, "no_match")
                rebound = plans.rebind_verification_runner_plan(plan, basis=plans.plan_basis(**change))
                selected = plans.resolve(plans.source_from_raw(rebound.candidate_bytes), **change)
                self.assertEqual(selected.route, "runner")

    def test_current_document_limit_can_reject_a_valid_full_size_draft(self):
        args = ["a" * 4096] * 15 + [""]
        draft = dict(version=2, steps=[plans.step_payload_v2(argv=args)])
        encode = plans.canonical_json_bytes
        args[-1] = "b" * (65_536 - len(encode(draft)))
        self.assertEqual(len(encode(draft)), 65_536)
        self.assertEqual(plans.decode_runner_plan_draft(encode(draft)).steps[0].argv, tuple(args))
        criteria = [f"sha256:{i:064x}" for i in range(64)]
        for document in (dict(kind="inline", draft=draft),
                         dict(version=1, criteria=criteria[:1], draft=draft),
                         dict(version=1, criteria=criteria, draft=draft)):
            raw = encode(document)
            with self.subTest(size=len(raw)):
                self.assertGreater(len(raw), 65_536)
                self.assertLessEqual(len(raw), 262_144)
                with self.assertRaises(plans.TaskValidationError) as rejected:
                    decode_verification_procedure_input(raw)
                self.assertEqual(rejected.exception.code, "invalid_argument")

    def test_readable_legacy_entry_must_pass_draft_privacy_before_import(self):
        literal = "api_key=PLAN_READER_LITERAL"
        entry = plans.entry_payload(steps=[plans.step_payload(argv=[literal])])
        source = plans.source_from_value(plans.plan_payload(entries=[entry]))
        selected = plans.resolve(source)
        self.assertEqual(selected.route, "runner")
        draft = dict(version=1, steps=[step.physical_value(1) for step in selected.steps])
        with self.assertRaises(plans.TaskValidationError) as rejected:
            approve_verification_procedure(dict(kind="inline", draft=draft),
                                           repo=ROOT, verification="Run all checks")
        self.assertEqual(rejected.exception.code, "privacy_rejected")
        self.assertNotIn(literal, str(rejected.exception))

    def test_selected_identity_survives_an_unrelated_edit_and_an_identical_rebind(self):
        original = plans.entry_payload()
        other = plans.entry_payload(task_id=plans.OTHER_TASK_ID)
        before = plans.resolve(plans.source_from_value(plans.plan_payload()))
        after = plans.resolve(plans.source_from_value(plans.plan_payload(entries=[original, other])))
        self.assertEqual(before.selected_entry_digest, after.selected_entry_digest)
        self.assertNotEqual(before.plan_semantic_digest, after.plan_semantic_digest)
        detached = plans.detach_verification_runner_plan(plans.decoded_plan(), task_id=plans.TASK_ID)
        self.assertEqual(plans.resolve(plans.source_from_raw(detached.candidate_bytes)).plan_state,
                         "no_match")
        rebound = plans.replace_verification_runner_plan(
            detached.plan, basis=plans.plan_basis(), draft=plans.decode_runner_plan_draft(plans.draft_bytes()),
        )
        # Identical bytes alone cannot fence a request made before detach.
        restored = plans.resolve(plans.source_from_raw(rebound.candidate_bytes))
        self.assertEqual(before.selected_entry_digest, restored.selected_entry_digest)

    def test_manual_exception_and_runner_pass_have_disjoint_evidence(self):
        resolution = SimpleNamespace(step_count=2)
        complete = dict(route="runner", launch_state="launched", outcome="pass", reason=None,
                        complete_plan=1, total_step_count=2, completed_step_count=2,
                        failed_step_ordinal=None)
        fallback = dict(complete, route="m21_fallback", launch_state="no_launch",
                        outcome="blocked_prelaunch", complete_plan=0, completed_step_count=0)
        for reason in ("runtime_unavailable", "process_setup_failed"):
            observation = dict(fallback, reason=reason)
            self.assertEqual(_terminal_runner_mode(resolution, SimpleNamespace(**observation)),
                             "m21_fallback")
            observation["launch_state"] = "launched"
            self.assertEqual(_terminal_runner_mode(resolution, SimpleNamespace(**observation)),
                             "blocking")
        self.assertEqual(_terminal_runner_mode(resolution, SimpleNamespace(**complete)),
                         "runner_observation")
        for change in (dict(completed_step_count=1), dict(complete_plan=0),
                       dict(outcome="fail"), dict(outcome="timeout"), dict(reason="cpu_limit"),
                       dict(launch_state="unknown"), dict(failed_step_ordinal=1)):
            with self.subTest(change=change):
                observation = SimpleNamespace(**dict(complete, **change))
                self.assertEqual(_terminal_runner_mode(resolution, observation), "blocking")


class ReviewGateComparisonTests(unittest.TestCase):
    def setUp(self):
        from tests import test_review_evidence as review
        from tests.registration_output_support import registration_task
        from tests.test_m242_runner_git import git

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.db = root / "repo", root / "state" / "test.sqlite"
        self.base = review.init_git_repo(self.repo)
        (self.repo / "check.py").write_text("pass\n", encoding="utf-8")
        git(self.repo, "add", "check.py")
        review.init_db(self.db, self.repo)
        added = self.command(
            "task", "add", "--title", "Review fixture", "--status", "in_progress",
            "--review-tier", "2", "--verification", "Run check.py",
            "--contract-scope", "Check the fixture", "--contract-acceptance", "Checks pass",
        )
        self.task_id = registration_task(added)["task_id"]
        self.record_procedure("initial")
        self.target = review.database_target(self.db, self.repo)
        self.snapshot = review.internal_git_snapshot_target(self.db, self.repo, self.task_id)

    def command(self, *args):
        from tests import test_review_evidence as review

        result = review.run_taskgov(*args, "--repo", str(self.repo), "--db", str(self.db), "--json")
        self.assertEqual(result.returncode, 0, result.stdout)
        return review.payload(result)

    def record_procedure(self, step_id):
        step = plans.step_payload_v2(step_id=step_id, entrypoint="check.py", argv=[])
        body = plans.canonical_json_bytes(dict(kind="inline", draft=dict(version=2, steps=[step])))
        with patch.object(sys, "stdin", SimpleNamespace(buffer=BytesIO(body))):
            self.command("task", "edit", self.task_id, "--verification-procedure-from-stdin")

    def check_reviews(self, task, reviewers, *, previous_count=0):
        from tests.test_review_evidence import receipt_add

        for count, reviewer in enumerate((None, *reviewers)):
            if reviewer is not None:
                receipt = receipt_add(self.db, self.repo, self.task_id, reviewer)
                self.assertEqual(receipt.returncode, 0, receipt.stdout)
            with closing(connect_initialized_readonly(self.target)) as db:
                evidence = read_review_evidence(db, self.target.project.project_id, self.task_id)
            self.assertEqual(evidence["target"], {
                key: task["review_target_" + key] for key in ("kind", "value", "generation")
            })
            gate = evidence["gate"]
            self.assertEqual(evidence["counts"]["receipts_current_generation"], count)
            self.assertEqual(evidence["counts"]["receipts_total"], previous_count + count)
            self.assertEqual((gate["review_tier"], gate["required_independent_passes"]), (2, 2))
            self.assertEqual(gate["qualifying_independent_passes"], count)
            self.assertEqual(gate["satisfied"], count == 2)
            error = first_review_gate_error(evidence)
            if count < 2:
                self.assertEqual(error.code, "review_receipts_insufficient")
            else:
                self.assertIsNone(error)

    def test_first_dispatch_precedes_the_two_registered_judgments(self):
        # Model the worker response. Use the actual target binding and registered judgments.
        binding = self.snapshot.preparation_binding
        state = Progress(SimpleNamespace(worker_review=WorkerReviewGrant(), reviewers=2))
        state = state.advance("claim", str(uuid4())).advance("accepted", binding)
        self.assertFalse(state.can_launch_reviews())
        failed = runner.DelegatedRunnerObservation("failed")
        self.assertEqual(_preparation_refusal(self.repo, state, failed, check_branch=False),
                         "verification_failed")
        passed = runner.DelegatedRunnerObservation("passed", preparation_binding=binding)
        self.assertIsNone(_preparation_refusal(self.repo, state, passed, check_branch=False))
        ready = state.advance("publish", binding).advance("ready", "tg_review_preparation_" + "1" * 16)
        self.assertEqual(ready.review_results, ())
        self.assertTrue(ready.can_launch_reviews())
        answered = ready.advance("review_results", Progress.encode_results(("ok", "ok")))
        self.assertFalse(answered.can_launch_reviews())
        self.check_reviews(self.snapshot.task, ("first", "second"))

    def publish_snapshot(self, reviewers=("first", "second")):
        from tests import test_review_evidence as review
        from task_governance_tool import review_finalization_git as publication

        original = self.snapshot.task
        self.check_reviews(original, reviewers)
        self.branch = publication.branch(self.repo)
        self.revision = review.commit_staged(self.repo)
        self.published_status = review.git_status(self.repo)
        return original

    def capture_commit(self, previous, reviewers=("third", "fourth"), *, previous_count=2):
        from tests import test_review_evidence as review
        from task_governance_tool import review_finalization_git as publication
        from task_governance_tool.verification_runner_git import observe_commit_runner_target

        publication.require_recorded_publication(
            self.repo, revision=self.revision, base=self.base, expected_branch=self.branch,
            fingerprint=self.snapshot.task["review_target_value"],
        )
        observed = observe_commit_runner_target(self.repo, self.revision)
        self.assertEqual(observed.artifact.target_value, self.revision)
        fresh = self.command("review", "target", "set", self.task_id,
                             "--kind", "git_commit", "--revision", self.revision)["data"]["task"]
        self.assertEqual(fresh["review_target_kind"], "git_commit")
        self.assertEqual(fresh["review_target_value"], self.revision)
        self.check_capture(previous, fresh)
        self.check_reviews(fresh, reviewers, previous_count=previous_count)
        self.assertEqual(review.git_status(self.repo), self.published_status)
        return fresh

    def check_capture(self, previous, fresh):
        from task_governance_tool.evidence_repository import read_manifest_subject_reference

        self.assertEqual(fresh["review_target_generation"], previous["review_target_generation"] + 1)
        with closing(connect_initialized_readonly(self.target)) as db:
            authority = read_review_target_authority_basis(db, self.target.project, self.task_id)
            key = (db, self.target.project.project_id, self.task_id)
            manifest = read_generation_manifest(
                *key, fresh["review_target_generation"],
            )
            self.assertEqual(manifest.row["authority_snapshot_id"], authority.authority_snapshot_id)
            for field in ("kind", "value", "base_revision"):
                self.assertEqual(manifest.row["target_" + field], fresh["review_target_" + field])
            if fresh["review_target_kind"] != "git_snapshot":
                self.assertIsNone(read_manifest_subject_reference(db, manifest.row))
            if previous["review_target_kind"]:
                prior = read_generation_manifest(*key, previous["review_target_generation"])
                self.assertNotEqual(prior.row["artifact_manifest_id"], manifest.row["artifact_manifest_id"])
            return manifest.row["state"]

    def compare_direct_captures(self, kind, revision, state):
        from tests import test_review_evidence as review

        # No Task publication. The staged file must never supply the target.
        status = review.git_status(self.repo)
        self.assertIn("check.py", status)
        previous = self.snapshot.task
        for count, reviewers in ((0, ("first", "second")), (2, ("third", "fourth"))):
            current = self.command("review", "target", "set", self.task_id,
                                   "--kind", kind, "--revision", revision)["data"]["task"]
            self.assertEqual(current["review_target_kind"], kind)
            self.assertEqual(current["review_target_value"], revision)
            self.assertEqual(current["review_target_base_revision"], "")
            self.assertEqual(self.check_capture(previous, current), state)
            self.check_reviews(current, reviewers, previous_count=count)
            self.assertEqual(review.git_status(self.repo), status)
            previous = current

    def test_direct_commit_needs_no_task_publication(self):
        self.compare_direct_captures("git_commit", self.base, "complete_git")

    def test_direct_external_revision_remains_opaque(self):
        self.compare_direct_captures("external_revision", "release-reviewed", "opaque_target")

    def test_direct_diff_fingerprint_remains_opaque(self):
        from tests.test_review_evidence import FINGERPRINT_A

        self.compare_direct_captures("diff_fingerprint", FINGERPRINT_A, "opaque_target")

    def recapture_staged(self, previous):
        from tests import test_review_evidence as review

        status = review.git_status(self.repo)
        fresh = review.internal_git_snapshot_target(self.db, self.repo, self.task_id).task
        for key in ("review_target_kind", "review_target_value", "review_target_base_revision"):
            self.assertEqual(fresh[key], self.snapshot.task[key])
        self.check_capture(previous, fresh)
        self.assertEqual(review.git_status(self.repo), status)
        return fresh

    def check_invalidation(self, captured, *, contract_revision, edits=1):
        shown = self.command("task", "show", self.task_id)["data"]
        self.assertEqual(shown["contract"]["revision"], contract_revision)
        cleared = shown["task"]
        generation = captured["review_target_generation"]
        self.assertEqual(cleared["review_target_generation"], generation + edits)
        self.assertEqual((cleared["review_target_kind"], cleared["review_target_value"]), ("", ""))
        self.assertEqual(shown["review_evidence"]["gate"]["qualifying_independent_passes"], 0)
        self.assertFalse(shown["verification_evidence"]["gate"]["satisfied"])
        with closing(connect_initialized_readonly(self.target)) as db:
            key = (db, self.target.project.project_id, self.task_id)
            for empty in range(generation + 1, generation + edits + 1):
                self.assertIsNone(read_generation_manifest(*key, empty))
            manifest = read_generation_manifest(*key, generation)
            self.assertEqual(manifest.row["target_value"], captured["review_target_value"])
        return cleared

    def test_published_revision_is_addressable_without_carrying_old_passes_forward(self):
        from tests import test_review_evidence as review
        from tests.test_m242_runner_git import git

        # Exercise the current publication and commit readers. Automatic
        # preparation of this subjectless target is a cutover comparison.
        original = self.publish_snapshot()
        (self.repo / "unrelated.py").write_text("pass\n", encoding="utf-8")
        git(self.repo, "add", "unrelated.py")
        self.published_status = review.git_status(self.repo)
        self.capture_commit(original)

    def test_published_commit_across_a_generation_with_zero_registrations(self):
        # Compare the evidence left by a second withdrawal. Admission runs at cutover.
        unreviewed = self.capture_commit(self.publish_snapshot(), reviewers=())
        self.capture_commit(unreviewed)

    def test_manual_publication_before_any_registration_needs_fresh_judgments(self):
        # Current readers prove publication independently of the review inventory.
        # The installed finalizer control covers rejection of the original batch.
        published = self.publish_snapshot(reviewers=())
        self.check_reviews(published, ())
        self.capture_commit(published, previous_count=0)

    def compare_reacquisition(self, reviewers):
        # Compare durable observations only. A count of zero does not settle
        # an issued registration or authorize termination of the request.
        original = self.snapshot.task
        self.check_reviews(original, reviewers)
        before = self.command("task", "show", self.task_id)["data"]
        self.command("task", "edit", self.task_id, "--status", "blocked",
                     "--blocked-reason", "Review registration interrupted")
        self.command("task", "edit", self.task_id, "--status", "in_progress")
        after = self.command("task", "show", self.task_id)["data"]
        old, new = (data["task"]["ownership"] for data in (before, after))
        self.assertGreater(new["generation"], old["generation"])
        for field in ("owner_session_id", "execution_id"):
            self.assertIsNotNone(old[field])
            self.assertEqual(new[field], old[field])
        for field in ("kind", "value", "base_revision", "generation"):
            key = "review_target_" + field
            self.assertEqual(after["task"][key], original[key])
        receipts = before["review_evidence"]["current_receipts"]
        self.assertEqual(len(receipts), len(reviewers))
        self.assertEqual(after["review_evidence"]["current_receipts"], receipts)
        self.check_reviews(self.recapture_staged(original), ("third", "fourth"),
                           previous_count=len(reviewers))

    def test_ownership_change_before_registration_leaves_no_judgments(self):
        self.compare_reacquisition(())

    def test_ownership_change_after_registration_keeps_the_original_receipts(self):
        self.compare_reacquisition(("first", "second"))

    def test_procedure_change_consumes_a_number_without_capturing_a_target(self):
        published = self.publish_snapshot()
        self.record_procedure("revised")
        self.capture_commit(self.check_invalidation(published, contract_revision=1))

    def test_repeated_edits_leave_the_same_last_capture(self):
        published = self.publish_snapshot()
        self.command("task", "edit", self.task_id, "--verification", "Run the revised check")
        self.check_invalidation(published, contract_revision=1)
        self.record_procedure("replacement")
        self.capture_commit(self.check_invalidation(published, contract_revision=1, edits=2))

    def revise_contract(self):
        self.command(
            "task", "edit", self.task_id, "--contract-scope", "Revised fixture scope",
            "--contract-acceptance", "Checks pass", "--contract-authority-ref",
            f"user_instruction:{self.task_id}:2", "--contract-change-reason", "Revised scope",
        )

    def test_contract_revision_after_an_unreviewed_capture_preserves_the_commit(self):
        unreviewed = self.capture_commit(self.publish_snapshot(), reviewers=())
        self.revise_contract()
        self.capture_commit(self.check_invalidation(unreviewed, contract_revision=2))

    def test_staged_registration_and_last_capture_survive_separate_invalidations(self):
        original = self.snapshot.task
        self.check_reviews(original, ("first", "second"))
        self.record_procedure("revised")
        cleared = self.check_invalidation(original, contract_revision=1)
        unreviewed = self.recapture_staged(cleared)
        self.check_reviews(unreviewed, (), previous_count=2)
        self.revise_contract()
        self.record_procedure("replacement")
        cleared = self.check_invalidation(unreviewed, contract_revision=2, edits=2)
        fresh = self.recapture_staged(cleared)
        self.check_reviews(fresh, ("third", "fourth"), previous_count=2)

    def test_registered_staged_snapshot_after_repeated_edits_needs_new_judgments(self):
        original = self.snapshot.task
        self.check_reviews(original, ("first", "second"))
        self.record_procedure("revised")
        self.revise_contract()
        cleared = self.check_invalidation(original, contract_revision=2, edits=2)
        self.check_reviews(self.recapture_staged(cleared), ("third", "fourth"), previous_count=2)

    def test_complete_batch_cannot_follow_a_procedure_edit_to_the_same_staged_work(self):
        from tests import test_review_evidence as review
        from tests.test_review_results import document, encode, receipt
        from task_governance_tool.review_results import decode_review_results

        original = self.snapshot.task
        answers = document(self.task_id, receipts=[receipt("first"), receipt("second")])
        answers["review_target"] = {
            key: original["review_target_" + key]
            for key in ("kind", "value", "base_revision", "generation")
        }
        body = encode(answers)
        self.assertEqual(len(decode_review_results(body)["receipts"]), 2)

        def require_rejection(code):
            with patch.object(sys, "stdin", SimpleNamespace(buffer=BytesIO(body))):
                result = review.run_taskgov("review", "result", "add", self.task_id,
                                            "--repo", str(self.repo), "--db", str(self.db), "--json")
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertEqual(review.payload(result)["errors"][0]["code"], code)
            self.assertEqual(review.payload(result)["data"]["receipts"], [])

        self.record_procedure("revised")
        cleared = self.check_invalidation(original, contract_revision=1)
        require_rejection("review_target_required")
        fresh = self.recapture_staged(cleared)
        require_rejection("review_target_mismatch")
        self.check_reviews(fresh, ("third", "fourth"))
