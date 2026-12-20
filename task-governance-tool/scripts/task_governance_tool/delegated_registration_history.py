"""Observe historical review registrations without admitting or replaying a writer."""

from dataclasses import dataclass, field, replace
import sqlite3

from . import review_continuation as continuation
from .review_answer import AnswerError
from .review_answer_repository import (
    historical_registration_candidates, historical_registration_receipts, observe_historical_registration_receipts, read_registration,
    replacement_has_old_dispatch,
)
from .review_answer_rejection import validate_replacement_fence
from .review_answer_transport import extended_source_order, historical_registration_matches
from .review_answer_values import WORKER_ADAPTER
from .review_continuation_registration_repository import retained_head_receipt_ids
from .review_continuation_repository import read_judgments, read_original_sources, validate_historical_continuations
from .review_handoff_originals import source_locations
from .review_handoff_transport import HandoffError
from .review_wait_runtime.review_wait_repository import RepositoryError, preserve_resume_contention
from .storage import StorageError
from .task_values import TaskValidationError
from .verification_runner_repository import original_binding_exists, read_generation_manifest


_TARGET_KEYS = ("project_id", "task_id", "target_generation")
_HOST_KEYS = ("reviewer_session_id", "turn_id", "message_id")


@dataclass(frozen=True)
class LegacyRoundInventory:
    original_locations: tuple[tuple[str, str], ...]
    retained_receipt_ids: tuple[str, ...]


@dataclass(frozen=True)
class RegistrationRound:
    sequence: int
    continuation_id: str | None
    state: str
    receipt_ids: tuple[str, ...] = ()
    legacy_inventory: LegacyRoundInventory | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class OriginalRegistrations:
    state: str
    reason: str | None = None
    native_receipt_ids: tuple[str, ...] = ()
    rounds: tuple[RegistrationRound, ...] = ()
    initial_results: tuple[tuple[str, str], ...] = ()
    effective_results: tuple[tuple[str, str], ...] = ()
    registered_initial_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class _RetirementChain:
    terminal_id: str
    healthy: dict[str, tuple[dict, str]]


class _RegistrationMismatch(ValueError):
    pass


class _RegistrationUnavailable(ValueError):
    pass


class _LegacyBatchAttributionUnproven(ValueError):
    pass


def _match(condition):
    if not condition:
        raise _RegistrationMismatch()


def _target_basis(basis):
    result = dict(basis)
    result["parent_thread_id"] = result.pop("parent_session_id")
    return result


def _match_basis(connection, key, basis, manifest):
    _match(tuple(basis[name] for name in _TARGET_KEYS) == key and manifest is not None)
    _match(basis["contract_revision"] == manifest.contract_revision and all(basis[name] == manifest.row[name]
        for name in ("target_kind", "target_value", "target_base_revision", "artifact_manifest_id",
                     "authority_snapshot_id", "acceptance_criterion_id", "verification_criterion_id")))
    _match(original_binding_exists(connection, _target_basis(basis)))


def _historical_finalization_matches(connection, key, operation):
    basis = operation.basis
    manifest = read_generation_manifest(connection, *key)
    return (manifest is not None and tuple(basis[name] for name in _TARGET_KEYS) == key
            and basis["contract_revision"] == manifest.contract_revision
            and all(basis[name] == manifest.row[name] for name in (
                "target_kind", "target_value", "target_base_revision", "artifact_manifest_id"))
            and original_binding_exists(connection, basis))


def _read_batches(connection, key, selectors, receipts):
    batches = {}
    consumed = set()
    for preparation_id, digest in selectors:
        result = read_registration(connection, project_id=key[0], task_id=key[1],
                                   preparation_id=preparation_id, submission_digest=digest)
        if result["status"] == "unknown":
            raise _RegistrationUnavailable()
        _match(result["status"] == "recorded")
        entries = tuple(result["entries"])
        ids = {entry["receipt_id"] for entry in entries}
        _match(ids <= receipts.keys() and not ids & consumed and len(ids) == len(entries))
        _match([entry["slot"] for entry in entries] == list(range(1, len(entries) + 1)))
        _match(all(entry["target"]["generation"] == key[2] and entry["target"] == entries[0]["target"]
                   and entry["contract_revision"] == entries[0]["contract_revision"] for entry in entries))
        consumed.update(ids)
        batches[(preparation_id, digest)] = entries
    _match(all(receipt.host is None or rid in consumed for rid, receipt in receipts.items()))
    return batches


def _operations(key, basis, preparation, rounds, requests, records):
    if preparation is not None:
        _match(tuple(preparation.basis[name] for name in _TARGET_KEYS) == key)
    if rounds:
        original = rounds[0]
        _match(original.continuation_id is None and original.continuation_sequence == 0)
        _match(tuple(original.basis[name] for name in _TARGET_KEYS) == key)
        if basis is not None:
            _match(all(original.basis[name] == value for name, value in _target_basis(basis).items()
                       if name in original.basis))
        if preparation is not None:
            _match(preparation.route == "integrated" and (original.packet_path, original.packet_digest,
                original.result_paths) == (preparation.packet_path, preparation.packet_digest, preparation.result_paths))
    by_id = {record.continuation_id: record for record in records}
    request_by_id = {row.continuation_id: row for row in requests}
    _match(len(request_by_id) == len(requests))
    for index, row in enumerate(rounds[1:], 1):
        native, request = by_id.get(row.continuation_id), request_by_id.get(row.continuation_id)
        _match(native is not None and native.route == "integrated" and row.continuation_sequence == index
               and row.preparation_id == native.preparation_id and row.continuation_sequence == native.sequence
               and row.active_sessions == tuple(choice.session_id for choice in native.selected))
        if request is not None:
            _match((row.packet_path, row.packet_digest, row.result_paths)
                   == (request.packet_path, request.packet_digest, request.result_paths))
    for request in requests:
        native = by_id.get(request.continuation_id)
        _match(native is not None and request.preparation_id == native.preparation_id
               and request.continuation_sequence == native.sequence and request.basis_digest == continuation.basis_digest(native.basis)
               and request.selection_digest == continuation.selection_digest(native.selected))
    return request_by_id


