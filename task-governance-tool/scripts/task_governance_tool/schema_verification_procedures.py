"""Setup-only schema 39 for approved, criterion-bound verification drafts."""

from __future__ import annotations

import sqlite3

from . import schema_integrated_subject as predecessor
from .verification_procedure_repository import TABLE_SQL, validate_procedure_rows


VERSION = 39
MIGRATION_NAME = "approved_verification_procedures"
TABLE = "task_verification_procedures"
OWNED_FINGERPRINT = "505013194142de03bf3c1d9283e1a95b538f8ec2857bf1053186642fed876165"


def _owned_names() -> set[str]:
    return predecessor._owned_names() | {TABLE}


def owned_fingerprint(connection: sqlite3.Connection) -> str:
    from .schema_review_continuation import _owned_fingerprint

    return _owned_fingerprint(connection, _owned_names())


def validate_owned_contract(connection: sqlite3.Connection) -> None:
    _validate_bundle_catalog(connection, VERSION, _owned_names(), OWNED_FINGERPRINT)


def _validate_bundle_catalog(connection, version, names, expected_fingerprint):
    from .schema_review_continuation import _owned_fingerprint
    from . import storage as s
    from .schema_criterion_link_collector import REBUILT_TABLES as v31_tables
    from .schema_review_answers import REBUILT_TABLES as v30_tables
    from .schema_viewer_projection import TABLE_SQL as viewer_tables

    if _owned_fingerprint(connection, names) != expected_fingerprint:
        raise s._unreadable_project_state()
    bundle = predecessor.BUNDLE_TABLE
    bundle_rebuilds = tuple(((bundle,), f"_v{version}") for version in range(31, version))
    s._validate_rebuild_catalog(
        connection, names,
        ((v30_tables, "_v29"), (v31_tables, "_v30"), *bundle_rebuilds),
        additional_tables=(*viewer_tables, TABLE),
    )


def _advance_bundle_source(connection: sqlite3.Connection, destination: int = VERSION) -> None:
    from . import storage as s
    from .schema_criterion_link_collector import _replace_exact

    table, cycle_guard = predecessor.BUNDLE_TABLE, predecessor.CYCLE_GUARD
    attached = connection.execute(
        """SELECT name, sql FROM sqlite_master WHERE tbl_name=?
           AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY type,name""",
        (table,),
    ).fetchall()
    if any(row["name"] not in _owned_names() for row in attached):
        raise s._unreadable_project_state()
    sql = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
    sources = ", ".join(str(version) for version in range(30, destination))
    sql = _replace_exact(sql, f"29, {sources})", f"29, {sources}, {destination})", count=3)
    sql = _replace_exact(sql, f"source_schema_version IN ({sources})", f"source_schema_version IN ({sources}, {destination})", count=5)
    sql = _replace_exact(sql, f"source_schema_version NOT IN ({sources})", f"source_schema_version NOT IN ({sources}, {destination})")
    guard = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (cycle_guard,)).fetchone()[0]
    for start in (29, 30):
        versions = ",".join(str(version) for version in range(start, destination))
        guard = _replace_exact(guard, f"bundle.source_schema_version IN ({versions})",
                               f"bundle.source_schema_version IN ({versions},{destination})")
    projection = ",".join(s._quoted_identifier(row["name"]) for row in connection.execute(
        f"PRAGMA table_xinfo({table})",
    ))
    connection.execute(f"DROP TRIGGER {cycle_guard}")
    connection.execute(f"ALTER TABLE {table} RENAME TO {table}_v{destination - 1}")
    connection.execute(sql)
    connection.execute(f"INSERT INTO {table} (rowid,{projection}) SELECT rowid,{projection} FROM {table}_v{destination - 1}")
    connection.execute(f"DROP TABLE {table}_v{destination - 1}")
    for row in attached:
        connection.execute(row["sql"])
    connection.execute(guard)


def migrate(connection: sqlite3.Connection) -> bool:
    return _migrate_bundle_source(
        connection, destination=VERSION, marker=MIGRATION_NAME, added_objects={TABLE: TABLE_SQL},
        validate_predecessor=predecessor.validate_storage, validate_contract=validate_owned_contract,
        validate_destination=_validate_storage_with_task_rows,
    )


def _migrate_bundle_source(connection, *, destination, marker, added_objects,
                           validate_predecessor, validate_contract, validate_destination):
    """Publish a versioned Bundle discriminator and its owned schema objects atomically."""
    from . import schema_preservation, storage as s

    if connection.in_transaction:
        raise s.StorageError("internal_error", "schema migration requires an idle connection")
    version = s.current_schema_version(connection)
    if version == destination:
        connection.execute("BEGIN")
        try:
            validate_destination(connection)
        finally:
            connection.rollback()
        return False
    if version != destination - 1:
        raise s.StorageError("migration_required", f"migration requires schema version {destination - 1}")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1 or connection.execute("PRAGMA legacy_alter_table").fetchone()[0] != 0:
        raise s._unreadable_project_state()
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("PRAGMA legacy_alter_table=ON")
        connection.execute("BEGIN IMMEDIATE")
        validate_predecessor(connection)
        bundle = predecessor.BUNDLE_TABLE
        new_names = set(added_objects) | {f"{bundle}_v{version}"}
        if s.schema_objects_inconsistent_with_version(connection, version) or any(
            connection.execute("SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE", (name,)).fetchone()
            for name in new_names
        ):
            raise s._unreadable_project_state()
        changed = new_names | {predecessor.CYCLE_GUARD} | {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE tbl_name=? AND sql IS NOT NULL", (bundle,),
            )
        }
        before = schema_preservation.capture(connection, changed_object_names=changed)
        _advance_bundle_source(connection, destination)
        for definition in added_objects.values():
            connection.execute(definition)
        validate_contract(connection)
        s._schema20_integrity_checks(connection)
        schema_preservation.assert_preserved(connection, before)
        marker_time = s.utc_now()
        connection.execute("INSERT INTO schema_migrations(version,name,applied_at) VALUES (?,?,?)",
                           (destination, marker, marker_time))
        validate_destination(connection)
        schema_preservation.assert_preserved(connection, before, added_marker=(destination, marker, marker_time))
        connection.commit()
        return True
    except sqlite3.Error as exc:
        connection.rollback()
        if s.is_sqlite_busy_or_locked(exc):
            raise s.StorageError("database_busy", s.DATABASE_BUSY_MESSAGE) from exc
        raise s._unreadable_project_state() from exc
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA legacy_alter_table=OFF")
        connection.execute("PRAGMA foreign_keys=ON")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1 or connection.execute("PRAGMA legacy_alter_table").fetchone()[0] != 0:
            raise s._unreadable_project_state()


def _validate_storage_with_task_rows(connection: sqlite3.Connection, *, recovery=False, _privacy_success_cache=None):
    return predecessor._validate_storage_with_task_rows(
        connection, recovery=recovery, _privacy_success_cache=_privacy_success_cache,
        version=VERSION, validate_contract=validate_owned_contract,
        validate_additional_rows=validate_procedure_rows,
    )


def validate_storage(connection: sqlite3.Connection, *, recovery=False, _privacy_success_cache=None):
    _validate_storage_with_task_rows(
        connection, recovery=recovery, _privacy_success_cache=_privacy_success_cache,
    )
