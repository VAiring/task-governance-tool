"""Collected originals enter the existing finalizer, never a second finisher."""

from contextlib import ExitStack, nullcontext
from copy import deepcopy
from dataclasses import dataclass, replace

from .review_answer_transport import (
    CollectedItem, CollectedSubmission, decode_collected_submission, frame_collected_submission,
    historical_registration_matches,
)
from .review_collected_results import dispatch_entry
from .review_handoff_transport import HandoffError, fail
from . import review_resume


class OriginalReadContention(HandoffError):
    """Sibling reports are available for display, never for renewed admission."""

    def __init__(self, code, reports):
        super().__init__(code)
        self.reports = reports


def original_preparation(finalizer, record):
    from .review_preparation_repository import PreparationRepository
    from .state_paths import path_lexically_exists
    paths = finalizer.resolution.paths
    path = paths.review_preparation_store(record.basis["parent_thread_id"], record.basis["task_id"],
        record.basis["target_generation"])
    if not path_lexically_exists(path):
        return None
    root = PreparationRepository(path).read_current()
    if root is None:
        return None
    initial = finalizer.journal.read_rounds()[0]
    if (root.route != "integrated" or root.finalization_store != finalizer.path.name
        or (root.packet_path, root.packet_digest, root.result_paths) !=
            (initial.packet_path, initial.packet_digest, initial.result_paths)):
        fail("review_packet_stale")
    return root


def prepared_reports(finalizer, record):
    """Read the prepared originals under the ordinary finalizer's rules."""
    observed = _prepared_originals(finalizer, record, historical=False)
    return observed[1] if observed is not None else None


def observe_historical_originals(finalizer, record):
    """Observe issued originals and the original registration independently."""
    observed = _prepared_originals(finalizer, record, historical=True)
    if observed is None:
        fail("finalization_originals_unavailable")
    preparation, reports, sources = observed
    if len(sources) != len(reports):
        return reports, None
    try:
        if preparation.version == 2:
            _require_historical_collection_registration(finalizer, preparation, record, sources)
        finalizer._require_registration(record, reports)
    except Exception:
        # Source/native registration uncertainty does not invalidate a body
        # whose original issuance, identity and bytes were already verified.
        return reports, None
    return reports, list(record.receipt_ids)


def _prepared_originals(finalizer, record, *, historical):
    """Read each original from the selected preparation and saved binding."""
    from .review_finalization_repository import registered_originals, require_recorded_legacy_approval
    from .review_handoff_originals import read_original, read_original_batch
    from .review_handoff_scope import error_code

    root = original_preparation(finalizer, record)
    if root is None:
        return None
    locations = record.original_locations or tuple((record.packet_path, path) for path in record.result_paths)
    if historical and (record.continuation_id is not None or locations != tuple(
            (root.packet_path, path) for path in root.result_paths)):
        fail("review_packet_stale")
    # An effect-boundary call still reads all physical originals anew. Group
    # only same-Packet sources; the next call inherits no admission or results.
    options = dict(preparation=(finalizer.resolution, root), current=False, historical=historical,
                   observe_approval=bool(record.originals))
    sources = {}
    batch_contention = None
    packets = dict.fromkeys(packet for packet, _path in locations)
    for packet in packets:
        result_paths = tuple(path for source_packet, path in locations if source_packet == packet)
        if len(result_paths) == 1:
            continue
        try:
            observed = read_original_batch(finalizer.repo, packet, result_paths, **options)
            sources.update(((packet, path), source) for path, source in zip(result_paths, observed))
        except Exception as exc:
            # The fallback can fill the report, but cannot undo a busy read.
            code = error_code(exc)
            if code in ("database_busy", "observation_busy") and batch_contention is None:
                batch_contention = code
    results = []
    confirmed = []
    receipt_ids = None
    for index, (packet, path) in enumerate(locations):
        try:
            source = sources.get((packet, path))
            if source is None:
                source = read_original(finalizer.repo, packet, path, **options)
            saved = source.bound.binding
            if record.originals and record.originals[index] != (saved.session_id, saved.original_result_digest):
                fail("handoff_file_changed")
            if options["observe_approval"] and source.required_approval is not None:
                if receipt_ids is None:
                    receipt_ids = record.receipt_ids
                    if not receipt_ids:
                        state = finalizer.core.read(finalizer.task_id)
                        finalizer._match(record, state, allow_done=True)
                        ids = [item["review_receipt_id"] for item in state["review_evidence"]["current_receipts"]]
                        receipt_ids = registered_originals(finalizer.resolution.target, record, ids)
                if not receipt_ids:
                    fail("finalization_registration_incomplete")
                require_recorded_legacy_approval(finalizer.resolution.target, record, receipt_ids[index], source)
            results.append({"path": path, "status": "available", "review": review_view(source)})
            confirmed.append(source)
        except Exception as exc:
            results.append({"path": path, "status": "unavailable", "code": error_code(exc)})
    if batch_contention is not None and not historical:
        raise OriginalReadContention(batch_contention, results)
    return root, results, confirmed