def _actor_digest(receipt):
    binding = receipt.binding
    return binding.session_id, binding.original_result_digest


def _bound_receipts(receipts, basis):
    return {rid: receipt for rid, receipt in receipts.items() if receipt.binding is not None
            and receipt.binding.binding_source == "handoff"
            and (basis is None or receipt.binding.execution_id == basis["execution_id"])}


def _source_registration(state, submission_digest, receipt_id):
    _match(historical_registration_matches(state, submission_digest, receipt_id))


def _slot_registration(entry, receipt, slot, capture_binding=None):
    assigned, original = slot.assignment, slot.saved_original
    _match(assigned is not None and original is not None
           and receipt.host["slot"] == slot.number and slot.first_turn == "completed"
           and slot.publication == "saved" and slot.original == "matched"
           and assigned.preparation_id == entry["source_preparation_id"]
           and assigned.reviewer_id == entry["reviewer_session_id"] and assigned.turn_id == entry["turn_id"]
           and assigned.project_path_hash == receipt.collection_basis["execution_basis"]["project_path_hash"]
           and original.message_id == entry["message_id"] and original.digest == entry["original_digest"]
           and receipt.collection_basis["request_digest"] == assigned.request_digest)
    if capture_binding is not None:
        _match(capture_binding["tracking"]["dispatch_id"] == assigned.dispatch_id)
    _source_registration(slot.registration, entry["submission_digest"], entry["receipt_id"])


def _source_record(entry, receipt, collection):
    source = collection[receipt.host["slot"] - 1]
    evidence = source["attempts"][receipt.host["attempt"]]
    saved = evidence["publication"]
    _match(source["basis"] == receipt.collection_basis and saved is not None and saved["state"] == "saved"
           and saved["original"]["digest"] == entry["original_digest"] and evidence["terminal"] == "completed"
           and all(evidence["source_identity"][key] == entry[key] for key in _HOST_KEYS))
    registration = source["registration"]
    _source_registration((registration["state"], registration["submission_digest"], registration["receipt_id"]),
                         entry["submission_digest"], entry["receipt_id"])


def _match_initial_source(entry, receipt, preparation, original, slots, collections, collected_initial,
                          captured_metadata=None):
    number, source = receipt.host["slot"], receipt.collection_basis
    if preparation is not None:
        _match(source == preparation.collection_bases[number - 1])
    if original is not None:
        _match(source["packet_digest"] == "sha256:" + original.packet_digest)
    if receipt.host["binding_source"]["adapter"] == WORKER_ADAPTER:
        if slots is not None:
            _match(not slots.git_ignore_denied)
        if slots is None or slots.state in {"unavailable", "permission_denied"}:
            raise _RegistrationUnavailable()
        _match(slots.state == "observed")
        slot = slots.slots[number - 1]
        if slot.first_turn in {"unknown", "unavailable", "permission_denied"} or slot.original in {"unavailable", "permission_denied"}:
            raise _RegistrationUnavailable()
        _slot_registration(entry, receipt, slot, captured_metadata["binding"] if captured_metadata is not None else None)
        return
    _issued_location(collected_initial, preparation or original, entry["source_preparation_id"], None,
                     number, receipt, packet_digest=source["packet_digest"],
                     binding=_collected_binding(entry), captured_metadata=captured_metadata,
                     registration=(entry["submission_digest"], entry["receipt_id"]))
    if None in collections:
        _source_record(entry, receipt, collections[None])


def _match_initial_sources(entries, receipts, preparation, operation, slots, collections, collected_initial):
    if not entries:
        return
    adapters = set()
    origins = set()
    for entry in entries:
        receipt = receipts.get(entry["receipt_id"])
        _match(entry["source_continuation_id"] is None and receipt is not None and receipt.collection_basis is not None
               and receipt.host["slot"] == entry["slot"])
        _match_initial_source(entry, receipt, preparation, operation, slots, collections, collected_initial)
        adapters.add(receipt.host["binding_source"]["adapter"])
        origins.add(entry["source_preparation_id"])
    _match(len(adapters) == len(origins) == 1)
    _match(len(entries) == _issued_result_count(origins.pop(), preparation or operation, slots, collected_initial))
    if preparation is not None and operation is not None:
        _match(len(entries) == len(operation.result_paths))


def _issued_result_count(preparation_id, original, slots, collected_initial):
    counts = []
    if original is not None:
        counts.append(len(original.result_paths))
    if collected_initial is not None:
        _match((collected_initial.preparation_id, collected_initial.continuation_id) == (preparation_id, None)
               and len(collected_initial.result_paths) == len(set(collected_initial.result_paths))
               and len(collected_initial.originals) == len(collected_initial.result_paths))
        counts.append(len(collected_initial.result_paths))
    if slots is not None and slots.state == "observed":
        _match(all(slot.number == number and (slot.assignment is None or slot.assignment.preparation_id == preparation_id)
                   for number, slot in enumerate(slots.slots, 1)))
        counts.append(len(slots.slots))
    if not counts:
        raise _RegistrationUnavailable()
    _match(counts[0] > 0 and all(count == counts[0] for count in counts))
    return counts[0]


def _require_legacy_initial(legacy_initial, original):
    if original is None or legacy_initial is None or legacy_initial.state == "unavailable":
        raise _RegistrationUnavailable()
    _match(legacy_initial.state == "observed" and
           (legacy_initial.packet_path, legacy_initial.packet_digest) == (original.packet_path, original.packet_digest))


def _legacy_initial_location(legacy_initial, original, receipt):
    _require_legacy_initial(legacy_initial, original)
    identity = _actor_digest(receipt)
    related = [path for path, reviewer, digest in legacy_initial.originals if (reviewer, digest) == identity]
    _match(len(related) == 1 and related[0] in original.result_paths)
    path = related[0]
    required_approval = dict(legacy_initial.required_approvals).get(path)
    if required_approval is not None:
        _match(receipt.approves_legacy_original(required_approval, identity))
    return path


