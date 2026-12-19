"""Coordinate one Task edit with one canonical Runner Plan action.

This internal service keeps the SQLite and physical Plan commits separate.  It
captures the expected Plan source before a writer is acquired, performs only
pure Plan computation from the locked prospective Task basis, closes SQLite,
and publishes (or confirms) the Plan afterward.
"""

from __future__ import annotations

import sqlite3
from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Callable, Literal
from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool import task_ownership

from task_governance_tool.contract_content import CONTRACT_INPUT_FIELDS
from task_governance_tool.contracts import read_current_contract
from task_governance_tool.reviews import (
    ReviewTargetAuthorityBasis,
    read_review_target_authority_basis,
)
from task_governance_tool.storage import (
    DatabaseTarget,
    begin_initialized_write,
    connect_initialized,
    connect_initialized_task_readonly,
    contract_criterion_digest,
    verification_expectation_digest,
)
from task_governance_tool.tasks import (
    EditTaskResult,
    RunnerSelectionProvider,
    TaskRepositoryError,
    edit_task,
    may_retire_review_target,
    read_internal_task,
    read_mutation_basis,
    row_to_task,
    reject_concurrent_edit_base_change,
)
from task_governance_tool.task_values import (
    validate_task_id,
    validation_error,
)
from task_governance_tool.verification_runner_plan import (
    PLAN_BLOB_UTF8_BYTE_LIMIT,
    VerificationRunnerPlan,
    VerificationRunnerPlanBasis,
    VerificationRunnerPlanError,
    decode_verification_runner_plan,
)
from task_governance_tool.verification_runner_plan_authoring import (
    RunnerPlanActionResult,
    RunnerPlanDraft,
    decode_runner_plan_draft,
    detach_verification_runner_plan,
    disable_verification_runner_plan,
    rebind_verification_runner_plan,
    replace_verification_runner_plan,
)
from task_governance_tool.verification_runner_plan_publisher import (
    CONFIRM_RUNNER_PLAN_SOURCE,
    RunnerPlanAuthoringSource,
    capture_runner_plan_authoring_source,
    publish_verification_runner_plan,
    runner_plan_mutation_lock,
)


RunnerPlanAction = Literal["replace", "rebind", "detach", "disable"]
RunnerPlanUpdateStatus = Literal["updated", "unchanged", "unconfirmed"]
TaskMutation = Literal["none", "committed"]

RUNNER_PLAN_ACTIONS = frozenset({"replace", "rebind", "detach", "disable"})
INVALID_ARGUMENT_MESSAGE = "arguments are invalid"
INVALID_OPTION_COMBINATION_MESSAGE = (
    "Runner Plan action cannot be combined with these task edit options"
)
RUNNER_PLAN_ACTION_REQUIRED_MESSAGE = (
    "Runner Plan action is required for this Task basis change"
)

_INCOMPATIBLE_ACTION_FIELDS = frozenset(
    {
        "commit_not_required",
        "completion_commit_hash",
        "completion_evidence_kind",
        "completion_evidence_reason",
        "completion_revision",
        "external_revision_approved",
        "reopen_reason",
        "review_complete",
        "verification_complete",
    }
)


@dataclass(frozen=True)
class RunnerPlanUpdate:
    """Closed, path-free public projection of one coordinated Plan action."""

    action: RunnerPlanAction
    status: RunnerPlanUpdateStatus

    def __post_init__(self) -> None:
        if self.action not in RUNNER_PLAN_ACTIONS or self.status not in {
            "updated",
            "unchanged",
            "unconfirmed",
        }:
            raise _invalid_argument()


@dataclass(frozen=True)
class TaskRunnerPlanEditResult:
    """Existing Task result plus the bounded Plan and maintenance disposition."""

    edit_result: EditTaskResult = field(repr=False)
    runner_plan_update: RunnerPlanUpdate | None
    task_mutation: TaskMutation

    def __post_init__(self) -> None:
        if type(self.edit_result) is not EditTaskResult:
            raise _invalid_argument()
        if self.runner_plan_update is not None and type(
            self.runner_plan_update
        ) is not RunnerPlanUpdate:
            raise _invalid_argument()
        if self.task_mutation not in {"none", "committed"}:
            raise _invalid_argument()
        if (
            self.runner_plan_update is not None
            and self.runner_plan_update.status == "unconfirmed"
            and self.task_mutation != "committed"
        ):
            raise _invalid_argument()


