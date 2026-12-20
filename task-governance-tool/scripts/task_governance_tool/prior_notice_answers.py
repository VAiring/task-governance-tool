"""Read issued collection effects for the original parent, Task and generation."""

from dataclasses import dataclass, replace
from hashlib import sha256
from types import SimpleNamespace

from . import review_handoff_transport as files
from .review_answer_collection_repository import CollectionRepository, initial_record
from .review_answer_continuation_preparation import collection_path, issued_bases
from .review_answer_rejection import _fence_source, validate_replacement_fence
from .review_answer_rejection_repository import dispatch_absent, source_absent
from .review_answer_rejection_values import validate as validate_replacement_audit
from .review_answer_repository import (read_collected_captures, read_continuation_dispatch,
                                       read_native_collected_captures, read_registration)
from .review_answer_values import basis_digest, metadata_digest, source_metadata_projection
from .review_handoff_originals import read_original
from .review_session_repository import read_binding_targets
from .state_paths import path_lexically_exists


def _require(condition):
    if not condition:
        files.fail("review_target_mismatch")


def original_present(repo, result):
    """A paired absence means an unfilled slot; a lone sidecar is uncertain."""
    if path_lexically_exists(files.relative_path(repo, result)):
        return True
    if path_lexically_exists(files.relative_path(repo, result + ".session.json")):
        files.fail("handoff_file_changed")
    return False


@dataclass(frozen=True)
class RecordedBatch:
    project_id: str
    task_id: str
    preparation_id: str
    submission_digest: str
    entries: tuple

    def read(self, connection):
        saved = read_registration(connection, project_id=self.project_id, task_id=self.task_id,
                                  preparation_id=self.preparation_id, submission_digest=self.submission_digest)
        _require(saved["status"] == "recorded" and tuple(saved["entries"]) == self.entries)
        return saved["entries"]


def worker_batches(connection, root, rounds, continuations, receipts):
    """Read registered worker rounds independently of finalizer acknowledgement."""
    from .delegated_registration_history import prior_retained_receipts
    from .review_continuation_repository import read_judgments

    judgments = read_judgments(connection, basis=root.basis, _validated_continuations=continuations)
    issued = {row.continuation_id: row for row in rounds}
    batches = {}
    for consumer in continuations:
        if consumer.state != "registered":
            continue
        record = issued.get(consumer.continuation_id)
        _require(record is not None)
        found = read_continuation_dispatch(connection, consumer)
        _require(found is not None and found["entries"])
        locations = []
        ids = []
        for entry in found["entries"]:
            receipt = receipts.get(entry["receipt_id"])
            source = issued.get(entry["source_continuation_id"])
            _require(receipt is not None and receipt.host is not None and source is not None
                     and source.continuation_sequence <= consumer.sequence)
            slot = receipt.host["slot"]
            _require(1 <= slot <= len(source.result_paths))
            locations.append((source.packet_path, source.result_paths[slot - 1]))
            ids.append(entry["receipt_id"])
        retained = record.retained_receipt_ids
        if record.registration == "not_started":
            retained = tuple(sorted(prior_retained_receipts(consumer, ids, ids, receipts, judgments)))
        else:
            _require(record.original_locations == tuple(locations))
        batches[consumer.continuation_id] = (tuple(locations), retained, found)
    return judgments, batches


