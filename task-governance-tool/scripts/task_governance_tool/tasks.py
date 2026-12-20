"""Task operation services."""

from __future__ import annotations

import re
import hashlib
import json
import secrets
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from task_governance_tool.completion import (
    CompletionEvidenceError,
    CompletionRequest,
    CompletionResolution,
    WRITABLE_EVIDENCE_KINDS,
    completion_evidence_values,
    resolve_completion_request,
    resolve_git_commit,
    validate_evidence_matrix,
)
from task_governance_tool.git_snapshot import (
    GitSnapshotError,
    verify_git_snapshot_commit,
)
from task_governance_tool.evidence_ledger import (
    EvidenceSource,
    TargetCaptureBinding,
    build_evidence_reference,
    canonical_json_bytes,
)
from task_governance_tool.evidence_projection import (
    EvidenceProjectionError,
    build_native_bundle_plan,
    required_native_bundle_link_count,
)
from task_governance_tool.ordering import (
    ADVANCED_STATUSES,
    canonical_lane,
    canonical_lane_sql,
    duplicate_lane_order_sql,
    first_out_of_order_advanced_task,
    incomplete_predecessor_sql,
)
from task_governance_tool.evidence_repository import (
    capture_or_reuse_current_authority_snapshot_locked,
    persist_evidence_reference_locked,
)
from task_governance_tool.evidence_validation_repository import (
    read_native_completion_bundle_basis_locked,
)
from task_governance_tool.storage import (
    SCHEMA_VERSION,
    DatabaseTarget,
    PreparedCompletionBundleMember,
    PreparedCompletionEvidenceBundle,
    PreparedCompletionFindingSnapshot,
    PreparedCriterionEvidenceLink,
    ProjectIdentity,
    StorageError,
    _ValidatedViewerTaskBatch,
    _consume_validated_viewer_task_batch,
    allocate_native_completion_identity_locked,
    begin_initialized_write,
    completion_history_inconsistent,
    current_schema_version,
    insert_completion_cycle_locked,
    insert_native_completion_cycle_locked,
    match_current_done_completion_cycle_locked,
    prepare_native_completion_cycle_locked,
    utc_now,
)
from task_governance_tool.stored_task_validation import (
    iter_stored_task_batches,
    fetch_stored_task_row,
    fetch_stored_task_rows,
    fetch_validated_current_task_row,
    stored_task_sqlite_error,
    validate_current_stored_task_rows,
    validate_stored_task_rows,
    _validated_task_facts,
)
from task_governance_tool.task_values import (
    KINDS,
    PRIORITIES,
    SQLITE_INT64_MAX,
    STATUSES,
    TASK_VERIFICATION_INPUT_LIMIT,
    TEXT_LIMITS,
    TaskValidationError,
    validate_choice,
    validate_event_summary,
    validate_lane,
    validate_lane_order,
    validate_limit,
    validate_review_tier,
    validate_sqlite_int64,
    validate_task_id,
    validate_text,
    validation_error,
)
from task_governance_tool.verification_runner import (
    VerificationRunnerGateSelection,
)


RunnerSelectionProvider = Callable[
    [Mapping[str, Any], str],
    VerificationRunnerGateSelection | None,
]

from task_governance_tool.verification_declaration import (
    merge_declaration_fields, normalize_not_required_reason, verification_requirement,
)
from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool import task_ownership
from task_governance_tool.review_finalization_basis import FinalizationBasis, require_no_findings


PUBLIC_TASK_FIELDS = (
    "task_id",
    "project_id",
    "title",
    "description",
    "kind",
    "lane",
    "lane_order",
    "priority",
    "status",
    "blocked_reason",
    "pause_reason",
    "review_tier",
    "verification",
    "verification_not_required_reason",
    "tags",
    "created_at",
    "updated_at",
    "completed_at",
)

PUBLIC_EVENT_FIELDS = (
    "task_event_id",
    "task_id",
    "project_id",
    "event_type",
    "summary",
    "created_at",
)

TASK_SHOW_FIELDS = PUBLIC_TASK_FIELDS + (
    "completion_commit_required",
    "completion_commit_hash",
    "completion_evidence_kind",
    "completion_evidence_revision",
    "completion_evidence_reason",
    "external_revision_approved",
    "review_target_kind",
    "review_target_value",
    "review_target_base_revision",
    "review_target_generation",
)

VIEWER_TASK_FIELDS = tuple(
    field
    for field in TASK_SHOW_FIELDS
    if field not in {"review_target_base_revision", "verification_not_required_reason"}
)

@dataclass
class TaskRepositoryError(Exception):
    code: str
    message: str

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class AddTaskResult:
    task: dict[str, Any]
    event: dict[str, Any]
    contract_write: dict[str, Any] | None = None


@dataclass(frozen=True)
class TaskListResult:
    tasks: list[dict[str, Any]]
    count: int
    limit: int


@dataclass(frozen=True)
class ViewerTaskListResult:
    tasks: list[dict[str, Any]]
    event_count: int


@dataclass(frozen=True)
class CurrentTaskResult:
    tasks: list[dict[str, Any]]
    count: int
    total_matching: int
    limit: int
    statuses: tuple[str, ...]
    validated_rows: tuple[sqlite3.Row, ...] = field(default_factory=tuple, repr=False, compare=False)


@dataclass(frozen=True)
class EditTaskResult:
    task: dict[str, Any]
    changed_fields: list[str]
    event: dict[str, Any] | None
    contract_write: dict[str, Any] | None = None
    procedure_changed: bool = False


TaskEditBasisPrecommitValidator = Callable[
    [dict[str, Any], dict[str, Any]],
    None,
]


@dataclass(frozen=True)
class CompletionBasis:
    task: dict[str, Any] = field(repr=False)
    review_evidence: dict[str, Any] | None = field(repr=False)
    verification_gate: Any = field(repr=False)
    runner_selection: VerificationRunnerGateSelection | None = field(repr=False)
    review_error: tuple[str, str, str | None] | None
    predecessor_incomplete: bool
    lane_order_conflict: bool
    semantic_token: str
    ownership: task_ownership.OwnershipBasis | None = field(default=None, repr=False)


@dataclass(frozen=True)
class CompletionPlan:
    request: CompletionRequest
    basis: CompletionBasis = field(repr=False)
    resolution: CompletionResolution
    finalization_basis: FinalizationBasis | None = field(default=None, repr=False)
    before_native_write: Callable[[], None] | None = field(default=None, repr=False, compare=False)


def validate_task_input(
    *,
    title: Any,
    description: Any = "",
    kind: Any = "optional",
    lane: Any = "",
    lane_order: Any = None,
    priority: Any = "normal",
    status: Any = "ready",
    blocked_reason: Any = "",
    pause_reason: Any = "",
    review_tier: Any = 1,
    verification: Any = "",
    verification_not_required_reason: Any = None,
    tags: Any = "",
    add_note: Any = None,
) -> dict[str, Any]:
    normalized = {
        "title": validate_text("title", title, required=True, limit=TEXT_LIMITS["title"]),
        "description": validate_text("description", description, limit=TEXT_LIMITS["description"]),
        "kind": validate_choice("kind", kind, KINDS, "invalid_kind"),
        "lane": validate_lane(lane),
        "lane_order": validate_lane_order(lane_order),
        "priority": validate_choice("priority", priority, PRIORITIES, "invalid_priority"),
        "status": validate_choice("status", status, STATUSES, "invalid_status"),
        "blocked_reason": validate_text("blocked_reason", blocked_reason),
        "pause_reason": validate_text(
            "pause_reason",
            pause_reason,
            limit=TEXT_LIMITS["pause_reason"],
        ),
        "review_tier": validate_review_tier(review_tier),
        "verification": validate_text(
            "verification",
            verification,
            limit=TASK_VERIFICATION_INPUT_LIMIT,
        ),
        "tags": validate_text("tags", tags, limit=TEXT_LIMITS["tags"]),
    }
    normalized["verification_not_required_reason"] = (
        normalize_not_required_reason(verification_not_required_reason)
        if verification_not_required_reason is not None else ""
    )
    verification_requirement(normalized["verification"], normalized["verification_not_required_reason"])
    if normalized["status"] == "blocked" and not normalized["blocked_reason"].strip():
        raise validation_error(
            "blocked_reason_required",
            "blocked_reason is required when status is blocked",
            "blocked_reason",
        )
    if normalized["status"] == "done":
        raise validation_error(
            "initial_done_forbidden",
            "task add --status done is prohibited; add the task first and complete it with task edit",
            "status",
        )
    if normalized["status"] == "paused":
        raise validation_error(
            "initial_paused_forbidden",
            "task add --status paused is prohibited; pause work with task edit after it starts",
            "status",
        )
    if normalized["pause_reason"]:
        raise validation_error(
            "invalid_argument",
            "pause_reason may be recorded only while a task is paused",
            "pause_reason",
        )
    if add_note is not None:
        normalized["add_note"] = validate_text("add_note", add_note, limit=TEXT_LIMITS["add_note"])
    return normalized


def generate_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def next_lane_order(connection: sqlite3.Connection, project_id: str, lane: str) -> int:
    row = connection.execute(
        f"""
        SELECT MAX(lane_order) AS max_order
          FROM tasks
         WHERE project_id = ?
           AND kind = 'sequential'
           AND {canonical_lane_sql("lane")} = ?
        """,
        (project_id, lane),
    ).fetchone()
    if row is None or row["max_order"] is None:
        return 1
    maximum = int(row["max_order"])
    if maximum >= SQLITE_INT64_MAX:
        raise validation_error(
            "invalid_argument",
            "lane_order cannot be assigned because the lane reached SQLite's signed 64-bit maximum",
            "lane_order",
        )
    return maximum + 1


def row_to_task(row: sqlite3.Row) -> dict[str, Any]:
    row_keys = set(row.keys())
    result = {field: row[field] for field in PUBLIC_TASK_FIELDS if field in row_keys}
    result["verification_requirement"] = verification_requirement(
        row["verification"], result.get("verification_not_required_reason", ""),
    )
    return result


def canonical_lane_order_conflict(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    lane: str,
    lane_order: int,
) -> bool:
    row = connection.execute(
        f"""
        SELECT 1
          FROM tasks
         WHERE project_id = ?
           AND kind = 'sequential'
           AND task_id != ?
           AND {canonical_lane_sql("lane")} = ?
           AND lane_order = ?
         LIMIT 1
        """,
        (project_id, task_id, canonical_lane(lane), lane_order),
    ).fetchone()
    return row is not None


def row_to_show_task(row: sqlite3.Row) -> dict[str, Any]:
    row_keys = set(row.keys())
    return {**row_to_task(row), **{
        field: row[field] for field in TASK_SHOW_FIELDS if field in row_keys
    }}


def row_to_viewer_task(row: sqlite3.Row) -> dict[str, Any]:
    row_keys = set(row.keys())
    return {field: row[field] for field in VIEWER_TASK_FIELDS if field in row_keys}


def row_to_internal_task(row: sqlite3.Row) -> dict[str, Any]:
    # Current/next batch queries append display metadata to tasks.*. Those
    # values are not stored Task state and must not make a fresh Runner read
    # appear different from the retained selected row.
    display_fields = {
        "total_matching", "latest_event_id", "latest_event_type",
        "latest_event_summary", "latest_event_created_at",
    }
    return {key: row[key] for key in row.keys() if key not in display_fields}


def row_to_event(
    row: dict[str, Any] | sqlite3.Row,
    *,
    include_note_body: bool = False,
    deduplicate_note_summary: bool = False,
    expected_project_id: str | None = None,
    expected_task_id: str | None = None,
) -> dict[str, Any]:
    event = {field: row[field] for field in PUBLIC_EVENT_FIELDS}
    if type(event["summary"]) is not str or len(event["summary"]) > TEXT_LIMITS["event_summary"]:
        raise StorageError("project_state_unreadable", "project state could not be read safely")
    try:
        validate_event_summary(event["summary"])
    except TaskValidationError as exc:
        raise StorageError("project_state_unreadable", "project state could not be read safely") from exc
    if include_note_body:
        event["note_body"] = validated_event_note(row, expected_project_id=expected_project_id,
                                                  expected_task_id=expected_task_id)
        if deduplicate_note_summary and event["note_body"] is not None:
            event["summary"] = note_display_summary(event["event_type"], event["summary"], event["note_body"])
    return event


def validated_event_note(row: dict[str, Any] | sqlite3.Row, *,
                         expected_project_id: str | None = None,
                         expected_task_id: str | None = None) -> str | None:
    """Null means no retained full body; never reconstruct it from summary prose."""
    if "note_body" not in row.keys() or row["note_body"] is None:
        return None
    body = row["note_body"]
    if (type(body) is not str or row["event_type"] not in {"note_added", "task_updated", "review_tier_changed"}
            or (expected_project_id is not None and row["project_id"] != expected_project_id)
            or (expected_task_id is not None and row["task_id"] != expected_task_id)):
        raise StorageError("project_state_unreadable", "project state could not be read safely")
    try:
        validate_text("add_note", body, limit=TEXT_LIMITS["add_note"])
        if not body.strip():
            raise StorageError("project_state_unreadable", "project state could not be read safely")
    except TaskValidationError as exc:
        raise StorageError("project_state_unreadable", "project state could not be read safely") from exc
    return body


def fetch_task_event_rows(connection: sqlite3.Connection, query: str,
                          parameters: tuple) -> list[sqlite3.Row]:
    try:
        return connection.execute(query, parameters).fetchall()
    except (sqlite3.Error, UnicodeError) as exc:
        raise stored_task_sqlite_error(exc) from exc


def find_task_ids_by_completion_commit_hash(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    completion_commit_hash: Any,
) -> list[str]:
    commit_hash = validate_text(
        "completion_commit_hash",
        completion_commit_hash,
        required=True,
        limit=TEXT_LIMITS["completion_commit_hash"],
    )
    rows = connection.execute(
        """
        SELECT task_id
          FROM tasks
         WHERE project_id = ?
           AND completion_commit_hash = ?
         ORDER BY task_id
        """,
        (project.project_id, commit_hash),
    ).fetchall()
    return [str(row["task_id"]) for row in rows]


def split_tags(tags: str) -> list[str]:
    return [tag.strip() for tag in tags.split(",") if tag.strip()]


def task_matches_tag(tags: str, requested: str) -> bool:
    return requested in split_tags(tags)