def _invalid_argument() -> VerificationRunnerPlanError:
    return VerificationRunnerPlanError(
        code="invalid_argument",
        message=INVALID_ARGUMENT_MESSAGE,
    )


def _validate_target(target: DatabaseTarget) -> tuple[Path, Path]:
    if (
        type(target) is not DatabaseTarget
        or target.canonical_fixed is not True
        or not isinstance(target.project.canonical_repo, Path)
        or not target.project.canonical_repo.is_absolute()
        or not isinstance(target.skill_root, Path)
        or not target.skill_root.is_absolute()
    ):
        raise _invalid_argument()
    return target.project.canonical_repo, target.skill_root


def _validate_action_and_draft(
    action: Any,
    draft_blob: Any,
) -> tuple[RunnerPlanAction | None, RunnerPlanDraft | None]:
    if action is None:
        if draft_blob is not None:
            raise _invalid_argument()
        return None, None
    if type(action) is not str or action not in RUNNER_PLAN_ACTIONS:
        raise _invalid_argument()
    if action == "replace":
        if type(draft_blob) is not bytes:
            raise _invalid_argument()
        return action, decode_runner_plan_draft(draft_blob)
    if draft_blob is not None:
        raise _invalid_argument()
    return action, None


def validate_runner_plan_action_options(edit_input: dict[str, Any]) -> None:
    """Reject Task-edit modes that cannot share one Plan action."""

    if _INCOMPATIBLE_ACTION_FIELDS.intersection(edit_input) or (
        isinstance(edit_input.get("status"), str)
        and edit_input["status"].strip() == "done"
    ):
        raise validation_error(
            "invalid_option_combination",
            INVALID_OPTION_COMBINATION_MESSAGE,
        )


def _read_task_preflight_from_connection(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
    task_id: str,
    *,
    authority_required: bool,
    authority_nonterminal_required: bool = False,
    public_required: bool = True,
) -> tuple[
    dict[str, Any],
    dict[str, Any] | None,
    ReviewTargetAuthorityBasis | None,
    task_ownership.OwnershipBasis | None,
]:
    internal, owner = read_mutation_basis(
        connection,
        target.project.project_id,
        task_id,
    )
    if internal is None:
        raise TaskRepositoryError("not_found", "task was not found")
    # Pointer/authority validation does not cover all Contract metadata.
    # Keep its content check in this same selected preflight snapshot.
    read_current_contract(
        connection, project_id=target.project.project_id, task_id=task_id,
        current_revision=internal["current_contract_revision"],
        pointer_validated_in_snapshot=True,
    )
    public = row_to_task(internal) if public_required else None
    if public is not None and owner is not None:
        public["ownership"] = owner.projection(CallerIdentity(None))
    # The authority reader preserves the established done-task error.  A
    # cancelled Task needs this additional authoring-only terminal guard.
    if (
        authority_nonterminal_required
        and internal["status"] == "cancelled"
    ):
        raise _invalid_argument()
    authority = (
        read_review_target_authority_basis(
            connection,
            target.project,
            task_id,
        )
        if authority_required
        else None
    )
    return internal, public, authority, owner


def _read_task_preflight(
    target: DatabaseTarget,
    task_id: str,
    *,
    authority_required: bool,
) -> tuple[
    dict[str, Any],
    dict[str, Any],
    ReviewTargetAuthorityBasis | None,
    task_ownership.OwnershipBasis | None,
]:
    with closing(connect_initialized_task_readonly(target)) as connection:
        return _read_task_preflight_snapshot(
            connection,
            target,
            task_id,
            authority_required=authority_required,
            authority_nonterminal_required=authority_required,
        )


