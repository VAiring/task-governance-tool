"""Read historical native effects for delegated successor admission."""

import json

from . import review_session_repository
from .delegated_runner_history import original_generations
from .review_answer_repository import historical_registration_candidates, read_registration
from .review_continuation_repository import has_target_continuation, read_continuations
from .review_finalization_subject import subject_reference
from .schema_integrated_subject import MIGRATED_GIT_CAPTURE
from .verification_runner_repository import read_generation_manifest, read_verification_runner_generation_locked


def terminal_manifest(connection, offer, outcome, *, retain_entries=False):
    basis = offer.basis
    graph = read_verification_runner_generation_locked(
        connection, project_id=basis.project_id, task_id=basis.task_id, target_generation=basis.target_generation)
    if graph is None or graph["state"] != "terminal":
        return None
    resolution, observation, cleanup = graph["resolution"], graph["observation"], graph["cleanup_event"]
    if (graph["attempt"].verification_runner_attempt_id != offer.attempt_id
            or observation.verification_runner_attempt_id != offer.attempt_id
            or cleanup.verification_runner_attempt_id != offer.attempt_id
            or cleanup.terminal_observation_id != observation.verification_runner_observation_id
            or (observation.route, observation.launch_state, observation.outcome) != ("runner", "launched", outcome)
            or (resolution.contract_revision, resolution.target_kind, resolution.target_value,
                resolution.target_base_revision, resolution.selected_entry_digest, resolution.plan_raw_digest,
                resolution.runner_implementation_digest, resolution.runner_policy_digest) !=
               (basis.contract_revision, "git_snapshot", basis.target_value, basis.target_base_revision,
                basis.plan_digest, basis.plan_raw_digest, basis.runner_implementation_digest, basis.runner_policy_digest)):
        return None
    manifest = read_generation_manifest(connection, basis.project_id, basis.task_id, basis.target_generation,
                                        retain_entries=retain_entries)
    if manifest is None or manifest.row["artifact_manifest_id"] != resolution.artifact_manifest_id:
        return None
    reference = manifest.row["integrated_subject_reference"]
    if offer.commit_message is None:
        matches = reference in (None, MIGRATED_GIT_CAPTURE)
    else:
        matches = reference == subject_reference(offer.handoff_basis(), offer.commit_message)
    return manifest if matches else None


def effect_generations(connection, basis, first, last):
    """Find captures and completion cycles independently of registration discovery."""
    native = original_generations(connection, basis.project_id, basis.task_id, first, last)
    rows = connection.execute("""
        SELECT review_target_generation FROM task_completion_cycles WHERE project_id=:project AND task_id=:task
        AND review_target_generation BETWEEN :first AND :last""",
        {"project": basis.project_id, "task": basis.task_id, "first": first, "last": last})
    return frozenset(native).union(row[0] for row in rows)


def has_legacy_receipt_without_reference(connection, project_id, task_id, generation):
    """Identify the evidence shape that could predate native capture and References."""
    key = {"project": project_id, "task": task_id, "generation": generation}
    return bool(connection.execute("""
        SELECT EXISTS (SELECT 1 FROM verification_receipts WHERE project_id=:project AND task_id=:task
                       AND target_generation=:generation AND verification_subject_basis_version=0)
           AND NOT EXISTS (SELECT 1 FROM evidence_references WHERE project_id=:project AND task_id=:task
                           AND target_generation=:generation)
        """, key).fetchone()[0])


def historical_operation_parents(connection, basis, parent_id):
    """Select prior owners with an actual execution of this Task."""
    earlier_owners = connection.execute("""
        SELECT DISTINCT owner.actor_session_id
          FROM task_owner_transitions AS owner
          JOIN task_executions AS execution ON execution.project_id=owner.project_id
           AND execution.task_id=owner.task_id AND execution.execution_id=owner.execution_id
         WHERE owner.project_id=? AND owner.task_id=? AND owner.generation<?
           AND owner.state IN ('owned','completion_only') AND owner.actor_session_id<>?
    """, (basis.project_id, basis.task_id, basis.execution_generation, parent_id))
    return frozenset(row[0] for row in earlier_owners)


def preworker_wait_owners(connection, basis):
    """Read the Task's exact historical execution and ownership generations."""
    rows = connection.execute("""
        SELECT DISTINCT owner.actor_session_id, owner.execution_id, owner.generation
          FROM task_owner_transitions AS owner
          JOIN task_executions AS execution ON execution.project_id=owner.project_id
           AND execution.task_id=owner.task_id AND execution.execution_id=owner.execution_id
         WHERE owner.project_id=? AND owner.task_id=? AND owner.generation<=?
           AND owner.state IN ('owned','completion_only')
    """, (basis.project_id, basis.task_id, basis.execution_generation))
    owners = {}
    for parent, execution, generation in rows:
        owners.setdefault(parent, []).append((execution, generation))
    return owners


