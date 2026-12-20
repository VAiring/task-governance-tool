"""Procedure part of a Task edit in the isolated Runner candidate."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import runner_procedure_store as store
from .contract_content import CONTRACT_INPUT_FIELDS
from .storage import contract_criterion_digest
from .task_values import validation_error
from .verification_procedure import ResolvedProcedure, procedure_resolver
from .verification_runner_plan_edit import validate_runner_plan_action_options


def _invalid():
    return validation_error(
        "invalid_argument", "check the procedure, its approval scope and the selected Task basis",
        "verification_procedure",
    )


def _criterion(verification: str) -> str:
    if not verification.strip():
        raise _invalid()
    return contract_criterion_digest("verification", verification)


def _resolver(db, repo: Path):
    from .tasks import ensure_git_preflight_outside_transaction

    return procedure_resolver(repo=repo, before_git=lambda: ensure_git_preflight_outside_transaction(db))


def registration_approver(db, repo: Path):
    resolve = _resolver(db, repo)

    def approve(value: object, *, verification: str) -> ResolvedProcedure:
        procedure = resolve(value)
        procedure.require_scope(_criterion(verification))
        return procedure

    return approve


def rebind_input(state: store.State, contract_revision: int, verification: str) -> dict:
    """Identify the exact retained record and intended basis without returning steps."""
    return {
        "version": 1, "retained": state.binding_digest(),
        "contract_revision": contract_revision, "criterion_digest": _criterion(verification),
    }


def describe(db, task: dict) -> dict | None:
    state = store.read(db, task["project_id"], task["task_id"])
    if state is None:
        return None
    result = {"selection": state.selection, "approval": state.approval, "revision": state.revision}
    if state.approval != "pending" and task["verification"].strip():
        result["rebind"] = rebind_input(state, task["current_contract_revision"], task["verification"])
    return result


@dataclass(frozen=True)
class Change:
    expected: store.State | None
    approved: ResolvedProcedure | None = None
    action: str | None = None
    reference: object = None
    combined: bool = False

    @property
    def changes_approval(self) -> bool:
        if self.approved is None and self.action != "rebind":
            return False
        old = self.expected
        return (old is None or old.approval != "approved"
                or (self.approved is not None and old.procedure != self.approved))

    def apply(self, db, before: dict, after: dict):
        revision = after["current_contract_revision"]
        verification = after["verification"]
        if self.combined and (revision, verification) == (
            before["current_contract_revision"], before["verification"],
        ):
            raise _invalid()
        if self.approved is not None or self.action == "rebind":
            if after["status"] in {"cancelled", "done", "paused"} or revision <= 0:
                raise _invalid()
        if self.action == "rebind":
            value = self.reference
            if (self.expected is None or type(value) is not dict
                    or type(value.get("version")) is not int
                    or type(value.get("contract_revision")) is not int
                    or value != rebind_input(self.expected, revision, verification)):
                raise _invalid()
        state = store.update(
            db, before["project_id"], before["task_id"], expected=self.expected,
            approved=self.approved, action=self.action,
        )
        return state != self.expected


def prepare(db, repo: Path, task: dict, fields: dict, *, action: str | None, expected: store.State | None) -> Change:
    """Resolve explicit input after the read snapshot and before the writer."""
    supplied = "verification_procedure" in fields
    if task["status"] == "cancelled" and (supplied or action is not None):
        if action != "detach" or fields:
            raise _invalid()
    if action is not None:
        validate_runner_plan_action_options(fields)
        if action not in ("replace", "rebind", "detach") or supplied != (action != "detach"):
            raise _invalid()
        # The selection action travels separately from the Contract's companion fields.
        if task["current_contract_revision"] == 0 and not fields.keys().isdisjoint(CONTRACT_INPUT_FIELDS):
            raise validation_error(
                "contract_activation_forbidden",
                "activate the initial Contract separately before changing procedure selection",
            )
    value = fields.get("verification_procedure")
    approved = _resolver(db, repo)(value) if supplied and action != "rebind" else None
    return Change(
        expected, approved=approved, action=action, reference=value if action == "rebind" else None,
        combined=action is not None and bool(fields.keys() - {"verification_procedure"}),
    )