def recorded_dispatch(repo, connection, root, record, originals, continuations, settlement, *,
                      judgments=None, retained_ids=None, found=None):
    """Recompose the original collected submission and observe its exact native batch."""
    if not any(item.collected_metadata is not None for item in originals):
        return None
    from .review_answer_transport import CollectedItem, decode_collected_submission, frame_collected_submission
    from .review_collected_results import dispatch_entry

    _require(root is not None)
    if record.continuation_id is None:
        _require(all(source.collected_metadata is not None for source in originals))
        items = tuple(CollectedItem(slot, source.raw, source.collected_metadata, source.decoded_answer())
                      for slot, source in enumerate(originals, 1))
        submission = decode_collected_submission(frame_collected_submission(root.preparation_id, items))
        found = read_registration(connection, project_id=root.basis["project_id"], task_id=root.basis["task_id"],
            preparation_id=submission.preparation_id, submission_digest=submission.submission_digest)
    else:
        from .review_answer_originals import compose_collected_inventory
        from .review_continuation_repository import read_judgments, read_retained_originals

        consumer = next((row for row in continuations if row.continuation_id == record.continuation_id), None)
        _require(consumer is not None and consumer.basis == root.basis and consumer.preparation_id == root.preparation_id)
        if found is None:
            found = read_continuation_dispatch(connection, consumer)
        _require(found is not None)
        if judgments is None:
            judgments = read_judgments(connection, basis=root.basis)
        if retained_ids is None:
            retained_ids = record.retained_receipt_ids
        ids = set(retained_ids) | {row["receipt_id"] for row in found["entries"]}
        heads = tuple(row for row in judgments if row.receipt_id in ids)
        _require({row.receipt_id for row in heads} == ids)
        key = consumer.continuation_id
        state = SimpleNamespace(heads=heads, records=continuations[:consumer.sequence],
            captures={key: read_retained_originals(connection, key)},
            collected_captures={key: read_native_collected_captures(connection, key)},
            registered_batches={key: found})
        select = tuple(source for source in originals if source.packet_path == record.packet_path)
        retained = tuple(source for source in originals if source.packet_path != record.packet_path)
        framed, supplied, retained_heads = compose_collected_inventory(
            repo, root, consumer, state, retained, select, historical=True)
        _require(supplied == originals and retained_heads == retained_ids)
        submission = decode_collected_submission(framed)
    entries = found["entries"]
    digest = submission.submission_digest
    _require(found["status"] == "recorded" and len(entries) == len(submission.items)
             and found["preparation_id"] == submission.preparation_id and found["submission_digest"] == digest)
    expected = tuple(dispatch_entry(item, row["receipt_id"], digest)
                     for item, row in zip(submission.items, entries, strict=True))
    _require(tuple(entries) == expected)
    for entry in expected:
        if entry["protocol"] == "review-answer-v1":
            _require(any(dispatch.preparation_id == submission.preparation_id and dispatch.submission_digest == digest
                         and dispatch.entry is not None
                         and all(entry[key] == item for key, item in dispatch.entry.items())
                         for dispatch in settlement.dispatches))
    return RecordedBatch(root.basis["project_id"], root.basis["task_id"], submission.preparation_id,
                         digest, expected)


@dataclass(frozen=True)
class CapturedSources:
    """The dispatch omits tracking. Compare the frozen sources at both native reads."""
    consumer_id: str
    sources: tuple

    def core_facts(self, connection):
        captures = read_collected_captures(connection, self.consumer_id)
        by_receipt = {row["result_receipt_id"]: (row["capture_identity"]["consumer_slot"], row["source_metadata"])
                      for row in captures}
        _require(len(by_receipt) == len(captures) and None not in by_receipt)
        _require(all(by_receipt.get(receipt) == (slot, metadata) for receipt, slot, metadata in self.sources))
        return captures


def captured_sources(consumer_id, originals, receipt_ids):
    if consumer_id is None:
        return None
    sources = []
    for slot, (original, receipt) in enumerate(zip(originals, receipt_ids, strict=True), 1):
        metadata = original.collected_metadata
        if metadata is not None:
            source = metadata["basis"]["continuation"]
            if source is not None and source["continuation_id"] != consumer_id:
                sources.append((receipt, slot, source_metadata_projection(metadata)))
    return CapturedSources(consumer_id, tuple(sources)) if sources else None


@dataclass(frozen=True)
class Dispatch:
    project_id: str
    task_id: str
    preparation_id: str
    submission_digest: str
    entry: dict | None = None

    def read(self, connection):
        if self.entry is None:
            _require(dispatch_absent(connection, self.preparation_id, self.submission_digest))
            return
        saved = read_registration(connection, project_id=self.project_id, task_id=self.task_id,
                                  preparation_id=self.preparation_id, submission_digest=self.submission_digest)
        matches = [entry for entry in saved["entries"]
                   if all(entry[key] == expected for key, expected in self.entry.items())]
        _require(saved["status"] == "recorded" and len(matches) == 1)
        return matches[0]


