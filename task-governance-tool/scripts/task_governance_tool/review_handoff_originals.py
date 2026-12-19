"""Exact physical originals with their own Packet and machine sidecar.

Bytes stay in caller-owned ignored files. Returned references are not permission
to register, rewrite originals, resolve Findings, or infer review PASS.
"""

from dataclasses import dataclass, field
import hashlib
from itertools import groupby
import json
import os
from pathlib import Path
from subprocess import TimeoutExpired

from . import review_continuation as values
from . import review_handoff_transport as files, review_session_transport as transport
from .review_results import REVIEW_RESULTS_INPUT_LIMIT, REVIEW_RESULTS_RECEIPT_LIMIT, decode_review_results
from .reviews import ReviewEvidenceError
from .state_paths import StatePathError, observed_path_exists, path_lexically_exists
from .task_values import TaskValidationError, validate_text


@dataclass(frozen=True)
class SavedOriginal:
    packet_path: str
    result_path: str
    raw: bytes = field(repr=False)
    metadata: dict
    sidecar_raw: bytes = field(repr=False)
    bound: transport.BoundResult
    verdict: str
    collected_metadata: dict | None = None
    reviewer_key: str | None = None
    historical_registration: tuple[str, str | None, str | None] | None = field(default=None, compare=False, repr=False)
    required_approval: str | None = None
    _answer: object = field(default=None, repr=False, compare=False)
    _legacy_document: tuple | None = field(default=None, repr=False, compare=False)
    sidecar_path: str | None = field(default=None, repr=False, compare=False)

    def decoded_answer(self):
        """Pure immediate consumption; this is never live source admission."""
        from .review_answer import DecodedAnswer, decode_answer
        if type(self._answer) is DecodedAnswer and self._answer.raw == self.raw:
            return self._answer
        return decode_answer(self.raw)

    def legacy_review(self):
        from copy import deepcopy
        document = self._legacy_document
        if document is None or document[0] != self.raw:
            return decode_review_results(self.raw)["receipts"][0]
        return deepcopy(document[1]["receipts"][0])


@dataclass(frozen=True)
class LegacyInitialOriginals:
    state: str
    packet_path: str
    packet_digest: str
    originals: tuple[tuple[str, str, str], ...] = ()
    required_approvals: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class InitialResultPresence:
    state: str
    packet_path: str
    packet_digest: str
    result_paths: tuple[str, ...]
    absent_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class IssuedOriginal:
    state: str
    identity: tuple[str, str] | None = None
    metadata_digest: str | None = None
    collected_metadata: dict | None = None
    historical_registration: tuple[str, str | None, str | None] | None = None
    required_approval: str | None = None


@dataclass(frozen=True)
class IssuedOriginals:
    preparation_id: str
    continuation_id: str | None
    packet_path: str
    packet_digest: str
    result_paths: tuple[str, ...]
    originals: tuple[IssuedOriginal, ...]


def read_original(repo, packet_path, result_path, *, approvals=(), preparation=None, current=True, historical=False,
                  observe_approval=False):
    """Locate issued material, lending obsolete tracking only to historical reconciliation."""
    packet_file = files.checked_path(repo, packet_path, require_observed_git=historical)
    packet_raw = files.read_bounded(packet_file, files.PACKET_LIMIT)
    packet = files.decode_packet(packet_raw)
    if "review_session_context" not in packet:
        files.fail("review_continuation_unavailable")
    collection = collection_location(repo, packet_path, packet_raw, packet, preparation=preparation,
                                     current=current, result_paths=(result_path,))
    if collection is not None:
        if approvals:
            files.fail()
        resolution, root, bases = collection
        from .review_answer_handoff import service_for
        service = service_for(repo, resolution, root, bases[0], current=current, retained=True, historical=historical)
        if result_path not in service.original_paths:
            files.fail("review_continuation_conflict")
        slot = service.original_paths.index(result_path) + 1
        item = service.readback_items((slot,), historical=True)[0] if historical else service.readback_item(slot)
        return _collected_original(packet_path, result_path, item)
    source = _read_legacy_original(repo, packet_path, result_path, packet_file, packet_raw, packet, approvals,
                                   observe_approval=observe_approval, historical=historical)
    if historical:
        _require_observed_material(repo, (source,))
    return source


