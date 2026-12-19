"""Join the standard shell entry to its exact authenticated Desktop command."""

import json
import os
import re
import time
from hashlib import sha256
from pathlib import Path

from . import review_handoff_transport as files
from . import review_resume
from .delegated_verification import automatic_registration_pending, prepare_offer
from .review_handoff_scope import error_code, resolve
from .review_wait_runtime.review_wait_host import (
    HostAdapterError, PublicMcpHost, _uuid, parse_read_thread, parse_read_thread_items,
)
from .setup_feature_config import CHOICES_PATH, automatic_finalization_allowed, read_choices
from .state_paths import (
    StatePathError, create_exclusive_durable_file, path_lexically_exists, read_physical_file_bounded,
    unlink_validated_file,
)
from .task_values import validate_task_id
from .verification_runner_repository import VERIFICATION_RUNNER_ATTEMPT_ID_PATTERN


TOOL = "review_verification_entry"
EVENT = "PostToolUse"
FIELDS = ("event", "session_id", "turn_id", "tool_use_id")
_CALL = re.compile(r"[A-Za-z0-9_-]{1,160}")
_RESUME_BASIS = re.compile(r"[0-9a-f]{64}")
_LIMIT = 384
_ITEM_LIMIT = 32
_MAX_LOOKUP_PAGES = 16
_SELECTORS = {"task_id", "target_generation", "attempt_id"}


def _path(paths, parent, call):
    _uuid(parent)
    if not isinstance(call, str) or _CALL.fullmatch(call) is None:
        files.fail("shell_context_unavailable")
    return paths.verification_entry_offer(sha256((parent + ":" + call).encode("ascii")).hexdigest())


def reserve(repo, args, caller):
    if (args.records_only or args.source_operation == "target"
            and (args.kind != "git_snapshot" or args.revision is not None)):
        files.fail("runner_execution_requires_authorization")
    skill = Path(__file__).absolute().parents[2]
    if not automatic_finalization_allowed(skill):
        files.fail("automatic_finalization_disabled")
    _require_configuration(repo)
    scope = resolve(repo, writing=True)
    path = _path(scope.paths, caller.require(), os.environ.get("CODEX_TOOL_CALL_ID"))
    if args.source_operation == "resume":
        from .review_finalization import Finalizer, resume_basis_digest
        if args.commit_message is not None or args.reviewer_model is not None or args.reviewer_effort is not None:
            files.fail("handoff_invalid_arguments")
        task_id = validate_task_id(args.task_id)
        intent = Finalizer(repo, task_id, caller, generation=args.target_generation)
        if intent.journal is None:
            files.fail("finalization_not_prepared")
        record = intent.journal.read()
        if record.continuation_id != args.continuation_id:
            files.fail("review_continuation_conflict")
        intent._matched_state(record, allow_done=True)
        files.require_ignored(repo, path.relative_to(repo).as_posix(), require_observed_git=True)
        selectors = {"task_id": task_id, "target_generation": args.target_generation, "attempt_id": None,
                     "resume_basis": resume_basis_digest(record)}
    else:
        args.launch_reviewers = True
        args.auto_finalize = True
        offer = prepare_offer(repo, args, caller)
        selectors = {key: offer[key] for key in _SELECTORS}
    raw = json.dumps(selectors, sort_keys=True, separators=(",", ":")).encode("ascii")
    create_exclusive_durable_file(path, raw, root=scope.paths.fixed_root, max_bytes=_LIMIT)
    return {**{key: selectors[key] for key in _SELECTORS},
            **({"resume_id": path.stem.removeprefix("entry-")} if args.source_operation == "resume" else {}),
            "ok": True, "status": "awaiting_host_hook",
            "parent_may_end": False}


def _require_configuration(repo, *, observe_sources=None):
    from .review_answer_hook_setup import setup_verification_entry_hook
    configuration = {}
    definition, _ = setup_verification_entry_hook(repo, enabled=True, read_only=True, diagnostic=configuration,
                                                  observe_sources=observe_sources)
    if definition != "on":
        files.fail("verification_entry_tool_not_allowed" if configuration["connection"] == "tool_not_allowed"
                   else "verification_entry_hook_unavailable")


def _required_choices(skill):
    try:
        original, choices = read_choices(skill)
    except (OSError, StatePathError, ValueError):
        files.fail("finalization_unavailable")
    if (not choices.get("automatic_finalization", True)
            or choices.get("review_wait") is not True or choices.get("review_answer_collection") is not True):
        files.fail("finalization_unavailable")
    return original


