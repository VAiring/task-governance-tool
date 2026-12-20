"""Parent orchestration for the verification Runner.

The existing review-target command is the sole trigger. Ineligible and
definite pre-intent fallback paths persist only the ordinary target. A Runner
route commits the target, resolution, and attempt intent atomically before any
private tree is created, then publishes terminal audit evidence only after all
process and lifecycle cleanup proofs succeed.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from task_governance_tool.review_continuation_repository import Continuation
    from task_governance_tool.review_finalization_repository import FinalizationRecord

from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool.sqlite_connection import DATABASE_BUSY_MESSAGE, is_native_sqlite_busy, operational_sqlite_error
from task_governance_tool import task_ownership

from task_governance_tool.artifact_manifest import (
    ArtifactManifestError,
    ArtifactObservation,
    observe_git_commit_manifest,
    observe_staged_git_manifest,
    opaque_artifact_observation,
)
from task_governance_tool.completion import FULL_GIT_OBJECT_ID, CompletionEvidenceError
from task_governance_tool.delegated_runner_plan import PendingDelegatedPlan, prepare_missing_plan
from task_governance_tool.evidence_ledger import (
    EvidenceLedgerError,
    EvidenceSource,
    TargetCaptureBinding,
    build_evidence_reference,
)
from task_governance_tool.git_snapshot import GitSnapshotError
from task_governance_tool.review_effect_scope import TaskEffectBusy, generation_effect, mark_target_capture, task_effect
from task_governance_tool.review_packet_binding import review_packet_binding
from task_governance_tool.state_paths import StatePathError, inspect_physical_directory, path_lexically_exists
from task_governance_tool.state_resolver import canonical_state_paths
from task_governance_tool.state_transition import state_transition_lock
from task_governance_tool.reviews import (
    REVIEW_TARGET_KINDS,
    ReviewEvidenceError,
    ReviewTargetAuthorityBasis,
    ReviewTargetResult,
    generate_review_id,
    next_review_target_generation,
    normalize_revision_review_target,
    persist_prepared_review_target_capture,
    read_review_target_authority_basis,
    review_error,
    validate_revision_review_target_input,
)
from task_governance_tool.storage import (
    DatabaseTarget,
    PreparedCriterionEvidenceLink,
    StorageError,
    begin_initialized_write,
    connect_initialized,
    connect_initialized_readonly,
    current_schema_version,
    utc_now,
)
from task_governance_tool.verification_runner_repository import (
    ProcedureResolution,
    VERIFICATION_RUNNER_ATTEMPT_ID_PATTERN,
    VerificationRunnerAttempt,
    VerificationRunnerObservation,
    VerificationRunnerResolution,
    VerificationRunnerSandboxEvent,
    insert_verification_runner_resolution_locked,
    persist_verification_runner_restart_cleanup_locked,
    persist_verification_runner_terminal_locked,
    read_current_verification_runner_target_basis,
    read_current_verification_runner_gate_snapshot,
    read_pending_verification_runner_cleanup,
)
from task_governance_tool.task_values import (
    TaskValidationError,
    validate_choice,
    validate_task_id,
)
from task_governance_tool.verification_runner import (
    RUNNER_CONTRACT_VERSION,
    RUNNER_IMPLEMENTATION_VERSION,
    RUNNER_POLICY_DIGEST,
    RUNNER_TRIGGER,
    VerificationRunnerGateSelection,
    generate_runner_id,
    resolution_idempotency_digest,
    runner_observation_source_projection,
    verification_runner_attempt_digest,
    verification_runner_observation_digest,
    verification_runner_sandbox_event_digest,
)
from task_governance_tool.verification_runner_git import (
    TARGET_STALE_MESSAGE,
    RunnerMaterialization,
    RunnerTargetObservation,
    VerificationRunnerGitError,
    VerificationRunnerGitUnavailable,
    manifest_read_unavailable,
    materialize_runner_target,
    observe_commit_runner_target,
    observe_staged_runner_target,
    preflight_runner_material,
)
from task_governance_tool.verification_runner_lifecycle import (
    RUNNER_FAILURE_MESSAGE,
    VerificationRunnerLifecycleError,
    VerificationRunnerStatePaths,
    cleanup_attempt_tree,
    create_attempt_directories,
    create_scratch_directories,
    require_known_attempt_inventory,
    verification_runner_state_paths,
    zero_wait_runner_lock,
)
from task_governance_tool.verification_runner_plan import (
    VerificationRunnerPlanBasis,
    RunnerPlanMismatch,
    VerificationRunnerPlanError,
    VerificationRunnerPlanResolution,
    VerificationRunnerPlanSource,
    capture_verification_runner_plan,
    observe_physical_runner_plan,
    resolve_verification_runner_plan,
)
from task_governance_tool.verification_runner_plan_publisher import runner_plan_mutation_lock
from task_governance_tool.verification_runner_process import (
    RunnerCancelSignal,
    RunnerProcessError,
    RunnerProcessRequestV1,
    RunnerProcessResultV1,
    RunnerProcessStepV1,
    _bind_deployment_launch_guard,
    _validate_result_for_request,
    build_clean_environment,
    run_process_request,
)
from task_governance_tool.verification_runner_runtime import (
    RunnerImplementationIdentity,
    RunnerCoreMismatch,
    VerificationRunnerRuntimeError,
    capture_runner_implementation,
    current_runner_policy_digest,
    observe_fixed_package_runtime,
)
from task_governance_tool.verification_runner_selection import (
    _terminal_runner_mode, select_current_verification_runner_basis,
)
from .runner_execution_choice import (
    ExecutionChoice, ExecutionRightDenied, ExecutionValidationError, Operation, admission_guidance, authorization_guidance,
    declaration_guidance, execution_guidance, git_unavailable, read_selection, recheck_execution, require_capture_graph,
)
from .setup_runner_choice import RunnerChoiceUnavailable, read_runner_choice
from .runner_execution import (
    ExecutionAdmission, ExecutionFacts, confirm_execution_inputs, require_current_attempt,
    run_authorized_steps, select_for_capture,
)
from .verification_procedure import ResolvedProcedure
from task_governance_tool.tasks import TaskRepositoryError, read_internal_task, row_to_show_task
from task_governance_tool.verification_declaration import verification_requirement


@dataclass
class VerificationRunnerServiceError(Exception):
    code: str
    message: str
    guidance: dict | None = None
    facts: ExecutionFacts | None = None

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class _ReviewTargetRouteResult(ReviewTargetResult):
    verification_route: str
    blocking_code: str | None
    guidance: dict | None = None
    facts: ExecutionFacts | None = None


_POST_INTENT_TYPED_ERRORS = (
    EvidenceLedgerError,
    StorageError,
    VerificationRunnerLifecycleError,
    VerificationRunnerServiceError,
)


@dataclass(frozen=True)
class _PreparedRunner:
    authority: ReviewTargetAuthorityBasis
    target: RunnerTargetObservation
    material: RunnerMaterialization
    plan: VerificationRunnerPlanResolution | ResolvedProcedure
    implementation: RunnerImplementationIdentity
    runner_policy_digest: str = RUNNER_POLICY_DIGEST
    choice: ExecutionChoice | None = None


@dataclass(frozen=True)
class _LaunchIntent:
    review: ReviewTargetResult
    resolution: VerificationRunnerResolution
    attempt: VerificationRunnerAttempt
    acceptance_criterion_id: str | None
    choice: ExecutionChoice | None = None
    admission: ExecutionAdmission | None = None


@dataclass(frozen=True)
class DelegatedRunnerBasis:
    project_id: str
    task_id: str
    execution_id: str
    execution_generation: int
    contract_revision: int
    target_generation: int
    target_value: str
    target_base_revision: str
    plan_digest: str
    plan_raw_digest: str
    runner_implementation_digest: str
    runner_policy_digest: str
    plan_publication_source_digest: str | None = None


@dataclass(frozen=True)
class DelegatedRunnerObservation:
    status: str
    reason: str | None = None
    preparation_binding: str | None = None
    runner_selection: VerificationRunnerGateSelection | None = field(default=None, compare=False, repr=False)


def _service_error(code: str, message: str) -> VerificationRunnerServiceError:
    return VerificationRunnerServiceError(code=code, message=message)


def _state_invalid() -> VerificationRunnerServiceError:
    return _service_error("runner_state_invalid", RUNNER_FAILURE_MESSAGE)


def _routed_review_target(
    review: ReviewTargetResult,
    *,
    verification_route: str,
    blocking_code: str | None = None,
) -> _ReviewTargetRouteResult:
    return _ReviewTargetRouteResult(
        task=review.task,
        changed_fields=review.changed_fields,
        event=review.event,
        preparation_binding=review.preparation_binding,
        verification_route=verification_route,
        blocking_code=blocking_code,
    )


def _runner_paths(target: DatabaseTarget) -> VerificationRunnerStatePaths:
    return verification_runner_state_paths(target.resolved_verification_runner_root)


def _capture_ordinary_target(
    target: DatabaseTarget,
    *,
    kind: str,
    revision: Any,
    resolved: bool = False,
) -> ArtifactObservation:
    try:
        if kind == "git_snapshot":
            if revision is not None:
                raise review_error(
                    "invalid_review_evidence",
                    "git_snapshot captures the current staged index and does not accept --revision",
                    "review_target_value",
                )
            return observe_staged_git_manifest(target.project.canonical_repo)
        if not resolved:
            kind, revision = normalize_revision_review_target(target.project, kind, revision)
        if kind == "git_commit":
            return observe_git_commit_manifest(target.project.canonical_repo, revision, resolved=resolved)
        return opaque_artifact_observation(
            target_kind=kind,
            target_value=revision,
        )
    except CompletionEvidenceError as exc:
        raise review_error(exc.code, exc.message, "review_target_value") from exc
    except ArtifactManifestError as exc:
        raise review_error(exc.code, exc.message) from exc
    except GitSnapshotError as exc:
        raise review_error(exc.code, exc.message, exc.field) from exc


def _verification_requirement(authority):
    verification = authority.task.get("verification")
    if not isinstance(verification, str):
        raise _state_invalid()
    return verification_requirement(
        verification, str(authority.task.get("verification_not_required_reason", "")),
    )


def _persist_ordinary_target(
    target: DatabaseTarget,
    authority: ReviewTargetAuthorityBasis,
    observation: ArtifactObservation,
    caller: CallerIdentity = CallerIdentity(None),
    *, choice: ExecutionChoice | None = None, admission: ExecutionAdmission | None = None,
    confirm_git=None,
) -> _ReviewTargetRouteResult:
    requirement = _verification_requirement(authority)
    verification_route = {"required": "receipt_required", "not_required": "not_required", "unspecified": "blocked"}[requirement]
    task_id = str(authority.task["task_id"])
    with (task_effect(target, task_id),
          closing(connect_initialized(target, operation_local=True, review_task_id=task_id)) as connection):
        with connection:
            if admission is not None:
                begin_initialized_write(connection, target, operation_local=True, review_task_id=task_id)
                admission.require(connection, "capture", choice=choice)
                if confirm_git is not None:
                    confirm_git()
                if choice is not None:
                    _checked_choice(target, connection, choice)
                else:
                    require_capture_graph(connection, target.project.project_id, task_id)
            review = persist_prepared_review_target_capture(
                connection,
                target.project,
                authority.task,
                observation=observation,
                database_target=target,
                caller=caller, ownership=authority.ownership,
            )
    result = _routed_review_target(
        review,
        verification_route=verification_route,
        blocking_code="verification_requirement_unspecified" if requirement == "unspecified" else None,
    )
    if admission is None:
        return result
    guidance = (execution_guidance(choice) if choice else
                declaration_guidance(requirement, review=admission.review, completion=admission.completion))
    return replace(result, guidance=guidance)


def _prepare_runner(
    target: DatabaseTarget,
    authority: ReviewTargetAuthorityBasis,
    *,
    kind: str,
    revision: Any,
    prospective_plan: VerificationRunnerPlanSource | None = None,
) -> _PreparedRunner | None:
    if (
        authority.verification_criterion_id is None
        or authority.verification_criterion_digest is None
        or int(authority.task["current_contract_revision"]) <= 0
        or target.skill_root is None
        or kind not in {"git_snapshot", "git_commit"}
    ):
        return None
    repo = Path(target.project.canonical_repo)
    package_root = Path(target.skill_root)
    try:
        source = prospective_plan or capture_verification_runner_plan(repo, package_root)
        plan = resolve_verification_runner_plan(
            source,
            task_id=str(authority.task["task_id"]),
            contract_revision=int(authority.task["current_contract_revision"]),
            verification_expectation_digest=(
                authority.verification_expectation_digest
            ),
            verification_criterion_digest=authority.verification_criterion_digest,
        )
    except VerificationRunnerPlanError as exc:
        raise _service_error(exc.code, exc.message) from exc
    if plan.route == "m21_fallback":
        return None

    return _prepare_material(target, authority, kind, revision, plan)


def _prepare_material(target, authority, kind, revision, plan, *, choice=None):
    repo = Path(target.project.canonical_repo)
    package_root = Path(target.skill_root)
    # Package-integrity failure is a definite pre-intent ineligibility. The
    # ordinary exact target remains usable and no Runner row is created.
    try:
        implementation = capture_runner_implementation(package_root)
    except VerificationRunnerRuntimeError:
        if choice is not None:
            raise _state_invalid() from None
        return None

    try:
        options = {"check_fallback": True} if choice is not None else {}
        if kind == "git_snapshot":
            observed = observe_staged_runner_target(repo, **options)
        else:
            if choice is None:
                _, revision = normalize_revision_review_target(target.project, kind, revision)
            observed = observe_commit_runner_target(repo, revision, resolved=choice is not None, **options)
        material = preflight_runner_material(repo, observed)
    except VerificationRunnerGitError as exc:
        if exc.code == "target_unsupported" and (choice is None or not choice.automatic):
            return None
        raise _service_error(exc.code, exc.message) from exc
    return _PreparedRunner(
        authority=authority,
        target=observed,
        material=material,
        plan=plan,
        implementation=implementation,
        runner_policy_digest=(current_runner_policy_digest(runner_candidate=True)
                              if choice is not None else current_runner_policy_digest()),
        choice=choice,
    )


def _revalidate_prepared_runner(
    target: DatabaseTarget,
    prepared: _PreparedRunner,
    *,
    kind: str,
    revision: Any,
    prospective_plan: VerificationRunnerPlanSource | None = None,
) -> _PreparedRunner | None:
    """Reapply the complete pre-T1 physical admission matrix under the lock."""

    current = _prepare_runner(
        target,
        prepared.authority,
        kind=kind,
        revision=revision,
        prospective_plan=prospective_plan,
    )
    if current is None:
        return None
    if current.target != prepared.target or current.material != prepared.material:
        raise _service_error("target_stale", TARGET_STALE_MESSAGE)
    if (
        current.plan != prepared.plan
        or current.implementation != prepared.implementation
        or current.runner_policy_digest != prepared.runner_policy_digest
    ):
        raise _state_invalid()
    return current


def _new_runner_id(kind: str) -> str:
    return generate_runner_id(kind, secrets.token_hex(8))


def _resolution_row(
    current: dict[str, Any],
    prepared: _PreparedRunner,
    *,
    created_at: str,
    choice: ExecutionChoice | None = None,
) -> VerificationRunnerResolution:
    plan = prepared.plan
    if choice is None:
        row_type = VerificationRunnerResolution
        source = dict(
            plan_state=plan.plan_state, plan_blob_object_id=plan.plan_blob_object_id,
            plan_raw_digest=plan.plan_raw_digest, plan_id=plan.plan_id, plan_version=plan.plan_version,
            plan_semantic_digest=plan.plan_semantic_digest, selected_entry_digest=plan.selected_entry_digest,
            coverage=plan.coverage, step_count=plan.step_count,
        )
    else:
        row_type = ProcedureResolution
        source = dict(
            plan_state="procedure", plan_blob_object_id=None, plan_raw_digest=None, plan_id=None,
            plan_version=None, plan_semantic_digest=None, selected_entry_digest=None,
            coverage="full", step_count=len(plan.steps), procedure_version=plan.version,
            procedure_digest=choice.state.digest, binding_digest=choice.state.binding_digest(),
            grant_revision=choice.grant.revision,
        )
    digest_values = {
        "project_id": prepared.authority.task["project_id"],
        "task_id": prepared.authority.task["task_id"],
        "contract_revision": current["contract_revision"],
        "authority_snapshot_id": current["authority_snapshot_id"],
        "verification_criterion_id": current["verification_criterion_id"],
        "verification_expectation_digest": current[
            "verification_expectation_digest"
        ],
        "verification_criterion_digest": current[
            "verification_criterion_digest"
        ],
        "target_kind": current["target_kind"],
        "target_value": current["target_value"],
        "target_base_revision": current["target_base_revision"] or None,
        "target_generation": current["target_generation"],
        "target_capture_version": current["target_capture_version"],
        "artifact_manifest_id": current["artifact_manifest_id"],
        "target_material_digest": prepared.material.target_material_digest,
        **source,
        "runner_contract_version": RUNNER_CONTRACT_VERSION,
        "runner_implementation_version": RUNNER_IMPLEMENTATION_VERSION,
        "runner_implementation_digest": (
            prepared.implementation.implementation_digest
        ),
        "runner_policy_digest": prepared.runner_policy_digest,
        "sandbox_provider": None,
        "sandbox_policy_digest": None,
        "runtime_digest": None,
        "gate_eligibility_version": 1,
        "trigger": RUNNER_TRIGGER,
        "route": "runner",
        "reason": None,
    }
    storage_values = {
        key: value
        for key, value in digest_values.items()
        if key not in {"sandbox_provider", "sandbox_policy_digest"}
    }
    return row_type(
        verification_runner_resolution_id=_new_runner_id("resolution"),
        **storage_values,
        idempotency_digest=resolution_idempotency_digest(digest_values),
        created_at=created_at,
    )


def _attempt_row(
    resolution: VerificationRunnerResolution,
    *,
    created_at: str,
    attempt_id: str | None = None,
) -> VerificationRunnerAttempt:
    digest_values = {
        "project_id": resolution.project_id,
        "task_id": resolution.task_id,
        "target_generation": resolution.target_generation,
        "gate_eligibility_version": resolution.gate_eligibility_version,
        "resolution_id": resolution.verification_runner_resolution_id,
        "target_material_digest": resolution.target_material_digest,
        "runner_implementation_digest": resolution.runner_implementation_digest,
        "sandbox_instance_digest": None,
    }
    return VerificationRunnerAttempt(
        verification_runner_attempt_id=attempt_id or _new_runner_id("attempt"),
        project_id=resolution.project_id,
        task_id=resolution.task_id,
        target_generation=resolution.target_generation,
        gate_eligibility_version=resolution.gate_eligibility_version,
        verification_runner_resolution_id=(
            resolution.verification_runner_resolution_id
        ),
        target_material_digest=str(resolution.target_material_digest),
        runner_implementation_digest=resolution.runner_implementation_digest,
        attempt_digest=verification_runner_attempt_digest(digest_values),
        intent_recorded_at=created_at,
    )


@dataclass(frozen=True)
class RereviewPredecessor:
    finalization: FinalizationRecord
    continuations: tuple[Continuation, ...]
    initial_registration: FinalizationRecord | None = None


@dataclass(frozen=True)
class DelegatedAdmission:
    require_native: Callable[[sqlite3.Connection], None]
    rereview: RereviewPredecessor | None
    require_material: Callable[[], None]

    def require_locked(self, connection, *, confirm_runner_inputs=None):
        self.require_native(connection)
        if confirm_runner_inputs is not None:
            confirm_runner_inputs()
        self.require_material()


def _require_rereview_predecessor_locked(connection, target, task, predecessor):
    from .review_continuation_repository import read_target_continuations
    from .review_finalization_repository import registered_originals_in

    record = predecessor.finalization
    basis = record.basis
    if (basis["project_id"], basis["task_id"], basis["target_generation"]) != (
            target.project.project_id, task["task_id"], task["review_target_generation"]):
        raise _service_error("review_continuation_conflict", "The preceding review target changed")
    current = read_target_continuations(connection, project_id=basis["project_id"],
        task_id=basis["task_id"], target_generation=basis["target_generation"])
    if current != predecessor.continuations:
        raise _service_error("review_continuation_conflict", "The preceding review round changed")
    if registered_originals_in(connection, record, record.receipt_ids) != record.receipt_ids:
        raise _service_error("finalization_registration_incomplete", "The preceding registration changed")
    initial = predecessor.initial_registration
    if initial is not None and (initial.basis != basis or
            registered_originals_in(connection, initial, initial.receipt_ids) != initial.receipt_ids):
        raise _service_error("finalization_registration_incomplete", "The preceding initial registration changed")


def _checked_choice(target, connection, choice, *, authenticated=False):
    try:
        return recheck_execution(
            connection, choice, repo=target.project.canonical_repo, skill_root=target.skill_root,
            authenticated_capture=authenticated,
        )
    except TaskValidationError as exc:
        guidance = exc.guidance if isinstance(exc, ExecutionValidationError) else None
        raise VerificationRunnerServiceError("target_stale", TARGET_STALE_MESSAGE, guidance) from None


def _persist_launch_intent(
    target: DatabaseTarget,
    prepared: _PreparedRunner,
    caller: CallerIdentity = CallerIdentity(None),
    *, attempt_id: str | None = None, require_locked: Callable[[sqlite3.Connection], None] | None = None,
    rereview: RereviewPredecessor | None = None, claim_admission: Callable[[], None] | None = None,
    admission: ExecutionAdmission | None = None,
) -> _LaunchIntent:
    created_at = utc_now()
    task_id = str(prepared.authority.task["task_id"])
    with (task_effect(target, task_id),
          closing(connect_initialized(target, operation_local=True, review_task_id=task_id)) as connection):
        with connection:
            choice = prepared.choice
            if choice is not None and admission is None:
                raise _state_invalid()
            if require_locked is not None or rereview is not None or claim_admission is not None or admission is not None:
                begin_initialized_write(connection, target, operation_local=True, review_task_id=task_id)
                if rereview is not None:
                    _require_rereview_predecessor_locked(connection, target, prepared.authority.task, rereview)
                if admission is not None:
                    admission.require(connection, "capture", choice=choice)
                if require_locked is not None:
                    require_locked(connection)
                if admission is not None:
                    choice = _checked_choice(target, connection, choice, authenticated=choice.automatic)
                if claim_admission is not None:
                    mark_target_capture(target, prepared.authority.task, next_review_target_generation(prepared.authority.task))
                    claim_admission()
            review = persist_prepared_review_target_capture(
                connection,
                target.project,
                prepared.authority.task,
                observation=prepared.target.artifact,
                database_target=target,
                now=created_at,
                runner_basis_version=2,
                caller=caller, ownership=prepared.authority.ownership,
            )
            current = read_current_verification_runner_target_basis(
                connection,
                project_id=target.project.project_id,
                task_id=str(prepared.authority.task["task_id"]),
            )
            resolution = _resolution_row(current, prepared, created_at=created_at, choice=choice)
            attempt = _attempt_row(resolution, created_at=created_at, attempt_id=attempt_id)
            insert_verification_runner_resolution_locked(
                connection,
                resolution=resolution,
                attempt=attempt,
            )
            if admission is not None:
                admission.link_attempt(connection, attempt)
    return _LaunchIntent(
        review=review,
        resolution=resolution,
        attempt=attempt,
        acceptance_criterion_id=prepared.authority.acceptance_criterion_id,
        choice=choice, admission=admission,
    )


def _cleanup_event(
    attempt: VerificationRunnerAttempt,
    *,
    created_at: str,
    terminal_observation_id: str | None,
) -> VerificationRunnerSandboxEvent:
    values = {
        "attempt_id": attempt.verification_runner_attempt_id,
        "event_kind": "attempt_cleanup_succeeded",
        "project_id": attempt.project_id,
        "target_generation": attempt.target_generation,
        "task_id": attempt.task_id,
        "terminal_observation_id": terminal_observation_id,
    }
    return VerificationRunnerSandboxEvent(
        verification_runner_sandbox_event_id=_new_runner_id("sandbox_event"),
        project_id=attempt.project_id,
        task_id=attempt.task_id,
        target_generation=attempt.target_generation,
        verification_runner_attempt_id=(
            attempt.verification_runner_attempt_id
        ),
        event_kind="attempt_cleanup_succeeded",
        event_digest=verification_runner_sandbox_event_digest(values),
        terminal_observation_id=terminal_observation_id,
        created_at=created_at,
    )


def _observation_row(
    resolution: VerificationRunnerResolution,
    attempt: VerificationRunnerAttempt,
    *,
    route: str,
    launch_state: str,
    outcome: str,
    reason: str | None,
    complete_plan: int,
    completed_step_count: int,
    failed_step_ordinal: int | None,
    started_at: str,
    finished_at: str,
    duration_ms: int,
    cpu_time_ms: int | None,
    peak_job_memory_bytes: int | None,
    total_process_count: int | None,
) -> VerificationRunnerObservation:
    values = {
        "attempt_id": attempt.verification_runner_attempt_id,
        "completed_step_count": completed_step_count,
        "complete_plan": complete_plan,
        "cpu_time_ms": cpu_time_ms,
        "duration_ms": duration_ms,
        "failed_step_ordinal": failed_step_ordinal,
        "finished_at": finished_at,
        "gate_eligibility_version": resolution.gate_eligibility_version,
        "launch_state": launch_state,
        "outcome": outcome,
        "peak_job_memory_bytes": peak_job_memory_bytes,
        "project_id": resolution.project_id,
        "reason": reason,
        "resolution_id": resolution.verification_runner_resolution_id,
        "runner_implementation_digest": resolution.runner_implementation_digest,
        "started_at": started_at,
        "target_generation": resolution.target_generation,
        "task_id": resolution.task_id,
        "route": route,
        "total_process_count": total_process_count,
        "total_step_count": resolution.step_count,
    }
    return VerificationRunnerObservation(
        verification_runner_observation_id=_new_runner_id("observation"),
        project_id=resolution.project_id,
        task_id=resolution.task_id,
        target_generation=resolution.target_generation,
        gate_eligibility_version=resolution.gate_eligibility_version,
        verification_runner_resolution_id=(
            resolution.verification_runner_resolution_id
        ),
        verification_runner_attempt_id=(attempt.verification_runner_attempt_id),
        runner_implementation_digest=resolution.runner_implementation_digest,
        route=route,
        launch_state=launch_state,
        outcome=outcome,
        reason=reason,
        complete_plan=complete_plan,
        total_step_count=resolution.step_count,
        completed_step_count=completed_step_count,
        failed_step_ordinal=failed_step_ordinal,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=duration_ms,
        cpu_time_ms=cpu_time_ms,
        peak_job_memory_bytes=peak_job_memory_bytes,
        total_process_count=total_process_count,
        sanitized_result_digest=verification_runner_observation_digest(values),
        created_at=finished_at,
    )


def _terminal_evidence(
    resolution: VerificationRunnerResolution,
    observation: VerificationRunnerObservation,
    *,
    acceptance_criterion_id: str | None,
) -> tuple[dict[str, Any], PreparedCriterionEvidenceLink]:
    source = EvidenceSource(
        source_kind="runner_observation",
        source_state="recorded",
        source_id=observation.verification_runner_observation_id,
        source_projection=runner_observation_source_projection(
            observation=asdict(observation),
            resolution=asdict(resolution),
        ),
        _validated_runner_eligibility_version=(
            observation.gate_eligibility_version
        ),
    )
    binding = TargetCaptureBinding(
        target_kind=resolution.target_kind,
        target_value=resolution.target_value,
        target_base_revision=resolution.target_base_revision or "",
        target_generation=resolution.target_generation,
        authority_snapshot_id=resolution.authority_snapshot_id,
        acceptance_criterion_id=acceptance_criterion_id,
        verification_criterion_id=resolution.verification_criterion_id,
    )
    spec = build_evidence_reference(
        source=source,
        project_id=resolution.project_id,
        task_id=resolution.task_id,
        contract_revision=resolution.contract_revision,
        binding=binding,
    )
    reference_id = generate_review_id("tg_evidence_reference")
    reference = {
        "evidence_reference_id": reference_id,
        "project_id": resolution.project_id,
        "task_id": resolution.task_id,
        "source_kind": source.source_kind,
        "source_state": source.source_state,
        "source_id": source.source_id,
        "assurance_class": spec.attribution.assurance_class,
        "producer_class": spec.attribution.producer_class,
        "producer_version": spec.attribution.producer_version,
        "contract_revision": resolution.contract_revision,
        "authority_snapshot_id": resolution.authority_snapshot_id,
        "acceptance_criterion_id": acceptance_criterion_id,
        "verification_criterion_id": resolution.verification_criterion_id,
        "target_kind": resolution.target_kind,
        "target_value": resolution.target_value,
        "target_base_revision": resolution.target_base_revision or "",
        "target_generation": resolution.target_generation,
        "completion_cycle_id": None,
        "digest": spec.digest,
        "created_at": observation.created_at,
    }
    link = PreparedCriterionEvidenceLink(
        criterion_evidence_link_id=generate_review_id(
            "tg_criterion_evidence_link"
        ),
        project_id=resolution.project_id,
        task_id=resolution.task_id,
        criterion_id=resolution.verification_criterion_id,
        evidence_reference_id=reference_id,
        relation="runner_observation",
        assurance_class=spec.attribution.assurance_class,
        producer_class=spec.attribution.producer_class,
        producer_version=spec.attribution.producer_version,
        created_at=observation.created_at,
    )
    return reference, link


def _require_retry_active(shutdown_signal: RunnerCancelSignal | None) -> None:
    if shutdown_signal is not None and shutdown_signal.requested():
        raise _state_invalid()


@dataclass
class _TerminalWrite:
    """Keep a single decided result and its evidence across confirmed rollbacks."""

    intent: _LaunchIntent
    observation: VerificationRunnerObservation
    facts: ExecutionFacts | None
    records: tuple[VerificationRunnerSandboxEvent, dict, PreparedCriterionEvidenceLink] | None = field(init=False, default=None)
    fallback: bool = field(init=False)

    def __post_init__(self):
        self.fallback = (self.intent.admission is not None
                         and _terminal_runner_mode(self.intent.resolution, self.observation) == "m21_fallback")
        if not self.fallback:
            self.prepare()

    def prepare(self):
        event = _cleanup_event(
            self.intent.attempt, created_at=self.observation.created_at,
            terminal_observation_id=self.observation.verification_runner_observation_id,
        )
        reference, link = _terminal_evidence(
            self.intent.resolution, self.observation, acceptance_criterion_id=self.intent.acceptance_criterion_id,
        )
        self.records = event, reference, link

    def append_locked(self, connection):
        admission = self.intent.admission
        if self.fallback:
            # A setup rejection may precede the adapter's first ordinal. Check under
            # the withdrawal fence even on retry. A denial is final for this attempt.
            try:
                admission.require(connection, "launch")
            except ExecutionRightDenied:
                self.fallback = False
                if self.facts is not None:
                    self.facts.refuse()
                reason = "cancelled" if admission.cancel_signal.requested() else "process_boundary_unproved"
                self.observation = _prelaunch_observation(self.intent, reason)
                self.records = None
        if self.records is None:
            self.prepare()
        event, reference, link = self.records
        persist_verification_runner_terminal_locked(
            connection, observation=self.observation, evidence_reference=reference,
            criterion_link=link, cleanup_event=event,
        )
        if admission is not None:
            admission.resolve_attempt(connection, self.observation)
            if self.fallback and admission.cancel_signal.requested():
                raise ExecutionRightDenied()


def _store_terminal_once(
    target: DatabaseTarget,
    pending: _TerminalWrite,
    *,
    retry_shutdown: RunnerCancelSignal | None = None,
) -> bool:
    """False means native contention with no surviving write to retry."""
    observation = pending.observation
    with ExitStack() as opened:
        began = False
        try:
            opened.enter_context(generation_effect(target, observation.task_id, observation.target_generation))
            connection = opened.enter_context(
                closing(connect_initialized(target, operation_local=True, no_wait=True))
            )
            begin_initialized_write(connection, target, operation_local=True)
            began = True
            _require_retry_active(retry_shutdown)
            pending.append_locked(connection)
            _require_retry_active(retry_shutdown)
            connection.commit()
        except TaskEffectBusy:
            return False
        except (sqlite3.Error, StorageError) as exc:
            cause = exc
            if isinstance(exc, StorageError) and exc.code == "database_busy":
                cause = exc.__cause__
            if not isinstance(cause, sqlite3.Error) or not is_native_sqlite_busy(cause):
                raise
            # Once append began, retry only if SQLite still owns the
            # transaction and its rollback is confirmed. A commit with an
            # uncertain outcome must go through the ordinary recovery path.
            if began:
                if not connection.in_transaction:
                    raise
                connection.rollback()
                if connection.in_transaction:
                    raise
            return False
    return True


def _persist_terminal(
    target: DatabaseTarget,
    intent: _LaunchIntent,
    observation: VerificationRunnerObservation,
    *,
    prepared: _PreparedRunner | None = None,
    shutdown_signal: RunnerCancelSignal | None = None,
    facts: ExecutionFacts | None = None,
) -> VerificationRunnerObservation:
    pending = _TerminalWrite(intent, observation, facts)
    delay = 1.0
    retry_shutdown = None
    while True:
        try:
            if _store_terminal_once(target, pending, retry_shutdown=retry_shutdown):
                return pending.observation
        except StorageError as exc:
            if exc.code != "runner_state_invalid":
                raise
            break
        if prepared is None:
            raise _state_invalid()
        if shutdown_signal is None:
            time.sleep(delay)
        elif shutdown_signal.wait(delay):
            raise _state_invalid()
        delay = min(2 * delay, 8.0)
        retry_shutdown = shutdown_signal
        matches = _physical_basis_matches(target, prepared)
        _require_retry_active(retry_shutdown)
        if not matches:
            _reject_changed_basis(target, intent.attempt, facts, retry_shutdown=retry_shutdown)
    # The storage validator did not confirm the terminal basis.
    _require_retry_active(retry_shutdown)
    _persist_cleanup_only(target, intent.attempt, retry_shutdown=retry_shutdown)
    raise _state_invalid()


def _persist_cleanup_only(
    target: DatabaseTarget,
    attempt: VerificationRunnerAttempt,
    *,
    retry_shutdown: RunnerCancelSignal | None = None,
) -> None:
    event = _cleanup_event(
        attempt,
        created_at=utc_now(),
        terminal_observation_id=None,
    )
    with (generation_effect(target, attempt.task_id, attempt.target_generation),
          closing(connect_initialized(target, operation_local=True)) as connection):
        with connection:
            begin_initialized_write(connection, target, operation_local=True)
            _require_retry_active(retry_shutdown)
            persist_verification_runner_restart_cleanup_locked(
                connection,
                cleanup_event=event,
            )
            _require_retry_active(retry_shutdown)


def _cleanup_or_fail(
    target: DatabaseTarget,
    paths: VerificationRunnerStatePaths,
    attempt: VerificationRunnerAttempt,
    *,
    persist_only: bool,
    prelaunch_facts: ExecutionFacts | None = None,
) -> None:
    # Only the current prelaunch path knows that no process ran. Restart
    # cleanup alone can never establish that fact for a previous attempt.
    if prelaunch_facts is not None:
        prelaunch_facts.launch, prelaunch_facts.stopped = "no_launch", True
    cleanup = cleanup_attempt_tree(
        paths,
        attempt.verification_runner_attempt_id,
    )
    if cleanup.state != "absent":
        raise _state_invalid()
    if prelaunch_facts is not None:
        prelaunch_facts.confirm_cleanup()
    if persist_only:
        _persist_cleanup_only(target, attempt)


def _reject_changed_basis(target, attempt, facts, *, paths=None, error=None, retry_shutdown=None):
    """Only confirmed drift permits cleanup-only closure. Preserve its cause even if cleanup fails."""
    if facts is not None:
        facts.refuse(error or _service_error("target_stale", TARGET_STALE_MESSAGE))
    if paths is not None:
        _cleanup_or_fail(target, paths, attempt, persist_only=False, prelaunch_facts=facts)
    _persist_cleanup_only(target, attempt, retry_shutdown=retry_shutdown)
    raise _state_invalid() from error


def _complete_prelaunch(
    target: DatabaseTarget,
    paths: VerificationRunnerStatePaths,
    prepared: _PreparedRunner,
    intent: _LaunchIntent,
    *,
    reason: str,
    shutdown_signal: RunnerCancelSignal | None = None,
    facts: ExecutionFacts | None = None,
) -> _ReviewTargetRouteResult:
    if facts is not None:
        facts.process_reason = reason
    _cleanup_or_fail(target, paths, intent.attempt, persist_only=False, prelaunch_facts=facts)
    if not _physical_basis_matches(target, prepared):
        _reject_changed_basis(target, intent.attempt, facts)
    observation = _prelaunch_observation(intent, reason)
    return _save_and_route(target, prepared, intent, observation, shutdown_signal, facts)


def _prelaunch_observation(intent, reason):
    observed_at = utc_now()
    return _observation_row(
        intent.resolution,
        intent.attempt,
        route="m21_fallback",
        launch_state="no_launch",
        outcome="blocked_prelaunch",
        reason=reason,
        complete_plan=0,
        completed_step_count=0,
        failed_step_ordinal=None,
        started_at=observed_at,
        finished_at=observed_at,
        duration_ms=0,
        cpu_time_ms=None,
        peak_job_memory_bytes=None,
        total_process_count=None,
    )


def _save_and_route(target, prepared, intent, observation, shutdown_signal, facts):
    """Use the same proved reason for the terminal record and its immediate response."""
    if facts is not None and observation.reason == "cancelled":
        facts.refuse()
    saved = _persist_terminal(target, intent, observation, prepared=prepared, shutdown_signal=shutdown_signal,
                              facts=facts)
    routed = _routed_runner_target(intent.review, intent.resolution, saved)
    if facts is None:
        return routed
    facts.terminal_saved = True
    return replace(routed, facts=facts, guidance=facts.guidance(
        intent.choice, intent.admission, route=routed.verification_route,
    ))


def _current_basis_matches(
    target: DatabaseTarget,
    prepared: _PreparedRunner,
    resolution: VerificationRunnerResolution,
) -> bool:
    with closing(connect_initialized_readonly(target, operation_local=True)) as connection:
        current = read_current_verification_runner_target_basis(
            connection,
            project_id=resolution.project_id,
            task_id=resolution.task_id,
        )
    expected = {
        "contract_revision": resolution.contract_revision,
        "authority_snapshot_id": resolution.authority_snapshot_id,
        "acceptance_criterion_id": prepared.authority.acceptance_criterion_id,
        "verification_criterion_id": resolution.verification_criterion_id,
        "verification_expectation_digest": (
            resolution.verification_expectation_digest
        ),
        "verification_criterion_digest": resolution.verification_criterion_digest,
        "target_kind": resolution.target_kind,
        "target_value": resolution.target_value,
        "target_base_revision": resolution.target_base_revision or "",
        "target_generation": resolution.target_generation,
        "target_capture_version": resolution.target_capture_version,
        "artifact_manifest_id": resolution.artifact_manifest_id,
        "gate_eligibility_version": resolution.gate_eligibility_version,
    }
    return current == expected


def _physical_basis_matches(
    target: DatabaseTarget,
    prepared: _PreparedRunner,
    *, deployment_matches=None,
) -> bool:
    if target.skill_root is None:
        raise _state_invalid()
    repo = Path(target.project.canonical_repo)
    package_root = Path(target.skill_root)
    try:
        if prepared.choice is None:
            source = observe_physical_runner_plan(
                repo, package_root, expected_digest=prepared.plan.plan_raw_digest,
            )
            if source is None or source.raw_digest != prepared.plan.plan_raw_digest:
                return False
            plan = resolve_verification_runner_plan(
                source, task_id=str(prepared.authority.task["task_id"]),
                contract_revision=int(prepared.authority.task["current_contract_revision"]),
                verification_expectation_digest=prepared.authority.verification_expectation_digest,
                verification_criterion_digest=str(prepared.authority.verification_criterion_digest),
            )
            if plan != prepared.plan or current_runner_policy_digest() != prepared.runner_policy_digest:
                return False
        elif current_runner_policy_digest(runner_candidate=True) != prepared.runner_policy_digest:
            return False
        if deployment_matches is not None:
            _require_deployment_clear(target)
        implementation = capture_runner_implementation(package_root, expected=prepared.implementation)
        if implementation.implementation_digest != prepared.implementation.implementation_digest:
            return False
        if deployment_matches is not None and deployment_matches(package_root, implementation) is not True:
            return False
        if prepared.choice is not None:
            # The material preflight already recaptures this exact target on both sides of the size query.
            return preflight_runner_material(repo, prepared.target) == prepared.material
        observed = (
            observe_staged_runner_target(repo, expected=prepared.target.artifact)
            if prepared.target.artifact.target_kind == "git_snapshot"
            else observe_commit_runner_target(
                repo,
                prepared.target.artifact.target_value,
                expected=prepared.target.artifact,
            )
        )
        if observed != prepared.target:
            return False
        return preflight_runner_material(repo, observed) == prepared.material
    except VerificationRunnerGitUnavailable as exc:
        raise _state_invalid() from exc
    except VerificationRunnerGitError as exc:
        if exc.code in {"target_stale", "target_unsupported", "target_too_large", "object_drift"}:
            return False
        raise _state_invalid() from exc
    except (RunnerPlanMismatch, RunnerCoreMismatch):
        return False
    except (VerificationRunnerPlanError, VerificationRunnerRuntimeError) as exc:
        # A failed capture does not establish the identity of the current basis.
        raise _state_invalid() from exc


def _basis_is_current(
    target: DatabaseTarget,
    prepared: _PreparedRunner,
    resolution: VerificationRunnerResolution,
) -> bool:
    return (
        resolution.runner_policy_digest == prepared.runner_policy_digest
        and _current_basis_matches(target, prepared, resolution)
        and _physical_basis_matches(target, prepared)
    )


def _routed_runner_target(
    review: ReviewTargetResult,
    resolution: VerificationRunnerResolution,
    observation: VerificationRunnerObservation,
) -> _ReviewTargetRouteResult:
    mode = _terminal_runner_mode(resolution, observation)
    if mode == "m21_fallback":
        return _routed_review_target(
            review,
            verification_route="receipt_required",
        )
    if mode == "runner_observation":
        return _routed_review_target(
            review,
            verification_route="runner_pass",
        )
    return _routed_review_target(
        review,
        verification_route="blocked",
        blocking_code="verification_receipt_blocking",
    )


def _process_steps(
    plan: VerificationRunnerPlanResolution | ResolvedProcedure,
):
    if isinstance(plan, ResolvedProcedure):
        from .verification_runner_process import RunnerProcessStepV2
        return tuple(RunnerProcessStepV2(**asdict(step)) for step in plan.steps)
    return tuple(
        RunnerProcessStepV1(
            ordinal=step.ordinal,
            step_id=step.step_id,
            mode=step.mode,
            entrypoint=step.entrypoint,
            argv=step.argv,
            cwd=step.cwd,
            shell=False,
            path_lookup=False,
            timeout_seconds=step.timeout_seconds,
            cpu_seconds=step.cpu_seconds,
            memory_mib=step.memory_mib,
            process_limit=step.process_limit,
            output_byte_limit=step.output_byte_limit,
        )
        for step in plan.steps
    )


def _terminal_from_process(
    resolution: VerificationRunnerResolution,
    attempt: VerificationRunnerAttempt,
    result: RunnerProcessResultV1,
    *,
    started_at: str,
    finished_at: str,
) -> VerificationRunnerObservation:
    if result.runner_policy_digest != resolution.runner_policy_digest:
        raise _state_invalid()
    completed = len(result.steps)
    complete_plan = int(
        result.outcome == "pass"
        and result.reason is None
        and result.launch_state == "launched"
        and completed == resolution.step_count
        and tuple(step.ordinal for step in result.steps)
        == tuple(range(1, resolution.step_count + 1))
        and all(
            step.outcome == "pass"
            and step.reason is None
            and step.launch_state == "launched"
            for step in result.steps
        )
        and result.failed_step_ordinal is None
    )
    return _observation_row(
        resolution,
        attempt,
        route=("runner" if result.launch_state == "launched" else "m21_fallback"),
        launch_state=result.launch_state,
        outcome=result.outcome,
        reason=result.reason,
        complete_plan=complete_plan,
        completed_step_count=completed,
        failed_step_ordinal=result.failed_step_ordinal,
        started_at=started_at,
        finished_at=finished_at,
        duration_ms=result.duration_ms,
        cpu_time_ms=result.cpu_time_ms,
        peak_job_memory_bytes=result.peak_job_memory_bytes,
        total_process_count=result.total_process_count,
    )


def _process_result_matches_request(
    request: RunnerProcessRequestV1,
    result: object,
) -> bool:
    """Recheck the adapter ownership and ordinal prefix at the service seam."""

    if type(result) is not RunnerProcessResultV1:
        return False
    try:
        _validate_result_for_request(request, result)
    except RunnerProcessError:
        return False
    return True


def _deny_unresolved_attempt(
    target: DatabaseTarget,
    paths: VerificationRunnerStatePaths,
    inventory: Any,
    *, allow_restart_cleanup: bool = True,
    successor: tuple[str, int, str] | None = None,
) -> None:
    try:
        with closing(connect_initialized_readonly(target, operation_local=True)) as connection:
            pending = read_pending_verification_runner_cleanup(
                connection,
                project_id=target.project.project_id,
            )
        known_ids = tuple(
            item["attempt"].verification_runner_attempt_id for item in pending
        )
        require_known_attempt_inventory(inventory, known_attempt_ids=known_ids)
        if not pending:
            return
        if successor is not None and not allow_restart_cleanup and len(pending) == 1:
            task_id, generation, attempt_id = successor
            original = pending[0]["attempt"]
            if (original.task_id == task_id and original.target_generation < generation
                    and original.verification_runner_attempt_id != attempt_id):
                raise _service_error("reconciliation_required", "Reconcile the original Runner attempt before admission.")
        if len(pending) != 1 or not allow_restart_cleanup:
            raise _state_invalid()
        item = pending[0]
        if item["state"] == "pending":
            _cleanup_or_fail(
                target,
                paths,
                item["attempt"],
                persist_only=True,
            )
        raise _state_invalid()
    except _POST_INTENT_TYPED_ERRORS:
        raise
    except BaseException as exc:
        # A pending row belongs to an earlier committed T1. Restart cleanup is
        # therefore the same sanitized post-intent failure boundary.
        raise _state_invalid() from exc


def _require_deployment_clear(target):
    try:
        paths = canonical_state_paths(target.skill_root, repo=Path(target.project.canonical_repo))
        if path_lexically_exists(paths.package_deployment_root):
            inspect_physical_directory(paths.package_deployment_root, root=paths.state_root)
        if path_lexically_exists(paths.package_deployment):
            raise RunnerProcessError("runtime_unavailable")
    except StatePathError as exc:
        raise RunnerProcessError("runtime_unavailable") from exc


@contextmanager
def _guard_deployed_launch(
    target: DatabaseTarget, intent: _LaunchIntent,
    deployment_matches: Callable[[Path, RunnerImplementationIdentity], bool],
):
    with ExitStack() as held:
        try:
            paths = canonical_state_paths(target.skill_root, repo=Path(target.project.canonical_repo))
            held.enter_context(state_transition_lock(paths.state_root))
            _require_deployment_clear(target)
            implementation = capture_runner_implementation(paths.skill_root)
            if (implementation.implementation_digest != intent.resolution.runner_implementation_digest
                    or deployment_matches(paths.skill_root, implementation) is not True):
                raise RunnerProcessError("runtime_unavailable")
        except Exception:
            raise RunnerProcessError("runtime_unavailable") from None
        yield


def _run_intent_under_lock(
    target: DatabaseTarget,
    paths: VerificationRunnerStatePaths,
    prepared: _PreparedRunner,
    intent: _LaunchIntent,
    *,
    cancel_requested: Callable[[], bool],
    require_delegated_owner: bool = False,
    shutdown_signal: RunnerCancelSignal | None = None,
    deployment_matches: Callable[[Path, RunnerImplementationIdentity], bool] | None = None,
    facts: ExecutionFacts | None = None,
) -> _ReviewTargetRouteResult:
    def abandon_prelaunch():
        # Only the candidate reports these facts. Keep its intent pending
        # when setup was interrupted or the current basis could not be read.
        if facts is not None:
            _cleanup_or_fail(target, paths, intent.attempt, persist_only=False, prelaunch_facts=facts)

    try:
        attempt_paths = create_attempt_directories(
            paths,
            intent.attempt.verification_runner_attempt_id,
        )
        create_scratch_directories(
            paths,
            intent.attempt.verification_runner_attempt_id,
        )
    except VerificationRunnerLifecycleError:
        return _complete_prelaunch(
            target,
            paths,
            prepared,
            intent,
            reason="process_setup_failed",
            shutdown_signal=shutdown_signal,
            facts=facts,
        )
    except BaseException as exc:
        abandon_prelaunch()
        raise _state_invalid() from exc

    try:
        materialize_runner_target(
            Path(target.project.canonical_repo),
            prepared.material,
            attempt_paths.target,
        )
    except VerificationRunnerGitError as exc:
        if isinstance(exc, VerificationRunnerGitUnavailable):
            if facts is not None:
                facts.refuse(exc)
            _cleanup_or_fail(target, paths, intent.attempt, persist_only=False, prelaunch_facts=facts)
            raise _state_invalid() from exc
        if exc.code in {"target_stale", "object_drift"}:
            _reject_changed_basis(target, intent.attempt, facts, paths=paths, error=exc)
        return _complete_prelaunch(
            target,
            paths,
            prepared,
            intent,
            reason="process_setup_failed",
            shutdown_signal=shutdown_signal,
            facts=facts,
        )
    except BaseException as exc:
        abandon_prelaunch()
        raise _state_invalid() from exc

    try:
        basis_current = _basis_is_current(target, prepared, intent.resolution)
    except (VerificationRunnerServiceError, StorageError) as exc:
        if facts is not None:
            facts.refuse(exc)
        if facts is not None or isinstance(exc, VerificationRunnerServiceError):
            _cleanup_or_fail(target, paths, intent.attempt, persist_only=False, prelaunch_facts=facts)
        raise
    except BaseException as exc:
        abandon_prelaunch()
        raise _state_invalid() from exc
    if not basis_current:
        _reject_changed_basis(target, intent.attempt, facts, paths=paths)

    if require_delegated_owner:
        with closing(connect_initialized_readonly(target, operation_local=True)) as connection:
            owner = task_ownership.capture_basis(connection, project_id=intent.resolution.project_id,
                                                 task_id=intent.resolution.task_id)
        if owner != prepared.authority.ownership:
            _cleanup_or_fail(target, paths, intent.attempt, persist_only=True, prelaunch_facts=facts)
            raise _service_error("task_ownership_changed", "The delegated Task execution changed")

    try:
        requested = cancel_requested()
    except BaseException as exc:
        # The callback is not a process-boundary owner. Even a look-alike
        # RunnerProcessError from it is an unknown pre-adapter failure.
        abandon_prelaunch()
        raise _state_invalid() from exc
    if facts is not None and requested is True:
        return _complete_prelaunch(target, paths, prepared, intent, reason="cancelled",
                                   shutdown_signal=shutdown_signal, facts=facts)
    try:
        if type(requested) is not bool:
            raise RunnerProcessError("process_setup_failed")
        cancel_signal = shutdown_signal if shutdown_signal is not None else RunnerCancelSignal(requested)
        steps = _process_steps(prepared.plan)
    except RunnerProcessError:
        return _complete_prelaunch(
            target,
            paths,
            prepared,
            intent,
            reason="process_setup_failed",
            shutdown_signal=shutdown_signal,
            facts=facts,
        )
    except BaseException as exc:
        abandon_prelaunch()
        raise _state_invalid() from exc

    runtime_bound = False
    process_entered = False
    prelaunch_reason: str | None = None
    pending_failure: BaseException | None = None
    request: RunnerProcessRequestV1 | None = None
    result: RunnerProcessResultV1 | None = None
    started_at = utc_now()
    try:
        executable = observe_fixed_package_runtime(
            attempt_paths.target,
            attempt_paths.scratch,
        )
        runtime_bound = True
        clean_environment = build_clean_environment(
            attempt_paths.scratch,
            repo=Path(target.project.canonical_repo),
        )
        request = RunnerProcessRequestV1(
            version=RUNNER_CONTRACT_VERSION,
            attempt_id=intent.attempt.verification_runner_attempt_id,
            executable=executable,
            materialized_root=attempt_paths.target,
            scratch_root=attempt_paths.scratch,
            clean_environment=clean_environment,
            steps=steps,
            cancel_signal=cancel_signal,
            runner_policy_digest=intent.resolution.runner_policy_digest,
        )
        if intent.admission is not None:
            def creation_fence():
                return _candidate_fence(target, prepared, intent.admission, facts=facts)

            process_entered = True
            result = run_authorized_steps(request, target, prepared, intent, creation_fence, facts)
        else:
            guard = (None if deployment_matches is None
                     else lambda: _guard_deployed_launch(target, intent, deployment_matches))
            with _bind_deployment_launch_guard(guard):
                process_entered = True
                result = run_process_request(request)
    except VerificationRunnerRuntimeError as exc:
        if not runtime_bound:
            prelaunch_reason = "runtime_unavailable"
        else:
            pending_failure = exc
    except RunnerProcessError as exc:
        if not process_entered:
            prelaunch_reason = "process_setup_failed"
        else:
            pending_failure = exc
    except BaseException as exc:
        # Unknown errors and interruptions are never promoted to a definite
        # no-launch observation, even when they happened before adapter entry.
        pending_failure = exc

    if pending_failure is not None:
        if not process_entered:
            abandon_prelaunch()
        raise _state_invalid() from pending_failure
    if prelaunch_reason is not None:
        return _complete_prelaunch(
            target,
            paths,
            prepared,
            intent,
            reason=prelaunch_reason,
            shutdown_signal=shutdown_signal,
            facts=facts,
        )
    if request is None or result is None:
        raise _state_invalid()
    if not _process_result_matches_request(request, result):
        raise _state_invalid()
    if facts is not None:
        facts.observe(result, len(request.steps))
    if not (
        result.process_zero
        and result.handles_closed
        and result.raw_output_discarded
    ):
        raise _state_invalid()
    cleanup = cleanup_attempt_tree(
        paths,
        intent.attempt.verification_runner_attempt_id,
    )
    if cleanup.state != "absent":
        raise _state_invalid()
    # The terminal writer compares the complete current database basis in the
    # append transaction. A separate read here could lose the proven result on BUSY.
    if facts is not None:
        facts.confirm_cleanup()
        if facts.launch == "unknown" or facts.authorization_interrupted:
            raise _state_invalid()
    if not _physical_basis_matches(target, prepared):
        _reject_changed_basis(target, intent.attempt, facts)
    observation = _terminal_from_process(
        intent.resolution,
        intent.attempt,
        result,
        started_at=started_at,
        finished_at=utc_now(),
    )
    return _save_and_route(target, prepared, intent, observation, shutdown_signal, facts)


def _candidate_choice(target, authority, kind, revision, admission, caller):
    task_id = authority.task["task_id"]
    if target.skill_root is None:
        raise _state_invalid()
    if admission.automatic:
        if authority.ownership is None:
            raise _state_invalid()
        task_ownership.require_completion_owner(authority.ownership, caller)
    with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as db:
        if authority.verification_criterion_id is None:
            requirement = _verification_requirement(authority)
            if requirement == "required":
                raise _state_invalid()
            if admission.automatic:
                raise VerificationRunnerServiceError(
                    "runner_state_invalid", RUNNER_FAILURE_MESSAGE,
                    guidance=declaration_guidance(requirement, automatic=True),
                )
            require_capture_graph(db, target.project.project_id, task_id)
            return None
        admission.require(db, "reservation")
        snapshot = read_selection(db, target.project.project_id, task_id)
    choice = select_for_capture(snapshot, target, kind, revision, admission)
    if choice.action == "hold":
        if choice.reason == "database_busy":
            raise VerificationRunnerServiceError("database_busy", DATABASE_BUSY_MESSAGE,
                                                 guidance=execution_guidance(choice))
        raise VerificationRunnerServiceError("runner_state_invalid", RUNNER_FAILURE_MESSAGE,
                                             guidance=execution_guidance(choice))
    return choice


@contextmanager
def _candidate_selection(target, task_id, kind, revision, admission, caller, *, reserving=False):
    """Cover the entire candidate operation, including failures before selection."""
    choice = None

    def guidance(error):
        # Ordinary capture wraps the manifest error. Runner translates it at observation.
        unavailable = git_unavailable(error) or manifest_read_unavailable(error.__cause__)
        return admission_guidance(choice, "target_unavailable" if unavailable else error.code)

    try:
        if reserving or (admission.automatic and kind == "git_commit"):
            if not admission.automatic or kind not in ("git_snapshot", "git_commit"):
                raise _state_invalid()
            if kind == "git_snapshot" and revision is not None:
                raise _state_invalid()
            # The publication owner has already fixed the commit. Selection
            # checks its binding before any attempt to read the object.
            if kind == "git_commit" and (not isinstance(revision, str) or not FULL_GIT_OBJECT_ID.fullmatch(revision)):
                raise _state_invalid()
            authority = _read_authority(target, task_id)
        else:
            authority, kind, revision = _capture_inputs(target, task_id, kind, revision)
        choice = _candidate_choice(target, authority, kind, revision, admission, caller)
        yield authority, kind, revision, choice
    except ExecutionValidationError:
        raise
    except VerificationRunnerServiceError as exc:
        if exc.guidance is None:
            exc.guidance = guidance(exc)
        raise
    except (ReviewEvidenceError, TaskValidationError) as exc:
        raise ExecutionValidationError(exc.code, exc.message, guidance(exc)) from exc
    except TaskRepositoryError as exc:
        error = VerificationRunnerServiceError if exc.code == "internal_error" else ExecutionValidationError
        raise error(exc.code, exc.message, guidance(exc)) from exc
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(exc, fallback_message="could not record structured review evidence")
        raise VerificationRunnerServiceError(mapped.code, mapped.message, guidance(mapped)) from exc
    except (VerificationRunnerLifecycleError, VerificationRunnerPlanError, EvidenceLedgerError, StorageError) as exc:
        raise VerificationRunnerServiceError(exc.code, exc.message, guidance(exc)) from exc
    except RunnerProcessError as exc:
        raise VerificationRunnerServiceError(
            "runner_state_invalid", RUNNER_FAILURE_MESSAGE, guidance(exc),
        ) from exc


def reserve_runner_execution(target, task_id, *, caller, admission, kind="git_snapshot", revision=None):
    """Read the proposed automatic execution. This alone never grants capture."""
    with _candidate_selection(target, task_id, kind, revision, admission, caller, reserving=True) as selected:
        authority, kind, revision, choice = selected
        prepared = _prepare_material(target, authority, kind, revision, choice.state.procedure, choice=choice)
        _require_deployment_clear(target)
        if admission.deployment_matches(Path(target.skill_root), prepared.implementation) is not True:
            raise _state_invalid()
        return prepared


def _require_effective_grant(target, choice, facts=None):
    """Check effective ignore and tracking inside the observed Git interval."""
    refusal = None
    try:
        grant = read_runner_choice(Path(target.project.canonical_repo), Path(target.skill_root))
    except RunnerChoiceUnavailable as exc:
        if git_unavailable(exc):
            if facts is not None:
                facts.grant = None
            raise VerificationRunnerServiceError(
                "target_stale", TARGET_STALE_MESSAGE, guidance=admission_guidance(None, "target_unavailable"),
            ) from exc.__cause__
        grant = None
        if facts is not None and not isinstance(exc.__cause__, RunnerPlanMismatch):
            refusal = ExecutionRightDenied(choice=replace(choice, grant=None))
    if facts is not None:
        facts.grant = grant
    if grant is None or grant != choice.grant:
        if facts is not None:
            facts.refuse(refusal)
        raise VerificationRunnerServiceError(
            "target_stale", TARGET_STALE_MESSAGE, guidance=authorization_guidance(grant),
        )


@contextmanager
def _candidate_fence(target, prepared, admission, *, facts=None):
    """Observe before exclusion. Confirm those inputs under the same locks as the writers."""
    repo, package = Path(target.project.canonical_repo), Path(target.skill_root)
    if facts is not None:
        facts.grant = None
    finish_git, confirm_package = _observe_runner_launch_inputs(target, candidate_kind=prepared.choice.target_kind)
    _require_effective_grant(target, prepared.choice, facts)
    if not _physical_basis_matches(target, prepared, deployment_matches=admission.deployment_matches):
        raise _service_error("target_stale", TARGET_STALE_MESSAGE)
    confirm_git = finish_git()

    def confirm_inputs():
        _require_deployment_clear(target)
        confirm_git()
        if not confirm_package():
            if facts is not None:
                facts.grant = None
                facts.refuse()
            raise VerificationRunnerServiceError(
                "target_stale", TARGET_STALE_MESSAGE, guidance=authorization_guidance(None),
            )

    with runner_plan_mutation_lock(repo, package), task_effect(target, prepared.choice.task_id):
        confirm_inputs()
        yield confirm_inputs


def _run_candidate(target, authority, kind, revision, caller, admission, reservation, allow_runner, choice):
    """The common request owner authorizes this call, including any publication proof."""
    if admission.automatic != (reservation is not None):
        raise _state_invalid()
    # A manual preflight can establish Runner-only incompatibility. Bind that
    # decision and the ordinary capture to the same observed Git inputs.
    finish_git = None
    if not admission.automatic:
        saved_grant = choice is not None and choice.grant.enabled is not None
        finish_git = _observe_runner_git_inputs(target, kind=kind, check_plan=saved_grant)
    prepared = None
    if choice and choice.action != "receipt":
        prepared = _prepare_material(target, authority, kind, revision, choice.state.procedure, choice=choice)
    if prepared is None:
        if admission.automatic:
            raise _state_invalid()
        observed = _capture_ordinary_target(target, kind=kind, revision=revision, resolved=True)
        if choice is not None:
            _require_effective_grant(target, choice)
            choice = replace(choice, action="receipt")
        confirm_git = finish_git() if finish_git else None
        with runner_plan_mutation_lock(Path(target.project.canonical_repo), Path(target.skill_root)):
            return _persist_ordinary_target(target, authority, observed, caller, choice=choice,
                                            admission=admission, confirm_git=confirm_git)
    if not allow_runner:
        code = "runner_execution_requires_authorization"
        raise VerificationRunnerServiceError(
            code, "Runner execution requires authorization before capture",
            guidance=execution_guidance(choice, verification=Operation("unavailable", code, "confirm_execution_right")),
        )
    if reservation is not None and reservation != prepared:
        raise _service_error("target_stale", TARGET_STALE_MESSAGE)
    paths = _runner_paths(target)
    with zero_wait_runner_lock(paths) as inventory:
        _deny_unresolved_attempt(target, paths, inventory, allow_restart_cleanup=False)
        with _candidate_fence(target, prepared, admission) as confirm_inputs:
            intent = _persist_launch_intent(target, prepared, caller, admission=admission,
                                            require_locked=lambda db: confirm_inputs())
        facts = ExecutionFacts(intent.attempt.verification_runner_attempt_id, grant=choice.grant)
        try:
            result = _run_intent_under_lock(
                target, paths, prepared, intent, cancel_requested=admission.cancel_signal.requested,
                shutdown_signal=admission.cancel_signal, facts=facts,
            )
        except BaseException as exc:
            # Unobserved terminal writes are reconciled by attempt ID, never reissued.
            if isinstance(exc, (StorageError, sqlite3.Error, ExecutionRightDenied, RunnerProcessError)) or git_unavailable(exc):
                facts.refuse(exc)
            raise VerificationRunnerServiceError(
                "runner_state_invalid", RUNNER_FAILURE_MESSAGE,
                guidance=facts.guidance(intent.choice, admission), facts=facts,
            ) from exc
        if admission.automatic and result.verification_route == "runner_pass":
            _confirm_handoff(target, prepared, intent, facts)
        return result


def _confirm_handoff(target, prepared, intent, facts):
    """Preserve a saved PASS independently of the current review authorization."""
    try:
        with _candidate_fence(target, prepared, intent.admission, facts=facts) as confirm_inputs:
            current = require_current_attempt(target, intent, prepared.authority.ownership, terminal=True)
            confirm_execution_inputs(confirm_inputs, intent.admission.cancel_signal)
            if _terminal_runner_mode(intent.resolution, current) != "runner_observation":
                raise _state_invalid()
    except BaseException as exc:
        facts.refuse(exc)
        raise VerificationRunnerServiceError(
            "target_stale", TARGET_STALE_MESSAGE, facts=facts,
            guidance=facts.guidance(intent.choice, intent.admission, route="runner_pass"),
        ) from exc


def _read_authority(target, task_id):
    normalized_task_id = validate_task_id(task_id)
    with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=normalized_task_id)) as connection:
        return read_review_target_authority_basis(connection, target.project, normalized_task_id)


def _capture_inputs(target, task_id, kind, revision):
    authority = _read_authority(target, task_id)
    target_kind = validate_choice(
        "review_target_kind",
        kind,
        REVIEW_TARGET_KINDS,
        "invalid_review_evidence",
    )
    if target_kind == "git_snapshot":
        if revision is not None:
            raise review_error(
                "invalid_review_evidence",
                "git_snapshot captures the current staged index and does not accept --revision",
                "review_target_value",
            )
        normalized_revision = None
    else:
        validate_revision_review_target_input(target_kind, revision)
        _normalized_kind, normalized_revision = normalize_revision_review_target(
            target.project,
            target_kind,
            revision,
        )

    return authority, target_kind, normalized_revision


def set_review_target_with_optional_runner(
    target: DatabaseTarget,
    task_id: Any,
    *,
    kind: Any,
    revision: Any = None,
    caller: CallerIdentity = CallerIdentity(None),
    allow_runner: bool = True,
    _cancel_requested: Callable[[], bool] = lambda: False,
    admission: ExecutionAdmission | None = None,
    reservation: _PreparedRunner | None = None,
) -> _ReviewTargetRouteResult:
    """Set one exact review target and optionally consume the local Runner plan."""
    if not callable(_cancel_requested):
        raise _state_invalid()
    if admission is not None:
        with _candidate_selection(target, task_id, kind, revision, admission, caller) as selected:
            authority, target_kind, normalized_revision, choice = selected
            return _run_candidate(target, authority, target_kind, normalized_revision, caller,
                                  admission, reservation, allow_runner, choice)
    authority, target_kind, normalized_revision = _capture_inputs(target, task_id, kind, revision)
    if reservation is not None:
        raise _state_invalid()
    prepared = _prepare_runner(
        target,
        authority,
        kind=target_kind,
        revision=normalized_revision,
    )
    if prepared is None:
        return _persist_ordinary_target(
            target,
            authority,
            _capture_ordinary_target(
                target,
                kind=target_kind,
                revision=normalized_revision,
            ),
            caller,
        )

    if not allow_runner:
        raise _service_error("runner_execution_requires_authorization",
                             "Runner execution requires the existing authorization route; no target was recorded")

    from .review_finalization_capture import capture_is_bound, require_expected_capture
    if capture_is_bound():
        require_expected_capture(target, authority.task, authority.ownership, caller, prepared.target.artifact,
                                 next_review_target_generation(authority.task))
    return _execute_prepared_runner(target, prepared, caller, target_kind, normalized_revision,
                                    cancel_requested=_cancel_requested)


def _execute_prepared_runner(
    target: DatabaseTarget, prepared: _PreparedRunner, caller: CallerIdentity, target_kind: str,
    normalized_revision: str | None, *, cancel_requested: Callable[[], bool],
    attempt_id: str | None = None, on_admitted: Callable[[str, str], None] | None = None,
    shutdown_signal: RunnerCancelSignal | None = None,
    require_admission: Callable[[], DelegatedAdmission | None] | None = None,
    pending_plan: PendingDelegatedPlan | None = None,
    claim_admission: Callable[[], None] | None = None,
    deployment_matches: Callable[[Path, RunnerImplementationIdentity], bool] | None = None,
) -> _ReviewTargetRouteResult:
    authority = prepared.authority
    normalized_task_id = str(authority.task["task_id"])
    # Admit this explicit restart before its lock/inventory/cleanup side effects.
    # T1 revalidates the same observed generation; terminal/cleanup after an
    # admitted T1 deliberately has no new owner check.
    if authority.ownership is not None:
        with closing(connect_initialized(target, operation_local=True, review_task_id=normalized_task_id)) as connection:
            with connection:
                begin_initialized_write(connection, target, operation_local=True, review_task_id=normalized_task_id)
                task_ownership.require_mutation(connection, authority.ownership, caller)
    paths = _runner_paths(target)
    try:
        with zero_wait_runner_lock(paths) as inventory:
            if attempt_id is None:
                _deny_unresolved_attempt(target, paths, inventory)
            else:
                successor = (normalized_task_id, next_review_target_generation(authority.task), attempt_id) if (
                    require_admission is not None and claim_admission is not None) else None
                _deny_unresolved_attempt(target, paths, inventory, allow_restart_cleanup=False, successor=successor)
            if target.skill_root is None:
                raise _state_invalid()
            repo, package = Path(target.project.canonical_repo), Path(target.skill_root)
            with runner_plan_mutation_lock(repo, package):
                if pending_plan is not None and (attempt_id is None or require_admission is None):
                    raise _state_invalid()
                confirm_authority = _observe_runner_plan_authority(target, prepared, pending_plan)
                observe_git, confirm_package = _observe_runner_launch_inputs(target)
                current_prepared = _revalidate_prepared_runner(
                    target,
                    prepared,
                    kind=target_kind,
                    revision=normalized_revision,
                    **({"prospective_plan": pending_plan.after} if pending_plan is not None else {}),
                )
                if current_prepared is None:
                    if attempt_id is not None:
                        raise _service_error("delegated_runner_unavailable", "The delegated Runner is unavailable")
                    return _persist_ordinary_target(
                        target, authority,
                        _capture_ordinary_target(target, kind=target_kind, revision=normalized_revision),
                        caller,
                    )
                from .review_effect_scope import observe_task_effect_history

                history_current = observe_task_effect_history(target, normalized_task_id) if require_admission else None
                admission = require_admission() if require_admission is not None else None
                require_locked = admission.require_locked if admission is not None else None
                rereview = admission.rereview if admission is not None else None

                def check_at_write(confirm_git, *, replacement_plan_digest=None):
                    if require_locked is None:
                        return None

                    def confirm_runner_inputs():
                        confirm_git()
                        if not confirm_package(plan_only=True, replacement_plan_digest=replacement_plan_digest):
                            raise _service_error("target_stale", TARGET_STALE_MESSAGE)

                    def check(connection):
                        require_locked(connection, confirm_runner_inputs=confirm_runner_inputs)

                    return check

                def persist(confirm_git, claim_offer=None, *, replacement_plan_digest=None):
                    return _persist_launch_intent(target, current_prepared, caller, attempt_id=attempt_id,
                                                  require_locked=check_at_write(
                                                      confirm_git, replacement_plan_digest=replacement_plan_digest),
                                                  rereview=rereview,
                                                  **({"claim_admission": claim_offer} if claim_offer is not None else {}))

                @contextmanager
                def claim(confirm_git):
                    with task_effect(target, normalized_task_id):
                        if require_locked is None:
                            confirm_git()
                        if not confirm_package() or (history_current is not None and not history_current()):
                            raise _service_error("target_stale", TARGET_STALE_MESSAGE)
                        confirm_authority()
                        yield

                if pending_plan is None:
                    confirm_git = observe_git()
                    with claim(confirm_git):
                        intent = persist(confirm_git, claim_admission)
                else:
                    intent = None

                    @contextmanager
                    def publish_and_persist():
                        nonlocal intent
                        # The publisher's own native index reads may refresh a
                        # split index. Finish observing them before taking Task.
                        confirm_git = observe_git()
                        with claim(confirm_git):
                            publication = (_guard_delegated_plan_publication(target, normalized_task_id, check_at_write(confirm_git))
                                           if require_locked is not None else nullcontext())
                            with publication:
                                mark_target_capture(target, authority.task, next_review_target_generation(authority.task))
                                if claim_admission is not None:
                                    claim_admission()
                                yield
                            if require_locked is None:
                                confirm_git()
                            if not confirm_package(replacement_plan_digest=pending_plan.after.raw_digest):
                                raise _service_error("target_stale", TARGET_STALE_MESSAGE)
                            intent = persist(confirm_git, replacement_plan_digest=pending_plan.after.raw_digest)

                    pending_plan.publish(repo, package, publication_guard=publish_and_persist)
                    if intent is None:
                        raise _state_invalid()
            try:
                if on_admitted is not None:
                    if intent.review.preparation_binding is None:
                        raise _state_invalid()
                    on_admitted(intent.attempt.verification_runner_attempt_id, intent.review.preparation_binding)
                return _run_intent_under_lock(
                    target,
                    paths,
                    current_prepared,
                    intent,
                    cancel_requested=cancel_requested,
                    **({"require_delegated_owner": True, "shutdown_signal": shutdown_signal,
                        "deployment_matches": deployment_matches}
                       if on_admitted is not None else {}),
                )
            except _POST_INTENT_TYPED_ERRORS:
                # Preserve the established typed error translations below and
                # every existing storage/service code.
                raise
            except BaseException as exc:
                # T1 is already committed. No unexpected cleanup, basis, or T2
                # fault may escape with raw exception or private-path detail.
                raise _state_invalid() from exc
    except VerificationRunnerLifecycleError as exc:
        raise _service_error(exc.code, exc.message) from exc
    except VerificationRunnerPlanError as exc:
        raise _service_error(exc.code, exc.message) from exc
    except EvidenceLedgerError as exc:
        raise StorageError(exc.code, exc.message) from exc


def _read_approved_runner_procedure(connection, target, authority):
    from task_governance_tool.verification_procedure_repository import read_approved_procedure

    if (authority.verification_criterion_id is None
            or authority.task["current_contract_revision"] <= 0
            or current_schema_version(connection) < 39):
        return None
    return read_approved_procedure(
        connection, project_id=target.project.project_id, task_id=authority.task["task_id"],
        contract_revision=authority.task["current_contract_revision"], criterion_id=authority.verification_criterion_id,
    )


def _prepare_missing_delegated_plan(connection, target, authority):
    if (target.skill_root is None or authority.verification_criterion_id is None
            or authority.verification_criterion_digest is None
            or authority.task["current_contract_revision"] <= 0
            or current_schema_version(connection) < 39):
        return None
    basis = VerificationRunnerPlanBasis(
        task_id=authority.task["task_id"], contract_revision=authority.task["current_contract_revision"],
        verification_expectation_digest=authority.verification_expectation_digest,
        verification_criterion_digest=authority.verification_criterion_digest,
    )
    approved = _read_approved_runner_procedure(connection, target, authority)
    try:
        return prepare_missing_plan(Path(target.project.canonical_repo), Path(target.skill_root), basis, approved)
    except VerificationRunnerPlanError as exc:
        raise _service_error(exc.code, exc.message) from exc


@contextmanager
def _guard_delegated_plan_publication(target, task_id, require_locked):
    with closing(connect_initialized(target, operation_local=True, review_task_id=task_id, no_wait=True)) as connection:
        with connection:
            begin_initialized_write(connection, target, operation_local=True, review_task_id=task_id)
            require_locked(connection)
            yield


def _observe_runner_launch_inputs(target, *, candidate_kind=None):
    from .physical_read_guards import PhysicalReadChanged
    from .self_status import _ManifestInvalid
    from .verification_runner_selection import observe_runner_selection_inputs

    finish_observation = _observe_runner_git_inputs(target, kind=candidate_kind or "git_snapshot")

    def package_read(read):
        try:
            return read()
        except (RunnerCoreMismatch, RunnerPlanMismatch, VerificationRunnerGitUnavailable) as exc:
            raise _service_error("target_stale", TARGET_STALE_MESSAGE) from exc
        except (OSError, PhysicalReadChanged, StatePathError, _ManifestInvalid) as exc:
            raise _state_invalid() from exc

    if candidate_kind is not None:
        retained = package_read(lambda: observe_runner_selection_inputs(target, candidate=True))
        return finish_observation, lambda: package_read(retained)

    try:
        confirm_package = observe_runner_selection_inputs(target)
    except (OSError, PhysicalReadChanged, StatePathError):
        # The fresh Runner preflight can still establish a definite ordinary
        # fallback. A Runner intent itself requires a complete observation.
        def confirm_package(**_options):
            return False
    return finish_observation, confirm_package


def _observe_runner_git_inputs(target, *, kind, check_plan=True):
    """Bind snapshot inputs independently of the saved grant's Git prerequisites."""
    from .physical_read_guards import PhysicalReadChanged
    from .review_finalization_git import RecoveryTargetRecheck
    from .review_handoff_git_inputs import (GitInputsChanged, GitInputsUnavailable, observe_git_ignore_inputs,
                                            snapshot_head_references)
    from .verification_runner_plan import PLAN_RELATIVE_PATH

    snapshot = kind == "git_snapshot"
    if not snapshot and not check_plan:
        return None
    repo = Path(target.project.canonical_repo)
    paths = (Path(target.skill_root) / PLAN_RELATIVE_PATH,) if check_plan else ()

    try:
        references = snapshot_head_references(repo) if snapshot else ()
        inputs = observe_git_ignore_inputs(repo, paths, references=references, include_merge=snapshot)
    except GitInputsChanged as exc:
        raise _service_error("target_stale", TARGET_STALE_MESSAGE) from exc
    except (OSError, PhysicalReadChanged, GitInputsUnavailable, RecoveryTargetRecheck):
        raise _service_error("target_stale", TARGET_STALE_MESSAGE) from VerificationRunnerGitUnavailable()

    def finish_observation():
        try:
            if snapshot and snapshot_head_references(repo) != references:
                raise _service_error("target_stale", TARGET_STALE_MESSAGE) from GitInputsChanged()
            observed = inputs.after_git()
        except GitInputsChanged as exc:
            raise _service_error("target_stale", TARGET_STALE_MESSAGE) from exc
        except (OSError, GitInputsUnavailable, RecoveryTargetRecheck):
            raise _service_error("target_stale", TARGET_STALE_MESSAGE) from VerificationRunnerGitUnavailable()

        def confirm_git():
            try:
                unchanged = observed.unchanged()
            except GitInputsChanged as exc:
                raise _service_error("target_stale", TARGET_STALE_MESSAGE) from exc
            except (GitInputsUnavailable, RecoveryTargetRecheck):
                raise _service_error("target_stale", TARGET_STALE_MESSAGE) from VerificationRunnerGitUnavailable()
            if not unchanged:
                raise _service_error("target_stale", TARGET_STALE_MESSAGE) from GitInputsChanged()

        return confirm_git

    return finish_observation