@dataclass(frozen=True)
class Replacement:
    record: object
    audit: dict
    captures: tuple
    prior_receipt_ids: frozenset
    issued_slots: int

    def core_facts(self, connection):
        captures = tuple(value for value, _ in read_native_collected_captures(connection, self.record.continuation_id))
        _require(captures == self.captures)
        actors = {source["reviewer_session_id"] for source in self.audit["sources"]}
        prior = read_binding_targets(connection, set(self.prior_receipt_ids))
        expected = self.record.basis
        fields = ("project_id", "task_id", "contract_revision", "target_kind",
                  "target_value", "target_base_revision", "target_generation")
        _require(len(prior) == len(self.prior_receipt_ids) and all(
            all(getattr(target, key) == expected[key] for key in fields)
            and (binding.execution_id, binding.binding_source) == (expected["execution_id"], "handoff")
            for _, target, binding in prior))
        registered = {binding.session_id for _, _, binding in prior}
        _require(not actors.intersection(registered) and len(actors | registered) == self.issued_slots)
        for source in self.audit["sources"]:
            digest = source["registration"]["submission_digest"]
            _require(digest is None or dispatch_absent(connection, self.record.preparation_id, digest))
            _require(source["rejection"] is None or source_absent(connection, source))
        dispatch = None
        if self.record.state == "registered":
            dispatch = read_continuation_dispatch(connection, self.record)
            _require(dispatch is not None)
        return captures, prior, dispatch


@dataclass(frozen=True)
class Settlement:
    dispatches: tuple = ()
    replaced_rounds: frozenset = frozenset()
    retired: frozenset = frozenset()
    replacements: tuple = ()
    supplements: frozenset = frozenset()

    def core_facts(self, connection):
        return (tuple(dispatch.read(connection) for dispatch in self.dispatches),
                tuple(replacement.core_facts(connection) for replacement in self.replacements))

    def with_source_receipts(self, pairs):
        """Bind collected originals used as registrations to their exact dispatch entries."""
        from .review_answer_transport import CollectedItem, historical_registration_matches
        from .review_collected_results import dispatch_entry

        dispatches = list(self.dispatches)
        pending = set(self.supplements)
        for original, receipt_id in pairs:
            metadata = original.collected_metadata
            if metadata is None:
                continue
            claim = original.historical_registration
            _require(claim is not None)
            digest = claim[1]
            item = CollectedItem(metadata["binding"]["slot"], original.raw, metadata, original.decoded_answer())
            expected = dispatch_entry(item, receipt_id, digest)
            if pending:
                tracking = metadata["binding"].get("tracking") or {}
                pending.discard((expected["reviewer_session_id"], tracking.get("boundary_turn_id"),
                                 expected["turn_id"]))
            matches = [i for i, dispatch in enumerate(dispatches)
                       if dispatch.entry is not None and dispatch.preparation_id == expected["source_preparation_id"]
                       and historical_registration_matches(claim, dispatch.submission_digest, receipt_id)
                       and all(expected[key] == value for key, value in dispatch.entry.items())]
            _require(len(matches) == 1)
            index = matches[0]
            current = dispatches[index]
            dispatches[index] = replace(current, entry={**current.entry, "receipt_id": receipt_id})
        _require(not pending)
        return replace(self, dispatches=tuple(dispatches))


def _dispatch(root, registration, entry=None):
    return Dispatch(root.basis["project_id"], root.basis["task_id"], root.preparation_id,
                    registration["submission_digest"], entry)


def _published_original(repo, path, attempt):
    publication = attempt["publication"]
    if publication is not None:
        original = publication["original"]
        # A compatibility collector can save before its original turn ends.
        _require(publication["state"] == "saved" and attempt["terminal"] in ("completed", "in_progress")
                 and attempt["failure"] is None and original["path"] == path)
        raw = files.read_bounded(files.checked_path(repo, path), 262144)
        _require(len(raw) == original["byte_length"] and "sha256:" + sha256(raw).hexdigest() == original["digest"])
        if attempt["terminal"] == "in_progress":
            files.fail("reconciliation_required")
        return original


def _source_entry(record, continuation_id, original):
    basis = record["basis"]["execution_basis"]
    attempt = record["attempts"][-1]
    identity = attempt["source_identity"]
    _require(original is not None and identity is not None and attempt["terminal"] == "completed"
             and attempt["failure"] is None)
    return dict(protocol="review-answer-v1", project_id=basis["project_id"], task_id=basis["task_id"],
                contract_revision=basis["contract_revision"],
                target={**{key: basis["target_" + key] for key in ("kind", "value", "base_revision", "generation")},
                        "capture_version": 1},
                source_preparation_id=record["basis"]["preparation_id"], source_continuation_id=continuation_id,
                reviewer_session_id=identity["reviewer_session_id"], turn_id=identity["turn_id"],
                message_id=identity["message_id"], basis_digest=record["binding"]["basis_digest"],
                original_digest=original["digest"], payload_digest=original["payload_digest"])