def _read_task_preflight_snapshot(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
    task_id: str,
    *,
    authority_required: bool,
    authority_nonterminal_required: bool = False,
    public_required: bool = True,
) -> tuple[
    dict[str, Any],
    dict[str, Any] | None,
    ReviewTargetAuthorityBasis | None,
    task_ownership.OwnershipBasis | None,
]:
    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN")
    try:
        return _read_task_preflight_from_connection(
            connection,
            target,
            task_id,
            authority_required=authority_required,
            authority_nonterminal_required=authority_nonterminal_required,
            public_required=public_required,
        )
    finally:
        if owns_transaction and connection.in_transaction:
            connection.rollback()


def _basis_from_authority(
    authority: ReviewTargetAuthorityBasis,
    *,
    required: bool,
) -> VerificationRunnerPlanBasis | None:
    revision = authority.task.get("current_contract_revision")
    criterion_digest = authority.verification_criterion_digest
    if (
        type(revision) is not int
        or revision <= 0
        or type(criterion_digest) is not str
    ):
        if required:
            raise _invalid_argument()
        return None
    try:
        return VerificationRunnerPlanBasis(
            task_id=str(authority.task["task_id"]),
            contract_revision=revision,
            verification_expectation_digest=(
                authority.verification_expectation_digest
            ),
            verification_criterion_digest=criterion_digest,
        )
    except (KeyError, TypeError, ValueError, VerificationRunnerPlanError) as exc:
        if required:
            raise _invalid_argument() from exc
        return None


def _future_basis(
    prospective: dict[str, Any],
) -> VerificationRunnerPlanBasis:
    try:
        task_id = prospective["task_id"]
        revision = prospective["current_contract_revision"]
        verification = prospective["verification"]
        if (
            type(task_id) is not str
            or type(revision) is not int
            or revision <= 0
            or type(verification) is not str
            or not verification.strip()
        ):
            raise _invalid_argument()
        return VerificationRunnerPlanBasis(
            task_id=task_id,
            contract_revision=revision,
            verification_expectation_digest=(
                verification_expectation_digest(verification)
            ),
            verification_criterion_digest=contract_criterion_digest(
                "verification",
                verification,
            ),
        )
    except (KeyError, TypeError, ValueError, VerificationRunnerPlanError) as exc:
        raise _invalid_argument() from exc


def _capture_decoded_plan(
    repo: Path,
    package_root: Path,
) -> tuple[RunnerPlanAuthoringSource, VerificationRunnerPlan | None]:
    source = capture_runner_plan_authoring_source(repo, package_root)
    if source.state != "present":
        return source, None
    if type(source.raw_blob) is not bytes:
        raise _invalid_argument()
    return source, decode_verification_runner_plan(source.raw_blob)


def _apply_action(
    action: RunnerPlanAction,
    plan: VerificationRunnerPlan | None,
    *,
    task_id: str,
    basis: VerificationRunnerPlanBasis | None,
    draft: RunnerPlanDraft | None,
) -> RunnerPlanActionResult:
    if action == "replace":
        if basis is None or draft is None:
            raise _invalid_argument()
        return replace_verification_runner_plan(plan, basis=basis, draft=draft)
    if action == "rebind":
        if basis is None or draft is not None:
            raise _invalid_argument()
        return rebind_verification_runner_plan(plan, basis=basis)
    if action == "detach":
        if draft is not None:
            raise _invalid_argument()
        return detach_verification_runner_plan(plan, task_id=task_id)
    if action == "disable" and draft is None:
        return disable_verification_runner_plan(plan)
    raise _invalid_argument()


def _publish_action(
    repo: Path,
    package_root: Path,
    source: RunnerPlanAuthoringSource,
    action_result: RunnerPlanActionResult,
) -> RunnerPlanUpdateStatus:
    publish_verification_runner_plan(
        repo,
        package_root,
        source,
        (
            action_result.candidate_bytes
            if action_result.changed
            else CONFIRM_RUNNER_PLAN_SOURCE
        ),
    )
    return "updated" if action_result.changed else "unchanged"


