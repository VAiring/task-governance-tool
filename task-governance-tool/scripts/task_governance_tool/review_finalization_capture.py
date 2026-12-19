"""An internal precondition on the existing native target writer, never a source of authority."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256
import json
import re


_expected = ContextVar("integrated_capture_digest", default=None)
_packet_source = ContextVar("integrated_packet_source", default=None)


@dataclass
class _PacketSource:
    written_manifest: str | None = None
    proof: str | None = None


@contextmanager
def capture_packet_proof():
    source = _PacketSource()
    token = _packet_source.set(source)
    try:
        yield source
    finally:
        _packet_source.reset(token)


def _packet_digest(capture, preparation_binding, receipt, runner_token):
    return binding_digest({"capture": capture, "preparation_binding": preparation_binding,
                           "receipt": receipt and {key: receipt[key] for key in (
                               "verification_receipt_id", "result", "duration_ms", "scope_coverage", "created_at")},
                           "runner_token": runner_token})


def record_packet_proof(connection, target, task, ownership, packet_basis, runner_selection):
    """Seal the native final Packet read on its own snapshot, for integrated publication only."""
    source = _packet_source.get()
    if source is None:
        return
    from .evidence_repository import read_manifest_subject_reference
    from .review_packet import packet_error, STALE_PACKET_MESSAGE
    parent = ownership.owner_session_id or ownership.completion_session_id
    binding = capture_binding(target, task, ownership, parent, kind=task["review_target_kind"],
                              generation=task["review_target_generation"], value=task["review_target_value"],
                              base_revision=task["review_target_base_revision"])
    manifest_id = task["review_target_artifact_manifest_id"]
    if source.written_manifest is not None and source.written_manifest != manifest_id:
        raise packet_error("review_packet_stale", STALE_PACKET_MESSAGE)
    reference = read_manifest_subject_reference(connection, {**binding, "artifact_manifest_id": manifest_id})
    capture = receipt_binding_digest(binding, manifest_id, reference)
    expected = _expected.get()
    if expected is not None and len(expected) == 64 and expected != capture:
        raise packet_error("review_packet_stale", STALE_PACKET_MESSAGE)
    source.proof = _packet_digest(capture, packet_basis.preparation_binding, packet_basis.verification_evidence["current_receipt"],
                                  runner_selection.storage_token if runner_selection is not None else None)


def require_packet_proof(connection, task, capture, expected, *, runner_attempt_id=None):
    """Compare the original checks using current core records; never repeat the Git observation."""
    from .review_packet_binding import review_packet_binding
    from .review_handoff_transport import fail
    from .tasks import row_to_show_task
    from .verification_receipts import _validated_packet_receipt_snapshot
    from .verification_runner_repository import read_current_verification_runner_gate_snapshot
    rows = _validated_packet_receipt_snapshot(connection, task=task).exact_rows if task["verification"].strip() else ()
    runner_token = None
    if task["review_target_runner_basis_version"] == 2:
        graph = read_current_verification_runner_gate_snapshot(connection, project_id=task["project_id"], task_id=task["task_id"])
        if runner_attempt_id is not None and graph["attempt"].verification_runner_attempt_id != runner_attempt_id:
            fail("review_packet_stale")
        runner_token = graph["storage_token"]
    actual = _packet_digest(capture, review_packet_binding(row_to_show_task(task), task["current_contract_revision"]),
                            rows[0] if rows else None, runner_token)
    if actual != expected:
        fail("review_packet_stale")


@contextmanager
def expected_capture(digest):
    if type(digest) is not str or not re.fullmatch(r"(?:[0-9a-f]{64}){1,2}", digest):
        raise ValueError("invalid_capture_binding")
    token = _expected.set(digest)
    try:
        yield
    finally:
        _expected.reset(token)


def capture_binding(database_target, task, owner, parent_thread_id, *, kind, generation, value, base_revision):
    return dict(project_id=database_target.project.project_id, project_path_hash=database_target.binding_path_hash,
                project_binding_generation=database_target.binding_generation, task_id=task["task_id"],
                execution_id=owner.execution_id, ownership_generation=owner.generation, parent_thread_id=parent_thread_id,
                contract_revision=task["current_contract_revision"], target_kind=kind, target_generation=generation,
                target_value=value, target_base_revision=base_revision)


def binding_digest(binding):
    raw = json.dumps(binding, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
    return sha256(raw).hexdigest()


def capture_is_bound():
    return _expected.get() is not None


def receipt_binding_digest(binding, manifest_id, subject_reference):
    return binding_digest({**binding, "artifact_manifest_id": manifest_id,
                           "integrated_subject_reference": subject_reference})


def require_expected_receipt(connection, database_target, task, owner, caller):
    if not capture_is_bound():
        return
    manifest_id = task["review_target_artifact_manifest_id"]
    if database_target is not None and owner is not None and manifest_id is not None:
        from .evidence_repository import read_manifest_subject_reference
        binding = capture_binding(database_target, task, owner, caller.require(), kind=task["review_target_kind"],
                                  generation=task["review_target_generation"], value=task["review_target_value"],
                                  base_revision=task["review_target_base_revision"])
        reference = read_manifest_subject_reference(connection, {**binding, "artifact_manifest_id": manifest_id})
        if reference is not None and receipt_binding_digest(binding, manifest_id, reference) == _expected.get():
            return
    from .verification_receipts import _error
    raise _error("review_target_mismatch", "the integrated receipt target changed")


def captured_subject_reference(database_target, manifest_id):
    """Return the reference stored by the native writer in the same manifest transaction."""
    reference = _expected.get()
    if reference is None:
        return None
    from .state_paths import StatePathError, read_physical_file_bounded
    from .state_resolver import canonical_state_paths
    from .sqlite_connection import StorageError
    paths = canonical_state_paths(database_target.skill_root, repo=database_target.project.canonical_repo)
    try:
        record, _ = read_physical_file_bounded(paths.review_commit_subject(reference[:64]),
                                               root=paths.fixed_root, max_bytes=32768)
        if sha256(record).hexdigest() != reference[64:]:
            raise StorageError("handoff_state_unavailable", "the reserved integrated subject changed")
        source = _packet_source.get()
        if source is not None:
            source.written_manifest = manifest_id
        return reference
    except (StatePathError, OSError) as exc:
        raise StorageError("handoff_state_unavailable", "could not bind the integrated capture") from exc


def require_expected_capture(database_target, task, owner, caller, observation, generation):
    expected = _expected.get()
    if expected is None:
        return
    if database_target is not None and owner is not None:
        binding = capture_binding(database_target, task, owner, caller.require(), generation=generation,
                                  kind=observation.target_kind, value=observation.target_value,
                                  base_revision=observation.target_base_revision)
        if binding_digest(binding) == expected[:64]:
            return
    from .reviews import review_error
    raise review_error("review_target_mismatch", "the reserved integrated target changed")