def continuation_facts(connection, basis, generations):
    """Read validated history only when a relevant native continuation exists."""
    project_id, task_id = basis.project_id, basis.task_id
    present = {generation for generation in generations if has_target_continuation(
        connection, project_id=project_id, task_id=task_id, target_generation=generation)}
    if not present:
        return {}
    grouped = {generation: [] for generation in present}
    for row in read_continuations(connection, project_id=project_id, task_id=task_id):
        generation = row.basis["target_generation"]
        if generation in grouped:
            grouped[generation].append(row)
    return {generation: tuple(rounds) for generation, rounds in grouped.items()}


def settled_receipts(connection, basis):
    """Return the exact own Review Receipt set, or None on another native effect."""
    key = (basis.project_id, basis.task_id, basis.target_generation)
    conflict = connection.execute("""
        SELECT 1 FROM verification_receipts WHERE project_id=? AND task_id=? AND target_generation=?
        UNION ALL SELECT 1 FROM task_completion_cycles
            WHERE project_id=? AND task_id=? AND review_target_generation=?
        UNION ALL SELECT 1 FROM review_continuations WHERE project_id=? AND task_id=?
            AND target_generation=? AND state IN ('preparing','prepared') LIMIT 1""", key * 3).fetchone()
    if conflict:
        return None
    return generation_receipts(connection, *key)


def generation_receipts(connection, project_id, task_id, generation):
    return {row[0] for row in connection.execute(
        "SELECT review_receipt_id FROM review_receipts WHERE project_id=? AND task_id=? AND target_generation=?",
        (project_id, task_id, generation))}


def receipt_inventory(connection, basis, first, last):
    """Read every native Receipt, including registrations with no dispatch or source row."""
    receipts = {}
    for generation, receipt_id in connection.execute("""
        SELECT target_generation, review_receipt_id FROM review_receipts
        WHERE project_id=? AND task_id=? AND target_generation BETWEEN ? AND ?
        """, (basis.project_id, basis.task_id, first, last)):
        receipts.setdefault(generation, set()).add(receipt_id)
    return receipts


def repair_finding_ids(connection, basis, receipt_ids):
    """Discover blocking-severity Findings reported by the exact initial batch."""
    return tuple(row[0] for row in connection.execute("""
        SELECT finding.review_finding_id FROM review_findings AS finding
        JOIN review_receipts AS receipt ON receipt.review_receipt_id=finding.review_receipt_id
        WHERE receipt.project_id=? AND receipt.task_id=? AND receipt.target_generation=?
          AND receipt.review_receipt_id IN (SELECT value FROM json_each(?))
          AND finding.severity IN ('medium','high')
        ORDER BY finding.review_finding_id""", (basis["project_id"], basis["task_id"], basis["target_generation"],
                                                 json.dumps(receipt_ids, separators=(",", ":")))))


def matching_original_receipts(connection, execution_id, receipt_ids, originals):
    """Return one exact native Receipt per original, with no extra or missing source."""
    if not receipt_ids or len(receipt_ids) != len(originals):
        return None
    bindings = review_session_repository.read_bindings(connection, receipt_ids=receipt_ids)
    if (set(bindings) != receipt_ids or any((item.execution_id, item.binding_source) != (execution_id, "handoff")
                                           for item in bindings.values())):
        return None
    actual = {(item.session_id, item.original_result_digest): receipt_id for receipt_id, item in bindings.items()}
    return actual if actual.keys() == set(originals) else None


def registrations_match(connection, basis, receipt_ids, *, selectors=None):
    """Read exact batches selected by the caller's own native snapshot."""
    if selectors is None:
        generation = basis.target_generation
        inventory = historical_registration_candidates(connection, basis.task_id, generation, generation)
        if inventory.problem is not None:
            return False
        _, selectors = inventory.select(connection, basis.task_id, generation)
    for preparation, digest in selectors:
        registered = read_registration(connection, project_id=basis.project_id, task_id=basis.task_id,
                                       preparation_id=preparation, submission_digest=digest)
        if (registered["status"] != "recorded" or not registered["entries"] or
                any(item["receipt_id"] not in receipt_ids for item in registered["entries"])):
            return False
    return True