def _observe_recovery_policy(repo, skill, expected_digests):
    from .review_finalization_git import RecoveryTargetRecheck
    from .setup_feature_config import MAX_BYTES as CHOICES_MAX_BYTES
    from .usage_hook_setup import MAX_CONFIG_BYTES

    codex = repo / ".codex"
    choices = skill / CHOICES_PATH
    sources_to_read = ((choices, skill, CHOICES_MAX_BYTES),
                       (codex / "config.toml", repo, MAX_CONFIG_BYTES),
                       (codex / "hooks.json", repo, MAX_CONFIG_BYTES))

    def identities():
        try:
            directories = []
            for path in (choices.parent, codex):
                details = path.lstat()
                files.require_physical(details, directory=True)
                directories.append((details.st_dev, details.st_ino))
            identities = []
            for path, _root, _limit in sources_to_read:
                details = path.lstat()
                files.require_physical(details)
                identities.append(files.file_identity(details, change_time=True))
            return tuple(directories), tuple(identities)
        except OSError:
            files.fail("finalization_unavailable")

    before = identities()

    def confirm_identity():
        if identities() != before:
            raise RecoveryTargetRecheck()

    hook_sources = []
    try:
        choice_source = _required_choices(skill)
        _require_configuration(repo, observe_sources=hook_sources.extend)
    except (OSError, StatePathError, ValueError, files.HandoffError):
        confirm_identity()
        raise
    sources = (choice_source[1] if choice_source is not None else None, *hook_sources)
    if len(sources) != len(sources_to_read) or any(source is None for source in sources):
        files.fail("finalization_unavailable")
    digests = tuple(source.sha256 for source in sources)
    if expected_digests is not None and digests != expected_digests:
        files.fail("finalization_unavailable")

    def confirm():
        confirm_identity()
        try:
            current = tuple(read_physical_file_bounded(path, root=root, max_bytes=limit)[1].sha256
                            for path, root, limit in sources_to_read)
        except (OSError, StatePathError) as exc:
            raise RecoveryTargetRecheck() from exc
        if current != digests:
            raise RecoveryTargetRecheck()
        confirm_identity()

    return confirm, digests


class _EntryReader(PublicMcpHost):
    def __init__(self, *, metadata, **options):
        self._metadata = metadata
        self._parent_id = metadata["threadId"]
        self._configure_relay(**options)

    def observe_command(self, repo, turn_id, call):
        query = dict(threadId=self._parent_id, hostId="local", includeOutputs=False, maxOutputCharsPerItem=1)
        deadline = time.monotonic() + self._timeout
        seen_cursors = set()

        def read(arguments, validate):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HostAdapterError("shell_call_unconfirmed")
            value = self._validated_read_thread(arguments, validate, timeout=remaining)
            if time.monotonic() >= deadline:
                raise HostAdapterError("shell_call_unconfirmed")
            return value

        def active_turn(history):
            turn = parse_read_thread(history, self._parent_id)
            if turn.turn_id != turn_id or turn.status != "inProgress" or turn.thread_status != "active":
                raise HostAdapterError("caller_mismatch")
            return turn

        def check_page(items, cursor):
            if len(items) > _ITEM_LIMIT or cursor in seen_cursors:
                raise HostAdapterError("invalid_host_response")
            matches = [item for item in items if type(item) is dict and item.get("id") == call]
            if not matches:
                return False, cursor
            if len(matches) != 1:
                raise HostAdapterError("shell_call_unconfirmed")
            command = matches[0]
            cwd = command.get("cwd")
            if (command.get("type") != "commandExecution" or command.get("status") != "completed"
                    or type(command.get("exitCode")) is not int or command["exitCode"] != 0
                    or not isinstance(cwd, str) or Path(cwd) != repo):
                raise HostAdapterError("shell_call_unconfirmed")
            return True, cursor

        def first_page(history):
            turn = active_turn(history)
            raw = history["turns"][0]
            return turn, check_page(raw["items"], raw.get("nextItemCursor"))

        def continued_page(history):
            return check_page(*parse_read_thread_items(history, self._parent_id, turn_id))

        turn, (found, cursor) = read(dict(query, turnLimit=1, itemLimit=_ITEM_LIMIT), first_page)
        if found:
            return turn
        for _ in range(_MAX_LOOKUP_PAGES - 1):
            if cursor is None:
                break
            seen_cursors.add(cursor)
            found, cursor = read(dict(query, itemCursor=cursor, itemLimit=_ITEM_LIMIT), continued_page)
            if found:
                # An item page does not say whether the turn is still current and active.
                return read(dict(query, turnLimit=1, itemLimit=1), active_turn)
        raise HostAdapterError("shell_call_unconfirmed")