def create_task_event(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    event_type: str,
    summary: str,
    created_at: str,
    completion_cycle_id: str | None = None,
    note_body: str | None = None,
) -> dict[str, Any]:
    if completion_cycle_id is not None:
        cycle = connection.execute(
            """
            SELECT project_id, task_id, origin
              FROM task_completion_cycles
             WHERE completion_cycle_id = ?
            """,
            (completion_cycle_id,),
        ).fetchone()
        completion_event = event_type in {
            "task_updated",
            "review_tier_changed",
        }
        reopen_event = event_type == "task_reopened"
        if (
            cycle is None
            or str(cycle["project_id"]) != project_id
            or str(cycle["task_id"]) != task_id
            or (
                completion_event
                and str(cycle["origin"]) != "native_done"
            )
            or not (completion_event or reopen_event)
        ):
            raise completion_history_inconsistent()
        linked = int(
            connection.execute(
                """
                SELECT COUNT(*)
                  FROM task_events
                 WHERE completion_cycle_id = ?
                   AND (
                     (? = 1 AND event_type IN (
                       'task_updated', 'review_tier_changed'
                     ))
                     OR (? = 1 AND event_type = 'task_reopened')
                   )
                """,
                (
                    completion_cycle_id,
                    int(completion_event),
                    int(reopen_event),
                ),
            ).fetchone()[0]
        )
        if linked:
            raise completion_history_inconsistent()
    event = {
        "task_event_id": generate_id("tg_event"),
        "task_id": task_id,
        "project_id": project_id,
        "event_type": event_type,
        "summary": validate_event_summary(summary),
        "created_at": created_at,
        "completion_cycle_id": completion_cycle_id,
    }
    link_column = ", completion_cycle_id" if completion_cycle_id else ""
    link_value = ", :completion_cycle_id" if completion_cycle_id else ""
    note_column = ", note_body" if note_body is not None else ""
    note_value = ", :note_body" if note_body is not None else ""
    if note_body is not None:
        event["note_body"] = validate_text("add_note", note_body, required=True, limit=TEXT_LIMITS["add_note"])
    connection.execute(
        f"""
        INSERT INTO task_events(
          task_event_id, task_id, project_id, event_type, summary, created_at
          {link_column}{note_column}
        )
        VALUES (
          :task_event_id, :task_id, :project_id, :event_type, :summary,
          :created_at
          {link_value}{note_value}
        )
        """,
        event,
    )
    return row_to_event(event, include_note_body=note_body is not None)


def begin_task_write(
    connection: sqlite3.Connection,
    database_target: DatabaseTarget | None,
    *,
    review_task_id: str | None = None,
    operation_local: bool = False,
) -> None:
    if connection.in_transaction:
        return
    if database_target is not None:
        begin_initialized_write(connection, database_target, review_task_id=review_task_id, operation_local=operation_local)
    else:
        connection.execute("BEGIN IMMEDIATE")


def ensure_git_preflight_outside_transaction(
    connection: sqlite3.Connection,
) -> None:
    if connection.in_transaction:
        raise TaskRepositoryError(
            "internal_error",
            "Git preflight cannot run inside an active database transaction",
        )


TASK_BATCH_LIMIT = 64


def _rollback_task_savepoint(connection: sqlite3.Connection, savepoint: str) -> None:
    """Clean a failed slice without replacing its exception or committing it."""
    try:
        if not connection.in_transaction:
            # SQLite RAISE(ROLLBACK), for example, removed every savepoint.
            return
        connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except sqlite3.Error:
        # Isolation could not be restored. Do not leave a partial slice that a
        # caller could commit. Healthy outer transactions never take this path.
        try:
            connection.rollback()
        except sqlite3.Error:
            try:
                connection.close()
            except (sqlite3.Error, OSError):
                # Keep the operation's original failure, including when the
                # connection was already closed or POSIX descriptor retirement
                # fails after the native connection has closed.
                pass


@contextmanager
def _task_write_savepoint(connection: sqlite3.Connection):
    savepoint = f"taskgov_write_{secrets.token_hex(4)}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        yield
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    except BaseException as exc:
        _rollback_task_savepoint(connection, savepoint)
        if isinstance(exc, sqlite3.IntegrityError):
            raise TaskRepositoryError(
                "internal_error", "Task storage constraints could not be satisfied",
            ) from exc
        raise


@dataclass(frozen=True)
class _PreparedTaskAdd:
    task_id: str
    normalized: dict[str, Any]
    contract_input: dict[str, Any]
    effort_preflight: Any
    approved_procedure: Any = None


def _registration_approver(connection: sqlite3.Connection, project: ProjectIdentity, runner_candidate: bool) -> Callable:
    """Bind procedure validation to a single Task registration or batch."""
    repo = Path(project.canonical_repo)
    if runner_candidate:
        from .runner_procedure_edit import registration_approver

        return registration_approver(connection, repo)
    from .verification_procedure import approve_verification_procedure

    return partial(approve_verification_procedure, repo=repo)


def _prepare_task_add(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    effort_profile: Any | None = None,
    approve: Callable,
    **task_input: Any,
) -> _PreparedTaskAdd:
    from task_governance_tool.contracts import CONTRACT_ADD_STATUSES
    from task_governance_tool.contract_content import normalize_contract_input, split_contract_input

    task_input, contract_input = split_contract_input(task_input)
    has_procedure = "verification_procedure" in task_input
    raw_procedure = task_input.pop("verification_procedure", None)
    raw_status = task_input.get("status", "ready")
    if (
        contract_input
        and isinstance(raw_status, str)
        and raw_status.strip() in STATUSES
        and raw_status.strip() not in CONTRACT_ADD_STATUSES
    ):
        raise validation_error(
            "contract_activation_forbidden",
            "an initial Contract is not allowed for this task status",
            "status",
        )
    normalized = validate_task_input(**task_input)
    task_id = generate_id("tg_task")
    if contract_input:
        normalize_contract_input(contract_input, task_id=task_id, revision=1, initial=True)
    approved_procedure = None
    if has_procedure:
        if not contract_input:
            raise validation_error("invalid_argument", "a verification procedure requires a Task Contract", "verification_procedure")
        approved_procedure = approve(raw_procedure, verification=normalized["verification"])
    from task_governance_tool.effort import prepare_task_transition

    effort_preflight = prepare_task_transition(
        connection,
        project,
        task_id=task_id,
        previous_status=None,
        current_status=str(normalized["status"]),
        profile=effort_profile,
    )
    return _PreparedTaskAdd(task_id, normalized, contract_input, effort_preflight, approved_procedure)


def add_task(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    effort_profile: Any | None = None,
    runner_candidate: bool = False,
    database_target: DatabaseTarget | None = None,
    caller: CallerIdentity = CallerIdentity(None),
    **task_input: Any,
) -> AddTaskResult:
    approve = _registration_approver(connection, project, runner_candidate)
    prepared = _prepare_task_add(connection, project, effort_profile=effort_profile, approve=approve, **task_input)
    return _add_prepared_task(connection, project, prepared, effort_profile=effort_profile,
                              database_target=database_target, caller=caller)


def add_tasks(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    task_inputs: list[dict[str, Any]],
    runner_candidate: bool = False,
    effort_profile: Any | None = None,
    database_target: DatabaseTarget | None = None,
    caller: CallerIdentity = CallerIdentity(None),
) -> list[AddTaskResult]:
    if not 1 <= len(task_inputs) <= TASK_BATCH_LIMIT:
        raise validation_error("invalid_argument", "Task batch requires 1 through 64 inputs")
    ensure_git_preflight_outside_transaction(connection)
    approve = _registration_approver(connection, project, runner_candidate)
    prepared = [
        _prepare_task_add(connection, project, effort_profile=effort_profile, approve=approve, **values)
        for values in task_inputs
    ]
    begin_task_write(connection, database_target, operation_local=True)
    with _task_write_savepoint(connection):
        results = [
            _add_prepared_task(connection, project, item, effort_profile=effort_profile,
                               database_target=database_target, caller=caller)
            for item in prepared
        ]
    return results


def _add_prepared_task(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    prepared: _PreparedTaskAdd,
    *,
    effort_profile: Any | None,
    database_target: DatabaseTarget | None,
    caller: CallerIdentity,
) -> AddTaskResult:
    from task_governance_tool.contracts import add_initial_contract
    from task_governance_tool.effort import record_task_transition

    task_id = prepared.task_id
    normalized = prepared.normalized
    contract_input = prepared.contract_input
    effort_preflight = prepared.effort_preflight
    begin_task_write(connection, database_target, operation_local=True)

    lane = normalized["lane"]
    lane_order = normalized["lane_order"]
    if normalized["kind"] == "sequential":
        lane = lane or "default"
        if lane_order is None:
            lane_order = next_lane_order(connection, project.project_id, lane)

    now = utc_now()
    completed_at = now if normalized["status"] == "done" else None
    schema_version = current_schema_version(connection)
    row = {
        "task_id": task_id,
        "project_id": project.project_id,
        "title": normalized["title"],
        "description": normalized["description"],
        "kind": normalized["kind"],
        "lane": lane,
        "lane_order": lane_order,
        "priority": normalized["priority"],
        "status": normalized["status"],
        "blocked_reason": normalized["blocked_reason"],
        "pause_reason": normalized["pause_reason"],
        "review_tier": normalized["review_tier"],
        "verification": normalized["verification"],
        "tags": normalized["tags"],
        "created_at": now,
        "updated_at": now,
        "completed_at": completed_at,
    }
    completion_history_column = ""
    completion_history_value = ""
    declaration_column = declaration_value = ""
    if schema_version >= 23:
        row["verification_not_required_reason"] = normalized["verification_not_required_reason"]
        declaration_column = ", verification_not_required_reason"
        declaration_value = ", :verification_not_required_reason"
    elif normalized["verification_not_required_reason"]:
        raise validation_error("migration_required", "run setup before recording a verification declaration")
    if schema_version >= 15:
        row["completion_history_coverage"] = (
            "complete" if schema_version >= 16 else "legacy_unknown"
        )
        completion_history_column = ", completion_history_coverage"
        completion_history_value = ", :completion_history_coverage"
    contract_write: dict[str, Any] | None = None
    with _task_write_savepoint(connection):
        if row["kind"] == "sequential" and canonical_lane_order_conflict(
            connection, project_id=project.project_id, task_id=task_id,
            lane=str(row["lane"]), lane_order=int(row["lane_order"]),
        ):
            raise TaskRepositoryError(
                "invalid_argument",
                "task conflicts with an existing canonical sequential lane order",
            )
        connection.execute(
            f"""
            INSERT INTO tasks(
              task_id,
              project_id,
              title,
              description,
              kind,
              lane,
              lane_order,
              priority,
              status,
              blocked_reason,
              pause_reason,
              review_tier,
              verification,
              tags,
              created_at,
              updated_at,
              completed_at
              {completion_history_column}
              {declaration_column}
            )
            VALUES (
              :task_id,
              :project_id,
              :title,
              :description,
              :kind,
              :lane,
              :lane_order,
              :priority,
              :status,
              :blocked_reason,
              :pause_reason,
              :review_tier,
              :verification,
              :tags,
              :created_at,
              :updated_at,
              :completed_at
              {completion_history_value}
              {declaration_value}
            )
            """,
            row,
        )
        if schema_version >= 24:
            task_ownership.initialize_task(
                connection, project_id=project.project_id, task_id=task_id,
                status=str(row["status"]), caller=caller, now=now,
            )
        if row["kind"] == "sequential":
            invalid_task_id = first_out_of_order_advanced_task(
                connection,
                project_id=project.project_id,
                lanes={str(row["lane"])},
            )
            if invalid_task_id is not None:
                raise TaskRepositoryError(
                    "sequential_predecessor_incomplete",
                    "sequential lane contains active, review-pending, or done work with an incomplete predecessor",
                )
        if contract_input:
            contract_write = add_initial_contract(
                connection,
                project_id=project.project_id,
                task_id=task_id,
                status=str(row["status"]),
                contract_input=contract_input,
                created_at=now,
            ).to_dict()
        if schema_version >= 18:
            capture_or_reuse_current_authority_snapshot_locked(
                connection,
                project_id=project.project_id,
                task_id=task_id,
                created_at=now,
            )
        if prepared.approved_procedure is not None:
            from task_governance_tool.verification_procedure import ResolvedProcedure
            from task_governance_tool.verification_procedure_repository import record_approved_procedure

            if schema_version < 39:
                raise validation_error("migration_required", "run setup before recording a verification procedure")
            if isinstance(prepared.approved_procedure, ResolvedProcedure):
                from . import runner_procedure_store

                runner_procedure_store.update(connection, project.project_id, task_id,
                                              expected=None, approved=prepared.approved_procedure)
            else:
                record_approved_procedure(
                    connection, project_id=project.project_id, task_id=task_id,
                    approved=prepared.approved_procedure,
                )
        event = create_task_event(
            connection,
            project_id=project.project_id,
            task_id=task_id,
            event_type="task_added",
            summary=("Task registered with an approved verification procedure"
                     if prepared.approved_procedure is not None else "Task registered"),
            created_at=now,
        )
        record_task_transition(
            connection,
            project,
            task_id=task_id,
            previous_status=None,
            current_status=str(row["status"]),
            profile=effort_profile,
            occurred_at=now,
            preflight=effort_preflight,
        )
        task = fetch_stored_task_row(
            connection,
            "SELECT * FROM tasks WHERE task_id = ?",
            (task_id,),
        )
        if task is None:
            raise TaskRepositoryError(
                "internal_error",
                "task was not readable after insert",
            )
        validate_stored_task_rows(
            [task],
            connection=connection,
            source_schema_version=schema_version,
            expected_project_id=project.project_id,
        )
        result = AddTaskResult(
            task=task_ownership.project_tasks(connection, [row_to_task(task)], caller)[0],
            event=event,
            contract_write=contract_write,
        )
    return result


