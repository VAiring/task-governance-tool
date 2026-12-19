"""Launch the issued independent reviews and collect each original from its bound turn."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256
from time import monotonic
from types import SimpleNamespace

from .review_answer import AnswerError, ReviewDispatchRefused
from .review_answer_collection import AnswerTurnInProgress, worker_source
from .review_answer_handoff import service_for
from .review_answer_values import worker_terminal_failure
from .review_handoff_preparation import _requests
from .review_preparation_repository import PreparationRepository
from .review_wait_runtime.review_wait_repository import ObservationBusy, RepositoryError, is_repository_contention
from .sqlite_connection import ReadOnlyDatabaseBusy, observe_read_contention
from .worker_review_repository import WorkerReviewRepository
from .delegated_verification_repository import DelegationRepository, PENDING_REVIEW_RESULTS, PREPARATION_REFUSALS, REVIEW_RESULTS


class ReviewPreparationRefused(Exception):
    def __init__(self, reason):
        self.reason = reason if reason in PREPARATION_REFUSALS else "reconciliation_required"
        super().__init__(self.reason)


def _observe_local(observe, stop, *, permitted=None):
    """Reobserve a local record after confirmed contention while this worker owns recovery."""
    value, _ = _observe_local_with_contention(observe, stop, permitted=permitted)
    return value


def _observe_local_with_contention(observe, stop, *, permitted=None):
    delay = 1
    contended = False
    while True:
        try:
            return observe(), contended
        except (RepositoryError, ReadOnlyDatabaseBusy) as exc:
            if not is_repository_contention(exc) or stop.is_set():
                raise
            contended = True
            stop.wait(delay)
            if stop.is_set() or permitted is not None and not _observe_local(permitted, stop):
                raise
            delay = min(2 * delay, 30)


def _binding(progress, slot):
    return dict(basis_digest=slot.basis_digest, slot=slot.slot, reviewer_key=slot.reviewer_id,
                parent_session_id=progress.offer.parent_id, reviewer_session_id=slot.reviewer_id,
                tracking=dict(kind="initial", boundary="inclusive", boundary_turn_id=slot.turn_id,
                              dispatch_id=slot.dispatch_id),
                binding_source=worker_source("reviewer_tracking"), assignment=progress.offer.worker_review.assignment())


def _preparation(scope, progress):
    offer = progress.offer
    path = scope.paths.review_preparation_store(offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
    prep = PreparationRepository(path).read_current(observation=True)
    if (prep.preparation_id != progress.preparation_id or len(prep.collection_bases) != offer.reviewers
            or any(b["version"] != 2 for b in prep.collection_bases)):
        raise AnswerError("binding_mismatch", reason="identity")
    return prep


def _journal(scope, progress):
    offer = progress.offer
    return WorkerReviewRepository(scope.paths.worker_review_launch_store(
        offer.parent_id, offer.basis.task_id, offer.basis.target_generation, progress.preparation_id))


def _read_issued_launch(paths, preparation, *, effect_leases=None):
    basis = preparation.basis
    key = basis["parent_session_id"], basis["task_id"], basis["target_generation"]
    original = DelegationRepository(paths.delegated_verification_store(*key))
    if effect_leases is not None:
        effect_leases.enter_context(original.writer())
    progress = original.read_observation()
    if progress.can_recover_automatic_review():
        from .delegated_verification import _require_recovered_progress
        from .review_handoff_transport import HandoffError

        recovery = DelegationRepository(paths.delegated_review_recovery_store(*key))
        if effect_leases is not None:
            effect_leases.enter_context(recovery.writer())
        recovered = recovery.read_observation()
        try:
            _require_recovered_progress(progress, recovered, preparation.preparation_id)
        except HandoffError:
            raise RepositoryError("binding_mismatch") from None
        progress = recovered
    journal = WorkerReviewRepository(paths.worker_review_launch_store(*key, preparation.preparation_id))
    return progress, journal.read_issued(progress, preparation)


def read_launched_reviewers(paths, preparation):
    """Read exact worker assignments whose first turn has a recorded identity."""
    progress, launch = _read_issued_launch(paths, preparation)
    return {slot.reviewer_id: _binding(progress, slot) for slot in launch.slots if slot.phase == "bound"}


def require_worker_continuation(repo, scope, preparation, reviewer_ids):
    """Admit a supplement only while its original dedication is established."""
    progress, launch = _read_issued_launch(scope.paths, preparation)
    _require_worker_slots(repo, scope, progress, launch, reviewer_ids)


@contextmanager
def worker_continuation_effect(repo, scope, preparation, reviewer_ids):
    """Keep this attempt's progress stable through one admitted local effect."""
    with ExitStack() as leases:
        progress, launch = _read_issued_launch(scope.paths, preparation, effect_leases=leases)
        _require_worker_slots(repo, scope, progress, launch, reviewer_ids)
        yield


