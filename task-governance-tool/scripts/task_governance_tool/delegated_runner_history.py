"""Read one original Runner occurrence from admitted histories without changing its outcome."""

from dataclasses import dataclass
from hashlib import sha256

from . import review_handoff_transport as files
from .review_finalization_basis import FinalizationBasis
from .review_finalization_capture import binding_digest
from .review_finalization_subject import subject_reference
from .reviews import ReviewEvidenceError
from .review_capture_origin import is_manual_capture
from .schema_integrated_subject import MIGRATED_GIT_CAPTURE
from .task_values import TaskValidationError
from .tasks import read_internal_task
from .verification_declaration import verification_requirement
from .verification_receipt_repository import matches_historical_verification_receipt, verification_capture_evidence_exists
from .verification_runner_repository import (
    native_capture_generations, original_binding_exists, read_generation_manifest, read_verification_runner_generation_locked,
)


@dataclass(frozen=True)
class OriginalRunnerObservation:
    """Runner facts only. Origin evidence identifies the proof that was available."""

    state: str
    reason: str
    attempt_id: str | None = None
    outcome: str | None = None
    origin_evidence: str | None = None


def original_generations(connection, project_id, task_id, first, last, *, operational_generations=()):
    """Merge the selected Task's independent native and operational starts, including gaps."""
    native = native_capture_generations(connection, project_id, task_id, first, last)
    return tuple(sorted(set(native).union(g for g in operational_generations if first <= g <= last)))


def _binding_matches(connection, manifest, binding, message):
    row = manifest.row
    keys = ("project_id", "task_id", "target_kind", "target_generation", "target_value", "target_base_revision")
    if (any(binding[k] != row[k] for k in keys) or manifest.contract_revision != binding["contract_revision"]
            or not original_binding_exists(connection, binding)):
        return False
    reference = row["integrated_subject_reference"]
    if message is None:
        return reference in (None, MIGRATED_GIT_CAPTURE)
    return reference == subject_reference(binding, message)


def _preparation_matches(preparation, record):
    if preparation is None or record is None:
        return False
    keys = ("project_id", "task_id", "execution_id", "ownership_generation", "contract_revision",
            "target_kind", "target_generation", "target_value", "target_base_revision",
            "project_binding_generation", "project_path_hash", "artifact_manifest_id")
    return (preparation.route == "integrated"
            and preparation.basis["parent_session_id"] == record.basis["parent_thread_id"]
            and all(preparation.basis[k] == record.basis[k] for k in keys)
            and (preparation.packet_path, preparation.packet_digest) == (record.packet_path, record.packet_digest))


def read_bound_verification_packet(repo, preparation):
    """Read the original bound Packet before an effect transaction."""
    if repo is None:
        return None
    try:
        # Publication already admitted the ignored destination. A historical
        # read needs a physical, bounded file and its original digest.
        path = files.relative_path(repo, preparation.packet_path)
        raw = files.read_bounded(path, files.PACKET_LIMIT)
        if sha256(raw).hexdigest() != preparation.packet_digest:
            return None
        return files.decode_packet(raw, expected_task_id=preparation.basis["task_id"])
    except (files.HandoffError, ReviewEvidenceError, TaskValidationError, OSError, ValueError, RecursionError):
        return None


def _bound_verification_source(connection, manifest, preparation, packet):
    """Match the observed Packet's verification source to the current native snapshot."""
    if packet is None:
        return None
    basis = preparation.basis
    target = {key: basis["target_" + key] for key in ("kind", "value", "base_revision", "generation")}
    context = {"version": 1, "project_id": basis["project_id"], "execution_id": basis["execution_id"]}
    evidence = packet.get("verification_evidence")
    if (evidence is None or not evidence["gate"]["satisfied"] or packet["review_target"] != target
            or packet["contract"]["revision"] != basis["contract_revision"]
            or packet.get("review_session_context") != context
            or packet["task"]["review_tier"] != basis["review_tier"]
            or any(basis[key] != manifest.row[key] for key in (
                "authority_snapshot_id", "acceptance_criterion_id", "verification_criterion_id"))):
        return None
    verification = packet["task"]["verification"]
    reason = packet["task"]["verification_not_required_reason"]
    requirement = verification_requirement(verification, reason)
    if requirement != basis["verification_requirement"] or reason != basis["verification_not_required_reason"]:
        return None
    source = evidence["source_kind"]
    if source == "runner_observation":
        # A bound Packet is a missing-Runner hint, not proof of its cleanup.
        # This path is used only when the native graph is absent.
        return source
    if (source == "not_required" and requirement == "not_required"
            and manifest.binding.verification_criterion_id is None):
        return source
    if (source == "caller_attestation" and requirement == "required"
            and matches_historical_verification_receipt(connection, manifest, verification,
                evidence["current_receipt"], evidence["current_verification_subject"])):
        return source
    return None