def _basis_changed(
    locked_existing: dict[str, Any],
    prospective: dict[str, Any],
) -> bool:
    return (
        prospective.get("current_contract_revision")
        != locked_existing.get("current_contract_revision")
        or prospective.get("verification") != locked_existing.get("verification")
    )


def _matching_enabled_entry(
    plan: VerificationRunnerPlan | None,
    basis: VerificationRunnerPlanBasis | None,
) -> bool:
    if plan is None or basis is None or plan.trusted_local is not True:
        return False
    matches = tuple(
        entry for entry in plan.entries if entry.task_id == basis.task_id
    )
    return len(matches) == 1 and matches[0].basis() == basis


def _mutation(result: EditTaskResult) -> TaskMutation:
    return "committed" if result.event is not None else "none"


def _commit_task_edit(
    target: DatabaseTarget,
    task_id: str,
    *,
    effort_profile: Any | None,
    runner_selector: RunnerSelectionProvider | None,
    basis_precommit_validator: Callable[[sqlite3.Connection, dict[str, Any], dict[str, Any]], None] | None = None,
    edit_input: dict[str, Any],
    caller: CallerIdentity,
    observed_ownership: task_ownership.OwnershipBasis | None = None,
    operation_local: bool = False,
    runner_candidate: bool = False,
    selection_action: RunnerPlanAction | None = None,
) -> EditTaskResult:
    from .review_effect_scope import task_effect

    with ExitStack() as scope:
        completing = str(edit_input.get("status", "")).strip() == "done"
        # Selection or ownership can change without retiring the target.
        changes_runner_right = runner_candidate and (selection_action is not None or "status" in edit_input)
        if not completing and (changes_runner_right or may_retire_review_target(edit_input)):
            scope.enter_context(task_effect(target, task_id))
        with closing(connect_initialized(
            target, operation_local=operation_local, review_task_id=task_id if completing else None,
        )) as connection, connection:
            return edit_task(
                connection,
                target.project,
                task_id,
                effort_profile=effort_profile,
                database_target=target,
                runner_selector=runner_selector,
                basis_precommit_validator=(None if basis_precommit_validator is None else partial(basis_precommit_validator, connection)),
                caller=caller,
                observed_ownership=observed_ownership,
                operation_local=operation_local,
                before_completion_reservation=(lambda: scope.enter_context(task_effect(target, task_id))) if completing else None,
                **({"runner_candidate": True, "selection_action": selection_action} if runner_candidate else {}),
                **edit_input,
            )


def _edit_without_action(
    target: DatabaseTarget,
    repo: Path,
    package_root: Path,
    task_id: str,
    *,
    effort_profile: Any | None,
    runner_selector: RunnerSelectionProvider | None,
    edit_input: dict[str, Any],
    caller: CallerIdentity,
) -> TaskRunnerPlanEditResult:
    might_change_basis = bool({"verification", "verification_not_required_reason"}.intersection(edit_input)) or bool(
        set(CONTRACT_INPUT_FIELDS).intersection(edit_input)
    )
    if not might_change_basis:
        result = _commit_task_edit(
            target,
            task_id,
            effort_profile=effort_profile,
            runner_selector=runner_selector,
            edit_input=edit_input,
            caller=caller,
            operation_local=True,
        )
        return TaskRunnerPlanEditResult(
            edit_result=result,
            runner_plan_update=None,
            task_mutation=_mutation(result),
        )

    with closing(connect_initialized(
        target, review_task_id=task_id if str(edit_input.get("status", "")).strip() == "done" else None,
        operation_local=True,
    )) as connection:
        preflight, _public, authority, owner = _read_task_preflight_snapshot(
            connection,
            target,
            task_id,
            authority_required=True,
            public_required=False,
        )
    current_basis = None if authority is None else _basis_from_authority(authority, required=False)
    exact_match = False
    if current_basis is not None:
        try:
            _source, plan = _capture_decoded_plan(repo, package_root)
            exact_match = _matching_enabled_entry(plan, current_basis)
        except VerificationRunnerPlanError:
            # An unreadable, malformed, ambiguous, absent, disabled, stale,
            # or no-entry Plan must not hold an ordinary Task edit hostage.
            exact_match = False

    def require_explicit_action(
        _connection: sqlite3.Connection,
        locked_existing: dict[str, Any],
        prospective: dict[str, Any],
    ) -> None:
        reject_concurrent_edit_base_change(preflight, locked_existing)
        if _basis_changed(locked_existing, prospective):
            raise validation_error("runner_plan_action_required", RUNNER_PLAN_ACTION_REQUIRED_MESSAGE)

    result = _commit_task_edit(
        target,
        task_id,
        effort_profile=effort_profile,
        runner_selector=runner_selector,
        basis_precommit_validator=require_explicit_action if exact_match else None,
        operation_local=True,
        edit_input=edit_input,
        caller=caller,
        observed_ownership=owner,
    )
    return TaskRunnerPlanEditResult(
        edit_result=result,
        runner_plan_update=None,
        task_mutation=_mutation(result),
    )