def _read_legacy_original(repo, packet_path, result_path, packet_file, packet_raw, packet, approvals, *,
                          observe_approval=False, historical=False):
    result_file = files.checked_path(repo, result_path, require_observed_git=historical)
    raw = files.read_bounded(result_file, REVIEW_RESULTS_INPUT_LIMIT)
    required_approval = None
    if observe_approval and packet["task"]["review_tier"] == 2:
        receipts = decode_review_results(raw)["receipts"]
        if (len(receipts) == 1 and receipts[0]["kind"].strip() == "self_review_fallback"
                and receipts[0]["verdict"].strip() == "pass"):
            # Validate the stored document as a conditional observation. Its
            # consumer must prove actual approval against the bound Receipt.
            required_approval = validate_text("reviewer_key", receipts[0]["reviewer"], required=True, limit=500)
            approvals = (required_approval,)
    normalized = files.validate_results(raw, packet, approvals, original=True)
    sidecar_path = result_path + ".session.json"
    sidecar_file = files.checked_path(repo, sidecar_path, require_observed_git=historical)
    sidecar_raw = files.read_bounded(sidecar_file, files.PACKET_LIMIT)
    metadata = json.loads(sidecar_raw.decode("utf-8"), object_pairs_hook=files.unique_object)
    bound = transport.validate_packet_metadata(packet, metadata, raw)
    if (files.read_bounded(packet_file, files.PACKET_LIMIT) != packet_raw
        or files.read_bounded(result_file, REVIEW_RESULTS_INPUT_LIMIT) != raw
        or files.read_bounded(sidecar_file, files.PACKET_LIMIT) != sidecar_raw):
        files.fail("handoff_file_changed")
    return SavedOriginal(packet_path, result_path, raw, metadata, sidecar_raw, bound,
        normalized["receipts"][0]["verdict"], reviewer_key=normalized["receipts"][0]["reviewer"],
        required_approval=required_approval, _legacy_document=(raw, normalized), sidecar_path=sidecar_path)


def _require_observed_material(repo, sources, *, issued_paths=()):
    """Confirm Git admission for all physical material used by the observation."""
    paths = dict.fromkeys(issued_paths)
    for source in sources:
        paths[source.packet_path] = None
        paths[source.result_path] = None
        if source.sidecar_path is not None:
            paths[source.sidecar_path] = None
    files.require_ignored_material(repo, tuple(paths))


def observe_legacy_initial_originals(repo, original):
    """Read issued legacy locations against an authenticated initial Packet.

    Use the same bounded original and sidecar decoding as the writer and return
    only their location, reviewer and digest. The caller admits the historical
    root and owns later rereads.
    """
    packet_path, packet_digest = original.packet_path, original.packet_digest
    repo = Path(repo)

    def observed(state, sources=(), approvals=()):
        return LegacyInitialOriginals(state, packet_path, packet_digest, tuple(sources), tuple(approvals))

    try:
        if not 1 <= len(original.result_paths) <= REVIEW_RESULTS_RECEIPT_LIMIT:
            files.fail("handoff_path_unsafe")
        packet_file = files.checked_path(repo, packet_path, require_observed_git=True)
        if files.original_absent(packet_file):
            return observed("conflict")
        packet_raw = files.read_bounded(packet_file, files.PACKET_LIMIT)
        packet = files.decode_packet(packet_raw)
        if (hashlib.sha256(packet_raw).hexdigest() != packet_digest
                or packet.get("review_session_context", {}).get("version") != 1):
            return observed("conflict")
        sources = []
        approvals = []
        material = []
        issued = (packet_path, *original.result_paths)
        files.require_ignored_material(repo, issued)
        for result_path in original.result_paths:
            result = files.relative_path(repo, result_path)
            parents = files.observe_parents(result)
            has_result = path_lexically_exists(result)
            has_sidecar = path_lexically_exists(result.with_name(result.name + ".session.json"))
            files.check_parents(parents)
            if has_result != has_sidecar:
                return observed("conflict")
            if has_result:
                source = _read_legacy_original(repo, packet_path, result_path, packet_file, packet_raw, packet, (),
                                               observe_approval=True, historical=True)
                material.append(source)
                binding = source.bound.binding
                sources.append((result_path, binding.session_id, binding.original_result_digest))
                if source.required_approval is not None:
                    approvals.append((result_path, source.required_approval))
        if files.read_bounded(packet_file, files.PACKET_LIMIT) != packet_raw:
            return observed("unavailable")
        _require_observed_material(repo, material, issued_paths=issued)
        return observed("observed", sources, approvals)
    except (OSError, StatePathError, files.HandoffIgnoreUnavailable, TimeoutExpired):
        return observed("unavailable")
    except files.HandoffError as error:
        return observed("unavailable" if error.code == "handoff_file_changed" else "conflict")
    except (ValueError, ReviewEvidenceError, TaskValidationError):
        return observed("conflict")


