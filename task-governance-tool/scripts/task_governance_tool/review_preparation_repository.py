"""Immutable ready handoff locations in the resolver-owned operational store.

This repository stores structural references, never Packets or result bodies.
It neither reads reviewed material nor admits host/Git effects. Callers validate
the physical publication and current core basis before acquiring this writer.
"""

from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
import os

from . import review_continuation as values
from .review_wait_runtime.review_wait_repository import ReviewWaitRepository, RepositoryError, _missing, _identity
from .storage import validate_utc_timestamp


RECORD_LIMIT = 32768
_SCHEMA = {
    "schema_history": "CREATE TABLE schema_history (version INTEGER PRIMARY KEY CHECK(version = 1), migration_name TEXT NOT NULL CHECK(migration_name = 'review-preparation-v1'))",
    "preparations": "CREATE TABLE preparations (preparation_id TEXT PRIMARY KEY NOT NULL, record_json TEXT NOT NULL CHECK(length(CAST(record_json AS BLOB)) <= 32768))",
    "current": "CREATE TABLE current (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), preparation_id TEXT NOT NULL REFERENCES preparations(preparation_id))",
    "preparations_no_update": "CREATE TRIGGER preparations_no_update BEFORE UPDATE ON preparations BEGIN SELECT RAISE(ABORT, 'immutable preparation'); END",
    "preparations_no_delete": "CREATE TRIGGER preparations_no_delete BEFORE DELETE ON preparations BEGIN SELECT RAISE(ABORT, 'immutable preparation'); END",
}


@dataclass(frozen=True)
class PreparationRecord:
    version: int
    preparation_id: str
    basis: dict
    route: str
    packet_path: str
    packet_digest: str
    result_paths: tuple[str, ...]
    finalization_store: str | None
    created_at: str
    collection_bases: tuple[dict, ...] = ()
    worker_attempt_id: str | None = None

    def __post_init__(self):
        try:
            if type(self.version) is not int or self.version not in (1, 2) or not values.identifier(self.preparation_id, "tg_review_preparation_"):
                raise ValueError
            object.__setattr__(self, "basis", values.validate_basis(self.basis))
            if self.route not in ("manual", "integrated") or not values._digest(self.packet_digest):
                raise ValueError
            if type(self.result_paths) is not tuple or not 1 <= len(self.result_paths) <= 8:
                raise ValueError
            if type(self.collection_bases) is not tuple:
                raise ValueError
            if self.version == 1:
                if self.collection_bases:
                    raise ValueError
            else:
                from .review_answer_values import validate_basis
                if len(self.collection_bases) != len(self.result_paths):
                    raise ValueError
                collection = tuple(validate_basis(row) for row in self.collection_bases)
                if any(row["preparation_id"] != self.preparation_id or row["execution_basis"] != self.basis
                    or row["route"] != self.route or row["continuation"] is not None
                    or row["packet_digest"] != "sha256:" + self.packet_digest for row in collection):
                    raise ValueError
                object.__setattr__(self, "collection_bases", collection)
            if self.worker_attempt_id is not None and (
                    self.version != 2 or self.route != "integrated" or any(row["version"] != 2 for row in self.collection_bases)
                    or not values.identifier(self.worker_attempt_id, "tg_verification_runner_attempt_")):
                raise ValueError
            paths = (self.packet_path, *self.result_paths)
            if len(set(paths)) != len(paths):
                raise ValueError
            # Reuse the existing portable structural rules without filesystem
            # inspection. The composition owns ignore and physical-file checks.
            from pathlib import Path
            from .review_handoff_transport import relative_path
            for path in paths:
                if type(path) is not str or not path.endswith(".json"):
                    raise ValueError
                relative_path(Path("structural-root"), path)
            validate_utc_timestamp(self.created_at, field="review preparation creation time")
            digest = sha256((self.basis["parent_session_id"] + ":" + self.basis["task_id"]).encode("ascii")).hexdigest()
            expected = f"finalize-{digest}-{self.basis['target_generation']}.sqlite"
            if ((self.route == "manual" and self.finalization_store is not None)
                or (self.route == "integrated" and (self.finalization_store != expected or self.basis["target_kind"] != "git_snapshot"))):
                raise ValueError
        except Exception:
            raise RepositoryError("invalid_snapshot") from None