def _edit_plan_only(
    target: DatabaseTarget,
    repo: Path,
    package_root: Path,
    task_id: str,
    *,
    action: RunnerPlanAction,
    draft: RunnerPlanDraft | None,
    caller: CallerIdentity,
) -> TaskRunnerPlanEditResult:
    with closing(connect_initialized_task_readonly(target)) as connection:
        preflight, public, authority, owner = _read_task_preflight_snapshot(
            connection, target, task_id, authority_required=action in {"replace", "rebind"},
            authority_nonterminal_required=action in {"replace", "rebind"},
        )
    basis = (
        _basis_from_authority(authority, required=True)
        if authority is not None
        else None
    )
    source, plan = _capture_decoded_plan(repo, package_root)
    action_result = _apply_action(
        action,
        plan,
        task_id=str(preflight["task_id"]),
        basis=basis,
        draft=draft,
    )
    if owner is not None:
        # Authorization is serialized before the existing bounded filesystem publication.
        # No filesystem work runs while SQLite holds its writer.
        with closing(connect_initialized(target, operation_local=True)) as connection:
            with connection:
                begin_initialized_write(connection, target, operation_local=True)
                locked = read_internal_task(connection, target.project.project_id, task_id)
                task_ownership.require_mutation(connection, owner, caller)
                reject_concurrent_edit_base_change(preflight, locked)
                read_current_contract(
                    connection, project_id=target.project.project_id, task_id=task_id,
                    current_revision=locked["current_contract_revision"],
                    pointer_validated_in_snapshot=True,
                )
                public = task_ownership.project_tasks(connection, [public], caller)[0]
    status = _publish_action(
        repo,
        package_root,
        source,
        action_result,
    )
    return TaskRunnerPlanEditResult(
        edit_result=EditTaskResult(
            task=public,
            changed_fields=[],
            event=None,
        ),
        runner_plan_update=RunnerPlanUpdate(action=action, status=status),
        task_mutation="none",
    )


def _edit_combined(
    target: DatabaseTarget,
    repo: Path,
    package_root: Path,
    task_id: str,
    *,
    action: RunnerPlanAction,
    draft: RunnerPlanDraft | None,
    effort_profile: Any | None,
    runner_selector: RunnerSelectionProvider | None,
    edit_input: dict[str, Any],
    caller: CallerIdentity,
) -> TaskRunnerPlanEditResult:
    computed: list[RunnerPlanActionResult] = []
    with closing(connect_initialized(target, operation_local=True)) as connection:
        preflight, _public, _authority, owner = _read_task_preflight_snapshot(
            connection,
            target,
            task_id,
            authority_required=False,
            public_required=False,
        )
    source, plan = _capture_decoded_plan(repo, package_root)

    def compute_candidate(
        connection: sqlite3.Connection,
        locked_existing: dict[str, Any],
        prospective: dict[str, Any],
    ) -> None:
        reject_concurrent_edit_base_change(preflight, locked_existing)
        # Plan coordination consumes the complete Contract in the Task writer.
        read_current_contract(
            connection, project_id=target.project.project_id, task_id=task_id,
            current_revision=locked_existing["current_contract_revision"],
            pointer_validated_in_snapshot=True,
        )
        if not _basis_changed(locked_existing, prospective):
            raise validation_error("invalid_option_combination", INVALID_OPTION_COMBINATION_MESSAGE)
        if computed:
            raise TaskRepositoryError("internal_error", "Runner Plan basis validation ran more than once")
        computed.append(_apply_action(
            action, plan, task_id=task_id,
            basis=_future_basis(prospective) if action in {"replace", "rebind"} else None,
            draft=draft,
        ))

    task_result = _commit_task_edit(
        target,
        task_id,
        effort_profile=effort_profile,
        runner_selector=runner_selector,
        basis_precommit_validator=compute_candidate,
        operation_local=True,
        edit_input=edit_input,
        caller=caller,
        observed_ownership=owner,
    )
    if len(computed) != 1:
        raise TaskRepositoryError(
            "internal_error",
            "Runner Plan basis validation did not complete",
        )

    try:
        status = _publish_action(
            repo,
            package_root,
            source,
            computed[0],
        )
    except VerificationRunnerPlanError:
        status = "unconfirmed"
    return TaskRunnerPlanEditResult(
        edit_result=task_result,
        runner_plan_update=RunnerPlanUpdate(action=action, status=status),
        task_mutation="committed",
    )


