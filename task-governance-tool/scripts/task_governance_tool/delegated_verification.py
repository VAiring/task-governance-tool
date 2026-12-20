"""Persist the standard entry's bounded offer and admit its authenticated worker."""

from concurrent.futures import Future
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from . import maintenance
from . import review_finalization_git as git
from . import review_handoff_transport as files
from . import verification_runner_service as runner
from .completion import GitCommitReadUnavailable, require_observed_git_reads
from .delegated_verification_repository import (DelegationRepository, Offer, PENDING_REVIEW_RESULTS,
                                               WorkerReviewGrant, notification_dispatch_value)
from .prior_notice_admission import (HISTORICAL_ADMISSION_ACTIONS, MANUAL_COMPLETION_ACTION,
                                     reject_occupied_offer, require_prior_notices)
from .review_handoff_scope import (ReviewHandoffFileReadUnavailable, ReviewHandoffIgnoreRequired, error_code,
                                  record_ignore_failure, require_ignored_report_paths, resolve)
from .review_finalization_repository import FinalizationRepository
from .review_finalization_subject import require_offer_subject
from .review_effect_scope import TaskEffectBusy
from .review_preparation_repository import PreparationRepository
from .reviews import read_review_target_authority_basis
from .sqlite_connection import is_sqlite_busy_or_locked
from .review_wait_runtime.request_repository import ParentDispatchRepository
from .review_wait_runtime.review_wait_direct import _terminal
from .review_wait_runtime.review_wait_host import HostAdapterError
from .review_wait_runtime.review_wait_repository import RepositoryError, is_repository_contention
from .session_identity import CallerIdentity
from .setup_feature_config import answer_collection_allowed, read_choices
from .state_paths import StatePathError, path_lexically_exists, unavailable_file_read


_PASSIVE_AUTHORITY_CHECK_SECONDS = 30
_GIT_RECONCILIATION_SECONDS = 10 * 60
_PRIOR_WARNINGS = "prior_maintenance_warnings"
_GIT_UNAVAILABLE = (git.GitSnapshotUnavailable, runner.VerificationRunnerGitUnavailable, files.HandoffIgnoreUnavailable)


def _journal(paths, parent_id, task_id, generation):
    return DelegationRepository(paths.delegated_verification_store(parent_id, task_id, generation))


def _matches_issuance(offer, prep, intent, intent_path):
    expected = tuple(offer.directory + f"/review-{n}.json" for n in range(1, offer.reviewers + 1))
    prep_basis = dict(prep.basis, parent_thread_id=prep.basis["parent_session_id"])
    return (prep.route == "integrated" and prep.finalization_store == intent_path.name
            and prep.packet_path == intent.packet_path == offer.directory + "/packet.json"
            and prep.worker_attempt_id == (offer.attempt_id if offer.worker_review else None)
            and prep.packet_digest == intent.packet_digest
            and prep.result_paths == intent.result_paths == expected and intent.branch == offer.branch
            and intent.commit_message == offer.commit_message
            and all(prep_basis.get(k) == intent.basis.get(k) == v for k, v in offer.handoff_basis().items())
            and prep.basis["artifact_manifest_id"] == intent.basis["artifact_manifest_id"]
            and intent.continuation_id is None)


def automatic_registration_pending(finalizer, intent, state):
    """Only the original automatic round qualifies. Ordinary resume proves its own sources."""
    if intent.continuation_id is not None:
        return False
    paths = finalizer.resolution.paths
    identity = finalizer.caller.require(), finalizer.task_id, finalizer.generation
    try:
        offer = state.offer
        if (not state.auto_finalizing or state.preparation_id is None
                or (offer.parent_id, offer.basis.task_id, offer.basis.target_generation) != identity):
            return False
        prep = PreparationRepository(paths.review_preparation_store(*identity)).read_current(observation=True)
        return (prep.preparation_id == state.preparation_id
                and _matches_issuance(offer, prep, intent, finalizer.path))
    except (RepositoryError, StatePathError, OSError) as error:
        if is_repository_contention(error):
            raise
        return False


def _require_prior_offer_identity(old, offer, generation):
    if (old.parent_id != offer.parent_id or old.basis.project_id != offer.basis.project_id
            or old.basis.task_id != offer.basis.task_id or old.basis.target_generation != generation):
        files.fail("review_target_mismatch")


def _previous_offer_state(paths, offer):
    generation = offer.basis.target_generation
    if generation <= 1:
        return None
    path = paths.delegated_verification_store(offer.parent_id, offer.basis.task_id, generation - 1)
    if not _offer_journal_present(path):
        return None
    state = DelegationRepository(path).read_observation()
    _require_prior_offer_identity(state.offer, offer, generation - 1)
    return state


def _offer_journal_present(path):
    if path_lexically_exists(path):
        return True
    if any(path_lexically_exists(path.with_name(path.name + suffix)) for suffix in ("-journal", "-wal", "-shm")):
        files.fail("handoff_state_unavailable")
    return False


def _prior_directory_reservation(repo, paths, offer, before, *, names=None):
    if before <= 1:
        return None
    generations, _ = paths.prior_delegated_operation_generations(offer.parent_id, offer.basis.task_id, before,
                                                                  names=names)
    for generation in generations:
        old = _journal(paths, offer.parent_id, offer.basis.task_id, generation).read_offer()
        _require_prior_offer_identity(old, offer, generation)
        if files.same_handoff_directory(repo, old.directory, offer.directory):
            return old
    return None


def _require_same_offer_placement(old, offer):
    if (old.project_path_hash != offer.project_path_hash
            or old.project_binding_generation != offer.project_binding_generation):
        files.fail("review_target_mismatch")


def _recovered_journal(paths, offer):
    return DelegationRepository(paths.delegated_review_recovery_store(
        offer.parent_id, offer.basis.task_id, offer.basis.target_generation))


def _require_recovered_progress(original, current, preparation_id):
    if not DelegationRepository.matches_recovered_progress(original, current, preparation_id):
        files.fail("review_continuation_conflict")


def _offered(offer):
    return {"ok": True, "status": "offered", "parent_may_end": False,
            "task_id": offer.basis.task_id, "target_generation": offer.basis.target_generation,
            "attempt_id": offer.attempt_id}


def _read_delegated_task(scope, task_id):
    from .storage import connect_initialized_readonly
    from .tasks import read_internal_task

    target = scope.target
    with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
        return read_internal_task(connection, target.project.project_id, task_id)


def _identify_current_replay(scope, args, caller, grant):
    """Identify the original request without deciding whether it can be replayed."""
    target = scope.target
    project_id = target.project.project_id
    task = _read_delegated_task(scope, args.task_id)
    if task is None or not task["review_target_generation"]:
        return None
    parent = caller.require()
    generation = task["review_target_generation"]
    path = scope.paths.delegated_verification_store(parent, args.task_id, generation)
    if not _offer_journal_present(path):
        return None
    state = DelegationRepository(path).read_observation()
    old = state.offer
    requested = getattr(args, "rereview_of_generation", None)
    explicit_replay = requested is not None and old.rereview_of_generation is not None
    if (old.directory != args.directory or requested == generation or not
            (state.auto_finalizing or explicit_replay or _settled_attention(state)
             or state.can_recover_automatic_review())):
        return None
    if requested != old.rereview_of_generation:
        files.fail("review_target_mismatch")
    if (old.parent_id != parent or old.basis.task_id != args.task_id or old.basis.target_generation != generation
            or old.basis.project_id != project_id or old.project_path_hash != target.binding_path_hash
            or old.project_binding_generation != target.binding_generation or old.reviewers != args.reviewers
            or old.worker_review != grant or args.commit_message is not None and args.commit_message != old.commit_message
            or task["current_contract_revision"] != old.basis.contract_revision
            or task["review_target_kind"] != "git_snapshot" or task["review_target_value"] != old.basis.target_value
            or task["review_target_base_revision"] != old.basis.target_base_revision):
        files.fail("review_target_mismatch")
    return state


def _retained_finalizing_offer(repo, scope, args, caller, grant):
    """Use the shared replay check before returning a retained current offer."""
    from .review_finalization import Finalizer

    state = _identify_current_replay(scope, args, caller, grant)
    if state is None:
        return None
    offer = state.offer
    require_offer_subject(scope.paths, offer, before_capture=state.phase == "offered")
    finalizer = Finalizer(repo, args.task_id, caller, generation=offer.basis.target_generation)
    if finalizer.journal is None and state.preparation_id is not None:
        files.fail("finalization_not_prepared")
    record = finalizer.journal.read_observation() if finalizer.journal is not None else None
    finalizer.require_original_report_authority(offer.handoff_basis(), record, replay_branch=offer.branch)
    return offer


def _settled_review_result(state):
    return ((state.finalization_outcome is not None and not state.has_running_reviews()
             and _settled_notification(state)) or _settled_attention(state))


def _settled_attention(state):
    return (state.offer.auto_finalize and state.reason == "review_answer_attention"
            and state.preparation_id is not None and state.phase == "received"
            and state.settled_results == ("ok",) * state.offer.reviewers)


def _settled_notification(state):
    return state.phase == "received" or state.phase == "sent" and state.transport == "rejected"


def _review_progress(repo, scope, original, *, observe_packet=False):
    """Bind the recovery to its original attempt before inspecting its material."""
    if not original.can_recover_automatic_review():
        return original
    offer = original.offer
    recovered = _recovered_journal(scope.paths, offer)
    if not path_lexically_exists(recovered.path):
        return original
    progress = recovered.read_observation()
    preparation_id = DelegatedVerification._published_preparation(
        repo, offer, CallerIdentity(offer.parent_id), require_unused=False, initial_round=True,
        observe_packet=observe_packet)
    if preparation_id is None:
        files.fail("handoff_state_unavailable")
    _require_recovered_progress(original, progress, preparation_id)
    return progress


def _require_prior_replay(repo, scope, offer, state, requested, *, historical=False):
    old, basis = state.offer, offer.basis
    _require_same_offer_placement(old, offer)
    if (old.directory != offer.directory or state.phase == "offered"
            or requested == old.basis.target_generation
            or requested == basis.target_generation - 1
            or old.basis.target_value != basis.target_value
            or old.basis.target_base_revision != basis.target_base_revision):
        files.fail(files.RESERVED_DIRECTORY)
    if (requested != old.rereview_of_generation or old.reviewers != offer.reviewers or old.branch != offer.branch
            or old.worker_review != offer.worker_review or old.auto_finalize != offer.auto_finalize
            or offer.commit_message is not None and offer.commit_message != old.commit_message
            or old.basis != replace(basis, target_generation=old.basis.target_generation,
                                    plan_publication_source_digest=old.basis.plan_publication_source_digest)):
        files.fail("review_target_mismatch")
    if historical and not _settled_review_result(_review_progress(repo, scope, state)):
        files.fail(files.RESERVED_DIRECTORY)
    require_offer_subject(scope.paths, old, before_capture=False)


def _rereview_continuations(scope, offer, generation):
    from .review_continuation_repository import read_target_continuations
    from .storage import connect_initialized_readonly

    basis = offer.basis
    with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=basis.task_id)) as connection:
        return read_target_continuations(connection, project_id=basis.project_id, task_id=basis.task_id,
                                         target_generation=generation)


def _observe_delegated_handoff(repo, target, offer, read, *, track_history=True):
    from .review_effect_scope import observe_task_effect_history
    from .review_finalization import _use_runner_selector
    from .verification_runner_selection import select_current_verification_runner_basis

    if not target.canonical_fixed:
        return read(), lambda: None
    history = observe_task_effect_history(target, offer.basis.task_id) if track_history else None
    runner_inputs = []

    def select(runner_target, *, task):
        try:
            inputs = runner._observe_runner_launch_inputs(runner_target)
        except runner.VerificationRunnerServiceError as exc:
            raise files.HandoffIgnoreUnavailable("handoff_ignore_required") from exc
        selection = select_current_verification_runner_basis(runner_target, task=task)
        runner_inputs.append(inputs)
        return selection

    with _use_runner_selector(select):
        result, confirm_inputs = files.observe_handoff_read(repo, read, branch=offer.branch)
    try:
        confirmations = tuple((observe_git(), confirm_package) for observe_git, confirm_package in runner_inputs)
    except runner.VerificationRunnerServiceError as exc:
        raise files.HandoffIgnoreUnavailable("handoff_ignore_required") from exc

    def confirm():
        if history is not None and not history():
            files.fail("review_target_mismatch")
        confirm_inputs()
        for confirm_git, confirm_package in confirmations:
            try:
                confirm_git()
            except runner.VerificationRunnerServiceError as exc:
                raise files.HandoffIgnoreUnavailable("handoff_ignore_required") from exc
            if not confirm_package():
                files.fail("review_target_mismatch")

    return result, confirm


