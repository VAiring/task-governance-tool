from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any


V19_TABLES = (
    "criterion_evidence_links",
    "completion_evidence_bundles",
    "completion_bundle_members",
    "completion_bundle_finding_snapshots",
    "evidence_projection_state",
)

V19_INDEXES = (
    "idx_criterion_evidence_links_reference",
    "idx_completion_evidence_bundles_task_cycle",
    "idx_completion_bundle_members_reference",
    "idx_completion_bundle_finding_snapshots_order",
)

V19_TRIGGERS = (
    "trg_criterion_evidence_links_no_update",
    "trg_criterion_evidence_links_no_delete",
    "trg_completion_evidence_bundles_no_update",
    "trg_completion_evidence_bundles_no_delete",
    "trg_completion_bundle_members_no_update",
    "trg_completion_bundle_members_no_delete",
    "trg_completion_bundle_finding_snapshots_no_update",
    "trg_completion_bundle_finding_snapshots_no_delete",
    "trg_criterion_evidence_links_matrix_insert",
    "trg_completion_bundle_members_matrix_insert",
    "trg_completion_bundle_finding_snapshots_matrix_insert",
    "trg_task_completion_cycles_evidence_basis_insert",
)

V20_TABLES = (
    "verification_runner_observations",
    "verification_runner_sandbox_events",
    "verification_runner_attempts",
    "verification_runner_resolutions",
)

V20_INDEXES = (
    "idx_verification_runner_resolutions_parent",
    "idx_verification_runner_resolutions_task_generation",
    "idx_verification_runner_attempts_parent",
    "idx_verification_runner_attempts_task_generation",
    "idx_verification_runner_attempts_resolution",
    "idx_verification_runner_sandbox_events_attempt_kind",
    "idx_verification_runner_observations_parent",
    "idx_verification_runner_observations_task_generation",
    "idx_verification_runner_observations_resolution",
    "idx_verification_runner_observations_attempt",
)

V20_TRIGGERS = (
    "trg_verification_runner_resolutions_no_update",
    "trg_verification_runner_resolutions_no_delete",
    "trg_verification_runner_attempts_no_update",
    "trg_verification_runner_attempts_no_delete",
    "trg_verification_runner_sandbox_events_no_update",
    "trg_verification_runner_sandbox_events_no_delete",
    "trg_verification_runner_observations_no_update",
    "trg_verification_runner_observations_no_delete",
    "trg_verification_runner_resolutions_parent_insert",
    "trg_verification_runner_attempts_parent_insert",
    "trg_verification_runner_sandbox_events_parent_insert",
    "trg_verification_runner_observations_parent_insert",
)

_V19_BUNDLE_COLUMNS = (
    "completion_evidence_bundle_id",
    "project_id",
    "task_id",
    "completion_cycle_id",
    "cycle_ordinal",
    "source_schema_version",
    "bundle_version",
    "contract_revision",
    "authority_snapshot_id",
    "acceptance_criterion_id",
    "verification_criterion_id",
    "target_kind",
    "target_value",
    "target_base_revision",
    "target_generation",
    "target_capture_version",
    "artifact_manifest_id",
    "verification_receipt_id",
    "omission_mask",
    "sealed_at",
    "bundle_digest",
    "payload_size_bytes",
)