def list_tasks(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    status: Any = None,
    kind: Any = None,
    lane: Any = None,
    priority: Any = None,
    tag: Any = None,
    limit: Any = None,
    include_done: bool = False,
    caller: CallerIdentity = CallerIdentity(None),
) -> TaskListResult:
    filters: list[str] = ["project_id = ?"]
    values: list[Any] = [project.project_id]
    if status is not None:
        filters.append("status = ?")
        values.append(validate_choice("status", status, STATUSES, "invalid_status"))
    elif not include_done:
        filters.append("status NOT IN ('done', 'cancelled')")
    if kind is not None:
        filters.append("kind = ?")
        values.append(validate_choice("kind", kind, KINDS, "invalid_kind"))
    if lane is not None:
        filters.append(f"{canonical_lane_sql('lane')} = ?")
        values.append(validate_lane(lane))
    if priority is not None:
        filters.append("priority = ?")
        values.append(validate_choice("priority", priority, PRIORITIES, "invalid_priority"))
    requested_tag = None
    if tag is not None:
        requested_tag = validate_text("tag", tag, required=True, limit=TEXT_LIMITS["tags"])

    row_limit = validate_limit(limit)
    query = f"""
        SELECT *
          FROM tasks
         WHERE {" AND ".join(filters)}
         ORDER BY
           CASE priority
             WHEN 'urgent' THEN 0
             WHEN 'high' THEN 1
             WHEN 'normal' THEN 2
             ELSE 3
           END,
           {canonical_lane_sql("lane")},
           lane_order IS NULL,
           lane_order,
           created_at,
           task_id
    """
    query_values = list(values)
    if requested_tag is None:
        query += " LIMIT ?"
        query_values.append(row_limit)
    batches = (iter_stored_task_batches(connection, query, query_values)
               if requested_tag is not None else
               (fetch_stored_task_rows(connection, query, query_values),))
    rows = []
    source_schema_version = current_schema_version(connection) if requested_tag is not None else None
    try:
        for stored_rows in batches:
            with _validated_task_facts(connection, stored_rows, project_id=project.project_id,
                    source_schema_version=source_schema_version) as facts:
                selected_rows = []
                # Validate every candidate, including those after the output is full.
                # Only matching output rows need a public projection or retention.
                for row in stored_rows:
                    if len(rows) + len(selected_rows) < row_limit and (requested_tag is None or task_matches_tag(row["tags"], requested_tag)):
                        selected_rows.append(row_to_task(row))
                rows.extend(task_ownership.project_tasks(connection, selected_rows, caller, _validated=facts))
    finally:
        if requested_tag is not None:
            batches.close()
    tasks = rows
    return TaskListResult(tasks=tasks, count=len(tasks), limit=row_limit)


def validate_completion_commit_hash(value: Any) -> str:
    return validate_text(
        "completion_commit_hash",
        value,
        limit=TEXT_LIMITS["completion_commit_hash"],
    )


def note_event_summary(note: str, recorded_markers: list[str] | None = None) -> str:
    prefix = "Note added: "
    suffix = ""
    if recorded_markers:
        suffix = f"; Recorded: {', '.join(recorded_markers)}"
    limit = TEXT_LIMITS["event_summary"]
    note_limit = limit - len(prefix) - len(suffix)
    if note_limit <= 0:
        return prefix + suffix[: limit - len(prefix)]
    if len(note) <= note_limit:
        return prefix + note + suffix
    if note_limit <= 3:
        return prefix + note[:note_limit] + suffix
    return prefix + note[: note_limit - 3] + "..." + suffix


def note_display_summary(event_type: str, summary: str, note: str) -> str:
    """Project only provable generated duplicates; keep ambiguous stored prose."""
    if event_type in {"note_added", "task_updated"}:
        candidates = set()
        if summary == note_event_summary(note):
            candidates.add("Note added")
        marker = "; Recorded: "
        position = summary.find(marker)
        while position >= 0:
            # A delimiter may be part of caller text. Accept only an exact
            # regeneration with the entire suffix, and preserve ambiguity.
            suffix = summary[position:]
            if summary == note_event_summary(note, [suffix[len(marker):]]):
                candidates.add("Note added" + suffix)
            position = summary.find(marker, position + 1)
        if len(candidates) == 1:
            return candidates.pop()

    transition = (
        event_type == "task_updated" and summary.startswith((
            "Paused: ", "Resumed from paused; Previous reason: ", "Pause reason updated: "))
        or event_type == "review_tier_changed" and re.match(
            r"^Review tier changed: [012] -> [012]; Reason: ", summary) is not None
    )
    suffix = f"; Note: {note}"
    # At the capacity boundary a reason can itself end with a matching note
    # fragment while the actual suffix was omitted. Do not infer that boundary.
    if transition and len(summary) < TEXT_LIMITS["event_summary"] and summary.endswith(suffix):
        base = summary[:-len(suffix)]
        if summary == bounded_transition_summary(base, "", recorded_markers=[], note=note):
            return base
    return summary


def bounded_event_summary(prefix: str, value: str, suffix: str = "") -> str:
    limit = TEXT_LIMITS["event_summary"]
    available = limit - len(prefix)
    if available <= 0:
        return prefix[:limit]
    if len(value) > available:
        if available <= 3:
            return prefix + value[:available]
        return prefix + value[: available - 3] + "..."
    base = prefix + value
    remaining = limit - len(base)
    if len(suffix) <= remaining:
        return base + suffix
    if remaining <= 3:
        return base + suffix[:remaining]
    return base + suffix[: remaining - 3] + "..."


def bounded_transition_summary(
    prefix: str,
    value: str,
    *,
    recorded_markers: list[str],
    note: str | None,
) -> str:
    """Keep mandatory audit markers in bounded pause/resume event summaries."""
    if not recorded_markers:
        suffix = f"; Note: {note}" if note is not None else ""
        return bounded_event_summary(prefix, value, suffix)

    marker_suffix = f"; Recorded: {', '.join(recorded_markers)}"
    value_limit = TEXT_LIMITS["event_summary"] - len(prefix) - len(marker_suffix)
    if value_limit <= 0:
        return (prefix + marker_suffix)[: TEXT_LIMITS["event_summary"]]
    if len(value) > value_limit:
        value = value[: max(0, value_limit - 3)] + ("..." if value_limit >= 3 else "")
    summary = prefix + value + marker_suffix
    if note is None:
        return summary
    return bounded_event_summary(summary, "", f"; Note: {note}")


def task_edit_event_details(
    *,
    existing: dict[str, Any],
    updated: dict[str, Any],
    changed_fields: list[str],
    status_was_provided: bool,
    pause_changed: bool,
    review_tier_changed: bool,
    review_tier_change_reason: str | None,
    add_note: str | None,
    recorded_markers: list[str],
) -> tuple[str, str]:
    if review_tier_changed and review_tier_change_reason is not None:
        return (
            "review_tier_changed",
            bounded_transition_summary(
                (
                    f"Review tier changed: {existing['review_tier']} -> "
                    f"{updated['review_tier']}; Reason: "
                ),
                review_tier_change_reason,
                recorded_markers=recorded_markers,
                note=add_note,
            ),
        )
    if status_was_provided and updated["status"] == "paused":
        return (
            "task_updated",
            bounded_transition_summary(
                "Paused: ",
                str(updated["pause_reason"]),
                recorded_markers=recorded_markers,
                note=add_note,
            ),
        )
    if status_was_provided and existing["status"] == "paused":
        return (
            "task_updated",
            bounded_transition_summary(
                "Resumed from paused; Previous reason: ",
                str(existing["pause_reason"]),
                recorded_markers=recorded_markers,
                note=add_note,
            ),
        )
    if pause_changed:
        return (
            "task_updated",
            bounded_transition_summary(
                "Pause reason updated: ",
                str(updated["pause_reason"]),
                recorded_markers=recorded_markers,
                note=add_note,
            ),
        )
    if add_note is not None:
        return (
            (
                "note_added"
                if not changed_fields and not recorded_markers
                else "task_updated"
            ),
            note_event_summary(add_note, recorded_markers),
        )
    if recorded_markers:
        return "task_updated", f"Recorded: {', '.join(recorded_markers)}"
    return "task_updated", f"Updated fields: {', '.join(changed_fields)}"


def validate_task_edit_input(**edit_input: Any) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for field, value in edit_input.items():
        if field == "title":
            normalized[field] = validate_text(field, value, required=True, limit=TEXT_LIMITS["title"])
        elif field == "description":
            normalized[field] = validate_text(field, value, limit=TEXT_LIMITS["description"])
        elif field == "kind":
            normalized[field] = validate_choice(field, value, KINDS, "invalid_kind")
        elif field == "lane":
            normalized[field] = validate_lane(value)
        elif field == "lane_order":
            normalized[field] = validate_lane_order(value)
        elif field == "priority":
            normalized[field] = validate_choice(field, value, PRIORITIES, "invalid_priority")
        elif field == "status":
            normalized[field] = validate_choice(field, value, STATUSES, "invalid_status")
        elif field == "blocked_reason":
            normalized[field] = validate_text(field, value)
        elif field == "pause_reason":
            normalized[field] = validate_text(field, value, limit=TEXT_LIMITS["pause_reason"])
        elif field == "review_tier":
            normalized[field] = validate_review_tier(value)
        elif field == "verification":
            normalized[field] = validate_text(
                field,
                value,
                limit=TASK_VERIFICATION_INPUT_LIMIT,
            )
        elif field == "verification_not_required_reason":
            normalized[field] = normalize_not_required_reason(value)
        elif field == "tags":
            normalized[field] = validate_text(field, value, limit=TEXT_LIMITS["tags"])
        elif field == "add_note":
            normalized[field] = validate_text(field, value, required=True, limit=TEXT_LIMITS["add_note"])
        elif field == "reopen_reason":
            normalized[field] = validate_text(
                field,
                value,
                required=True,
                limit=TEXT_LIMITS["reopen_reason"],
            )
        elif field == "review_tier_change_reason":
            normalized[field] = validate_text(
                field,
                value,
                required=True,
                limit=TEXT_LIMITS["review_tier_change_reason"],
            )
        elif field == "completion_commit_hash":
            normalized[field] = validate_completion_commit_hash(value)
        elif field == "completion_evidence_kind":
            normalized[field] = validate_choice(
                field,
                value,
                WRITABLE_EVIDENCE_KINDS,
                "completion_evidence_conflict",
            )
        elif field == "completion_revision":
            normalized[field] = validate_text(
                field,
                value,
                limit=TEXT_LIMITS["completion_revision"],
            )
        elif field == "completion_evidence_reason":
            normalized[field] = validate_text(
                field,
                value,
                limit=TEXT_LIMITS["completion_evidence_reason"],
            )
        elif field in {
            "commit_not_required",
            "external_revision_approved",
            "verification_complete",
            "review_complete",
        }:
            if value is not True:
                raise validation_error("invalid_argument", f"{field} must be true when provided", field)
            normalized[field] = True
        else:
            raise validation_error("invalid_argument", f"{field} is not editable", field)
    explicit_evidence_fields = {
        "completion_evidence_kind",
        "completion_revision",
        "completion_evidence_reason",
        "external_revision_approved",
    }
    if "completion_commit_hash" in normalized and explicit_evidence_fields & normalized.keys():
        raise validation_error(
            "completion_evidence_conflict",
            "completion_commit_hash cannot be combined with explicit completion evidence options",
            "completion_commit_hash",
        )
    if normalized.get("commit_not_required") and (
        "completion_commit_hash" in normalized or explicit_evidence_fields & normalized.keys()
    ):
        raise validation_error(
            "completion_evidence_conflict",
            "commit_not_required cannot be combined with other completion evidence options",
            "commit_not_required",
        )
    if "completion_evidence_kind" not in normalized and (
        {"completion_revision", "completion_evidence_reason", "external_revision_approved"}
        & normalized.keys()
    ):
        raise validation_error(
            "completion_evidence_conflict",
            "completion evidence details require --completion-evidence-kind",
            "completion_evidence_kind",
        )
    if not normalized:
        raise validation_error("invalid_argument", "at least one editable field or add_note is required")
    verification_requirement(
        normalized.get("verification", ""),
        normalized.get("verification_not_required_reason", ""),
    )
    if normalized.get("status") == "blocked" and not str(normalized.get("blocked_reason", "")).strip():
        raise validation_error(
            "blocked_reason_required",
            "blocked_reason is required when status is blocked",
            "blocked_reason",
        )
    return normalized


def build_completion_request(
    task_id: Any,
    **completion_input: Any,
) -> CompletionRequest:
    """Validate the completion-only caller surface through existing edit rules."""
    normalized_task_id = validate_task_id(task_id)
    normalized = validate_task_edit_input(status="done", **completion_input)
    normalized.pop("status")

    evidence_kind = normalized.pop("completion_evidence_kind", None)
    completion_revision = str(normalized.pop("completion_revision", ""))
    completion_reason = str(
        normalized.pop("completion_evidence_reason", "")
    )
    external_approved = bool(
        normalized.pop("external_revision_approved", False)
    )
    if bool(normalized.pop("commit_not_required", False)):
        evidence_kind = "commit_not_required"
    completion_commit_hash = normalized.pop("completion_commit_hash", None)
    if completion_commit_hash is not None:
        evidence_kind = "git_commit"
        completion_revision = str(completion_commit_hash)

    request = CompletionRequest(
        task_id=normalized_task_id,
        verification_complete=bool(
            normalized.pop("verification_complete", False)
        ),
        review_complete=bool(normalized.pop("review_complete", False)),
        completion_evidence_kind=(
            str(evidence_kind) if evidence_kind is not None else None
        ),
        completion_revision=completion_revision,
        completion_evidence_reason=completion_reason,
        external_revision_approved=external_approved,
    )
    if normalized:
        raise validation_error(
            "invalid_argument",
            "task complete accepts only completion evidence and confirmations",
        )
    return request


def suggested_next_action(
    task: dict[str, Any],
    *,
    review_evidence: dict[str, Any] | None = None,
    verification_evidence: dict[str, Any] | None = None,
) -> str:
    status = task["status"]
    if status == "ready":
        return "Start work, then update the task state when work begins or the status changes."
    if status == "in_progress":
        return "Continue work, or update the task status when the execution unit changes."
    if status == "blocked":
        return "Resolve the blocker, or choose another ready task."
    if status == "review_pending":
        if (
            review_evidence is not None
            and verification_evidence is not None
            and verification_evidence["gate"]["required"]
            and verification_evidence["gate"]["satisfied"]
        ):
            # Reuse the completion gate's ordering, including old/fresh findings;
            # presentation must not invent another Receipt eligibility rule.
            from task_governance_tool.reviews import first_review_gate_error

            error = first_review_gate_error(review_evidence)
            gate = review_evidence["gate"]
            missing = gate["required_independent_passes"] - gate["qualifying_independent_passes"]
            if error is not None and error.code == "review_receipts_insufficient" and missing > 0:
                return (
                    f"Current target needs {missing} more independent PASS review(s). "
                    "Obtain any unperformed reviews, then process actual results through "
                    "the already selected completion route and its retained continuation instructions."
                )
        return "Complete the required review gate, then update the task status."
    if status == "paused":
        return "Review the pause reason, then resume the task to in_progress when safe."
    if status == "done":
        return "No next action; the task is done."
    if status == "cancelled":
        return "No next action; the task is cancelled."
    return "Inspect the task status before choosing the next action."


def list_tasks_for_viewer(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    event_limit: int = 10,
    source_schema_version: int = SCHEMA_VERSION,
) -> ViewerTaskListResult:
    """Return a Viewer projection with ordinary complete Task validation."""

    return _list_tasks_for_viewer(
        connection,
        project,
        event_limit=event_limit,
        source_schema_version=source_schema_version,
        validated_task_batch=None,
    )


