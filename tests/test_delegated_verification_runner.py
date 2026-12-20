"""Real isolated Runner admission, fixed-target execution and lost ACK reconciliation."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Barrier, Event
from types import SimpleNamespace
import unittest
from unittest import mock
from uuid import uuid4

from tests.m14_test_support import _copy_current_skill, refresh_test_manifest, run_taskgov_internal
from tests.test_m242_runner_git import git
from tests.test_m242_runner_service import RunnerServiceFixture, row_counts
from task_governance_tool import delegated_verification as delegation, verification_runner_service as service
from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool.state_resolver import canonical_state_paths
from task_governance_tool.task_values import TaskValidationError


PARENT = CallerIdentity("e624004a-9fd3-485a-af0e-715b4d38e140")
OTHER = CallerIdentity("1e256ecd-81c4-46af-bff7-1dfbb81d28ba")


class DelegatedVerificationRunnerTests(unittest.TestCase):
    def setUp(self):
        scope = ExitStack()
        self.addCleanup(scope.close)
        self.fixture = RunnerServiceFixture(Path(scope.enter_context(tempfile.TemporaryDirectory())))
        f = self.fixture
        with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=PARENT):
            edited = run_taskgov_internal("task", "edit", f.task_id, "--status", "in_progress",
                                          "--repo", str(f.repo), "--db", str(f.db), "--json",
                                          maintenance_enabled=False)
        self.assertEqual(edited.returncode, 0, edited.stdout)
        install = f.repo / ".agents/skills"
        install.mkdir(parents=True)
        package = _copy_current_skill(install)
        f.target = replace(f.target, skill_root=package)
        (f.repo / ".gitignore").write_text("/.agents/\n", encoding="utf-8")
        git(f.repo, "add", ".gitignore")
        self.plan_path = package / "config/verification-runner.json"
        self.plan_path.parent.mkdir(exist_ok=True)
        authority = f.authority()
        self.plan = {
            "version": 1, "plan_id": "delegated-runner", "trusted_local": True,
            "entries": [{"task_id": f.task_id, "contract_revision": authority.task["current_contract_revision"],
                         "verification_expectation_digest": authority.verification_expectation_digest,
                         "verification_criterion_digest": authority.verification_criterion_digest, "coverage": "full",
                         "steps": [{"step_id": "check", "mode": "script", "entrypoint": "focused.py", "argv": [],
                                    "cwd": ".", "timeout_seconds": 20, "cpu_seconds": 10, "memory_mib": 192,
                                    "process_limit": 2, "output_byte_limit": 1048576}]}],
        }
        self.set_plan()
        self.attempt = service.new_delegated_runner_attempt_id()

    def set_plan(self):
        self.plan_path.write_text(json.dumps(self.plan), encoding="utf-8")

    def capture(self):
        basis, _ = service.capture_delegated_runner_preflight(self.fixture.target, self.fixture.task_id, caller=PARENT)
        return basis

    def run_once(self, basis, admitted, *, attempt=None):
        return service.run_delegated_verification(self.fixture.target, basis, caller=PARENT,
            attempt_id=attempt or self.attempt, on_admitted=admitted)

    def inspect(self, basis, *, attempt=None):
        return service.inspect_delegated_verification(self.fixture.target, basis, caller=PARENT,
                                                     attempt_id=attempt or self.attempt)

    def worker_fixture(self, basis, *, worker_review=None, auto_finalize=False):
        f = self.fixture
        f.target = replace(f.target, binding_path_hash=f.target.project.canonical_path_hash, binding_generation=1)
        paths = canonical_state_paths(f.target.skill_root, repo=f.repo)
        paths.review_wait_root.mkdir(parents=True)
        offer = delegation.Offer(basis, PARENT.require(), f.target.binding_path_hash, f.target.binding_generation,
            "reviews/initial", 2, delegation.git.branch(f.repo), self.attempt, str(uuid4()), worker_review,
            auto_finalize, "Review the successor" if auto_finalize else None)
        journal = delegation._journal(paths, offer.parent_id, basis.task_id, basis.target_generation)
        journal.create_offer(offer)
        worker = delegation.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(worker.close)
        host = mock.Mock(parent_thread_id=offer.parent_id)
        return worker, SimpleNamespace(paths=paths, target=f.target), journal, host

    def test_merge_started_under_runner_lock_blocks_delegated_t1(self):
        self.check_pre_t1_git_refusal("merge", "target_changed")

    def test_output_placement_retains_absence_and_parent_identity(self):
        f = self.fixture
        (f.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
        for change in ("destination", "parent"):
            parent = f.repo / "reviews" / change
            parent.mkdir(parents=True)
            destination = parent / "output"
            offer = SimpleNamespace(directory=destination.relative_to(f.repo).as_posix(), reviewers=2)
            _, confirm = delegation.files.observe_handoff_read(
                f.repo, lambda: delegation._require_offer_output_placement(f.repo, offer))
            confirm()
            if change == "destination":
                destination.mkdir()
                (destination / "other-owner.txt").write_bytes(b"Retained")
            else:
                retained = parent.with_name("retained-parent")
                self.assertTrue(parent.resolve().is_relative_to(f.repo.resolve()))
                self.assertTrue(retained.parent.resolve().is_relative_to(f.repo.resolve()))
                parent.rename(retained)
                parent.mkdir()
            with self.assertRaisesRegex(delegation.files.HandoffError, "handoff_file_changed"):
                confirm()
        self.assertFalse(any(row_counts(f.db).values()))

    def test_confirmed_ignore_refusal_allows_changed_material_after_contract_revision(self):
        self.check_prelaunch_refusal_after_contract_revision("handoff_ignore_required")

    def test_confirmed_unavailable_refusal_allows_changed_material_after_contract_revision(self):
        self.check_prelaunch_refusal_after_contract_revision("target_unavailable")

    def test_rolled_back_automatic_claim_allows_only_a_fresh_verified_generation(self):
        self.check_prelaunch_refusal_after_contract_revision("runner_unavailable")

    def test_rolled_back_claim_with_retained_intent_blocks_reservation_and_launch(self):
        self.check_prelaunch_refusal_after_contract_revision("runner_unavailable", retained_intent=True)

    def rolled_back_claim(self, worker, scope, journal, host):
        import sqlite3

        before = row_counts(self.fixture.db)
        choices = {"review_wait": True, "review_answer_collection": True}
        turn = str(uuid4())
        with (mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(worker, "_handoff_enabled", return_value=True),
              mock.patch.object(worker, "_notify"),
              mock.patch.object(service, "run_process_request") as process):
            fault = sqlite3.OperationalError("database or disk is full")
            with mock.patch.object(service, "insert_verification_runner_resolution_locked", side_effect=fault) as insert:
                admission = Future()
                worker._work_owned(self.fixture.repo, scope, journal, host, turn, admission)
                reply = admission.result(timeout=2)
            insert.assert_called_once()
            self.assertEqual((reply["status"], reply["reason"]), ("failed", "runner_unavailable"))
            failed = journal.read()
            self.assertIsNone(failed.binding)
            # Reconciliation after storage recovers must never start the original attempt.
            replay = Future()
            worker._work_owned(self.fixture.repo, scope, journal, host, turn, replay)
            self.assertEqual(replay.result(timeout=2), reply)
            self.assertEqual(journal.read(), failed)
            process.assert_not_called()
        self.assertEqual(row_counts(self.fixture.db), before)
        return failed

    def check_prelaunch_refusal_after_contract_revision(self, reason, *, retained_intent=False):
        from contextlib import closing
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_finalization_subject import reserve_offer_subject
        from task_governance_tool.storage import connect_initialized_readonly

        f = self.fixture
        first = self.capture()
        self.run_once(first, lambda *_: None)
        self.assertEqual(self.inspect(first).status, "passed")
        (f.repo / "focused.py").write_text("# Refused before launch\nraise SystemExit(0)\n", encoding="utf-8")
        git(f.repo, "add", "focused.py")
        self.attempt = service.new_delegated_runner_attempt_id()
        old_basis = self.capture()
        worker, scope, original, host = self.worker_fixture(old_basis, worker_review=WorkerReviewGrant(), auto_finalize=True)
        previous = original.read().offer
        reserve_offer_subject(scope.paths, previous)
        self.assertEqual(self.inspect(old_basis).status, "not_admitted")
        if reason == "runner_unavailable":
            (f.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
            state = self.rolled_back_claim(worker, scope, original, host)
            self.assertEqual(self.inspect(old_basis).status, "not_admitted")
        else:
            state = original.advance(original.read(), "claim", str(uuid4()))
            state = original.advance(state, "failed", reason)
        state = original.advance(state, "dispatch", str(uuid4()))
        if reason == "runner_unavailable":
            state = original.advance(state, "sent", "accepted")
            state = original.advance(state, "received", str(uuid4()))
        else:
            state = original.advance(state, "sent", "rejected")
        original_bytes = original.path.read_bytes()

        with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=PARENT):
            edited = run_taskgov_internal("task", "edit", f.task_id,
                "--contract-scope", "Exercise the explicitly revised Runner service generation.",
                "--contract-acceptance", "The service preserves the exact two-transaction boundary.",
                "--contract-authority-ref", f"user_instruction:{f.task_id}:2",
                "--contract-change-reason", "Fixture user explicitly approves the changed scope",
                "--repo", str(f.repo), "--db", str(f.db), "--json", maintenance_enabled=False)
        self.assertEqual(edited.returncode, 0, edited.stdout)
        authority = f.authority()
        self.assertEqual(authority.task["review_target_generation"], old_basis.target_generation)
        self.assertEqual(authority.task["review_target_kind"], "")
        entry = self.plan["entries"][0]
        entry.update(contract_revision=authority.task["current_contract_revision"],
                     verification_expectation_digest=authority.verification_expectation_digest,
                     verification_criterion_digest=authority.verification_criterion_digest)
        self.set_plan()
        (f.repo / "focused.py").write_text("# Legitimate later material\nraise SystemExit(0)\n", encoding="utf-8")
        git(f.repo, "add", "focused.py")
        (f.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
        basis = self.capture()
        self.assertGreater(basis.target_generation, old_basis.target_generation)
        before = row_counts(f.db)
        refs = git(f.repo, "show-ref", "--head").stdout
        with closing(connect_initialized_readonly(f.target)) as connection:
            observed = observe_original_runner(connection, basis.project_id, basis.task_id,
                                               old_basis.target_generation, progress=state)
            self.assertEqual((observed.state, observed.reason), ("not_admitted", reason))
            if reason == "runner_unavailable":
                legacy = replace(previous, auto_finalize=False, commit_message=None)
                for uncertain in (replace(state, offer=legacy), replace(state, phase="claiming", reason=None),
                                  replace(state, offer=replace(previous, parent_id=OTHER.require()))):
                    self.assertEqual(observe_original_runner(connection, basis.project_id, basis.task_id,
                        old_basis.target_generation, progress=uncertain).state, "unresolved")
            for conflict in (dict(progress=replace(state, binding="sha256:" + "a" * 64)),
                             dict(progress=state, preparation=object()), dict(progress=state, finalization=object())):
                self.assertEqual(observe_original_runner(connection, basis.project_id, basis.task_id,
                    old_basis.target_generation, **conflict).state, "unresolved")
            for ambiguous in ("target_changed", "handoff_unavailable"):
                self.assertEqual(observe_original_runner(connection, basis.project_id, basis.task_id,
                    old_basis.target_generation, progress=replace(state, reason=ambiguous)).state, "unresolved")
            wrong_owner = replace(state, offer=replace(previous, project_path_hash="0" * 64))
            self.assertEqual(observe_original_runner(connection, basis.project_id, basis.task_id,
                old_basis.target_generation, progress=wrong_owner).state, "unresolved")

        args = SimpleNamespace(task_id=f.task_id, commit_message="Verify the revised material", directory="reviews/next",
            reviewers=2, source_operation="target", launch_reviewers=True, reviewer_model="fixture",
            reviewer_effort="high", auto_finalize=True, rereview_of_generation=None,
            records_only=False, operation="prepare-finalization")
        choices = {"review_wait": True, "review_answer_collection": True}
        journal = delegation._journal(scope.paths, PARENT.require(), f.task_id, basis.target_generation)
        if retained_intent:
            from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository
            path = scope.paths.review_finalization_store(PARENT.require(), f.task_id, old_basis.target_generation)
            intent = FinalizationRecord(
                {**previous.handoff_basis(), "version": 1, "task_status": "in_progress",
                 "artifact_manifest_id": "tg_artifact_manifest_" + "b" * 16},
                "reviews/initial/packet.json", "a" * 64,
                ("reviews/initial/review-1.json", "reviews/initial/review-2.json"),
                previous.branch, commit_message=previous.commit_message)
            with FinalizationRepository(path).serial(initial=intent):
                pass
            intent_bytes = path.read_bytes()
        with (mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(delegation, "answer_collection_allowed", return_value=True)):
            if retained_intent:
                with self.assertRaisesRegex(delegation.files.HandoffError, "review_target_mismatch"):
                    delegation.prepare_offer(f.repo, args, PARENT)
                self.assertFalse(journal.path.exists())
                # Exercise authenticated intake independently of the reservation refusal.
                proposal = replace(previous, basis=basis, attempt_id=service.new_delegated_runner_attempt_id(),
                    directory=args.directory, commit_message=args.commit_message, notification_id=str(uuid4()))
                journal.create_offer(proposal)
                reserve_offer_subject(scope.paths, proposal)
            else:
                self.assertEqual(delegation.prepare_offer(f.repo, args, PARENT)["status"], "offered")
        self.assertEqual(row_counts(f.db), before)
        offered = journal.read()
        with (mock.patch.object(worker, "_handoff_enabled", return_value=True),
              mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(worker, "_reconcile", return_value=None) as reconcile,
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as process):
            admission = Future()
            turn = str(uuid4())
            worker._work_owned(f.repo, scope, journal, host, turn, admission)
            response = admission.result(timeout=2)
            if retained_intent:
                self.assertEqual((response["reason"], response["parent_may_end"]), ("handoff_unavailable", False))
                self.assertEqual(journal.read(), offered)
                self.assertEqual(path.read_bytes(), intent_bytes)
                self.assertEqual(row_counts(f.db), before)
                process.assert_not_called()
            else:
                self.assertEqual((response["status"], response["parent_may_end"]), ("accepted", True))
                attempt = offered.offer.attempt_id
                self.assertEqual(response["attempt_id"], attempt)
                terminal = self.inspect(basis, attempt=attempt)
                self.assertEqual(terminal.status, "passed")
                accepted = journal.read()
                self.assertEqual(accepted.binding, terminal.preparation_binding)
                reconcile.reset_mock()
                worker._work_owned(f.repo, scope, journal, host, turn, Future())
                self.assertEqual(reconcile.call_args.args[3], accepted)
                self.assertEqual(self.inspect(basis, attempt=attempt), terminal)
                self.assertEqual(row_counts(f.db)["verification_runner_attempts"], before["verification_runner_attempts"] + 1)
                process.assert_called_once()
        self.assertEqual(original.path.read_bytes(), original_bytes)
        self.assertEqual(git(f.repo, "show-ref", "--head").stdout, refs)

    def test_unknown_original_delivery_holds_reservation_and_authenticated_t1(self):
        self.check_original_unknown_result_delivery("unknown")

    def test_received_original_unknown_result_allows_changed_material(self):
        self.check_original_unknown_result_delivery("received")

    def test_rejected_original_unknown_result_allows_changed_material(self):
        self.check_original_unknown_result_delivery("rejected")

    def test_committing_unchanged_old_stage_blocks_successor_at_both_entries(self):
        self.check_original_unknown_result_delivery("accepted", same_material=True)

    def test_current_index_change_during_old_material_comparison_reports_target_change(self):
        self.check_original_unknown_result_delivery("accepted", comparison_error="changed")

    def test_current_index_change_between_material_reads_reports_target_change(self):
        self.check_original_unknown_result_delivery("accepted", comparison_error="changed_during_observation")

    def test_current_index_change_before_physical_seal_reports_target_change(self):
        self.check_original_unknown_result_delivery("accepted", comparison_error="seal_changed")

    def test_ignore_change_before_physical_seal_retains_permission_refusal(self):
        self.check_original_unknown_result_delivery("accepted", comparison_error="seal_ignore_changed")

    def test_unavailable_target_after_physical_seal_retains_unavailable(self):
        self.check_original_unknown_result_delivery("accepted", comparison_error="seal_unavailable")

    def test_unavailable_old_material_comparison_retains_reconciliation(self):
        self.check_original_unknown_result_delivery("accepted", comparison_error="unavailable")

    def check_original_unknown_result_delivery(self, delivery, *, same_material=False, comparison_error=None):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_finalization_capture import expected_capture
        from task_governance_tool.review_finalization_subject import reserve_offer_subject, subject_reference

        f = self.fixture
        old_failure = same_material or comparison_error is not None
        if old_failure:
            (f.repo / "focused.py").write_text("raise SystemExit(17)\n", encoding="utf-8")
            git(f.repo, "add", "focused.py")
        initial = self.capture()
        worker, scope, original, host = self.worker_fixture(initial, worker_review=WorkerReviewGrant(), auto_finalize=True)
        previous = original.read().offer
        reserve_offer_subject(scope.paths, previous)
        progress = original.advance(original.read(), "claim", str(uuid4()))
        with expected_capture(subject_reference(previous.handoff_basis(), previous.commit_message)):
            if old_failure:
                bindings = []
                self.run_once(initial, lambda _attempt, binding: bindings.append(binding), attempt=previous.attempt_id)
                binding, = bindings
                self.assertEqual(self.inspect(initial).status, "failed")
            else:
                _, prepared, _ = service._prepare_delegated(scope.target, f.task_id, PARENT)
                intent = service._persist_launch_intent(scope.target, prepared, caller=PARENT, attempt_id=previous.attempt_id)
                binding = intent.review.preparation_binding
                service._persist_cleanup_only(scope.target, intent.attempt)
        progress = original.advance(progress, "accepted", binding)
        progress = original.advance(progress, "failed", "verification_failed" if old_failure else "verification_unknown")
        progress = original.advance(progress, "dispatch", str(uuid4()))
        progress = original.advance(progress, "sent", delivery if delivery in ("accepted", "rejected") else "unknown")
        if delivery == "received":
            progress = original.advance(progress, "received", str(uuid4()))
        original_bytes = original.path.read_bytes()
        if old_failure:
            stage = git(f.repo, "ls-files", "--stage", "-z").stdout
            git(f.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--quiet", "-m", "Publish the unchanged reviewed material")
            self.assertEqual(git(f.repo, "ls-files", "--stage", "-z").stdout, stage)
            self.assertEqual(git(f.repo, "diff", "--cached", "--name-only").stdout, b"")
            if comparison_error is not None:
                (f.repo / "focused.py").write_text("raise SystemExit(18)\n", encoding="utf-8")
                git(f.repo, "add", "focused.py")
        else:
            (f.repo / "focused.py").write_text("raise SystemExit(17)\n", encoding="utf-8")
            git(f.repo, "add", "focused.py")
        (f.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
        basis = self.capture()
        args = SimpleNamespace(task_id=f.task_id, commit_message="Verify changed material", directory="reviews/next",
            reviewers=2, source_operation="target", launch_reviewers=True, reviewer_model="fixture",
            reviewer_effort="high", auto_finalize=True, rereview_of_generation=None,
            records_only=False, operation="prepare-finalization")
        choices = {"review_wait": True, "review_answer_collection": True}
        before = row_counts(f.db)
        refs = git(f.repo, "show-ref", "--head").stdout
        denied = delivery == "unknown" or same_material or comparison_error is not None
        from task_governance_tool import prior_notice_admission as history
        observe = history.observe_staged_git_manifest
        comparisons = []
        target_changed = comparison_error in ("changed", "changed_during_observation", "seal_changed")
        sealed = comparison_error in ("seal_changed", "seal_ignore_changed", "seal_unavailable")

        def changed_after_observation(*args, **kwargs):
            result = observe(*args, **kwargs)
            git(f.repo, "update-index", "--chmod=+x", "--", "focused.py")
            comparisons.append("changed")
            return result

        def changed_during_observation(*args, **kwargs):
            from task_governance_tool import artifact_manifest

            stream = artifact_manifest._stream_index_material
            observations = 0

            def read_index(*arguments, **options):
                nonlocal observations
                observations += 1
                if observations == 2:
                    git(f.repo, "update-index", "--chmod=+x", "--", "focused.py")
                    comparisons.append("changed")
                return stream(*arguments, **options)

            with mock.patch.object(artifact_manifest, "_stream_index_material", side_effect=read_index):
                return observe(*args, **kwargs)

        def probe():
            if sealed:
                stack = ExitStack()
                read_handoff = delegation._observe_delegated_handoff
                compare = history.staged_material_matches_earlier
                match = delegation.git.matching_snapshot
                compared = False

                def physical_read(repo, target, offer, read, **options):
                    return read_handoff(repo, replace(target, canonical_fixed=True), offer, read, **options)

                def after_compare(*arguments, **options):
                    nonlocal compared
                    result = compare(*arguments, **options)
                    if comparison_error == "seal_ignore_changed":
                        (f.repo / ".git/info/exclude").write_text("", encoding="utf-8")
                    else:
                        git(f.repo, "update-index", "--chmod=+x", "--", "focused.py")
                    compared = True
                    comparisons.append(comparison_error)
                    return result

                def match_target(*arguments, **options):
                    if compared and comparison_error == "seal_unavailable":
                        raise delegation.git.GitSnapshotError(
                            "invalid_review_evidence", "Git read unavailable", "review_target_value")
                    return match(*arguments, **options)

                stack.enter_context(mock.patch.object(delegation, "_observe_delegated_handoff", side_effect=physical_read))
                stack.enter_context(mock.patch.object(history, "staged_material_matches_earlier", side_effect=after_compare))
                stack.enter_context(mock.patch.object(delegation.git, "matching_snapshot", side_effect=match_target))
                return stack
            if comparison_error == "changed":
                return mock.patch.object(history, "observe_staged_git_manifest", side_effect=changed_after_observation)
            if comparison_error == "changed_during_observation":
                return mock.patch.object(history, "observe_staged_git_manifest", side_effect=changed_during_observation)
            if comparison_error == "unavailable":
                return mock.patch.object(history, "staged_material_matches_earlier",
                    side_effect=delegation.git.GitSnapshotError("invalid_review_evidence", "Git read unavailable",
                                                              "review_target_value"))
            return nullcontext()

        stage_before = git(f.repo, "ls-files", "--stage", "-z").stdout
        with (mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(delegation, "answer_collection_allowed", return_value=True), probe()):
            if denied:
                with self.assertRaisesRegex(delegation.files.HandoffError,
                        "review_target_mismatch" if same_material or target_changed else
                        "handoff_ignore_required" if sealed else "reconciliation_required") as refusal:
                    delegation.prepare_offer(f.repo, args, PARENT)
                if target_changed:
                    self.assertIsInstance(refusal.exception.__cause__, delegation.git.GitSnapshotMismatch)
                self.assertFalse(scope.paths.delegated_verification_store(PARENT.require(), f.task_id,
                                                                         basis.target_generation).exists())
            else:
                self.assertEqual(delegation.prepare_offer(f.repo, args, PARENT)["status"], "offered")
        if target_changed or sealed:
            git(f.repo, "update-index", "--chmod=-x", "--", "focused.py")
            self.assertEqual(git(f.repo, "ls-files", "--stage", "-z").stdout, stage_before)
            (f.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
        journal = delegation._journal(scope.paths, PARENT.require(), f.task_id, basis.target_generation)
        if denied:
            proposal = replace(previous, basis=basis, attempt_id=service.new_delegated_runner_attempt_id(),
                directory=args.directory, commit_message=args.commit_message, notification_id=str(uuid4()))
            journal.create_offer(proposal)
            reserve_offer_subject(scope.paths, proposal)
        offered = journal.read()
        with (mock.patch.object(worker, "_handoff_enabled", return_value=True),
              mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(worker, "_reconcile", return_value=None),
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as process, probe()):
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, str(uuid4()), admission)
            response = admission.result(timeout=2)
        after = row_counts(f.db)
        if denied:
            self.assertEqual((response["parent_may_end"], response["reason"]),
                             (False, "target_changed" if target_changed else
                              "handoff_ignore_required" if comparison_error == "seal_ignore_changed" else
                              "handoff_unavailable" if same_material or sealed else "reconciliation_required"))
            self.assertEqual(after, before)
            self.assertEqual(journal.read(), offered)
            process.assert_not_called()
        else:
            self.assertEqual((response["status"], response["parent_may_end"]), ("accepted", True))
            self.assertEqual(after["verification_runner_attempts"], before["verification_runner_attempts"] + 1)
            process.assert_called_once()
        self.assertEqual(original.path.read_bytes(), original_bytes)
        self.assertEqual(git(f.repo, "show-ref", "--head").stdout, refs)
        if sealed:
            self.assertEqual(comparisons, [comparison_error, comparison_error])
        elif target_changed:
            self.assertEqual(comparisons, ["changed", "changed"])

    def test_known_prior_runner_cleanup_guides_the_real_authenticated_admission(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_finalization_subject import reserve_offer_subject
        from task_governance_tool.verification_entry import hook_output

        fixture = self.fixture
        (fixture.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
        _, prepared, _ = service._prepare_delegated(fixture.target, fixture.task_id, PARENT)
        old = service._persist_launch_intent(fixture.target, prepared, caller=PARENT,
                                             attempt_id=service.new_delegated_runner_attempt_id())
        self.assertEqual(old.attempt.target_generation, 1)
        (fixture.repo / "focused.py").write_text("raise SystemExit(17)\n", encoding="utf-8")
        git(fixture.repo, "add", "focused.py")
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis, worker_review=WorkerReviewGrant(), auto_finalize=True)
        offered = journal.read()
        reserve_offer_subject(scope.paths, offered.offer)
        before = row_counts(fixture.db)
        branches = git(fixture.repo, "show-ref", "--head").stdout
        paths = service._runner_paths(scope.target)
        scope_id = (basis.task_id, basis.target_generation, self.attempt)
        with service.zero_wait_runner_lock(paths) as inventory:
            for successor in (("tg_task_" + "f" * 16, *scope_id[1:]),
                              (basis.task_id, old.attempt.target_generation, self.attempt),
                              (*scope_id[:2], old.attempt.verification_runner_attempt_id)):
                with self.assertRaises(service.VerificationRunnerServiceError) as fault:
                    service._deny_unresolved_attempt(scope.target, paths, inventory, allow_restart_cleanup=False,
                                                     successor=successor)
                self.assertEqual(fault.exception.code, "runner_state_invalid")
            with self.assertRaises(service.VerificationRunnerLifecycleError) as unknown:
                service._deny_unresolved_attempt(scope.target, paths, replace(inventory, attempt_ids=(self.attempt,)),
                                                 allow_restart_cleanup=False, successor=scope_id)
            self.assertEqual(unknown.exception.code, "runner_state_invalid")

        with (mock.patch.object(worker, "_handoff_enabled", return_value=True),
              mock.patch.object(delegation, "read_choices", return_value=(None, {
                  "review_wait": True, "review_answer_collection": True})),
              mock.patch.object(worker, "_reconcile", return_value=None) as reconcile,
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as process,
              mock.patch.object(delegation, "_observe_prior_admission", wraps=delegation._observe_prior_admission) as shared):
            admission = Future()
            actual_turn = str(uuid4())
            worker._work_owned(fixture.repo, scope, journal, host, actual_turn, admission)
            reply = admission.result(timeout=1)
            self.assertEqual((reply["status"], reply["reason"], reply["parent_may_end"]),
                             ("unavailable", "reconciliation_required", False))
            self.assertIn("元の検証試行", hook_output(reply)["systemMessage"])
            shared.assert_not_called()
            process.assert_not_called()
            reconcile.assert_not_called()
            self.assertEqual(journal.read(), offered)
            self.assertEqual(row_counts(fixture.db), before)
            self.assertEqual(git(fixture.repo, "show-ref", "--head").stdout, branches)

            host.require_active_parent.assert_called_once_with()
            self.assertEqual(host.method_calls, [mock.call.require_active_parent()])

            service._persist_cleanup_only(scope.target, old.attempt)
            retry = Future()
            worker._work_owned(fixture.repo, scope, journal, host, actual_turn, retry)
            self.assertEqual((retry.result(timeout=1)["status"], journal.read().phase), ("accepted", "accepted"))
            shared.assert_called_once()
            process.assert_called_once()
            self.assertEqual(self.inspect(basis).status, "failed")
            counts = row_counts(fixture.db)
            self.assertEqual(counts["verification_runner_attempts"], before["verification_runner_attempts"] + 1)
            self.assertEqual(git(fixture.repo, "show-ref", "--head").stdout, branches)

    def snapshot_intent(self):
        _, prepared, _ = service._prepare_delegated(self.fixture.target, self.fixture.task_id, PARENT)
        return service._persist_launch_intent(self.fixture.target, prepared, caller=PARENT,
                                              attempt_id=service.new_delegated_runner_attempt_id())

    def test_history_batch_matches_single_generation_and_reuses_only_one_snapshot(self):
        from contextlib import closing
        from task_governance_tool import verification_runner_repository as records
        from task_governance_tool.storage import connect_initialized_readonly

        intent = self.snapshot_intent()
        key = intent.attempt.project_id, intent.attempt.task_id, intent.attempt.target_generation
        with closing(connect_initialized_readonly(self.fixture.target)) as connection:
            expected_manifest = records.read_generation_manifest(connection, *key)
            expected_graph = records.read_verification_runner_generation_locked(connection,
                project_id=key[0], task_id=key[1], target_generation=key[2])
            with (records.runner_history_snapshot(connection, *key[:2], key[2]),
                  mock.patch.object(records, "_validated_verification_runner_graph",
                                    wraps=records._validated_verification_runner_graph) as validate):
                for _ in range(2):
                    self.assertEqual(records.read_generation_manifest(connection, *key), expected_manifest)
                    self.assertEqual(records.read_verification_runner_generation_locked(connection,
                        project_id=key[0], task_id=key[1], target_generation=key[2]), expected_graph)
                self.assertTrue(records._history_snapshot.get().same_epoch())
                self.assertEqual(validate.call_count, 1)
            self.assertIsNone(records._history_snapshot.get())

    def test_history_batch_expires_after_write_and_transaction_restart(self):
        from contextlib import closing
        from task_governance_tool import verification_runner_repository as records
        from task_governance_tool.storage import connect_initialized

        intent = self.snapshot_intent()
        key = intent.attempt.project_id, intent.attempt.task_id, intent.attempt.target_generation
        with closing(connect_initialized(self.fixture.target)) as connection:
            connection.execute("BEGIN")
            with records.runner_history_snapshot(connection, *key[:2], key[2]):
                expected = records.read_generation_manifest(connection, *key)
                snapshot = records._history_snapshot.get()
                self.assertTrue(snapshot.same_epoch())
                connection.execute("WITH selected(value) AS (VALUES (1)) SELECT value FROM selected").fetchall()
                self.assertTrue(snapshot.same_epoch())
                connection.execute("UPDATE tasks SET title=title WHERE task_id=?", (key[1],))
                self.assertFalse(snapshot.same_epoch())
                self.assertEqual(records.read_generation_manifest(connection, *key), expected)
                connection.rollback()
                connection.execute("BEGIN")
                self.assertFalse(snapshot.same_epoch())
                self.assertEqual(records.read_generation_manifest(connection, *key), expected)

    def test_history_batch_does_not_keep_facts_after_a_transient_factory_change(self):
        from contextlib import closing
        from task_governance_tool import verification_runner_repository as records
        from task_governance_tool.storage import connect_initialized_readonly

        intent = self.snapshot_intent()
        key = intent.attempt.project_id, intent.attempt.task_id, intent.attempt.target_generation
        with closing(connect_initialized_readonly(self.fixture.target)) as connection:
            with records.runner_history_snapshot(connection, *key[:2], key[2]):
                expected = records.read_generation_manifest(connection, *key)
                snapshot = records._history_snapshot.get()
                self.assertTrue(snapshot.same_epoch())
                connection.text_factory = bytes
                connection.text_factory = str
                self.assertFalse(snapshot.same_epoch())
                self.assertEqual(records.read_generation_manifest(connection, *key), expected)

    def test_subject_reservation_appearing_under_runner_lock_blocks_delegated_t1(self):
        from task_governance_tool.review_finalization_subject import reserve_offer_subject
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        offer = journal.read().offer
        other = replace(basis, target_value="sha256:" + "f" * 64)
        reserve_offer_subject(scope.paths, replace(offer, basis=other, commit_message="Review another change"))
        revalidate = service._revalidate_prepared_runner

        def reserve_after_claim(*args, **kwargs):
            prepared = revalidate(*args, **kwargs)
            self.assertEqual(journal.read().phase, "claiming")
            reserve_offer_subject(scope.paths, replace(offer, commit_message="Review the selected change"))
            return prepared

        with (mock.patch.object(delegation, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(service, "_revalidate_prepared_runner", side_effect=reserve_after_claim) as preflight,
              mock.patch.object(service, "run_process_request") as process,
              mock.patch.object(worker, "_notify")):
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, str(uuid4()), admission)
            reply = admission.result(timeout=1)
        self.assertFalse(reply["parent_may_end"])
        self.assertEqual((reply["status"], journal.read().reason), ("failed", "handoff_unavailable"))
        preflight.assert_called_once()
        process.assert_not_called()
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 0)
        self.assertEqual(f.authority().task["review_target_generation"], 0)
        self.assertEqual(self.inspect(basis).status, "not_admitted")

    def test_unreadable_merge_marker_under_runner_lock_requires_target_reconciliation(self):
        self.check_pre_t1_git_refusal("unreadable_merge", "target_unavailable")

    def test_unreadable_branch_under_runner_lock_requires_target_reconciliation(self):
        self.check_pre_t1_git_refusal("unreadable_branch", "target_unavailable")

    def test_runner_git_read_failure_during_locked_revalidation_requires_target_reconciliation(self):
        self.check_pre_t1_git_refusal("unreadable_runner_target", "target_unavailable")

    def test_unreadable_merge_reason_survives_journal_write_contention(self):
        self.check_pre_t1_git_refusal("unreadable_merge", "target_unavailable", busy_writes=2)

    def check_pre_t1_git_refusal(self, change, reason, *, busy_writes=0):
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        offer = journal.read().offer
        original, receipt = str(uuid4()), str(uuid4())
        host.read_parent.return_value = ChildTurn(offer.parent_id, original, "completed", "idle")
        host.send_direct_probe.return_value = "accepted"
        host.observe_receipt.return_value = receipt
        config = SimpleNamespace(repo=f.repo, server_path=f.repo / "server", codex_home=f.repo, timezone="UTC")
        marker = f.repo / ".git" / "MERGE_HEAD"
        lstat = Path.lstat
        revalidate = service._revalidate_prepared_runner

        def read_except_marker(path):
            if path == marker:
                raise PermissionError("cannot observe merge marker")
            return lstat(path)

        def before_t1(*args, **kwargs):
            if change == "unreadable_runner_target":
                from task_governance_tool import verification_runner_git
                observe = verification_runner_git.observe_staged_git_manifest
                with mock.patch.object(verification_runner_git, "observe_staged_git_manifest",
                                       side_effect=lambda repo: observe(repo / "absent-worktree")):
                    return revalidate(*args, **kwargs)
            prepared = revalidate(*args, **kwargs)
            if change == "merge":
                marker.write_text(basis.target_base_revision + "\n", encoding="ascii")
            elif change == "unreadable_merge":
                faults.enter_context(mock.patch.object(Path, "lstat", read_except_marker))
            else:
                match = delegation.git.matching_snapshot
                faults.enter_context(mock.patch.object(delegation.git, "matching_snapshot",
                    side_effect=lambda repo, **binding: match(repo / "absent-worktree", **binding)))
            return prepared

        with (ExitStack() as faults, mock.patch.object(delegation, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(service, "_revalidate_prepared_runner", side_effect=before_t1) as preflight,
              mock.patch.object(service, "run_process_request") as process,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            if busy_writes:
                advance = journal.advance
                remaining = busy_writes
                def write_after_contention(state, event, value):
                    nonlocal remaining
                    if event == "failed" and remaining:
                        remaining -= 1
                        raise delegation.RepositoryError("writer_busy")
                    return advance(state, event, value)
                faults.enter_context(mock.patch.object(journal, "advance", side_effect=write_after_contention))
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, original, admission)
            response = admission.result(timeout=1)
            if busy_writes:
                self.assertEqual(remaining, 0)
                self.assertEqual((response["status"], response["reason"]), ("unavailable", "reconciliation_required"))
            else:
                self.assertEqual((response["status"], response["reason"]), ("failed", reason))
            self.assertFalse(response["parent_may_end"])
            self.assertEqual((journal.read().phase, journal.read().reason), ("received", reason))
            replay = worker.handle(config, {"task_id": basis.task_id, "target_generation": basis.target_generation,
                "attempt_id": self.attempt}, {"threadId": offer.parent_id, "turnId": receipt}, host_factory=lambda **_: host)
            self.assertEqual((replay["status"], replay["parent_may_end"], replay["reason"]), ("received", False, reason))
            guidance = "現在の対象と受付時の固定対象を照合" if reason == "target_changed" else "Gitの状態を読み取れることを確認"
            self.assertIn(guidance, replay["next_action"])
            host.prepare_failure.assert_called_once_with(offer.notification_id, parent_thread_id=offer.parent_id,
                task_id=basis.task_id, target_generation=basis.target_generation, target_value=basis.target_value,
                target_base_revision=basis.target_base_revision, reason=reason)
            host.send_direct_probe.assert_called_once_with(offer.notification_id)
            preflight.assert_called_once()
            self.assertEqual(self.inspect(basis).status, "not_admitted")
            self.assertEqual(sum(row_counts(f.db).values()), 0)
            process.assert_not_called()
            publish.assert_not_called()

    def test_publication_rechecks_opt_in_and_binding_after_pass_without_rerunning(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        choices = {"review_wait": True}
        prepared = "tg_review_preparation_" + "5" * 16
        issued = []

        def issue(*args, begin_publication, **kwargs):
            # Inject drift after Packet preparation, immediately before the first write.
            if publish.call_count == 1:
                choices["review_wait"] = False
            elif publish.call_count == 2:
                resolved.return_value = SimpleNamespace(target=replace(f.target,
                    binding_generation=f.target.binding_generation + 1))
            if begin_publication():
                issued.append(journal.read().phase)
                return {"preparation_id": prepared}
            return None

        with (mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(delegation, "resolve", return_value=scope) as resolved,
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as process,
              mock.patch.object(service, "inspect_delegated_verification",
                                wraps=service.inspect_delegated_verification) as inspect,
              mock.patch.object(delegation.maintenance, "run_post_commit_maintenance") as maintain,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=issue) as publish):
            for index in range(3):
                choices["review_wait"] = True
                resolved.return_value = scope
                admission = Future()
                worker._work_owned(f.repo, scope, journal, host, str(uuid4()), admission)
                response = admission.result(timeout=1)
                self.assertEqual((response["status"], response["parent_may_end"]),
                                 [("accepted", True), ("unavailable", False), ("ready", True)][index])
                self.assertEqual(response["attempt_id"], self.attempt)
                if index == 1:
                    self.assertEqual(response["reason"], "reconciliation_required")
                self.assertEqual(journal.read().phase, "accepted" if index < 2 else "ready")
                # Only the completed publication needs the final freshness check.
                self.assertEqual(inspect.call_count, (1, 2, 4)[index])
                self.assertEqual(issued, [] if index < 2 else ["publishing"])
            process.assert_called_once()
            maintain.assert_called_once()
        self.assertEqual(self.inspect(basis).status, "passed")
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)
        self.assertEqual(journal.read().preparation_id, prepared)

    def test_transient_reads_after_ack_recover_one_runner_and_publication(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        unresolved = {"binding", "journal"}
        original_read = journal.read_observation
        prepared = "tg_review_preparation_" + "5" * 16

        def resolve(*args, **kwargs):
            if maintain.called and "binding" in unresolved:
                unresolved.remove("binding")
                raise PermissionError()
            return scope

        def read():
            if maintain.called and "journal" in unresolved:
                unresolved.remove("journal")
                raise delegation.RepositoryError("state_unreadable")
            return original_read()

        def publish(*args, begin_publication, **kwargs):
            self.assertTrue(begin_publication())
            self.assertEqual(original_read().phase, "publishing")
            raise TimeoutError()  # The only publication's reply was lost.

        with (mock.patch.object(delegation.maintenance, "run_post_commit_maintenance") as maintain,
              mock.patch.object(delegation, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(delegation, "resolve", side_effect=resolve),
              mock.patch.object(journal, "read_observation", side_effect=read),
              mock.patch.object(worker._closed, "wait", return_value=False),
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as process,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=publish) as issue,
              mock.patch.object(worker, "_published_preparation", side_effect=[BlockingIOError(), prepared]) as lookup,
              mock.patch.object(worker, "_notify") as notify):
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, str(uuid4()), admission)
            self.assertEqual((admission.result(timeout=1)["status"], original_read().phase), ("accepted", "ready"))
            self.assertEqual((original_read().preparation_id, unresolved), (prepared, set()))
            self.assertEqual(lookup.call_count, 2)
            process.assert_called_once()
            maintain.assert_called_once()
            issue.assert_called_once()
            notify.assert_not_called()
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)

    def test_overlapping_recoveries_share_worker_decision_when_publication_is_refused(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        claimed = journal.advance(journal.read(), "claim", str(uuid4()))
        self.run_once(basis, lambda _, binding: journal.advance(claimed, "accepted", binding))
        saved = journal.read()
        # Keep the real fixed-target inspection outside the deadline that detects a
        # deadlocked pair of MCP calls. Neither caller changes the verified Runner graph.
        passed = self.inspect(basis)
        self.assertEqual((passed.status, passed.preparation_binding), ("passed", saved.binding))
        choices = {"review_wait": True}
        config = SimpleNamespace(repo=f.repo, server_path=f.repo / "server", codex_home=f.repo, timezone="UTC")
        args = {"task_id": basis.task_id, "target_generation": basis.target_generation, "attempt_id": self.attempt}
        meta = {"threadId": PARENT.require(), "turnId": str(uuid4())}
        waiters, publish_allowed = Barrier(3, timeout=10), Event()

        class ObservedAdmission(Future):
            def result(self, *args, **kwargs):
                waiters.wait()
                return super().result(*args, **kwargs)

        def refuse(*args, begin_publication, **kwargs):
            self.assertTrue(publish_allowed.wait(10))
            choices["review_wait"] = False
            self.assertFalse(begin_publication())
            return None

        with (mock.patch.object(delegation, "Future", ObservedAdmission),
              mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(service, "run_delegated_verification") as execute,
              mock.patch.object(service, "inspect_delegated_verification", return_value=passed) as inspect,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=refuse) as issue,
              ThreadPoolExecutor(2) as executor):
            calls = [executor.submit(worker.handle, config, args, meta, host_factory=lambda **_: host) for _ in range(2)]
            try:
                waiters.wait()
            finally:
                publish_allowed.set()
            for call in calls:
                response = call.result(timeout=10)
                self.assertEqual((response["status"], response["ok"], response["parent_may_end"]),
                                 ("unavailable", False, False))
                self.assertEqual(response["attempt_id"], self.attempt)
            issue.assert_called_once()
            inspect.assert_called_once_with(scope.target, basis, caller=PARENT, attempt_id=self.attempt)
            execute.assert_not_called()
        self.assertEqual(journal.read(), saved)

    def test_git_read_outages_after_pass_resume_the_same_publication(self):
        from task_governance_tool import review_packet, verification_runner_git as runner_git

        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        offer = journal.read().offer
        prepared = "tg_review_preparation_" + "7" * 16
        capture_entries = runner_git._capture_staged_entries
        capture_snapshot = delegation.git.capture_git_snapshot
        prepare_packet = review_packet.prepare_review_packet
        failures = {"accepted": 2, "matching": 1, "packet": 1, "packet_snapshot": 1, "publishing": 1}
        branch_and_merge_faults = [("accepted", "merge"), ("accepted", "branch"),
                                   ("publishing", "merge"), ("publishing", "branch")]
        phase = "runner"
        (f.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
        run = subprocess.run
        ignore_timeouts = []

        def read_git(args, **kwargs):
            if "check-ignore" in args and args[-1] == offer.directory + "/packet.json" and not ignore_timeouts:
                ignore_timeouts.append(journal.read().phase)
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return run(args, **kwargs)

        def after_pass(*args, **kwargs):
            nonlocal phase
            phase = "accepted"

        def packet(*args, **kwargs):
            nonlocal phase
            phase = "packet"
            try:
                return prepare_packet(*args, **kwargs)
            finally:
                phase = "accepted"

        def read_snapshot(repo):
            source = "packet_snapshot" if phase == "packet" else "matching"
            if phase != "runner" and failures[source]:
                failures[source] -= 1
                raise delegation.git.GitSnapshotError("invalid_review_evidence", "Git snapshot unavailable", "target")
            return capture_snapshot(repo)

        def publish(*args, **kwargs):
            nonlocal phase
            phase = "publishing"
            return {"preparation": {"route": "integrated", "preparation_id": prepared}}

        def read_entries(*args, **kwargs):
            if failures.get(phase):
                failures[phase] -= 1
                raise PermissionError()
            return capture_entries(*args, **kwargs)

        lstat = Path.lstat
        read_head = delegation.git._symbolic_head

        def read_marker(path):
            if path == f.repo / ".git" / "MERGE_HEAD" and branch_and_merge_faults[:1] == [(phase, "merge")]:
                branch_and_merge_faults.pop(0)
                raise PermissionError()
            return lstat(path)

        def read_branch(repo):
            if branch_and_merge_faults[:1] == [(phase, "branch")]:
                branch_and_merge_faults.pop(0)
                return read_head(repo / "absent-worktree")
            return read_head(repo)

        backoffs = []

        def wait(delay):
            backoffs.append((delay, journal.read().phase))
            self.assertLessEqual(len(backoffs), 11)
            return False

        with (mock.patch.object(delegation.maintenance, "run_post_commit_maintenance", side_effect=after_pass),
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(delegation, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(delegation, "monotonic", side_effect=lambda: sum(delay for delay, _ in backoffs)),
              mock.patch.object(runner_git, "_capture_staged_entries", side_effect=read_entries),
              mock.patch.object(Path, "lstat", read_marker),
              mock.patch.object(delegation.git, "_symbolic_head", side_effect=read_branch),
              mock.patch.object(delegation.git, "capture_git_snapshot", side_effect=read_snapshot),
              mock.patch.object(review_packet, "capture_git_snapshot", side_effect=read_snapshot),
              mock.patch.object(review_packet, "prepare_review_packet", side_effect=packet),
              mock.patch.object(subprocess, "run", side_effect=read_git),
              mock.patch.object(worker._closed, "wait", side_effect=wait),
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as execute,
              mock.patch("task_governance_tool.review_wait_basis.wait_basis", return_value={"ok": True, "basis": offer.handoff_basis()}),
              mock.patch("task_governance_tool.review_handoff_preparation._publish_packet", side_effect=publish) as issue,
              mock.patch.object(worker, "_published_preparation", return_value=prepared),
              mock.patch.object(worker, "_notify") as notify):
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, str(uuid4()), admission)
            self.assertEqual(admission.result(timeout=1)["status"], "accepted")
            result = journal.read()
            self.assertEqual((result.phase, result.preparation_id, result.offer.attempt_id), ("ready", prepared, self.attempt))
            self.assertEqual(branch_and_merge_faults, [])
            self.assertEqual(ignore_timeouts, ["accepted"])
            self.assertEqual(backoffs, [(delay, "accepted") for delay in (1, 2, 4, 8, 16, 30, 30, 30)]
                                      + [(30, "publishing")] * 3)
            execute.assert_called_once()
            issue.assert_called_once()
            notify.assert_not_called()
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)

    def test_plan_git_timeout_after_pass_recovers_one_preparation(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        offer = journal.read().offer
        prepared = "tg_review_preparation_" + "8" * 16
        run = subprocess.run
        timed_out = []

        def read_git(args, **kwargs):
            if (maintain.called and not timed_out and "--error-unmatch" in args
                    and args[-1].endswith("/verification-runner.json")):
                state = journal.read()
                timed_out.append((state.phase, state.offer.attempt_id))
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return run(args, **kwargs)

        with (mock.patch.object(delegation.maintenance, "run_post_commit_maintenance") as maintain,
              mock.patch.object(delegation, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(subprocess, "run", side_effect=read_git),
              mock.patch.object(worker._closed, "wait", return_value=False) as wait,
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as execute,
              mock.patch("task_governance_tool.review_wait_basis.wait_basis", return_value={"ok": True, "basis": offer.handoff_basis()}),
              mock.patch("task_governance_tool.review_handoff_preparation._publication_paths"),
              mock.patch("task_governance_tool.review_handoff_preparation._publish_packet",
                         return_value={"preparation": {"route": "integrated", "preparation_id": prepared}}) as publish,
              mock.patch.object(worker, "_notify") as notify):
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, str(uuid4()), admission)
            self.assertEqual(admission.result(timeout=1)["status"], "accepted")
            self.assertEqual(timed_out, [("accepted", self.attempt)])
            wait.assert_called_once_with(1)
            saved = journal.read()
            self.assertEqual((saved.phase, saved.offer.attempt_id, saved.preparation_id), ("ready", self.attempt, prepared))
            execute.assert_called_once()
            publish.assert_called_once()
            notify.assert_not_called()
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)

        # The ordinary gate still refuses an unobservable Plan. Removing its
        # ignore rule is conclusive even though the staged Runner input is identical.
        from task_governance_tool import verification_runner_plan as plan_module
        task = f.authority().task
        with mock.patch.object(plan_module, "_plan_is_local_only", side_effect=plan_module.VerificationRunnerPlanGitUnavailable):
            self.assertEqual(service.select_current_verification_runner_basis(f.target, task=task).mode, "stale")
            with self.assertRaises(service.VerificationRunnerGitUnavailable):
                self.inspect(basis)
        (f.repo / ".gitignore").write_text("", encoding="utf-8")
        with mock.patch.object(worker, "_published_preparation", return_value=prepared):
            refused = worker._ready_reply(f.repo, f.target, saved, PARENT)
        self.assertEqual((refused["reason"], refused["parent_may_end"]), ("target_changed", False))

    def test_unreadable_git_preserves_the_attempt_when_wait_is_withdrawn(self):
        from task_governance_tool import verification_runner_git as runner_git

        f = self.fixture
        basis = self.capture()
        worker, scope, journal, _ = self.worker_fixture(basis)
        claimed = journal.advance(journal.read(), "claim", str(uuid4()))
        self.run_once(basis, lambda _, binding: journal.advance(claimed, "accepted", binding))
        accepted = journal.read()
        with (mock.patch.object(runner_git, "_capture_staged_entries", side_effect=PermissionError()),
              mock.patch.object(worker, "_delivery_enabled", side_effect=[True, False]),
              mock.patch.object(worker._closed, "wait", return_value=False) as wait,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            ordinary = service.select_current_verification_runner_basis(f.target, task=f.authority().task)
            self.assertEqual(ordinary.mode, "stale")
            reply = Future()
            self.assertIsNone(worker._reconcile(f.repo, scope.target, journal, accepted, PARENT, reply))
            self.assertEqual((reply.result()["parent_may_end"], reply.result()["reason"]),
                             (False, "reconciliation_required"))
            self.assertEqual(journal.read(), accepted)
            wait.assert_called_once_with(1)
            publish.assert_not_called()

    def test_policy_withdrawal_during_parent_admission_read_prevents_ack_and_launch(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        choices = {"review_wait": True}

        def active():
            if host.require_active_parent.call_count == 2:
                choices["review_wait"] = False

        host.require_active_parent.side_effect = active
        with (mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(service, "run_process_request") as process):
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, str(uuid4()), admission)
            self.assertFalse(admission.result(timeout=1)["parent_may_end"])
            self.assertEqual(journal.read().phase, "claiming")
            self.assertEqual(self.inspect(basis).status, "pending")
            process.assert_not_called()

    def test_representing_while_vetoed_worker_exits_cannot_reuse_first_ack(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        choices = {"review_wait": True}
        config = SimpleNamespace(repo=f.repo, server_path=f.repo / "server", codex_home=f.repo, timezone="UTC")
        args = {"task_id": basis.task_id, "target_generation": basis.target_generation, "attempt_id": self.attempt}
        meta = {"threadId": PARENT.require(), "turnId": str(uuid4())}
        first_returned, exiting, release = Event(), Event(), Event()
        work_owned = worker._work_owned

        def keep_lease_until_replay(*args):
            work_owned(*args)
            exiting.set()
            release.wait(10)

        def admitted_runner(_target, _basis, *, attempt_id, on_admitted, **kwargs):
            on_admitted(attempt_id, "sha256:" + "b" * 64)
            self.assertTrue(first_returned.wait(10))
            choices["review_wait"] = False
            return SimpleNamespace(changed_fields=[])

        with (mock.patch.object(delegation, "read_choices", return_value=(None, choices)),
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(worker, "_work_owned", side_effect=keep_lease_until_replay),
              mock.patch.object(service, "run_delegated_verification", side_effect=admitted_runner) as execute,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as issue):
            try:
                first = worker.handle(config, args, meta, host_factory=lambda **_: host)
                self.assertEqual((first["status"], first["parent_may_end"]), ("accepted", True))
                first_returned.set()
                self.assertTrue(exiting.wait(10))
                choices["review_wait"] = True
                replay = worker.handle(config, args, meta, host_factory=lambda **_: host)
                self.assertEqual((replay["status"], replay["parent_may_end"]), ("unavailable", False))
                self.assertEqual(replay["attempt_id"], self.attempt)
                self.assertEqual(journal.read().phase, "accepted")
            finally:
                first_returned.set()
                release.set()
                worker.close()
            execute.assert_called_once()
            issue.assert_not_called()

    def edit_priority(self):
        f = self.fixture
        with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=PARENT):
            edited = run_taskgov_internal("task", "edit", f.task_id, "--priority", "high",
                                          "--repo", str(f.repo), "--db", str(f.db), "--json",
                                          maintenance_enabled=False)
        self.assertEqual(edited.returncode, 0, edited.stdout)

    def ready_for_worker_review(self):
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis, worker_review=delegation.WorkerReviewGrant())
        claiming = journal.advance(journal.read(), "claim", str(uuid4()))
        self.run_once(basis, lambda _, binding: journal.advance(claiming, "accepted", binding))
        accepted = journal.read()
        passed = self.inspect(basis)
        self.assertEqual((passed.status, passed.preparation_binding), ("passed", accepted.binding))
        publishing = journal.advance(accepted, "publish", accepted.binding)
        ready = journal.advance(publishing, "ready", "tg_review_preparation_" + "5" * 16)
        return worker, scope, journal, host, ready

    def test_active_review_worker_rechecks_git_when_parent_presents_ready_again(self):
        f = self.fixture
        worker, scope, journal, host, ready = self.ready_for_worker_review()
        offer = ready.offer
        config = SimpleNamespace(repo=f.repo, server_path=f.repo / "server", codex_home=f.repo, timezone="UTC")
        args = {"task_id": offer.basis.task_id, "target_generation": offer.basis.target_generation,
                "attempt_id": offer.attempt_id}
        meta = {"threadId": offer.parent_id, "turnId": ready.parent_turn}
        reviewing, release = Event(), Event()

        def hold_reviews(*args, **kwargs):
            reviewing.set()
            release.wait(60)
            return None

        with (mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(delegation, "answer_collection_allowed", return_value=True),
              mock.patch.object(worker, "_published_preparation", return_value=ready.preparation_id),
              mock.patch("task_governance_tool.worker_review.run_reviews", side_effect=hold_reviews) as reviews):
            try:
                first = worker.handle(config, args, meta, host_factory=lambda **_: host)
                self.assertEqual((first["status"], first["parent_may_end"]), ("ready", True))
                self.assertTrue(reviewing.wait(10))
                active = worker._workers[journal.path]
                self.assertEqual(active.admission.result(timeout=0), first)
                git(f.repo, "switch", "-c", "changed-after-review-launch")
                replay = worker.handle(config, args, meta, host_factory=lambda **_: host)
                self.assertEqual((replay["reason"], replay["parent_may_end"], replay["preparation_id"]),
                                 ("target_changed", False, None))
                self.assertEqual(journal.read(), ready)
                self.assertIs(worker._workers[journal.path], active)
                reviews.assert_called_once()
            finally:
                release.set()
                worker.close()
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)

    def test_priority_changed_before_review_launch_notifies_the_preparation_refusal(self):
        from tests.test_delegated_verification_host import make_host
        from task_governance_tool.review_wait_runtime.delegated_verification_host import FAILURE_ACTIONS
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

        f = self.fixture
        worker, scope, journal, _, ready = self.ready_for_worker_review()
        offer = ready.offer
        self.edit_priority()
        host = make_host({"threadId": offer.parent_id, "turnId": ready.parent_turn})
        receipt = str(uuid4())
        with (mock.patch.object(host, "read_parent") as parent,
              mock.patch.object(host, "send_direct_probe", return_value="accepted") as send,
              mock.patch.object(host, "observe_receipt", return_value=receipt),
              mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(delegation, "answer_collection_allowed", return_value=True),
              mock.patch.object(worker, "_published_preparation", return_value=ready.preparation_id),
              mock.patch("task_governance_tool.worker_review.run_reviews") as launch):
            parent.return_value = ChildTurn(offer.parent_id, ready.parent_turn, "inProgress", "active")
            host.require_active_parent()
            parent.return_value = ChildTurn(offer.parent_id, ready.parent_turn, "completed", "idle")
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, ready.parent_turn, admission)
            reply = admission.result(timeout=1)
            self.assertEqual((reply["reason"], reply["parent_may_end"]), ("preparation_stale", False))
            saved = journal.read()
            self.assertEqual((saved.phase, saved.reason, saved.receipt), ("received", "preparation_stale", receipt))
            self.assertFalse(saved.review_results)
            launch.assert_not_called()
            send.assert_called_once_with(offer.notification_id)
            notice = json.loads(host._direct_prompt(offer.notification_id).split("\n", 1)[1])
            self.assertEqual((notice["parent_thread_id"], notice["reason"], notice["next_action"]),
                             (offer.parent_id, "preparation_stale", FAILURE_ACTIONS["preparation_stale"]))
            self.assertNotIn("review_issues", notice)
        self.assertEqual(self.inspect(offer.basis).status, "passed")
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)

    def test_successful_publication_rechecks_priority_before_ready(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, _ = self.worker_fixture(basis)
        claimed = journal.advance(journal.read(), "claim", str(uuid4()))
        self.run_once(basis, lambda _, binding: journal.advance(claimed, "accepted", binding))
        accepted = journal.read()

        def issue(*args, begin_publication, **kwargs):
            self.assertTrue(begin_publication())
            self.edit_priority()
            return {"preparation_id": "tg_review_preparation_" + "5" * 16}

        with (mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=issue) as publish):
            settled = worker._reconcile(f.repo, scope.target, journal, accepted, PARENT, Future())
        self.assertEqual((settled.phase, settled.reason, settled.preparation_id), ("failed", "preparation_stale", None))
        self.assertFalse(delegation._reply(settled)["parent_may_end"])
        publish.assert_called_once()

    def check_publication_git_drift(self, change):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, _ = self.worker_fixture(basis)
        claimed = journal.advance(journal.read(), "claim", str(uuid4()))
        self.run_once(basis, lambda _, binding: journal.advance(claimed, "accepted", binding))
        accepted = journal.read()
        preparation = "tg_review_preparation_" + "5" * 16

        def issue(*args, begin_publication, **kwargs):
            self.assertTrue(begin_publication())
            if change == "branch":
                git(f.repo, "switch", "-c", "other-publication")
            elif change == "merge":
                # Keep the staged tree fixed while introducing Git's pending-merge marker.
                (f.repo / ".git" / "MERGE_HEAD").write_text(basis.target_base_revision + "\n", encoding="ascii")
            else:
                (f.repo / "focused.py").write_text("print('changed during publication')\n", encoding="utf-8")
                git(f.repo, "add", "focused.py")
            return {"preparation_id": preparation}

        with (mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=issue) as publish):
            settled = worker._reconcile(f.repo, scope.target, journal, accepted, PARENT, Future())
        self.assertEqual(git(f.repo, "rev-parse", "HEAD").stdout.decode().strip(), basis.target_base_revision)
        self.assertEqual(self.inspect(basis).status, "stale" if change == "index" else "passed")
        self.assertEqual((settled.phase, settled.reason, settled.preparation_id), ("failed", "target_changed", None))
        self.assertFalse(delegation._reply(settled)["parent_may_end"])
        publish.assert_called_once()

        # A preparation already marked ready must reject the same Git state on replay.
        ready = accepted.advance("publish", accepted.binding).advance("ready", preparation)
        with mock.patch.object(worker, "_published_preparation", return_value=preparation):
            replay = worker._ready_reply(f.repo, scope.target, ready, PARENT)
        self.assertEqual((replay["reason"], replay["parent_may_end"], replay["preparation_id"]),
                         ("target_changed", False, None))

    def test_publication_rejects_a_branch_switch_at_the_same_commit(self):
        self.check_publication_git_drift("branch")

    def test_publication_rejects_a_merge_started_after_issuing_the_locator(self):
        self.check_publication_git_drift("merge")

    def test_publication_rejects_an_index_change_at_the_same_commit(self):
        self.check_publication_git_drift("index")

    def check_prepublication_refusal(self, change, reason):
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

        f = self.fixture
        if change in {"unreadable_output_ignore", "unignored_output"}:
            (f.repo / ".git/info/exclude").write_text("/reviews/\n", encoding="utf-8")
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        offer = journal.read().offer
        original, receipt = str(uuid4()), str(uuid4())
        host.read_parent.return_value = ChildTurn(offer.parent_id, original, "completed", "idle")
        host.send_direct_probe.return_value = "accepted"
        host.observe_receipt.return_value = receipt
        config = SimpleNamespace(repo=f.repo, server_path=f.repo / "server", codex_home=f.repo, timezone="UTC")
        observations = []

        def before_publication(*args, **kwargs):
            self.assertEqual(journal.read().phase, "accepted")
            if change == "branch":
                git(f.repo, "switch", "-c", "other-preparation")
            elif change == "detached":
                staged = git(f.repo, "ls-files", "--stage", "-z").stdout
                git(f.repo, "switch", "--detach", basis.target_base_revision)
                self.assertEqual(git(f.repo, "ls-files", "--stage", "-z").stdout, staged)
            elif change in {"unreadable_branch", "unreadable_output_ignore"}:
                observations.append(clock.return_value)
                host.prepare_failure.assert_not_called()
                if change == "unreadable_branch" and len(observations) == 1:
                    read_head = delegation.git._symbolic_head
                    faults.enter_context(mock.patch.object(delegation.git, "_symbolic_head",
                        side_effect=lambda repo: read_head(repo / "absent-worktree")))
            elif change == "unignored_output":
                (f.repo / ".git/info/exclude").write_text("", encoding="utf-8")
            elif change == "merge":
                (f.repo / ".git" / "MERGE_HEAD").write_text(basis.target_base_revision + "\n", encoding="ascii")
            elif change == "index":
                (f.repo / "focused.py").write_text("print('changed before publication')\n", encoding="utf-8")
                git(f.repo, "add", "focused.py")
            elif change == "intent_to_add":
                (f.repo / "pending.txt").write_text("pending\n", encoding="utf-8")
                git(f.repo, "add", "--intent-to-add", "pending.txt")
            elif change == "unmerged":
                oid = git(f.repo, "rev-parse", "HEAD:focused.py").stdout.strip()
                records = b"0 " + b"0" * len(oid) + b"\tfocused.py\n100644 " + oid + b" 2\tfocused.py\n"
                git(f.repo, "update-index", "--index-info", input_bytes=records)
                self.assertIn(b" 2\tfocused.py\0", git(f.repo, "ls-files", "--stage", "-z").stdout)
            elif change == "priority":
                self.edit_priority()
            else:
                return {"ok": False, "code": "wait_basis_unavailable"}
            return {"ok": True, "basis": offer.handoff_basis()}

        with (ExitStack() as faults, mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(delegation.maintenance, "run_post_commit_maintenance"),
              mock.patch.object(service, "run_process_request", wraps=service.run_process_request) as process,
              mock.patch("task_governance_tool.review_wait_basis.wait_basis", side_effect=before_publication) as check,
              mock.patch("task_governance_tool.review_handoff_preparation._publish_packet") as issue):
            if change in {"unreadable_branch", "unreadable_output_ignore"}:
                clock = faults.enter_context(mock.patch.object(delegation, "monotonic", return_value=0))
                faults.enter_context(mock.patch.object(worker._closed, "wait",
                    side_effect=lambda delay: setattr(clock, "return_value", 600)))
            if change == "unreadable_output_ignore":
                run = subprocess.run
                def unavailable(args, **kwargs):
                    if "check-ignore" in args and args[-1] == offer.directory + "/review-2.json":
                        raise subprocess.TimeoutExpired(args, kwargs["timeout"])
                    return run(args, **kwargs)
                faults.enter_context(mock.patch.object(subprocess, "run", side_effect=unavailable))
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, original, admission)
            self.assertEqual(admission.result(timeout=1)["status"], "accepted")
            saved = journal.read()
            self.assertEqual((saved.phase, saved.reason, saved.preparation_id), ("received", reason, None))
            replay = worker.handle(config, {"task_id": basis.task_id, "target_generation": basis.target_generation,
                "attempt_id": self.attempt}, {"threadId": offer.parent_id, "turnId": receipt}, host_factory=lambda **_: host)
            self.assertEqual((replay["reason"], replay["parent_may_end"]), (reason, False))
            if reason == "target_changed":
                self.assertIn("現在の対象と受付時の固定対象を照合", replay["next_action"])
            elif reason == "preparation_stale":
                self.assertIn("元の検証試行は合格", replay["next_action"])
                self.assertIn("レビュー資料を準備し直すか判断", replay["next_action"])
            elif reason == "git_reconciliation_required":
                self.assertIn("Gitの読み取りを復旧", replay["next_action"])
                self.assertIn("元のRunner試行とレビュー準備の公開状況を照合", replay["next_action"])
                self.assertEqual(observations, [0, 600])
            else:
                self.assertIn("発行状況を確認", replay["next_action"])
            host.prepare_failure.assert_called_once_with(offer.notification_id, parent_thread_id=offer.parent_id,
                task_id=basis.task_id, target_generation=basis.target_generation, target_value=basis.target_value,
                target_base_revision=basis.target_base_revision, reason=reason)
            host.send_direct_probe.assert_called_once_with(offer.notification_id)
            process.assert_called_once()
            self.assertEqual(check.call_count, len(observations) or 1)
            issue.assert_not_called()
        self.assertEqual(git(f.repo, "rev-parse", "HEAD").stdout.decode().strip(), basis.target_base_revision)
        self.assertFalse((f.repo / offer.directory).exists())
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)

    def test_branch_switch_before_publication_reports_target_change(self):
        self.check_prepublication_refusal("branch", "target_changed")

    def test_detached_head_before_publication_reports_target_change(self):
        self.check_prepublication_refusal("detached", "target_changed")

    def test_unreadable_branch_before_publication_notifies_original_parent_at_deadline(self):
        self.check_prepublication_refusal("unreadable_branch", "git_reconciliation_required")

    def test_unreadable_review_slot_ignore_notifies_original_parent_at_deadline(self):
        self.check_prepublication_refusal("unreadable_output_ignore", "git_reconciliation_required")

    def test_removing_the_output_ignore_rule_refuses_publication(self):
        self.check_prepublication_refusal("unignored_output", "handoff_unavailable")

    def test_malformed_intent_view_is_an_unavailable_snapshot_observation(self):
        from task_governance_tool.git_snapshot import GitSnapshotUnavailable
        basis = self.capture()
        repo = self.fixture.repo
        with (mock.patch("task_governance_tool.git_snapshot.read_intent_to_add_views",
                         return_value=(b"truncated", b"")), self.assertRaises(GitSnapshotUnavailable) as raised):
            delegation.git.matching_snapshot(repo, base=basis.target_base_revision,
                fingerprint=basis.target_value, expected_branch=delegation.git.branch(repo))
        self.assertEqual(raised.exception.code, "invalid_review_evidence")

    def test_pending_merge_before_publication_reports_target_change(self):
        self.check_prepublication_refusal("merge", "target_changed")

    def test_index_change_before_publication_reports_target_change(self):
        self.check_prepublication_refusal("index", "target_changed")

    def test_intent_to_add_before_publication_reports_target_change(self):
        self.check_prepublication_refusal("intent_to_add", "target_changed")

    def test_unmerged_index_before_publication_reports_target_change(self):
        self.check_prepublication_refusal("unmerged", "target_changed")

    def test_priority_change_during_packet_preparation_reports_stale_preparation(self):
        self.check_prepublication_refusal("priority", "preparation_stale")

    def test_unavailable_wait_basis_before_publication_reports_handoff_failure(self):
        self.check_prepublication_refusal("unavailable", "handoff_unavailable")

    def test_mismatch_after_publication_intent_checks_original_locator_without_reissuing(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, _ = self.worker_fixture(basis)
        claimed = journal.advance(journal.read(), "claim", str(uuid4()))
        self.run_once(basis, lambda _, binding: journal.advance(claimed, "accepted", binding))
        accepted = journal.read()

        def interrupt(*args, begin_publication, **kwargs):
            self.assertTrue(begin_publication())
            raise delegation.files.HandoffError("review_target_mismatch")

        with (mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(worker, "_published_preparation", return_value=None) as lookup,
              mock.patch.object(service, "run_delegated_verification") as execute,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=interrupt) as issue):
            settled = worker._reconcile(f.repo, scope.target, journal, accepted, PARENT, Future())
        self.assertEqual((settled.phase, settled.reason, settled.preparation_id), ("failed", "handoff_unavailable", None))
        lookup.assert_called_once_with(f.repo, accepted.offer, PARENT)
        issue.assert_called_once()
        execute.assert_not_called()

    def test_interrupted_publication_rejects_priority_drift_with_the_same_runner_pass(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, _ = self.worker_fixture(basis)
        claimed = journal.advance(journal.read(), "claim", str(uuid4()))
        self.run_once(basis, lambda _, binding: journal.advance(claimed, "accepted", binding))
        accepted = journal.read()
        passed = self.inspect(basis)
        self.assertEqual((passed.status, passed.preparation_binding), ("passed", accepted.binding))
        publishing = journal.advance(accepted, "publish", accepted.binding)

        select_basis = service.select_current_verification_runner_basis
        def change_during_inspection(*args, **kwargs):
            selection = select_basis(*args, **kwargs)
            if inspect_gate.call_count == 1:
                self.edit_priority()
            return selection

        with mock.patch.object(service, "select_current_verification_runner_basis", side_effect=change_during_inspection) as inspect_gate:
            current = self.inspect(basis)
            self.assertEqual(inspect_gate.call_count, 2)
        self.assertEqual(current.status, "passed")
        self.assertNotEqual(current.preparation_binding, publishing.binding)

        with (mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(worker, "_published_preparation", return_value="tg_review_preparation_" + "5" * 16),
              mock.patch.object(service, "run_delegated_verification") as execute,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            settled = worker._reconcile(f.repo, scope.target, journal, publishing, PARENT, Future())
        reply = delegation._reply(settled)
        self.assertEqual((reply["reason"], reply["parent_may_end"], reply["preparation_id"]),
                         ("preparation_stale", False, None))
        self.assertEqual(journal.read().phase, "failed")
        execute.assert_not_called()
        publish.assert_not_called()

    def test_recovery_rechecks_ready_saved_by_another_lease_owner(self):
        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        claiming = journal.advance(journal.read(), "claim", str(uuid4()))
        accepted = journal.advance(claiming, "accepted", "sha256:" + "b" * 64)
        publishing = journal.advance(accepted, "publish", accepted.binding)
        ready = journal.advance(publishing, "ready", "tg_review_preparation_" + "5" * 16)
        # An intake that observed accepted has now acquired the lease. The
        # competing worker's locator has no matching current Runner PASS.
        with (mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(service, "run_delegated_verification") as execute):
            admission = Future()
            worker._reconcile(f.repo, scope.target, journal, accepted, PARENT, admission)
            response = admission.result(timeout=1)
            self.assertEqual((response["status"], response["parent_may_end"], response["preparation_id"]),
                             ("unavailable", False, None))
            self.assertEqual(journal.read(), ready)
            execute.assert_not_called()

    def test_real_runner_pass_and_fail_use_committed_intent_before_launch(self):
        for exit_status, expected in ((0, "passed"), (7, "failed")):
            with self.subTest(exit_status=exit_status):
                f = self.fixture
                (f.repo / "focused.py").write_text(f"raise SystemExit({exit_status})\n", encoding="utf-8")
                git(f.repo, "add", "focused.py")
                self.attempt = service.new_delegated_runner_attempt_id()
                basis = self.capture()
                self.assertEqual(self.inspect(basis).status, "not_admitted")
                admissions = []
                def admitted(attempt, binding):
                    # A new reader sees T1 before the service has entered the process adapter.
                    self.assertEqual(attempt, self.attempt)
                    self.assertEqual(self.inspect(basis).status, "pending")
                    admissions.append(binding)
                result = self.run_once(basis, admitted)
                self.assertEqual(result.verification_route, "runner_pass" if expected == "passed" else "blocked")
                terminal = self.inspect(basis)
                self.assertEqual(terminal.status, expected)
                self.assertEqual(admissions, [result.preparation_binding])
                if expected == "passed":
                    self.assertEqual(terminal.preparation_binding, admissions[0])
                else:
                    self.assertEqual(terminal.reason, "step_nonzero")
                    self.assertEqual(result.blocking_code, terminal.reason)
                self.assertEqual(self.inspect(basis, attempt=service.new_delegated_runner_attempt_id()).status, "stale")
                before = row_counts(f.db)
                with self.assertRaises(service.VerificationRunnerServiceError):
                    self.run_once(basis, admitted)
                self.assertEqual(row_counts(f.db), before)

    def test_drift_and_ineligible_never_create_ordinary_target_or_launch(self):
        basis = self.capture()
        f = self.fixture
        with self.assertRaises(TaskValidationError):
            service.capture_delegated_runner_preflight(f.target, f.task_id, caller=OTHER)
        with mock.patch.object(service, "run_process_request") as process:
            with self.assertRaises(service.VerificationRunnerServiceError):
                service.run_delegated_verification(f.target, basis, caller=PARENT, attempt_id=self.attempt,
                    on_admitted=self.fail, cancel_signal=service.RunnerCancelSignal(True))
            for key, value in (("target_generation", basis.target_generation + 1),
                               ("target_base_revision", "1" * 40), ("execution_id", "tg_execution_" + "b" * 16),
                               ("execution_generation", basis.execution_generation + 1),
                               ("plan_digest", "sha256:" + "a" * 64)):
                with self.subTest(key=key), self.assertRaises(service.VerificationRunnerServiceError):
                    self.run_once(replace(basis, **{key: value}), lambda *_: self.fail("unexpected admission"))
            self.plan["entries"][0]["steps"][0]["timeout_seconds"] += 1
            self.set_plan()
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, self.fail)
            self.plan["entries"][0]["steps"][0]["timeout_seconds"] -= 1
            self.set_plan()
            # Same selected entry, different full Plan bytes.
            with self.plan_path.open("a", encoding="utf-8") as stream:
                stream.write("\n")
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, self.fail)
            self.set_plan()
            # A separately valid freshly manifested package also needs a fresh offer.
            skill = f.target.skill_root / "SKILL.md"
            original = skill.read_bytes()
            skill.write_bytes(original + b"\n")
            refresh_test_manifest(f.target.skill_root)
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, self.fail)
            skill.write_bytes(original)
            refresh_test_manifest(f.target.skill_root)
            (f.repo / "focused.py").write_text("raise SystemExit(9)\n", encoding="utf-8")
            git(f.repo, "add", "focused.py")
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, self.fail)
            self.plan["trusted_local"] = False
            self.set_plan()
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, self.fail)
            process.assert_not_called()
        self.assertEqual(f.authority().task["review_target_generation"], 0)
        self.assertEqual(sum(row_counts(f.db).values()), 0)

    def test_worker_shutdown_reaches_native_runner_after_admission(self):
        basis = self.capture()
        signal = service.RunnerCancelSignal()
        result = service.run_delegated_verification(self.fixture.target, basis, caller=PARENT,
            attempt_id=self.attempt, on_admitted=lambda *_: signal.request(), cancel_signal=signal)
        self.assertEqual(result.verification_route, "blocked")
        self.assertEqual(self.inspect(basis).reason, "cancelled")
        self.assertEqual(self.fixture.generation(basis.target_generation)["observation"].launch_state, "no_launch")

    def test_confirmed_missing_runtime_reports_manual_verification_to_original_parent(self):
        self.check_prelaunch_failure("observe_fixed_package_runtime",
            service.VerificationRunnerRuntimeError("runtime_unavailable", "Runtime unavailable"), "runtime_unavailable")

    def test_confirmed_setup_failure_reports_manual_verification_to_original_parent(self):
        self.check_prelaunch_failure("build_clean_environment",
            service.RunnerProcessError("process_setup_failed"), "process_setup_failed")

    def check_prelaunch_failure(self, fault_site, error, reason):
        import sqlite3
        from contextlib import closing
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

        f = self.fixture
        basis = self.capture()
        worker, scope, journal, host = self.worker_fixture(basis)
        original, receipt = str(uuid4()), str(uuid4())
        claiming = journal.advance(journal.read(), "claim", original)
        host.read_parent.return_value = ChildTurn(PARENT.require(), original, "completed", "idle")
        host.send_direct_probe.return_value = "accepted"
        host.observe_receipt.return_value = receipt
        config = SimpleNamespace(repo=f.repo, server_path=f.repo / "server.mjs", codex_home=f.repo, timezone="UTC")
        with (mock.patch.object(service, fault_site, side_effect=error),
              mock.patch.object(service, "run_process_request") as process,
              mock.patch.object(delegation, "resolve", return_value=scope),
              mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            result = self.run_once(basis, lambda _, binding: journal.advance(claiming, "accepted", binding))
            self.assertEqual((result.verification_route, result.blocking_code), ("receipt_required", None))
            self.assertEqual(self.inspect(basis), service.DelegatedRunnerObservation("not_launched", reason))
            admission = Future()
            worker._work_owned(f.repo, scope, journal, host, original, admission)
            offer = claiming.offer
            replay = worker.handle(config, {"task_id": basis.task_id, "target_generation": basis.target_generation,
                                  "attempt_id": self.attempt}, {"threadId": offer.parent_id, "turnId": receipt},
                                  host_factory=lambda **_: host)
        self.assertEqual((journal.read().phase, journal.read().reason), ("received", reason))
        self.assertEqual((replay["reason"], replay["parent_may_end"]), (reason, False))
        self.assertIn("手動で検証", replay["next_action"])
        self.assertIn("Verification Receipt", replay["next_action"])
        host.send_direct_probe.assert_called_once_with(offer.notification_id)
        host.prepare_failure.assert_called_once_with(offer.notification_id, parent_thread_id=offer.parent_id,
            task_id=basis.task_id, target_generation=basis.target_generation, target_value=basis.target_value,
            target_base_revision=basis.target_base_revision, reason=reason)
        process.assert_not_called()
        publish.assert_not_called()
        with closing(sqlite3.connect(f.db)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM verification_receipts").fetchone(), (0,))
        self.assertEqual(row_counts(f.db)["verification_runner_attempts"], 1)

    def test_lost_worker_after_t1_never_relaunches_or_claims_success(self):
        basis = self.capture()
        def interrupted(attempt, binding):
            raise RuntimeError("worker stopped after durable admission")
        with mock.patch.object(service, "run_process_request") as process:
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, interrupted)
            self.assertEqual(self.inspect(basis).status, "pending")
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, interrupted)
            self.assertEqual(self.inspect(basis).status, "pending")
            # Only the existing explicit restart operation can clean the old attempt.
            with self.assertRaises(service.VerificationRunnerServiceError):
                service.set_review_target_with_optional_runner(self.fixture.target, self.fixture.task_id,
                                                             kind="git_snapshot", caller=PARENT)
            self.assertEqual(self.inspect(basis).status, "cleanup_only")
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.run_once(basis, interrupted)
            process.assert_not_called()
        self.assertEqual(row_counts(self.fixture.db)["verification_runner_attempts"], 1)
