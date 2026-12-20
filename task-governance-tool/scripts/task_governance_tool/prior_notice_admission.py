"""Reconcile earlier effects before reserving or admitting a changed delegated target."""

from contextlib import closing
from dataclasses import dataclass, replace
from hashlib import sha256
import re

from . import prior_notice_answers as answers
from . import prior_notice_repository as native
from . import review_handoff_transport as files
from .artifact_manifest import (
    ArtifactManifestError, build_artifact_entries, matches_staged_change_at_base, observe_staged_git_manifest,
)
from .completion_history_repository import completion_predates_execution_links, read_completion_cycle_for_target
from .delegated_registration_history import observe_manual_registrations, observe_original_registrations, read_manual_legacy_initial
from .delegated_runner_history import observe_original_runner, read_bound_verification_packet
from .delegated_verification_repository import DelegationRepository, PENDING_REVIEW_RESULTS
from .git_snapshot import GitSnapshotError, GitSnapshotMismatch, staged_material_matches_earlier
from .review_answer_repository import historical_registration_candidates, historical_registration_receipts
from .review_continuation import RetirementProof, basis_digest, selection_digest
from .review_continuation_repository import has_target_continuation
from .review_finalization_repository import (FinalizationRecord, FinalizationRepository,
    completed_mismatch_actors, prior_reviewer_blocker, read_registration_origins, registered_originals_in)
from .review_handoff_originals import (LegacyInitialOriginals, observe_continued_originals, observe_legacy_initial_originals,
    observe_collected_initial_originals, observe_initial_result_presence, read_original, read_original_batch)
from .review_preparation_repository import PreparationRecord, PreparationRepository
from .review_repository import review_receipt_matches_tier
from .review_results import REVIEW_RESULTS_INPUT_LIMIT, ReviewResultInputError
from .review_session_repository import read_binding_targets
from .review_wait_runtime.continuation_cleanup_repository import observe_closed_occurrence, observe_retained_cleanup
from .review_wait_runtime.review_wait_controller import WaitBinding
from .review_wait_runtime.continuation_transition_repository import TransitionRepository
from .review_wait_runtime.review_wait_direct_repository import marker_exists
from .review_wait_runtime.review_wait_repository import RepositoryError, is_repository_contention
from .review_wait_runtime.request_repository import HistoricalRequestProof, RequestRepository
from .state_paths import path_lexically_exists
from .storage import connect_initialized_readonly
from .verification_runner_repository import (native_capture_generations, original_binding_exists,
                                             read_generation_manifest, runner_history_snapshot)


HISTORICAL_ADMISSION_ACTIONS = {
    "historical_runner_record_missing": (
        "Older Runner records are missing, so the original attempt and its cleanup cannot be confirmed."
    ),
    "legacy_batch_attribution_unproven": (
        "Individual review registrations remain recorded, but the surviving records cannot establish the original batch."
    ),
}
MANUAL_COMPLETION_ACTION = (
    "Use the existing manual completion procedure when current-target verification, the required independent reviews, "
    "completion authority and matching typed completion evidence are in place."
)
RECONCILE_PRIOR_ACTION = "Reconcile the original operation and its retained effects before trying admission again."


def is_failure_notice(state):
    return (state.reason == "verification_failed" or
            state.can_recover_unissued_handoff() and not state.offer.auto_finalize)


def _is_repair_notice(state):
    return (bool(state.notice_repair_receipt_ids)
            or state.finalization_outcome in ("review_changes_requested", "review_finding_unresolved"))


def _notice_delivery_unsettled(state):
    return (state.phase != "received" and state.transport not in ("accepted", "rejected")
            and (state.fence is not None or state.reason == "review_answer_attention"))


def is_settled_offer(state):
    offer = state.offer
    return (not state.has_running_reviews()
            and (state.phase == "received" or state.transport == "rejected"
                 or state.phase == "answers_ready" and not offer.auto_finalize
                 or state.phase == "ready" and offer.worker_review is None))


def _artifact_exists(path):
    if not files.handoff_directory_exists(path.parent):
        return False
    variants = tuple(path.with_name(path.name + suffix) for suffix in ("", "-journal", "-wal", "-shm"))
    for item in variants:
        files.record_handoff_entry(item)
    return any(path_lexically_exists(item) for item in variants)


def _read_finalization_history(path):
    try:
        return FinalizationRepository(path).read_with_rounds(observation=True)
    except RepositoryError as exc:
        if is_repository_contention(exc):
            files.fail("database_busy")
        if exc.code in ("binding_mismatch", "state_unreadable"):
            files.fail("review_target_mismatch")
        raise


def _publication_path_reserved(repo, offer):
    """Observe the exact publication directory without accepting symlink ancestry."""
    return files.handoff_directory_exists(files.relative_path(repo, offer.directory))


def _initial_publication(repo, connection, state, record):
    """A missing locator cannot turn a retained publication into an unused offer."""
    offer = state.offer
    basis = offer.basis
    paths = tuple(f"{offer.directory}/review-{index}.json" for index in range(1, offer.reviewers + 1))
    if record.packet_path != f"{offer.directory}/packet.json" or record.result_paths != paths:
        files.fail("review_target_mismatch")
    manifest = native.terminal_manifest(connection, offer, "pass")
    if (manifest is None or record.basis["artifact_manifest_id"] != manifest.row["artifact_manifest_id"]
            or not original_binding_exists(connection, record.basis)):
        files.fail("review_target_mismatch")
    raw = files.read_bounded(files.relative_path(repo, record.packet_path), files.PACKET_LIMIT)
    packet = files.decode_packet(raw, expected_task_id=basis.task_id)
    if (sha256(raw).hexdigest() != record.packet_digest
            or packet["contract"]["revision"] != basis.contract_revision
            or packet["review_target"] != {name: record.basis["target_" + name]
                                            for name in ("kind", "value", "generation", "base_revision")}
            or packet.get("review_session_context") != {"version": 1, "project_id": basis.project_id,
                                                         "execution_id": basis.execution_id}
            or packet.get("verification_evidence", {}).get("source_kind") != "runner_observation"):
        files.fail("review_target_mismatch")
    return manifest


def _untouched_offer(paths, state):
    offer = state.offer
    basis = offer.basis
    generation = basis.target_generation
    key = (offer.parent_id, basis.task_id, generation)
    return not any(_artifact_exists(path) for path in (
                paths.review_preparation_store(*key), paths.review_finalization_store(*key),
                paths.delegated_review_recovery_store(*key), paths.review_continuation_store(*key)))


def _preparation_matches_offer(preparation, offer, finalization, first):
    return (preparation is not None and preparation.route == "integrated"
            and preparation.finalization_store == finalization.name
            and preparation.basis.get("artifact_manifest_id") == first.basis.get("artifact_manifest_id")
            and (preparation.packet_path, preparation.packet_digest, preparation.result_paths) ==
                (first.packet_path, first.packet_digest, first.result_paths)
            and preparation.basis.get("parent_session_id") == offer.parent_id
            and all(preparation.basis.get(key) == value for key, value in offer.handoff_basis().items()
                    if key != "parent_thread_id"))


def _completion_matches_publication(record, completion):
    if completion is None or record.commit != "succeeded" or record.published_commit is None:
        return False
    cycle, execution_id, _ = completion
    basis = record.basis
    return (execution_id == basis["execution_id"] and _matches_completed_target(cycle, basis["contract_revision"], basis)
            and (cycle.completion_evidence_kind, cycle.completion_evidence_revision)
                == ("git_commit", record.published_commit))


def _finalization_effects_settled(current, completion=None):
    if current.commit == "dispatching":
        return False
    if current.commit != "succeeded":
        return current.completion != "dispatching"
    return current.completion == "succeeded" or _completion_matches_publication(current, completion)


def _require_published_completion(repo, current):
    from .completion import CompletionEvidenceError
    from .review_finalization_git import FinalizationGitError, GitSnapshotError, require_historical_publication

    branch = files.observe_historical_ref(repo, current.branch)
    try:
        require_historical_publication(repo, revision=current.published_commit,
            base=current.basis["target_base_revision"], fingerprint=current.basis["target_value"],
            expected_branch=branch)
    except (CompletionEvidenceError, FinalizationGitError, GitSnapshotError) as exc:
        files.fail(exc.code)


def _native_completion(connection, project_id, task_id, generation, *, allow_unlinked_history=False):
    """Read the typed completion proof and retain the execution requirement for delegated effects."""
    found = read_completion_cycle_for_target(connection, project_id=project_id, task_id=task_id,
                                             target_generation=generation)
    return _native_completion_proof(connection, found, allow_unlinked_history=allow_unlinked_history)


def _legacy_completion_audit(found):
    return (found is not None and found[1] is None
            and (found[0].origin, found[0].completeness) == ("legacy_current_done", "partial"))


def _native_completion_proof(connection, found, *, allow_unlinked_history):
    if _legacy_completion_audit(found):
        return None
    if found is not None:
        cycle, execution_id, _ = found
        if (cycle.origin, cycle.completeness) != ("native_done", "complete"):
            files.fail("review_target_mismatch")
        if execution_id is None and not (allow_unlinked_history and completion_predates_execution_links(connection, cycle)):
            files.fail("review_target_mismatch")
    return found


