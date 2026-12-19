"""Exercise the Setup delta and independent native discovery on persisted review records."""

from contextlib import closing
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.review_answer_fixture_support import candidate_runtime, review_fixture
from task_governance_tool import schema_collection_task_indexes as schema40
from task_governance_tool import schema_verification_procedures as schema39
from task_governance_tool import storage
from task_governance_tool import viewer
from task_governance_tool.review_answer_repository import task_collection_sources, task_dispatch_entries
from task_governance_tool.verification_runner_repository import native_capture_generations


def registration_rows(connection):
    tables = ("review_collection_dispatches", "review_collection_dispatch_entries",
              "review_collection_sources", "review_receipts", "completion_evidence_bundles")
    return {table: [tuple(row) for row in connection.execute(f"SELECT rowid,* FROM {table} ORDER BY rowid")]
            for table in tables}


NATIVE_TABLES = ("artifact_manifests", "evidence_references", "verification_receipts", "review_receipts",
                 "verification_runner_resolutions", "verification_runner_attempts",
                 "verification_runner_observations", "verification_runner_sandbox_events")


class CollectionTaskIndexMigrationTests(TestCase):
    def test_public_setup_restores_populated_schema39_migration_backup(self):
        import os
        from tests.m14_test_support import make_physical_install
        from tests.review_answer_fixture_support import attach_existing
        from tests.test_setup import _switch_physical_fixture_schema

        previous_thread = os.environ.get("CODEX_THREAD_ID")
        if previous_thread is None:
            self.addCleanup(os.environ.pop, "CODEX_THREAD_ID", None)
        else:
            self.addCleanup(os.environ.__setitem__, "CODEX_THREAD_ID", previous_thread)
        os.environ["CODEX_THREAD_ID"] = "00000000-0000-4000-8000-000000000001"
        with TemporaryDirectory() as directory:
            install = make_physical_install(Path(directory))
            def cli(*args):
                result = install.run(*args, "--json")
                self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
                return json.loads(result.stdout)["data"]

            _switch_physical_fixture_schema(install, 40, 39)
            self.assertEqual(cli("setup")["schema_to"], 39)
            task = cli("task", "add", "--title", "Preserve registered answers", "--review-tier", "2",
                       "--status", "in_progress", "--verification", "Run the isolated check")["task"]
            cli("review", "target", "set", task["task_id"], "--kind", "diff_fingerprint", "--revision", "sha256:" + "b" * 64)
            with candidate_runtime(39):
                fixture = attach_existing(db=install.db_path, repo=install.project_root, task_id=task["task_id"],
                                          schema_version=39, target=install.target)
                fixture.register_collected_source()
            with closing(sqlite3.connect(install.db_path)) as previous:
                before = registration_rows(previous)
                self.assertTrue(before["review_collection_dispatch_entries"] and before["review_collection_sources"])
            _switch_physical_fixture_schema(install, 39, 40)

            def check_rows(path, version):
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
                    connection.row_factory = sqlite3.Row
                    self.assertEqual(storage.current_schema_version(connection), version)
                    self.assertEqual(registration_rows(connection), before)

            migrated = cli("setup")
            self.assertEqual((migrated["schema_from"], migrated["schema_to"]), (39, 40))
            self.assertIn("migration_backup", migrated["completed_writes"])
            check_rows(install.db_path, 40)
            backups = tuple((install.fixed_root / "backups").glob("*.sqlite"))
            self.assertEqual(len(backups), 1)
            check_rows(backups[0], 39)
            self.assertNotIn("database_migrate", cli("setup")["completed_writes"])
            check_rows(install.db_path, 40)
            # Keep the migrated DB outside the managed root. The only recovery
            # source left for public Setup is the actual v39 migration backup.
            install.db_path.rename(Path(directory) / "preserved-migrated.sqlite")
            restored = cli("setup")
            self.assertIn("database_restore", restored["completed_writes"])
            self.assertIn("database_migrate", restored["completed_writes"])
            self.assertEqual((restored["schema_from"], restored["schema_to"]), (39, 40))
            check_rows(install.db_path, 40)

    def test_schema39_runner_observation_and_reference_survive_migration_and_reentry(self):
        from tests.test_m242_runner_service import RunnerServiceFixture
        from tests.test_m243c_runner_gate import _launch, _persist_terminal

        with TemporaryDirectory() as directory:
            with candidate_runtime(39):
                fixture = RunnerServiceFixture(Path(directory))
                _, intent = _launch(fixture)
                _persist_terminal(fixture, intent, branch="pass")
            with closing(storage.connect(fixture.db)) as connection:
                self.assertEqual(storage.current_schema_version(connection), 39)
                def retained_graph():
                    return [[tuple(row) for row in connection.execute(sql)] for sql in (
                        "SELECT * FROM verification_runner_observations ORDER BY verification_runner_observation_id",
                        "SELECT * FROM evidence_references WHERE source_kind='runner_observation' "
                        "ORDER BY evidence_reference_id",
                    )]
                before = retained_graph()
                self.assertTrue(all(before))
                self.assertEqual(storage.apply_migrations(connection), ([40], []))
                self.assertEqual(storage.apply_migrations(connection), ([], []))
                self.assertEqual(retained_graph(), before)
                # Restore only a real Reference (with its original identity and bytes)
                # into a structural recovery fixture. No Manifest or Runner row can
                # independently supply this generation in the result.
                reference = connection.execute(
                    "SELECT * FROM evidence_references WHERE source_kind='runner_observation' LIMIT 1"
                ).fetchone()
                with closing(sqlite3.connect(":memory:")) as restored:
                    for table in NATIVE_TABLES:
                        ddl = connection.execute("SELECT sql FROM sqlite_schema WHERE name=?", (table,)).fetchone()[0]
                        restored.execute(ddl)
                        for (index,) in connection.execute("SELECT sql FROM sqlite_schema WHERE type='index' "
                                "AND tbl_name=? AND sql IS NOT NULL", (table,)):
                            restored.execute(index)
                    restored.execute("INSERT INTO evidence_references VALUES (" + ",".join("?" for _ in reference) + ")",
                                     tuple(reference))
                    key = (reference["project_id"], reference["task_id"], 1, 10000)
                    expected = (reference["target_generation"],)
                    self.assertEqual(native_capture_generations(restored, *key), expected)
                    # The unrelated rows supply B-tree load, not recovery evidence.
                    # Preserve all production tables and indexes, including UNIQUE
                    # keys; disable payload CHECKs only in this in-memory fixture.
                    restored.execute("PRAGMA ignore_check_constraints=ON")
                    costs = []
                    previous_size = 0
                    for size in (64, 128, 256):
                        for table in NATIVE_TABLES:
                            columns = restored.execute(f"PRAGMA table_info({table})").fetchall()
                            rows = []
                            for n in range(previous_size, size):
                                identity = {"project_id": key[0], "task_id": f"unrelated-{n}", "target_generation": 1}
                                rows.append(tuple(identity.get(name, n+1000 if "INT" in kind else f"load-{n}")
                                                  for _, name, kind, *_ in columns))
                            restored.executemany(f"INSERT INTO {table} VALUES (" + ",".join("?" for _ in columns) + ")", rows)
                        previous_size = size
                        self.assertEqual(native_capture_generations(restored, *key), expected)
                        steps = 0
                        def count_step():
                            nonlocal steps
                            steps += 1
                            return 0
                        restored.set_progress_handler(count_step, 1)
                        try:
                            self.assertEqual(native_capture_generations(restored, *key), expected)
                        finally:
                            restored.set_progress_handler(None, 0)
                        costs.append(steps)
                    self.assertEqual(costs, [costs[0]] * 3)

    def test_isolated_entry_and_source_lookup_work_is_independent_of_other_tasks(self):
        # Copy the actual two table definitions: neither a header nor a Receipt
        # exists in this recovery fixture, so a join through either loses the row.
        with review_fixture(schema_version=40) as fixture, closing(storage.connect(fixture.db)) as source:
            fixture.collected_source_artifact()
            for table, reader, index, json_field in (
                    ("review_collection_dispatch_entries", task_dispatch_entries, "idx_review_dispatch_entry_task", "entry_json"),
                    ("review_collection_sources", task_collection_sources, "idx_review_collection_source_task", "basis_json")):
                with self.subTest(table=table), closing(sqlite3.connect(":memory:")) as isolated:
                    isolated.execute(source.execute("SELECT sql FROM sqlite_schema WHERE name=?", (table,)).fetchone()[0])
                    isolated.execute(schema40.INDEX_SQL[index])
                    original = dict(source.execute(f"SELECT * FROM {table} LIMIT 1").fetchone())
                    insert = f"INSERT INTO {table} VALUES (" + ",".join("?" for _ in original) + ")"
                    isolated.execute(insert, tuple(original.values()))

                    def measured_lookup():
                        steps = 0
                        def step():
                            nonlocal steps
                            steps += 1
                            return 0
                        isolated.set_progress_handler(step, 1)
                        try:
                            rows = list(reader(isolated, fixture.task_id))
                        finally:
                            isolated.set_progress_handler(None, 0)
                        self.assertEqual(len(rows), 1)
                        return steps

                    costs = []
                    for i in range(256):
                        other = dict(original, preparation_id=f"other-{i}", review_receipt_id=f"receipt-{i}")
                        value = json.loads(other[json_field])
                        basis = value if json_field == "entry_json" else value["execution_basis"]
                        basis["task_id"] = f"another-task-{i}"
                        other[json_field] = json.dumps(value)
                        if json_field == "basis_json":
                            other["message_id"] = f"unrelated-scale-fixture-{i}"
                        isolated.execute(insert, tuple(other.values()))
                        if i + 1 in (64, 128, 256):
                            # Measure execution at each size after the same statement
                            # has been prepared; first compilation adds VM instructions.
                            self.assertEqual(len(list(reader(isolated, fixture.task_id))), 1)
                            costs.append(measured_lookup())
                    self.assertEqual(costs, [costs[0]] * 3)

    def test_generation_search_discovers_manifest_without_runner_rows(self):
        with review_fixture(schema_version=40) as fixture, closing(storage.connect(fixture.db)) as connection:
            project = fixture.basis["project_id"]
            generation = fixture.basis["target_generation"]
            self.assertEqual(connection.execute("SELECT count(*) FROM verification_runner_attempts").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM artifact_manifests WHERE task_id=?",
                                                (fixture.task_id,)).fetchone()[0], 1)
            statements = []
            connection.set_trace_callback(statements.append)
            actual = native_capture_generations(connection, project, fixture.task_id, generation, generation)
            connection.set_trace_callback(None)
            self.assertEqual(actual, (generation,))
            self.assertEqual(native_capture_generations(connection, project, fixture.task_id, generation+1, 10000), ())
            self.assertEqual(native_capture_generations(connection, project, "another-task", 1, 10000), ())
            details = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + statements[0])]
            searches = [item for item in details if item.startswith(("SEARCH ", "SCAN "))]
            self.assertCountEqual([item.split()[1] for item in searches], NATIVE_TABLES, details)
            self.assertTrue(all(item.startswith("SEARCH ") and "task_id=?" in item
                                and "target_generation>?" in item and "target_generation<?" in item
                                for item in searches), details)
            for index in ("idx_artifact_manifests_target", "idx_evidence_reference_runner_generation"):
                self.assertTrue(any("SEARCH " in item and index in item for item in details), details)

    def test_current_viewer_rejects_missing_dispatch_entries_in_predecessor(self):
        with review_fixture(schema_version=30) as fixture:
            fixture.collected_source_artifact()
            def capture():
                with candidate_runtime(40), closing(storage.connect_snapshot_readonly(fixture.db)) as reader:
                    return viewer.build_viewer_snapshot(reader, fixture.target)

            self.assertEqual(capture().snapshot["source_schema_version"], 30)
            for version in range(31, 40):
                with self.subTest(source_schema=version):
                    with candidate_runtime(version), closing(storage.connect(fixture.db)) as writer:
                        self.assertEqual(storage.apply_migrations(writer), ([version], []))
                    self.assertEqual(capture().snapshot["source_schema_version"], version)
            with candidate_runtime(40):
                with closing(storage.connect(fixture.db)) as writer, writer:
                    name = "trg_review_collection_dispatch_entries_no_delete"
                    definition = writer.execute(
                        "SELECT sql FROM sqlite_schema WHERE type='trigger' AND name=?", (name,)
                    ).fetchone()[0]
                    writer.execute("DROP TRIGGER " + name)
                    removed = writer.execute("DELETE FROM review_collection_dispatch_entries")
                    self.assertGreater(removed.rowcount, 0)
                    writer.execute(definition)
                with self.assertRaises(storage.StorageError):
                    capture()
                with closing(storage.connect(fixture.db)) as writer:
                    before = tuple(writer.iterdump())
                    with self.assertRaises(storage.StorageError):
                        storage.apply_migrations(writer)
                    self.assertEqual(tuple(writer.iterdump()), before)

    def test_existing_collected_rows_and_sealed_evidence_survive_indexed_setup(self):
        with review_fixture(schema_version=39) as fixture:
            fixture.collected_source_artifact()
            with candidate_runtime(40), closing(storage.connect(fixture.db)) as connection:
                before = registration_rows(connection)
                self.assertTrue(all(before.values()))
                self.assertEqual(storage.apply_migrations(connection), ([40], []))
                self.assertEqual(registration_rows(connection), before)
                self.assertEqual(storage.apply_migrations(connection), ([], []))
                self.assertEqual(registration_rows(connection), before)

                for reader, table, index in (
                        (task_dispatch_entries, "review_collection_dispatch_entries", "idx_review_dispatch_entry_task"),
                        (task_collection_sources, "review_collection_sources", "idx_review_collection_source_task")):
                    statements = []
                    reads = set()
                    def observe(action, name, column, database, trigger):
                        if action == sqlite3.SQLITE_READ:
                            reads.add(name)
                        return sqlite3.SQLITE_OK
                    connection.set_authorizer(observe)
                    connection.set_trace_callback(statements.append)
                    try:
                        rows = list(reader(connection, fixture.task_id))
                    finally:
                        connection.set_trace_callback(None)
                        connection.set_authorizer(None)
                    self.assertEqual(len(rows), len(before[table]))
                    self.assertEqual(reads, {table})
                    self.assertEqual(list(reader(connection, "another-task")), [])
                    self.assertEqual(len(statements), 1)
                    details = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + statements[0])]
                    self.assertTrue(any("SEARCH " in item and index in item for item in details), details)
                    self.assertFalse(any(item.startswith("SCAN ") for item in details), details)

    def test_failed_second_index_rolls_back_first_index_bundle_and_marker(self):
        with review_fixture(schema_version=39) as fixture, candidate_runtime(40), closing(
                storage.connect(fixture.db)) as connection:
            before = tuple(connection.iterdump())

            def deny_second_index(action, name, table, database, trigger):
                if action == sqlite3.SQLITE_CREATE_INDEX and name == "idx_review_collection_source_task":
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            connection.set_authorizer(deny_second_index)
            try:
                with self.assertRaises(storage.StorageError):
                    storage.apply_migrations(connection)
            finally:
                connection.set_authorizer(None)
            self.assertEqual(tuple(connection.iterdump()), before)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA legacy_alter_table").fetchone()[0], 0)
            schema39.validate_storage(connection)

    def test_invalid_predecessor_source_is_rejected_without_creating_indexes(self):
        with review_fixture(schema_version=39) as fixture:
            fixture.collected_source_artifact()
            with candidate_runtime(40), closing(storage.connect(fixture.db)) as connection:
                name = "trg_review_collection_sources_no_update"
                trigger = connection.execute("SELECT sql FROM sqlite_schema WHERE name=?", (name,)).fetchone()[0]
                with connection:
                    connection.execute(f"DROP TRIGGER {name}")
                    changed = connection.execute("""
                        UPDATE review_collection_sources SET basis_json=json_set(basis_json,
                            '$.execution_basis.task_id', 'mismatched-task')""")
                    self.assertGreater(changed.rowcount, 0)
                    connection.execute(trigger)
                before = tuple(connection.iterdump())
                with self.assertRaises(storage.StorageError):
                    storage.apply_migrations(connection)
                self.assertEqual(tuple(connection.iterdump()), before)

    def test_current_catalog_rejects_missing_and_wrong_expression_without_repair(self):
        with review_fixture(schema_version=40) as fixture, closing(storage.connect(fixture.db)) as connection:
            for name in schema40.INDEX_SQL:
                with self.subTest(index=name):
                    table = connection.execute("SELECT tbl_name FROM sqlite_schema WHERE name=?", (name,)).fetchone()[0]
                    connection.execute(f"DROP INDEX {name}")
                    for replacement in (None, f"CREATE INDEX {name} ON {table}(preparation_id)"):
                        if replacement:
                            connection.execute(replacement)
                        before = tuple(connection.iterdump())
                        with self.assertRaises(storage.StorageError):
                            storage.apply_migrations(connection)
                        self.assertEqual(tuple(connection.iterdump()), before)
                    connection.execute(f"DROP INDEX {name}")
                    connection.execute(schema40.INDEX_SQL[name])
            schema40.validate_storage(connection)
