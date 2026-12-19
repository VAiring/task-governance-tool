"""Runner service boundary for the isolated procedure-based execution path."""

from __future__ import annotations

from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
import sqlite3
from typing import Callable

from . import task_ownership
from .review_effect_scope import task_effect
from .runner_execution_choice import ExecutionChoice, Operation, Timeout, execution_guidance, select_execution
from .setup_runner_choice import read_runner_choice
from .storage import connect_initialized_readonly
from .task_values import validation_error
from .verification_runner_plan_publisher import runner_plan_mutation_lock
from .verification_runner_process import RunnerCancelSignal, RunnerProcessError, _bind_deployment_launch_guard
from .verification_runner_repository import read_current_verification_runner_gate_snapshot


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

    def require(self, connection, phase):
        if (type(self.automatic) is not bool or self.cancel_signal.requested()
                or self.require_right(connection, phase) is not True):
            raise validation_error("target_stale", "Runner authorization is no longer current")


def select_for_capture(db, target, authority, kind, revision, admission):
    admission.require(db, "reservation")
    published = kind == "git_commit" and revision is not None and revision == admission.published_commit
    return select_execution(
        db, target.project.project_id, authority.task["task_id"], repo=target.project.canonical_repo,
        skill_root=target.skill_root, target_kind=kind, automatic=admission.automatic, published=published,
    )


@dataclass
class ExecutionFacts:
    """Observed facts for the request owner, independent of terminal durability."""

    attempt_id: str
    launch: str = "unknown"
    stopped: bool | None = None
    cleanup: str = "unconfirmed"
    terminal_saved: bool | None = None
    timeout: Timeout | None = None

    def observe(self, result, step_count):
        self.launch = result.launch_state
        self.stopped = True if result.process_zero else None
        if result.outcome == "timeout" or any(step.outcome == "timeout" for step in result.steps):
            completed = tuple(step.ordinal for step in result.steps if step.outcome == "pass")
            stopped = tuple(step.ordinal for step in result.steps if step.launch_state == "launched"
                            and step.outcome == "timeout")
            self.timeout = Timeout(completed, stopped if self.stopped else None,
                                   tuple(range(len(result.steps) + 1, step_count + 1)), self.cleanup)

    def guidance(self, choice: ExecutionChoice, admission, *, route=None, reason=None):
        if self.timeout:
            return execution_guidance(choice, timeout=replace(self.timeout, cleanup=self.cleanup))
        if route == "runner_pass":
            verification = Operation("available")
        elif route == "receipt_required" and not choice.automatic:
            verification = Operation("unavailable", "manual_receipt_required", "record_manual_verification")
        else:
            action = "reconcile_cleanup" if self.cleanup != "complete" else "inspect_verification"
            verification = Operation("unavailable", reason or "verification_unconfirmed", action)
        return execution_guidance(choice, verification=verification,
                                  review=admission.review, completion=admission.completion)


def require_current_attempt(target, intent, owner, *, terminal=False):
    """Compare the captured attempt before each child and before automatic handoff."""
    from .runner_execution_choice import recheck_execution
    from .review_wait_runtime.review_wait_repository import review_read

    key = dict(project_id=intent.resolution.project_id, task_id=intent.resolution.task_id)
    repo, package = Path(target.project.canonical_repo), Path(target.skill_root)
    if read_runner_choice(repo, package) != intent.choice.grant:
        raise RunnerProcessError("process_boundary_unproved")
    with review_read(connect_initialized_readonly(target, operation_local=True)) as db:
        current = read_current_verification_runner_gate_snapshot(db, **key)
        if (current["state"] != ("terminal" if terminal else "pending") or not current["basis_matches"]
                or current["resolution"] != intent.resolution or current["attempt"] != intent.attempt
                or task_ownership.capture_basis(db, **key) != owner):
            raise RunnerProcessError("process_boundary_unproved")
        recheck_execution(db, intent.choice, repo=repo, skill_root=package)
        intent.admission.require(db, "result" if terminal else "launch")
        return current["observation"]


def run_authorized_steps(request, target, prepared, intent, verify_material):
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
                    permitted = False
                    try:
                        fence.enter_context(runner_plan_mutation_lock(
                            Path(target.project.canonical_repo), Path(target.skill_root)))
                        fence.enter_context(task_effect(target, intent.resolution.task_id))
                        verify_material()
                        require_current_attempt(target, intent, prepared.authority.ownership)
                        permitted = True
                    except Exception:
                        # Let the native step close any resources and account for
                        # earlier launches. Refusal is never a manual exception.
                        fence.close()

                    @contextmanager
                    def create_only():
                        nonlocal permitted
                        if not permitted or request.cancel_signal.requested():
                            raise RunnerProcessError("process_boundary_unproved")
                        permitted = False
                        try:
                            yield
                        finally:
                            fence.close()

                    with _bind_deployment_launch_guard(create_only):
                        ordinal = next(steps)
        except StopIteration as done:
            return done.value