def _require_worker_slots(repo, scope, progress, launch, reviewer_ids):
    slots = {slot.reviewer_id: slot.slot - 1 for slot in launch.slots if slot.phase == "bound"}
    if any(reviewer not in slots for reviewer in reviewer_ids):
        raise RepositoryError("reviewer_unavailable")
    outcomes = progress.settled_results or progress.review_results
    mismatched = tuple(slots[reviewer] for reviewer in reviewer_ids
                       if outcomes and outcomes[slots[reviewer]] == "binding_mismatch")
    if mismatched:
        from .delegated_review_history import observe_original_review_slots

        # Existing original recovery can establish dedication with the exact
        # saved first-turn original. A later host terminal by itself cannot.
        original = observe_original_review_slots(repo, scope, progress)
        if original.state != "observed" or any(not original.slots[index].settled_answer for index in mismatched):
            raise RepositoryError("binding_mismatch")


def confirm_answers(repo, scope, progress):
    prep = _preparation(scope, progress)
    launch = _journal(scope, progress).read_observation()
    if (launch.basis.attempt_id != progress.offer.attempt_id or launch.basis.preparation_id != prep.preparation_id
            or launch.basis.parent_id != progress.offer.parent_id or launch.basis.parent_turn != progress.parent_turn
            or len(launch.slots) != len(prep.collection_bases)):
        raise AnswerError("binding_mismatch", reason="identity")
    service = service_for(repo, scope, prep, prep.collection_bases[0])
    items = service.readback_items(range(1, len(launch.slots) + 1))
    if any(slot.phase != "bound" or item.metadata["binding"] != _binding(progress, slot)
           for slot, item in zip(launch.slots, items, strict=True)):
        raise AnswerError("binding_mismatch", reason="identity")
    return tuple((slot.reviewer_id, item.metadata["source_identity"]["turn_id"], item.metadata["terminal"])
                 for slot, item in zip(launch.slots, items, strict=True))


def issued_change_reviewers(repo, scope, progress):
    """Observe saved change requests independently, without collecting or registering."""
    from .completion import require_observed_git_reads
    from .review_handoff_scope import observe_report_file_read, require_ignored_report_paths
    from .review_handoff_transport import HandoffError

    def observe():
        prep = _preparation(scope, progress)
        launch = _journal(scope, progress).read_observation()
        if (prep.worker_attempt_id != progress.offer.attempt_id or launch.basis.attempt_id != prep.worker_attempt_id
                or launch.basis.preparation_id != prep.preparation_id or launch.basis.parent_id != progress.offer.parent_id
                or launch.basis.parent_turn != progress.parent_turn or len(launch.slots) != len(prep.collection_bases)):
            return set()
        service = service_for(repo, scope, prep, prep.collection_bases[0])
        bound = {slot.slot: slot for slot in launch.slots if slot.phase == "bound"}
        if not bound:
            return set()

        def read(slots):
            try:
                with observe_report_file_read():
                    return service.readback_items(slots)
            except (AnswerError, HandoffError, OSError, ValueError, RepositoryError) as exc:
                if is_repository_contention(exc):
                    raise
                return ()

        items = read(tuple(bound))
        if not items and len(bound) > 1:
            # A missing or changed original must not hide a surviving sibling.
            items = tuple(item for slot in bound for item in read((slot,)))
        return {bound[item.slot].reviewer_id for item in items
                if item.metadata["binding"] == _binding(progress, bound[item.slot])
                and item.answer.payload["verdict"] == "changes_requested"}

    with require_ignored_report_paths(require_file_reads=True), require_observed_git_reads():
        return _observe_authorization(observe, nonblocking=True)