def _legacy_initial_candidates(legacy_initial, original, receipts):
    if not receipts:
        return {}
    _require_legacy_initial(legacy_initial, original)
    issued = legacy_initial.originals
    actors = {actor for _, actor, _ in issued}
    complete = len(actors) == len(issued) and tuple(path for path, _, _ in issued) == original.result_paths
    matched = {}
    for rid, receipt in receipts.items():
        identity = _actor_digest(receipt)
        # Only a complete observed roster can exclude a Receipt's actor.
        # A known actor with the wrong digest is still a conflict.
        if complete and identity[0] not in actors:
            continue
        _legacy_initial_location(legacy_initial, original, receipt)
        matched[rid] = identity
    return matched


def _collected_binding(entry):
    return entry["basis_digest"], entry["turn_id"], entry["message_id"], entry["payload_digest"]


def _issued_location(source, issued, preparation_id, origin, slot, receipt, *, packet_digest=None,
                     seal=None, binding=None, captured_metadata=None, registration=None):
    if source is None:
        raise _RegistrationUnavailable()
    _match((source.preparation_id, source.continuation_id) == (preparation_id, origin)
           and len(source.originals) == len(source.result_paths) == len(set(source.result_paths))
           and 1 <= slot <= len(source.result_paths))
    if issued is not None:
        _match((source.packet_path, source.packet_digest, source.result_paths)
               == (issued.packet_path, issued.packet_digest, issued.result_paths))
    if packet_digest is not None:
        _match(packet_digest == "sha256:" + source.packet_digest)
    proof = source.originals[slot - 1]
    if proof.state == "unavailable":
        raise _RegistrationUnavailable()
    _match(proof.state == "observed" and proof.identity == _actor_digest(receipt))
    if proof.required_approval is not None:
        _match(receipt.approves_legacy_original(proof.required_approval, proof.identity))
    metadata = proof.collected_metadata
    if binding is None:
        _match(metadata is None)
    else:
        _match(metadata is not None and (metadata["binding"]["basis_digest"], metadata["source_identity"]["turn_id"],
            metadata["source_identity"]["message_id"], metadata["original"]["payload_digest"]) == binding)
        if captured_metadata is not None:
            _match(metadata == captured_metadata)
    if seal is not None:
        _match(proof.metadata_digest == seal.removeprefix("sha256:"))
    if proof.historical_registration is not None:
        _match(registration is not None)
        _source_registration(proof.historical_registration, *registration)
    return source.packet_path, source.result_paths[slot - 1]


def _match_original_locations(operation, original, requests, sources, source_receipts, legacy_initial, confirmed, *,
                              legacy_order=False):
    legacy_locations = {index: _legacy_initial_location(legacy_initial, original, receipt)
                        for index, ((origin, slot, _digest), receipt) in enumerate(zip(sources, source_receipts, strict=True))
                        if origin is None and slot is None}
    if operation is None or not operation.originals:
        return
    _match(original is not None and len(sources) == len(operation.original_locations)
           and len(set(operation.original_locations)) == len(sources))
    for index, ((origin, slot, digest), (packet, result)) in enumerate(zip(
            sources, operation.original_locations, strict=True)):
        if origin is not None:
            _match(confirmed[index] == (packet, result))
            continue
        _match(packet == original.packet_path and result in original.result_paths)
        if slot is not None:
            _match(1 <= slot <= len(original.result_paths) and result == original.result_paths[slot - 1])
        else:
            _match(legacy_locations.get(index) == result)
        if digest is not None:
            _match(digest == "sha256:" + original.packet_digest)

    if legacy_order:
        # The legacy writer scans previous publications, then adds selected
        # originals. A collected dispatch already supplies its exact order.
        prior = tuple(row for row in requests.values() if row.preparation_id == operation.preparation_id
                      and row.continuation_sequence < operation.continuation_sequence and row.phase in {"prepared", "published"})
        order = (*source_locations(operation.preparation_id, original, prior),
                 *((operation.packet_path, path) for path in operation.result_paths))
        positions = {location: index for index, location in enumerate(order)}
        _match(len(positions) == len(order)
               and operation.original_locations == tuple(sorted(operation.original_locations, key=positions.__getitem__)))


def _match_continued_sources(connection, record, entries, receipts, preparation, original, operation, requests, slots,
                             collections, issued_slots, legacy_initial, continued, issued_rounds, collected_initial,
                             selected_history):
    selected = issued_slots[record.continuation_id]
    origins = read_original_sources(connection, record.continuation_id, selected)
    legacy = {item["session_id"]: item for item in origins.legacy_captures}
    collected = {item["capture_identity"]["session_id"]: item for item in origins.collected_captures}
    _match(origins.continuations.keys() <= {entry["reviewer_session_id"] for entry in entries})
    actors = tuple(entry["reviewer_session_id"] for entry in entries)
    _match(len(set(actors)) == len(actors))
    late_actors = set(actors) - origins.continuations.keys()
    if late_actors:
        _match(not late_actors & selected_history)
        uses = tuple(("selected" if actor in selected else "captured" if actor in origins.continuations else "initial",
                      actor) for actor in actors)
        _match(extended_source_order(uses))
    initial = {}
    locations = []
    source_receipts = []
    confirmed = {}
    for entry in entries:
        receipt = receipts[entry["receipt_id"]]
        actor = entry["reviewer_session_id"]
        origin = origins.continuations.get(actor)
        capture = collected.get(actor)
        _match(entry["source_continuation_id"] == origin)
        if capture is not None:
            source = capture["capture_identity"]
            _match(entry["slot"] == source["consumer_slot"] and receipt.host["slot"] == source["source_slot"]
                   and entry["basis_digest"] == source["source_basis_digest"]
                   and entry["original_digest"] == source["original_digest"])
        elif actor in legacy:
            _match(entry["original_digest"] == "sha256:" + legacy[actor]["original_result_digest"])
        elif actor in selected and receipt.host is not None:
            source_slot = selected[actor]
            _match(receipt.host["slot"] == entry["slot"] == source_slot)
            if operation is not None:
                _match(receipt.collection_basis["packet_digest"] == "sha256:" + operation.packet_digest)
        source_receipts.append(receipt)
        if origin is not None:
            _match(actor in issued_slots[origin])
            source_slot = issued_slots[origin][actor]
            seal = None
            binding = None
            if receipt.host is not None:
                _match(receipt.host["slot"] == source_slot)
                binding = _collected_binding(entry)
            elif actor in legacy:
                seal = legacy[actor]["metadata_digest"]
            confirmed[len(locations)] = _issued_location(continued.get(origin), issued_rounds.get(origin), record.preparation_id,
                origin, source_slot, receipt, packet_digest=receipt.collection_basis["packet_digest"] if binding else None,
                seal=seal, binding=binding, captured_metadata=capture["source_metadata"] if capture is not None else None,
                registration=(entry["submission_digest"], entry["receipt_id"]) if binding else None)
        if receipt.host is None:
            locations.append((origin, issued_slots[origin][actor] if origin is not None else None, None))
            continue
        locations.append((origin, receipt.host["slot"], receipt.collection_basis["packet_digest"]))
        _match(entry["source_preparation_id"] == record.preparation_id)
        if origin in requests:
            source_slot = receipt.host["slot"]
            request = requests[origin]
            _match(request.collection_basis_digests[source_slot - 1] == entry["basis_digest"]
                   and receipt.collection_basis["packet_digest"] == "sha256:" + request.packet_digest)
        if origin is not None and origin in collections:
            _source_record(entry, receipt, collections[origin])
        if origin is None:
            _match_initial_source(entry, receipt, preparation, original, slots, collections, collected_initial,
                                  capture["source_metadata"] if capture is not None else None)
            number = receipt.host["slot"]
            _match(number not in initial)
            initial[number] = (entry["submission_digest"], entry["receipt_id"])
    _match_original_locations(operation, original, requests, locations, source_receipts, legacy_initial, confirmed)
    return initial


