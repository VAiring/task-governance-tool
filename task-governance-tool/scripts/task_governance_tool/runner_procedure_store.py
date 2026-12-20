"""One procedure and its selection in the isolated Runner candidate.

The Task or capture coordinator owns admission, the transaction and rollback.
No method opens a connection, resolves a file or issues a process.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import sqlite3

from task_governance_tool.storage import StorageError, contract_criterion_digest
from task_governance_tool.task_values import TaskValidationError, validation_error
from task_governance_tool.verification_procedure import ResolvedProcedure, restore_procedure
from task_governance_tool.verification_procedure_repository import _digest


def statements() -> tuple[str, ...]:
    """Extend an empty procedure table in a disposable fixture. Never migrate live data."""
    return (
        """ALTER TABLE task_verification_procedures ADD COLUMN revision INTEGER NOT NULL
           CHECK (typeof(revision)='integer' AND revision>0)""",
        """ALTER TABLE task_verification_procedures ADD COLUMN selection TEXT NOT NULL
           CHECK (selection IN ('unbound','selected','invalidated'))""",
        """ALTER TABLE task_verification_procedures ADD COLUMN pending INTEGER NOT NULL
           CHECK (pending IN (0,1) AND active+pending<=1
                  AND (selection!='selected' OR active+pending=1))""",
        # Compact JSON for up to 64 quoted, 71-character digests.
        """ALTER TABLE task_verification_procedures ADD COLUMN criteria TEXT NOT NULL
           CHECK (length(criteria) BETWEEN 2 AND 4737)""",
        """ALTER TABLE task_verification_procedures ADD COLUMN binding_digest TEXT NOT NULL
           CHECK (length(binding_digest)=71)""",
    )


@dataclass(frozen=True)
class State:
    project_id: str
    task_id: str
    revision: int
    procedure: ResolvedProcedure
    contract_revision: int
    criterion_id: str
    criterion_digest: str
    selection: str
    approval: str
    digest: str

    @property
    def basis(self) -> tuple[int, str, str]:
        return self.contract_revision, self.criterion_id, self.criterion_digest

    def binding_digest(self) -> str:
        """Bind all mutable metadata to the sole canonical draft."""
        value = (
            "runner-procedure/1", self.project_id, self.task_id, self.revision,
            self.basis, self.digest, self.procedure.shared_path, self.procedure.shared_digest,
            self.procedure.criteria, self.selection, self.approval,
        )
        return _digest(json.dumps(value, separators=(",", ":")).encode("utf-8"))


def _invalid() -> TaskValidationError:
    return validation_error(
        "invalid_argument", "verification procedure or selection is no longer eligible",
        "verification_procedure",
    )


def _unreadable() -> StorageError:
    return StorageError("state_unreadable", "stored verification procedure is inconsistent")


def _decode(row: sqlite3.Row) -> State:
    try:
        raw = row["draft"]
        scope = json.loads(row["criteria"])
        if (
            type(raw) is not bytes or _digest(raw) != row["draft_digest"]
            or type(scope) is not list or json.dumps(scope, separators=(",", ":")) != row["criteria"]
            or row["saved_digest"] != contract_criterion_digest("verification", row["saved_text"])
        ):
            raise _unreadable()
        procedure = restore_procedure(
            raw, shared_path=row["shared_path"], shared_digest=row["shared_digest"],
            criteria=tuple(scope),
        )
        procedure.require_scope(row["saved_digest"])
        approval = {(1, 0): "approved", (0, 0): "inactive", (0, 1): "pending"}
        state = State(
            row["project_id"], row["task_id"], row["revision"], procedure,
            row["contract_revision"], row["criterion_id"], row["saved_digest"],
            row["selection"], approval[row["active"], row["pending"]], row["draft_digest"],
        )
        if state.binding_digest() != row["binding_digest"]:
            raise _unreadable()
        return state
    except (TaskValidationError, ValueError, TypeError, KeyError, RecursionError) as exc:
        raise _unreadable() from exc


def _lookup(
    db: sqlite3.Connection, project_id: str, task_id: str,
) -> tuple[State | None, tuple[int, str | None, str | None]]:
    """Read the addressed record and the Task's current basis in one snapshot."""
    row = db.execute(
        """SELECT p.*, t.current_contract_revision, t.verification,
                  link.criterion_id AS current_id, current.digest AS current_digest,
                  saved.criterion_text AS saved_text, saved.digest AS saved_digest
             FROM tasks AS t
             LEFT JOIN authority_snapshot_criteria AS link
               ON link.project_id=t.project_id AND link.task_id=t.task_id
              AND link.authority_snapshot_id=t.current_authority_snapshot_id
              AND link.criterion_kind='verification'
             LEFT JOIN contract_criteria AS current
               ON current.project_id=t.project_id AND current.task_id=t.task_id
              AND current.criterion_id=link.criterion_id AND current.criterion_kind='verification'
              AND current.criterion_text=t.verification
             LEFT JOIN task_verification_procedures AS p
               ON p.project_id=t.project_id AND p.task_id=t.task_id
             LEFT JOIN contract_criteria AS saved
               ON saved.project_id=p.project_id AND saved.task_id=p.task_id
              AND saved.criterion_id=p.criterion_id AND saved.criterion_kind='verification'
            WHERE t.project_id=? AND t.task_id=?""",
        (project_id, task_id),
    ).fetchone()
    if row is None:
        raise _invalid()
    basis = row["current_contract_revision"], row["current_id"], row["current_digest"]
    if row["verification"].strip():
        if basis[1] is None or basis[2] != contract_criterion_digest("verification", row["verification"]):
            raise _unreadable()
    elif basis[1] is not None:
        raise _unreadable()
    return (None if row["task_id"] is None else _decode(row)), basis


