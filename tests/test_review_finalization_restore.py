"""A newer operational journal cannot replace restored core review evidence."""

from contextlib import ExitStack
import errno
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tests import test_review_finalization as original
from tests import test_review_handoff_preparation as fixtures
from tests import test_review_answer_installed_finalization as collected
from tests.test_review_results import encode, receipt
from tests import setup_restore_environment_support as restore_environment
from task_governance_tool import backup
from task_governance_tool import review_finalization as finalization


class RestoredFinalizationTests(fixtures.PreparationFixture):
    commit_subject = original.InstalledFinalizationTests.commit_subject
    git = fixtures.ReviewerMaterialTests.git
    committed_fixture = fixtures.ReviewerMaterialTests.committed_fixture
    prepared = original.InstalledFinalizationTests.prepared
    prepare_task = original.InstalledFinalizationTests.prepare_task
    invoke = original.InstalledFinalizationTests.invoke
    save = original.InstalledFinalizationTests.save
    service = original.InstalledFinalizationTests.service

    def prepare_restore(self, *, alternatives=True, finding=True):
        task, context = self.prepared()
        if alternatives:
            payload = json.loads((self.root / context["packet_path"]).read_bytes())["result_template"]
            payload["receipts"] = [receipt("alternative-a"), receipt("alternative-b")]
            added = subprocess.run([sys.executable, "-I", "-S", str(self.install.entrypoint),
                "review", "result", "add", task, "--json"], input=encode(payload),
                cwd=self.root, capture_output=True, check=False)
            self.assertEqual(added.returncode, 0, added.stdout or added.stderr)
        service = self.service(task)
        with backup.managed_backup_lock(service.resolution.target):
            backup.publish_setup_backup(service.resolution.target, 3)
        self.save(context, 0, finding=finding)
        self.save(context, 1)
        return task, context, service

    def restore_core(self):
        # Only this test's physically installed canonical database is removed.
        self.assertTrue(self.install.db_path.is_relative_to(self.root))
        restore_environment.require_restore_hardlinks(self.install.db_path.parent)
        effect_directory = self.install.fixed_root / "review-effects"
        before = {path.name: path.read_bytes() for path in effect_directory.glob("restore-*.dirty")}
        self.install.db_path.unlink()
        restored = self.cli("setup")
        self.assertIn("database_restore", restored["completed_writes"])
        after = {path.name: path.read_bytes() for path in effect_directory.glob("restore-*.dirty")}
        self.assertEqual(len(after), 1)
        self.assertNotEqual(before, after)

    def assert_no_later_effects(self, service, *, check=False):
        with ExitStack() as stack:
            calls = [stack.enter_context(mock.patch.object(owner, name,
                side_effect=AssertionError("restored evidence reached a later effect")))
                for owner, name in ((service.core, "register"), (service.core, "complete"),
                    (finalization.git, "create_candidate"), (finalization.git, "publish_candidate"))]
            report = service.execute(check=check)
        for call in calls:
            call.assert_not_called()
        self.assertFalse(report["ok"], report)
        self.assertEqual(report["status"], "attention_required", report)
        self.assertEqual(report["blocking_code"], "finalization_registration_incomplete", report)
        self.assertIsNone(report["observed_registered_receipt_ids"])
        return report

    def test_managed_restore_stops_exact_receipt_loss_even_with_other_passes(self):
        for alternatives in (False, True):
            with self.subTest(alternatives=alternatives):
                # Each subcase has its own physical install and journal.
                case = RestoredFinalizationTests(methodName="runTest")
                case.setUp()
                try:
                    task, _context, service = case.prepare_restore(alternatives=alternatives)
                    before = service.execute()
                    case.assertEqual(before["blocking_code"], "finalization_findings_require_judgment", before)
                    case.assertEqual(before["stages"]["registration"], "succeeded")
                    case.assertEqual(len(before["registered_findings"]), 1)
                    journal = service.path.read_bytes()
                    head = case.git("rev-parse", "HEAD")
                    case.restore_core()
                    state = case.cli("task", "show", task)
                    case.assertEqual(state["review_evidence"]["gate"]["satisfied"], alternatives)
                    for check in (True, False):
                        case.assert_no_later_effects(service, check=check)
                    case.assertEqual(service.path.read_bytes(), journal)
                    case.assertEqual(case.git("rev-parse", "HEAD"), head)
                    case.assertNotEqual(case.cli("task", "show", task)["task"]["status"], "done")
                finally:
                    case.doCleanups()

    def test_restored_registration_cannot_publish_saved_candidate_or_complete_published_one(self):
        for published in (False, True):
            with self.subTest(published=published):
                case = RestoredFinalizationTests(methodName="runTest")
                case.setUp()
                try:
                    task, _context, service = case.prepare_restore(finding=False)
                    complete = service.core.complete
                    def stop_completion(*args, **kwargs):
                        if kwargs.get("check"):
                            return complete(*args, **kwargs)
                        raise finalization.FinalizationError("completion_failed")
                    owner, name, action = ((service.core, "complete", stop_completion) if published else
                        (finalization.git, "publish_candidate", finalization.FinalizationError("publication_failed")))
                    with mock.patch.object(owner, name, side_effect=action):
                        first = service.execute()
                    case.assertIsNotNone(first["candidate_commit_id"], first)
                    case.assertEqual(first["commit_observation"], "published" if published else "not_published")
                    journal = service.path.read_bytes()
                    head = case.git("rev-parse", "HEAD")
                    case.restore_core()
                    report = case.assert_no_later_effects(service)
                    case.assertEqual(report["candidate_commit_id"], first["candidate_commit_id"])
                    case.assertEqual(report["commit_observation"], first["commit_observation"])
                    case.assertEqual(service.path.read_bytes(), journal)
                    case.assertEqual(case.git("rev-parse", "HEAD"), head)
                finally:
                    case.doCleanups()

    def test_missing_original_after_registration_stops_recovery(self):
        _task, context, service = self.prepare_restore()
        first = service.execute()
        self.assertEqual(first["stages"]["registration"], "succeeded")
        (self.root / context["review_requests"][0]["result_path"]).unlink()
        with mock.patch.object(finalization.git, "create_candidate") as create:
            report = service.execute()
        create.assert_not_called()
        self.assertEqual(report["blocking_code"], "finalization_originals_unavailable", report)
        self.assertEqual(report["stages"]["registration"], "succeeded")

    def test_restore_before_native_completion_keeps_the_manual_publication_observed(self):
        task, context = self.prepared()
        service = self.service(task)
        self.save(context, 0)
        self.save(context, 1)
        with mock.patch.object(finalization.git, "publish_candidate", side_effect=finalization.FinalizationError("publication_failed")):
            interrupted = service.execute()
        self.assertEqual(interrupted["stages"], {"registration": "succeeded", "commit": "not_started", "completion": "not_started"})
        self.assertEqual(interrupted["commit_observation"], "not_published")
        with backup.managed_backup_lock(service.resolution.target):
            backup.publish_setup_backup(service.resolution.target, 3)
        self.git("commit", "-m", "Publish the reviewed snapshot manually")
        head = self.git("rev-parse", "HEAD").decode("ascii").strip()
        self.assertNotEqual(interrupted["candidate_commit_id"], head)
        completed = service.execute()
        self.assertEqual((completed["status"], completed["commit_id"]), ("completed", head), completed)
        journal = service.path.read_bytes()
        reflog = self.git("reflog", "show", "--format=%H", "HEAD")

        self.restore_core()
        restored = self.cli("task", "show", task)
        self.assertEqual(restored["task"]["status"], "review_pending", restored)
        self.assertEqual(restored["completion_history"]["total"], 0)
        self.assertTrue(restored["review_evidence"]["gate"]["satisfied"])
        self.assertTrue(restored["verification_evidence"]["gate"]["satisfied"])
        with ExitStack() as stack:
            calls = [stack.enter_context(mock.patch.object(owner, method,
                side_effect=AssertionError("replayed a previous effect")))
                for owner, method in ((service.core, "register"), (service.core, "complete"),
                    (finalization.git, "create_candidate"), (finalization.git, "publish_candidate"))]
            for report in (service.execute(check=True), service.execute()):
                self.assertEqual((report["status"], report["task_status"], report["blocking_code"],
                                  report["commit_observation"], report["commit_id"]),
                    ("attention_required", "review_pending", "reconciliation_required", "published", head), report)
                self.assertEqual(report["observed_registered_receipt_ids"], completed["registered_receipt_ids"])
                self.assertEqual(report["candidate_commit_id"], interrupted["candidate_commit_id"])
                self.assertEqual(report["stages"], completed["stages"])
                self.assertIn("native Task completion", report["next_action"])
                self.assertNotIn("current_git_publication", report["unavailable"])
            self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), reflog)
            self.git("commit", "--allow-empty", "-m", "Advance the branch after the manual publication")
            wrong_ref = service.execute(check=True)
            self.assertEqual((wrong_ref["blocking_code"], wrong_ref["commit_observation"], wrong_ref["commit_id"]),
                ("review_target_mismatch", "unavailable", None), wrong_ref)
            self.assertIn("current_git_publication", wrong_ref["unavailable"])
            self.assertIn("exact revision", wrong_ref["next_action"])
            for call in calls:
                call.assert_not_called()
        self.assertEqual(service.path.read_bytes(), journal)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)

    def test_restore_after_candidate_creation_is_rechecked_before_publication(self):
        _task, _context, service = self.prepare_restore(finding=False)
        create = finalization.git.create_candidate
        def restore_after_create(*args, **kwargs):
            candidate = create(*args, **kwargs)
            self.restore_core()
            return candidate
        with mock.patch.object(finalization.git, "create_candidate", side_effect=restore_after_create), \
             mock.patch.object(finalization.git, "publish_candidate") as publish:
            report = service.execute()
        publish.assert_not_called()
        self.assertEqual(report["blocking_code"], "finalization_registration_incomplete", report)
        self.assertIsNotNone(report["candidate_commit_id"])
        self.assertEqual(report["commit_observation"], "not_published")

    def test_restore_after_completion_preflight_is_rechecked_before_dispatch(self):
        _task, _context, service = self.prepare_restore(finding=False)
        restored, preflight = False, False
        def guard(_observe):
            nonlocal restored
            if preflight and not restored:
                self.restore_core()
                restored = True
        complete = service.core.complete
        def complete_checked(*args, **kwargs):
            nonlocal preflight
            self.assertTrue(kwargs.get("check"), "native completion was dispatched")
            result = complete(*args, **kwargs)
            if service.journal.read().commit == "succeeded":
                self.assertEqual(service.journal.read().completion, "not_started")
                preflight = True
            return result
        with mock.patch.object(service.core, "complete", side_effect=complete_checked) as calls:
            report = service.execute(guard=guard)
        self.assertTrue(restored)
        self.assertTrue(all(call.kwargs.get("check") for call in calls.call_args_list))
        self.assertEqual(report["blocking_code"], "finalization_registration_incomplete", report)
        self.assertEqual(report["commit_observation"], "published")
        self.assertEqual(report["stages"]["completion"], "not_started")
        self.assertNotEqual(report["task_status"], "done")

    def test_completed_check_cannot_hide_unavailable_exact_registration(self):
        _task, _context, service = self.prepare_restore(finding=False)
        completed = service.execute()
        self.assertEqual(completed["status"], "completed", completed)
        with mock.patch.object(finalization, "registered_originals", return_value=()):
            report = self.assert_no_later_effects(service, check=True)
        self.assertEqual(report["task_status"], "done")
        self.assertEqual(report["stages"], completed["stages"])
        self.assertEqual(report["commit_id"], completed["commit_id"])