def _require_historical_collection_registration(finalizer, root, record, sources):
    items = tuple(CollectedItem(number, source.raw, source.collected_metadata, source.decoded_answer())
                  for number, source in enumerate(sources, 1))
    submission = decode_collected_submission(frame_collected_submission(root.preparation_id, items))
    observed = _checked_native(finalizer.core.collection_registration(finalizer.task_id, submission), submission)
    if (observed["status"] != "recorded"
            or tuple(row["receipt_id"] for row in observed["entries"]) != record.receipt_ids
            or any(not historical_registration_matches(source.historical_registration,
                       submission.submission_digest, receipt_id)
                   for source, receipt_id in zip(sources, record.receipt_ids, strict=True))):
        fail("finalization_registration_unknown")


def review_view(source):
    """Preserve every review finding/check/limitation without inventing v1 facts."""
    if source.collected_metadata is None:
        return source.legacy_review()
    return _collected_view(source.collected_metadata, source.decoded_answer())


def _collected_view(metadata, answer):
    return {"reviewer": metadata["binding"]["reviewer_key"],
            "kind": "independent", **deepcopy(answer.payload)}


def _checked_native(observed, submission):
    """Keep the existing exact public audit shape, never an arbitrary response."""
    from .review_continuation import identifier
    from .review_answer_values import canonical_bytes
    if (type(observed) is not dict or set(observed) != {
            "status", "preparation_id", "submission_digest", "current_basis", "entries", "reason"}
            or observed["preparation_id"] != submission.preparation_id
            or observed["submission_digest"] != submission.submission_digest
            or type(observed["entries"]) is not list):
        fail("finalization_registration_unknown")
    status, reason, entries = observed["status"], observed["reason"], observed["entries"]
    if status == "recorded":
        if (type(observed["current_basis"]) is not bool or reason is not None
                or len(entries) != len(submission.items) or not 1 <= len(entries) <= 8
                or any(type(row) is not dict or not identifier(row.get("receipt_id"), "tg_review_receipt_")
                       for row in entries)
                or len({row["receipt_id"] for row in entries}) != len(entries)
                or entries != [dispatch_entry(item, row["receipt_id"], submission.submission_digest)
                               for item, row in zip(submission.items, entries)]):
            fail("finalization_registration_unknown")
    elif (observed["current_basis"] is not None or entries
            or not (status == "absent" and reason is None
                or status == "conflict" and reason in ("source_mismatch", "partial_inventory")
                or status == "unknown" and reason in ("inventory_unavailable", "capacity"))):
        fail("finalization_registration_unknown")
    if len(canonical_bytes(observed)) > 32768:
        fail("finalization_registration_unknown")
    return observed


def _classify_registration(native, sources):
    if any(row["protocol"] != "review-answer-v1" for row in sources):
        return "inconsistent", "mixed_protocol"
    if native["status"] in ("conflict", "unknown"):
        return ("inconsistent" if native["status"] == "conflict" else "unavailable"), "native_"+native["status"]
    states = {row["state"] for row in sources}
    matches = {row["submission_digest_match"] for row in sources}
    if native["status"] == "absent":
        if states == {"not_started"} and matches == {"absent"}:
            return "not_dispatched", None
        if states <= {"dispatched", "unknown"} and matches == {"matching"}:
            return "dispatched", None
    elif native["current_basis"] is True and matches == {"matching"}:
        if all(row["state"] in ("dispatched", "unknown", "registered") and
                (row["receipt_id"] is None or row["receipt_id"] == entry["receipt_id"])
                for row, entry in zip(sources, native["entries"])):
            return "recorded", None
    return "inconsistent", "source_native_mismatch"