def _observe_runner_plan_authority(target, prepared, pending_plan):
    authority = prepared.authority
    task_id = authority.task["task_id"]
    with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
        current = read_review_target_authority_basis(connection, target.project, task_id)
        if current != authority:
            raise _service_error("target_stale", TARGET_STALE_MESSAGE)
        approved = _read_approved_runner_procedure(connection, target, current)
        if pending_plan is not None:
            if _prepare_missing_delegated_plan(connection, target, current) != pending_plan:
                raise _service_error("target_stale", TARGET_STALE_MESSAGE)
        elif approved is not None and approved.draft.steps != prepared.plan.steps:
            raise _service_error(
                "plan_procedure_mismatch", "The existing Runner Plan differs from the Task's approved procedure",
            )

    def confirm_authority():
        with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
            current = read_review_target_authority_basis(connection, target.project, task_id)
            if current != authority or _read_approved_runner_procedure(connection, target, current) != approved:
                raise _service_error("target_stale", TARGET_STALE_MESSAGE)

    return confirm_authority


def _require_procedure_plan_match(connection, target, authority, plan):
    approved = _read_approved_runner_procedure(connection, target, authority)
    if approved is not None and approved.draft.steps != plan.steps:
        raise _service_error(
            "plan_procedure_mismatch", "The existing Runner Plan differs from the Task's approved procedure",
        )