def _matches_completed_target(cycle, contract_revision, target):
    return (cycle.contract_revision == contract_revision
            and all(getattr(cycle, "review_target_" + key) == target["target_" + key]
                    for key in ("kind", "value", "base_revision", "generation")))


@dataclass(frozen=True)
class RecordedCompletion:
    record: FinalizationRecord

    def core_facts(self, connection):
        basis = self.record.basis
        found = _native_completion(connection, basis["project_id"], basis["task_id"], basis["target_generation"])
        if not _completion_matches_publication(self.record, found):
            files.fail("review_target_mismatch")
        return found


def _worker_effects_settled(repo, scope, connection, progress, *, first_turns=(), supplements=(), completed=False):
    offer = progress.offer
    if offer.worker_review is None or progress.preparation_id is None:
        return True
    if not original_binding_exists(connection, offer.handoff_basis()):
        return False
    from .delegated_review_history import observe_original_review_slots

    observed = observe_original_review_slots(repo, scope, progress, first_turns=first_turns, supplements=supplements)
    if not completed and progress.can_launch_reviews() and observed.state == "observed" and (
            any(slot.launch_phase in ("launch_missing", "issued", "thread_started") for slot in observed.slots)
            or offer.auto_finalize and all(slot.original == "matched" for slot in observed.slots)):
        files.fail("reconciliation_required")
    if observed.state != "observed" or len(observed.slots) != offer.reviewers:
        return False
    unsettled = [slot for slot in observed.slots if not (slot.settled_answer or (
        slot.launch_phase in ("launch_missing", "issued", "thread_started", "refused")
        and slot.publication == "none" and slot.original == "absent"
        and slot.worker_result not in PENDING_REVIEW_RESULTS
        and slot.worker_result not in ("launch_unknown", "binding_mismatch")))]
    if unsettled and all(slot.assignment is not None and slot.first_turn == "in_progress"
                         and slot.original in ("absent", "matched")
                         and slot.worker_result != "binding_mismatch" for slot in unsettled):
        files.fail("reconciliation_required")
    return not unsettled


_UNREAD_RECOVERY = object()


def _read_recovery(paths, state):
    offer = state.offer
    key = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
    path = paths.delegated_review_recovery_store(*key)
    return DelegationRepository(path).read() if _artifact_exists(path) else None


def _settled_offer_followup(repo, scope, connection, state, continuations, effects, wait_history=((), ()), *,
                            retained=None, first_turns=(), inventory=None, completion=None, recovered=_UNREAD_RECOVERY,
                            notice_superseded=False, registration_receipts=None):
    paths = scope.paths
    offer = state.offer
    key = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
    transition = paths.review_continuation_store(*key)
    finalization = paths.review_finalization_store(*key)
    preparation_path = paths.review_preparation_store(*key)
    if recovered is _UNREAD_RECOVERY:
        recovered = _read_recovery(paths, state)
    if recovered is not None and not state.can_recover_automatic_review():
        return False
    progress = state if recovered is None else recovered
    if completion is None and not notice_superseded and _notice_delivery_unsettled(progress):
        files.fail("reconciliation_required")
    if not _artifact_exists(finalization):
        effects.append(answers.observe(repo, scope, key, None, retained=retained))
        effects.append(RecordedManualInitial(offer.handoff_basis(), None, None, (), frozenset()))
        return (recovered is None and state.preparation_id is None
                and not path_lexically_exists(finalization.with_name(finalization.name + ".lock"))
                and not _artifact_exists(preparation_path)
                and not path_lexically_exists(preparation_path.with_name(preparation_path.name + ".lock"))
                and not (state.failed_during_publication and _publication_path_reserved(repo, offer))
                and _settled_continuations(repo, scope, transition, None, (), continuations, wait_history) is not None)
    current, rounds = _read_finalization_history(finalization)
    first = rounds[0]
    if (any(first.basis.get(key) != value for key, value in offer.handoff_basis().items())
            or first.branch != offer.branch or first.commit_message != offer.commit_message):
        return False
    preparation = None
    published = progress.preparation_id is not None or state.failed_during_publication
    manifest = _initial_publication(repo, connection, state, first) if published else None
    missing_preparation = not _artifact_exists(preparation_path)
    if recovered is not None or len(rounds) > 1 or not missing_preparation:
        preparation = PreparationRepository(preparation_path).read_current()
        if (not _preparation_matches_offer(preparation, offer, finalization, first)
                or preparation.worker_attempt_id not in (None, offer.attempt_id)
                or progress.preparation_id is not None and preparation.preparation_id != progress.preparation_id):
            return False
        if recovered is not None and (preparation.worker_attempt_id != offer.attempt_id
                or not DelegationRepository.matches_recovered_progress(state, recovered, preparation.preparation_id)):
            return False
        if (progress.preparation_id is None and preparation.worker_attempt_id is not None
                and _artifact_exists(paths.worker_review_launch_store(*key, preparation.preparation_id))):
            return False
    elif progress.preparation_id is not None:
        if offer.worker_review is not None:
            return False
        preparation = answers.read_retained_initial_root(
            paths, key, progress.preparation_id, first, manifest, retained=retained)
        if preparation is None:
            return False
    transitions = _settled_continuations(repo, scope, transition, preparation, rounds, continuations, wait_history)
    if transitions is None:
        return False
    published_commit = current.commit == "succeeded"
    if recovered is not None and not is_settled_offer(recovered):
        if not (recovered.reason == "review_answer_attention" or _is_repair_notice(recovered)
                or published_commit and completion is not None):
            return False
    settlement = answers.observe(repo, scope, key, preparation, transitions, continuations, rounds, retained=retained)
    if not (_finalization_effects_settled(current, completion)
            and _worker_effects_settled(repo, scope, connection, progress, first_turns=first_turns,
                                        supplements=settlement.supplements, completed=completion is not None)):
        return False
    if published_commit:
        _require_published_completion(repo, current)
        effects.append(RecordedCompletion(current))
    settlement_index, source_receipts = len(effects), []
    registered, _ = _recorded_registrations(repo, scope, connection, preparation, rounds, continuations, settlement, effects,
                                           transitions=transitions, source_receipts=source_receipts, inventory=inventory,
                                           registration_receipts=registration_receipts)
    effects.insert(settlement_index, settlement.with_source_receipts(source_receipts))
    if published and missing_preparation and preparation is None:
        return all((first.packet_path, path) in registered or not answers.original_present(repo, path)
                   for path in first.result_paths)
    return True


def _authenticated_manual_followup(capture, preparation):
    # The Runner reader has authenticated this supplied manual Preparation
    # independently of origin and lifecycle. Ordinary or unbound Runner origin
    # does not erase its manual review; the registration reader settles that
    # separate responsibility without upgrading the origin observation.
    return (preparation is not None and preparation.route == "manual"
            and capture.state in {"settled", "manual_capture"})


def _settled_independent_capture(connection, candidate, generation, state, *, repo=None, preparation=None,
                                 finalization=None, selectors=(), read_packet=None):
    basis = state.offer.basis if state is not None else replace(candidate.basis, target_generation=generation)
    standalone = state is None and preparation is None and finalization is None
    history = read_completion_cycle_for_target(connection, project_id=basis.project_id, task_id=basis.task_id,
                                               target_generation=basis.target_generation)
    completion = _native_completion_proof(connection, history, allow_unlinked_history=standalone)
    completed_manual_capture = False
    unlinked_manual_completion = False
    if completion is not None:
        cycle, execution, _ = completion
        manifest = read_generation_manifest(connection, basis.project_id, basis.task_id, basis.target_generation)
        owner = execution
        if finalization is not None:
            owner = finalization.basis["execution_id"]
        elif state is not None:
            owner = basis.execution_id
        completed_manual_capture = cycle.verification_basis_kind != "runner_observation"
        unlinked_manual_completion = execution is None and completed_manual_capture
        if (execution != owner or manifest is None and not unlinked_manual_completion
                or manifest is not None and not _matches_completed_target(cycle, manifest.contract_revision, manifest.row)):
            files.fail("review_target_mismatch")
    original = observe_original_runner(connection, basis.project_id, basis.task_id, basis.target_generation,
                                       progress=state, repo=repo, preparation=preparation, finalization=finalization,
                                       read_packet=read_packet, completed_manual_capture=completed_manual_capture)
    if original.reason == "cleanup_pending":
        files.fail("reconciliation_required")
    if original.reason == "historical_runner_record_missing":
        files.fail(original.reason)
    if completion is not None and completion[1] is None:
        if (not unlinked_manual_completion or original.state not in ("absent", "manual_capture") or selectors
                or has_target_continuation(connection, project_id=basis.project_id, task_id=basis.task_id,
                                           target_generation=generation)
                or not original_binding_exists(connection, candidate.handoff_basis())):
            files.fail("review_target_mismatch")
        # The typed historical cycle proves the completion; current ownership was checked separately.
        return original, completion
    if (original.state == "absent" and standalone and completion is None and not selectors
            and not has_target_continuation(connection, project_id=basis.project_id, task_id=basis.task_id,
                                            target_generation=generation)
            and (_legacy_completion_audit(history)
                 or native.has_legacy_receipt_without_reference(connection, basis.project_id, basis.task_id, generation))):
        # The outer inventory still checks other registrations and operational residue.
        return original, None
    if (original.state not in ("settled", "manual_capture")
            or original.origin_evidence not in ("unbound_runner_graph", "ordinary_capture", "bound_preparation")
            or state is not None and original.attempt_id == state.offer.attempt_id
            or state is None and finalization is None and not original_binding_exists(connection, candidate.handoff_basis())):
        files.fail("review_target_mismatch")
    if finalization is None and not _authenticated_manual_followup(original, preparation):
        if selectors or has_target_continuation(connection, project_id=basis.project_id, task_id=basis.task_id,
                                                target_generation=basis.target_generation):
            files.fail("review_target_mismatch")
        if (completion is None and original.origin_evidence == "unbound_runner_graph"
                and native.settled_receipts(connection, basis) is None):
            files.fail("review_target_mismatch")
    if (original.reason == "native_unstarted_capture" and standalone and completion is None
            and not selectors):
        from .verification_receipt_repository import has_generation_verification_receipt
        if not has_generation_verification_receipt(connection, basis.project_id, basis.task_id, generation):
            # This unissued capture has no Runner, review, continuation, manual
            # verification or completion effect. Promoting it to the first
            # verification of the same material is not an independent re-review.
            return replace(original, state="not_admitted"), None
    return original, completion