@dataclass(frozen=True)
class SettledRegistration:
    revision: str | None
    originals: tuple
    receipt_ids: tuple
    reports: list
    locations: tuple = ()
    retained: tuple = ()


def _legacy_registration(finalizer, record, root):
    """Use the same legacy attribution as historical registration inspection."""
    from .review_finalization_repository import observed_legacy_registration
    from .review_handoff_originals import (
        observe_collected_initial_originals, observe_continued_originals, observe_legacy_initial_originals,
    )
    from .review_wait_runtime.continuation_transition_repository import TransitionRepository

    history = ()
    if record.continuation_id is not None:
        path = finalizer.resolution.paths.review_continuation_store(
            record.basis["parent_thread_id"], record.basis["task_id"], record.basis["target_generation"])
        history = TransitionRepository(path).read()
    admitted = (finalizer.resolution, root)
    legacy = observe_legacy_initial_originals(finalizer.repo, root) if root.version == 1 else None
    collected = observe_collected_initial_originals(finalizer.repo, *admitted) if root.version == 2 else None
    continued = {row.continuation_id: observe_continued_originals(finalizer.repo, row, preparation=admitted)
                 for row in history if row.phase in ("prepared", "published")}
    review_resume.stage("registration")
    return observed_legacy_registration(finalizer.resolution.target, record, root, finalizer.journal.read_rounds(),
                                        history, legacy, continued, collected)


def _legacy_settlement(finalizer, record, root, revision, native):
    from .review_finalization_repository import registered_originals, require_recorded_legacy_approval
    from .review_handoff_originals import read_original

    locations, retained = (), ()
    if record.continuation_id is None:
        issued = tuple((root.packet_path, path) for path in root.result_paths)
    else:
        if native.legacy_inventory is None:
            fail("finalization_registration_incomplete")
        locations = issued = native.legacy_inventory.original_locations
        retained = native.legacy_inventory.retained_receipt_ids
    if len(issued) != len(native.receipt_ids):
        fail("finalization_registration_incomplete")
    review_resume.stage("originals")
    sources = tuple(read_original(finalizer.repo, packet, path, preparation=(finalizer.resolution, root),
        current=False, historical=True, observe_approval=True) for packet, path in issued)
    originals = tuple((source.bound.binding.session_id, source.bound.binding.original_result_digest) for source in sources)
    if record.originals and record.originals != originals:
        fail("finalization_registration_incomplete")
    review_resume.stage("registration")
    receipts = registered_originals(finalizer.resolution.target, replace(record, originals=originals), native.receipt_ids)
    if receipts != native.receipt_ids:
        fail("finalization_registration_incomplete")
    for receipt_id, source in zip(receipts, sources, strict=True):
        if source.required_approval is not None:
            require_recorded_legacy_approval(finalizer.resolution.target, record, receipt_id, source)
    reports = [{"path": source.result_path, "status": "available", "review": review_view(source)} for source in sources]
    return SettledRegistration(revision, originals, receipts, reports, locations, retained)