def _current_manual_snapshot(connection, manifest):
    row = manifest.row
    # Older audit-only Runner graphs could coexist with marker zero. A native
    # subject binds the capture to the later writer, which records marker two for Runner T1.
    if row["integrated_subject_reference"] in {None, MIGRATED_GIT_CAPTURE}:
        return False
    task = read_internal_task(connection, row["project_id"], row["task_id"])
    return (task is not None and task["review_target_capture_version"] == 1
            and task["review_target_runner_basis_version"] == 0
            and task["review_target_artifact_manifest_id"] == row["artifact_manifest_id"]
            and all(task["review_" + key] == row[key] for key in (
                "target_kind", "target_value", "target_base_revision", "target_generation")))


def _manual_preparation_matches(connection, manifest, preparation, packet):
    if preparation is None or preparation.route != "manual" or packet is None:
        return False
    basis, row = preparation.basis, manifest.row
    binding = {**basis, "parent_thread_id": basis["parent_session_id"]}
    return (preparation.worker_attempt_id is None and preparation.finalization_store is None
            and manifest.contract_revision == basis["contract_revision"]
            and all(basis[key] == row[key] for key in (
                "project_id", "task_id", "target_kind", "target_generation", "target_value", "target_base_revision",
                "artifact_manifest_id", "authority_snapshot_id", "acceptance_criterion_id", "verification_criterion_id"))
            and original_binding_exists(connection, binding)
            and packet["contract"]["revision"] == basis["contract_revision"]
            and packet["review_target"] == {key: basis["target_" + key] for key in (
                "kind", "value", "base_revision", "generation")}
            and packet["task"]["review_tier"] == basis["review_tier"]
            and packet.get("review_session_context") == {
                "version": 1, "project_id": basis["project_id"], "execution_id": basis["execution_id"]})


def _unused_offer(connection, progress, attempt):
    offer = progress.offer
    return (progress.phase == "offered" and attempt != offer.attempt_id
            and original_binding_exists(connection, offer.handoff_basis()))


def _manual_origin_matches(manifest, preparation):
    """Authenticate the capture's owner, separately from a later valid Packet."""
    reference = manifest.row["integrated_subject_reference"]
    if reference in (None, MIGRATED_GIT_CAPTURE):
        return False
    basis = preparation.basis
    binding = {key: basis["parent_session_id"] if key == "parent_thread_id" else basis[key]
               for key in FinalizationBasis.__dataclass_fields__ if key != "artifact_manifest_id"}
    return reference[:64] == binding_digest(binding)