def _initial_registration(native, operation, candidates, judgments, legacy_initial):
    if native:
        return tuple(entry["receipt_id"] for entry in native)
    if operation is None or not operation.originals:
        return ()
    # An older legacy-only writer may have no dispatch inventory. Match
    # immutable handoff bindings by original, retaining the saved order.
    result = []
    for original in operation.originals:
        matches = [rid for rid, receipt in candidates.items()
                   if receipt.host is None and _actor_digest(receipt) == original
                   and (rid not in judgments or judgments[rid].continuation_id is None)]
        _match(len(matches) <= 1)
        result.extend(matches)
    _match(not result or len(result) == len(operation.originals))
    if result:
        if legacy_initial is None or legacy_initial.state == "unavailable":
            raise _RegistrationUnavailable()
        _match(legacy_initial.state == "observed"
               and (legacy_initial.packet_path, legacy_initial.packet_digest) == (operation.packet_path, operation.packet_digest)
               and tuple(path for path, _, _ in legacy_initial.originals) == operation.result_paths
               and tuple((actor, digest) for _, actor, digest in legacy_initial.originals) == operation.originals)
        for rid in result:
            _legacy_initial_location(legacy_initial, operation, candidates[rid])
    return tuple(result)


def _manual_legacy_initial(preparation, legacy_initial, receipts, judgments, records, explained_ids, *, proven_retained_ids=frozenset()):
    if preparation is not None and preparation.version != 1:
        return ()
    possible = {rid: receipt for rid, receipt in receipts.items()
                  if receipt.host is None and rid not in explained_ids
                  and (rid not in judgments or judgments[rid].continuation_id is None)}
    if not possible.keys() - proven_retained_ids:
        return ()
    if preparation is None:
        raise _LegacyBatchAttributionUnproven()
    candidates = _legacy_initial_candidates(legacy_initial, preparation, possible)
    # Independently proven retained judgments need no further attribution.
    # They still count toward the issued batch if an unproven original remains.
    if not candidates.keys() - proven_retained_ids:
        return ()
    # A legacy continuation can publish an unselected initial source without
    # recording membership. A typed reassessment proves that its prior Receipt
    # already existed. Receipts inserted through that prior's position also
    # precede this round. Check earlier rounds before using a later prior.
    unproven = candidates.copy()
    for record in records:
        if record.state != "registered":
            continue
        selected = {actor: rid for actor, rid, _ in record.results}
        prior_orders = [receipts[choice.prior_receipt_id].storage_order for choice in record.selected
                        if choice.action == "reassess" and choice.prior_receipt_id in receipts
                        and judgments[selected[choice.session_id]].prior_receipt_id == choice.prior_receipt_id]
        if prior_orders:
            boundary = max(prior_orders)
            unproven = {rid: identity for rid, identity in unproven.items() if receipts[rid].storage_order > boundary}
        if any(rid not in explained_ids for _, rid, _ in record.results) and any(
                actor not in selected for actor, _ in unproven.values()):
            raise _LegacyBatchAttributionUnproven()
    originals = legacy_initial.originals
    _match(tuple(path for path, _, _ in originals) == preparation.result_paths)
    ids = {identity: rid for rid, identity in candidates.items()}
    issued = tuple((actor, digest) for _, actor, digest in originals)
    if len(ids) != len(candidates) or len({actor for actor, _ in issued}) != len(issued) or set(ids) != set(issued):
        raise _LegacyBatchAttributionUnproven()
    return tuple(ids[identity] for identity in issued)


def read_manual_legacy_initial(connection, basis, preparation, legacy_initial, records, explained_ids, proven_retained_ids,
                               *, on_unproven=None, inventory=None):
    """Recheck the native registrations of a manually submitted legacy initial round."""
    if preparation is not None and preparation.version != 1:
        return ()
    key = tuple(basis[name] for name in _TARGET_KEYS)
    project, task, generation = key
    try:
        if inventory is None:
            inventory = historical_registration_candidates(connection, task, generation, generation)
        _match(inventory.problem is None)
        candidates, selectors = inventory.select(connection, task, generation)
        if not candidates and not selectors:
            return ()
        receipts = historical_registration_receipts(connection, project, task, candidates)
        _match(receipts.keys() == set(candidates) and all(receipt.generation == generation for receipt in receipts.values()))
        batches = _read_batches(connection, key, selectors, receipts)
        bound = _bound_receipts(receipts, basis)
        dispatched = {entry["receipt_id"] for batch in batches.values() for entry in batch}
        already_proven = explained_ids | dispatched | proven_retained_ids
        pending = {rid for rid, receipt in bound.items() if rid not in already_proven and receipt.host is None}
        if not pending:
            return ()
        nodes = {node.receipt_id: node for node in read_judgments(connection, basis=preparation.basis,
                 _validated_continuations=records)} if preparation is not None else {}
        ids = _manual_legacy_initial(preparation, legacy_initial, bound, nodes, records, explained_ids | dispatched,
                                     proven_retained_ids=proven_retained_ids)
        _match(not ids or all(nodes[rid].quality_basis == continuation.quality_identity(preparation.basis) for rid in ids))
        return tuple((rid, receipts[rid], nodes[rid]) for rid in ids)
    except _LegacyBatchAttributionUnproven:
        if on_unproven is not None:
            on_unproven()
        return None
    except (StorageError, sqlite3.Error, RepositoryError, AnswerError, HandoffError, TaskValidationError,
            ValueError, KeyError, IndexError, TypeError) as error:
        preserve_resume_contention(error)
        return None