class CollectedRestoreTests(fixtures.PreparationFixture):
    invoke = collected.InstalledAnswerFinalizationTests.invoke
    git = RestoredFinalizationTests.git
    committed_fixture = RestoredFinalizationTests.committed_fixture
    prepared = collected.InstalledAnswerFinalizationTests.prepared
    ready = collected.InstalledAnswerFinalizationTests.ready
    collect = collected.InstalledAnswerFinalizationTests.collect
    service = RestoredFinalizationTests.service
    restore_core = RestoredFinalizationTests.restore_core
    assert_no_later_effects = RestoredFinalizationTests.assert_no_later_effects

    def test_collected_originals_require_their_exact_restored_receipts(self):
        self.cli("setup", "--review-answer-collection", "on", "--review-wait", "off")
        self.ready()
        service = self.service(self.task_id)
        with backup.managed_backup_lock(service.resolution.target):
            backup.publish_setup_backup(service.resolution.target, 3)
        with mock.patch.object(finalization.git, "publish_candidate",
                side_effect=finalization.FinalizationError("publication_failed")):
            registered = service.execute()
        self.assertEqual(registered["stages"]["registration"], "succeeded", registered)
        self.assertEqual(len(registered["registered_receipt_ids"]), 2)
        self.restore_core()
        self.assert_no_later_effects(service)