def _replacements(repo, scope, root, transitions, continuations, rounds, groups):
    """Prove that an old dispatch yielded to its exact published successor."""
    replaced, closed, proofs, sources, observed, retired = set(), {}, [], {}, {}, set()
    # The next fully observed replacement can itself retire an earlier replacement.
    for index in reversed(range(len(transitions))):
        transition, native = transitions[index], continuations[index]
        previous, successor = rounds[index:index + 2]
        if transition.rejected_answer_replacement is None:
            _require(successor.replaced_registration_round is None)
            continue
        audit = validate_replacement_audit(transition.rejected_answer_replacement)
        _require(audit["source_continuation_id"] == previous.continuation_id)
        _require(native.state == "registered" or native.state == "superseded" and index + 1 in closed)
        registered_successor = successor if native.state == "registered" else closed[index + 1]
        closed[index] = registered_successor
        identities = set()
        captures = []
        captured_metadata = []
        rejected_paths = {}
        for source in audit["sources"]:
            key = (source["source_continuation_id"], source["slot"])
            _require(key in groups)
            record, original, packet, path = groups[key]
            entry = _source_entry(record, key[0], original)
            _require(all(entry[field] == source[field] for field in ("reviewer_session_id", "turn_id", "message_id")))
            identities.add((entry["reviewer_session_id"], entry["original_digest"][7:]))
            sources.setdefault(key, []).append((transition.continuation_id, source))
            if source["rejection"] is None:
                if key not in observed:
                    saved = read_original(repo, packet, path, preparation=(scope, root), current=False, historical=True)
                    observed[key] = saved.collected_metadata
                metadata = observed[key]
                _require(metadata is not None and metadata["basis"] == record["basis"]
                         and metadata["source_identity"] == record["attempts"][-1]["source_identity"]
                         and metadata["original"] == original)
                captured_metadata.append(metadata)
                captures.append(dict(kind="collected", consumer_continuation_id=transition.continuation_id,
                    consumer_slot=len(native.selected) + len(captures) + 1,
                    source_preparation_id=root.preparation_id, source_continuation_id=key[0], source_slot=key[1],
                    session_id=source["reviewer_session_id"], source_basis_digest=basis_digest(record["basis"]),
                    original_digest=original["digest"], metadata_digest=metadata_digest(metadata)))
            else:
                location, source_record, metadata = _fence_source(repo, scope, root, transitions, source, current=False)
                _require(location == (packet, path) and source_record == record and metadata["original"] == original)
                retired.add(location)
                rejected_paths.update(dict.fromkeys(location))
        validate_replacement_fence(root.preparation_id, root.basis, transition, native, captured_metadata=captured_metadata)
        if rejected_paths:
            files.require_ignored_material(repo, tuple(rejected_paths))
        if previous.registration == "dispatching":
            _require(successor.replaced_registration_round == index and not previous.receipt_ids
                     and set(previous.originals) == identities)
            replaced.add(index)
        else:
            _require(successor.replaced_registration_round is None)
        prior = {receipt for round in rounds[:index + 1] for receipt in round.receipt_ids}
        prior.update(registered_successor.retained_receipt_ids)
        proofs.append(Replacement(native, audit, tuple(captures), frozenset(prior), len(root.result_paths)))
    return frozenset(replaced), tuple(proofs), sources, frozenset(retired)