def _encode(record):
    if type(record) is not PreparationRecord:
        raise RepositoryError("invalid_snapshot")
    record = PreparationRecord(**asdict(record))
    value = asdict(record)
    if record.version == 1:
        del value["collection_bases"]  # Preserve exact issued legacy bytes.
    if record.worker_attempt_id is None:
        del value["worker_attempt_id"]
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(raw.encode("utf-8")) > RECORD_LIMIT:
        raise RepositoryError("invalid_snapshot")
    return raw


def _decode(raw):
    try:
        value = json.loads(raw)
        if type(value) is not dict:
            raise ValueError
        expected = set(PreparationRecord.__dataclass_fields__)
        if "worker_attempt_id" not in value:
            expected.remove("worker_attempt_id")
        if value.get("version") == 1:
            expected.remove("collection_bases")
        if set(value) != expected:
            raise ValueError
        value["result_paths"] = tuple(value["result_paths"])
        if "collection_bases" in value:
            if type(value["collection_bases"]) is not list:
                raise ValueError
            value["collection_bases"] = tuple(value["collection_bases"])
        record = PreparationRecord(**value)
        if _encode(record) != raw:
            raise ValueError
        return record
    except (ValueError, KeyError, TypeError, RecursionError, RepositoryError):
        raise RepositoryError("state_unreadable") from None


@dataclass
class PreparationPublication:
    """One in-process locator publication and its known unissued files."""

    repository: "PreparationRepository"
    record: PreparationRecord
    lock_identity: tuple[int, int] | None = None
    empty_database_identity: tuple[int, int] | None = None
    replacement_identity: tuple[tuple[int, int], tuple[int, int]] | None = None
    write_started: bool = False


