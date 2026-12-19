"""One explicitly authorized fixed-target registration/commit/completion flow.

Public CLI handlers and their existing transactions remain the domain writers.
The helper and admitted wait worker provide genuine typed caller identity; no
environment replacement, permission inference, shell or coordinator model runs.
"""

import argparse
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import replace
from hashlib import sha256

from . import review_handoff_originals as original_files
from . import review_resume
from . import cli, review_handoff_transport as files, review_finalization_git as git
from .review_handoff_scope import resolve, error_code as _code
from .review_finalization_repository import (FinalizationRecord, FinalizationRepository,
    completed_mismatch_actors, prior_reviewer_blocker, public_reviewer_blocker, registered_originals, reported_review_evidence,
    require_dispatch_inventory, require_effect_capacity)
from .review_finalization_basis import FinalizationBasis, require_no_findings
from .evidence_repository import read_manifest_subject_reference
from .sqlite_connection import StorageError, record_sqlite_read_error
from .stored_task_validation import fetch_validated_current_task_row
from .review_finalization_subject import read_subject_capture, require_intent_subject
from .git_snapshot import snapshot_commit_validation
from .review_session_transport import decode_submission, frame_submission
from .review_wait_basis import wait_basis
from .review_wait_runtime.review_wait_repository import (
    RepositoryError, ReviewAdmissionError, resume_read_busy, review_read,
)
from .tasks import read_internal_task
from .session_identity import CallerIdentity
from .sqlite_connection import canonical_restore_guard
from .state_paths import create_physical_directory_exclusive, inspect_physical_directory, path_lexically_exists
from .storage import connect_initialized_readonly


_task_detail_runner_selector = ContextVar("finalization_task_detail_runner_selector", default=None)


@contextmanager
def _use_runner_selector(selector):
    token = _task_detail_runner_selector.set(selector)
    try:
        yield
    finally:
        _task_detail_runner_selector.reset(token)


class FinalizationError(ReviewAdmissionError):
    """The finalizer could not qualify the requested operation."""


def _fail(code):
    raise FinalizationError(code)


def _result(value):
    if not value.ok:
        _fail(value.errors[0]["code"] if value.errors else "finalization_unavailable")
    return value.data


def resume_basis_digest(record):
    """Identify the immutable preparation and exact round across the Hook join."""
    fields = (str(record.basis["target_generation"]), record.preparation_id or "",
              record.continuation_id or "", str(record.continuation_sequence), record.packet_digest)
    return sha256("\n".join(fields).encode("ascii")).hexdigest()


def _completed_intent_matches(record, task, owner):
    basis = record.basis
    revision = task["completion_evidence_revision"]
    expected = record.published_commit or (record.candidate if record.commit == "dispatching" else None)
    return (task["completion_evidence_kind"] == "git_commit"
            and (expected is None or revision == expected)
            and owner["state"] == "none" and owner["execution_id"] == basis["execution_id"]
            and owner["generation"] == basis["ownership_generation"] + 1)


def _git_binding(record):
    return dict(base=record.basis["target_base_revision"], fingerprint=record.basis["target_value"],
                expected_branch=record.branch)


def observe_finalization_publication(repo, record, *, git_validation=None):
    """Read the original branch's publication independently of native completion."""
    return git.observe_publication(repo, **_git_binding(record), candidate=record.candidate,
                                   phase=record.commit, manual_commit=record.manual_commit,
                                   git_validation=git_validation)


def require_matching_completion(record, task, revision):
    """Require native completion to agree with the observed ref and saved stages."""
    if task["status"] == "done":
        if (revision is None or not _completed_intent_matches(record, task, task["ownership"])
                or task["completion_evidence_revision"] != revision):
            _fail("review_target_mismatch")
    elif record.completion == "succeeded":
        _fail("reconciliation_required")


@contextmanager
def notification_basis_for_dispatch(target, record, caller, *, reported_status=None):
    """Keep the selected Task snapshot through the local send reservation."""
    from .review_continuation_repository import has_target_continuation
    from .storage import connect_initialized_task_readonly
    from .task_ownership import read_basis

    basis = FinalizationBasis.from_record(record)
    basis.require_target(target)
    with canonical_restore_guard(target), closing(connect_initialized_task_readonly(target)) as connection:
        task = read_internal_task(connection, basis.project_id, basis.task_id)
        if task is None:
            yield False
            return
        owner = read_basis(connection, project_id=basis.project_id, task_id=basis.task_id)
        if task["status"] == "done":
            basis.require_task_target(task)
            if not _completed_intent_matches(record, task, owner.projection(caller)):
                yield False
                return
        else:
            basis.require_task(task, owner)
        if reported_status is not None and task["status"] != reported_status:
            # Same basis, different outcome. Refresh the report outside this snapshot.
            yield None
            return
        yield not has_target_continuation(connection, project_id=basis.project_id, task_id=basis.task_id,
                                          target_generation=basis.target_generation)


class Core:
    def __init__(self, repo, target, caller):
        self.repo, self.target, self.caller = repo, target, caller
        self.maintenance_warnings = []
        self.observed_maintenance = set()

    def context(self, command, **arguments):
        return cli.CommandContext(command, str(self.repo), True, True, False,
                                  argparse.Namespace(**arguments), self.caller, self.target)

    def _show(self, task_id, **arguments):
        # The Task projection validates its selected review storage inside this
        # structurally admitted snapshot.
        from .storage import connect_initialized_readonly
        context = self.context("task.show", task_id=task_id, **arguments)
        return _result(cli.read_task_detail(context, runner_selector=_task_detail_runner_selector.get(),
            open_initial=lambda target: connect_initialized_readonly(target, operation_local=True)))

    def read(self, task_id):
        return self._show(task_id)

    def original_report_basis(self, task_id):
        from .storage import connect_initialized_readonly
        from .tasks import read_mutation_basis

        with review_read(connect_initialized_readonly(self.target, operation_local=True, review_task_id=task_id)) as connection:
            return read_mutation_basis(connection, self.target.project.project_id, task_id)

    def collection_registration(self, task_id, submission):
        # Exact inventory needs the admitted Task/review graph, not report notes,
        # checkpoints, public presentation or numerical usage.
        from . import review_answer_audit
        from .storage import connect_initialized_readonly, current_schema_version, validate_task_review_storage
        arguments = self.context("task.show", task_id=task_id, audit=True,
            collection_preparation=submission.preparation_id,
            collection_submission=submission.submission_digest).args
        selectors = review_answer_audit.selection(arguments)
        with review_read(connect_initialized_readonly(self.target, operation_local=True)) as connection:
            if read_internal_task(connection, self.target.project.project_id, task_id) is None:
                _fail("not_found")
            validate_task_review_storage(connection, project_id=self.target.project.project_id,
                task_id=task_id, source_schema_version=current_schema_version(connection))
            return review_answer_audit.read(connection, self.target.project.project_id, task_id, selectors)

    def register(self, task_id, submission, *, basis, registration_recovery=None, before_registration_write=None,
                 write_scope=nullcontext):
        from .review_answer_transport import CollectedSubmission

        context = self.context("review.result.add", task_id=task_id, user_approved_reviewers=[])
        collected = type(submission) is CollectedSubmission
        with nullcontext() if collected else write_scope():
            result = cli.handle_review_command(context, submission=submission,
                finalization_basis=basis, registration_recovery=registration_recovery,
                **({"registration_write_scope": write_scope} if collected else {}),
                **({"before_registration_write": before_registration_write} if before_registration_write else {}))
        return self._maintain(context, result)

    def complete(self, task_id, candidate, *, basis, check=False, git_validation=None, completion_write_scope=None):
        context = self.context("task.complete", task_id=task_id, check=check,
            verification_complete=True, review_complete=True, completion_evidence_kind="git_commit",
            completion_revision=candidate)
        result = cli.handle_task_complete(context, finalization_basis=basis, git_validation=git_validation,
                                          completion_write_scope=completion_write_scope)
        return _result(result) if check else self._maintain(context, result)

    def _maintain(self, context, result):
        _result(result)
        # Same bounded post-commit maintenance as the public CLI; no replay on
        # warning and no extra config or setup operation.
        maintained = cli.apply_post_commit_maintenance(context, replace(result, maintenance_target=self.target))
        self.maintenance_warnings.extend(maintained.warnings)
        if result.mutation_outcome is not None and result.mutation_outcome.state_changed:
            self.observed_maintenance.add(context.command)
        return {**maintained.data, "maintenance_warnings": maintained.warnings}