def _record_launch(repository, launch, number, event, value=None, *, stop, permitted=None, authorize_reservation=None,
                   effect_scope=None):
    """Retry only a rolled-back local event. Observing a reservation never grants its host effect."""
    before = launch.slots[number - 1]
    expected = launch.advance(number, event, value).slots[number - 1]
    delay = 1
    while True:
        if authorize_reservation is not None:
            _observe_local(authorize_reservation, stop, permitted=permitted)
        from contextlib import nullcontext
        from .review_effect_scope import TaskEffectBusy

        try:
            with effect_scope() if effect_scope is not None else nullcontext():
                return repository.advance(launch, number, event, value)
        except (RepositoryError, OSError, TaskEffectBusy) as error:
            current = _observe_local(repository.read_observation, stop, permitted=permitted)
            if not launch.same_issuance(current):
                raise RepositoryError("binding_mismatch") from None
            observed = current.slots[number - 1]
            if observed == expected and authorize_reservation is None:
                return current
            if observed != before:
                raise RepositoryError("binding_mismatch") from None
            if not (is_repository_contention(error) or isinstance(error, TaskEffectBusy)) or stop.is_set():
                raise
            launch = current
        stop.wait(delay)
        if stop.is_set():
            raise RepositoryError("service_closed")
        delay = min(2 * delay, 30)


def _issue(prep, repository, launch, number, host, request, grant, *, authorize, invoke_reserved, stop, permitted,
           effect_scope=None):
    def dispatch(launch, reserve, started, invoke):
        launch = _record_launch(repository, launch, number, reserve, stop=stop, permitted=permitted,
            authorize_reservation=lambda: authorize(prep.collection_bases[number - 1], number), effect_scope=effect_scope)
        try:
            value = invoke_reserved(launch, number, invoke)
        except (ReviewPreparationRefused, ReviewDispatchRefused) as refused:
            return _record_launch(repository, launch, number, "dispatch_refused", _report_failure(refused), stop=stop,
                                  effect_scope=effect_scope)
        except Exception:
            raise AnswerError("launch_unknown", reason="incomplete") from None
        return _record_launch(repository, launch, number, started, value, stop=stop, effect_scope=effect_scope)

    slot = launch.slots[number - 1]
    if slot.phase == "issued":
        launch = dispatch(launch, "reserve_thread", "thread_started",
                          lambda: host.create_reviewer(model=grant.model, effort=grant.effort))
        slot = launch.slots[number - 1]
    if slot.phase == "thread_started":
        launch = dispatch(launch, "reserve_turn", "turn_started",
                          lambda: host.start_review(slot.reviewer_id, request, model=grant.model, effort=grant.effort))
    return launch


def _report_failure(exc):
    if isinstance(exc, ReviewPreparationRefused):
        return exc.reason
    if isinstance(exc, RepositoryError) and exc.code == "binding_mismatch":
        return "binding_mismatch"
    if isinstance(exc, AnswerError):
        kind = exc.failure["class"]
        if kind in REVIEW_RESULTS:
            return kind
    return "collection_unavailable"


def _collection_interrupted(error):
    from .review_effect_scope import TaskEffectBusy

    return (is_repository_contention(error) or isinstance(error, TaskEffectBusy)
            or isinstance(error, AnswerError) and error.failure["class"] == "collection_unavailable"
            and error.failure["reason"] == "transport_unavailable")


def _observe_authorization(check, *, nonblocking=False):
    # Project resolution may sanitize a core read error to a refusal or false.
    with observe_read_contention(nonblocking=nonblocking) as observation:
        try:
            result = check()
        except Exception:
            if not observation.busy:
                raise
        if observation.busy:
            raise ObservationBusy()
        return result


def _saved_outcome(service, progress, slot, record):
    if record["binding"] is None:
        return slot.refusal
    if slot.phase != "bound" or record["binding"] != _binding(progress, slot):
        raise AnswerError("binding_mismatch", reason="conflict")
    failure = worker_terminal_failure(record)
    if failure is not None:
        service.check_basis(record["basis"], slot.slot)
        raise AnswerError(failure["class"], failure["field"], failure["reason"])
    if record["tracking_state"] == "frozen":
        service.readback_item(slot.slot)
        return "ok"
    return None


def _collect(service, host, progress, slot, *, authorize_read):
    # The App Server proves the actual first user input and final assistant item
    # within this issued thread and turn before we bind an answer to this slot.
    try:
        observed = host.observe(slot.reviewer_id, slot.turn_id, slot.request_digest)
    except OSError:
        raise AnswerError("collection_unavailable", reason="transport_unavailable") from None
    authorize_read()
    service.bind(slot.slot, _binding(progress, slot))
    service.observe(slot.slot, observed)
    service.readback_item(slot.slot)