def observe_original_runner(connection, project_id, task_id, generation, *, progress=None,
                            finalization=None, preparation=None, repo=None, read_packet=None,
                            completed_manual_capture=False):
    """The caller supplies the validated operational records and its admitted core snapshot.

    The admitted repo or its retained pre-write Packet observation can prove a manual capture.
    A direct snapshot without a verification criterion cannot authorize a Runner.
    Completion alone does not identify the origin of a required snapshot.
    Missing or malformed evidence never authorizes Runner, review or completion writes.
    Storage validation failures propagate to the caller as an unavailable observation.
    """
    manifest = read_generation_manifest(connection, project_id, task_id, generation)
    offer = progress.offer if progress is not None else None
    if offer is not None and (offer.basis.project_id, offer.basis.task_id, offer.basis.target_generation) != (
            project_id, task_id, generation):
        return OriginalRunnerObservation("unresolved", "offer_mismatch")
    if manifest is None and verification_capture_evidence_exists(connection, project_id, task_id, generation):
        # An orphan Reference can make the broader Task and graph validation unavailable.
        return OriginalRunnerObservation("unresolved", "missing_capture")
    graph = read_verification_runner_generation_locked(connection, project_id=project_id, task_id=task_id,
                                                       target_generation=generation)
    if manifest is None:
        if graph or preparation or finalization:
            return OriginalRunnerObservation("unresolved", "missing_capture")
        # A lost admission ACK can leave the same target_changed or
        # handoff_unavailable failure as a refusal before the Runner starts.
        # Only a journaled automatic failure follows a not_admitted observation.
        # A transient runner_unavailable reply leaves the offer unclaimed.
        if (progress and progress.binding is None
                and (progress.reason in {"target_unavailable", "handoff_ignore_required"}
                     or (offer.auto_finalize and progress.reason == "runner_unavailable"))
                and progress.phase in {"failed", "dispatching", "sent", "received"}
                and original_binding_exists(connection, offer.handoff_basis())):
            return OriginalRunnerObservation("not_admitted", progress.reason)
        if progress and progress.phase != "offered":
            return OriginalRunnerObservation("unresolved", "missing_capture")
        return OriginalRunnerObservation("not_admitted" if offer else "absent", "no_native_capture")
    kind = manifest.row["target_kind"]
    attempt = graph["attempt"].verification_runner_attempt_id if graph else None
    manual_packet = None
    if preparation is not None and preparation.route == "manual":
        manual_packet = read_packet(preparation) if read_packet is not None else read_bound_verification_packet(repo, preparation)
    manual_preparation = _manual_preparation_matches(connection, manifest, preparation, manual_packet)
    manual_origin = manual_preparation and _manual_origin_matches(manifest, preparation)
    if preparation is not None and preparation.route == "manual" and not manual_preparation:
        return OriginalRunnerObservation("unresolved", "preparation_mismatch")
    if kind != "git_snapshot" and (finalization or preparation and not manual_preparation or graph and kind != "git_commit"):
        return OriginalRunnerObservation("unresolved", "target_kind_mismatch")
    if finalization is not None:
        basis = {k: finalization.basis[k] for k in FinalizationBasis.__dataclass_fields__ if k != "artifact_manifest_id"}
        if (finalization.basis["artifact_manifest_id"] != manifest.row["artifact_manifest_id"]
                or not _binding_matches(connection, manifest, basis, finalization.commit_message)):
            return OriginalRunnerObservation("unresolved", "finalization_binding_mismatch")
    paired = _preparation_matches(preparation, finalization)
    parent_managed_preparation = paired and preparation.worker_attempt_id is None
    verification_source = None
    if graph is None and (manual_preparation or
            parent_managed_preparation and preparation.result_paths == finalization.result_paths):
        packet = manual_packet if manual_preparation else (
            read_packet(preparation) if read_packet is not None else read_bound_verification_packet(repo, preparation))
        verification_source = _bound_verification_source(connection, manifest, preparation, packet)
    if graph is None and verification_source == "runner_observation":
        return OriginalRunnerObservation("unresolved", "historical_runner_record_missing")
    unbound_graph = (kind == "git_snapshot" and graph is not None
                     and manifest.row.get("integrated_subject_reference", MIGRATED_GIT_CAPTURE) is None
                     and finalization is None and (preparation is None or manual_preparation))
    runner_addressable = kind in {"git_snapshot", "git_commit"}
    direct_without_verification = (runner_addressable and graph is None
                                   and manifest.row["integrated_subject_reference"] is None
                                   and manifest.binding.verification_criterion_id is None
                                   and preparation is None and finalization is None)
    recorded_manual_capture = graph is None and is_manual_capture(manifest.row)
    non_runner_capture = not runner_addressable and graph is None
    # Commit capture is independent of a snapshot-only unused offer; this
    # does not prove that its own Runner was absent when its graph is missing.
    independent_capture = (kind == "git_commit"
                           or non_runner_capture or unbound_graph or direct_without_verification or recorded_manual_capture
                           or verification_source is not None
                           or (graph is not None and (parent_managed_preparation or manual_origin)))
    # An unused offer can coexist with native target capture. Keep every claim
    # and every offer for the observed attempt in scope.
    if offer is not None and independent_capture and _unused_offer(connection, progress, attempt):
        offer = None
    if offer is not None:
        if kind != "git_snapshot":
            return OriginalRunnerObservation("unresolved", "target_kind_mismatch")
        if not _binding_matches(connection, manifest, offer.handoff_basis(), offer.commit_message):
            return OriginalRunnerObservation("unresolved", "offer_binding_mismatch")
        if finalization is not None and (basis != offer.handoff_basis() or finalization.branch != offer.branch
                                        or finalization.commit_message != offer.commit_message):
            return OriginalRunnerObservation("unresolved", "finalization_binding_mismatch")
    if graph is None:
        if offer is None and recorded_manual_capture:
            return OriginalRunnerObservation("manual_capture", "native_unstarted_capture",
                                             origin_evidence="ordinary_capture")
        if not runner_addressable:
            return OriginalRunnerObservation("manual_capture", "non_runner_target",
                                             origin_evidence="ordinary_capture")
        if offer is None and direct_without_verification:
            return OriginalRunnerObservation("manual_capture", "direct_verification_not_required",
                                             origin_evidence="ordinary_capture")
        if offer is None and verification_source is not None:
            if (verification_source == "not_required" or (manual_origin or parent_managed_preparation)
                    and _current_manual_snapshot(connection, manifest)):
                return OriginalRunnerObservation("manual_capture", "matched_preparation",
                    origin_evidence="bound_preparation" if manual_origin or paired else "ordinary_capture")
            return OriginalRunnerObservation("unresolved", "historical_runner_record_missing")
        if (offer is None and preparation is None and finalization is None
                and manifest.row["integrated_subject_reference"] in {None, MIGRATED_GIT_CAPTURE}):
            return OriginalRunnerObservation("unresolved", "historical_runner_record_missing")
        return OriginalRunnerObservation("unresolved", "capture_without_runner")
    resolution = graph["resolution"]
    if resolution.artifact_manifest_id != manifest.row["artifact_manifest_id"]:
        return OriginalRunnerObservation("unresolved", "runner_capture_mismatch")
    bound_preparation = manual_origin or paired and preparation.worker_attempt_id in (None, attempt)
    if offer is not None:
        b = offer.basis
        if (progress.phase == "offered" or offer.attempt_id != attempt or
                (b.plan_digest, b.plan_raw_digest, b.runner_policy_digest, b.runner_implementation_digest) !=
                (resolution.selected_entry_digest, resolution.plan_raw_digest, resolution.runner_policy_digest,
                 resolution.runner_implementation_digest)):
            return OriginalRunnerObservation("unresolved", "runner_offer_mismatch")
    elif kind == "git_snapshot" and not (unbound_graph or bound_preparation):
        return OriginalRunnerObservation("unresolved", "original_attempt_unproven")
    if offer is not None:
        origin_evidence = "delegated_offer"
    elif bound_preparation:
        origin_evidence = "bound_preparation"
    elif unbound_graph:
        # An older delegated route could also write an unbound graph. This
        # proves the Runner lifecycle while leaving downstream effects unknown.
        origin_evidence = "unbound_runner_graph"
    else:
        origin_evidence = "ordinary_capture"
    # Origin has already been proved by the offer, bound preparation, unbound
    # native graph or ordinary commit target. A separate valid manual Packet
    # neither supplies a missing original binding nor cancels those facts.
    if preparation is not None and not (bound_preparation or manual_preparation):
        return OriginalRunnerObservation("unresolved", "preparation_mismatch")
    if graph["state"] == "pending":
        return OriginalRunnerObservation("unresolved", "cleanup_pending", attempt, origin_evidence=origin_evidence)
    observation = graph["observation"]
    return OriginalRunnerObservation("settled", graph["state"], attempt, observation.outcome if observation else None,
                                     origin_evidence)