def settled_registration(finalizer, record, state, revision):
    """Observe an exact batch before deciding whether to admit a writer."""
    from .review_finalization_basis import FinalizationBasis

    review_resume.stage("originals")
    root = original_preparation(finalizer, record)
    continued = record.continuation_id is not None
    if root is None:
        return None
    if any(root.basis["parent_session_id" if key == "parent_thread_id" else key] != record.basis[key]
           for key in FinalizationBasis.__dataclass_fields__):
        fail("finalization_registration_incomplete")
    has_receipts = state["review_evidence"]["counts"]["receipts_current_generation"] > 0
    if revision is None and not has_receipts:
        return None
    locations, retained = (), ()
    if continued:
        from .review_continuation_handoff_repository import read_registered_state

        review_resume.stage("registration")
        handoff = read_registered_state(finalizer.resolution.target, root, record, finalizer.caller, revision)
        if handoff is None:
            return None
        review_resume.stage("originals")
        if record.continuation_id not in handoff.registered_batches:
            legacy = _legacy_registration(finalizer, record, root)
            if legacy is None:
                fail("finalization_registration_incomplete")
            return _legacy_settlement(finalizer, record, root, revision, legacy)
        submission, sources, retained = finalizer._continuation_inventory(record, root, handoff, historical=True)
        locations = tuple((source.packet_path, source.result_path) for source in sources)
        if type(submission) is not CollectedSubmission:
            fail("finalization_registration_incomplete")
        registrations = tuple(source.historical_registration for source in sources)
        reports = [{"path": source.result_path, "status": "available", "review": review_view(source)}
                   for source in sources]
    elif root.version == 1:
        if not has_receipts:
            return None
        legacy = _legacy_registration(finalizer, record, root)
        return None if legacy is None else _legacy_settlement(finalizer, record, root, revision, legacy)
    else:
        from .review_answer_handoff import service_for

        service = service_for(finalizer.repo, finalizer.resolution, root, root.collection_bases[0],
                              current=False, retained=True, historical=True)
        items = service.readback_items(range(1, len(root.result_paths) + 1), historical=True)
        submission = decode_collected_submission(frame_collected_submission(root.preparation_id, items))
        registrations = tuple(item.historical_registration for item in items)
        reports = [{"path": path, "status": "available", "review": _collected_view(item.metadata, item.answer)}
                   for path, item in zip(root.result_paths, items, strict=True)]
    review_resume.stage("registration")
    native = _checked_native(finalizer.core.collection_registration(finalizer.task_id, submission), submission)
    if revision is None and native["status"] == "absent":
        return None
    if (native["status"] != "recorded" or (state["task"]["status"] != "done" and native["current_basis"] is not True)
            or any(type(item) is CollectedItem and (registration is None or not historical_registration_matches(
                registration, submission.submission_digest, entry["receipt_id"]))
                for item, registration, entry in zip(submission.items, registrations, native["entries"], strict=True))):
        fail("finalization_registration_incomplete")
    originals = tuple((item.session_binding.session_id, item.session_binding.original_result_digest) for item in submission.items)
    receipts = tuple(entry["receipt_id"] for entry in native["entries"])
    return SettledRegistration(revision, originals, receipts, reports, locations, retained)


def registration_observation(finalizer, record):
    """Observe an unresolved reservation without settling or replaying it.

    All leases already exist. Order is finalization, collection, native read;
    no host, state write, confirmation, reset or writer call is permitted.
    Nothing returned here is a reusable proof or permission for another call.
    """
    from .review_answer_handoff import registration_admission
    from .review_session_transport import decode_submission
    from . import review_handoff_originals as originals
    from .review_finalization_repository import require_dispatch_inventory
    result = dict(version=1, preparation_id=None, submission_digest=None,
        native=None, sources=[], classification="unavailable", reason="finalization_unavailable")
    reason = "finalization_unavailable"
    try:
        with finalizer.journal.serial():
            if finalizer.journal.read() != record:
                result["reason"] = "basis_changed"
                return result
            reason = "submission_unavailable"
            if record.continuation_id is not None:
                submission, locations, retained = finalizer._continuation_submission(record)
            else:
                locations, retained = (), ()
                _, framed = originals.submission(finalizer.repo, record.packet_path, record.result_paths)
                submission = decode_submission(framed)
            if type(submission) is not CollectedSubmission:
                return None  # The existing legacy report remains unchanged.
            result.update(preparation_id=submission.preparation_id, submission_digest=submission.submission_digest)
            if (not submission.bindings or tuple((b.binding.session_id, b.binding.original_result_digest)
                    for b in submission.bindings) != record.originals):
                fail("handoff_file_changed")
            reason = "basis_changed"
            require_dispatch_inventory(record, locations, retained)
            finalizer._match(record, finalizer.core.read(finalizer.task_id), allow_done=True)
            reason = "source_unavailable"
            with registration_admission(finalizer.repo, submission, finalizer.caller) as admitted:
                sources = admitted.registration_states()
                reason = "native_unavailable"
                native = _checked_native(finalizer.core.collection_registration(finalizer.task_id, submission), submission)
                classification, diagnostic = _classify_registration(native, sources)
                reason = "source_unavailable"
            # Publish no prefix if any source or finalization lease cleanup fails.
            reason = "finalization_unavailable"
        result.update(native=native, sources=sources, classification=classification, reason=diagnostic)
    except Exception as exc:
        result["reason"] = "busy" if getattr(exc, "code", None) in ("writer_busy", "database_busy") else reason
    return result