def read(db: sqlite3.Connection, project_id: str, task_id: str) -> State | None:
    state, basis = _lookup(db, project_id, task_id)
    if state is not None and state.approval == "approved" and state.basis != basis:
        raise _unreadable()
    return state


def _save(db: sqlite3.Connection, state: State) -> State:
    procedure = state.procedure
    db.execute(
        """INSERT INTO task_verification_procedures (
               project_id, task_id, contract_revision, criterion_id, draft, draft_digest,
               shared_path, shared_digest, active, revision, selection, pending, criteria, binding_digest
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(project_id, task_id) DO UPDATE SET
               contract_revision=excluded.contract_revision, criterion_id=excluded.criterion_id,
               draft=excluded.draft, draft_digest=excluded.draft_digest,
               shared_path=excluded.shared_path, shared_digest=excluded.shared_digest,
               active=excluded.active, revision=excluded.revision, selection=excluded.selection,
               pending=excluded.pending, criteria=excluded.criteria, binding_digest=excluded.binding_digest""",
        (state.project_id, state.task_id, state.contract_revision, state.criterion_id,
         procedure.draft_bytes(), state.digest, procedure.shared_path, procedure.shared_digest,
         state.approval == "approved", state.revision, state.selection, state.approval == "pending",
         json.dumps(procedure.criteria, separators=(",", ":")), state.binding_digest()),
    )
    return state


def update(
    db: sqlite3.Connection, project_id: str, task_id: str, *, expected: State | None,
    approved: ResolvedProcedure | None = None, action: str | None = None,
) -> State | None:
    """Compare the pre-edit record after the Task writer installs the new basis."""
    if not db.in_transaction or action not in (None, "replace", "rebind", "detach"):
        raise _invalid()
    old, basis = _lookup(db, project_id, task_id)
    if old != expected:
        raise _invalid()
    if action == "rebind":
        if approved is not None or old is None or old.approval == "pending":
            raise _invalid()
        approved = old.procedure
    elif (action == "replace" and approved is None) or (action == "detach" and approved is not None):
        raise _invalid()

    selection = old.selection if old else "unbound"
    if approved is not None:
        if type(approved) is not ResolvedProcedure or basis[0] <= 0 or basis[1] is None or basis[2] is None:
            raise _invalid()
        approved.require_scope(basis[2])
        state = State(
            project_id, task_id, old.revision if old else 0, approved, *basis,
            selection, "approved", _digest(approved.draft_bytes()),
        )
    elif old is None:
        return None
    elif old.basis != basis and old.approval == "approved":
        state = replace(old, approval="inactive")
    else:
        state = old

    if action in ("replace", "rebind"):
        selection = "selected"
    elif action == "detach":
        selection = "unbound"
    elif selection == "selected" and (state != old or state.basis != basis):
        selection = "invalidated"
    state = replace(state, selection=selection)
    if state == old:
        return old
    return _save(db, replace(state, revision=state.revision + 1))


def bind_initial(db: sqlite3.Connection, project_id: str, task_id: str, *, expected: State) -> State:
    """Called only for a fresh authenticated capture inside its intent writer."""
    if not db.in_transaction:
        raise _invalid()
    state = read(db, project_id, task_id)
    if state is None or state != expected or state.selection != "unbound" or state.approval != "approved":
        raise _invalid()
    return _save(db, replace(state, selection="selected", revision=state.revision + 1))
