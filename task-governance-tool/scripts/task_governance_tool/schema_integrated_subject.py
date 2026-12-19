"""Setup-only schema 38: bind integrated commit subject references to native manifests."""
from __future__ import annotations

import sqlite3

VERSION = 38
MIGRATION_NAME = "integrated_subject_reference"
OWNED_FINGERPRINT = "76a10674784b76ca09f80271b15ddddc31d54b7bdbd3ab964fa1d908a5a79fb6"
BUNDLE_TABLE = "completion_evidence_bundles"
CYCLE_GUARD = "trg_task_completion_cycles_evidence_basis_insert"
MIGRATED_GIT_CAPTURE = "migrated_schema_37"
MIGRATION_ORIGIN_GUARD = "trg_artifact_manifests_migration_origin_insert"
SUBJECT_COLUMN = f"""integrated_subject_reference TEXT CHECK (
    integrated_subject_reference IS NULL OR (
        state='complete_git' AND target_kind='git_snapshot'
        AND typeof(integrated_subject_reference)='text'
        AND (integrated_subject_reference='{MIGRATED_GIT_CAPTURE}' OR (
            length(CAST(integrated_subject_reference AS BLOB))=128
            AND length(integrated_subject_reference)=128
            AND integrated_subject_reference NOT GLOB '*[^0-9a-f]*'
        ))
    )
)"""


def _owned_names():
    from . import storage as s
    return {name for inventory in (s._SCHEMA_TABLE_INTRODUCED_VERSION,
        s._SCHEMA_INDEX_INTRODUCED_VERSION, s._SCHEMA_TRIGGER_INTRODUCED_VERSION)
        for name, version in inventory.items() if version <= VERSION}


def owned_fingerprint(connection):
    from .schema_review_continuation import _owned_fingerprint
    return _owned_fingerprint(connection, _owned_names())


def validate_owned_contract(connection):
    from . import storage as s
    from .schema_review_answers import REBUILT_TABLES as v30_tables
    from .schema_criterion_link_collector import REBUILT_TABLES as v31_tables
    from .schema_viewer_projection import TABLE_SQL as viewer_tables
    if owned_fingerprint(connection) != OWNED_FINGERPRINT:
        raise s._unreadable_project_state()
    names = _owned_names()
    s._validate_rebuild_catalog(connection, names, (
        (v30_tables, "_v29"), (v31_tables, "_v30"),
        ((BUNDLE_TABLE,), "_v31"), ((BUNDLE_TABLE,), "_v32"),
        ((BUNDLE_TABLE,), "_v33"), ((BUNDLE_TABLE,), "_v34"),
        ((BUNDLE_TABLE,), "_v35"), ((BUNDLE_TABLE,), "_v36"), ((BUNDLE_TABLE,), "_v37"),
    ), additional_tables=viewer_tables)


def _apply_delta_locked(connection):
    from . import storage as s
    from .schema_criterion_link_collector import _replace_exact
    if (not connection.in_transaction or connection.execute("PRAGMA foreign_keys").fetchone()[0] != 0
            or connection.execute("PRAGMA legacy_alter_table").fetchone()[0] != 1):
        raise s.StorageError("internal_error", "integrated subject migration requires its admitted writer")
    attached = connection.execute("SELECT name,sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') AND sql IS NOT NULL ORDER BY type,name", (BUNDLE_TABLE,)).fetchall()
    if any(row["name"] not in _owned_names() for row in attached):
        raise s._unreadable_project_state()
    sql = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (BUNDLE_TABLE,)).fetchone()[0]
    sql = _replace_exact(sql, "29, 30, 31, 32, 33, 34, 35, 36, 37)", "29, 30, 31, 32, 33, 34, 35, 36, 37, 38)", count=3)
    sql = _replace_exact(sql, "source_schema_version IN (30, 31, 32, 33, 34, 35, 36, 37)", "source_schema_version IN (30, 31, 32, 33, 34, 35, 36, 37, 38)", count=5)
    sql = _replace_exact(sql, "source_schema_version NOT IN (30, 31, 32, 33, 34, 35, 36, 37)", "source_schema_version NOT IN (30, 31, 32, 33, 34, 35, 36, 37, 38)")
    guard = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (CYCLE_GUARD,)).fetchone()[0]
    guard = _replace_exact(guard, "bundle.source_schema_version IN (29,30,31,32,33,34,35,36,37)", "bundle.source_schema_version IN (29,30,31,32,33,34,35,36,37,38)")
    guard = _replace_exact(guard, "bundle.source_schema_version IN (30,31,32,33,34,35,36,37)", "bundle.source_schema_version IN (30,31,32,33,34,35,36,37,38)")
    projection = ",".join(s._quoted_identifier(row["name"]) for row in connection.execute("PRAGMA table_xinfo(completion_evidence_bundles)"))
    connection.execute(f"DROP TRIGGER {CYCLE_GUARD}")
    connection.execute("ALTER TABLE completion_evidence_bundles RENAME TO completion_evidence_bundles_v37")
    connection.execute(sql)
    connection.execute(f"INSERT INTO completion_evidence_bundles (rowid,{projection}) SELECT rowid,{projection} FROM completion_evidence_bundles_v37")
    connection.execute("DROP TABLE completion_evidence_bundles_v37")
    for row in attached:
        connection.execute(row["sql"])
    connection.execute(guard)
    connection.execute("ALTER TABLE artifact_manifests ADD COLUMN " + SUBJECT_COLUMN)
    # Populate only the new column, without invoking immutable-row or project triggers.
    # setconfig is connection-local; the exclusive writer still owns the whole migration.
    trigger_setting = sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER
    previous = connection.getconfig(trigger_setting)
    try:
        connection.setconfig(trigger_setting, False)
        connection.execute(
            "UPDATE artifact_manifests SET integrated_subject_reference=? "
            "WHERE state='complete_git' AND target_kind='git_snapshot'", (MIGRATED_GIT_CAPTURE,)
        )
    finally:
        connection.setconfig(trigger_setting, previous)
    connection.execute(f"""CREATE TRIGGER {MIGRATION_ORIGIN_GUARD}
        BEFORE INSERT ON artifact_manifests
        WHEN NEW.integrated_subject_reference='{MIGRATED_GIT_CAPTURE}'
        BEGIN SELECT RAISE(ABORT, 'migration origin cannot be inserted'); END""")