def _require_native_git_publication(repo, completion, *, branch=None):
    cycle = completion[0]
    if cycle.completion_evidence_kind != "git_commit":
        return  # The native cycle reader already validated the non-Git evidence and target.

    from .completion import CompletionEvidenceError, resolve_git_commit
    from .git_snapshot import GitSnapshotError, verify_git_snapshot_commit
    from .review_finalization_git import FinalizationGitError, require_historical_publication

    revision = cycle.completion_evidence_revision
    try:
        if branch is not None:
            require_historical_publication(repo, revision=revision, base=cycle.review_target_base_revision,
                fingerprint=cycle.review_target_value, expected_branch=files.observe_historical_ref(repo, branch))
        elif cycle.review_target_kind == "git_snapshot":
            verify_git_snapshot_commit(repo, revision, expected_base_revision=cycle.review_target_base_revision,
                                      expected_fingerprint=cycle.review_target_value)
        elif resolve_git_commit(repo, revision) != cycle.review_target_value:
            files.fail("review_target_mismatch")
    except (CompletionEvidenceError, FinalizationGitError, GitSnapshotError) as exc:
        files.fail(exc.code)


def _offer_completion(connection, state):
    basis = state.offer.handoff_basis()
    completion = _native_completion(connection, basis["project_id"], basis["task_id"], basis["target_generation"])
    if completion is not None:
        cycle, execution, _ = completion
        if execution != basis["execution_id"] or not _matches_completed_target(cycle, basis["contract_revision"], basis):
            files.fail("review_target_mismatch")
    return completion


def _settled_original_runner(connection, state):
    basis = state.offer.basis
    observation = observe_original_runner(connection, basis.project_id, basis.task_id,
                                          basis.target_generation, progress=state)
    if observation.reason == "cleanup_pending":
        files.fail("reconciliation_required")
    if observation.state not in ("settled", "not_admitted"):
        files.fail("review_target_mismatch")
    return observation


@dataclass(frozen=True)
class RecordedRepairNotice:
    record: FinalizationRecord
    receipt_ids: tuple[str, ...]

    def core_facts(self, connection):
        from .reviews import read_finding_effect_basis

        basis = self.record.basis
        receipts = historical_registration_receipts(connection, basis["project_id"], basis["task_id"],
                                                      self.receipt_ids)
        if receipts.keys() != set(self.receipt_ids):
            files.fail("review_target_mismatch")
        selectors = native.repair_finding_ids(connection, basis, self.receipt_ids)
        findings = tuple(read_finding_effect_basis(connection, basis["project_id"], finding) for finding in selectors)
        if (not any(receipt.verdict == "changes_requested" for receipt in receipts.values())
                and not findings):
            files.fail("review_target_mismatch")
        return receipts, findings


def _require_repair_notice(state, candidate, operations, effects, *, completed=False):
    if state is None or state.phase == "received" or state.transport == "rejected":
        return
    if completed:
        return  # A settled completion has its own Git and native proof.
    if not _is_repair_notice(state):
        return
    proof = state.notice_repair_receipt_ids
    _, history = operations
    _notice_matches(state, candidate)
    if history is None:
        files.fail("review_target_mismatch")
    current, rounds = history
    initial = rounds[0]
    if current.commit != "not_started" or current.completion != "not_started" or current.candidate is not None:
        files.fail("review_target_mismatch")
    # Find the exact initial registration alongside the independently checked
    # latest round. The original notice never supplies a continuation's verdict.
    registered = next((effect for effect in effects
                       if isinstance(effect, RecordedRegistration) and effect.record == initial), None)
    if (registered is None or len(registered.receipt_ids) != state.offer.reviewers
            or proof not in (None, registered.receipt_ids)):
        files.fail("review_target_mismatch")
    effects.append(RecordedRepairNotice(initial, registered.receipt_ids))


def _retained_request_settled(scope, preparation, transition, row, wait_history):
    """Prove the exact old round and its effects in the Task-wide request journal."""
    from .review_handoff_continuation import _digest

    if transition.wait_basis_digest != _digest(preparation.basis):
        return False
    parent, task = (preparation.basis[key] for key in ("parent_session_id", "task_id"))
    attempts, rounds = wait_history
    saved = next((item for item in rounds if item.continuation_id == transition.continuation_id), None)
    if (saved is None or replace(saved, phase="prepared") != replace(transition, phase="prepared")
            or transition.phase == "published" and saved.phase != "published"
            or transition.expected_attempt > len(attempts)):
        return False
    sequence = transition.expected_attempt
    previous = attempts[sequence - 1] if sequence else None
    historical = None
    if previous is not None and previous.basis_digest != transition.wait_basis_digest:
        # The issued round retains the exact cross-basis predecessor and its stop witness.
        historical = HistoricalRequestProof(sequence, transition.expected_request_digest,
            transition.old_automation_id, previous.basis_digest, transition.wait_basis_digest,
            transition.worker_stop_identity)
    cleanup = observe_retained_cleanup(scope.paths, parent, task, transition, sequence, previous, historical=historical)
    if cleanup.state != "settled" or cleanup.worker_stop_identity != transition.worker_stop_identity:
        return False
    actors = {choice.session_id for choice in row.selected}
    return all({actor for actor, _ in occurrence.reviewers} == actors
               for occurrence in attempts if occurrence.continuation_id == transition.continuation_id)


def _settled_continuations(repo, scope, path, preparation, rounds, continuations, wait_history):
    revised = rounds[1:]
    if not _artifact_exists(path):
        return () if not revised and not continuations else None
    transitions = TransitionRepository(path).read()
    manual = preparation is not None and preparation.route == "manual" and not rounds
    if (preparation is None or not transitions or not manual and len(transitions) != len(revised)
            or len(transitions) != len(continuations)):
        return
    from .review_handoff_continuation import _read_packet

    for index, (transition, row) in enumerate(zip(transitions, continuations, strict=True)):
        if (transition.phase not in ("prepared", "published") or row.state not in ("registered", "superseded")
                or row.route != preparation.route
                or row.basis != preparation.basis or row.preparation_id != preparation.preparation_id
                or (transition.preparation_id, transition.continuation_id, transition.continuation_sequence) !=
                   (row.preparation_id, row.continuation_id, row.sequence)
                or transition.basis_digest != basis_digest(row.basis)
                or transition.selection_digest != selection_digest(row.selected)):
            return
        if not manual:
            record = revised[index]
            if ((record.preparation_id, record.continuation_id, record.continuation_sequence) !=
                    (row.preparation_id, row.continuation_id, row.sequence)
                    or record.active_sessions != tuple(choice.session_id for choice in row.selected)
                    or (transition.packet_path, transition.packet_digest, transition.result_paths) !=
                    (record.packet_path, record.packet_digest, record.result_paths)):
                return
        if row.state == "superseded":
            if (transition.phase != "published" or index + 1 == len(continuations)
                    or continuations[index + 1].predecessor_id != row.continuation_id):
                return
            successor = transitions[index + 1]
            proof = RetirementProof(row.continuation_id, transition.basis_digest,
                                    successor.expected_request_digest, successor.worker_stop_identity)
            if row.retirement_digest != proof.digest():
                return
        if not _retained_request_settled(scope, preparation, transition, row, wait_history):
            return
        _read_packet(repo, preparation, row, transition)
    return transitions