def _prepare_delegated(target, task_id, caller, *, allow_plan_publication=False,
                       expected: DelegatedRunnerBasis | None = None):
    with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
        authority = read_review_target_authority_basis(connection, target.project, task_id)
    if authority.ownership is None:
        raise _service_error("delegated_runner_unavailable", "The Task has no active execution owner")
    owner = authority.ownership
    task_ownership.require_completion_owner(owner, caller)
    next_generation = next_review_target_generation(authority.task)
    contract_revision = authority.task["current_contract_revision"]
    if expected is not None and (
        target.project.project_id != expected.project_id or owner.execution_id != expected.execution_id
        or owner.generation != expected.execution_generation or contract_revision != expected.contract_revision
        or next_generation != expected.target_generation
    ):
        raise _service_error("target_stale", TARGET_STALE_MESSAGE)
    prepared = _prepare_runner(target, authority, kind="git_snapshot", revision=None)
    pending_plan = None
    with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
        current = read_review_target_authority_basis(connection, target.project, task_id)
        if current != authority:
            raise _service_error("target_stale", TARGET_STALE_MESSAGE)
        if prepared is None:
            if allow_plan_publication:
                pending_plan = _prepare_missing_delegated_plan(connection, target, current)
        else:
            _require_procedure_plan_match(connection, target, current, prepared.plan)
    if pending_plan is not None:
        prepared = _prepare_runner(
            target, authority, kind="git_snapshot", revision=None, prospective_plan=pending_plan.after,
        )
    if prepared is None:
        if expected is not None:
            raise _service_error("target_stale", TARGET_STALE_MESSAGE)
        raise _service_error("delegated_runner_unavailable", "The delegated Runner is unavailable")
    artifact = prepared.target.artifact
    basis = DelegatedRunnerBasis(
        project_id=target.project.project_id, task_id=task_id,
        execution_id=owner.execution_id, execution_generation=owner.generation,
        contract_revision=contract_revision, target_generation=next_generation,
        target_value=artifact.target_value, target_base_revision=artifact.target_base_revision,
        plan_digest=prepared.plan.selected_entry_digest, plan_raw_digest=prepared.plan.plan_raw_digest,
        runner_implementation_digest=prepared.implementation.implementation_digest,
        runner_policy_digest=prepared.runner_policy_digest,
        plan_publication_source_digest=pending_plan.before.raw_digest if pending_plan is not None else None,
    )
    return basis, prepared, pending_plan