def migrate(connection):
    from . import storage as s, schema_preservation
    from .schema_evidence_reference_index import validate_storage as predecessor
    if connection.in_transaction:
        raise s.StorageError("internal_error", "integrated subject migration requires an idle connection")
    version = s.current_schema_version(connection)
    if version == VERSION:
        connection.execute("BEGIN")
        try:
            validate_storage(connection)
        finally:
            connection.rollback()
        return False
    if version != 37:
        raise s.StorageError("migration_required", "integrated subject migration requires schema version 37")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1 or connection.execute("PRAGMA legacy_alter_table").fetchone()[0] != 0:
        raise s._unreadable_project_state()
    try:
        connection.execute("PRAGMA foreign_keys=OFF")
        connection.execute("PRAGMA legacy_alter_table=ON")
        connection.execute("BEGIN IMMEDIATE")
        predecessor(connection)
        new_names = {BUNDLE_TABLE + "_v37"}
        if s.schema_objects_inconsistent_with_version(connection, 37) or any(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name=? COLLATE NOCASE", (name,)).fetchone() for name in new_names):
            raise s._unreadable_project_state()
        changed = new_names | {CYCLE_GUARD, MIGRATION_ORIGIN_GUARD, "artifact_manifests"} | {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE tbl_name=? AND sql IS NOT NULL", (BUNDLE_TABLE,))}
        before = schema_preservation.capture(connection, changed_object_names=changed)
        _apply_delta_locked(connection)
        validate_owned_contract(connection)
        s._schema20_integrity_checks(connection)
        schema_preservation.assert_preserved(connection, before)
        marker_time = s.utc_now()
        connection.execute("INSERT INTO schema_migrations(version,name,applied_at) VALUES (38,?,?)", (MIGRATION_NAME, marker_time))
        validate_storage(connection)
        schema_preservation.assert_preserved(connection, before, added_marker=(VERSION, MIGRATION_NAME, marker_time))
        # The predecessor projection covers every original field and row identity. Check the added field separately.
        if connection.execute(
                "SELECT 1 FROM artifact_manifests WHERE integrated_subject_reference IS NOT "
                "(CASE WHEN state='complete_git' AND target_kind='git_snapshot' THEN ? END) LIMIT 1",
                (MIGRATED_GIT_CAPTURE,),
        ).fetchone() is not None:
            raise s._unreadable_project_state()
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


def validate_storage(connection, *, recovery=False, _privacy_success_cache=None):
    _validate_storage_with_task_rows(connection, recovery=recovery, _privacy_success_cache=_privacy_success_cache)


def _validate_storage_with_task_rows(
    connection, *, recovery=False, _privacy_success_cache=None,
    version=VERSION, validate_contract=None, validate_additional_rows=None,
):
    from . import storage as s
    from .schema_task_event_notes import validate_note_rows
    from .task_ownership import validate_storage_rows as ownership
    from .viewer_projection_repository import validate_all_rows
    if s.current_schema_version(connection) != version or s.missing_migration_versions(connection, version):
        raise s._unreadable_project_state()
    (validate_contract or validate_owned_contract)(connection)
    rejection = None
    task_rows = None
    if recovery:
        try:
            s.validate_evidence_ledger_storage_for_recovery(connection, _privacy_success_cache=_privacy_success_cache)
        except s.StoredTaskVerificationError as exc:
            rejection = exc
        s._validated_verification_runner_references(connection)
        s.validate_completion_cycle_storage(connection)
    else:
        task_rows = s._validate_schema21_admitted_rows(connection, _privacy_success_cache=_privacy_success_cache)
    validate_note_rows(connection)
    ownership(connection)
    s._validate_review_storage_rows(connection, version)
    validate_all_rows(connection)
    if validate_additional_rows is not None:
        validate_additional_rows(connection)
    s._schema20_integrity_checks(connection)
    if rejection is not None:
        raise rejection
    return task_rows