def observe_initial_result_presence(repo, preparation):
    """Observe paired absence without interpreting a saved answer's protocol.

    Registered locations have their own exact original proof. This observation
    only lets the registration consumer distinguish remaining unused initial
    locations from saved but unregistered material.
    """
    repo = Path(repo)
    packet_path, packet_digest, paths = preparation.packet_path, preparation.packet_digest, preparation.result_paths

    def observed(state, absent=()):
        return InitialResultPresence(state, packet_path, packet_digest, paths, tuple(absent))

    try:
        if not 1 <= len(paths) <= REVIEW_RESULTS_RECEIPT_LIMIT or len(set(paths)) != len(paths):
            return observed("conflict")
        packet_file = files.checked_path(repo, packet_path, require_observed_git=True)
        if files.original_absent(packet_file):
            return observed("conflict")
        raw = files.read_bounded(packet_file, files.PACKET_LIMIT)
        packet = files.decode_packet(raw)
        if (hashlib.sha256(raw).hexdigest() != packet_digest
                or packet.get("review_session_context", {}).get("version") != 1):
            return observed("conflict")
        issued = (packet_path, *paths)
        files.require_ignored_material(repo, issued)
        absent = []
        for path in paths:
            result = files.relative_path(repo, path)
            sidecar = files.relative_path(repo, path + ".session.json")
            if files.original_absent(result) and files.original_absent(sidecar):
                absent.append(path)
        if files.read_bounded(packet_file, files.PACKET_LIMIT) != raw:
            return observed("unavailable")
        files.require_ignored_material(repo, issued)
        return observed("observed", absent)
    except (OSError, StatePathError, files.HandoffIgnoreUnavailable, TimeoutExpired):
        return observed("unavailable")
    except files.HandoffError as error:
        return observed("unavailable" if error.code == "handoff_file_changed" else "conflict")
    except (ValueError, ReviewEvidenceError, TaskValidationError):
        return observed("conflict")


def observe_continued_originals(repo, issued, *, preparation=None):
    """Project issued continuation originals through the existing handoff readers."""
    return _observe_issued_originals(repo, issued, issued.continuation_id, preparation=preparation)


def observe_collected_initial_originals(repo, resolution, preparation):
    """Observe physically issued initial originals without another registration."""
    return _observe_issued_originals(repo, preparation, None, preparation=(resolution, preparation))


def _observe_issued_originals(repo, issued, continuation_id, *, preparation):
    from .review_answer import AnswerError
    from .review_answer_values import source_metadata_projection
    from .review_wait_runtime.review_wait_repository import RepositoryError, preserve_resume_contention

    repo = Path(repo)
    packet_path, packet_digest, paths = issued.packet_path, issued.packet_digest, issued.result_paths
    observed_material = {}

    def observed(result_path):
        try:
            packet_file = files.checked_path(repo, packet_path, require_observed_git=True)
            if files.original_absent(packet_file):
                return IssuedOriginal("conflict")
            packet_raw = files.read_bounded(packet_file, files.PACKET_LIMIT)
            packet = files.decode_packet(packet_raw)
            context = packet.get("review_session_context", {})
            if hashlib.sha256(packet_raw).hexdigest() != packet_digest:
                return IssuedOriginal("conflict")
            if continuation_id is None:
                if context.get("version") != 1 or issued.version != 2:
                    return IssuedOriginal("conflict")
            elif (context.get("version") != 2 or context.get("preparation_id") != issued.preparation_id
                  or context.get("continuation_id") != continuation_id):
                return IssuedOriginal("conflict")
            files.require_ignored_material(repo, (packet_path, result_path))
            result = files.relative_path(repo, result_path)
            if files.original_absent(result):
                return IssuedOriginal("conflict")
            if getattr(issued, "answer_protocol", None) == "legacy":
                if files.original_absent(result.with_name(result.name + ".session.json")):
                    return IssuedOriginal("conflict")
                source = _read_legacy_original(repo, packet_path, result_path, packet_file, packet_raw, packet, (),
                                               observe_approval=True, historical=True)
            else:
                source = read_original(repo, packet_path, result_path, preparation=preparation, current=False, historical=True)
            if files.read_bounded(packet_file, files.PACKET_LIMIT) != packet_raw:
                return IssuedOriginal("unavailable")
            binding = source.bound.binding
            meta = source.collected_metadata
            if meta is None:
                seal, collected = transport.metadata_digest(source.metadata), None
            else:
                seal, collected = None, source_metadata_projection(meta)
            observed_material[result_path] = source
            return IssuedOriginal("observed", (binding.session_id, binding.original_result_digest), seal, collected,
                                  source.historical_registration, source.required_approval)
        except RepositoryError as error:
            preserve_resume_contention(error)
            return IssuedOriginal("unavailable")
        except (OSError, StatePathError, files.HandoffIgnoreUnavailable, TimeoutExpired):
            return IssuedOriginal("unavailable")
        except files.HandoffError as error:
            return IssuedOriginal("unavailable" if error.code == "handoff_file_changed" else "conflict")
        except (AnswerError, ValueError, ReviewEvidenceError, TaskValidationError):
            return IssuedOriginal("conflict")

    originals = tuple(observed(path) for path in paths)
    if observed_material:
        try:
            _require_observed_material(repo, observed_material.values())
        except files.HandoffError as error:
            state = "unavailable" if isinstance(error, files.HandoffIgnoreUnavailable) else "conflict"
            originals = tuple(IssuedOriginal(state) if path in observed_material else original
                              for path, original in zip(paths, originals, strict=True))
    return IssuedOriginals(issued.preparation_id, continuation_id, packet_path, packet_digest, paths, originals)


