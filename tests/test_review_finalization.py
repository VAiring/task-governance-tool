"""Installed helper through real originals, existing gates, Git and Task done."""

import json
import os
import shlex
import subprocess
import sys
import threading
import time
import unittest
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4
from dataclasses import replace
from datetime import timedelta
from contextlib import closing, contextmanager, nullcontext
from unittest import mock

from tests import test_review_handoff_preparation as fixtures
from tests.test_review_results import encode, receipt
from task_governance_tool import review_finalization as finalization, review_wait_basis
from task_governance_tool.session_identity import capture_caller_identity


def _wait_for_stage(condition, stage, *, timeout=30):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError(f"Timed out waiting for {stage}")
        time.sleep(0.02)


class FinalizationStageWaitTests(unittest.TestCase):
    def test_later_stage_gets_its_own_budget_after_slow_completion(self):
        now = [0]
        def advance(_seconds):
            now[0] += 1
        with mock.patch.object(time, "monotonic", side_effect=lambda: now[0]), \
             mock.patch.object(time, "sleep", side_effect=advance):
            _wait_for_stage(lambda: now[0] >= 29, "completion report")
            self.assertEqual(now[0], 29)
            _wait_for_stage(lambda: now[0] >= 58, "notification acceptance after reopen")
        self.assertEqual(now[0], 58)

    def test_each_unreached_stage_has_a_finite_named_failure(self):
        for stage in ("completion report", "notification acceptance after reopen"):
            with self.subTest(stage=stage):
                now = [0]
                def advance(_seconds):
                    now[0] += 1
                with mock.patch.object(time, "monotonic", side_effect=lambda: now[0]), \
                     mock.patch.object(time, "sleep", side_effect=advance), \
                     self.assertRaisesRegex(AssertionError, "Timed out waiting for " + stage):
                    _wait_for_stage(lambda: False, stage)
                self.assertEqual(now[0], 30)


class FinalizationReportProjectionTests(unittest.TestCase):
    def fixture(self):
        originals = [{"path": "reviews/" + name, "status": "available", "review": receipt(name)}
                     for name in ("one", "two")]
        for original in originals:
            original["review"]["summary"] += "確認結果を保持" * 100
        receipts = [{"review_receipt_id": "receipt-" + name, "reviewer_key": name,
                     "receipt_kind": "independent", "verdict": "pass",
                     "summary": original["review"]["summary"], "user_approved": 0, "created_at": "now"}
                    for name, original in zip(("one", "two"), originals)]
        return ({"originals": originals, "reviews": {"current_receipts": receipts[::-1]}},
                SimpleNamespace(result_paths=("reviews/one", "reviews/two")))

    def test_exact_bound_summaries_use_unique_same_response_pointers_without_mutation(self):
        result, record = self.fixture()
        result["originals"][0]["review"]["findings"] = [{"severity": "low", "summary": "Preserve this fact"}]
        before = deepcopy(result)
        originals = finalization.project_original_summaries(result, record, ("receipt-one", "receipt-two"))
        for index, original in enumerate(originals):
            self.assertNotIn("summary", original["review"])
            pointer = original["review"]["summary_ref"]
            receipt_index = int(pointer.split("/")[3])
            matched = result["reviews"]["current_receipts"][receipt_index]
            self.assertEqual(matched["review_receipt_id"], original["registered_receipt_id"])
            self.assertEqual(matched["summary"], before["originals"][index]["review"]["summary"])
            self.assertEqual(pointer, f"/reviews/current_receipts/{receipt_index}/summary")
            self.assertEqual(original["review"]["provenance"], before["originals"][index]["review"]["provenance"])
            self.assertEqual(original["review"]["findings"], before["originals"][index]["review"]["findings"])
        projected = {**result, "originals": originals}
        self.assertLess(len(json.dumps(projected)), len(json.dumps(before)))
        self.assertEqual(result, before)

    def test_unconfirmed_unavailable_ambiguous_and_unequal_results_keep_body(self):
        mutations = (
            lambda result: result.update(reviews=None),
            lambda result: result["originals"][0].update(status="unavailable"),
            lambda result: result["originals"][0].update(path="reviews/elsewhere"),
            lambda result: result["reviews"]["current_receipts"].append(deepcopy(result["reviews"]["current_receipts"][1])),
            *(lambda result, field=field: result["originals"][0]["review"].update({field: "different"})
              for field in ("reviewer", "kind", "verdict", "summary")),
        )
        for mutate in mutations:
            result, record = self.fixture()
            mutate(result)
            original = deepcopy(result["originals"][0])
            with self.subTest(mutate=mutate):
                projected = finalization.project_original_summaries(result, record, ("receipt-one", "receipt-two"))
                self.assertEqual(projected[0], original)
        for actual in ((), ("receipt-one",), ("receipt-one", "receipt-one")):
            result, record = self.fixture()
            self.assertEqual(finalization.project_original_summaries(result, record, actual), result["originals"])

    def test_precompletion_check_is_distinct_from_current_state_and_action(self):
        record = SimpleNamespace(basis={key: 1 for key in ("task_id", "contract_revision", "target_kind",
                "target_value", "target_base_revision", "target_generation")}, completion="succeeded",
                registration="succeeded", commit="succeeded", candidate="candidate", receipt_ids=(),
                reviewer_observations=(), reviewer_blocker=None)
        state = {"task": {"title": "Task", "status": "done"}, "events": [], "latest_checkpoint": None,
                 "verification_evidence": {"fact": "verification"}, "review_evidence": {"fact": "review"}}
        gate = {"status": "in_progress", "ready": True, "blocking_codes": [],
                "suggested_action": "run task complete with the same evidence and confirmations"}
        before = deepcopy(gate)
        complete = finalization.report(record, state, [], None, gate)
        self.assertEqual(complete["status"], "completed")
        self.assertEqual(complete["task_status"], "done")
        self.assertEqual(complete["completion_gate"], {"observation": "before_completion",
                         "status": "in_progress", "ready": True, "blocking_codes": []})
        self.assertNotIn("run task complete", json.dumps(complete))
        self.assertEqual(complete["recorded_work"]["status"], "not_recorded")
        self.assertEqual(gate, before)
        record.completion = "dispatching"
        state["task"]["status"] = "in_progress"
        partial = finalization.report(record, state, [], "completion_ack_unknown", gate)
        self.assertEqual(partial["status"], "attention_required")
        self.assertFalse(partial["ok"])
        self.assertEqual(partial["stages"]["commit"], "succeeded")
        self.assertEqual(partial["stages"]["completion"], "dispatching")
        self.assertEqual(partial["blocking_code"], "completion_ack_unknown")
        self.assertEqual(partial["completion_gate"]["observation"], "before_completion")
        legacy = {"event_type": "note_added", "summary": "Retained legacy note", "note_body": None}
        state["events"] = [legacy, {"event_type": "task_updated", "note_body": None}]
        self.assertEqual(finalization.report(record, state, [], None, None)["recorded_work"]["recent_notes"], [legacy])