def _legacy_continued_registration(connection, record, operation, original, requests, receipts, judgments, issued_slots,
                                   legacy_initial, seen_registrations, continued, issued_rounds):
    selected = {actor: rid for actor, rid, _ in record.results}
    sources = read_original_sources(connection, record.continuation_id, selected)
    captured = {row["session_id"]: row for row in sources.legacy_captures}
    captures = {actor: row["result_receipt_id"] for actor, row in captured.items()}
    _match(not sources.collected_captures and selected and not selected.keys() & captures.keys())
    required = {**selected, **captures}
    _match(all(rid in receipts and receipts[rid].host is None
               and receipts[rid].binding.session_id == actor
               and judgments[rid].continuation_id == sources.continuations[actor] for actor, rid in required.items()))
    native_ids = set(required.values())
    if operation is None or not operation.originals:
        issued = {}
        for actor, rid in required.items():
            origin = sources.continuations[actor]
            location = _issued_location(continued.get(origin), issued_rounds.get(origin), record.preparation_id, origin,
                                        issued_slots[origin][actor], receipts[rid],
                                        seal=captured[actor]["metadata_digest"] if actor in captured else None)
            _match(location not in issued)
            issued[location] = rid
        # A pure legacy writer has no dispatch membership for an unselected
        # initial Receipt. Insertion order can exclude a later Receipt, but
        # cannot tell whether an earlier Receipt came from this transaction.
        latest = max(receipts[rid].storage_order for rid in native_ids)
        possible = {rid: receipt for rid, receipt in receipts.items()
                            if rid not in seen_registrations and receipt.host is None
                            and receipt.storage_order < latest and judgments[rid].continuation_id is None}
        unknown_initials = possible
        if legacy_initial is not None and original is not None:
            unknown_initials = _legacy_initial_candidates(legacy_initial, original, possible)
        standalone = possible.keys() - unknown_initials.keys()
        retained = prior_retained_receipts(record, native_ids, native_ids, receipts, judgments.values())
        if original is None or unknown_initials or not retained <= seen_registrations | standalone:
            raise _LegacyBatchAttributionUnproven()
        order = source_locations(record.preparation_id, original, requests.values())
        locations = tuple(location for location in order if location in issued)
        if len(locations) != len(set(locations)) or len(locations) != len(issued):
            return tuple(required.values()), native_ids, ()
        return tuple(issued[location] for location in locations), native_ids, locations

    locations = []
    ids = []
    seen = set()
    confirmed = {}
    for actor, digest in operation.originals:
        _match(actor not in seen)
        seen.add(actor)
        origin = sources.continuations.get(actor)
        locations.append((origin, issued_slots[origin][actor] if origin is not None else None, None))
        matches = [rid for rid, receipt in receipts.items() if receipt.host is None
                   and _actor_digest(receipt) == (actor, digest) and judgments[rid].continuation_id == origin]
        _match(len(matches) == 1 and (actor not in required or matches[0] == required[actor]))
        if origin is not None:
            confirmed[len(ids)] = _issued_location(continued.get(origin), issued_rounds.get(origin), record.preparation_id,
                origin, issued_slots[origin][actor], receipts[matches[0]],
                seal=captured[actor]["metadata_digest"] if actor in captured else None)
        ids.append(matches[0])
    _match(native_ids <= set(ids))
    _match_original_locations(operation, original, requests, locations,
                              tuple(receipts[rid] for rid in ids), legacy_initial, confirmed, legacy_order=True)
    return tuple(ids), native_ids, operation.original_locations


def _verify_round_operation(operation, ids, receipts):
    if operation is None:
        return
    if ids and operation.originals:
        _match(tuple(_actor_digest(receipts[rid]) for rid in ids) == operation.originals)
    if operation.registration == "succeeded" or operation.receipt_ids:
        _match(bool(ids) and ids == operation.receipt_ids)


def prior_retained_receipts(record, ids, inserted, receipts, judgments):
    _match(bool(inserted))
    # The native insertion boundary selects the prior graph. Judgment links
    # determine its effective heads, including when timestamps are equal.
    boundary = min(receipts[rid].storage_order for rid in inserted)
    prior = tuple(node for node in judgments if node.receipt_id in receipts
                  and receipts[node.receipt_id].storage_order < boundary)
    effective = continuation.select_effective(prior, quality_basis=continuation.quality_identity(record.basis))
    return retained_head_receipt_ids(effective, {item.session_id for item in record.selected}, ids)


def _verify_continuation_coverage(record, operation, ids, inserted, receipts, judgments, *,
                                  original, slots, collected_initial, collected, seen_registrations):
    count = _issued_result_count(record.preparation_id, original, slots, collected_initial)
    retained = prior_retained_receipts(record, ids, inserted, receipts, judgments)
    if operation is not None and operation.originals:
        _match(set(operation.retained_receipt_ids) == retained)
    # Retaining a judgment affects the review gate. Only a Receipt already
    # matched to an issued original can supply an earlier slot's proof.
    supplied = (*ids, *(retained & seen_registrations))
    actors = {_actor_digest(receipts[rid])[0] for rid in supplied}
    _match(len(actors) == len(supplied) and (len(supplied) == count if collected else len(supplied) >= count))
    return tuple(sorted(retained))


