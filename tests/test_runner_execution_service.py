"""Run the isolated candidate through the service and the existing completion reader."""

from contextlib import closing, nullcontext
from dataclasses import replace
import unittest
from unittest.mock import Mock, patch

from tests import test_runner_native_candidate as native
from tests.runner_execution_support import RunnerExecutionCase
from tests.test_m242_runner_git import git
from tests.test_runner_procedure_input import draft, inline, step
from task_governance_tool import _verification_runner_win32 as win32
from task_governance_tool import runner_execution as execution
from task_governance_tool import verification_runner_service as runner
from task_governance_tool import verification_runner_process as process
from task_governance_tool.runner_execution import ExecutionAdmission
from task_governance_tool.runner_execution_choice import ExecutionChoice, Operation
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool.task_values import TaskValidationError
from task_governance_tool.tasks import edit_task
from task_governance_tool.verification_procedure import ResolvedProcedure
from task_governance_tool.verification_runner import RUNNER_POSIX_POLICY_DIGESTS
from task_governance_tool.verification_runner_repository import (
    ProcedureResolution, read_current_verification_runner_gate_snapshot, read_verification_runner_generation_locked,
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

    def assert_admission_refusal(self, error, code):
        self.assertEqual(error.code, code)
        self.assertIsNone(error.facts)
        self.assertEqual(error.guidance, dict(
            runner="on", verification="unavailable", review="unavailable", completion="unavailable",
            reason=code, next_action="inspect_required_state",
        ))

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

    def test_saved_commit_and_snapshot_successor_distinguish_failed_reads_from_drift(self):
        import subprocess
        from tests.test_m242_runner_git import commit
        from task_governance_tool import artifact_manifest, git_snapshot
        from task_governance_tool.completion import resolve_git_commit

        def select(revision=None, *, required=True):
            return runner.select_current_verification_runner_basis(
                self.target, task=self.task_row(), completion_revision=revision, require_observed_git=required,
            )

        def unreadable(repo, revision):
            self.assertEqual(revision, saved)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 128, stdout="")):
                return resolve_git_commit(repo, revision)

        self.approve(selected=True)
        for kind in ("git_commit", "git_snapshot"):
            if kind == "git_commit":
                result = self.capture(kind=kind, revision=self.base)
                revision, saved = None, self.base
                readers = (artifact_manifest,)
            else:
                result = self.capture()
                revision = saved = commit(self.repo, "Reviewed target")
                readers = (artifact_manifest, git_snapshot)
            self.assertEqual(result.verification_route, "runner_pass")
            for reader in readers:
                with self.subTest(kind=kind, reader=reader.__name__), patch.object(
                    reader, "resolve_git_commit", side_effect=unreadable,
                ):
                    with self.assertRaises(runner.VerificationRunnerGitUnavailable) as error:
                        select(revision)
                    self.assertFalse(error.exception.malformed)
                    self.assertEqual(select(revision, required=False).mode, "stale")
            self.assertEqual(select(revision).mode, "runner_observation")
            (self.repo / "next.txt").write_text(kind, encoding="utf-8")
            git(self.repo, "add", "next.txt")
            changed = commit(self.repo, "Different target")
            with self.subTest(kind=kind, changed=changed):
                self.assertEqual(select(changed).mode, "stale")
            if kind == "git_commit":
                (self.repo / "focused.py").write_text("print('snapshot')\n", encoding="utf-8")
                git(self.repo, "add", "focused.py")

    def test_saved_commit_pass_cannot_continue_automatically_after_grant_change(self):
        self.approve(selected=True)
        self.admission = replace(self.admission, automatic=True, published_commit=self.base)
        target = dict(kind="git_commit", revision=self.base)
        reserved = self.reserve(**target)
        persist = runner._persist_terminal

        def withdraw_after_save(*args, **kwargs):
            saved = persist(*args, **kwargs)
            self.grant(False)
            return saved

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

        def refused(offer, code):
            with self.assertRaises(runner.VerificationRunnerServiceError) as error:
                self.capture(reservation=offer)
            self.assert_admission_refusal(error.exception, code)

        reserved = self.reserve()
        busy = runner.VerificationRunnerLifecycleError("runner_busy")
        with (
            patch.object(runner, "_prepare_material", return_value=reserved),
            patch.object(runner, "zero_wait_runner_lock", side_effect=busy),
            self.subTest(reason="runner_busy"),
        ):
            refused(reserved, "runner_busy")
        self.grant(False)
        self.grant(True)
        refused(reserved, "target_stale")
        reserved = self.reserve()
        self.detach()
        self.approve(selected=True)
        refused(reserved, "target_stale")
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

    def test_undecided_permission_still_checks_the_staged_snapshot_at_capture(self):
        self.config.unlink()
        before = self.task_row()

        self.admission = replace(self.admission, require_right=self.change_index_at_capture)
        for allow in (True, False):
            with self.subTest(allow_runner=allow), self.assertRaises(runner.VerificationRunnerServiceError) as stale:
                self.capture(allow_runner=allow)
            self.assertEqual(stale.exception.guidance["reason"], "target_stale")
            self.assertEqual(self.task_row(), before)
        self.admission = replace(self.admission, require_right=self.authorize)
        self.assertEqual(self.capture(allow_runner=False).verification_route, "receipt_required")
        self.link.assert_not_called()

    def test_only_a_snapshot_follows_the_current_branch(self):
        def advance(db, phase):
            if phase in ("capture", "launch", "result"):
                # Advance the branch without touching the index or the fixed commit.
                new = git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                          "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "Advance")
                git(self.repo, "update-ref", "HEAD", new.stdout.decode().strip())
            return self.authorize(db, phase)

        self.admission = replace(self.admission, require_right=advance)
        self.grant(False)
        before = self.task_row()
        with self.assertRaises(runner.VerificationRunnerServiceError) as stale:
            self.capture()
        self.assertEqual(stale.exception.guidance["reason"], "target_stale")
        self.assertEqual(self.task_row(), before)
        for kind, value in (("git_commit", self.base), ("external_revision", "rev-1"),
                            ("diff_fingerprint", "sha256:" + "1" * 64)):
            with self.subTest(kind=kind):
                result = self.capture(kind=kind, revision=value, allow_runner=False)
                self.assertEqual(result.verification_route, "receipt_required")
                self.assertEqual(self.task_row()["review_target_value"], value)
        self.link.assert_not_called()

        self.grant(True)
        self.approve(selected=True)
        self.admission = replace(self.admission, automatic=True, published_commit=self.base)
        target = dict(kind="git_commit", revision=self.base)
        reserved = self.reserve(**target)
        self.assertEqual(self.capture(reservation=reserved, **target).verification_route, "runner_pass")
        self.assertEqual(self.task_row()["review_target_value"], self.base)
        self.assertEqual(self.phases[-3:], ["capture", "launch", "result"])
        self.resolve.assert_called_once()

    def test_manual_unsupported_tree_only_falls_back_after_selection_and_material_checks(self):
        self.approve(selected=True)
        # A symlink is valid for ordinary capture but cannot be materialized by Runner.
        blob = git(self.repo, "hash-object", "-w", "--stdin", input_bytes=b"focused.py").stdout.decode().strip()
        git(self.repo, "update-index", "--add", "--cacheinfo", "120000", blob, "link")
        before = self.task_row()
        self.admission = replace(self.admission, automatic=True)
        with self.assertRaises(runner.VerificationRunnerServiceError) as refused:
            self.reserve()
        self.assert_admission_refusal(refused.exception, "target_unsupported")
        self.admission = replace(self.admission, automatic=False)
        with (patch("task_governance_tool.verification_runner_git.TARGET_TOTAL_BYTE_LIMIT", 1),
              self.assertRaises(runner.VerificationRunnerServiceError) as mixed):
            self.capture(allow_runner=False)
        self.assert_admission_refusal(mixed.exception, "target_too_large")
        for code in ("target_stale", "target_too_large", "object_drift"):
            with (self.subTest(code=code),
                  patch.object(runner, "observe_staged_runner_target", side_effect=runner.VerificationRunnerGitError(code)),
                  self.assertRaises(runner.VerificationRunnerServiceError) as error):
                self.capture(allow_runner=False)
            self.assert_admission_refusal(error.exception, code)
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

        def withdraw(target, **options):
            (self.repo / ".gitignore").write_text("/.taskgov/\n", encoding="utf-8")
            return observe(target, **options)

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
        self.grant(False)
        for expected in ("off", "unknown"):
            with self.subTest(expected=expected):
                facts = runner.ExecutionFacts("attempt", grant=choice.grant)
                if expected == "unknown":
                    self.config.write_bytes(b"{}")
                with self.assertRaises(runner.VerificationRunnerServiceError) as refused:
                    runner._require_effective_grant(self.target, choice, facts)
                self.assertEqual(refused.exception.guidance["runner"], expected)
                guidance = facts.guidance(choice, self.admission)
                self.assertEqual(guidance["runner"], expected)
                self.assertEqual(guidance["reason"], "authorization_unconfirmed")
                self.assertEqual(guidance["next_action"], "confirm_execution_right")
                self.assertEqual(facts.authorization_interrupted, expected == "unknown")
                self.assertTrue(choice.grant.enabled)

    def test_no_launch_and_approval_only_have_different_completion_evidence(self):
        self.approve(selected=True)
        for automatic in (False, True):
            self.admission = replace(self.admission, automatic=automatic)
            reserved = self.reserve() if automatic else None
            with (
                self.subTest(automatic=automatic),
                patch.object(runner, "observe_fixed_package_runtime",
                             side_effect=VerificationRunnerRuntimeError("runtime_unavailable", "unavailable")),
                patch.object(runner, "run_authorized_steps") as run,
            ):
                result = self.capture(reservation=reserved)
                run.assert_not_called()
                self.assertEqual(result.verification_route, "receipt_required")
                self.assertEqual(self.graph()["observation"].reason, "runtime_unavailable")
                self.assertEqual(result.facts.launch, "no_launch")
                self.assertEqual(result.guidance["reason"],
                                 "runtime_unavailable" if automatic else "manual_receipt_required")
                self.assertEqual(result.guidance["review"], "unavailable")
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
        self.assertEqual(result.guidance["reason"], "authorization_unconfirmed")
        self.assertEqual(result.guidance["next_action"], "confirm_execution_right")

    def test_rejected_setup_never_bypasses_withdrawal_or_the_execution_right(self):
        self.approve(selected=True)
        for when in ("after_intent", "runtime", "before_ordinal", "save"):
            signal = process.RunnerCancelSignal()

            def check(db, phase):
                if when == "save" and phase == "launch":
                    self.assertTrue(db.in_transaction)
                    return False
                return True

            def fail_runtime(*args):
                if when == "runtime":
                    signal.request()
                raise VerificationRunnerRuntimeError("runtime_unavailable", "unavailable")

            def reject(request):
                if when == "before_ordinal":
                    signal.request()
                return process._prelaunch_rejection(request, "process_setup_failed")
                yield  # The adapter returns without reaching its first ordinal.

            self.link.side_effect = (lambda *_: signal.request()) if when == "after_intent" else None
            self.admission = replace(self.admission, require_right=check, cancel_signal=signal)
            runtime = patch.object(runner, "observe_fixed_package_runtime", side_effect=fail_runtime)
            with (self.subTest(when=when), runtime if when in ("runtime", "after_intent") else nullcontext(),
                  patch.object(process, "iter_process_request", reject)):
                result = self.capture()
                self.assertEqual((result.facts.launch, result.facts.cleanup), ("no_launch", "complete"))
                self.assertEqual(result.verification_route, "blocked")
                self.assertEqual(result.guidance["reason"], "authorization_unconfirmed")
                observation = self.graph()["observation"]
                self.assertEqual(observation.reason, "process_boundary_unproved" if when == "save" else "cancelled")
                self.assertEqual(self.resolve.call_args.args[1], observation)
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

    def test_procedure_edit_before_terminal_save_preserves_target_drift(self):
        self.approve(selected=True)
        store = runner._store_terminal_once

        def retire_target(target, pending, **kwargs):
            self.assertEqual(pending.observation.outcome, "pass")
            with runner.task_effect(target, self.task), closing(connect_existing(self.db)) as db, db:
                edit_task(db, target.project, self.task, caller=self.caller, database_target=target,
                          runner_candidate=True, verification_procedure=inline(draft()))
            return store(target, pending, **kwargs)

        with patch.object(runner, "_store_terminal_once", retire_target):
            with self.assertRaises(runner.VerificationRunnerServiceError) as error:
                self.capture()
        facts = error.exception.facts
        self.assertEqual((facts.launch, facts.stopped, facts.cleanup), ("launched", True, "complete"))
        self.assertIsNone(facts.terminal_saved)
        self.resolve.assert_not_called()
        with closing(connect_existing(self.db)) as db:
            old = read_verification_runner_generation_locked(
                db, project_id=self.key[0], task_id=self.task,
                target_generation=self.link.call_args.args[1].target_generation,
            )
        self.assertEqual(old["state"], "restart_cleaned")
        self.assertIsNone(old["observation"])
        self.assertEqual(error.exception.guidance["reason"], "target_stale")
        self.assertEqual(error.exception.guidance["next_action"], "inspect_saved_target")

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
        self.assertEqual(result.facts.timeout.cleanup, result.facts.cleanup)
        self.assertEqual(result.facts.cleanup, result.guidance["timeout"]["cleanup"])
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
        self.assertEqual(error.exception.facts.timeout.cleanup, error.exception.facts.cleanup)
        self.assertEqual(error.exception.facts.cleanup, guidance["timeout"]["cleanup"])
        self.assertEqual(guidance["next_action"], "reconcile_cleanup")
        self.assertEqual(self.graph()["state"], "pending")
        self.resolve.assert_not_called()

    def test_invalid_deployment_directory_blocks_reservation_and_capture(self):
        self.approve()
        self.admission = replace(self.admission, automatic=True)
        before = self.task_row(), self.state()
        reserved = self.reserve()
        paths = runner.canonical_state_paths(self.skill, repo=self.repo)
        paths.package_deployment_root.write_bytes(b"not a directory")
        for operation in (self.reserve, lambda: self.capture(reservation=reserved)):
            with self.subTest(operation=operation), self.assertRaises(runner.VerificationRunnerServiceError) as held:
                operation()
            self.assertEqual(held.exception.code, "runner_state_invalid")
            self.assertEqual(held.exception.guidance, dict(
                runner="on", verification="unavailable", review="unavailable", completion="unavailable",
                reason="runtime_unavailable", next_action="inspect_required_state",
            ))
        self.assertEqual((self.task_row(), self.state()), before)
        self.link.assert_not_called()

    def check_unlaunched_attempt(self, *, automatic, failure, expected_state, reason, action):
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
        self.assertEqual(error.exception.guidance["reason"], reason)
        self.assertEqual(error.exception.guidance["next_action"], action)
        self.assertNotEqual(action, "reconcile_cleanup")

    def test_manual_git_outage_preserves_pending_intent_and_proved_cleanup(self):
        self.check_unlaunched_attempt(automatic=False, failure=runner.VerificationRunnerGitUnavailable(),
                                      expected_state="pending", reason="target_unavailable",
                                      action="inspect_required_state")

    def test_automatic_material_drift_records_only_proved_cleanup(self):
        self.check_unlaunched_attempt(automatic=True, failure=runner.VerificationRunnerGitError("object_drift"),
                                      expected_state="restart_cleaned", reason="object_drift",
                                      action="inspect_saved_target")