class RegisteredFinalizationRecoveryTests(unittest.TestCase):
    def test_authority_and_history_agree_before_and_after_read_translation(self):
        import sqlite3
        from task_governance_tool import delegated_registration_history as history
        from task_governance_tool.sqlite_connection import StorageError, operational_sqlite_error
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        inspection = mock.Mock()
        inspection.first_issue.return_value = None
        resolution = mock.Mock(error_code=None, binding="matching")
        finalizer = self.fixture_finalizer()
        finalizer.repo = "isolated"
        task = finalizer.task_id

        def observe():
            return history.observe_original_registrations(None, "project", task, 1).state

        def check(error, confirmed):
            read.side_effect = inventory.side_effect = error
            self.assertEqual(review_wait_basis.wait_basis("isolated", task_id=task)["code"],
                             "wait_basis_unavailable")
            self.assertEqual(observe(), "unavailable")
            with classify_resume_reads():
                result = review_wait_basis.wait_basis("isolated", task_id=task, diagnose_contention=True)
                self.assertEqual(result["code"], "database_busy" if confirmed else "wait_basis_unavailable")
                with self.assertRaises(finalization.FinalizationError) as stopped:
                    finalizer._match_active(SimpleNamespace(basis={}))
                self.assertEqual(stopped.exception.code, "database_busy" if confirmed else "task_ownership_changed")
                if confirmed:
                    with self.assertRaisesRegex(finalization.RepositoryError, "^database_busy$"):
                        observe()
                else:
                    self.assertEqual(observe(), "unavailable")

        with (mock.patch.object(review_wait_basis, "inspect_project_scope", return_value=inspection),
              mock.patch.object(review_wait_basis, "resolve_project_state", return_value=resolution),
              mock.patch.object(review_wait_basis, "read_wait_basis") as read,
              mock.patch.object(history, "historical_registration_candidates") as inventory):
            for code, confirmed in ((sqlite3.SQLITE_BUSY, True), (sqlite3.SQLITE_BUSY_SNAPSHOT, True),
                                    (sqlite3.SQLITE_LOCKED, False), (None, False)):
                with self.subTest(code=code):
                    native = sqlite3.OperationalError("busy")
                    if code is not None:
                        native.sqlite_errorcode = code
                    check(native, confirmed)
                    translated = operational_sqlite_error(native, readonly=True, fallback_message="private")
                    self.assertEqual(translated.code, "database_busy")
                    check(translated, confirmed)
                    translated.__cause__ = native
                    check(translated, confirmed)
                    wrapped = StorageError("storage_unavailable", "private")
                    wrapped.__cause__ = native
                    check(wrapped, confirmed)
            check(StorageError("database_busy", "private"), False)

    def test_authority_only_recheck_preserves_confirmed_database_contention(self):
        finalizer = self.fixture_finalizer()
        finalizer.repo = "isolated"
        scope = SimpleNamespace(skill_root=None, canonical_repo=finalizer.repo)
        inspection = mock.Mock(scope=scope)
        inspection.first_issue.return_value = None
        resolution = SimpleNamespace(error_code="database_busy", read_connection=None)
        with (mock.patch.object(review_wait_basis, "inspect_project_scope", return_value=inspection),
              mock.patch.object(review_wait_basis, "resolve_project_state", return_value=resolution)):
            # Public wait-basis keeps its existing closed response.
            self.assertEqual(review_wait_basis.wait_basis(finalizer.repo, task_id=finalizer.task_id)["code"],
                             "wait_basis_unavailable")
            for code, expected in (("database_busy", "database_busy"),
                                   ("binding_mismatch", "task_ownership_changed")):
                resolution.error_code = code
                with self.assertRaises(finalization.FinalizationError) as stopped:
                    finalizer._match_active(SimpleNamespace(basis={}))
                self.assertEqual(stopped.exception.code, expected)

    def test_project_read_cleanup_preserves_confirmed_busy_only(self):
        import sqlite3
        from pathlib import Path
        from task_governance_tool import sqlite_connection as db, state_resolver as resolver

        path = Path("fixture.sqlite")
        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        connection = mock.Mock()
        connection.close.side_effect = OSError("cleanup")
        with (mock.patch.object(db, "validate_operational_journal_state"),
              mock.patch.object(db, "observed_path_exists", return_value=True),
              mock.patch.object(db, "connect_traced", return_value=connection),
              mock.patch.object(db, "configure_connection", side_effect=busy)):
            with self.assertRaises(db.ReadOnlyDatabaseBusy):
                db.connect_readonly(path)
        connection.close.assert_called_once()
        for failure in (sqlite3.OperationalError("invalid"), OSError("invalid")):
            connection.close.reset_mock()
            connection.close.side_effect = busy
            with (self.subTest(failure=type(failure)), db.nonblocking_read_observation() as observation,
                  mock.patch.object(db, "validate_operational_journal_state"),
                  mock.patch.object(db, "observed_path_exists", return_value=True),
                  mock.patch.object(db, "connect_traced", return_value=connection),
                  mock.patch.object(db, "configure_connection", side_effect=failure)):
                with self.assertRaises(db.ReadOnlyDatabaseBusy) as stop:
                    db.connect_readonly(path)
                self.assertIs(stop.exception.__cause__, busy)
                self.assertTrue(observation.busy)
                connection.close.assert_called_once()
        connection.close.side_effect = OSError("cleanup")
        with (mock.patch.object(resolver, "_stamp", return_value=SimpleNamespace(size=0)),
              mock.patch.object(resolver, "connect_readonly", return_value=connection),
              mock.patch.object(resolver, "current_schema_version") as read):
            for error in (busy, db.ReadOnlyDatabaseBusy(), db.StorageError("database_busy", "private")):
                connection.close.reset_mock()
                read.side_effect = error
                if type(error) is db.StorageError:
                    with self.assertRaisesRegex(OSError, "cleanup"):
                        resolver._inspect_database(path)
                else:
                    with self.assertRaises(resolver._ResolverFailure) as stop:
                        resolver._inspect_database(path)
                    self.assertEqual(stop.exception.code, "database_busy")
                connection.close.assert_called_once()

    def test_binding_query_preserves_native_busy_through_project_resolution(self):
        import sqlite3
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tests.test_state_resolver import ResolverFixture
        from task_governance_tool import state_resolver as resolver

        fixture = ResolverFixture(Path(self.enterContext(TemporaryDirectory())))
        fixture.initialize_fixed_uuid()
        driver = self.fixture_finalizer()
        driver.repo = fixture.repo
        inspection = mock.Mock()
        inspection.first_issue.return_value = None
        inspection.scope.skill_root, inspection.scope.canonical_repo = fixture.skill_root, fixture.repo
        for name, table in (("read_project_binding_state", "project_meta"),
                            ("read_project_maintenance", "project_maintenance")):
            read = getattr(resolver, name)
            query = mock.Mock()
            with (self.subTest(table=table),
                  mock.patch.object(review_wait_basis, "inspect_project_scope", return_value=inspection),
                  mock.patch.object(resolver, name, side_effect=lambda _, *args: read(query, *args))):
                for code, expected in ((sqlite3.SQLITE_BUSY, "database_busy"),
                                       (sqlite3.SQLITE_BUSY_SNAPSHOT, "database_busy"),
                                       (sqlite3.SQLITE_LOCKED, "task_ownership_changed"),
                                       (None, "task_ownership_changed")):
                    with self.subTest(code=code):
                        error = sqlite3.OperationalError("busy")
                        if code is not None:
                            error.sqlite_errorcode = code
                        query.execute.side_effect = error
                        self.assertEqual(review_wait_basis.wait_basis(driver.repo, task_id=driver.task_id)["code"],
                                         "wait_basis_unavailable")
                        with self.assertRaises(finalization.FinalizationError) as stopped:
                            driver._match_active(SimpleNamespace(basis={}))
                        self.assertIn("FROM " + table, query.execute.call_args.args[0])
                        self.assertEqual(stopped.exception.code, expected)
                        self.assertEqual(query.execute.call_count, 2)
                        query.reset_mock()

    def test_authority_reread_classifies_native_busy_only_during_recovery(self):
        import sqlite3

        finalizer = self.fixture_finalizer()
        finalizer.repo = "isolated"
        inspection = mock.Mock()
        inspection.first_issue.return_value = None
        resolution = mock.Mock(error_code=None, binding="matching")
        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        with (mock.patch.object(review_wait_basis, "inspect_project_scope", return_value=inspection),
              mock.patch.object(review_wait_basis, "resolve_project_state", return_value=resolution),
              mock.patch.object(review_wait_basis, "read_wait_basis") as read):
            for failure, cleanup, expected in (
                    (busy, OSError(), "database_busy"), (None, busy, "database_busy"),
                    (sqlite3.OperationalError("busy"), None, "task_ownership_changed")):
                with self.subTest(failure=failure, cleanup=cleanup):
                    read.side_effect = failure
                    resolution.read_connection.close.side_effect = cleanup
                    ordinary = review_wait_basis.wait_basis(finalizer.repo, task_id=finalizer.task_id)
                    self.assertEqual(ordinary["code"], "wait_basis_unavailable")
                    with self.assertRaises(finalization.FinalizationError) as stop:
                        finalizer._match_active(SimpleNamespace(basis={}))
                    self.assertEqual(stop.exception.code, expected)

    def fixture_finalizer(self):
        finalizer = object.__new__(finalization.Finalizer)
        finalizer._drive = lambda: nullcontext()
        finalizer.resolution = SimpleNamespace(target=SimpleNamespace(canonical_fixed=False))
        finalizer.task_id, finalizer.generation = "tg_task_0123456789abcdef", 1
        return finalizer

    def test_resume_rejects_round_changed_between_shell_and_hook_under_effect_lease(self):
        finalizer = self.fixture_finalizer()
        finalizer.journal = mock.Mock()
        locked = mock.MagicMock()
        finalizer.journal.serial.return_value = locked
        record = SimpleNamespace(basis={"target_generation": 1}, preparation_id="tg_review_preparation_" + "5" * 16,
            continuation_id="tg_review_continuation_" + "4" * 16, continuation_sequence=2, packet_digest="a" * 64)
        finalizer.journal.read.return_value = record
        finalizer._read_inputs = lambda operation, *args, **kwargs: operation(*args, **kwargs)
        finalizer._originals = mock.Mock()
        finalizer._project_result = mock.Mock()
        guard = mock.Mock()
        with self.assertRaisesRegex(finalization.FinalizationError, "review_continuation_conflict"):
            finalizer.execute(resume_registered=True, guard=guard, expected_resume_basis="b" * 64)
        locked.__enter__.assert_called_once()
        finalizer.journal.advance.assert_not_called()
        finalizer._originals.assert_not_called()
        finalizer._project_result.assert_not_called()
        guard.assert_not_called()

    def test_resume_does_not_return_a_report_from_a_replacement_round(self):
        from task_governance_tool.review_handoff_transport import HandoffError

        first = SimpleNamespace(basis={"target_generation": 1}, registration="not_started",
            completion="not_started", preparation_id="tg_review_preparation_" + "5" * 16,
            continuation_id="tg_review_continuation_" + "3" * 16, continuation_sequence=1, packet_digest="a" * 64)
        later = SimpleNamespace(**{**vars(first), "continuation_id": "tg_review_continuation_" + "4" * 16,
                                  "continuation_sequence": 2})
        for reads, projected in (((first, later), False), ((first, first, later), True)):
            with self.subTest(projected=projected):
                finalizer = self.fixture_finalizer()
                finalizer.journal = mock.Mock()
                finalizer.journal.serial.return_value = nullcontext(object())
                finalizer.journal.read.side_effect = reads
                finalizer._read_inputs = lambda operation, *args, **kwargs: operation(*args, **kwargs)
                finalizer._read_result = lambda operation: operation()
                finalizer._originals = mock.Mock(side_effect=HandoffError("invalid_review_evidence"))
                finalizer._project_result = mock.Mock(return_value={"status": "attention_required"})
                with self.assertRaisesRegex(finalization.FinalizationError, "review_continuation_conflict"):
                    finalizer.execute(resume_registered=True, authorize_unstarted_registration=mock.Mock(),
                        expected_resume_basis=finalization.resume_basis_digest(first))
                self.assertEqual(finalizer._project_result.called, projected)
                if projected:
                    self.assertIs(finalizer._project_result.call_args.kwargs["record"], first)
                finalizer.journal.advance.assert_not_called()

    def test_recovers_confirmed_completion_without_replaying_unconfirmed_effects(self):
        from task_governance_tool import review_answer_finalization

        revision = "a" * 40
        execution_id = "tg_execution_" + "e" * 16
        cases = (
            ("not_started", "not_started", "in_progress", "reconciliation_required", False),
            ("succeeded", "dispatching", "in_progress", "reconciliation_required", False),
            ("succeeded", "dispatching", "done", None, True),
        )
        for registration, completion, task_status, error, confirmed in cases:
            with self.subTest(registration=registration, completion=completion, task_status=task_status):
                finalizer = self.fixture_finalizer()
                lease = object()
                finalizer.journal = mock.Mock()
                finalizer.journal.serial.return_value = nullcontext(lease)
                record = SimpleNamespace(registration=registration, completion=completion, candidate=None,
                    continuation_id=None, commit="succeeded" if completion == "dispatching" else "not_started",
                    published_commit=revision if completion == "dispatching" else None,
                    basis={"execution_id": execution_id, "ownership_generation": 1})
                finalizer.repo = mock.sentinel.repo
                finalizer.journal.read.return_value = record
                finalizer.core = mock.Mock()
                finalizer._read_inputs = lambda operation, *args, **kwargs: operation(*args, **kwargs)
                finalizer._read_result = lambda operation: operation()
                finalizer._originals = mock.Mock(return_value=[])
                task = {"status": task_status}
                if task_status == "done":
                    task.update(completion_evidence_kind="git_commit", completion_evidence_revision=revision,
                        ownership={"state": "none", "execution_id": execution_id, "generation": 2})
                finalizer._matched_state = mock.Mock(return_value={"task": task})
                finalizer._require_registration = mock.Mock()
                finalizer._project_result = mock.Mock(side_effect=lambda **kwargs: kwargs["error"])

                with (mock.patch.object(finalization, "observe_finalization_publication",
                         return_value=revision if record.commit == "succeeded" else None) as publication,
                      mock.patch.object(review_answer_finalization, "settled_registration", return_value=None) as settled):
                    self.assertEqual(finalizer.execute(resume_registered=True), error)
                self.assertEqual(finalizer.journal.serial.call_count, int(confirmed))
                finalizer.core.register.assert_not_called()
                finalizer.core.complete.assert_not_called()
                self.assertEqual(settled.call_count, int(registration == "not_started"))
                if confirmed:
                    publication.assert_called_once()
                    finalizer.journal.advance.assert_called_once_with(lease, completion="succeeded",
                                                                     observed_completion=revision)
                else:
                    finalizer.journal.advance.assert_not_called()

    def resume_fixture(self):
        driver = self.fixture_finalizer()
        driver.repo = mock.sentinel.repo
        driver.journal = mock.Mock()
        driver.journal.serial.return_value = nullcontext(object())
        driver.resolution.paths = driver.resolution.stored_project = "bound"
        record = SimpleNamespace(registration="not_started", completion="not_started",
            receipt_ids=(), retained_receipt_ids=(), original_locations=(),
            continuation_id="tg_review_continuation_" + "5"*16, originals=(), reviewer_observations=(),
            packet_path="packet", result_paths=("result",), reviewer_blocker=None,
            basis={key: "fixture" for key in finalization.FinalizationBasis.__dataclass_fields__})
        driver.journal.read.return_value = record
        driver.core = mock.Mock()
        driver._read_inputs = lambda operation, *args, **kwargs: operation(*args, **kwargs)
        driver._read_result = lambda operation: operation()
        driver._originals = mock.Mock(return_value=[{"status": "available"}])
        driver._matched_state = mock.Mock(return_value={"task": {"status": "in_progress"},
                                                       "review_evidence": {"current_receipts": []}})
        driver.observe_registration_recovery = mock.Mock(return_value=(None, None, None))
        driver._require_current_reviewers = mock.Mock()
        driver._project_result = mock.Mock(side_effect=lambda **kw: {"ok": False, "blocking_code": kw["error"]})
        binding = SimpleNamespace(session_id="saved-reviewer", original_result_digest="saved-digest")
        submission = SimpleNamespace(bindings=(SimpleNamespace(binding=binding),))
        driver._continuation_submission = mock.Mock(return_value=(submission, (), ()))
        return driver, record

    def test_original_contention_survives_sibling_readback_before_any_recovery(self):
        from task_governance_tool import review_answer_finalization as answers, review_resume
        from task_governance_tool.review_wait_runtime.review_wait_repository import ObservationBusy

        for stage in ("not_started", "dispatching", "succeeded"):
            for failure in ("batch", "single", "observation", "mixed", "busy_first",
                            "later_packet", "later_packet_recovered", "earlier_packet"):
                with self.subTest(stage=stage, failure=failure):
                    driver, record = self.resume_fixture()
                    del driver._originals
                    record.registration, record.original_locations = stage, ()
                    record.result_paths = ("a", "b")
                    record.packet_digest, record.preparation_id, record.continuation_sequence = "a"*64, "p", 1
                    if stage == "not_started":
                        record.continuation_id = None
                    source = SimpleNamespace(bound=SimpleNamespace(binding=object()))
                    busy = finalization.RepositoryError("database_busy")
                    batch = ObservationBusy() if failure == "observation" else busy
                    individual = [source, source]
                    if failure == "single":
                        batch, individual[1] = finalization.files.HandoffError(), busy
                    if failure in ("mixed", "busy_first"):
                        record.result_paths = ("a", "b", "c")
                        batch = finalization.files.HandoffError()
                        mismatch = finalization.files.HandoffError("binding_mismatch")
                        individual = [mismatch, busy, source] if failure == "mixed" else [busy, mismatch, source]
                    if "packet" in failure:
                        record.original_locations = (("first", "a"), ("second", "b"), ("second", "c"))
                        mismatch = finalization.files.HandoffError("binding_mismatch")
                        individual = [mismatch, busy if failure == "later_packet" else source, source]
                        if failure == "earlier_packet":
                            record.original_locations = (("first", "a"), ("first", "b"), ("second", "c"))
                            individual = [busy, source, mismatch]
                    code = "observation_busy" if failure == "observation" else "database_busy"
                    with (mock.patch.object(answers, "original_preparation", return_value=object()),
                          mock.patch.object(answers, "review_view", return_value={"summary": "saved"}),
                          mock.patch.object(finalization.original_files, "read_original_batch", side_effect=batch),
                          mock.patch.object(finalization.original_files, "read_original", side_effect=individual) as read,
                          review_resume.observe_intake(record.basis, "d"*64)):
                        result = driver.execute(resume_registered=True, authorize_unstarted_registration=mock.Mock(),
                                                expected_resume_basis=finalization.resume_basis_digest(record))
                        trace = review_resume._active.get()
                        diagnostic = "binding_mismatch" if failure == "mixed" or failure.startswith("later_packet") else code
                        self.assertEqual((trace.stage, trace.failure), ("originals", diagnostic))
                    self.assertEqual(result["blocking_code"], code)
                    self.assertEqual(read.call_count, len(individual))
                    reports = driver._project_result.call_args.kwargs["available"]
                    self.assertEqual([row["status"] for row in reports],
                                     ["available" if item is source else "unavailable" for item in individual])
                    driver.observe_registration_recovery.assert_not_called()
                    driver.core.register.assert_not_called()
                    driver.core.complete.assert_not_called()
                    driver.journal.advance.assert_not_called()

    def test_async_mixed_failure_keeps_public_contention_after_fresh_readback(self):
        from task_governance_tool import review_answer_finalization as answers, review_resume

        driver, record = self.resume_fixture()
        del driver._originals
        record.registration = "dispatching"
        record.original_locations = (("first", "a"), ("second", "b"), ("second", "c"))
        record.packet_digest, record.preparation_id, record.continuation_sequence = "a"*64, "p", 1
        driver.caller = mock.Mock()
        driver.caller.require.return_value = "parent"
        driver.journal.read_observation.return_value = record
        paths = driver.resolution.paths = mock.Mock()
        paths.verification_resume_observation.side_effect = lambda _, terminal: terminal
        attempt, basis = "d"*64, finalization.resume_basis_digest(record)
        saved, diagnostic = {}, []

        def save(_driver, _attempt, terminal, value, **kwargs):
            saved[terminal] = review_resume._encode(value)

        def execute():
            result = driver.execute(resume_registered=True, authorize_unstarted_registration=mock.Mock(),
                                    expected_resume_basis=basis)
            diagnostic.append((result["blocking_code"], review_resume._active.get().failure))
            return result

        worker = review_resume.ResumeWorker()
        session = SimpleNamespace(closed=False, _worker_scope=nullcontext)
        busy = finalization.RepositoryError("database_busy")
        sources = [finalization.files.HandoffError("binding_mismatch"), busy,
                   SimpleNamespace(bound=SimpleNamespace(binding=object()))]
        with (mock.patch.object(answers, "original_preparation", return_value=object()),
              mock.patch.object(answers, "review_view", return_value={}),
              mock.patch.object(finalization.original_files, "read_original_batch", side_effect=busy),
              mock.patch.object(finalization.original_files, "read_original", side_effect=sources),
              mock.patch.object(review_resume, "_save", side_effect=save)):
            self.assertEqual(worker.start(session, driver, attempt, basis, execute), "resume_accepted")
            worker.thread.join(5)
            self.assertFalse(worker.thread.is_alive())
        self.assertEqual(diagnostic, [("database_busy", "binding_mismatch")])
        driver.core.register.assert_not_called()
        driver.journal.advance.assert_not_called()
        driver.execute = mock.Mock(return_value={"ok": True, "stages": {}, "blocking_code": None})
        with mock.patch.object(review_resume, "read_physical_file_bounded",
                               side_effect=lambda path, **kw: (saved[path], None)):
            result = review_resume.inspect_attempt(driver, attempt)
        driver.execute.assert_called_once_with(check=True, expected_resume_basis=basis)
        self.assertIsNone(result["blocking_code"])
        observation = result["resume_observation"]
        self.assertEqual((observation["outcome"], observation["stage"], observation["reason"]),
                         ("returned", "originals", "database_busy"))

    def test_dispatched_inventory_must_match_before_write_or_settlement(self):
        from task_governance_tool import review_answer_finalization as answers
        from task_governance_tool.review_answer_transport import CollectedSubmission

        locations = (("packet", "result"),)
        retained = tuple("tg_review_receipt_" + ch*16 for ch in "ab")
        for mode in ("explicit", "retained", "recorded"):
            for conflict in ("missing", "substitute", "reversed", "locations", "receipts"):
                driver, record = self.resume_fixture()
                record.registration = "dispatching"
                record.originals = (("child", "d"*64),)
                record.original_locations = locations
                record.retained_receipt_ids = retained
                if conflict == "missing":
                    record.retained_receipt_ids = ()
                elif conflict == "substitute":
                    record.retained_receipt_ids = (retained[0], "tg_review_receipt_" + "c"*16)
                elif conflict == "reversed":
                    record.retained_receipt_ids = retained[::-1]
                elif conflict == "locations":
                    record.original_locations = (("other", "result"),)
                else:
                    record.receipt_ids = (retained[0],)
                item = SimpleNamespace(target=None, session_binding=SimpleNamespace(
                    session_id="child", original_result_digest="d"*64))
                submission = CollectedSubmission("tg_review_preparation_" + "a"*16, None,
                    (item,), (), (), "sha256:" + "b"*64, b"")
                driver._continuation_submission.return_value = submission, locations, retained
                del driver.observe_registration_recovery
                driver.observe_completion_basis = mock.Mock(return_value=(None, {}))
                recovered = SimpleNamespace(originals=record.originals, locations=locations, retained=retained)
                with (self.subTest(mode=mode, conflict=conflict),
                      mock.patch.object(answers, "settled_registration",
                                        return_value=recovered if mode == "recorded" else None),
                      mock.patch.object(answers, "registered_ids") as admission):
                    result = driver.execute(resume_registered=mode == "explicit",
                        authorize_unstarted_registration=mock.Mock() if mode == "explicit" else None)
                    self.assertEqual(result["blocking_code"], "finalization_registration_incomplete")
                    admission.assert_not_called()
                    driver.core.register.assert_not_called()
                    driver.journal.advance.assert_not_called()

    def test_recovery_checks_old_continuation_capacity_for_both_drivers_before_writer(self):
        from task_governance_tool import review_answer_handoff as handoff
        from task_governance_tool.review_answer_transport import CollectedSubmission

        for explicit in (False, True):
            for dispatched in (False, True):
                driver, record = self.resume_fixture()
                record.registration = "dispatching"
                record.originals = tuple((f"child-{n}", "d"*64) for n in range(8))
                items = tuple(SimpleNamespace(target=None, session_binding=SimpleNamespace(
                    session_id=child, original_result_digest=digest)) for child, digest in record.originals)
                submission = CollectedSubmission("tg_review_preparation_" + "a"*16, None,
                    items, (), (), "sha256:" + "b"*64, b"")
                driver._continuation_submission.return_value = submission, (), ()
                driver._match_resume_authority = mock.Mock()
                driver.core.collection_registration.return_value = dict(status="absent", entries=[], reason=None,
                    current_basis=None, preparation_id=submission.preparation_id,
                    submission_digest=submission.submission_digest)
                admission = mock.Mock()
                admission.prove_not_dispatched.return_value = not dispatched
                with (self.subTest(explicit=explicit, dispatched=dispatched),
                      mock.patch.object(handoff, "registration_admission", return_value=nullcontext(admission)),
                      mock.patch.object(finalization, "require_effect_capacity",
                                        side_effect=finalization.RepositoryError("invalid_snapshot")) as capacity):
                    result = driver.execute(resume_registered=explicit,
                        authorize_unstarted_registration=mock.Mock() if explicit else None)
                    self.assertEqual(result["blocking_code"], "invalid_snapshot")
                    capacity.assert_called_once_with(record)
                    admission.require_new_worker_sources.assert_called_once()
                    driver.core.register.assert_not_called()
                    driver.journal.advance.assert_not_called()

    def recovered_intake(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from task_governance_tool import delegated_verification, review_resume, verification_entry as entry
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

        driver, record = self.resume_fixture()
        driver.repo = Path(self.enterContext(TemporaryDirectory()))
        paths = driver.resolution.paths = mock.Mock()
        target = driver.resolution.target = mock.Mock()
        parent, turn, call = str(uuid4()), str(uuid4()), "call_recovered"
        driver.caller = mock.Mock()
        driver.caller.require.return_value = parent
        driver.require_unstarted_handoff = mock.Mock()
        driver.execute = mock.Mock()
        paths.verification_entry_offer.return_value = driver.repo / ("entry-" + "a"*64 + ".json")
        paths.delegated_review_recovery_store.return_value = driver.repo / "recovery.sqlite"
        paths.review_preparation_store.return_value = driver.repo / "prep.sqlite"
        paths.review_answer_collection_store.return_value = driver.repo / "collection.sqlite"
        delegation = mock.Mock(path=driver.repo)
        session = mock.Mock(closed=False)
        session.config.repo = driver.repo
        session._runtime.return_value = {"comparison": "matching"}
        session._location.return_value = paths
        reader = mock.Mock()
        reader.observe_command.return_value = ChildTurn(parent, turn, "inProgress", "active")
        args = dict(event=entry.EVENT, session_id=parent, turn_id=turn, tool_use_id=call)
        stops = []

        def invoke(expected="database_busy"):
            stops.clear()
            offer = dict(task_id=driver.task_id, target_generation=1, attempt_id=None,
                         resume_basis=finalization.resume_basis_digest(record))
            with (mock.patch("task_governance_tool.state_resolver.canonical_state_paths", return_value=paths),
                  mock.patch.object(entry, "path_lexically_exists", return_value=True),
                  mock.patch.object(entry, "_require_configuration"), mock.patch.object(entry, "_required_choices"),
                  mock.patch.object(entry, "automatic_finalization_allowed", return_value=True),
                  mock.patch.object(entry, "read_physical_file_bounded", return_value=(json.dumps(offer), None)),
                  mock.patch.object(review_resume, "require_unused_attempt"),
                  mock.patch.object(finalization, "Finalizer", return_value=driver),
                  mock.patch.object(delegated_verification, "_journal", return_value=delegation),
                  mock.patch.object(review_resume._Trace, "log", lambda trace, event, **kw:
                                    stops.append(trace.failure) if event == "stopped" else None)):
                result = entry.intake(session, args, {"threadId": parent}, None, reader_factory=lambda **_: reader)
            self.assertEqual(result, dict(ok=False, status=expected, parent_may_end=False))
            self.assertEqual(stops, [expected])
            driver.execute.assert_not_called()
            session.resume_worker.start.assert_not_called()

        record.continuation_id = record.preparation_id = None
        record.continuation_sequence, record.packet_digest = 0, "a"*64
        return driver, record, delegation.read_observation.return_value, invoke

    @staticmethod
    def journal_for_lock_test(driver):
        path = driver.repo / "journal.sqlite"
        path.touch()
        journal = finalization.FinalizationRepository(path)
        journal.lock_path.write_bytes(b"1")
        return journal

    def test_recovered_intake_distinguishes_observation_and_authority_busy(self):
        import sqlite3
        from itertools import product
        from tests.test_review_answer_registration import failing_unlock
        from tests.test_state_resolver import ResolverFixture
        from task_governance_tool.review_effect_scope import generation_effect
        from task_governance_tool.review_wait_runtime import review_wait_repository as operational

        driver, record, _, invoke = self.recovered_intake()
        journal = self.journal_for_lock_test(driver)
        fixture = ResolverFixture(driver.repo)
        target = replace(fixture.initialize_fixed_uuid(), canonical_fixed=True, skill_root=fixture.skill_root)
        busy = sqlite3.OperationalError("fixture")
        sites = ("observation", "observation_close", "open", "query", "query_and_close", "close", "unlock")
        for site, fenced in product(sites, (False, True)):
            busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT if fenced else sqlite3.SQLITE_BUSY
            driver.journal.serial = journal.serial
            observation = site.startswith("observation")
            driver.journal.read_observation.side_effect = journal.read_observation if observation else None
            driver.journal.read_observation.return_value = record
            driver.journal.read.side_effect = journal.read
            with (self.subTest(site=site, fenced=fenced),
                  generation_effect(target, driver.task_id, 1) if fenced else nullcontext(),
                  mock.patch.object(operational, "connect_traced") as connect,
                  mock.patch.object(journal, "_load", return_value=(record, None)),
                  failing_unlock() if site == "unlock" else nullcontext()):
                if site == "open":
                    connect.side_effect = busy
                elif site in ("close", "observation_close"):
                    connect.return_value.close.side_effect = busy
                else:
                    connect.return_value.execute.side_effect = busy
                    if site == "query_and_close":
                        connect.return_value.close.side_effect = OSError("private")
                invoke("observation_busy" if observation else "database_busy")
                connect.assert_called_once()
                if observation or fenced:
                    self.assertEqual(connect.call_args.kwargs["timeout"], 0)
                if site != "open":
                    connect.return_value.close.assert_called_once()

    def test_recovered_authority_queries_after_initial_proof_stop_intake(self):
        import sqlite3
        from contextlib import ExitStack
        from hashlib import sha256
        from task_governance_tool import (delegated_verification as delegated, review_packet, review_preparation,
            review_answer_preparation as answers,
            review_handoff_preparation as handoff, storage, verification_entry as entry,
            verification_runner_service as runner)

        driver, record, progress, invoke = self.recovered_intake()
        paths, target = driver.resolution.paths, driver.resolution.target
        progress.binding = "sha256:" + "1"*64
        saved = progress.offer
        saved.handoff_basis.return_value = {}
        saved.directory, saved.reviewers = "saved", 1
        saved.basis.project_id, saved.basis.task_id = target.project.project_id, driver.task_id
        saved.attempt_id = "tg_verification_runner_attempt_" + "a"*16
        record.packet_path, record.result_paths = "saved/packet.json", ("saved/review-1.json",)
        record.packet_digest = sha256(b"{}").hexdigest()
        record.candidate, record.commit = None, "not_started"
        record.branch, record.commit_message = saved.branch, saved.commit_message
        driver.journal.read_observation.return_value = record
        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        for site in ("initial_close", "runner", "packet", "selection", "schema", "issued"):
            failed = mock.Mock()
            failed.execute.side_effect = busy
            failed.close.side_effect = busy if site == "initial_close" else OSError("cleanup")
            driver.require_unstarted_handoff.reset_mock()
            with (self.subTest(site=site),
                  mock.patch.object(delegated, "_recovered_journal", return_value=mock.Mock(path=paths.delegated_review_recovery_store())),
                  mock.patch.object(review_preparation.PreparationRepository, "is_unissued", return_value=site != "issued"),
                  mock.patch.object(storage, "connect_initialized_readonly",
                                    side_effect=[failed] if site == "initial_close" else [mock.Mock(), failed]),
                  mock.patch.object(runner, "connect_initialized_readonly", return_value=failed),
                  mock.patch.object(review_packet, "connect_initialized_readonly", return_value=failed),
                  mock.patch.object(review_preparation, "connect_initialized_readonly", return_value=failed),
                  mock.patch.object(review_preparation, "resolve", return_value=driver.resolution),
                  ExitStack() as scope):
                if site not in ("initial_close", "runner"):
                    scope.enter_context(mock.patch.object(runner, "inspect_delegated_verification"))
                    scope.enter_context(mock.patch.object(delegated, "_preparation_refusal", return_value=None))
                    scope.enter_context(mock.patch.object(handoff.files, "checked_path", return_value=driver.repo / "absent"))
                    scope.enter_context(mock.patch.object(handoff.files, "read_bounded", return_value=b"{}"))
                    packet = dict.fromkeys(("task", "contract", "review_target", "review_session_context", "verification_evidence"), {})
                    packet["review_target"] = {"kind": "external_revision"}
                    scope.enter_context(mock.patch.object(handoff.files, "decode_packet", return_value=packet))
                    scope.enter_context(mock.patch.object(handoff, "_packet", return_value=b"{}"))
                if site in ("selection", "schema", "issued"):
                    scope.enter_context(mock.patch.object(review_packet, "prepare_review_packet", return_value=packet))
                    scope.enter_context(mock.patch("task_governance_tool.review_finalization_capture.capture_packet_proof",
                        return_value=nullcontext(mock.Mock())))
                    packet["task"] = {"task_id": driver.task_id, "review_tier": 2}
                    packet["review_session_context"] = {"execution_id": "execution"}
                    scope.enter_context(mock.patch.object(answers, "resolve", return_value=driver.resolution))
                    scope.enter_context(mock.patch("task_governance_tool.setup_feature_config.answer_collection_allowed", return_value=True))
                    schema = mock.Mock()
                    schema.execute.return_value.fetchone.return_value = {"version": 40, "marker_count": 40}
                    scope.enter_context(mock.patch.object(answers, "connect_initialized_readonly",
                        return_value=failed if site == "selection" else schema))
                    scope.enter_context(mock.patch.object(handoff, "_requests", return_value={"review_requests": []}))
                if site == "issued":
                    target.skill_root = driver.repo
                    retained = SimpleNamespace(preparation_id=handoff.recovered_preparation_id(saved, record),
                        route="integrated", worker_attempt_id=saved.attempt_id, packet_path=record.packet_path,
                        packet_digest=record.packet_digest, result_paths=record.result_paths, collection_bases=(),
                        finalization_store=driver.journal.path.name)
                    scope.enter_context(mock.patch.object(review_preparation.PreparationRepository, "read_current", return_value=retained))
                    scope.enter_context(mock.patch("task_governance_tool.review_answer_collection_repository.CollectionRepository.serial_snapshot",
                        return_value=nullcontext((None, ()))))
                    scope.enter_context(mock.patch.object(handoff, "_observe_recovery_plan"))
                    scope.enter_context(mock.patch.object(entry, "_observe_recovery_policy", return_value=(mock.Mock(), None)))
                    scope.enter_context(mock.patch.object(finalization.git, "RecoveryTargetObservation"))
                    close = scope.enter_context(self.simulated_restore_close())
                    scope.enter_context(mock.patch.object(handoff.files, "check_recovery_material",
                        side_effect=lambda *a, publish, **kw: publish(False, lambda: False)))
                invoke()
                driver.require_unstarted_handoff.assert_called_once()
                failed.close.assert_called_once()
                if site == "issued":
                    close.assert_called_once_with(17)

    @staticmethod
    @contextmanager
    def simulated_restore_close(*, fail=True):
        from task_governance_tool import sqlite_connection

        filesystem = SimpleNamespace(name="posix", O_RDONLY=0, O_DIRECTORY=1, O_NOFOLLOW=2,
            open=mock.Mock(return_value=17), path=SimpleNamespace(samestat=lambda *_: True),
            fstat=mock.Mock(), close=mock.Mock(side_effect=OSError("unconfirmed") if fail else None))
        fcntl = SimpleNamespace(LOCK_SH=1, LOCK_EX=2, LOCK_NB=4, flock=mock.Mock())
        with mock.patch.object(sqlite_connection, "os", filesystem), mock.patch.dict(sys.modules, {"fcntl": fcntl}):
            yield filesystem.close

    def test_unissued_collection_proof_owns_close_until_publication(self):
        import sqlite3
        from hashlib import sha256
        from task_governance_tool import (review_answer_collection_repository as collections,
            review_handoff_preparation as handoff, review_preparation as preparation)
        from task_governance_tool.review_wait_runtime import review_wait_repository as operational
        from task_governance_tool.sqlite_connection import nonblocking_read_observation

        driver, record, _, invoke = self.recovered_intake()
        journal = self.journal_for_lock_test(driver)
        paths = driver.resolution.paths
        paths.review_wait_root = paths.fixed_root = driver.repo
        record.candidate, record.commit, record.packet_digest = None, "not_started", sha256(b"{}").hexdigest()
        record.basis = {"parent_thread_id": driver.caller.require(), "target_generation": 1}
        basis = dict(task_id=driver.task_id, parent_session_id=driver.caller.require(), project_id="project",
                     execution_id="execution", contract_revision=1, review_tier=2, target_generation=1,
                     target_kind="git_snapshot", target_value="target", target_base_revision="base",
                     verification_requirement="required", verification_not_required_reason="")
        packet = dict(task=dict(task_id=driver.task_id, review_tier=2, verification="check",
                                verification_not_required_reason=""),
                      review_session_context=dict(version=1, project_id="project", execution_id="execution"),
                      contract=dict(revision=1),
                      review_target=dict(kind="git_snapshot", value="target", base_revision="base", generation=1))

        @contextmanager
        def admit_recovery():
            with journal.serial():
                phase = "before_publication" if initialize.called else "before_collection"
                if site == phase:
                    with mock.patch.object(operational, "connect_traced", side_effect=busy) as connect:
                        try:
                            journal.read()
                        finally:
                            self.assertEqual(connect.call_args.kwargs["timeout"], 0)
                yield mock.Mock()

        def recover(*args):
            return preparation.publish_ready(driver.repo, record.packet_path, record.result_paths, driver.caller,
                route="integrated", collection_requests=("request",), recovery_id="saved", recovery_packet=b"{}",
                recovery_admission=admit_recovery, recovery_policy=mock.Mock(),
                recovery_observation=lambda publish: publish(False, lambda: False))

        def observe(connection, **kwargs):
            connection.execute("proof")
            return SimpleNamespace(basis=basis)

        @contextmanager
        def publish(*, admit, write_scope, **kwargs):
            with write_scope(), admit():
                snapshots[-1].close.assert_not_called()
                published()
            yield

        for site in ("proof", "provisional_close", "publication_close", "before_collection", "before_publication"):
            snapshots = [mock.Mock() for _ in range(4)]
            busy = sqlite3.OperationalError("private")
            busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
            if site == "proof":
                snapshots[2].execute.side_effect = busy
            elif site.endswith("_close"):
                snapshots[2 if site == "provisional_close" else 3].close.side_effect = busy
            published = mock.Mock()
            with (self.subTest(site=site),
                  mock.patch.object(handoff, "recover_unissued_handoff", side_effect=recover),
                  mock.patch.object(preparation, "resolve", return_value=driver.resolution),
                  mock.patch.object(preparation, "connect_initialized_readonly", side_effect=snapshots),
                  mock.patch.object(preparation, "current_schema_version", return_value=40),
                  mock.patch.object(preparation, "validate_task_review_storage"),
                  mock.patch.object(preparation, "read_preparation_basis", return_value=basis),
                  mock.patch.object(preparation.files, "decode_packet", return_value=packet),
                  mock.patch.object(preparation, "FinalizationRepository", return_value=driver.journal),
                  mock.patch.object(preparation, "PreparationRecord"),
                  mock.patch.object(preparation, "PreparationRepository") as store,
                  self.simulated_restore_close(fail=site in ("proof", "provisional_close")) as close,
                  mock.patch.object(preparation, "observe_preparation_basis", side_effect=observe),
                  mock.patch("task_governance_tool.review_effect_scope.generation_effect",
                             side_effect=lambda *_: nonblocking_read_observation()),
                  mock.patch.object(collections, "initial_record", return_value="empty"),
                  mock.patch.object(collections.CollectionRepository, "initialize", return_value=("empty",)) as initialize):
                store.return_value.serial.side_effect = publish
                if site == "publication_close":
                    with self.assertRaises(sqlite3.OperationalError) as stop:
                        invoke()
                    self.assertIs(stop.exception, busy)
                    initialize.assert_called_once()
                    published.assert_called_once()
                    snapshots[3].close.assert_called_once()
                elif site.startswith("before_"):
                    invoke()
                    published.assert_not_called()
                    self.assertEqual(initialize.call_count, int(site == "before_publication"))
                    snapshots[2 + initialize.call_count].close.assert_not_called()
                else:
                    invoke()
                    close.assert_called_once_with(17)
                    initialize.assert_not_called()
                    store.return_value.serial.assert_not_called()
                for snapshot in snapshots[:2 if site == "before_collection" else 3]:
                    snapshot.close.assert_called_once()

    def test_issued_packet_lookup_preserves_busy_before_submission(self):
        import sqlite3
        from hashlib import sha256
        from task_governance_tool import review_answer_preparation as answers, review_resume, storage
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        raw = b"packet"
        for site in ("schema", "locator", "basis", "continuation"):
            driver, record = self.resume_fixture()
            record.continuation_id, record.continuation_sequence = None, 0
            record.packet_digest, record.preparation_id = sha256(raw).hexdigest(), "preparation"
            driver.resolution.target = mock.Mock()
            driver.resolution.paths = mock.Mock()
            packet = dict(task={"task_id": driver.task_id}, review_target={"generation": 1},
                          review_session_context={"version": 2 if site == "continuation" else 1, "execution_id": "exec"})
            failed = mock.Mock(in_transaction=True)
            failed.execute.side_effect = busy
            failed.close.side_effect = OSError("cleanup")
            first = mock.Mock()
            locator = dict(parent_thread_id="parent", task_id=driver.task_id)
            with (self.subTest(site=site), review_resume.observe_intake(record.basis, "b"*64),
                  classify_resume_reads(),
                  mock.patch.object(finalization.files, "checked_path"),
                  mock.patch.object(finalization.files, "read_bounded", return_value=raw),
                  mock.patch.object(finalization.files, "decode_packet", return_value=packet),
                  mock.patch.object(answers, "resolve", return_value=driver.resolution),
                  mock.patch.object(answers, "path_lexically_exists", return_value=True),
                  mock.patch.object(answers, "PreparationRepository") as journal,
                  mock.patch.object(answers, "connect_initialized_readonly", side_effect=[first, failed] if site == "basis" else [failed]),
                  mock.patch("task_governance_tool.review_answer_continuation_preparation.resolve", return_value=driver.resolution),
                  mock.patch.object(storage, "connect_initialized_readonly", return_value=failed)):
                if site == "continuation":
                    with self.assertRaisesRegex(finalization.RepositoryError, "^database_busy$"):
                        finalization.original_files.read_original(driver.repo, record.packet_path, "result")
                else:
                    from contextlib import ExitStack
                    with ExitStack() as scope:
                        if site != "schema":
                            scope.enter_context(mock.patch.object(answers, "current_schema_version", return_value=40))
                        if site == "basis":
                            scope.enter_context(mock.patch.object(answers, "read_wait_basis", return_value=locator))
                            journal.return_value.read_current.return_value = SimpleNamespace(
                                packet_path=record.packet_path, packet_digest=record.packet_digest, version=2)
                        result = driver.execute(resume_registered=True, authorize_unstarted_registration=mock.Mock(),
                            expected_resume_basis=finalization.resume_basis_digest(record))
                    self.assertEqual((result["blocking_code"], review_resume._active.get().failure),
                                     ("database_busy", "database_busy"))
                failed.close.assert_called_once()
                driver.core.register.assert_not_called()
                driver.journal.advance.assert_not_called()

    def test_task_detail_owns_each_snapshot_through_query_and_close(self):
        import sqlite3
        from task_governance_tool import cli, storage
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        driver = self.fixture_finalizer()
        core = finalization.Core("repo", mock.Mock(), mock.Mock())
        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        for second in (False, True):
            first, later = mock.Mock(in_transaction=False), mock.Mock()
            failed = later if second else first
            failed.execute.side_effect = busy
            failed.close.side_effect = OSError("cleanup")

            def select(*args, **kwargs):
                first.close.assert_called_once()
                return None

            with (self.subTest(second=second), classify_resume_reads(),
                  mock.patch.object(storage, "connect_initialized_readonly", return_value=first),
                  mock.patch.object(cli, "connect_initialized_task_readonly", return_value=later) as reopen,
                  finalization._use_runner_selector(select)):
                if second:
                    first.execute.return_value.fetchone.return_value = {"status": "in_progress",
                        "review_target_runner_basis_version": 2}
                fetch = cli.fetch_validated_current_task_row

                def read(connection, **kwargs):
                    if second and connection is first:
                        return connection.execute("SELECT 1").fetchone()
                    return fetch(connection, **kwargs)

                with (mock.patch.object(cli, "fetch_validated_current_task_row", side_effect=read),
                      mock.patch.object(cli, "row_to_internal_task", side_effect=dict),
                      self.assertRaisesRegex(finalization.RepositoryError, "^database_busy$")):
                    core.read(driver.task_id)
                first.close.assert_called_once()
                self.assertEqual((reopen.call_count, later.close.call_count), (int(second), int(second)))
        with mock.patch.object(cli, "connect_initialized_task_readonly") as connect:
            connect.return_value.execute.side_effect = busy
            public = cli.read_task_detail(core.context("task.show", task_id=driver.task_id), public_display=True)
            self.assertEqual(public.errors[0]["code"], "database_busy")
            connect.return_value.close.assert_called_once()

    @staticmethod
    def busy_snapshot(*, fail_close=True):
        import sqlite3
        snapshot = mock.Mock()
        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        snapshot.execute.side_effect = busy
        if fail_close:
            snapshot.close.side_effect = sqlite3.OperationalError("unconfirmed close")
        return snapshot

    def test_generation_read_stops_both_registration_routes_before_writer_on_cleanup_failure(self):
        from itertools import product
        from tests.test_review_answer_registration import failing_unlock
        from task_governance_tool import cli, review_answer_registration as collected, review_effect_scope, storage
        from task_governance_tool.review_answer_transport import CollectedSubmission
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        driver, _, _ = self.legacy_material()
        core = finalization.Core(driver.repo, mock.Mock(), mock.Mock())
        journal = self.journal_for_lock_test(driver)
        for route, failure in product(("legacy", "collected"), ("close", "unlock", "both")):
            submission = (SimpleNamespace(continuation=None) if route == "legacy" else
                          CollectedSubmission("p", None, (), (), (), "digest", b""))
            snapshot = self.busy_snapshot(fail_close=failure != "unlock")
            held = mock.Mock()
            with (self.subTest(route=route, failure=failure), classify_resume_reads(),
                  mock.patch.object(review_effect_scope, "task_effect", return_value=nullcontext(held)),
                  mock.patch.object(storage, "connect_initialized_readonly", return_value=snapshot),
                  mock.patch.object(collected, "registration_write_scope", side_effect=lambda *a, **kw: journal.serial()),
                  mock.patch.object(collected, "connect_initialized") as collected_writer,
                  mock.patch.object(cli, "_open_review_command_writer") as legacy_writer,
                  failing_unlock() if failure != "close" else nullcontext(),
                  self.assertRaises((finalization.FinalizationError, finalization.RepositoryError)) as stop):
                core.register(driver.task_id, submission, basis=mock.Mock(), write_scope=journal.serial)
            self.assertEqual(stop.exception.code, "database_busy")
            snapshot.execute.assert_called_once()
            snapshot.close.assert_called_once()
            held.mark.assert_not_called()
            legacy_writer.assert_not_called()
            collected_writer.assert_not_called()

    def test_nested_registration_fence_preserves_read_stop_on_descriptor_close_failure(self):
        from itertools import product
        from tests.test_state_resolver import ResolverFixture
        from task_governance_tool import cli, review_answer_registration as collected, review_effect_scope, storage
        from task_governance_tool.review_answer_transport import CollectedSubmission
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads
        from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy

        driver, _, _ = self.legacy_material()
        fixture = ResolverFixture(driver.repo)
        target = replace(fixture.initialize_fixed_uuid(), canonical_fixed=True, skill_root=fixture.skill_root)
        driver.resolution.target = target
        driver.journal = self.journal_for_lock_test(driver)
        core = finalization.Core(fixture.repo, target, mock.Mock())
        # Windows pins the file, POSIX locks its parent directory. Really close
        # the owned descriptor before simulating lost confirmation of that close.
        guarded = target.db_path if os.name == "nt" else target.db_path.parent
        real_open, real_close = os.open, os.close

        def track(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if path == guarded:
                opened.append(fd)
            return fd

        def close(fd):
            real_close(fd)
            if fd in opened:
                closed.append(fd)
                raise OSError("unconfirmed")

        for route, site in product(("legacy", "collected"), ("open", "query", "ordinary")):
            opened, closed = [], []
            submission = (SimpleNamespace(continuation=None) if route == "legacy" else
                          CollectedSubmission("p", None, (), (), (), "digest", b""))
            snapshot = self.busy_snapshot(fail_close=False)
            if site == "ordinary":
                snapshot.execute.side_effect = ValueError("invalid")
            with self.subTest(route=route, site=site), classify_resume_reads():
                with (mock.patch.object(os, "open", side_effect=track), mock.patch.object(os, "close", side_effect=close),
                      mock.patch.object(storage, "connect_initialized_readonly", return_value=snapshot,
                                        side_effect=ReadOnlyDatabaseBusy() if site == "open" else None),
                      mock.patch.object(collected, "registration_write_scope", side_effect=lambda *a, **kw: driver._write_journal()),
                      mock.patch.object(collected, "connect_initialized") as collected_writer,
                      mock.patch.object(cli, "_open_review_command_writer") as legacy_writer,
                      self.assertRaises(OSError if site == "ordinary" else finalization.RepositoryError) as stop):
                    core.register(driver.task_id, submission, basis=mock.Mock(), write_scope=driver._write_journal)
                self.assertEqual(len(opened), 1)
                self.assertEqual(closed, opened)
                self.assertFalse(review_effect_scope.task_effect_is_held())
                legacy_writer.assert_not_called()
                collected_writer.assert_not_called()
                if site != "ordinary":
                    self.assertEqual(finalization._code(stop.exception), "database_busy")
                    self.assertEqual(stop.exception.__cause__.code, "state_unreadable")

    def test_completion_check_and_write_keep_busy_on_each_owned_snapshot(self):
        from itertools import product
        from task_governance_tool import cli, completion_workflow as workflow
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        driver = self.fixture_finalizer()
        core = finalization.Core("repo", mock.Mock(), mock.Mock())
        basis = SimpleNamespace(task={"review_target_runner_basis_version": 2}, ownership=None, semantic_token="t")
        plan = workflow.CompletionPlan(mock.Mock(), basis, SimpleNamespace(completion_evidence_revision="a"*40))
        for check, failed_read in product((True, False), range(3)):
            snapshots = [mock.Mock() for _ in range(failed_read)] + [self.busy_snapshot()]
            for snapshot in snapshots[:-1]:
                snapshot.execute.return_value = basis
            with (self.subTest(check=check, failed_read=failed_read), classify_resume_reads(),
                  mock.patch.object(workflow, "connect_initialized_readonly", side_effect=snapshots) as opened,
                  mock.patch.object(workflow, "capture_completion_basis", side_effect=lambda con, *a, **kw: con.execute("read")),
                  mock.patch.object(workflow, "validate_completion_basic_prerequisites"),
                  mock.patch.object(workflow, "validate_completion_selector_prerequisites"),
                  mock.patch.object(workflow, "prepare_request_against_basis", return_value=plan),
                  mock.patch.object(cli, "select_current_verification_runner_basis") as selector,
                  mock.patch.object(workflow, "connect_initialized") as writer,
                  self.assertRaises((finalization.FinalizationError, finalization.RepositoryError)) as stop):
                core.complete(driver.task_id, "a"*40, basis=mock.Mock(), check=check)
            self.assertEqual(stop.exception.code, "database_busy")
            self.assertEqual(opened.call_count, len(snapshots))
            self.assertEqual(selector.call_count, int(failed_read == 2))
            for snapshot in snapshots:
                snapshot.close.assert_called_once()
            writer.assert_not_called()

    def test_report_contention_does_not_erase_completion_or_return_success(self):
        import sqlite3
        from task_governance_tool import review_finalization_repository as repo, review_resume
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads
        from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy

        driver, record = self.resume_fixture()
        del driver._project_result
        record.continuation_id, record.candidate = None, "c"*40
        record.packet_digest, record.preparation_id, record.continuation_sequence = "a"*64, "p", 0
        record.registration = record.commit = record.completion = "succeeded"
        record.receipt_ids, record.originals = ("receipt",), (("actor", "digest"),)
        driver.caller = mock.Mock()
        driver.caller.require.return_value = "parent"
        driver._match = driver._require_registration = driver._require_candidate_basis = mock.Mock()
        driver.observe_completion_basis = mock.Mock(return_value=(record.candidate, None))
        driver.core.read.return_value = driver._matched_state.return_value = dict(
            task=dict(status="done", title="task"), events=[], latest_checkpoint=None, verification_evidence={},
            review_evidence=dict(current_receipts=[{"review_receipt_id": "receipt"}]))
        basis = finalization.resume_basis_digest(record)
        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT

        def execute():
            with classify_resume_reads():
                return driver.execute(resume_registered=True, expected_resume_basis=basis)

        with (mock.patch.object(finalization, "require_matching_completion"),
              mock.patch.object(finalization, "observe_finalization_publication", return_value=record.candidate),
              mock.patch.object(finalization, "registered_originals", return_value=record.receipt_ids) as originals,
              mock.patch.object(repo, "connect_initialized_readonly") as connect):
            for site in ("open", "query", "originals"):
                with self.subTest(site=site), review_resume.observe_intake(record.basis, "a"*64):
                    connect.side_effect = ReadOnlyDatabaseBusy() if site == "open" else None
                    connect.return_value.execute.side_effect = busy
                    if site == "originals":
                        originals.side_effect = ReadOnlyDatabaseBusy()
                        driver._originals.side_effect = finalization.FinalizationError("binding_mismatch")
                    result = execute()
                    self.assertEqual((result["ok"], result["status"], result["blocking_code"]),
                                     (False, "attention_required", "database_busy"))
                    self.assertEqual(set(result["stages"].values()), {"succeeded"})
                    self.assertEqual((result["task_status"], result["commit_id"]), ("done", record.candidate))
                    self.assertIsNone(result["reported_receipts"])
                    trace = review_resume._active.get()
                    if site == "originals":
                        self.assertEqual((trace.failure, trace.contention), ("binding_mismatch", "database_busy"))
                    else:
                        self.assertEqual(result["observed_registered_receipt_ids"], ["receipt"])
                        self.assertEqual((trace.stage, trace.failure), ("report", "database_busy"))
                        ordinary = driver._project_result(check=True, available=[], error=None, gate=None,
                            git_validation=None, require_report_basis=True, record=record)
                        self.assertTrue(ordinary["ok"])
                        self.assertIn("reported_reviews_and_findings", ordinary["unavailable"])
                        worker = review_resume.ResumeWorker()
                        with mock.patch.object(review_resume, "_save") as save:
                            session = SimpleNamespace(closed=False, _worker_scope=nullcontext)
                            self.assertEqual(worker.start(session, driver, "d"*64, basis, execute), "resume_accepted")
                            worker.thread.join(5)
                            self.assertFalse(worker.thread.is_alive())
                            terminal = save.call_args.args[3]
                            self.assertEqual((terminal["stage"], terminal["reason"]), ("report", "database_busy"))
        driver.core.register.assert_not_called()
        driver.journal.advance.assert_not_called()

    def test_saved_registration_and_rechecks_keep_read_stop_through_close(self):
        import sqlite3
        from task_governance_tool import review_finalization_repository as repo, review_resume
        from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy, StorageError
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        wrapped = StorageError("project_state_unreadable", "private")
        wrapped.__cause__ = busy
        for failure in (busy, wrapped, ReadOnlyDatabaseBusy()):
            driver, record = self.resume_fixture()
            record.registration, record.receipt_ids = "succeeded", ("receipt",)
            record.packet_digest, record.preparation_id, record.continuation_sequence = "a"*64, "p", 1
            with self.subTest(failure=type(failure)), mock.patch.object(repo, "connect_initialized_readonly") as connect:
                connection = connect.return_value
                connection.execute.side_effect = failure
                with self.assertRaises(type(failure)):
                    repo.registered_originals(driver.resolution.target, record, record.receipt_ids)
                with review_resume.observe_intake(record.basis, "a"*64), classify_resume_reads():
                    result = driver.execute(resume_registered=True, expected_resume_basis=finalization.resume_basis_digest(record))
                    trace = review_resume._active.get()
                    self.assertEqual((result["blocking_code"], trace.stage, trace.failure),
                                     ("database_busy", "registration", "database_busy"))
                    connection.close.side_effect = OSError("cleanup")
                    with self.assertRaisesRegex(repo.RepositoryError, "^database_busy$"):
                        driver._require_registration(record)
                self.assertIn("FROM review_receipts", connection.execute.call_args.args[0])
                self.assertEqual(connection.close.call_count, 3)
                driver.core.register.assert_not_called()
                driver.journal.advance.assert_not_called()

    def test_registration_snapshot_close_alone_can_stop_recovery(self):
        import sqlite3
        from task_governance_tool import review_finalization_repository as repo, review_resume
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        for code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT):
            driver, record = self.resume_fixture()
            record.registration, record.receipt_ids = "succeeded", ("receipt",)
            record.packet_digest, record.preparation_id, record.continuation_sequence = "a"*64, "p", 1
            busy = sqlite3.OperationalError("private")
            busy.sqlite_errorcode = code
            with (self.subTest(code=code), mock.patch.object(repo, "connect_initialized_readonly") as connect,
                  mock.patch.object(repo, "registered_originals_in", return_value=record.receipt_ids) as read):
                connect.return_value.close.side_effect = busy
                with self.assertRaises(sqlite3.OperationalError):
                    repo.registered_originals(driver.resolution.target, record, record.receipt_ids)
                with review_resume.observe_intake(record.basis, "a"*64), classify_resume_reads():
                    result = driver.execute(resume_registered=True, expected_resume_basis=finalization.resume_basis_digest(record))
                    self.assertEqual((result["blocking_code"], review_resume._active.get().failure),
                                     ("database_busy", "database_busy"))
                self.assertEqual((read.call_count, connect.return_value.close.call_count), (2, 2))
                driver.journal.advance.assert_not_called()
                driver.core.register.assert_not_called()

    def test_registered_resume_retains_first_busy_during_validation_cleanup(self):
        import sqlite3
        from task_governance_tool import review_resume, storage
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        for code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT, sqlite3.SQLITE_LOCKED, None):
            confirmed = code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_BUSY_SNAPSHOT)
            for site in ("rollback", "close", "rollback_then_close", "close_after_rollback_error"):
                driver, record = self.resume_fixture()
                driver.resolution.target.db_path = mock.sentinel.db_path
                record.registration, record.receipt_ids = "succeeded", ("receipt",)
                record.packet_digest, record.preparation_id, record.continuation_sequence = "a"*64, "p", 1
                error = sqlite3.OperationalError("busy")
                if code is not None:
                    error.sqlite_errorcode = code
                with (self.subTest(code=code, site=site),
                      mock.patch.object(storage, "connect_readonly") as opened,
                      mock.patch.object(storage, "validate_current_database", side_effect=ValueError("invalid")),
                      review_resume.observe_intake(record.basis, "a"*64), classify_resume_reads()):
                    connection = opened.return_value
                    if site.startswith("rollback"):
                        connection.rollback.side_effect = error
                    else:
                        connection.close.side_effect = error
                    if site == "rollback_then_close":
                        connection.close.side_effect = OSError("close")
                    if site == "close_after_rollback_error":
                        connection.rollback.side_effect = OSError("rollback")
                    result = driver.execute(resume_registered=True, expected_resume_basis=finalization.resume_basis_digest(record))
                    self.assertEqual(connection.method_calls, [mock.call.rollback(), mock.call.close()])
                    driver.journal.advance.assert_not_called()
                    driver.core.register.assert_not_called()
                    expected = "database_busy" if confirmed else "finalization_unavailable"
                    self.assertEqual((result["blocking_code"], review_resume._active.get().failure), (expected, expected))

    def test_validation_failure_always_closes_without_losing_busy(self):
        import sqlite3
        from task_governance_tool import storage
        from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy, StorageError

        busy = sqlite3.OperationalError("private")
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
        wrapped = StorageError("project_state_unreadable", "private")
        wrapped.__cause__ = busy
        for failure, expected in ((busy, ReadOnlyDatabaseBusy), (ReadOnlyDatabaseBusy(), ReadOnlyDatabaseBusy),
                                  (wrapped, ReadOnlyDatabaseBusy), (sqlite3.OperationalError("busy"), OSError)):
            for cleanup in ("rollback", "close", "both"):
                with self.subTest(failure=failure, cleanup=cleanup), mock.patch.object(storage, "connect_readonly") as open_db:
                    connection = open_db.return_value
                    if cleanup != "close":
                        connection.rollback.side_effect = OSError("rollback")
                    if cleanup != "rollback":
                        connection.close.side_effect = OSError("close")
                    with self.assertRaises(expected):
                        storage._connect_validated_readonly(mock.Mock(), validator=mock.Mock(side_effect=failure))
                    self.assertEqual(connection.method_calls, [mock.call.rollback(), mock.call.close()])

    def test_legacy_history_busy_stops_explicit_recovery_without_changing_inspection(self):
        import sqlite3
        from task_governance_tool import delegated_registration_history as history, review_resume
        from task_governance_tool import review_answer_finalization as answers, review_finalization_repository as repository
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads
        from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy

        native = sqlite3.OperationalError("fixture")
        native.sqlite_errorcode = sqlite3.SQLITE_BUSY
        for failure, cleanup in ((native, None), (ReadOnlyDatabaseBusy(), None),
                                 (repository.RepositoryError("database_busy"), None),
                                 (native, OSError("cleanup")), (ReadOnlyDatabaseBusy(), OSError("cleanup")),
                                 (repository.RepositoryError("database_busy"), OSError("cleanup"))):
            driver, record = self.resume_fixture()
            record.continuation_id, record.preparation_id, record.continuation_sequence = None, None, 0
            record.packet_digest = "a"*64
            root = SimpleNamespace(version=1, basis=dict(record.basis, parent_session_id="fixture"))
            del driver.observe_registration_recovery
            state = {"review_evidence": {"counts": {"receipts_current_generation": 1}}}
            driver.observe_completion_basis = mock.Mock(return_value=(None, state))
            with (self.subTest(failure=type(failure), cleanup=cleanup),
                  mock.patch.object(answers, "original_preparation", return_value=root),
                  mock.patch.object(finalization.original_files, "observe_legacy_initial_originals"),
                  mock.patch.object(repository, "connect_initialized_readonly") as opened,
                  mock.patch.object(history, "historical_registration_candidates", side_effect=failure)):
                self.assertEqual(history.observe_original_registrations(None, "p", "t", 1).state, "unavailable")
                opened.return_value.close.side_effect = cleanup
                with review_resume.observe_intake(record.basis, "c"*64), classify_resume_reads():
                    result = driver.execute(resume_registered=True, expected_resume_basis=finalization.resume_basis_digest(record))
                    trace = review_resume._active.get()
                    self.assertEqual((trace.stage, trace.failure), ("registration", "database_busy"))
                self.assertEqual(result["blocking_code"], "database_busy")
                driver.core.register.assert_not_called()
                driver.journal.advance.assert_not_called()

    def invoke_resume_hook(self, resume, diagnostic):
        from task_governance_tool import verification_entry as entry
        session, parent = mock.Mock(), str(uuid4())
        args = dict(event=entry.EVENT, session_id=parent, tool_use_id="call_resume")
        with (mock.patch("task_governance_tool.state_resolver.canonical_state_paths",
                         return_value=session._location.return_value),
              mock.patch.object(entry, "path_lexically_exists", return_value=True),
              mock.patch.object(entry, "_admit", side_effect=resume)):
            return entry.intake(session, args, {"threadId": parent}, diagnostic)

    def test_authority_busy_survives_unconfirmed_dispatch_and_report_unlock(self):
        import sqlite3
        from tests.test_review_answer_registration import failing_unlock
        from task_governance_tool import review_resume as recovery

        for site in ("dispatch", "closing"):
            driver, record, ignored = self.legacy_material()
            record.preparation_id, record.continuation_sequence = "p", 1
            journal = self.journal_for_lock_test(driver)
            busy = sqlite3.OperationalError("private")
            busy.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
            inspection = mock.Mock()
            inspection.first_issue.return_value = None
            resolution = mock.Mock(error_code=None, binding="matching")
            entered = mock.Mock()

            def verify(*args, **kwargs):
                driver._match_active(record)

            def writer(*args, write_scope, **kwargs):
                with write_scope():
                    entered()

            def resume(*args):
                with recovery.observe_intake(record.basis, "b"*64), recovery.explicit_writes(driver, mock.Mock()):
                    traces.append(recovery._active.get())
                    return driver.execute(resume_registered=True, authorize_unstarted_registration=mock.Mock(),
                                          expected_resume_basis=finalization.resume_basis_digest(record))

            if site == "dispatch":
                driver.journal.serial.side_effect = [nullcontext(), journal.serial(), nullcontext()]
                driver._observe_dispatch_inputs.return_value = verify, ignored
                driver.core.register.side_effect = writer
            else:
                driver.journal.serial.side_effect = [nullcontext(), journal.serial()]
                driver._originals.side_effect = finalization.FinalizationError("binding_mismatch")
                driver._matched_state.side_effect = verify
            traces = []
            diagnostic = mock.Mock()
            with (self.subTest(site=site), failing_unlock(),
                  mock.patch.object(recovery, "resolve", return_value=driver.resolution),
                  mock.patch.object(review_wait_basis, "inspect_project_scope", return_value=inspection),
                  mock.patch.object(review_wait_basis, "resolve_project_state", return_value=resolution),
                  mock.patch.object(review_wait_basis, "read_wait_basis", side_effect=busy) as read):
                result = self.invoke_resume_hook(resume, diagnostic)
                read.assert_called_once()
                if site == "closing":
                    self.assertEqual(result, {"ok": False, "status": "database_busy", "parent_may_end": False})
                    diagnostic.capture.assert_called_once_with(result={"reason": "database_busy"})
                    driver.core.register.assert_not_called()
                else:
                    self.assertEqual(result["blocking_code"], "database_busy")
                    driver.core.register.assert_called_once()
                self.assertEqual(traces[0].contention, "database_busy")
                self.assertEqual(traces[0].failure, "binding_mismatch" if site == "closing" else "database_busy")
                entered.assert_not_called()
                driver.journal.advance.assert_not_called()

    def test_unconfirmed_release_preserves_only_declared_read_stops(self):
        from tests.test_review_answer_registration import failing_unlock
        from task_governance_tool.review_handoff_scope import ReviewHandoffScopeError
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        driver, _, _ = self.legacy_material()
        journal = self.journal_for_lock_test(driver)
        for error, expected in (
                (ReviewHandoffScopeError("database_busy"), "database_busy"),
                (finalization.FinalizationError("database_busy"), "database_busy"),
                (finalization.StorageError("database_busy", "private"), "state_unreadable"),
                (finalization.RepositoryError("writer_busy"), "state_unreadable")):
            with (self.subTest(error=type(error)), classify_resume_reads(), failing_unlock(),
                  self.assertRaises(finalization.RepositoryError) as stopped, journal.serial()):
                raise error
            self.assertEqual(stopped.exception.code, expected)
            if expected == "database_busy":
                self.assertEqual(stopped.exception.__cause__.code, "state_unreadable")

    def test_synchronous_report_busy_reaches_hook_at_each_projection_read(self):
        from itertools import product
        from task_governance_tool import review_resume, verification_entry as entry
        from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy

        for site, secondary in product(("opening", "projection", "closing"), ("database_busy", "state_unreadable")):
            driver, record = self.resume_fixture()
            record.packet_digest, record.preparation_id, record.continuation_sequence = "a"*64, "p", 1
            busy = finalization.RepositoryError("database_busy")
            driver._originals.side_effect = busy
            failure = finalization.RepositoryError(secondary)
            if site == "projection":
                driver._project_result.side_effect = ReadOnlyDatabaseBusy() if secondary == "database_busy" else failure
            else:
                driver.journal.read.side_effect = [record, failure] if site == "opening" else [record, record, failure]

            def resume(*args):
                with review_resume.observe_intake(record.basis, "b"*64):
                    trace = review_resume._active.get()
                    if secondary == "state_unreadable":
                        review_resume.observe_originals([{"status": "unavailable", "code": "binding_mismatch"}])
                    traces.append(trace)
                    return driver.execute(resume_registered=True,
                        expected_resume_basis=finalization.resume_basis_digest(record))

            traces = []
            diagnostic = mock.Mock()
            with self.subTest(site=site, secondary=secondary):
                result = self.invoke_resume_hook(resume, diagnostic)
            self.assertEqual(result, {"ok": False, "status": "database_busy", "parent_may_end": False})
            self.assertEqual(traces[0].failure, "binding_mismatch" if secondary == "state_unreadable" else "database_busy")
            self.assertEqual(driver.journal.read.call_count, {"opening": 2, "projection": 2, "closing": 3}[site])
            diagnostic.capture.assert_called_once_with(result={"reason": "database_busy"})
            self.assertIn("database_busy", entry.hook_output(result)["systemMessage"])
            driver.core.register.assert_not_called()
            driver.journal.advance.assert_not_called()

    def test_resume_original_failure_stage_reaches_log_and_terminal_observation(self):
        from task_governance_tool import review_resume as recovery
        cases = [(mode, None) for mode in ("missing", "initial", "continuation")]
        cases.extend((mode, code) for mode in ("initial", "continuation", "registered")
                     for code in ("binding_mismatch", "collection_unavailable", "database_busy",
                                  "observation_busy", "private text"))
        for mode, reason in cases:
            driver, record = self.resume_fixture()
            driver.caller = mock.Mock()
            record.preparation_id, record.packet_digest, record.continuation_sequence = "p", "a"*64, 1
            driver.caller.require.return_value = "parent"
            failure = finalization.FinalizationError("database_busy")
            if mode == "missing":
                driver._originals.return_value = [{"status": "unavailable"}]
            if reason:
                driver._originals.return_value = [{"status": "available"},
                    {"status": "unavailable", "code": reason},
                    {"status": "unavailable", "code": "writer_busy"}]
            if mode == "registered":
                record.registration = "succeeded"
            if mode == "initial":
                record.continuation_id = None
            driver._continuation_submission.side_effect = failure
            events = []
            worker = recovery.ResumeWorker()

            def execute():
                return driver.execute(guard=lambda retain: recovery.stage("task"), resume_registered=True,
                                      expected_resume_basis=finalization.resume_basis_digest(record),
                                      authorize_unstarted_registration=mock.Mock())

            with (mock.patch.object(finalization.original_files, "submission", side_effect=failure) as initial,
                  mock.patch.object(recovery, "_save") as save,
                  mock.patch.object(recovery._Trace, "log", lambda trace, event, **kw:
                      events.append((event, trace.stage, trace.failure)))):
                self.assertEqual(worker.start(SimpleNamespace(closed=False, _worker_scope=nullcontext),
                    driver, "d"*64, "basis", execute), "resume_accepted")
                worker.thread.join(5)
                self.assertTrue(worker.close())
            self.assertEqual(initial.call_count, int(mode == "initial" and not reason))
            self.assertEqual(driver._continuation_submission.call_count, int(mode == "continuation" and not reason))
            expected = "finalization_originals_unavailable" if mode == "missing" else "database_busy"
            if reason:
                expected = reason if reason != "private text" else "writer_busy"
                self.assertEqual(driver._project_result.call_args.kwargs["error"], "finalization_originals_unavailable")
            self.assertIn(("stopped", "originals", expected), events)
            self.assertTrue(save.call_args.args[2])
            result = save.call_args.args[3]
            self.assertEqual((result["stage"], result["reason"]), ("originals", expected))
            driver.core.register.assert_not_called()

    def test_later_registration_read_keeps_original_contention_stage(self):
        from task_governance_tool import review_resume as recovery
        driver, record = self.resume_fixture()
        driver._originals.return_value = [{"status": "available"},
                                         {"status": "unavailable", "code": "database_busy"}]
        offer = {"task_id": driver.task_id, "target_generation": driver.generation}
        with self.assertRaises(finalization.FinalizationError), recovery.observe_intake(offer, "b"*64):
            trace = recovery._active.get()
            recovery.stage("task")
            driver._require_registration(record)
        self.assertEqual((trace.stage, trace.failure), ("originals", "database_busy"))

    def test_dispatch_reread_tracks_originals_before_a_report_exists(self):
        from task_governance_tool import review_answer_finalization, review_resume as recovery
        from task_governance_tool.review_wait_runtime.review_wait_repository import ObservationBusy
        driver, record, _ = self.legacy_material()
        del driver._observe_dispatch_inputs, driver._originals
        record.registration, record.original_locations, record.branch = "succeeded", (), "refs/heads/main"
        driver.caller = mock.Mock()
        driver.caller.require.return_value = "parent"
        events = []

        def execute():
            recovery.stage("task")
            driver._observe_dispatch_inputs(record, require_originals=True)
            return {"ok": True}

        with (mock.patch.object(finalization.files, "ignore_inputs"),
              mock.patch.object(finalization.files, "confirm_ignore_observation"),
              mock.patch.object(review_answer_finalization, "original_preparation", side_effect=ObservationBusy()) as read,
              mock.patch.object(recovery, "_save") as save,
              mock.patch.object(recovery._Trace, "log", lambda trace, event, **kw:
                  events.append((event, trace.stage, trace.failure)))):
            worker = recovery.ResumeWorker()
            self.assertEqual(worker.start(SimpleNamespace(closed=False, _worker_scope=nullcontext),
                driver, "d"*64, "basis", execute), "resume_accepted")
            worker.thread.join(5)
            self.assertTrue(worker.close())
            read.assert_called_once_with(driver, record)
            self.assertIn(("stopped", "originals", "observation_busy"), events)
            self.assertTrue(save.call_args.args[2])
            result = save.call_args.args[3]
            self.assertEqual((result["stage"], result["reason"]), ("originals", "observation_busy"))

            def available(_record):
                driver._continuation_submission()
                return [{"status": "available"}]

            driver._originals = available
            with recovery.observe_intake({"task_id": driver.task_id, "target_generation": driver.generation}, "e"*64):
                execute()
                self.assertEqual(recovery._active.get().stage, "task")

    def test_dispatch_file_changes_keep_originals_stage_through_final_confirmation(self):
        from task_governance_tool import review_resume as recovery

        for change in ("identity", "content", "unchanged"):
            driver, record, _ = self.legacy_material()
            del driver._observe_dispatch_inputs
            record.registration, record.original_locations, record.branch = "succeeded", (), "refs/heads/main"
            driver._require_registration = mock.Mock()

            def available(_record):
                driver._continuation_submission()
                return [{"status": "available"}]

            driver._originals = available
            with (self.subTest(change=change),
                  mock.patch.object(finalization.files, "ignore_inputs"),
                  mock.patch.object(finalization.files, "confirm_ignore_observation"),
                  mock.patch.object(finalization.files, "require_current_ignore"),
                  recovery.observe_intake({"task_id": driver.task_id, "target_generation": driver.generation}, "e"*64)):
                recovery.stage("task")
                verify, _ = driver._observe_dispatch_inputs(record, require_originals=True)
                self.assertEqual(recovery._active.get().stage, "task")
                path = driver.repo / "result.json"
                if change == "unchanged":
                    verify()
                    self.assertEqual(recovery._active.get().stage, "task")
                    continue
                if change == "identity":
                    replacement = driver.repo / "other.json"
                    replacement.write_bytes(path.read_bytes())
                    replacement.replace(path)
                else:
                    path.write_bytes(b"result.JSON")
                with self.assertRaisesRegex((finalization.FinalizationError, finalization.files.HandoffError),
                                            "handoff_file_changed"):
                    verify()
                self.assertEqual(recovery._active.get().stage, "originals")
                driver._require_registration.assert_not_called()

    def legacy_material(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from hashlib import sha256
        driver, record = self.resume_fixture()
        driver.repo = Path(self.enterContext(TemporaryDirectory()))
        record.packet_path, record.result_paths = "packet.json", ("result.json",)
        names = ("packet.json", "result.json", "result.json.session.json")
        for name in names:
            (driver.repo / name).write_bytes(name.encode())
        record.packet_digest = sha256(names[0].encode()).hexdigest()
        source = driver._continuation_submission.return_value[0]
        source.continuation = None

        def frame(*args):
            for name in names:
                finalization.files.read_bounded(driver.repo / name, finalization.files.PACKET_LIMIT)
            return source, ((names[0], names[1]),), ()

        driver._continuation_submission.side_effect = frame
        ignored = finalization.files.AdmittedIgnore(driver.repo, mock.Mock(), frozenset(names), frozenset(names))
        driver._observe_dispatch_inputs = mock.Mock(return_value=(mock.Mock(), ignored))
        return driver, record, ignored

    def test_resume_refuses_admission_after_dispatch_scan_and_locked_verification(self):
        from task_governance_tool import review_resume as recovery
        for loss in ("service_closed", "finalization_unavailable"):
            for boundary in ("scan", "verify"):
                driver, record, ignored = self.legacy_material()
                entered = mock.Mock()
                current = True

                def confirm():
                    if not current:
                        raise finalization.FinalizationError(loss)

                def observe():
                    confirm()
                    return confirm

                def scan(*args, **kwargs):
                    nonlocal current
                    current = boundary != "scan"
                    def verify():
                        nonlocal current
                        current = False
                    return verify, ignored

                def writer(*args, write_scope, **kwargs):
                    with write_scope():
                        entered()

                driver._observe_dispatch_inputs = scan
                driver.core.register.side_effect = writer
                with (recovery.explicit_writes(driver, observe),
                      mock.patch.object(recovery, "resolve", return_value=driver.resolution)):
                    result = driver.execute(resume_registered=True, authorize_unstarted_registration=mock.Mock())
                driver.core.register.assert_called_once()
                self.assertEqual(result["blocking_code"], loss)
                entered.assert_not_called()
                driver.journal.advance.assert_not_called()

    def test_registration_requires_consumed_files_and_positive_exclusion_before_reserving(self):
        files = finalization.files
        for phase in ("initial", "continuation"):
            for name in ("packet.json", "result.json", "result.json.session.json"):
                for change in ("withdraw", "absent", "replace", "body"):
                    with self.subTest(phase=phase, name=name, change=change):
                        driver, record, ignored = self.legacy_material()
                        source = driver._continuation_submission.return_value[0]
                        frame = driver._continuation_submission.side_effect
                        if phase == "initial":
                            record.continuation_id = None
                        if change == "withdraw":
                            ignored = replace(ignored, ignored=ignored.ignored - {name})
                            driver._observe_dispatch_inputs.return_value = mock.Mock(), ignored
                        written = mock.Mock()

                        def authorize(*args):
                            path = driver.repo / name
                            if change in ("absent", "replace"):
                                path.rename(path.with_suffix(".retained"))
                                if change == "replace":
                                    path.write_bytes(name.encode())
                            if change == "body":
                                path.write_bytes(b"x" * len(name))

                        def register(*args, write_scope, before_registration_write, **kwargs):
                            with write_scope():
                                before_registration_write()
                                written()

                        driver.core.register.side_effect = register
                        with (mock.patch.object(finalization.original_files, "submission",
                                                side_effect=lambda *args: (driver.task_id, frame()[0])),
                              mock.patch.object(finalization, "decode_submission", return_value=source)):
                            result = driver.execute(resume_registered=True, authorize_unstarted_registration=authorize)
                        driver.core.register.assert_called_once()
                        expected = "handoff_ignore_required" if change == "withdraw" else "handoff_file_changed"
                        self.assertEqual(result["blocking_code"], expected)
                        driver.journal.advance.assert_not_called()
                        written.assert_not_called()

    def test_integrated_legacy_continuation_keeps_resolver_contention(self):
        from task_governance_tool import review_resume as recovery, review_handoff_continuation as continuation
        from task_governance_tool.review_handoff_scope import ReviewHandoffScopeError
        cli = finalization.cli
        driver, record, _ = self.legacy_material()
        target = driver.resolution.target
        target.project = SimpleNamespace(project_id="fixture")
        target.binding_path_hash = target.binding_generation = "fixture"
        record.preparation_id, record.continuation_sequence = "p", 1
        source = driver._continuation_submission.return_value[0]
        source.continuation = SimpleNamespace(preparation_id="p", continuation_id=record.continuation_id,
                                              continuation_sequence=1)
        basis = dict(parent_session_id="parent", task_id=driver.task_id, target_generation=1)
        row = SimpleNamespace(basis=basis, preparation_id="p", continuation_id=record.continuation_id,
                              sequence=1, state="prepared", route="integrated")
        core = finalization.Core(driver.repo, target, mock.Mock())
        driver.core.register.side_effect = core.register
        offer = dict(task_id=driver.task_id, target_generation=1)
        with (mock.patch.object(cli, "resolve_context_target", return_value=target),
              mock.patch.object(continuation.core, "read_legacy_registration_basis", return_value=(basis, (row,), {})),
              mock.patch.object(continuation, "resolve", side_effect=ReviewHandoffScopeError("database_busy")),
              mock.patch.object(cli, "connect_initialized") as connect):
            manual = cli.handle_review_command(core.context("review.result.add", task_id=driver.task_id),
                                               submission=source)
            self.assertEqual(manual.errors[0]["code"], "collection_unavailable")
            with recovery.observe_intake(offer, "e"*64):
                trace = recovery._active.get()
                result = driver.execute(resume_registered=True, expected_resume_basis=finalization.resume_basis_digest(record),
                                        authorize_unstarted_registration=mock.Mock())
            self.assertEqual(result["blocking_code"], "database_busy")
            self.assertEqual((trace.stage, trace.failure), ("registration", "database_busy"))
            connect.assert_not_called()
            driver.journal.advance.assert_not_called()

    def test_legacy_resume_confirms_permission_and_checkout_after_connection(self):
        from task_governance_tool import review_resume as recovery
        cli = finalization.cli
        for loss in ("service_closed", "finalization_unavailable", "checkout", "body", "alias"):
            driver, record, ignored = self.legacy_material()
            target = driver.resolution.target
            target.project = SimpleNamespace(project_id="fixture")
            target.binding_path_hash = target.binding_generation = "fixture"
            source = driver._continuation_submission.return_value[0]
            source.continuation = None
            opened = False
            ignored.inputs.unchanged.side_effect = lambda: not opened or loss != "checkout"
            if loss == "alias":
                from tests.test_m242_runner_git import git, commit
                repo = driver.repo
                git(repo, "init", "--quiet")
                (repo / ".gitignore").write_bytes(b"*.json\n")
                git(repo, "add", "--", ".gitignore")
                commit(repo, "Review base")
                record.branch = finalization.git.branch(repo)
                git(repo, "branch", "other")
                git(repo, "symbolic-ref", "refs/heads/alias", record.branch)
                git(repo, "symbolic-ref", "HEAD", "refs/heads/alias")
                (repo / "material").write_bytes(b"staged")
                git(repo, "add", "--", "material")
                snapshot = finalization.git.capture_git_snapshot(repo)
                record.basis.update(target_base_revision=snapshot.base_revision, target_value=snapshot.fingerprint)
                del driver._observe_dispatch_inputs
            driver.core.register.side_effect = finalization.Core(driver.repo, target, mock.Mock()).register

            def connect(*args, **kwargs):
                nonlocal opened
                driver.journal.advance.assert_called_once()
                self.assertEqual(driver.journal.advance.call_args.kwargs["registration"], "dispatching")
                opened = True
                if loss == "alias":
                    git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/other")
                if loss == "body":
                    (driver.repo / "result.json").write_bytes(b"changed")
                return mock.MagicMock()

            def confirm():
                if opened and loss in ("service_closed", "finalization_unavailable"):
                    raise finalization.FinalizationError(loss)

            with (self.subTest(loss=loss), recovery.explicit_writes(driver, lambda: confirm),
                  mock.patch.object(recovery, "resolve", return_value=driver.resolution),
                  mock.patch.object(cli, "resolve_context_target", return_value=target),
                  mock.patch.object(cli, "connect_initialized", side_effect=connect),
                  mock.patch.object(cli, "add_review_results") as writer):
                result = driver.execute(resume_registered=True, authorize_unstarted_registration=mock.Mock())
                self.assertTrue(opened, result)
                expected = {"checkout": "handoff_ignore_required", "alias": "handoff_ignore_required",
                            "body": "handoff_file_changed"}
                self.assertEqual(result["blocking_code"], expected.get(loss, loss))
                writer.assert_not_called()
                driver.journal.advance.assert_called_once()

    def test_resume_renews_state_after_parent_and_reviewer_reads(self):
        from task_governance_tool import review_resume as recovery
        for failure in ("ignore", "binding"):
            for loss in ("parent", "reviewer"):
                driver, record = self.resume_fixture()
                pending = mock.Mock()
                driver.journal.reserve_reviewer.return_value = record, pending
                denied = False

                def resolve(repo, *, writing):
                    self.assertTrue(writing)
                    if not denied:
                        return driver.resolution
                    if failure == "ignore":
                        raise recovery.ReviewHandoffIgnoreRequired(observed=True)
                    return SimpleNamespace(paths="bound", stored_project="different")

                def guard(retain):
                    nonlocal denied
                    denied = loss == "parent"
                    retain.begin("child", "turn")
                    denied = True
                    retain(("child", "turn", "completed"))

                with recovery.explicit_writes(driver, mock.Mock()), mock.patch.object(recovery, "resolve", resolve):
                    result = driver.execute(guard=guard)
                self.assertEqual(result["blocking_code"], "finalization_project_unavailable")
                self.assertEqual(driver.journal.reserve_reviewer.call_count, int(loss == "reviewer"))
                pending.assert_not_called()
                driver.core.register.assert_not_called()

    def test_unstarted_continuation_checks_originals_and_authority_before_registration(self):
        from task_governance_tool import review_answer_finalization
        from task_governance_tool.review_handoff_transport import HandoffError

        finalizer = self.fixture_finalizer()
        finalizer.journal = mock.Mock()
        finalizer.journal.serial.return_value = nullcontext(object())
        record = SimpleNamespace(registration="not_started", completion="not_started", candidate=None,
            continuation_id="tg_review_continuation_" + "5" * 16, originals=(), reviewer_observations=())
        finalizer.journal.read.return_value = record
        finalizer.repo = mock.sentinel.repo
        finalizer.core = mock.Mock()
        finalizer._read_inputs = lambda operation, *args, **kwargs: operation(*args, **kwargs)
        finalizer._read_result = lambda operation: operation()
        finalizer._originals = mock.Mock(return_value=[{"status": "available"}])
        finalizer._matched_state = mock.Mock(return_value={"task": {"status": "in_progress"},
                                                         "review_evidence": {"current_receipts": []}})
        finalizer._require_current_reviewers = mock.Mock()
        finalizer._project_result = mock.Mock(side_effect=lambda **kwargs: kwargs["error"])
        bound = SimpleNamespace(binding=SimpleNamespace(session_id="saved-reviewer", original_result_digest="saved-digest"))
        submission = SimpleNamespace(bindings=(bound,))
        finalizer._continuation_submission = mock.Mock(return_value=(submission, (), ()))
        authorize = mock.Mock(side_effect=HandoffError("finalization_reviewer_mismatch"))

        with (mock.patch.object(finalization, "observe_finalization_publication", return_value=None),
              mock.patch.object(review_answer_finalization, "settled_registration", return_value=None)):
            self.assertEqual(finalizer.execute(resume_registered=True, authorize_unstarted_registration=authorize),
                             "finalization_reviewer_mismatch")
        authorize.assert_called_once_with(record, submission)
        finalizer.journal.advance.assert_not_called()
        finalizer.core.register.assert_not_called()


class InstalledFinalizationTests(fixtures.PreparationFixture):
    git = fixtures.ReviewerMaterialTests.git
    committed_fixture = fixtures.ReviewerMaterialTests.committed_fixture
    commit_subject = "試験の値を更新する — keep 'quotes' and $literal"

    def invoke(self, *args, raw=None, reviewer=None):
        if args[0] == "prepare-finalization":
            return self.invoke_legacy_integrated(*args, raw=raw, reviewer=reviewer)
        return fixtures.PreparationFixture.invoke(self, *args, raw=raw, reviewer=reviewer)

    @staticmethod
    def prepare_legacy_main(args):
        from task_governance_tool import review_handoff, review_handoff_preparation

        with mock.patch.object(review_handoff_preparation, "prepare", review_handoff_preparation._prepare_packet_handoff):
            return review_handoff.main(args)

    def assert_commit_message(self, task):
        body = self.git("cat-file", "commit", "HEAD").split(b"\n\n", 1)[1]
        self.assertEqual(body, f"{self.commit_subject}\n\nTask: {task}\n".encode("utf-8"))

    def test_prepare_requires_subject_before_source_mutation_and_recover_reuses_it(self):
        from task_governance_tool.state_resolver import canonical_state_paths
        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        base_args = ["prepare-finalization", "--repo", str(self.root), "--directory=reviews/g1"]
        target_args = ["target", task, "--kind=git_snapshot"]
        before = self.install.state_snapshot()
        for invalid in (None, "", " \t", "first\nsecond", "subject\r", "first\u2028second"):
            with self.subTest(invalid=invalid):
                flags = [] if invalid is None else ["--commit-message", invalid]
                result = self.invoke(*base_args, *flags, *target_args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("handoff_invalid_input", result.stdout.decode("utf-8"))
                self.assertEqual(self.install.state_snapshot(), before)
                self.assertFalse((self.root / "reviews").exists())

        targeted = self.invoke(*base_args, "--commit-message", self.commit_subject, *target_args)
        self.assertEqual(targeted.returncode, 0, targeted.stdout or targeted.stderr)
        receipt_args = ["receipt", task, "--result=pass", "--scope-coverage=full", "--duration-ms=1",
                        "--expected-target-generation=1"]
        before_receipt = self.install.state_snapshot()
        conflict = self.invoke(*base_args, "--commit-message", "Conflicting new subject", *receipt_args)
        self.assertNotEqual(conflict.returncode, 0)
        self.assertEqual(json.loads(conflict.stdout)["operation_status"], "not_started")
        self.assertEqual(self.install.state_snapshot(), before_receipt)
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        reservation, = paths.review_wait_root.glob("subject-*.json")
        saved = reservation.read_bytes()
        reservation.write_bytes(b"{}")
        damaged = self.invoke(*base_args, *receipt_args)
        refusal = json.loads(damaged.stdout)
        self.assertNotEqual(damaged.returncode, 0)
        self.assertEqual((refusal["operation_status"], refusal["errors"][0]["code"]),
                         ("not_started", "handoff_state_unavailable"))
        rewritten = json.loads(saved)
        rewritten["commit_message"] = "A different valid subject"
        reservation.write_bytes(json.dumps(rewritten, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii"))
        changed = self.invoke(*base_args, *receipt_args)
        self.assertEqual(json.loads(changed.stdout)["errors"][0]["code"], "handoff_state_unavailable")
        reservation.write_bytes(saved)
        self.assertEqual(list(paths.review_wait_root.glob("*.ref")), [])
        reservation.unlink()
        before_missing = self.install.state_snapshot()
        missing = self.invoke(*base_args, *receipt_args)
        self.assertEqual(json.loads(missing.stdout)["errors"][0]["code"], "handoff_state_unavailable")
        self.assertEqual(self.install.state_snapshot(), before_missing)
        reservation.write_bytes(saved)
        self.assertEqual(self.install.state_snapshot(), before_receipt)
        # The source can have committed before the helper has published a Packet.
        receipt = self.cli("verification", "receipt", "add", *receipt_args[1:])["receipt"]
        recovered = self.invoke(*base_args, "recover", task, "--verification-receipt-id", receipt["verification_receipt_id"])
        self.assertEqual(recovered.returncode, 0, recovered.stdout or recovered.stderr)
        context = json.loads(recovered.stdout)["handoff"]
        for index in range(2):
            self.save(context, index)
        completed, report = self.finalize(task)
        self.assertEqual(completed.returncode, 0, report)
        self.assert_commit_message(task)

    def test_core_backup_restores_subject_requirement_with_no_operational_preparation_files(self):
        from task_governance_tool import backup
        from task_governance_tool.state_resolver import canonical_state_paths
        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        before_head = self.git("rev-parse", "HEAD")
        args = ["prepare-finalization", "--repo", str(self.root), "--directory=reviews/restore"]
        target = self.invoke(*args, "--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot")
        self.assertEqual(target.returncode, 0, target.stdout or target.stderr)
        db = self.install.target
        with backup.managed_backup_lock(db):
            backup.publish_setup_backup(db, 3)
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        paths.review_wait_root.rename(self.root.parent / "original-handoff")
        self.install.db_path.rename(self.root.parent / "original-core.sqlite")
        restored = self.cli("setup")
        self.assertIn("database_restore", restored["completed_writes"], restored)
        before = self.install.state_snapshot()
        receipt_args = [task, "--result=pass", "--scope-coverage=full", "--duration-ms=1", "--expected-target-generation=1"]
        result = self.invoke(*args, "receipt", *receipt_args)
        refusal = json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0, refusal)
        self.assertEqual((refusal["operation_status"], refusal["errors"][0]["code"]), ("not_started", "handoff_state_unavailable"))
        self.assertEqual(self.install.state_snapshot(), before)
        receipt = self.cli("verification", "receipt", "add", *receipt_args)["receipt"]
        before = self.install.state_snapshot()
        result = self.invoke(*args, "recover", task, "--verification-receipt-id", receipt["verification_receipt_id"])
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(result.stdout)["errors"][0]["code"], "handoff_state_unavailable")
        self.assertEqual(self.install.state_snapshot(), before)
        self.assertFalse((self.root / "reviews").exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), before_head)

    def test_captured_subject_rejects_same_parent_reacquisition_before_receipt_and_recovery(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from task_governance_tool import review_handoff, review_handoff_preparation as prep, review_handoff_scope
        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        base_args = ["prepare-finalization", "--repo", str(self.root), "--directory=reviews/g1"]
        target = self.invoke(*base_args, "--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot")
        self.assertEqual(target.returncode, 0, target.stdout or target.stderr)
        receipt_args = [task, "--result=pass", "--scope-coverage=full", "--duration-ms=1", "--expected-target-generation=1"]
        before_head = self.git("rev-parse", "HEAD")
        before = None
        native_capture = prep._capture

        def change_owner_before_native_receipt(command, raw, started):
            nonlocal before
            self.pause_resume(task)
            before = self.install.state_snapshot()
            return native_capture(command, raw, started)

        installed = self.helper.parent / "task_governance_tool"
        with (redirect_stdout(StringIO()) as output,
              mock.patch.object(prep, "_capture", side_effect=change_owner_before_native_receipt),
              mock.patch.object(prep, "__file__", str(installed / "review_handoff_preparation.py")),
              mock.patch.object(review_handoff_scope, "__file__", str(installed / "review_handoff_scope.py"))):
            code = self.prepare_legacy_main([*base_args, "receipt", *receipt_args])
        raced = json.loads(output.getvalue())
        self.assertNotEqual(code, 0, raced)
        self.assertEqual((raced["operation_status"], raced["errors"][0]["code"]), ("failed", "review_target_mismatch"))
        self.assertEqual(self.install.state_snapshot(), before)
        self.assertEqual(self.cli("task", "show", task)["task"]["review_target_generation"], 1)
        result = self.invoke(*base_args, "receipt", *receipt_args)
        response = json.loads(result.stdout)
        self.assertNotEqual(result.returncode, 0, response)
        self.assertEqual((response["errors"][0]["code"], response["operation_status"]),
                         ("review_target_mismatch", "not_started"))
        self.assertEqual(self.install.state_snapshot(), before)
        # A receipt explicitly recorded on the public native route does not restore the old authority.
        receipt = self.cli("verification", "receipt", "add", *receipt_args)["receipt"]
        before = self.install.state_snapshot()
        recovery = self.invoke(*base_args, "recover", task, "--verification-receipt-id", receipt["verification_receipt_id"])
        self.assertNotEqual(recovery.returncode, 0, recovery.stdout)
        self.assertEqual(json.loads(recovery.stdout)["errors"][0]["code"], "review_target_mismatch")
        self.assertEqual(self.install.state_snapshot(), before)
        self.assertFalse((self.root / "reviews").exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), before_head)

    def check_receipt_after_restored_recapture(self, *, manual):
        from contextlib import closing, redirect_stdout
        from io import StringIO
        from task_governance_tool import backup, review_handoff, review_handoff_preparation as prep, review_handoff_scope
        from task_governance_tool.review_capture_origin import is_manual_capture
        from task_governance_tool.review_wait_basis_repository import read_wait_basis
        from task_governance_tool.storage import connect_initialized_readonly
        from task_governance_tool.verification_runner_repository import read_generation_manifest

        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        head, index = self.git("rev-parse", "HEAD"), self.git("ls-files", "--stage")
        db = self.install.target
        with backup.managed_backup_lock(db):
            backup.publish_setup_backup(db, 3)
        base = ["prepare-finalization", "--repo", str(self.root), "--directory=reviews/g1"]
        target_args = ["--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot"]
        receipt_args = [task, "--result=pass", "--scope-coverage=full", "--duration-ms=1",
                        "--expected-target-generation=1"]

        def read_capture(*, expect_manual=False):
            with closing(connect_initialized_readonly(db, operation_local=True, review_task_id=task)) as con:
                basis = read_wait_basis(con, project_id=db.project.project_id, task_id=task)
                manifest = read_generation_manifest(con, db.project.project_id, task, basis["target_generation"])
                self.assertEqual(manifest.row["artifact_manifest_id"], basis["artifact_manifest_id"])
                self.assertEqual(is_manual_capture(manifest.row), expect_manual)
                return basis, manifest.row["integrated_subject_reference"]

        captured = self.invoke(*base, *target_args)
        self.assertEqual(captured.returncode, 0, captured.stdout or captured.stderr)
        original, reference = read_capture()
        self.assertIsNotNone(reference)
        native_capture = prep._capture
        before = None

        def restore_before_receipt(command, raw, started):
            nonlocal before
            self.install.db_path.rename(self.root.parent / "original-core.sqlite")
            self.assertIn("database_restore", self.cli("setup")["completed_writes"])
            if manual:
                self.cli("review", "target", "set", task, "--kind=git_snapshot")
            else:
                repeated = self.invoke(*base, *target_args)
                self.assertEqual(repeated.returncode, 0, repeated.stdout or repeated.stderr)
            replacement, new_reference = read_capture(expect_manual=manual)
            self.assertNotEqual(replacement["artifact_manifest_id"], original["artifact_manifest_id"])
            self.assertEqual(replacement, {**original, "artifact_manifest_id": replacement["artifact_manifest_id"]})
            if manual:
                self.assertNotEqual(new_reference, reference)
            else:
                self.assertEqual(new_reference, reference)
            before = self.install.state_snapshot()
            return native_capture(command, raw, started)

        installed = self.helper.parent / "task_governance_tool"
        with (redirect_stdout(StringIO()) as output,
              mock.patch.object(prep, "_capture", side_effect=restore_before_receipt),
              mock.patch.object(prep, "__file__", str(installed / "review_handoff_preparation.py")),
              mock.patch.object(review_handoff_scope, "__file__", str(installed / "review_handoff_scope.py"))):
            code = self.prepare_legacy_main([*base, "receipt", *receipt_args])
        raced = json.loads(output.getvalue())
        self.assertNotEqual(code, 0, raced)
        self.assertEqual((raced["operation_status"], raced["errors"][0]["code"]), ("failed", "review_target_mismatch"))
        self.assertEqual(self.install.state_snapshot(), before)
        evidence = self.cli("task", "show", task)["verification_evidence"]
        self.assertEqual(evidence["counts"]["receipts_exact_current"], 0)
        self.assertFalse(evidence["gate"]["satisfied"])
        self.assertFalse((self.root / "reviews").exists())
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("ls-files", "--stage")), (head, index))
        if manual:
            self.assertEqual(self.cli("verification", "receipt", "add", *receipt_args)["receipt"]["result"], "pass")
        else:
            fresh = self.invoke(*base, "receipt", *receipt_args)
            self.assertEqual(fresh.returncode, 0, fresh.stdout or fresh.stderr)
            self.assertEqual(json.loads(fresh.stdout)["handoff"]["preparation"]["route"], "integrated")

    def test_integrated_receipt_refuses_restored_manual_recapture_at_write(self):
        self.check_receipt_after_restored_recapture(manual=True)

    def test_integrated_receipt_refuses_restored_same_subject_recapture_at_write(self):
        self.check_receipt_after_restored_recapture(manual=False)

    def check_recovery_after_restore(self, *, replace_manifest, restore_at_packet_path=False):
        from contextlib import redirect_stdout
        from io import StringIO
        from tests.setup_restore_environment_support import require_restore_hardlinks
        from task_governance_tool import backup, review_handoff, review_handoff_preparation as prep, review_handoff_scope
        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        require_restore_hardlinks(self.install.db_path.parent)
        base = ["prepare-finalization", "--repo", str(self.root), "--directory=reviews/recover"]
        target_args = ["--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot"]
        receipt_args = [task, "--result=pass", "--scope-coverage=full", "--duration-ms=1", "--expected-target-generation=1"]

        def make_backup():
            db = self.install.target
            with backup.managed_backup_lock(db):
                backup.publish_setup_backup(db, 3)

        if replace_manifest:
            make_backup()
        target = self.invoke(*base, *target_args)
        self.assertEqual(target.returncode, 0, target.stdout or target.stderr)
        if not replace_manifest:
            make_backup()
        receipt = self.cli("verification", "receipt", "add", *receipt_args)["receipt"]["verification_receipt_id"]
        recovery = ["--verification-receipt-id", receipt] if replace_manifest else [
            "--expected-binding", self.cli("task", "show", task, "--audit")["review_evidence"]["preparation_binding"]]
        native_capture = prep._capture
        before = None

        def restore():
            nonlocal before
            self.install.db_path.rename(self.root.parent / "original-core.sqlite")
            self.assertIn("database_restore", self.cli("setup")["completed_writes"])
            if replace_manifest:
                recaptured = self.invoke(*base, *target_args)
                self.assertEqual(recaptured.returncode, 0, recaptured.stdout or recaptured.stderr)
            evidence = self.cli("task", "show", task)["verification_evidence"]
            self.assertEqual(evidence["counts"]["receipts_exact_current"], 0)
            before = self.install.state_snapshot()

        def restore_after_prepare(command, raw, started):
            result = native_capture(command, raw, started)
            self.assertEqual(result[0], 0, result)
            self.assertIn(receipt.encode("ascii"), result[1])
            if not restore_at_packet_path:
                restore()
            return result

        checked_path = prep.files.checked_path
        def checked_publication_path(repo, supplied, **kwargs):
            path = checked_path(repo, supplied, **kwargs)
            if restore_at_packet_path and supplied == "reviews/recover/packet.json" and before is None:
                # After the last Git path check and before the first Packet byte.
                self.assertTrue(path.parent.is_dir())
                self.assertFalse(path.exists())
                restore()
            return path

        installed = self.helper.parent / "task_governance_tool"
        with (redirect_stdout(StringIO()) as output,
              mock.patch.object(prep, "_capture", side_effect=restore_after_prepare),
              mock.patch.object(prep.files, "checked_path", side_effect=checked_publication_path),
              mock.patch.object(prep, "__file__", str(installed / "review_handoff_preparation.py")),
              mock.patch.object(review_handoff_scope, "__file__", str(installed / "review_handoff_scope.py"))):
            code = self.prepare_legacy_main([*base, "recover", task, *recovery])
        refused = json.loads(output.getvalue())
        self.assertNotEqual(code, 0, refused)
        self.assertEqual((refused["operation_status"], refused["errors"][0]["code"]), ("succeeded", "review_packet_stale"))
        self.assertEqual(self.install.state_snapshot(), before)
        self.assertNotIn("review_requests", refused["handoff"])
        if restore_at_packet_path:
            self.assertEqual(list((self.root / "reviews" / "recover").iterdir()), [])
            base[-1] = "--directory=reviews/current"
        else:
            self.assertFalse((self.root / "reviews").exists())
        fresh_id = self.cli("verification", "receipt", "add", *receipt_args)["receipt"]["verification_receipt_id"]
        self.assertNotEqual(fresh_id, receipt)
        fresh = self.invoke(*base, "recover", task, "--verification-receipt-id", fresh_id)
        self.assertEqual(fresh.returncode, 0, fresh.stdout or fresh.stderr)
        handoff = json.loads(fresh.stdout)["handoff"]
        packet = json.loads((self.root / handoff["packet_path"]).read_bytes())
        self.assertEqual(packet["verification_evidence"]["gate"]["qualifying_receipt_id"], fresh_id)
        self.assertEqual(handoff["finalization"]["status"], "prepared")

    def test_recover_receipt_rejects_restored_same_subject_manifest_before_publication(self):
        self.check_recovery_after_restore(replace_manifest=True)

    def test_recover_binding_rejects_restored_same_manifest_without_original_receipt(self):
        self.check_recovery_after_restore(replace_manifest=False)

    def target_with_receiptless_backup(self):
        from tests.setup_restore_environment_support import require_restore_hardlinks
        from task_governance_tool import backup

        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        require_restore_hardlinks(self.install.db_path.parent)
        target = self.invoke("prepare-finalization", "--repo", str(self.root), "--directory=reviews/initial",
                             "--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot")
        self.assertEqual(target.returncode, 0, target.stdout)
        db = self.install.target
        with backup.managed_backup_lock(db):
            backup.publish_setup_backup(db, 3)
        receipt_args = [task, "--result=pass", "--scope-coverage=full", "--duration-ms=1"]
        receipt = self.cli("verification", "receipt", "add", *receipt_args, "--expected-target-generation=1")["receipt"]["verification_receipt_id"]
        return task, receipt_args, receipt

    def check_ready_after_receipt_restore(self, *, replace_current):
        from contextlib import contextmanager, redirect_stdout
        from io import StringIO
        from task_governance_tool import review_handoff, review_handoff_preparation as prep, review_handoff_scope
        from task_governance_tool import review_handoff_transport as files, review_preparation
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        if replace_current:
            self.cli("setup", "--review-answer-collection", "on")
        task, receipt_args, receipt = self.target_with_receiptless_backup()
        repo_args = ["--repo", str(self.root)]
        integrated = ["prepare-finalization", *repo_args]
        target_args = ["--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot"]
        recover = ["recover", task, "--verification-receipt-id", receipt]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        identity = (capture_caller_identity().require(), task, 1)
        journal = PreparationRepository(paths.review_preparation_store(*identity))
        intent = FinalizationRepository(paths.review_finalization_store(*identity))
        if replace_current:
            prior = self.invoke("prepare", *repo_args, "--directory=reviews/prior", *recover)
            self.assertEqual(prior.returncode, 0, prior.stdout)
            previous = journal.read()
            self.assertEqual(previous[1].version, 2)
        else:
            self.assertFalse(journal.path.exists())

        directory = "reviews/late"
        saved_intents = []
        require_ignored = files.require_ignored
        boundary = (review_preparation._replacement_collection_fence if replace_current
                    else PreparationRepository._lease)

        def restore_on_last_path(repo, supplied, **options):
            result = require_ignored(repo, supplied, **options)
            if supplied == directory + "/review-2.json" and not saved_intents:
                saved_intents.append(intent.read())
                self.install.db_path.rename(self.root.parent / "before-restore.sqlite")
                self.assertIn("database_restore", self.cli("setup")["completed_writes"])
                evidence = self.cli("task", "show", task)["verification_evidence"]
                self.assertEqual(evidence["counts"]["receipts_exact_current"], 0)
            return result

        @contextmanager
        def publication_fence(*args, **kwargs):
            with boundary(*args, **kwargs) as permit, mock.patch.object(files, "require_ignored", restore_on_last_path):
                yield permit

        installed = self.helper.parent / "task_governance_tool"
        fence_owner, fence_name = ((review_preparation, "_replacement_collection_fence") if replace_current
                                   else (PreparationRepository, "_lease"))
        with (redirect_stdout(StringIO()) as output,
              mock.patch.object(prep, "__file__", str(installed / "review_handoff_preparation.py")),
              mock.patch.object(review_handoff_scope, "__file__", str(installed / "review_handoff_scope.py")),
              mock.patch.object(review_wait_basis, "__file__", str(installed / "review_wait_basis.py")),
              mock.patch.object(fence_owner, fence_name, publication_fence)):
            code = self.prepare_legacy_main([*integrated, "--directory=" + directory, *recover])
        refused = json.loads(output.getvalue())
        self.assertNotEqual(code, 0, refused)
        self.assertEqual(refused["handoff"], {"status": "failed"})
        self.assertEqual((refused["operation_status"], refused["errors"][0]["code"]), ("succeeded", "review_packet_stale"))
        self.assertEqual(saved_intents, [intent.read()])
        packet = json.loads((self.root / directory / "packet.json").read_bytes())
        self.assertEqual(packet["verification_evidence"]["gate"]["qualifying_receipt_id"], receipt)
        if replace_current:
            self.assertEqual(journal.read(), previous)
            new_receipt = self.cli("verification", "receipt", "add", *receipt_args, "--expected-target-generation=1")["receipt"]["verification_receipt_id"]
            result = self.invoke("prepare", *repo_args, "--directory=reviews/current", "recover", task,
                                 "--verification-receipt-id", new_receipt)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertEqual(journal.read_current().route, "manual")
        else:
            self.assertFalse(journal.path.exists())
            # The old integrated intent is immutable. Explicitly select and verify
            # a fresh generation in an unused directory for the next integrated preparation.
            current = [*integrated, "--directory=reviews/current"]
            target = self.invoke(*current, *target_args)
            self.assertEqual(target.returncode, 0, target.stdout)
            result = self.invoke(*current, "receipt", *receipt_args, "--expected-target-generation=2")
            self.assertEqual(result.returncode, 0, result.stdout)
            new_receipt = self.cli("task", "show", task)["verification_evidence"]["gate"]["qualifying_receipt_id"]
            self.assertEqual(json.loads(result.stdout)["handoff"]["preparation"]["route"], "integrated")
        self.assertNotEqual(new_receipt, receipt)
        current_packet = json.loads((self.root / "reviews/current/packet.json").read_bytes())
        self.assertEqual(current_packet["verification_evidence"]["gate"]["qualifying_receipt_id"], new_receipt)
        self.assertEqual(saved_intents, [intent.read()])

    def test_first_ready_refuses_restored_receipt_after_intent(self):
        self.check_ready_after_receipt_restore(replace_current=False)

    def test_replacement_ready_preserves_current_after_restored_receipt(self):
        self.check_ready_after_receipt_restore(replace_current=True)

    def test_setup_restore_cannot_replace_core_during_integrated_publication(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from task_governance_tool import review_handoff, review_handoff_preparation as prep, review_handoff_scope
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        task, _, receipt = self.target_with_receiptless_backup()
        db = self.install.db_path
        parked = self.root.parent / "verified-core.sqlite"
        boundaries = []

        def attempt_restore(stage):
            # During each real publication, try to make the backup without
            # the receipt canonical. Restore the old name before returning,
            # so each subsequent boundary must provide its own protection.
            if os.name == "nt":
                with self.assertRaises(PermissionError) as blocked:
                    db.rename(parked)
                self.assertEqual(blocked.exception.winerror, 32)  # sharing violation
            else:
                db.rename(parked)
                try:
                    setup = self.install.run("setup", "--json")
                    result = json.loads(setup.stdout)
                    self.assertNotEqual(setup.returncode, 0, result)
                    self.assertEqual(result["errors"][0]["code"], "setup_restore_failed", result)
                    self.assertFalse(db.exists())
                finally:
                    if not db.exists():
                        parked.rename(db)
            boundaries.append(stage)

        write_packet = prep.files.write_exclusive
        def packet_write(path, raw):
            attempt_restore("packet")
            return write_packet(path, raw)

        def guarded_write(original, stage):
            def connection(repository, **kwargs):
                if kwargs.get("write"):
                    attempt_restore(stage)
                return original(repository, **kwargs)
            return connection

        installed = self.helper.parent / "task_governance_tool"
        with (redirect_stdout(StringIO()) as output,
              mock.patch.object(prep, "__file__", str(installed / "review_handoff_preparation.py")),
              mock.patch.object(review_handoff_scope, "__file__", str(installed / "review_handoff_scope.py")),
              mock.patch.object(review_wait_basis, "__file__", str(installed / "review_wait_basis.py")),
              mock.patch.object(prep.files, "write_exclusive", packet_write),
              mock.patch.object(FinalizationRepository, "_connection",
                                guarded_write(FinalizationRepository._connection, "intent")),
              mock.patch.object(PreparationRepository, "_connection",
                                guarded_write(PreparationRepository._connection, "ready"))):
            code = self.prepare_legacy_main(["prepare-finalization", "--repo", str(self.root),
                "--directory=reviews/guarded", "recover", task, "--verification-receipt-id", receipt])
        ready = json.loads(output.getvalue())
        self.assertEqual(code, 0, ready)
        self.assertEqual(boundaries, ["packet", "intent", "ready"])
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        journal = PreparationRepository(paths.review_preparation_store(capture_caller_identity().require(), task, 1))
        self.assertEqual(journal.read_current().preparation_id, ready["handoff"]["preparation"]["preparation_id"])

        db.rename(parked)
        self.assertIn("database_restore", self.cli("setup")["completed_writes"])
        self.assertEqual(self.cli("task", "show", task)["verification_evidence"]["counts"]["receipts_exact_current"], 0)

    def test_restored_receipt_after_packet_path_check_prevents_file_creation(self):
        self.check_recovery_after_restore(replace_manifest=False, restore_at_packet_path=True)

    def test_current_native_target_refuses_integrated_receipt_and_recovery_before_effects(self):
        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        target = self.cli("review", "target", "set", task, "--kind=git_snapshot")
        self.assertEqual(target["verification_route"], "receipt_required")
        receipt_args = [task, "--result=pass", "--scope-coverage=full", "--duration-ms=1",
                        "--expected-target-generation=1"]
        head = self.git("rev-parse", "HEAD")
        index = self.git("ls-files", "--stage")
        for action in ("receipt", "recover"):
            with self.subTest(action=action):
                args = receipt_args
                if action == "recover":
                    receipt = self.cli("verification", "receipt", "add", *receipt_args)["receipt"]
                    args = [task, "--verification-receipt-id", receipt["verification_receipt_id"]]
                before = self.install.state_snapshot()
                for supplied in ([], ["--commit-message", self.commit_subject]):
                    rejected = self.invoke("prepare-finalization", "--repo", str(self.root),
                        "--directory=reviews/g1", *supplied, action, *args)
                    response = json.loads(rejected.stdout)
                    self.assertNotEqual(rejected.returncode, 0, response)
                    # Recovery first obtains its bound Packet from the read-only review.prepare source.
                    self.assertEqual((response["operation_status"], response["errors"][0]["code"]),
                                     ("succeeded" if action == "recover" else "not_started", "handoff_invalid_input"))
                    self.assertEqual(self.install.state_snapshot(), before)
                    self.assertFalse((self.root / "reviews").exists())
                    self.assertEqual(self.git("rev-parse", "HEAD"), head)
                    self.assertEqual(self.git("ls-files", "--stage"), index)
        manual = self.invoke("prepare", "--repo", str(self.root), "--directory=reviews/manual",
                             "recover", *args)
        self.assertEqual(manual.returncode, 0, manual.stdout or manual.stderr)
        handoff = json.loads(manual.stdout)["handoff"]
        self.assertEqual(handoff["status"], "ready")
        for index in range(2):
            self.save(handoff, index)
        submitted = self.invoke("submit", "--repo", str(self.root), "--packet", handoff["packet_path"],
                                *(row["result_path"] for row in handoff["review_requests"]))
        self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
        self.git("commit", "-m", "Choose the manual subject")
        revision = self.git("rev-parse", "HEAD").decode().strip()
        completed = self.cli("task", "complete", task, "--verification-complete", "--review-complete",
                             "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
        self.assertEqual(completed["task"]["status"], "done")
        self.assertEqual(self.git("cat-file", "commit", revision).split(b"\n\n", 1)[1], b"Choose the manual subject\n")

    def test_subject_reservation_releases_core_reader_before_git_capture(self):
        from contextlib import closing
        import sqlite3
        from task_governance_tool import review_finalization_subject as subjects, review_handoff_scope
        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        capture = subjects.capture_git_snapshot

        def capture_with_exclusive_writer(repo):
            with closing(sqlite3.connect(self.install.db_path, timeout=0)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
                writer.rollback()
            return capture(repo)

        with (mock.patch.object(review_handoff_scope, "__file__", str(self.helper.parent / "task_governance_tool/review_handoff_scope.py")),
              mock.patch.object(subjects, "capture_git_snapshot", side_effect=capture_with_exclusive_writer) as observed):
            target, _ = subjects.reserve_target_subject(self.root, task, capture_caller_identity(), self.commit_subject,
                packet_path="reviews/g1/packet.json", result_paths=["reviews/g1/review-1.json", "reviews/g1/review-2.json"])
        observed.assert_called_once_with(self.root)
        self.assertEqual(target["generation"], 1)

    def test_native_capture_rejects_changed_index_or_generation_before_recording(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from task_governance_tool import review_handoff, review_handoff_preparation as prep, review_handoff_scope
        self.committed_fixture()
        task = self.task("Verify the reserved change")
        native_capture = prep._capture
        def change_index():
            (self.root / "source.py").write_text("value = 3\n", encoding="utf-8")
            self.git("add", "source.py")
        def advance_generation():
            self.cli("review", "target", "set", task, "--kind=git_snapshot")

        for intervene, expected_generation in ((change_index, 0), (advance_generation, 1)):
            with self.subTest(intervene=intervene.__name__):
                (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
                self.git("add", "source.py")
                def intervene_before_native(command, raw, started):
                    intervene()
                    return native_capture(command, raw, started)
                with (redirect_stdout(StringIO()) as output,
                      mock.patch.object(prep, "_capture", side_effect=intervene_before_native),
                      mock.patch.object(prep, "__file__", str(self.helper.parent / "task_governance_tool/review_handoff_preparation.py")),
                      mock.patch.object(review_handoff_scope, "__file__", str(self.helper.parent / "task_governance_tool/review_handoff_scope.py"))):
                    status = self.prepare_legacy_main(["prepare-finalization", "--repo", str(self.root),
                        "--directory=reviews/g1", "--commit-message", self.commit_subject,
                        "target", task, "--kind=git_snapshot"])
                response = json.loads(output.getvalue())
                self.assertNotEqual(status, 0, response)
                self.assertEqual(response["errors"][0]["code"], "review_target_mismatch", response)
                self.assertEqual(self.cli("task", "show", task)["task"]["review_target_generation"], expected_generation)
                self.assertFalse((self.root / "reviews").exists())

    def test_pending_merge_refuses_integrated_preparation(self):
        base = self.committed_fixture()
        task = self.task()
        self.git("switch", "-c", "incoming")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("commit", "-am", "incoming change")
        incoming = self.git("rev-parse", "HEAD")
        self.git("switch", "-")
        self.git("merge", "--no-ff", "--no-commit", "incoming")
        run = self.invoke("prepare-finalization", "--repo", str(self.root),
                          "--directory=reviews/g1", "--commit-message", self.commit_subject,
                          "target", task, "--kind=git_snapshot")
        self.assertNotEqual(run.returncode, 0)
        response = json.loads(run.stdout)
        self.assertEqual(response["errors"][0]["code"], "finalization_git_unsupported", response)
        self.assertEqual(response["handoff"], {"status": "failed"})
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), base)
        self.assertEqual(self.git("rev-parse", "MERGE_HEAD"), incoming)

    def prepared(self):
        self.committed_fixture()
        task = self.task("Focused isolated verification")
        return self.prepare_task(task)

    def test_original_runner_separates_bound_orphan_capture_from_genuine_manual_preparation(self):
        from contextlib import closing
        import sqlite3
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.schema_integrated_subject import MIGRATED_GIT_CAPTURE
        from task_governance_tool.storage import connect_initialized_readonly

        task, _ = self.prepared()
        finalizer = self.service(task)
        intent = finalizer.journal.read()
        basis = intent.basis
        target = finalizer.resolution.target
        key = basis["project_id"], task, basis["target_generation"]
        prepared = PreparationRepository(finalizer.resolution.paths.review_preparation_store(
            basis["parent_thread_id"], task, basis["target_generation"])).read_current()
        with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task)) as reader:
            self.assertEqual(observe_original_runner(reader, *key).reason, "capture_without_runner")
            self.assertEqual(observe_original_runner(reader, *key, finalization=intent, preparation=prepared,
                                                     repo=self.root).state,
                             "manual_capture")
            with closing(sqlite3.connect(":memory:")) as migrated:
                reader.backup(migrated)
                migrated.row_factory = sqlite3.Row
                migrated.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
                migrated.execute("UPDATE artifact_manifests SET integrated_subject_reference=? "
                                 "WHERE artifact_manifest_id=?", (MIGRATED_GIT_CAPTURE, basis["artifact_manifest_id"]))
                legacy = observe_original_runner(migrated, *key, finalization=replace(intent, commit_message=None),
                                                 preparation=prepared, repo=self.root)
                self.assertEqual((legacy.state, legacy.reason), ("unresolved", "historical_runner_record_missing"))

    def test_original_runner_recognizes_a_bound_explicit_waiver(self):
        from contextlib import closing
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.storage import connect_initialized_readonly

        self.committed_fixture()
        task = self.cli("task", "add", "--title", "Explicit waiver", "--review-tier", "2", "--status", "in_progress",
                        "--verification-not-required", "Documentation only")["task"]["task_id"]
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        result = self.invoke("prepare-finalization", "--repo", str(self.root), "--directory=reviews/waiver",
                             "--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot")
        self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
        self.assertEqual(json.loads(result.stdout)["source"]["verification_route"], "not_required")
        finalizer = self.service(task)
        intent = finalizer.journal.read()
        basis = intent.basis
        key = basis["project_id"], task, basis["target_generation"]
        preparation = PreparationRepository(finalizer.resolution.paths.review_preparation_store(
            basis["parent_thread_id"], task, basis["target_generation"])).read_current()
        self.assertIsNone(preparation.worker_attempt_id)
        packet_path = self.root / preparation.packet_path
        raw = packet_path.read_bytes()
        self.assertEqual(json.loads(raw)["verification_evidence"]["source_kind"], "not_required")
        target = finalizer.resolution.target

        def observe():
            with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task)) as reader:
                return observe_original_runner(reader, *key, finalization=intent, preparation=preparation, repo=self.root)

        self.assertEqual(observe().state, "manual_capture")
        head = self.git("rev-parse", "HEAD").decode("ascii").strip()
        later = self.cli("review", "target", "set", task, "--kind=git_commit", "--revision=" + head)
        self.assertEqual(later["task"]["review_target_generation"], key[2] + 1)
        self.assertEqual(observe().state, "manual_capture")
        packet_path.write_bytes(raw + b"\n")
        self.assertEqual(observe().state, "unresolved")

    def test_recovery_reuses_the_core_snapshot_and_native_subject_during_a_waiting_write(self):
        from contextlib import closing
        import sqlite3
        from task_governance_tool import review_wait_basis_repository as repository
        from task_governance_tool.review_finalization_capture import capture_packet_proof
        from task_governance_tool.review_packet import prepare_review_packet
        from task_governance_tool.storage import connect_initialized_readonly

        task, _ = self.prepared()
        finalizer = self.service(task)
        caller = finalizer.caller
        target = finalizer.resolution.target
        intent = finalizer.journal.read()
        with capture_packet_proof() as source:
            prepare_review_packet(target, task)
        self.assertIsNotNone(source.proof)
        with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task)) as reader:
            saved = repository.observe_preparation_basis(reader, project_id=target.project.project_id,
                task_id=task, caller=caller, packet_proof=source.proof)
            with closing(sqlite3.connect(target.db_path, timeout=0.02, isolation_level=None)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE tasks SET priority=? WHERE task_id=?", ("high", task))
                with mock.patch.object(repository, "_read_wait_basis") as reread_basis, \
                        mock.patch.object(finalization, "read_manifest_subject_reference") as reread_subject:
                    finalizer.require_unstarted_handoff(intent, reader, saved)
                    reread_basis.assert_not_called()
                    reread_subject.assert_not_called()
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    writer.commit()
                self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                writer.rollback()

    def prepare_task(self, task, *, directory="reviews/g1"):
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        target_call = self.invoke("prepare-finalization", "--repo", str(self.root), "--directory=" + directory,
                                 "--commit-message", self.commit_subject, "target", task, "--kind=git_snapshot")
        self.assertEqual(target_call.returncode, 0, target_call.stdout or target_call.stderr)
        target = json.loads(target_call.stdout)
        self.assertEqual(target["handoff"], {"status": "not_applicable"})
        self.assertEqual(target["source"]["verification_route"], "receipt_required")
        completed = self.invoke("prepare-finalization", "--repo", str(self.root), "--directory=" + directory,
            "receipt", task, "--result=pass", "--duration-ms=1", "--scope-coverage=full",
            "--expected-target-generation=" + str(target["source"]["review_target"]["generation"]))
        self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
        context = json.loads(completed.stdout)["handoff"]
        self.assertEqual(context["finalization"]["status"], "prepared")
        self.assertEqual(set(context), {"status", "packet_path", "review_requests", "review_wait",
                                       "finalization", "finalization_command", "preparation"})
        self.assertEqual(context["preparation"]["route"], "integrated")
        self.assertNotIn("--commit-approved", context["finalization_command"])
        self.assertNotIn(self.commit_subject, context["finalization_command"])
        return task, context

    def test_saved_note_bodies_survive_show_completion_and_check(self):
        self.committed_fixture()
        task = self.cli("task", "add", "--title", "Note reporting", "--review-tier", "2",
                        "--status", "in_progress", "--verification", "Focused isolated verification")["task"]["task_id"]
        notes = []
        for number, edits in enumerate(((), ("--priority", "high"),
                ("--review-tier", "1", "--review-tier-change-reason", "Before target capture"))):
            body = f"作業メモ{number}\n" + "確認した境界" * 220
            event = self.cli("task", "edit", task, *edits, "--add-note", body)["event"]
            notes.append(event)
        self.assertEqual([row["event_type"] for row in notes],
                         ["note_added", "task_updated", "review_tier_changed"])
        no_body = self.cli("task", "edit", task, "--review-tier", "2",
                          "--review-tier-change-reason", "Restore required independent reviews")["event"]
        shown = self.cli("task", "show", task)
        expected = {row["task_event_id"]: row for row in shown["events"] if row.get("note_body") is not None}
        self.assertEqual(set(expected), {row["task_event_id"] for row in notes})
        task, context = self.prepare_task(task)
        for index in range(2):
            self.save(context, index)
        service = self.service(task)
        for check in (False, True):
            report = service.execute(check=check)
            self.assertEqual(report["status"], "completed", report)
            work = report["recorded_work"]
            self.assertEqual(work["status"], "recorded")
            self.assertEqual({row["task_event_id"]: row for row in work["recent_notes"]}, expected)
            self.assertNotIn(no_body["task_event_id"], expected)
            self.assertEqual(work["coverage"], "latest_checkpoint_and_recent_task_events")

    def save(self, context, index, *, finding=False, verdict="pass", kind="independent", approvals=()):
        packet = json.loads((self.root / context["packet_path"]).read_bytes())
        payload = packet["result_template"]
        payload["receipts"] = [receipt("reviewer-" + str(index), verdict=verdict, kind=kind, findings=(
            [{"severity": "low", "summary": "source.py:1 Confirm the documented choice"}] if finding else []))]
        result = self.invoke("save", "--repo", str(self.root), "--packet", context["packet_path"],
            "--output", context["review_requests"][index]["result_path"],
            *(f"--user-approved-reviewer={reviewer}" for reviewer in approvals), raw=encode(payload), reviewer=index)
        self.assertEqual(result.returncode, 0, result.stdout or result.stderr)

    def finalize(self, task, *, check=False):
        if check:
            result = self.invoke("finalize", "--repo", str(self.root), "--task-id", task, "--check")
        else:
            worker = r'''
import json, sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from task_governance_tool.review_finalization import Finalizer
from task_governance_tool.session_identity import capture_caller_identity

report = Finalizer(Path(sys.argv[2]), sys.argv[3], capture_caller_identity()).execute()
print(json.dumps(report, ensure_ascii=True))
raise SystemExit(0 if report["ok"] else 1)
'''
            result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", worker,
                                    str(self.helper.parent), str(self.root), task],
                                    cwd=self.root, capture_output=True, check=False)
        return result, json.loads(result.stdout)

    def service(self, task):
        from task_governance_tool import review_handoff_scope
        from task_governance_tool import usage_evidence_service
        usage = self.enterContext(mock.patch.object(usage_evidence_service, "read_task_usage",
            wraps=usage_evidence_service.read_task_usage))
        self.addCleanup(lambda: self.assertEqual(usage.call_count, 0,
            "internal finalization must not read numerical usage"))
        for module in (review_handoff_scope, review_wait_basis):
            self.enterContext(mock.patch.object(module, "__file__", str(self.install.skill_root /
                "scripts/task_governance_tool" / (module.__name__.split(".")[-1] + ".py"))))
        return finalization.Finalizer(self.root, task, capture_caller_identity())

    def ready(self):
        task, context = self.prepared()
        for index in range(2):
            self.save(context, index)
        return task, self.service(task)

    def test_candidate_walk_count_and_bytes_drop_without_changing_completion(self):
        from task_governance_tool import git_snapshot
        self.committed_fixture()
        measurements, outcomes = [], []
        for reuse in (False, True):
            task = self.task("Fixed candidate validation measurement")
            _, context = self.prepare_task(task, directory="reviews/measurement-" + str(reuse))
            for index in range(2):
                self.save(context, index)
            service = self.service(task)
            observed = []
            original = git_snapshot.stream_tree_entries
            def measure(*args, **kwargs):
                result = original(*args, **kwargs)
                observed.append(result.identity.byte_count)
                return result
            factory = finalization.snapshot_commit_validation if reuse else lambda: nullcontext(None)
            with mock.patch.object(finalization, "snapshot_commit_validation", factory), \
                    mock.patch.object(git_snapshot, "stream_tree_entries", side_effect=measure):
                report = service.execute()
            self.assertEqual(report["status"], "completed", report)
            self.assertEqual(self.cli("task", "show", task)["task"]["status"], "done")
            self.assertEqual(report["commit_id"], self.git("rev-parse", "HEAD").decode().strip())
            outcomes.append((report["status"], report["task_status"], report["stages"],
                             report["commit_observation"], report["blocking_code"],
                             len(report["registered_receipt_ids"]), report["registered_findings"]))
            measurements.append((len(observed), sum(observed)))
            if reuse:
                with mock.patch.object(git_snapshot, "stream_tree_entries", side_effect=measure):
                    again = service.execute(check=True)
                self.assertEqual(again["status"], "completed", again)
                self.assertEqual(len(observed), 2, "completed recovery must validate anew")
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(measurements[0][0], 10)
        self.assertEqual(measurements[1][0], 1)
        self.assertGreater(measurements[1][1], 0)
        self.assertEqual(measurements[0][1], measurements[1][1] * 10)

    def test_complete_exact_target_and_duplicate_is_read_only(self):
        task, context = self.prepared()
        for index in range(2):
            self.save(context, index)
        (self.root / "source.py").write_text("value = 99  # unstaged\n")
        # The generated inspection leaves the complete original batch untouched.
        before = self.git("rev-parse", "HEAD")
        state_before = self.install.state_snapshot()
        result = subprocess.run(shlex.split(context["finalization_command"].removeprefix("& ")),
                                cwd=self.root, capture_output=True, check=False)
        observed = json.loads(result.stdout)
        self.assertEqual(observed["stages"], dict(registration="not_started", commit="not_started", completion="not_started"))
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.install.state_snapshot(), state_before)
        result, report = self.finalize(task)
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(report["stages"], dict(registration="succeeded", commit="succeeded", completion="succeeded"))
        self.assertEqual(len(report["registered_receipt_ids"]), 2)
        self.assertEqual(report["verification"]["counts"]["qualifying_exact_current"], 1)
        self.assertEqual(report["completion_gate"]["observation"], "before_completion")
        self.assertNotIn("suggested_action", report["completion_gate"])
        for original in report["originals"]:
            matched = report["reviews"]["current_receipts"][int(original["review"]["summary_ref"].split("/")[3])]
            self.assertEqual(original["registered_receipt_id"], matched["review_receipt_id"])
            self.assertEqual(matched["summary"], receipt()["summary"])
            self.assertEqual(original["review"]["provenance"], receipt()["provenance"])
            self.assertNotIn("summary", original["review"])
        self.assertEqual(self.git("show", "HEAD:source.py"), b"value = 2\n")
        self.assert_commit_message(task)
        commit = self.git("rev-parse", "HEAD")
        self.assertEqual(self.cli("task", "show", task)["task"]["status"], "done")
        second, repeated = self.finalize(task, check=True)
        self.assertEqual(second.returncode, 0, repeated)
        self.assertEqual(repeated["commit_id"], report["commit_id"])
        self.assertEqual(self.git("rev-parse", "HEAD"), commit)
        self.assertEqual(self.cli("task", "show", task)["review_evidence"]["counts"]["receipts_current_generation"], 2)

    def test_large_saved_result_replays_over_stdio_without_repeating_business_effects(self):
        from io import BytesIO
        from tests.test_review_wait_server import HELLO, READY, Service, request
        from task_governance_tool.review_wait_runtime.review_wait_server import serve
        task, context = self.prepared()
        for index in range(2):
            payload = json.loads((self.root / context["packet_path"]).read_bytes())["result_template"]
            findings = [{"severity": "low", "summary": f"Observation {index}:{n} " + "確認済み" * 240}
                        for n in range(24)]
            payload["receipts"] = [receipt("reviewer-" + str(index), findings=findings)]
            saved = self.invoke("save", "--repo", str(self.root), "--packet", context["packet_path"],
                "--output", context["review_requests"][index]["result_path"], raw=encode(payload), reviewer=index)
            self.assertEqual(saved.returncode, 0, saved.stdout or saved.stderr)
        result, completed = self.finalize(task)
        self.assertEqual(result.returncode, 1, completed.get("blocking_code"))
        self.assertEqual(completed["blocking_code"], "finalization_findings_require_judgment")
        self.assertEqual(completed["stages"], dict(registration="succeeded", commit="not_started", completion="not_started"))
        before = self.install.state_snapshot()
        head = self.git("rev-parse", "HEAD")
        check, full = self.finalize(task, check=True)
        self.assertEqual(check.returncode, 0, full.get("blocking_code"))
        self.assertEqual(len(full["registered_receipt_ids"]), 2)
        self.assertEqual(len(full["registered_findings"]), 48)
        service = Service()
        service.handle = mock.Mock(return_value={"ok": False, "status": "attention_required",
                                                  "parent_may_end": False, "finalization": full})
        output = BytesIO()
        params = {"name": "review_wait_view", "arguments": {}, "_meta": {}}
        self.assertEqual(serve(BytesIO(HELLO + READY + request("tools/call", params)
                                      + request("ping", request_id=3)), output, service), 0)
        responses = [json.loads(line) for line in output.getvalue().splitlines()]
        partial = json.loads(responses[1]["result"]["content"][0]["text"])["finalization"]
        self.assertEqual(partial["delivery"]["source_body"], "incomplete")
        self.assertEqual(partial["stages"], completed["stages"])
        self.assertEqual(responses[-1]["result"], {})
        again, retained = self.finalize(task, check=True)
        self.assertEqual(again.returncode, 0, retained.get("blocking_code"))
        self.assertEqual(retained["registered_receipt_ids"], full["registered_receipt_ids"])
        self.assertEqual(retained["registered_findings"], full["registered_findings"])
        self.assertEqual(retained["originals"], full["originals"])
        self.assertEqual(self.install.state_snapshot(), before)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        service.handle.assert_called_once()

    def test_delegated_completion_keeps_selected_admission_through_writer(self):
        from task_governance_tool import storage
        task, service = self.ready()
        observed = []
        original = storage.validate_current_database
        def capture(connection, target, **options):
            if options.get("review_task_id") == task:
                observed.append((connection.execute("PRAGMA query_only").fetchone()[0],
                    connection.in_transaction, options.get("operation_local", False)))
            return original(connection, target, **options)
        with mock.patch.object(storage, "validate_current_database", side_effect=capture):
            report = service.execute()
        self.assertEqual(report["status"], "completed", report)
        self.assertTrue(observed)
        self.assertTrue(all(local for _readonly, _transaction, local in observed), observed)
        self.assertIn((1, True, True), observed)
        self.assertIn((0, True, True), observed)

    def test_missing_original_keeps_complete_batch_atomic(self):
        task, context = self.prepared()
        self.save(context, 0)
        before = self.git("rev-parse", "HEAD")
        result, report = self.finalize(task)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report["blocking_code"], "finalization_originals_unavailable", report)
        self.assertEqual([r["status"] for r in report["originals"]], ["available", "unavailable"])
        self.assertEqual(report["stages"]["registration"], "not_started")
        self.assertEqual(report["originals"][0]["review"]["summary"], receipt()["summary"])
        self.assertNotIn("summary_ref", report["originals"][0]["review"])
        self.assertEqual(self.cli("task", "show", task)["review_evidence"]["counts"]["receipts_current_generation"], 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.save(context, 1)
        result, report = self.finalize(task)
        self.assertEqual(result.returncode, 0, report)

    def test_findings_register_but_stop_before_commit(self):
        task, context = self.prepared()
        self.save(context, 0, finding=True)
        self.save(context, 1)
        before = self.git("rev-parse", "HEAD")
        result, report = self.finalize(task)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(report["blocking_code"], "finalization_findings_require_judgment", report)
        self.assertEqual(report["stages"]["registration"], "succeeded")
        self.assertEqual(report["stages"]["commit"], "not_started")
        self.assertEqual(len(report["reviews"]["current_findings"]), 1)
        self.assertEqual(len(report["registered_findings"]), 1, report)
        self.assertEqual(report["registered_findings"][0]["review_finding_id"],
                         report["reviews"]["current_findings"][0]["review_finding_id"])
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        finding = report["registered_findings"][0]["review_finding_id"]
        self.cli("review", "finding", "resolve", finding, "--resolution", "Documented choice confirmed")
        _, recovered = self.finalize(task)
        self.assertEqual(recovered["status"], "completed", recovered)
        self.assertEqual(recovered["reviews"]["current_findings"], [])
        self.assertEqual(recovered["registered_findings"][0]["review_finding_id"], finding)
        self.assertEqual(recovered["registered_findings"][0]["status"], "resolved")
        self.assertEqual(recovered["originals"][0]["review"]["findings"],
                         [{"severity": "low", "summary": "source.py:1 Confirm the documented choice"}])
        self.assertIn("summary_ref", recovered["originals"][0]["review"])

    def test_lost_registration_ack_recovers_actual_batch_without_replay(self):
        task, service = self.ready()
        original = service.core.register
        def lose(*args, **kwargs):
            original(*args, **kwargs)
            raise finalization.FinalizationError("registration_ack_unknown")
        with mock.patch.object(service.core, "register", side_effect=lose):
            first = service.execute()
        self.assertEqual(first["stages"]["registration"], "dispatching")
        self.assertEqual(len(first["observed_registered_receipt_ids"]), 2, first)
        self.assertTrue(all("summary_ref" in item["review"] for item in first["originals"]))
        with mock.patch.object(service.core, "register", side_effect=AssertionError("duplicate")):
            second = service.execute()
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual(len(second["reviews"]["current_receipts"]), 2)

    def test_lost_publish_ack_recovers_same_commit(self):
        task, service = self.ready()
        original = finalization.git.publish_candidate
        def lose(*args, **kwargs):
            original(*args, **kwargs)
            raise finalization.FinalizationError("publication_ack_unknown")
        with mock.patch.object(finalization.git, "publish_candidate", side_effect=lose):
            first = service.execute()
        self.assertEqual(first["commit_observation"], "published", first)
        with mock.patch.object(finalization.git, "publish_candidate", side_effect=AssertionError("duplicate")):
            second = service.execute()
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual(first["commit_id"], second["commit_id"])

    def _assert_recorded_publication_recovery(self, branch_state):
        task, service = self.ready()
        complete = service.core.complete
        def interrupt_completion(*args, **kwargs):
            if not kwargs.get("check"):
                raise finalization.FinalizationError("fixture_before_native_completion")
            return complete(*args, **kwargs)
        with (mock.patch.object(service.core, "register", wraps=service.core.register) as register,
              mock.patch.object(finalization.git, "create_candidate", wraps=finalization.git.create_candidate) as create,
              mock.patch.object(finalization.git, "publish_candidate", wraps=finalization.git.publish_candidate) as publish):
            with mock.patch.object(service.core, "complete", side_effect=interrupt_completion):
                first = service.execute()
            self.assertEqual(first["stages"], dict(registration="succeeded", commit="succeeded", completion="not_started"))
            candidate = first["candidate_commit_id"]
            record = service.journal.read()
            self.assertEqual(self.git("rev-parse", record.branch).decode().strip(), candidate)
            if branch_state == "removed":
                self.git("branch", "retained-candidate", candidate)
                self.git("update-ref", record.branch, record.basis["target_base_revision"], candidate)
            elif branch_state == "descendant":
                self.git("commit", "--allow-empty", "-m", "Legitimate later commit")
            refs_before = self.git("show-ref")
            reflog_before = self.git("reflog", "show", "--all", "--format=%H")
            failure = mock.patch.object(finalization.git, "_checked_out_ref_tip",
                side_effect=finalization.git.GitSnapshotUnavailable("target_unavailable", "Fixture read failure", "completion_revision"))
            with failure if branch_state == "unavailable" else nullcontext():
                recovered = service.execute(resume_registered=True)
            self.assertEqual((register.call_count, create.call_count, publish.call_count), (1, 1, 1))
            self.assertEqual(recovered["candidate_commit_id"], candidate)
            self.assertEqual(recovered["registered_receipt_ids"], first["registered_receipt_ids"])
            self.assertEqual(recovered["stages"]["commit"], "succeeded")
            self.assertEqual(self.git("show-ref"), refs_before)
            self.assertEqual(self.git("reflog", "show", "--all", "--format=%H"), reflog_before)
            shown = self.cli("task", "show", task)
            self.assertEqual(shown["review_evidence"]["counts"]["receipts_current_generation"], 2)
            if branch_state in ("tip", "descendant"):
                self.assertEqual(recovered["status"], "completed", recovered.get("blocking_code"))
                self.assertEqual(recovered["commit_observation"], "published")
                self.assertEqual(recovered["commit_id"], candidate)
                self.assertEqual(shown["task"]["status"], "done")
                self.assertEqual(shown["task"]["completion_evidence_revision"], candidate)
                self.assertEqual(shown["completion_history"]["total"], 1)
                if branch_state == "tip":
                    self.git("update-ref", record.branch, record.basis["target_base_revision"], candidate)
                    later = service.execute(check=True)
                    self.assertEqual(later["task_status"], "done")
                    self.assertEqual(later["commit_observation"], "not_published")
                    self.assertEqual(later["status"], "attention_required")
                    current = self.cli("task", "show", task)
                    self.assertEqual(current["task"]["status"], "done")
                    self.assertEqual(current["completion_history"]["total"], 1)
                    self.assertEqual((register.call_count, create.call_count, publish.call_count), (1, 1, 1))
            else:
                self.assertEqual(recovered["status"], "attention_required")
                self.assertEqual(recovered["commit_observation"],
                                 "not_published" if branch_state == "removed" else "unavailable")
                self.assertEqual(recovered["stages"]["completion"], "not_started")
                self.assertIsNone(recovered["commit_id"])
                self.assertNotEqual(shown["task"]["status"], "done")
                self.assertEqual(shown["completion_history"]["total"], 0)

    def test_confirmed_publication_recovers_when_original_tip_is_candidate(self):
        self._assert_recorded_publication_recovery("tip")

    def test_confirmed_publication_recovers_from_original_branch_descendant(self):
        self._assert_recorded_publication_recovery("descendant")

    def test_confirmed_publication_removed_from_original_branch_keeps_task_open(self):
        self._assert_recorded_publication_recovery("removed")

    def test_confirmed_publication_unreadable_keeps_task_open(self):
        self._assert_recorded_publication_recovery("unavailable")

    def test_known_unpublished_failure_reuses_candidate_after_observation(self):
        task, service = self.ready()
        transaction = finalization.git._publish_transaction

        def stop_prepared(*args, **kwargs):
            def interrupted():
                self.assertTrue((self.root / ".git" / "HEAD.lock").is_file())
                raise finalization.FinalizationError("fixture_stopped_before_commit")
            return transaction(*args, **{**kwargs, "revalidate": interrupted})

        base = self.git("rev-parse", "HEAD")
        reflog = self.git("reflog", "show", "--format=%H", "HEAD").splitlines()
        with mock.patch.object(finalization.git, "_publish_transaction", side_effect=stop_prepared):
            first = service.execute()
        self.assertEqual(first["commit_observation"], "not_published", first)
        self.assertEqual(first["stages"]["commit"], "not_started", first)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD").splitlines(), reflog)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)
        with mock.patch.object(finalization.git, "create_candidate", side_effect=AssertionError("new candidate")):
            second = service.execute(resume_registered=True)
        self.assertEqual(second["status"], "completed", second)
        self.assertEqual(first["candidate_commit_id"], second["commit_id"])
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD").splitlines(),
                         [second["commit_id"].encode("ascii"), *reflog])
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 1)
        self.assert_commit_message(task)

    def test_dispatched_ref_without_positive_outcome_does_not_replay_from_base(self):
        task, service = self.ready()
        original_advance = service.journal.advance
        base = self.git("rev-parse", "HEAD")

        def stop_at_dispatch(*args, **kwargs):
            result = original_advance(*args, **kwargs)
            if kwargs.get("commit") == "dispatching":
                self.assertTrue((self.root / ".git" / "HEAD.lock").is_file())
                raise finalization.FinalizationError("finalization_git_outcome_unknown")
            return result

        with mock.patch.object(service.journal, "advance", side_effect=stop_at_dispatch):
            first = service.execute()
        self.assertEqual((first["stages"]["commit"], first["commit_observation"], first["commit_id"]),
                         ("dispatching", "unavailable", None), first)
        self.assertEqual(self.git("rev-parse", "HEAD"), base)

        # An otherwise exact manual sibling does not settle the saved candidate's dispatch.
        for different_tip in (False, True):
            if different_tip:
                self.git("commit", "-m", "Manual sibling after an uncertain dispatch")
            before = self.install.state_snapshot(), self.git("reflog", "show", "--format=%H", "HEAD")
            with (mock.patch.object(finalization.git, "publish_candidate",
                                    side_effect=AssertionError("replayed ref transaction")),
                  mock.patch.object(service.core, "complete",
                                    side_effect=AssertionError("dispatched native completion"))):
                report = service.execute(resume_registered=True)
            self.assertEqual((report["blocking_code"], report["commit_observation"]),
                             ("finalization_git_outcome_unknown", "unavailable"), report)
            self.assertEqual((self.install.state_snapshot(), self.git("reflog", "show", "--format=%H", "HEAD")), before)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)

    def _assert_historical_manual_completion(self, service, done, revision, *, candidate):
        from contextlib import closing
        from task_governance_tool import prior_notice_admission, storage

        record, _rounds = service.journal.read_with_rounds()
        self.assertEqual((record.commit, record.completion, record.candidate, record.published_commit),
                         ("succeeded", "succeeded", candidate, revision))
        owner = done["task"]["ownership"]
        self.assertEqual((owner["state"], owner["execution_id"], owner["generation"]),
                         ("none", record.basis["execution_id"], record.basis["ownership_generation"] + 1))
        with closing(storage.connect_initialized_readonly(service.resolution.target,
                     operation_local=True, review_task_id=service.task_id)) as connection:
            facts = prior_notice_admission.RecordedCompletion(record).core_facts(connection)
            cycle, execution, passes = facts
            self.assertEqual((cycle.completion_evidence_revision, cycle.completion_commit_hash, execution),
                             (revision, revision, record.basis["execution_id"]))
            self.assertCountEqual(passes, record.receipt_ids)
            # A lost acknowledgement can be settled by the exact completion proof.
            pending = replace(record, completion="dispatching")
            self.assertFalse(prior_notice_admission._finalization_effects_settled(pending))
            self.assertEqual(prior_notice_admission.RecordedCompletion(pending).core_facts(connection), facts)
            self.assertTrue(prior_notice_admission._finalization_effects_settled(pending, facts))
            different = candidate or ("0" if revision[0] != "0" else "1") + revision[1:]
            for source in (record, pending):
                mismatch = replace(source, manual_commit=different)
                with self.assertRaisesRegex(prior_notice_admission.files.HandoffError, "review_target_mismatch"):
                    prior_notice_admission.RecordedCompletion(mismatch).core_facts(connection)

    def test_manual_publication_reuses_verified_revision_and_runs_only_completion_tail(self):
        task, service = self.ready()
        with mock.patch.object(finalization.git, "publish_candidate", side_effect=
                               finalization.FinalizationError("fixture_stopped_before_publication")):
            interrupted = service.execute()
        self.assertEqual(interrupted["stages"]["commit"], "not_started", interrupted)
        candidate = interrupted["candidate_commit_id"]
        self.git("commit", "-m", "Publish the checked staged contents manually")
        head = self.git("rev-parse", "HEAD").decode("ascii").strip()
        self.assertNotEqual(head, candidate)
        self.assertEqual(self.git("rev-parse", candidate + "^{tree}"), self.git("rev-parse", head + "^{tree}"))
        reflog = self.git("reflog", "show", "--format=%H", "HEAD")
        checked = service.execute(check=True)
        self.assertEqual((checked["candidate_commit_id"], checked["commit_id"], checked["commit_observation"]),
                         (candidate, head, "published"), checked)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)
        with (mock.patch.object(finalization.git, "create_candidate", side_effect=AssertionError("new candidate")),
              mock.patch.object(finalization.git, "publish_candidate", side_effect=AssertionError("duplicate ref")),
              mock.patch.object(service.core, "register", side_effect=AssertionError("duplicate registration")),
              mock.patch.object(service.core, "complete", wraps=service.core.complete) as complete):
            report = service.execute(resume_registered=True)
            repeated = service.execute(resume_registered=True)
        self.assertEqual(len([call for call in complete.call_args_list if not call.kwargs.get("check")]), 1)
        self.assertEqual((report["status"], report["commit_id"], report["candidate_commit_id"]),
                         ("completed", head, candidate), report)
        self.assertEqual(repeated["status"], "completed", repeated)
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), reflog)
        done = self.cli("task", "show", task)
        self.assertEqual((done["completion_history"]["total"], done["task"]["completion_evidence_revision"]),
                         (1, head))
        self._assert_historical_manual_completion(service, done, head, candidate=candidate)

    def test_last_ref_read_failure_leaves_completion_undispatched_and_resume_finishes_once(self):
        task, service = self.ready()
        with (mock.patch.object(finalization.git, "require_published_revision", side_effect=
                               finalization.git.FinalizationGitError("review_target_mismatch")),
              mock.patch.object(service.core, "complete", wraps=service.core.complete) as complete):
            first = service.execute()
        self.assertEqual((first["stages"]["commit"], first["stages"]["completion"], first["blocking_code"]),
                         ("succeeded", "not_started", "review_target_mismatch"), first)
        self.assertTrue(all(call.kwargs.get("check") for call in complete.call_args_list))
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)
        reflog = self.git("reflog", "show", "--format=%H", "HEAD")
        with (mock.patch.object(finalization.git, "publish_candidate") as publish,
              mock.patch.object(service.core, "complete", wraps=service.core.complete) as complete):
            finished = service.execute(resume_registered=True)
        publish.assert_not_called()
        self.assertEqual(sum(not call.kwargs.get("check") for call in complete.call_args_list), 1)
        self.assertEqual((finished["status"], finished["commit_id"]), ("completed", first["commit_id"]), finished)
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), reflog)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 1)

        self.git("commit", "--allow-empty", "-m", "Advance the branch after completion")
        with mock.patch.object(service.core, "complete") as complete:
            stale = service.execute(check=True)
        complete.assert_not_called()
        self.assertEqual((stale["status"], stale["blocking_code"], stale["stages"], stale["commit_id"]),
                         ("attention_required", "review_target_mismatch", finished["stages"], None), stale)
        self.assertIn("exact revision", stale["next_action"])
        self.assertNotIn("Report completion", stale["next_action"])

    def test_reports_manual_ref_without_starting_unregistered_reviews(self):
        task, service = self.ready()
        self.git("commit", "-m", "Manual publication while review registration is pending")
        head = self.git("rev-parse", "HEAD").decode("ascii").strip()
        reflog = self.git("reflog", "show", "--format=%H", "HEAD")
        before = self.cli("task", "show", task, "--audit")
        with (mock.patch.object(service.core, "register") as register,
              mock.patch.object(finalization.git, "publish_candidate") as publish,
              mock.patch.object(service.core, "complete") as complete):
            reports = (service.execute(check=True), service.execute())
        for writer in (register, publish, complete):
            writer.assert_not_called()
        self.assertEqual(reports[1]["blocking_code"], "finalization_registration_incomplete", reports[1])
        for report in reports:
            self.assertEqual((report["commit_observation"], report["commit_id"], report["candidate_commit_id"],
                              report["stages"]["registration"],
                              report["stages"]["commit"], report["stages"]["completion"]),
                             ("published", head, None, "not_started", "not_started", "not_started"), report)
        shown = self.cli("task", "show", task, "--audit")
        self.assertEqual(shown["review_evidence"]["counts"], before["review_evidence"]["counts"])
        self.assertEqual(shown["review_evidence"]["counts"]["receipts_total"], 0)
        self.assertEqual(shown["completion_history"], before["completion_history"])
        self.assertEqual(shown["completion_history"]["total"], 0)
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), reflog)

    def test_manual_publication_reuses_actual_ref_when_unused_candidate_is_missing(self):
        task, service = self.ready()
        missing = "1" * len(self.git("rev-parse", "HEAD").strip())
        with mock.patch.object(finalization.git, "create_candidate", return_value=missing):
            missing_candidate = service.execute()
        self.assertEqual(missing_candidate["candidate_commit_id"], missing, missing_candidate)
        self.assertEqual(missing_candidate["stages"], dict(registration="succeeded", commit="not_started",
                                                           completion="not_started"), missing_candidate)
        self.assertEqual(missing_candidate["blocking_code"], "git_commit_not_found_or_ambiguous", missing_candidate)
        intent = service.journal.read()
        base = self.git("rev-parse", "HEAD").decode("ascii").strip()
        base_reflog = self.git("reflog", "show", "--format=%H", "HEAD")
        before = self.cli("task", "show", task, "--audit")
        self.assertEqual(base, intent.basis["target_base_revision"])
        self.assertEqual(before["completion_history"]["total"], 0)
        self.assertEqual(before["review_evidence"]["counts"]["receipts_total"], 2)
        result, checked = self.finalize(task, check=True)
        self.assertEqual(result.returncode, 1, checked)
        with (mock.patch.object(service.core, "register") as register,
              mock.patch.object(finalization.git, "create_candidate") as create,
              mock.patch.object(finalization.git, "publish_candidate") as publish,
              mock.patch.object(service.core, "complete") as complete):
            resumed = service.execute(resume_registered=True)
        for writer in (register, create, publish, complete):
            writer.assert_not_called()
        for report in (checked, resumed):
            self.assertEqual((report["ok"], report["status"], report["blocking_code"], report["commit_observation"],
                              report["commit_id"], report["candidate_commit_id"]),
                             (False, "attention_required", "git_commit_not_found_or_ambiguous", "not_published", None, missing), report)
            self.assertEqual(report["stages"], missing_candidate["stages"], report)
            self.assertEqual(report["observed_registered_receipt_ids"], list(intent.receipt_ids), report)
            self.assertIn("saved Git candidate", report["next_action"])
        self.assertEqual(service.journal.read(), intent)
        self.assertEqual(self.git("rev-parse", "HEAD").decode("ascii").strip(), base)
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), base_reflog)
        self.assertEqual(self.cli("task", "show", task, "--audit"), before)
        with self.assertRaisesRegex(finalization.git.FinalizationGitError, "finalization_git_outcome_unknown"):
            finalization.observe_finalization_publication(self.root, replace(intent, commit="dispatching"))
        self.git("commit", "-m", "Publish the reviewed snapshot without its unavailable candidate")
        revision = self.git("rev-parse", "HEAD").decode("ascii").strip()
        reflog = self.git("reflog", "show", "--format=%H", "HEAD")
        self.assertNotEqual(revision, missing)
        with self.assertRaisesRegex(finalization.git.FinalizationGitError, "finalization_git_outcome_unknown"):
            finalization.observe_finalization_publication(self.root, replace(intent, commit="dispatching"))
        checked = service.execute(check=True)
        self.assertEqual((checked["commit_observation"], checked["commit_id"], checked["candidate_commit_id"]),
                         ("published", revision, missing), checked)
        self.assertIsNone(checked["blocking_code"], checked)
        self.assertEqual(service.journal.read(), intent)
        with (mock.patch.object(service.core, "register") as register,
              mock.patch.object(finalization.git, "create_candidate") as create,
              mock.patch.object(finalization.git, "publish_candidate") as publish,
              mock.patch.object(service.core, "complete", wraps=service.core.complete) as complete):
            report = service.execute(resume_registered=True)
        for writer in (register, create, publish):
            writer.assert_not_called()
        self.assertEqual(sum(not call.kwargs.get("check", False) for call in complete.call_args_list), 1)
        self.assertEqual((report["status"], report["commit_id"], report["candidate_commit_id"]),
                         ("completed", revision, missing), report)
        self.assertEqual(report["registered_receipt_ids"], missing_candidate["registered_receipt_ids"])
        shown = self.cli("task", "show", task)
        self.assertEqual((shown["completion_history"]["total"], shown["task"]["completion_evidence_revision"]),
                         (1, revision))
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), reflog)

    def _resume_legacy_publication(self, service):
        from task_governance_tool import verification_entry
        from task_governance_tool.review_wait_runtime import delegated_verification_host

        intent = service.journal.read()
        offer = dict(task_id=service.task_id, target_generation=intent.basis["target_generation"], attempt_id=None,
                     resume_basis=finalization.resume_basis_digest(intent))
        turn = SimpleNamespace(turn_id=str(uuid4()))
        reader = SimpleNamespace(observe_command=mock.Mock(return_value=turn), _read_status=mock.Mock())
        session = SimpleNamespace(config=SimpleNamespace(repo=self.root), skill=None,
                                  _runtime=lambda: {"comparison": "matching"})
        with (mock.patch.object(verification_entry, "_required_choices"),
              mock.patch.object(verification_entry, "_require_configuration"),
              mock.patch.object(delegated_verification_host, "admitted_turn"),
              mock.patch.object(finalization, "Finalizer", return_value=service)):
            result = verification_entry._resume(session, offer, {"threadId": service.caller.require()},
                                                reader, turn, str(uuid4()))
        reader._read_status.assert_not_called()
        self.assertFalse(result["parent_may_end"])
        return result["finalization"]

    def _reconcile_manually_submitted_legacy_batch(self, *, already_done, approved_fallback=False):
        task, context = self.prepared()
        if approved_fallback:
            self.save(context, 0, kind="self_review_fallback", approvals=("reviewer-0",))
        else:
            self.save(context, 0)
        self.save(context, 1)
        service = self.service(task)
        intent = service.journal.read()
        self.assertEqual((intent.registration, intent.reviewer_observations), ("not_started", ()))
        paths = [item["result_path"] for item in context["review_requests"]]
        submit = ("submit", "--repo", str(self.root), "--packet", context["packet_path"])
        flags = ("--user-approved-reviewer=reviewer-0",) if approved_fallback else ()
        if approved_fallback:
            before_denial = self.install.db_path.read_bytes()
            for unproven in ((), ("--user-approved-reviewer=reviewer-1",)):
                rejected = self.invoke(*submit, *unproven, "--", *paths)
                self.assertNotEqual(rejected.returncode, 0, rejected.stdout or rejected.stderr)
                self.assertEqual(self.install.db_path.read_bytes(), before_denial)
        submitted = self.invoke(*submit, *flags, "--", *paths)
        self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
        response = json.loads(submitted.stdout)
        registered = tuple(row["receipt"]["review_receipt_id"] for row in response["data"]["receipts"])
        self.assertEqual(len(registered), 2)
        self.assertEqual(service.journal.read(), intent)
        if approved_fallback:
            from task_governance_tool.review_answer_finalization import original_preparation
            from task_governance_tool.review_finalization_repository import RepositoryError, require_recorded_legacy_approval
            from task_governance_tool.review_handoff_originals import read_original

            root = original_preparation(service, intent)
            source = read_original(self.root, root.packet_path, paths[0], preparation=(service.resolution, root),
                                   current=False, historical=True, observe_approval=True)
            self.assertEqual(source.required_approval, "reviewer-0")
            with self.assertRaisesRegex(RepositoryError, "finalization_registration_incomplete"):
                require_recorded_legacy_approval(service.resolution.target, intent, registered[1], source)
        self.git("commit", "-m", "Publish the verified legacy review target")
        revision = self.git("rev-parse", "HEAD").decode("ascii").strip()
        if already_done:
            self.cli("task", "complete", task, "--verification-complete", "--review-complete",
                     "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
        before = self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
        checked = service.execute(check=True)
        self.assertEqual((checked["commit_observation"], checked["commit_id"]), ("published", revision), checked)
        self.assertEqual(service.journal.read(), intent)
        self.assertEqual((self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)
        with (mock.patch.object(service.core, "register") as register,
              mock.patch.object(service.core, "complete", wraps=service.core.complete) as complete,
              mock.patch.object(finalization.git, "create_candidate") as candidate,
              mock.patch.object(finalization.git, "publish_candidate") as publish):
            report = self._resume_legacy_publication(service)
        for writer in (register, candidate, publish):
            writer.assert_not_called()
        self.assertEqual(sum(not call.kwargs.get("check", False) for call in complete.call_args_list), int(not already_done))
        self.assertEqual((report["status"], report["commit_id"], report["candidate_commit_id"]),
                         ("completed", revision, None), report)
        self.assertEqual(tuple(report["observed_registered_receipt_ids"]), registered)
        self.assertEqual(tuple(report["registered_receipt_ids"]), registered)
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), before[1])
        if approved_fallback:
            completed = self.install.db_path.read_bytes()
            checked_again = service.execute(check=True)
            self.assertEqual(checked_again["status"], "completed", checked_again)
            for observed in (report, checked_again):
                original = observed["originals"][0]
                self.assertEqual((original["path"], original["status"], original["registered_receipt_id"]),
                                 (paths[0], "available", registered[0]), observed)
                self.assertEqual(original["review"]["kind"], "self_review_fallback")
            self.assertEqual(self.install.db_path.read_bytes(), completed)
        if already_done:
            self.assertEqual(self.install.db_path.read_bytes(), before[0])
        task_view = self.cli("task", "show", task)
        self.assertEqual((task_view["completion_history"]["total"], task_view["task"]["completion_evidence_revision"]),
                         (1, revision))

    def test_standard_resume_finishes_publicly_submitted_legacy_batch_after_manual_publication(self):
        self._reconcile_manually_submitted_legacy_batch(already_done=False)

    def test_standard_resume_recovers_publicly_submitted_legacy_batch_after_manual_completion(self):
        self._reconcile_manually_submitted_legacy_batch(already_done=True)

    def test_standard_resume_and_report_reuse_exact_approved_legacy_original(self):
        self._reconcile_manually_submitted_legacy_batch(already_done=False, approved_fallback=True)

    def test_standard_resume_refuses_unproven_legacy_registration_despite_an_unrelated_pass(self):
        task, context = self.prepared()
        for index in range(2):
            self.save(context, index)
        service = self.service(task)
        intent = service.journal.read()

        def assert_no_effects(blocking_code):
            before = self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
            with (mock.patch.object(service.core, "register") as register,
                  mock.patch.object(service.core, "complete") as complete,
                  mock.patch.object(finalization.git, "create_candidate") as candidate,
                  mock.patch.object(finalization.git, "publish_candidate") as publish):
                report = self._resume_legacy_publication(service)
            for writer in (register, complete, candidate, publish):
                writer.assert_not_called()
            self.assertEqual((report["status"], report["blocking_code"]), ("attention_required", blocking_code), report)
            self.assertFalse(report["registered_receipt_ids"], report)
            self.assertEqual(service.journal.read(), intent)
            self.assertEqual((self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)

        assert_no_effects("finalization_originals_unavailable")
        first = context["review_requests"][0]["result_path"]
        submitted = self.invoke("submit", "--repo", str(self.root), "--packet", context["packet_path"], "--", first)
        self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
        packet = json.loads((self.root / context["packet_path"]).read_bytes())
        payload = dict(packet["result_template"], receipts=[receipt("unassigned-reviewer")])
        unrelated = subprocess.run([sys.executable, "-I", "-S", str(self.install.entrypoint),
            "review", "result", "add", task, "--json"], cwd=self.root, input=encode(payload), capture_output=True, check=False)
        self.assertEqual(unrelated.returncode, 0, unrelated.stdout or unrelated.stderr)
        self.git("commit", "-m", "Publish without a complete issued review batch")
        shown = self.cli("task", "show", task)
        self.assertTrue(shown["review_evidence"]["gate"]["satisfied"])
        self.assertTrue(shown["verification_evidence"]["gate"]["satisfied"])
        assert_no_effects("finalization_registration_incomplete")

    def test_manual_completion_is_reconciled_without_requiring_an_automatic_runner_or_repeat(self):
        task, service = self.ready()
        with mock.patch.object(finalization.git, "create_candidate", side_effect=
                               finalization.FinalizationError("fixture_stopped_before_candidate")):
            first = service.execute()
        self.assertEqual(first["stages"], dict(registration="succeeded", commit="not_started",
                                               completion="not_started"), first)
        self.assertIsNotNone(first["verification"]["current_receipt"], first)
        self.git("commit", "-m", "Manually publish and complete a verified Task")
        head = self.git("rev-parse", "HEAD").decode("ascii").strip()
        done = self.cli("task", "complete", task, "--verification-complete", "--review-complete",
                        "--completion-evidence-kind", "git_commit", "--completion-revision", head)
        self.assertEqual(done["task"]["status"], "done")
        before = self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
        with (mock.patch.object(finalization.git, "create_candidate", side_effect=AssertionError("new candidate")),
              mock.patch.object(finalization.git, "publish_candidate", side_effect=AssertionError("duplicate ref")),
              mock.patch.object(service.core, "complete", side_effect=AssertionError("duplicate completion"))):
            report = service.execute(resume_registered=True)
        self.assertEqual((report["status"], report["commit_id"], report["candidate_commit_id"]),
                         ("completed", head, None), report)
        self.assertEqual(report["stages"], dict(registration="succeeded", commit="succeeded", completion="succeeded"))
        # The operational journal can catch up. Canonical Task state and ref are unchanged.
        self.assertEqual((self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)
        done = self.cli("task", "show", task)
        self.assertEqual(done["completion_history"]["total"], 1)
        self._assert_historical_manual_completion(service, done, head, candidate=None)

    def test_wrong_branch_or_tree_cannot_supply_the_completion_tail(self):
        task, service = self.ready()
        with mock.patch.object(finalization.git, "create_candidate", side_effect=
                               finalization.FinalizationError("fixture_stopped_before_candidate")):
            first = service.execute()
        self.assertEqual(first["stages"]["registration"], "succeeded", first)
        branch = service.journal.read().branch.removeprefix("refs/heads/")
        self.git("checkout", "-b", "fixture-unrelated")
        self.git("commit", "-m", "Correct snapshot on the wrong branch")

        def refusal():
            before = self.install.state_snapshot(), self.git("reflog", "show", "--format=%H", "HEAD")
            with (mock.patch.object(service.core, "complete", side_effect=AssertionError("invalid completion")),
                  mock.patch.object(finalization.git, "publish_candidate", side_effect=AssertionError("invalid ref"))):
                report = service.execute(resume_registered=True)
            self.assertEqual((report["blocking_code"], report["candidate_commit_id"], report["commit_id"]),
                             ("review_target_mismatch", None, None), report)
            self.assertEqual((self.install.state_snapshot(), self.git("reflog", "show", "--format=%H", "HEAD")), before)

        refusal()
        self.git("checkout", branch)
        (self.root / "source.py").write_text("value = 99  # wrong tree\n", encoding="utf-8")
        self.git("add", "source.py")
        self.git("commit", "-m", "Wrong snapshot on the original branch")
        refusal()
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)

    def test_old_review_denial_does_not_make_new_staging_a_git_conflict(self):
        task, context = self.prepared()
        self.save(context, 0, finding=True, verdict="changes_requested")
        self.save(context, 1)
        service = self.service(task)
        first = service.execute()
        self.assertEqual(first["reviews"]["counts"]["changes_requested_current_generation"], 1, first)
        self.assertEqual(first["stages"]["commit"], "not_started", first)
        before = self.git("reflog", "show", "--format=%H", "HEAD")
        (self.root / "source.py").write_text("value = 4  # corrected material\n", encoding="utf-8")
        self.git("add", "source.py")
        # A4 observes this historical denial's Git effect after staging has changed.
        # Current-basis review still blocks the old generation's completion.
        self.assertIsNone(finalization.observe_finalization_publication(self.root, service.journal.read()))
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), before)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)

    def test_changed_intent_subject_refuses_effects_before_and_after_candidate_publication(self):
        from contextlib import closing
        import sqlite3

        task, service = self.ready()
        base = self.git("rev-parse", "HEAD").strip().decode()

        def rewrite(field, value):
            with closing(sqlite3.connect(service.path)) as db, db:
                payload = json.loads(db.execute("SELECT payload FROM intent WHERE singleton=1").fetchone()[0])
                payload[field] = value
                db.execute("UPDATE intent SET payload=? WHERE singleton=1",
                           (json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")),))

        def refused():
            rewrite("commit_message", self.commit_subject + "x")
            result = service.execute()
            self.assertEqual((result["status"], result["blocking_code"]), ("attention_required", "review_target_mismatch"), result)
            rewrite("commit_message", self.commit_subject)
            return result

        first = refused()
        self.assertEqual(first["stages"], dict(registration="not_started", commit="not_started", completion="not_started"))
        self.assertIsNone(first["candidate_commit_id"])
        with mock.patch.object(finalization.git, "publish_candidate", side_effect=finalization.FinalizationError("finalization_git_busy")):
            pending = service.execute()
        candidate = pending["candidate_commit_id"]
        receipts = pending["registered_receipt_ids"]
        self.assertIsNotNone(candidate)
        self.assertEqual(len(receipts), 2)
        interrupted = refused()
        self.assertEqual(interrupted["commit_observation"], "not_published", interrupted)
        self.assertEqual(interrupted["candidate_commit_id"], candidate)
        self.assertEqual(interrupted["registered_receipt_ids"], receipts)
        self.assertEqual(self.git("rev-parse", "HEAD").strip().decode(), base)
        wrong = self.git("-c", "commit.gpgSign=false", "commit-tree", candidate + "^{tree}", "-p", base,
                         "-m", "Another message for the same tree").strip().decode()
        rewrite("candidate", wrong)
        refused_candidate = service.execute()
        self.assertEqual(refused_candidate["blocking_code"], "review_target_mismatch", refused_candidate)
        self.assertEqual(self.git("rev-parse", "HEAD").strip().decode(), base)
        rewrite("candidate", candidate)

        publish = finalization.git.publish_candidate
        def lose_ack(*args, **kwargs):
            publish(*args, **kwargs)
            raise finalization.FinalizationError("publication_ack_unknown")
        with mock.patch.object(finalization.git, "publish_candidate", side_effect=lose_ack):
            published = service.execute()
        self.assertEqual(published["commit_id"], candidate, published)
        held = refused()
        self.assertEqual((held["commit_observation"], held["commit_id"], held["stages"]["completion"]),
                         ("published", candidate, "not_started"), held)
        with (mock.patch.object(service.core, "register", side_effect=AssertionError("duplicate registration")),
              mock.patch.object(finalization.git, "create_candidate", side_effect=AssertionError("new candidate")),
              mock.patch.object(finalization.git, "publish_candidate", side_effect=AssertionError("duplicate publication"))):
            completed = service.execute()
        self.assertEqual((completed["status"], completed["commit_id"], completed["registered_receipt_ids"]),
                         ("completed", candidate, receipts), completed)
        self.assertEqual(self.git("rev-list", "--count", base + "..HEAD").strip(), b"1")
        self.assert_commit_message(task)

    def test_completion_fence_contention_leaves_the_same_completion_unstarted(self):
        task, service, first = self._publication_before_completion_contention()
        ref = self.git("rev-parse", "HEAD")
        recovered = service.execute()
        self.assertEqual((recovered["status"], recovered["commit_id"]), ("completed", first["commit_id"]), recovered)
        self.assertEqual(self.git("rev-parse", "HEAD"), ref)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 1)

    def _publication_before_completion_contention(self):
        from tests.test_review_effect_scope import ReviewEffectScopeTests

        task, service = self.ready()
        original = service.core.complete

        def contend(*args, **kwargs):
            if kwargs.get("check"):
                return original(*args, **kwargs)
            self.assertEqual(service.journal.read().completion, "not_started")
            with ReviewEffectScopeTests.holder(self, task):
                return original(*args, **kwargs)

        with mock.patch.object(service.core, "complete", side_effect=contend) as called:
            first = service.execute()
        self.assertEqual(sum(not call.kwargs.get("check") for call in called.call_args_list), 1)
        self.assertEqual(first["blocking_code"], "database_busy", first)
        self.assertEqual(first["stages"], dict(registration="succeeded", commit="succeeded", completion="not_started"))
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)
        return task, service, first

    def test_manual_completion_settles_a_published_round_before_automatic_completion_starts(self):
        from task_governance_tool.prior_notice_admission import (
            RecordedCompletion, _finalization_effects_settled, _native_completion, _require_published_completion,
        )
        from task_governance_tool.storage import connect_initialized_readonly

        task, service, result = self._publication_before_completion_contention()
        retained = service.journal.read()
        self.assertFalse(_finalization_effects_settled(retained))
        manual = self.cli("task", "complete", task, "--verification-complete", "--review-complete",
                          "--completion-evidence-kind", "git_commit", "--completion-revision", result["commit_id"])
        self.assertEqual(manual["task"]["status"], "done")
        reopened = self.cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Run the next change")
        self.assertEqual(reopened["task"]["status"], "in_progress")
        with closing(connect_initialized_readonly(service.resolution.target, operation_local=True)) as con:
            cycle = _native_completion(con, retained.basis["project_id"], task, retained.basis["target_generation"])
            self.assertEqual(cycle[1], retained.basis["execution_id"])
            self.assertTrue(_finalization_effects_settled(retained, cycle))
            wrong_revision = replace(cycle[0], completion_evidence_revision="0" * 40)
            self.assertFalse(_finalization_effects_settled(retained, (wrong_revision, *cycle[1:])))
            self.assertFalse(_finalization_effects_settled(retained, (cycle[0], "tg_execution_" + "0" * 16, cycle[2])))
            self.assertEqual(RecordedCompletion(retained).core_facts(con), cycle)
        _require_published_completion(self.root, retained)
        self.assertEqual(service.journal.read(), retained)

    def test_unconfirmed_completion_dispatch_stays_pending_for_both_entry_points(self):
        from task_governance_tool import tasks

        task, service = self.ready()
        persist = tasks.persist_evidence_reference_locked

        def lose_outcome(*args, **kwargs):
            self.assertEqual(service.journal.read().completion, "dispatching")
            persist(*args, **kwargs)
            raise finalization.FinalizationError("completion_ack_unknown")

        with mock.patch.object(tasks, "persist_evidence_reference_locked", side_effect=lose_outcome) as dispatched:
            first = service.execute()
        dispatched.assert_called_once()
        self.assertEqual(first["stages"], dict(registration="succeeded", commit="succeeded", completion="dispatching"))
        self.assertEqual(first["blocking_code"], "completion_ack_unknown", first)
        pending = self.cli("task", "show", task)
        self.assertEqual((pending["task"]["status"], pending["completion_history"]["total"]), ("review_pending", 0))
        saved = service.journal.read()
        before = self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
        for options in (dict(guard=mock.Mock()), dict(resume_registered=True, guard=mock.Mock(),
                expected_resume_basis=finalization.resume_basis_digest(saved), authorize_unstarted_registration=mock.Mock())):
            with (mock.patch.object(service.core, "complete") as complete,
                  mock.patch.object(service.core, "register") as register,
                  mock.patch.object(finalization.git, "publish_candidate") as publish):
                unresolved = service.execute(**options)
            for writer in (complete, register, publish):
                writer.assert_not_called()
            self.assertEqual((unresolved["status"], unresolved["blocking_code"], unresolved["stages"], unresolved["commit_id"]),
                             ("attention_required", "reconciliation_required", first["stages"], first["commit_id"]), unresolved)
            self.assertEqual(service.journal.read(), saved)
            self.assertEqual((self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 0)

    def test_lost_native_completion_ack_recovers_without_another_write(self):
        from task_governance_tool.completion_history_repository import read_completion_cycle_for_target
        from task_governance_tool.prior_notice_admission import _finalization_effects_settled, RecordedCompletion
        from task_governance_tool.storage import connect_initialized_readonly

        task, service = self.ready()
        original = service.core.complete

        def lose_ack(*args, **kwargs):
            result = original(*args, **kwargs)
            if not kwargs.get("check"):
                raise finalization.FinalizationError("completion_ack_unknown")
            return result

        with mock.patch.object(service.core, "complete", side_effect=lose_ack) as dispatched:
            first = service.execute()
        self.assertEqual(sum(not call.kwargs.get("check") for call in dispatched.call_args_list), 1)
        self.assertEqual((first["task_status"], first["stages"]["completion"]), ("done", "dispatching"), first)
        done = self.cli("task", "show", task)
        record = service.journal.read()
        self.assertEqual((done["completion_history"]["total"], done["task"]["completion_evidence_revision"]),
                         (1, first["commit_id"]))
        self.assertEqual((done["task"]["ownership"]["state"], done["task"]["ownership"]["execution_id"],
                          done["task"]["ownership"]["generation"]),
                         ("none", record.basis["execution_id"], record.basis["ownership_generation"] + 1))
        with closing(connect_initialized_readonly(service.resolution.target, operation_local=True)) as connection:
            completion = read_completion_cycle_for_target(connection, project_id=record.basis["project_id"],
                task_id=task, target_generation=record.basis["target_generation"])
            self.assertFalse(_finalization_effects_settled(record))
            self.assertTrue(_finalization_effects_settled(record, completion))
            self.assertEqual(RecordedCompletion(record).core_facts(connection), completion)
        before = self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
        with (mock.patch.object(service.core, "complete") as complete,
              mock.patch.object(service.core, "register") as register,
              mock.patch.object(finalization.git, "publish_candidate") as publish):
            recovered = service.execute(guard=mock.Mock())
            repeated = service.execute(resume_registered=True, expected_resume_basis=finalization.resume_basis_digest(record))
        for writer in (complete, register, publish):
            writer.assert_not_called()
        for result in (recovered, repeated):
            self.assertEqual((result["status"], result["commit_id"], result["stages"]["completion"]),
                             ("completed", first["commit_id"], "succeeded"), result)
        self.assertEqual((self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)
        self.assertEqual(self.cli("task", "show", task)["completion_history"]["total"], 1)

    def test_changed_index_stops_without_recapture_or_publication(self):
        task, service = self.ready()
        (self.root / "source.py").write_text("value = 3\n")
        self.git("add", "source.py")
        before = self.git("rev-parse", "HEAD")
        result = service.execute()
        self.assertEqual(result["blocking_code"], "review_target_mismatch", result)
        self.assertEqual(result["stages"]["commit"], "not_started")
        self.assertEqual(self.git("rev-parse", "HEAD"), before)

    def test_failed_reviewer_registers_results_but_does_not_commit(self):
        task, service = self.ready()
        from tests.test_review_wait_service import TURN
        observations = tuple((self.review_environment(i)["CODEX_THREAD_ID"], TURN,
                              "failed" if i else "completed") for i in range(2))
        before = self.git("rev-parse", "HEAD")
        result = service.execute(guard=lambda observe: [observe(item) for item in observations])
        self.assertEqual(result["blocking_code"], "finalization_reviewer_failed", result)
        self.assertEqual(result["stages"]["registration"], "succeeded")
        self.assertEqual(result["stages"]["commit"], "not_started")
        for check in (True, False):
            _, recovered = self.finalize(task, check=check)
            self.assertEqual(recovered["blocking_code"], "finalization_reviewer_failed", recovered)
            self.assertEqual(recovered["reviewer_observations"], result["reviewer_observations"])
            self.assertEqual(recovered["stages"], result["stages"])
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.cli("task", "show", task)["task"]["status"], "review_pending")

    def pause_resume(self, task):
        self.cli("task", "edit", task, "--status", "paused", "--pause-reason", "Concurrent recovery fixture")
        self.cli("task", "edit", task, "--status", "in_progress")
        self.cli("task", "edit", task, "--status", "review_pending")

    def add_low(self, task):
        receipt_id = self.cli("task", "show", task)["review_evidence"]["current_receipts"][0]["review_receipt_id"]
        return self.cli("review", "finding", "add", task, "--receipt-id", receipt_id,
                        "--severity", "low", "--summary", "source.py:1 Late reviewer observation")["finding"]

    def test_same_parent_reacquisition_before_registration_rejects_retained_basis(self):
        task, service = self.ready()
        before = self.git("rev-parse", "HEAD")
        original = service.core.register
        def race(*args, **kwargs):
            self.pause_resume(task)
            return original(*args, **kwargs)
        with mock.patch.object(service.core, "register", side_effect=race):
            result = service.execute()
        self.assertEqual(result["blocking_code"], "task_ownership_changed", result)
        state = self.cli("task", "show", task)
        self.assertEqual(state["review_evidence"]["counts"]["receipts_current_generation"], 0)
        self.assertEqual(state["task"]["status"], "review_pending")
        self.assertEqual(self.git("rev-parse", "HEAD"), before)

    def test_same_parent_reacquisition_before_completion_preserves_commit_but_not_done(self):
        task, service = self.ready()
        original = service.core.complete
        def race(*args, **kwargs):
            if not kwargs.get("check"):
                self.pause_resume(task)
            return original(*args, **kwargs)
        with mock.patch.object(service.core, "complete", side_effect=race):
            result = service.execute()
        self.assertEqual(result["blocking_code"], "task_ownership_changed", result)
        self.assertEqual(result["stages"]["commit"], "succeeded", result)
        self.assertEqual(self.cli("task", "show", task)["task"]["status"], "review_pending")
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), result["commit_id"])

    def test_new_low_after_candidate_blocks_publication(self):
        task, service = self.ready()
        before = self.git("rev-parse", "HEAD")
        original = finalization.git.create_candidate
        def race(*args, **kwargs):
            candidate = original(*args, **kwargs)
            self.add_low(task)
            return candidate
        with mock.patch.object(finalization.git, "create_candidate", side_effect=race):
            result = service.execute()
        self.assertEqual(result["blocking_code"], "finalization_findings_require_judgment", result)
        self.assertEqual(result["stages"]["commit"], "not_started")
        self.assertEqual(self.git("rev-parse", "HEAD"), before)

    def test_native_continuation_interrupted_after_its_fence_blocks_git_intent(self):
        from contextlib import closing

        from task_governance_tool import review_handoff_continuation as continuation
        from task_governance_tool.review_continuation_repository import read_target_continuations
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from task_governance_tool.storage import connect_initialized_readonly

        task, service = self.ready()
        before = self.git("rev-parse", "HEAD")
        paths = service.resolution.paths
        transition = TransitionRepository(paths.review_continuation_store(
            service.caller.require(), task, service.generation))
        publication = finalization.git.publish_candidate

        def interrupt_after_fence(original_before_commit):
            record = service.journal.read()
            selection = encode({"version": 1, "reviewers": [{"session_id": record.originals[0][0],
                "action": "reassess", "prior_receipt_id": record.receipt_ids[0], "reason": "Reassess the saved judgment"}]})
            args = SimpleNamespace(task_id=task, target_generation=service.generation,
                                   directory="reviews/interrupted-fence", records_only=False)
            with mock.patch.object(continuation.core, "admit", side_effect=KeyboardInterrupt) as interrupted:
                with self.assertRaises(KeyboardInterrupt):
                    continuation.continue_reviews(self.root, args, selection, caller=service.caller)
            interrupted.assert_called_once()
            self.assertEqual(transition.read()[-1].phase, "fenced")
            self.assertEqual(service.journal.read(), record)
            with closing(connect_initialized_readonly(service.resolution.target, operation_local=True)) as connection:
                self.assertFalse(read_target_continuations(connection, project_id=record.basis["project_id"],
                    task_id=task, target_generation=service.generation))
            original_before_commit()

        def race(repo, *, before_commit, **binding):
            return publication(repo, before_commit=lambda: interrupt_after_fence(before_commit),
                               **binding)

        with mock.patch.object(finalization.git, "publish_candidate", side_effect=race):
            result = service.execute()
        self.assertEqual(result["blocking_code"], "review_continuation_conflict", result)
        self.assertEqual((service.journal.read().commit, service.journal.read().completion), ("not_started", "not_started"))
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        state = self.cli("task", "show", task)
        self.assertEqual(len(state["review_evidence"]["current_receipts"]), 2)
        self.assertNotEqual(state["task"]["status"], "done")

    def test_dispatch_checks_originals_in_git_without_holding_the_task_fence(self):
        from task_governance_tool.review_effect_scope import task_effect_is_held

        task, service = self.ready()
        base = self.git("rev-parse", "HEAD").strip().decode("ascii")
        observe = service._observe_dispatch_inputs
        run = subprocess.run
        events = []

        def observed(record, **options):
            if not options.get("require_originals"):
                return observe(record, **options)
            stage = record.commit
            written = False

            def during_check(arguments, *args, **kwargs):
                nonlocal written
                if "check-ignore" in arguments:
                    self.assertFalse(task_effect_is_held())
                    if not written:
                        written = True
                        priority = "high" if stage == "not_started" else "low"
                        changed = self.cli("task", "edit", task, "--priority", priority)
                        events.append((stage, changed["changed_fields"], changed["task"]["priority"]))
                return run(arguments, *args, **kwargs)

            with mock.patch.object(subprocess, "run", side_effect=during_check):
                return observe(record, **options)

        with mock.patch.object(service, "_observe_dispatch_inputs", side_effect=observed):
            report = service.execute()
        self.assertEqual(events, [("not_started", ["priority"], "high"), ("succeeded", ["priority"], "low")], report)
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(set(report["stages"].values()), {"succeeded"})
        self.assertEqual(self.git("rev-list", "--count", base + "..HEAD").strip(), b"1")
        state = self.cli("task", "show", task, "--audit")
        self.assertEqual((state["task"]["status"], state["completion_history"]["total"]), ("done", 1))
        self.assertEqual(len(report["registered_receipt_ids"]), 2)

    def rewrite_fixture_input(self, path, changed):
        before = path.stat()
        original = path.read_bytes()
        self.assertEqual(before.st_nlink, 1)
        self.assertNotEqual(changed, original)
        self.assertEqual(len(changed), len(original))
        with path.open("r+b") as stream:
            stream.write(changed)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        self.assertTrue(os.path.samestat(before, after))
        self.assertEqual((after.st_size, after.st_mtime_ns), (before.st_size, before.st_mtime_ns))
        self.assertEqual(path.read_bytes(), changed)

    def assert_changed_original_refuses_dispatch(self, commit_stage, *, mapped=False):
        task, service = self.ready()
        base = self.git("rev-parse", "HEAD").strip().decode("ascii")
        observe = service._observe_dispatch_inputs
        changes = []

        def observed(record, **options):
            inputs = observe(record, **options)
            if options.get("require_originals") and record.commit == commit_stage and not changes:
                path = self.root / record.result_paths[0]
                original = path.read_bytes()
                updated = original.replace(b"reviewer-0", b"reviewer-x")
                if mapped:
                    import mmap
                    from task_governance_tool.physical_read_guards import observe_path_identity

                    before = observe_path_identity(path)
                    with path.open("r+b") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_WRITE) as view:
                        view[:] = updated
                        view.flush()
                    self.assertNotEqual(original, updated)
                    self.assertEqual(path.read_bytes(), updated)
                    self.assertEqual(observe_path_identity(path), before)
                else:
                    self.rewrite_fixture_input(path, updated)
                changes.append(record.commit)
            return inputs

        with mock.patch.object(service, "_observe_dispatch_inputs", side_effect=observed):
            report = service.execute()
        self.assertEqual(changes, [commit_stage], report)
        self.assertEqual(report["blocking_code"], "handoff_file_changed", report)
        self.assertEqual(report["stages"], dict(registration="succeeded", commit=commit_stage, completion="not_started"))
        self.assertEqual(len(report["registered_receipt_ids"]), 2)
        record = service.journal.read()
        self.assertEqual((record.commit, record.completion), (commit_stage, "not_started"))
        count = b"1" if commit_stage == "succeeded" else b"0"
        self.assertEqual(self.git("rev-list", "--count", base + "..HEAD").strip(), count)
        state = self.cli("task", "show", task, "--audit")
        self.assertEqual((state["task"]["status"], state["completion_history"]["total"]), ("review_pending", 0))

    def test_same_file_original_change_refuses_git_intent(self):
        self.assert_changed_original_refuses_dispatch("not_started")

    def test_same_file_original_change_refuses_completion_intent(self):
        self.assert_changed_original_refuses_dispatch("succeeded")

    @unittest.skipUnless(os.name == "nt", "requires Windows mapped-write observation")
    def test_mapped_original_change_refuses_git_intent(self):
        self.assert_changed_original_refuses_dispatch("not_started", mapped=True)

    @unittest.skipUnless(os.name == "nt", "requires Windows mapped-write observation")
    def test_mapped_original_change_refuses_completion_intent(self):
        self.assert_changed_original_refuses_dispatch("succeeded", mapped=True)

    def test_available_reports_without_the_selected_material_cannot_authorize_a_git_intent(self):
        task, service = self.ready()
        base = self.git("rev-parse", "HEAD")
        observe = service._observe_dispatch_inputs
        projected = service._originals(service.journal.read())
        self.assertTrue(all(item["status"] == "available" for item in projected))

        def observed(record, **options):
            if not options.get("require_originals"):
                return observe(record, **options)
            with mock.patch.object(service, "_originals", return_value=projected):
                return observe(record, **options)

        with mock.patch.object(service, "_observe_dispatch_inputs", side_effect=observed):
            report = service.execute()
        self.assertEqual(report["blocking_code"], "finalization_originals_unavailable", report)
        self.assertEqual(report["stages"], dict(registration="succeeded", commit="not_started", completion="not_started"))
        self.assertEqual(self.git("rev-parse", "HEAD"), base)
        self.assertEqual(self.cli("task", "show", task, "--audit")["completion_history"]["total"], 0)

    def test_runner_observation_detects_in_place_plan_and_deployment_changes(self):
        from task_governance_tool import __version__
        from task_governance_tool.self_status import inspect_local_package
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.verification_runner_plan import (
            PLAN_RELATIVE_PATH, RunnerPlanMismatch, capture_verification_runner_plan,
        )
        from task_governance_tool.verification_runner_selection import observe_runner_selection_inputs

        package = self.install.skill_root
        resolution = resolve_project_state(skill_root=package, repo=self.root, operation_local=True)
        self.assertIsNone(resolution.error_code, resolution.error_code)
        self.assertEqual(resolution.binding, "matching")
        self.assertIsNotNone(resolution.target)
        self.assertEqual(resolution.target.skill_root, package)
        plan = package / PLAN_RELATIVE_PATH
        plan.parent.mkdir(exist_ok=True)
        plan.write_bytes(b'{"version":2,"entries":[]}\n')
        ignore = plan.parent / ".gitignore"
        ignore.write_text(f"/{plan.name}\n", encoding="ascii")
        for path in (plan, package / "SKILL.md"):
            with self.subTest(input=path.name):
                original = path.read_bytes()
                observed = observe_runner_selection_inputs(resolution.target)
                self.assertTrue(observed())
                self.rewrite_fixture_input(path, bytes((original[0] ^ 1,)) + original[1:])
                self.assertFalse(observed())
                path.write_bytes(original)

        observed = observe_runner_selection_inputs(resolution.target)
        self.assertTrue(observed())
        self.assertIsNotNone(capture_verification_runner_plan(self.root, package))
        ignore.write_bytes(b"/other-plan.json\n")
        with self.assertRaises(RunnerPlanMismatch):
            capture_verification_runner_plan(self.root, package)
        self.assertFalse(observed())
        self.assertEqual(inspect_local_package(package, installed_version=__version__).status, "clean")

        observed = observe_runner_selection_inputs(resolution.target)
        self.assertTrue(observed())
        (package / "scripts/task_governance_tool/extra_fixture.py").write_bytes(b"fixture = True\n")
        self.assertEqual(inspect_local_package(package, installed_version=__version__).status, "modified")
        self.assertFalse(observed())

    def _assert_candidate_does_not_cover_changed_task_basis(self, change):
        self.committed_fixture()
        task = self.cli("task", "add", "--title", "Contract-bound candidate race", "--review-tier", "2",
            "--status", "in_progress", "--verification", "Focused isolated verification",
            "--contract-scope", "Initial explicit scope",
            "--contract-acceptance", "Initial explicit acceptance")["task"]["task_id"]
        self.cli("task", "edit", task, "--status", "review_pending")
        _, context = self.prepare_task(task)
        for index in range(2):
            self.save(context, index)
        service = self.service(task)
        before = self.git("rev-parse", "HEAD")
        original = finalization.git.create_candidate
        def race(*args, **kwargs):
            candidate = original(*args, **kwargs)
            change(task)
            return candidate
        with mock.patch.object(finalization.git, "create_candidate", side_effect=race), \
                mock.patch.object(finalization.git, "publish_candidate") as publish:
            report = service.execute()
        publish.assert_not_called()
        self.assertEqual(report["blocking_code"], "review_target_mismatch", report)
        self.assertEqual(report["stages"]["commit"], "not_started")
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertNotEqual(self.cli("task", "show", task)["task"]["status"], "done")

    def test_contract_change_after_validated_candidate_blocks_publication(self):
        self._assert_candidate_does_not_cover_changed_task_basis(lambda task: self.cli(
            "task", "edit", task, "--contract-scope", "Explicitly changed scope",
            "--contract-acceptance", "Updated acceptance", "--contract-change-reason", "Isolated race fixture",
            "--contract-authority-ref", f"user_instruction:{task}:2"))

    def test_target_change_after_validated_candidate_blocks_publication(self):
        self._assert_candidate_does_not_cover_changed_task_basis(lambda task: self.cli(
            "review", "target", "set", task, "--kind", "git_snapshot"))

    def test_new_low_after_native_preflight_blocks_locked_completion_and_manual_path_still_allows_it(self):
        from task_governance_tool import tasks
        task, service = self.ready()
        original = tasks.lock_and_reread_edit_owner

        def race(*args, **kwargs):
            # Use the public handler under the existing Task lease. A second
            # process would be refused before reaching the native recheck.
            context = service.core.context("review.finding.add", task_id=task,
                receipt_id=service.journal.read().receipt_ids[0], severity="low",
                summary="source.py:1 Late reviewer observation")
            added = finalization.cli.handle_review_command(context)
            self.assertTrue(added.ok, added.errors)
            return original(*args, **kwargs)

        with mock.patch.object(tasks, "lock_and_reread_edit_owner", side_effect=race) as inject:
            result = service.execute()
        inject.assert_called_once()
        self.assertEqual(result["blocking_code"], "finalization_findings_require_judgment", result)
        self.assertEqual(result["stages"]["commit"], "succeeded")
        self.assertEqual(result["task_status"], "review_pending")
        self.assertEqual(result["reviews"]["counts"]["open_low"], 1)
        manual = self.cli("task", "complete", task, "--verification-complete", "--review-complete",
                          "--completion-evidence-kind", "git_commit", "--completion-revision", result["commit_id"])
        self.assertEqual(manual["task"]["status"], "done")

    def test_reviewer_becomes_unavailable_before_publication_stays_blocked_on_retry(self):
        from tests.test_review_wait_service import TURN
        task, service = self.ready()
        observations = [(self.review_environment(i)["CODEX_THREAD_ID"], TURN, "completed") for i in range(2)]
        before = self.git("rev-parse", "HEAD")
        original = finalization.git.create_candidate
        def race(*args, **kwargs):
            candidate = original(*args, **kwargs)
            observations[1] = (*observations[1][:2], "unknown")
            return candidate
        with mock.patch.object(finalization.git, "create_candidate", side_effect=race):
            result = service.execute(guard=lambda observe: [observe(item) for item in observations])
        self.assertEqual(result["blocking_code"], "finalization_reviewer_unknown", result)
        _, recovered = self.finalize(task)
        self.assertEqual(recovered["blocking_code"], "finalization_reviewer_unknown", recovered)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)

    def wait_fixture(self, task, service, *, probe_class=None):
        from tests.test_review_wait_direct import DirectHost, ORIGINAL
        from tests.test_review_wait_service import NOW, TURN
        from task_governance_tool.review_wait_runtime.review_wait_basis import parse_basis
        from task_governance_tool.review_wait_runtime.review_wait_controller import ReviewWaitController, Reviewer
        from task_governance_tool.review_wait_runtime.review_wait_repository import ReviewWaitRepository
        from task_governance_tool.review_wait_runtime.review_wait_runtime import reservation
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.review_wait_runtime.managed_direct import ManagedDirectProbe
        basis = service.journal.read().basis
        parent = basis["parent_thread_id"]
        binding = parse_basis(json.dumps({"ok": True, "status": "review_wait_basis", "basis": basis}).encode(),
                              wait_id="fixture-wait", task_id=task, parent_thread_id=parent)
        reviewers = tuple(Reviewer(self.review_environment(i)["CODEX_THREAD_ID"], TURN) for i in range(2))
        host = DirectHost()
        host.parent_thread_id, host.reviewer_ids = parent, tuple(r.reviewer_id for r in reviewers)
        host.value = replace(host.value, parent_thread_id=parent)
        host.parent = ChildTurn(parent, ORIGINAL, "inProgress", "active")
        host.read_child = lambda child: ChildTurn(child, TURN, "completed", "idle")
        path = self.root / "reviews/wait.sqlite"
        ReviewWaitRepository.create(path, ReviewWaitController(binding, reviewers, reservation(host.value)))
        def current():
            if service.core.read(task)["task"]["status"] == "done":
                raise ValueError("owner released")
            return binding
        direct = (probe_class or ManagedDirectProbe)(path, current, lambda metadata: host, lambda: NOW,
                                    dispatch_path=lambda parent: self.root / "reviews/dispatch.sqlite",
                                    cycle_seconds=0.01, join_seconds=5, finalization_factory=lambda controller: service)
        self.addCleanup(direct.close)
        return direct, host, parent

    def worker_guard_race(self, change):
        from tests.test_review_wait_direct import ORIGINAL
        from tests.test_review_wait_service import NOW, TURN, OTHER
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.review_wait_runtime.managed_direct import ManagedDirectProbe
        class BoundaryProbe(ManagedDirectProbe):
            def _before_send(self, host, *args):
                host.finalizing = True
                return super()._before_send(host, *args)

            def _idle_and_ended(self, host, *args, **kwargs):
                host.in_finalization_guard = getattr(host, "finalizing", False)
                try:
                    return super()._idle_and_ended(host, *args, **kwargs)
                finally:
                    host.in_finalization_guard = False
        task, service = self.ready()
        before = self.git("rev-parse", "HEAD")
        direct, host, parent = self.wait_fixture(task, service, probe_class=BoundaryProbe)
        def child(child_id):
            if getattr(host, "in_finalization_guard", False):
                if change == "partial" and getattr(host, "injected", False):
                    retained = service.journal.read()
                    self.assertEqual(retained.reviewer_blocker, "finalization_reviewer_failed")
                    self.assertIn((host.reviewer_ids[0], TURN, "failed"), retained.reviewer_observations)
                    raise ValueError("private second child read failure")
                # Inject at the first actual finalization guard, independent of
                # any preflight or removed duplicate-observer call count.
                if not getattr(host, "injected", False):
                    host.injected = True
                    if change == "turn":
                        return ChildTurn(child_id, OTHER, "completed", "idle")
                    if change == "unavailable":
                        raise ValueError("private read failure")
                    if change in {"failed", "interrupted"}:
                        return ChildTurn(child_id, TURN, change, "idle")
                    if change == "partial":
                        return ChildTurn(child_id, TURN, "failed", "idle")
                    if change == "active":
                        return ChildTurn(child_id, TURN, "completed", "active")
                    if change == "expired":
                        direct.clock = lambda: NOW + timedelta(hours=1)
                    if change == "parent":
                        host.parent = ChildTurn(parent, OTHER, "completed", "idle")
                    if change == "parent_unavailable":
                        host.read_parent = mock.Mock(side_effect=ValueError("private parent failure"))
                    if change == "cancel":
                        direct._stop.set()
            return ChildTurn(child_id, TURN, "completed", "idle")
        host.read_child = child
        reports = []
        host.set_finalization_result = lambda probe, result: reports.append(result)
        host.observe_receipt = lambda probe, old, **kwargs: None
        result = direct.handle("direct_delete_start", {}, {"threadId": parent, "turnId": ORIGINAL})
        self.assertTrue(result["ok"], result)
        host.parent = ChildTurn(parent, ORIGINAL, "completed", "idle")
        deadline = time.monotonic() + 30
        while not reports and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(reports), 1, direct.repository.read())
        direct.close()
        report = reports[0]
        if change == "parent":
            self.assertEqual(report["status"], "completed", report)
            self.assertEqual(service.core.read(task)["task"]["status"], "done")
            return
        self.assertEqual(report["stages"]["commit"], "not_started", report)
        self.assertEqual(report["stages"]["completion"], "not_started", report)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.cli("task", "show", task)["task"]["status"], "review_pending")
        if change in {"parent", "parent_unavailable", "cancel", "expired"}:
            self.assertIsNone(report["reviewer_blocking_code"], report)
            self.assertEqual(report["stages"]["registration"], "not_started")
            _, checked = self.finalize(task, check=True)
            self.assertIsNone(checked["reviewer_blocking_code"], checked)
            _, recovered = self.finalize(task)
            self.assertEqual(recovered["status"], "completed", recovered)
        else:
            expected = "finalization_reviewer_" + ("failed" if change in {"failed", "interrupted", "partial"} else "unknown")
            self.assertEqual(report["reviewer_blocking_code"], expected, report)
            for check in (True, False):
                _, recovered = self.finalize(task, check=check)
                self.assertEqual(recovered["blocking_code"], expected, recovered)
                self.assertEqual(recovered["reviewer_observations"], report["reviewer_observations"])
                self.assertEqual(recovered["stages"]["commit"], "not_started")
                self.assertEqual(recovered["stages"]["completion"], "not_started")
                # Read-only recovery preserves every stage. An explicit retry
                # may register valid originals, but cannot commit or complete.
                self.assertEqual(recovered["stages"]["registration"],
                                 report["stages"]["registration"] if check else "succeeded")
            self.assertEqual(self.git("rev-parse", "HEAD"), before)

    def test_worker_guard_changed_turn_is_retained_across_cli_retry(self):
        self.worker_guard_race("turn")

    def test_worker_guard_unavailable_reviewer_is_retained_across_cli_retry(self):
        self.worker_guard_race("unavailable")

    def test_worker_guard_failed_reviewer_is_retained_across_cli_retry(self):
        self.worker_guard_race("failed")

    def test_worker_guard_interrupted_reviewer_is_retained_across_cli_retry(self):
        self.worker_guard_race("interrupted")

    def test_worker_guard_new_idle_parent_turn_allows_bound_finalization(self):
        self.worker_guard_race("parent")

    def test_worker_guard_parent_unavailable_does_not_latch_reviewer_failure(self):
        self.worker_guard_race("parent_unavailable")

    def test_worker_guard_cancellation_does_not_latch_reviewer_failure(self):
        self.worker_guard_race("cancel")

    def test_worker_guard_expiry_does_not_latch_reviewer_failure(self):
        self.worker_guard_race("expired")

    def test_worker_guard_active_completed_child_does_not_qualify_as_ended(self):
        self.worker_guard_race("active")

    def test_worker_guard_retains_first_failure_before_second_child_read_fails(self):
        self.worker_guard_race("partial")

    def test_worker_reads_each_child_once_until_bound_judgments_qualify(self):
        from tests.test_review_wait_direct import ORIGINAL, NEW_TURN
        from tests.test_review_wait_service import TURN
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.review_wait_runtime.managed_direct import ManagedDirectProbe
        boundaries = []
        class BoundaryProbe(ManagedDirectProbe):
            def _before_send(self, host, *args):
                host.finalizing = True
                return super()._before_send(host, *args)

            def _idle_and_ended(self, host, *args, **kwargs):
                if not getattr(host, "finalizing", False):
                    return super()._idle_and_ended(host, *args, **kwargs)
                record = service.journal.read()
                boundary = {"stages": (record.registration, record.commit, record.completion), "reads": []}
                boundaries.append(boundary)
                host.boundary = boundary
                if len(boundaries) == 1:
                    host.parent = ChildTurn(parent, ORIGINAL, "inProgress", "active")
                try:
                    return super()._idle_and_ended(host, *args, **kwargs)
                finally:
                    host.boundary = None
                    if len(boundaries) == 1:
                        host.parent = ChildTurn(parent, ORIGINAL, "completed", "idle")
        task, service = self.ready()
        direct, host, parent = self.wait_fixture(task, service, probe_class=BoundaryProbe)
        def child(child_id):
            if getattr(host, "finalizing", False):
                self.assertIsNotNone(host.boundary, "Child read outside the effect guard")
                host.boundary["reads"].append(child_id)
            return ChildTurn(child_id, TURN, "completed", "idle")
        host.read_child = child
        reports = []
        host.set_finalization_result = lambda probe, result: reports.append(result)
        host.observe_receipt = lambda *args, **kwargs: NEW_TURN
        self.assertTrue(direct.handle("direct_delete_start", {}, {"threadId": parent, "turnId": ORIGINAL})["ok"])
        host.parent = ChildTurn(parent, ORIGINAL, "completed", "idle")
        # set_finalization_result runs before the final notification guards.
        # Closing on that report races receipt observation with cancellation.
        direct._worker.join(30)
        self.assertFalse(direct._worker.is_alive(), direct.repository.read())
        self.assertEqual(direct.repository.read().acknowledged_turn, NEW_TURN)
        direct.close()
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["status"], "completed", reports)
        registered = reports[0]["registered_receipt_ids"]
        self.assertEqual(len(registered), 2)
        self.assertEqual(len(set(registered)), 2)
        evidence = reports[0]["reviews"]
        self.assertTrue(evidence["gate"]["satisfied"])
        self.assertEqual(evidence["gate"]["qualifying_independent_passes"], 2)
        self.assertEqual(len(evidence["current_receipts"]), 2)
        self.assertEqual({row["review_receipt_id"]: row["verdict"] for row in evidence["current_receipts"]},
                         {receipt_id: "pass" for receipt_id in registered})
        self.assertTrue(boundaries)
        self.assertEqual(boundaries[0]["stages"], boundaries[1]["stages"])
        for boundary in boundaries:
            # This fixture changes no judgment/basis after registering its two
            # exact PASS results. Later effects reuse them without child reads;
            # the parent/deadline guards and all stage boundaries still run.
            expected_reads = [] if boundary["stages"][0] == "succeeded" else list(host.reviewer_ids)
            self.assertEqual(boundary["reads"], expected_reads, boundary)
        stages = {boundary["stages"] for boundary in boundaries}
        for stage in (("dispatching", "not_started", "not_started"),
                      ("succeeded", "dispatching", "not_started"),
                      ("succeeded", "succeeded", "dispatching")):
            self.assertIn(stage, stages)

    def test_capacity_failure_after_confirmed_commit_and_done_preserves_success_without_replay(self):
        from tests.test_review_wait_direct import ORIGINAL
        from task_governance_tool.review_wait_runtime.review_wait_host import (
            ChildTurn, HostAdapterError, annotate_read_failure)
        task, service = self.ready()
        direct, host, parent = self.wait_fixture(task, service)
        reports, reads = [], []
        host.set_finalization_result = lambda probe, result: reports.append(result)
        def unavailable(*args, **kwargs):
            reads.append(1)
            raise annotate_read_failure(HostAdapterError("host_call_failed",
                boundary_reason="host_response_frame_limit", operation="read_thread",
                termination="confirmed"), "notification_receipt", 1)
        host.observe_receipt = unavailable
        self.assertTrue(direct.handle("direct_delete_start", {}, {"threadId":parent, "turnId":ORIGINAL})["ok"])
        host.parent = ChildTurn(parent, ORIGINAL, "completed", "idle")
        direct._worker.join(30)
        self.assertFalse(direct._worker.is_alive())
        self.assertEqual(len(reads), 1)  # No identical oversized-read loop.
        self.assertEqual(len(host.sends), 1)
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["task_status"], "done")
        self.assertEqual(reports[0]["stages"], {
            "registration":"succeeded", "commit":"succeeded", "completion":"succeeded"})
        commit = reports[0]["commit_id"]
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), commit)
        self.assertEqual(self.cli("task", "show", task)["task"]["status"], "done")
        self.assertEqual(direct.repository.read().status, "accepted")
        self.assertIsNone(direct.repository.read().acknowledged_turn)
        self.assertEqual(direct.read_diagnostic["read_failure"]["purpose"], "notification_receipt")
        self.assertEqual(direct.read_diagnostic["host_failure"]["termination"], "confirmed")
        self.assertEqual(service.execute(check=True)["task_status"], "done")
        self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), commit)
        self.assertEqual(len(host.sends), 1)

    def scheduled_handoff(self, status):
        from tests.test_review_wait_direct import ORIGINAL, NEW_TURN
        from tests.test_review_wait_service import TURN, OTHER
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        task, service = self.ready()
        direct, host, parent = self.wait_fixture(task, service)
        before = self.git("rev-parse", "HEAD")
        observed = []
        def child(child_id):
            observed.append(child_id)
            if child_id == host.reviewer_ids[0]:
                if status == "unavailable":
                    raise ValueError("private child read failure")
                return ChildTurn(child_id, OTHER if status == "changed" else TURN,
                                 "completed" if status == "changed" else status, "idle")
            return ChildTurn(child_id, TURN, "completed", "idle")
        host.read_child = child
        host.read_parent = lambda: ChildTurn(parent, NEW_TURN if observed else ORIGINAL, "inProgress", "active")
        host.set_finalization_result = lambda *args: self.fail("A busy parent must defer dispatch")
        host.observe_receipt = lambda *args, **kwargs: None
        started = direct.handle("direct_delete_start", {}, {"threadId": parent, "turnId": ORIGINAL})
        self.assertTrue(started["ok"], started)
        if status in {"completed", "failed", "interrupted"}:
            deadline = time.monotonic() + 20
            while len(service.journal.read().reviewer_observations) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(service.journal.read().reviewer_observations), 2)
            self.assertTrue(direct._worker.is_alive())
            self.assertEqual(direct.repository.read().status, "waiting")
            self.assertEqual(direct.repository.read().timer_phase, "active")
            direct.close()  # Explicit EOF, not a later parent turn, stops it.
        else:
            direct._worker.join(20)
        self.assertFalse(direct._worker.is_alive())
        self.assertTrue(observed)
        self.assertEqual(host.sends, [])
        self.assertEqual(direct.repository.read().timer_phase, "paused")
        expected = (None if status == "completed" else "finalization_reviewer_" +
                    ("failed" if status in {"failed", "interrupted"} else "unknown"))
        record = service.journal.read()
        self.assertEqual(record.reviewer_blocker, expected)
        self.assertTrue(record.reviewer_observations)
        for check in (True, False):
            _, result = self.finalize(task, check=check)
            if expected:
                self.assertEqual(result["blocking_code"], expected, result)
                self.assertEqual(result["stages"]["commit"], "not_started")
                self.assertEqual(result["stages"]["completion"], "not_started")
                self.assertEqual(self.git("rev-parse", "HEAD"), before)
            elif not check:
                self.assertEqual(result["status"], "completed", result)

    def test_scheduled_handoff_preserves_failed_reviewer_before_dispatch(self):
        self.scheduled_handoff("failed")

    def test_scheduled_handoff_preserves_interrupted_reviewer_before_dispatch(self):
        self.scheduled_handoff("interrupted")

    def test_wait_read_failure_is_retained_before_dispatch(self):
        self.scheduled_handoff("unavailable")

    def test_wait_changed_turn_is_retained_before_dispatch(self):
        self.scheduled_handoff("changed")

    def test_healthy_scheduled_handoff_does_not_create_reviewer_failure(self):
        self.scheduled_handoff("completed")

    def preparation_failure_recovery(self, status):
        from tests.test_review_wait_direct import DirectHost, ORIGINAL, NEW_TURN
        from tests.test_review_wait_service import NOW, TURN
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
        from task_governance_tool.review_wait_runtime.review_wait_basis import parse_basis
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        task, service = self.ready()
        before = self.git("rev-parse", "HEAD")
        basis = service.journal.read().basis
        parent = basis["parent_thread_id"]
        reviewers = tuple(self.review_environment(i)["CODEX_THREAD_ID"] for i in range(2))
        effects, reads = [], []
        class Host(DirectHost):
            def read_child(self, child):
                reads.append(child)
                if len(reads) <= len(reviewers):
                    return ChildTurn(child, TURN, "inProgress", "active")
                self.parent = ChildTurn(parent, NEW_TURN, "inProgress", "active")
                if child == reviewers[0]:
                    if status == "unavailable":
                        raise ValueError("private preparation failure")
                    return ChildTurn(child, TURN, status, "idle")
                return ChildTurn(child, TURN, "completed", "idle")

            def create_heartbeat(self, rule):
                effects.append("create")
                self.automation_id = "preparation-race"
                self.value = replace(self.value, id=self.automation_id, rule=rule,
                                     timezone_source="host_node_intl")
                return self.automation_id

            def verify_created(self, rule, *, recovery=False):
                return self.value

            def delete_heartbeat(self, before, *, cleanup=False):
                effects.append("delete")
                return super().delete_heartbeat(before)
        host = Host()
        host.parent_thread_id, host.reviewer_ids = parent, reviewers
        host.value = replace(host.value, parent_thread_id=parent)
        host.parent = ChildTurn(parent, ORIGINAL, "inProgress", "active")
        def reader(repo, task_id, parent_id, wait, **kwargs):
            return lambda: parse_basis(json.dumps({"ok": True, "status": "review_wait_basis", "basis": basis}).encode(),
                wait_id=wait, task_id=task_id, parent_thread_id=parent_id)
        session = ProjectReviewWaitSession(ProjectConfig(self.root, self.root / "server.mjs", self.root, "UTC"),
            managed_host_factory=lambda **kwargs: host, basis_factory=reader, clock=lambda: NOW)
        self.addCleanup(session.close)
        session._enabled = lambda: True
        session._location = lambda **kwargs: service.resolution.paths
        session._finalizer = lambda binding: service
        result = session.handle("wait", {"task_id": task, "reviewer_ids": list(reviewers)},
                                {"threadId": parent, "turnId": ORIGINAL})
        self.assertFalse(result["ok"], result)
        self.assertEqual(effects, ["create", "delete"])
        self.assertTrue(all(item.direct is None or item.direct._worker is None for item in session.sessions.values()))
        blocker = "finalization_reviewer_" + ("unknown" if status == "unavailable" else "failed")
        self.assertEqual(service.journal.read().reviewer_blocker, blocker)
        for check in (True, False):
            _, report = self.finalize(task, check=check)
            self.assertEqual(report["blocking_code"], blocker, report)
            self.assertEqual(report["stages"]["commit"], "not_started")
            self.assertEqual(report["stages"]["completion"], "not_started")
        self.assertEqual(report["stages"]["registration"], "succeeded")
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        self.assertEqual(self.cli("task", "show", task)["task"]["status"], "review_pending")

    def test_preparation_failed_reviewer_blocks_retained_cli_finalize(self):
        self.preparation_failure_recovery("failed")

    def test_preparation_unavailable_reviewer_blocks_retained_cli_finalize(self):
        self.preparation_failure_recovery("unavailable")

    def test_wait_worker_finishes_before_same_parent_notification_and_receipt(self):
        from tests.test_review_wait_direct import ORIGINAL, NEW_TURN
        from tests.test_review_wait_host import read_result, AUTOMATION, OTHER
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.review_wait_runtime.managed_host import ManagedHost
        task, service = self.ready()
        direct, host, parent = self.wait_fixture(task, service)
        deferred = threading.Event()
        receipt_recorded = threading.Event()
        parent_ready = direct._parent_ready
        def observe_parent(*args, **kwargs):
            ready = parent_ready(*args, **kwargs)
            if not ready and direct._finalization_prepared:
                deferred.set()
            return ready
        direct._parent_ready = observe_parent
        wire = ManagedHost(metadata={"threadId": parent, "turnId": ORIGINAL}, task_id=task,
            automation_id=AUTOMATION, codex_home=self.root, confirmed_timezone="UTC", timezone_source="host_os",
            reviewer_ids=list(host.reviewer_ids), command=["offline-peer"])
        reports = []
        def report(probe, result):
            self.assertTrue(host.deleted)
            self.assertEqual(result["status"], "completed", result)
            self.assertEqual(service.core.read(task)["task"]["status"], "done")
            reports.append(result)
            wire.set_finalization_result(probe, result)
            # B becomes busy after A completes but before A's single send.
            if len(reports) == 1:
                host.parent = ChildTurn(parent, OTHER, "inProgress", "active")
            payload = json.loads(wire._direct_prompt(probe).splitlines()[2])
            self.assertEqual({key: item for key, item in payload.items() if key != "delivery"}, result)
        host.set_finalization_result = report
        host.on_send = lambda probe: setattr(host, "parent", ChildTurn(parent, NEW_TURN, "inProgress", "active"))
        def observe(probe, old, **kwargs):
            if probe not in host.sends:
                return None
            value = read_result()
            value["thread"].update(id=parent, status={"type": "active"})
            envelope = ("<codex_delegation>\n  <source_thread_id>" + parent + "</source_thread_id>\n  <input>"
                        + wire._direct_prompt(probe) + "</input>\n</codex_delegation>")
            raw = envelope.encode("utf-16-le")
            output = {"text": raw[:40000].decode("utf-16-le", errors="surrogatepass"), "truncated": len(raw) > 40000}
            if output["truncated"]:
                output["originalChars"] = len(raw) // 2
            value["turns"][0].update(id=NEW_TURN, status="inProgress", items=[{
                "type": "functionCallOutput", "namespace": "codex_app", "name": "send_message_to_thread", "output": output}])
            value["page"].update(hasMore=True, nextCursor="previous")
            fence = read_result()
            fence["thread"]["id"] = parent
            fence["turns"][0].update(id=old, items=[])
            newer = read_result()
            newer["thread"]["id"] = parent
            newer["turns"][0].update(id=str(uuid4()), items=[])
            newer["page"].update(hasMore=True, nextCursor="notification")
            with mock.patch.object(wire, "_json_call", side_effect=[newer, value, fence]):
                return wire.observe_receipt(probe, old, **kwargs)
        host.observe_receipt = observe
        with mock.patch.object(service, "record_notification_receipt",
                               side_effect=lambda turn: receipt_recorded.set()) as usage:
            result = direct.handle("direct_delete_start", {}, {"threadId": parent, "turnId": ORIGINAL})
            self.assertTrue(result["ok"], result)
            host.parent = ChildTurn(parent, ORIGINAL, "completed", "idle")
            # Wait for the worker to observe busy, not merely for the report
            # callback to append. Otherwise this test can restore idle before
            # the worker sees busy and legitimately take the non-deferred path.
            self.assertTrue(deferred.wait(30), direct.repository.read())
            self.assertEqual(len(reports), 1, direct.repository.read())
            self.assertEqual(host.sends, [])
            host.parent = ChildTurn(parent, OTHER, "completed", "idle")
            # This hook is reached only after the worker saves the observed turn.
            self.assertTrue(receipt_recorded.wait(30), direct.repository.read())
            self.assertEqual(len(reports), 2, direct.repository.read())
            self.assertEqual(len(host.sends), 1)
            usage.assert_called_once_with(NEW_TURN)
            self.assertEqual(direct.repository.read().acknowledged_turn, NEW_TURN)

    def test_wait_worker_commits_the_prepared_subject_and_task_trailer(self):
        from tests.test_review_wait_direct import ORIGINAL, NEW_TURN
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

        task, service = self.ready()
        base = self.git("rev-parse", "HEAD").strip()
        direct, host, parent = self.wait_fixture(task, service)
        reports = []
        receipts = []

        def observe_receipt(probe, old, **kwargs):
            if probe in host.sends and host.parent.child_id == parent and host.parent.turn_id == NEW_TURN:
                receipts.append(probe)
                return NEW_TURN
            return None

        host.set_finalization_result = lambda probe, report: reports.append((probe, report))
        host.on_send = lambda probe: setattr(host, "parent", ChildTurn(parent, NEW_TURN, "inProgress", "active"))
        host.observe_receipt = observe_receipt
        admission = direct.handle("direct_delete_start", {}, {"threadId": parent, "turnId": ORIGINAL})
        self.assertTrue(admission["ok"], admission)
        probe = admission["state"]["probe_id"]
        host.parent = ChildTurn(parent, ORIGINAL, "completed", "idle")
        direct._worker.join(180)
        self.assertFalse(direct._worker.is_alive(), "the ordinary wait worker did not finish")

        self.assertEqual(host.sends, [probe])
        self.assertEqual(receipts, [probe])
        self.assertEqual(direct.repository.read().acknowledged_turn, NEW_TURN)
        self.assertEqual([reported_probe for reported_probe, _ in reports], [probe])
        report = reports[0][1]
        self.assertEqual((report["status"], report["task_status"]), ("completed", "done"), report)
        commit = self.git("rev-parse", "HEAD").decode("ascii").strip()
        self.assertEqual(report["commit_id"], commit)
        self.assertEqual(service.journal.read().candidate, commit)
        self.assertEqual(self.git("rev-parse", "HEAD^").strip(), base)
        self.assert_commit_message(task)

    def test_missing_manifest_for_unchanged_target_keeps_integrity_failure(self):
        from task_governance_tool.storage import StorageError, evidence_ledger_inconsistent
        task, service = self.ready()
        record = service.journal.read()
        state = service.core.read(task)
        failure = evidence_ledger_inconsistent()
        with mock.patch.object(finalization, "read_manifest_subject_reference", side_effect=failure), \
                self.assertRaises(StorageError) as caught:
            service._match(record, state)
        self.assertIs(caught.exception, failure)

    def test_busy_deferred_completed_report_is_rechecked_after_task_reopen(self):
        from tests.test_review_wait_direct import ORIGINAL, NEW_TURN
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        task, service = self.ready()
        direct, host, parent = self.wait_fixture(task, service)
        reports = []
        deferred = threading.Event()
        old_target_read = threading.Event()
        reopened = threading.Event()
        receipt_observed = threading.Event()
        parent_ready = direct._parent_ready
        def observe_parent(turn, *args, **kwargs):
            ready = parent_ready(turn, *args, **kwargs)
            if direct._finalization_prepared and turn.turn_id == NEW_TURN and not ready:
                deferred.set()
            return ready
        original_match = service._match
        def match(record, state, **options):
            if deferred.is_set() and state["task"]["status"] == "done" and not old_target_read.is_set():
                # Commit the public reopen between the two real snapshots.
                old_target_read.set()
                if not reopened.wait(30):
                    raise AssertionError("reopen did not finish after the old Task read")
            return original_match(record, state, **options)
        service._match = match
        direct._parent_ready = observe_parent
        def report(probe, result):
            reports.append((probe, result))
            if len(reports) == 1:
                host.parent = ChildTurn(parent, NEW_TURN, "inProgress", "active")
        host.set_finalization_result = report
        def observe_receipt(*args, **kwargs):
            # The worker first persists the host send outcome. A receipt is
            # separately unconfirmed in this fixture.
            receipt_observed.set()
            return None
        host.observe_receipt = observe_receipt
        def wait_for_worker(event, stage, timeout):
            try:
                _wait_for_stage(lambda: event.is_set() or not direct._worker.is_alive(), stage, timeout=timeout)
            except AssertionError:
                pass
            if not event.is_set():
                record = direct.repository.read()
                self.fail(f"{stage}: reports={len(reports)}, sends={len(host.sends)}, "
                          f"status={record.status}, reason={record.reason}")
        with mock.patch.object(service, "execute", wraps=service.execute) as execute:
            self.assertTrue(direct.handle("direct_delete_start", {}, {"threadId": parent, "turnId": ORIGINAL})["ok"])
            host.parent = ChildTurn(parent, ORIGINAL, "completed", "idle")
            # Full installed finalization includes Git and CLI effects. Allow
            # its existing installed-worker budget; reopen only after the
            # worker has actually rejected the busy parent before sending.
            wait_for_worker(old_target_read, "completed Task read after busy-parent deferral", 180)
            self.assertEqual(len(reports), 1)
            probe, first = reports[0]
            self.assertEqual(first["status"], "completed")
            completed = first["commit_id"]
            self.assertEqual(host.sends, [])
            try:
                self.cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "New authorized work")
                host.parent = ChildTurn(parent, NEW_TURN, "completed", "idle")
            finally:
                reopened.set()
            wait_for_worker(receipt_observed, "notification acceptance after reopen", 30)
            record = direct.repository.read()
            self.assertEqual((record.probe_id, record.status, record.acknowledged_turn), (probe, "accepted", None))
            self.assertEqual(host.sends, [probe])
            self.assertEqual(len(reports), 2)
            second_probe, second = reports[1]
            self.assertEqual(second_probe, probe)
            self.assertEqual(second["status"], "attention_required")
            self.assertEqual(second["blocking_code"], "review_target_mismatch")
            self.assertIsNone(second["task_status"])
            self.assertEqual(second["stages"], first["stages"])
            self.assertEqual(second["commit_id"], completed)
            self.assertEqual(self.git("rev-parse", "HEAD").decode().strip(), completed)
            self.assertEqual(service.core.read(task)["task"]["status"], "in_progress")
            self.assertEqual([call.kwargs.get("check", False) for call in execute.call_args_list], [False, True])

    def test_check_does_not_register_or_commit(self):
        task, context = self.prepared()
        for index in range(2):
            self.save(context, index)
        before = self.git("rev-parse", "HEAD")
        result, report = self.finalize(task, check=True)
        self.assertEqual(result.returncode, 0, report)
        self.assertEqual(report["stages"], dict(registration="not_started", commit="not_started", completion="not_started"))
        self.assertEqual(self.cli("task", "show", task)["review_evidence"]["counts"]["receipts_current_generation"], 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), before)