def _partition_registration_batches(batches, records):
    """Separate the initial dispatch before checking any continuation originals."""
    selectors = {entry["receipt_id"]: selector for selector, batch in batches.items() for entry in batch}
    owners, used = {}, set()
    for record in records:
        if record.state != "registered" or not record.results:
            continue
        found = {selectors.get(rid) for _, rid, _ in record.results}
        if len(found) == 1 and None not in found:
            selector, = found
            _match(selector not in used)
            used.add(selector)
            owners[record.continuation_id] = batches[selector]
    initial = [entries for selector, entries in batches.items() if selector not in used]
    _match(len(initial) <= 1)
    return owners, initial[0] if initial else ()


def _source_pending(registration, continued):
    state, digest, receipt_id = registration
    return state != "not_started" and (continued is None or digest != continued[0]
                                        or receipt_id not in (None, continued[1]))


def _initial_source_pending(preparation, preparation_id, slots, collections, continued):
    if slots is not None and slots.state == "observed":
        return any(_source_pending(slot.registration, continued.get(slot.number)) for slot in slots.slots)
    if None in collections:
        return any(_source_pending((row["state"], row["submission_digest"], row["receipt_id"]), continued.get(number))
                   for number, row in enumerate((item["registration"] for item in collections[None]), 1))
    return (slots is not None and slots.state != "not_applicable"
            or (preparation.version == 2 if preparation is not None else preparation_id is not None))


def _replacement(connection, previous, current, request, record, current_result, observations, receipts,
                 earlier_actors, next_link, original_roster):
    if request is None or request.rejected_answer_replacement is None or current_result.state not in {"recorded", "replaced"}:
        return None
    if previous is not None:
        if current is not None:
            replaced_round = previous.continuation_sequence if previous.registration == "dispatching" else None
            _match(current.replaced_registration_round == replaced_round)
        _match(previous.commit == previous.completion == "not_started"
               and not previous.receipt_ids and previous.continuation_id == record.predecessor_id)
    sources = read_original_sources(connection, record.continuation_id, (choice.session_id for choice in record.selected))
    _match(not sources.legacy_captures)
    captures = tuple(row["source_metadata"] for row in sources.collected_captures)
    try:
        audit = validate_replacement_fence(record.preparation_id, record.basis, request, record, captured_metadata=captures)
    except (AnswerError, HandoffError) as error:
        raise _RegistrationMismatch() from error
    proof = observations.get(request.continuation_id)
    if proof is None or proof.state == "unavailable":
        raise _RegistrationUnavailable()
    _match(proof.state == "matched" and proof.request == request)
    if original_roster is not None:
        _match(len(original_roster.result_paths) == proof.issued_count)
    origins = dict(proof.originals)
    _match(set(origins) == {source["reviewer_session_id"] for source in audit["sources"]}
           and not origins.keys() & earlier_actors and len(origins) + len(earlier_actors) == proof.issued_count)
    if previous is not None and previous.originals:
        _match(tuple(sorted(previous.originals)) == proof.originals)
    healthy = {item["reviewer_session_id"]: (item, origins[item["reviewer_session_id"]])
               for item in audit["sources"] if item["rejection"] is None}
    archives = dict(proof.archived_registrations)
    _match(archives.keys() == healthy.keys())
    for metadata in captures:
        actor = metadata["source_identity"]["reviewer_session_id"]
        _match(origins[actor] == metadata["original"]["digest"].removeprefix("sha256:"))
    if current_result.state == "recorded":
        terminal = record.continuation_id
        registered = dict(_actor_digest(receipts[rid]) for rid in current_result.receipt_ids)
        _match(all(registered.get(actor) == digest for actor, (_, digest) in healthy.items()))
    else:
        _match(next_link is not None and all(next_link.healthy.get(actor) == info for actor, info in healthy.items()))
        terminal = next_link.terminal_id
    for actor, (item, _digest) in healthy.items():
        old = item["registration"]
        at_terminal = [value for consumer, value in archives[actor] if consumer == terminal]
        exact_owners = [consumer for consumer, value in archives[actor] if value == old]
        _match((at_terminal, exact_owners) == (([], []) if old["state"] == "not_started" else ([old], [terminal])))
    if replacement_has_old_dispatch(connection, record.preparation_id, audit):
        return None
    return _RetirementChain(terminal, healthy)


