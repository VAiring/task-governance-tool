"""Optional immutable Task Contract services."""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from typing import Any
from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool import task_ownership

from task_governance_tool.contract_content import (
    _validate_stored_contract,
    normalize_contract_input,
)
from task_governance_tool.ordering import first_out_of_order_advanced_task
from task_governance_tool.evidence_repository import (
    capture_or_reuse_current_authority_snapshot_locked,
)
from task_governance_tool.storage import (
    DatabaseTarget,
    ProjectIdentity,
    current_schema_version,
    utc_now,
)
from task_governance_tool.tasks import (
    TaskEditBasisPrecommitValidator,
    TaskRepositoryError,
    _rollback_task_savepoint,
    bounded_transition_summary,
    create_task_event,
    read_internal_task as read_validated_internal_task,
    row_to_task,
)
from task_governance_tool.task_values import (
    SQLITE_INT64_MAX,
    TaskValidationError,
    validate_sqlite_int64,
    validation_error,
)


CONTRACT_ACTIVE_STATUSES = {
    "ready",
    "in_progress",
    "paused",
    "blocked",
    "review_pending",
}
CONTRACT_ADD_STATUSES = {
    "ready",
    "in_progress",
    "blocked",
    "review_pending",
}


@dataclass(frozen=True)
class ContractWriteResult:
    recorded: bool
    revision: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "recorded": self.recorded,
            "revision": self.revision,
        }


@dataclass(frozen=True)
class ContractEditResult:
    task: dict[str, Any]
    changed_fields: list[str]
    event: dict[str, Any] | None
    contract_write: ContractWriteResult


def read_current_contract(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    current_revision: Any,
    pointer_validated_in_snapshot: bool = False,
) -> dict[str, Any]:
    try:
        revision = validate_sqlite_int64(
            current_revision,
            field="current_contract_revision",
        )
    except TaskValidationError as exc:
        raise TaskRepositoryError(
            "internal_error",
            "stored Task Contract pointer is invalid",
        ) from exc
    if revision < 0:
        raise TaskRepositoryError(
            "internal_error",
            "stored Task Contract pointer is invalid",
        )
    if pointer_validated_in_snapshot and not connection.in_transaction:
        raise TaskRepositoryError("internal_error", "stored Task Contract pointer is invalid")
    if revision == 0:
        return {
            "revision": 0,
            "scope": "",
            "acceptance": "",
            "constraints": "",
            "authority_ref": "",
            "change_reason": "",
            "created_at": None,
        }
    row = connection.execute(
        """
        SELECT *
          FROM task_contract_revisions
         WHERE project_id = ?
           AND task_id = ?
           AND revision = ?
        """,
        (project_id, task_id, revision),
    ).fetchone()
    if row is None:
        raise TaskRepositoryError(
            "internal_error",
            "stored Task Contract pointer has no matching revision",
        )
    if not pointer_validated_in_snapshot:
        max_row = connection.execute(
            """
            SELECT MAX(revision) AS max_revision
              FROM task_contract_revisions
             WHERE project_id = ?
               AND task_id = ?
            """,
            (project_id, task_id),
        ).fetchone()
        if (
            max_row is None
            or max_row["max_revision"] is None
            or int(max_row["max_revision"]) != revision
        ):
            raise TaskRepositoryError(
                "internal_error",
                "stored Task Contract pointer is not the latest revision",
            )
    return _validate_stored_contract(
        row,
        project_id=project_id,
        task_id=task_id,
        revision=revision,
    )


def _insert_contract_revision(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    revision: int,
    values: dict[str, str],
    created_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO task_contract_revisions(
          contract_revision_id, task_id, project_id, revision,
          scope, acceptance, constraints_text, authority_ref,
          change_reason, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            f"tg_contract_{secrets.token_hex(8)}",
            task_id,
            project_id,
            revision,
            values["scope"],
            values["acceptance"],
            values["constraints_text"],
            values["authority_ref"],
            values["change_reason"],
            created_at,
        ),
    )