def capture_delegated_runner_preflight(target: DatabaseTarget, task_id: str, *, caller: CallerIdentity,
                                       allow_plan_publication: bool = False) -> tuple[DelegatedRunnerBasis, ReviewTargetAuthorityBasis]:
    """Observe the proposed target and its local native authority without recording effects."""
    basis, prepared, _ = _prepare_delegated(target, validate_task_id(task_id), caller,
                                           allow_plan_publication=allow_plan_publication)
    return basis, prepared.authority


def new_delegated_runner_attempt_id() -> str:
    """Reserve this identifier in the caller's journal before dispatching the worker."""
    return _new_runner_id("attempt")


def _require_attempt_id(attempt_id: str) -> None:
    if type(attempt_id) is not str or VERIFICATION_RUNNER_ATTEMPT_ID_PATTERN.fullmatch(attempt_id) is None:
        raise _state_invalid()


def run_delegated_verification(target: DatabaseTarget, basis: DelegatedRunnerBasis, *, caller: CallerIdentity,
                               attempt_id: str, on_admitted: Callable[[str, str], None],
                               cancel_signal: RunnerCancelSignal | None = None,
                               require_admission: Callable[[], DelegatedAdmission | None] | None = None,
                               defer_reconciliation: bool = False,
                               claim_admission: Callable[[], None] | None = None,
                               deployment_matches: Callable[[Path, RunnerImplementationIdentity], bool] | None = None,
                               ) -> _ReviewTargetRouteResult:
    """Run once for this exact next generation. A committed T1 cannot be re-entered."""
    _require_attempt_id(attempt_id)
    if (not callable(on_admitted) or type(basis) is not DelegatedRunnerBasis
            or deployment_matches is not None and not callable(deployment_matches)):
        raise _state_invalid()
    if cancel_signal is not None:
        if type(cancel_signal) is not RunnerCancelSignal:
            raise _state_invalid()
        if cancel_signal.requested():
            raise _service_error("delegated_runner_unavailable", "The delegated worker is stopping")
    current, prepared, pending_plan = _prepare_delegated(
        target, validate_task_id(basis.task_id), caller, expected=basis,
        allow_plan_publication=basis.plan_publication_source_digest is not None,
    )
    if current != basis:
        raise _service_error("target_stale", TARGET_STALE_MESSAGE)
    result = _execute_prepared_runner(target, prepared, caller, "git_snapshot", None, cancel_requested=lambda: False,
                                      attempt_id=attempt_id, on_admitted=on_admitted, shutdown_signal=cancel_signal,
                                      require_admission=require_admission, pending_plan=pending_plan,
                                      claim_admission=claim_admission, deployment_matches=deployment_matches)
    if defer_reconciliation:
        # The worker reads the committed graph after maintenance, at its publication boundary.
        return result
    # T2 may audit a completed attempt whose Task ownership changed while running.
    # Only the exact current delegated execution may advance to Packet preparation.
    try:
        observed = inspect_delegated_verification(target, basis, caller=caller, attempt_id=attempt_id)
    except VerificationRunnerGitUnavailable:
        return _routed_review_target(result, verification_route="blocked", blocking_code="runner_state_invalid")
    if observed.status == "passed":
        return result
    if observed.status == "not_launched":
        return _routed_review_target(result, verification_route="receipt_required")
    return _routed_review_target(result, verification_route="blocked",
                                 blocking_code=observed.reason or "runner_state_invalid")


