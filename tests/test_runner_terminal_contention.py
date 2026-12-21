"""Exercise terminal-save contention without needing Git or a second process."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "task-governance-tool" / "scripts"))
from task_governance_tool import verification_runner_service as service


class TerminalContentionTests(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "terminal.sqlite"
        with closing(self.connect()) as connection:
            connection.execute("CREATE TABLE records (id TEXT PRIMARY KEY)")
        self.holder = self.enterContext(closing(self.connect()))
        self.patch("connect_initialized", side_effect=self.connect)
        self.patch("begin_initialized_write", side_effect=self.begin)
        self.append = self.patch("persist_verification_runner_terminal_locked", side_effect=self.insert)
        self.physical = self.patch("_physical_basis_matches", return_value=True)
        self.cleanup_writer = service._persist_cleanup_only
        self.cleanup = self.patch("_persist_cleanup_only")
        self.process = self.patch("run_process_request", side_effect=AssertionError("unexpected launch"))
        self.target = mock.Mock(canonical_fixed=False)
        self.intent = mock.Mock(admission=None)
        self.observation = mock.Mock()
        self.event = self.patch("_cleanup_event", return_value="cleanup")
        self.evidence = self.patch("_terminal_evidence", return_value=("reference", "link"))

    def patch(self, name, **kwargs):
        return self.enterContext(mock.patch.object(service, name, **kwargs))

    def connect(self, *args, **kwargs):
        return sqlite3.connect(self.db, timeout=0 if kwargs.get("no_wait") else 5)

    @staticmethod
    def begin(connection, target, *, operation_local):
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.Error as exc:
            raise service.StorageError("database_busy", "database is busy") from exc

    @staticmethod
    def insert(connection, *, observation, evidence_reference, criterion_link, cleanup_event):
        connection.executemany("INSERT INTO records VALUES (?)", (
            ("observation",), (evidence_reference,), (criterion_link,), (cleanup_event,),
        ))

    def save(self, signal=None):
        service._persist_terminal(self.target, self.intent, self.observation,
                                  prepared=mock.sentinel.basis, shutdown_signal=signal)

    def test_writer_blocks_begin(self):
        self.check_contention("BEGIN IMMEDIATE", expected_appends=1)

    def test_reader_blocks_commit(self):
        self.check_contention("BEGIN", expected_appends=2)

    def fallback(self, require, resolve):
        self.observation.configure_mock(route="m21_fallback", launch_state="no_launch", outcome="blocked_prelaunch",
                                        reason="runtime_unavailable", complete_plan=0)
        self.intent.admission = service.ExecutionAdmission(False, require, mock.Mock(), resolve, mock.Mock())
        self.patch("_prelaunch_observation", side_effect=lambda _, reason: mock.Mock(reason=reason))
        return self.intent.admission.cancel_signal

    def test_save_retry_never_restores_refused_manual_eligibility(self):
        require = mock.Mock(side_effect=[False, True])
        self.fallback(require, mock.Mock())
        self.holder.execute("BEGIN")
        self.holder.execute("SELECT id FROM records").fetchall()
        with mock.patch.object(service.time, "sleep", side_effect=lambda _: self.holder.rollback()):
            self.save()
        require.assert_called_once()
        first, second = self.append.call_args_list
        self.assertEqual(first.kwargs["observation"].reason, "process_boundary_unproved")
        self.assertIs(first.kwargs["observation"], second.kwargs["observation"])
        self.event.assert_called_once()
        self.evidence.assert_called_once()

    def test_cancellation_during_authorization_blocks_the_saved_exception(self):
        def withdraw(*args):
            signal.request()
            return True
        signal = self.fallback(withdraw, mock.Mock())
        self.save()
        self.assertEqual(self.append.call_args.kwargs["observation"].reason, "cancelled")

    def test_cancellation_during_resolution_rolls_back_the_provisional_exception(self):
        signal = self.fallback(lambda *_: True, lambda *_: signal.request())
        with self.assertRaises(service.ExecutionRightDenied):
            self.save()
        self.append.assert_called_once()
        self.assertEqual(self.holder.execute("SELECT id FROM records").fetchall(), [])

    def check_contention(self, lock, *, expected_appends):
        self.holder.execute(lock)
        self.holder.execute("SELECT id FROM records").fetchall()

        def release(_seconds):
            self.assertEqual(self.holder.execute("SELECT id FROM records").fetchall(), [])
            self.holder.rollback()
            # No writer lock survives into backoff.
            self.holder.execute("BEGIN IMMEDIATE")
            self.holder.rollback()

        with mock.patch.object(service.time, "sleep", side_effect=release) as backoff:
            self.save()
        backoff.assert_called_once()
        self.physical.assert_called_once_with(self.target, mock.sentinel.basis)
        self.event.assert_called_once()
        self.evidence.assert_called_once()
        self.assertEqual(self.append.call_count, expected_appends)
        for call in self.append.call_args_list:
            self.assertIs(call.kwargs["observation"], self.observation)
        self.assertEqual(self.holder.execute("SELECT id FROM records ORDER BY id").fetchall(),
                         [("cleanup",), ("link",), ("observation",), ("reference",)])
        self.process.assert_not_called()

    def test_changed_basis_after_contention(self):
        self.holder.execute("BEGIN IMMEDIATE")
        self.physical.return_value = False
        with mock.patch.object(service.time, "sleep", side_effect=lambda _: self.holder.rollback()):
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.save()
        self.cleanup.assert_called_once_with(self.target, self.intent.attempt, retry_shutdown=None)
        self.append.assert_not_called()

    def test_terminal_basis_change_on_retry_keeps_the_first_failure(self):
        self.holder.execute("BEGIN IMMEDIATE")
        self.append.side_effect = service.StorageError("runner_state_invalid", "changed")
        facts = service.ExecutionFacts("attempt", launch="launched", process_reason="cpu_limit")
        with mock.patch.object(service.time, "sleep", side_effect=lambda _: self.holder.rollback()):
            with self.assertRaises(service.VerificationRunnerServiceError):
                service._persist_terminal(self.target, self.intent, self.observation,
                                          prepared=mock.sentinel.basis, facts=facts)
        self.physical.assert_called_once()
        self.cleanup.assert_called_once()
        self.assertIsNone(facts.obstruction)
        self.assertEqual(facts.process_reason, "cpu_limit")

    def test_request_resolution_failure_cannot_establish_basis_drift(self):
        failure = service.StorageError("runner_state_invalid", "unconfirmed")
        self.fallback(mock.Mock(return_value=True), mock.Mock(side_effect=failure))
        with self.assertRaises(service.StorageError) as error:
            self.save()
        self.assertIs(error.exception, failure)
        self.cleanup.assert_not_called()
        self.assertEqual(self.holder.execute("SELECT COUNT(*) FROM records").fetchone()[0], 0)

    def test_new_contention_after_matching_capture_requires_another_capture(self):
        self.holder.execute("BEGIN IMMEDIATE")
        def capture(*args):
            if self.physical.call_count == 1:
                # Another writer arrives just after the physical observation.
                self.holder.execute("BEGIN IMMEDIATE")
                return True
            return False

        self.physical.side_effect = capture
        with mock.patch.object(service.time, "sleep", side_effect=lambda _: self.holder.rollback()) as backoff:
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.save()
        self.assertEqual(backoff.call_args_list, [mock.call(1), mock.call(2)])
        self.assertEqual(self.physical.call_count, 2)
        self.append.assert_not_called()
        self.cleanup.assert_called_once_with(self.target, self.intent.attempt, retry_shutdown=None)

    def test_shutdown_wakes_capped_backoff_and_preserves_pending_intent(self):
        self.holder.execute("BEGIN IMMEDIATE")
        signal = service.RunnerCancelSignal()
        entered = threading.Event()
        delays = []
        wait = signal.wait

        def backoff(delay):
            delays.append(delay)
            if delay < 8:
                return False
            entered.set()
            return wait(delay)

        def shutdown():
            if entered.wait(2):
                signal.request()

        thread = threading.Thread(target=shutdown)
        thread.start()
        self.addCleanup(thread.join)
        with mock.patch.object(service.RunnerCancelSignal, "wait", side_effect=backoff), \
                mock.patch.object(service.time, "sleep", side_effect=AssertionError("uninterruptible wait")):
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.save(signal)
        self.assertEqual(delays, [1, 2, 4, 8])
        self.assertTrue(signal.requested())
        self.assertEqual(self.physical.call_count, 3)
        self.append.assert_not_called()
        self.cleanup.assert_not_called()

    def test_shutdown_during_physical_recheck_prevents_another_save_or_cleanup(self):
        signal = service.RunnerCancelSignal()
        self.holder.execute("BEGIN IMMEDIATE")
        def recheck(*args):
            signal.request()
            return True
        self.physical.side_effect = recheck
        with mock.patch.object(service.RunnerCancelSignal, "wait", side_effect=lambda _: self.holder.rollback()):
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.save(signal)
        self.append.assert_not_called()
        self.cleanup.assert_not_called()

    def test_sustained_contention_spaces_out_physical_checks(self):
        self.holder.execute("BEGIN IMMEDIATE")
        delays = []
        def backoff(delay):
            delays.append(delay)
            if len(delays) == 6:
                self.holder.rollback()
        with mock.patch.object(service.time, "sleep", side_effect=backoff):
            self.save()
        self.assertEqual(delays, [1, 2, 4, 8, 8, 8])
        self.assertEqual(self.physical.call_count, len(delays))
        self.append.assert_called_once()

    def test_shutdown_during_retry_append_rolls_back_all_records(self):
        signal = service.RunnerCancelSignal()
        self.holder.execute("BEGIN IMMEDIATE")
        def append(*args, **kwargs):
            self.insert(*args, **kwargs)
            signal.request()
        self.append.side_effect = append
        with mock.patch.object(service.RunnerCancelSignal, "wait", side_effect=lambda _: self.holder.rollback()):
            with self.assertRaises(service.VerificationRunnerServiceError):
                self.save(signal)
        self.assertEqual(self.holder.execute("SELECT id FROM records").fetchall(), [])
        self.cleanup.assert_not_called()

    def test_shutdown_during_cleanup_writer_admission_or_append_rolls_back(self):
        self.cleanup.side_effect = self.cleanup_writer
        self.physical.return_value = False
        for boundary in ("admission", "append"):
            with self.subTest(boundary=boundary):
                signal = service.RunnerCancelSignal()
                self.holder.execute("BEGIN IMMEDIATE")
                def begin(connection, target, *, operation_local):
                    self.begin(connection, target, operation_local=operation_local)
                    if boundary == "admission":
                        signal.request()

                def insert_cleanup(connection, *, cleanup_event):
                    connection.execute("INSERT INTO records VALUES (?)", (cleanup_event,))
                    signal.request()

                with mock.patch.object(service.RunnerCancelSignal, "wait", side_effect=lambda _: self.holder.rollback()), \
                        mock.patch.object(service, "begin_initialized_write", side_effect=begin), \
                        mock.patch.object(service, "persist_verification_runner_restart_cleanup_locked",
                                          side_effect=insert_cleanup) as append:
                    with self.assertRaises(service.VerificationRunnerServiceError):
                        self.save(signal)
                self.assertTrue(signal.requested())
                self.assertEqual(append.call_count, int(boundary == "append"))
                self.assertEqual(self.holder.execute("SELECT id FROM records").fetchall(), [])

    def test_ambiguous_commit_and_unrelated_errors_are_not_retried(self):
        for code, still_active in ((sqlite3.SQLITE_BUSY, False), (sqlite3.SQLITE_IOERR, True),
                                   (sqlite3.SQLITE_LOCKED, True), (None, True)):
            with self.subTest(code=code, still_active=still_active):
                connection = mock.Mock(in_transaction=still_active)
                error = sqlite3.OperationalError("database is locked")
                error.sqlite_errorcode = code
                connection.commit.side_effect = error
                with mock.patch.object(service, "connect_initialized", return_value=connection), \
                     mock.patch.object(service.time, "sleep") as wait:
                    with self.assertRaises(sqlite3.Error):
                        self.save()
                wait.assert_not_called()
                connection.rollback.assert_not_called()

    def test_failed_rollback_is_not_retried(self):
        connection = mock.Mock(in_transaction=True)
        error = sqlite3.OperationalError("busy")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        connection.commit.side_effect = error
        connection.rollback.side_effect = sqlite3.OperationalError("rollback failed")
        with mock.patch.object(service, "connect_initialized", return_value=connection), \
             mock.patch.object(service.time, "sleep") as wait:
            with self.assertRaisesRegex(sqlite3.Error, "rollback failed"):
                self.save()
        wait.assert_not_called()


if __name__ == "__main__":
    unittest.main()