def logical_database_digest(connection: sqlite3.Connection) -> str:
    tables = tuple(
        str(row["name"])
        for row in connection.execute(
            """
            SELECT name FROM sqlite_master
             WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
             ORDER BY name
            """
        ).fetchall()
    )
    payload: dict[str, Any] = {
        "schema": [
            list(row)
            for row in connection.execute(
                """
                SELECT type, name, tbl_name, sql FROM sqlite_master
                 WHERE name NOT LIKE 'sqlite_%'
                 ORDER BY type, name
                """
            ).fetchall()
        ],
        "tables": {},
    }
    for table_name in tables:
        columns = tuple(
            str(row["name"])
            for row in connection.execute(
                f'PRAGMA table_info("{table_name}")'
            ).fetchall()
        )
        projection = ", ".join(f'"{name}"' for name in columns)
        payload["tables"][table_name] = [
            list(row)
            for row in connection.execute(
                f'SELECT {projection} FROM "{table_name}" ORDER BY rowid'
            ).fetchall()
        ]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _remove_continuation_shape_for_test(connection: sqlite3.Connection) -> None:
    """Rebuild predecessor shapes inside the enclosing fixture transaction.

    The caller first validates its source schema and, for v30/v31, restores v29
    table shapes in the same transaction. It rejects continuation/history loss.
    Initial judgment rows are redundant with the retained revision-one Receipts.
    This is not a production reverse migration.
    """
    from task_governance_tool import storage
    from task_governance_tool.schema_review_continuation import relation_statements

    for statement in reversed(relation_statements()):
        kind, name, _ = storage._schema20_statement_identity(statement)
        if kind == "table":
            connection.execute(f'DROP TABLE "{name}"')
    for table in ("review_receipts", "task_completion_cycles"):
        attachments = tuple(row[0] for row in connection.execute(
            "SELECT sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') "
            "AND sql IS NOT NULL ORDER BY type,name", (table,)))
        statement = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
        connection.execute(f'ALTER TABLE "{table}" RENAME TO "{table}_v29_test"')
        if table == "review_receipts":
            connection.execute(storage.git_snapshot_review_receipts_schema_sql().replace(
                "review_receipts_v6", '"review_receipts"'))
            for sql in storage.evidence_ledger_capture_schema_statements():
                if sql.startswith("ALTER TABLE review_receipts ADD COLUMN"):
                    connection.execute(sql)
        else:
            connection.execute(statement.replace("gate_basis_version IN (0, 1, 2)",
                                                 "gate_basis_version IN (0, 1)")
                               .replace("gate_basis_version IN (1, 2)", "gate_basis_version = 1"))
        columns = ",".join(f'"{row[1]}"' for row in connection.execute(f'PRAGMA table_info("{table}")'))
        connection.execute(f'INSERT INTO "{table}" (rowid,{columns}) SELECT rowid,{columns} FROM "{table}_v29_test"')
        connection.execute(f'DROP TABLE "{table}_v29_test"')
        for sql in attachments:
            connection.execute(sql)