def _list_tasks_for_validated_viewer_snapshot(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    validated_task_batch: _ValidatedViewerTaskBatch,
    *,
    event_limit: int = 10,
    source_schema_version: int = SCHEMA_VERSION,
) -> ViewerTaskListResult:
    """Return a Viewer projection from one exact same-transaction v18 proof."""

    return _list_tasks_for_viewer(
        connection,
        project,
        event_limit=event_limit,
        source_schema_version=source_schema_version,
        validated_task_batch=validated_task_batch,
    )


def _list_tasks_for_viewer(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    event_limit: int,
    source_schema_version: int,
    validated_task_batch: _ValidatedViewerTaskBatch | None,
) -> ViewerTaskListResult:
    if not 1 <= event_limit <= 10:
        raise TaskRepositoryError(
            "internal_error",
            "viewer event limit must be between 1 and 10",
        )

    task_rows = fetch_stored_task_rows(
        connection,
        """
        SELECT *
          FROM tasks
         ORDER BY
           CASE priority
             WHEN 'urgent' THEN 0
             WHEN 'high' THEN 1
             WHEN 'normal' THEN 2
             ELSE 3
           END,
           lane,
           lane_order IS NULL,
           lane_order,
           created_at,
           task_id
        """,
    )
    if validated_task_batch is None:
        validate_stored_task_rows(
            task_rows,
            connection=connection,
            source_schema_version=source_schema_version,
            expected_project_id=project.project_id,
        )
    else:
        _consume_validated_viewer_task_batch(
            connection,
            validated_task_batch,
            project_id=project.project_id,
            source_schema_version=source_schema_version,
            task_rows=task_rows,
        )

    from task_governance_tool.reviews import _read_viewer_review_evidence

    review_evidence = _read_viewer_review_evidence(
        connection, project.project_id, task_rows,
        source_schema_version=source_schema_version,
    )

    tasks: list[dict[str, Any]] = []
    event_count = 0
    for task_row, evidence in zip(task_rows, review_evidence, strict=True):
        task = row_to_viewer_task(task_row)
        event_rows = connection.execute(
            """
            SELECT *
              FROM task_events
             WHERE project_id = ?
               AND task_id = ?
             ORDER BY created_at DESC, rowid DESC
             LIMIT ?
            """,
            (project.project_id, task["task_id"], event_limit),
        ).fetchall()
        events = [row_to_event(row) for row in event_rows]
        task["events"] = events
        task["review_evidence"] = evidence
        for receipt in task["review_evidence"]["recent_receipts"]:
            receipt.pop("review_provenance", None)
        tasks.append(task)
        event_count += len(events)

    return ViewerTaskListResult(tasks=tasks, event_count=event_count)


CURRENT_STATUSES = ("in_progress", "review_pending", "paused", "blocked")


def validate_current_status_filter(value: Any = None) -> str | None:
    if value is None:
        return None
    return validate_choice("status", value, CURRENT_STATUSES, "invalid_status")


def current_suggested_next_action(task: dict[str, Any]) -> str:
    status = task["status"]
    if status == "in_progress":
        return "continue the task and inspect its latest event"
    if status == "review_pending":
        return "complete the required review gate"
    if status == "paused":
        reason = str(task.get("pause_reason", "")).strip()
        suffix = f": {reason}" if reason else ""
        return f"review the pause reason and resume explicitly when safe{suffix}"
    reason = str(task.get("blocked_reason", "")).strip()
    suffix = f": {reason}" if reason else ""
    return f"resolve or reassess the blocker{suffix}"


def list_current_tasks(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    limit: Any = None,
    status: Any = None,
    caller: CallerIdentity = CallerIdentity(None),
    for_context: bool = False,
) -> CurrentTaskResult:
    row_limit = validate_limit(limit, default=20)
    status_filter = validate_current_status_filter(status)
    if status_filter is None:
        status_predicate = (
            "task.status IN ('in_progress', 'review_pending', 'paused', 'blocked')"
        )
        parameters: tuple[Any, ...] = (project.project_id, row_limit)
        result_statuses = CURRENT_STATUSES
    else:
        status_predicate = "task.status = ?"
        parameters = (project.project_id, status_filter, row_limit)
        result_statuses = (status_filter,)
    if for_context and current_schema_version(connection) >= 24:
        status_predicate += (
            " AND EXISTS (SELECT 1 FROM task_ownership AS owner WHERE owner.task_id=task.task_id "
            "AND owner.project_id=task.project_id AND "
            "((owner.state='owned' AND owner.owner_session_id=?) OR "
            "(owner.state='completion_only' AND owner.completion_session_id=?)))"
        )
        parameters = (*parameters[:-1], caller.session_id, caller.session_id, parameters[-1])
    rows = fetch_stored_task_rows(
        connection,
        f"""
        SELECT
          task.*,
          COUNT(*) OVER() AS total_matching,
          latest.task_event_id AS latest_event_id,
          latest.event_type AS latest_event_type,
          latest.summary AS latest_event_summary,
          latest.created_at AS latest_event_created_at
          FROM tasks AS task
          LEFT JOIN task_events AS latest
            ON latest.rowid = (
              SELECT event.rowid
                FROM task_events AS event
               WHERE event.project_id = task.project_id
                 AND event.task_id = task.task_id
               ORDER BY event.created_at DESC, event.rowid DESC
               LIMIT 1
            )
         WHERE task.project_id = ?
           AND {status_predicate}
         ORDER BY
           CASE task.status
             WHEN 'in_progress' THEN 0
             WHEN 'review_pending' THEN 1
             WHEN 'paused' THEN 2
             ELSE 3
           END,
           CASE task.priority
             WHEN 'urgent' THEN 0
             WHEN 'high' THEN 1
             WHEN 'normal' THEN 2
             ELSE 3
           END,
           task.updated_at DESC,
           task.task_id
         LIMIT ?
        """,
        parameters,
    )
    with _validated_task_facts(connection, rows, project_id=project.project_id) as facts:
        tasks = []
        from task_governance_tool.checkpoints import read_latest_checkpoint

        for row in rows:
            task = row_to_task(row)
            if row["latest_event_id"] is None:
                task["latest_event"] = {}
            else:
                task["latest_event"] = row_to_event({
                    "task_event_id": row["latest_event_id"],
                    "task_id": task["task_id"],
                    "project_id": task["project_id"],
                    "event_type": row["latest_event_type"],
                    "summary": row["latest_event_summary"],
                    "created_at": row["latest_event_created_at"],
                })
            task["latest_checkpoint"] = read_latest_checkpoint(
                connection,
                project_id=project.project_id,
                task_id=task["task_id"],
            )
            task["suggested_next_action"] = current_suggested_next_action(task)
            tasks.append(task)
        return CurrentTaskResult(
            tasks=task_ownership.project_tasks(connection, tasks, caller, _validated=facts),
            count=len(tasks),
            total_matching=(int(rows[0]["total_matching"]) if rows else 0),
            limit=row_limit,
            statuses=result_statuses,
            validated_rows=tuple(rows),
        )


def read_task(connection: sqlite3.Connection, project_id: str, task_id: str,
              *, caller: CallerIdentity = CallerIdentity(None)) -> dict[str, Any] | None:
    row, owner = read_mutation_basis(connection, project_id, task_id)
    if row is None:
        return None
    task = row_to_task(row)
    if owner is not None:
        task["ownership"] = owner.projection(caller)
    return task


def read_internal_task(connection: sqlite3.Connection, project_id: str, task_id: str) -> dict[str, Any] | None:
    row = fetch_validated_current_task_row(
        connection,
        project_id=project_id,
        task_id=task_id,
    )
    if row is None:
        return None
    return row_to_internal_task(row)


@dataclass(frozen=True)
class SelectedTaskWriteState:
    task: dict[str, Any]
    contract: dict[str, Any]
    ownership: task_ownership.OwnershipBasis | None


def read_task_write_state(connection, project_id, task_id, caller, *, reject_done=False):
    """Acquire selected facts and authorize in this writer before any writes."""
    from task_governance_tool.contracts import read_current_contract
    if not connection.in_transaction:
        task = read_internal_task(connection, project_id, task_id)
        if task is None:
            return None
        if reject_done:
            reject_done_task_write(task)
        owner = task_ownership.capture_basis(connection, project_id=project_id, task_id=task_id)
        if owner is not None:
            task_ownership.require_mutation(connection, owner, caller)
        contract = read_current_contract(connection, project_id=project_id, task_id=task_id,
            current_revision=task["current_contract_revision"])
        return SelectedTaskWriteState(task, contract, owner)
    row = fetch_stored_task_row(connection,
        "SELECT * FROM tasks WHERE project_id = ? AND task_id = ?", (project_id, task_id))
    if row is None:
        return None
    with _validated_task_facts(connection, [row], project_id=project_id) as facts:
        task = row_to_internal_task(row)
        if reject_done:
            reject_done_task_write(task)
        owner = facts.ownership(connection, project_id, task_id)
        if owner is not None:
            task_ownership._require_mutation_basis(owner, caller)
        contract = facts.contract(connection, project_id, task)
        return SelectedTaskWriteState(task, contract, owner)


def read_mutation_basis(connection: sqlite3.Connection, project_id: str, task_id: str):
    """Capture Task content and its owner generation in the same short snapshot."""
    task, owner, _ = _read_edit_basis(connection, project_id, task_id, with_procedure=False)
    return task, owner


def _read_edit_basis(connection, project_id, task_id, *, with_procedure):
    owns_read = not connection.in_transaction
    try:
        if owns_read:
            connection.execute("BEGIN")
        row = fetch_stored_task_row(connection,
            "SELECT * FROM tasks WHERE project_id = ? AND task_id = ?", (project_id, task_id))
        if row is None:
            return None, None, None
        with _validated_task_facts(connection, [row], project_id=project_id) as facts:
            task = row_to_internal_task(row)
            procedure = None
            if with_procedure:
                from .runner_procedure_store import read

                facts.contract(connection, project_id, task)
                procedure = read(connection, project_id, task_id)
            return task, facts.ownership(connection, project_id, task_id), procedure
    finally:
        if owns_read and connection.in_transaction:
            connection.rollback()