def add_initial_contract(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    status: str,
    contract_input: dict[str, Any],
    created_at: str,
) -> ContractWriteResult:
    if status not in CONTRACT_ADD_STATUSES:
        raise validation_error(
            "contract_activation_forbidden",
            "an initial Contract is not allowed for this task status",
            "status",
        )
    values = normalize_contract_input(
        contract_input,
        task_id=task_id,
        revision=1,
        initial=True,
    )
    try:
        _insert_contract_revision(
            connection,
            project_id=project_id,
            task_id=task_id,
            revision=1,
            values=values,
            created_at=created_at,
        )
        cursor = connection.execute(
            """
            UPDATE tasks
               SET current_contract_revision = 1
             WHERE project_id = ?
               AND task_id = ?
               AND current_contract_revision = 0
            """,
            (project_id, task_id),
        )
    except sqlite3.IntegrityError as exc:
        raise TaskRepositoryError(
            "internal_error",
            "Task Contract storage constraints could not be satisfied",
        ) from exc
    if cursor.rowcount != 1:
        raise TaskRepositoryError(
            "contract_write_conflict",
            "Task Contract activation conflicted with current state",
        )
    return ContractWriteResult(recorded=True, revision=1)


def _empty_completion_and_target(task: dict[str, Any]) -> bool:
    return (
        str(task["completion_evidence_kind"]) == "none"
        and str(task["completion_evidence_revision"]) == ""
        and str(task["completion_evidence_reason"]) == ""
        and int(task["external_revision_approved"]) == 0
        and int(task["completion_commit_required"]) == 1
        and str(task["completion_commit_hash"]) == ""
        and str(task["review_target_kind"]) == ""
        and str(task["review_target_value"]) == ""
        and str(task["review_target_base_revision"]) == ""
        and int(task["review_target_generation"]) == 0
    )


def _read_internal_task(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> dict[str, Any]:
    task = read_validated_internal_task(connection, project_id, task_id)
    if task is None:
        raise TaskRepositoryError("not_found", "task was not found")
    return task


def _rollback_savepoint(connection: sqlite3.Connection, savepoint: str) -> None:
    _rollback_task_savepoint(connection, savepoint)


def _activate_revision_zero(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    existing: dict[str, Any],
    *,
    caller_edit_input: dict[str, Any],
    contract_input: dict[str, Any],
    basis_precommit_validator: TaskEditBasisPrecommitValidator | None,
    caller: CallerIdentity,
    ownership_basis: task_ownership.OwnershipBasis | None,
) -> ContractEditResult:
    raw_status = caller_edit_input.get("status")
    if (
        set(caller_edit_input) != {"status"}
        or not isinstance(raw_status, str)
        or raw_status.strip() != "in_progress"
        or existing["status"] not in {"ready", "blocked"}
        or not _empty_completion_and_target(existing)
    ):
        raise validation_error(
            "contract_activation_forbidden",
            (
                "revision-zero Contract activation requires an exact ready or blocked "
                "to in_progress transition with empty completion and review evidence"
            ),
        )
    values = normalize_contract_input(
        contract_input,
        task_id=str(existing["task_id"]),
        revision=1,
        initial=True,
    )
    prospective = dict(existing)
    prospective.update(
        {
            "status": "in_progress",
            "blocked_reason": "",
            "current_contract_revision": 1,
        }
    )
    if basis_precommit_validator is not None:
        basis_precommit_validator(existing, prospective)
    now = utc_now()
    savepoint = f"taskgov_contract_{secrets.token_hex(4)}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        locked = _read_internal_task(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
        )
        if locked != existing:
            raise TaskRepositoryError(
                "contract_write_conflict",
                "task changed concurrently; retry the Contract write",
            )
        if ownership_basis is not None:
            task_ownership.transition(connection, ownership_basis, caller, status="in_progress", now=now)
        _insert_contract_revision(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
            revision=1,
            values=values,
            created_at=now,
        )
        cursor = connection.execute(
            """
            UPDATE tasks
               SET status = 'in_progress',
                   blocked_reason = '',
                   current_contract_revision = 1,
                   updated_at = ?
             WHERE project_id = ?
               AND task_id = ?
               AND current_contract_revision = 0
            """,
            (now, project.project_id, existing["task_id"]),
        )
        if cursor.rowcount != 1:
            raise TaskRepositoryError(
                "contract_write_conflict",
                "Task Contract activation conflicted with current state",
            )
        if current_schema_version(connection) >= 18:
            capture_or_reuse_current_authority_snapshot_locked(
                connection,
                project_id=project.project_id,
                task_id=str(existing["task_id"]),
                created_at=now,
            )
        lanes = {str(existing["lane"])} if existing["kind"] == "sequential" else set()
        invalid_task_id = first_out_of_order_advanced_task(
            connection,
            project_id=project.project_id,
            lanes=lanes,
        )
        if invalid_task_id is not None:
            raise TaskRepositoryError(
                "sequential_predecessor_incomplete",
                (
                    "sequential lane contains active, review-pending, or done work "
                    "with an incomplete predecessor"
                ),
            )
        authority = values["authority_ref"] or "(not supplied)"
        event = create_task_event(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
            event_type="contract_recorded",
            summary=bounded_transition_summary(
                "Contract recorded; Authority: ",
                authority,
                recorded_markers=["revision 1"],
                note=None,
            ),
            created_at=now,
        )
        stored = _read_internal_task(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
        )
        if stored is None:
            raise TaskRepositoryError(
                "internal_error",
                "task was not readable after Contract activation",
            )
    except sqlite3.IntegrityError as exc:
        _rollback_savepoint(connection, savepoint)
        raise TaskRepositoryError(
            "internal_error",
            "Task Contract storage constraints could not be satisfied",
        ) from exc
    except Exception:
        _rollback_savepoint(connection, savepoint)
        raise
    else:
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    changed_fields = ["status"]
    if existing["blocked_reason"]:
        changed_fields.append("blocked_reason")
    return ContractEditResult(
        task=task_ownership.project_tasks(connection, [row_to_task(stored)], caller)[0],
        changed_fields=changed_fields,
        event=event,
        contract_write=ContractWriteResult(recorded=True, revision=1),
    )