def inspect_delegated_verification(target: DatabaseTarget, basis: DelegatedRunnerBasis, *, caller: CallerIdentity,
                                   attempt_id: str, completion_revision: str | None = None) -> DelegatedRunnerObservation:
    """Reconcile a reserved attempt from its exact graph. Inspection never restarts it."""
    _require_attempt_id(attempt_id)
    # A Task edit during the physical reads can change only the Packet content.
    # Take one fresh observation before assigning any reason to the original attempt.
    for _ in range(2):
        observation = _inspect_delegated_attempt(target, basis, caller, attempt_id, completion_revision)
        if observation is not None:
            return observation
    return DelegatedRunnerObservation("unknown", "runner_state_invalid")


def _inspect_delegated_attempt(target, basis, caller, attempt_id, completion_revision):
    from .review_wait_runtime.review_wait_repository import review_read

    stale = DelegatedRunnerObservation("stale", "target_stale")
    if target.project.project_id != basis.project_id:
        return stale
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=basis.task_id)) as connection:
        task = read_internal_task(connection, basis.project_id, basis.task_id)
        if task is None:
            return stale
        owner = task_ownership.capture_basis(connection, project_id=basis.project_id, task_id=basis.task_id)
        if (owner is None or owner.execution_id != basis.execution_id or owner.generation != basis.execution_generation
                or owner.state not in {"owned", "completion_only"} or caller.require() not in
                (owner.owner_session_id, owner.completion_session_id) or task["current_contract_revision"] != basis.contract_revision):
            return stale
        if task["review_target_generation"] == basis.target_generation - 1:
            return DelegatedRunnerObservation("not_admitted")
        if (task["review_target_generation"] != basis.target_generation or task["review_target_kind"] != "git_snapshot"
                or task["review_target_value"] != basis.target_value or task["review_target_base_revision"] != basis.target_base_revision
                or task["review_target_runner_basis_version"] != 2):
            return stale
        graph = read_current_verification_runner_gate_snapshot(connection, project_id=basis.project_id, task_id=basis.task_id)
    resolution = graph["resolution"]
    if (not graph["basis_matches"] or graph["attempt"].verification_runner_attempt_id != attempt_id
            or resolution.selected_entry_digest != basis.plan_digest or resolution.plan_raw_digest != basis.plan_raw_digest
            or resolution.runner_implementation_digest != basis.runner_implementation_digest
            or resolution.runner_policy_digest != basis.runner_policy_digest):
        return stale
    if graph["state"] != "terminal":
        status = "cleanup_only" if graph["state"] == "restart_cleaned" else "pending"
        return DelegatedRunnerObservation(status, "runner_state_invalid")
    selected = select_current_verification_runner_basis(
        target, task=task, require_observed_git=True, completion_revision=completion_revision)
    if selected is None:
        return None
    if selected.storage_token != tuple(graph["storage_token"]) or selected.mode == "stale":
        return stale
    # Git inspection can span a change of owner or of the Task that supplies
    # the preparation binding, even when the Runner graph still reports PASS.
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=basis.task_id)) as connection:
        current = read_internal_task(connection, basis.project_id, basis.task_id)
        if owner != task_ownership.capture_basis(connection, project_id=basis.project_id, task_id=basis.task_id):
            return stale
        if current != task:
            return None
    if selected.mode == "runner_observation":
        return DelegatedRunnerObservation("passed", preparation_binding=review_packet_binding(
            row_to_show_task(task), basis.contract_revision), runner_selection=selected)
    if selected.mode == "m21_fallback":
        return DelegatedRunnerObservation("not_launched", graph["observation"].reason)
    return DelegatedRunnerObservation("failed", graph["observation"].reason or "verification_receipt_blocking")


__all__ = [
    "VerificationRunnerServiceError",
    "set_review_target_with_optional_runner",
]