class _AdmissionMergeUnavailable(files.HandoffIgnoreUnavailable):
    """Keep the existing prelaunch merge-read reason through shared classification."""


def _require_offer_output_placement(repo, offer):
    from .review_handoff_preparation import _directory

    if files.handoff_directory_exists(files.relative_path(repo, offer.directory)):
        files.fail("handoff_destination_exists")
    _directory(repo, offer.directory, require_observed_git=True)
    for name in ("packet.json", *(f"review-{slot}.json" for slot in range(1, offer.reviewers + 1))):
        files.require_ignored(repo, offer.directory + "/" + name, require_observed_git=True)


def _raise_admission_git_error(repo, offer, error):
    # Call only after the failed observation or write scope has unwound.
    # Physical Git input drift alone proves neither target drift nor a refusal.
    try:
        git.matching_snapshot(repo, base=offer.basis.target_base_revision,
                              fingerprint=offer.basis.target_value, expected_branch=offer.branch)
    except git.FinalizationGitError as exc:
        if exc.code == "review_target_mismatch":
            raise files.HandoffError("review_target_mismatch") from git.GitSnapshotMismatch(
                "review_target_mismatch", "The current Git target changed", "review_target_value")
        raise files.HandoffIgnoreUnavailable("handoff_ignore_required") from error
    except (git.GitSnapshotError, OSError, RepositoryError):
        raise files.HandoffIgnoreUnavailable("handoff_ignore_required") from error
    try:
        git.require_no_pending_merge(repo, present_code="review_target_mismatch")
    except git.FinalizationGitError as exc:
        if exc.code == "review_target_mismatch":
            raise files.HandoffError("review_target_mismatch") from git.GitSnapshotMismatch(
                "review_target_mismatch", "The current Git target changed", "review_target_value")
        raise _AdmissionMergeUnavailable("handoff_ignore_required") from exc
    except (git.GitSnapshotError, OSError, RepositoryError) as exc:
        raise _AdmissionMergeUnavailable("handoff_ignore_required") from exc
    # A fresh, conclusive permission refusal has its own existing response.
    # A successful lookup still cannot renew the failed observation's authority.
    _require_offer_output_placement(repo, offer)
    raise files.HandoffIgnoreUnavailable("handoff_ignore_required") from error


@contextmanager
def _admission_git_errors(repo, offer):
    from .review_handoff_git_inputs import GitInputsChanged

    try:
        yield
    except files.HandoffIgnoreUnavailable as error:
        _raise_admission_git_error(repo, offer, error)
    except runner.VerificationRunnerServiceError as error:
        if error.code == "target_stale" and isinstance(
                error.__cause__, (GitInputsChanged, runner.VerificationRunnerGitUnavailable)):
            _raise_admission_git_error(repo, offer, error)
        raise


def _admission_refusal_reason(error):
    if isinstance(error, _AdmissionMergeUnavailable):
        return "target_unavailable"
    if isinstance(error.__cause__, git.GitSnapshotMismatch):
        return "target_changed"
    if error.code == "handoff_ignore_required" and not isinstance(error, files.HandoffIgnoreUnavailable):
        return error.code
    return (error.code if error.code in HISTORICAL_ADMISSION_ACTIONS or error.code in _OFFER_POLICY_REFUSALS
            or error.code in {"reconciliation_required", "database_busy", "handoff_state_unavailable", files.RESERVED_DIRECTORY}
            else "handoff_unavailable")


def _observe_prior_admission(repo, scope, offer, *, placement=None, names=None, read_first_turns=None):
    def read():
        if placement is not None:
            placement()
        return (_require_rereview(repo, scope, offer),
                require_prior_notices(repo, scope, offer, names=names, read_first_turns=read_first_turns))

    # Each caller observes the Task's markers before it takes the name inventory.
    return _observe_delegated_handoff(repo, scope.target, offer, read, track_history=False)


def _read_first_turns(assignments, open_host):
    from .delegated_review_history import observe_issued_first_turn
    from .review_answer import AnswerError

    observations = []
    try:
        with open_host() as host:
            if not callable(getattr(host, "read_issued_first_turn", None)):
                return ()
            for assignment in assignments:
                observations.append(observe_issued_first_turn(host, assignment))
    except (AnswerError, HostAdapterError, OSError):
        # A later read or shutdown failure leaves earlier verified slots intact.
        pass
    return tuple(observations)


@contextmanager
def _reservation_turn_reader(repo, authorize_read):
    from .review_wait_runtime import item_reader
    from .review_wait_runtime.worker_reviewer_host import WorkerReviewerHost

    # The existing reader admits only the host-selected, installed runtime
    # sharing this Codex home and exposes only its three history-read methods.
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    authorize_read()
    with item_reader.open_reader(item_reader.installed_runtime(home), home) as read:
        yield WorkerReviewerHost(repo, lambda method, params: read(method, **params), authorize_read=authorize_read)


def _require_rereview(repo, scope, offer):
    from .review_finalization import FinalizationError, Finalizer

    generation = offer.rereview_of_generation
    if generation is None:
        return
    saved = _previous_offer_state(scope.paths, offer)
    if saved is None:
        files.fail("review_target_mismatch")
    old = saved.offer
    expected = dict(offer.handoff_basis(), target_generation=generation)
    if (old.handoff_basis() != expected or old.branch != offer.branch or old.directory == offer.directory
            or not old.auto_finalize):
        files.fail("review_target_mismatch")
    progress = _review_progress(repo, scope, saved, observe_packet=True)
    if not _settled_review_result(progress):
        files.fail("review_target_mismatch")
    if progress is not saved:
        # The recovery suppresses only an original notice without a send fence.
        # Re-read after recovery exists so a previously acquired fence is visible.
        original = _journal(scope.paths, old.parent_id, old.basis.task_id, generation).read_observation()
        _require_recovered_progress(original, progress, progress.preparation_id)
        if original.fence is not None and not _settled_notification(original):
            files.fail("review_target_mismatch")
    finalizer = Finalizer(repo, offer.basis.task_id, CallerIdentity(offer.parent_id), generation=generation)
    if finalizer.journal is None:
        files.fail("finalization_not_prepared")
    record = finalizer.journal.read()
    if (any(record.basis.get(k) != v for k, v in expected.items())
            or record.commit != "not_started" or record.completion != "not_started"
            or record.candidate is not None or record.reviewer_blocker or record.branch != old.branch
            or record.commit_message != old.commit_message):
        files.fail("review_target_mismatch")
    prior_registration = None
    try:
        finalizer._matched_state(record)
        if _settled_attention(progress):
            initial = record if record.continuation_id is None else finalizer.journal.read_initial_observation()
            observed = DelegatedVerification._published_preparation(
                repo, old, finalizer.caller, require_unused=False, initial_round=True)
            if (observed != progress.preparation_id or initial.reviewer_blocker or not initial.originals
                    or {actor for actor, _ in initial.originals} != {
                        actor for actor, _, status in initial.reviewer_observations if status == "completed"}):
                files.fail("review_target_mismatch")
            if initial is not record:
                finalizer._require_registration(initial)
                prior_registration = initial
        continuations = _rereview_continuations(scope, offer, generation)
        if record.continuation_id is None:
            if continuations:
                files.fail("review_continuation_conflict")
        else:
            from .review_handoff_continuation import require_settled_rereview_round
            if not continuations:
                files.fail("review_continuation_conflict")
            require_settled_rereview_round(scope.paths, record, continuations[-1])
        finalizer._require_registration(record)
    except FinalizationError as error:
        files.fail(error.code)
    return runner.RereviewPredecessor(record, continuations, prior_registration)


def _replay_current_offer(paths, current, offer, subject):
    old = current.offer
    # After the claim, re-presentation only reconciles that attempt. The
    # candidate can already be the current Plan after a committed write.
    retained_basis = offer.basis if current.phase == "offered" else replace(
        offer.basis, plan_publication_source_digest=old.basis.plan_publication_source_digest,
    )
    if old != replace(offer, basis=retained_basis, attempt_id=old.attempt_id, notification_id=old.notification_id,
                      commit_message=old.commit_message if subject is None else subject):
        files.fail("review_target_mismatch")
    require_offer_subject(paths, old, before_capture=current.phase == "offered")
    return _offered(old)


_OFFER_POLICY_REFUSALS = frozenset({"review_wait_not_enabled", "review_answer_collection_unavailable",
                                    "automatic_finalization_disabled"})


def _require_current_automatic_offer_policy(skill):
    """Read the bounded Setup choices immediately before a new automatic effect."""
    try:
        _, choices = read_choices(skill)
    except (OSError, ValueError, StatePathError):
        files.fail("review_wait_not_enabled")
    if choices.get("review_wait") is not True:
        files.fail("review_wait_not_enabled")
    if choices.get("automatic_finalization", True) is not True:
        files.fail("automatic_finalization_disabled")
    if choices.get("review_answer_collection") is not True:
        files.fail("review_answer_collection_unavailable")


def prepare_offer(repo, args, caller):
    from .review_handoff_preparation import _commit_message
    from .task_values import validate_task_id
    if args.records_only or args.operation != "prepare-finalization":
        files.fail("runner_execution_requires_authorization")
    args.task_id = validate_task_id(args.task_id)
    subject = args.commit_message
    if subject is not None:
        _commit_message(subject)
    skill = Path(__file__).absolute().parents[2]
    if read_choices(skill)[1].get("review_wait") is not True:
        files.fail("review_wait_not_enabled")
    grant = None
    model, effort = getattr(args, "reviewer_model", None), getattr(args, "reviewer_effort", None)
    auto_finalize = getattr(args, "auto_finalize", False)
    if getattr(args, "launch_reviewers", False):
        from .review_answer import AnswerError
        if not answer_collection_allowed(skill):
            files.fail("review_answer_collection_unavailable")
        try:
            grant = WorkerReviewGrant(model, effort)
        except (AnswerError, TypeError, ValueError):
            files.fail("handoff_invalid_input")
    elif model is not None or effort is not None or auto_finalize:
        files.fail("handoff_invalid_input")
    parent_id = caller.require()
    scope = resolve(repo, writing=True)
    target, paths = scope.target, scope.paths
    if args.source_operation == "target" and auto_finalize:
        old = _retained_finalizing_offer(repo, scope, args, caller, grant)
        if old is not None:
            return _offered(old)
    git_inputs = confirm_package = None
    if target.canonical_fixed:
        git_inputs, confirm_package = runner._observe_runner_launch_inputs(target)
    basis, observed_authority = runner.capture_delegated_runner_preflight(target, args.task_id, caller=caller,
                                                                          allow_plan_publication=auto_finalize)
    git.require_git_root(repo)
    branch = git.branch(repo)
    git.require_no_pending_merge(repo)
    git.matching_snapshot(repo, base=basis.target_base_revision, fingerprint=basis.target_value, expected_branch=branch)
    rereview = getattr(args, "rereview_of_generation", None)
    offer = Offer(basis, parent_id, target.binding_path_hash, target.binding_generation, args.directory,
                  args.reviewers, branch, runner.new_delegated_runner_attempt_id(), str(uuid4()), grant, auto_finalize,
                  commit_message=subject)
    journal_path = paths.delegated_verification_store(parent_id, basis.task_id, basis.target_generation)
    from .review_effect_scope import observe_task_effect_history

    confirm_history = observe_task_effect_history(target, basis.task_id)
    current_exists = _offer_journal_present(journal_path)
    names = paths.review_wait_names()
    old_state = _previous_offer_state(paths, offer)
    if old_state is not None:
        old = old_state.offer
        if files.same_handoff_directory(repo, old.directory, offer.directory):
            _require_prior_replay(repo, scope, offer, old_state, rereview)
            return _offered(old)
    current = DelegationRepository(journal_path).read() if current_exists else None
    if current is None or current.offer.directory != offer.directory:
        earlier = _prior_directory_reservation(repo, paths, offer, basis.target_generation - 1, names=names)
        if earlier is not None:
            _require_same_offer_placement(earlier, offer)
            if args.source_operation != "target" or not auto_finalize:
                files.fail(files.RESERVED_DIRECTORY)
            if earlier.directory != offer.directory:
                files.fail(files.RESERVED_DIRECTORY)
            retained = _journal(paths, parent_id, basis.task_id, earlier.basis.target_generation).read_observation()
            if retained.offer != earlier:
                files.fail("review_target_mismatch")
            _require_prior_replay(repo, scope, offer, retained, rereview, historical=True)
            return _offered(earlier)
    if rereview is not None:
        if (type(rereview) is not int or rereview < 1 or rereview + 1 != basis.target_generation
                or not auto_finalize or args.source_operation != "target"):
            files.fail("review_target_mismatch")
        offer = replace(offer, rereview_of_generation=rereview)
    if current is not None and current.offer.has_same_authority(offer):
        return _replay_current_offer(paths, current, offer, subject)
    _commit_message(subject)
    from .review_finalization_subject import require_finalization_generation, reserve_offer_subject

    require_finalization_generation(basis.target_generation)

    def placement():
        git.matching_snapshot(repo, base=basis.target_base_revision, fingerprint=basis.target_value,
                              expected_branch=branch)
        git.require_no_pending_merge(repo)
        _require_offer_output_placement(repo, offer)

    from .review_effect_scope import native_intent_reservation, task_effect
    from .review_answer import AnswerError
    from .storage import connect_initialized_readonly

    def authorize_read():
        if read_choices(skill)[1].get("review_wait") is not True or not answer_collection_allowed(skill):
            raise AnswerError("collection_unavailable", reason="incomplete")
        with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=basis.task_id)) as con:
            if read_review_target_authority_basis(con, target.project, basis.task_id) != observed_authority:
                raise AnswerError("collection_unavailable", reason="incomplete")

    def read_first_turns(assignments):
        return _read_first_turns(assignments, lambda: _reservation_turn_reader(repo, authorize_read))

    with _admission_git_errors(repo, offer), ExitStack() as locks:
        (rereview_basis, require_locked), confirm_inputs = _observe_prior_admission(
            repo, scope, offer, placement=placement, names=names, read_first_turns=read_first_turns)
        confirm_git = git_inputs() if git_inputs is not None else None
        if confirm_package is not None:
            try:
                locks.enter_context(runner.runner_plan_mutation_lock(repo, target.skill_root))
            except runner.VerificationRunnerPlanError as exc:
                files.fail("database_busy" if exc.code == "plan_update_busy" else "handoff_state_unavailable")
        effect = locks.enter_context(task_effect(target, basis.task_id))
        with native_intent_reservation(target, basis.task_id) as connection:
            current_authority = read_review_target_authority_basis(connection, target.project, basis.task_id)
            if current_authority != observed_authority:
                files.fail("review_target_mismatch")
            if path_lexically_exists(journal_path):
                current = DelegationRepository(journal_path).read()
                if not current.offer.has_same_authority(offer):
                    reject_occupied_offer(connection, offer, current)
                return _replay_current_offer(paths, current, offer, subject)
            if not confirm_history():
                files.fail("review_target_mismatch")
            if require_locked is not None:
                require_locked(connection)
            if rereview_basis is not None:
                runner._require_rereview_predecessor_locked(connection, target, current_authority.task, rereview_basis)
            if confirm_git is not None:
                confirm_git()
            confirm_inputs()
            if confirm_package is not None and not confirm_package():
                files.fail("review_target_mismatch")
            if auto_finalize:
                _require_current_automatic_offer_policy(skill)
            if effect is not None:
                effect.mark(basis.target_generation)
            reserve_offer_subject(paths, offer)
            DelegationRepository(journal_path).create_offer(offer)
    return _offered(offer)


