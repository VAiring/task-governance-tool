"""Candidate storage on a private copy of the current Task database."""

from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from tests.verification_receipt_test_support import initialize
from task_governance_tool import runner_procedure_store as store
from task_governance_tool.evidence_repository import capture_or_reuse_current_authority_snapshot_locked
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool.storage import StorageError, contract_criterion_digest, project_identity
from task_governance_tool.task_values import TaskValidationError
from task_governance_tool.tasks import add_task, add_tasks, update_task_row
from task_governance_tool.verification_procedure import ResolvedProcedure
from task_governance_tool.verification_runner import RUNNER_MAX_OUTPUT_BYTES


CHECK = "Run fixture checks"
TASK = dict(verification=CHECK, contract_scope="Fixture", contract_acceptance="Checks pass")


def procedure(argument="", *, scope=()):
    draft = {
        "version": 3,
        "steps": [{
            "step_id": "fixture", "mode": "script", "entrypoint": "verify_fixture.py",
            "argv": [argument], "cwd": ".", "output_byte_limit": RUNNER_MAX_OUTPUT_BYTES,
            "windows_limits": {"memory_mib": 128, "process_limit": 4},
        }],
    }
    if scope:
        criteria = tuple(contract_criterion_digest("verification", item) for item in scope)
        return ResolvedProcedure(draft, "docs/check.json", "sha256:" + "f" * 64, criteria)
    return ResolvedProcedure(draft)