def remove_v24_ownership_for_test(connection: sqlite3.Connection) -> None:
    """Build an old isolated fixture only before any ownership history exists."""
    from task_governance_tool import storage
    from task_governance_tool import schema_task_ownership as ownership
    from task_governance_tool import schema_verification_declaration as declaration
    from task_governance_tool import schema_review_sessions as reviewer
    from task_governance_tool import schema_session_slot as slot
    from task_governance_tool import schema_session_slot_reacquisition as reacquisition
    from task_governance_tool import schema_task_event_notes as notes
    from task_governance_tool import schema_review_continuation as continuation
    from task_governance_tool import schema_review_answers as answers
    from task_governance_tool import schema_criterion_link_collector as collector
    from task_governance_tool import schema_session_slot_index as slot_index
    from task_governance_tool import schema_own_review_indexes as review_indexes
    from task_governance_tool import schema_viewer_projection as viewer_tracking
    from task_governance_tool import schema_runner_lookup_indexes as runner_indexes
    from task_governance_tool import schema_viewer_finding_index as finding_index
    from task_governance_tool import schema_evidence_reference_index as source_index
    from task_governance_tool import schema_integrated_subject as subject_reference
    from task_governance_tool import schema_verification_procedures as procedures
    from task_governance_tool import schema_collection_task_indexes as collection_indexes
    version = storage.current_schema_version(connection)
    validators = (
        ownership, reviewer, slot, reacquisition, notes, continuation, answers, collector,
        slot_index, review_indexes, viewer_tracking, runner_indexes, finding_index, source_index,
        subject_reference, procedures, collection_indexes,
    )
    if not 24 <= version < 24 + len(validators):
        return
    connection.commit()
    validators[version - 24].validate_storage(connection)
    if (any(connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            for table in ("task_executions", "task_owner_transitions", "task_execution_cycles"))
        or connection.execute("SELECT 1 FROM task_ownership WHERE generation != 0 LIMIT 1").fetchone()
        or connection.execute("SELECT 1 FROM completion_evidence_bundles WHERE source_schema_version>=24").fetchone()
        or (version >= 25 and connection.execute("SELECT 1 FROM review_receipt_sessions LIMIT 1").fetchone())
        or (version >= 28 and connection.execute("SELECT 1 FROM task_events WHERE note_body IS NOT NULL LIMIT 1").fetchone())
        or (version >= 30 and any(connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
            for sql in answers.relation_statements()
            for kind, table, _ in [storage._schema20_statement_identity(sql)] if kind == "table"))
        or (version >= 29 and (
            any(connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in (
                "review_continuations", "review_continuation_reviewers", "review_reassessment_resolutions",
                "review_continuation_retained_originals"))
            or connection.execute("SELECT 1 FROM review_receipt_judgments WHERE judgment_revision!=1 "
                                  "OR prior_receipt_id IS NOT NULL OR continuation_id IS NOT NULL LIMIT 1").fetchone()
            or connection.execute("SELECT 1 FROM task_completion_cycles WHERE gate_basis_version=2 LIMIT 1").fetchone()))):
        raise AssertionError("old fixture cannot discard ownership or completion history")
    foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    legacy_alter = connection.execute("PRAGMA legacy_alter_table").fetchone()[0]
    connection.execute("PRAGMA foreign_keys=OFF")
    connection.execute("PRAGMA legacy_alter_table=ON")
    try:
        connection.execute("BEGIN IMMEDIATE")
        if version >= 40:
            for name in collection_indexes.INDEX_SQL:
                connection.execute("DROP INDEX " + name)
        if version >= 39:
            if connection.execute("SELECT 1 FROM task_verification_procedures LIMIT 1").fetchone():
                raise AssertionError("old fixture cannot discard an approved verification procedure")
            connection.execute("DROP TABLE task_verification_procedures")
        if version >= 38:
            if connection.execute("SELECT 1 FROM artifact_manifests WHERE integrated_subject_reference IS NOT NULL "
                                  "AND integrated_subject_reference != ? LIMIT 1", (subject_reference.MIGRATED_GIT_CAPTURE,)).fetchone():
                raise AssertionError("old fixture cannot discard a captured subject reference")
            connection.execute("DROP TRIGGER " + subject_reference.MIGRATION_ORIGIN_GUARD)
            connection.execute("ALTER TABLE artifact_manifests DROP COLUMN integrated_subject_reference")
        if version >= 37:
            for name in source_index.INDEX_SQL:
                connection.execute('DROP INDEX ' + name)
        if version >= 36:
            for name in finding_index.INDEX_SQL:
                connection.execute('DROP INDEX ' + name)
        if version >= 35:
            for name in runner_indexes.INDEX_SQL:
                connection.execute('DROP INDEX ' + name)
        if version >= 34:
            connection.execute("DROP TRIGGER trg_task_events_viewer_generation")
            connection.execute("DROP TRIGGER trg_viewer_task_revisions_no_delete")
            connection.execute("DROP TRIGGER trg_viewer_projection_state_no_delete")
            connection.execute("DROP TABLE viewer_task_revisions")
            connection.execute("DROP TABLE viewer_projection_state")
            connection.execute("""CREATE TRIGGER trg_task_events_viewer_generation
                AFTER INSERT ON task_events BEGIN
                UPDATE viewer_maintenance_state SET source_generation = source_generation + 1
                WHERE project_id = NEW.project_id AND source_generation < 9223372036854775807;
                SELECT CASE WHEN changes() != 1
                THEN RAISE(ABORT, 'Viewer generation state is unavailable') END; END""")
        if version >= 30:
            _remove_collected_answer_shape_for_test(connection)
        if version >= 29:
            _remove_continuation_shape_for_test(connection)
        if version >= 28:
            for name in ("owner_insert", "immutable", "no_delete"):
                connection.execute(f"DROP TRIGGER trg_task_events_note_body_{name}")
            connection.execute("ALTER TABLE task_events DROP COLUMN note_body")
        if version >= 25:
            connection.execute("DROP TABLE review_receipt_sessions")
        for table in ("task_execution_cycles", "task_owner_transitions", "task_ownership", "task_executions"):
            connection.execute(f"DROP TABLE {table}")
        connection.execute("DROP TRIGGER trg_task_completion_cycles_evidence_basis_insert")
        connection.execute("ALTER TABLE completion_evidence_bundles RENAME TO completion_evidence_bundles_v24_test")
        statements = [sql for sql in declaration.replacement_statements()
                      if storage._schema20_statement_identity(sql)[2] == "completion_evidence_bundles"
                      or storage._schema20_statement_identity(sql)[1] == "trg_task_completion_cycles_evidence_basis_insert"]
        connection.execute(next(sql for sql in statements if storage._schema20_statement_identity(sql)[0] == "table"))
        columns = ",".join(f'"{row[1]}"' for row in connection.execute("PRAGMA table_info(completion_evidence_bundles)"))
        connection.execute(f"INSERT INTO completion_evidence_bundles ({columns}) SELECT {columns} FROM completion_evidence_bundles_v24_test")
        connection.execute("DROP TABLE completion_evidence_bundles_v24_test")
        for sql in statements:
            if storage._schema20_statement_identity(sql)[0] != "table":
                connection.execute(sql)
        connection.execute("DELETE FROM schema_migrations WHERE version IN (24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40)")
        declaration.validate_storage(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute(f"PRAGMA legacy_alter_table={legacy_alter}")
        connection.execute(f"PRAGMA foreign_keys={foreign_keys}")


def _remove_collected_answer_shape_for_test(connection: sqlite3.Connection) -> None:
    """Restore v29 DDL inside the enclosing fixture transaction, never product state.

    The caller admits exact v30/v31/v32/v33 and refuses collected or sealed history before
    entering this writer. Retained legacy Receipts and unrelated objects keep
    their original rows; the enclosing reducer validates the final v23 shape.
    """
    from task_governance_tool import storage
    from task_governance_tool import schema_review_answers as answers
    from task_governance_tool import schema_review_continuation as continuation

    assert connection.in_transaction
    replacements = {"review_receipts": continuation.receipt_statement(),
                    "completion_evidence_bundles": continuation.bundle_statement()}
    for sql in storage._schema22_replacement_statements():
        kind, name, _ = storage._schema20_statement_identity(sql)
        if kind == "table" and name in ("evidence_references", "criterion_evidence_links"):
            replacements[name] = sql
    for sql in reversed(answers.relation_statements()):
        kind, name, _ = storage._schema20_statement_identity(sql)
        if kind == "table":
            connection.execute(f'DROP TABLE "{name}"')
    # These guards were widened to accept collected captures in v30.
    for sql in continuation.relation_statements():
        kind, name, _ = storage._schema20_statement_identity(sql)
        if kind == "trigger" and name in ("trg_review_continuation_reviewers_publication",
                "trg_review_receipt_judgments_binding", "trg_review_continuations_monotone"):
            connection.execute(f'DROP TRIGGER "{name}"')
            connection.execute(sql)
    for table, sql in replacements.items():
        attachments = tuple(connection.execute(
            "SELECT name,sql FROM sqlite_master WHERE tbl_name=? AND type IN ('index','trigger') "
            "AND sql IS NOT NULL ORDER BY type,name", (table,)))
        columns = ",".join(f'"{row[1]}"' for row in connection.execute(f'PRAGMA table_info("{table}")'))
        old = table + "_collected_test"
        connection.execute(f'ALTER TABLE "{table}" RENAME TO "{old}"')
        connection.execute(sql)
        connection.execute(f'INSERT INTO "{table}" (rowid,{columns}) SELECT rowid,{columns} FROM "{old}"')
        connection.execute(f'DROP TABLE "{old}"')
        for name, attached in attachments:
            if name == "trg_review_receipts_provenance_basis_insert":
                attached = attached.replace("NEW.review_provenance_basis_version IN (1,2)",
                                            "NEW.review_provenance_basis_version = 1")
            connection.execute(attached)


def remove_v23_declaration_for_test(connection: sqlite3.Connection) -> None:
    """Construct old fixtures only when no v23 declaration/history would be lost."""
    from task_governance_tool import storage
    from task_governance_tool import schema_verification_declaration as declaration
    remove_v24_ownership_for_test(connection)
    if storage.current_schema_version(connection) != 23:
        return
    connection.commit()
    declaration.validate_storage(connection)
    if (connection.execute("SELECT 1 FROM tasks WHERE verification_not_required_reason != ''").fetchone()
        or connection.execute("SELECT 1 FROM task_completion_cycles WHERE verification_not_required_reason IS NOT NULL").fetchone()
        or connection.execute("SELECT 1 FROM completion_evidence_bundles WHERE source_schema_version=23").fetchone()):
        raise AssertionError("old fixture cannot discard schema23 declarations or completions")
    foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    legacy_alter = connection.execute("PRAGMA legacy_alter_table").fetchone()[0]
    connection.execute("PRAGMA foreign_keys=OFF")
    connection.execute("PRAGMA legacy_alter_table=ON")
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DROP TRIGGER trg_task_completion_cycles_verification_declaration_insert")
        connection.execute("DROP TRIGGER trg_task_completion_cycles_evidence_basis_insert")
        connection.execute("ALTER TABLE tasks DROP COLUMN verification_not_required_reason")
        connection.execute("ALTER TABLE task_completion_cycles DROP COLUMN verification_not_required_reason")
        connection.execute("ALTER TABLE completion_evidence_bundles RENAME TO completion_evidence_bundles_v23_test")
        statements = [sql for sql in storage._schema22_replacement_statements()
                      if storage._schema20_statement_identity(sql)[2] == "completion_evidence_bundles"
                      or storage._schema20_statement_identity(sql)[1] == "trg_task_completion_cycles_evidence_basis_insert"]
        connection.execute(next(sql for sql in statements if storage._schema20_statement_identity(sql)[0] == "table"))
        connection.execute("INSERT INTO completion_evidence_bundles SELECT * FROM completion_evidence_bundles_v23_test")
        connection.execute("DROP TABLE completion_evidence_bundles_v23_test")
        for sql in statements:
            if storage._schema20_statement_identity(sql)[0] != "table":
                connection.execute(sql)
        connection.execute("DELETE FROM schema_migrations WHERE version=23")
        storage.validate_schema22_storage(connection)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute(f"PRAGMA legacy_alter_table={legacy_alter}")
        connection.execute(f"PRAGMA foreign_keys={foreign_keys}")


def remove_v21_gate_basis_for_test(connection: sqlite3.Connection) -> None:
    """Reduce an admissible schema-v21/v22 fixture to the exact schema-v20 surface.

    This is deliberately test-only fixture construction, not a supported product
    reverse migration. Rows using v21-only arms or sealed source22 Bundles fail
    closed while the surrounding transaction restores the original fixture.
    """

    from task_governance_tool import storage
    from task_governance_tool.schema_completion_evidence_bundles import (
        PRIVATE_SCHEMA20_VERSION,
        _bundle_v20_recreated_object_statements,
        _completion_evidence_bundle_v20_table_sql,
        _criterion_evidence_links_v20_matrix_trigger_sql,
    )
    from task_governance_tool.schema_verification_runner import (
        _normalized_schema_sql,
        _verification_runner_index_statements,
        _verification_runner_table_statements,
        _verification_runner_trigger_statements,
    )

    # Historical fixture callers also supply ordinary tuple-row connections.
    row_factory_before = connection.row_factory
    try:
        connection.row_factory = sqlite3.Row
        remove_v23_declaration_for_test(connection)
    finally:
        connection.row_factory = row_factory_before
    marker = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 21"
    ).fetchone()
    if marker is None:
        return
    row_factory_before = connection.row_factory
    connection.row_factory = sqlite3.Row
    if connection.in_transaction:
        connection.commit()
    source_version = storage.current_schema_version(connection)
    validate_source = (
        storage.validate_schema22_storage
        if source_version == 22 else storage.validate_schema21_storage
    )
    try:
        validate_source(connection)
    except Exception:
        connection.row_factory = row_factory_before
        raise
    foreign_keys_before = int(
        connection.execute("PRAGMA foreign_keys").fetchone()[0]
    )
    legacy_alter_before = int(
        connection.execute("PRAGMA legacy_alter_table").fetchone()[0]
    )
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA legacy_alter_table = ON")
    evidence_tables = (
        ("evidence_references", "criterion_evidence_links")
        if source_version == 22 else ()
    )
    evidence_statements = tuple(
        statement
        for statement in (
            *storage.evidence_ledger_capture_schema_statements(),
            *storage.completion_evidence_bundle_schema_statements(),
        )
        if _normalized_schema_sql(statement).startswith("CREATE ")
        and storage._schema20_statement_identity(statement)[2] in evidence_tables
        and storage._schema20_statement_identity(statement)[1]
        != "trg_criterion_evidence_links_matrix_insert"
    )
    rebuilt_tables = (
        *evidence_tables,
        "completion_evidence_bundles",
        "verification_runner_resolutions",
        "verification_runner_attempts",
        "verification_runner_observations",
    )
    temporary_names = tuple(f"{name}_v21_test" for name in rebuilt_tables)
    try:
        connection.execute("BEGIN IMMEDIATE")
        validate_source(connection)
        if any(storage.table_exists(connection, name) for name in temporary_names):
            raise AssertionError("schema-v21 reducer temporary table already exists")
        for trigger_name in (
            "trg_task_completion_cycles_verification_basis_insert",
            "trg_task_completion_cycles_evidence_basis_insert",
        ):
            connection.execute(f'DROP TRIGGER "{trigger_name}"')
        for table_name, temporary_name in zip(
            rebuilt_tables,
            temporary_names,
            strict=True,
        ):
            connection.execute(
                f'ALTER TABLE "{table_name}" RENAME TO "{temporary_name}"'
            )

        runner_tables = _verification_runner_table_statements(
            schema_version=PRIVATE_SCHEMA20_VERSION,
        )
        for statement in runner_tables[:3]:
            connection.execute(statement)
        for statement in evidence_statements:
            if storage._schema20_statement_identity(statement)[0] == "table":
                connection.execute(statement)
        connection.execute(
            _completion_evidence_bundle_v20_table_sql(
                schema_version=PRIVATE_SCHEMA20_VERSION,
            )
        )
        copy_order = (
            *evidence_tables,
            "verification_runner_resolutions",
            "verification_runner_attempts",
            "verification_runner_observations",
            "completion_evidence_bundles",
        )
        for table_name in copy_order:
            temporary_name = f"{table_name}_v21_test"
            columns = tuple(
                str(row["name"])
                for row in connection.execute(
                    f'PRAGMA table_info("{temporary_name}")'
                ).fetchall()
            )
            projection = ", ".join(f'"{name}"' for name in columns)
            connection.execute(
                f'INSERT INTO "{table_name}" ({projection}) '
                f'SELECT {projection} FROM "{temporary_name}"'
            )
        for temporary_name in (
            "completion_evidence_bundles_v21_test",
            "verification_runner_observations_v21_test",
            "verification_runner_attempts_v21_test",
            "verification_runner_resolutions_v21_test",
            *(f"{name}_v21_test" for name in reversed(evidence_tables)),
        ):
            connection.execute(f'DROP TABLE "{temporary_name}"')

        for statement in _verification_runner_index_statements():
            _kind, _name, table_name = storage._schema20_statement_identity(statement)
            if table_name in rebuilt_tables:
                connection.execute(statement)
        for statement in _verification_runner_trigger_statements(
            schema_version=PRIVATE_SCHEMA20_VERSION,
        ):
            _kind, _name, table_name = storage._schema20_statement_identity(statement)
            if table_name in rebuilt_tables:
                connection.execute(statement)
        for statement in _bundle_v20_recreated_object_statements():
            connection.execute(statement)
        for statement in evidence_statements:
            if storage._schema20_statement_identity(statement)[0] != "table":
                connection.execute(statement)
        if evidence_tables:
            connection.execute(_criterion_evidence_links_v20_matrix_trigger_sql())
        v20_cycle_guards = (
            next(
                statement
                for statement in storage.verification_receipt_schema_statements()
                if "trg_task_completion_cycles_verification_basis_insert"
                in statement
            ),
            next(
                statement
                for statement in storage.completion_evidence_bundle_schema_statements()
                if "trg_task_completion_cycles_evidence_basis_insert" in statement
            ),
        )
        for statement in v20_cycle_guards:
            connection.execute(statement)

        connection.execute("DELETE FROM schema_migrations WHERE version IN (21, 22)")
        storage.validate_schema20_storage(
            connection,
            allow_native_bundle_v2=True,
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute(
            f"PRAGMA legacy_alter_table = {legacy_alter_before}"
        )
        connection.execute(f"PRAGMA foreign_keys = {foreign_keys_before}")
        try:
            if (
                int(connection.execute("PRAGMA foreign_keys").fetchone()[0])
                != foreign_keys_before
                or int(
                    connection.execute("PRAGMA legacy_alter_table").fetchone()[0]
                )
                != legacy_alter_before
            ):
                raise AssertionError("schema-v21 reducer could not restore pragmas")
        finally:
            connection.row_factory = row_factory_before


def remove_v20_runner_shadow_for_test(
    connection: sqlite3.Connection,
    *,
    preserve_v19_bundle: bool = True,
) -> None:
    """Return a current test database to the exact complete schema-v19 surface."""

    remove_v21_gate_basis_for_test(connection)
    marker = connection.execute(
        "SELECT 1 FROM schema_migrations WHERE version = 20"
    ).fetchone()
    if marker is None:
        return
    if connection.in_transaction:
        connection.commit()
    foreign_keys_enabled = bool(
        connection.execute("PRAGMA foreign_keys").fetchone()[0]
    )
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("PRAGMA legacy_alter_table = ON")
    try:
        connection.execute("BEGIN IMMEDIATE")
        for trigger_name in V20_TRIGGERS:
            connection.execute(f'DROP TRIGGER IF EXISTS "{trigger_name}"')
        for index_name in V20_INDEXES:
            connection.execute(f'DROP INDEX IF EXISTS "{index_name}"')
        for table_name in V20_TABLES:
            connection.execute(f'DROP TABLE IF EXISTS "{table_name}"')

        connection.execute(
            "ALTER TABLE task_completion_cycles "
            "DROP COLUMN verification_runner_observation_id"
        )
        connection.execute(
            "ALTER TABLE task_completion_cycles "
            "DROP COLUMN verification_basis_kind"
        )
        connection.execute(
            "ALTER TABLE tasks DROP COLUMN review_target_runner_basis_version"
        )

        if preserve_v19_bundle:
            from task_governance_tool.storage import (
                completion_evidence_bundle_schema_statements,
            )

            v19_statements = completion_evidence_bundle_schema_statements()
            connection.execute(
                "DROP TRIGGER trg_completion_evidence_bundles_no_update"
            )
            connection.execute(
                "DROP TRIGGER trg_completion_evidence_bundles_no_delete"
            )
            connection.execute(
                "DROP INDEX idx_completion_evidence_bundles_task_cycle"
            )
            connection.execute(
                "ALTER TABLE completion_evidence_bundles "
                "RENAME TO completion_evidence_bundles_v20"
            )
            v19_bundle_table = next(
                statement
                for statement in v19_statements
                if "CREATE TABLE completion_evidence_bundles" in statement
            )
            connection.execute(v19_bundle_table)
            columns = ",".join(_V19_BUNDLE_COLUMNS)
            connection.execute(
                f"INSERT INTO completion_evidence_bundles({columns}) "
                f"SELECT {columns} FROM completion_evidence_bundles_v20"
            )
            connection.execute("DROP TABLE completion_evidence_bundles_v20")
            for object_name in (
                "idx_completion_evidence_bundles_task_cycle",
                "trg_completion_evidence_bundles_no_update",
                "trg_completion_evidence_bundles_no_delete",
            ):
                connection.execute(
                    next(
                        statement
                        for statement in v19_statements
                        if object_name in statement
                    )
                )
            connection.execute(
                "DROP TRIGGER trg_criterion_evidence_links_matrix_insert"
            )
            connection.execute(
                next(
                    statement
                    for statement in v19_statements
                    if "trg_criterion_evidence_links_matrix_insert" in statement
                )
            )

        connection.execute("DELETE FROM schema_migrations WHERE version = 20")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA legacy_alter_table = OFF")
        if foreign_keys_enabled:
            connection.execute("PRAGMA foreign_keys = ON")
            if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise AssertionError(
                    "schema downgrade fixture could not restore foreign keys"
                )


def remove_v19_bundle_storage_for_test(
    connection: sqlite3.Connection,
) -> None:
    remove_v20_runner_shadow_for_test(
        connection,
        preserve_v19_bundle=False,
    )
    if connection.in_transaction:
        connection.commit()
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        connection.execute("BEGIN IMMEDIATE")
        for trigger_name in V19_TRIGGERS:
            connection.execute(f'DROP TRIGGER IF EXISTS "{trigger_name}"')
        for index_name in V19_INDEXES:
            connection.execute(f'DROP INDEX IF EXISTS "{index_name}"')
        for table_name in (
            "completion_bundle_finding_snapshots",
            "completion_bundle_members",
            "criterion_evidence_links",
            "completion_evidence_bundles",
            "evidence_projection_state",
        ):
            connection.execute(f'DROP TABLE IF EXISTS "{table_name}"')
        connection.execute(
            "ALTER TABLE task_completion_cycles "
            "DROP COLUMN completion_evidence_bundle_id"
        )
        connection.execute(
            "ALTER TABLE task_completion_cycles "
            "DROP COLUMN evidence_basis_version"
        )
        connection.execute("DELETE FROM schema_migrations WHERE version = 19")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