def _completion_semantic_token(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(serialized).hexdigest()


def capture_completion_basis(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    task_id: Any,
    *,
    runner_selection: VerificationRunnerGateSelection | None = None,
) -> CompletionBasis:
    """Capture only task-local facts that can change completion readiness."""
    normalized_task_id = validate_task_id(task_id)
    task = read_internal_task(
        connection,
        project.project_id,
        normalized_task_id,
    )
    if task is None:
        raise TaskRepositoryError("not_found", "task was not found")

    predecessor_incomplete = False
    lane_order_conflict = False
    if task["kind"] == "sequential":
        predicate_row = connection.execute(
            f"""
            SELECT
              {incomplete_predecessor_sql("task")} AS predecessor_incomplete,
              {duplicate_lane_order_sql("task")} AS lane_order_conflict
              FROM tasks AS task
             WHERE task.project_id = ?
               AND task.task_id = ?
            """,
            (project.project_id, normalized_task_id),
        ).fetchone()
        predecessor_incomplete = bool(
            predicate_row is not None
            and int(predicate_row["predecessor_incomplete"])
        )
        lane_order_conflict = bool(
            predicate_row is not None
            and int(predicate_row["lane_order_conflict"])
        )
    contract_row = connection.execute(
        """
        SELECT *
          FROM task_contract_revisions
         WHERE project_id = ?
           AND task_id = ?
           AND revision = ?
        """,
        (
            project.project_id,
            normalized_task_id,
            int(task["current_contract_revision"]),
        ),
    ).fetchone()
    contract = dict(contract_row) if contract_row is not None else None

    from task_governance_tool.reviews import (
        ReviewEvidenceError,
        read_review_evidence,
    )

    review_evidence: dict[str, Any] | None
    review_error: tuple[str, str, str | None] | None = None
    try:
        review_evidence = read_review_evidence(
            connection,
            project.project_id,
            normalized_task_id,
            review_tier=int(task["review_tier"]),
            validated_task=task,
        )
    except ReviewEvidenceError as exc:
        review_evidence = None
        review_error = (exc.code, exc.message, exc.field)

    from task_governance_tool.verification_receipts import (
        current_verification_gate,
    )

    verification_gate = current_verification_gate(
        connection,
        task=task,
        runner_selection=runner_selection,
    )

    ownership = task_ownership.capture_basis(
        connection, project_id=project.project_id, task_id=normalized_task_id,
    )
    semantic_token = _completion_semantic_token(
        {
            "task": task,
            "predecessor_incomplete": predecessor_incomplete,
            "lane_order_conflict": lane_order_conflict,
            "contract": contract,
            "review_evidence": review_evidence,
            "review_error": review_error,
            "verification_gate": verification_gate.to_public(),
            "ownership": ownership.projection(CallerIdentity(None)) if ownership is not None else None,
            "runner_selection": (
                runner_selection.semantic_value()
                if runner_selection is not None
                else None
            ),
        }
    )
    return CompletionBasis(
        task=task,
        review_evidence=review_evidence,
        verification_gate=verification_gate,
        runner_selection=runner_selection,
        review_error=review_error,
        predecessor_incomplete=predecessor_incomplete,
        lane_order_conflict=lane_order_conflict,
        semantic_token=semantic_token,
        ownership=ownership,
    )


def validate_completion_state_basis(basis: CompletionBasis) -> None:
    """Reject task-state and sequential-lane blockers before Git observation."""
    reject_done_task_write(basis.task)
    if basis.task["status"] == "paused":
        raise validation_error(
            "invalid_status_transition",
            "paused tasks may resume only to in_progress",
            "status",
        )
    if basis.lane_order_conflict:
        raise TaskRepositoryError(
            "invalid_argument",
            "task conflicts with an existing canonical sequential lane order",
        )
    if basis.predecessor_incomplete:
        raise TaskRepositoryError(
            "sequential_predecessor_incomplete",
            "sequential lane contains active, review-pending, or done work with an incomplete predecessor",
        )


def validate_completion_basic_prerequisites(
    basis: CompletionBasis,
    request: CompletionRequest,
    *,
    input_error: TaskValidationError | TaskRepositoryError | None = None,
) -> None:
    """Preserve Task-state and parsed-input precedence before resolution."""

    if request.task_id != str(basis.task["task_id"]):
        raise TaskRepositoryError("not_found", "task was not found")
    validate_completion_state_basis(basis)
    if input_error is not None:
        raise input_error


def validate_completion_selector_prerequisites(
    basis: CompletionBasis,
    request: CompletionRequest,
    *,
    input_error: TaskValidationError | TaskRepositoryError | None = None,
) -> None:
    """Preserve established completion checks before package inspection."""

    validate_completion_basic_prerequisites(
        basis,
        request,
        input_error=input_error,
    )
    if basis.task.get("review_target_runner_basis_version", 0) != 2:
        return
    if not request.verification_complete:
        raise validation_error(
            "verification_required",
            "task edit --status done requires --verification-complete",
            "verification_complete",
        )
    if not request.review_complete:
        raise validation_error(
            "review_required",
            "task edit --status done requires --review-complete",
            "review_complete",
        )
    if (
        int(basis.task["review_target_generation"]) <= 0
        or not str(basis.task["review_target_kind"])
        or not str(basis.task["review_target_value"])
    ):
        raise validation_error(
            "review_target_required",
            "task completion requires a current structured review target",
            "review_target_kind",
        )
    if int(basis.task.get("review_target_capture_version", 0)) == 0:
        raise validation_error(
            "evidence_basis_stale",
            "current evidence basis must be captured again",
        )


def validate_completion_preselector_database_basis(
    basis: CompletionBasis,
    proposed_task: dict[str, Any],
    *,
    verification_complete: bool,
    review_complete: bool,
) -> None:
    """Run existing completion checks that must precede Runner selection."""
    validate_completion_state_basis(basis)
    validate_done_transition_inputs(
        proposed_task,
        status_was_provided=True,
        verification_complete=verification_complete,
        review_complete=review_complete,
    )
    if (
        int(basis.task["review_target_generation"]) <= 0
        or not str(basis.task["review_target_kind"])
        or not str(basis.task["review_target_value"])
    ):
        raise validation_error(
            "review_target_required",
            "task completion requires a current structured review target",
            "review_target_kind",
        )
    if int(basis.task.get("review_target_capture_version", 0)) == 0:
        raise validation_error(
            "evidence_basis_stale",
            "current evidence basis must be captured again",
        )


def validate_completion_database_basis(
    basis: CompletionBasis,
    proposed_task: dict[str, Any],
    *,
    verification_complete: bool,
    review_complete: bool,
) -> None:
    """Run the shared fail-fast database-only completion preflight."""
    validate_completion_preselector_database_basis(
        basis,
        proposed_task,
        verification_complete=verification_complete,
        review_complete=review_complete,
    )
    from task_governance_tool.reviews import first_review_gate_error

    if basis.verification_gate.blocking_code == "verification_requirement_unspecified":
        raise validation_error("verification_requirement_unspecified", "declare verification or an explicit not-required reason before completion")
    if basis.verification_gate.blocking_code == "evidence_basis_stale":
        raise validation_error(
            "evidence_basis_stale",
            "current evidence basis must be captured again",
        )
    if basis.verification_gate.blocking_code == "verification_receipt_required":
        raise validation_error(
            "verification_receipt_required",
            "current verification evidence is required",
        )
    if basis.verification_gate.blocking_code == "verification_receipt_blocking":
        raise validation_error(
            "verification_receipt_blocking",
            "current verification evidence does not satisfy the required result and coverage",
        )
    if not basis.verification_gate.satisfied:
        raise TaskRepositoryError(
            "invalid_verification_evidence",
            "stored verification evidence is inconsistent",
        )

    if basis.review_error is not None:
        code, message, field = basis.review_error
        raise validation_error(code, message, field)
    if basis.review_evidence is None:
        raise TaskRepositoryError(
            "internal_error",
            "completion review evidence was not available",
        )

    gate_error = first_review_gate_error(basis.review_evidence)
    if gate_error is not None:
        raise validation_error(
            gate_error.code,
            gate_error.message,
            gate_error.field,
        )


def proposed_completion_task(
    task: dict[str, Any],
    resolution: CompletionResolution,
) -> dict[str, Any]:
    proposed = dict(task)
    proposed.update(resolution.to_task_values())
    proposed.update(
        {
            "status": "done",
            "blocked_reason": "",
            "pause_reason": "",
        }
    )
    return proposed


def prepare_completion_plan(
    basis: CompletionBasis,
    project: ProjectIdentity,
    request: CompletionRequest,
    *,
    defer_gate_validation: bool = False,
    git_validation=None,
) -> CompletionPlan:
    """Resolve and validate one completion request with no open DB transaction."""
    if request.task_id != str(basis.task["task_id"]):
        raise TaskRepositoryError(
            "not_found",
            "task was not found",
        )
    validate_completion_state_basis(basis)
    try:
        resolution = resolve_completion_request(
            repo=project.canonical_repo,
            request=request,
            existing_task=basis.task,
        )
    except CompletionEvidenceError as exc:
        raise validation_error(exc.code, exc.message, exc.field) from exc
    proposed = proposed_completion_task(basis.task, resolution)
    if defer_gate_validation:
        validate_completion_preselector_database_basis(
            basis,
            proposed,
            verification_complete=request.verification_complete,
            review_complete=request.review_complete,
        )
    else:
        validate_completion_database_basis(
            basis,
            proposed,
            verification_complete=request.verification_complete,
            review_complete=request.review_complete,
        )
    revalidate_done_git_evidence(
        proposed,
        repo=project.canonical_repo,
        status_was_provided=True,
        git_validation=git_validation,
    )
    return CompletionPlan(
        request=request,
        basis=basis,
        resolution=resolution,
    )


def validate_completion_plan_basis(
    plan: CompletionPlan,
    basis: CompletionBasis,
    *,
    stale_code: str | None = None,
) -> dict[str, Any]:
    """Revalidate a cached outside-Git observation against current DB facts."""
    if plan.finalization_basis is not None:
        plan.finalization_basis.require_task(basis.task, basis.ownership)
        require_no_findings(basis.review_evidence)
    if basis.ownership != plan.basis.ownership:
        raise validation_error("task_ownership_changed", "task ownership changed; inspect current task state")
    if basis.semantic_token != plan.basis.semantic_token:
        if stale_code is not None:
            raise validation_error(
                stale_code,
                "completion readiness changed during validation; retry the check",
            )
        reject_concurrent_edit_base_change(
            plan.basis.task,
            basis.task,
            completing=True,
        )
    proposed = proposed_completion_task(basis.task, plan.resolution)
    validate_completion_database_basis(
        basis,
        proposed,
        verification_complete=plan.request.verification_complete,
        review_complete=plan.request.review_complete,
    )
    return proposed


def reject_done_task_write(task: dict[str, Any]) -> None:
    if task["status"] == "done":
        raise TaskRepositoryError(
            "done_task_requires_reopen",
            "done task writes require an explicit reopen",
        )


def update_task_row(
    connection: sqlite3.Connection,
    *,
    task_id: str,
    project_id: str,
    values: dict[str, Any],
) -> None:
    assignments = ", ".join(f"{field} = :{field}" for field in values)
    parameters = dict(values)
    parameters["task_id"] = task_id
    parameters["project_id"] = project_id
    connection.execute(
        f"""
        UPDATE tasks
           SET {assignments}
         WHERE project_id = :project_id
           AND task_id = :task_id
        """,
        parameters,
    )


def lock_and_reread_edit_owner(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    task_id: str,
    *,
    database_target: DatabaseTarget | None = None,
    completing: bool = False,
    operation_local: bool = False,
) -> dict[str, Any]:
    begin_task_write(connection, database_target, review_task_id=task_id if completing else None,
        operation_local=operation_local)
    task = read_internal_task(connection, project.project_id, task_id)
    if task is None:
        raise TaskRepositoryError("not_found", "task was not found")
    return task


def reject_concurrent_edit_base_change(
    existing: dict[str, Any],
    locked: dict[str, Any],
    *,
    completing: bool = False,
) -> None:
    reject_done_task_write(locked)
    if completing and any(
        locked[field] != existing[field]
        for field in (
            "review_target_kind",
            "review_target_value",
            "review_target_base_revision",
            "review_target_generation",
        )
    ):
        raise validation_error(
            "review_target_mismatch",
            "review target changed after completion preflight",
            "review_target_value",
        )
    ignored_fields = {"updated_at"}
    if any(
        locked[field] != existing[field]
        for field in existing
        if field not in ignored_fields
    ):
        raise TaskRepositoryError(
            "invalid_argument",
            "task changed concurrently; retry the edit against current state",
        )


def validate_proposed_done_ordering(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    proposed_done: Mapping[str, Any],
    lane_metadata_changed: bool,
    advanced_transition: bool,
) -> None:
    """Preserve the established sequential checks before gate selection."""

    if (
        proposed_done["kind"] == "sequential"
        and (lane_metadata_changed or advanced_transition)
        and canonical_lane_order_conflict(
            connection,
            project_id=project_id,
            task_id=task_id,
            lane=str(proposed_done["lane"]),
            lane_order=int(proposed_done["lane_order"]),
        )
    ):
        raise TaskRepositoryError(
            "invalid_argument",
            "task conflicts with an existing canonical sequential lane order",
        )
    if proposed_done["kind"] != "sequential":
        return
    predecessor = connection.execute(
        f"""
        SELECT 1
          FROM tasks AS earlier
         WHERE earlier.project_id = ?
           AND earlier.task_id != ?
           AND earlier.kind = 'sequential'
           AND {canonical_lane_sql("earlier.lane")} = ?
           AND earlier.lane_order < ?
           AND earlier.status NOT IN ('done', 'cancelled')
         LIMIT 1
        """,
        (
            project_id,
            task_id,
            canonical_lane(proposed_done["lane"]),
            int(proposed_done["lane_order"]),
        ),
    ).fetchone()
    if predecessor is not None:
        raise TaskRepositoryError(
            "sequential_predecessor_incomplete",
            "sequential lane contains active, review-pending, or done work with an incomplete predecessor",
        )


def validate_done_transition_inputs(
    task: dict[str, Any],
    *,
    status_was_provided: bool,
    verification_complete: bool,
    review_complete: bool,
) -> None:
    if not status_was_provided or task["status"] != "done":
        return
    if not verification_complete:
        raise validation_error(
            "verification_required",
            "task edit --status done requires --verification-complete",
            "verification_complete",
        )
    if not review_complete:
        raise validation_error(
            "review_required",
            "task edit --status done requires --review-complete",
            "review_complete",
        )
    try:
        validate_evidence_matrix(task, allow_legacy=False)
    except CompletionEvidenceError as exc:
        raise validation_error(exc.code, exc.message, exc.field) from exc
    if task["completion_evidence_kind"] == "none":
        raise validation_error(
            "commit_required",
            "task edit --status done requires explicit completion evidence",
            "completion_evidence_kind",
        )


def revalidate_done_git_evidence(
    task: dict[str, Any],
    *,
    repo: Path,
    status_was_provided: bool,
    git_validation=None,
) -> None:
    if not status_was_provided or task["status"] != "done":
        return
    completion_kind = str(task["completion_evidence_kind"])
    completion_revision = str(task["completion_evidence_revision"])
    target_kind = str(task["review_target_kind"])
    target_value = str(task["review_target_value"])
    target_base_revision = str(task["review_target_base_revision"])

    if task["completion_evidence_kind"] == "git_commit":
        try:
            resolved_completion = resolve_git_commit(
                repo,
                completion_revision,
            )
        except CompletionEvidenceError as exc:
            raise validation_error(exc.code, exc.message, exc.field) from exc
        if resolved_completion != completion_revision:
            raise validation_error(
                "git_commit_not_found_or_ambiguous",
                "stored Git completion revision no longer resolves to the recorded commit",
                "completion_revision",
            )

    if target_kind == "git_commit":
        try:
            resolved_target = resolve_git_commit(repo, target_value)
        except CompletionEvidenceError as exc:
            raise validation_error(exc.code, exc.message, "review_target_value") from exc
        if resolved_target != target_value:
            raise validation_error(
                "git_commit_not_found_or_ambiguous",
                "stored Git review target no longer resolves to the recorded commit",
                "review_target_value",
            )
        if completion_kind != "git_commit" or completion_revision != target_value:
            raise validation_error(
                "review_target_mismatch",
                "Git completion evidence must equal the current Git commit review target",
                "review_target_value",
            )
    elif target_kind == "git_snapshot":
        if completion_kind != "git_commit":
            raise validation_error(
                "review_target_mismatch",
                "a Git snapshot review target requires Git commit completion evidence",
                "completion_evidence_kind",
            )
        try:
            resolved_base = resolve_git_commit(repo, target_base_revision)
        except CompletionEvidenceError as exc:
            raise validation_error(
                exc.code,
                exc.message,
                "review_target_base_revision",
            ) from exc
        if resolved_base != target_base_revision:
            raise validation_error(
                "git_commit_not_found_or_ambiguous",
                "stored Git snapshot base no longer resolves to the recorded commit",
                "review_target_base_revision",
            )
        try:
            verify_git_snapshot_commit(
                repo,
                completion_revision,
                expected_base_revision=target_base_revision,
                expected_fingerprint=target_value,
                git_validation=git_validation,
            )
        except GitSnapshotError as exc:
            raise validation_error(exc.code, exc.message, exc.field) from exc
    elif target_kind == "external_revision":
        if (
            completion_kind != "external_revision"
            or completion_revision != target_value
        ):
            raise validation_error(
                "review_target_mismatch",
                "external completion evidence must equal the current external review target",
                "review_target_value",
            )
    elif target_kind == "diff_fingerprint":
        if completion_kind != "commit_not_required":
            raise validation_error(
                "review_target_mismatch",
                "commit-not-required completion requires a diff_fingerprint review target",
                "review_target_kind",
            )
    elif target_kind:
        raise validation_error(
            "review_target_mismatch",
            "completion evidence does not match the current review target",
            "review_target_kind",
        )


def enforce_done_review_gate(
    connection: sqlite3.Connection,
    task: dict[str, Any],
    *,
    status_was_provided: bool,
) -> None:
    if not status_was_provided or task["status"] != "done":
        return
    from task_governance_tool.reviews import ReviewEvidenceError, enforce_review_gate

    try:
        enforce_review_gate(
            connection,
            project_id=str(task["project_id"]),
            task_id=str(task["task_id"]),
            review_tier=int(task["review_tier"]),
        )
    except ReviewEvidenceError as exc:
        raise validation_error(exc.code, exc.message, exc.field) from exc


def reopen_done_task(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    existing: dict[str, Any],
    *,
    reopen_reason: str,
    effort_profile: Any | None = None,
    effort_preflight: Any | None = None,
    database_target: DatabaseTarget | None = None,
    operation_local: bool = False,
    caller: CallerIdentity = CallerIdentity(None),
    ownership_basis: task_ownership.OwnershipBasis | None = None,
) -> EditTaskResult:
    locked_existing = lock_and_reread_edit_owner(
        connection,
        project,
        str(existing["task_id"]),
        database_target=database_target,
        operation_local=operation_local,
    )
    if (locked_existing["status"] != "done"
        or locked_existing["review_target_generation"] != existing["review_target_generation"]):
        raise TaskRepositoryError(
            "invalid_argument",
            "task changed concurrently; retry the reopen against current state",
        )
    existing = locked_existing
    (
        history_coverage,
        latest_cycle,
        projection_matches,
        latest_cycle_has_reopen_link,
    ) = match_current_done_completion_cycle_locked(
        connection,
        project_id=project.project_id,
        task_id=str(existing["task_id"]),
    )
    if latest_cycle is not None and (
        not projection_matches or latest_cycle_has_reopen_link
    ):
        raise completion_history_inconsistent()
    if latest_cycle is None and history_coverage != "legacy_unknown":
        raise completion_history_inconsistent()
    generation = validate_sqlite_int64(
        int(existing["review_target_generation"]) + 1,
        field="review_target_generation",
    )
    now = utc_now()
    reopened = dict(existing)
    reopened.update(
        {
            "status": "in_progress",
            "completed_at": None,
            "blocked_reason": "",
            "pause_reason": "",
            "completion_evidence_kind": "none",
            "completion_evidence_revision": "",
            "completion_evidence_reason": "",
            "external_revision_approved": 0,
            "completion_commit_required": 1,
            "completion_commit_hash": "",
            "review_target_kind": "",
            "review_target_value": "",
            "review_target_generation": generation,
            "review_target_base_revision": "",
            "review_target_capture_version": 0,
            "review_target_authority_snapshot_id": None,
            "review_target_acceptance_criterion_id": None,
            "review_target_verification_criterion_id": None,
            "review_target_artifact_manifest_id": None,
            "review_target_runner_basis_version": 0,
        }
    )
    reset_fields = (
        "status",
        "completed_at",
        "blocked_reason",
        "pause_reason",
        "completion_evidence_kind",
        "completion_evidence_revision",
        "completion_evidence_reason",
        "external_revision_approved",
        "completion_commit_required",
        "completion_commit_hash",
        "review_target_kind",
        "review_target_value",
        "review_target_generation",
        "review_target_base_revision",
    )
    persisted_changed_fields = [
        field for field in reset_fields if reopened[field] != existing[field]
    ]
    update_values = {
        field: reopened[field]
        for field in persisted_changed_fields
    }
    update_values.update(
        {
            "review_target_capture_version": 0,
            "review_target_authority_snapshot_id": None,
            "review_target_acceptance_criterion_id": None,
            "review_target_verification_criterion_id": None,
            "review_target_artifact_manifest_id": None,
            "review_target_runner_basis_version": 0,
        }
    )
    update_values["updated_at"] = now
    affected_lanes = (
        {str(existing["lane"])} if existing["kind"] == "sequential" else set()
    )
    previous_kind = str(existing["completion_evidence_kind"])
    raw_previous_revision = str(existing["completion_evidence_revision"])
    try:
        previous_revision = validate_text(
            "previous_completion_revision",
            raw_previous_revision,
            limit=TEXT_LIMITS["completion_revision"],
        ) or "(empty)"
    except TaskValidationError:
        previous_revision = (
            "sha256:"
            + hashlib.sha256(raw_previous_revision.encode("utf-8")).hexdigest()
            + " (redacted historical revision)"
        )
    summary = bounded_transition_summary(
        "Reopened: ",
        reopen_reason,
        recorded_markers=[
            f"previous completion evidence {previous_kind} {previous_revision}"
        ],
        note=None,
    )

    from .review_effect_scope import mark_retiring_target
    mark_retiring_target(database_target, existing, reopened)
    with _task_write_savepoint(connection):
        if latest_cycle is None:
            latest_cycle = insert_completion_cycle_locked(
                connection,
                project_id=project.project_id,
                task_id=str(existing["task_id"]),
                recorded_at=now,
                operation_local=operation_local,
            )
        if ownership_basis is not None:
            task_ownership.transition(connection, ownership_basis, caller, status="in_progress", now=now)
        update_task_row(
            connection,
            task_id=str(existing["task_id"]),
            project_id=project.project_id,
            values=update_values,
        )
        invalid_task_id = first_out_of_order_advanced_task(
            connection,
            project_id=project.project_id,
            lanes=affected_lanes,
        )
        if invalid_task_id is not None:
            raise TaskRepositoryError(
                "sequential_predecessor_incomplete",
                "sequential lane contains active, review-pending, or done work with an incomplete predecessor",
            )
        event = create_task_event(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
            event_type="task_reopened",
            summary=summary,
            created_at=now,
            completion_cycle_id=latest_cycle.completion_cycle_id,
        )
        task = read_task(connection, project.project_id, str(existing["task_id"]), caller=caller)
        if task is None:
            raise TaskRepositoryError(
                "internal_error",
                "task was not readable after reopen",
            )
        from task_governance_tool.effort import record_task_transition

        record_task_transition(
            connection,
            project,
            task_id=str(existing["task_id"]),
            previous_status=str(existing["status"]),
            current_status=str(task["status"]),
            profile=effort_profile,
            occurred_at=now,
            preflight=effort_preflight,
        )
    changed_fields = [
        field
        for field in persisted_changed_fields
        if field != "review_target_base_revision"
    ]
    return EditTaskResult(task=task, changed_fields=changed_fields, event=event)


def _seal_native_completion_locked(
    connection: sqlite3.Connection,
    *,
    project: ProjectIdentity,
    task_id: str,
    proposed_done: dict[str, Any],
    recorded_at: str,
    runner_selection: VerificationRunnerGateSelection | None,
    before_native_write: Callable[[], None] | None = None,
) -> str:
    """Seal current native evidence inside the caller's writer and savepoint.

    Return the persisted cycle ID. Task update, event, commit, and rollback
    remain owned by the caller; Runner basis has already been selected.
    """
    if (
        int(proposed_done["review_target_generation"]) > 0
        and str(proposed_done["review_target_kind"])
        and str(proposed_done["review_target_value"])
        and int(proposed_done.get("review_target_capture_version", 0)) != 1
    ):
        raise validation_error(
            "evidence_basis_stale",
            "current evidence basis must be captured again",
        )
    from task_governance_tool.verification_receipts import (
        enforce_verification_gate,
        verification_expectation_digest,
    )

    verification_gate = enforce_verification_gate(
        connection,
        task=proposed_done,
        runner_selection=runner_selection,
    )
    enforce_done_review_gate(
        connection,
        proposed_done,
        status_was_provided=True,
    )
    exact_verification_digest = verification_expectation_digest(
        str(proposed_done["verification"])
    )
    qualifying_verification_receipt_id = (
        verification_gate.qualifying_receipt_id
        if str(proposed_done["verification"]).strip()
        else None
    )
    subject_authority_snapshot_id = (
        str(proposed_done["review_target_authority_snapshot_id"])
        if str(proposed_done["verification"]).strip()
        else None
    )
    subject_verification_criterion_id = (
        str(proposed_done["review_target_verification_criterion_id"])
        if str(proposed_done["verification"]).strip()
        else None
    )
    completion_identity = allocate_native_completion_identity_locked(
        connection,
        project_id=project.project_id,
        task_id=task_id,
    )
    cycle = prepare_native_completion_cycle_locked(
        connection,
        project_id=project.project_id,
        task_id=task_id,
        task_projection=proposed_done,
        recorded_at=recorded_at,
        verification_expectation_digest=exact_verification_digest,
        verification_receipt_id=qualifying_verification_receipt_id,
        verification_subject_basis_version=1,
        subject_authority_snapshot_id=subject_authority_snapshot_id,
        subject_verification_criterion_id=(
            subject_verification_criterion_id
        ),
        verification_basis_kind=(
            verification_gate.verification_basis_kind
        ),
        verification_runner_observation_id=(
            verification_gate.verification_runner_observation_id
        ),
        completion_identity=completion_identity,
    )
    completion_cycle_id = cycle.completion_cycle_id
    completion_binding = TargetCaptureBinding(
        target_kind=str(proposed_done["review_target_kind"]),
        target_value=str(proposed_done["review_target_value"]),
        target_base_revision=str(
            proposed_done["review_target_base_revision"]
        ),
        target_generation=int(
            proposed_done["review_target_generation"]
        ),
        authority_snapshot_id=str(
            proposed_done["review_target_authority_snapshot_id"]
        ),
        acceptance_criterion_id=(
            str(
                proposed_done[
                    "review_target_acceptance_criterion_id"
                ]
            )
            if proposed_done[
                "review_target_acceptance_criterion_id"
            ]
            is not None
            else None
        ),
        verification_criterion_id=(
            str(
                proposed_done[
                    "review_target_verification_criterion_id"
                ]
            )
            if proposed_done[
                "review_target_verification_criterion_id"
            ]
            is not None
            else None
        ),
    )
    completion_source = EvidenceSource(
        source_kind="completion_evidence",
        source_state=str(cycle.completion_evidence_kind),
        source_id=cycle.completion_cycle_id,
        source_projection={
            "completion_cycle_id": cycle.completion_cycle_id,
            "completed_at": cycle.completed_at,
            "completion_evidence_kind": (
                cycle.completion_evidence_kind
            ),
            "completion_evidence_revision": (
                cycle.completion_evidence_revision
            ),
            "completion_evidence_reason": (
                cycle.completion_evidence_reason
            ),
            "external_revision_approved": int(
                cycle.external_revision_approved
            ),
            "completion_commit_required": int(
                cycle.completion_commit_required
            ),
            "completion_commit_hash": cycle.completion_commit_hash,
        },
    )
    completion_reference = build_evidence_reference(
        source=completion_source,
        project_id=project.project_id,
        task_id=task_id,
        contract_revision=cycle.contract_revision,
        binding=completion_binding,
        completion_cycle_id=cycle.completion_cycle_id,
    )
    completion_reference_row = {
            "evidence_reference_id": (
                f"tg_evidence_reference_{secrets.token_hex(8)}"
            ),
            "project_id": project.project_id,
            "task_id": task_id,
            "source_kind": completion_source.source_kind,
            "source_state": completion_source.source_state,
            "source_id": completion_source.source_id,
            "assurance_class": (
                completion_reference.attribution.assurance_class
            ),
            "producer_class": (
                completion_reference.attribution.producer_class
            ),
            "producer_version": (
                completion_reference.attribution.producer_version
            ),
            "contract_revision": cycle.contract_revision,
            "authority_snapshot_id": (
                completion_binding.authority_snapshot_id
            ),
            "acceptance_criterion_id": (
                completion_binding.acceptance_criterion_id
            ),
            "verification_criterion_id": (
                completion_binding.verification_criterion_id
            ),
            "target_kind": completion_binding.target_kind,
            "target_value": completion_binding.target_value,
            "target_base_revision": (
                completion_binding.target_base_revision
            ),
            "target_generation": (
                completion_binding.target_generation
            ),
            "completion_cycle_id": cycle.completion_cycle_id,
            "digest": completion_reference.digest,
            "created_at": recorded_at,
        }
    bundle_basis = read_native_completion_bundle_basis_locked(
        connection,
        project_id=project.project_id,
        task_id=task_id,
        cycle=cycle,
        completion_reference=completion_reference_row,
    )
    if before_native_write is not None:
        before_native_write()
    persist_evidence_reference_locked(
        connection,
        reference=completion_reference_row,
    )
    try:
        link_count = required_native_bundle_link_count(
            basis=bundle_basis,
            cycle=cycle,
        )
        bundle_plan = build_native_bundle_plan(
            basis=bundle_basis,
            cycle=cycle,
            completion_identity=completion_identity,
            criterion_link_ids=tuple(
                "tg_criterion_evidence_link_"
                + secrets.token_hex(8)
                for _ in range(link_count)
            ),
            sealed_at=recorded_at,
        )
    except EvidenceProjectionError as exc:
        if exc.code == "evidence_bundle_too_large":
            raise TaskValidationError(
                code=exc.code,
                message=exc.message,
            ) from exc
        raise StorageError(exc.code, exc.message) from exc
    prepared_links = tuple(
        PreparedCriterionEvidenceLink(**link)
        for link in bundle_plan.storage_links
    )
    prepared_members = tuple(
        [
            PreparedCompletionBundleMember(
                project_id=project.project_id,
                task_id=task_id,
                completion_evidence_bundle_id=(
                    completion_identity.completion_evidence_bundle_id
                ),
                member_kind="criterion_link",
                ordinal=ordinal,
                criterion_evidence_link_id=(
                    link.criterion_evidence_link_id
                ),
                evidence_reference_id=None,
            )
            for ordinal, link in enumerate(prepared_links)
        ]
        + [
            PreparedCompletionBundleMember(
                project_id=project.project_id,
                task_id=task_id,
                completion_evidence_bundle_id=(
                    completion_identity.completion_evidence_bundle_id
                ),
                member_kind="evidence_reference",
                ordinal=ordinal,
                criterion_evidence_link_id=None,
                evidence_reference_id=reference_id,
            )
            for ordinal, reference_id in enumerate(
                bundle_plan.reference_ids
            )
        ]
    )
    prepared_findings = tuple(
        PreparedCompletionFindingSnapshot(
            project_id=project.project_id,
            task_id=task_id,
            completion_evidence_bundle_id=(
                completion_identity.completion_evidence_bundle_id
            ),
            ordinal=ordinal,
            **snapshot,
        )
        for ordinal, snapshot in enumerate(
            bundle_plan.finding_snapshots
        )
    )
    prepared_bundle = PreparedCompletionEvidenceBundle(
        completion_evidence_bundle_id=(
            completion_identity.completion_evidence_bundle_id
        ),
        project_id=project.project_id,
        task_id=task_id,
        completion_cycle_id=completion_identity.completion_cycle_id,
        cycle_ordinal=completion_identity.saved_cycle_ordinal,
        source_schema_version=bundle_basis.source_schema_version,
        bundle_version=bundle_plan.artifact.payload["bundle_version"],
        contract_revision=cycle.contract_revision,
        authority_snapshot_id=(
            completion_binding.authority_snapshot_id
        ),
        acceptance_criterion_id=(
            completion_binding.acceptance_criterion_id
        ),
        verification_criterion_id=(
            completion_binding.verification_criterion_id
        ),
        target_kind=completion_binding.target_kind,
        target_value=completion_binding.target_value,
        target_base_revision=(
            completion_binding.target_base_revision
        ),
        target_generation=completion_binding.target_generation,
        target_capture_version=1,
        artifact_manifest_id=(
            str(proposed_done["review_target_artifact_manifest_id"])
        ),
        verification_receipt_id=(
            qualifying_verification_receipt_id
        ),
        verification_basis_kind=cycle.verification_basis_kind,
        verification_runner_observation_id=(
            cycle.verification_runner_observation_id
        ),
        omission_mask=bundle_plan.omission_mask,
        sealed_at=recorded_at,
        bundle_digest=bundle_plan.artifact.bundle_digest,
        payload_size_bytes=len(bundle_plan.artifact.payload_bytes),
        criterion_links=prepared_links,
        members=prepared_members,
        finding_snapshots=prepared_findings,
        continuation_basis_json=(canonical_json_bytes(bundle_basis.review_continuation_basis).decode("utf-8")
            if bundle_basis.review_continuation_basis is not None else None),
    )
    persisted_cycle = insert_native_completion_cycle_locked(
        connection,
        project_id=project.project_id,
        task_id=task_id,
        task_projection=proposed_done,
        recorded_at=recorded_at,
        verification_expectation_digest=exact_verification_digest,
        verification_receipt_id=(
            qualifying_verification_receipt_id
        ),
        verification_subject_basis_version=1,
        subject_authority_snapshot_id=(
            subject_authority_snapshot_id
        ),
        subject_verification_criterion_id=(
            subject_verification_criterion_id
        ),
        verification_basis_kind=cycle.verification_basis_kind,
        verification_runner_observation_id=(
            cycle.verification_runner_observation_id
        ),
        completion_identity=completion_identity,
        prepared_cycle=cycle,
        completion_bundle=prepared_bundle,
    )
    if persisted_cycle != cycle:
        raise completion_history_inconsistent()
    return completion_cycle_id


def is_reopen_edit(edit_input: dict[str, Any]) -> bool:
    """Identify the exact reopen input before validating the reason and owner."""
    status = edit_input.get("status")
    return (set(edit_input) == {"status", "reopen_reason"}
            and isinstance(status, str) and status.strip() == "in_progress")


_REVIEW_AUTHORITY_FIELDS = frozenset({"title", "description", "verification", "verification_not_required_reason", "review_tier"})


def may_retire_review_target(edit_input: dict[str, Any]) -> bool:
    from .contract_content import CONTRACT_INPUT_FIELDS
    return (is_reopen_edit(edit_input) or "verification_procedure" in edit_input
            or not _REVIEW_AUTHORITY_FIELDS.isdisjoint(edit_input)
            or any(field in edit_input for field in CONTRACT_INPUT_FIELDS))


def edit_task(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    task_id: Any,
    *,
    effort_profile: Any | None = None,
    database_target: DatabaseTarget | None = None,
    operation_local: bool = False,
    completion_plan: CompletionPlan | None = None,
    runner_selector: RunnerSelectionProvider | None = None,
    basis_precommit_validator: TaskEditBasisPrecommitValidator | None = None,
    caller: CallerIdentity = CallerIdentity(None),
    observed_ownership: task_ownership.OwnershipBasis | None = None,
    before_completion_reservation: Callable[[], Any] | None = None,
    runner_candidate: bool = False,
    selection_action: str | None = None,
    **edit_input: Any,
) -> EditTaskResult:
    from task_governance_tool.effort import (
        prepare_task_transition,
        record_task_transition,
    )

    normalized_task_id = validate_task_id(task_id)
    procedure_fields = {"verification_procedure", "verification", "verification_not_required_reason"}
    with_procedure = runner_candidate and (selection_action is not None or not procedure_fields.isdisjoint(edit_input))
    existing, ownership_basis, expected_procedure = _read_edit_basis(
        connection, project.project_id, normalized_task_id, with_procedure=with_procedure,
    )
    if existing is None:
        raise TaskRepositoryError("not_found", "task was not found")
    if observed_ownership is not None and observed_ownership != ownership_basis:
        raise validation_error("task_ownership_changed", "task ownership changed; inspect current task state")
    if completion_plan is not None and completion_plan.basis.ownership != ownership_basis:
        raise validation_error("task_ownership_changed", "task ownership changed; inspect current task state")
    if (ownership_basis is not None and existing["status"] == "paused"
        and not (set(edit_input) == {"status"} and str(edit_input["status"]).strip() == "in_progress")):
        caller.require()
        raise validation_error("task_not_owned", "resume the task before changing it")
    if existing["status"] == "done":
        if selection_action is None and is_reopen_edit(edit_input):
            reopen_input = validate_task_edit_input(**edit_input)
            effort_preflight = prepare_task_transition(
                connection,
                project,
                task_id=normalized_task_id,
                previous_status=str(existing["status"]),
                current_status="in_progress",
                profile=effort_profile,
            )
            reopened = reopen_done_task(
                connection,
                project,
                existing,
                reopen_reason=str(reopen_input["reopen_reason"]),
                effort_profile=effort_profile,
                effort_preflight=effort_preflight,
                database_target=database_target,
                operation_local=operation_local,
                caller=caller,
                ownership_basis=ownership_basis,
            )
            return reopened
        reject_done_task_write(existing)

    procedure_change = None
    procedure_changed = False
    if with_procedure:
        from .runner_procedure_edit import prepare

        procedure_change = prepare(connection, Path(project.canonical_repo), existing,
                                   edit_input, action=selection_action, expected=expected_procedure)
    elif selection_action is not None:
        raise validation_error("invalid_argument", "selection is unavailable")
    has_procedure = "verification_procedure" in edit_input
    raw_procedure = edit_input.pop("verification_procedure", None)

    from task_governance_tool.contracts import edit_contract
    from task_governance_tool.contract_content import split_contract_input

    edit_input, contract_input = split_contract_input(edit_input)
    if has_procedure and ((contract_input and selection_action is None)
                          or str(edit_input.get("status", "")).strip() in {"cancelled", "done", "paused"}):
        raise validation_error("invalid_argument", "record the procedure on an eligible Task without changing its Contract", "verification_procedure")
    if completion_plan is not None:
        if contract_input or str(edit_input.get("status", "")).strip() != "done":
            raise TaskRepositoryError(
                "internal_error",
                "completion plan was supplied for a non-completion edit",
            )
        request_input = dict(edit_input)
        request_input.pop("status", None)
        supplied_request = build_completion_request(
            normalized_task_id,
            **request_input,
        )
        if supplied_request != completion_plan.request:
            raise TaskRepositoryError(
                "internal_error",
                "completion plan did not match the completion request",
            )
        reject_concurrent_edit_base_change(
            completion_plan.basis.task,
            existing,
            completing=True,
        )
    if contract_input:
        potential_contract_status = str(existing["status"])
        if (
            int(existing["current_contract_revision"]) == 0
            and existing["status"] in {"ready", "blocked"}
            and str(edit_input.get("status", "")).strip() == "in_progress"
        ) or (
            int(existing["current_contract_revision"]) > 0
            and existing["status"] == "review_pending"
        ):
            potential_contract_status = "in_progress"
        effort_preflight = prepare_task_transition(
            connection,
            project,
            task_id=normalized_task_id,
            previous_status=str(existing["status"]),
            current_status=potential_contract_status,
            profile=effort_profile,
        )
        locked_existing = lock_and_reread_edit_owner(
            connection,
            project,
            normalized_task_id,
            database_target=database_target,
            operation_local=operation_local,
        )
        with _task_write_savepoint(connection):
            if runner_candidate and selection_action is None:
                # A plain revision serializes on the locked Contract, including replays.
                from .runner_procedure_edit import Change
                from .runner_procedure_store import read

                procedure_change = Change(read(connection, project.project_id, normalized_task_id))
            elif procedure_change is not None:
                reject_concurrent_edit_base_change(existing, locked_existing, completing=False)
            result = edit_contract(
                connection,
                project,
                locked_existing,
                caller_edit_input=edit_input,
                contract_input=contract_input,
                basis_precommit_validator=basis_precommit_validator,
                database_target=database_target,
                caller=caller,
                ownership_basis=ownership_basis,
            )
            if procedure_change is not None and (result.event is not None or selection_action is not None):
                procedure_changed = procedure_change.apply(
                    connection, locked_existing,
                    dict(result.task, current_contract_revision=result.contract_write.revision),
                )
            if result.event is not None:
                if not runner_candidate and current_schema_version(connection) >= 39:
                    from task_governance_tool.verification_procedure_repository import invalidate_approved_procedure

                    invalidate_approved_procedure(connection, project.project_id, normalized_task_id)
                record_task_transition(
                    connection,
                    project,
                    task_id=normalized_task_id,
                    previous_status=str(locked_existing["status"]),
                    current_status=str(result.task["status"]),
                    profile=effort_profile,
                    occurred_at=str(result.event["created_at"]),
                    preflight=effort_preflight,
                )
            return EditTaskResult(
                task=result.task,
                changed_fields=result.changed_fields,
                event=result.event,
                contract_write=result.contract_write.to_dict(),
                procedure_changed=procedure_changed,
            )

    normalized = ({} if (has_procedure or selection_action) and not edit_input
                  else validate_task_edit_input(**edit_input))
    provided_fields = set(normalized)
    reopen_reason = normalized.pop("reopen_reason", None)
    review_tier_change_reason = normalized.pop("review_tier_change_reason", None)
    add_note = normalized.pop("add_note", None)
    completion_commit_hash = normalized.pop("completion_commit_hash", None)
    commit_not_required = bool(normalized.pop("commit_not_required", False))
    completion_evidence_kind = normalized.pop("completion_evidence_kind", None)
    completion_revision = normalized.pop("completion_revision", None)
    completion_evidence_reason = normalized.pop("completion_evidence_reason", None)
    external_revision_approved = bool(normalized.pop("external_revision_approved", False))
    verification_complete = bool(normalized.pop("verification_complete", False))
    review_complete = bool(normalized.pop("review_complete", False))

    if reopen_reason is not None:
        raise validation_error(
            "invalid_argument",
            "reopen_reason is valid only for an exact done to in_progress reopen",
            "reopen_reason",
        )

    updated = merge_declaration_fields(dict(existing), normalized)
    if "verification_not_required_reason" not in existing:
        if updated.get("verification_not_required_reason"):
            raise validation_error("migration_required", "run setup before recording a verification declaration")
        updated.pop("verification_not_required_reason", None)
    status_was_provided = "status" in normalized
    lane_was_provided = "lane" in normalized
    order_was_provided = "lane_order" in normalized
    for field, value in normalized.items():
        updated[field] = value
    authority_changed = any(
        updated.get(field) != existing.get(field)
        for field in _REVIEW_AUTHORITY_FIELDS
    )
    verification_changed = updated["verification"] != existing["verification"]
    approved_procedure = None
    if procedure_change is not None:
        authority_changed = authority_changed or procedure_change.changes_approval
    elif has_procedure:
        from task_governance_tool.reviews import read_review_target_authority_basis
        from task_governance_tool.verification_procedure import approve_verification_procedure
        from task_governance_tool.verification_procedure_repository import read_approved_procedure

        if current_schema_version(connection) < 39:
            raise validation_error("migration_required", "run setup before recording a verification procedure")
        if int(existing["current_contract_revision"]) <= 0 or updated["status"] in {"cancelled", "done", "paused"}:
            raise validation_error("invalid_argument", "a verification procedure requires an eligible Task Contract", "verification_procedure")
        approved_procedure = approve_verification_procedure(
            raw_procedure, repo=Path(project.canonical_repo), verification=updated["verification"],
        )
        if not authority_changed and int(existing["review_target_generation"]) > 0:
            current = read_review_target_authority_basis(connection, project, normalized_task_id)
            previous_procedure = read_approved_procedure(
                connection, project_id=project.project_id, task_id=normalized_task_id,
                contract_revision=existing["current_contract_revision"],
                criterion_id=current.verification_criterion_id,
            )
            authority_changed = previous_procedure != approved_procedure
    authority_changed_after_target = (
        authority_changed and int(existing["review_target_generation"]) > 0
    )
    if authority_changed_after_target:
        if status_was_provided and updated["status"] not in {
            "in_progress",
            "paused",
            "blocked",
            "cancelled",
        }:
            raise validation_error(
                "invalid_status_transition",
                "authority changes require a fresh target before review or completion",
                "status",
            )
        evidence_companions = {
            "completion_commit_hash",
            "completion_evidence_kind",
            "completion_revision",
            "completion_evidence_reason",
            "external_revision_approved",
            "commit_not_required",
        }
        if provided_fields & evidence_companions:
            raise validation_error(
                "completion_evidence_conflict",
                "authority changes cannot be combined with completion evidence options",
                "verification",
            )
        updated.update(
            {
                "completion_evidence_kind": "none",
                "completion_evidence_revision": "",
                "completion_evidence_reason": "",
                "external_revision_approved": 0,
                "completion_commit_required": 1,
                "completion_commit_hash": "",
                "review_target_kind": "",
                "review_target_value": "",
                "review_target_base_revision": "",
                "review_target_generation": validate_sqlite_int64(
                    int(existing["review_target_generation"]) + 1,
                    field="review_target_generation",
                ),
                "review_target_capture_version": 0,
                "review_target_authority_snapshot_id": None,
                "review_target_acceptance_criterion_id": None,
                "review_target_verification_criterion_id": None,
                "review_target_artifact_manifest_id": None,
                "review_target_runner_basis_version": 0,
            }
        )
        if not status_was_provided and existing["status"] == "review_pending":
            updated["status"] = "in_progress"
    review_tier_changed = (
        "review_tier" in normalized
        and int(updated["review_tier"]) != int(existing["review_tier"])
    )
    review_tier_downgrade = (
        review_tier_changed
        and int(updated["review_tier"]) < int(existing["review_tier"])
    )
    if review_tier_change_reason is not None and not review_tier_changed:
        raise validation_error(
            "invalid_argument",
            "review_tier_change_reason requires a review_tier change",
            "review_tier_change_reason",
        )
    if review_tier_downgrade:
        safe_statuses = {"ready", "in_progress", "paused", "blocked"}
        forbidden_companions = {
            "completion_commit_hash",
            "completion_evidence_kind",
            "completion_revision",
            "completion_evidence_reason",
            "external_revision_approved",
            "commit_not_required",
            "verification_complete",
            "review_complete",
        }
        if (
            review_tier_change_reason is None
            or existing["status"] not in safe_statuses
            or updated["status"] not in safe_statuses
            or int(existing["review_target_generation"]) != 0
            or str(existing["review_target_kind"]) != ""
            or str(existing["review_target_value"]) != ""
            or str(existing["review_target_base_revision"]) != ""
            or bool(forbidden_companions & provided_fields)
        ):
            raise TaskRepositoryError(
                "review_tier_downgrade_forbidden",
                "review tier may be lowered only before structured review begins",
            )
    evidence_marker: str | None = None
    requested_evidence_kind = completion_evidence_kind
    requested_revision = completion_revision or ""
    requested_reason = completion_evidence_reason or ""
    if completion_commit_hash is not None:
        requested_evidence_kind = "git_commit"
        requested_revision = completion_commit_hash
    elif commit_not_required:
        requested_evidence_kind = "commit_not_required"
    if completion_plan is not None and status_was_provided and updated["status"] == "done":
        updated.update(completion_plan.resolution.to_task_values())
        evidence_marker = completion_plan.resolution.audit_marker
    elif requested_evidence_kind is not None:
        if requested_evidence_kind == "git_commit":
            ensure_git_preflight_outside_transaction(connection)
        try:
            evidence = completion_evidence_values(
                repo=project.canonical_repo,
                kind=requested_evidence_kind,
                revision=requested_revision,
                reason=requested_reason,
                external_revision_approved=external_revision_approved,
            )
        except CompletionEvidenceError as exc:
            raise validation_error(exc.code, exc.message, exc.field) from exc
        updated.update(evidence.values)
        evidence_marker = evidence.audit_marker

    implicit_lane_order = False
    if updated["kind"] == "sequential":
        if lane_was_provided or existing["kind"] != "sequential":
            updated["lane"] = validate_lane(updated["lane"])
        if not updated["lane"]:
            updated["lane"] = "default"
        if updated["lane_order"] is None:
            implicit_lane_order = True
        elif (
            lane_was_provided
            and not order_was_provided
            and updated["lane"] != existing["lane"]
        ):
            implicit_lane_order = True

    if status_was_provided and updated["status"] == "blocked" and "blocked_reason" not in normalized:
        raise validation_error(
            "blocked_reason_required",
            "blocked_reason is required when status is blocked",
            "blocked_reason",
        )
    if updated["status"] == "blocked" and not str(updated["blocked_reason"]).strip():
        raise validation_error(
            "blocked_reason_required",
            "blocked_reason is required when status is blocked",
            "blocked_reason",
        )
    if status_was_provided and updated["status"] != "blocked" and "blocked_reason" not in normalized:
        updated["blocked_reason"] = ""

    if status_was_provided and updated["status"] == "paused":
        if existing["status"] not in {"in_progress", "review_pending"}:
            raise validation_error(
                "invalid_status_transition",
                "only in_progress or review_pending tasks may transition to paused",
                "status",
            )
        if not str(updated.get("pause_reason", "")).strip():
            raise validation_error(
                "pause_reason_required",
                "pause_reason is required when status is paused",
                "pause_reason",
            )
    elif status_was_provided and existing["status"] == "paused":
        if updated["status"] != "in_progress":
            raise validation_error(
                "invalid_status_transition",
                "paused tasks may resume only to in_progress",
                "status",
            )
        if str(normalized.get("pause_reason", "")).strip():
            raise validation_error(
                "invalid_status_transition",
                "pause_reason cannot be retained when a paused task resumes",
                "pause_reason",
            )
        updated["pause_reason"] = ""
    elif "pause_reason" in normalized:
        if existing["status"] != "paused" or not str(updated["pause_reason"]).strip():
            raise validation_error(
                "pause_reason_required" if existing["status"] == "paused" else "invalid_status_transition",
                "a non-empty pause_reason may be recorded only while status is paused",
                "pause_reason",
            )
    elif updated["status"] != "paused":
        updated["pause_reason"] = ""

    validate_done_transition_inputs(
        updated,
        status_was_provided=status_was_provided,
        verification_complete=verification_complete,
        review_complete=review_complete,
    )
    if (
        status_was_provided
        and updated["status"] == "done"
        and (
            updated["completion_evidence_kind"] == "git_commit"
            or updated["review_target_kind"] in {"git_commit", "git_snapshot"}
        )
    ):
        ensure_git_preflight_outside_transaction(connection)
    if completion_plan is None:
        revalidate_done_git_evidence(
            updated,
            repo=project.canonical_repo,
            status_was_provided=status_was_provided,
        )
    completing = status_was_provided and updated["status"] == "done"
    lane_metadata_changed = any(
        updated[field] != existing[field]
        for field in ("kind", "lane", "lane_order")
    )
    advanced_transition = (
        status_was_provided
        and updated["status"] in ADVANCED_STATUSES
        and updated["status"] != existing["status"]
    )
    compatibility_runner_selection = None
    if (
        completing
        and completion_plan is None
        and runner_selector is not None
        and existing.get("review_target_runner_basis_version", 0) == 2
    ):
        preselector_basis = capture_completion_basis(
            connection,
            project,
            normalized_task_id,
        )
        reject_concurrent_edit_base_change(
            existing,
            preselector_basis.task,
            completing=True,
        )
        preselector_proposed_done = dict(updated)
        if implicit_lane_order:
            preselector_proposed_done["lane_order"] = next_lane_order(
                connection,
                project.project_id,
                str(preselector_proposed_done["lane"]),
            )
        validate_proposed_done_ordering(
            connection,
            project_id=project.project_id,
            task_id=normalized_task_id,
            proposed_done=preselector_proposed_done,
            lane_metadata_changed=lane_metadata_changed,
            advanced_transition=advanced_transition,
        )
        compatibility_request = CompletionRequest(
            task_id=normalized_task_id,
            verification_complete=verification_complete,
            review_complete=review_complete,
        )
        validate_completion_selector_prerequisites(
            preselector_basis,
            compatibility_request,
        )
        compatibility_runner_selection = runner_selector(
            preselector_basis.task,
            str(updated["completion_evidence_revision"]),
        )
    effort_preflight = prepare_task_transition(
        connection,
        project,
        task_id=normalized_task_id,
        previous_status=str(existing["status"]),
        current_status=str(updated["status"]),
        profile=effort_profile,
    )
    completion_effect = before_completion_reservation() if completing and before_completion_reservation else None
    locked_existing = lock_and_reread_edit_owner(
        connection,
        project,
        normalized_task_id,
        database_target=database_target,
        completing=completing,
        operation_local=operation_local,
    )
    reject_concurrent_edit_base_change(
        existing,
        locked_existing,
        completing=completing,
    )
    if procedure_change is not None:
        from .contracts import read_current_contract

        read_current_contract(
            connection, project_id=project.project_id, task_id=normalized_task_id,
            current_revision=locked_existing["current_contract_revision"], pointer_validated_in_snapshot=True,
        )
    if completion_effect is not None and (locked_existing["review_target_generation"] or locked_existing["review_target_kind"]):
        completion_effect.mark(locked_existing["review_target_generation"])
    if completion_plan is not None:
        locked_basis = capture_completion_basis(
            connection,
            project,
            normalized_task_id,
            runner_selection=completion_plan.basis.runner_selection,
        )
        validate_completion_plan_basis(
            completion_plan,
            locked_basis,
        )
    if implicit_lane_order:
        updated["lane_order"] = next_lane_order(
            connection,
            project.project_id,
            str(updated["lane"]),
        )

    now = utc_now()
    if status_was_provided:
        if updated["status"] == "done":
            updated["completed_at"] = existing["completed_at"] or now
        elif existing["completed_at"] is not None:
            updated["completed_at"] = None
    comparable_fields = (
        "title",
        "description",
        "kind",
        "lane",
        "lane_order",
        "priority",
        "status",
        "blocked_reason",
        "pause_reason",
        "review_tier",
        "verification",
        "tags",
        "completed_at",
        "completion_commit_required",
        "completion_commit_hash",
        "completion_evidence_kind",
        "completion_evidence_revision",
        "completion_evidence_reason",
        "external_revision_approved",
        "review_target_kind",
        "review_target_value",
        "review_target_base_revision",
        "review_target_generation",
    )
    changed_fields = [
        field for field in comparable_fields if updated[field] != existing[field]
    ]
    if updated.get("verification_not_required_reason") != existing.get("verification_not_required_reason"):
        changed_fields.append("verification_not_required_reason")
    recorded_markers = []
    if approved_procedure is not None or (procedure_change and procedure_change.changes_approval):
        recorded_markers.append("approved verification procedure")
    if evidence_marker is not None:
        recorded_markers.append(evidence_marker)
    if verification_complete:
        recorded_markers.append("verification complete")
    if review_complete:
        recorded_markers.append("review complete")
    if basis_precommit_validator is not None:
        basis_precommit_validator(locked_existing, updated)
    if not changed_fields and add_note is None and not recorded_markers:
        if procedure_change is not None and (has_procedure or selection_action):
            if ownership_basis is not None:
                task_ownership.require_mutation(connection, ownership_basis, caller)
            with _task_write_savepoint(connection):
                procedure_changed = procedure_change.apply(connection, locked_existing, updated)
                return EditTaskResult(
                    task=task_ownership.project_tasks(connection, [row_to_task(locked_existing)], caller)[0],
                    changed_fields=[], event=None, procedure_changed=procedure_changed,
                )
        if ownership_basis is not None and set(edit_input) == {"status"} and existing["status"] == updated["status"] == "review_pending":
            task_ownership.require_mutation(connection, ownership_basis, caller)
            return EditTaskResult(
                task=task_ownership.project_tasks(connection, [row_to_task(locked_existing)], caller)[0],
                changed_fields=[], event=None,
            )
        raise validation_error("invalid_argument", "task edit did not change any fields")

    pause_changed = updated["pause_reason"] != existing["pause_reason"]
    event_type, summary = task_edit_event_details(
        existing=existing,
        updated=updated,
        changed_fields=changed_fields,
        status_was_provided=status_was_provided,
        pause_changed=pause_changed,
        review_tier_changed=review_tier_changed,
        review_tier_change_reason=review_tier_change_reason,
        add_note=add_note,
        recorded_markers=recorded_markers,
    )
    update_values = {field: updated[field] for field in changed_fields}
    if authority_changed_after_target:
        update_values.update(
            {
                "review_target_capture_version": 0,
                "review_target_authority_snapshot_id": None,
                "review_target_acceptance_criterion_id": None,
                "review_target_verification_criterion_id": None,
                "review_target_artifact_manifest_id": None,
                "review_target_runner_basis_version": 0,
            }
        )
    update_values["updated_at"] = now
    ordering_changed = any(
        updated[field] != existing[field]
        for field in ("kind", "lane", "lane_order", "status")
    )
    affected_lanes: set[str] = set()
    if ordering_changed and existing["kind"] == "sequential":
        affected_lanes.add(str(existing["lane"]))
    if ordering_changed and updated["kind"] == "sequential":
        affected_lanes.add(str(updated["lane"]))
    event: dict[str, Any] | None = None
    task: dict[str, Any] | None = None
    from .review_effect_scope import mark_retiring_target
    mark_retiring_target(database_target, locked_existing, updated)
    with _task_write_savepoint(connection):
        completion_cycle_id: str | None = None
        if ownership_basis is not None and completing:
            task_ownership.require_mutation(connection, ownership_basis, caller)
        if completing:
            proposed_done = dict(updated)
            proposed_done["updated_at"] = now
            validate_proposed_done_ordering(
                connection,
                project_id=project.project_id,
                task_id=normalized_task_id,
                proposed_done=proposed_done,
                lane_metadata_changed=lane_metadata_changed,
                advanced_transition=advanced_transition,
            )
            completion_cycle_id = _seal_native_completion_locked(
                connection,
                project=project,
                task_id=normalized_task_id,
                proposed_done=proposed_done,
                recorded_at=now,
                runner_selection=(
                    completion_plan.basis.runner_selection
                    if completion_plan is not None
                    else compatibility_runner_selection
                ),
                before_native_write=completion_plan.before_native_write if completion_plan is not None else None,
            )

        if ownership_basis is not None:
            task_ownership.transition(
                connection, ownership_basis, caller, status=str(updated["status"]), now=now,
                recovery_reason=(str(updated["pause_reason"])
                                 if updated["status"] == "paused" and set(edit_input) == {"status", "pause_reason"}
                                 else None),
            )
            if completion_cycle_id is not None:
                task_ownership.link_completion_cycle(
                    connection, ownership_basis, completion_cycle_id=completion_cycle_id,
                )
        if updated["kind"] == "sequential" and (lane_metadata_changed or advanced_transition):
            if canonical_lane_order_conflict(
                connection, project_id=project.project_id, task_id=normalized_task_id,
                lane=str(updated["lane"]), lane_order=int(updated["lane_order"]),
            ):
                raise TaskRepositoryError(
                    "invalid_argument",
                    "task conflicts with an existing canonical sequential lane order",
                )
        update_task_row(
            connection,
            task_id=normalized_task_id,
            project_id=project.project_id,
            values=update_values,
        )
        if authority_changed:
            capture_or_reuse_current_authority_snapshot_locked(
                connection,
                project_id=project.project_id,
                task_id=normalized_task_id,
                created_at=now,
            )
        if procedure_change is not None:
            procedure_changed = procedure_change.apply(connection, locked_existing, updated)
        elif approved_procedure is not None:
            from task_governance_tool.verification_procedure_repository import record_approved_procedure

            record_approved_procedure(
                connection, project_id=project.project_id, task_id=normalized_task_id,
                approved=approved_procedure,
            )
        elif verification_changed and current_schema_version(connection) >= 39:
            from task_governance_tool.verification_procedure_repository import invalidate_approved_procedure

            invalidate_approved_procedure(connection, project.project_id, normalized_task_id)
        invalid_task_id = first_out_of_order_advanced_task(
            connection,
            project_id=project.project_id,
            lanes=affected_lanes,
        )
        if invalid_task_id is not None:
            raise TaskRepositoryError(
                "sequential_predecessor_incomplete",
                "sequential lane contains active, review-pending, or done work with an incomplete predecessor",
            )
        event = create_task_event(
            connection,
            project_id=project.project_id,
            task_id=normalized_task_id,
            event_type=event_type,
            summary=summary,
            created_at=now,
            completion_cycle_id=completion_cycle_id,
            note_body=add_note,
        )
        task = read_task(
            connection,
            project.project_id,
            normalized_task_id,
            caller=caller,
        )
        if task is None:
            raise TaskRepositoryError(
                "internal_error",
                "task was not readable after update",
            )
        record_task_transition(
            connection,
            project,
            task_id=normalized_task_id,
            previous_status=str(existing["status"]),
            current_status=str(task["status"]),
            profile=effort_profile,
            occurred_at=now,
            preflight=effort_preflight,
        )
    return EditTaskResult(task=task, changed_fields=changed_fields, event=event,
                          procedure_changed=procedure_changed)


def complete_task(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    plan: CompletionPlan,
    *,
    effort_profile: Any | None = None,
    database_target: DatabaseTarget | None = None,
    caller: CallerIdentity = CallerIdentity(None),
) -> EditTaskResult:
    """Delegate thin completion to the existing task-edit transition."""
    request = plan.request
    edit_input: dict[str, Any] = {"status": "done"}
    if request.verification_complete:
        edit_input["verification_complete"] = True
    if request.review_complete:
        edit_input["review_complete"] = True
    if request.completion_evidence_kind is not None:
        edit_input["completion_evidence_kind"] = request.completion_evidence_kind
    if request.completion_revision:
        edit_input["completion_revision"] = request.completion_revision
    if request.completion_evidence_reason:
        edit_input["completion_evidence_reason"] = (
            request.completion_evidence_reason
        )
    if request.external_revision_approved:
        edit_input["external_revision_approved"] = True
    return edit_task(
        connection,
        project,
        request.task_id,
        effort_profile=effort_profile,
        database_target=database_target,
        completion_plan=plan,
        operation_local=True,
        caller=caller,
        **edit_input,
    )