def intake(session, arguments, metadata, diagnostic, *, reader_factory=None):
    if arguments["event"] != EVENT:
        return {"ok": True}
    parent = metadata["threadId"]
    if arguments["session_id"] != parent:
        return {"ok": True}
    from .state_resolver import canonical_state_paths
    try:
        hinted_paths = canonical_state_paths(session.skill, repo=session.config.repo)
        path = _path(hinted_paths, parent, arguments["tool_use_id"])
    except (ValueError, files.HandoffError, HostAdapterError):
        return {"ok": True}
    if not path_lexically_exists(path):
        return {"ok": True}
    try:
        paths = session._location(enabling=True)
        if path != _path(paths, parent, arguments["tool_use_id"]):
            files.fail("project_unavailable")
        return _admit(session, paths, path, arguments, metadata, diagnostic, reader_factory)
    except (files.HandoffError, HostAdapterError, StatePathError, ValueError) as error:
        from .review_wait_runtime.failure_diagnostics import DiagnosticError
        code = error_code(error, fallback="worker_acceptance_unconfirmed")
        if isinstance(error, DiagnosticError) and error.reason == "database_busy":
            code = "database_busy"
        if code == "database_busy" and diagnostic is not None:
            diagnostic.capture(result={"reason": code})
        return {"ok": False, "status": code, "parent_may_end": False}


def _admit(session, paths, path, arguments, metadata, diagnostic, reader_factory):
    if not automatic_finalization_allowed(session.skill):
        return {"ok": True, "status": "automatic_finalization_disabled", "parent_may_end": False}
    _uuid(arguments["turn_id"])
    raw, stored = read_physical_file_bounded(path, root=paths.fixed_root, max_bytes=_LIMIT)
    offer = json.loads(raw)
    if type(offer) is not dict:
        files.fail("invalid_entry_offer")
    expected = _SELECTORS | {"resume_basis"} if offer.get("attempt_id") is None else _SELECTORS
    if (set(offer) != expected
            or type(offer["target_generation"]) is not int or not 1 <= offer["target_generation"] < 2**63
            or offer["attempt_id"] is not None and (not isinstance(offer["attempt_id"], str)
                or not VERIFICATION_RUNNER_ATTEMPT_ID_PATTERN.fullmatch(offer["attempt_id"]))
            or offer["attempt_id"] is None and (not isinstance(offer["resume_basis"], str)
                or not _RESUME_BASIS.fullmatch(offer["resume_basis"]))):
        files.fail("invalid_entry_offer")
    validate_task_id(offer["task_id"])
    config = session.config
    _require_configuration(config.repo)
    reader = (reader_factory or _EntryReader.from_environment)(metadata=metadata,
        server_path=config.server_path, codex_home=config.codex_home,
        confirmed_timezone=config.timezone, timezone_source="host_node_intl", timeout_seconds=10)
    if offer["attempt_id"] is None:
        attempt = path.stem.removeprefix("entry-")
        with review_resume.observe_intake(offer, attempt):
            review_resume.stage("parent_command")
            turn = reader.observe_command(config.repo, arguments["turn_id"], arguments["tool_use_id"])
            review_resume.require_unused_attempt(paths, attempt)
            return _resume(session, offer, metadata, reader, turn, arguments["tool_use_id"], diagnostic=diagnostic)
    turn = reader.observe_command(config.repo, arguments["turn_id"], arguments["tool_use_id"])
    decision = _delegation(session).handle(config, offer, metadata, diagnostic=diagnostic, observed_caller=turn)
    if all(decision.get(key) == value for key, value in offer.items()):
        if decision.get("parent_may_end") is True:
            try:
                unlink_validated_file(stored, root=paths.fixed_root)
            except (OSError, StatePathError, ValueError):
                pass  # The durable delegation journal, not this selector, owns replay.
        return decision
    return {**offer, "ok": False, "status": decision.get("error", "worker_acceptance_unconfirmed"),
            "parent_may_end": False}