@dataclass(frozen=True)
class RecordedReviewerHistory:
    basis: dict
    rounds: tuple
    continuations: tuple

    def read(self, connection):
        from .reviews import read_historical_review_gate

        current = self.rounds[-1]
        expected = current.basis
        manifest = read_generation_manifest(connection, expected["project_id"], expected["task_id"],
                                            expected["target_generation"])
        if (not original_binding_exists(connection, expected) or manifest is None
                or manifest.contract_revision != expected["contract_revision"]
                or any(self.basis[key] != manifest.row[key] for key in
                       ("artifact_manifest_id", "authority_snapshot_id", "acceptance_criterion_id",
                        "verification_criterion_id"))):
            files.fail("review_target_mismatch")
        gate, view = read_historical_review_gate(connection, self.basis)
        heads = view.effective.heads
        observed = completed_mismatch_actors(current)
        if (not gate["satisfied"]
                or current.reviewer_blocker and (not observed or not observed <= {head.session_id for head in heads})
                or prior_reviewer_blocker(self.rounds, current, basis=self.basis,
                                          heads=heads, continuations=self.continuations)):
            files.fail("review_target_mismatch")
        return gate, heads


@dataclass(frozen=True)
class RecordedRegistration:
    record: FinalizationRecord
    receipt_ids: tuple
    batch: answers.RecordedBatch | None = None
    reviewer_history: RecordedReviewerHistory | None = None
    retained_ids: tuple = ()

    def core_facts(self, connection):
        receipts = registered_originals_in(connection, self.record, self.receipt_ids)
        if receipts != self.receipt_ids or not receipts or len(set(receipts)) != len(receipts):
            files.fail("review_target_mismatch")
        retained = set(self.retained_ids)
        if retained & set(receipts):
            files.fail("review_target_mismatch")
        selected = set(receipts) | retained
        bindings = read_binding_targets(connection, selected)
        expected = self.record.basis
        fields = ("project_id", "task_id", "contract_revision", "target_kind",
                  "target_value", "target_base_revision", "target_generation")
        if (len(bindings) != len(selected) or any(
                any(getattr(target, field) != expected[field] for field in fields)
                or (binding.execution_id, binding.binding_source) != (expected["execution_id"], "handoff")
                for _, target, binding in bindings)):
            files.fail("review_target_mismatch")
        batch = self.batch.read(connection) if self.batch is not None else None
        qualified = self.reviewer_history.read(connection) if self.reviewer_history is not None else None
        return receipts, bindings, batch, qualified


@dataclass(frozen=True)
class RecordedManualInitial:
    basis: dict
    preparation: PreparationRecord | None
    originals: LegacyInitialOriginals | None
    continuations: tuple
    explained_ids: frozenset
    proven_retained_ids: frozenset = frozenset()

    def core_facts(self, connection, *, inventory=None):
        facts = read_manual_legacy_initial(connection, self.basis, self.preparation, self.originals,
            self.continuations, self.explained_ids, self.proven_retained_ids,
            on_unproven=lambda: files.fail("legacy_batch_attribution_unproven"), inventory=inventory)
        if facts is None:
            files.fail("review_target_mismatch")
        return facts


@dataclass(frozen=True)
class RecordedManualReview:
    preparation: PreparationRecord
    transitions: tuple
    initial: LegacyInitialOriginals | None
    collected_initial: object
    continued: dict
    collections: dict
    replacements: dict
    initial_presence: object

    def core_facts(self, connection, *, inventory=None):
        basis = self.preparation.basis
        observed = observe_manual_registrations(connection, basis["project_id"], basis["task_id"],
            basis["target_generation"], inventory=inventory, preparation=self.preparation,
            request_rounds=self.transitions, legacy_initial=self.initial, collected_initial=self.collected_initial,
            continued_originals=self.continued, collections=self.collections, replacement_sources=self.replacements,
            initial_presence=self.initial_presence)
        if observed.state == "unavailable":
            files.fail("handoff_state_unavailable")
        if observed.reason == "legacy_batch_attribution_unproven":
            files.fail(observed.reason)
        if observed.state != "recorded":
            files.fail("review_target_mismatch")
        return observed


def _find_legacy_approval(connection, basis, candidates, reviewer, identity):
    fields = ("project_id", "task_id", "contract_revision", "target_kind", "target_value",
              "target_base_revision", "target_generation")
    matching = tuple(receipt_id for receipt_id, target, binding in read_binding_targets(connection, candidates)
        if (binding.session_id, binding.original_result_digest) == identity
        and binding.execution_id == basis["execution_id"]
        and all(getattr(target, field) == basis[field] for field in fields))
    if not matching:
        files.fail("review_target_mismatch")
    receipts = historical_registration_receipts(connection, basis["project_id"], basis["task_id"], matching)
    approved = tuple((receipt_id, receipt) for receipt_id, receipt in receipts.items()
                     if receipt.approves_legacy_original(reviewer, identity))
    if len(approved) != 1:
        files.fail("review_target_mismatch")
    return approved[0]


@dataclass(frozen=True)
class RecordedLegacyApproval:
    basis: dict
    receipt_id: str
    reviewer: str
    identity: tuple[str, str]

    def core_facts(self, connection):
        return _find_legacy_approval(connection, self.basis, {self.receipt_id}, self.reviewer, self.identity)


def _approval_locations(repo, issued, preparation, paths):
    if issued.continuation_id is None:
        observed = observe_legacy_initial_originals(repo, issued)
        if observed.state != "observed":
            files.fail("review_target_mismatch")
        identities = {path: (actor, digest) for path, actor, digest in observed.originals}
        return {path: (identities[path], reviewer) for path, reviewer in observed.required_approvals if path in paths}
    observed = observe_continued_originals(repo, issued, preparation=preparation)
    return {path: (item.identity, item.required_approval)
            for path, item in zip(observed.result_paths, observed.originals, strict=True)
            if path in paths and item.state == "observed" and item.required_approval is not None}


def _read_original_inventory(repo, scope, preparation, locations, *, connection, record, receipts, issued, effects,
                             exact_receipts=False):
    observed = {}
    for packet in dict.fromkeys(packet for packet, _ in locations):
        paths = [path for location, path in locations if location == packet]
        admitted = (scope, preparation) if preparation is not None else None
        try:
            batch = read_original_batch(repo, packet, paths, preparation=admitted, current=False, historical=True)
        except ReviewResultInputError as error:
            if error.field != "--user-approved-reviewer" or packet not in issued or not receipts:
                raise
            required = _approval_locations(repo, issued[packet], admitted, paths)
            if not required:
                raise
            # A lost acknowledgement must identify the actual original batch,
            # even if a later round used the same actor and original bytes.
            candidates = (set(registered_originals_in(connection, record, receipts))
                          if record.registration == "dispatching" and not exact_receipts else receipts)
            for path in paths:
                approval = required.get(path)
                approvals = () if approval is None else (approval[1],)
                if approval is not None:
                    identity, reviewer = approval
                    receipt_id, _ = _find_legacy_approval(connection, record.basis, candidates, reviewer, identity)
                original = read_original(repo, packet, path, approvals=approvals,
                                         preparation=admitted, current=False, historical=True)
                if approval is not None:
                    if _original_identities((original,)) != (identity,):
                        files.fail("review_target_mismatch")
                    effects.append(RecordedLegacyApproval(record.basis, receipt_id, reviewer, identity))
                observed[packet, path] = original
        else:
            observed.update(((packet, path), original) for path, original in zip(paths, batch, strict=True))
    return tuple(observed[location] for location in locations)


def _original_identities(originals):
    return tuple((source.bound.binding.session_id, source.bound.binding.original_result_digest) for source in originals)


def _original_locations(record):
    return record.original_locations or tuple((record.packet_path, path) for path in record.result_paths)


@dataclass(frozen=True)
class RecordedRetainedOrigins:
    receipt_ids: frozenset

    def core_facts(self, connection):
        selected = read_registration_origins(connection, self.receipt_ids)
        if selected.keys() != self.receipt_ids:
            files.fail("review_target_mismatch")
        return selected


def _retained_original(repo, scope, connection, preparation, placed, issued, settlement,
                       receipt_id, binding, observed, effects):
    if (placed is None or placed.packet_path not in issued
            or (binding.execution_id, binding.binding_source) != (placed.basis["execution_id"], "handoff")):
        files.fail("review_target_mismatch")
    locations = tuple((placed.packet_path, path) for path in placed.result_paths
                      if (placed.packet_path, path) not in settlement.retired)
    if observed is not None:
        originals = (observed,) if (observed.packet_path, observed.result_path) in locations else ()
    else:
        matching = tuple((packet, path) for packet, path in locations if answers.original_present(repo, path)
                         and sha256(files.read_bounded(files.checked_path(repo, path), REVIEW_RESULTS_INPUT_LIMIT)).hexdigest()
                         == binding.original_result_digest)
        originals = _read_original_inventory(repo, scope, preparation, matching, connection=connection,
                                             record=placed, receipts={receipt_id}, issued=issued, effects=effects,
                                             exact_receipts=True)
    matches = [item for item in originals if item.bound.binding == binding]
    if len(matches) != 1:
        files.fail("review_target_mismatch")
    return matches[0]


