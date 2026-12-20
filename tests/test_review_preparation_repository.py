"""Isolated physical operational stores: immutable locations and atomic pointer."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager, nullcontext
from hashlib import sha256
from pathlib import Path
from unittest import mock

from tests.test_review_continuation import basis, ident
from task_governance_tool.review_preparation_repository import PreparationPublication, PreparationRecord, PreparationRepository, _encode
from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError


def record(index=1, **changes):
    data = dict(version=1, preparation_id=ident("tg_review_preparation_", index), basis=basis(), route="manual",
        packet_path=f"reviews/g{index}/packet.json", packet_digest="a" * 64,
        result_paths=(f"reviews/g{index}/a.json", f"reviews/g{index}/b.json"), finalization_store=None,
        created_at="2026-10-14T00:00:00Z")
    data.update(changes)
    return PreparationRecord(**data)


class PreparationRepositoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="taskgov-preparation-")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name).resolve() / "preparation.sqlite"
        self.repo = PreparationRepository(self.path)

    def initialize(self):
        with self.repo.serial(initial=record()):
            pass

    def test_initial_precommit_refusal_rolls_back_the_preparation_and_pointer(self):
        current = record()
        observations = []
        load = self.repo._load

        def provisional(connection):
            saved = load(connection)
            observations.append((saved, connection.in_transaction))
            return saved

        def refuse():
            self.assertEqual(observations, [(((current,), current), True)])
            raise RepositoryError("binding_mismatch")

        with mock.patch.object(self.repo, "_load", side_effect=provisional):
            with self.assertRaisesRegex(RepositoryError, "binding_mismatch"):
                with self.repo.serial(initial=current, admit=lambda: nullcontext(refuse), recover_unissued=True):
                    self.fail("the refused preparation reached publication")
        self.assertTrue(self.repo.is_unissued())
        self.assertEqual(self.path.read_bytes(), b"")
        with self.repo.serial(initial=current, recover_unissued=True):
            pass
        self.assertEqual(self.repo.read(), ((current,), current))

    def test_first_publication_reuses_only_its_confirmed_rollback(self):
        planned = record()

        def refuse():
            raise RepositoryError("binding_mismatch")

        for replace_database in (False, True):
            with self.subTest(replace_database=replace_database):
                repo = PreparationRepository(self.path.with_name(f"rollback-{replace_database}.sqlite"))
                pending = PreparationPublication(repo, planned)
                with (
                    self.assertRaisesRegex(RepositoryError, "binding_mismatch"),
                    repo.serial(initial=planned, publication=pending, admit=lambda: nullcontext(refuse)),
                ):
                    self.fail("a refused pre-commit must not publish")
                self.assertFalse(pending.write_started)
                self.assertTrue(repo.is_unissued())
                db = repo.path.stat()
                self.assertEqual(pending.empty_database_identity, (db.st_dev, db.st_ino))
                for outsider in (None, PreparationPublication(repo, planned)):
                    with self.assertRaises(RepositoryError), repo.serial(initial=planned, publication=outsider):
                        self.fail("an unrelated normal publication cannot adopt the exact empty database")
                if replace_database:
                    other = repo.path.with_suffix(".replacement")
                    other.write_bytes(b"")
                    other.replace(repo.path)
                    with self.assertRaises(RepositoryError), repo.serial(initial=planned, publication=pending):
                        self.fail("the same invocation cannot adopt a replaced database")
                    self.assertEqual(repo.path.read_bytes(), b"")
                else:
                    with repo.serial(initial=planned, publication=pending):
                        pass
                    self.assertEqual(repo.path.stat().st_ino, db.st_ino)
                    self.assertEqual(repo.read(), ((planned,), planned))

    def test_unconfirmed_transaction_or_release_never_authorizes_renewal(self):
        class FailedRollback:
            def __init__(self, connection):
                self.connection = connection

            def __getattr__(self, name):
                return getattr(self.connection, name)

            def rollback(self):
                raise sqlite3.OperationalError("fixture rollback failure")

        def refuse():
            raise RepositoryError("binding_mismatch")

        for mode in ("rollback", "close", "commit", "lease_release"):
            with self.subTest(mode=mode):
                planned = record()
                repo = PreparationRepository(self.path.with_name(f"uncertain-{mode}.sqlite"))
                pending = PreparationPublication(repo, planned)
                connect, lease = repo._connection, repo._lease

                @contextmanager
                def connection(**options):
                    wrote = options.get("write", False)
                    try:
                        with connect(**options) as raw:
                            yield FailedRollback(raw) if mode == "rollback" and wrote else raw
                    except RepositoryError as error:
                        if mode == "close" and wrote:
                            raise RepositoryError("state_unreadable") from error
                        raise
                    if mode == "commit" and wrote:
                        raise RepositoryError("state_unreadable")

                @contextmanager
                def releasing(**options):
                    try:
                        with lease(**options) as held:
                            yield held
                    except RepositoryError as error:
                        if mode == "lease_release":
                            raise RepositoryError("state_unreadable") from error
                        raise

                admit = nullcontext if mode == "commit" else lambda: nullcontext(refuse)
                with (mock.patch.object(repo, "_connection", connection), mock.patch.object(repo, "_lease", releasing),
                      self.assertRaisesRegex(RepositoryError, "state_unreadable")):
                    with repo.serial(initial=planned, publication=pending, admit=admit):
                        self.fail("uncertain completion must not produce an accepted locator")
                if mode != "lease_release":
                    self.assertTrue(pending.write_started)
                    self.assertIsNone(pending.empty_database_identity)
                if mode == "commit":
                    self.assertEqual(repo.read(), ((planned,), planned))

    def test_read_is_write_free_and_publish_retains_every_prior_location(self):
        self.initialize()
        before = self.path.read_bytes()
        rows, current = self.repo.read()
        self.assertEqual((rows, current), ((record(),), record()))
        self.assertEqual(self.path.read_bytes(), before)
        with self.repo.serial() as lease:
            self.repo.publish(lease, record(2))
        rows, current = self.repo.read()
        self.assertEqual(rows, (record(), record(2)))
        self.assertEqual(current, record(2))
        with self.repo.serial() as lease:
            self.assertEqual(self.repo.publish(lease, record(2)), record(2))
            with self.assertRaises(RepositoryError):
                self.repo.publish(lease, record())
        self.assertEqual(self.repo.read()[1], record(2))

    def test_changed_root_or_conflicting_identity_never_advances_pointer(self):
        self.initialize()
        with self.repo.serial() as lease:
            for changed in (record(2, basis=basis(target_generation=2)), record(packet_digest="b" * 64)):
                with self.subTest(changed=changed), self.assertRaises(RepositoryError):
                    self.repo.publish(lease, changed)
        self.assertEqual(self.repo.read(), ((record(),), record()))

    def test_publication_failure_rolls_back_row_and_pointer(self):
        self.initialize()
        load = self.repo._load_current
        observations = []
        def fail_after_publication(connection):
            result = load(connection)
            observations.append(result)
            if result.preparation_id == record(2).preparation_id:
                raise RepositoryError("state_unreadable")
            return result
        with self.repo.serial() as lease:
            with mock.patch.object(self.repo, "_load_current", side_effect=fail_after_publication):
                with self.assertRaises(RepositoryError):
                    self.repo.publish(lease, record(2))
        self.assertEqual(observations[-1], record(2))
        self.assertEqual(self.repo.read(), ((record(),), record()))

    def test_current_read_and_publication_do_not_decode_unconsumed_history(self):
        from task_governance_tool import review_preparation_repository as preparation
        self.initialize()
        with self.repo.serial() as lease:
            for index in range(2, 32):
                self.repo.publish(lease, record(index))
        original = self.path.read_bytes()
        with mock.patch.object(preparation, "_decode", wraps=preparation._decode) as decode:
            self.assertEqual(self.repo.read_current(), record(31))
            self.assertEqual(decode.call_count, 1)
        self.assertEqual(self.path.read_bytes(), original)
        with self.repo.serial() as lease:
            with mock.patch.object(preparation, "_decode", wraps=preparation._decode) as decode:
                self.repo.publish(lease, record(32))
                self.assertEqual(decode.call_count, 2)
        with mock.patch.object(preparation, "_decode", wraps=preparation._decode) as decode:
            rows, current = self.repo.read()
            self.assertEqual((len(rows), current), (32, record(32)))
            self.assertEqual(decode.call_count, 32)

    def test_unrelated_invalid_history_is_rejected_when_explicitly_consumed(self):
        self.initialize()
        with self.repo.serial() as lease:
            self.repo.publish(lease, record(2))
        # Restore the exact trigger after fault injection: schema checks remain.
        from task_governance_tool.review_preparation_repository import _SCHEMA
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("DROP TRIGGER preparations_no_update")
            connection.execute("UPDATE preparations SET record_json='{}' WHERE preparation_id=?",
                (record().preparation_id,))
            connection.execute(_SCHEMA["preparations_no_update"])
        before = self.path.read_bytes()
        self.assertEqual(self.repo.read_current(), record(2))
        with self.assertRaises(RepositoryError):
            self.repo.read()
        with self.repo.serial() as lease, self.assertRaises(RepositoryError):
            self.repo.publish(lease, record())  # The requested old ID is consumed.
        self.assertEqual(self.path.read_bytes(), before)

    def test_current_pointer_and_selected_root_corruption_remain_rejected(self):
        self.initialize()
        original = self.path.read_bytes()
        from task_governance_tool.review_preparation_repository import _SCHEMA
        mutations = (("UPDATE current SET preparation_id='missing'",),
            ("DELETE FROM current",), ("PRAGMA user_version=2",),
            ("DROP TRIGGER preparations_no_update", "UPDATE preparations SET record_json='{}'",
             _SCHEMA["preparations_no_update"]))
        for statements in mutations:
            with self.subTest(statements=statements):
                self.path.write_bytes(original)
                with closing(sqlite3.connect(self.path)) as connection, connection:
                    for statement in statements:
                        connection.execute(statement)
                before = self.path.read_bytes()
                with self.assertRaises(RepositoryError):
                    self.repo.read_current()
                self.assertEqual(self.path.read_bytes(), before)

    def test_dangling_pointer_unknown_schema_and_noncanonical_record_reject_read(self):
        self.initialize()
        before = self.path.read_bytes()
        mutations = ("UPDATE current SET preparation_id='missing'", "PRAGMA user_version=2",
                     "DROP TRIGGER preparations_no_update")
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.path.write_bytes(before)
                with closing(sqlite3.connect(self.path)) as connection, connection:
                    connection.execute(mutation)
                changed = self.path.read_bytes()
                with self.assertRaises(RepositoryError):
                    self.repo.read()
                self.assertEqual(self.path.read_bytes(), changed)

    def test_sql_guards_keep_saved_records_immutable(self):
        self.initialize()
        with closing(sqlite3.connect(self.path)) as connection, connection:
            for statement in ("UPDATE preparations SET record_json='{}'", "DELETE FROM preparations"):
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(statement)

    def test_failed_admission_never_publishes_first_or_replaces_prior_pointer(self):
        def reject():
            raise RepositoryError("binding_mismatch")
        with self.assertRaises(RepositoryError):
            with self.repo.serial(initial=record(), admit=reject):
                self.fail("admission cannot yield")
        self.assertFalse(self.path.exists())
        # A separate physical store tests failure against existing ready state.
        self.repo = PreparationRepository(self.path.with_name("existing.sqlite"))
        with self.repo.serial(initial=record()):
            pass
        before = self.repo.path.read_bytes()
        with self.assertRaises(RepositoryError):
            with self.repo.serial(admit=reject) as lease:
                self.repo.publish(lease, record(2))
        self.assertEqual(self.repo.path.read_bytes(), before)

    def test_retry_owns_only_its_exact_fresh_lock_before_database_creation(self):
        planned = record()

        def interrupt():
            raise RepositoryError("binding_mismatch")

        for mode in ("resume", "replacement_lock", "unexpected_sidecar"):
            with self.subTest(mode=mode):
                repo = PreparationRepository(self.path.with_name(mode + ".sqlite"))
                pending = PreparationPublication(repo, planned)
                with self.assertRaisesRegex(RepositoryError, "binding_mismatch"):
                    with repo.serial(initial=planned, publication=pending, admit=interrupt):
                        self.fail("no locator write may follow a rejected admission")
                self.assertFalse(repo.path.exists())
                self.assertFalse(pending.write_started)
                initial_lock = repo.lock_path.stat()
                self.assertEqual(pending.lock_identity, (initial_lock.st_dev, initial_lock.st_ino))
                for unrelated in (None, PreparationPublication(repo, planned)):
                    with (
                        self.assertRaisesRegex(RepositoryError, "state_unreadable"),
                        repo.serial(initial=planned, publication=unrelated),
                    ):
                        self.fail("an unrelated invocation cannot adopt a lock-only path")
                if mode == "resume":
                    with repo.serial(initial=planned, publication=pending):
                        pass
                    self.assertTrue(pending.write_started)
                    self.assertEqual(repo.read()[1], planned)
                    self.assertTrue(repo.lock_path.stat().st_ino == initial_lock.st_ino)
                    continue
                if mode == "replacement_lock":
                    other = repo.lock_path.with_suffix(".replacement")
                    other.write_bytes(repo.lock_path.read_bytes())
                    other.replace(repo.lock_path)
                else:
                    repo.path.with_name(repo.path.name + "-journal").write_bytes(b"unrecognized transaction")
                with (
                    self.assertRaisesRegex(RepositoryError, "state_unreadable"),
                    repo.serial(initial=planned, publication=pending),
                ):
                    self.fail("replaced locks and unknown sidecars cannot be adopted")
                self.assertFalse(repo.path.exists())

    def test_first_publication_reuses_only_proven_unissued_files(self):
        with mock.patch.object(self.repo, "_connection", side_effect=RepositoryError("state_unreadable")):
            with self.assertRaises(RepositoryError), self.repo.serial(initial=record()):
                self.fail("interrupted initialization cannot publish")
        empty = self.path.stat()
        lock = self.repo.lock_path.stat()
        self.assertEqual(self.path.read_bytes(), b"")
        self.assertTrue(self.repo.is_unissued())
        with self.assertRaises(RepositoryError), self.repo.serial(initial=record()):
            self.fail("ordinary initialization cannot take over an existing file")
        sidecar = self.path.with_name(self.path.name + "-journal")
        sidecar.write_bytes(b"unknown prior transaction")
        with self.assertRaises(RepositoryError), self.repo.serial(initial=record(), recover_unissued=True):
            self.fail("unknown journal prevents recovery")
        self.assertEqual(sidecar.read_bytes(), b"unknown prior transaction")
        self.assertEqual(self.path.read_bytes(), b"")
        sidecar.unlink()
        with self.repo.serial(initial=record(), recover_unissued=True):
            pass
        self.assertEqual(self.repo.read(), ((record(),), record()))
        self.assertEqual((self.path.stat().st_ino, self.repo.lock_path.stat().st_ino), (empty.st_ino, lock.st_ino))
        with self.assertRaises(RepositoryError), self.repo.serial(initial=record(2), recover_unissued=True):
            self.fail("published preparation cannot be replaced by recovery")
        self.assertEqual(self.repo.read(), ((record(),), record()))

    def test_integrated_identity_is_exact_and_cannot_promote_manual_route(self):
        value = basis()
        digest = sha256((value["parent_session_id"] + ":" + value["task_id"]).encode()).hexdigest()
        expected = f"finalize-{digest}-1.sqlite"
        self.assertEqual(record(route="integrated", finalization_store=expected).finalization_store, expected)
        for changes in (dict(finalization_store=expected), dict(route="integrated"),
                        dict(route="integrated", finalization_store=expected.replace("-1.sqlite", "-2.sqlite"))):
            with self.subTest(changes=changes), self.assertRaises(RepositoryError):
                record(**changes)

    def test_closed_record_paths_encoding_and_size(self):
        for changes in (dict(version=True), dict(result_paths=("reviews/g1/packet.json",)),
                        dict(packet_path=".taskgov/packet.json"), dict(packet_path="reviews/../packet.json"),
                        dict(created_at="later"), dict(packet_digest="sha256:" + "a" * 64)):
            with self.subTest(changes=changes), self.assertRaises(RepositoryError):
                record(**changes)
        value = record(packet_path="reviews/日本語.json")
        self.assertEqual(json.loads(_encode(value))["packet_path"], "reviews/日本語.json")
        with self.assertRaises(RepositoryError):
            _encode(record(result_paths=tuple("reviews/" + "日" * 1300 + str(i) + ".json" for i in range(8))))


if __name__ == "__main__":
    unittest.main()