def edit_task_with_runner_plan(
    target: DatabaseTarget,
    task_id: Any,
    *,
    runner_plan_action: Any | None = None,
    runner_plan_draft_blob: Any | None = None,
    effort_profile: Any | None = None,
    runner_selector: RunnerSelectionProvider | None = None,
    caller: CallerIdentity = CallerIdentity(None),
    runner_candidate: bool = False,
    **edit_input: Any,
) -> TaskRunnerPlanEditResult:
    """Execute one ordinary, Plan-only, or DB-first combined Task edit."""

    if runner_candidate:
        # Keep Task effect coordination, but the candidate has no physical Plan to publish.
        if runner_plan_draft_blob is not None:
            raise _invalid_argument()
        result = _commit_task_edit(
            target, validate_task_id(task_id), effort_profile=effort_profile,
            runner_selector=runner_selector, caller=caller, operation_local=True,
            runner_candidate=True, selection_action=runner_plan_action, edit_input=edit_input,
        )
        update = None
        if runner_plan_action is not None:
            update = RunnerPlanUpdate(runner_plan_action, "updated" if result.procedure_changed else "unchanged")
        return TaskRunnerPlanEditResult(
            result, update, "committed" if result.procedure_changed else _mutation(result),
        )

    repo, package_root = _validate_target(target)
    normalized_task_id = validate_task_id(task_id)
    action, draft = _validate_action_and_draft(
        runner_plan_action,
        runner_plan_draft_blob,
    )
    exact_edit_input = dict(edit_input)

    requires_lock = action is not None or bool(set(exact_edit_input) & {
        "verification_procedure", "verification", "verification_not_required_reason", *CONTRACT_INPUT_FIELDS,
    })
    with runner_plan_mutation_lock(repo, package_root) if requires_lock else nullcontext():
        return _coordinate_task_plan_edit(
            target, repo, package_root, normalized_task_id, action, draft,
            effort_profile, runner_selector, caller, exact_edit_input,
        )


def _coordinate_task_plan_edit(
    target, repo, package_root, normalized_task_id, action, draft,
    effort_profile, runner_selector, caller, exact_edit_input,
):
    if action is None:
        return _edit_without_action(
            target,
            repo,
            package_root,
            normalized_task_id,
            effort_profile=effort_profile,
            runner_selector=runner_selector,
            edit_input=exact_edit_input,
            caller=caller,
        )

    validate_runner_plan_action_options(exact_edit_input)
    if not exact_edit_input:
        return _edit_plan_only(
            target,
            repo,
            package_root,
            normalized_task_id,
            action=action,
            draft=draft,
            caller=caller,
        )
    return _edit_combined(
        target,
        repo,
        package_root,
        normalized_task_id,
        action=action,
        draft=draft,
        effort_profile=effort_profile,
        runner_selector=runner_selector,
        edit_input=exact_edit_input,
        caller=caller,
    )
