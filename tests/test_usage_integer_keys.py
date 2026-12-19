"""Private dictionary candidates, rollback and unchanged legacy admission."""

from contextlib import closing
import hashlib
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "task-governance-tool/scripts")]

from task_governance_tool import usage_integer_keys as keys
from task_governance_tool.usage_integer_repository import UsageIntegerReconciliationRepository as Candidate
from task_governance_tool.usage_reconciliation_repository import UsageReconciliationRepository as Legacy
from task_governance_tool.usage_reconciliation_membership import replace_contribution
from task_governance_tool.usage_values import UsageError
from task_governance_tool import sqlite_connection


class IntegerDictionaryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.repository = Candidate(self.root / "candidate.sqlite", "integer-fixture", "a" * 64, 1)
        self.assertEqual(self.repository.initialize(), "initialized")

    def test_natural_keys_round_trip_and_reopen_without_normalization(self):
        reasons = [("a", "bc"), ("ab", "c"), ("", ""), ("引用'", "日本語\x00原点")]
        responses = [("provider-a", "same"), ("provider-b", "same"), ("", ""), ("引用'", "response\x00id")]
        threads = ["chat-a", "chat-A", "", '["core-boundary","chat-a","all",""]']
        with self.repository.connection(write=True) as connection:
            rids = [keys.reason_id(connection, *value, create=True) for value in reasons]
            sids = [keys.response_key(connection, *value, create=True) for value in responses]
            tids = [keys.thread_key(connection, value, create=True) for value in threads]
        self.repository = Candidate(self.repository.path, *self.repository.basis)
        with self.repository.connection() as connection:
            for values, ids, forward, reverse in ((reasons, rids, keys.reason_id, keys.reason_for_id),
                                                  (responses, sids, keys.response_key, keys.response_for_id)):
                self.assertEqual(len(set(ids)), len(values))
                for natural, identity in zip(values, ids):
                    self.assertEqual(forward(connection, *natural), identity)
                    self.assertEqual(reverse(connection, identity), natural)
            self.assertEqual(len(set(tids)), len(threads))
            for natural, identity in zip(threads, tids):
                self.assertEqual(keys.thread_key(connection, natural), identity)
                self.assertEqual(keys.thread_for_id(connection, identity), natural)

    def test_existing_and_missing_lookups_are_query_only_even_with_existing_create(self):
        with self.repository.connection(write=True) as connection:
            identities = (keys.reason_id(connection, "base", "one", create=True),
                          keys.response_key(connection, "provider", "one", create=True),
                          keys.thread_key(connection, "one", create=True))
        before = self.repository.path.read_bytes()
        with self.repository.connection() as connection:
            self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
            changes = connection.total_changes
            self.assertEqual(keys.reason_id(connection, "base", "one", create=True), identities[0])
            self.assertEqual(keys.response_key(connection, "provider", "one", create=True), identities[1])
            self.assertEqual(keys.thread_key(connection, "one", create=True), identities[2])
            self.assertIsNone(keys.reason_id(connection, "base", "missing"))
            self.assertIsNone(keys.response_key(connection, "other", "one"))
            self.assertIsNone(keys.thread_key(connection, "missing"))
            for reverse in (keys.reason_for_id, keys.response_for_id, keys.thread_for_id):
                self.assertIsNone(reverse(connection, 2**62))
            self.assertEqual(connection.total_changes, changes)
        self.assertEqual(self.repository.path.read_bytes(), before)

    def test_new_key_requires_a_caller_writer_and_never_opens_one(self):
        with self.assertRaises(UsageError):
            with self.repository.connection() as connection:
                keys.reason_id(connection, "base", "missing", create=True)
        with self.repository.connection() as connection:
            self.assertIsNone(keys.reason_id(connection, "base", "missing"))
            self.assertEqual(connection.execute("SELECT count(*) FROM usage_reason_keys").fetchone()[0], 0)

    def test_rollback_and_id_reuse_never_leave_a_cached_mapping(self):
        for forward, reverse, first, other in (
                (keys.reason_id, keys.reason_for_id, ("base", "first"), ("base", "other")),
                (keys.response_key, keys.response_for_id, ("provider", "first"), ("provider", "other")),
                (keys.thread_key, keys.thread_for_id, ("first",), ("other",))):
            with self.subTest(family=forward.__name__):
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    with self.repository.connection(write=True) as connection:
                        rolled_back = forward(connection, *first, create=True)
                        raise RuntimeError("rollback")
                with self.repository.connection(write=True) as connection:
                    reused = forward(connection, *other, create=True)
                    self.assertEqual(reused, rolled_back)
                    self.assertIsNone(forward(connection, *first))
                    actual = forward(connection, *first, create=True)
                    self.assertNotEqual(actual, reused)
                    self.assertEqual(reverse(connection, reused), other[0] if len(other) == 1 else other)

    def test_busy_writer_retry_uses_committed_canonical_key_without_another_insert(self):
        other = Candidate(self.repository.path, *self.repository.basis)
        other.connection_timeout = 0
        with self.repository.connection(write=True) as connection:
            identity = keys.reason_id(connection, "base", "contended", create=True)
            with self.assertRaises(UsageError):
                with other.connection(write=True) as blocked:
                    keys.reason_id(blocked, "base", "contended", create=True)
        with other.connection(write=True) as connection:
            changes = connection.total_changes
            self.assertEqual(keys.reason_id(connection, "base", "contended", create=True), identity)
            self.assertEqual(connection.total_changes, changes)
            self.assertEqual(connection.execute("SELECT count(*) FROM usage_reason_keys").fetchone()[0], 1)

    def dictionary_database(self):
        connection = sqlite3.connect(self.root / "relations.sqlite")
        self.addCleanup(connection.close)
        connection.execute("PRAGMA foreign_keys=ON")
        with connection:
            for statement in keys.TABLES:
                connection.execute(statement)
            connection.execute("CREATE TABLE links(reason_id INTEGER REFERENCES usage_reason_keys(reason_id),"
                               "response_key INTEGER REFERENCES usage_response_keys(response_key))")
        return connection

    def test_dictionary_and_consumer_references_roll_back_in_the_same_transaction(self):
        connection = self.dictionary_database()
        with self.assertRaisesRegex(RuntimeError, "consumer failed"):
            with connection:
                connection.execute("BEGIN")
                reason = keys.reason_id(connection, "base", "one", create=True)
                response = keys.response_key(connection, "provider", "one", create=True)
                connection.execute("INSERT INTO links VALUES (?,?)", (reason, response))
                raise RuntimeError("consumer failed")
        self.assertIsNone(keys.reason_id(connection, "base", "one"))
        self.assertIsNone(keys.response_key(connection, "provider", "one"))
        self.assertEqual(connection.execute("SELECT count(*) FROM links").fetchone()[0], 0)
        with connection:
            connection.execute("BEGIN")
            reason = keys.reason_id(connection, "base", "one", create=True)
            response = keys.response_key(connection, "provider", "one", create=True)
            connection.execute("INSERT INTO links VALUES (?,?)", (reason, response))
        self.assertEqual(connection.execute("SELECT kind,origin,provider,response_id FROM links "
                         "JOIN usage_reason_keys USING(reason_id) JOIN usage_response_keys USING(response_key)").fetchone(),
                         ("base", "one", "provider", "one"))
        self.assertFalse(connection.execute("PRAGMA foreign_key_check").fetchall())

    def test_conflict_returns_the_actual_winner_not_last_insert_rowid(self):
        connection = self.dictionary_database()
        connection.execute("""CREATE TRIGGER winner BEFORE INSERT ON usage_reason_keys WHEN NEW.origin='raced'
            BEGIN INSERT INTO usage_reason_keys VALUES (777,NEW.kind,NEW.origin); END""")
        with connection:
            connection.execute("BEGIN")
            self.assertEqual(keys.reason_id(connection, "base", "raced", create=True), 777)
        self.assertEqual(keys.reason_for_id(connection, 777), ("base", "raced"))
        self.assertEqual(connection.execute("SELECT count(*) FROM usage_reason_keys").fetchone()[0], 1)

    def test_unrelated_insert_failure_is_not_silenced_and_retry_is_correct(self):
        connection = self.dictionary_database()
        connection.execute("CREATE TRIGGER fault AFTER INSERT ON usage_response_keys BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            with connection:
                connection.execute("BEGIN")
                keys.reason_id(connection, "base", "one", create=True)
                keys.response_key(connection, "provider", "one", create=True)
        self.assertIsNone(keys.reason_id(connection, "base", "one"))
        self.assertIsNone(keys.response_key(connection, "provider", "one"))
        connection.execute("DROP TRIGGER fault")
        with connection:
            connection.execute("BEGIN")
            identity = keys.response_key(connection, "provider", "one", create=True)
        self.assertEqual(keys.response_for_id(connection, identity), ("provider", "one"))

    def test_candidate_reentry_is_idempotent_and_old_reader_rejects_it_unchanged(self):
        before = self.repository.path.read_bytes()
        self.assertEqual(self.repository.initialize(), "current")
        self.assertEqual(self.repository.path.read_bytes(), before)
        with self.assertRaises(UsageError):
            Legacy(self.repository.path, *self.repository.basis).initialize()
        self.assertEqual(self.repository.path.read_bytes(), before)

    def test_legacy_reads_stay_unchanged_until_explicit_integer_migration(self):
        legacy = Legacy(self.root / "legacy.sqlite", *self.repository.basis)
        legacy.initialize()
        with legacy.connection(write=True) as connection:
            replace_contribution(connection, "base", "old", unknown=(("provider", "one"),))
        before = legacy.path.read_bytes()
        candidate = Candidate(legacy.path, *legacy.basis)
        with self.assertRaises(UsageError):
            with candidate.connection():
                pass
        self.assertEqual(legacy.path.read_bytes(), before)
        self.assertEqual(legacy.initialize(), "current")
        with legacy.connection() as connection:
            self.assertEqual(tuple(connection.execute("SELECT * FROM usage_reconcile_unknown").fetchone()),
                             ("base", "old", "provider", "one"))
            self.assertIsNone(connection.execute("SELECT 1 FROM sqlite_master WHERE name='usage_reason_keys'").fetchone())
            self.assertEqual(connection.execute("SELECT max(version) FROM usage_migrations").fetchone()[0], 10)
        self.assertEqual(candidate.initialize(), "migrated")
        with candidate.connection() as connection:
            self.assertEqual(tuple(connection.execute("SELECT kind,origin,provider,response_id FROM usage_reconcile_unknown "
                "JOIN usage_reason_keys USING(reason_id) JOIN usage_response_keys USING(response_key)").fetchone()),
                ("base", "old", "provider", "one"))

    def test_invalid_key_types_and_ids_do_not_write(self):
        with self.repository.connection(write=True) as connection:
            changes = connection.total_changes
            for value in (None, 1, True, b"text", "\ud800"):
                with self.subTest(value=repr(value)), self.assertRaises(UsageError):
                    keys.reason_id(connection, "base", value, create=True)
            for identity in (0, -1, True, 1.0, "1", 2**63):
                with self.subTest(identity=identity), self.assertRaises(UsageError):
                    keys.reason_for_id(connection, identity)
            self.assertEqual(connection.total_changes, changes)


class SQLiteURIRepresentationTests(unittest.TestCase):
    def test_unc_filename_uses_empty_authority_and_preserves_escaping_and_mode(self):
        path = mock.Mock()
        path.resolve.return_value = PureWindowsPath(r"\\server\share\dir #\value%25.sqlite")
        for mode in ("ro", "rw"):
            self.assertEqual(sqlite_connection._existing_uri(path, mode),
                             "file:////server/share/dir%20%23/value%2525.sqlite?mode=" + mode)
        path.resolve.assert_called_with(strict=False)

    def test_regular_paths_keep_their_uri_and_cannot_inject_mode(self):
        path = mock.Mock()
        for resolved in (PureWindowsPath("C:/data/db #.sqlite"), PurePosixPath("/data/db?mode=rwc")):
            path.resolve.return_value = resolved
            self.assertEqual(sqlite_connection._existing_uri(path, "ro"), resolved.as_uri() + "?mode=ro")
        with self.assertRaises(ValueError):
            sqlite_connection._existing_uri(path, "rwc")

    def test_existing_and_readonly_openers_preserve_access_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "db #.sqlite"
            with closing(sqlite_connection.connect(path)) as connection:
                connection.execute("CREATE TABLE sample(value)")
                connection.commit()
            with closing(sqlite_connection.connect_existing(path)) as connection:
                connection.execute("INSERT INTO sample VALUES (1)")
                connection.commit()
            before = path.read_bytes()
            with closing(sqlite_connection.connect_readonly(path)) as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM sample").fetchone()[0], 1)
                self.assertEqual(connection.execute("PRAGMA query_only").fetchone()[0], 1)
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("INSERT INTO sample VALUES (2)")
            self.assertEqual(path.read_bytes(), before)
            missing = path.with_name("missing.sqlite")
            with self.assertRaises(sqlite3.OperationalError):
                sqlite_connection.connect_existing(missing)
            with self.assertRaises(sqlite_connection.StorageError):
                sqlite_connection.connect_readonly(missing)
            self.assertFalse(missing.exists())


class ReleaseSnapshotScratchTests(unittest.TestCase):
    def test_explicit_temporary_parent_is_used_and_fixed_source_is_unchanged(self):
        from tools import release_contract_entry as entry
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            scratch = Path(temporary) / "scratch"
            source.mkdir()
            scratch.mkdir()
            content = b"fixed\n"
            (source / "item.txt").write_bytes(content)
            blob = hashlib.sha1(b"blob 6\0" + content).digest()
            tree = b"100644 item.txt\0" + blob
            expected = hashlib.sha1(b"tree " + str(len(tree)).encode() + b"\0" + tree).hexdigest()
            original = tempfile.TemporaryDirectory
            with mock.patch.object(entry.tempfile, "TemporaryDirectory", wraps=original) as create:
                self.assertEqual(entry.snapshot_tracked_paths(source, expected, scratch_root=scratch), ("item.txt",))
            self.assertEqual(create.call_args.kwargs["dir"], scratch.resolve())
            self.assertEqual(list(scratch.iterdir()), [])
            self.assertEqual([p.name for p in source.iterdir()], ["item.txt"])
            self.assertEqual((source / "item.txt").read_bytes(), content)

    def test_invalid_temporary_parent_stops_before_git_or_file_publication(self):
        from tools import release_contract_entry as entry
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "source"
            source.mkdir()
            nested = source / "scratch"
            nested.mkdir()
            file = Path(temporary) / "file"
            file.write_bytes(b"preserve")
            for parent in (Path("relative"), source, nested, file, Path(temporary) / "missing"):
                with self.subTest(parent=str(parent)), mock.patch.object(entry.subprocess, "run") as run:
                    with self.assertRaisesRegex(entry.SnapshotInventoryError, "invalid_scratch_root"):
                        entry.snapshot_tracked_paths(source, "0" * 40, scratch_root=parent)
                    run.assert_not_called()
            self.assertEqual(file.read_bytes(), b"preserve")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Run integer-key tests with an explicit scratch root")
    parser.add_argument("--scratch-root", type=Path, required=True)
    arguments = parser.parse_args()
    if not arguments.scratch_root.is_absolute():
        parser.error("scratch root must be absolute")
    scratch = arguments.scratch_root.resolve(strict=True)
    if not scratch.is_dir():
        parser.error("scratch root must be an existing directory")
    for name in ("TEMP", "TMP", "SQLITE_TMPDIR"):
        os.environ[name] = str(scratch)
    tempfile.tempdir = str(scratch)
    unittest.main(module="tests.test_usage_integer_keys", argv=[sys.argv[0], "-v"])
