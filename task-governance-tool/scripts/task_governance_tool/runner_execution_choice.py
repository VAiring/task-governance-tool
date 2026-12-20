"""Select a new verification in the isolated candidate and describe known availability.

The admission owner checks the target, conflicts and execution rights. This
module compares the project grant and one Task's definition. Only an authorized
initial capture may write, in the caller's transaction.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
import sqlite3

from . import runner_procedure_store as store
from . import setup_runner_choice as setup
from .reviews import REVIEW_TARGET_KINDS
from .state_paths import (
    StatePathError, inspect_physical_directory, path_lexically_exists, read_physical_file_bounded,
)
from .storage import StorageError, stored_task_sqlite_error
from .task_values import TaskValidationError, validation_error
from .verification_runner import RUNNER_EXECUTION_SECONDS
from .verification_runner_git import VerificationRunnerGitUnavailable, manifest_observation_reason
from .verification_runner_plan import PLAN_BLOB_UTF8_BYTE_LIMIT, PLAN_RELATIVE_PATH, VerificationRunnerPlanGitUnavailable
from .verification_runner_repository import read_execution_snapshot


@dataclass(frozen=True)
class ExecutionChoice:
    project_id: str
    task_id: str
    target_kind: str
    automatic: bool
    case: str
    action: str
    reason: str | None
    grant: setup.RunnerChoice | None
    state: store.State | None = field(repr=False)
    basis: tuple[int, str | None, str | None] | None


# Manual action, automatic action, reason when held and permitted next step.
_ROWS = {
    "unknown": ("hold", "hold", "runner_state_unknown", "inspect_required_state"),
    "inactive": ("receipt", "hold", "runner_inactive", "check_setup_permission"),
    "invalidated": ("hold", "hold", "selection_invalidated", "confirm_reselection_or_detach"),
    "stale": ("hold", "hold", "selection_stale", "inspect_procedure_binding"),
    "legacy": ("hold", "hold", "reapproval_required", "confirm_procedure_approval"),
    "absent": ("receipt", "hold", "approved_procedure_required", "confirm_procedure_approval"),
    "initial": ("receipt", "bind_and_run", None, None),
    "selected": ("run", "run", None, None),
}


def _case(grant, state, basis):
    if grant is None or basis is None or basis[1] is None:
        return "unknown"
    if state is not None and state.approval == "approved" and state.basis != basis:
        # The repository would reject this approval even with Runner OFF.
        return "stale" if grant.enabled and state.selection == "selected" else "unknown"
    if not grant.enabled:
        return "inactive"
    if state is None:
        return "absent"
    if state.selection == "invalidated":
        return "invalidated"
    if state.selection == "selected":
        if state.basis != basis:
            return "stale"
        return "legacy" if state.approval == "pending" else "selected"
    return "initial" if state.approval == "approved" else "absent"


def _capture_graph(db, project_id, task_id):
    """Return the validated procedure or the reason to hold a fresh capture."""
    graph, validated = read_execution_snapshot(
        db, project_id=project_id, task_id=task_id, for_capture=True,
    )
    if graph is not None:
        if graph["state"] == "pending":
            return None, "runner_state_unknown"
        if not graph["basis_matches"]:
            return None, "target_stale"
    # A complete cleanup-only record permits a fresh request, as does
    # a settled failure. Neither can substitute for a successful result.
    return validated, None


def require_capture_graph(db, project_id, task_id, *, choice=None):
    """Do not hide a missing or unsettled current attempt behind a fresh target."""
    validated, obstruction = _capture_graph(db, project_id, task_id)
    if obstruction:
        stale = obstruction == "target_stale"
        raise ExecutionValidationError(
            "target_stale" if stale else "runner_state_invalid",
            "Current Runner evidence no longer matches" if stale else "Current Runner work is unresolved",
            _availability(choice.grant if choice else None, _hold_operation(obstruction)),
        )
    return validated


@dataclass(frozen=True)
class SelectionSnapshot:
    project_id: str
    task_id: str
    state: store.State | None = field(repr=False)
    basis: tuple[int, str | None, str | None] | None
    obstruction: str | None = None


def read_selection(db, project_id, task_id) -> SelectionSnapshot:
    """Read the graph and procedure in the same snapshot as the reservation right."""
    try:
        validated, obstruction = _capture_graph(db, project_id, task_id)
        if obstruction:
            return SelectionSnapshot(project_id, task_id, None, None, obstruction)
        state, basis = validated or store._lookup(db, project_id, task_id)
    except (StorageError, TaskValidationError, sqlite3.Error) as exc:
        code = _failure_code(exc)
        reason = code if code in ("database_busy", "project_state_unreadable") else None
        return SelectionSnapshot(project_id, task_id, None, None, reason)
    return SelectionSnapshot(project_id, task_id, state, basis)


def select_execution(
    snapshot: SelectionSnapshot, *, repo, skill_root, target_kind, automatic, obstruction=None, published=False,
) -> ExecutionChoice:
    """Choose after closing the reader. The physical Setup check can invoke Git.

    For required verification only. The automatic commit route needs proof of
    this Task's publication. The caller supplies any earlier refusal code.
    """
    obstruction = obstruction or snapshot.obstruction
    try:
        grant = setup.read_runner_choice(Path(repo), Path(skill_root))
    except setup.RunnerChoiceUnavailable as exc:
        grant = None
        if git_unavailable(exc):
            obstruction = obstruction or "target_unavailable"
    if target_kind not in REVIEW_TARGET_KINDS or (
        automatic and target_kind != "git_snapshot" and not (target_kind == "git_commit" and published)
    ):
        obstruction = obstruction or "target_ineligible"
    case = "unknown" if obstruction else _case(grant, snapshot.state, snapshot.basis)
    manual, auto, reason, _ = _ROWS[case]
    action = auto if automatic else manual
    if action == "run" and target_kind not in ("git_snapshot", "git_commit"):
        action = "receipt"
    return ExecutionChoice(
        snapshot.project_id, snapshot.task_id, target_kind, automatic, case, action,
        (obstruction or reason) if action == "hold" else None, grant, snapshot.state, snapshot.basis,
    )


def _locked_grant(repo, skill_root):
    """Recheck the version under the caller's existing Git-input and Setup fences."""
    inspect_physical_directory(skill_root, root=repo)
    path = skill_root / PLAN_RELATIVE_PATH
    if path_lexically_exists(path.parent):
        inspect_physical_directory(path.parent, root=skill_root)
    if not path_lexically_exists(path):
        return setup.RunnerChoice(None, None)
    raw, _ = read_physical_file_bounded(path, root=skill_root, max_bytes=PLAN_BLOB_UTF8_BYTE_LIMIT)
    if path.lstat().st_nlink != 1:
        raise setup.RunnerChoiceUnavailable()
    return setup._decode(raw)