def _collected_original(packet_path, result_path, item):
    raw, metadata = item.raw, item.metadata
    sealed = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return SavedOriginal(packet_path, result_path, raw, metadata, sealed,
        transport.BoundResult(item.target, item.session_binding), item.answer.payload["verdict"], metadata,
        metadata["binding"]["reviewer_key"], item.historical_registration, _answer=item.answer)


def read_original_batch(repo, packet_path, result_paths, *, approvals=(), preparation=None, current=True, historical=False,
                        observe_approval=False, framing=None):
    """Share one Packet/source lookup with the same admission as single readback."""
    if not 1 <= len(result_paths) <= REVIEW_RESULTS_RECEIPT_LIMIT or len(set(result_paths)) != len(result_paths):
        files.fail()
    if framing is None and (len(result_paths) == 1 or preparation is not None and preparation[1].version != 2):
        return tuple(read_original(repo, packet_path, path, approvals=approvals,
            preparation=preparation, current=current, historical=historical, observe_approval=observe_approval)
                     for path in result_paths)
    packet_file = files.checked_path(repo, packet_path, require_observed_git=historical)
    packet_raw = files.read_bounded(packet_file, files.PACKET_LIMIT)
    packet = files.decode_packet(packet_raw)
    if "review_session_context" not in packet:
        files.fail("review_continuation_unavailable")
    if framing is not None and packet["review_session_context"].get("version") == 2:
        from .review_answer_continuation_preparation import locate_from_preparation
        collection = locate_from_preparation(repo, *preparation, packet_path, packet_raw, packet,
            current=current, result_paths=result_paths, framing=framing)
    else:
        collection = collection_location(repo, packet_path, packet_raw, packet, preparation=preparation,
                                         current=current, result_paths=result_paths)
    if collection is None:
        if framing is not None:
            # The issued transition has already selected the legacy protocol.
            # Keep the per-result Packet, sidecar and byte confirmations.
            sources = tuple(_read_legacy_original(repo, packet_path, path, packet_file, packet_raw, packet,
                approvals, observe_approval=observe_approval, historical=historical) for path in result_paths)
            if historical:
                _require_observed_material(repo, sources)
            return sources
        return tuple(read_original(repo, packet_path, path, approvals=approvals,
            preparation=preparation, current=current, historical=historical, observe_approval=observe_approval)
                     for path in result_paths)
    if approvals:
        files.fail()
    resolution, root, bases = collection
    from .review_answer_handoff import service_for
    service = service_for(repo, resolution, root, bases[0], current=current, retained=True, historical=historical,
                          **({"framing": framing} if framing is not None else {}))
    if any(path not in service.original_paths for path in result_paths):
        files.fail("review_continuation_conflict")
    slots = tuple(service.original_paths.index(path) + 1 for path in result_paths)
    items = service.readback_items(slots, historical=historical)
    if files.read_bounded(packet_file, files.PACKET_LIMIT) != packet_raw:
        files.fail("handoff_file_changed")
    return tuple(_collected_original(packet_path, path, item) for path, item in zip(result_paths, items, strict=True))