class MigratedSubjectFinalizationTests(fixtures.PreparationFixture):
    invoke = InstalledFinalizationTests.invoke
    git = InstalledFinalizationTests.git
    committed_fixture = InstalledFinalizationTests.committed_fixture
    save = InstalledFinalizationTests.save
    finalize = InstalledFinalizationTests.finalize

    def setUp(self):
        super().setUp(source_schema=37)

    def complete_migrated_target(self, action):
        from tests.test_setup import _switch_physical_fixture_schema
        from task_governance_tool.storage import SCHEMA_VERSION
        self.committed_fixture()
        task = self.task("Verify the staged fixture")
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        target = self.cli("review", "target", "set", task, "--kind=git_snapshot")
        self.assertEqual(target["verification_route"], "receipt_required")
        generation = target["task"]["review_target_generation"]
        receipt_args = [task, "--result=pass", "--scope-coverage=full", "--duration-ms=1",
                        "--expected-target-generation=" + str(generation)]
        args = receipt_args
        if action == "recover":
            receipt = self.cli("verification", "receipt", "add", *receipt_args)["receipt"]
            args = [task, "--verification-receipt-id", receipt["verification_receipt_id"]]
        _switch_physical_fixture_schema(self.install, 37, SCHEMA_VERSION)
        migrated = self.cli("setup")
        self.assertEqual((migrated["schema_from"], migrated["schema_to"]), (37, SCHEMA_VERSION))
        base = ["prepare-finalization", "--repo", str(self.root), "--directory=reviews/g1"]
        before = self.install.state_snapshot()
        conflict = self.invoke(*base, "--commit-message", "Replace the legacy message", action, *args)
        self.assertNotEqual(conflict.returncode, 0)
        self.assertEqual(json.loads(conflict.stdout)["errors"][0]["code"], "review_target_mismatch")
        self.assertEqual(self.install.state_snapshot(), before)
        resumed = self.invoke(*base, action, *args)
        self.assertEqual(resumed.returncode, 0, resumed.stdout or resumed.stderr)
        for index in range(2):
            self.save(json.loads(resumed.stdout)["handoff"], index)
        completed, report = self.finalize(task)
        self.assertEqual(completed.returncode, 0, report)
        self.assertEqual((report["task_status"], report["target"]["target_generation"]), ("done", generation))
        self.assertEqual(self.git("cat-file", "commit", "HEAD").split(b"\n\n", 1)[1],
                         f"Complete reviewed Task {task}\n".encode("ascii"))

    def test_schema37_native_target_keeps_legacy_commit_after_receipt(self):
        self.complete_migrated_target("receipt")

    def test_schema37_native_target_and_receipt_keep_legacy_commit_on_recovery(self):
        self.complete_migrated_target("recover")
