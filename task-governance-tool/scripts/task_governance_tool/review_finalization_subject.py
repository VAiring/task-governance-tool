"""Keep the original subject across ordinary target creation and later Receipt preparation."""

from contextlib import closing
from hashlib import sha256
import json
from uuid import uuid4

from . import review_handoff_transport as files
from .evidence_repository import read_manifest_subject_reference
from .git_snapshot import capture_git_snapshot
from .no_replace import rename_no_replace
from .review_finalization_basis import FinalizationBasis, valid_commit_message
from .review_finalization_capture import capture_binding, binding_digest, receipt_binding_digest, require_packet_proof
from .review_finalization_git import branch
from .review_handoff_scope import resolve
from .review_wait_basis_repository import _read_wait_basis
from .review_wait_runtime.review_wait_controller import MAX_BINDING_INTEGER
from .reviews import next_review_target_generation, read_review_target_authority_basis
from .schema_integrated_subject import MIGRATED_GIT_CAPTURE
from .state_paths import (StatePathError, create_exclusive_durable_file, create_physical_directory_exclusive,
                          inspect_physical_directory, path_lexically_exists, read_physical_file_bounded,
                          unlink_validated_file)
from .task_ownership import require_completion_owner


# Native capture creates the manifest only after the prospective target has been reserved.
_BINDING_KEYS = tuple(key for key in FinalizationBasis.__dataclass_fields__ if key != "artifact_manifest_id")
_LIMIT = 32768


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def _reservation(binding, subject):
    return _json({"version": 1, "basis": binding, "commit_message": subject})


def subject_reference(binding, subject):
    return binding_digest(binding) + sha256(_reservation(binding, subject)).hexdigest()


def _target(binding):
    return {key: binding["target_" + key] for key in ("kind", "value", "base_revision", "generation")}


def _subject_path(paths, binding):
    return paths.review_commit_subject(binding_digest(binding))


def _saved(paths, binding, *, expected_digest=None):
    path = _subject_path(paths, binding)
    if not path_lexically_exists(path):
        return None
    raw, _ = read_physical_file_bounded(path, root=paths.fixed_root, max_bytes=_LIMIT)
    if expected_digest is not None and sha256(raw).hexdigest() != expected_digest:
        files.fail("handoff_state_unavailable")
    try:
        data = json.loads(raw)
        subject = data["commit_message"]
        if valid_commit_message(subject) and raw == _reservation(binding, subject):
            return subject
    except (ValueError, TypeError, KeyError, RecursionError):
        pass
    files.fail("handoff_state_unavailable")


def _captured_subject(paths, reference, binding):
    if reference is None:
        files.fail("handoff_invalid_input")
    if reference == MIGRATED_GIT_CAPTURE:
        if path_lexically_exists(_subject_path(paths, binding)):
            files.fail("handoff_state_unavailable")
        return None
    if reference[:64] != binding_digest(binding):
        files.fail("review_target_mismatch")
    return _saved(paths, binding, expected_digest=reference[64:])


def _retain(paths, binding, subject):
    # Publish a complete immutable record. An interrupted writer cannot expose partial JSON.
    if _saved(paths, binding) is None:
        raw = _reservation(binding, subject)
        if len(raw) > _LIMIT:
            files.fail("handoff_invalid_input")
        folder = paths.review_wait_root
        if not path_lexically_exists(folder):
            try:
                create_physical_directory_exclusive(folder, root=paths.fixed_root)
            except StatePathError:
                if not path_lexically_exists(folder):
                    raise
        inspect_physical_directory(folder, root=paths.fixed_root)
        staged = create_exclusive_durable_file(folder / (".subject-" + uuid4().hex + ".tmp"), raw,
                                               root=paths.fixed_root, max_bytes=_LIMIT)
        destination = _subject_path(paths, binding)
        try:
            rename_no_replace(staged, destination, root=paths.fixed_root)
        except StatePathError:
            if not path_lexically_exists(destination):
                raise
        finally:
            if path_lexically_exists(staged.path):
                unlink_validated_file(staged, root=paths.fixed_root)
    if _saved(paths, binding) != subject:
        files.fail("review_target_mismatch")


def require_finalization_generation(generation):
    if type(generation) is not int or not 1 <= generation <= MAX_BINDING_INTEGER:
        files.fail("finalization_generation_out_of_range")


def _require_capacity(binding, subject, packet_path, result_paths, expected_branch):
    from .review_finalization_repository import FinalizationRecord, require_effect_capacity
    require_finalization_generation(binding["target_generation"])
    # The native manifest ID and digest have fixed ASCII widths. Use only their lengths
    # for this prospective capacity check before the native capture can generate either.
    basis = {**binding, "version": 1, "task_status": "review_pending",
             "artifact_manifest_id": "tg_artifact_manifest_" + "0" * 16}
    require_effect_capacity(FinalizationRecord(basis, packet_path, "0" * 64, tuple(result_paths),
                                               expected_branch, commit_message=subject))


def reserve_target_subject(repo, task_id, caller, supplied, *, packet_path, result_paths):
    """Bind the subject before the native target-set command can advance the generation."""
    if not valid_commit_message(supplied):
        files.fail("handoff_invalid_input")
    resolution = resolve(repo, writing=True, retain_read_connection=True)
    target = resolution.target
    with closing(resolution.read_connection) as con:
        authority = read_review_target_authority_basis(con, target.project, task_id)
        if authority.ownership is None:
            files.fail("task_not_owned")
        require_completion_owner(authority.ownership, caller)
        generation = next_review_target_generation(authority.task)
    snapshot = capture_git_snapshot(repo)
    binding = capture_binding(target, authority.task, authority.ownership, caller.require(), kind="git_snapshot",
                              generation=generation, value=snapshot.fingerprint, base_revision=snapshot.base_revision)
    offer = _existing_offer(resolution.paths, binding, packet_path)
    if offer is not None and offer.commit_message != supplied:
        files.fail("review_target_mismatch")
    _require_capacity(binding, supplied, packet_path, result_paths, branch(repo))
    _retain(resolution.paths, binding, supplied)
    return _target(binding), subject_reference(binding, supplied)