class PrelaunchFailureTests(unittest.TestCase):
    """Exercise an already committed intent without creating a database or a child."""

    def setUp(self):
        def stub(name, **options):
            return self.enterContext(patch.object(runner, name, **options))

        stub("create_attempt_directories")
        stub("create_scratch_directories")
        self.materialize = stub("materialize_runner_target")
        self.basis = stub("_basis_is_current", return_value=True)
        self.cancel = Mock(return_value=False)
        stub("observe_fixed_package_runtime")
        self.build = stub("build_clean_environment")
        self.run_steps = stub("run_authorized_steps", wraps=runner.run_authorized_steps)
        self.cleanup = stub("cleanup_attempt_tree", return_value=Mock(state="absent"))
        self.save = stub("_persist_cleanup_only")
        self.terminal = stub("_persist_terminal")

    def check_failure(self, error_type=runner.VerificationRunnerServiceError, *, cleanup="complete"):
        facts = self.facts = runner.ExecutionFacts("attempt")
        target = Mock(project=Mock(canonical_repo="."))
        paths, intent = Mock(), Mock()
        intent.attempt.verification_runner_attempt_id = facts.attempt_id
        with self.assertRaises(error_type) as error:
            runner._run_intent_under_lock(target, paths, Mock(plan=procedure(1)), intent,
                                          cancel_requested=self.cancel, facts=facts)
        self.run_steps.assert_not_called()
        self.terminal.assert_not_called()
        self.cleanup.assert_called_once_with(paths, facts.attempt_id)
        self.assertEqual((facts.launch, facts.stopped, facts.cleanup), ("no_launch", True, cleanup))
        self.assertIsNone(facts.terminal_saved)
        return error.exception

    def recapture_target(self, kind, fmt, head, *, parent=None):
        from task_governance_tool import verification_runner_git

        artifact = Mock(target_kind=kind, object_format=fmt, target_value=head,
                        target_base_revision=head, comparison_base=parent)
        self.materialize.side_effect = lambda repo, *_: verification_runner_git._recapture_target(
            repo, Mock(artifact=artifact),
        )

    def test_unmerged_record_proves_drift_only_after_confirmed_git_cleanup(self):
        import subprocess
        from pathlib import Path
        from tests.test_m22_artifact_manifests import FakePopen, OID_A
        from task_governance_tool import artifact_manifest
        from task_governance_tool.completion import require_observed_git_reads

        target = Mock(project=Mock(canonical_repo=Path(".")), skill_root=".")
        self.recapture_target("git_snapshot", "sha1", OID_A)

        def index_process(*args, **kwargs):
            process = FakePopen(f"100644 {object_id} 2\tfile\0".encode())
            process.returncode = -9  # Simulate the parser's kill regardless of thread ordering.
            if failure == "wait":
                process.wait = Mock(side_effect=OSError())
            elif failure == "close":
                process.stdout = Mock(wraps=process.stdout)
                process.stdout.close.side_effect = OSError()
            return process

        for object_id, failure, capture, recheck, saved in (
            (OID_A, "wait", "target_unavailable", "target_unavailable", 0),
            (OID_A, "close", "target_unavailable", "target_unavailable", 0),
            ("a" * 64, None, "invalid_review_evidence", "invalid_review_evidence", 0),
            (OID_A, None, "invalid_review_evidence", "target_stale", 1),
        ):
            self.cleanup.reset_mock()
            self.save.reset_mock()
            with (self.subTest(failure=failure, width=len(object_id)), require_observed_git_reads(),
                  patch.object(artifact_manifest, "resolve_git_commit", return_value=OID_A),
                  patch.object(artifact_manifest, "_object_format", return_value="sha1"),
                  patch.object(subprocess, "Popen", side_effect=index_process)):
                with (patch.object(runner, "_read_authority"),
                      patch.object(runner, "_candidate_choice", return_value=None),
                      patch.object(runner, "_observe_runner_git_inputs", return_value=None),
                      self.assertRaises(runner.ExecutionValidationError) as refused):
                    runner.set_review_target_with_optional_runner(
                        target, "tg_task_" + "1" * 16, kind="git_snapshot", admission=Mock(automatic=False),
                    )
                self.check_failure()
                self.assertEqual((refused.exception.guidance["reason"], self.facts.obstruction.reason,
                                  self.save.call_count), (capture, recheck, saved))

    def test_recapture_requires_valid_index_mode_and_id_before_cleanup_only_closure(self):
        import subprocess
        from tests.test_m22_artifact_manifests import FakePopen
        from task_governance_tool import artifact_manifest

        for fmt, width in (("sha1", 40), ("sha256", 64)):
            head, valid, null = "a" * width, "b" * width, "0" * width
            self.recapture_target("git_snapshot", fmt, head)
            for mode, oid, stage, drift in (
                ("999999", valid, 2, False),
                ("040000", valid, 2, False),
                ("100644", null, 0, False),
                ("120000", null, 0, False),
                ("160000", null, 0, False),
                ("040000", null, 0, False),
                ("100644", null, 2, False),
                ("100644", valid, 2, True),
                ("160000", valid, 3, True),
                ("040000", valid, 0, True),
            ):
                self.cleanup.reset_mock()
                self.save.reset_mock()
                path = "dir/" if mode == "040000" else "file"
                record = f"{mode} {oid} {stage}\t{path}\0".encode()
                with (self.subTest(fmt=fmt, mode=mode, stage=stage, null=oid == null),
                      patch.object(artifact_manifest, "resolve_git_commit", return_value=head),
                      patch.object(artifact_manifest, "_object_format", return_value=fmt),
                      patch.object(subprocess, "Popen", return_value=FakePopen(record))):
                    self.check_failure()
                    expected = ("target_stale", 1) if drift else ("invalid_review_evidence", 0)
                    self.assertEqual((self.facts.obstruction.reason, self.save.call_count), expected)

    def test_recapture_does_not_charge_a_wrong_width_id_to_the_path(self):
        import subprocess
        from tests.test_m22_artifact_manifests import FakePopen, OID_A, OID_B, OID_C
        from task_governance_tool import artifact_manifest

        # The extra 24 hex digits used to exhaust the record buffer with
        # 217 index path bytes or 219 tree path bytes, both within 240.
        wrong = b"b" * 64
        for kind, header, lengths in (
            ("git_snapshot", b"100644 " + wrong + b" 0\t", (216, 217, 240)),
            ("git_commit", b"100644 blob " + wrong + b"\t", (218, 219, 240)),
        ):
            self.recapture_target(kind, "sha1", OID_A, parent=OID_B)
            for size in lengths:
                self.cleanup.reset_mock()
                self.save.reset_mock()
                record = header + b"x" * size + b"\0"
                with (self.subTest(kind=kind, path_bytes=size),
                      patch.object(artifact_manifest, "resolve_git_commit", return_value=OID_A),
                      patch.object(artifact_manifest, "_object_format", return_value="sha1"),
                      patch.object(artifact_manifest, "_commit_tree", return_value=(Mock(), OID_C, [OID_B])),
                      patch.object(subprocess, "Popen", return_value=FakePopen(record)) as listing):
                    self.check_failure()
                    listing.assert_called_once()
                    self.assertEqual((self.facts.obstruction.reason, self.save.call_count),
                                     ("invalid_review_evidence", 0))

    def test_recapture_requires_valid_commit_width_before_cleanup_only_closure(self):
        from task_governance_tool import artifact_manifest

        for fmt, width, other in (("sha1", 40, 64), ("sha256", 64, 40)):
            for kind in ("git_snapshot", "git_commit"):
                self.recapture_target(kind, fmt, "a" * width)
                for size, reason, saved in ((other, "invalid_review_evidence", 0), (width, "target_stale", 1)):
                    self.cleanup.reset_mock()
                    self.save.reset_mock()
                    with (self.subTest(fmt=fmt, kind=kind, size=size),
                          patch.object(artifact_manifest, "_object_format", return_value=fmt),
                          patch.object(artifact_manifest, "resolve_git_commit", return_value="b" * size)):
                        self.check_failure()
                        self.assertEqual((self.facts.obstruction.reason, self.save.call_count), (reason, saved))

    def test_basis_drift_keeps_tree_proof_even_if_cleanup_record_fails(self):
        self.basis.return_value = False
        self.save.side_effect = runner._state_invalid()
        self.check_failure()
        self.save.assert_called_once()
        self.assertEqual(self.facts.obstruction, Operation("unavailable", "target_stale", "inspect_saved_target"))

    def test_material_change_survives_unconfirmed_cleanup(self):
        self.cleanup.return_value.state = "uncertain"
        for code in ("target_stale", "object_drift"):
            with self.subTest(code=code):
                self.cleanup.reset_mock()
                self.materialize.side_effect = runner.VerificationRunnerGitError(code)
                self.check_failure(cleanup="unconfirmed")
                self.assertEqual(self.facts.obstruction, Operation("unavailable", code, "inspect_saved_target"))
                self.save.assert_not_called()

    def test_drift_before_saving_a_setup_refusal_does_not_offer_manual_verification(self):
        self.materialize.side_effect = runner.VerificationRunnerGitError("materialization_failed")
        with patch.object(runner, "_physical_basis_matches", return_value=False):
            self.check_failure()
        self.save.assert_called_once()
        self.assertEqual(self.facts.obstruction, Operation("unavailable", "target_stale", "inspect_saved_target"))

    def test_unconfirmed_tree_removal_cannot_close_the_attempt(self):
        self.basis.return_value = False
        self.cleanup.return_value.state = "uncertain"
        self.check_failure(cleanup="unconfirmed")
        self.save.assert_not_called()

    def test_busy_basis_read_removes_the_tree_but_keeps_the_pending_intent(self):
        failure = runner.StorageError("database_busy", "database is busy")
        self.basis.side_effect = failure
        self.assertIs(self.check_failure(runner.StorageError), failure)
        self.save.assert_not_called()
        self.cleanup.reset_mock()
        self.cleanup.return_value.state = "uncertain"
        self.check_failure(cleanup="unconfirmed")
        self.assertEqual(self.facts.obstruction.reason, "database_busy")

    def test_cancellation_check_failure_cannot_generate_a_manual_exception(self):
        self.cancel.side_effect = RuntimeError()
        self.check_failure()
        self.cancel.assert_called_once()
        self.save.assert_not_called()

    def test_environment_build_failure_cannot_generate_a_manual_exception(self):
        self.build.side_effect = RuntimeError()
        self.check_failure()
        self.build.assert_called_once()
        self.save.assert_not_called()

    def unsettled_execution(self, request, *, checks=None, confirm=None):
        """Run the service and real adapter loop with simulated OS resources."""
        self.cleanup.reset_mock()
        target, paths, intent = Mock(project=Mock(canonical_repo=".")), Mock(), Mock()
        intent.attempt.verification_runner_attempt_id = request.attempt_id
        choice = ExecutionChoice("project", "task", "git_snapshot", False, "selected", "run",
                                 None, Mock(enabled=True), None, None)
        facts = runner.ExecutionFacts(request.attempt_id, grant=choice.grant)
        with (patch.object(runner, "RunnerProcessRequestV1", return_value=request),
              patch.object(runner, "_candidate_fence", side_effect=lambda *a, **kw: nullcontext(confirm or Mock())),
              patch.object(runner, "_physical_basis_matches", return_value=True) as later_read,
              patch.object(execution, "require_current_attempt", side_effect=checks),
              self.assertRaises(runner.VerificationRunnerServiceError)):
            runner._run_intent_under_lock(target, paths, Mock(plan=procedure(2)), intent,
                                          cancel_requested=self.cancel, facts=facts)
        later_read.assert_not_called()
        self.terminal.assert_not_called()
        self.save.assert_not_called()
        self.assertIsNone(facts.terminal_saved)
        guidance = facts.guidance(choice, intent.admission)
        self.assertEqual([guidance[key] for key in ("verification", "review", "completion")],
                         ["unavailable"] * 3)
        return facts, guidance

    def test_admission_interruption_cleans_the_tree_without_a_verdict(self):
        for policy, adapter in ((native.WINDOWS, native.windows), (native.POSIX, native.posix)):
            for state in ("absent", "uncertain"):
                with (self.subTest(policy=policy, state=state), native.creation_request(policy) as request,
                      patch.object(adapter, "_admit_request", side_effect=KeyboardInterrupt)):
                    self.cleanup.return_value.state = state
                    authorize = Mock()
                    children = native._track_children(policy)
                    facts, guidance = self.unsettled_execution(request, checks=authorize)
                    authorize.assert_not_called()
                    self.assertFalse(children)
                    self.cleanup.assert_called_once()
                    self.assertEqual((facts.launch, facts.stopped), ("no_launch", True))
                    self.assertEqual(facts.cleanup, "complete" if state == "absent" else "unconfirmed")
                    self.assertEqual(guidance["reason"], "controller_interrupted")
                    self.assertEqual(guidance["next_action"],
                                     "inspect_verification" if state == "absent" else "reconcile_cleanup")

    def test_missing_result_requires_retirement_only_after_releasing_a_step(self):
        def sequence(proceed):
            if proceed:
                yield 1
            raise OSError()

        for proceed in (False, True):
            with (self.subTest(proceed=proceed), native.creation_request(native.POSIX) as request,
                  patch.object(process, "iter_process_request", return_value=sequence(proceed))):
                facts, _ = self.unsettled_execution(request)
                if proceed:
                    self.cleanup.assert_not_called()
                    self.assertEqual((facts.launch, facts.stopped, facts.cleanup), ("unknown", None, "unconfirmed"))
                else:
                    self.cleanup.assert_called_once()
                    self.assertEqual((facts.launch, facts.stopped, facts.cleanup), ("no_launch", True, "complete"))

    def test_interrupted_authorization_retires_the_attempt_without_a_verdict(self):
        self.check_interruption(KeyboardInterrupt, "controller_interrupted")

    def test_unavailable_authorization_cannot_be_settled_by_a_later_read(self):
        def wrapped():
            error = runner._state_invalid()
            error.__cause__ = runner.VerificationRunnerGitUnavailable()
            return error

        self.check_interruption(wrapped, "target_unavailable")
        self.check_interruption(runner.VerificationRunnerGitUnavailable, "target_unavailable")
        self.check_interruption(lambda: runner.StorageError("database_busy", "busy"), "database_busy")
        self.check_interruption(lambda: runner.VerificationRunnerPlanError("plan_update_busy"), "plan_update_busy")
        self.check_interruption(PermissionError, "process_boundary_unproved")

    def test_transient_release_read_failure_retires_without_terminal_or_cleanup_record(self):
        physical_check = runner._physical_basis_matches
        for policy in (native.WINDOWS, native.POSIX):
            for prior in (0, 1):
                with (self.subTest(policy=policy, prior=prior), native.deployment_target() as target,
                      native.creation_request(policy) as request):
                    self.cleanup.reset_mock()
                    runner._physical_basis_matches.side_effect = physical_check
                    prepared = Mock(plan=procedure(2), runner_policy_digest=policy)
                    intent = Mock()
                    intent.attempt.verification_runner_attempt_id = request.attempt_id
                    intent.admission.deployment_matches.return_value = True
                    facts = runner.ExecutionFacts(request.attempt_id)
                    # The next identical physical check would succeed. It must
                    # never be used to convert the failed check into evidence.
                    identity = prepared.implementation
                    failure = VerificationRunnerRuntimeError("policy_mismatch", "incomplete")
                    reads = [identity] * prior + [failure, identity]
                    with (patch.object(runner, "RunnerProcessRequestV1", return_value=request),
                          patch.object(runner, "capture_runner_implementation", side_effect=reads) as capture,
                          patch.object(runner, "preflight_runner_material", return_value=prepared.material),
                          patch.object(execution, "require_current_attempt") as authorize,
                          self.assertRaises(runner.VerificationRunnerServiceError)):
                        children = native._track_children(policy)
                        runner._run_intent_under_lock(target, Mock(), prepared, intent,
                                                      cancel_requested=self.cancel, facts=facts)
                    self.assertEqual((capture.call_count, authorize.call_count, len(children)),
                                     (prior + 1, prior, prior))
                    self.cleanup.assert_called_once()
                    self.assertEqual((facts.stopped, facts.cleanup), (True, "complete"))
                    self.assertEqual(facts.launch, "launched" if prior else "no_launch")
                    self.assertEqual(facts.obstruction, Operation("unavailable", "runner_state_invalid",
                                                                "inspect_required_state"))
                    self.assertIsNone(facts.terminal_saved)
                    self.terminal.assert_not_called()
                    self.save.assert_not_called()

    def test_unreadable_release_inputs_are_distinct_from_observed_changes(self):
        from task_governance_tool import physical_read_guards as guards
        from task_governance_tool import self_status

        with native.deployment_target() as target:
            original = guards.observe_path_identity
            for phase in ("manifest", "retained", "changed"):
                with self.subTest(phase=phase):
                    def inspect(path):
                        if phase == "retained" and path.name == "core.py" and confirming:
                            raise PermissionError()
                        return original(path)

                    confirming = False
                    facts = runner.ExecutionFacts("attempt")
                    with (patch.object(guards, "observe_path_identity", side_effect=inspect),
                          patch.object(self_status, "_load_manifest", wraps=self_status._load_manifest) as read,
                          self.assertRaises(runner.VerificationRunnerServiceError) as refused):
                        if phase == "manifest":
                            read.side_effect = self_status._InspectionIncomplete()
                        with runner._candidate_fence(target, Mock(), Mock(), facts=facts) as confirm:
                            confirming = True
                            if phase == "changed":
                                (target.skill_root / "core.py").write_bytes(b"changed")
                            confirm()
                    facts.refuse(refused.exception)
                    self.assertEqual(facts.authorization_interrupted, phase != "changed")
                    self.assertEqual(facts.obstruction.reason,
                                     "target_stale" if phase == "changed" else "runner_state_invalid")

    def check_interruption(self, failure, reason):
        for policy in (native.WINDOWS, native.POSIX):
            for prior in (0, 1):
                for final in (False, True):
                    with (self.subTest(policy=policy, prior=prior, final=final, reason=reason),
                          native.creation_request(policy) as request):
                        interrupt = Mock(side_effect=[None] * prior + [failure()])
                        facts, guidance = self.unsettled_execution(
                            request, checks=None if final else interrupt, confirm=interrupt if final else None,
                        )
                        self.assertEqual(interrupt.call_count, prior + 1)
                        self.cleanup.assert_called_once()
                        self.assertEqual(facts.launch, "launched" if prior else "no_launch")
                        self.assertEqual((facts.stopped, facts.cleanup), (True, "complete"))
                        self.assertEqual(guidance["reason"], reason)

    def test_unavailable_git_while_checking_permission_is_not_a_denial(self):
        from task_governance_tool import review_handoff_git_inputs as git_inputs
        from task_governance_tool import setup_runner_choice as setup
        from task_governance_tool.runner_execution_choice import SelectionSnapshot, select_execution
        from task_governance_tool.verification_runner_plan import VerificationRunnerPlanGitUnavailable

        with (patch.object(setup, "capture_verification_runner_plan", side_effect=VerificationRunnerPlanGitUnavailable()),
              self.assertRaises(runner.VerificationRunnerServiceError) as held):
            choice = select_execution(SelectionSnapshot("project", "task", None, None),
                                      repo=".", skill_root=".", target_kind="git_snapshot", automatic=False)
            self.assertEqual((choice.action, choice.reason), ("hold", "target_unavailable"))
            runner._require_effective_grant(Mock(project=Mock(canonical_repo="."), skill_root="."), choice)
        self.assertEqual(held.exception.guidance["runner"], "unknown")
        self.assertEqual(held.exception.guidance["reason"], "target_unavailable")
        self.assertTrue(runner.git_unavailable(held.exception))
        with (native.deployment_target() as target,
              patch.object(git_inputs, "observe_worktree_ignore_rules", side_effect=git_inputs.GitInputsUnavailable()),
              self.assertRaises(runner.VerificationRunnerServiceError) as held):
            with runner._candidate_fence(target, Mock(), Mock()):
                self.fail("unconfirmed Git inputs must prevent admission")
        self.assertTrue(runner.git_unavailable(held.exception))

    def test_known_failure_survives_uncertain_process_or_private_tree_cleanup(self):
        cases = ((native.WINDOWS, 1800, 0, "cpu_limit"), (native.POSIX, 1, -24, "cpu_limit"),
                 (native.POSIX, 1, 1, "step_nonzero"), (native.WINDOWS, 1, 1, "step_nonzero"))
        self.cleanup.return_value.state = "uncertain"
        for policy, cpu, code, reason in cases:
            failures = ("private_tree", "process", "handles") if policy == native.WINDOWS else ("private_tree", "process")
            for failure in failures:
                with (self.subTest(policy=policy, reason=reason, failure=failure),
                      native.creation_request(policy, cpu=cpu, exit_code=code, cleanup=failure != "process") as request):
                    if failure == "handles":
                        win32.create_stdio_pipes.return_value.close_parent_ends.side_effect = OSError()
                    facts, guidance = self.unsettled_execution(request)
                    self.assertEqual(self.cleanup.call_count, int(failure == "private_tree"))
                    self.assertEqual((facts.launch, facts.cleanup), ("launched", "unconfirmed"))
                    # Windows needs the final Job observation to establish the exit or CPU limit.
                    expected = "process_tree_unproved" if policy == native.WINDOWS and failure == "process" else reason
                    self.assertEqual((facts.process_reason, guidance["reason"]), (expected, expected))
                    self.assertEqual(guidance["next_action"], "reconcile_cleanup")
                    self.assertNotIn("timeout", guidance)

    def test_reservation_failure_precedes_permission_inspection(self):
        busy = runner.StorageError("database_busy", "busy")
        with (patch.object(runner, "connect_initialized_readonly", side_effect=busy),
              patch.object(runner, "_candidate_choice") as select,
              self.assertRaises(runner.VerificationRunnerServiceError) as refused):
            runner.reserve_runner_execution(Mock(), "tg_task_" + "a" * 16, caller=Mock(), admission=Mock(automatic=True))
        select.assert_not_called()
        self.assertEqual(refused.exception.code, busy.code)
        self.assertEqual(refused.exception.guidance["reason"], busy.code)
        self.assertEqual(refused.exception.guidance["runner"], "unknown")

    def test_handoff_preserves_saved_pass_and_reports_the_first_obstruction(self):
        grant = Mock(enabled=True)
        choice = ExecutionChoice("project", "task", "git_snapshot", True, "selected", "run",
                                 None, grant, None, None)
        intent = Mock(choice=choice)
        intent.admission.cancel_signal = process.RunnerCancelSignal()
        unavailable = runner._service_error("target_stale", "unobserved")
        unavailable.__cause__ = runner.VerificationRunnerGitUnavailable()
        busy = runner.TaskEffectBusy()
        for error, reason, action in ((busy, busy.code, "inspect_required_state"),
                                      (KeyboardInterrupt(), "controller_interrupted", "inspect_verification"),
                                      (unavailable, "target_unavailable", "inspect_required_state"),
                                      (runner._service_error("target_stale", "stale"), "target_stale", "inspect_saved_target")):
            facts = runner.ExecutionFacts("attempt", grant=grant, terminal_saved=True)
            with (self.subTest(reason=reason),
                  patch.object(runner, "_candidate_fence", return_value=nullcontext(Mock(side_effect=error))),
                  patch.object(runner, "require_current_attempt"),
                  self.assertRaises(runner.VerificationRunnerServiceError) as held):
                runner._confirm_handoff(Mock(), Mock(), intent, facts)
            self.assertTrue(held.exception.facts.terminal_saved)
            self.assertEqual(held.exception.guidance, dict(
                verification="available", review="unavailable", completion="unavailable",
                runner="on", reason=reason, next_action=action,
            ))

    def test_deployment_change_during_handoff_keeps_only_the_saved_pass(self):
        choice = ExecutionChoice("project", "task", "git_snapshot", True, "selected", "run",
                                 None, Mock(enabled=True), None, None)
        intent = Mock(choice=choice)
        intent.admission.cancel_signal = process.RunnerCancelSignal()
        for name in ("core.py", "release-manifest.json", "extra.py", None):
            with self.subTest(name=name), native.deployment_target() as target:
                def authorize(*args, **kwargs):
                    if name:
                        (target.skill_root / name).write_bytes(b"changed")

                facts = runner.ExecutionFacts("attempt", grant=choice.grant, terminal_saved=True)
                with (patch.object(runner, "require_current_attempt", side_effect=authorize),
                      patch.object(runner, "_terminal_runner_mode", return_value="runner_observation") as qualify):
                    if name is None:
                        runner._confirm_handoff(target, Mock(choice=choice), intent, facts)
                        qualify.assert_called_once()
                        continue
                    with self.assertRaises(runner.VerificationRunnerServiceError) as held:
                        runner._confirm_handoff(target, Mock(choice=choice), intent, facts)
                    qualify.assert_not_called()
                    self.assertTrue(held.exception.facts.terminal_saved)
                    self.assertEqual(held.exception.guidance, dict(
                        verification="available", review="unavailable", completion="unavailable",
                        runner="unknown", reason="target_stale", next_action="inspect_saved_target",
                    ))

    def test_withdrawal_during_handoff_confirmation_keeps_the_saved_pass(self):
        grant = Mock(enabled=True)
        choice = ExecutionChoice("project", "task", "git_snapshot", True, "selected", "run",
                                 None, grant, None, None)
        intent = Mock(choice=choice)
        signal = intent.admission.cancel_signal = process.RunnerCancelSignal()
        facts = runner.ExecutionFacts("attempt", grant=grant, terminal_saved=True)
        confirm = Mock(side_effect=signal.request)
        with (patch.object(runner, "_candidate_fence", return_value=nullcontext(confirm)),
              patch.object(runner, "require_current_attempt"),
              patch.object(runner, "_terminal_runner_mode", return_value="runner_observation"),
              self.assertRaises(runner.VerificationRunnerServiceError) as held):
            runner._confirm_handoff(Mock(), Mock(), intent, facts)
        confirm.assert_called_once()
        self.assertTrue(held.exception.facts.terminal_saved)
        self.assertEqual(held.exception.guidance, dict(
            verification="available", review="unavailable", completion="unavailable",
            runner="on", reason="authorization_unconfirmed", next_action="confirm_execution_right",
        ))
