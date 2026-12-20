"""Runner service boundary for the isolated procedure-based execution path."""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
import sqlite3
from typing import Callable

from . import task_ownership
from .runner_execution_choice import (
    RIGHT_DENIED, ExecutionChoice, ExecutionRightDenied, Operation, Timeout,
    execution_guidance, execution_obstruction, git_unavailable, recheck_execution, select_execution,
)
from .setup_runner_choice import RunnerChoice
from .storage import connect_initialized_readonly
from .verification_runner_process import RunnerCancelSignal, RunnerProcessError, _bind_deployment_launch_guard
from .verification_runner_repository import read_execution_snapshot


@dataclass(frozen=True)
class ExecutionAdmission:
    """Operations supplied by the request owner, never reconstructed from a Plan.

    require_right validates the owner's exact operation (including conflicts,
    authentication, publication and replay) under the Task fence. Each write
    uses the caller's transaction. The signal belongs to this one execution.
    """

    automatic: bool
    require_right: Callable[[sqlite3.Connection, str], bool]
    link_attempt: Callable
    resolve_attempt: Callable
    deployment_matches: Callable
    cancel_signal: RunnerCancelSignal = field(default_factory=RunnerCancelSignal)
    published_commit: str | None = None
    review: Operation | None = None
    completion: Operation | None = None

    def require(self, connection, phase, *, choice=None):
        if (type(self.automatic) is not bool or self.cancel_signal.requested()
                or self.require_right(connection, phase) is not True or self.cancel_signal.requested()):
            raise ExecutionRightDenied(choice=choice)


def select_for_capture(snapshot, target, kind, revision, admission):
    published = kind == "git_commit" and revision is not None and revision == admission.published_commit
    return select_execution(
        snapshot, repo=target.project.canonical_repo,
        skill_root=target.skill_root, target_kind=kind, automatic=admission.automatic, published=published,
    )


def _confirmed_refusal(exc: BaseException) -> bool:
    """Only a completed check can turn an authorization failure into a verdict."""
    if isinstance(exc, ExecutionRightDenied):
        # Cancellation and an explicit denial need no grant. A failed grant
        # read has a choice with no observation, distinct from an observed OFF.
        return exc.choice is None or exc.choice.grant is not None
    if isinstance(exc, RunnerProcessError):
        # A pending deployment is known. An unreadable marker is not.
        return exc.__cause__ is None and exc.code in ("runtime_unavailable", "process_boundary_unproved")
    return getattr(exc, "code", None) in ("target_stale", "object_drift") and not git_unavailable(exc)


@dataclass
class ExecutionFacts:
    """Observed facts for the request owner, independent of terminal durability."""

    attempt_id: str
    launch: str = "unknown"
    stopped: bool | None = None
    cleanup: str = "unconfirmed"
    terminal_saved: bool | None = None
    timeout: Timeout | None = None
    # The last effective permission is for display only. Never change the captured choice.
    grant: RunnerChoice | None = None
    obstruction: Operation | None = None
    process_reason: str | None = None
    authorization_interrupted: bool = False
    creation_interrupted: bool = False
    step_released: bool = False

    def refuse(self, exc=None):
        """Keep the first public service reason distinct from the native outcome."""
        if isinstance(exc, ExecutionRightDenied) and exc.choice is not None:
            self.grant = exc.choice.grant
        # A failed read cannot establish a definite denial. Retire the native
        # step as usual, but do not use a later successful read to settle it.
        if exc is not None and not _confirmed_refusal(exc):
            self.authorization_interrupted = True
        if exc is not None and not isinstance(exc, Exception):
            self.obstruction = self.obstruction or Operation(
                "unavailable", "controller_interrupted", "inspect_verification",
            )
        elif self.obstruction is None and (exc is None or self.launch != "launched" or not self.process_reason):
            # A later storage failure cannot erase an observed step failure.
            self.obstruction = RIGHT_DENIED if exc is None else execution_obstruction(exc)

    def observe(self, result, step_count):
        # The adapter must retire a possible child conservatively. That alone
        # does not establish creation. A definite refusal still proves no launch.
        self.launch = ("unknown" if self.creation_interrupted and result.launch_state == "launched"
                       else result.launch_state)
        self.stopped = True if result.process_zero else None
        # Retirement can replace the aggregate reason with process_cleanup_failed.
        # The validated step still describes the earlier failure.
        self.process_reason = next((step.reason for step in result.steps if step.reason), result.reason)
        if self.process_reason == "timeout":
            completed = tuple(step.ordinal for step in result.steps if step.outcome == "pass")
            stopped = tuple(step.ordinal for step in result.steps if step.launch_state == "launched"
                            and step.outcome == "timeout")
            self.timeout = Timeout(completed, stopped if self.stopped else None,
                                   tuple(range(len(result.steps) + 1, step_count + 1)), self.cleanup)

    def confirm_cleanup(self):
        self.cleanup = "complete"
        if self.timeout is not None:
            self.timeout = replace(self.timeout, cleanup=self.cleanup)

    def guidance(self, choice: ExecutionChoice, admission, *, route=None):
        choice = replace(choice, grant=self.grant)
        if self.timeout:
            return execution_guidance(choice, timeout=self.timeout)
        if self.obstruction:
            if route == "runner_pass":
                return execution_guidance(choice, verification=Operation("available"), review=self.obstruction)
            verification = self.obstruction
        elif route == "runner_pass":
            verification = Operation("available")
        elif route == "receipt_required" and not choice.automatic:
            verification = Operation("unavailable", "manual_receipt_required", "record_manual_verification")
        else:
            verification = Operation(
                "unavailable", self.process_reason or "verification_unconfirmed", "inspect_verification",
            )
        if self.cleanup != "complete" and (self.obstruction is None or self.process_reason or self.stopped):
            verification = replace(verification, next_action="reconcile_cleanup")
        return execution_guidance(choice, verification=verification,
                                  review=admission.review, completion=admission.completion)