def _reply(state):
    status = state.status
    may_end = state.binding is not None and status in {"accepted", "publishing", "ready", "answers_ready"}
    return {"ok": may_end, "status": status, "parent_may_end": may_end,
            "task_id": state.offer.basis.task_id, "target_generation": state.offer.basis.target_generation,
            "attempt_id": state.offer.attempt_id, "preparation_id": state.preparation_id,
            "reason": None if status == "answers_ready" else state.reason,
            "transport": state.transport, "acknowledged_turn": state.receipt,
            **({"review_issues": state.review_issues()} if state.review_results else {})}


def _unavailable(state, reason="reconciliation_required"):
    if reason in HISTORICAL_ADMISSION_ACTIONS:
        return {**_reply(state), "ok": False, "status": "unavailable", "parent_may_end": False,
                "preparation_id": None, "reason": reason,
                "next_action": HISTORICAL_ADMISSION_ACTIONS[reason] + " " + MANUAL_COMPLETION_ACTION}
    return {**_reply(state), "ok": False, "status": "unavailable", "parent_may_end": False,
            "preparation_id": None, "reason": reason,
            **({"next_action": files.RESERVED_DIRECTORY_ACTION} if reason == files.RESERVED_DIRECTORY else {})}


@dataclass(frozen=True)
class _ActiveWorker:
    thread: Thread
    admission: Future
    waiting_for_parent: Event = field(default_factory=Event)


def _busy_read(error):
    from sqlite3 import Error
    return (isinstance(error, (BlockingIOError, TimeoutError))
            or isinstance(error, Error) and is_sqlite_busy_or_locked(error)
            or is_repository_contention(error) or getattr(error, "code", None) == "database_busy")


def _uncertain_read(error):
    return isinstance(error, OSError) or getattr(error, "code", None) in {"state_unreadable", "finalization_project_unavailable"}


class _FinalizationReadPending(Exception):
    """Retry the read-only report after releasing the parent dispatch lease."""

    def __init__(self, report=None):
        super().__init__(report["blocking_code"] if report is not None else "reconciliation_required")
        self.report = report


def _retryable_finalization_read(error):
    if isinstance(error, ReviewHandoffIgnoreRequired):
        return not error.observed
    return is_repository_contention(error) or isinstance(
        error, (*_GIT_UNAVAILABLE, GitCommitReadUnavailable, ReviewHandoffFileReadUnavailable))


def _publication_branch_matches(repo, offer):
    # The exact-current Runner observation already verifies HEAD and the staged
    # fingerprint. It does not distinguish branches at the same commit or a merge.
    return git.publication_target_matches(repo, offer.branch)


def _runner_refusal(observed):
    if observed.status == "passed":
        return None
    if observed.status == "not_launched":
        return observed.reason or "verification_unknown"
    return {"failed": "verification_failed", "stale": "target_changed",
            "not_admitted": "runner_unavailable"}.get(observed.status, "verification_unknown")


def _preparation_refusal(repo, state, observed, *, check_branch):
    """Classify one observation of the original attempt and its saved Packet binding."""
    reason = _runner_refusal(observed)
    if reason is not None:
        return reason
    binding_changed = observed.preparation_binding != state.binding
    if (check_branch or binding_changed) and not _publication_branch_matches(repo, state.offer):
        return "target_changed"
    return "preparation_stale" if binding_changed else None


def _read_notification_parent(host):
    try:
        return host.read_parent()
    except HostAdapterError as error:
        # Only retry a read whose relay has stopped. A changed identity, invalid
        # response or unresolved helper still requires explicit reconciliation.
        if (error.operation == "read_thread" and error.termination in {"confirmed", "not_attempted"}
                and error.boundary_reason in {"host_launch_failed", "host_initialize_failed",
                                              "host_response_timeout", "host_response_unavailable",
                                              "host_response_eof", "host_response_io_or_limit"}):
            return None
        raise
    except OSError:
        raise HostAdapterError("host_call_failed", operation="read_thread") from None