def _delegation(session):
    from .delegated_verification import DelegatedVerification
    if session.verification_delegation is None:
        session.verification_delegation = DelegatedVerification(
            compatible=lambda: session._runtime().get("comparison") == "matching",
            launch_matches=session._launch_runtime_matches,
        )
    return session.verification_delegation


def _saved_turn(rounds, current, bound, packet_digest):
    """Use only the round that issued this exact saved original."""
    actor = bound.binding.session_id
    identity = bound.continuation.identity if bound.continuation is not None else None
    index = identity.continuation_sequence if identity else 0
    if index >= len(rounds) or index > current.continuation_sequence:
        files.fail("finalization_originals_unavailable")
    source = rounds[index]
    if (source.basis != current.basis or source.continuation_sequence != index
            or source.continuation_id != (identity.continuation_id if identity else None)
            or identity and (identity.preparation_id != current.preparation_id
                             or source.preparation_id != identity.preparation_id
                             or actor not in source.active_sessions)
            or packet_digest is not None and packet_digest != "sha256:" + source.packet_digest
            or source.originals and (actor, bound.binding.original_result_digest) not in source.originals):
        files.fail("finalization_reviewer_mismatch")
    for reviewer, turn_id, status in source.reviewer_observations:
        if reviewer == actor and status == "completed":
            return turn_id
    files.fail("finalization_originals_unavailable")


