"""Store and select the current approved draft for an exact Task basis."""

from __future__ import annotations

from hashlib import sha256
import sqlite3

from task_governance_tool.task_values import TaskValidationError, validation_error
from task_governance_tool.verification_procedure import ApprovedVerificationProcedure
from task_governance_tool.verification_runner_plan import VerificationRunnerPlanError
from task_governance_tool.verification_runner_plan_authoring import decode_runner_plan_draft


TABLE_SQL = """CREATE TABLE task_verification_procedures (
    project_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    contract_revision INTEGER NOT NULL CHECK (contract_revision > 0),
    criterion_id TEXT NOT NULL,
    draft BLOB NOT NULL CHECK (typeof(draft)='blob' AND length(draft) BETWEEN 1 AND 65536),
    draft_digest TEXT NOT NULL CHECK (length(draft_digest)=71 AND substr(draft_digest,1,7)='sha256:'
        AND substr(draft_digest,8) NOT GLOB '*[^0-9a-f]*'),
    shared_path TEXT,
    shared_digest TEXT CHECK (shared_digest IS NULL OR (length(shared_digest)=71
        AND substr(shared_digest,1,7)='sha256:' AND substr(shared_digest,8) NOT GLOB '*[^0-9a-f]*')),
    active INTEGER NOT NULL CHECK (active IN (0,1)),
    CHECK ((shared_path IS NULL) = (shared_digest IS NULL)),
    PRIMARY KEY (project_id, task_id),
    FOREIGN KEY (project_id, task_id, criterion_id)
        REFERENCES contract_criteria(project_id, task_id, criterion_id),
    FOREIGN KEY (task_id, contract_revision)
        REFERENCES task_contract_revisions(task_id, revision)
)"""


def _digest(raw: bytes) -> str:
    return "sha256:" + sha256(raw).hexdigest()


def record_approved_procedure(
    connection: sqlite3.Connection, *, project_id: str, task_id: str,
    approved: ApprovedVerificationProcedure,
) -> None:
    """Record one fully resolved draft in the same writer as Task registration or edit."""
    row = connection.execute(
        """SELECT task.current_contract_revision, link.criterion_id
             FROM tasks AS task
             JOIN authority_snapshot_criteria AS link
               ON link.project_id=task.project_id AND link.task_id=task.task_id
              AND link.authority_snapshot_id=task.current_authority_snapshot_id
              AND link.criterion_kind='verification'
            WHERE task.project_id=? AND task.task_id=? AND task.current_contract_revision>0""",
        (project_id, task_id),
    ).fetchone()
    if row is None:
        raise validation_error(
            "invalid_argument", "a verification procedure requires a Task Contract and verification criterion",
            "verification_procedure",
        )
    raw = approved.draft_bytes()
    connection.execute(
        """INSERT INTO task_verification_procedures
               (project_id, task_id, contract_revision, criterion_id, draft, draft_digest, shared_path, shared_digest, active)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
           ON CONFLICT(project_id, task_id) DO UPDATE SET
               contract_revision=excluded.contract_revision, criterion_id=excluded.criterion_id,
               draft=excluded.draft, draft_digest=excluded.draft_digest,
               shared_path=excluded.shared_path, shared_digest=excluded.shared_digest, active=1""",
        (project_id, task_id, row["current_contract_revision"], row["criterion_id"],
         raw, _digest(raw), approved.shared_path, approved.shared_digest),
    )


def invalidate_approved_procedure(connection: sqlite3.Connection, project_id: str, task_id: str) -> None:
    """Keep the saved record inactive after a declaration or Contract basis change."""
    connection.execute(
        "UPDATE task_verification_procedures SET active=0 WHERE project_id=? AND task_id=? AND active=1",
        (project_id, task_id),
    )


def read_approved_procedure(
    connection: sqlite3.Connection, *, project_id: str, task_id: str,
    contract_revision: int, criterion_id: str,
) -> ApprovedVerificationProcedure | None:
    """Never rebind a stale stored procedure to the requested criterion."""
    row = connection.execute(
        """SELECT draft, draft_digest, shared_path, shared_digest
             FROM task_verification_procedures
            WHERE project_id=? AND task_id=? AND contract_revision=? AND criterion_id=? AND active=1""",
        (project_id, task_id, contract_revision, criterion_id),
    ).fetchone()
    return None if row is None else _decode_procedure_row(row)


def _decode_procedure_row(row: sqlite3.Row) -> ApprovedVerificationProcedure:
    raw = row["draft"]
    try:
        if type(raw) is not bytes or _digest(raw) != row["draft_digest"]:
            raise ValueError("verification procedure digest mismatch")
        approved = ApprovedVerificationProcedure(
            decode_runner_plan_draft(raw), row["shared_path"], row["shared_digest"],
        )
        if approved.draft_bytes() != raw:
            raise ValueError("verification procedure draft is not canonical")
        return approved
    except (ValueError, TaskValidationError, VerificationRunnerPlanError) as exc:
        from task_governance_tool.storage import StorageError

        raise StorageError("state_unreadable", "stored verification procedure is unreadable") from exc


def validate_procedure_rows(connection: sqlite3.Connection) -> None:
    from task_governance_tool.storage import StorageError

    for row in connection.execute(
        """SELECT procedure.*, criterion.criterion_kind, task.current_contract_revision,
                  link.criterion_id AS current_criterion_id
             FROM task_verification_procedures AS procedure
             JOIN tasks AS task ON task.project_id=procedure.project_id AND task.task_id=procedure.task_id
             JOIN contract_criteria AS criterion ON criterion.criterion_id=procedure.criterion_id
             LEFT JOIN authority_snapshot_criteria AS link
               ON link.authority_snapshot_id=task.current_authority_snapshot_id AND link.criterion_kind='verification'""",
    ):
        if row["criterion_kind"] != "verification" or (row["active"] == 1 and (
            row["contract_revision"] != row["current_contract_revision"]
            or row["criterion_id"] != row["current_criterion_id"]
        )):
            raise StorageError("state_unreadable", "stored verification procedure basis is unreadable")
        _decode_procedure_row(row)
