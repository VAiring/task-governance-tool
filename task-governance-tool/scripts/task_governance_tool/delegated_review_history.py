"""Read the original worker's issued slots and physical answers without effects."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path

from . import review_handoff_transport as files
from .physical_read_guards import (PhysicalReadChanged, directory_changes, pin_windows_directory,
                                  shared_read_protection, windows_shared_read)
from .review_answer import AnswerError, INPUT_LIMIT
from .review_answer_collection_repository import CollectionRepository
from .review_answer_values import _decode_original
from .review_preparation_repository import PreparationRepository
from .review_wait_runtime.review_wait_repository import RepositoryError, preserve_resume_contention
from .task_values import TaskValidationError
from .worker_review import _binding
from .worker_review_repository import WorkerReviewRepository


_TERMINAL = frozenset({"completed", "failed", "interrupted"})


@dataclass(frozen=True)
class IssuedFirstTurn:
    attempt_id: str
    preparation_id: str
    dispatch_id: str
    request_digest: str
    reviewer_id: str
    turn_id: str
    project_path_hash: str


@dataclass(frozen=True)
class FirstTurnObservation:
    assignment: IssuedFirstTurn
    status: str
    later_turn_id: str | None = None


def observe_issued_first_turn(host, assignment):
    """Call outside DB transactions with the existing authorized host reader."""
    try:
        status = host.read_issued_first_turn(assignment.reviewer_id, assignment.turn_id,
                                             project_path_hash=assignment.project_path_hash)
        if isinstance(status, tuple):
            terminal, later = status
            return FirstTurnObservation(assignment, terminal, later)
    except AnswerError as error:
        status = "conflict" if error.failure["class"] == "binding_mismatch" else "unavailable"
    except PermissionError:
        status = "permission_denied"
    except (OSError, RepositoryError, UnicodeError):
        status = "unavailable"
    return FirstTurnObservation(assignment, status)


@dataclass(frozen=True)
class SavedSlotOriginal:
    digest: str
    message_id: str


@dataclass(frozen=True)
class OriginalReviewSlot:
    number: int
    launch_phase: str
    assignment: IssuedFirstTurn | None
    first_turn: str
    publication: str
    original: str
    worker_result: str | None
    launch_refusal: str | None
    verdict: str | None = None
    saved_original: SavedSlotOriginal | None = None
    registration: tuple[str, str | None, str | None] = ("not_started", None, None)

    @property
    def settled_answer(self):
        if self.first_turn not in _TERMINAL:
            return False
        if self.publication == "saved" and self.original == "matched":
            return True
        return self.worker_result != "binding_mismatch" and self.publication == "none" and self.original == "absent"


@dataclass(frozen=True)
class OriginalReviewSlots:
    state: str
    slots: tuple[OriginalReviewSlot, ...] = ()
    git_ignore_denied: bool = False


class _MaterialWindow:
    def __init__(self, directory, descriptor, guards):
        self.directory = directory
        self.descriptor = descriptor
        self.guards = guards
        self.identities = set()
        self.opened = []

    def entry(self, path):
        if path.parent != self.directory:
            files.fail("handoff_path_unsafe")
        if self.descriptor is None:
            return path.lstat()
        return os.stat(path.name, dir_fd=self.descriptor, follow_symlinks=False)

    def exists(self, path):
        files.record_handoff_entry(path)
        try:
            self.entry(path)
        except FileNotFoundError:
            return False
        return True

    def read(self, path, limit):
        before = self.entry(path)
        files.require_physical(before)
        if before.st_size > limit:
            files.fail("handoff_input_too_large")
        identity = (before.st_dev, before.st_ino)
        if not before.st_ino or identity in self.identities:
            raise PhysicalReadChanged()
        if self.descriptor is None:
            descriptor = self.guards.enter_context(windows_shared_read(path))
        else:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            descriptor = os.open(path.name, flags, dir_fd=self.descriptor)
            self.guards.callback(os.close, descriptor)
        opened = os.fstat(descriptor)
        files.require_physical(opened)
        if not os.path.samestat(opened, before):
            raise PhysicalReadChanged()
        if self.descriptor is not None:
            self.guards.enter_context(shared_read_protection(descriptor))
        self.identities.add(identity)
        raw = files.read_bounded_descriptor(descriptor, before, limit)
        entry_identity = files.file_identity(before, change_time=True)
        if files.file_identity(self.entry(path), change_time=True) != entry_identity:
            raise PhysicalReadChanged()
        files.record_handoff_bytes(path, limit, raw)
        self.opened.append((path, descriptor, entry_identity, files.file_identity(opened, change_time=True)))
        return raw

    def confirm(self):
        """Recheck the retained descriptors and their issued names before release."""
        try:
            for path, descriptor, entry_identity, descriptor_identity in self.opened:
                current_entry = self.entry(path)
                current_descriptor = os.fstat(descriptor)
                files.require_physical(current_entry)
                files.require_physical(current_descriptor)
                # The two APIs can expose different change times on Windows.
                if (files.file_identity(current_entry, change_time=True) != entry_identity
                        or files.file_identity(current_descriptor, change_time=True) != descriptor_identity):
                    raise PhysicalReadChanged()
        except files.HandoffError:
            raise PhysicalReadChanged() from None


@contextmanager
def _material_window(packet):
    parents = files.observe_parents(packet)
    directory, device, inode = parents[-1]
    with ExitStack() as handles:
        descriptor = None
        if os.name == "nt":
            # Retain the physical path while addressing its names on Windows.
            # A volume root cannot be renamed by a filesystem entry operation.
            for parent, _, _ in parents[1:]:
                handles.enter_context(pin_windows_directory(parent))
        else:
            descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            handles.callback(os.close, descriptor)
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (device, inode):
                raise PhysicalReadChanged()
        with ExitStack() as contents, directory_changes(directory, descriptor):
            files.check_parents(parents)
            yield _MaterialWindow(directory, descriptor, contents)
            files.check_parents(parents)


def _exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _physical_original(repo, issued_path, published, material):
    """Report the actual destination independently of the publication phase."""
    try:
        if published is not None and published["original"]["path"] != issued_path:
            return "conflict", None
        path = files.relative_path(repo, issued_path)
        sidecar = path.with_name(path.name + ".session.json")
        if material.exists(sidecar):
            # Worker collection has no sidecar writer. Residue cannot prove absence or identity.
            return "conflict", None
        if not material.exists(path):
            return ("absent" if published is None else "missing"), None
        if published is None:
            return "conflict", None
        raw = material.read(path, INPUT_LIMIT)
        answer = _decode_original(published["original"], raw)
        return "matched", answer.payload["verdict"] if published["state"] == "saved" else None
    except PermissionError:
        return "permission_denied", None
    except FileNotFoundError:
        # A missing ancestor or lost read after observing the entry is not
        # the bounded absence observation above.
        return "unavailable", None
    except (files.HandoffError, NotADirectoryError, IsADirectoryError, AnswerError, TaskValidationError, ValueError):
        return "conflict", None
    except OSError:
        return "unavailable", None


def _first_turn_status(assignment, saved, host_observations, expected_later=None):
    if assignment is None:
        return "unknown"
    observed = set()
    for item in host_observations:
        if item.assignment != assignment:
            continue
        if item.later_turn_id != expected_later and (
                item.later_turn_id is not None or item.status not in ("unavailable", "permission_denied")):
            return "conflict"
        observed.add(item.status)
    if saved in _TERMINAL:
        confirmed = observed - {"unavailable", "permission_denied"}
        return "conflict" if confirmed - {saved} else saved
    if len(observed) == 1:
        return observed.pop()
    return "conflict" if observed else "unknown"


def _launch(journal, progress, preparation):
    if _exists(journal.path):
        return journal.read_issued(progress, preparation)
    if any(_exists(Path(str(journal.path) + suffix)) for suffix in ("-journal", "-wal", "-shm")):
        raise RepositoryError("binding_mismatch")
    return None


def _assignment(offer, preparation, slot):
    return IssuedFirstTurn(offer.attempt_id, preparation.preparation_id, slot.dispatch_id,
                           slot.request_digest, slot.reviewer_id, slot.turn_id, offer.project_path_hash)


def _issued_preparation(scope, progress):
    offer = progress.offer
    key = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
    repository = PreparationRepository(scope.paths.review_preparation_store(*key))
    preparation = repository.read_issued(progress.preparation_id)
    expected_paths = tuple(f"{offer.directory}/review-{slot}.json" for slot in range(1, offer.reviewers + 1))
    basis = offer.handoff_basis()
    basis["parent_session_id"] = basis.pop("parent_thread_id")
    if (preparation.preparation_id != progress.preparation_id or preparation.route != "integrated"
            or preparation.worker_attempt_id != offer.attempt_id
            or any(preparation.basis.get(field) != value for field, value in basis.items())
            or preparation.packet_path != f"{offer.directory}/packet.json"
            or preparation.result_paths != expected_paths):
        raise RepositoryError("binding_mismatch")
    return repository, preparation


def read_issued_first_turns(scope, progress):
    """Select exact already-issued turns before accessing any host reader."""
    if progress.offer.worker_review is None or progress.preparation_id is None:
        return ()
    offer = progress.offer
    key = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
    _, preparation = _issued_preparation(scope, progress)
    journal = WorkerReviewRepository(scope.paths.worker_review_launch_store(*key, progress.preparation_id))
    launch = _launch(journal, progress, preparation)
    return tuple(_assignment(offer, preparation, slot) for slot in launch.slots if slot.phase == "bound") if launch else ()


def _observe_slots(repo, progress, preparation, launch, records, first_turns, material, supplements):
    offer = progress.offer
    results = progress.settled_results or progress.review_results or (None,) * len(records)
    if len(results) != len(records) or launch is None and any(result is not None for result in results):
        return OriginalReviewSlots("conflict")
    # Persisted boundaries constrain the issued assignment even if the host is offline.
    expected = {}
    for reviewer, boundary, later in supplements:
        if reviewer in expected or boundary == later:
            return OriginalReviewSlots("conflict")
        expected[reviewer] = (boundary, later)
    slots = []
    for number, (record, issued_path, result) in enumerate(
            zip(records, preparation.result_paths, results, strict=True), 1):
        slot = launch.slots[number - 1] if launch else None
        phase = slot.phase if slot else "launch_missing"
        bound = phase == "bound"
        assignment = _assignment(offer, preparation, slot) if bound else None
        later = None
        if bound and assignment.reviewer_id in expected:
            boundary, later = expected.pop(assignment.reviewer_id)
            if boundary != assignment.turn_id:
                return OriginalReviewSlots("conflict")
        attempt = record["attempts"][0]
        publication = attempt["publication"]
        save_phase = publication["state"] if publication else "none"
        binding = record["binding"]
        if ((binding is not None and (not bound or binding != _binding(progress, slot)))
                or (result == "ok" and save_phase != "saved")):
            turn, original, verdict = "conflict", "conflict", None
        else:
            turn = _first_turn_status(assignment, attempt["terminal"], first_turns, later)
            original, verdict = _physical_original(repo, issued_path, publication, material)
        saved_original = None
        if save_phase == "saved" and original == "matched":
            saved_original = SavedSlotOriginal(publication["original"]["digest"], attempt["source_identity"]["message_id"])
        registration = record["registration"]
        slots.append(OriginalReviewSlot(
            number=number, launch_phase=phase, assignment=assignment, first_turn=turn,
            publication=save_phase, original=original, worker_result=result,
            launch_refusal=slot.refusal if slot else None, verdict=verdict if turn == "completed" else None,
            saved_original=saved_original,
            registration=(registration["state"], registration["submission_digest"], registration["receipt_id"]),
        ))
    return OriginalReviewSlots("conflict") if expected else OriginalReviewSlots("observed", tuple(slots))


def observe_original_review_slots(repo, scope, progress, *, first_turns=(), supplements=()):
    """Compare the retained worker's original issuance from an admitted historical binding.

    The caller authenticates the original owner and placement first. Any host
    observations are separate inputs bound to the exact persisted assignment.
    This read checks the original Packet, never the current Git target or
    collection tracking authority. Registration owns its own decision.
    """
    offer = progress.offer
    if offer.worker_review is None:
        return OriginalReviewSlots("not_applicable")
    if progress.preparation_id is None:
        return OriginalReviewSlots("unavailable")
    repo = Path(repo)
    first_turns = tuple(first_turns)
    key = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
    try:
        preparation_repo, preparation = _issued_preparation(scope, progress)
        collection_repo = CollectionRepository(scope.paths.review_answer_collection_store(*key, progress.preparation_id))
        launch_repo = WorkerReviewRepository(scope.paths.worker_review_launch_store(*key, progress.preparation_id))
        launch = _launch(launch_repo, progress, preparation)
        records = collection_repo.read_observation()
        if tuple(record["basis"] for record in records) != preparation.collection_bases:
            return OriginalReviewSlots("conflict")
        paths = (preparation.packet_path, *preparation.result_paths)
        path = files.relative_path(repo, preparation.packet_path)
        with _material_window(path) as material:
            files._require_recovery_ignored(repo, paths)
            if sha256(material.read(path, files.PACKET_LIMIT)).hexdigest() != preparation.packet_digest:
                return OriginalReviewSlots("conflict")
            observed = _observe_slots(repo, progress, preparation, launch, records, first_turns, material, supplements)
            if (preparation_repo.read_issued(progress.preparation_id) != preparation
                    or _launch(launch_repo, progress, preparation) != launch
                    or collection_repo.read_observation() != records):
                return OriginalReviewSlots("unavailable")
            files._require_recovery_ignored(repo, paths)
            material.confirm()
            return observed
    except PermissionError:
        return OriginalReviewSlots("permission_denied")
    except files.HandoffIgnoreUnavailable:
        return OriginalReviewSlots("unavailable")
    except files.HandoffError as error:
        if error.code == "handoff_ignore_required":
            return OriginalReviewSlots("permission_denied", git_ignore_denied=True)
        return OriginalReviewSlots("conflict")
    except RepositoryError as error:
        preserve_resume_contention(error)
        return OriginalReviewSlots("conflict" if error.code == "binding_mismatch" else "unavailable")
    except (AnswerError, TaskValidationError, ValueError):
        return OriginalReviewSlots("conflict")
    except (AttributeError, OSError, PhysicalReadChanged):
        return OriginalReviewSlots("unavailable")
