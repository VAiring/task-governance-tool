"""Run the isolated candidate through the service and the existing completion reader."""

from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock, patch

from tests.runner_execution_support import RunnerExecutionCase
from tests.test_m242_runner_git import git
from tests.test_runner_procedure_input import draft, step
from task_governance_tool import verification_runner_service as runner
from task_governance_tool import verification_runner_process as process
from task_governance_tool.runner_execution import ExecutionAdmission
from task_governance_tool.runner_execution_choice import Operation
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool.task_values import TaskValidationError
from task_governance_tool.verification_procedure import ResolvedProcedure
from task_governance_tool.verification_runner import RUNNER_POSIX_POLICY_DIGESTS
from task_governance_tool.verification_runner_repository import (
    ProcedureResolution, read_current_verification_runner_gate_snapshot,
)
from task_governance_tool.verification_runner_runtime import VerificationRunnerRuntimeError


def procedure(count):
    return ResolvedProcedure(draft(steps=[step(
        entrypoint="focused.py", step_id=f"step{ordinal}", argv=["", "literal"],
    ) for ordinal in range(1, count + 1)]))


class RunnerExecutionTests(RunnerExecutionCase):
    def setUp(self):
        super().setUp()
        self.phases = []
        self.link = Mock()
        self.resolve = Mock()
        self.admission = ExecutionAdmission(
            automatic=False, require_right=self.authorize,
            link_attempt=self.link, resolve_attempt=self.resolve,
            deployment_matches=lambda root, identity: root == self.skill,
            review=Operation("unavailable", "connection_missing", "inspect_connection"),
        )

    def authorize(self, db, phase):
        self.phases.append(phase)
        if phase == "capture":
            self.assertTrue(db.in_transaction)
        return True

    def capture(self, **kw):
        return runner.set_review_target_with_optional_runner(
            self.target, self.task, caller=self.caller, admission=self.admission,
            kind=kw.pop("kind", "git_snapshot"), **kw,
        )

    def reserve(self, **kw):
        return runner.reserve_runner_execution(
            self.target, self.task, caller=self.caller, admission=self.admission, **kw)

    def task_row(self):
        with closing(connect_existing(self.db)) as db:
            return runner.read_internal_task(db, *self.key)

    def select(self):
        return runner.select_current_verification_runner_basis(self.target, task=self.task_row())

    def graph(self):
        with closing(connect_existing(self.db)) as db:
            return read_current_verification_runner_gate_snapshot(db, project_id=self.key[0], task_id=self.task)

    def test_manual_pass_survives_permission_only_edits_but_not_policy_drift(self):
        self.approve(selected=True)
        with patch.object(runner, "observe_fixed_package_runtime", wraps=runner.observe_fixed_package_runtime) as runtime:
            result = self.capture()
            self.assertEqual(result.verification_route, "runner_pass")
            runtime.assert_called_once()
        self.assertEqual(result.guidance["reason"], "connection_missing")
        graph = self.graph()
        self.assertIsInstance(graph["resolution"], ProcedureResolution)
        self.assertIsNone(graph["resolution"].runtime_digest)
        self.assertEqual(graph["resolution"].procedure_digest, self.state().digest)
        self.assertEqual(result.facts.cleanup, "complete")
        self.assertTrue(result.facts.terminal_saved)
        with patch.object(runner, "observe_fixed_package_runtime", side_effect=AssertionError):
            for edit in (self.detach, lambda: self.approve(selected=True),
                         lambda: self.grant(False), lambda: self.grant(True)):
                edit()
                gate = self.select()
                self.assertEqual(gate.mode, "runner_observation")
                self.assertEqual(gate.verification_runner_observation_id,
                                 graph["observation"].verification_runner_observation_id)
            with patch("task_governance_tool.verification_runner_selection.current_runner_policy_digest",
                       return_value="sha256:" + "0" * 64):
                self.assertEqual(self.select().mode, "stale")

    def test_initial_choice_is_manual_receipt_until_authenticated_capture(self):
        self.approve()
        initial = self.state()
        self.assertEqual(self.capture().verification_route, "receipt_required")
        self.assertEqual(self.state(), initial)
        self.admission = replace(self.admission, automatic=True)
        reserved = self.reserve()
        self.assertEqual(self.state(), initial)
        previous = self.task_row()
        self.link.side_effect = RuntimeError("intent fault")
        with self.assertRaises(RuntimeError):
            self.capture(reservation=reserved)
        self.assertEqual(self.task_row(), previous)
        self.assertEqual(self.state(), initial)
        self.link.side_effect = None
        result = self.capture(reservation=reserved)
        self.assertEqual(result.verification_route, "runner_pass")
        self.assertEqual(self.state().revision, initial.revision + 1)
        self.assertEqual(self.state().selection, "selected")
        self.assertEqual(self.graph()["resolution"].binding_digest, self.state().binding_digest())
        self.resolve.assert_called_once()
        with self.assertRaises(runner.VerificationRunnerServiceError):
            self.capture(reservation=reserved)
        self.assertEqual(self.phases.count("launch"), 1)
        self.assertEqual(self.phases.count("result"), 1)

    def test_saved_commit_pass_cannot_continue_automatically_after_grant_change(self):
        self.approve(selected=True)
        self.admission = replace(self.admission, automatic=True, published_commit=self.base)
        target = dict(kind="git_commit", revision=self.base)
        reserved = self.reserve(**target)
        persist = runner._persist_terminal

        def withdraw_after_save(*args, **kwargs):
            persist(*args, **kwargs)
            self.grant(False)

        with patch.object(runner, "_persist_terminal", withdraw_after_save):
            with self.assertRaises(runner.VerificationRunnerServiceError) as error:
                self.capture(reservation=reserved, **target)
        self.assertTrue(error.exception.facts.terminal_saved)
        self.assertEqual(error.exception.guidance["runner"], "off")
        self.assertEqual(error.exception.guidance["review"], "unavailable")
        self.assertEqual(error.exception.guidance["reason"], "authorization_unconfirmed")
        self.resolve.assert_called_once()
        with patch.object(runner, "observe_fixed_package_runtime", side_effect=AssertionError):
            self.assertEqual(self.select().mode, "runner_observation")

    def test_reinstating_identical_permission_or_selection_cannot_authorize_old_offer(self):
        self.approve(selected=True)
        self.admission = replace(self.admission, automatic=True)
        previous = self.task_row()
        reserved = self.reserve()
        self.grant(False)
        self.grant(True)
        with self.assertRaises(runner.VerificationRunnerServiceError):
            self.capture(reservation=reserved)
        reserved = self.reserve()
        self.detach()
        self.approve(selected=True)
        with self.assertRaises(runner.VerificationRunnerServiceError):
            self.capture(reservation=reserved)
        self.assertEqual(self.task_row(), previous)
        self.link.assert_not_called()

    def test_records_only_and_opaque_targets_never_start_a_runner(self):
        self.approve(selected=True)
        before = self.task_row()
        with self.assertRaises(runner.VerificationRunnerServiceError) as error:
            self.capture(allow_runner=False)
        self.assertEqual(error.exception.code, "runner_execution_requires_authorization")
        self.assertEqual(self.task_row(), before)
        for kind, revision in (("external_revision", "rev-1"), ("diff_fingerprint", "sha256:" + "1" * 64)):
            self.assertEqual(self.capture(kind=kind, revision=revision).verification_route, "receipt_required")
        self.link.assert_not_called()

    def test_manual_unsupported_tree_only_falls_back_after_selection_and_material_checks(self):
        self.approve(selected=True)
        # A symlink is valid for ordinary capture but cannot be materialized by Runner.
        blob = git(self.repo, "hash-object", "-w", "--stdin", input_bytes=b"focused.py").stdout.decode().strip()
        git(self.repo, "update-index", "--add", "--cacheinfo", "120000", blob, "link")
        before = self.task_row()
        self.admission = replace(self.admission, automatic=True)
        with self.assertRaises(runner.VerificationRunnerServiceError) as refused:
            self.reserve()
        self.assertEqual(refused.exception.code, "target_unsupported")
        self.admission = replace(self.admission, automatic=False)
        for code in ("target_stale", "target_too_large", "object_drift"):
            with (self.subTest(code=code),
                  patch.object(runner, "observe_staged_runner_target", side_effect=runner.VerificationRunnerGitError(code)),
                  self.assertRaises(runner.VerificationRunnerServiceError) as error):
                self.capture(allow_runner=False)
            self.assertEqual(error.exception.code, code)
        self.assertEqual(self.task_row(), before)
        result = self.capture(allow_runner=False)
        self.assertEqual(result.verification_route, "receipt_required")
        self.assertEqual(result.guidance["reason"], "manual_receipt_required")
        self.assertEqual(self.task_row()["review_target_runner_basis_version"], 0)
        self.link.assert_not_called()
        self.resolve.assert_not_called()

    def test_ignore_withdrawal_before_observation_cannot_bind_an_initial_procedure(self):
        self.approve()
        self.admission = replace(self.admission, automatic=True)
        reserved = self.reserve()
        before = self.task_row(), self.state()
        observe = runner._observe_runner_launch_inputs

        def withdraw(target):
            (self.repo / ".gitignore").write_text("/.taskgov/\n", encoding="utf-8")
            return observe(target)

        with (patch.object(runner, "_observe_runner_launch_inputs", withdraw),
              patch.object(runner, "_run_intent_under_lock") as launch,
              self.assertRaises(runner.VerificationRunnerServiceError) as error):
            self.capture(reservation=reserved)
        self.assertEqual(error.exception.code, "target_stale")
        self.assertEqual(error.exception.guidance["runner"], "unknown")
        self.assertEqual((self.task_row(), self.state()), before)
        self.link.assert_not_called()
        launch.assert_not_called()

    def test_fresh_grant_checks_do_not_change_the_recorded_identity(self):
        self.approve(selected=True)
        authority = Mock(task={"task_id": self.task})
        choice = runner._candidate_choice(self.target, authority, "git_snapshot", None, self.admission, self.caller)
        self.assertTrue(choice.grant.enabled)
        facts = runner.ExecutionFacts("attempt", grant=choice.grant)
        self.grant(False)
        for expected in ("off", "unknown"):
            with self.subTest(expected=expected):
                if expected == "unknown":
                    self.config.write_bytes(b"{}")
                with self.assertRaises(runner.VerificationRunnerServiceError) as refused:
                    runner._require_effective_grant(self.target, choice, facts)
                self.assertEqual(refused.exception.guidance["runner"], expected)
                self.assertEqual(facts.guidance(choice, self.admission)["runner"], expected)
                self.assertTrue(choice.grant.enabled)

    def test_no_launch_and_approval_only_have_different_completion_evidence(self):
        self.approve(selected=True)
        with patch.object(runner, "observe_fixed_package_runtime",
                          side_effect=VerificationRunnerRuntimeError("runtime_unavailable", "unavailable")):
            result = self.capture()
        self.assertEqual(result.verification_route, "receipt_required")
        self.assertEqual(self.graph()["observation"].reason, "runtime_unavailable")
        self.assertEqual(result.facts.launch, "no_launch")
        self.detach()
        self.assertEqual(self.select().mode, "m21_fallback")

    def test_each_native_creation_requires_current_rights(self):
        self.approve(selected=True, value=procedure(3))
        checks = []

        def withdraw(db, phase):
            if phase == "launch":
                checks.append(phase)
            return len(checks) < 2

        self.admission = replace(self.admission, require_right=withdraw)
        result = self.capture()
        self.assertEqual(len(checks), 2)
        self.assertEqual(result.verification_route, "blocked")
        self.assertEqual(result.facts.launch, "launched")
        self.assertEqual(result.facts.cleanup, "complete")
        self.assertEqual(self.select().mode, "blocking")

    def test_refused_capture_cannot_select_and_replay_is_write_free(self):
        self.approve()
        self.admission = replace(self.admission, automatic=True, require_right=lambda db, phase: phase != "capture")
        reserved = self.reserve()
        before = self.task_row(), self.state()
        with self.assertRaises(TaskValidationError):
            self.capture(reservation=reserved)
        self.assertEqual(before, (self.task_row(), self.state()))
        self.link.assert_not_called()

    def test_lost_terminal_is_not_a_verdict_even_when_cleanup_is_proved(self):
        self.approve(selected=True)
        self.resolve.side_effect = RuntimeError("lost")
        with self.assertRaises(runner.VerificationRunnerServiceError) as error:
            self.capture()
        facts = error.exception.facts
        self.assertEqual((facts.launch, facts.stopped, facts.cleanup), ("launched", True, "complete"))
        self.assertIsNone(facts.terminal_saved)
        self.assertEqual(self.graph()["state"], "pending")
        self.assertIsNone(self.graph()["observation"])
        self.assertEqual(self.select().mode, "stale")

    def timed_capture(self, *, cleanup):
        self.approve(selected=True, value=procedure(3))

        def timed(request):
            auxiliary = None if request.runner_policy_digest in RUNNER_POSIX_POLICY_DIGESTS else 1
            steps = tuple(process.RunnerProcessStepResultV1(
                ordinal=i, outcome=status, reason=None if i == 1 else "timeout", launch_state="launched",
                cpu_time_ms=1, peak_job_memory_bytes=auxiliary, total_process_count=auxiliary,
                runner_policy_digest=request.runner_policy_digest,
            ) for i, status in enumerate(("pass", "timeout"), 1))
            for i in (1, 2):
                yield i
                with process._current_deployment_launch_guard()():
                    pass
            return process._result(request, outcome="timeout", reason="timeout", launch_state="launched",
                                   failed_step_ordinal=2, duration_ms=1800000, steps=steps,
                                   process_zero=True, handles_closed=cleanup, raw_output_discarded=True)

        with patch.object(process, "iter_process_request", timed):
            return self.capture()

    def test_proved_timeout_is_durable_and_cannot_release_reviews(self):
        result = self.timed_capture(cleanup=True)
        self.assertEqual(result.verification_route, "blocked")
        self.assertEqual(result.guidance["timeout"], dict(limit_seconds=1800, completed=(1,), stopped=(2,),
                                                         unstarted=(3,), cleanup="complete"))
        self.assertEqual(result.guidance["review"], "unavailable")
        self.assertEqual(result.guidance["reason"], "execution_timeout")
        self.assertEqual(self.graph()["observation"].outcome, "timeout")
        self.assertEqual(self.select().mode, "blocking")
        self.resolve.assert_called_once()

    def test_timeout_preserves_step_disposition_and_cleanup_unknown(self):
        with self.assertRaises(runner.VerificationRunnerServiceError) as error:
            self.timed_capture(cleanup=False)
        guidance = error.exception.guidance
        self.assertIn("timeout", guidance, repr(error.exception.__cause__))
        self.assertEqual(guidance["timeout"], dict(limit_seconds=1800, completed=(1,), stopped=(2,),
                                                 unstarted=(3,), cleanup="unconfirmed"))
        self.assertEqual(guidance["next_action"], "reconcile_cleanup")
        self.assertEqual(self.graph()["state"], "pending")
        self.resolve.assert_not_called()

    def check_unlaunched_attempt(self, *, automatic, failure, expected_state):
        self.approve(selected=True)
        self.admission = replace(self.admission, automatic=automatic)
        reserved = self.reserve() if automatic else None
        with (
            patch.object(runner, "materialize_runner_target", side_effect=failure),
            patch.object(runner, "run_authorized_steps") as run,
            self.assertRaises(runner.VerificationRunnerServiceError) as error,
        ):
            self.capture(reservation=reserved)
        run.assert_not_called()
        self.resolve.assert_not_called()
        facts = error.exception.facts
        graph = self.graph()
        self.assertEqual(facts.attempt_id, graph["attempt"].verification_runner_attempt_id)
        self.assertEqual((facts.launch, facts.stopped, facts.cleanup), ("no_launch", True, "complete"))
        self.assertIsNone(facts.terminal_saved)
        self.assertEqual(graph["state"], expected_state)
        self.assertIsNone(graph["observation"])
        self.assertNotEqual(error.exception.guidance["next_action"], "reconcile_cleanup")

    def test_manual_git_outage_preserves_pending_intent_and_proved_cleanup(self):
        self.check_unlaunched_attempt(automatic=False, failure=runner.VerificationRunnerGitUnavailable(),
                                      expected_state="pending")

    def test_automatic_material_drift_records_only_proved_cleanup(self):
        self.check_unlaunched_attempt(automatic=True, failure=runner.VerificationRunnerGitError("object_drift"),
                                      expected_state="restart_cleaned")

    def test_prelaunch_basis_failure_keeps_tree_proof_separate_from_persistence(self):
        for tree in ("uncertain", "absent"):
            facts = runner.ExecutionFacts("attempt")
            with (
                self.subTest(tree=tree),
                patch.object(runner, "create_attempt_directories"),
                patch.object(runner, "create_scratch_directories"),
                patch.object(runner, "materialize_runner_target"),
                patch.object(runner, "_basis_is_current", return_value=False),
                patch.object(runner, "cleanup_attempt_tree", return_value=Mock(state=tree)),
                patch.object(runner, "_persist_cleanup_only", side_effect=runner._state_invalid()) as save,
                self.assertRaises(runner.VerificationRunnerServiceError),
            ):
                runner._run_intent_under_lock(self.target, Mock(), Mock(), Mock(),
                                              cancel_requested=lambda: False, facts=facts)
            self.assertEqual((facts.launch, facts.stopped), ("no_launch", True))
            self.assertEqual(facts.cleanup, "complete" if tree == "absent" else "unconfirmed")
            self.assertEqual(save.call_count, int(tree == "absent"))
            self.assertIsNone(facts.terminal_saved)
