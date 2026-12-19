"""Configured SQLite connections and sanitized low-level operational errors.

Callers own schema/identity admission, writers, and connection lifetime. The
read-only opener starts the existing query-only snapshot and closes on failure.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from task_governance_tool.ordering import LANE_SQL_FUNCTION, canonical_lane
from task_governance_tool.sqlite_transaction_trace import connect_traced
from task_governance_tool.sqlite_file_access import file_reader
from task_governance_tool.state_paths import observed_path_exists, record_path_read_error, record_unavailable_path_read


VERIFICATION_SPECIFIED_SQL_FUNCTION = "taskgov_verification_specified"


UNSUPPORTED_JOURNAL_MODE_MESSAGE = (
    "task database uses unsupported WAL journal mode"
)


DATABASE_BUSY_MESSAGE = "task database is busy; run the command again later"


@dataclass
class _ReadObservation:
    nonblocking: bool
    busy: bool = False


_read_observation = ContextVar("sqlite_read_observation", default=None)


@contextmanager
def observe_read_contention(*, nonblocking=False):
    """Keep confirmed read contention visible across sanitized authorization checks."""
    parent = current_read_observation()
    observation = _ReadObservation(nonblocking or (parent is not None and parent.nonblocking))
    token = _read_observation.set(observation)
    try:
        yield observation
    finally:
        _read_observation.reset(token)
        if observation.busy and parent is not None:
            parent.busy = True


def nonblocking_read_observation():
    return observe_read_contention(nonblocking=True)


def current_read_observation():
    return _read_observation.get()


class StorageError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ReadOnlyDatabaseBusy(StorageError):
    """A native SQLITE_BUSY from a read-only operation, with no write to replay."""

    def __init__(self):
        super().__init__("database_busy", DATABASE_BUSY_MESSAGE)


@contextmanager
def canonical_restore_guard(target, *, restoring=False):
    """Serialize fixed DB restoration with effects based on an open core read.

    Windows already denies moving the open SQLite file. On POSIX the DB can
    change inode, but fixed recovery publishes into the same physical parent.
    Separate directory opens coordinate threads and processes without creating
    a lock file or contending with ordinary backup. Private DBs have no Setup
    publication into their path.
    """
    if os.name != "posix" or not target.canonical_fixed:
        yield
        return

    import fcntl

    directory = target.db_path.parent
    descriptor = None
    try:
        try:
            descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            mode = fcntl.LOCK_EX if restoring else fcntl.LOCK_SH
            fcntl.flock(descriptor, mode | fcntl.LOCK_NB)
            if not os.path.samestat(os.fstat(descriptor), directory.lstat()):
                raise OSError("database parent changed")
        except BlockingIOError as exc:
            raise StorageError("database_busy", DATABASE_BUSY_MESSAGE) from exc
        except OSError as exc:
            record_path_read_error(exc)
            raise StorageError("project_state_unreadable", "could not guard the database directory") from exc
        yield
    finally:
        if descriptor is not None:
            os.close(descriptor)  # Releases this open file description's flock.


def verification_expectation_is_specified(exact_text: object) -> int:
    """Mirror the public Python whitespace classification inside SQLite."""

    return int(isinstance(exact_text, str) and bool(exact_text.strip()))


def configure_connection(connection: sqlite3.Connection) -> sqlite3.Connection:
    connection.row_factory = sqlite3.Row
    connection.create_function(
        LANE_SQL_FUNCTION,
        1,
        canonical_lane,
        deterministic=True,
    )
    connection.create_function(
        VERIFICATION_SPECIFIED_SQL_FUNCTION,
        1,
        verification_expectation_is_specified,
        deterministic=True,
    )
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _primary_error_code(exc):
    code = getattr(exc, "sqlite_errorcode", None)
    return (code & 0xFF) if isinstance(code, int) else None


def is_native_sqlite_busy(exc: sqlite3.Error) -> bool:
    """Only native BUSY, including extended codes, certifies ordinary lock contention."""
    return _primary_error_code(exc) == sqlite3.SQLITE_BUSY


def is_confirmed_read_busy(error: BaseException | None) -> bool:
    """Inspect a failed read before projecting its public error or historical status."""
    if isinstance(error, ReadOnlyDatabaseBusy):
        return True
    # StorageError.code also covers LOCKED, text-only errors and non-SQLite locks.
    native = error.__cause__ if isinstance(error, StorageError) else error
    return isinstance(native, sqlite3.Error) and is_native_sqlite_busy(native)


def close_read_connection(connection, *, busy: bool) -> None:
    """Always attempt close. Keep a confirmed read stop ahead of cleanup errors."""
    if connection is None:
        return
    try:
        connection.close()
    except Exception:
        if not busy:
            raise


def _observed_read_busy() -> ReadOnlyDatabaseBusy:
    observation = current_read_observation()
    if observation is not None:
        observation.busy = True
    return ReadOnlyDatabaseBusy()


def abort_read_connection(connection, failure: Exception, *, rollback: bool = False) -> None:
    """The opener still owns cleanup. Keep the first BUSY, otherwise the last error."""
    error = failure

    def cleanup(operation):
        nonlocal error
        try:
            operation()
        except Exception as exc:
            if not is_confirmed_read_busy(error):
                error = exc

    if connection is not None:
        try:
            if rollback:
                cleanup(connection.rollback)
        finally:
            cleanup(connection.close)
    if is_confirmed_read_busy(error):
        raise _observed_read_busy() from error
    if error is not failure:
        raise error


_UNAVAILABLE_SQLITE_READ_CODES = {
    sqlite3.SQLITE_CANTOPEN,
    sqlite3.SQLITE_IOERR,
    sqlite3.SQLITE_IOERR_ACCESS,
    sqlite3.SQLITE_IOERR_CHECKRESERVEDLOCK,
    sqlite3.SQLITE_IOERR_FSTAT,
    sqlite3.SQLITE_IOERR_LOCK,
    sqlite3.SQLITE_IOERR_RDLOCK,
    sqlite3.SQLITE_IOERR_READ,
    sqlite3.SQLITE_IOERR_SEEK,
    sqlite3.SQLITE_IOERR_SHORT_READ,
}


def record_sqlite_read_error(exc):
    """Keep raw native read/access failures before an owner sanitizes them."""
    if isinstance(exc, sqlite3.Error) and getattr(exc, "sqlite_errorcode", None) in _UNAVAILABLE_SQLITE_READ_CODES:
        record_unavailable_path_read()


def is_sqlite_busy_or_locked(exc: sqlite3.Error) -> bool:
    code = _primary_error_code(exc)
    if code is not None:
        return code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def operational_sqlite_error(
    exc: sqlite3.Error,
    *,
    fallback_message: str,
    readonly: bool = False,
) -> StorageError:
    if readonly:
        record_sqlite_read_error(exc)
    if readonly and is_native_sqlite_busy(exc):
        return _observed_read_busy()
    if is_sqlite_busy_or_locked(exc):
        return StorageError("database_busy", DATABASE_BUSY_MESSAGE)
    return StorageError("internal_error", fallback_message)


def connect(db_path: Path) -> sqlite3.Connection:
    return _configure_owned(connect_traced(db_path, access="create", file_guard_path=db_path, admission=True))


def connect_existing(db_path: Path, *, timeout: float = 5.0) -> sqlite3.Connection:
    """Open an existing database read/write without allowing SQLite to create it."""
    uri = _existing_uri(db_path, "rw")
    return _configure_owned(connect_traced(uri, uri=True, timeout=timeout, access="readwrite", file_guard_path=db_path, admission=True))


def _existing_uri(db_path: Path, mode: str) -> str:
    if mode not in {"ro", "rw"}:
        raise ValueError("unsupported existing database access mode")
    uri = db_path.resolve(strict=False).as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        # pathlib places a Windows UNC host in URI authority. SQLite builds
        # without URI-authority support instead accept that same UNC filename
        # as a //host/share path under an empty authority. Preserve escaping.
        uri = "file:////" + uri[len("file://"):]
    return uri + "?mode=" + mode


def _configure_owned(connection):
    try:
        return configure_connection(connection)
    except BaseException:
        connection.close()
        raise


def connect_readonly(db_path: Path, *, timeout: float = 5.0) -> sqlite3.Connection:
    """Open one lock-respecting query-only read transaction."""
    validate_operational_journal_state(db_path)
    if not observed_path_exists(db_path):
        raise StorageError(
            "db_not_initialized",
            "project state is not set up; run setup first",
        )
    observation = current_read_observation()
    connection = None
    try:
        uri = _existing_uri(db_path, "ro")
        connection = connect_traced(uri, uri=True, timeout=0 if observation and observation.nonblocking else timeout,
                                    access="readonly", file_guard_path=db_path, admission=True)
        configure_connection(connection)
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        if observation is not None:
            # Deferred BEGIN alone does not acquire the shared lock. Acquire the
            # same read snapshot here, before a resolver may wrap its busy error.
            connection.execute("PRAGMA schema_version").fetchone()
    except sqlite3.Error as exc:
        abort_read_connection(connection, exc)
        raise operational_sqlite_error(
            exc,
            fallback_message="could not open database",
            readonly=True,
        ) from exc
    except Exception as exc:
        record_path_read_error(exc)
        abort_read_connection(connection, exc)
        raise
    return connection


def connect_snapshot_readonly(db_path: Path) -> sqlite3.Connection:
    """Open a Viewer-compatible point-in-time read transaction."""
    return connect_readonly(db_path)


def sqlite_sidecar_paths(db_path: Path) -> list[Path]:
    return [Path(str(db_path) + suffix) for suffix in ("-wal", "-shm")]


def existing_sqlite_sidecars(db_path: Path) -> list[Path]:
    return [
        path
        for path in sqlite_sidecar_paths(db_path)
        if observed_path_exists(path, follow_symlinks=False)
    ]


def sqlite_header_uses_wal(db_path: Path) -> bool:
    """Inspect SQLite's stable file-header journal bytes without opening SQLite."""
    try:
        with file_reader(db_path) as stream:
            header = stream.read(20)
    except OSError as exc:
        record_path_read_error(exc)
        raise StorageError("internal_error", "could not inspect database journal mode") from exc
    if len(header) < 20 or header[:16] != b"SQLite format 3\x00":
        return False
    journal_versions = (header[18], header[19])
    if any(version not in {1, 2} for version in journal_versions):
        return False
    return 2 in journal_versions


def validate_operational_journal_state(db_path: Path) -> None:
    """Reject persistent WAL state before any operational SQLite access."""
    if existing_sqlite_sidecars(db_path):
        raise StorageError(
            "unsupported_journal_mode",
            UNSUPPORTED_JOURNAL_MODE_MESSAGE,
        )
    if not observed_path_exists(db_path):
        return
    if sqlite_header_uses_wal(db_path):
        raise StorageError(
            "unsupported_journal_mode",
            UNSUPPORTED_JOURNAL_MODE_MESSAGE,
        )