def _existing_offer(paths, binding, packet_path):
    from .delegated_verification_repository import DelegationRepository
    path = paths.delegated_verification_store(binding["parent_thread_id"], binding["task_id"],
                                             binding["target_generation"])
    if not path_lexically_exists(path):
        return None
    state = DelegationRepository(path).read()
    offer = state.offer
    if offer.handoff_basis() != binding:
        if state.binding is None and offer.directory + "/packet.json" != packet_path:
            return None
        files.fail("review_target_mismatch")
    return offer


def reserve_offer_subject(paths, offer):
    """Arbitrate ordinary target and delegated offer creation on the same immutable basis."""
    if not valid_commit_message(offer.commit_message):
        files.fail("handoff_invalid_input")
    binding = offer.handoff_basis()
    _require_capacity(binding, offer.commit_message, offer.directory + "/packet.json",
                      [offer.directory + f"/review-{i}.json" for i in range(1, offer.reviewers + 1)], offer.branch)
    _retain(paths, binding, offer.commit_message)


def require_offer_subject(paths, offer, *, before_capture):
    """Reconcile the selected offer with the reservation for its exact preparation."""
    try:
        saved = _saved(paths, offer.handoff_basis())
    except (OSError, StatePathError):
        files.fail("handoff_state_unavailable")
    if saved is None:
        if before_capture and offer.commit_message is not None:
            files.fail("handoff_state_unavailable")
    elif saved != offer.commit_message:
        files.fail("review_target_mismatch")


def require_intent_subject(paths, basis, reference, subject):
    """Confirm the retrieved intent against the reservation sealed into this native manifest."""
    binding = {key: basis[key] for key in _BINDING_KEYS}
    if reference is None:
        files.fail("handoff_invalid_input")
    if reference == MIGRATED_GIT_CAPTURE:
        if subject is not None:
            files.fail("review_target_mismatch")
        _captured_subject(paths, reference, binding)
        return
    if not valid_commit_message(subject) or subject_reference(binding, subject) != reference:
        files.fail("review_target_mismatch")
    # A retained, matching intent can reconstruct the subject even if the reservation is lost.
    _saved(paths, binding, expected_digest=reference[64:])


def read_subject_capture(connection, target, task_id, *, packet_proof=None, runner_attempt_id=None):
    basis, task = _read_wait_basis(connection, project_id=target.project.project_id, task_id=task_id)
    return subject_capture_from_basis(connection, basis, task, packet_proof=packet_proof,
                                      runner_attempt_id=runner_attempt_id)


def subject_capture_from_basis(connection, basis, task, *, packet_proof=None, runner_attempt_id=None):
    """Use the Task and wait basis already admitted on this core snapshot."""
    reference = read_manifest_subject_reference(connection, basis)
    binding = {key: basis[key] for key in _BINDING_KEYS}
    capture = receipt_binding_digest(binding, basis["artifact_manifest_id"], reference)
    if packet_proof is not None:
        require_packet_proof(connection, task, capture, packet_proof, runner_attempt_id=runner_attempt_id)
    return basis, binding, reference, capture


def current_subject(repo, task_id, caller, *, packet_path, result_paths, supplied=None, expected_target=None, packet_proof=None):
    """Resolve the actual native target and compare each already bound source before reuse."""
    if supplied is not None and not valid_commit_message(supplied):
        files.fail("handoff_invalid_input")
    resolution = resolve(repo, writing=True, retain_read_connection=True)
    with closing(resolution.read_connection) as con:
        basis, binding, reference, capture = read_subject_capture(con, resolution.target, task_id, packet_proof=packet_proof)
    target = _target(binding)
    parent = caller.require()
    if (parent != basis["parent_thread_id"] or target["kind"] != "git_snapshot"
            or any(target.get(k) != v for k, v in (expected_target or {}).items())):
        files.fail("review_target_mismatch")
    paths = resolution.paths
    subjects = []
    saved = _captured_subject(paths, reference, binding)
    if saved is not None:
        subjects.append(saved)
    from .review_finalization_repository import FinalizationRepository
    intent_path = paths.review_finalization_store(parent, task_id, target["generation"])
    if path_lexically_exists(intent_path):
        intent = FinalizationRepository(intent_path).read()
        if (any(intent.basis.get(k) != v for k, v in binding.items())
                or basis["artifact_manifest_id"] != intent.basis["artifact_manifest_id"]):
            files.fail("review_target_mismatch")
        subjects.append(intent.commit_message)
    offer = _existing_offer(paths, binding, packet_path)
    if offer is not None:
        subjects.append(offer.commit_message)
    subject = subjects[0] if subjects else None
    if reference != MIGRATED_GIT_CAPTURE:
        if subject is None:
            files.fail("handoff_state_unavailable")
        if subject_reference(binding, subject) != reference:
            files.fail("review_target_mismatch")
    elif subject is not None:
        files.fail("review_target_mismatch")
    if any(value != subject for value in subjects) or (supplied is not None and supplied != subject):
        files.fail("review_target_mismatch")
    if subject is not None:
        _require_capacity(binding, subject, packet_path, result_paths, branch(repo))
    return subject, target, reference, capture, resolution.target