def _source_dispatches(root, key, record, original, replacements):
    registration = record["registration"]
    archived = record.get("retired_registrations", ())
    healthy = {}
    for continuation, source in replacements:
        prior = source["registration"]
        digest = prior["submission_digest"]
        if source["rejection"] is None and digest is not None:
            # Each source's replacements were collected in reverse order.
            healthy.setdefault(digest, (continuation, prior))
    archived_digests = set()
    for old in archived:
        digest = old["registration"]["submission_digest"]
        _require(healthy.get(digest) == (old["continuation_id"], old["registration"]))
        archived_digests.add(digest)
        yield _dispatch(root, old["registration"])
    if registration["state"] == "not_started":
        _require(not healthy)
        return
    if any(source["rejection"] is not None and source["registration"] == registration
           for _, source in replacements):
        _require(healthy.keys() <= archived_digests | {registration["submission_digest"]})
        yield _dispatch(root, registration)
        return
    _require(healthy.keys() == archived_digests)
    entry = _source_entry(record, key[0], original)
    if registration["receipt_id"] is not None:
        entry["receipt_id"] = registration["receipt_id"]
    yield _dispatch(root, registration, entry)


@dataclass(frozen=True)
class RetainedInitialRoot:
    """An issued parent collection reconstructed for historical reads only."""
    preparation_id: str
    basis: dict
    packet_path: str
    packet_digest: str
    result_paths: tuple
    collection_bases: tuple
    route: str = "integrated"
    version: int = 2
    worker_attempt_id: None = None


def read_retained_initial_root(paths, key, preparation_id, record, manifest, *, retained=None):
    path = paths.review_answer_collection_store(*key, preparation_id)
    if retained is None:
        retained = paths.review_source_operation_inventory(*key)
    if path not in retained:
        return None
    slots = CollectionRepository(path).read()
    bases = tuple(slot["basis"] for slot in slots)
    _require(len(bases) == len(record.result_paths))
    basis = bases[0]["execution_basis"]
    _require(all(item["preparation_id"] == preparation_id and item["continuation"] is None
                 and item["route"] == "integrated" and item["execution_basis"] == basis
                 and item["packet_digest"] == "sha256:" + record.packet_digest for item in bases))
    _require(all(basis[name] == value for name, value in record.basis.items() if name in basis)
             and basis["parent_session_id"] == record.basis["parent_thread_id"]
             and all(basis[name] == manifest.row[name] for name in (
                 "authority_snapshot_id", "acceptance_criterion_id", "verification_criterion_id")))
    return RetainedInitialRoot(preparation_id, basis, record.packet_path, record.packet_digest,
                               record.result_paths, bases)


def _unissued_collection(paths, key, root, path):
    """An interrupted preparation can leave the canonical initial slots before issue."""
    if not root.collection_bases or not path.name.startswith("answers-"):
        return False
    repository = CollectionRepository(path)
    records = repository.read()
    preparation_id = records[0]["basis"]["preparation_id"]
    if path != paths.review_answer_collection_store(*key, preparation_id):
        return False
    expected = tuple(initial_record({**basis, "preparation_id": preparation_id})
                     for basis in root.collection_bases)
    return records == expected and repository.read() == records


def _read_groups(repo, scope, key, root, transitions, retained):
    retained = scope.paths.review_source_operation_inventory(*key) if retained is None else set(retained)
    origins = []
    if root.collection_bases:
        origins.append((None, root.packet_path, root.result_paths, root.collection_bases, None))
    for transition in transitions:
        if transition.answer_protocol == "review-answer-v1":
            origins.append((transition.continuation_id, transition.packet_path, transition.result_paths, None, transition))
    stores = {collection_path(scope.paths, root, item[0]): item for item in origins}
    if root.worker_attempt_id is not None:
        retained.discard(scope.paths.worker_review_launch_store(*key, root.preparation_id))
    _require(stores.keys() <= retained)
    _require(all(_unissued_collection(scope.paths, key, root, path) for path in sorted(retained - stores.keys())))
    groups, collections = {}, {}
    for path, (selected, packet, result_paths, bases, transition) in stores.items():
        repository = CollectionRepository(path)
        records = repository.read()
        collections[selected] = records
        expected = bases if transition is None else issued_bases(root, transition, records)
        _require(tuple(row["basis"] for row in records) == expected and len(records) == len(result_paths))
        for slot, (record, result_path) in enumerate(zip(records, result_paths, strict=True), 1):
            correction = record["correction"]
            _require(correction is None or correction["effect"] != "unknown"
                     and (correction["effect"] != "accepted" or correction["correction_turn_id"] is not None))
            originals = tuple(_published_original(repo, result_path, attempt)
                              for attempt in record["attempts"])
            if not any(originals):
                _require(not original_present(repo, result_path))
            groups[(selected, slot)] = record, originals[-1], packet, result_path
        _require(repository.read() == records)
    return groups, collections