def _recorded_registrations(repo, scope, connection, preparation, rounds, continuations, settlement, effects, *,
                            transitions=(), source_receipts=None, inventory=None, registration_receipts=None):
    initial_effect_index = len(effects)
    recorded_locations = set()
    claimed = set()
    issued = {item.packet_path: item for item in (rounds[0], *transitions)}
    history = None
    retained_ids = frozenset(receipt_id for index, record in enumerate(rounds)
                             if record.registration != "not_started" and index not in settlement.replaced_rounds
                             for receipt_id in record.retained_receipt_ids)
    judgments, batches = None, {}
    if settlement.supplements:
        judgments, batches = answers.worker_batches(connection, preparation, rounds, continuations,
                                                    registration_receipts or {})
        retained_ids |= frozenset(rid for _, ids, _ in batches.values() for rid in ids)
    observed = {}
    retained = {}
    if retained_ids:
        if preparation is None:
            files.fail("review_target_mismatch")
        retained_history = RecordedRetainedOrigins(retained_ids)
        origins = retained_history.core_facts(connection)
        bindings = {receipt_id: binding for receipt_id, _, binding in read_binding_targets(connection, set(retained_ids))}
        if bindings.keys() != retained_ids:
            files.fail("review_target_mismatch")
        effects.append(retained_history)
    if any(record.reviewer_blocker for record in rounds):
        current = rounds[-1]
        if (preparation is None or current.registration not in ("dispatching", "succeeded")
                or len(rounds) - 1 in settlement.replaced_rounds
                or current.reviewer_blocker and not completed_mismatch_actors(current)):
            files.fail("review_target_mismatch")
        variant = files.read_bounded(files.relative_path(repo, current.packet_path), files.PACKET_LIMIT)
        packet = files.decode_packet(variant, expected_task_id=current.basis["task_id"])
        if (sha256(variant).hexdigest() != current.packet_digest
                or packet["task"]["review_tier"] != preparation.basis["review_tier"]):
            files.fail("review_target_mismatch")
        history = RecordedReviewerHistory(preparation.basis, rounds, continuations)
    for index, record in enumerate(rounds):
        worker_batch = batches.get(record.continuation_id)
        if index in settlement.replaced_rounds or record.registration == "not_started" and worker_batch is None:
            continue
        locations, prior_ids, found = worker_batch or (_original_locations(record), record.retained_receipt_ids, None)
        basis = record.basis
        receipt_ids, batch = record.receipt_ids, None
        candidates = (native.generation_receipts(connection, basis["project_id"], basis["task_id"], basis["target_generation"])
                      - claimed if record.registration == "dispatching" else set(receipt_ids))
        originals = _read_original_inventory(repo, scope, preparation, locations, connection=connection, record=record,
                                             receipts=candidates, issued=issued, effects=effects)
        if record.registration == "not_started" and not record.originals:
            # Only the read-side comparison needs these identities. Leave the journal untouched.
            record = replace(record, originals=_original_identities(originals))
        if not record.originals or _original_identities(originals) != record.originals:
            files.fail("review_target_mismatch")
        if record.registration == "dispatching" or worker_batch is not None:
            batch = answers.recorded_dispatch(repo, connection, preparation, record, originals, continuations, settlement,
                                              judgments=judgments, retained_ids=prior_ids, found=found)
            if batch is not None:
                actual = tuple(row["receipt_id"] for row in batch.entries)
                if receipt_ids and receipt_ids != actual:
                    files.fail("review_target_mismatch")
                receipt_ids = actual
            elif worker_batch is not None:
                files.fail("review_target_mismatch")
            else:
                receipt_ids = registered_originals_in(connection, record, candidates)
        if not receipt_ids or claimed.intersection(receipt_ids):
            files.fail("review_target_mismatch")
        if preparation is not None and preparation.worker_attempt_id is not None:
            capture = answers.captured_sources(record.continuation_id, originals, receipt_ids)
            if capture is not None:
                effects.append(capture)
        if prior_ids:
            earlier_rounds = {previous.continuation_id: previous for previous in rounds[:index]}
            for receipt_id in prior_ids:
                if receipt_id not in retained:
                    item = _retained_original(repo, scope, connection, preparation, earlier_rounds.get(origins[receipt_id]),
                                              issued, settlement, receipt_id, bindings[receipt_id],
                                              observed.get(receipt_id), effects)
                    retained[receipt_id] = item
                    if source_receipts is not None:
                        source_receipts.append((item, receipt_id))
            actors = [actor for actor, _ in record.originals]
            actors.extend(bindings[receipt_id].session_id for receipt_id in prior_ids)
            if len(set(actors)) != len(actors) or len(actors) < len(rounds[0].result_paths):
                files.fail("review_target_mismatch")
        if source_receipts is not None:
            source_receipts.extend(zip(originals, receipt_ids, strict=True))
        observed.update(zip(receipt_ids, originals, strict=True))
        claimed.update(receipt_ids)
        recorded_locations.update(locations)
        effects.append(RecordedRegistration(record, receipt_ids, batch, history if index == len(rounds) - 1 else None,
                                            prior_ids))
    first = rounds[0]
    if (first.registration == "not_started" and not first.originals and 0 not in settlement.replaced_rounds
            and (preparation is None or preparation.version == 1)):
        originals = observe_legacy_initial_originals(repo, preparation) if preparation is not None else None
        manual = RecordedManualInitial(first.basis, preparation, originals, continuations, frozenset(claimed), frozenset(retained))
        receipts = manual.core_facts(connection, inventory=inventory)
        if receipts:
            claimed.update(row[0] for row in receipts)
            recorded_locations.update((first.packet_path, path) for path, _, _ in originals.originals)
        effects.insert(initial_effect_index, manual)
    return recorded_locations, claimed


def _parent_registration(repo, scope, state, receipts, connection, manifest_id, preparation_path, finalization_path,
                         continuation_path, continuations, effects, wait_history=((), ()), *,
                         retained=None, inventory=None):
    offer = state.offer
    # Continued rounds retain registration facts; the shared root owns Git and completion.
    current, rounds = _read_finalization_history(finalization_path)
    if current.candidate or current.commit != "not_started" or current.completion != "not_started":
        return False
    first = rounds[0]
    key = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
    if _artifact_exists(preparation_path):
        preparation = PreparationRepository(preparation_path).read_current()
        if (preparation is None or preparation.worker_attempt_id is not None
                or not _preparation_matches_offer(preparation, offer, finalization_path, first)):
            return False
    else:
        if continuations or len(rounds) != 1:
            return False
        manifest = _initial_publication(repo, connection, state, first)
        from .review_handoff_preparation import recovered_preparation_id
        identifier = recovered_preparation_id(offer, first)
        preparation = answers.read_retained_initial_root(
            scope.paths, key, identifier, first, manifest, retained=retained)
    transitions = _settled_continuations(repo, scope, continuation_path, preparation, rounds, continuations, wait_history)
    if first.basis.get("artifact_manifest_id") != manifest_id or transitions is None or not receipts:
        return False
    settlement = answers.observe(repo, scope, key, preparation, transitions, continuations, rounds, retained=retained)
    if not _finalization_effects_settled(current):
        return False
    settlement_index, source_receipts = len(effects), []
    recorded_locations, claimed_ids = _recorded_registrations(
        repo, scope, connection, preparation, rounds, continuations, settlement, effects,
        transitions=transitions, source_receipts=source_receipts, inventory=inventory)
    if not claimed_ids <= receipts:
        return False
    remaining_receipts = receipts - claimed_ids
    issued = {item.packet_path: item for item in (first, *transitions)}
    initial_inventory_registered = (bool(continuations) and continuations[-1].state == "registered"
        and current.registration in ("dispatching", "succeeded")
        and len(current.originals) + len(current.retained_receipt_ids) >= len(first.result_paths))
    unrecorded_locations = {}
    for index, record in enumerate(rounds):
        if (record.basis != first.basis or any(record.basis.get(k) != v for k, v in offer.handoff_basis().items())
                or record.branch != offer.branch or record.commit_message != offer.commit_message
                or record.commit != "not_started" or record.completion != "not_started" or record.candidate):
            return False
        if index in settlement.replaced_rounds:
            continue  # The exact retired dispatch was checked across the original and successor.
        if record.registration != "not_started":
            continue
        locations = _original_locations(record)
        unfilled = continuations[index - 1].state == "superseded" if index else initial_inventory_registered
        if unfilled and not (record.original_locations or record.originals or record.receipt_ids):
            for _, path in locations:
                files.checked_path(repo, path)
            locations = tuple((packet, path) for packet, path in locations if answers.original_present(repo, path))
        locations = tuple(location for location in locations if location not in settlement.retired)
        if not record.originals:
            locations = tuple(location for location in locations if location not in recorded_locations)
        original_receipts = receipts if record.originals else remaining_receipts
        originals = _read_original_inventory(repo, scope, preparation, locations, connection=connection, record=record,
                                             receipts=original_receipts, issued=issued, effects=effects)
        identities = _original_identities(originals)
        if (len(set(identities)) != len(identities) or record.originals and record.originals != identities):
            return False
        unrecorded_locations.update((location, original) for location, original in zip(locations, originals, strict=True)
                                    if location not in recorded_locations)
    if remaining_receipts:
        pending = tuple(unrecorded_locations.values())
        identities = _original_identities(pending)
        unrecorded_originals = set(identities)
        if len(unrecorded_originals) != len(pending):
            return False
        by_original = native.matching_original_receipts(connection, offer.basis.execution_id, remaining_receipts,
                                                      unrecorded_originals)
        if by_original is None:
            return False
        source_receipts.extend((original, by_original[identity]) for original, identity in zip(pending, identities, strict=True))
    elif unrecorded_locations:
        return False
    effects.insert(settlement_index, settlement.with_source_receipts(source_receipts))
    return True