def prepare_intent(repo, packet_path, result_paths, caller, *, expected_basis=None,
                   expected_branch=None, commit_message=None, packet_proof=None):
    """Called only by the explicit integrated preparation operation."""
    actual = caller.require()
    packet_raw = files.read_bounded(files.checked_path(repo, packet_path), files.PACKET_LIMIT)
    packet = files.decode_packet(packet_raw)
    task_id = packet["task"]["task_id"]
    observed = wait_basis(repo, task_id=task_id)
    if not observed["ok"]:
        _fail(observed["code"])
    basis = observed["basis"]
    if ((expected_basis is not None and any(basis.get(k) != v for k, v in expected_basis.items()))
            or basis["parent_thread_id"] != actual or basis["target_kind"] != "git_snapshot"
            or basis["contract_revision"] != packet["contract"]["revision"]
            or packet.get("review_session_context", {}).get("execution_id") != basis["execution_id"]
            or any(packet["review_target"][key] != basis["target_" + key]
                   for key in ("kind", "value", "base_revision", "generation"))):
        _fail("review_target_mismatch")
    if expected_branch is None:
        expected_branch = git.branch(repo)
    git.require_no_pending_merge(repo)
    git.matching_snapshot(repo, base=basis["target_base_revision"], fingerprint=basis["target_value"],
                          expected_branch=expected_branch)
    resolution = resolve(repo, writing=True)
    intent = FinalizationRecord(basis, packet_path, sha256(packet_raw).hexdigest(), tuple(result_paths),
                                expected_branch, commit_message=commit_message)
    if files.read_bounded(files.checked_path(repo, packet_path), files.PACKET_LIMIT) != packet_raw:
        _fail("review_target_mismatch")
    paths = resolution.paths
    from .review_effect_scope import generation_effect

    with (generation_effect(resolution.target, task_id, basis["target_generation"]),
          canonical_restore_guard(resolution.target), closing(connect_initialized_readonly(
          resolution.target, operation_local=True, review_task_id=task_id)) as connection):
        current, _, reference, _ = read_subject_capture(connection, resolution.target, task_id, packet_proof=packet_proof)
        if current != basis:
            _fail("review_target_mismatch")
        require_intent_subject(paths, basis, reference, commit_message)
        if not path_lexically_exists(paths.review_wait_root):
            create_physical_directory_exclusive(paths.review_wait_root, root=paths.fixed_root)
        inspect_physical_directory(paths.review_wait_root, root=paths.fixed_root)
        journal = FinalizationRepository(paths.review_finalization_store(actual, task_id, basis["target_generation"]))
        with journal.serial(initial=intent):
            pass
    return {"status": "prepared", "task_id": task_id, "target_generation": basis["target_generation"]}


def require_preparation_intent(root, before, basis, caller):
    """Match the already admitted effect root; no route or permission inference."""
    if (before.packet_path != root.packet_path or before.packet_digest != root.packet_digest
        or before.result_paths != root.result_paths or any(before.basis[key] != basis[key] for key in
        ("project_id", "task_id", "execution_id", "ownership_generation", "contract_revision", "target_kind", "target_value",
         "target_base_revision", "target_generation", "artifact_manifest_id", "project_path_hash", "project_binding_generation"))
        or before.basis["parent_thread_id"] != caller.require()):
        _fail("review_continuation_basis_changed")


def continuation_candidate(root, record, transition, packet_raw, caller, journal):
    """Validate the existing effect root and derive this exact local round.

    Caller holds finalization admission; this does not acquire a lease or write.
    """
    if root.route != "integrated" or root.finalization_store != journal.path.name:
        _fail("review_continuation_unavailable")
    before = journal.read_rounds()[0]
    require_preparation_intent(root, before, record.basis, caller)
    current = journal.read()
    replacement = transition.rejected_answer_replacement
    replacing = (replacement is not None and current.registration == "dispatching"
        and current.continuation_id == replacement["source_continuation_id"]
        and current.commit == current.completion == "not_started" and not current.receipt_ids
        and {s for s, _ in current.originals} == {s["reviewer_session_id"] for s in replacement["sources"]})
    if (any(value == "dispatching" for value in (current.commit, current.completion))
        or current.registration == "dispatching" and not replacing
        or current.completion != "not_started"):
        _fail("review_continuation_effect_unknown")
    return FinalizationRecord(before.basis, transition.packet_path, sha256(packet_raw).hexdigest(),
        transition.result_paths, before.branch, continuation_id=record.continuation_id, continuation_sequence=record.sequence,
        preparation_id=record.preparation_id, active_sessions=tuple(row.session_id for row in record.selected),
        commit_message=before.commit_message,
        replaced_registration_round=(current.continuation_sequence if replacing else
            current.replaced_registration_round if current.continuation_id == record.continuation_id else None))


def require_continuation_round(candidate, journal):
    """Current round identity, distinct from monotone registration/root effects."""
    current = journal.read()
    names = ("basis", "branch", "commit_message", "packet_path", "packet_digest", "result_paths", "continuation_id",
        "continuation_sequence", "preparation_id", "active_sessions", "replaced_registration_round")
    if any(getattr(current, name) != getattr(candidate, name) for name in names):
        _fail("review_continuation_conflict")
    return current


def prepare_continuation(repo, root, record, transition, packet_raw, caller, *, journal=None, lease=None):
    """Append only to the exact already authorized effect root after cleanup.

    The helper owns preparation/request admission and has confirmed settled
    worker/timer/send state. This performs no registration, Git or host effect.
    """
    if journal is None:
        resolution = resolve(repo, writing=True)
        path = resolution.paths.review_finalization_store(caller.require(), record.basis["task_id"], record.basis["target_generation"])
        if not path_lexically_exists(path):
            _fail("review_continuation_unavailable")
        journal = FinalizationRepository(path)
        from .review_effect_scope import generation_effect

        with (generation_effect(resolution.target, record.basis["task_id"], record.basis["target_generation"]),
              journal.serial() as acquired):
            return prepare_continuation(repo, root, record, transition, packet_raw, caller, journal=journal, lease=acquired)
    if lease is None:
        _fail("review_continuation_conflict")
    lease._check()
    candidate = continuation_candidate(root, record, transition, packet_raw, caller, journal)
    rounds = journal.read_rounds()
    existing = next((row for row in rounds if row.continuation_id == record.continuation_id), None)
    if existing is None:
        journal.append_round(lease, candidate)
    require_continuation_round(candidate, journal)