def _resume(session, offer, metadata, reader, turn, call, *, diagnostic=None):
    from .git_snapshot import GitSnapshotError
    from .review_answer_transport import CollectedItem, CollectedSubmission
    from .review_finalization import Finalizer
    from .review_handoff_preparation import (RecoveredAutomaticReview, RetainedAutomaticRegistration,
                                             recover_unissued_handoff)
    from .review_handoff_scope import require_ignored_report_paths
    from .review_packet import ReviewPacketError
    from .review_wait_runtime.delegated_verification_host import admitted_turn
    from .review_wait_runtime.review_wait_repository import RepositoryError
    from .session_identity import CallerIdentity
    from .sqlite_connection import ReadOnlyDatabaseBusy

    selected_turns = {}

    def authorize_unstarted_registration(record, submission):
        originals = {item.binding.session_id for item in submission.bindings}
        # Bindings cover every new receipt, including late and captured sources.
        # Already registered heads are separate retained_receipt_ids.
        selected = originals
        if not selected or (record.continuation_id is not None
                            and (not record.active_sessions or not set(record.active_sessions) <= selected)):
            files.fail("finalization_originals_unavailable")
        turns = {reviewer: saved_turn for reviewer, saved_turn, status in record.reviewer_observations
                 if status == "completed" and reviewer in selected}
        rounds = None
        for slot, bound in enumerate(submission.bindings):
            reviewer = bound.binding.session_id
            item = submission.items[slot] if type(submission) is CollectedSubmission else None
            if type(item) is CollectedItem:
                source_turn = item.metadata["source_identity"]["turn_id"]
            elif record.continuation_id is not None and reviewer not in record.active_sessions:
                if rounds is None:
                    rounds = finalizer.journal.read_rounds()
                source_turn = _saved_turn(rounds, record, bound, item.source_packet_digest if item else None)
            else:
                continue  # Selected save-based reviewers need this round's own observation.
            if reviewer in turns and turns[reviewer] != source_turn:
                files.fail("finalization_reviewer_mismatch")
            turns[reviewer] = source_turn
        if set(turns) != selected:
            files.fail("finalization_originals_unavailable")
        selected_turns.update((reviewer, _uuid(saved_turn)) for reviewer, saved_turn in turns.items())

    policy_digests = None

    def require_policy(*, retain=False):
        nonlocal policy_digests
        if retain:
            confirm, policy_digests = _observe_recovery_policy(session.config.repo, session.skill, policy_digests)
            confirm()
            return confirm
        _required_choices(session.skill)
        _require_configuration(session.config.repo)

    def require_runtime():
        if session._runtime().get("comparison") != "matching":
            files.fail("finalization_unavailable")

    def require_authority():
        require_open()
        require_runtime()
        require_policy()
        require_open()

    def require_open():
        if getattr(session, "closed", False) is True:
            files.fail("service_closed")

    def observe_permission():
        # Observe outside the writer. Only bounded local file and closure
        # checks may be repeated under a source or generation lease.
        require_open()
        require_runtime()
        confirm = require_policy(retain=True)

        def current():
            require_open()
            confirm()
            require_open()

        return current

    def require_collection():
        review_resume.stage("authority")
        require_open()
        require_policy()
        require_open()

    def check_command():
        review_resume.stage("authority")
        require_authority()
        review_resume.stage("parent_command")
        observed = reader.observe_command(session.config.repo, turn.turn_id, call)
        require_open()
        if admitted_turn(metadata, observed) != turn.turn_id:
            files.fail("caller_mismatch")
        # The parent read can outlive a policy or runtime change.
        review_resume.stage("authority")
        require_authority()

    def guard(retain=None):
        check_command()
        for reviewer, expected_turn in selected_turns.items():
            require_collection()
            review_resume.stage("reviewer")
            retain.begin(reviewer, expected_turn)
            # Admission may have changed while reserving the journal. No
            # child has been queried yet, so do not invent reviewer failure.
            try:
                require_collection()
            except Exception as error:
                review_resume.failed(error_code(error))
                retain.unfinished()
                raise
            review_resume.stage("reviewer")
            try:
                child = reader._read_status(reviewer)
                exact = child.child_id == reviewer and child.turn_id == expected_turn
                status, thread = child.status, child.thread_status
            except Exception as error:
                if isinstance(error, HostAdapterError) and error.identity_mismatch:
                    review_resume.failed("finalization_reviewer_mismatch")
                    retain((reviewer, expected_turn, "unknown"), mismatch=True)
                    files.fail("finalization_reviewer_mismatch")
                review_resume.failed("finalization_reviewer_unknown")
                retain((reviewer, expected_turn, "unknown"))
                files.fail("finalization_reviewer_unknown")
            if not exact:
                review_resume.failed("finalization_reviewer_mismatch")
                retain((reviewer, expected_turn, "unknown"), mismatch=True)
                files.fail("finalization_reviewer_mismatch")
            if status in ("failed", "interrupted"):
                review_resume.failed("finalization_reviewer_failed")
                retain((reviewer, expected_turn, status))
                files.fail("finalization_reviewer_unavailable")
            elif thread == "systemError" or status not in ("completed", "inProgress"):
                review_resume.failed("finalization_reviewer_unavailable")
                retain((reviewer, expected_turn, "unknown"))
                files.fail("finalization_reviewer_unavailable")
            # A fresh read can confirm the exact completed turn even after
            # Desktop has unloaded the chat. Never infer it from the journal.
            if status != "completed" or thread not in ("idle", "notLoaded"):
                review_resume.failed("finalization_reviewer_unavailable")
                retain.unfinished()  # No failure or completed evidence.
                files.fail("finalization_reviewer_unavailable")
            retain((reviewer, expected_turn, child.status))
        if selected_turns:
            check_command()
        review_resume.stage("task")

    admitted_turn(metadata, turn)
    guard()
    finalizer = Finalizer(session.config.repo, offer["task_id"], CallerIdentity(metadata["threadId"]),
                          generation=offer["target_generation"])
    if finalizer.journal is None:
        files.fail("finalization_not_prepared")
    # Check the exact turns before any resumed write. A prior collection
    # dispatch also requires the writer's locked proof of absent effects.
    with require_ignored_report_paths():
        try:
            handoff = recover_unissued_handoff(finalizer, offer["target_generation"], offer["resume_basis"],
                                               guard, require_runtime, require_policy)
            if handoff is not None and not isinstance(handoff, (RecoveredAutomaticReview, RetainedAutomaticRegistration)):
                return {**{key: offer[key] for key in _SELECTORS}, "ok": True, "status": "handoff_recovered",
                        "parent_may_end": False, "handoff": handoff}
            record = finalizer.journal.read_observation()
            automatic = (isinstance(handoff, RetainedAutomaticRegistration)
                         and record.registration == "dispatching" and bool(record.originals)
                         and automatic_registration_pending(finalizer, record, handoff.progress))
        except (ReviewPacketError, RepositoryError, ReadOnlyDatabaseBusy, GitSnapshotError, OSError) as error:
            files.fail(error_code(error, fallback="handoff_state_unavailable"))

        def execute():
            with require_ignored_report_paths(), review_resume.explicit_writes(finalizer, observe_permission):
                return finalizer.execute(guard=guard, resume_registered=True, expected_resume_basis=offer["resume_basis"],
                                         authorize_unstarted_registration=authorize_unstarted_registration)

        # A fenced recovered delegation can only report its previous outcome.
        # Keep unfinished downstream effects under the same guarded driver.
        recovered_tail = (isinstance(handoff, RecoveredAutomaticReview)
                          and record.registration == "succeeded" and record.completion != "succeeded")
        if (record.registration == "dispatching" or recovered_tail) and record.originals:
            paths = finalizer.resolution.paths
            if isinstance(handoff, RecoveredAutomaticReview) or automatic:
                from .review_finalization import resume_basis_digest
                if resume_basis_digest(record) != offer["resume_basis"]:
                    files.fail("review_continuation_conflict")
                attempt = _path(paths, metadata["threadId"], call).stem.removeprefix("entry-")
                status = session.resume_worker.start(session, finalizer, attempt, offer["resume_basis"], execute)
                if status != "resume_accepted":
                    review_resume.failed(status)
                return {**{key: offer[key] for key in _SELECTORS}, "ok": status == "resume_accepted",
                        "status": status, "resume_id": attempt, "parent_may_end": False}
        if isinstance(handoff, RecoveredAutomaticReview):
            return _delegation(session).resume_review(session.config, finalizer, handoff.original,
                handoff.preparation_id, offer["resume_basis"], metadata,
                require_authority=require_authority, diagnostic=diagnostic, observed_caller=turn)
        report = execute()
        review_resume.mark_missing_maintenance(report, finalizer)
    return {**{key: offer[key] for key in _SELECTORS}, "ok": report["ok"], "status": report["status"],
            "parent_may_end": False, "finalization": report}


