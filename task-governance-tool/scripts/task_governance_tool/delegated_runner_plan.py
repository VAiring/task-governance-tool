"""Prepare and publish a missing Task entry for the authenticated auto route."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from task_governance_tool.verification_procedure import ApprovedVerificationProcedure
from task_governance_tool.verification_runner_plan import (
    VerificationRunnerPlanBasis,
    VerificationRunnerPlanError,
    VerificationRunnerPlanSource,
    decode_verification_runner_plan,
)
from task_governance_tool.verification_runner_plan_authoring import append_approved_task_entry
from task_governance_tool.verification_runner_plan_publisher import (
    RunnerPlanAuthoringSource,
    capture_runner_plan_authoring_source,
    publish_verification_runner_plan,
)


@dataclass(frozen=True)
class PendingDelegatedPlan:
    before: RunnerPlanAuthoringSource
    after: VerificationRunnerPlanSource

    def publish(self, repo: Path, package: Path, *, publication_guard=nullcontext) -> None:
        publish_verification_runner_plan(repo, package, self.before, self.after.raw_blob,
                                         publication_guard=publication_guard)


def prepare_missing_plan(
    repo: Path, package: Path, basis: VerificationRunnerPlanBasis,
    approved: ApprovedVerificationProcedure | None,
) -> PendingDelegatedPlan | None:
    """Read only. Extend an enabled Plan only when the Task has no entry."""
    before = capture_runner_plan_authoring_source(repo, package)
    if before.raw_blob is None:
        return None
    plan = decode_verification_runner_plan(before.raw_blob)
    if not plan.trusted_local or any(entry.task_id == basis.task_id for entry in plan.entries):
        return None
    if approved is None:
        raise VerificationRunnerPlanError(
            code="verification_procedure_required",
            message="The Task has neither a matching Runner Plan nor an approved verification procedure",
        )
    raw = append_approved_task_entry(plan, basis=basis, draft=approved.draft)
    return PendingDelegatedPlan(before, VerificationRunnerPlanSource(raw, "sha256:" + sha256(raw).hexdigest()))