class Finalizer:
    def __init__(self, repo, task_id, caller, *, generation=None,
                 read_inputs=lambda read, *args, **kwargs: read(*args, **kwargs), read_result=lambda read: read()):
        self.repo, self.task_id, self.caller = repo, task_id, caller
        self._read_inputs = read_inputs
        self._read_result = read_result
        self.resolution = resolve(repo, writing=True)
        self.core = Core(repo, self.resolution.target, caller)
        if generation is None:
            generation = self.core.read(task_id)["task"]["review_target_generation"]
        self.generation = generation
        self.path = self.resolution.paths.review_finalization_store(caller.require(), task_id, generation)
        self.journal = FinalizationRepository(self.path) if path_lexically_exists(self.path) else None

    @contextmanager
    def _write_journal(self, expected=None, *, wait_for_observation=False):
        from .review_effect_scope import generation_effect

        review_resume.renew_state(self)
        with (generation_effect(self.resolution.target, self.task_id, self.generation),
              self.journal.serial(wait_for_observation=wait_for_observation) as lease):
            if expected is not None and self.journal.read() != expected:
                _fail("review_continuation_conflict")
            yield lease

    @contextmanager
    def _drive(self):
        from .artifact_lock import ArtifactLockError, zero_wait_artifact_lock

        # This permit is used only by finalizer drivers, never by admission or
        # another source writer. The actual journal/fence is released at each I/O.
        path = self.resolution.paths.review_finalization_driver_lock(self.caller.require(), self.task_id, self.generation)
        review_resume.renew_state(self)
        try:
            with zero_wait_artifact_lock(path, require_single_link=True):
                yield
        except ArtifactLockError as exc:
            raise RepositoryError("writer_busy" if exc.contended else "state_unreadable") from exc

    def _match(self, record, state, *, allow_done=False, preparation=None):
        basis, task = record.basis, state["task"]
        if (self.caller.require() != basis["parent_thread_id"]
                or task["task_id"] != basis["task_id"] or task["project_id"] != basis["project_id"]
                or state["contract"]["revision"] != basis["contract_revision"]
                or any(task["review_target_" + key] != basis["target_" + key]
                       for key in ("kind", "value", "base_revision", "generation"))):
            _fail("review_target_mismatch")
        if task["status"] == "done":
            if not (allow_done and _completed_intent_matches(record, task, task["ownership"])):
                _fail("task_ownership_changed")
            # Re-resolve binding even after legitimate completion releases ownership.
            fresh = resolve(self.repo, writing=False)
            if (fresh.target.project.project_id != basis["project_id"]
                    or fresh.stored_project.canonical_path_hash != basis["project_path_hash"]
                    or fresh.stored_project.binding_generation != basis["project_binding_generation"]):
                _fail("review_target_mismatch")
        else:
            self._match_active(record, wait=None if preparation is None else preparation.wait)
        from .storage import connect_initialized_readonly, current_schema_version
        from .review_continuation_repository import read_continuations
        snapshot = nullcontext(preparation.connection) if preparation is not None else review_read(connect_initialized_readonly(
            self.resolution.target, operation_local=True, review_task_id=self.task_id))
        with snapshot as connection:
            reference = preparation.subject_reference if preparation is not None else None
            if reference is None:
                try:
                    reference = read_manifest_subject_reference(connection, basis)
                except StorageError as error:
                    if preparation is None and error.code == "evidence_ledger_inconsistent":
                        # The Task projection above and this manifest use separate
                        # snapshots. A committed reopen can retire the old target
                        # between them. Verify drift in the failing snapshot.
                        current = fetch_validated_current_task_row(connection,
                            project_id=basis["project_id"], task_id=basis["task_id"])
                        if current is not None and any(current["review_target_" + key] != basis["target_" + key]
                                for key in ("kind", "value", "base_revision", "generation")):
                            _fail("review_target_mismatch")
                    raise
            # A newer round fences this worker even when its own reviews previously passed.
            if task["status"] != "done" and current_schema_version(connection) >= 29:
                rounds = read_continuations(connection, project_id=basis["project_id"], task_id=self.task_id)
                applicable = [row for row in rounds if row.basis["target_generation"] == basis["target_generation"]]
                if applicable and applicable[-1].continuation_id != record.continuation_id:
                    _fail("review_continuation_conflict")
        return reference

    def _match_active(self, record, *, wait=None):
        basis = record.basis
        current = wait
        if current is None:
            observed = wait_basis(self.repo, task_id=self.task_id, diagnose_contention=True)
            if not observed["ok"] and observed.get("code") == "database_busy":
                _fail("database_busy")
            current = observed["basis"] if observed["ok"] else None
        if current is None or any(current[key] != value for key, value in basis.items() if key != "task_status"):
            _fail("task_ownership_changed")
        # A durable fence can precede native admission after an interruption.
        # It already closes the old occurrence even when core has no new row.
        from .review_wait_runtime.continuation_transition_repository import TransitionRepository
        transition_path = self.resolution.paths.review_continuation_store(self.caller.require(), self.task_id, basis["target_generation"])
        if path_lexically_exists(transition_path):
            transitions = TransitionRepository(transition_path).read()
            if transitions and (transitions[-1].continuation_id != record.continuation_id
                or transitions[-1].phase not in ("prepared", "published")):
                _fail("review_continuation_conflict")

    def _matched_state(self, record, *, allow_done=False):
        state = self.core.read(self.task_id)
        reference = self._match(record, state, allow_done=allow_done)
        require_intent_subject(self.resolution.paths, record.basis, reference, record.commit_message)
        return state

    def _match_resume_authority(self, record):
        """A discarded projection needs only the fresh Task, owner, round and intent.

        Never return a gate from this check. Dispatch still takes its own full
        Runner observation and revalidates its physical inputs at the writer.
        """
        task, owner = self.core.original_report_basis(self.task_id)
        if task is None or owner is None:
            _fail("task_ownership_changed")
        reference = self._match(record, {"task": task, "contract": {"revision": task["current_contract_revision"]}})
        require_intent_subject(self.resolution.paths, record.basis, reference, record.commit_message)

    def observe_completion_basis(self, record, state=None, *, git_validation=None):
        """Reconcile the relevant Git material with the Task that owns its effects."""
        revision = observe_finalization_publication(self.repo, record, git_validation=git_validation)
        self._require_candidate_basis(record, revision, git_validation=git_validation)
        if revision is not None and state is None:
            state = self._matched_state(record, allow_done=True)
        if state is not None:
            require_matching_completion(record, state["task"], revision)
        return revision, state

    def _require_candidate_basis(self, record, published_revision, *, git_validation):
        candidate = record.candidate
        if candidate is None or published_revision not in (None, candidate):
            return
        if published_revision is None:
            binding = _git_binding(record)
            git.verify_git_snapshot_commit(self.repo, candidate, expected_base_revision=binding["base"],
                expected_fingerprint=binding["fingerprint"], git_validation=git_validation)
        if record.commit_message is not None:
            git.require_candidate_message(self.repo, candidate, self.task_id, record.commit_message)

    def observe_registration_recovery(self, record, state=None, *, git_validation=None):
        """Prove an existing registration on the admitted Task and Git basis."""
        from .review_answer_finalization import settled_registration

        revision, state = self.observe_completion_basis(record, state, git_validation=git_validation)
        if state is None:
            return revision, state, None
        if record.registration == "succeeded":
            self._require_registration(record)
            return revision, state, None
        recovered = settled_registration(self, record, state, revision)
        review_resume.stage("registration")
        if recovered is None:
            if revision is not None:
                _fail("finalization_registration_incomplete")
        elif (record.originals and record.originals != recovered.originals
              or not {item[0] for item in record.reviewer_observations} <= {actor for actor, _ in recovered.originals}):
            _fail("finalization_registration_incomplete")
        elif record.registration == "dispatching":
            require_dispatch_inventory(record, recovered.locations, recovered.retained)
        review_resume.stage("task")
        return revision, state, recovered

    def require_original_report_authority(self, basis, current_round, *, replay_branch=None):
        """Check live authority and the staged basis of a current offer replay."""
        from .task_ownership import require_completion_owner
        from .task_values import TaskValidationError

        task, owner = self.core.original_report_basis(self.task_id)
        if task is None or owner is None:
            _fail("task_ownership_changed")
        target = self.resolution.target
        parent = self.caller.require()
        generation = task["review_target_generation"]
        if (parent != basis["parent_thread_id"] or task["task_id"] != basis["task_id"]
                or task["project_id"] != basis["project_id"] or target.project.project_id != basis["project_id"]
                or target.binding_path_hash != basis["project_path_hash"]
                or target.binding_generation != basis["project_binding_generation"]
                or task["current_contract_revision"] != basis["contract_revision"]
                or generation < basis["target_generation"]
                or generation == basis["target_generation"] and any(
                    task["review_target_" + key] != basis["target_" + key]
                    for key in ("kind", "value", "base_revision"))):
            _fail("review_target_mismatch")
        if task["status"] == "done":
            if (current_round is None or generation != basis["target_generation"]
                    or any(current_round.basis.get(key) != value for key, value in basis.items())
                    or not _completed_intent_matches(current_round, task, owner.projection(self.caller))):
                _fail("task_ownership_changed")
            if ((replay_branch is not None and current_round.branch != replay_branch)
                    or not git.published(self.repo, candidate=task["completion_evidence_revision"],
                                         **_git_binding(current_round))):
                _fail("review_target_mismatch")
            return generation
        try:
            require_completion_owner(owner, self.caller)
        except TaskValidationError:
            _fail("task_ownership_changed")
        if owner.execution_id != basis["execution_id"] or owner.generation != basis["ownership_generation"]:
            _fail("task_ownership_changed")
        if replay_branch is not None and current_round is not None and (
                current_round.branch != replay_branch
                or any(current_round.basis.get(key) != value for key, value in basis.items())):
            _fail("review_target_mismatch")
        if replay_branch is not None and generation == basis["target_generation"]:
            binding = dict(base=basis["target_base_revision"], fingerprint=basis["target_value"],
                           expected_branch=replay_branch)
            git.require_git_root(self.repo)
            git.require_no_pending_merge(self.repo)
            revision = (observe_finalization_publication(self.repo, current_round)
                        if current_round is not None else None)
            if revision is None:
                git.matching_snapshot(self.repo, **binding)
        return generation

    def require_unstarted_handoff(self, record, connection, preparation=None):
        """Validate recovery in its already admitted query-only core snapshot."""
        from .reviews import read_review_evidence
        from .review_wait_basis_repository import observe_preparation_basis
        from .storage import current_schema_version

        project_id = self.resolution.target.project.project_id
        if preparation is None:
            preparation = observe_preparation_basis(connection, project_id=project_id, task_id=self.task_id,
                                                    caller=self.caller)
        if preparation.connection is not connection or not connection.in_transaction:
            _fail("finalization_unavailable")
        task = preparation.task
        reference = self._match(record, {"task": task, "contract": {"revision": task["current_contract_revision"]}},
                                preparation=preparation)
        require_intent_subject(self.resolution.paths, record.basis, reference, record.commit_message)
        evidence = read_review_evidence(connection, project_id, self.task_id, validated_task=task,
                                        source_schema_version=current_schema_version(connection))
        if evidence["counts"]["receipts_current_generation"]:
            _fail("review_continuation_conflict")

    def _require_registration(self, record, available=None):
        """Observe the saved batch in current core before any later effect.

        The operational journal is outside core backup. Its successful phase
        cannot replace the exact immutable Receipts after a core restoration.
        This observation never registers again or resets an uncertain effect.
        """
        review_resume.stage("originals")
        originals = self._originals(record) if available is None else available
        if not originals or any(item["status"] != "available" for item in originals):
            review_resume.observe_originals(originals)
            _fail("finalization_originals_unavailable")
        review_resume.stage("registration")
        if (record.registration != "succeeded" or not record.receipt_ids
                or registered_originals(self.resolution.target, record, record.receipt_ids)
                    != record.receipt_ids):
            _fail("finalization_registration_incomplete")
        review_resume.stage("task")

    def _observe_dispatch_inputs(self, record, *, allow_done=False, require_originals=False,
                                 registration_locations=None, collected=False):
        """Gather the external material before taking the short journal admission."""
        from .physical_read_guards import PhysicalReadChanged, observe_path_identity
        from .verification_runner_selection import observe_runner_selection_inputs, select_current_verification_runner_basis

        locations = registration_locations or record.original_locations or tuple((record.packet_path, path) for path in record.result_paths)
        names = tuple(dict.fromkeys((record.packet_path, *(name for packet, path in locations
                                                         for name in (packet, path, path + ".session.json")))))
        material = (files.ignore_inputs(self.repo, names, branch=record.branch)
                    if registration_locations is None else None)
        paths = tuple(files.relative_path(self.repo, name) for name in names)

        def observe_file(path):
            try:
                return observe_path_identity(path, validate_entry=files.require_physical)
            except (OSError, PhysicalReadChanged) as exc:
                raise FinalizationError("handoff_file_changed") from exc

        with review_resume.checking_originals():
            parents = tuple(files.observe_parents(path) for path in dict.fromkeys(path.parent / "unused.json" for path in paths))
            physical = tuple((path, observe_file(path)) for path in paths)
        runner = None

        def observe_runner(target, *, task):
            nonlocal runner
            unchanged = observe_runner_selection_inputs(target)
            selection = select_current_verification_runner_basis(target, task=task)
            if not unchanged():
                _fail("review_target_mismatch")
            runner = task, selection, unchanged
            return selection

        with _use_runner_selector(observe_runner):
            self._matched_state(record, allow_done=allow_done)
        originals = None
        if require_originals:
            with review_resume.checking_originals():
                with files.observe_bounded_material() as observed_originals:
                    originals = self._originals(record)
                original_contents = tuple(observed_originals.items())
                review_resume.observe_originals(originals)
                selected = {files.relative_path(self.repo, name) for location in locations for name in location}
                if (not selected or not selected <= {path for path, _ in observed_originals}
                        or not originals or any(item["status"] != "available" for item in originals)):
                    _fail("finalization_originals_unavailable")
        admitted = None
        if registration_locations is not None:
            # Observe registration paths after the Runner's own Git reads, so
            # their split-index timestamp refresh does not stale this proof.
            def require_checkout():
                git.require_no_pending_merge(self.repo, present_code="review_target_mismatch")
                git.require_published_revision(self.repo, expected_branch=record.branch,
                                               revision=record.basis["target_base_revision"])
                # Collected registration already brackets this observation
                # with its staged snapshot and checks its seal after connect.
                if not collected:
                    git.matching_snapshot(self.repo, **_git_binding(record))

            admitted = files.observe_ignored_paths(self.repo, names, branch=record.branch, observe=require_checkout)
            material = admitted.inputs
        else:
            material = files.confirm_ignore_observation(material)

        def local_runner(_target, *, task):
            if runner is None or runner[0] != task or not runner[2]():
                _fail("review_target_mismatch")
            return runner[1]

        def revalidate():
            files.require_current_ignore(material)
            with review_resume.checking_originals():
                for observed in parents:
                    files.check_parents(observed)
                if any(observe_file(path) != value for path, value in physical):
                    _fail("handoff_file_changed")
                if require_originals:
                    files.confirm_bounded_material(original_contents)
            with _use_runner_selector(local_runner):
                state = self._matched_state(record, allow_done=allow_done)
            if originals is not None:
                self._require_registration(record, originals)
            return state

        return revalidate, admitted

    def _require_reviewer_history(self, record):
        """An explicit successor judgment can retire only its actual reviewer.

        Keep all old observations and blockers unchanged. A new current pointer
        alone, or an unrelated later PASS, never erases an execution failure.
        """
        if record.continuation_id is None:
            return
        from .review_continuation_handoff_repository import read_state
        native = read_state(self.resolution.target, self.task_id, self.caller)
        blocker = prior_reviewer_blocker(self.journal.read_rounds(), record, basis=native.basis,
                                         heads=native.heads, continuations=native.records)
        if blocker:
            _fail(blocker)

    def _incidental_mismatch_ready(self, record, state=None):
        """Qualify a retained mismatch without clearing its historical code."""
        observed = completed_mismatch_actors(record)
        if not observed or record.registration != "succeeded" or not record.receipt_ids or not record.originals:
            return False
        state = state or self.core.read(self.task_id)
        self._match(record, state, allow_done=True)
        if not state["review_evidence"]["gate"]["satisfied"]:
            return False
        if state["task"]["status"] == "done" and record.completion == "succeeded":
            return True  # The locked completion already qualified this exact basis.
        from .review_continuation_handoff_repository import read_state
        native = read_state(self.resolution.target, self.task_id, self.caller)
        actors = {row.session_id for row in native.heads}
        return (observed <= actors
                and set(registered_originals(self.resolution.target, record, record.receipt_ids)) == set(record.receipt_ids))

    def _require_current_reviewers(self, record, state=None):
        if record.reviewer_blocker and not self._incidental_mismatch_ready(record, state):
            _fail(public_reviewer_blocker(record.reviewer_blocker))

    def saved_results_ready(self):
        """Consult qualified native judgments before fresh reviewer activity."""
        if self.journal is None:
            return False
        record = self.journal.read()
        if record.registration != "succeeded" or record.reviewer_blocker not in (None, "finalization_reviewer_mismatch"):
            return False
        state = self.core.read(self.task_id)
        self._match(record, state, allow_done=True)
        self._require_registration(record)
        if record.reviewer_blocker and not self._incidental_mismatch_ready(record, state):
            return False
        if state["task"]["status"] != "done":
            self._require_reviewer_history(record)
        return bool(state["review_evidence"]["gate"]["satisfied"])

    def observe_reviewers(self, observations=(), *, unavailable=False):
        """Retain admitted wait observations before another read or parent handoff.

        This records only structural facts in the existing intent; it never
        registers reviews, authorizes Git, or treats an unfinished child as failed.
        An unavailable initial read has no known turn to invent.
        """
        if self.journal is None:
            return
        with self._write_journal(wait_for_observation=True) as lease:
            # Retain the unbound read before any named observation can fail.
            if unavailable:
                self.journal.reviewer_unavailable(lease)
            if observations:
                self.journal.observe_reviewers(lease, observations)

    def record_notification_receipt(self, turn):
        """Associate only the real receipt turn; optional numerical failures do not block."""
        from .setup_feature_config import collection_allowed
        from .storage import connect_initialized_readonly
        from .usage_wait_attribution import WaitBasis, WaitObservation
        from .usage_wait_repository import wait_anchor
        from .usage_evidence_service import repository_for
        try:
            if not collection_allowed(self.resolution.paths.skill_root):
                return
            record = self.journal.read()
            basis = record.basis
            observation = WaitObservation(**{key: basis[key] for key in WaitBasis.__dataclass_fields__},
                                          thread_id=self.caller.require(), turn_id=turn)
            with closing(connect_initialized_readonly(self.resolution.target, operation_local=True, review_task_id=self.task_id)) as core:
                if wait_anchor(core, observation) is None:
                    return
            repository_for(self.resolution.target).record_host_receipt(observation)
        except Exception:
            return  # Numerical availability is never a Task or send gate.

    def _originals(self, record):
        from .review_answer_finalization import OriginalReadContention
        try:
            reports = self._original_reports(record)
            for item in reports:
                if item["status"] == "unavailable" and item.get("code") in ("database_busy", "observation_busy"):
                    raise OriginalReadContention(item["code"], reports)
        except OriginalReadContention as stop:
            # Both grouped and individual stops carry the complete ordered
            # report. Its first known failure may differ from the public stop.
            review_resume.observe_originals(stop.reports)
            raise
        return reports

    def _original_reports(self, record):
        from .review_answer_finalization import prepared_reports
        prepared = prepared_reports(self, record)
        if prepared is not None:
            return prepared
        if record.continuation_id is not None:
            from .review_handoff_originals import read_original
            available = []
            locations = record.original_locations or tuple((record.packet_path, path) for path in record.result_paths)
            for index, (packet, path) in enumerate(locations):
                try:
                    source = read_original(self.repo, packet, path)
                    saved = source.bound.binding
                    if record.originals and record.originals[index] != (saved.session_id, saved.original_result_digest):
                        _fail("handoff_file_changed")
                    decoded = decode_submission(frame_submission(
                        [source.raw], [source.metadata], continuation=source.bound.continuation.identity if source.bound.continuation else None))
                    available.append({"path": path, "status": "available", "review": decoded.document["receipts"][0]})
                except Exception as exc:
                    available.append({"path": path, "status": "unavailable", "code": _code(exc)})
            return available
        raw = files.read_bounded(files.checked_path(self.repo, record.packet_path), files.PACKET_LIMIT)
        if sha256(raw).hexdigest() != record.packet_digest:
            _fail("review_packet_stale")
        available = []
        for index, path in enumerate(record.result_paths):
            try:
                _, framed = original_files.submission(self.repo, record.packet_path, [path])
                decoded = decode_submission(framed)
                if decoded.bindings is None or len(decoded.bindings) != 1:
                    _fail("invalid_review_evidence")
                saved = decoded.bindings[0].binding
                if record.originals and record.originals[index] != (saved.session_id, saved.original_result_digest):
                    _fail("handoff_file_changed")
                available.append({"path": path, "status": "available", "review": decoded.document["receipts"][0]})
            except Exception as exc:
                available.append({"path": path, "status": "unavailable", "code": _code(exc)})
        return available

    def _continuation_submission(self, record):
        """Compose the shared original inventory under finalization admission.

        Read structural locators only: never acquire preparation/request leases
        beneath the finalization lease. Native registration independently checks
        the pending round and full basis in its writer transaction.
        """
        from . import review_continuation_handoff_repository as continuation_core
        from .review_answer_finalization import original_preparation
        state = continuation_core.read_state(self.resolution.target, self.task_id, self.caller)
        root = original_preparation(self, record)
        submission, sources, retained = self._continuation_inventory(record, root, state)
        return submission, tuple((source.packet_path, source.result_path) for source in sources), retained

    def _continuation_inventory(self, record, root, state, *, historical=False):
        from .review_handoff_originals import compose_inventory, read_sources
        from .review_wait_runtime.continuation_transition_repository import TransitionRepository
        current = next((row for row in state.records if row.continuation_id == record.continuation_id), None)
        if (current is None or current.state not in ("prepared", "registered") or current.basis != state.basis
            or current.preparation_id != record.preparation_id or current.sequence != record.continuation_sequence
            or current.route != "integrated"):
            _fail("review_continuation_conflict")
        paths = self.resolution.paths
        if root is None or root.preparation_id != current.preparation_id or root.basis != current.basis:
            _fail("review_continuation_conflict")
        history = TransitionRepository(paths.review_continuation_store(self.caller.require(), self.task_id,
            record.basis["target_generation"])).read()
        transition = next((row for row in history if row.continuation_id == record.continuation_id), None)
        raw = files.read_bounded(files.checked_path(self.repo, record.packet_path, require_observed_git=historical),
                                 files.PACKET_LIMIT)
        if (transition is None or transition.phase not in ("prepared", "published")
            or (transition.packet_path, transition.packet_digest, transition.result_paths) !=
               (record.packet_path, record.packet_digest, record.result_paths)
            or sha256(raw).hexdigest() != record.packet_digest):
            _fail("review_packet_stale")
        framed, sources, retained = compose_inventory(self.repo, root, current, state,
            read_sources(self.repo, root, history, resolution=self.resolution, registered_state=state if historical else None),
            record.packet_path, record.result_paths, resolution=self.resolution, historical=historical)
        return decode_submission(framed), sources, retained

    def execute(self, *, check=False, guard=lambda observe: None, observe_report_basis=None, resume_registered=False,
                authorize_unstarted_registration=None, expected_resume_basis=None):
        with snapshot_commit_validation() as git_validation:
            if check and observe_report_basis is not None:
                # A partial projection can absorb a read failure and still pass
                # the closing Task match. Observe contention across the full report.
                return observe_report_basis(lambda: self._execute(check=True, guard=guard,
                    git_validation=git_validation, require_report_basis=True))
            return self._execute(check=check, guard=guard, git_validation=git_validation,
                resume_registered=resume_registered, authorize_unstarted_registration=authorize_unstarted_registration,
                expected_resume_basis=expected_resume_basis)

    def observe_initial_replay(self, initial):
        """Read the current Task/Git projection for a pinned initial intent."""
        if initial.continuation_id is not None:
            _fail("review_continuation_conflict")
        with snapshot_commit_validation() as git_validation:
            result = self._execute(check=True, guard=None, git_validation=git_validation,
                                   require_report_basis=True, observed_initial=initial)
            self._matched_state(initial, allow_done=True)
            return result

    def _execute(self, *, check, guard, git_validation, require_report_basis=False, resume_registered=False,
                 authorize_unstarted_registration=None, expected_resume_basis=None, observed_initial=None):
        from .review_answer_finalization import OriginalReadContention

        if self.journal is None:
            _fail("finalization_not_prepared")
        available, error, gate = [], None, None
        read = self._read_inputs

        def require_resume_basis(record):
            if expected_resume_basis is not None and resume_basis_digest(record) != expected_resume_basis:
                _fail("review_continuation_conflict")
            return record

        def run():
            nonlocal available, gate
            if not check and expected_resume_basis is not None:
                review_resume.renew_state(self)
                with self.journal.serial():
                    record = require_resume_basis(read(self.journal.read))
            else:
                record = observed_initial if observed_initial is not None else require_resume_basis(read(self.journal.read))
            def advance(*, qualify=None, **changes):
                nonlocal record
                with self._write_journal(record) as lease:
                    if qualify is not None:
                        qualify()
                    record = self.journal.advance(lease, **changes)

            # Only this driver can settle the reservation it just made. The
            # journal and generation leases never span a host call.
            pending = None

            def begin_reviewer(reviewer, turn):
                nonlocal record, pending
                if record.reviewer_blocker:
                    _fail(public_reviewer_blocker(record.reviewer_blocker))
                with self._write_journal() as lease:
                    record, pending = self.journal.reserve_reviewer(lease, reviewer, turn, expected=record)

            def retain_reviewer(observation, *, mismatch=False):
                nonlocal record, pending
                with self._write_journal() as lease:
                    if pending is None:
                        record = self.journal.observe_reviewers(lease, (observation,), mismatch=mismatch, expected=record)
                    else:
                        record = pending(lease, observation, mismatch=mismatch)
                    pending = None

            retain_reviewer.begin = begin_reviewer
            retain_reviewer.unfinished = lambda: retain_reviewer(None)

            def guarded(*, require_success=True):
                nonlocal record
                # One fresh guard read serves both readiness and retention at
                # this boundary. Save each child before another read or halt.
                guard(retain_reviewer)
                if require_success:
                    read(self._require_current_reviewers, record)
            if not check and record.completion != "succeeded":
                # Retain the reviewer failure even if originals or later host reads fail.
                guarded(require_success=False)
            review_resume.stage("originals")
            available = read(self._originals, record)
            if not check:
                review_resume.observe_originals(available)
            review_resume.stage("task")
            state = read(self._matched_state, record, allow_done=True)
            already_done = state["task"]["status"] == "done"
            if record.registration == "succeeded":
                read(self._require_registration, record, available)
            if check:
                read(self._require_current_reviewers, record, state)
                if require_report_basis and any(item["status"] != "available" for item in available):
                    _fail("finalization_originals_unavailable")
                return
            def publication():
                revision, _ = read(self.observe_completion_basis, record, state, git_validation=git_validation)
                return revision
            def retain_publication(revision):
                if record.commit == "not_started":
                    advance(commit="succeeded", manual_commit=revision)
                elif record.commit == "dispatching":
                    advance(commit="succeeded")

            def confirm_completed(revision):
                retain_publication(revision)
                if record.completion != "succeeded":
                    advance(completion="succeeded", observed_completion=revision)

            if record.registration != "succeeded":
                _, _, recovered = read(self.observe_registration_recovery, record, state, git_validation=git_validation)
                if recovered is not None:
                    state = read(self._matched_state, record, allow_done=True)
                    if (state["task"]["status"] == "done") != already_done or publication() != recovered.revision:
                        _fail("reconciliation_required")
                    available = recovered.reports
                    review_resume.observe_originals(available)
                    advance(registration="succeeded", observed_registration=True,
                        originals=recovered.originals, receipt_ids=recovered.receipt_ids,
                        original_locations=recovered.locations, retained_receipt_ids=recovered.retained)
                    if recovered.revision is not None:
                        retain_publication(recovered.revision)
            if already_done:
                completed_revision = publication()
                if record.registration == "succeeded":
                    confirm_completed(completed_revision)
                    return
            can_authorize_resume = (not already_done and resume_registered
                                    and authorize_unstarted_registration is not None)
            begin_registration = can_authorize_resume and record.registration == "not_started"
            if (resume_registered and record.registration == "not_started"
                    and not already_done and not begin_registration):
                _fail("reconciliation_required")
            # An open Task cannot settle a prior completion dispatch for any writer entry.
            if record.completion != "not_started" and not already_done:
                _fail("reconciliation_required")
            guarded(require_success=False)
            if record.registration != "succeeded":
                review_resume.stage("originals")
                if any(item["status"] != "available" for item in available):
                    _fail("finalization_originals_unavailable")
                with files.observe_submission() as consumed:
                    if record.continuation_id is not None:
                        submission, locations, retained = read(self._continuation_submission, record)
                    else:
                        _, framed = read(original_files.submission, self.repo, record.packet_path, record.result_paths)
                        submission = decode_submission(framed)
                        locations, retained = (), ()
                if submission.bindings is None:
                    _fail("invalid_review_evidence")
                originals = tuple((b.binding.session_id, b.binding.original_result_digest) for b in submission.bindings)
                if not {item[0] for item in record.reviewer_observations} <= {item[0] for item in originals}:
                    with self._write_journal() as lease:
                        record = self.journal.observe_reviewers(lease, (), mismatch=True, expected=record)
                    _fail("finalization_reviewer_mismatch")
                if record.originals and record.originals != originals:
                    _fail("handoff_file_changed")
                dispatched = record.registration != "not_started"
                if dispatched:
                    review_resume.stage("registration")
                    require_dispatch_inventory(record, locations, retained)

                def check_registration_write():
                    if dispatched and record.continuation_id is not None:
                        # Both retained and explicit drivers can inherit an old reservation.
                        require_effect_capacity(record)
                    if not can_authorize_resume:
                        return
                    read(authorize_unstarted_registration, record, submission)
                    guarded()
                    if dispatched:
                        read(self._match_resume_authority, record)
                    else:
                        read(self._matched_state, record)
                    review_resume.stage("registration")

                reservation = dict(registration="dispatching", originals=originals)
                if record.continuation_id:
                    reservation.update(original_locations=locations, retained_receipt_ids=retained)

                registration_lease = None
                from .review_answer_transport import CollectedSubmission, LegacyItem
                collected = type(submission) is CollectedSubmission

                @contextmanager
                def registration_scope():
                    nonlocal registration_lease
                    verify, ignored = read(self._observe_dispatch_inputs, record, allow_done=already_done,
                        registration_locations=locations, collected=collected)
                    sources = locations or tuple((record.packet_path, path) for path in record.result_paths)
                    if len(sources) != len(originals):
                        _fail("handoff_file_changed")
                    names = {record.packet_path}
                    for index, (packet, path) in enumerate(sources):
                        names.update((packet, path))
                        if not collected or type(submission.items[index]) is LegacyItem:
                            names.add(path + ".session.json")
                    with review_resume.checking_originals():
                        check_material = files.registration_check(self.repo, names, consumed, ignored,
                            packet=record.packet_path, packet_digest=record.packet_digest)
                    permission = review_resume.observe_permission()

                    def confirm():
                        with review_resume.checking_originals():
                            check_material()
                        permission()

                    with self._write_journal(record) as lease, files.use_ignored_observation(ignored):
                        verify()
                        with review_resume.registration_permission(confirm):
                            registration_lease = lease
                            try:
                                yield ignored
                            finally:
                                registration_lease = None

                def reserve():
                    nonlocal record
                    if registration_lease is None:
                        _fail("review_continuation_conflict")
                    review_resume.confirm_registration()
                    record = self.journal.advance(registration_lease, **reservation)

                before_registration_write = None if dispatched or already_done else reserve
                if collected:
                    # Read-only admission failure is not a writer dispatch.
                    guarded(require_success=False)
                    if can_authorize_resume and dispatched:
                        read(self._match_resume_authority, record)
                    else:
                        read(self._matched_state, record, allow_done=True)
                    review_resume.stage("registration")
                    from .review_answer_finalization import registered_ids
                    found = registered_ids(self.core, self.task_id, submission,
                        basis=FinalizationBasis.from_record(record), dispatched=dispatched,
                        observe_only=already_done or (resume_registered and not can_authorize_resume),
                        before_resume_write=check_registration_write,
                        before_registration_write=before_registration_write, read_inputs=read,
                        write_scope=registration_scope)
                else:
                    ids = [item["review_receipt_id"] for item in state["review_evidence"]["current_receipts"]]
                    found = ()
                    if ids:
                        expected = record if dispatched else replace(record, **reservation)
                        found = read(registered_originals, self.resolution.target, expected, ids)
                    if found:
                        if not dispatched:
                            advance(**reservation)
                    else:
                        if already_done or dispatched:
                            _fail("reconciliation_required")
                        if begin_registration:
                            check_registration_write()
                        guarded(require_success=False)
                        read(self._matched_state, record)
                        review_resume.stage("registration")
                        self.core.register(self.task_id, submission, basis=FinalizationBasis.from_record(record),
                            before_registration_write=before_registration_write, write_scope=registration_scope)
                        state = read(self.core.read, self.task_id)
                        ids = [item["review_receipt_id"] for item in state["review_evidence"]["current_receipts"]]
                        found = read(registered_originals, self.resolution.target, record, ids)
                if len(found) != len(record.originals):
                    _fail("finalization_registration_unknown")
                advance(registration="succeeded", receipt_ids=found)
                if record.continuation_id:
                    with review_resume.checking_originals():
                        available = read(self._originals, record)
                        review_resume.observe_originals(available)
                review_resume.stage("task")
                if already_done:
                    confirm_completed(publication())
                    return
            state = read(self._matched_state, record)
            guarded()
            read(self._require_reviewer_history, record)

            def require_review_gate(evidence):
                require_no_findings(evidence)
                if not evidence["gate"]["satisfied"]:
                    if (not evidence["counts"]["changes_requested_current_generation"]
                        and evidence["counts"].get("unable_current_generation", 0)):
                        _fail("review_unable")
                    _fail("review_required")

            require_review_gate(state["review_evidence"])
            binding = _git_binding(record)
            revision = publication()
            if record.commit == "succeeded" and revision is None:
                _fail("review_target_mismatch")
            # The report's verification gate observes the staged basis. Once
            # published, the native completion gate instead checks this exact
            # successor revision against the original verification evidence.
            if revision is None and not state["verification_evidence"]["gate"]["satisfied"]:
                _fail(state["verification_evidence"]["gate"].get("blocking_code") or "verification_required")
            if revision is None and record.candidate is None:
                guarded()
                read(self._require_registration, record)
                def candidate_inputs(operation, *args):
                    entries = read(operation, *args)
                    confirm = review_resume.observe_permission()
                    confirm()
                    return entries

                candidate = git.create_candidate(self.repo, **binding, task_id=self.task_id, commit_message=record.commit_message,
                                                 git_validation=git_validation, read_inputs=candidate_inputs)
                advance(candidate=candidate)
                revision = publication()
            def ready():
                nonlocal gate
                guarded()
                fresh = read(self._matched_state, record)
                read(self._require_registration, record)
                require_no_findings(fresh["review_evidence"])
                gate = read(self.core.complete, self.task_id, revision or record.candidate, basis=FinalizationBasis.from_record(record),
                            check=True, git_validation=git_validation)
                if gate["ready"] is not True:
                    _fail(gate["blocking_codes"][0])

            def qualify_dispatch(verify, *, publishing=False):
                # Repeat only local evidence checks under the Task fence. A
                # continuation can already be fenced without a new core round.
                fresh = verify()
                self._require_reviewer_history(record)
                require_review_gate(fresh["review_evidence"])
                if publishing and not fresh["verification_evidence"]["gate"]["satisfied"]:
                    _fail(fresh["verification_evidence"]["gate"].get("blocking_code") or "verification_required")

            if record.commit != "succeeded":
                if revision is None:
                    ready()
                    read(git.matching_snapshot, self.repo, **binding, classify_incomplete=False)
                    def begin_publication():
                        verify, _ = read(self._observe_dispatch_inputs, record, require_originals=True)
                        confirm = review_resume.observe_permission()

                        def qualify():
                            qualify_dispatch(verify, publishing=True)
                            confirm()

                        advance(qualify=qualify, commit="dispatching")
                    revision = git.publish_candidate(self.repo, candidate=record.candidate, **binding,
                        revalidate=ready, before_commit=begin_publication, git_validation=git_validation)
                retain_publication(revision)
            ready()
            guarded()
            read(self._require_registration, record)
            read(git.require_recorded_publication, self.repo, revision=revision, **binding,
                 git_validation=git_validation)
            verify, _ = read(self._observe_dispatch_inputs, record, require_originals=True)
            confirm_completion = review_resume.observe_permission()

            @contextmanager
            def reserve_completion():
                with self._write_journal(record) as lease:
                    qualify_dispatch(verify)
                    confirm_completion()

                    def dispatch():
                        nonlocal record
                        confirm_completion()
                        record = self.journal.advance(lease, completion="dispatching")

                    yield dispatch

            self.core.complete(self.task_id, revision, basis=FinalizationBasis.from_record(record),
                               git_validation=git_validation, completion_write_scope=reserve_completion)
            state = read(self._matched_state, record, allow_done=True)
            if state["task"]["status"] != "done" or not _completed_intent_matches(
                    record, state["task"], state["task"]["ownership"]):
                _fail("reconciliation_required")
            confirm_completed(revision)
        try:
            if check:
                run()
            else:
                with self._drive():
                    run()
        except Exception as exc:
            if isinstance(exc, OriginalReadContention):
                available = exc.reports
            if check:
                record_sqlite_read_error(exc)
            error = _code(exc)
            if expected_resume_basis is not None and not check:
                review_resume.failed(error)
            if expected_resume_basis is not None and error == "review_continuation_conflict":
                raise
        def project():
            review_resume.stage("report")
            record = observed_initial
            if expected_resume_basis is not None:
                record = require_resume_basis(read(self.journal.read))
            result = self._project_result(check=check, available=available, error=error, gate=gate,
                git_validation=git_validation, require_report_basis=require_report_basis or record is not None,
                record=record)
            if expected_resume_basis is not None:
                # Continuation admission takes this same lease before writing its
                # fence or changing core. Keep both closing observations together.
                review_resume.renew_state(self)
                with self.journal.serial():
                    current = require_resume_basis(read(self.journal.read))
                    read(self._matched_state, current, allow_done=True)
            return result
        try:
            return project() if check else self._read_result(project)
        except (RepositoryError, StorageError) as exc:
            if expected_resume_basis is None:
                raise
            # The opening reread, report and closing lease share one Hook boundary.
            raise FinalizationError(_code(exc)) from exc

    def _project_result(self, *, check, available, error, gate, git_validation, require_report_basis, record=None):
        """Read actual outcomes after the work lease closes, retaining the run's own error and gate."""
        def matched_task():
            current = self.core.read(self.task_id)
            self._match(record if record is not None else self.journal.read(), current, allow_done=True)
            return current

        if require_report_basis:
            # A sender needs the actual binding decision under its dispatch lease.
            # Other business failures remain reportable once this read succeeds.
            state = matched_task()
        else:
            try:
                state = matched_task()
            except Exception:
                state = None
        if record is None:
            record = self.journal.read()
        result = report(record, state, available, error, gate)
        result["maintenance_warnings"] = self.core.maintenance_warnings
        if check and record.registration == "dispatching":
            from .review_answer_finalization import registration_observation
            observed = registration_observation(self, record)
            if observed is not None:
                result["registration_observation"] = observed
        try:
            if state is None:
                _fail("state_unreadable")
            ids = [item["review_receipt_id"] for item in state["review_evidence"]["current_receipts"]]
            actual = registered_originals(self.resolution.target, record, ids) if record.originals else ()
            if record.registration == "succeeded" and actual != record.receipt_ids:
                _fail("finalization_registration_incomplete")
            result["observed_registered_receipt_ids"] = list(actual)
            result["originals"] = project_original_summaries(result, record, actual)
        except Exception as exc:
            _report_read_failure(result, exc)
            result["observed_registered_receipt_ids"] = None
            result["unavailable"].append("registered_reviews_and_findings")
            if record.registration == "succeeded":
                result.update(ok=False, status="attention_required",
                    blocking_code=result["blocking_code"] or _code(exc),
                    next_action="Inspect the exact saved originals and registered Receipts; preserve successful stages and do not replay registration or completion.")
        self._project_related_review_evidence(result, record)
        result["commit_observation"] = "not_attempted"
        if state is not None or record.candidate is not None or record.commit != "not_started":
            result["commit_observation"] = "unavailable"
            try:
                revision = observe_finalization_publication(self.repo, record, git_validation=git_validation)
            except Exception as exc:
                result["unavailable"].append("current_git_publication")
                action = result["next_action"]
                if result["blocking_code"] is None:
                    action = ("Inspect the retained publication and the exact revision on its original branch. "
                              "Preserve recorded stages and reconcile the Git outcome before continuing.")
                result.update(ok=False, status="attention_required", commit_id=None,
                              blocking_code=result["blocking_code"] or _code(exc), next_action=action)
            else:
                result["commit_id"] = revision
                result["commit_observation"] = ("published" if revision is not None else
                    "not_attempted" if record.candidate is None else "not_published")
                try:
                    self._require_candidate_basis(record, revision, git_validation=git_validation)
                except Exception as exc:
                    code = _code(exc)
                    if result["blocking_code"] in (None, code):
                        result.update(ok=False, status="attention_required", blocking_code=code,
                            next_action="Inspect the saved Git candidate against the original review target. Preserve the observed ref and recorded stages before continuing.")
                else:
                    if state is not None:
                        try:
                            require_matching_completion(record, state["task"], revision)
                        except FinalizationError as exc:
                            result.update(ok=False, status="attention_required",
                                blocking_code=result["blocking_code"] or exc.code,
                                next_action="Reconcile the native Task completion record, its revision and the original execution's ownership. Preserve the observed Git outcome and recorded stages before continuing.")
        return result

    def _project_related_review_evidence(self, result, record):
        """Use only IDs already confirmed for this report's exact round."""
        try:
            ids = result["observed_registered_receipt_ids"]
            if ids is None:
                _fail("state_unreadable")
            result["reported_receipts"], result["registered_findings"] = reported_review_evidence(
                self.resolution.target, record, ids)
        except Exception as exc:
            _report_read_failure(result, exc)
            result["reported_receipts"] = None
            result["registered_findings"] = None
            result["unavailable"].append("reported_reviews_and_findings")