def _notice_matches(state, candidate):
    old = state.offer
    if (state.phase != "sent" or state.transport != "accepted" or state.receipt is not None
            or not state.binding or not state.fence or state.has_running_reviews()
            or old.parent_id != candidate.parent_id or old.project_path_hash != candidate.project_path_hash
            or old.project_binding_generation != candidate.project_binding_generation or old.branch != candidate.branch
            or (old.basis.project_id, old.basis.task_id, old.basis.execution_id, old.basis.execution_generation) !=
               (candidate.basis.project_id, candidate.basis.task_id, candidate.basis.execution_id, candidate.basis.execution_generation)
            or (old.basis.target_value, old.basis.target_base_revision) ==
               (candidate.basis.target_value, candidate.basis.target_base_revision)):
        files.fail("review_target_mismatch")


def _settled_core(connection, state, candidate, selectors):
    old = state.offer
    failed = state.reason == "verification_failed"
    receipts = native.settled_receipts(connection, old.basis)
    if (receipts is None or failed and receipts or not failed and not receipts
            or not native.registrations_match(connection, old.basis, receipts, selectors=selectors)):
        files.fail("review_target_mismatch")
    manifest = native.terminal_manifest(connection, old, "fail" if failed else "pass",
        retain_entries=old.basis.target_base_revision != candidate.basis.target_base_revision)
    if manifest is None:
        files.fail("review_target_mismatch")
    return frozenset(receipts), manifest


def _settled_operational(repo, scope, connection, state, receipts, manifest, continuations, effects, wait_history,
                         retained, inventory):
    old = state.offer
    key = (old.parent_id, old.basis.task_id, old.basis.target_generation)
    preparation = scope.paths.review_preparation_store(*key)
    finalization = scope.paths.review_finalization_store(*key)
    continuation = scope.paths.review_continuation_store(*key)
    if _artifact_exists(scope.paths.delegated_review_recovery_store(*key)):
        return False
    if state.reason == "verification_failed":
        return (not state.failed_during_publication and not state.preparation_id
                and not retained
                and not continuations and not _artifact_exists(continuation)
                and not _artifact_exists(preparation) and not _artifact_exists(finalization))
    manifest_id = manifest.row["artifact_manifest_id"]
    return (_artifact_exists(finalization)
            and _parent_registration(repo, scope, state, receipts, connection, manifest_id, preparation,
                                      finalization, continuation, continuations, effects, wait_history,
                                      retained=retained, inventory=inventory))


def _wait_history(request):
    return request.read_round_history() if _artifact_exists(request.path) else ((), ())


def _preworker_wait_bases(connection, candidate, missing_markers, manifests, owners, *, parent):
    """Reconstruct wait identities only from validated capture and ownership history."""
    if not missing_markers:
        return frozenset()
    from .review_handoff_continuation import _digest

    basis = candidate.basis
    found = set()
    for manifest in manifests:
        row = manifest.row
        capture = {key: row[key] for key in ("target_kind", "target_generation", "target_value",
                                            "target_base_revision", "artifact_manifest_id")}
        capture.update(project_id=basis.project_id, task_id=basis.task_id, contract_revision=manifest.contract_revision,
                       parent_session_id=parent, parent_thread_id=parent)
        for execution, owner_generation in owners:
            identity = {**capture, "execution_id": execution, "ownership_generation": owner_generation,
                        "project_path_hash": candidate.project_path_hash,
                        "project_binding_generation": candidate.project_binding_generation}
            digest = _digest(identity)
            if digest in missing_markers and digest not in found and original_binding_exists(connection, identity):
                found.add(digest)
        if found == missing_markers:
            break
    return frozenset(found)


@dataclass(frozen=True)
class RecordedHistoricalWait:
    binding: WaitBinding

    def core_facts(self, connection):
        original = self.binding
        manifest = read_generation_manifest(connection, original.project_id, original.task_id, original.target_generation)
        if (manifest is None or manifest.contract_revision != original.contract_revision
                or any(manifest.row[field] != getattr(original, field) for field in (
                    "target_kind", "target_value", "target_base_revision", "target_generation", "artifact_manifest_id"))
                or not original_binding_exists(connection, vars(original))):
            files.fail("review_target_mismatch")
        return original


def _read_operations(paths, key):
    preparation_path = paths.review_preparation_store(*key)
    finalization_path = paths.review_finalization_store(*key)
    try:
        preparation = (PreparationRepository(preparation_path).read_current(observation=True)
                       if _artifact_exists(preparation_path) else None)
        history = _read_finalization_history(finalization_path) if _artifact_exists(finalization_path) else None
    except RepositoryError as exc:
        if is_repository_contention(exc):
            files.fail("database_busy")
        if exc.code not in ("binding_mismatch", "state_unreadable"):
            raise
        files.fail("review_target_mismatch")
    return preparation, history


def _independent_followup(repo, scope, con, key, capture, operations, continuations, effects, waits, retained, inventory,
                          *, completion=None):
    preparation, history = operations
    path = scope.paths.review_continuation_store(*key)
    if history is None:
        if _authenticated_manual_followup(capture, preparation):
            if _artifact_exists(scope.paths.delegated_review_recovery_store(*key)):
                return False
            transitions = _settled_continuations(repo, scope, path, preparation, (), continuations, waits)
            if transitions is None:
                return False
            settlement, collections, replacements = answers.observe_manual(
                repo, scope, key, preparation, transitions, retained=retained)
            initial = observe_legacy_initial_originals(repo, preparation) if preparation.version == 1 else None
            collected = observe_collected_initial_originals(repo, scope, preparation) if preparation.version == 2 else None
            continued = {row.continuation_id: observe_continued_originals(repo, row, preparation=(scope, preparation))
                         for row in transitions}
            for output in preparation.result_paths:
                for name in (output, output + ".session.json"):
                    files.record_handoff_entry(files.relative_path(repo, name))
            presence = observe_initial_result_presence(repo, preparation)
            manual = RecordedManualReview(preparation, transitions, initial, collected, continued, collections, replacements,
                                          presence)
            manual.core_facts(con, inventory=inventory)
            effects.extend((settlement, manual))
            return True
        return not (preparation or continuations or _artifact_exists(path) or retained
                    or _artifact_exists(scope.paths.delegated_review_recovery_store(*key)))
    current, rounds = history
    if (capture.origin_evidence != "bound_preparation" or preparation.worker_attempt_id is not None
            or _artifact_exists(scope.paths.delegated_review_recovery_store(*key))
            or not _finalization_effects_settled(current, completion)):
        return False
    transitions = _settled_continuations(repo, scope, path, preparation, rounds, continuations, waits)
    if transitions is None:
        return False
    settlement = answers.observe(repo, scope, key, preparation, transitions, continuations, rounds, retained=retained)
    index, sources = len(effects), []
    _recorded_registrations(repo, scope, con, preparation, rounds, continuations, settlement, effects,
                            transitions=transitions, source_receipts=sources, inventory=inventory)
    effects.insert(index, settlement.with_source_receipts(sources))
    if current.commit == "succeeded":
        _require_published_completion(repo, current)
        effects.append(RecordedCompletion(current))
    return True


def _observe_historical_turns(scope, candidate, used, operations, read_first_turns, recoveries):
    owned = {generation: state for generation, state in used.items()
             if state.offer.parent_id == candidate.parent_id and state.offer.worker_review is not None}
    if read_first_turns is None or not owned:
        return ()
    from .delegated_review_history import read_issued_first_turns

    originals = []
    task = candidate.basis.task_id
    with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as con:
        for generation, state in owned.items():
            offer = state.offer
            if not original_binding_exists(con, offer.handoff_basis()):
                continue
            preparation, _ = operations.get(generation, (None, None))
            if preparation is None or preparation.worker_attempt_id != offer.attempt_id:
                continue
            original = observe_original_runner(con, offer.basis.project_id, task, generation, progress=state)
            if original.state != "settled" or original.attempt_id != offer.attempt_id:
                continue
            manifest = read_generation_manifest(con, offer.basis.project_id, task, generation)
            if manifest.row["artifact_manifest_id"] != preparation.basis["artifact_manifest_id"]:
                files.fail("review_target_mismatch")
            progress = recoveries.get(generation) or state
            if progress is not state and (not state.can_recover_automatic_review()
                    or not DelegationRepository.matches_recovered_progress(state, progress, preparation.preparation_id)):
                files.fail("review_target_mismatch")
            originals.append(progress)
    # Hold no native transaction or operational lease while asking the host.
    assignments = tuple(assignment for progress in originals for assignment in read_issued_first_turns(scope, progress))
    return read_first_turns(assignments) if assignments else ()