def collection_location(repo, packet_path, packet_raw, packet, *, preparation=None, current=True, result_paths=()):
    if packet.get("review_session_context", {}).get("version") == 2:
        from .review_answer_continuation_preparation import locate_continuation
        return locate_continuation(repo, packet_path, packet_raw, packet, admitted=preparation,
                                   current=current, result_paths=result_paths)
    if preparation is not None:
        resolution, root = preparation
        if (root.packet_path != packet_path or root.packet_digest != hashlib.sha256(packet_raw).hexdigest()
                or any(path not in root.result_paths for path in result_paths)):
            files.fail("review_packet_stale")
        return (resolution, root, root.collection_bases) if root.version == 2 else None
    from .review_answer_preparation import locate
    found = locate(repo, packet_path, packet_raw, packet)
    if found is None:
        return None
    resolution, root = found
    return resolution, root, root.collection_bases


def same_original(first, second):
    return (first.packet_path, first.result_path, hashlib.sha256(first.raw).digest(), first.sidecar_raw) == (
        second.packet_path, second.result_path, hashlib.sha256(second.raw).digest(), second.sidecar_raw)


def source_locations(preparation_id, initial, transitions):
    """List admitted source locations in the order used by legacy transport."""
    locations = [(initial.packet_path, path) for path in initial.result_paths]
    for row in transitions:
        if row.preparation_id == preparation_id and row.phase in ("prepared", "published"):
            locations.extend((row.packet_path, path) for path in row.result_paths)
    return tuple(locations)


def read_sources(repo, root, transitions, *, resolution=None, registered_state=None):
    """Read saved originals from admitted locations, without discovering files.

    The caller supplies validated structural records under its own admission.
    A sidecar without its original is interrupted-save residue, never absence.
    Same-Packet slots share readback, never a writer or a subsequent admission.
    """
    sources = []
    retired = set()
    historical = registered_state is not None
    if any(row.rejected_answer_replacement is not None for row in transitions):
        if resolution is None:
            files.fail("review_continuation_unavailable")
        from .review_answer_rejection import retired_locations
        from .review_continuation_handoff_repository import read_state
        from .session_identity import CallerIdentity
        state = registered_state if historical else read_state(
            resolution.target, root.basis["task_id"], CallerIdentity(root.basis["parent_session_id"]))
        retired = retired_locations(root, transitions, state, repo=repo, resolution=resolution, current=not historical)
    from .review_answer_continuation_preparation import FramingHistory
    framing = FramingHistory(resolution, root) if resolution is not None else None
    locations = source_locations(root.preparation_id, root, transitions)
    for packet, group in groupby(locations, key=lambda pair: pair[0]):
        present = []
        for location in group:
            if location in retired:
                continue
            result = location[1]
            if path_lexically_exists(files.relative_path(repo, result)):
                present.append(result)
            elif path_lexically_exists(files.relative_path(repo, result + ".session.json")):
                files.fail("handoff_file_changed")
        if present:
            sources.extend(read_original_batch(repo, packet, tuple(present), current=not historical,
                historical=historical, preparation=(resolution, root) if resolution is not None else None,
                framing=framing if packet != root.packet_path else None))
    if framing is not None:
        framing.confirm()
    return sources