def registered_ids(core, task_id, submission, *, basis, dispatched, observe_only=False, before_resume_write=None,
                   before_registration_write=None, write_scope=nullcontext,
                   read_inputs=lambda read, *args: read(*args)):
    if type(submission) is not CollectedSubmission:
        fail("invalid_review_evidence")
    if observe_only and not dispatched:
        fail("reconciliation_required")
    recovery = None
    if dispatched or before_registration_write is not None:
        observed = _checked_native(read_inputs(core.collection_registration, task_id, submission), submission)
        if observed["status"] == "recorded":
            if observed["current_basis"] is not True:
                fail("finalization_registration_unknown")
            from .review_answer_handoff import registration_admission, registration_write_scope
            entries = observed["entries"]
            with registration_write_scope(core.repo, submission, core.caller, write_scope), ExitStack() as stack:
                admitted = read_inputs(stack.enter_context, registration_admission(core.repo, submission, core.caller))
                admitted.confirm({"receipts": [{"receipt": {"review_receipt_id": row["receipt_id"]}} for row in entries]})
                if not dispatched and before_registration_write is not None:
                    before_registration_write()
            return tuple(row["receipt_id"] for row in entries)
        if observed["status"] != "absent":
            fail("finalization_registration_unknown")
    if dispatched:
        # Native absence alone never settles a dispatched writer. A finalizer
        # reservation can, however, precede every source's dispatch intent.
        from .review_answer_handoff import registration_admission
        if observe_only:
            fail("reconciliation_required")
        proof_failure = None
        try:
            with ExitStack() as stack:
                admitted = read_inputs(stack.enter_context, registration_admission(core.repo, submission, core.caller))
                if not read_inputs(admitted.prove_not_dispatched):
                    from .review_answer_transport import SettledRegistrationRecovery
                    recovery = SettledRegistrationRecovery(submission.preparation_id, submission.submission_digest)
                    try:
                        read_inputs(admitted.require_settled_recovery, recovery, basis)
                    except Exception as error:
                        from .review_handoff_scope import error_code
                        proof_failure = error_code(error, fallback="finalization_registration_unknown")
                        raise
                read_inputs(admitted.require_new_worker_sources)
        except Exception as error:
            if proof_failure is None:
                raise
            # Record outside the leases. A second failure on release neither
            # clears the first read stop nor confirms the previous dispatch.
            review_resume.failed(proof_failure, fallback="finalization_registration_unknown")
            code = "database_busy" if proof_failure == "database_busy" else "finalization_registration_unknown"
            raise HandoffError(code) from error
        # Do not recurse under collection leases. The same writer repeats
        # admission; settled recovery additionally requires fresh native
        # absence inside its writer lock. This request is not a proof.
    if before_resume_write is not None:
        # Recheck the original turns and current authority outside source leases,
        # for both a first registration and a request for locked recovery.
        before_resume_write()
    data = core.register(task_id, submission, basis=basis,
        **({"write_scope": write_scope} if write_scope is not nullcontext else {}),
        **({"registration_recovery": recovery} if recovery is not None else {}),
        **({"before_registration_write": before_registration_write}
           if not dispatched and before_registration_write is not None else {}))
    receipts = data.get("receipts")
    if type(receipts) is not list or len(receipts) != len(submission.items):
        fail("finalization_registration_unknown")
    return tuple(row["receipt"]["review_receipt_id"] for row in receipts)
