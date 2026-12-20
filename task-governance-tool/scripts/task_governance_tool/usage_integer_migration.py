"""Setup-only compact schema conversion with explicit preservation of rowids.

An exclusive SQLite connection holds the old file through copy and publication.
SQLite backup replaces its pages atomically, without a pathname replacement or
VACUUM's implicit rowid reassignment. Temporary construction has no input triggers.
"""

import os
import sqlite3
import tempfile
from pathlib import Path

from .sqlite_connection import connect, connect_existing, StorageError
from .state_paths import StatePathError, hash_physical_file, unlink_validated_file
from .usage_repository import UsageRepository
from .usage_reconciliation_repository import UsageReconciliationRepository as Legacy
from .usage_values import UsageError
from . import usage_integer_keys as keys


def _audit(connection):
    if (connection.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or connection.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise UsageError("usage_schema_invalid")


def _tables(repository):
    return [sql.split()[2].split("(", 1)[0] for sql in repository.schema_statements if sql.startswith("CREATE TABLE ")]


def _copy(source, destination, table):
    # All table names come from the exact owned DDL. INTEGER PRIMARY KEY is
    # already the rowid; all other tables explicitly retain their hidden rowid.
    info = tuple(source.execute("PRAGMA table_info(" + table + ")"))
    alias = sum(bool(row[5]) for row in info) == 1 and any(
        row[5] and row[2].upper() == "INTEGER" for row in info)
    columns = ",".join(row[1] for row in info)
    columns = columns if alias else "rowid," + columns
    reader = source.execute("SELECT " + columns + " FROM " + table + " ORDER BY rowid")
    statement = "INSERT INTO " + table + "(" + columns + ") VALUES (" + ",".join(
        "?" for _ in range(len(info) + (not alias))) + ")"
    while rows := reader.fetchmany(256):
        destination.executemany(statement, rows)


def _convert(repository, source, destination):
    destination.execute("BEGIN IMMEDIATE")
    destination.execute("PRAGMA defer_foreign_keys=ON")
    for statement in repository.schema_statements:
        if statement.startswith("CREATE TABLE "):
            destination.execute(statement)
    converted = {"usage_reconcile_unknown", "usage_reconcile_range_bins"}
    for table in _tables(Legacy):
        if table not in converted:
            _copy(source, destination, table)
    # Copy the exact stored pairs, not a replay or recalculation of attribution.
    for row in source.execute("SELECT rowid,* FROM usage_reconcile_unknown ORDER BY rowid"):
        destination.execute("INSERT INTO usage_reconcile_unknown(rowid,reason_id,response_key) VALUES (?,?,?)",
            (row[0], keys.reason_id(destination, row["kind"], row["origin"], create=True),
             keys.response_key(destination, row["provider"], row["response_id"], create=True)))
    for row in source.execute("SELECT rowid,* FROM usage_reconcile_range_bins ORDER BY rowid"):
        destination.execute("INSERT INTO usage_reconcile_range_bins(rowid,thread_key,level,prefix,reason_id) VALUES (?,?,?,?,?)",
            (row[0], keys.thread_key(destination, row["thread_id"], create=True), row["level"], row["prefix"],
             keys.reason_id(destination, row["kind"], row["origin"], create=True)))
    # Copying live rows only reconstructs their maximum, not the historical
    # AUTOINCREMENT frontier when the highest row (or the whole queue) was deleted.
    destination.execute("DELETE FROM sqlite_sequence")
    _copy(source, destination, "sqlite_sequence")
    for statement in repository.schema_statements:
        if not statement.startswith("CREATE TABLE "):
            destination.execute(statement)
    repository._integer_migration_stage("before_marker", source, destination)
    destination.execute("INSERT INTO usage_migrations VALUES (11,'integer_reconciliation_keys')")
    repository._validate(destination)
    _audit(destination)
    destination.commit()


def _migrate(repository):
    source = destination = temporary = None
    try:
        identity = repository._physical()
        source = connect_existing(repository.path, timeout=repository.connection_timeout)
        source.execute("PRAGMA locking_mode=EXCLUSIVE")
        source.execute("BEGIN EXCLUSIVE")
        Legacy(repository.path, *repository.basis)._validate(source)
        _audit(source)
        if repository._physical() != identity:
            raise UsageError("usage_schema_invalid")
        descriptor, name = tempfile.mkstemp(prefix=".taskgov-usage-integer-", suffix=".tmp", dir=repository.path.parent)
        os.close(descriptor)
        temporary = Path(name)
        destination = connect(temporary)
        repository._configure_work(destination)
        repository._integer_migration_stage("before_copy", source, destination)
        _convert(repository, source, destination)
        with temporary.open("r+b") as stream:
            os.fsync(stream.fileno())
        # Exclusive locking mode retains the lock after COMMIT. Backup needs a
        # destination outside a transaction; no other SQLite writer can enter
        # the gap between this old-schema admission and page publication.
        source.commit()
        repository._integer_migration_stage("before_publish", source, destination)
        if repository._physical() != identity:
            raise UsageError("usage_schema_invalid")
        def progress(status, remaining, total):
            if remaining:
                repository._integer_migration_stage("publishing", source, destination)
        destination.backup(source, pages=128, progress=progress)
        repository._configure_work(source)
        repository._validate(source)
        _audit(source)
        repository._integer_migration_stage("after_publish", source, destination)
        return "migrated"
    except (sqlite3.Error, OSError, StatePathError, StorageError):
        raise UsageError() from None
    finally:
        if destination is not None:
            destination.close()
        if source is not None:
            source.close()
        if temporary is not None and temporary.exists():
            unlink_validated_file(hash_physical_file(temporary, root=repository.path.parent), root=repository.path.parent)


def initialize(repository):
    status = repository.inspect()
    if status != "migration_required":
        return UsageRepository.initialize(repository)
    # Pre-10 sources use their frozen existing migration/replay policy first.
    # A failure in the final conversion leaves that consistent schema 10 ready
    # for a later explicit Setup. Ordinary access never calls this operation.
    Legacy(repository.path, *repository.basis).initialize()
    return _migrate(repository)
