"""Admitted native basis and result inventory for the exceptional helper.

File/host composition owns no SQL. This layer opens a validated snapshot or
short writer, and delegates all continuation writes to the core repository.
"""

from contextlib import closing
from dataclasses import dataclass, field

from . import review_continuation as values, review_continuation_repository as records
from .review_wait_basis_repository import read_preparation_basis
from .review_session_repository import read_bindings
from .review_wait_runtime.review_wait_repository import review_read
from .storage import begin_initialized_write, connect_initialized, connect_initialized_readonly, current_schema_version
from .task_values import validation_error


@dataclass(frozen=True)
class HandoffState:
    basis: dict
    records: tuple
    heads: tuple
    bindings: dict
    captures: dict
    collected_captures: dict = field(default_factory=dict)
    registered_batches: dict = field(default_factory=dict)


def _active_round(connection, target, task_id, caller):
    if current_schema_version(connection) < 29:
        raise validation_error("review_continuation_unavailable", "review continuation requires the current schema")
    basis = read_preparation_basis(connection, project_id=target.project.project_id, task_id=task_id, caller=caller)
    history = records.read_continuations(connection, project_id=basis["project_id"], task_id=task_id)
    return basis, history


def _selection(connection, basis, history):
    nodes = records.read_judgments(connection, basis=basis, _validated_continuations=history)
    heads = values.select_effective(nodes, quality_basis=values.quality_identity(basis)).heads
    bindings = read_bindings(connection, receipt_ids={row.receipt_id for row in heads})
    return heads, bindings


def read_legacy_registration_basis(target, task_id, caller):
    """Retain the validated selection and exact bindings, before writer admission."""
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
        basis, history = _active_round(connection, target, task_id, caller)
        _, bindings = _selection(connection, basis, history)
        return basis, history, bindings


def read_state(target, task_id, caller):
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
        basis, history = _active_round(connection, target, task_id, caller)
        return _handoff_state(connection, basis, history)


def read_registered_state(target, root, intent, caller, revision):
    """Observe a registered round for the already published finalizer intent."""
    from .review_finalization_basis import FinalizationBasis
    from .task_ownership import read_basis
    from .tasks import read_internal_task

    subject = FinalizationBasis.from_record(intent)
    subject.require_target(target)
    if caller.require() != subject.parent_thread_id:
        raise validation_error("task_ownership_changed", "the retained task ownership changed")
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=subject.task_id)) as connection:
        task = read_internal_task(connection, subject.project_id, subject.task_id)
        if task is None:
            raise validation_error("not_found", "the retained task was not found")
        subject.require_task_target(task)
        if task["status"] == "done":
            owner = read_basis(connection, project_id=subject.project_id, task_id=subject.task_id)
            if (owner.state != "none" or owner.execution_id != subject.execution_id
                    or owner.generation != subject.ownership_generation + 1
                    or task["completion_evidence_kind"] != "git_commit" or task["completion_evidence_revision"] != revision):
                raise validation_error("task_ownership_changed", "the retained completion changed")
        else:
            basis = read_preparation_basis(connection, project_id=subject.project_id, task_id=subject.task_id, caller=caller)
            if basis != root.basis:
                raise validation_error("review_continuation_basis_changed", "the retained round basis changed")
        history = records.read_continuations(connection, project_id=subject.project_id, task_id=subject.task_id)
        current = [row for row in history if row.basis["target_generation"] == subject.target_generation]
        if (not current or current[-1].continuation_id != intent.continuation_id
                or current[-1].basis != root.basis):
            raise validation_error("review_continuation_conflict", "the retained round changed")
        if current[-1].state != "registered":
            return None
        return _handoff_state(connection, root.basis, history)


def _handoff_state(connection, basis, history):
    heads, bindings = _selection(connection, basis, history)
    captures = {record.continuation_id: records.read_retained_originals(connection, record.continuation_id)
        for record in history if record.basis["target_generation"] == basis["target_generation"]}
    collected = {}
    registered_batches = {}
    if current_schema_version(connection) >= 30:
        from .review_answer_repository import read_continuation_dispatch, read_native_collected_captures
        collected = {record.continuation_id: read_native_collected_captures(connection, record.continuation_id)
            for record in history if record.basis["target_generation"] == basis["target_generation"]}
        current = tuple(row for row in history if row.basis == basis)
        if current:
            found = read_continuation_dispatch(connection, current[-1])
            if found is not None:
                registered_batches[current[-1].continuation_id] = found
    return HandoffState(basis, history, heads, bindings, captures, collected, registered_batches)


def admit(target, basis, preparation_id, route, selected, caller, *, retirement=None, retained_originals=(), retained_collected=(), continuation_id=None, rejection_audit=None):
    with closing(connect_initialized(target, operation_local=True, review_task_id=basis["task_id"])) as connection, connection:
        begin_initialized_write(connection, target, operation_local=True, review_task_id=basis["task_id"])
        return records.admit_locked(connection, basis=basis, preparation_id=preparation_id,
            route=route, selected=selected, caller=caller, retirement=retirement, retained_originals=retained_originals,
            retained_collected=retained_collected, continuation_id=continuation_id, rejection_audit=rejection_audit)


def prepared(target, record, caller):
    with closing(connect_initialized(target, operation_local=True, review_task_id=record.basis["task_id"])) as connection, connection:
        begin_initialized_write(connection, target, operation_local=True, review_task_id=record.basis["task_id"])
        return records.advance_prepared_locked(connection, record, caller)
