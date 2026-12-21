"""Admission wrapper for the collected arm of the one public result writer."""

from contextlib import ExitStack, closing, nullcontext

from .review_answer_handoff import registration_admission, registration_write_scope
from .review_collected_results import add_collected_review_results
from .review_effect_scope import generation_effect
from .review_answer_transport import SettledRegistrationRecovery, answer_input_error, input_error
from .storage import connect_initialized


def register(context, target, submission, *, finalization_basis=None, registration_recovery=None,
             before_registration_write=None, write_scope=nullcontext):
    """All physical checks precede the existing atomic core transaction.

    Collection intent remains unresolved after an uncertain response. Only the
    saved success or exact public reconciliation can acknowledge registration.
    """
    from .review_answer import AnswerError
    from .review_resume import confirm_registration, failed
    from .review_handoff_scope import ReviewHandoffScopeError, error_code
    from .review_handoff_transport import HandoffError
    from .review_wait_runtime.review_wait_repository import RepositoryError

    warnings = []
    core_committed = False
    try:
        if registration_recovery is not None:
            if type(registration_recovery) is not SettledRegistrationRecovery:
                raise input_error("registration_unknown", reason="effect_unknown")
            registration_recovery.require_submission(submission, finalization_basis)
        with (registration_write_scope(context.repo, submission, context.caller, write_scope,
                                       finalization_basis=finalization_basis) as confirm_inputs,
              generation_effect(target, context.args.task_id),
              registration_admission(context.repo, submission, context.caller) as admitted):
            with ExitStack() as effect:
                confirm_registration()
                if registration_recovery is None:
                    registration_recovery = admitted.manual_recovery()
                    if registration_recovery is None:
                        effect.enter_context(admitted.dispatch(
                            **({"before_registration_write": before_registration_write}
                               if before_registration_write is not None else {})))
                else:
                    # Refresh both the source proof and the Worker decision at the writer.
                    admitted.require_settled_recovery(registration_recovery, finalization_basis)
                    effect.enter_context(admitted.hold_new_worker_sources())
                with closing(connect_initialized(target, operation_local=True, review_task_id=context.args.task_id)) as connection:
                    with connection:
                        confirm_inputs()
                        confirm_registration()
                        data = add_collected_review_results(connection, target.project,
                            context.args.task_id, submission, caller=context.caller,
                            database_target=target, finalization_basis=finalization_basis,
                            registration_recovery=registration_recovery,
                            user_approved_reviewers=context.args.user_approved_reviewers)
                    # Only a successful transaction exit establishes the commit.
                    # Connection close and admission exit can still fail later.
                    core_committed = True
            admitted.confirm(data)
    except Exception as error:
        if core_committed:
            # Acknowledgement or cleanup cannot undo the known core result.
            warnings.append({"code": "collection_registration_acknowledgement_unavailable",
                "message": "Review results were recorded. Collection acknowledgement is unresolved; do not resubmit."})
        elif isinstance(error, AnswerError):
            raise answer_input_error(error) from None
        elif (finalization_basis is not None and isinstance(error, (ReviewHandoffScopeError, RepositoryError))
              and error.code == "database_busy"):
            raise
        elif isinstance(error, (ReviewHandoffScopeError, HandoffError, RepositoryError)):
            # Preserve a known stop after unwinding the leases, before
            # projecting it to the public collection error.
            failed(error_code(error), fallback="collection_unavailable")
            raise input_error("collection_unavailable", reason="incomplete") from None
        else:
            raise
    return data, warnings