def _report_read_failure(result, error):
    """Retain the observed stages and other evidence even when recovery must stop."""
    record_sqlite_read_error(error)
    if resume_read_busy(error):
        review_resume.failed("database_busy")
        result.update(ok=False, status="attention_required", blocking_code="database_busy",
            next_action="Inspect the saved results after contention clears. Preserve successful stages and do not replay effects.")


def complete_original_reports(originals, paths):
    """Require an available report for every original in saved path order."""
    return (len(originals) == len(paths)
            and all(item.get("path") == path and item.get("status") == "available"
                    and item.get("review") is not None for item, path in zip(originals, paths)))


def project_original_summaries(result, record, matched_receipt_ids):
    """Reference only exact summaries with already observed immutable bindings.

    No state read or original rewrite: provenance, Findings and unavailable or
    unequal originals remain visible. Pointers resolve within this response.
    """
    originals = result["originals"]
    paths = tuple(row[1] for row in record.original_locations) if getattr(record, "continuation_id", None) and record.original_locations else record.result_paths
    if (len(matched_receipt_ids) != len(paths)
            or not complete_original_reports(originals, paths)
            or len(set(matched_receipt_ids)) != len(matched_receipt_ids)
            or result["reviews"] is None):
        return originals
    receipts = result["reviews"]["current_receipts"]
    projected = []
    for original, receipt_id in zip(originals, matched_receipt_ids):
        matches = [(index, receipt) for index, receipt in enumerate(receipts)
                   if receipt["review_receipt_id"] == receipt_id]
        review = original["review"]
        if len(matches) == 1:
            index, receipt = matches[0]
            if all(review.get(source) == receipt[target] for source, target in (
                    ("reviewer", "reviewer_key"), ("kind", "receipt_kind"),
                    ("verdict", "verdict"), ("summary", "summary"))):
                review = {key: value for key, value in review.items() if key != "summary"}
                review["summary_ref"] = f"/reviews/current_receipts/{index}/summary"
                original = {**original, "registered_receipt_id": receipt_id, "review": review}
        projected.append(original)
    return projected


