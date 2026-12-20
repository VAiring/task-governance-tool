"""Candidate selection on the real procedure repository and a private Setup grant."""

from contextlib import closing, redirect_stderr, redirect_stdout
from contextvars import Context
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from tests.current_database_fixture_support import ordinary_current_database
from tests.runner_execution_support import RunnerExecutionCase
from tests.test_m22_artifact_manifests import FakePopen
from tests.test_m242_runner_git import git
from tests.test_runner_procedure_input import draft, step
from tests.test_runner_procedure_store import TASK, install, procedure, writer
from tests.test_runner_redesign_contract import decision_rows
from tests.verification_receipt_test_support import initialize_case
from task_governance_tool import artifact_manifest
from task_governance_tool import runner_execution_choice as execution, runner_procedure_store as store
from task_governance_tool import cli, verification_runner_process as process, verification_runner_service as runner
from task_governance_tool.cli_output import emit_result
from task_governance_tool.cli_parser import build_parser
from task_governance_tool.completion import resolve_git_commit
from task_governance_tool.evidence_repository import capture_or_reuse_current_authority_snapshot_locked
from task_governance_tool.review_effect_scope import task_effect
from task_governance_tool.runner_execution import ExecutionAdmission
from task_governance_tool.runner_execution_choice import (
    Operation, Timeout, execution_guidance, recheck_execution, select_execution,
)
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool.storage import project_identity
from task_governance_tool.task_values import TaskValidationError
from task_governance_tool.tasks import add_task, update_task_row
from task_governance_tool.verification_procedure import ResolvedProcedure
from task_governance_tool.verification_runner import RUNNER_POSIX_POLICY_DIGESTS
from task_governance_tool.verification_runner_plan import PLAN_RELATIVE_PATH


class RunnerExecutionChoiceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.repo, path = initialize_case(root, self)
        self.skill = self.repo / "skill"
        self.config = self.skill / PLAN_RELATIVE_PATH
        self.config.parent.mkdir(parents=True)
        # Only the Git ignore/tracking prerequisite is fixed. Service cases
        # exercise real Git, the physical package and the same grant reader.
        self.enterContext(patch("task_governance_tool.verification_runner_plan._plan_is_local_only", return_value=True))
        self.paths = dict(repo=self.repo, skill_root=self.skill)
        self.db = connect_existing(path)
        self.addCleanup(self.db.close)
        self.project = project_identity(self.repo)
        with self.db:
            task = add_task(self.db, self.project, title="Verify", **TASK).task
            self.key = task["project_id"], task["task_id"]
        with writer(self.db):
            install(self.db)

    def grant(self, enabled):
        self.config.write_text(json.dumps(dict(version=3, enabled=enabled, revision=uuid4().hex)), encoding="utf-8")

    def change(self, state, approved=None, action=None):
        with writer(self.db):
            return store.update(self.db, *self.key, expected=state, approved=approved, action=action)

    def change_basis_only(self):
        project_id, task_id = self.key
        with writer(self.db):
            update_task_row(self.db, project_id=project_id, task_id=task_id, values={"verification": "Changed"})
            capture_or_reuse_current_authority_snapshot_locked(self.db, project_id=project_id, task_id=task_id)

    def choose(self, automatic=False, kind="git_snapshot", **options):
        snapshot = execution.read_selection(self.db, *self.key)
        return select_execution(snapshot, **self.paths, target_kind=kind, automatic=automatic, **options)

    def check(self, choice, *, capture=False):
        with patch("subprocess.run", side_effect=AssertionError("Git inside the writer")):
            return recheck_execution(self.db, choice, **self.paths, authenticated_capture=capture)

    def test_both_routes_against_every_selection_row(self):
        rows = decision_rows("| Case | Condition | Manual | Automatic |")
        expected = {case.lower(): (manual, auto) for case, _, manual, auto in rows}

        def compare(case):
            baseline = self.db.total_changes
            for automatic, action in enumerate(expected[case]):
                with self.subTest(case=case, automatic=automatic):
                    choice = self.choose(bool(automatic))
                    self.assertEqual((choice.case, choice.action), (case, action.lower().replace(" ", "_")))
                    self.assertEqual(choice.reason is not None, action == "Hold")
            self.assertEqual(self.db.total_changes, baseline)

        self.config.write_bytes(b"{}")
        compare("unknown")
        self.grant(False)
        compare("inactive")
        self.grant(True)
        compare("absent")
        state = self.change(None, procedure())
        compare("initial")
        state = self.change(state, action="rebind")
        compare("selected")
        state = self.change(state, procedure("new"))
        compare("invalidated")
        self.grant(False)
        compare("inactive")
        self.grant(True)
        compare("invalidated")
        state = self.change(state, action="rebind")
        with writer(self.db):
            store._save(self.db, replace(state, approval="pending"))
        compare("legacy")
        self.change_basis_only()
        compare("stale")

    @ordinary_current_database
    def test_opaque_targets_preserve_holds_and_commit_requires_auto_publication_proof(self):
        self.grant(True)
        selected = self.change(None, procedure(), "replace")
        self.assertEqual(self.choose(False, "git_commit").action, "run")
        self.assertEqual(self.choose(True, "git_commit").action, "hold")
        self.assertEqual(self.choose(True, "git_commit", published=True).action, "run")
        for kind in ("external_revision", "diff_fingerprint"):
            self.assertEqual(self.choose(False, kind).action, "receipt")
            self.assertEqual(self.choose(True, kind, published=True).action, "hold")
            self.assertEqual(self.choose(False, kind, obstruction="cleanup_pending").reason, "cleanup_pending")
        self.change(selected, procedure("edit"))
        for kind in ("external_revision", "diff_fingerprint"):
            self.assertEqual(self.choose(False, kind).action, "hold")

    def test_off_cannot_hide_damaged_required_records_or_conflicts(self):
        self.grant(False)
        self.change(None, procedure(), "replace")
        self.assertEqual(self.choose(obstruction="registration_unknown").action, "hold")
        with writer(self.db):
            self.db.execute("UPDATE task_verification_procedures SET revision=revision+1")
        self.assertEqual(self.choose().case, "unknown")
        self.assertEqual(self.choose(True).case, "unknown")

    @ordinary_current_database
    def test_selection_preserves_known_read_failures_and_prior_holds_on_both_routes(self):
        self.grant(False)
        before = self.db.total_changes
        busy = runner.StorageError("database_busy", "private detail")
        locked = sqlite3.OperationalError("private detail")
        locked.sqlite_errorcode = sqlite3.SQLITE_LOCKED
        for module, name in ((execution, "read_execution_snapshot"), (store, "_lookup")):
            for failure, reason in ((busy, "database_busy"), (locked, "database_busy"),
                                    (runner.StorageError("project_state_unreadable", ""), "project_state_unreadable"),
                                    (runner.StorageError("state_unreadable", ""), "runner_state_unknown")):
                with (self.subTest(read=name, failure=failure, reason=reason),
                      patch.object(module, name, side_effect=failure)):
                    for automatic in (False, True):
                        held = self.choose(automatic)
                        self.assertEqual((held.case, held.action), ("unknown", "hold"))
                        self.assertEqual(execution_guidance(held), dict(
                            runner="off", verification="unavailable", review="unavailable", completion="unavailable",
                            reason=reason, next_action="inspect_required_state",
                        ))
                        prior = self.choose(automatic, obstruction="cleanup_pending")
                        self.assertEqual(prior.reason, "cleanup_pending")
        self.assertEqual(self.db.total_changes, before)
        self.assertEqual(self.choose().action, "receipt")

    @ordinary_current_database
    def test_receipt_capture_rechecks_absence_and_task_basis(self):
        choice = self.choose()
        self.assertEqual(execution_guidance(choice)["runner"], "undecided")
        self.assertIsNone(choice.state)
        with writer(self.db):
            self.assertEqual(self.check(choice).action, "receipt")
        self.grant(True)
        with self.assertRaises(TaskValidationError), writer(self.db):
            self.check(choice)
        unbound = self.choose()
        self.change_basis_only()
        with self.assertRaises(TaskValidationError), writer(self.db):
            self.check(unbound)
        changed = self.choose()
        self.change(None, procedure())
        with self.assertRaises(TaskValidationError), writer(self.db):
            self.check(changed)

    def test_first_bind_belongs_to_authenticated_capture_and_rolls_back_with_it(self):
        self.grant(True)
        approved = self.change(None, procedure())
        manual, first, second = self.choose(), self.choose(True), self.choose(True)
        with writer(self.db):
            self.assertEqual(self.check(manual).action, "receipt")
        with self.assertRaises(TaskValidationError), writer(self.db):
            self.check(first)
        with self.assertRaises(TaskValidationError):
            self.check(first, capture=True)
        with self.assertRaises(RuntimeError), writer(self.db):
            self.assertEqual(self.check(first, capture=True).action, "run")
            raise RuntimeError("Simulated intent failure")
        self.assertEqual(store.read(self.db, *self.key), approved)
        with writer(self.db):
            bound = self.check(first, capture=True)
        self.assertEqual(bound, self.choose(True))
        self.assertEqual(bound.state.revision, approved.revision + 1)
        changes = self.db.total_changes
        for superseded in (manual, first, second):
            with self.assertRaises(TaskValidationError), writer(self.db):
                self.check(superseded, capture=True)
        with writer(self.db):
            self.assertEqual(self.check(bound), bound)
        self.assertEqual(self.db.total_changes, changes)

    @ordinary_current_database
    def test_fifth_step_reselection_and_grant_versions_rechecked_before_each_issue(self):
        self.grant(True)
        steps = [step(step_id=f"check{i}") for i in range(5)]
        original = ResolvedProcedure(draft(steps=steps))
        state = self.change(None, original, "replace")
        for automatic in (False, True):
            chosen = self.choose(automatic)
            self.assertEqual(self.check(chosen), chosen)
            steps[-1] = step(step_id="check4", argv=["changed"])
            state = self.change(state, ResolvedProcedure(draft(steps=steps)), "replace")
            with self.assertRaises(TaskValidationError):
                self.check(chosen)
            state = self.change(state, original, "replace")
            with self.assertRaises(TaskValidationError):
                self.check(chosen)
            chosen = self.choose(automatic)
            state = self.change(self.change(state, action="detach"), action="rebind")
            with self.assertRaises(TaskValidationError):
                self.check(chosen)
            chosen = self.choose(automatic)
            self.grant(False)
            with self.assertRaises(execution.ExecutionRightDenied) as denied:
                self.check(chosen)
            facts = runner.ExecutionFacts("attempt", grant=chosen.grant)
            facts.refuse(denied.exception)
            self.assertFalse(facts.grant.enabled)
            self.assertTrue(chosen.grant.enabled)
            self.config.write_bytes(b"{}")
            with self.assertRaises(execution.ExecutionRightDenied) as unreadable:
                self.check(chosen)
            facts = runner.ExecutionFacts("attempt", grant=chosen.grant)
            facts.refuse(unreadable.exception)
            self.assertIsNone(facts.grant)
            self.grant(True)
            with self.assertRaises(TaskValidationError):
                self.check(chosen)

    @ordinary_current_database
    def test_other_task_is_independent_and_legacy_unbound_remains_manual(self):
        self.grant(True)
        with self.db:
            other = add_task(self.db, self.project, title="Other", **TASK).task
        state = self.change(None, procedure(), "replace")
        selected = self.choose()
        with writer(self.db):
            store.update(self.db, other["project_id"], other["task_id"], expected=None,
                         approved=procedure("other"), action="replace")
        self.assertEqual(self.check(selected), selected)
        with writer(self.db):
            store._save(self.db, replace(state, approval="pending", selection="unbound"))
        self.assertEqual(self.choose().action, "receipt")
        self.assertEqual(self.choose(True).action, "hold")

    @ordinary_current_database
    def test_guidance_reports_only_known_dependencies_and_preserves_partial_availability(self):
        self.grant(True)
        self.change(None, procedure("not-in-output"), "replace")
        choice = self.choose(True)
        ready = Operation("available")
        missing = Operation("unavailable", "connection_missing", "check_host_connection")
        with patch("subprocess.run", side_effect=AssertionError("unexpected probe")):
            guidance = execution_guidance(choice, verification=ready, review=missing)
            self.assertEqual(guidance, dict(
                runner="on", verification="available", review="unavailable", completion="unavailable",
                reason="connection_missing", next_action="check_host_connection",
            ))
            self.assertEqual(execution_guidance(choice, verification=ready)["review"], "unknown")
            self.assertIsNone(execution_guidance(choice, verification=ready, review=ready, completion=ready)["reason"])
            result = execution_guidance(choice, verification=ready, review=ready, completion=ready,
                                        timeout=Timeout((1,), (2,), (3, 4), "complete"))
            self.assertEqual(result["timeout"], dict(limit_seconds=1800, completed=(1,), stopped=(2,),
                                                    unstarted=(3, 4), cleanup="complete"))
            self.assertEqual(result["reason"], "execution_timeout")
            self.assertEqual([result[key] for key in ("verification", "review", "completion")], ["unavailable"] * 3)
            self.assertNotIn("not-in-output", json.dumps(result))
            unknown = execution_guidance(choice, timeout=Timeout((1,), None, None, None))
            self.assertEqual(unknown["next_action"], "reconcile_cleanup")
            self.assertIsNone(unknown["timeout"]["stopped"])
            self.assertIsNone(unknown["timeout"]["unstarted"])
            self.assertIsNone(unknown["timeout"]["cleanup"])