def _later_revision(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    existing: dict[str, Any],
    *,
    caller_edit_input: dict[str, Any],
    contract_input: dict[str, Any],
    basis_precommit_validator: TaskEditBasisPrecommitValidator | None,
    database_target: DatabaseTarget | None,
    caller: CallerIdentity,
    ownership_basis: task_ownership.OwnershipBasis | None,
) -> ContractEditResult:
    if caller_edit_input:
        raise validation_error(
            "contract_write_conflict",
            "later Contract revisions cannot be combined with other edits; "
            "apply metadata, status or --review-tier changes separately and confirm each success",
        )
    if existing["status"] not in CONTRACT_ACTIVE_STATUSES:
        raise validation_error(
            "contract_activation_forbidden",
            "a Contract revision is not allowed for this task status",
            "status",
        )
    current_revision = validate_sqlite_int64(
        existing["current_contract_revision"],
        field="current_contract_revision",
    )
    if current_revision <= 0:
        raise TaskRepositoryError(
            "internal_error",
            "Task Contract pointer is invalid",
        )
    if current_revision >= SQLITE_INT64_MAX:
        raise validation_error(
            "contract_write_conflict",
            "Task Contract revision reached SQLite's signed 64-bit maximum",
        )
    next_revision = current_revision + 1
    current = read_current_contract(
        connection,
        project_id=project.project_id,
        task_id=str(existing["task_id"]),
        current_revision=current_revision,
    )
    values = normalize_contract_input(
        contract_input,
        task_id=str(existing["task_id"]),
        revision=next_revision,
        initial=False,
        current_constraints=str(current["constraints"]),
        require_later_metadata=False,
        allowed_authority_revisions=None,
    )
    if (
        values["scope"] == current["scope"]
        and values["acceptance"] == current["acceptance"]
        and values["constraints_text"] == current["constraints"]
    ):
        if basis_precommit_validator is not None:
            basis_precommit_validator(existing, dict(existing))
        row = _read_internal_task(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
        )
        return ContractEditResult(
            task=task_ownership.project_tasks(connection, [row_to_task(row)], caller)[0],
            changed_fields=[],
            event=None,
            contract_write=ContractWriteResult(
                recorded=False,
                revision=current_revision,
            ),
        )
    if not values["authority_ref"]:
        raise validation_error(
            "contract_authority_required",
            "missing required option --contract-authority-ref; supply a stable reference "
            "to the existing explicit authority, separately from --contract-change-reason",
            "contract_authority_ref",
        )
    expected_user_authority = (
        f"user_instruction:{existing['task_id']}:{next_revision}"
    )
    if values["authority_ref"].startswith("user_instruction:"):
        current_user_authority = (
            f"user_instruction:{existing['task_id']}:{current_revision}"
        )
        if values["authority_ref"] not in {
            current_user_authority,
            expected_user_authority,
        }:
            raise validation_error(
                "contract_authority_required",
                (
                    "a semantic user-instruction authority must identify the "
                    "current or next Contract revision"
                ),
                "contract_authority_ref",
            )
        # A concurrent writer may have formed the exact current-or-next
        # placeholder before this transaction acquired its write lock. The
        # validator accepts only those two revisions; bind that same explicit
        # instruction deterministically to the revision allocated here.
        values["authority_ref"] = expected_user_authority
    if not values["change_reason"]:
        raise validation_error(
            "invalid_argument",
            "missing required option --contract-change-reason; explain the accepted "
            "boundary change separately from --contract-authority-ref",
            "contract_change_reason",
        )

    target_was_empty = (
        int(existing["review_target_generation"]) == 0
        and str(existing["review_target_kind"]) == ""
        and str(existing["review_target_value"]) == ""
        and str(existing["review_target_base_revision"]) == ""
    )
    if target_was_empty:
        next_generation = 0
    else:
        if int(existing["review_target_generation"]) >= SQLITE_INT64_MAX:
            raise validation_error(
                "contract_write_conflict",
                "review target generation reached SQLite's signed 64-bit maximum",
            )
        next_generation = int(existing["review_target_generation"]) + 1

    next_status = (
        "in_progress"
        if existing["status"] == "review_pending"
        else str(existing["status"])
    )
    update_values = {
        "current_contract_revision": next_revision,
        "completion_commit_required": 1,
        "completion_commit_hash": "",
        "completion_evidence_kind": "none",
        "completion_evidence_revision": "",
        "completion_evidence_reason": "",
        "external_revision_approved": 0,
        "review_target_kind": "",
        "review_target_value": "",
        "review_target_base_revision": "",
        "review_target_generation": next_generation,
        "review_target_capture_version": 0,
        "review_target_authority_snapshot_id": None,
        "review_target_acceptance_criterion_id": None,
        "review_target_verification_criterion_id": None,
        "review_target_artifact_manifest_id": None,
        "review_target_runner_basis_version": 0,
        "status": next_status,
    }
    changed_fields = [
        field
        for field, value in update_values.items()
        if field not in {
            "current_contract_revision",
            "review_target_base_revision",
            "review_target_capture_version",
            "review_target_authority_snapshot_id",
            "review_target_acceptance_criterion_id",
            "review_target_verification_criterion_id",
            "review_target_artifact_manifest_id",
            "review_target_runner_basis_version",
        }
        and existing[field] != value
    ]
    prospective = dict(existing)
    prospective.update(update_values)
    if basis_precommit_validator is not None:
        basis_precommit_validator(existing, prospective)
    now = utc_now()
    savepoint = f"taskgov_contract_{secrets.token_hex(4)}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        locked = _read_internal_task(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
        )
        if locked != existing:
            raise TaskRepositoryError(
                "contract_write_conflict",
                "task changed concurrently; retry the Contract write",
            )
        from .review_effect_scope import mark_retiring_target
        mark_retiring_target(database_target, locked, prospective)
        if ownership_basis is not None:
            task_ownership.transition(connection, ownership_basis, caller, status=next_status, now=now)
        _insert_contract_revision(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
            revision=next_revision,
            values=values,
            created_at=now,
        )
        cursor = connection.execute(
            """
            UPDATE tasks
               SET current_contract_revision = :current_contract_revision,
                   completion_commit_required = :completion_commit_required,
                   completion_commit_hash = :completion_commit_hash,
                   completion_evidence_kind = :completion_evidence_kind,
                   completion_evidence_revision = :completion_evidence_revision,
                   completion_evidence_reason = :completion_evidence_reason,
                   external_revision_approved = :external_revision_approved,
                   review_target_kind = :review_target_kind,
                   review_target_value = :review_target_value,
                   review_target_base_revision = :review_target_base_revision,
                   review_target_generation = :review_target_generation,
                   review_target_capture_version = :review_target_capture_version,
                   review_target_authority_snapshot_id = :review_target_authority_snapshot_id,
                   review_target_acceptance_criterion_id = :review_target_acceptance_criterion_id,
                   review_target_verification_criterion_id = :review_target_verification_criterion_id,
                   review_target_artifact_manifest_id = :review_target_artifact_manifest_id,
                   review_target_runner_basis_version = :review_target_runner_basis_version,
                   status = :status,
                   updated_at = :updated_at
             WHERE project_id = :project_id
               AND task_id = :task_id
               AND current_contract_revision = :expected_revision
            """,
            {
                **update_values,
                "updated_at": now,
                "project_id": project.project_id,
                "task_id": existing["task_id"],
                "expected_revision": current_revision,
            },
        )
        if cursor.rowcount != 1:
            raise TaskRepositoryError(
                "contract_write_conflict",
                "Task Contract revision conflicted with current state",
            )
        if current_schema_version(connection) >= 18:
            capture_or_reuse_current_authority_snapshot_locked(
                connection,
                project_id=project.project_id,
                task_id=str(existing["task_id"]),
                created_at=now,
            )
        event = create_task_event(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
            event_type="contract_revised",
            summary=bounded_transition_summary(
                "Contract revised; Reason: ",
                values["change_reason"],
                recorded_markers=[
                    f"revision {next_revision}",
                    f"authority {values['authority_ref']}",
                ],
                note=None,
            ),
            created_at=now,
        )
        stored = _read_internal_task(
            connection,
            project_id=project.project_id,
            task_id=str(existing["task_id"]),
        )
        if stored is None:
            raise TaskRepositoryError(
                "internal_error",
                "task was not readable after Contract revision",
            )
    except sqlite3.IntegrityError as exc:
        _rollback_savepoint(connection, savepoint)
        raise TaskRepositoryError(
            "internal_error",
            "Task Contract storage constraints could not be satisfied",
        ) from exc
    except Exception:
        _rollback_savepoint(connection, savepoint)
        raise
    else:
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")
    return ContractEditResult(
        task=task_ownership.project_tasks(connection, [row_to_task(stored)], caller)[0],
        changed_fields=changed_fields,
        event=event,
        contract_write=ContractWriteResult(
            recorded=True,
            revision=next_revision,
        ),
    )