@contextmanager
def writer(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def install(db):
    for ddl in store.statements():
        db.execute(ddl)


class RunnerProcedureStoreTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        repo, self.path = initialize(root)
        self.project = project_identity(repo)
        with closing(connect_existing(self.path)) as db, db:
            task = add_task(db, self.project, title="First", **TASK).task
            self.key = task["project_id"], task["task_id"]
        self.template = root / "before.sqlite"
        shutil.copyfile(self.path, self.template)
        self.db = connect_existing(self.path)
        self.addCleanup(self.db.close)
        with writer(self.db):
            install(self.db)

    def change(self, expected, approved=None, action=None, *, verification=None):
        with writer(self.db):
            if verification is not None:
                project_id, task_id = self.key
                update_task_row(self.db, project_id=project_id, task_id=task_id,
                                values={"verification": verification})
                capture_or_reuse_current_authority_snapshot_locked(
                    self.db, project_id=project_id, task_id=task_id,
                )
            result = store.update(self.db, *self.key, expected=expected, approved=approved, action=action)
        self.assertEqual(store.read(self.db, *self.key), result)
        return result

    def test_ddl_is_disposable_and_cannot_migrate_legacy_rows(self):
        with closing(connect_existing(self.template)) as original:
            def schema(db):
                return list(db.execute("SELECT * FROM sqlite_schema ORDER BY name"))

            before = schema(original)
            self.assertNotEqual(before, schema(self.db))
            migrations = "SELECT * FROM schema_migrations ORDER BY version"
            self.assertEqual(list(original.execute(migrations)), list(self.db.execute(migrations)))
            self.assertEqual(self.db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], 40)
            with self.assertRaises(RuntimeError), writer(original):
                install(original)
                raise RuntimeError("interrupted")
            self.assertEqual(schema(original), before)
            with self.assertRaises(sqlite3.DatabaseError), writer(original):
                original.execute(
                    """INSERT INTO task_verification_procedures
                       (project_id, task_id, contract_revision, criterion_id, draft, draft_digest, active)
                       SELECT project_id, task_id, 1, criterion_id, ?, ?, 1 FROM contract_criteria
                       WHERE criterion_kind='verification'""",
                    (b"{}", "sha256:" + "a" * 64),
                )
                install(original)
            self.assertEqual(schema(original), before)
        self.assertEqual(list(self.db.execute("PRAGMA foreign_key_check")), [])

    def test_initial_binding_detach_and_reselection_keep_changes_distinct(self):
        self.assertIsNone(self.change(None, action="detach"))
        first = self.change(None, procedure())
        self.assertEqual((first.revision, first.selection, first.approval), (1, "unbound", "approved"))
        with self.assertRaises(TaskValidationError):
            store.bind_initial(self.db, *self.key, expected=first)
        with self.assertRaises(RuntimeError), writer(self.db):
            store.bind_initial(self.db, *self.key, expected=first)
            raise RuntimeError("capture failed")
        with writer(self.db):
            bound = store.bind_initial(self.db, *self.key, expected=first)
        self.assertEqual((bound.revision, bound.selection), (2, "selected"))
        detached = self.change(bound, action="detach")
        self.assertEqual(detached, replace(first, revision=3))
        with self.assertRaises(TaskValidationError), writer(self.db):
            store.bind_initial(self.db, *self.key, expected=first)
        reselected = self.change(detached, procedure(), "replace")
        self.assertEqual(reselected, replace(bound, revision=4))
        changes = self.db.total_changes
        self.assertEqual(self.change(reselected, procedure(), "replace"), reselected)
        with self.assertRaises(TaskValidationError):
            self.change(bound, action="detach")
        self.assertEqual(self.db.total_changes, changes)

    def test_invalidated_selection_does_not_revive_when_steps_return(self):
        bound = self.change(None, procedure(), "replace")
        edited = self.change(bound, procedure("different"))
        restored = self.change(edited, procedure())
        for state in (edited, restored):
            self.assertEqual((state.approval, state.selection), ("approved", "invalidated"))
        with self.assertRaises(TaskValidationError), writer(self.db):
            store.bind_initial(self.db, *self.key, expected=restored)
        selected = self.change(restored, action="rebind")
        self.assertEqual(selected, replace(bound, revision=4))
        removed = self.change(selected, verification="")
        self.assertEqual((removed.approval, removed.selection), ("inactive", "invalidated"))
        with self.assertRaises(TaskValidationError):
            self.change(removed, action="rebind")
        detached = self.change(removed, action="detach")
        returned = self.change(detached, verification=CHECK)
        self.assertEqual((returned.approval, returned.selection), ("inactive", "unbound"))
        self.assertEqual(self.change(returned, action="detach"), returned)
        with self.assertRaises(TaskValidationError), writer(self.db):
            store.bind_initial(self.db, *self.key, expected=returned)
        self.assertEqual(self.change(returned, action="rebind").selection, "selected")

    def test_shared_scope_rechecked_after_reopen_and_rebind_rolls_back_task(self):
        checks = (CHECK,) + tuple(f"Check {i}" for i in range(63))
        shared = procedure(scope=checks)
        state = self.change(None, shared, "replace")
        with closing(connect_existing(self.path)) as db:
            self.assertEqual(store.read(db, *self.key), state)
        stale = self.change(state, verification=checks[-1])
        self.assertEqual((stale.approval, stale.selection), ("inactive", "invalidated"))
        current = self.change(stale, action="rebind")
        self.assertEqual(current.procedure, shared)
        self.assertEqual(current.criterion_digest, shared.criteria[-1])
        with self.assertRaises(TaskValidationError) as error:
            self.change(current, action="rebind", verification="Other check")
        self.assertEqual(error.exception.code, "verification_procedure_scope_mismatch")
        self.assertEqual(store.read(self.db, *self.key), current)
        with self.assertRaises(TaskValidationError):
            self.change(stale, procedure("other"), "replace", verification=CHECK)
        self.assertEqual(store.read(self.db, *self.key), current)

    def test_corrupt_scope_draft_or_selection_is_never_absence(self):
        state = self.change(None, procedure(scope=(CHECK, "Other check")), "replace")
        for assignment in (
            "criteria='[]'", "shared_path='docs/another.json'", "revision=revision+1",
            "selection='unbound'", "draft=x'00'", "active=0,pending=1",
        ):
            with self.subTest(assignment=assignment), self.assertRaises(StorageError), writer(self.db):
                self.db.execute(f"UPDATE task_verification_procedures SET {assignment}")
                store.read(self.db, *self.key)
        self.assertEqual(store.read(self.db, *self.key), state)

    def test_pending_legacy_approval_cannot_bind_or_rebind(self):
        # Supply the post-import state without performing a migration.
        state = self.change(None, procedure(), "replace")
        pending = replace(state, approval="pending")
        with writer(self.db):
            store._save(self.db, pending)
        self.assertEqual(store.read(self.db, *self.key), pending)
        with self.assertRaises(TaskValidationError):
            self.change(pending, action="rebind")
        stale = self.change(pending, verification="Updated check")
        self.assertEqual((stale.approval, stale.selection), ("pending", "invalidated"))
        detached = self.change(stale, action="detach")
        self.assertEqual((detached.approval, detached.selection), ("pending", "unbound"))
        with self.assertRaises(TaskValidationError), writer(self.db):
            store.bind_initial(self.db, *self.key, expected=detached)

    def test_target_lookup_uses_indexes_with_more_than_64_large_procedures(self):
        large = procedure("x" * 1200)
        target = self.change(None, large, "replace")
        with self.db:
            others = add_tasks(self.db, self.project, task_inputs=[
                dict(title=f"Other {i}", **TASK) for i in range(64)
            ])
            for result in others:
                store.update(self.db, self.key[0], result.task["task_id"], expected=None, approved=large)
        count, size = self.db.execute(
            "SELECT count(*), sum(length(draft)) FROM task_verification_procedures"
        ).fetchone()
        self.assertEqual(count, 65)
        self.assertGreater(size, 65536)
        with writer(self.db):
            self.db.execute("UPDATE task_verification_procedures SET draft=x'00' WHERE task_id!=?", (self.key[1],))
        trace = []
        self.db.set_trace_callback(trace.append)
        try:
            self.assertEqual(store.read(self.db, *self.key), target)
        finally:
            self.db.set_trace_callback(None)
        self.assertEqual(len(trace), 1)
        plan = [row[3] for row in self.db.execute("EXPLAIN QUERY PLAN " + trace[0])]
        self.assertFalse(any("SCAN " in line for line in plan), plan)
        self.assertTrue(any("SEARCH p USING INDEX" in line for line in plan), plan)
