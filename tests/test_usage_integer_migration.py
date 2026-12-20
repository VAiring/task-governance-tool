"""Explicit schema-11 cutover, compact publication and retained live progress."""

from contextlib import closing
import gc
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "task-governance-tool/scripts")]

from task_governance_tool.usage_integer_repository import UsageIntegerReconciliationRepository as Current
from task_governance_tool.usage_reconciliation_repository import UsageReconciliationRepository as Legacy
from task_governance_tool.usage_reconciliation_membership import replace_contribution
from task_governance_tool.usage_range_membership import insert_bins
from task_governance_tool.usage_reconciliation_ranges import consumers
from task_governance_tool.usage_values import UsageError
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool import usage_integer_migration as migration


def settled_install(root):
    """Wait for copied SMB directory metadata, retaining every real checker.

    No failed observation establishes validity. Each attempt independently
    checks the complete package; the later public Setup validates it again.
    """
    from tests.m14_test_support import make_current_physical_install
    from task_governance_tool.self_status import inspect_local_package
    install = make_current_physical_install(root)
    version = json.loads((install.skill_root / "release-manifest.json").read_text())["package_version"]
    deadline = monotonic() + 30
    while True:
        status = inspect_local_package(install.skill_root, installed_version=version)
        if status.status == "clean":
            return install
        if status.unknown_reasons != ("inspection_incomplete",) or monotonic() >= deadline:
            raise AssertionError(status)
        sleep(1)


def snapshot(repository):
    with repository.connection() as con:
        return {table: tuple(map(tuple, con.execute("SELECT rowid,* FROM " + table + " ORDER BY rowid")))
                for table in [*migration._tables(repository), "sqlite_sequence"]}


def allocated_bytes(path):
    """Filesystem-reported allocation, distinct from logical SQLite length."""
    if os.name != "nt":
        return path.stat().st_blocks * 512
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = kernel.GetCompressedFileSizeW
    function.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
    function.restype = wintypes.DWORD
    high = wintypes.DWORD()
    ctypes.set_last_error(0)
    low = function(str(path), ctypes.byref(high))
    error = ctypes.get_last_error()
    if low == 0xffffffff and error:
        raise ctypes.WinError(error)
    return (high.value << 32) | low


class IntegerMigrationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.old = Legacy(self.root / "usage.sqlite", "integer-migration", "a" * 64, 1)
        self.old.initialize()
        with self.old.connection(write=True) as con:
            replace_contribution(con, "base", "shared", unknown=[("provider", "one"), ("other", "one")])
            insert_bins(con, "chat", "base", "shared", [(0, 17), (1, 12)])
            insert_bins(con, '["core-boundary","chat","all",""]', "dependency", "引用\x00", [(0, 27)])
            # Gaps in insertion identities must survive compact publication.
            con.execute("UPDATE usage_reconcile_range_bins SET rowid=rowid+19")
            con.execute("INSERT INTO usage_reconcile_participant_work(rowid,thread_id) VALUES (95,'waiting')")
        self.current = Current(self.old.path, *self.old.basis)

    def assert_preserved(self, before):
        after = snapshot(self.current)
        for table, rows in before.items():
            if table not in {"usage_migrations", "usage_reconcile_unknown", "usage_reconcile_range_bins"}:
                self.assertEqual(after[table], rows, table)
        with self.current.connection() as con:
            unknown = tuple(map(tuple, con.execute("SELECT u.rowid,r.kind,r.origin,p.provider,p.response_id "
                "FROM usage_reconcile_unknown u JOIN usage_reason_keys r USING(reason_id) "
                "JOIN usage_response_keys p USING(response_key) ORDER BY u.rowid")))
            bins = tuple(map(tuple, con.execute("SELECT b.rowid,t.thread_id,b.level,b.prefix,r.kind,r.origin "
                "FROM usage_reconcile_range_bins b JOIN usage_reason_keys r USING(reason_id) "
                "JOIN usage_thread_keys t USING(thread_key) ORDER BY b.rowid")))
            self.assertEqual(unknown, before["usage_reconcile_unknown"])
            self.assertEqual(bins, before["usage_reconcile_range_bins"])
            self.assertIn(("base", "shared"), consumers(con, "chat", "turn", 17))
            migration._audit(con)

    def test_conversion_preserves_all_rows_rowids_epoch_progress_and_readwrite(self):
        before = snapshot(self.old)
        identity = self.old.path.stat().st_ino
        self.assertEqual(self.current.inspect(), "migration_required")
        self.assertEqual(self.current.initialize(), "migrated")
        self.assert_preserved(before)
        self.assertEqual(self.old.path.stat().st_ino, identity)
        data = self.old.path.read_bytes()
        self.assertEqual(self.current.initialize(), "current")
        self.assertEqual(data, self.old.path.read_bytes())
        for action in (self.old.inspect, self.old.initialize):
            with self.assertRaises(UsageError):
                action()
        self.assertEqual(data, self.old.path.read_bytes())
        with self.current.connection(write=True) as con:
            replace_contribution(con, "wait", "later", unknown=[("provider", "two")])

    def test_reads_and_writers_never_migrate_or_modify_old_file(self):
        data = self.old.path.read_bytes()
        for write in (False, True):
            with self.assertRaises(UsageError):
                with self.current.connection(write=write):
                    self.fail("old layout admitted")
        self.assertEqual(self.old.path.read_bytes(), data)

    def test_conversion_preserves_autoincrement_frontier_after_deletion(self):
        from task_governance_tool.usage_reconciliation_turns import _enqueue
        for keep_lower in (False, True):
            with self.subTest(keep_lower=keep_lower):
                old = Legacy(self.root / f"queue-{keep_lower}.sqlite", *self.old.basis)
                old.initialize()
                with old.connection(write=True) as con:
                    con.executemany("INSERT INTO usage_reconcile_turn_queue VALUES (?,?,?,?)",
                        [(17, "chat", "lower", 0), (901, "chat", "highest", 1)])
                    con.execute("DELETE FROM usage_reconcile_turn_queue WHERE sequence>=?",
                        (901 if keep_lower else 0,))
                before = snapshot(old)
                current = Current(old.path, *old.basis)
                self.assertEqual(current.initialize(), "migrated")
                with current.connection() as con:
                    self.assertEqual(tuple(map(tuple, con.execute(
                        "SELECT rowid,* FROM sqlite_sequence ORDER BY rowid"))), before["sqlite_sequence"])
                    self.assertEqual(tuple(map(tuple, con.execute(
                        "SELECT rowid,* FROM usage_reconcile_turn_queue ORDER BY rowid"))),
                        before["usage_reconcile_turn_queue"])
                with current.connection(write=True) as con:
                    _enqueue(con, {"thread_id": "chat", "turn_id": "next", "started_at": 2})
                    self.assertEqual(con.execute("SELECT sequence FROM usage_reconcile_turn_queue "
                        "WHERE thread_id='chat' AND turn_id='next'").fetchone()[0], 902)

    def test_integer_writer_reuses_registration_and_reset_revokes_it(self):
        from task_governance_tool import usage_reconciliation_membership as membership
        from task_governance_tool.usage_integer_keys import reason_id, response_key
        self.current.initialize()
        execution = "tg_execution_" + "a" * 16
        with self.current.connection(write=True) as con:
            identity = membership._component(con, "exclusive", (execution,))
            sql = []
            con.set_trace_callback(sql.append)
            membership._component(con, "exclusive", (execution,))
            self.assertFalse(any("INSERT OR IGNORE INTO usage_reconcile_components" in text for text in sql))
            # New dictionary writes conservatively revoke registration reuse;
            # their dependent membership retains the same transaction.
            reason = reason_id(con, "base", "new-dictionary", create=True)
            response = response_key(con, "provider", "dictionary-response", create=True)
            con.execute("INSERT INTO usage_reconcile_unknown VALUES (?,?)", (reason, response))
            sql.clear()
            self.assertEqual(membership._component(con, "exclusive", (execution,)), identity)
            self.assertTrue(any("INSERT OR IGNORE INTO usage_reconcile_components" in text for text in sql))
            self.current._reset_reconciliation(con)
            sql.clear()
            self.assertEqual(membership._component(con, "exclusive", (execution,)), identity)
            self.assertTrue(any("INSERT OR IGNORE INTO usage_reconcile_components" in text for text in sql))

    def test_binding_and_partial_layout_are_never_repaired(self):
        data = self.old.path.read_bytes()
        other = Current(self.old.path, "another-project", "a" * 64, 1)
        with self.assertRaises(UsageError):
            other.initialize()
        self.assertEqual(self.old.path.read_bytes(), data)
        with self.old.connection(write=True) as con:
            con.execute("DROP INDEX usage_reconcile_range_origins")
        data = self.old.path.read_bytes()
        with self.assertRaises(UsageError):
            self.current.initialize()
        self.assertEqual(self.old.path.read_bytes(), data)

    def test_construction_failure_and_capacity_exhaustion_keep_old_then_retry(self):
        with self.old.connection(write=True) as con:
            con.execute("INSERT INTO usage_reconcile_turn_queue VALUES (901,'chat','consumed',0)")
            con.execute("DELETE FROM usage_reconcile_turn_queue")
        before = snapshot(self.old)
        for stage in ("before_copy", "before_marker", "before_publish"):
            def fail(actual, source, destination):
                if actual == stage:
                    raise UsageError("usage_pending")
            with mock.patch.object(self.current, "_integer_migration_stage", side_effect=fail):
                with self.assertRaises(UsageError):
                    self.current.initialize()
            self.assertEqual(snapshot(self.old), before)
        def full(stage, source, destination):
            if stage == "before_copy":
                destination.execute("PRAGMA max_page_count=1")
        with mock.patch.object(self.current, "_integer_migration_stage", side_effect=full):
            with self.assertRaises(UsageError):
                self.current.initialize()
        self.assertEqual(snapshot(self.old), before)
        self.assertEqual(self.current.initialize(), "migrated")
        self.assert_preserved(before)

    def test_exclusive_lock_spans_out_of_transaction_publication_gap(self):
        observed = []
        def check(stage, source, destination):
            if stage == "before_publish":
                self.assertFalse(source.in_transaction)
                with closing(connect_existing(self.old.path, timeout=0)) as other:
                    with self.assertRaises(sqlite3.OperationalError):
                        other.execute("BEGIN IMMEDIATE")
                observed.append(stage)
        with mock.patch.object(self.current, "_integer_migration_stage", side_effect=check):
            self.assertEqual(self.current.initialize(), "migrated")
        self.assertEqual(observed, ["before_publish"])

    def test_compact_pages_shrink_real_file_and_partial_backup_rolls_back(self):
        with self.old.connection(write=True) as con:
            con.executemany("INSERT INTO usage_reconcile_unknown VALUES ('base','bulk',?,?)",
                (("provider" + "x" * 80, str(i) + "z" * 120) for i in range(5000)))
        before = snapshot(self.old)
        size = self.old.path.stat().st_size
        allocation = allocated_bytes(self.old.path)
        measurements = {"source_allocated_bytes": allocation}
        def observe(stage, source, destination):
            temporary = Path(destination.execute("PRAGMA database_list").fetchone()[2])
            journal = Path(str(self.old.path) + "-journal")
            auxiliary = temporary.stat().st_size + (journal.stat().st_size if journal.exists() else 0)
            measurements["observed_auxiliary_peak_bytes"] = max(measurements.get("observed_auxiliary_peak_bytes", 0), auxiliary)
            if stage == "before_publish":
                measurements.update(source_bytes=size, compact_bytes=Path(destination.execute(
                    "PRAGMA database_list").fetchone()[2]).stat().st_size)
            if stage == "publishing":
                raise UsageError("usage_pending")
        with mock.patch.object(self.current, "_integer_migration_stage", side_effect=observe):
            with self.assertRaises(UsageError):
                self.current.initialize()
        self.assertEqual(snapshot(self.old), before)
        def measure(stage, source, destination):
            if stage != "publishing":
                observe(stage, source, destination)
            else:
                temporary = Path(destination.execute("PRAGMA database_list").fetchone()[2])
                journal = Path(str(self.old.path) + "-journal")
                auxiliary = temporary.stat().st_size + (journal.stat().st_size if journal.exists() else 0)
                measurements["observed_auxiliary_peak_bytes"] = max(measurements["observed_auxiliary_peak_bytes"], auxiliary)
        with mock.patch.object(self.current, "_integer_migration_stage", side_effect=measure):
            self.assertEqual(self.current.initialize(), "migrated")
        self.assert_preserved(before)
        self.assertLess(self.old.path.stat().st_size, size)
        self.assertLess(allocated_bytes(self.old.path), allocation)
        with self.current.connection() as con:
            measurements.update(after_bytes=self.old.path.stat().st_size, after_allocated_bytes=allocated_bytes(self.old.path),
                free_pages=con.execute("PRAGMA freelist_count").fetchone()[0],
                page_size=con.execute("PRAGMA page_size").fetchone()[0])
        print("integer_migration_measurement " + json.dumps(measurements), flush=True)

    def test_completed_publication_is_retained_after_later_failure(self):
        before = snapshot(self.old)
        def fail(stage, source, destination):
            if stage == "after_publish":
                raise UsageError("usage_pending")
        with mock.patch.object(self.current, "_integer_migration_stage", side_effect=fail):
            with self.assertRaises(UsageError):
                self.current.initialize()
        self.assert_preserved(before)
        self.assertEqual(self.current.initialize(), "current")

    def test_process_exit_during_backup_preserves_state_and_recovers_if_needed(self):
        from task_governance_tool.usage_values import UsageRecoveryRequired
        with self.old.connection(write=True) as con:
            con.executemany("INSERT INTO usage_reconcile_unknown VALUES ('base','crash',?,?)",
                (("provider", str(i) + "z" * 120) for i in range(5000)))
        before = snapshot(self.old)
        script = """
import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from task_governance_tool.usage_integer_repository import UsageIntegerReconciliationRepository
repository=UsageIntegerReconciliationRepository(Path(sys.argv[2]),'integer-migration','a'*64,1)
def fault(stage,source,destination):
    if stage=='before_publish': source.execute('PRAGMA cache_size=16')
    if stage=='publishing': os._exit(23)
repository._integer_migration_stage=fault
repository.initialize()
"""
        result = subprocess.run([sys.executable, "-B", "-c", script,
            str(ROOT / "task-governance-tool/scripts"), str(self.old.path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        self.assertEqual(result.returncode, 23, result.stderr)
        recovered = False
        try:
            status = self.current.inspect()
        except UsageRecoveryRequired as needed:
            status = self.current.recover_interrupted_read(needed, setup=True)
            recovered = True
        self.assertEqual(status, "migration_required")
        print("integer_backup_crash_native_recovery=" + str(recovered), flush=True)
        self.assertEqual(snapshot(self.old), before)
        self.assertEqual(self.current.initialize(), "migrated")
        self.assert_preserved(before)

    def test_every_supported_predecessor_uses_its_existing_replay_policy(self):
        for predecessor in Legacy._previous_repositories:
            with self.subTest(version=predecessor.migrations[-1][0]):
                old = predecessor(self.root / (str(predecessor.migrations[-1][0]) + ".sqlite"), *self.old.basis)
                old.initialize()
                new = Current(old.path, *old.basis)
                self.assertEqual(new.inspect(), "migration_required")
                self.assertEqual(new.initialize(), "migrated")
                self.assertEqual(new.initialize(), "current")

    def test_public_setup_preview_migration_reentry_and_factory(self):
        from task_governance_tool import setup as setup_service
        from task_governance_tool import usage_integer_repository, usage_evidence_service
        from task_governance_tool.state_resolver import resolve_project_state
        install = settled_install(self.root / "public")
        def setup(read_only=False):
            return setup_service.run_setup(repo=str(install.project_root), repo_explicit=True,
                script_path=install.entrypoint, read_only=read_only,
                backup_interval_minutes=None, backup_generations=None)
        # The old supported Setup factory creates the real canonical numerical
        # sibling. Only this fixture's factory is replaced, not its validators.
        with mock.patch.object(usage_integer_repository, "UsageIntegerReconciliationRepository", Legacy):
            result = setup()
        self.assertTrue(result.ok, result)
        target = resolve_project_state(skill_root=install.skill_root, repo=install.project_root).target
        old = Legacy(target.resolved_usage_database, target.project.project_id, target.binding_path_hash, target.binding_generation)
        old.initialize()
        with old.connection(write=True) as con:
            replace_contribution(con, "base", "public", unknown=[("provider", "one")])
        data = old.path.read_bytes()
        result = setup(True)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["usage"], {"status": "migration_required", "schema_to": 11,
            "planned_writes": ["usage_migrate"], "completed_writes": [], "error": None})
        self.assertEqual(old.path.read_bytes(), data)
        before = snapshot(old)
        for fault in ("interruption", "capacity"):
            def fail(stage, source, destination):
                if fault == "interruption" and stage == "before_marker":
                    raise UsageError("usage_pending")
                if fault == "capacity" and stage == "before_copy":
                    destination.execute("PRAGMA max_page_count=1")
            with mock.patch.object(Current, "_integer_migration_stage", side_effect=fail):
                interrupted = setup()
            self.assertTrue(interrupted.ok, interrupted)
            self.assertEqual(interrupted.data["usage"]["status"], "unavailable")
            self.assertEqual(interrupted.data["usage"]["completed_writes"], [])
            self.assertEqual(snapshot(old), before)
        result = setup()
        self.assertTrue(result.ok)
        self.assertEqual(result.data["usage"]["status"], "migrated")
        self.assertEqual(result.data["usage"]["completed_writes"], ["usage_migrate"])
        self.assertEqual(setup().data["usage"]["status"], "current")
        repository = usage_evidence_service.repository_for(target)
        self.assertIsInstance(repository, Current)
        self.assertEqual(repository.inspect(), "current")

    def test_current_factory_initializes_fresh_public_store(self):
        from tests.test_m17_recovery_hardening import _setup_current
        from tests import test_m17_recovery_hardening as physical
        from task_governance_tool.usage_evidence_service import repository_for
        from task_governance_tool import setup_state_inventory, state_paths
        native_hash = setup_state_inventory.hash_physical_file
        native_inspect = state_paths.inspect_physical_file
        def inspect_then_collect(*args, **kwargs):
            observation = native_inspect(*args, **kwargs)
            gc.collect()
            return observation
        def hash_candidate(path, *args, **kwargs):
            if path.name != "taskgov.sqlite":
                return native_hash(path, *args, **kwargs)
            # A previously closed connection must not finalize a native cursor
            # and its file timestamp during the later physical certification.
            with mock.patch.object(state_paths, "inspect_physical_file", side_effect=inspect_then_collect):
                return native_hash(path, *args, **kwargs)
        with mock.patch.object(physical, "make_physical_install", side_effect=settled_install), \
                mock.patch.object(setup_state_inventory, "hash_physical_file", side_effect=hash_candidate):
            _, target, _ = _setup_current(self.root / "fresh")
        repository = repository_for(target)
        self.assertEqual(repository.inspect(), "current")
        with repository.connection() as con:
            self.assertEqual(con.execute("SELECT max(version) FROM usage_migrations").fetchone()[0], 11)


class PopulatedIntegerMigrationTests(unittest.TestCase):
    def test_real_originals_scans_snapshots_and_pending_publication_survive(self):
        from tests.test_usage_reconciliation import PopulatedSchema9MigrationTests
        from tests import test_m17_recovery_hardening as physical
        fixture = PopulatedSchema9MigrationTests("test_nonempty_migration_rollback_reentry_and_exact_preservation")
        self.addCleanup(fixture.doCleanups)
        with mock.patch.object(physical, "make_physical_install", side_effect=settled_install):
            fixture.setUp()
        fixture.migrate()  # Existing exact schema-9-to-10 semantics.
        before = snapshot(fixture.repository)
        self.assertEqual(sorted(row[1:] for row in before["usage_scan_state"]), fixture.before["usage_scan_state"])
        old = fixture.repository
        repository = Current(old.path, *old.basis)
        self.assertEqual(repository.initialize(), "migrated")
        after = snapshot(repository)
        for table, rows in before.items():
            if table not in {"usage_migrations", "usage_reconcile_unknown", "usage_reconcile_range_bins"}:
                self.assertEqual(after[table], rows, table)
        fixture.repository = repository
        self.assertEqual(repository.cursor(fixture.source.source_id, fixture.source.thread_id), fixture.old_cursor)
        self.assertEqual(repository.discovery_position(), fixture.old_discovery)
        self.assertEqual(repository.locator_page(fixture.fingerprints), fixture.old_locators)
        self.assertEqual({p.name: p.read_bytes() for p in fixture.target.resolved_usage_snapshots.glob("*.json")}, fixture.old_files)
        self.assertEqual(fixture.target.resolved_usage_index.read_bytes(), fixture.last_good_index)
        for _ in range(120):
            repository.collect_source(fixture.source, max_records=2)
            repository.collect_source(fixture.source, lane="audit", max_records=2)
            result = fixture.refresh()
            if result.get("publication") == "current":
                break
        else:
            self.fail("retained scans and publication did not converge")
        with repository.connection() as con:
            self.assertIn("later-2", {row[0] for row in con.execute("SELECT response_id FROM usage_responses")})
        self.assertEqual(fixture.target.db_path.read_bytes(), fixture.core_bytes)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--section", choices=("migration", "response"), default="migration")
    args = parser.parse_args()
    if not args.scratch_root.is_absolute() or not args.scratch_root.is_dir():
        parser.error("scratch root must be an existing absolute directory")
    for variable in ("TEMP", "TMP", "SQLITE_TMPDIR"):
        os.environ[variable] = str(args.scratch_root)
    tempfile.tempdir = str(args.scratch_root)
    from tests import test_sqlite_diagnostics as diagnostics_fixture
    # Its historical source-local default is not the explicit scratch chosen
    # for this Runner. All users of the shared fixture see this same parent.
    diagnostics_fixture.TEST_ROOT = Path(tempfile.mkdtemp(
        prefix="sqlite-diagnostics-", dir=args.scratch_root))
    modules = (["tests.test_usage_integer_migration", "tests.test_sqlite_file_access",
        "tests.test_sqlite_diagnostics", "tests.test_sqlite_observation_coverage",
        "tests.test_sqlite_sql_trace"] if args.section == "migration" else [
        "tests.test_usage_response_repository", "tests.test_state_file_creation",
        "tests.test_usage_admission_sharing",
        "tests.test_usage_reconciliation_membership.ComponentReuseTests",
        "tests.test_usage_reconciliation_membership.BasePipelineOracleTests",
        "tests.test_state_transition_primitives.StatePathPrimitiveTests",
        "tests.test_usage_integer_keys.IntegerDictionaryTests.test_natural_keys_round_trip_and_reopen_without_normalization",
        "tests.test_usage_integer_keys.IntegerDictionaryTests.test_legacy_reads_stay_unchanged_until_explicit_integer_migration",
        "tests.test_usage_integer_unknown.IntegerUnknownTests.test_incremental_classification_queues_and_full_rebuild_match_legacy",
        "tests.test_usage_integer_ranges.IntegerRangeTests.test_range_changes_requeue_old_and_new_turns_and_preserve_attribution"])
    from tools.test_lanes import isolated_cli_caller
    with isolated_cli_caller():
        unittest.main(module=None, argv=[sys.argv[0], *modules, "-v"])