def edit_contract(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    existing: dict[str, Any],
    *,
    caller_edit_input: dict[str, Any],
    contract_input: dict[str, Any],
    basis_precommit_validator: TaskEditBasisPrecommitValidator | None = None,
    database_target: DatabaseTarget | None = None,
    caller: CallerIdentity = CallerIdentity(None),
    ownership_basis: task_ownership.OwnershipBasis | None = None,
) -> ContractEditResult:
    current_revision = validate_sqlite_int64(
        existing["current_contract_revision"],
        field="current_contract_revision",
    )
    if ownership_basis is None:
        ownership_basis = task_ownership.capture_basis(
            connection, project_id=project.project_id, task_id=str(existing["task_id"]),
        )
    if ownership_basis is not None and current_revision > 0:
        task_ownership.require_mutation(connection, ownership_basis, caller)
    if current_revision == 0:
        return _activate_revision_zero(
            connection,
            project,
            existing,
            caller_edit_input=caller_edit_input,
            contract_input=contract_input,
            basis_precommit_validator=basis_precommit_validator,
            caller=caller,
            ownership_basis=ownership_basis,
        )
    return _later_revision(
        connection,
        project,
        existing,
        caller_edit_input=caller_edit_input,
        contract_input=contract_input,
        basis_precommit_validator=basis_precommit_validator,
        database_target=database_target,
        caller=caller,
        ownership_basis=ownership_basis,
    )