def recheck_execution(db, expected: ExecutionChoice, *, repo, skill_root, authenticated_capture=False,
                      validated=None):
    """Compare the exact reservation before capture and the captured choice before launch.

    The caller fences concurrent permission changes and rechecks Git inputs,
    ownership, publication and deployment. Only launch and handoff reuse
    the procedure validated with their attempt in the same database read.
    """
    stale = validation_error("target_stale", "Runner permission or Task procedure changed")
    if expected.action == "hold":
        raise stale
    try:
        grant = _locked_grant(Path(repo), Path(skill_root))
    except (OSError, StatePathError, ValueError, RecursionError):
        grant = None
    if grant is None or grant != expected.grant:
        # This copy describes the refusal. The reserved identity stays unchanged.
        raise ExecutionRightDenied(choice=replace(expected, grant=grant))
    key = expected.project_id, expected.task_id
    if validated is None:
        validated = require_capture_graph(db, *key, choice=expected)
    if expected.action == "bind_and_run":
        if not authenticated_capture:
            raise stale
        # bind_initial reads and compares the entire approval and current basis.
        bound = store.bind_initial(db, *key, expected=expected.state)
        return replace(expected, case="selected", action="run", state=bound)
    if (validated or store._lookup(db, *key)) != (expected.state, expected.basis):
        raise stale
    return expected


@dataclass(frozen=True)
class Operation:
    """Known availability and public reason/action codes from the operation owner."""

    status: str
    reason: str | None = None
    next_action: str | None = None


@dataclass(frozen=True)
class Timeout:
    """Only established step numbers, in execution order. None means unknown."""

    completed: tuple[int, ...] | None
    stopped: tuple[int, ...] | None
    unstarted: tuple[int, ...] | None
    cleanup: str | None


def _availability(grant, verification, review=None, completion=None):
    """Project only the observed permission and the first unresolved operation."""
    runner = "unknown" if grant is None else {True: "on", False: "off", None: "undecided"}[grant.enabled]
    if verification.status == "unavailable":
        review = completion = Operation("unavailable")
    elif review is not None and review.status == "unavailable":
        completion = Operation("unavailable")
    operations = verification, review or Operation("unknown"), completion or Operation("unknown")
    result = dict(runner=runner)
    result.update(zip(("verification", "review", "completion"), (op.status for op in operations)))
    first = next((op for op in operations if op.status != "available"), None)
    result["reason"] = (first.reason or "dependency_unknown") if first else None
    result["next_action"] = (first.next_action or "check_prerequisites") if first else "continue_if_authorized"
    return result