class DelegatedVerification:
    """Workers belong to the configured MCP session. Durable phases own every retry decision."""

    def __init__(self, *, compatible, launch_matches):
        from threading import Lock
        from .verification_runner_process import RunnerCancelSignal
        self._lock = Lock()
        self._workers = {}
        self._compatible = compatible
        self._launch_matches = launch_matches
        self._closed = Event()
        self._cancellation = RunnerCancelSignal()

    def resume_review(self, config, finalizer, original, preparation_id, resume_basis, metadata, *,
                      require_authority, diagnostic, observed_caller):
        from .review_finalization import resume_basis_digest
        offer = original.offer
        paths = finalizer.resolution.paths
        saved = _journal(paths, offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        recovered = _recovered_journal(paths, offer)
        parent_dispatch = ParentDispatchRepository(paths.review_wait_dispatch_store(offer.parent_id))
        from .review_effect_scope import generation_effect

        with (parent_dispatch.serial(),
              generation_effect(finalizer.resolution.target, offer.basis.task_id, offer.basis.target_generation),
              finalizer.journal.serial()):
            require_authority()
            current = saved.read_observation()
            if (current.offer != offer or current.binding != original.binding
                    or current.parent_turn != original.parent_turn or not current.can_recover_automatic_review()):
                files.fail("review_continuation_conflict")
            intent = finalizer.journal.read_observation()
            if resume_basis_digest(intent) != resume_basis:
                files.fail("review_continuation_conflict")
            finalizer._matched_state(intent, allow_done=True)
            if not path_lexically_exists(recovered.path):
                if self._published_preparation(config.repo, offer, finalizer.caller) != preparation_id:
                    files.fail("handoff_state_unavailable")
                recovered.create_recovered_review(current, preparation_id)
            _require_recovered_progress(current, recovered.read_observation(), preparation_id)
        return self.handle(config, _offered(offer), metadata, diagnostic=diagnostic,
                           observed_caller=observed_caller, recovered_journal=recovered)

    def handle(self, config, arguments, metadata, *, host_factory=None, diagnostic=None, observed_caller=None,
               recovered_journal=None):
        from .review_wait_runtime.delegated_verification_host import (
            DelegatedVerificationHost, FAILURE_ACTIONS, admitted_turn, failure_action,
        )
        if not self._compatible():
            return {"ok": False, "error": "runtime_identity_unavailable", "parent_may_end": False}
        parent = metadata["threadId"]
        turn = admitted_turn(metadata, observed_caller)
        scope = resolve(config.repo, writing=True)
        journal = recovered_journal or _journal(scope.paths, parent, arguments["task_id"], arguments["target_generation"])
        journal.effect_target = scope.target
        state = journal.read()
        offer = state.offer
        if (offer.attempt_id != arguments["attempt_id"] or offer.parent_id != parent
                or offer.basis.task_id != arguments["task_id"] or offer.basis.target_generation != arguments["target_generation"]
                or offer.basis.project_id != scope.target.project.project_id
                or offer.project_path_hash != scope.target.binding_path_hash
                or offer.project_binding_generation != scope.target.binding_generation):
            files.fail("review_target_mismatch")
        def observe_effects(reply):
            if diagnostic is not None and "attempt_id" in reply:
                settled = (reply["status"] in {"answers_ready", "received"} or reply["transport"] == "rejected"
                           or reply["status"] == "ready" and offer.worker_review is None)
                if reply["status"] == "answers_ready" and state.reason == "review_answer_attention":
                    settled = reply["acknowledged_turn"] is not None or reply["transport"] == "rejected"
                elif reply["status"] == "answers_ready" and offer.auto_finalize:
                    settled = False
                if any(item["reason"] in PENDING_REVIEW_RESULTS for item in reply.get("review_issues", ())):
                    settled = False
                diagnostic.retained_effects = "settled" if settled else "present_unresolved"

        def reply_to_parent(reply):
            observe_effects(reply)
            # Host and material reads or a shared admission Future can outlast intake authority.
            if reply["parent_may_end"]:
                permitted = self._delivery_enabled if "finalization" in reply else self._handoff_enabled
                if permitted(config.repo, offer) is not True:
                    return _unavailable(state)
            if reply.get("reason") in FAILURE_ACTIONS:
                return {**reply, "next_action": failure_action(reply["reason"], reply.get("review_issues", ()))}
            return reply

        observe_effects(_reply(state))
        try:
            require_offer_subject(scope.paths, offer, before_capture=state.phase == "offered")
        except files.HandoffError:
            return {"ok": False, "status": "unavailable", "parent_may_end": False, "reason": "handoff_unavailable"}
        factory = host_factory or DelegatedVerificationHost.from_environment
        host = factory(metadata=metadata, server_path=config.server_path, codex_home=config.codex_home,
                       confirmed_timezone=config.timezone, timezone_source="host_node_intl",
                       **({"observed_caller": observed_caller} if observed_caller is not None else {}))
        host.require_active_parent()
        if recovered_journal is None and state.can_recover_automatic_review():
            selected = _review_progress(config.repo, scope, state)
            if selected is not state and _settled_review_result(selected):
                return self._reported_reply(config.repo, scope, selected)
            current_task = _read_delegated_task(scope, offer.basis.task_id)
            if current_task is None or current_task["review_target_generation"] > offer.basis.target_generation:
                return _unavailable(state)
        if state.finalization_outcome is not None and state.fence is not None:
            return self._reported_reply(config.repo, scope, state)
        if _settled_attention(state):
            reply = self._reported_reply(config.repo, scope, state, only_if_registered=True)
            if reply is not None:
                return reply
        if state.has_prepared_reply() and not state.needs_notification_reconciliation():
            return reply_to_parent(self._ready_reply(config.repo, scope.target, state, CallerIdentity(parent)))
        with self._lock:
            if self._closed.is_set():
                files.fail("service_closed")
            state = journal.read()
            active = self._workers.get(journal.path)
            running = active is not None and active.thread.is_alive()
            if state.auto_finalizing and (state.fence is not None or running):
                admission = None  # Observe the current report outside the service lock.
            elif state.has_prepared_reply() and (running or not state.needs_notification_reconciliation()):
                return reply_to_parent(self._ready_reply(config.repo, scope.target, state, CallerIdentity(parent)))
            elif (state.phase == "received" or state.transport == "rejected") and not state.has_running_reviews():
                return reply_to_parent(_reply(state))
            elif running:
                if state.phase == "ready" and offer.worker_review is not None:
                    return reply_to_parent(self._ready_reply(config.repo, scope.target, state, CallerIdentity(parent)))
                if state.phase in {"failed", "dispatching", "sent", "received"}:
                    return reply_to_parent(_reply(state))
                # A recovering worker may still refuse the saved acceptance.
                admission = active.admission
            else:
                admission = Future()
                thread = Thread(target=self._worker, args=(config.repo, scope, journal, host, turn, admission),
                                name="taskgov-delegated-verification", daemon=True)
                self._workers[journal.path] = _ActiveWorker(thread, admission)
                thread.start()
                if diagnostic is not None:
                    # This invocation owns a worker. Once a send fence exists, its
                    # only remaining notification operation is a receipt read.
                    diagnostic.local_state = "may_have_changed"
                    if state.fence is None:
                        diagnostic.host_mutation = "may_have_occurred"
        if admission is not None:
            # The first caller waits for the actual Runner admission. A shared
            # earlier Future cannot grant a new handoff after the originals arrive.
            reply = admission.result()
            if not running or not offer.auto_finalize:
                return reply_to_parent(reply)
            current = self._observe_journal(journal)
            if current is None or current.offer != offer:
                return _unavailable(state)
            if not current.auto_finalizing:
                return reply_to_parent(reply)
            state = current
        if state.fence is not None:
            return self._reported_reply(config.repo, scope, state)
        reply = reply_to_parent(self._report_admission(config.repo, scope, state))
        current = self._observe_journal(journal)
        if current is None or current.offer != offer:
            return _unavailable(state)
        if current.fence is not None:
            return self._reported_reply(config.repo, scope, current)
        if reply["parent_may_end"] and (current != state or not active.waiting_for_parent.is_set()):
            return _unavailable(state)
        return reply

    def _worker(self, repo, scope, journal, host, turn, admission):
        try:
            offer = journal.read().offer
            recovered = journal.path == _recovered_journal(scope.paths, offer).path
            lease = scope.paths.delegated_worker_lease(offer.parent_id, offer.basis.task_id, offer.basis.target_generation,
                                                       recovered=recovered)
            with ParentDispatchRepository(lease).serial():
                self._work_owned(repo, scope, journal, host, turn, admission)
        except RepositoryError as exc:
            if not admission.done():
                if exc.code == "writer_busy":
                    # Contention alone does not prove another worker owns the entire attempt.
                    admission.set_result({"ok": False, "status": "busy", "parent_may_end": False})
                else:
                    admission.set_exception(exc)
        except Exception:
            # Unknown faults cannot grant admission or disclose filesystem/host details.
            if not admission.done():
                admission.set_result({"ok": False, "status": "unavailable", "parent_may_end": False})
        finally:
            if not admission.done():
                admission.set_result({"ok": False, "status": "unavailable", "parent_may_end": False})
            with self._lock:
                active = self._workers.pop(journal.path, None)
                if active is not None and not active.admission.done():
                    active.admission.set_result({"ok": False, "status": "unavailable", "parent_may_end": False})

    def _work_owned(self, repo, scope, journal, host, turn, admission):
        try:
            state = journal.read()
            offer = state.offer
            caller = CallerIdentity(host.parent_thread_id)
            if caller.require() != offer.parent_id:
                return
            prelaunch_refusal = None
            if state.phase == "offered":
                host.require_active_parent()
                require_offer_subject(scope.paths, offer, before_capture=True)

                def acknowledge(attempt_id, binding):
                    if attempt_id != offer.attempt_id or self._closed.is_set():
                        files.fail("review_target_mismatch")
                    host.require_active_parent()
                    if not self._handoff_enabled(repo, offer) or self._closed.is_set():
                        files.fail("review_wait_not_enabled")
                    admission.set_result(_reply(journal.advance(state, "accepted", binding)))

                def require_git_admission():
                    nonlocal prelaunch_refusal
                    try:
                        git.matching_snapshot(repo, base=offer.basis.target_base_revision,
                                              fingerprint=offer.basis.target_value, expected_branch=offer.branch)
                        git.require_no_pending_merge(repo, present_code="review_target_mismatch")
                    except (git.FinalizationGitError, git.GitSnapshotError, OSError, RepositoryError) as error:
                        # This guard runs under the Runner lock, before it records any launch intent.
                        mismatch = isinstance(error, git.FinalizationGitError) and error.code == "review_target_mismatch"
                        prelaunch_refusal = "target_changed" if mismatch else "target_unavailable"
                        raise

                names = None

                def require_available_directory():
                    nonlocal prelaunch_refusal
                    if _prior_directory_reservation(repo, scope.paths, offer, offer.basis.target_generation,
                                                    names=names) is not None:
                        prelaunch_refusal = files.RESERVED_DIRECTORY
                        files.fail(prelaunch_refusal)

                def claim_admission(*, git_confirmed=False):
                    nonlocal state
                    if not git_confirmed:
                        try:
                            require_available_directory()
                        except files.HandoffError:
                            require_git_admission()
                            raise
                    state = journal.advance(state, "claim", turn)

                if not offer.auto_finalize:
                    try:
                        claim_admission()
                    except (files.HandoffError, git.FinalizationGitError, git.GitSnapshotError, OSError, RepositoryError):
                        if prelaunch_refusal is None:
                            raise
                        admission.set_result(_unavailable(state, prelaunch_refusal))
                        return

                def require_admission():
                    nonlocal prelaunch_refusal, names
                    from .review_answer import AnswerError

                    def authorize_read():
                        if self._closed.is_set() or not self._handoff_enabled(repo, offer):
                            raise AnswerError("collection_unavailable", reason="incomplete")

                    def refuse_effect():
                        raise AnswerError("collection_unavailable", reason="incomplete")

                    def read_first_turns(assignments):
                        return _read_first_turns(assignments, lambda: host.open_reviewers(
                            repo, stopped=self._closed.is_set, authorize_read=authorize_read, authorize_effect=refuse_effect))

                    if self._closed.is_set() or not self._handoff_enabled(repo, offer):
                        files.fail("review_wait_not_enabled")
                    require_git_admission()
                    if names is None:
                        names = scope.paths.review_wait_names()
                    require_available_directory()

                    def note_refusal(error):
                        nonlocal prelaunch_refusal
                        prelaunch_refusal = _admission_refusal_reason(error)

                    try:
                        # The claim compared the entire immutable offer in its journal writer.
                        # Check its physical reservation again before the native target transaction.
                        require_offer_subject(scope.paths, offer, before_capture=True)
                        (rereview, prior), confirm_inputs = _observe_prior_admission(
                            repo, scope, offer, placement=lambda: _require_offer_output_placement(repo, offer),
                            names=names, read_first_turns=read_first_turns)
                    except files.HandoffError as error:
                        note_refusal(error)
                        raise

                    def require_native(con):
                        try:
                            if prior is not None:
                                prior(con)
                        except files.HandoffError as error:
                            note_refusal(error)
                            raise

                    def require_material():
                        try:
                            confirm_inputs()
                            if offer.auto_finalize:
                                if self._closed.is_set():
                                    files.fail("review_wait_not_enabled")
                                _require_current_automatic_offer_policy(Path(__file__).absolute().parents[2])
                        except files.HandoffError as error:
                            note_refusal(error)
                            raise

                    return runner.DelegatedAdmission(require_native, rereview, require_material)

                result = None
                try:
                    if not self._handoff_enabled(repo, offer):
                        files.fail("review_wait_not_enabled")
                    from .review_finalization_capture import expected_capture
                    from .review_finalization_subject import subject_reference
                    binding = (expected_capture(subject_reference(offer.handoff_basis(), offer.commit_message))
                               if offer.commit_message is not None else nullcontext())
                    with binding, _admission_git_errors(repo, offer):
                        result = runner.run_delegated_verification(
                            scope.target, offer.basis, caller=caller, attempt_id=offer.attempt_id,
                            on_admitted=acknowledge, cancel_signal=self._cancellation,
                            require_admission=require_admission, defer_reconciliation=True,
                            deployment_matches=self._launch_matches,
                            **({"claim_admission": lambda: claim_admission(git_confirmed=True)} if offer.auto_finalize else {}))
                except files.HandoffError as exc:
                    prelaunch_refusal = _admission_refusal_reason(exc)
                except runner.VerificationRunnerServiceError as exc:
                    if state.phase == "offered" and exc.code == "plan_update_busy":
                        admission.set_result({**_unavailable(state, exc.code), "status": "busy"})
                        return
                    if state.phase == "offered" and exc.code == "reconciliation_required":
                        prelaunch_refusal = exc.code
                    if exc.code in ("review_continuation_conflict", "finalization_registration_incomplete"):
                        prelaunch_refusal = "handoff_unavailable"
                    if not admission.done() and exc.code == "target_stale":
                        # The shared Runner preserves its public stale code for an unreadable Git observation.
                        unreadable = isinstance(exc.__cause__, runner.VerificationRunnerGitUnavailable)
                        prelaunch_refusal = "target_unavailable" if unreadable else "target_changed"
                except TaskEffectBusy as exc:
                    if state.phase == "offered":
                        admission.set_result({**_unavailable(state, exc.code), "status": "busy"})
                        return
                except Exception:
                    # The core transaction may have committed. Consult only the original attempt.
                    pass
                if state.phase == "offered":
                    reply = _unavailable(state, prelaunch_refusal or "runner_unavailable")
                    if prelaunch_refusal == "database_busy":
                        reply["status"] = "busy"
                    admission.set_result(reply)
                    return
                if admission.done():
                    # Once the Runner returns, re-presentations must share the
                    # reconciliation decision, including during post-commit maintenance.
                    with self._lock:
                        active = self._workers.get(journal.path)
                        if active is not None and active.admission is admission:
                            admission = Future()
                            self._workers[journal.path] = replace(active, admission=admission)
                if result is not None and result.changed_fields:
                    try:
                        maintenance.run_post_commit_maintenance(scope.target,
                            maintenance.MutationOutcome(state_changed=True, viewer_relevant=True))
                    except Exception:
                        # The Runner already committed. Continue reconciliation without repeating maintenance.
                        pass
            state = self._reconcile(repo, scope.target, journal, state, caller, admission,
                                    prelaunch_refusal=prelaunch_refusal)
            if state is None:
                return
            explicit_notification_recovery = False
            notification = None
            next_notification_check = 0
            receipt_deadline = None

            def finish_notification():
                if not state.needs_notification_reconciliation() or explicit_notification_recovery:
                    return
                if notification is not None:
                    self._finish_notification(notification, delay=max(0, next_notification_check - monotonic()),
                                              current=state)
                else:
                    self._notify(scope.paths, journal, host, state, receipt_deadline=receipt_deadline,
                                 repair_guidance=lambda: self._observe_slot_repair_guidance(repo, scope, state),
                                 observe_admission=lambda: self._observe_notice_authority(repo, scope, offer),
                                 admitted=lambda: self._delivery_enabled(repo, offer))

            if state.can_launch_reviews() or state.has_running_reviews():
                from .worker_review import ReviewPreparationRefused, _observe_authorization, _observe_local, run_reviews

                def observe_result(notification):
                    delay = 1
                    while not self._closed.is_set():
                        try:
                            current = self._notification_progress(journal, notification)
                            if current is not None:
                                return current
                        except RepositoryError as exc:
                            if not is_repository_contention(exc):
                                raise
                        self._closed.wait(delay)
                        delay = min(2 * delay, 30)
                    raise RepositoryError("service_closed")

                def permit_review():
                    return self._handoff_enabled(repo, offer)

                def permit_collection_read():
                    try:
                        choices = read_choices(Path(__file__).absolute().parents[2])[1]
                    except Exception:
                        return False
                    return choices.get("review_answer_collection") is True and choices.get("review_wait") is True

                def notify_pending(outcomes):
                    nonlocal state, notification, next_notification_check, explicit_notification_recovery, receipt_deadline
                    if notification is None:
                        if state.phase == "ready":
                            state = self._save_review_event(journal, state, "review_results", state.encode_results(outcomes))
                        if not state.needs_notification_reconciliation():
                            return True
                        notification = self._notification_steps(scope.paths, journal, host, state,
                            repair_guidance=lambda: self._observe_slot_repair_guidance(repo, scope, state),
                            observe_admission=lambda: self._observe_notice_authority(repo, scope, offer),
                            admitted=lambda: self._delivery_enabled(repo, offer))
                    if monotonic() < next_notification_check:
                        return False
                    try:
                        delay = next(notification)
                    except StopIteration as done:
                        receipt_deadline = done.value
                        delay = None
                    except HostAdapterError as exc:
                        # Only a subsequent, fully reauthorized pass can send.
                        # An unconfirmed host operation needs explicit recovery.
                        explicit_notification_recovery = exc.termination not in {"confirmed", "not_attempted"}
                        delay = None
                    state = observe_result(state)
                    if delay is None:
                        notification = None
                        return True
                    next_notification_check = monotonic() + delay
                    return False

                def observe_preparation():
                    return self._ready_reply(repo, scope.target, state, caller, propagate_contention=True)

                def require_current_preparation():
                    fresh = observe_preparation()
                    if not fresh["ok"]:
                        raise ReviewPreparationRefused(fresh["reason"])

                observing = state.has_running_reviews()
                if observing:
                    reply = _reply(state)
                else:
                    try:
                        reply = _observe_local(lambda: _observe_authorization(observe_preparation), self._closed,
                            permitted=lambda: _observe_authorization(permit_review))
                    except RepositoryError:
                        reply = _unavailable(state)
                if not admission.done():
                    admission.set_result(reply if permit_review() else _unavailable(state))
                if reply["ok"] or observing:
                    outcomes = run_reviews(repo, scope, state, host, permitted=permit_review, stop=self._closed,
                                           read_permitted=permit_collection_read,
                                           require_preparation=require_current_preparation,
                                           on_attention=notify_pending)
                    if outcomes is None:
                        return
                    if state.has_running_reviews() and not PENDING_REVIEW_RESULTS.isdisjoint(outcomes):
                        # A missing receipt cannot prevent collection of the original turns.
                        finish_notification()
                        return
                    event = "review_settled" if state.has_running_reviews() else "review_results"
                    value = state.encode_results(outcomes)
                else:
                    event, value = "review_preparation_refused", reply["reason"]
                # No host or model effect is repeated to save the outcome.
                state = self._save_review_event(journal, state, event, value)
            if state.auto_finalizing:
                self._finish_reviews(repo, scope, journal, host, state, admission)
                return
            if not admission.done():
                admission.set_result(_reply(state))
            finish_notification()
        except Exception:
            # A failed read or ambiguous commit never re-arms an external effect.
            if not admission.done():
                admission.set_result({"ok": False, "status": "unavailable", "parent_may_end": False})

    def _save_review_event(self, journal, before, event, value):
        """Settle the local result save without repeating any host or Task effect."""
        from .worker_review import _observe_local
        expected = before.advance(event, value)
        delay = 1
        while not self._closed.is_set():
            try:
                return journal.advance(before, event, value)
            except (RepositoryError, OSError) as exc:
                current = _observe_local(journal.read_observation, self._closed)
                if current == expected:
                    return current
                if current != before or not is_repository_contention(exc):
                    raise
            self._closed.wait(delay)
            delay = min(2 * delay, 30)
        return before

    def _finalization_report(self, repo, scope, state, *, host=None, for_delivery=False, waiting=None):
        """Execute the issued initial intent, or read its actual result without effects."""
        from .review_finalization import Finalizer
        from .worker_review import _observe_authorization, confirm_answers
        offer = state.offer
        caller = CallerIdentity(offer.parent_id)
        target = {key: value for key, value in offer.handoff_basis().items()
                  if key.startswith("target_") or key == "contract_revision"}

        input_failure = None

        def observe(read, *, nonblocking=False):
            with require_ignored_report_paths(require_file_reads=True), require_observed_git_reads():
                return _observe_authorization(read, nonblocking=nonblocking)

        def read_inputs(read, *args, **kwargs):
            nonlocal input_failure
            try:
                return observe(lambda: read(*args, **kwargs))
            except ReviewHandoffIgnoreRequired as exc:
                if input_failure is None or exc.observed:
                    input_failure = exc
                raise
            except Exception as exc:
                if input_failure is None and _retryable_finalization_read(exc):
                    input_failure = exc
                raise

        def original_intent(existing=None):
            issued_delivery = for_delivery and state.preparation_id is not None
            preparation = self._published_preparation(repo, offer, caller, require_unused=False,
                                                      **({"for_delivery": True} if issued_delivery else {}))
            if preparation != state.preparation_id:
                files.fail("review_packet_stale")
            if existing is not None:
                return existing
            return Finalizer(repo, offer.basis.task_id, caller, generation=offer.basis.target_generation,
                             **({"read_inputs": read_inputs, "read_result": read_result} if host is not None else {}))

        def read_result(project):
            # The native work lease is closed. Only rebuild its report, even when
            # the operation itself failed with an unknown write outcome.
            delay = 1
            retry = False
            while not self._closed.is_set():
                try:
                    with require_ignored_report_paths():
                        permitted = self._delivery_enabled(repo, offer) if retry else True
                        if permitted is False:
                            files.fail("finalization_unavailable")
                        if permitted is True:
                            if retry:
                                observe(lambda: original_intent(finalizer), nonblocking=True)
                            return observe(project, nonblocking=True)
                except Exception as exc:
                    if not _retryable_finalization_read(exc):
                        raise
                retry = True
                self._closed.wait(delay)
                delay = min(delay * 2, 30)
            files.fail("service_closed")

        def read_bound_report(finalizer):
            result = finalizer.execute(check=True,
                observe_report_basis=lambda read: observe(read, nonblocking=True))
            if input_failure is not None:
                raise input_failure
            return result

        try:
            refusal = None

            def parent_idle():
                parent = _read_notification_parent(host)
                if parent is not None and parent.child_id != offer.parent_id:
                    files.fail("caller_mismatch")
                return parent is not None and _terminal(parent) and parent.thread_status == "idle"

            def check_reviewers():
                if self._closed.is_set():
                    files.fail("service_closed")
                intent = finalizer.journal.read()
                if intent.continuation_id is not None:
                    files.fail("review_continuation_conflict")
                if finalizer.saved_results_ready():
                    return ()
                try:
                    revision, bound, _ = finalizer.observe_registration_recovery(intent)
                except git.FinalizationGitError as exc:
                    if exc.code == "review_target_mismatch":
                        files.fail("target_changed")
                    raise
                if bound is not None and bound["task"]["status"] == "done":
                    return ()  # The exact registered batch and native completion were observed.
                if revision is not None or intent.registration == "not_started":
                    runner_result = runner.inspect_delegated_verification(
                        scope.target, offer.basis, caller=caller, attempt_id=offer.attempt_id,
                        completion_revision=revision)
                    if revision is not None:
                        reason = _runner_refusal(runner_result)
                        if reason is not None:
                            files.fail(reason)
                        if not _publication_branch_matches(repo, offer):
                            files.fail("target_changed")
                        if intent.commit == "succeeded":
                            git.require_recorded_publication(repo, revision=revision,
                                base=intent.basis["target_base_revision"],
                                fingerprint=intent.basis["target_value"], expected_branch=intent.branch)
                        else:
                            git.require_published_revision(repo, expected_branch=intent.branch, revision=revision)
                        # The finalizer proved the issued originals and native
                        # batch. Fresh collection uses the unpublished basis.
                        return ()
                    reason = _preparation_refusal(repo, state, runner_result, check_branch=True)
                    if reason is not None:
                        files.fail(reason)
                return confirm_answers(repo, scope, state)

            def guard(observe):
                nonlocal deferred, refusal
                try:
                    for observation in read_inputs(check_reviewers):
                        observe(observation)
                except Exception as exc:
                    # These observations have no host effect. The guard's observer may also
                    # roll back its local recording of the reviewer/turn under this lease.
                    deferred = _retryable_finalization_read(exc)
                    raise
                permitted = self._handoff_enabled(repo, offer) if parent_idle() else None
                if permitted is not True:
                    # This guard stopped before the effect. Release the finalizer lease
                    # before waiting. Its retained stage owns any later reconciliation.
                    deferred = permitted is None
                    if permitted is False:
                        delivery = self._delivery_enabled(repo, offer)
                        deferred = delivery is None
                        if delivery is True:
                            refusal = "review_answer_collection_unavailable"
                    files.fail(refusal or "finalization_unavailable")

            if host is None:
                with require_ignored_report_paths(require_file_reads=True) if for_delivery else nullcontext():
                    finalizer = _observe_authorization(original_intent)
                    if for_delivery:
                        result = read_bound_report(finalizer)
                    else:
                        result = finalizer.execute(check=True)
            else:
                delay = 1
                finalizer = None
                check_only = False
                needs_match = True
                while not self._closed.is_set():
                    if waiting is not None:
                        waiting.clear()
                    permitted = self._handoff_enabled(repo, offer)
                    if permitted is False:
                        delivery = self._delivery_enabled(repo, offer)
                        if delivery is False:
                            files.fail("finalization_unavailable")
                        if delivery is None:
                            permitted = None
                    if permitted is not None and needs_match:
                        try:
                            finalizer = read_inputs(original_intent, finalizer)
                            needs_match = False
                        except Exception as exc:
                            if not _retryable_finalization_read(exc):
                                raise
                    if not needs_match and permitted is not None and (not permitted or check_only):
                        # Delivery still has its own authority. Observe the actual stages
                        # without registering reviews or issuing another Git/Task effect.
                        if permitted is False:
                            refusal = "review_answer_collection_unavailable"
                        try:
                            input_failure = None
                            with require_ignored_report_paths():
                                result = read_bound_report(finalizer)
                            if check_only and result["status"] != "completed" and not result["blocking_code"]:
                                result.update(ok=False, blocking_code="reconciliation_required", next_action=
                                    "Reconcile the retained finalization stage and its observed effects before continuing.")
                            break
                        except Exception as exc:
                            if not _retryable_finalization_read(exc):
                                raise
                            needs_match = True
                    elif not needs_match and permitted:
                        if waiting is not None:
                            waiting.set()
                        if parent_idle():
                            if waiting is not None:
                                waiting.clear()
                            deferred = False
                            input_failure = None
                            result = finalizer.execute(guard=guard)
                            if input_failure is not None:
                                if not _retryable_finalization_read(input_failure):
                                    raise input_failure
                                # Only an identified input read was interrupted. Resume the
                                # retained stages; never reopen a completed or uncertain effect.
                                stages = result["stages"]
                                check_only = stages["completion"] == "succeeded" or "dispatching" in stages.values()
                                deferred = True
                            if not deferred:
                                break
                            needs_match = True
                    self._closed.wait(delay)
                    delay = min(delay * 2, 30)
                else:
                    files.fail("service_closed")
            if result["target"] != target or result["task_id"] != offer.basis.task_id or result.get("continuation_id"):
                files.fail("review_continuation_conflict")
            return self._annotate_finalization_report(result, finalizer, state, read_only=host is None, refusal=refusal)
        except Exception as exc:
            code = error_code(exc)
            action = "Inspect the retained initial finalization intent and its original Task and target."
            pending = for_delivery and _retryable_finalization_read(exc)
            if pending:
                code = "reconciliation_required"
                action = "Re-present the same offer when its report paths and saved state can be read."
            elif isinstance(exc, ReviewHandoffIgnoreRequired) and exc.observed:
                code = "handoff_ignore_required"
                action = "Restore Git ignore coverage for the original report paths, then re-present the same offer."
            # An unrelated/missing intent cannot supply a report for this offer.
            report = {"ok": False, "status": "attention_required", "task_id": offer.basis.task_id,
                    "target": target, "stages": None, "task_status": None, "commit_id": None,
                    "blocking_code": code, "unavailable": ["bound_finalization_report"], "next_action": action}
            if pending:
                raise _FinalizationReadPending(report) from exc
            return report
        finally:
            if waiting is not None:
                waiting.clear()

    @staticmethod
    def _annotate_finalization_report(result, finalizer, state, *, read_only, refusal=None):
        if result["status"] != "completed" and result["blocking_code"] != "review_continuation_conflict":
            if read_only and state.finalization_outcome == "review_answer_collection_unavailable":
                refusal = state.finalization_outcome
            if refusal:
                result.update(ok=False, blocking_code=refusal, next_action=
                    "Check answer collection permission and the recorded stages before continuing the original finalization intent.")
            elif read_only and result["blocking_code"] is None and state.finalization_outcome not in (None, "completed"):
                result.update(ok=False, blocking_code=state.finalization_outcome)
        from .review_resume import mark_missing_maintenance
        mark_missing_maintenance(result, finalizer)
        return result

    def _report_admission(self, repo, scope, state):
        """Judge the worker's remaining work or notice against the original report basis."""
        if self._delivery_enabled(repo, state.offer) is not True:
            return _unavailable(state)
        try:
            report = self._finalization_report(repo, scope, state, for_delivery=True)
        except _FinalizationReadPending as exc:
            report = exc.report
        if "bound_finalization_report" in report.get("unavailable", ()):
            return {**_unavailable(state, report["blocking_code"]), "next_action": report["next_action"],
                    "finalization": report}
        return {**_reply(state), "ok": True, "parent_may_end": True, "finalization": report}

    def _original_replay_result(self, repo, state, finalizer, *, historical, only_if_registered):
        """Observe the immutable initial round regardless of the current pointer."""
        from .review_answer_finalization import observe_historical_originals
        from .review_finalization import complete_original_reports, report

        if finalizer.journal is None:
            files.fail("finalization_not_prepared")
        initial = finalizer.journal.read_initial_observation()
        preparation = self._published_preparation(
            repo, state.offer, finalizer.caller, require_unused=False, initial_round=True, observe_packet=False)
        if preparation is None or preparation != state.preparation_id:
            files.fail("handoff_state_unavailable")
        originals = []
        observed = None
        live = None
        outcome = "finalization_registration_unknown"
        try:
            packet_matches = self._published_preparation(
                repo, state.offer, finalizer.caller, require_unused=False, initial_round=True) == preparation
            if packet_matches:
                if not historical:
                    if only_if_registered and initial.registration == "not_started":
                        return None  # The original saved handoff still belongs to the parent.
                    try:
                        projected = finalizer.observe_initial_replay(initial)
                    except Exception:
                        # If the live round advanced, only its optional Task/Git
                        # projection is lost. The initial batch remains observable.
                        pass
                    else:
                        if projected["blocking_code"] != "review_packet_stale":
                            live = projected
                            if (not initial.receipt_ids or
                                    (live["observed_registered_receipt_ids"] == list(initial.receipt_ids)
                                     and complete_original_reports(live["originals"], initial.result_paths))):
                                return self._annotate_finalization_report(live, finalizer, state, read_only=True)
                originals, observed = observe_historical_originals(finalizer, initial)
        except Exception:
            pass  # Unavailable preparation material cannot prove the original.
        if observed is None and live is not None:
            # Keep the normal Task/Git observations and supplement its available
            # originals by saved path. Combining two partial reads does not
            # attest to a complete physical/native batch.
            if originals:
                available = {item["path"]: item for item in live["originals"] if item["status"] == "available"}
                live["originals"] = [available.get(item["path"], item) for item in originals]
            live["observed_registered_receipt_ids"] = None
            return self._annotate_finalization_report(live, finalizer, state, read_only=True)
        if observed is not None:
            outcome = None if state.finalization_outcome == "completed" else state.finalization_outcome
        result = report(initial, None, originals, outcome, None)
        result["observed_registered_receipt_ids"] = observed
        finalizer._project_related_review_evidence(result, initial)
        return result

    def _reported_reply(self, repo, scope, state, *, only_if_registered=False):
        from .review_finalization import Finalizer

        offer = state.offer
        caller = CallerIdentity(offer.parent_id)
        basis = offer.handoff_basis()
        try:
            finalizer = Finalizer(repo, offer.basis.task_id, caller, generation=offer.basis.target_generation)
        except Exception as exc:
            return _unavailable(state, error_code(exc, fallback="finalization_unavailable"))
        journal = finalizer.journal
        try:
            current = journal.read_observation() if journal is not None else None
        except Exception:
            current = None  # A missing round does not erase an observed attempt.
        try:
            generation = finalizer.require_original_report_authority(basis, current, replay_branch=offer.branch)
        except Exception as exc:
            return _unavailable(state, error_code(exc, fallback="finalization_unavailable"))
        historical = generation != offer.basis.target_generation or current is not None and current.continuation_id is not None
        try:
            result = self._original_replay_result(repo, state, finalizer, historical=historical,
                                                  only_if_registered=only_if_registered)
        except Exception as exc:
            return _unavailable(state, error_code(exc, fallback="finalization_unavailable"))
        if result is None:
            return None
        claimed = result.get("registered_receipt_ids")
        observed = result.get("observed_registered_receipt_ids")
        originals = result.get("originals")
        if ((historical or only_if_registered or current is None
                or result["blocking_code"] == "finalization_registration_unknown") and observed is None or claimed and
                (claimed != observed or not originals or any(item["status"] != "available" for item in originals))):
            result["registered_receipt_ids"] = []
            result["observed_registered_receipt_ids"] = None
            for field in ("reported_receipts", "registered_findings", "reviews"):
                if field in result:
                    result[field] = None
            for item in originals or ():
                item.pop("registered_receipt_id", None)
                if item.get("review"):
                    item["review"].pop("summary_ref", None)
            result.update(ok=False, blocking_code="finalization_registration_unknown")
            if "registered_reviews_and_findings" not in result["unavailable"]:
                result["unavailable"].append("registered_reviews_and_findings")
        try:
            finalizer.require_original_report_authority(basis, current, replay_branch=offer.branch)
        except Exception as exc:
            return _unavailable(state, error_code(exc, fallback="finalization_unavailable"))
        return {**_reply(state), "ok": result["ok"], "parent_may_end": False, "finalization": result}

    def _finish_reviews(self, repo, scope, journal, host, state, admission):
        from .review_finalization import Finalizer
        offer = state.offer
        if state.fence is not None:
            if not admission.done():
                admission.set_result(self._reported_reply(repo, scope, state))
            return  # A previous sender owns the attempted body and its receipt observation.
        report = None
        if not admission.done():
            reply = self._report_admission(repo, scope, state)
            admission.set_result(reply)
            if not reply["parent_may_end"]:
                return
            report = reply["finalization"]
        if state.phase == "answers_ready":
            report = self._finalization_report(repo, scope, state, host=host, waiting=self._worker_wait(journal))
            if "bound_finalization_report" in report.get("unavailable", ()):
                return  # The original finalizer journal owns any stages already performed.
            outcome = "completed" if report["status"] == "completed" else report["blocking_code"] or "finalization_unavailable"
            state = self._save_review_event(journal, state, "finalization_result", outcome)
        elif report is None:
            report = self._finalization_report(repo, scope, state)
        if state.phase != "report_ready":
            return

        def on_receipt(turn):
            Finalizer(repo, offer.basis.task_id, CallerIdentity(offer.parent_id),
                      generation=offer.basis.target_generation).record_notification_receipt(turn)

        self._notify_finalization(repo, scope, journal, host, state, report,
            admitted=lambda: self._delivery_enabled(repo, offer),
            refresh=lambda: self._finalization_report(repo, scope, state, for_delivery=True),
            issued_reviewers=lambda result: self._issued_change_reviewers(repo, scope, state, result),
            confirm_basis=lambda reported_status: self._finalization_delivery_current(scope, state, reported_status),
            on_receipt=on_receipt)

    @contextmanager
    def _finalization_delivery_current(self, scope, state, reported_status, *, hold_snapshots=True):
        from .review_answer_collection_repository import CollectionRepository
        from .review_finalization import notification_basis_for_dispatch
        from .review_wait_runtime.continuation_transition_repository import TransitionRepository
        from .worker_review import _observe_authorization
        from .worker_review_repository import WorkerReviewRepository

        offer = state.offer
        caller = CallerIdentity(offer.parent_id)
        occurrence = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)

        def read_basis(observation):
            prep_path = scope.paths.review_preparation_store(*occurrence)
            prep = observation.enter_context(PreparationRepository(prep_path).current_snapshot(observation=True))
            if (prep.preparation_id != state.preparation_id or prep.route != "integrated"
                    or prep.worker_attempt_id != offer.attempt_id):
                return False
            intent_path = scope.paths.review_finalization_store(*occurrence)
            intent = observation.enter_context(FinalizationRepository(intent_path).observation_snapshot())
            if (intent.continuation_id is not None or prep.finalization_store != intent_path.name
                    or prep.packet_path != intent.packet_path or prep.packet_digest != intent.packet_digest
                    or prep.result_paths != intent.result_paths or intent.branch != offer.branch
                    or intent.commit_message != offer.commit_message
                    or any(intent.basis.get(key) != value for key, value in offer.handoff_basis().items())):
                return False
            transition = scope.paths.review_continuation_store(*occurrence)
            if path_lexically_exists(transition):
                repository = TransitionRepository(transition)
                # Creation publishes the file before its schema. An initializer
                # holding the existing lease has not established a refusal.
                if hold_snapshots:
                    observation.enter_context(repository.writer())
                    if repository.read_observation():
                        return False
                else:
                    with repository.writer():
                        if repository.read_observation():
                            return False
            current = observation.enter_context(notification_basis_for_dispatch(scope.target, intent, caller,
                reported_status=reported_status))
            if current is None:
                raise _FinalizationReadPending()
            if not current:
                return False
            if hold_snapshots:
                # Sources that can supply registered or unpublished report facts
                # must keep the same local records until the send reservation.
                stores = (
                    WorkerReviewRepository(scope.paths.worker_review_launch_store(*occurrence, state.preparation_id)),
                    CollectionRepository(scope.paths.review_answer_collection_store(*occurrence, state.preparation_id)),
                )
                for store in stores:
                    if path_lexically_exists(store.path):
                        try:
                            observation.enter_context(store.observation_snapshot())
                        except RepositoryError as exc:
                            if _busy_read(exc):
                                raise
                            # The report handles missing or damaged source facts.
                            # They cannot qualify as saved-original evidence.
                            if exc.code != "state_unreadable":
                                raise
            try:
                if not self._notice_policy_enabled():
                    return None
                return True
            except OSError as exc:
                raise _FinalizationReadPending() from exc

        with ExitStack() as retained:
            try:
                with require_ignored_report_paths(require_file_reads=True), ExitStack() as observation:
                    try:
                        valid = _observe_authorization(lambda: read_basis(observation), nonblocking=True)
                    except ReviewHandoffIgnoreRequired as exc:
                        record_ignore_failure(observed=exc.observed)
                        raise
                    if hold_snapshots and valid:
                        # A whole notice retains its current basis until the
                        # send reservation. That write and the retained close
                        # are outside read-only retry classification.
                        retained.enter_context(observation.pop_all())
            except _FinalizationReadPending:
                raise
            except Exception as exc:
                if _retryable_finalization_read(exc) or _busy_read(exc):
                    raise _FinalizationReadPending() from exc
                # None refuses delivery for both forms. An ordinary invalid
                # basis only removes advice from a deliverable slot notice.
                valid = None if isinstance(exc, ReviewHandoffIgnoreRequired) else False
            yield valid

    def _worker_wait(self, journal):
        with self._lock:
            active = self._workers.get(journal.path)
            return active.waiting_for_parent if active is not None else None

    def _reconcile(self, repo, target, journal, original, caller, admission, *, prelaunch_refusal=None):
        # Runner execution is already consumed. Every retry starts from its
        # journal, including after a transition committed but its reply was lost.
        unavailable = _unavailable(original)
        delay = 1
        previous_error = None
        failure_to_confirm = None
        git_outage = None
        while not self._closed.is_set():
            enabled = self._delivery_enabled(repo, original.offer)
            if enabled is False:
                break
            retry_after = delay
            if enabled:
                state = None
                try:
                    state = journal.read_observation()
                    if state.offer != original.offer:
                        break
                    if git_outage is not None and git_outage[0] != state:
                        git_outage = None
                    if prelaunch_refusal is not None and state == original and state.phase == "claiming":
                        observed = runner.inspect_delegated_verification(
                            target, state.offer.basis, caller=caller, attempt_id=state.offer.attempt_id)
                        if observed.status == "not_admitted":
                            return journal.advance(state, "failed", prelaunch_refusal)
                    if failure_to_confirm and state == failure_to_confirm[0]:
                        return journal.advance(state, "failed", failure_to_confirm[1])
                    failure_to_confirm = None
                    if not admission.done() and state.has_prepared_reply():
                        # Another lease owner may have finished since intake. Check that
                        # saved publication just as a direct presentation of ready would.
                        admission.set_result(self._ready_reply(repo, target, state, caller))
                        return state
                    if state.phase in {"claiming", "accepted", "publishing"}:
                        if self._settle(repo, target, journal, state, caller) is False:
                            break
                        git_outage = None
                        state = journal.read_observation()
                    if state.phase in {"ready", "answers_ready", "report_ready", "failed", "dispatching", "sent", "received"}:
                        return state
                except _GIT_UNAVAILABLE:
                    previous_error = None
                    if state is not None and state.binding is not None:
                        now = monotonic()
                        if git_outage is None:
                            git_outage = (state, now + _GIT_RECONCILIATION_SECONDS)
                        remaining = git_outage[1] - now
                        if remaining <= 0:
                            # Reuse the ordinary authorized journal transition and one-shot notice.
                            failure_to_confirm = (state, "git_reconciliation_required")
                            continue
                        retry_after = min(delay, remaining)
                except Exception as exc:
                    if _busy_read(exc):
                        previous_error = None
                    else:
                        git_outage = None
                        # A repeated ambiguous error may justify a failure only
                        # after the same progress and delivery authority are read again.
                        error = (state.phase if state else None, type(exc), getattr(exc, "code", None))
                        if previous_error == error or not _uncertain_read(exc):
                            if (state is None or (failure_to_confirm and state == failure_to_confirm[0])
                                    or state.phase not in {"claiming", "accepted", "publishing"}):
                                break
                            reason = "handoff_unavailable" if state.phase == "publishing" else "verification_unknown"
                            failure_to_confirm = (state, reason)
                        previous_error = error
            if git_outage is not None:
                # Journal contention or unknown authority neither proves Git recovery
                # nor authorizes an old, uncommitted failure after the wait.
                failure_to_confirm = None
                remaining = git_outage[1] - monotonic()
                if remaining > 0:
                    retry_after = min(retry_after, remaining)
            if not admission.done():
                admission.set_result(unavailable)
            self._closed.wait(retry_after)
            delay = min(delay * 2, 30)
        if not admission.done():
            admission.set_result(unavailable)
        return None

    def _settle(self, repo, target, journal, state, caller):
        from .review_handoff_preparation import publish_pass_handoff
        offer = state.offer
        preparation = self._published_preparation(repo, offer, caller) if state.phase == "publishing" else None
        observed = runner.inspect_delegated_verification(target, offer.basis, caller=caller, attempt_id=offer.attempt_id)
        if observed.status == "passed" and state.phase in {"accepted", "claiming"}:
            if state.phase == "claiming":
                # The original T1 Packet binding was never acknowledged in this journal.
                # A current PASS alone cannot reconstruct it for publication.
                journal.advance(state, "failed", "handoff_unavailable")
                return
            reason = _preparation_refusal(repo, state, observed, check_branch=False)
            if reason is not None:
                journal.advance(state, "failed", reason)
                return

            permitted = None

            def begin_publication():
                nonlocal state, permitted
                permitted = self._delivery_enabled(repo, offer)
                if not permitted:
                    return False
                state = journal.advance(state, "publish", state.binding)
                return True

            try:
                locator = publish_pass_handoff(repo, offer, target=target, caller=caller,
                                               preparation_binding=state.binding, begin_publication=begin_publication)
            except Exception as exc:
                after = journal.read_observation()
                if after.phase == "accepted":
                    if isinstance(exc, _GIT_UNAVAILABLE):
                        raise
                    if _busy_read(exc) or _uncertain_read(exc):
                        raise
                    permitted = self._delivery_enabled(repo, offer)
                    if not permitted:
                        return permitted
                    reason = self._publication_refusal(exc, repo, target, after, caller)
                    journal.advance(after, "failed", reason)
                if after.phase != "publishing":
                    return
                state = after
                # The reply was lost. Recover its original files and intent
                # before the final Task check, without issuing a second set.
                preparation = self._published_preparation(repo, offer, caller)
            else:
                if locator is None:
                    return permitted
                preparation = locator["preparation_id"]
            # Even a successful publication can span a Task edit. Check the
            # original attempt again before returning or recovering its locator.
            observed = runner.inspect_delegated_verification(
                target, offer.basis, caller=caller, attempt_id=offer.attempt_id)
        if state.phase == "publishing":
            return self._finish_publication(repo, journal, state, observed, preparation)
        reason = _preparation_refusal(repo, state, observed, check_branch=False)
        journal.advance(state, "failed", reason)

    @staticmethod
    def _publication_refusal(error, repo, target, state, caller):
        from .review_packet import ReviewPacketError
        if isinstance(error, (git.FinalizationGitError, files.HandoffError)) and error.code == "review_target_mismatch":
            return "target_changed"
        if isinstance(error, ReviewPacketError) and isinstance(error.__cause__, git.GitSnapshotError):
            # The Packet's own staged Git observation follows its Runner gate.
            if isinstance(error.__cause__, git.GitSnapshotMismatch):
                return "target_changed"
            raise runner.VerificationRunnerGitUnavailable() from error
        if isinstance(error, ReviewPacketError) and error.code == "review_target_mismatch":
            return "target_changed"
        if isinstance(error, ReviewPacketError) and error.code == "review_packet_stale":
            # A stale Packet error may also wrap an unavailable retained record.
            current = runner.inspect_delegated_verification(
                target, state.offer.basis, caller=caller, attempt_id=state.offer.attempt_id)
            return _preparation_refusal(repo, state, current, check_branch=True) or "handoff_unavailable"
        return "handoff_unavailable"

    def _handoff_enabled(self, repo, offer):
        if offer.worker_review is not None and not answer_collection_allowed(Path(__file__).absolute().parents[2]):
            return False
        return self._delivery_enabled(repo, offer)

    def _delivery_enabled(self, repo, offer, *, check_git=True):
        try:
            if not self._compatible() or not self._notice_policy_enabled(auto_finalize=offer.auto_finalize):
                return False
        except ValueError:
            return False
        except Exception:
            return None
        try:
            current = resolve(repo, writing=check_git).target
        except ReviewHandoffIgnoreRequired as exc:
            return False if exc.observed else None
        except Exception:
            # Read uncertainty permits waiting, never effects under the old offer.
            return None
        return (not self._closed.is_set() and current.project.project_id == offer.basis.project_id
                and current.binding_path_hash == offer.project_path_hash
                and current.binding_generation == offer.project_binding_generation)

    def _observe_notice_authority(self, repo, scope, offer):
        """Bind the current state path's native ignore permission before the Task fence."""
        from .review_handoff_git_inputs import GitInputsUnavailable, observe_git_ignore_inputs

        try:
            inputs = observe_git_ignore_inputs(repo, (scope.paths.state_root,), no_index=True)
            current = resolve(repo, writing=True).target
            observed = files.confirm_ignore_observation(inputs)
        except ReviewHandoffIgnoreRequired as exc:
            if exc.observed:
                return None
            raise _FinalizationReadPending() from exc
        except GitInputsUnavailable as exc:
            raise _FinalizationReadPending() from exc
        if (current.project.project_id != offer.basis.project_id or current.binding_path_hash != offer.project_path_hash
                or current.binding_generation != offer.project_binding_generation):
            return None

        def confirm():
            files.require_current_ignore(observed)
            return self._delivery_enabled(repo, offer, check_git=False)

        return confirm

    @staticmethod
    def _notice_policy_enabled(*, auto_finalize=False):
        choices = read_choices(Path(__file__).absolute().parents[2])[1]
        return (choices.get("review_wait") is True
                and (not auto_finalize or choices.get("automatic_finalization", True) is True))

    def _ready_reply(self, repo, target, state, caller, *, propagate_contention=False):
        offer = state.offer
        try:
            if self._published_preparation(repo, offer, caller) != state.preparation_id:
                return _unavailable(state, "handoff_unavailable")
            observed = runner.inspect_delegated_verification(target, offer.basis, caller=caller, attempt_id=offer.attempt_id)
            reason = _preparation_refusal(repo, state, observed, check_branch=True)
            if reason is None and state.status == "answers_ready":
                from .worker_review import confirm_answers
                confirm_answers(repo, resolve(repo, writing=False), state)
            return _unavailable(state, reason) if reason else _reply(state)
        except Exception as exc:
            if propagate_contention and is_repository_contention(exc):
                raise
            return _unavailable(state)

    def _finish_publication(self, repo, journal, state, observed, preparation):
        permitted = self._delivery_enabled(repo, state.offer)
        if not permitted:
            return permitted
        reason = _preparation_refusal(repo, state, observed, check_branch=True)
        if reason is not None:
            journal.advance(state, "failed", reason)
        elif preparation is not None:
            journal.advance(state, "ready", preparation)
        else:
            journal.advance(state, "failed", "handoff_unavailable")

    @staticmethod
    def _published_preparation(repo, offer, caller, *, require_unused=True, for_delivery=False, initial_round=False,
                               observe_packet=True):
        """Observe the exact preparation and intent, plus physical publication when required."""
        from .review_preparation_repository import PreparationRepository
        from .review_finalization_repository import FinalizationRepository
        from hashlib import sha256
        basis = offer.basis
        packet = offer.directory + "/packet.json"
        expected = tuple(offer.directory + f"/review-{n}.json" for n in range(1, offer.reviewers + 1))
        if for_delivery:
            # The caller holds a recorded publication. Its paths come from the
            # original offer even if a secondary preparation record is missing.
            files.require_ignored_material(repo, (packet, *expected))
        scope = resolve(repo, writing=False)
        paths = scope.paths
        try:
            prep_path = paths.review_preparation_store(caller.require(), basis.task_id, basis.target_generation)
            intent_path = paths.review_finalization_store(caller.require(), basis.task_id, basis.target_generation)
            if not path_lexically_exists(prep_path) or not path_lexically_exists(intent_path):
                return None
            prep = PreparationRepository(prep_path).read_current(observation=True)
            repository = FinalizationRepository(intent_path)
            intent = repository.read_initial_observation() if initial_round else repository.read_observation()
            if (_matches_issuance(offer, prep, intent, intent_path) and (not require_unused or
                        intent.registration == intent.commit == intent.completion == "not_started")):
                if observe_packet:
                    raw = files.read_bounded(files.checked_path(repo, packet, require_observed_git=True), files.PACKET_LIMIT)
                    if sha256(raw).hexdigest() != prep.packet_digest:
                        return None
                return prep.preparation_id
        except _GIT_UNAVAILABLE:
            raise
        except FileNotFoundError:
            return None
        except Exception as exc:
            if _busy_read(exc) or _uncertain_read(exc):
                raise
        return None

    def _issued_change_reviewers(self, repo, scope, state, report):
        if (not isinstance(report.get("reviews"), dict) or report.get("observed_registered_receipt_ids") != []
                or (report.get("stages") or {}).get("registration") not in ("not_started", "dispatching")):
            return set()
        from .worker_review import issued_change_reviewers
        try:
            return issued_change_reviewers(repo, scope, state)
        except ReviewHandoffIgnoreRequired as exc:
            if exc.observed:
                return None
            raise _FinalizationReadPending() from exc
        except Exception as exc:
            if _retryable_finalization_read(exc) or _busy_read(exc) or unavailable_file_read(exc):
                raise _FinalizationReadPending() from exc
            return set()

    def _slot_repair_guidance(self, repo, scope, state):
        from .review_wait_runtime.managed_host import _reports_change_request
        report = self._finalization_report(repo, scope, state, for_delivery=True)
        if report.get("blocking_code") == "handoff_ignore_required":
            return None
        reviewers = self._issued_change_reviewers(repo, scope, state, report)
        if reviewers is None:
            return None
        if not _reports_change_request(report, issued_reviewers=reviewers):
            return False
        with self._finalization_delivery_current(scope, state, report.get("task_status"), hold_snapshots=False) as current:
            return current

    def _observe_slot_repair_guidance(self, repo, scope, state):
        guidance, confirm_inputs = _observe_delegated_handoff(repo, scope.target, state.offer,
            lambda: self._slot_repair_guidance(repo, scope, state))
        if guidance is None:
            return None

        def qualify(retained):
            confirm_inputs()
            current = retained.enter_context(self._finalization_delivery_current(scope, state, None))
            return current and guidance

        return qualify

    def _notify(self, paths, journal, host, state, *, admitted, timeout=None, interval=1, receipt_deadline=None,
                repair_guidance=None, observe_admission=None):
        steps = self._notification_steps(paths, journal, host, state, admitted=admitted,
                                           timeout=timeout, interval=interval, receipt_deadline=receipt_deadline,
                                           repair_guidance=repair_guidance, observe_admission=observe_admission)
        self._finish_notification(steps)

    def _notify_finalization(self, repo, scope, journal, host, state, report, *, admitted, refresh, confirm_basis, on_receipt,
                             issued_reviewers=None):
        if state.phase != "report_ready" or state.fence is not None:
            return

        def read_report():
            current = refresh()
            if "bound_finalization_report" in current.get("unavailable", ()):
                return False
            # Check mode observes current evidence. The executed operation owns
            # its pre-completion gate and any maintenance warnings.
            same_stages = (report.get("stages") == current.get("stages")
                           and report.get("commit_id") == current.get("commit_id"))
            if same_stages:
                if report.get("completion_gate") and not current.get("completion_gate"):
                    current = {**current, "completion_gate": report["completion_gate"]}
                if ("maintenance_warnings" in report and _PRIOR_WARNINGS not in report.get("unavailable", ())
                        and _PRIOR_WARNINGS in current.get("unavailable", ())):
                    current = {**current, "unavailable": [item for item in current["unavailable"] if item != _PRIOR_WARNINGS]}
            previous_warnings = report.get("maintenance_warnings", [])
            if previous_warnings:
                current = {**current, "maintenance_warnings": previous_warnings + [
                    item for item in current.get("maintenance_warnings", []) if item not in previous_warnings]}
            reviewers = issued_reviewers(current) if issued_reviewers else ()
            if reviewers is None:
                return False
            return current, reviewers

        def observe_report():
            observed, confirm_inputs = _observe_delegated_handoff(repo, scope.target, state.offer, read_report)
            if observed is False:
                return None
            current, reviewers = observed

            def prepare_report(_retained):
                confirm_inputs()
                return host.prepare_finalization(state.offer, current,
                    **({"issued_reviewers": reviewers} if reviewers else {})) or ()

            return prepare_report

        authority = (lambda: self._observe_notice_authority(repo, scope, state.offer)) if scope.target.canonical_fixed else None
        self._finish_notification(self._deliver_notice(scope.paths, journal, host, state, admitted=admitted,
            observe_dispatch=observe_report, observe_admission=authority,
            confirm_dispatch=lambda: confirm_basis(None), on_receipt=on_receipt))

    def _finish_notification(self, steps, *, delay=0, current=None):
        while not self._closed.is_set():
            if delay and self._closed.wait(delay):
                return
            try:
                delay = steps.send(current)
            except StopIteration:
                return
            current = None

    def _notification_steps(self, paths, journal, host, state, *, admitted, timeout=None, interval=1, receipt_deadline=None,
                            repair_guidance=None, observe_admission=None):
        offer, basis = state.offer, state.offer.basis
        resume_slot_receipt = state.phase in {"dispatching", "sent"} and state.reason == "review_answer_attention"
        if resume_slot_receipt and not host.has_attempted_notice(offer.notification_id):
            return  # A reconstructed variable body cannot confirm the old send.

        def prepare_failure(guidance=False):
            host.prepare_failure(offer.notification_id, parent_thread_id=offer.parent_id,
                                 task_id=basis.task_id, target_generation=basis.target_generation,
                                 target_value=basis.target_value, target_base_revision=basis.target_base_revision,
                                 reason=state.reason, **({"repair_guidance": True} if guidance else {}),
                                 **({"resume_receipt": True} if resume_slot_receipt else {}),
                                 **({"review_issues": state.review_issues(as_notified=True)} if state.review_results else {}),
                                 **({"published_preparation": True} if state.preparation_id and not state.review_results else {}))

        def observe_slot():
            qualify = repair_guidance()
            if qualify is None:
                return None

            def prepare_slot(retained):
                guidance = qualify(retained)
                if guidance is None:
                    return False
                prepare_failure(guidance)
                return ()

            return prepare_slot

        initial_slot = state.phase == "failed" and state.reason == "review_answer_attention" and repair_guidance is not None
        if not initial_slot:
            prepare_failure()
        return (yield from self._deliver_notice(paths, journal, host, state, admitted=admitted,
            timeout=timeout, interval=interval, receipt_deadline=receipt_deadline,
            observe_dispatch=observe_slot if initial_slot else None, observe_admission=observe_admission))

    def _deliver_notice(self, paths, journal, host, state, *, admitted, timeout=None, interval=1,
                        receipt_deadline=None, observe_dispatch=None, observe_admission=None,
                        confirm_dispatch=None, on_receipt=None):
        if state.phase in {"failed", "report_ready"}:
            idle_deadline = monotonic() + timeout if timeout is not None else None
            waiting = self._worker_wait(journal) if observe_dispatch is not None else None
            try:
                state, delivery = yield from self._dispatch_notice(
                    paths, journal, host, state, admitted, idle_deadline, interval, observe_dispatch, waiting,
                    confirm_dispatch=confirm_dispatch, observe_admission=observe_admission)
            finally:
                if waiting is not None:
                    waiting.clear()
            if observe_dispatch is not None and delivery is None:
                # Only the session that attempted the integrated body can match its receipt.
                return
            if delivery is not None:
                state = self._record_notification_evidence(journal, state, "sent", delivery, interval)
        if state is None or state.phase not in {"dispatching", "sent"} or state.transport == "rejected":
            return
        deadline = monotonic() + (120 if timeout is None else timeout)
        if receipt_deadline is not None:
            deadline = min(deadline, receipt_deadline)
        while not self._closed.is_set() and monotonic() < deadline:
            try:
                receipt = host.observe_receipt(state.offer.notification_id, state.fence, deadline=deadline)
            except HostAdapterError as exc:
                if exc.termination == "unresolved":
                    raise
                return deadline
            except OSError:
                # The send fence is durable. A failed parent-history read leaves
                # receipt reconciliation open and the reviewer turns collectible.
                return deadline
            if receipt:
                saved = self._record_notification_evidence(journal, state, "received", receipt, interval)
                if on_receipt is not None and saved is not None and saved.receipt == receipt:
                    on_receipt(receipt)
                return
            state = (yield interval) or state
        return deadline

    def _dispatch_notice(self, paths, journal, host, state, admitted, deadline, interval, observe_dispatch, waiting=None,
                         *, confirm_dispatch=None, observe_admission=None):
        from .worker_review import _observe_authorization

        offer = state.offer
        lock = ParentDispatchRepository(paths.review_wait_dispatch_store(offer.parent_id))
        recovered = (_recovered_journal(paths, offer) if state.can_recover_automatic_review()
                     and journal.path == _journal(paths, offer.parent_id, offer.basis.task_id,
                                                  offer.basis.target_generation).path else None)
        delay = interval
        eligible = None
        next_authority_check = 0
        retry_dispatch = None
        while not self._closed.is_set() and (deadline is None or monotonic() < deadline):
            if recovered is not None and path_lexically_exists(recovered.path):
                return state, None
            if waiting is not None:
                waiting.clear()
            if eligible is None or monotonic() >= next_authority_check:
                eligible = admitted()
                next_authority_check = monotonic() + _PASSIVE_AUTHORITY_CHECK_SECONDS
            if eligible is False or self._closed.is_set():
                break
            if retry_dispatch is not None:
                current = self._notification_progress(journal, state)
                if current is None:
                    state = (yield delay) or state
                    delay = min(delay * 2, 30)
                    continue
                if current != state:
                    # A saved intent consumes the send even if its reply was lost.
                    return current, None
                if not retry_dispatch:
                    break
                retry_dispatch = None
            if eligible and waiting is not None:
                waiting.set()
            parent = _read_notification_parent(host) if eligible else None
            if parent is not None and parent.child_id != offer.parent_id:
                break
            if parent is not None and _terminal(parent) and parent.thread_status == "idle":
                if waiting is not None:
                    waiting.clear()
                sent_result = None
                try:
                    with lock.serial():
                        fresh = _read_notification_parent(host)
                        if fresh is not None and fresh.child_id != offer.parent_id:
                            break
                        if fresh == parent:
                            if observe_dispatch is not None:
                                eligible = admitted()
                                if eligible is False or self._closed.is_set():
                                    break
                                if not eligible:
                                    raise _FinalizationReadPending()
                            before_dispatch = observe_dispatch() if observe_dispatch is not None else None
                            if observe_dispatch is not None and before_dispatch is None:
                                return state, None
                            final_admission = admitted if observe_admission is None else observe_admission()
                            if final_admission is None:
                                return state, None
                            # Qualify the external evidence before writing our
                            # own marker. advance marks before its journal write.
                            with journal.effect_scope(offer, mark=False):
                                if recovered is not None and path_lexically_exists(recovered.path):
                                    return state, None
                                if observe_dispatch is None:
                                    eligible = final_admission()
                                    if eligible is False or self._closed.is_set():
                                        break
                                    if not eligible:
                                        raise _FinalizationReadPending()
                                # The host read may outlast the Task or its initial round.
                                with ExitStack() as retained:
                                    current = retained.enter_context(
                                        confirm_dispatch() if confirm_dispatch is not None else nullcontext(True))
                                    if not current:
                                        return state, None
                                    proof = before_dispatch(retained) if before_dispatch is not None else ()
                                    if proof is False:
                                        return state, None
                                    if before_dispatch is not None:
                                        # Packet and original reads can outlast the earlier delivery decision.
                                        eligible = _observe_authorization(final_admission, nonblocking=True)
                                        if eligible is None:
                                            raise _FinalizationReadPending()
                                        if eligible is False:
                                            return state, None
                                    if self._closed.is_set() or deadline is not None and monotonic() >= deadline:
                                        break
                                    dispatching = journal.advance(state, "dispatch",
                                        notification_dispatch_value(fresh.turn_id, proof))
                            # Retain the existing parent dispatch permit through the
                            # one external call, with the common Task lock released.
                            if self._closed.is_set() or deadline is not None and monotonic() >= deadline:
                                return None, None
                            try:
                                delivery = host.send_direct_probe(offer.notification_id)
                            except Exception:
                                delivery = "unknown"
                            sent_result = (dispatching, delivery)
                    parent = fresh
                except files.HandoffIgnoreUnavailable:
                    retry_dispatch = True
                    eligible = None
                except files.HandoffError:
                    return state, None
                except (RepositoryError, OSError, _FinalizationReadPending) as exc:
                    # A deferred report read precedes the send intent. A failed
                    # journal write needs confirmed contention and a fresh observation.
                    retry_dispatch = isinstance(exc, _FinalizationReadPending) or is_repository_contention(exc)
                    if retry_dispatch:
                        eligible = None
                if sent_result is not None:
                    # A later lease cleanup error cannot undo a known host result.
                    return sent_result
            if retry_dispatch is not None or parent is None or eligible is None:
                state = (yield delay) or state
                delay = min(delay * 2, 30)
            else:
                delay = interval
                state = (yield interval) or state
        return None, None

    @staticmethod
    def _observe_journal(journal):
        try:
            return journal.read_observation()
        except Exception as exc:
            if _busy_read(exc):
                return None
            raise

    @staticmethod
    def _notification_progress(journal, before):
        current = DelegatedVerification._observe_journal(journal)
        if current is None:
            return None
        # These fields precede the notification transitions and must still
        # identify the same failure. A recorded turn fence is immutable.
        if (current.offer != before.offer or current.parent_turn != before.parent_turn
                or current.binding != before.binding or current.reason != before.reason
                or current.preparation_id != before.preparation_id or current.review_results != before.review_results
                or current.finalization_outcome != before.finalization_outcome
                or before.fence is not None and (current.fence != before.fence
                    or current.notice_repair_receipt_ids != before.notice_repair_receipt_ids)
                or current.phase not in {"failed", "report_ready", "dispatching", "sent", "received"}):
            raise RepositoryError("binding_mismatch")
        return current

    def _record_notification_evidence(self, journal, before, event, value, interval):
        # The host effect or receipt is already known. Retry only its local
        # record, without sending or asking the host to observe it again.
        expected = before.advance(event, value)
        delay = interval
        while True:
            try:
                return journal.advance(before, event, value)
            except (RepositoryError, OSError) as exc:
                retryable = getattr(exc, "code", None) == "writer_busy"
            while not self._closed.wait(delay):
                delay = min(delay * 2, 30)
                current = self._notification_progress(journal, before)
                if current is not None:
                    break
            else:
                return None
            if current == expected or (event == "sent" and current.phase == "received"
                                       and current.transport in {None, value}):
                return current
            if current != before:
                return None
            if not retryable:
                # An uncertain local outcome cannot re-arm a send. Its exact
                # saved fence still permits looking for a receipt of this probe.
                if event == "sent" and value in {"accepted", "unknown"}:
                    return current
                return None

    def close(self):
        self._closed.set()
        self._cancellation.request()
        with self._lock:
            workers = tuple(active.thread for active in self._workers.values())
        deadline = monotonic() + 5
        for thread in workers:
            thread.join(max(0, deadline - monotonic()))
        return all(not thread.is_alive() for thread in workers)
