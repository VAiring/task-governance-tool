"""Schema 38 preserves old manifests and binds new integrated references to native snapshots."""
from contextlib import closing
import sqlite3
import unittest

from tests.review_answer_fixture_support import review_fixture
from tests.test_criterion_link_collector_migration import _row_identity_snapshot
from tests.test_m22_artifact_manifests import commit, git
from tests.test_m23s_schema22_migration import _add_unrelated_objects, _logical_snapshot, _source_copy
from tests.test_m23s_schema22_validation import _bundle_artifacts
from tests.test_review_session_migration import candidate_runtime
from tests.verification_receipt_test_support import add_task, run_taskgov
from task_governance_tool import backup, schema_evidence_reference_index as predecessor
from task_governance_tool import schema_integrated_subject as schema, storage


class IntegratedSubjectMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = cls.enterClassContext(review_fixture(schema_version=37))
        cls.artifact = cls.fixture.collected_source_artifact()
        repo, db = cls.fixture.repo, cls.fixture.db
        git(repo, "init", "--quiet")
        tracked = repo / "tracked.txt"
        tracked.write_text("base\n", encoding="utf-8")
        git(repo, "add", tracked.name)
        commit(repo, "Create migration fixture")
        tracked.write_text("captured\n", encoding="utf-8")
        git(repo, "add", tracked.name)
        task = add_task(db, repo)
        captured = run_taskgov("review", "target", "set", task["task_id"], "--kind", "git_snapshot",
                               "--repo", str(repo), "--db", str(db), "--json")
        if captured.returncode:
            raise AssertionError(captured.stdout)
        with closing(storage.connect(cls.fixture.db)) as connection:
            _add_unrelated_objects(connection)

    def test_only_preexisting_complete_snapshots_are_marked_and_sealed_evidence_is_preserved(self):
        with _source_copy(self.fixture.db) as connection, candidate_runtime(38):
            connection.execute("CREATE TRIGGER fixture_monitor AFTER UPDATE ON artifact_manifests "
                               "BEGIN SELECT RAISE(ABORT,'unexpected project trigger'); END")
            connection.commit()
            predecessor.validate_storage(connection)
            before = _row_identity_snapshot(connection)
            complete = {r[0] for r in connection.execute(
                "SELECT rowid FROM artifact_manifests WHERE state='complete_git' AND target_kind='git_snapshot'"
            )}
            self.assertTrue(complete)
            self.assertLess(len(complete), len(before["artifact_manifests"]))
            self.assertTrue(schema.migrate(connection))
            after = _row_identity_snapshot(connection)
            self.assertEqual(after.pop("artifact_manifests"),
                             tuple((*row, schema.MIGRATED_GIT_CAPTURE if row[0] in complete else None)
                                   for row in before.pop("artifact_manifests")))
            self.assertEqual(after, before)
            artifacts = _bundle_artifacts(connection, self.fixture.basis["project_id"])[1]
            self.assertEqual(next(iter(artifacts.values())).payload_bytes, self.artifact.payload_bytes)
            self.assertEqual(schema.owned_fingerprint(connection), schema.OWNED_FINGERPRINT)
            connection.execute("PRAGMA query_only=ON")
            self.assertFalse(schema.migrate(connection))
            self.assertTrue(backup._recovery_content_valid(connection, 38, self.fixture.target))

    def test_failed_final_marker_leaves_predecessor_rows_and_schema_intact(self):
        with _source_copy(self.fixture.db) as connection, candidate_runtime(38):
            connection.execute(
                "CREATE TRIGGER stop_test_migration BEFORE INSERT ON schema_migrations "
                "WHEN NEW.version=38 BEGIN SELECT RAISE(ABORT,'fixture interruption'); END"
            )
            connection.commit()
            before = _logical_snapshot(connection)
            with self.assertRaises(storage.StorageError):
                schema.migrate(connection)
            self.assertEqual(_logical_snapshot(connection), before)
            self.assertFalse(connection.in_transaction)
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA legacy_alter_table").fetchone()[0], 0)
            self.assertTrue(connection.getconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER))
            predecessor.validate_storage(connection)

    def test_only_complete_snapshots_accept_a_bounded_hex_reference(self):
        with _source_copy(self.fixture.db) as connection, candidate_runtime(38):
            schema.migrate(connection)
            row = dict(connection.execute("SELECT * FROM artifact_manifests WHERE state='complete_git'").fetchone())
            migrated_id = row["artifact_manifest_id"]
            row.update(artifact_manifest_id="tg_artifact_manifest_0000000000000001", target_generation=100,
                       state="complete_git", target_kind="git_snapshot")
            insert = f"INSERT INTO artifact_manifests ({','.join(row)}) VALUES ({','.join(':'+key for key in row)})"
            reference = "01" * 64
            for value in (schema.MIGRATED_GIT_CAPTURE, b"0"*128, "", "a"*127, "a"*129, "A"*128,
                          "0"*127 + "g", reference + "\0"):
                with self.subTest(reference=value), self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(insert, {**row, "integrated_subject_reference": value})
            for change in ({"state": "opaque_target"}, {"target_kind": "git_commit"}):
                with self.subTest(change=change), self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(insert, {**row, **change, "integrated_subject_reference": reference})
            connection.execute(insert, {**row, "integrated_subject_reference": reference})
            native_id = "tg_artifact_manifest_0000000000000002"
            connection.execute(insert, {**row, "artifact_manifest_id": native_id, "target_generation": 101,
                                        "integrated_subject_reference": None})
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE artifact_manifests SET integrated_subject_reference=NULL "
                                   "WHERE artifact_manifest_id=?", (row["artifact_manifest_id"],))
            connection.commit()
            with closing(sqlite3.connect(":memory:")) as restored:
                connection.backup(restored)
                found = dict(restored.execute(
                    "SELECT artifact_manifest_id,integrated_subject_reference FROM artifact_manifests "
                    "WHERE artifact_manifest_id IN (?,?,?)", (row["artifact_manifest_id"], native_id, migrated_id)))
                self.assertEqual(found, {row["artifact_manifest_id"]: reference, native_id: None,
                                         migrated_id: schema.MIGRATED_GIT_CAPTURE})