def observe_manual(repo, scope, key, root, transitions=(), *, retained=None):
    """Read manual source facts; the native registration reader judges their complete rounds."""
    from .review_answer_rejection import observe_rejected_replacement

    selected_paths = scope.paths.review_source_operation_inventory(*key) if retained is None else set(retained)
    for path in selected_paths:
        files.record_handoff_entry(path)
    groups, collections = _read_groups(repo, scope, key, root, transitions, selected_paths)
    sources, replacements, retired = {}, {}, set()
    for transition in reversed(transitions):
        if transition.rejected_answer_replacement is None:
            continue
        observation = observe_rejected_replacement(repo, scope, root, transitions, transition)
        _require(observation.state == "matched")
        replacements[transition.continuation_id] = observation
        audit = validate_replacement_audit(transition.rejected_answer_replacement)
        for source in audit["sources"]:
            location = source["source_continuation_id"], source["slot"]
            _require(location in groups)
            sources.setdefault(location, []).append((transition.continuation_id, source))
            if source["rejection"] is not None:
                _record, _original, packet, path = groups[location]
                retired.add((packet, path))
    dispatches = tuple(dispatch for source, (record, original, _, _) in groups.items()
                       for dispatch in _source_dispatches(root, source, record, original, sources.get(source, ())))
    for path in selected_paths:
        files.record_handoff_entry(path)
    return Settlement(dispatches, retired=frozenset(retired)), collections, replacements


def _registered_supplements(continuations, groups, dispatches):
    """Pin the exact native result even if the collection acknowledgement was lost."""
    # read_continuations validates retained storage: superseded results exist
    # only for captures consumed by a registered descendant. The judgment
    # retains the source round, not the consumer's ID.
    bound = list(dispatches)
    indexes = {}
    for index, dispatch in enumerate(bound):
        entry = dispatch.entry
        if entry is not None:
            key = entry["source_continuation_id"], entry["reviewer_session_id"]
            _require(key not in indexes)
            indexes[key] = index
    supplements = []
    for row in continuations:
        results = {actor: (receipt, digest) for actor, receipt, digest in row.results}
        for slot, selected in enumerate(row.selected, 1):
            actor = selected.session_id
            source = groups.get((row.continuation_id, slot))
            if selected.action != "supplement" or source is None:
                continue
            index = indexes.get((row.continuation_id, actor))
            if actor not in results:
                _require(index is None)
                continue
            _require(index is not None and row.state in ("registered", "superseded"))
            dispatch = bound[index]
            entry = dispatch.entry
            receipt, digest = results[actor]
            record = source[0]
            binding = record["binding"] or {}
            tracking = binding.get("tracking", {})
            identity = record["attempts"][-1]["source_identity"]
            _require(tracking.get("kind") == "continuation" and tracking["boundary"] == "exclusive"
                     and identity and binding["slot"] == slot
                     and binding["reviewer_session_id"] == identity["reviewer_session_id"] == actor
                     and entry["turn_id"] == identity["turn_id"]
                     and entry["original_digest"] == "sha256:" + digest
                     and entry.get("receipt_id", receipt) == receipt)
            bound[index] = replace(dispatch, entry={**entry, "receipt_id": receipt})
            supplements.append((actor, tracking["boundary_turn_id"], identity["turn_id"]))
    return tuple(bound), frozenset(supplements)


def observe(repo, scope, key, root, transitions=(), continuations=(), rounds=(), *, retained=None):
    """Read historical collection effects without taking writer leases or using live Git."""
    if root is None:
        retained = scope.paths.review_source_operation_inventory(*key) if retained is None else set(retained)
        _require(not retained)
        return Settlement()
    groups, _collections = _read_groups(repo, scope, key, root, transitions, retained)
    replaced, proofs, sources, retired = _replacements(repo, scope, root, transitions, continuations, rounds, groups)
    dispatches = tuple(dispatch for source, (record, original, _, _) in groups.items()
                       for dispatch in _source_dispatches(root, source, record, original, sources.get(source, ())))
    supplements = frozenset()
    if root.worker_attempt_id is not None and continuations:
        dispatches, supplements = _registered_supplements(continuations, groups, dispatches)
    return Settlement(dispatches, replaced, retired, proofs, supplements)