def _observe(connection, key, receipt_ids, receipts, selectors, continuation_rows, preparation, rounds, requests, slots, collections,
             preparation_id, legacy_initial, replacement_sources, continued, collected_initial):
    batches = _read_batches(connection, key, selectors, receipts)
    records = validate_historical_continuations(connection, continuation_rows, project_id=key[0], task_id=key[1], generation=key[2])
    collected_bases = [receipt.collection_basis for receipt in receipts.values() if receipt.collection_basis is not None]
    basis = (preparation.basis if preparation is not None else records[0].basis if records else
             collected_bases[0]["execution_basis"] if collected_bases else None)
    original = rounds[0] if rounds else None
    if basis is not None:
        manifest = read_generation_manifest(connection, *key)
        _match_basis(connection, key, basis, manifest)
        _match(all(source["execution_basis"] == basis for source in collected_bases))
    elif original is not None and not _historical_finalization_matches(connection, key, original):
        return OriginalRegistrations("unresolved", "historical_binding_unproven", receipt_ids)
    if preparation is not None:
        _match(preparation_id in (None, preparation.preparation_id))
        preparation_id = preparation.preparation_id
    known_ids = {record.preparation_id for record in records} | {selector[0] for selector in batches}
    if preparation_id is not None:
        known_ids.add(preparation_id)
    _match(len(known_ids) <= 1 and all(record.basis == basis for record in records))
    request_by_id = _operations(key, basis, preparation, rounds, requests, records)
    round_by_id = {row.continuation_id: row for row in rounds}
    issued_rounds = {**round_by_id, **request_by_id}
    issued_slots = {record.continuation_id: {choice.session_id: number
                    for number, choice in enumerate(record.selected, 1)} for record in records}
    bound = _bound_receipts(receipts, basis if basis is not None else original.basis if original is not None else None)
    judgments = read_judgments(connection, basis=basis, _validated_continuations=records) if basis is not None else ()
    nodes = {node.receipt_id: node for node in judgments}

    results = []
    late_initial = {}
    incomplete = set()
    seen_registrations = set()
    selected_history = set()
    manual_allowed = original is None or (original.registration == "not_started" and not original.originals)
    continued_batches, initial_entries = _partition_registration_batches(batches, records)
    if initial_entries and original is not None:
        _match(preparation_id is not None)
    initial_ids = ()
    initial_mismatch = False
    try:
        _match_initial_sources(initial_entries, bound, preparation, original, slots, collections, collected_initial)
        initial_ids = _initial_registration(initial_entries, original, bound, nodes, legacy_initial)
        _verify_round_operation(original, initial_ids, receipts)
        seen_registrations.update(initial_ids)
    except (_RegistrationMismatch, _RegistrationUnavailable, _LegacyBatchAttributionUnproven) as error:
        incomplete.add(type(error))
        initial_ids = ()
        initial_mismatch = True
    manual_initial = ()
    if manual_allowed and not initial_ids and not initial_mismatch:
        dispatched_ids = {entry["receipt_id"] for batch in batches.values() for entry in batch}
        try:
            manual_initial = _manual_legacy_initial(preparation, legacy_initial, bound, nodes, records, dispatched_ids)
            seen_registrations.update(manual_initial)
        except (_RegistrationMismatch, _RegistrationUnavailable, _LegacyBatchAttributionUnproven):
            # A verified continuation can account for a late initial Receipt.
            # Resolve the remaining initial candidates after checking its round.
            pass
    for record in records:
        selected_history.update(choice.session_id for choice in record.selected)
        operation = round_by_id.get(record.continuation_id)
        inserted = ()
        entries = continued_batches.get(record.continuation_id)
        result_ids = ()
        legacy_locations = None
        legacy_inventory = None
        try:
            initial = {}
            if entries:
                _match(all(entry["receipt_id"] in bound for entry in entries))
                result_ids = inserted = tuple(entry["receipt_id"] for entry in entries)
                initial = _match_continued_sources(connection, record, entries, bound, preparation, preparation or original,
                    operation, request_by_id, slots, collections, issued_slots, legacy_initial, continued, issued_rounds,
                    collected_initial, selected_history)
            elif record.state == "registered":
                result_ids, inserted, legacy_locations = _legacy_continued_registration(connection, record, operation,
                    preparation or original, request_by_id, bound, nodes, issued_slots, legacy_initial, seen_registrations,
                    continued, issued_rounds)
            _match(not late_initial.keys() & initial.keys())
            _verify_round_operation(operation, result_ids, receipts)
            if result_ids:
                retained = _verify_continuation_coverage(record, operation, result_ids, inserted, receipts, judgments,
                    original=preparation or original, slots=slots, collected_initial=collected_initial,
                    collected=bool(entries), seen_registrations=seen_registrations)
                if legacy_locations is not None:
                    legacy_inventory = LegacyRoundInventory(legacy_locations, retained)
            late_initial.update(initial)
        except (_RegistrationMismatch, _RegistrationUnavailable, _LegacyBatchAttributionUnproven) as error:
            incomplete.add(type(error))
            results.append(RegistrationRound(record.sequence, record.continuation_id, "unresolved"))
            continue
        state = "recorded" if result_ids else "unresolved"
        results.append(RegistrationRound(record.sequence, record.continuation_id, state, result_ids, legacy_inventory))
        seen_registrations.update(result_ids)

    if manual_allowed and not initial_ids and not initial_mismatch:
        try:
            continued_ids = {rid for row in results for rid in row.receipt_ids}
            _match(not continued_ids.intersection(manual_initial))
            initial_ids = _manual_legacy_initial(preparation, legacy_initial, bound, nodes, records,
                                                dispatched_ids | continued_ids)
            _verify_round_operation(original, initial_ids, receipts)
        except (_RegistrationMismatch, _RegistrationUnavailable, _LegacyBatchAttributionUnproven) as error:
            incomplete.add(type(error))
            initial_ids = ()
            initial_mismatch = True
    states = [RegistrationRound(0, None, "recorded" if initial_ids else
        "unresolved" if initial_mismatch or (original is not None and original.registration == "dispatching")
        or _initial_source_pending(preparation, preparation_id, slots, collections, late_initial) else "not_started", initial_ids), *results]
    retirement_chains = {}
    for index in range(len(results), 0, -1):
        result = states[index]
        current = round_by_id.get(result.continuation_id)
        request = request_by_id.get(result.continuation_id)
        previous = round_by_id.get(records[index - 1].predecessor_id)
        if (current is not None and current.replaced_registration_round is not None
                or request is not None and request.rejected_answer_replacement is not None):
            try:
                earlier_actors = {receipts[rid].binding.session_id for row in states[:index - 1]
                                  if row.state == "recorded" for rid in row.receipt_ids if receipts[rid].binding is not None}
                replaced = _replacement(connection, previous, current, request, records[index - 1], result,
                                        replacement_sources, receipts, earlier_actors,
                                        retirement_chains.get(result.continuation_id), preparation or original)
            except (_RegistrationMismatch, _RegistrationUnavailable) as error:
                incomplete.add(type(error))
                old = states[index - 1]
                states[index - 1] = RegistrationRound(old.sequence, old.continuation_id, "unresolved")
                continue
            if replaced:
                retired = states[index - 1]
                _match(retired.state in {"unresolved", "not_started"})
                retirement_chains[retired.continuation_id] = replaced
                states[index - 1] = RegistrationRound(retired.sequence, retired.continuation_id, "replaced")
    settled_ids = {rid for row in states if row.state == "recorded" for rid in row.receipt_ids}
    for index, (record, row) in enumerate(zip(records, states[1:], strict=True), 1):
        if row.state == "unresolved" and record.state == "superseded":
            operation = round_by_id.get(record.continuation_id)
            if (operation is None or operation.registration == "not_started") and any(
                    item.state == "recorded" for item in states[index + 1:]
            ) and {item[1] for item in record.results} <= settled_ids:
                states[index] = RegistrationRound(row.sequence, row.continuation_id, "superseded")

    effective = ()
    if basis is not None:
        pending = records[-1].selected if records and records[-1].state in {"preparing", "prepared"} else ()
        effective = continuation.select_effective(judgments, quality_basis=continuation.quality_identity(basis), pending=pending).active
    if _RegistrationMismatch in incomplete:
        state, reason = "unresolved", "registration_mismatch"
    elif _RegistrationUnavailable in incomplete:
        state, reason = "unavailable", "registration_unavailable"
    elif _LegacyBatchAttributionUnproven in incomplete:
        state, reason = "unresolved", "legacy_batch_attribution_unproven"
    elif any(row.state == "unresolved" for row in states):
        state, reason = "unresolved", "pending_round"
    else:
        state, reason = "recorded" if receipts else "not_started", None
    issued_initial = preparation or original or collected_initial
    registered_initial_paths = ()
    if issued_initial is not None:
        adopted = {issued_initial.result_paths[number - 1] for number in late_initial}
        adopted.update(path for row in states if row.state == "recorded" and row.legacy_inventory is not None
            for packet, path in row.legacy_inventory.original_locations if packet == issued_initial.packet_path)
        if states[0].state == "recorded":
            adopted.update(issued_initial.result_paths)
        registered_initial_paths = tuple(path for path in issued_initial.result_paths if path in adopted)
    return OriginalRegistrations(state, reason,
        receipt_ids, tuple(states), tuple((rid, receipts[rid].verdict) for rid in initial_ids),
        tuple((node.receipt_id, node.verdict) for node in effective), registered_initial_paths)