def report(record, state, available, error, gate):
    task = state["task"] if state else None
    completed = bool(error is None and task and task["status"] == "done" and record.completion == "succeeded")
    notes = [item for item in state["events"] if
             item["event_type"] == "note_added" or item.get("note_body") is not None] if state else []
    return {
        **({"continuation_id": record.continuation_id, "continuation_sequence": record.continuation_sequence}
           if getattr(record, "continuation_id", None) else {}),
        "ok": error is None, "status": "completed" if completed else "attention_required",
        "task_id": record.basis["task_id"], "target": {key: record.basis[key] for key in
            ("contract_revision", "target_kind", "target_value", "target_base_revision", "target_generation")},
        "task_title": task["title"] if task else None,
        "recorded_work": ({"status": "recorded" if state["latest_checkpoint"] or notes else "not_recorded",
            "checkpoint": state["latest_checkpoint"], "recent_notes": notes,
            "coverage": "latest_checkpoint_and_recent_task_events"} if state else None),
        "verification": state["verification_evidence"] if state else None,
        "reviews": state["review_evidence"] if state else None,
        "originals": available,
        "reviewer_states": {item[0]: item[2] for item in record.reviewer_observations} or None,
        "reviewer_observations": [{"reviewer_id": item[0], "turn_id": item[1], "status": item[2]}
                                  for item in record.reviewer_observations],
        "reviewer_blocking_code": public_reviewer_blocker(record.reviewer_blocker),
        "stages": {key: getattr(record, key) for key in ("registration", "commit", "completion")},
        "registered_receipt_ids": list(record.receipt_ids),
        "completion_gate": ({"observation": "before_completion", **{
            key: value for key, value in gate.items() if key != "suggested_action"}} if gate is not None else None),
        "commit_id": (getattr(record, "manual_commit", None) or record.candidate) if record.commit == "succeeded" else None,
        "candidate_commit_id": record.candidate, "task_status": task["status"] if task else None,
        "blocking_code": error, "unavailable": [] if state else ["current_task_and_evidence"],
        "next_action": "Report completion; do not repeat registration, commit or completion." if completed else
            "Inspect the retained reviewer observations and exact judgments. For unchanged material and conditions, use the admitted explicit same-basis continuation for only needed reviewers; preserve history and successful stages. Changed material or conditions require a fresh target and intent; diagnose unknown effects before replacement." if record.reviewer_blocker or error in ("finalization_reviewer_failed", "finalization_reviewer_unknown", "finalization_reviewer_mismatch") else
            "Inspect the blocking code and available results; preserve successful stages. Use the retained finalization command for explicit recovery; do not reselect material or replay unknown Git/send effects.",
    }