def run_reviews(repo, scope, progress, parent_host, *, permitted, stop, require_preparation,
                read_permitted=None, on_attention=None):
    """A lost launch reply consumes its reservation. Only recorded IDs may be reobserved."""
    offer = progress.offer
    observing = progress.has_running_reviews()
    outcomes = ([None if code in PENDING_REVIEW_RESULTS else code for code in progress.review_results]
                if observing else [None] * offer.reviewers)
    launch = None
    reporting_attention = False
    retrying = set()

    def check_permission():
        enabled = _observe_authorization(permitted)
        if enabled is None:
            raise AnswerError("collection_unavailable", reason="transport_unavailable")
        return enabled

    def require_permission():
        if not check_permission():
            raise AnswerError("collection_unavailable", reason="incomplete")
        return True

    def load_before_dispatch(load):
        if observing:
            return load()
        return _observe_local(load, stop, permitted=check_permission)

    try:
        prep = load_before_dispatch(lambda: _preparation(scope, progress))
        args = SimpleNamespace(task_id=offer.basis.task_id, directory=offer.directory, reviewers=offer.reviewers)
        issued = _requests(repo, args, prep.packet_path, collected=True, export_packet_digest=prep.packet_digest,
                           issued_request_digest=prep.collection_bases[0]["request_digest"])["review_requests"]
        if tuple(item["result_path"] for item in issued) != prep.result_paths:
            raise AnswerError("binding_mismatch", reason="identity")
        requests = tuple(item["request"] for item in issued)
        digests = tuple("sha256:" + sha256(request.encode("utf-8")).hexdigest() for request in requests)
        if digests != tuple(basis["request_digest"] for basis in prep.collection_bases):
            raise AnswerError("binding_mismatch", reason="identity")
        journal = _journal(scope, progress)
        service = service_for(repo, scope, prep, prep.collection_bases[0], enabled=require_permission)
        if observing:
            launch = journal.read_observation()
            if (launch.basis.attempt_id != offer.attempt_id or launch.basis.preparation_id != prep.preparation_id
                    or launch.basis.parent_id != offer.parent_id or launch.basis.parent_turn != progress.parent_turn
                    or tuple(slot.request_digest for slot in launch.slots) != digests):
                raise AnswerError("binding_mismatch", reason="identity")
        else:
            def initialize():
                from .review_effect_scope import TaskEffectBusy

                try:
                    with service.effect_scope():
                        return journal.initialize(progress, prep, digests)
                except TaskEffectBusy as exc:
                    raise RepositoryError("writer_busy") from exc
            launch = load_before_dispatch(initialize)
        needs_issuance = not observing and any(slot.phase in {"issued", "thread_started"} for slot in launch.slots)
        records = load_before_dispatch(service.repository.read) if needs_issuance else service.repository.read()
        for index, (slot, record) in enumerate(zip(launch.slots, records, strict=True)):
            if outcomes[index] is not None:
                continue
            try:
                outcomes[index] = _saved_outcome(service, progress, slot, record)
                if slot.phase in {"thread_pending", "turn_pending"}:
                    outcomes[index] = "launch_unknown"
            except Exception as exc:
                if _collection_interrupted(exc):
                    if observing:
                        raise
                    retrying.add(index)
                elif isinstance(exc, AnswerError):
                    outcomes[index] = _report_failure(exc)
                else:
                    raise
        if None not in outcomes:
            return tuple(outcomes)

        def authorize(basis, number):
            service.check_basis(basis, number)
            if stop.is_set():
                raise AnswerError("collection_unavailable", reason="incomplete")

        def authorize_read():
            if stop.is_set() or not (read_permitted or check_permission)():
                raise AnswerError("collection_unavailable", reason="incomplete")

        # Only the invocation that obtained the durable reservation installs this
        # authority. It also covers resume and the subsequent first-turn send.
        reservation = None

        def invoke_reserved(owned, number, invoke):
            nonlocal reservation
            reservation = (owned, number)
            try:
                return invoke()
            finally:
                reservation = None

        def check_effect():
            if reservation is None:
                raise AnswerError("binding_mismatch", reason="identity")
            owned, number = reservation
            require_preparation()
            service.check_basis(prep.collection_bases[number - 1], number)
            current = journal.read_observation()
            if not owned.same_issuance(current) or owned.slots[number - 1] != current.slots[number - 1]:
                raise AnswerError("binding_mismatch", reason="conflict")
            if stop.is_set() or not check_permission():
                raise AnswerError("collection_unavailable", reason="incomplete")

        def authorize_effect():
            try:
                _, contended = _observe_local_with_contention(lambda: _observe_authorization(check_effect, nonblocking=True),
                    stop, permitted=read_permitted or check_permission)
                return contended
            except ReviewPreparationRefused:
                raise
            except AnswerError as exc:
                raise ReviewDispatchRefused(exc.failure["class"], exc.failure["field"], exc.failure["reason"]) from None
            except Exception as exc:
                # Only local checks ran. An unavailable check has a known unsent outcome.
                raise ReviewDispatchRefused(_report_failure(exc), reason="incomplete") from None

        if stop.is_set():
            return None
        may_open = (_observe_local(check_permission, stop, permitted=read_permitted)
                    if needs_issuance else check_permission())
        if not may_open:
            return tuple(code or "unavailable" for code in outcomes)
        with parent_host.open_reviewers(repo, stopped=stop.is_set, authorize_read=authorize_read,
                                        authorize_effect=authorize_effect) as host:
            for number, request in enumerate(() if observing else requests, 1):
                if outcomes[number - 1] is not None:
                    continue
                if stop.is_set():
                    return None
                try:
                    launch = _issue(prep, journal, launch, number, host, request, offer.worker_review,
                                    authorize=authorize, invoke_reserved=invoke_reserved, stop=stop,
                                    permitted=check_permission, effect_scope=service.effect_scope)
                except Exception as exc:
                    current = _observe_local(journal.read_observation, stop, permitted=check_permission)
                    if not launch.same_issuance(current):
                        raise RepositoryError("binding_mismatch") from None
                    launch = current
                    outcomes[number - 1] = _report_failure(exc)
                if launch.slots[number - 1].phase in {"thread_pending", "turn_pending"}:
                    outcomes[number - 1] = "launch_unknown"
                elif launch.slots[number - 1].phase == "refused" and outcomes[number - 1] is None:
                    outcomes[number - 1] = launch.slots[number - 1].refusal
            next_policy_check = monotonic() + 30
            while None in outcomes and not stop.is_set():
                if monotonic() >= next_policy_check:
                    require_permission()
                    next_policy_check = monotonic() + 30
                for index, slot in enumerate(launch.slots):
                    if outcomes[index] is not None:
                        continue
                    try:
                        if slot.phase != "bound":
                            raise RepositoryError("binding_mismatch")
                        if index in retrying:
                            if stop.is_set():
                                return None
                            require_permission()
                            # Recover a completed save or a durable refusal before another host read.
                            record = service.repository.read()[index]
                            service.check_basis(record["basis"], slot.slot)
                            outcomes[index] = _saved_outcome(service, progress, slot, record)
                            if outcomes[index] is not None:
                                continue
                        _collect(service, host, progress, slot, authorize_read=authorize_read)
                        outcomes[index] = "ok"
                    except AnswerTurnInProgress:
                        retrying.discard(index)
                        continue
                    except Exception as exc:
                        if _collection_interrupted(exc):
                            if index in retrying:
                                outcomes[index] = "collection_pending"
                            retrying.add(index)
                        else:
                            outcomes[index] = _report_failure(exc)
                if None in outcomes:
                    waiting_to_retry = any(outcomes[index] is None for index in retrying)
                    if (on_attention is not None and (observing or not waiting_to_retry
                            and not {"launch_unknown", "collection_pending"}.isdisjoint(outcomes))):
                        reporting_attention = True
                        finished = on_attention(tuple(code or "in_progress" for code in outcomes))
                        reporting_attention = False
                        if finished is not False:
                            on_attention = None
                    stop.wait(2)
            if stop.is_set():
                return None
    except Exception as exc:
        if reporting_attention:
            # The delegation owner reconciles its notification journal. This
            # exception supplies no evidence about an assigned review turn.
            raise
        if stop.is_set():
            return None
        interrupted = _collection_interrupted(exc)
        for index, code in enumerate(outcomes):
            if code is None:
                if observing and interrupted:
                    # A temporary outage supplies no new outcome for this notified slot.
                    outcomes[index] = progress.review_results[index]
                elif interrupted and launch is not None:
                    slot = launch.slots[index]
                    if slot.phase == "bound":
                        outcomes[index] = "collection_pending"
                    elif slot.phase in {"thread_pending", "turn_pending"}:
                        outcomes[index] = "launch_unknown"
                    else:
                        outcomes[index] = slot.refusal or _report_failure(exc)
                else:
                    outcomes[index] = _report_failure(exc)
    return tuple(outcomes)