def require_current_attempt(target, intent, owner, *, terminal=False):
    """Compare the captured attempt before each child and before automatic handoff."""
    from .review_wait_runtime.review_wait_repository import review_read

    key = dict(project_id=intent.resolution.project_id, task_id=intent.resolution.task_id)
    repo, package = Path(target.project.canonical_repo), Path(target.skill_root)
    with review_read(connect_initialized_readonly(target, operation_local=True)) as db:
        current, validated = read_execution_snapshot(db, **key)
        if (current["state"] != ("terminal" if terminal else "pending") or not current["basis_matches"]
                or current["resolution"] != intent.resolution or current["attempt"] != intent.attempt
                or task_ownership.capture_basis(db, **key) != owner):
            raise RunnerProcessError("process_boundary_unproved")
        recheck_execution(db, intent.choice, repo=repo, skill_root=package, validated=validated)
        intent.admission.require(db, "result" if terminal else "launch", choice=intent.choice)
        return current["observation"]


def confirm_execution_inputs(confirm_inputs, cancel_signal: RunnerCancelSignal) -> None:
    """Final input checks can overlap withdrawal. Keep both checks inside the caller's fence."""
    if cancel_signal.requested():
        raise ExecutionRightDenied()
    confirm_inputs()
    if cancel_signal.requested():
        raise ExecutionRightDenied()


def run_authorized_steps(request, target, prepared, intent, creation_fence, facts: ExecutionFacts):
    """The service advances one step at a time. Native code never evaluates a business gate."""
    from .verification_runner_process import iter_process_request

    with closing(iter_process_request(request)) as steps:
        expected = 1
        try:
            ordinal = next(steps)
            while True:
                if ordinal != expected or ordinal > len(request.steps):
                    raise RunnerProcessError("process_boundary_unproved")
                expected += 1
                with ExitStack() as fence:
                    try:
                        confirm_inputs = fence.enter_context(creation_fence())
                        require_current_attempt(target, intent, prepared.authority.ownership)
                    except BaseException as exc:
                        # Refuse before native setup. Let the adapter account for
                        # earlier steps without turning refusal into a setup failure.
                        facts.refuse(exc)
                        fence.close()
                        steps.send(False)
                        raise RunnerProcessError("process_boundary_unproved")

                    permitted = True

                    @contextmanager
                    def create_only():
                        nonlocal permitted
                        if not permitted:
                            raise RunnerProcessError("process_boundary_unproved")
                        permitted = False
                        try:
                            try:
                                confirm_execution_inputs(confirm_inputs, request.cancel_signal)
                            except BaseException as exc:
                                facts.refuse(exc)
                                if not isinstance(exc, Exception):
                                    raise
                                raise RunnerProcessError("process_boundary_unproved") from exc
                            try:
                                yield
                            except BaseException:
                                # A later step implies an earlier confirmed launch.
                                facts.creation_interrupted = ordinal == 1
                                raise
                        finally:
                            fence.close()

                    with _bind_deployment_launch_guard(create_only):
                        # Resuming an authorized ordinal permits native resource
                        # allocation. Later offers never restore prelaunch safety.
                        facts.step_released = True
                        ordinal = next(steps)
        except StopIteration as done:
            return done.value