def hook_output(result):
    if result == {"ok": True}:
        return {}
    accepted = result.get("ok") is True and result.get("parent_may_end") is True
    report = {"status": result.get("status") or result.get("error", "worker_acceptance_unconfirmed"),
              "parent_may_end": accepted}
    for key in (*sorted(_SELECTORS), "transport", "acknowledged_turn", "reason", "resume_id"):
        if key in result:
            report[key] = result[key]
    if result.get("preparation_id") is not None:
        report["preparation_id"] = result["preparation_id"]
    if report.get("reason") == files.RESERVED_DIRECTORY or report["status"] == files.RESERVED_DIRECTORY:
        report["next_action"] = files.RESERVED_DIRECTORY_ACTION
    from .prior_notice_admission import HISTORICAL_ADMISSION_ACTIONS, MANUAL_COMPLETION_ACTION
    reason = report.get("reason")
    if reason in HISTORICAL_ADMISSION_ACTIONS:
        report["next_action"] = HISTORICAL_ADMISSION_ACTIONS[reason] + " " + MANUAL_COMPLETION_ACTION
    if reason in {"reconciliation_required", "handoff_ignore_required"}:
        from .review_wait_runtime.delegated_verification_host import failure_action
        report["next_action"] = failure_action(reason)
    if report["status"] == "busy" and report.get("reason") == "database_busy" and "attempt_id" in report:
        report["next_action"] = "Re-present the same offer after the Task writer finishes."
    if "finalization" in result:
        report["finalization"] = result["finalization"]
    if report["status"] in ("resume_busy", "service_closed") or (
            report["status"] == "database_busy" and "resume_id" in result):
        report["next_action"] = ("No worker started for this call. Inspect the existing recovery or use "
                                 "finalize --check without a resume selector after active work stops. "
                                 "Do not replay unknown effects.")
    elif report["status"] in ("resume_start_unconfirmed", "resume_claim_unconfirmed"):
        report["next_action"] = ("Launch uncertain. Keep this turn active and check the original resume ID. "
                                 "If interrupted, inspect finalize --check without a selector. "
                                 "Do not replay unknown effects.")
    elif "resume_id" in result:
        report["next_action"] = ("Keep this parent turn active. Inspect finalize --check for this Task and generation "
                                 "with --resume-id. Do not replay unknown effects.")
    if "handoff" in result:
        report["handoff"] = result["handoff"]
    message = "Taskgov verification entry " + json.dumps(report, ensure_ascii=False, separators=(",", ":"))
    return {**({"continue": False, "stopReason": message} if accepted else {}),
            "systemMessage": message,
            "hookSpecificOutput": {"hookEventName": EVENT, "additionalContext": message}}