def _require_explained_registrations(receipts, effects, facts, settled):
    explained = set(settled)
    for effect, observed in zip(effects, facts, strict=True):
        if isinstance(effect, RecordedRegistration):
            explained.update(observed[0])
            explained.update(effect.retained_ids)
        elif isinstance(effect, RecordedManualInitial):
            explained.update(row[0] for row in observed)
        elif isinstance(effect, RecordedManualReview):
            explained.update(receipt_id for row in observed.rounds for receipt_id in row.receipt_ids)
        elif isinstance(effect, answers.Settlement):
            explained.update(entry["receipt_id"] for entry in observed[0] if entry is not None)
            explained.update(receipt_id for _, rows, _ in observed[1] for receipt_id, _, _ in rows)
    if explained != {receipt_id for ids in receipts.values() for receipt_id in ids}:
        files.fail("review_target_mismatch")


def _settled_standalone_receipts(completion, registrations):
    cycle, _, passes = completion
    receipts, _ = registrations.get(cycle.review_target_generation, ({}, ()))
    selected_or_independent = set(cycle.gate_basis.qualifying_receipt_ids).union(passes)
    target = cycle.review_target_kind, cycle.review_target_value, cycle.review_target_base_revision
    # A closed cycle confirms ordinary individual evidence. It does not prove
    # membership in an issued review batch, even for a selected PASS.
    return {receipt_id for receipt_id, receipt in receipts.items()
            if receipt.target == target and receipt.generation == cycle.review_target_generation
            and receipt.host is None and receipt.collection_basis is None
            and (receipt.binding is None or receipt.binding.binding_source == "direct")
            and (receipt_id in selected_or_independent or (
                receipt.kind != "independent" and receipt.verdict in ("pass", "not_required")
                and review_receipt_matches_tier(cycle.review_tier, receipt.kind, receipt.verdict, receipt.user_approved)))}


_OPERATION_FAMILY = re.compile(r"-([0-9a-f]{64})-[1-9][0-9]{0,18}(?:-|[.])")


def _operation_names_by_parent(paths, task_id, parents, names):
    """Partition the existing name inventory before matching canonical operation paths."""
    families = {paths.review_wait_request_store(parent, task_id).stem.removeprefix("request-"): parent
                for parent in parents}
    selected = {parent: [] for parent in parents}
    for name in names:
        match = _OPERATION_FAMILY.search(name)
        if match and (parent := families.get(match[1])) is not None:
            selected[parent].append(name)
    return selected


def _read_prior_operations(paths, candidate, names, historical_parents):
    task_id, limit = candidate.basis.task_id, candidate.basis.target_generation
    current = candidate.parent_id
    selected = _operation_names_by_parent(paths, task_id, {current, *historical_parents}, names)
    records = {}
    for parent, operation_names in sorted(selected.items()):
        generations, operational, source_paths = paths.delegated_operation_inventory(
            parent, task_id, limit, names=operation_names, include_boundary=True)
        if parent == current:
            key = (parent, task_id, limit)
            if limit in operational or limit in generations and not path_lexically_exists(
                    paths.delegated_verification_store(*key)):
                files.fail("review_target_mismatch")
        offers, related = set(generations), set(operational)
        for generation in sorted(offers | related):
            state = None
            if generation in offers:
                path = paths.delegated_verification_store(parent, task_id, generation)
                if parent == current and generation == limit:
                    own = DelegationRepository(path).read()
                    if own.offer == candidate:
                        # The intake owns this journal and can claim it before T1
                        # when publishing a Plan. It is not historical material.
                        continue
                _artifact_exists(path)
                state = DelegationRepository(path).read()
                basis = state.offer.basis
                if (state.offer.parent_id, basis.project_id, basis.task_id, basis.target_generation) != (
                        parent, candidate.basis.project_id, task_id, generation):
                    files.fail("review_target_mismatch")
            records.setdefault(generation, []).append((parent, state, generation in related,
                                                       source_paths.get(generation, ())))

    states, operations, sources, parents, unused = {}, {}, {}, {}, {}
    for generation, entries in records.items():
        # A never-claimed proposal has its own authority, regardless of
        # whether the subsequent work used the same parent or execution.
        retained, unclaimed = [], []
        for entry in entries:
            _, state, related, _ = entry
            if state is not None and state.phase == "offered" and not related and _untouched_offer(paths, state):
                unclaimed.append(state)
            else:
                retained.append(entry)
        if len(retained) > 1:
            files.fail("review_target_mismatch")
        if unclaimed:
            unused[generation] = tuple(unclaimed)
        if not retained:
            continue
        [(parent, state, related, source_paths)] = retained
        parents[generation] = parent
        if state is not None:
            states[generation] = state
        if related:
            operations[generation] = _read_operations(paths, (parent, task_id, generation))
            sources[generation] = source_paths
    return states, operations, sources, parents, unused


def _is_prior_owner_offer(connection, candidate, offer):
    return (offer.basis.execution_generation < candidate.basis.execution_generation
            and offer.attempt_id != candidate.attempt_id
            and original_binding_exists(connection, offer.handoff_basis()))


def reject_occupied_offer(connection, candidate, predecessor):
    if predecessor.can_publish_preparation() and _is_prior_owner_offer(connection, candidate, predecessor.offer):
        files.fail("reconciliation_required")
    files.fail("review_target_mismatch")


def _require_unclaimed_offer_bindings(connection, candidate, unused, states, original_runners, independent):
    for generation, observations in unused.items():
        original = original_runners.get(generation)
        if original is None and generation in independent:
            original = independent[generation][0]
        attempts = {original.attempt_id} if original is not None else set()
        if generation in states:
            attempts.add(states[generation].offer.attempt_id)
        for state in observations:
            offer = state.offer
            bound = (_is_prior_owner_offer(connection, candidate, offer) if offer.parent_id != candidate.parent_id
                     else original_binding_exists(connection, offer.handoff_basis()))
            if offer.attempt_id in attempts or not bound:
                files.fail("review_target_mismatch")
            attempts.add(offer.attempt_id)