class RunnerCommandChoiceTests(RunnerExecutionCase):
    def setUp(self):
        super().setUp()
        self.admission = ExecutionAdmission(
            automatic=False, require_right=lambda db, phase: True,
            link_attempt=Mock(), resolve_attempt=Mock(), deployment_matches=lambda root, identity: root == self.skill,
        )

    def current_task(self):
        with closing(connect_existing(self.db)) as db:
            return runner.read_internal_task(db, *self.key)

    def edit(self, *options):
        args = build_parser(runner_candidate=True).parse_args(
            ["task", "edit", self.task, *options, "--repo", str(self.repo), "--json"])
        return cli.handle_task_edit(cli.make_context(args, target_override=self.target), runner_candidate=True)

    def test_detach_and_ownership_changes_cannot_commit_inside_the_creation_fence(self):
        selected = self.approve(selected=True)
        before = self.current_task()
        detach = ("--runner-plan-action", "detach")
        pause = ("--status", "paused", "--pause-reason", "Stop before the next step")
        with task_effect(self.target, self.task):
            for options in (detach, pause, ("--status", "cancelled")):
                # An independent invocation cannot borrow the launcher's held lock.
                rejected = Context().run(self.edit, *options)
                self.assertFalse(rejected.ok, options)
                self.assertEqual(rejected.errors[0]["code"], "database_busy")
        self.assertEqual(self.state(), selected)
        self.assertEqual(self.current_task(), before)
        self.assertTrue(self.edit(*detach).ok)
        self.assertEqual(self.state().selection, "unbound")
        self.assertTrue(self.edit(*pause).ok)
        self.assertEqual(self.current_task()["status"], "paused")

    def capture(self, *prefix, exit_code=0, verification="unavailable", commit=None, json_output=True):
        target = ["git_snapshot"] if commit is None else ["git_commit", "--revision", commit]
        args = build_parser(runner_candidate=True).parse_args(
            [*prefix, "review", "target", "set", self.task, "--kind", *target, "--repo", str(self.repo),
             *(["--json"] if json_output else [])])
        context = cli.make_context(args, target_override=self.target)
        result = cli.handle_review_command(context, runner_admission=self.admission)
        js, text = StringIO(), StringIO()
        with redirect_stdout(js):
            self.assertEqual(emit_result(result, json_output=True), exit_code, result.errors)
        with redirect_stdout(text), redirect_stderr(text):
            self.assertEqual(emit_result(result, json_output=False), exit_code)
        payload = json.loads(js.getvalue())
        self.assertEqual(payload["command"], "review.target.set")
        guidance = payload["data"]["runner_guidance"]
        self.assertEqual(guidance["verification"], verification)
        for key, value in guidance.items():
            self.assertIn(f"{key}={value}", text.getvalue())
        return payload, guidance

    def test_failures_before_selection_report_the_observed_cause_without_probing_permission(self):
        before = self.current_task()
        busy = runner.StorageError("database_busy", "database busy")
        with patch("task_governance_tool.setup_runner_choice.read_runner_choice") as probe:
            with patch.object(runner, "read_review_target_authority_basis", side_effect=busy):
                denied = self.capture(exit_code=2)
            missing = self.capture(commit="unresolved-revision", exit_code=1)
        probe.assert_not_called()
        for (payload, guidance), code in ((denied, busy.code), (missing, "git_commit_not_found_or_ambiguous")):
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["errors"][0]["code"], code)
            self.assertEqual((guidance["runner"], guidance["reason"]), ("unknown", code))
            self.assertEqual((guidance["review"], guidance["completion"]), ("unavailable", "unavailable"))
        self.assertEqual(self.current_task(), before)

    def test_commit_read_timeout_is_not_an_invalid_revision_or_proof_of_drift(self):
        def timed_out(repo, revision):
            with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("private detail", 15)):
                return resolve_git_commit(repo, revision)

        def check(guidance, grant):
            self.assertEqual(guidance, dict(
                runner=grant, verification="unavailable", review="unavailable", completion="unavailable",
                reason="target_unavailable", next_action="inspect_required_state",
            ))

        before = self.current_task()
        with patch("task_governance_tool.reviews.resolve_git_commit", side_effect=timed_out):
            _, guidance = self.capture(commit="HEAD", exit_code=1)
            check(guidance, "unknown")

        # Real revision normalization precedes each failure inside the manifest.
        manifest_read = "task_governance_tool.artifact_manifest.resolve_git_commit"
        with patch(manifest_read, side_effect=timed_out):
            _, guidance = self.capture("--records-only", commit="HEAD", exit_code=1)
            check(guidance, "on")
            _, guidance = self.capture(exit_code=1)
            check(guidance, "on")

        self.approve(selected=True)
        with patch(manifest_read, side_effect=timed_out) as capture:
            _, guidance = self.capture(commit="HEAD", exit_code=2)
            capture.assert_called_once_with(self.repo, self.base)
            check(guidance, "on")
            admission = replace(self.admission, automatic=True, published_commit=self.base)
            with self.assertRaises(runner.VerificationRunnerServiceError) as refused:
                runner.reserve_runner_execution(self.target, self.task, caller=self.caller, admission=admission,
                                                kind="git_commit", revision=self.base)
            check(refused.exception.guidance, "on")
        self.assertEqual(self.current_task(), before)

        self.assertTrue(self.edit("--verification-not-required", "Documentation only").ok)
        before = self.current_task()
        with patch(manifest_read, side_effect=timed_out):
            payload, guidance = self.capture(commit="HEAD", exit_code=1)
            self.assertNotIn("private detail", json.dumps(payload))
            check(guidance, "unknown")
        self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_failed_implicit_head_read_is_distinct_from_an_invalid_supplied_revision(self):
        real_run = subprocess.run
        before = self.current_task()

        def fail_head(command, **options):
            if "rev-parse" in command and command[-1] == "HEAD^{commit}":
                return subprocess.CompletedProcess(command, 128, stdout="")
            return real_run(command, **options)

        with patch.object(subprocess, "run", fail_head):
            _, explicit = self.capture(commit="HEAD", exit_code=1)
            self.assertEqual(
                (explicit["runner"], explicit["reason"]), ("unknown", "git_commit_not_found_or_ambiguous"),
            )

        for selected in (False, True):
            if selected:
                self.approve(selected=True)
            with self.subTest(selected=selected), patch.object(subprocess, "run", fail_head):
                _, implicit = self.capture(exit_code=2 if selected else 1)
                self.assertEqual(
                    (implicit["runner"], implicit["reason"], implicit["next_action"]),
                    ("on", "target_unavailable", "inspect_required_state"),
                )
                if selected:
                    self.check_invalid_reservation(None, implicit)
        self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()

    def test_resolved_commit_read_failure_and_identity_change_are_distinct(self):
        real_run = subprocess.run
        before = self.current_task()
        for selected in (False, True):
            if selected:
                self.approve(selected=True)
            for fail in (True, False):
                reads = []

                def read(command, **options):
                    if "rev-parse" in command and command[-1].endswith("^{commit}"):
                        reads.append(command[-1])
                        if command[-1] == self.base + "^{commit}":
                            return subprocess.CompletedProcess(
                                command, 128 if fail else 0, stdout="" if fail else "a" * len(self.base) + "\n",
                            )
                    return real_run(command, **options)

                with self.subTest(selected=selected, fail=fail), patch.object(subprocess, "run", read):
                    _, guidance = self.capture(commit="HEAD", exit_code=2 if selected else 1)
                    self.assertEqual(reads, ["HEAD^{commit}", self.base + "^{commit}"])
                    drift = "target_stale" if selected else "artifact_manifest_stale"
                    self.assertEqual(guidance["reason"], "target_unavailable" if fail else drift)
                    self.assertEqual(self.current_task(), before)
                    if selected:
                        admission = replace(self.admission, automatic=True, published_commit=self.base)
                        with self.assertRaises(runner.VerificationRunnerServiceError) as refused:
                            runner.reserve_runner_execution(self.target, self.task, caller=self.caller,
                                                            admission=admission, kind="git_commit", revision=self.base)
                        self.assertEqual(refused.exception.guidance, guidance)
        self.admission.link_attempt.assert_not_called()

    def check_invalid_reservation(self, commit, guidance):
        revision = self.base if commit else None
        admission = replace(self.admission, automatic=True, published_commit=revision)
        with self.assertRaises(runner.VerificationRunnerServiceError) as refused:
            runner.reserve_runner_execution(
                self.target, self.task, caller=self.caller, admission=admission,
                kind="git_commit" if commit else "git_snapshot", revision=revision,
            )
        self.assertEqual(refused.exception.guidance, guidance)
        self.assertEqual(execution.execution_obstruction(refused.exception).reason, guidance["reason"])

    def test_malformed_commit_ids_never_establish_an_outage_or_drift(self):
        before = self.current_task()
        real_run = subprocess.run

        def malformed(command, **options):
            if "rev-parse" in command and command[-1].endswith("^{commit}"):
                reads.append(command[-1])
                if len(reads) == fail_at:
                    return subprocess.CompletedProcess(command, 0, stdout=output)
            return real_run(command, **options)

        def resolve(repo, revision):
            with patch.object(subprocess, "run", malformed):
                return resolve_git_commit(repo, revision)

        def check(guidance, grant="on"):
            self.assertEqual(guidance["runner"], grant)
            self.assertEqual(guidance["reason"], "invalid_review_evidence")
            self.assertEqual(guidance["next_action"], "inspect_required_state")

        reads, fail_at, output = [], 1, "private detail\n"
        with self.subTest(initial=True), patch.object(subprocess, "run", malformed):
            payload, guidance = self.capture(commit="HEAD", exit_code=1)
            self.assertNotIn("private detail", json.dumps(payload))
            check(guidance, "unknown")

        wrong_width = "b" * (64 if len(self.base) == 40 else 40) + "\n"
        for selected in (False, True):
            if selected:
                self.approve(selected=True)
            for commit in (None, "HEAD"):
                for fail_at, output in (
                    (1, "bad-id\n"), (2, (self.base + "\n") * 2), (1, wrong_width), (2, wrong_width),
                ):
                    # The caller's revision is normalized once before the manifest reads.
                    reads = []
                    with self.subTest(selected=selected, commit=commit, read=fail_at, response=output), patch.object(
                        artifact_manifest, "resolve_git_commit", resolve,
                    ):
                        _, guidance = self.capture(commit=commit, exit_code=2 if selected else 1)
                        check(guidance)
                        if selected:
                            reads.clear()
                            self.check_invalid_reservation(commit, guidance)
            self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()

    def test_malformed_git_listings_block_capture_and_reservation_without_reporting_read_failure(self):
        original = subprocess.Popen
        before = self.current_task()
        record = b"100644 " + self.base.encode("ascii") + b" 0\tduplicate\0"
        for selected in (False, True):
            if selected:
                self.approve(selected=True)
            for commit, listing in (
                (None, record * 2), (None, b"bad\0"), ("HEAD", b"bad\0"),
                (None, b"160000 " + b"0" * len(self.base) + b" 0\tlink\0"),
                (None, b"999999 " + self.base.encode("ascii") + b" 2\tfile\0"),
            ):
                arguments = {"ls-tree"} if commit else {"ls-files", "--sparse"}

                def malformed(command, *args, **options):
                    if arguments.issubset(command):
                        process = FakePopen(listing)
                        process.wait = Mock(return_value=0)
                        return process
                    return original(command, *args, **options)

                with self.subTest(selected=selected, commit=commit, listing=listing), patch.object(
                    subprocess, "Popen", malformed,
                ):
                    payload, guidance = self.capture(commit=commit, exit_code=2 if selected else 1)
                    ordinary = "review_target_mismatch" if commit else "invalid_review_evidence"
                    self.assertEqual(payload["errors"][0]["code"], "target_stale" if selected else ordinary)
                    self.assertEqual(guidance["reason"], "invalid_review_evidence")
                    self.assertEqual(guidance["next_action"], "inspect_required_state")
                    if selected:
                        self.check_invalid_reservation(commit, guidance)
            self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_contradictory_raw_diff_blocks_ordinary_runner_and_automatic_capture(self):
        before = self.current_task()
        original = artifact_manifest._bounded_diff_payload
        oid = self.base.encode("ascii")
        unchanged = b":100644 100644 " + oid + b" " + oid + b" M\0focused.py\0"

        def inconsistent(repo, args, *, stale):
            payload, identity = original(repo, args, stale=stale)
            return (unchanged if stale == repeated else payload), identity

        for selected in (False, True):
            if selected:
                self.approve(selected=True)
            for commit in (None, "HEAD"):
                for repeated in (False, True):
                    with self.subTest(selected=selected, commit=commit, repeated=repeated), patch.object(
                        artifact_manifest, "_bounded_diff_payload", inconsistent,
                    ):
                        _, guidance = self.capture(commit=commit, exit_code=2 if selected else 1)
                        self.assertEqual(guidance["reason"], "invalid_review_evidence")
                        if selected:
                            self.check_invalid_reservation(commit, guidance)
            self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()

    def test_malformed_second_diff_and_blob_records_keep_the_same_guidance(self):
        before = self.current_task()
        original_diff = artifact_manifest._bounded_diff_payload
        original_run = subprocess.run

        def bad_diff(repo, args, *, stale):
            payload, identity = original_diff(repo, args, stale=stale)
            return (b"bad\0file\0" if stale else payload), identity

        def bad_size(command, **options):
            result = original_run(command, **options)
            if artifact_manifest._BATCH_CHECK_ARGUMENT in command:
                self.assertEqual(result.returncode, 0)
                result.stdout = b"".join(oid + b" blob -1\n" for oid in options["input"].splitlines())
            return result

        for selected in (False, True):
            if selected:
                self.approve(selected=True)
            for commit in (None, "HEAD"):
                for owner, name, replace_read in ((artifact_manifest, "_bounded_diff_payload", bad_diff),
                                                  (subprocess, "run", bad_size)):
                    with self.subTest(selected=selected, commit=commit, read=name), patch.object(owner, name, replace_read):
                        payload, guidance = self.capture(commit=commit, exit_code=2 if selected else 1)
                        self.assertEqual(payload["errors"][0]["code"], "target_stale" if selected else "artifact_manifest_stale")
                        self.assertEqual(guidance["reason"], "invalid_review_evidence")
                        self.assertEqual(guidance["next_action"], "inspect_required_state")
            self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_failed_git_reads_and_observed_identity_change_have_distinct_guidance(self):
        real_run = subprocess.run

        def timeout(command, **options):
            if artifact_manifest._BATCH_CHECK_ARGUMENT in command:
                raise subprocess.TimeoutExpired("private detail", 15)
            return real_run(command, **options)

        before = self.current_task()
        for selected in (False, True):
            if selected:
                self.approve(selected=True)
            exit_code = 2 if selected else 1
            failed = runner.GitSnapshotError("invalid_review_evidence", "Git read failed", "target", exit_status=128)
            with patch.object(artifact_manifest, "run_git_bytes", side_effect=failed):
                _, guidance = self.capture(exit_code=exit_code)
            self.assertEqual(guidance["reason"], "target_unavailable")

            original = subprocess.Popen

            def fail_wait(command, *args, **kwargs):
                if "--show-object-format" in command:
                    process = FakePopen(b"sha1\n")
                    process.wait = Mock(side_effect=OSError("private detail"))
                    return process
                return original(command, *args, **kwargs)

            with patch.object(subprocess, "Popen", fail_wait):
                _, guidance = self.capture(exit_code=exit_code)
            self.assertEqual(guidance["reason"], "target_unavailable")

            for commit in (None, "HEAD"):
                with self.subTest(commit=commit, selected=selected), patch.object(subprocess, "run", timeout):
                    payload, guidance = self.capture(commit=commit, exit_code=exit_code)
                    self.assertNotIn("private detail", json.dumps(payload))
                    self.assertEqual(guidance, dict(
                        runner="on", verification="unavailable", review="unavailable", completion="unavailable",
                        reason="target_unavailable", next_action="inspect_required_state",
                    ))

            # A successful first batch followed by a different index proves drift.
            check = artifact_manifest._require_manifest_objects

            def change_index(*args):
                check(*args)
                path = self.repo / "focused.py"
                path.write_bytes(path.read_bytes() + b"# changed\n")
                git(self.repo, "add", path.name)

            with patch.object(artifact_manifest, "_require_manifest_objects", change_index):
                _, guidance = self.capture(exit_code=exit_code)
            self.assertEqual(guidance["reason"], "target_stale" if selected else "artifact_manifest_stale")
            self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_capture_reports_contention_during_selection_without_a_second_permission_read(self):
        before = self.current_task()
        busy = runner.StorageError("database_busy", "private detail")
        with (patch.object(execution, "read_execution_snapshot", side_effect=busy),
              patch.object(execution.setup, "read_runner_choice", wraps=execution.setup.read_runner_choice) as read):
            payload, guidance = self.capture(exit_code=2)
        read.assert_called_once()
        self.assertEqual(payload["errors"][0]["code"], busy.code)
        self.assertNotIn("private detail", json.dumps(payload))
        self.assertEqual((guidance["runner"], guidance["reason"]), ("on", busy.code))
        self.assertEqual(self.current_task(), before)

    def test_selection_distinguishes_stale_evidence_from_pending_work_on_both_routes(self):
        self.approve(selected=True)
        before = self.current_task()
        admission = replace(self.admission, automatic=True)
        for state, matches, reason, action in (
            ("terminal", False, "target_stale", "inspect_saved_target"),
            ("pending", True, "runner_state_unknown", "inspect_required_state"),
            ("pending", False, "runner_state_unknown", "inspect_required_state"),
        ):
            graph = dict(state=state, basis_matches=matches)
            with (self.subTest(graph=graph),
                  patch.object(execution, "read_execution_snapshot", return_value=(graph, None)) as read,
                  patch.object(runner, "_prepare_material") as prepare):
                payload, guidance = self.capture(exit_code=2)
                self.assertEqual(payload["errors"][0]["code"], "runner_state_invalid")
                self.assertEqual(guidance, dict(
                    runner="on", verification="unavailable", review="unavailable", completion="unavailable",
                    reason=reason, next_action=action,
                ))
                with self.assertRaises(runner.VerificationRunnerServiceError) as held:
                    runner.reserve_runner_execution(self.target, self.task, caller=self.caller, admission=admission)
                self.assertEqual(held.exception.guidance, guidance)
                self.assertEqual(read.call_count, 2)
                prepare.assert_not_called()
        self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()

    def test_locked_graph_hold_preserves_reason_before_binding_or_target_writes(self):
        approved = self.approve()
        before = self.current_task()
        authority = runner._read_authority(self.target, self.task)
        automatic = replace(self.admission, automatic=True)
        choice = runner._candidate_choice(self.target, authority, "git_snapshot", None, automatic, self.caller)
        self.assertEqual(choice.action, "bind_and_run")
        prepared = Mock(authority=authority, choice=choice)
        for state, matches, code, reason, action in (
            ("terminal", False, "target_stale", "target_stale", "inspect_saved_target"),
            ("pending", True, "runner_state_invalid", "runner_state_unknown", "inspect_required_state"),
        ):
            recheck_result = dict(state=state, basis_matches=matches), None

            def recheck(db, **kwargs):
                self.assertTrue(db.in_transaction)
                return recheck_result

            with (self.subTest(state=state),
                  patch.object(execution, "read_execution_snapshot", side_effect=recheck),
                  patch.object(runner, "persist_prepared_review_target_capture") as persist):
                with self.assertRaises(runner.VerificationRunnerServiceError) as held:
                    runner._persist_launch_intent(self.target, prepared, caller=self.caller, admission=automatic)
                self.assertEqual(held.exception.code, code)
                self.assertEqual(held.exception.guidance, dict(
                    runner="on", verification="unavailable", review="unavailable", completion="unavailable",
                    reason=reason, next_action=action,
                ))
                persist.assert_not_called()
            snapshots = [(None, None), recheck_result]
            with (self.subTest(state=state, route="receipt"),
                  patch.object(execution, "read_execution_snapshot", side_effect=snapshots) as reads):
                payload, guidance = self.capture("--records-only", exit_code=2)
                self.assertEqual(payload["errors"][0]["code"], code)
                self.assertEqual((guidance["runner"], guidance["reason"], guidance["next_action"]),
                                 ("on", reason, action))
                self.assertEqual(reads.call_count, 2)
        self.assertEqual(self.current_task(), before)
        self.assertEqual(self.state(), approved)
        self.admission.link_attempt.assert_not_called()

    def test_selection_releases_the_authorized_snapshot_before_the_physical_permission_read(self):
        selected = self.approve(selected=True)
        authority = runner._read_authority(self.target, self.task)
        read_grant = execution.setup.read_runner_choice

        def inspect(repo, skill):
            # A rollback-journal reader would block this unrelated commit.
            with closing(connect_existing(self.db, timeout=0)) as db, db:
                add_task(db, self.target.project, title="Unrelated", **TASK)
            return read_grant(repo, skill)

        for automatic in (False, True):
            right = Mock(return_value=True)
            admission = replace(self.admission, automatic=automatic, require_right=right)
            with (self.subTest(automatic=automatic),
                  patch.object(execution, "read_execution_snapshot", wraps=execution.read_execution_snapshot) as graph,
                  patch.object(store, "_lookup", wraps=store._lookup) as procedure_read,
                  patch.object(execution.setup, "read_runner_choice", side_effect=inspect) as grant):
                choice = runner._candidate_choice(self.target, authority, "git_snapshot", None, admission, self.caller)
                right.assert_called_once_with(graph.call_args.args[0], "reservation")
                graph.assert_called_once()
                procedure_read.assert_called_once_with(graph.call_args.args[0], *self.key)
                grant.assert_called_once()
                self.assertEqual((choice.action, choice.state), ("run", selected))

    def test_procedure_change_during_permission_read_still_blocks_receipt_capture(self):
        before = self.current_task()
        read_grant = execution.setup.read_runner_choice

        def inspect(repo, skill):
            self.approve(selected=True)
            return read_grant(repo, skill)

        with patch.object(execution.setup, "read_runner_choice", side_effect=inspect) as grant:
            refused, guidance = self.capture("--records-only", exit_code=2)
        grant.assert_called_once()
        self.assertEqual(refused["errors"][0]["code"], "target_stale")
        self.assertEqual((guidance["runner"], guidance["reason"]), ("on", "target_stale"))
        self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()

    def test_receipt_capture_reports_the_locked_permission_without_renewing_authority(self):
        before = self.current_task()
        for observation, expected in ((execution.setup.RunnerChoice(False, "a" * 32), "off"),
                                      (execution.setup.RunnerChoice(None, None), "undecided"),
                                      (OSError("private detail"), "unknown")):
            with (self.subTest(expected=expected),
                  patch.object(execution, "_locked_grant", side_effect=[observation]) as locked,
                  patch.object(runner, "read_runner_choice", wraps=runner.read_runner_choice) as read):
                payload, guidance = self.capture("--records-only", exit_code=2)
                locked.assert_called_once()
                read.assert_called_once()
                self.assertEqual(payload["errors"][0]["code"], "target_stale")
                self.assertNotIn("private detail", json.dumps(payload))
                self.assertEqual(guidance, dict(
                    runner=expected, verification="unavailable", review="unavailable", completion="unavailable",
                    reason="authorization_unconfirmed", next_action="confirm_execution_right",
                ))
        self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_unavailable_packet_blocks_review_without_replacing_a_known_review_obstruction(self):
        self.assertTrue(self.edit("--verification-not-required", "Documentation only").ok)
        ready = Operation("available")
        missing = Operation("unavailable", "connection_missing", "inspect_connection")
        for review, json_output in ((ready, True), (None, False), (missing, False)):
            self.admission = replace(self.admission, review=review, completion=ready)
            with self.subTest(review=review), patch.object(cli, "REVIEW_PACKET_MAX_BYTES", 1):
                saved, guidance = self.capture(verification="available", json_output=json_output)
                self.assertTrue(saved["ok"])
                data = saved["data"]
                self.assertEqual(data["verification_route"], "not_required")
                preparation = data["review_preparation"]
                self.assertEqual(preparation["status"], "failed")
                self.assertIsNone(preparation["packet"])
                self.assertEqual(preparation["errors"][0]["code"], "review_packet_too_large")
                self.assertEqual((guidance["review"], guidance["completion"]), ("unavailable", "unavailable"))
                expected = (("connection_missing", "inspect_connection") if review == missing else
                            ("review_packet_too_large", "inspect_review_preparation"))
                self.assertEqual((guidance["reason"], guidance["next_action"]), expected)

    def test_target_command_reports_receipt_hold_and_missing_execution_authority(self):
        self.approve(selected=True)
        before = self.current_task()
        denied, guidance = self.capture("--records-only", exit_code=2)
        self.assertFalse(denied["ok"])
        self.assertEqual(denied["errors"][0]["code"], "runner_execution_requires_authorization")
        self.assertEqual(guidance["reason"], "runner_execution_requires_authorization")
        self.assertEqual(guidance["next_action"], "confirm_execution_right")
        self.assertEqual(self.current_task(), before)
        busy = runner.VerificationRunnerLifecycleError("runner_busy")
        with (patch.object(runner, "_prepare_material", return_value=Mock()),
              patch.object(runner, "zero_wait_runner_lock", side_effect=busy)):
            refused, guidance = self.capture(exit_code=2)
        self.assertEqual(refused["errors"][0]["code"], busy.code)
        self.assertEqual((guidance["runner"], guidance["reason"], guidance["next_action"]),
                         ("on", busy.code, "inspect_required_state"))
        self.assertEqual(self.current_task(), before)
        self.approve(value=procedure("replacement"))
        held, guidance = self.capture(exit_code=2)
        self.assertFalse(held["ok"])
        self.assertEqual(guidance["reason"], "selection_invalidated")
        self.assertEqual(guidance["next_action"], "confirm_reselection_or_detach")
        self.assertEqual(self.current_task(), before)
        self.detach()
        saved, guidance = self.capture()
        self.assertTrue(saved["ok"], saved["errors"])
        self.assertEqual(saved["data"]["verification_route"], "receipt_required")
        self.assertEqual(guidance["next_action"], "record_manual_verification")
        current = self.current_task()
        self.assertEqual(current["review_target_generation"], before["review_target_generation"] + 1)
        self.assertEqual(current["review_target_runner_basis_version"], 0)
        self.assertEqual(self.state().selection, "unbound")
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_guidance_distinguishes_an_explicit_waiver_from_an_omitted_expectation(self):
        missing = Operation("unavailable", "connection_missing", "inspect_connection")

        with patch("task_governance_tool.setup_runner_choice.read_runner_choice",
                   side_effect=AssertionError("unnecessary permission probe")) as probe:
            for waiver in (True, False):
                options = ("--verification-not-required", "Documentation only") if waiver else ("--verification", " ")
                self.assertTrue(self.edit(*options).ok)
                self.admission = replace(self.admission, automatic=True, review=missing)
                before = self.current_task()
                refused, automatic = self.capture(exit_code=2)
                self.assertEqual(refused["errors"][0]["code"], "runner_state_invalid")
                self.assertEqual(self.current_task(), before)
                self.assertEqual(automatic["runner"], "unknown")
                self.assertEqual(automatic["reason"], "verification_not_required" if waiver
                                 else "verification_requirement_unspecified")

                self.admission = replace(self.admission, automatic=False)
                with patch.object(self, "admission", replace(self.admission, require_right=self.change_index_at_capture)):
                    _, stale = self.capture("--records-only", exit_code=2)
                self.assertEqual(stale["reason"], "target_stale")
                self.assertEqual(self.current_task(), before)
                saved, guidance = self.capture(verification="available" if waiver else "unavailable")
                self.assertTrue(saved["ok"])
                data = saved["data"]
                self.assertEqual(data["verification_route"], "not_required" if waiver else "blocked")
                self.assertEqual(data["blocking_code"], None if waiver else "verification_requirement_unspecified")
                self.assertEqual(data["review_preparation"]["status"], "ready" if waiver else "not_applicable")
                self.assertEqual(guidance["runner"], "unknown")
                self.assertEqual(guidance["reason"], "connection_missing" if waiver
                                 else "verification_requirement_unspecified")
                self.assertEqual(guidance["next_action"], "inspect_connection" if waiver else "declare_verification")
                self.assertEqual((guidance["review"], guidance["completion"]), ("unavailable", "unavailable"))
        probe.assert_not_called()
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_denied_right_preserves_validation_error_and_last_known_permission(self):
        before = self.current_task()
        for denied, grant in (("reservation", "unknown"), ("capture", "on")):
            self.admission = replace(self.admission, require_right=lambda db, phase: phase != denied)
            with patch.object(execution.setup, "read_runner_choice", wraps=execution.setup.read_runner_choice) as probe:
                payload, guidance = self.capture(exit_code=1)
            self.assertEqual(probe.call_count, 0 if denied == "reservation" else 1)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["errors"][0]["code"], "target_stale")
            self.assertEqual(guidance, dict(
                runner=grant, verification="unavailable", review="unavailable", completion="unavailable",
                reason="authorization_unconfirmed", next_action="confirm_execution_right",
            ))
            self.assertIsNone(payload["data"]["task"])
            self.assertEqual(self.current_task(), before)
        self.admission.link_attempt.assert_not_called()
        self.admission.resolve_attempt.assert_not_called()

    def test_preparation_drift_preserves_pass_and_completion_reads_only_the_captured_procedure(self):
        def pass_once(request):
            yield 1
            with process._current_deployment_launch_guard()():
                pass
            policy = request.runner_policy_digest
            auxiliary = None if policy in RUNNER_POSIX_POLICY_DIGESTS else 1
            observed = process.RunnerProcessStepResultV1(1, "pass", None, "launched", 1, auxiliary, auxiliary, policy)
            return process._result(request, outcome="pass", reason=None, launch_state="launched",
                                   failed_step_ordinal=None, duration_ms=1, steps=(observed,),
                                   process_zero=True, handles_closed=True, raw_output_discarded=True)

        self.approve(selected=True)
        ready = Operation("available")
        self.admission = replace(self.admission, review=ready, completion=ready)
        stale = cli.ReviewPacketError("review_packet_stale", "review context changed")
        with (patch.object(process, "iter_process_request", pass_once),
              patch.object(cli, "prepare_review_packet", side_effect=stale) as prepare):
            saved, guidance = self.capture(verification="available")
        prepare.assert_called_once()
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["data"]["verification_route"], "runner_pass")
        self.assertIsNone(saved["data"]["blocking_code"])
        self.assertEqual(saved["data"]["review_preparation"]["status"], "failed")
        self.assertEqual(guidance, dict(
            runner="on", verification="available", review="unavailable", completion="unavailable",
            reason=stale.code, next_action="inspect_saved_target",
        ))
        with closing(connect_existing(self.db)) as db:
            with db:
                other = add_task(db, self.target.project, title="Unrelated", **TASK).task
            with writer(db):
                store.update(db, self.key[0], other["task_id"], expected=None,
                             approved=procedure("other"), action="replace")
        task = self.current_task()
        with patch.object(store, "_decode", wraps=store._decode) as decoded:
            selected = runner.select_current_verification_runner_basis(self.target, task=task)
        self.assertEqual(selected.mode, "runner_observation")
        self.assertEqual({call.args[0]["task_id"] for call in decoded.call_args_list}, {self.task})