def observe_original_registrations(connection, project_id, task_id, generation, *, inventory=None,
                                   preparation=None, preparation_id=None, finalization_rounds=(),
                                   request_rounds=(), original_slots=None, collections=None, legacy_initial=None,
                                   replacement_sources=None, continued_originals=None, collected_initial=None):
    """Read original registration effects in the caller's admitted core snapshot.

    Operational inputs come from authenticated original records and physical
    observations. The caller owns coherent rereads and interprocess admission.
    This reader opens no operational writer or physical original.
    """
    verified_ids = ()
    try:
        if inventory is None:
            inventory = historical_registration_candidates(connection, task_id, generation, generation)
        receipt_ids, selectors = inventory.select(connection, task_id, generation)
        receipts, problem = observe_historical_registration_receipts(connection, project_id, task_id, receipt_ids)
        verified_ids = tuple(rid for rid in receipt_ids if rid in receipts and receipts[rid].generation == generation)
        _match("mismatch" not in (inventory.problem, problem) and len(verified_ids) == len(receipts))
        if "unavailable" in (inventory.problem, problem):
            raise _RegistrationUnavailable()
        _match(verified_ids == receipt_ids)
        return _observe(connection, (project_id, task_id, generation), verified_ids, receipts, selectors,
            inventory.continuations.get(generation, ()),
            preparation, finalization_rounds, request_rounds, original_slots, collections or {}, preparation_id, legacy_initial,
            replacement_sources or {}, continued_originals or {}, collected_initial)
    except StorageError as error:
        preserve_resume_contention(error)
        if error.code == "evidence_ledger_inconsistent" and not isinstance(error.__cause__, sqlite3.Error):
            return OriginalRegistrations("unresolved", "registration_mismatch", verified_ids)
        return OriginalRegistrations("unavailable", "registration_unavailable", verified_ids)
    except (sqlite3.Error, RepositoryError, _RegistrationUnavailable) as error:
        preserve_resume_contention(error)
        return OriginalRegistrations("unavailable", "registration_unavailable", verified_ids)
    except (AnswerError, HandoffError, TaskValidationError, ValueError, KeyError, IndexError, TypeError):
        return OriginalRegistrations("unresolved", "registration_mismatch", verified_ids)


def observe_manual_registrations(connection, project_id, task_id, generation, *, preparation,
                                 inventory=None, request_rounds=(), collections=None, legacy_initial=None,
                                 replacement_sources=None, continued_originals=None, collected_initial=None,
                                 initial_presence=None):
    """Observe settlement of the entire issued manual review, retaining round facts.

    Physical inputs and the Preparation are authenticated by their existing
    readers outside the native snapshot. A paired-absence observation uses the
    initial Packet and both result/sidecar names, including for collected mode.
    This reader starts no operation and repeats no physical or Git lookup.
    """
    observed = observe_original_registrations(connection, project_id, task_id, generation,
        inventory=inventory, preparation=preparation, request_rounds=request_rounds, collections=collections,
        legacy_initial=legacy_initial, replacement_sources=replacement_sources,
        continued_originals=continued_originals, collected_initial=collected_initial)
    if observed.state != "recorded":
        return observed

    def unresolved(reason="registration_mismatch", *, unavailable=False):
        return replace(observed, state="unavailable" if unavailable else "unresolved", reason=reason)

    if preparation is None or preparation.route != "manual" or not observed.rounds:
        return unresolved()
    first, *later = observed.rounds
    if first.sequence != 0 or first.continuation_id is not None or any(
            row.state not in {"recorded", "replaced", "superseded"} for row in later):
        return unresolved("pending_round")
    if first.state in {"recorded", "replaced"}:
        return observed
    if (first.state != "not_started" or first.receipt_ids
            or not any(row.continuation_id is not None and row.state == "recorded" for row in later)):
        return unresolved("pending_round")
    remaining = set(preparation.result_paths) - set(observed.registered_initial_paths)
    if not remaining:
        return observed
    presence = initial_presence
    if presence is None or presence.state == "unavailable":
        return unresolved("registration_unavailable", unavailable=True)
    if (presence.state != "observed"
            or (presence.packet_path, presence.packet_digest, presence.result_paths)
                != (preparation.packet_path, preparation.packet_digest, preparation.result_paths)
            or not remaining <= set(presence.absent_paths)):
        return unresolved()
    # The existing reader already proved each continuation's original inventory,
    # native registration and complete issued-slot coverage. An unsubmitted
    # initial round is retained as such; it is not a failed aggregate review.
    return observed