def compose_inventory(repo, root, record, state, sources, packet_path, originals, approvals=(), *, resolution=None,
                      historical=False):
    """Frame complete selected/captured/retained originals for either route.

    Callers supply the same validated native snapshot and own their distinct
    admission/renewal boundaries. This function takes no lease or SQLite
    connection, grants no effect authority, and uses no completion judgment.
    Exact original bytes and sidecars remain attached to their own Packet.
    """
    selected = read_original_batch(repo, packet_path, originals, approvals=approvals,
        preparation=(resolution, root) if resolution is not None else None, current=not historical, historical=historical)
    if (any(source.collected_metadata is not None for source in (*selected, *sources))
        or getattr(state, "collected_captures", {}).get(record.continuation_id)):
        from .review_answer_originals import compose_collected_inventory
        return compose_collected_inventory(repo, root, record, state, sources, selected, historical=historical)
    if tuple(source.bound.binding.session_id for source in selected) != tuple(choice.session_id for choice in record.selected):
        files.fail("review_continuation_conflict")
    captures = tuple(values.RetainedOriginal(**{key: row[key] for key in values.RetainedOriginal.__dataclass_fields__})
        for row in state.captures[record.continuation_id])
    needed = {capture.session_id: capture for capture in captures}
    selected_actors = {choice.session_id for choice in record.selected}
    registered_actors = {node.session_id for node in state.heads}
    retained = []
    for source in sources:
        actor = source.bound.binding.session_id
        if actor in selected_actors:
            continue
        capture = needed.get(actor)
        if capture is not None:
            if (source.bound.continuation is not None and source.bound.continuation.identity.continuation_id == capture.prior_continuation_id
                and source.bound.binding.original_result_digest == capture.original_result_digest
                and transport.metadata_digest(source.metadata) == capture.metadata_digest):
                retained.append(source)
                del needed[actor]
        elif actor not in registered_actors:
            if source.bound.continuation is not None or actor in {row.bound.binding.session_id for row in retained}:
                files.fail("review_continuation_conflict")
            retained.append(source)
    if needed:
        files.fail("review_continuation_original_registration_required")
    supplied = [*retained, *selected]
    actors = {source.bound.binding.session_id for source in supplied}
    ids = tuple(sorted(node.receipt_id for node in state.heads if node.session_id not in selected_actors and node.session_id not in actors))
    if len(supplied) + len(ids) < len(root.result_paths):
        files.fail("review_continuation_original_registration_required")
    identity = transport.ContinuationIdentity(record.preparation_id, record.continuation_id, record.sequence)
    framed = transport.frame_submission([source.raw for source in supplied], [source.metadata for source in supplied],
        continuation=identity, retained_receipt_ids=ids, retained_originals=captures)
    return framed, tuple(supplied), ids


def submission(repo, packet_path, originals, approvals=()):
    """Confirm the complete saved handoff before any registration dispatch.

    The caller need not separately retrieve save acknowledgements or originals.
    This observes the files now; it does not infer a past save/child outcome.
    """
    if not 1 <= len(originals) <= REVIEW_RESULTS_RECEIPT_LIMIT:
        files.fail()
    packet_file = files.checked_path(repo, packet_path)
    packet_raw = files.read_bounded(packet_file, files.PACKET_LIMIT)
    packet = files.decode_packet(packet_raw)
    if packet.get("review_session_context", {}).get("version") == 2:
        from task_governance_tool.review_handoff_continuation import assemble_submission
        return assemble_submission(repo, packet_path, originals, approvals)
    from .review_answer_preparation import locate
    collection = locate(repo, packet_path, packet_raw, packet)
    if collection is not None:
        if approvals:
            files.fail()
        from .review_answer_handoff import initial_submission
        resolution, root = collection
        return initial_submission(repo, root, resolution, originals)
    paths = [files.checked_path(repo, item) for item in originals]
    if len(set(os.path.normcase(str(path)) for path in paths)) != len(paths):
        files.fail()
    documents = [files.read_bounded(path, REVIEW_RESULTS_INPUT_LIMIT) for path in paths]
    if any(not raw.lstrip().startswith(b"{") for raw in documents):
        files.fail()
    framed = b"[" + b",".join(documents) + b"]"
    payload = files.validate_results(framed, packet, approvals)
    binding_files = [(files.checked_path if "review_session_context" in packet else files.relative_path)(
        repo, item + ".session.json") for item in originals]
    binding_documents = []
    if "review_session_context" in packet:
        for path, raw in zip(binding_files, documents):
            binding_raw = files.read_bounded(path, files.PACKET_LIMIT)
            metadata = json.loads(binding_raw.decode("utf-8"), object_pairs_hook=files.unique_object)
            transport.validate_metadata(metadata, raw)
            context = {key: metadata[key] for key in ("version", "project_id", "execution_id")}
            if context != packet["review_session_context"]:
                files.fail("review_target_mismatch")
            binding_documents.append((binding_raw, metadata))
        framed = transport.frame_submission(documents, [metadata for _, metadata in binding_documents])
    elif any(observed_path_exists(path, follow_symlinks=False) for path in binding_files):
        files.fail("handoff_invalid_input")
    if files.read_bounded(packet_file, files.PACKET_LIMIT) != packet_raw:
        files.fail("handoff_file_changed")
    for path, raw in zip(paths, documents):
        if files.read_bounded(path, REVIEW_RESULTS_INPUT_LIMIT) != raw:
            files.fail("handoff_file_changed")
    for path, (raw, _) in zip(binding_files, binding_documents):
        if files.read_bounded(path, files.PACKET_LIMIT) != raw:
            files.fail("handoff_file_changed")
    return payload["task_id"], framed