RIGHT_DENIED = Operation("unavailable", "authorization_unconfirmed", "confirm_execution_right")


def authorization_guidance(grant):
    return _availability(grant, RIGHT_DENIED)


def admission_guidance(choice, code):
    """A failed reservation or capture cannot confer the selected route."""
    grant = choice.grant if choice else None
    return _availability(grant, Operation("unavailable", code, "inspect_required_state"))


class ExecutionValidationError(TaskValidationError):
    def __init__(self, code, message, guidance):
        super().__init__(code, message)
        self.guidance = guidance


class ExecutionRightDenied(ExecutionValidationError):
    """Preserve the validation error even when refusal precedes permission inspection."""

    def __init__(self, *, choice=None):
        self.choice = choice
        super().__init__("target_stale", "Runner authorization is no longer current",
                         authorization_guidance(choice.grant if choice else None))


def _git_failure(exc):
    failures = (VerificationRunnerGitUnavailable, VerificationRunnerPlanGitUnavailable)
    return next((cause for cause in (exc, exc.__cause__) if isinstance(cause, failures)), None)


def git_unavailable(exc):
    """Git observation failures share the stale code, but cannot establish drift."""
    return _git_failure(exc) is not None


def git_observation_reason(exc):
    """Ordinary capture wraps the manifest error directly. Runner preserves the cause category."""
    failure = _git_failure(exc)
    if failure is None:
        return manifest_observation_reason(exc.__cause__)
    if isinstance(failure, VerificationRunnerGitUnavailable) and failure.malformed:
        return "invalid_review_evidence"
    return "target_unavailable"


def _failure_code(exc):
    if isinstance(exc, sqlite3.Error):
        return stored_task_sqlite_error(exc).code
    return getattr(exc, "code", None)


def _saved_target_obstruction(code):
    if code in ("target_stale", "object_drift"):
        return Operation("unavailable", code, "inspect_saved_target")
    return None


def _hold_operation(reason, case="unknown"):
    return _saved_target_obstruction(reason) or Operation("unavailable", reason, _ROWS[case][3])


def execution_obstruction(exc):
    """Map only recognized causes to public guidance. Never include exception text."""
    if isinstance(exc, ExecutionRightDenied):
        return RIGHT_DENIED
    reason = git_observation_reason(exc)
    if reason is not None:
        return Operation("unavailable", reason, "inspect_required_state")
    code = _failure_code(exc)
    target = _saved_target_obstruction(code)
    if target:
        return target
    if code in ("database_busy", "runner_busy", "plan_update_busy", "runner_state_invalid",
                "project_state_unreadable", "plan_update_failed", "runtime_unavailable"):
        return Operation("unavailable", code, "inspect_required_state")
    return Operation("unavailable", "process_boundary_unproved", "inspect_verification")


def declaration_guidance(requirement, *, automatic=False, review=None, completion=None):
    """An explicit waiver clears the manual prerequisite only. No grant was observed."""
    if requirement == "unspecified":
        verification = Operation("unavailable", "verification_requirement_unspecified", "declare_verification")
    elif requirement == "not_required":
        verification = (Operation("unavailable", "verification_not_required", "inspect_manual_review")
                        if automatic else Operation("available"))
    else:
        raise ValueError("expected a declaration without a verification criterion")
    return _availability(None, verification, review, completion)


def execution_guidance(
    choice: ExecutionChoice, *, verification: Operation | None = None, review: Operation | None = None,
    completion: Operation | None = None, timeout: Timeout | None = None,
) -> dict:
    """Project existing observations only. Never probe a host or expose command inputs."""
    if timeout is not None:
        next_action = ("inspect_incomplete_verification" if timeout.cleanup in ("complete", "unnecessary")
                       else "reconcile_cleanup")
        verification = Operation("unavailable", "execution_timeout", next_action)
    elif choice.action == "hold":
        verification = _hold_operation(choice.reason, choice.case)
    elif choice.action == "receipt":
        verification = Operation("unavailable", "manual_receipt_required", "record_manual_verification")

    result = _availability(choice.grant, verification or Operation("unknown"), review, completion)
    if timeout is not None:
        result["timeout"] = dict(
            limit_seconds=RUNNER_EXECUTION_SECONDS, completed=timeout.completed,
            stopped=timeout.stopped, unstarted=timeout.unstarted, cleanup=timeout.cleanup,
        )
    return result