def require_prior_notices(repo, scope, candidate, *, names=None, first_turns=(), read_first_turns=None):
    """Observe the current candidate and every independently discovered earlier effect."""
    paths, b = scope.paths, candidate.basis
    if names is None:
        names = paths.review_wait_names()
    limit = b.target_generation
    with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=b.task_id)) as con:
        historical_parents = native.historical_operation_parents(con, b, candidate.parent_id)
    states, operations, source_paths, operation_parents, unused_offers = _read_prior_operations(
        paths, candidate, names, historical_parents)
    used = {generation: state for generation, state in states.items() if generation < limit and state.phase != "offered"}
    recoveries = {generation: _read_recovery(paths, state) for generation, state in used.items()}
    turns_by_preparation = {}
    for item in tuple(first_turns) + _observe_historical_turns(
            scope, candidate, used, operations, read_first_turns, recoveries):
        turns_by_preparation.setdefault(item.assignment.preparation_id, []).append(item)
    requests, waits, missing_markers = {}, {}, {}
    for parent in sorted({candidate.parent_id, *historical_parents}):
        path = paths.review_wait_request_store(parent, b.task_id)
        if _artifact_exists(path):
            request = RequestRepository(path)
            requests[parent] = request
            waits[parent] = _wait_history(request)
            missing_markers[parent] = {attempt.basis_digest for attempt in waits[parent][0]
                                       if attempt.phase == "closed" and attempt.automation_id is not None
                                       and not marker_exists(paths.review_wait_store(attempt.automation_id))}
    own_placement = (b.project_id, candidate.project_path_hash, candidate.project_binding_generation)
    progress = tuple(recoveries[generation] or used[generation] for generation in sorted(used, reverse=True))
    packets = {}

    def core_facts(con, *, observe_packets=False):
        if native.historical_operation_parents(con, b, candidate.parent_id) != historical_parents:
            files.fail("review_target_mismatch")
        inventory = historical_registration_candidates(con, b.task_id, 1, limit)
        actual_receipts = native.receipt_inventory(con, b, 1, limit)
        seen = (native.effect_generations(con, b, 1, limit) | set(inventory.generations)
                | actual_receipts.keys() | operations.keys())
        if inventory.problem == "unavailable":
            files.fail("handoff_state_unavailable")
        if inventory.problem or limit in seen:
            files.fail("review_target_mismatch")
        predecessor = states.get(limit)
        if predecessor is not None:
            reject_occupied_offer(con, candidate, predecessor)
        completions = {generation: _offer_completion(con, state) for generation, state in used.items()}
        # Only an independently checked later decision can supersede the old
        # notice. The selected failure or repair notice still needs its proof.
        notice = next((state for state in progress
            if (completions[state.offer.basis.target_generation] is not None
                or state.phase == "received" or state.transport in ("accepted", "rejected")
                or is_failure_notice(state) or _is_repair_notice(state))), None)
        for generation, state in used.items():
            if completions[generation] is None and (
                    state.can_publish_preparation() or state.auto_finalizing and state.finalization_outcome is None):
                files.fail("reconciliation_required")
        independent = {}

        def read_packet(preparation):
            key = preparation.basis["target_generation"]
            if observe_packets and key not in packets:
                packets[key] = read_bound_verification_packet(repo, preparation)
            return packets.get(key)

        for generation in sorted(seen - used.keys()):
            prep, history = operations.get(generation, (None, None))
            independent[generation] = _settled_independent_capture(
                con, candidate, generation, states.get(generation), repo=repo, preparation=prep,
                finalization=history[1][0] if history else None,
                selectors=inventory.select(con, b.task_id, generation)[1], read_packet=read_packet)
        if notice is not None and any(completion is not None and generation > notice.offer.basis.target_generation
                                      for generation, (_, completion) in independent.items()):
            # The outer observation still requires publication and effect proof for that completion.
            notice = None
        pending = notice if (notice is not None and is_failure_notice(notice)
                             and notice.phase != "received" and notice.transport != "rejected") else None
        original_runners = {g: _settled_original_runner(con, state) for g, state in used.items()}
        # A generation without an admitted Runner cannot have downstream
        # records, even an intent whose registration has yet to start.
        if any(original_runners[g].state == "not_admitted" for g in seen & original_runners.keys()):
            files.fail("review_target_mismatch")
        _require_unclaimed_offer_bindings(con, candidate, unused_offers, states, original_runners, independent)
        terminal = None
        if pending is not None and completions[pending.offer.basis.target_generation] is None:
            if _notice_delivery_unsettled(pending):
                files.fail("reconciliation_required")
            _notice_matches(pending, candidate)
            terminal = _settled_core(con, pending, candidate,
                inventory.select(con, b.task_id, pending.offer.basis.target_generation)[1])
        continuations = native.continuation_facts(con, b, set(operations) | used.keys())
        captures = native_capture_generations(con, b.project_id, b.task_id, 1, limit - 1) if any(missing_markers.values()) else ()
        manifests = tuple(manifest for generation in captures
                          if (manifest := read_generation_manifest(con, b.project_id, b.task_id, generation)) is not None)
        owners = native.preworker_wait_owners(con, b) if manifests else {}
        preworker_bases = {parent: _preworker_wait_bases(
            con, candidate, missing_markers[parent], manifests, owners.get(parent, ()), parent=parent)
            for parent in waits}
        materials = {}
        # An explicit re-review already binds the exact current staged target to its predecessor.
        # Only a new changed target needs to be different from all relevant earlier changes.
        material_generations = sorted(used.keys() | independent.keys()) if candidate.rereview_of_generation is None else ()
        for generation in material_generations:
            if generation in used:
                old = used[generation].offer.basis
                old_base, old_value = old.target_base_revision, old.target_value
                manifest = None
                if old_base != b.target_base_revision:
                    manifest = read_generation_manifest(con, b.project_id, b.task_id, generation, retain_entries=True)
            else:
                origin, _ = independent[generation]
                if origin.state not in ("settled", "manual_capture"):
                    continue
                manifest = read_generation_manifest(con, b.project_id, b.task_id, generation, retain_entries=True)
                if manifest.row["target_kind"] != "git_snapshot":
                    continue
                old_base, old_value = manifest.row["target_base_revision"], manifest.row["target_value"]
            if (old_base, old_value) == (b.target_base_revision, b.target_value):
                files.fail("review_target_mismatch")
            if old_base != b.target_base_revision:
                materials[generation] = old_base, old_value, manifest.entries if manifest is not None else None
        registrations = {}
        for generation in inventory.generations:
            ids, selectors = inventory.select(con, b.task_id, generation)
            receipts = historical_registration_receipts(con, b.project_id, b.task_id, ids)
            if receipts.keys() != set(ids) or any(receipt.generation != generation for receipt in receipts.values()):
                files.fail("review_target_mismatch")
            generation_basis = replace(b, target_generation=generation)
            if selectors and not native.registrations_match(con, generation_basis, set(ids), selectors=selectors):
                files.fail("review_target_mismatch")
            registrations[generation] = receipts, selectors
        return (independent, terminal, continuations, original_runners, preworker_bases, materials, registrations,
                actual_receipts, completions, notice, pending), inventory

    def effect_facts(con, inventory):
        return tuple(effect.core_facts(con, inventory=inventory) if isinstance(effect, (RecordedManualInitial, RecordedManualReview))
                     else effect.core_facts(con) for effect in effects)

    with (closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=b.task_id)) as con,
          runner_history_snapshot(con, b.project_id, b.task_id, limit - 1)):
        checked, inventory = core_facts(con, observe_packets=True)
        (independent, terminal, continuations, _, preworker_bases, materials, registrations, actual_receipts,
         completions, notice, pending) = checked
        effects = []

        def require_historical_binding(binding):
            if binding.project_id != b.project_id or binding.target_generation >= limit:
                files.fail("review_target_mismatch")
            proof = RecordedHistoricalWait(binding)
            proof.core_facts(con)
            effects.append(proof)

        for parent, history in waits.items():
            if any(observe_closed_occurrence(paths, parent, b.task_id, attempt,
                    expected_placement=own_placement if parent == candidate.parent_id else None,
                    require_historical_binding=require_historical_binding,
                    preworker_bases=preworker_bases[parent]).state != "settled"
                    for attempt in history[0]):
                files.fail("review_target_mismatch")
        settled_receipts = set()
        latest_decision = 0 if notice is None else notice.offer.basis.target_generation
        for generation, (capture, completion) in independent.items():
            parent = operation_parents.get(generation, candidate.parent_id)
            key = (parent, b.task_id, generation)
            retained = source_paths.get(generation, ())
            operation = operations.get(generation, (None, None))
            if not _independent_followup(repo, scope, con, key, capture, operation,
                    continuations.get(generation, ()), effects, waits.get(parent, ((), ())), retained, inventory,
                    completion=completion):
                files.fail("review_target_mismatch")
            if completion is not None:
                _, history = operation
                if history is None or history[0].commit != "succeeded":
                    _require_native_git_publication(repo, completion, branch=history[0].branch if history else None)
                settled_receipts.update(_settled_standalone_receipts(completion, registrations))
                latest_decision = max(latest_decision, generation)
        for generation, state in used.items():
            retained = source_paths.get(generation, ())
            rounds = continuations.get(generation, ())
            completion = completions[generation]
            wait_history = waits.get(state.offer.parent_id, ((), ()))
            if completion is not None:
                _, history = operations.get(generation, (None, None))
                # An integrated completion is checked with the finalization record below.
                if history is None or history[0].commit != "succeeded":
                    _require_native_git_publication(repo, completion, branch=state.offer.branch)
                settled_receipts.update(_settled_standalone_receipts(completion, registrations))
            if state is pending and terminal is not None:
                receipts, manifest = terminal
                settled = _settled_operational(
                    repo, scope, con, state, receipts, manifest, rounds, effects, wait_history, retained, inventory)
                if settled:
                    settled_receipts.update(receipts)
            else:
                preparation_id = (recoveries[generation] or state).preparation_id
                settled = _settled_offer_followup(repo, scope, con, state, rounds, effects, wait_history, retained=retained,
                                                 first_turns=turns_by_preparation.get(preparation_id, ()), inventory=inventory,
                                                 completion=completion, recovered=recoveries[generation],
                                                 notice_superseded=generation < latest_decision,
                                                 registration_receipts=registrations.get(generation, ({}, ()))[0])
            if not settled:
                files.fail("review_target_mismatch")
        for generation, state in states.items():
            if generation not in independent and generation not in used and not _untouched_offer(paths, state):
                files.fail("review_target_mismatch")
        if notice is not None:
            generation = notice.offer.basis.target_generation
            _require_repair_notice(notice, candidate, operations.get(generation, (None, None)), effects,
                                   completed=completions[generation] is not None)
        checked_effects = effect_facts(con, inventory)
        _require_explained_registrations(actual_receipts, effects, checked_effects, settled_receipts)
    if any(_wait_history(request) != waits[parent] for parent, request in requests.items()):
        files.fail("review_target_mismatch")
    if materials:
        try:
            current = observe_staged_git_manifest(repo)
            if (current.target_value, current.target_base_revision) != (
                    candidate.basis.target_value, candidate.basis.target_base_revision):
                raise GitSnapshotMismatch("review_target_mismatch", "The current Git target changed",
                                          "review_target_value")
            changed = build_artifact_entries(current.before_leaves, current.after_leaves)
            if staged_material_matches_earlier(repo, base_revision=current.target_base_revision,
                    fingerprint=current.target_value,
                    earlier=[(base, fingerprint) for base, fingerprint, _entries in materials.values()]):
                files.fail("review_target_mismatch")
            if any(changed == entries if entries is not None else matches_staged_change_at_base(
                    repo, current, base=base, fingerprint=fingerprint)
                    for base, fingerprint, entries in materials.values()):
                files.fail("review_target_mismatch")
        except ArtifactManifestError as exc:
            if isinstance(exc.__cause__, GitSnapshotMismatch):
                raise files.HandoffError("review_target_mismatch") from exc.__cause__
            files.fail(exc.code)
        except GitSnapshotMismatch as exc:
            raise files.HandoffError("review_target_mismatch") from exc
        except GitSnapshotError:
            files.fail("reconciliation_required")

    def require_locked(con):
        if not con.in_transaction:
            files.fail("review_target_mismatch")
        with runner_history_snapshot(con, b.project_id, b.task_id, limit - 1):
            current, current_inventory = core_facts(con)
            if current != checked or effect_facts(con, current_inventory) != checked_effects:
                files.fail("review_target_mismatch")

    return require_locked