class PreparationRepository(ReviewWaitRepository):
    @staticmethod
    def _schema(connection):
        expected = sorted(("trigger" if sql.startswith("CREATE TRIGGER") else "table", name,
                           "preparations" if sql.startswith("CREATE TRIGGER") else name, sql)
                          for name, sql in _SCHEMA.items())
        actual = connection.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name").fetchall()
        if (actual != expected or connection.execute("PRAGMA user_version").fetchone() != (1,)
            or connection.execute("SELECT * FROM schema_history").fetchall() != [(1, "review-preparation-v1")]):
            raise RepositoryError("state_unreadable")

    @staticmethod
    def _record(connection, preparation_id, *, missing_ok=False):
        if not values.identifier(preparation_id, "tg_review_preparation_"):
            raise RepositoryError("state_unreadable")
        row = connection.execute("SELECT preparation_id,record_json FROM preparations WHERE preparation_id=?",
            (preparation_id,)).fetchone()
        if row is None and missing_ok:
            return None
        if row is None or type(row[0]) is not str or type(row[1]) is not str:
            raise RepositoryError("state_unreadable")
        record = _decode(row[1])
        if record.preparation_id != row[0]:
            raise RepositoryError("state_unreadable")
        return record

    @classmethod
    def _load_current(cls, connection):
        """Admit the current pointer and its complete immutable root only."""
        cls._schema(connection)
        rows = connection.execute("SELECT singleton,preparation_id FROM current").fetchall()
        if len(rows) != 1 or type(rows[0][0]) is not int or rows[0][0] != 1:
            raise RepositoryError("state_unreadable")
        return cls._record(connection, rows[0][1])

    @classmethod
    def _load(cls, connection):
        """Explicit complete history/acceptance; never a current-read shortcut."""
        cls._schema(connection)
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise RepositoryError("state_unreadable")
        rows = connection.execute("SELECT preparation_id,record_json FROM preparations ORDER BY preparation_id").fetchall()
        records = tuple(_decode(row[1]) for row in rows)
        if not records or any(row[0] != record.preparation_id for row, record in zip(rows, records)):
            raise RepositoryError("state_unreadable")
        roots = {(row.basis["project_id"], row.basis["task_id"], row.basis["parent_session_id"], row.basis["target_generation"]) for row in records}
        current = connection.execute("SELECT singleton,preparation_id FROM current").fetchall()
        if len(roots) != 1 or len(current) != 1 or current[0][0] != 1 or current[0][1] not in {row.preparation_id for row in records}:
            raise RepositoryError("state_unreadable")
        return records, next(row for row in records if row.preparation_id == current[0][1])

    def read(self):
        """Explicit full-history consumer, retaining its original contract."""
        with self._connection() as connection:
            return self._load(connection)

    def read_current(self, *, observation=False):
        with self.current_snapshot(observation=observation) as current:
            return current

    def read_issued(self, preparation_id):
        """Observe the immutable original row selected by a retained operation."""
        with self._connection(observation=True) as connection:
            self._schema(connection)
            return self._record(connection, preparation_id)

    @contextmanager
    def current_snapshot(self, *, observation=False):
        with self._connection(observation=observation) as connection:
            yield self._load_current(connection)

    def is_unissued(self):
        """Only absence or a validated empty first-publication file is unissued."""
        if _missing(self.path):
            if not self._initial_sidecars_absent():
                raise RepositoryError("state_unreadable")
            return True
        return self._empty_initial_file() is not None

    @contextmanager
    def _publication_write(self, publication, *, confirm_rollback):
        refused = None
        try:
            with self._connection(write=True) as connection:
                def confirm(before_commit):
                    nonlocal refused
                    if before_commit is None:
                        return
                    try:
                        before_commit()
                    except Exception as error:
                        if publication is not None:
                            if not connection.in_transaction:
                                raise RepositoryError("state_unreadable") from None
                            connection.rollback()
                            if connection.in_transaction:
                                raise RepositoryError("state_unreadable") from None
                            refused = error
                        raise
                yield connection, confirm
        except Exception as error:
            # Only this exact refusal can have bypassed commit and survived
            # a successful rollback and connection close.
            if error is refused:
                confirm_rollback()
                publication.write_started = False
            raise

    @contextmanager
    def serial(self, *, initial=None, admit=nullcontext, recover_unissued=False, write_scope=nullcontext,
               publication=None):
        fresh = _missing(self.path)
        if publication is not None and (publication.repository is not self or recover_unissued
                or publication.write_started or initial is not None and initial != publication.record):
            raise RepositoryError("state_unreadable")
        retained_lock = publication.lock_identity if publication is not None else None
        retained_empty = publication.empty_database_identity if publication is not None else None
        if retained_lock is not None and (initial is None or fresh != (retained_empty is None)):
            raise RepositoryError("state_unreadable")
        if fresh and (initial is None or not recover_unissued and retained_lock is None and not _missing(self.lock_path)):
            raise RepositoryError("state_unreadable")
        payload = _encode(initial) if initial is not None else None
        lease_options = {"create_lock": initial is not None and (not recover_unissued or fresh)}
        if initial is not None and publication is not None:
            if retained_lock is None and not fresh:
                raise RepositoryError("state_unreadable")
            lease_options = {"create_lock": retained_lock is None}
            if retained_lock is None:
                lease_options["new_only"] = True
        with write_scope(), self._lease(**lease_options) as lease:
            if initial is not None and publication is not None:
                if (retained_lock is not None and lease._identity != retained_lock
                        or _missing(self.path) != fresh or not self._initial_sidecars_absent()):
                    raise RepositoryError("state_unreadable")
                publication.lock_identity = lease._identity
            # Keep admission through the initial pointer commit. Recovery can
            # validate its finalization intent here, after preparation admission.
            with admit() or nullcontext() as before_commit:
                empty = None
                if _missing(self.path):
                    if not fresh or initial is None or recover_unissued and not self._initial_sidecars_absent():
                        raise RepositoryError("state_unreadable")
                    if publication is not None:
                        publication.write_started = True
                    descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
                    try:
                        if publication is not None:
                            lease._database_identity = _identity(os.fstat(descriptor))
                    finally:
                        os.close(descriptor)
                elif initial is not None:
                    if fresh or not (recover_unissued or retained_empty is not None):
                        raise RepositoryError("state_exists")
                    empty = self._empty_initial_file()
                    if empty is None or retained_empty is not None and _identity(empty) != retained_empty:
                        raise RepositoryError("state_exists")
                    if publication is not None:
                        publication.write_started = True
                        lease._database_identity = retained_empty
                if initial is not None:
                    if publication is not None:
                        lease._check()

                    def confirm_rollback():
                        lease._check()
                        observed = self._empty_initial_file()
                        if observed is None or _identity(observed) != lease._database_identity:
                            raise RepositoryError("state_unreadable")
                        publication.empty_database_identity = _identity(observed)

                    with self._publication_write(publication, confirm_rollback=confirm_rollback) as (connection, confirm):
                        if empty is not None:
                            self._recheck_empty_initial_file(connection, empty)
                        connection.execute("PRAGMA foreign_keys=ON")
                        for statement in _SCHEMA.values():
                            connection.execute(statement)
                        connection.execute("PRAGMA user_version=1")
                        connection.execute("INSERT INTO schema_history VALUES (1,'review-preparation-v1')")
                        connection.execute("INSERT INTO preparations VALUES (?,?)", (initial.preparation_id, payload))
                        connection.execute("INSERT INTO current VALUES (1,?)", (initial.preparation_id,))
                        self._load(connection)
                        confirm(before_commit)
            lease._database_identity = _identity(self._inspect())
            lease._check()
            if publication is not None and publication.replacement_identity is not None:
                if publication.replacement_identity != (lease._identity, lease._database_identity):
                    raise RepositoryError("state_unreadable")
            self.read_current()
            yield lease
            lease._check()

    def publish(self, lease, record, *, before_commit=None, publication=None):
        payload = _encode(record)
        lease._check()
        if publication is not None and (publication.repository is not self or publication.record != record
                or publication.write_started or publication.lock_identity is not None):
            raise RepositoryError("state_unreadable")

        def confirm_rollback():
            lease._check()
            with self._connection(observation=True) as connection:
                if (self._load_current(connection) != current
                        or self._record(connection, record.preparation_id, missing_ok=True) is not None):
                    raise RepositoryError("state_unreadable")
            lease._check()
            publication.replacement_identity = lease._identity, lease._database_identity

        with self._publication_write(publication, confirm_rollback=confirm_rollback) as (connection, confirm):
            current = self._load_current(connection)
            # This store's path binds the root. A new explicit preparation may
            # change conditions, but cannot adopt a different root identity.
            keys = ("project_id", "task_id", "parent_session_id", "target_generation")
            if any(record.basis[key] != current.basis[key] for key in keys):
                raise RepositoryError("binding_mismatch")
            old = current if record.preparation_id == current.preparation_id else self._record(
                connection, record.preparation_id, missing_ok=True)
            if old is not None:
                if _encode(old) != payload or current.preparation_id != old.preparation_id:
                    raise RepositoryError("state_transition_invalid")
                # A known publication does not rerun pre-commit or move a pointer backwards.
                return old
            if publication is not None:
                publication.write_started = True
            connection.execute("INSERT INTO preparations VALUES (?,?)", (record.preparation_id, payload))
            connection.execute("UPDATE current SET preparation_id=? WHERE singleton=1", (record.preparation_id,))
            if self._load_current(connection) != record:
                raise RepositoryError("state_unreadable")
            confirm(before_commit)
        return record