class RestoreEnvironmentTests(unittest.TestCase):
    def test_real_probe_cleans_up_and_keeps_existing_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            sentinel = directory / "existing.sqlite"
            sentinel.write_bytes(b"untouched")
            restore_environment.require_restore_hardlinks(directory)
            self.assertEqual(list(directory.iterdir()), [sentinel])
            self.assertEqual(sentinel.read_bytes(), b"untouched")

    def test_permission_denial_is_an_error_not_a_skip_or_restore_pass(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            database = directory / "isolated.sqlite"
            database.write_bytes(b"not removed")
            case = RestoredFinalizationTests(methodName="runTest")
            case.root = directory
            case.install = SimpleNamespace(db_path=database)
            case.cli = mock.Mock()
            case.runTest = case.restore_core
            denied = PermissionError(errno.EACCES, "injected link denial")
            with mock.patch.object(restore_environment.os, "link", side_effect=denied):
                result = unittest.TestResult()
                # Do not run the physical-install setUp for this limited control.
                with mock.patch.object(case, "setUp"):
                    case.run(result)
            self.assertFalse(result.wasSuccessful())
            self.assertEqual(len(result.errors), 1)
            self.assertEqual(result.skipped, [])
            self.assertIn("restore_environment_unavailable", result.errors[0][1])
            self.assertIn("errno=13", result.errors[0][1])
            case.cli.assert_not_called()
            self.assertEqual(database.read_bytes(), b"not removed")
            self.assertEqual(list(directory.iterdir()), [database])

    def test_other_probe_errors_are_not_reclassified(self):
        for error in (OSError(errno.EIO, "injected I/O failure"),
                      FileExistsError(errno.EEXIST, "injected collision")):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                with mock.patch.object(restore_environment.os, "link", side_effect=error):
                    with self.assertRaises(OSError) as caught:
                        restore_environment.require_restore_hardlinks(directory)
                self.assertIs(caught.exception, error)
                self.assertEqual(list(directory.iterdir()), [])

    def test_setup_failure_remains_a_setup_failure_after_successful_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            database = directory / "isolated.sqlite"
            database.write_bytes(b"test only")
            case = RestoredFinalizationTests(methodName="runTest")
            case.root = directory
            case.install = SimpleNamespace(db_path=database)
            failure = AssertionError("setup_restore_failed")
            case.cli = mock.Mock(side_effect=failure)
            with mock.patch.object(restore_environment, "require_restore_hardlinks"):
                with self.assertRaises(AssertionError) as caught:
                    case.restore_core()
            self.assertIs(caught.exception, failure)
            case.cli.assert_called_once_with("setup")
