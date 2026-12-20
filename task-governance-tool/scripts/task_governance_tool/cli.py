"""Command-line interface for task-governance-tool."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from task_governance_tool import cli_parser
from task_governance_tool.session_identity import CallerIdentity, capture_caller_identity
from task_governance_tool.cli_handoff import (
    handoff_empty_data,
    handle_handoff_command,
)
from task_governance_tool.cli_output import (
    EXIT_SUCCESS,
    CommandResult,
    emit_result,
    error_result,
    fit_bounded_json_identity,
    serialized_json_size,
)
from task_governance_tool.cli_parser import CommandLineError, EXIT_TOOL_ERROR, EXIT_USAGE
from task_governance_tool.cli_text import (
    registration_folders_text,
    task_add_text,
    task_list_text,
    task_next_text,
    task_current_text,
    task_context_text,
    task_effort_text,
    task_show_text,
    task_edit_text,
    task_completion_check_text,
    review_text,
    verification_receipt_text,
)
from task_governance_tool.compact import (
    COMPACT_CURRENT_MAX_BYTES,
    COMPACT_NEXT_MAX_BYTES,
    CompactProjectionError,
    build_compact_current_data,
    build_compact_next_data,
    compact_current_empty_data,
    compact_next_empty_data,
)
from task_governance_tool.completion import (
    COMPLETION_CHECK_MAX_BYTES,
    CompletionRequest,
)
from task_governance_tool.checkpoints import record_checkpoint
from task_governance_tool.effort import (
    EffortAdvisoryError,
    EffortProfile,
    METRIC_ORDER,
    WARNING_KEY,
    build_effort_advisory,
    load_effort_profile,
)
from task_governance_tool.handoffs import HandoffError
from task_governance_tool.maintenance import (
    EVIDENCE_WARNING_MESSAGES,
    MutationOutcome,
    VIEWER_WARNING_MESSAGES,
    run_post_commit_maintenance,
)
from task_governance_tool.storage import (
    DATABASE_BUSY_MESSAGE,
    DatabaseTarget,
    StorageError,
    begin_initialized_write,
    connect_initialized,
    connect_initialized_readonly,
    connect_initialized_task_readonly,
    count_tasks,
    is_sqlite_busy_or_locked,
    operational_sqlite_error,
    skill_root_from_script,
)
from task_governance_tool.project_scope import (
    PREFLIGHT_MESSAGES,
    PROJECT_STATE_MESSAGES,
    STRUCTURAL_CODES,
    TASK_WORK_ROOT,
    inspect_project_scope,
    task_folder_path,
)
from task_governance_tool.state_paths import StatePathError, ValidatedDirectory, inspect_physical_directory
from task_governance_tool.state_resolver import (
    consumer_error_code,
    resolve_project_state,
)
from task_governance_tool.selection import TaskNextResult, select_next_tasks
from task_governance_tool.reviews import (
    ReviewEvidenceError,
    add_review_finding,
    add_review_receipt,
    resolve_review_finding,
    resolve_review_findings,
)
from task_governance_tool.finding_resolutions import (
    FINDING_RESOLUTIONS_INPUT_LIMIT,
    decode_finding_resolutions,
)
from task_governance_tool.review_packet import (
    OVERSIZED_PACKET_MESSAGE,
    REVIEW_PACKET_MAX_BYTES,
    ReviewPacketError,
    format_review_packet_text,
    prepare_review_packet,
)
from task_governance_tool.review_results import (
    REVIEW_RESULTS_INPUT_LIMIT,
    ReviewResultInputError,
    add_review_results,
)
from task_governance_tool.task_show_projection import (
    ValidatedTaskRead,
    build_task_show_data,
    inspect_validated_task_read,
    retain_validated_task_read,
    show_task,
)
from task_governance_tool.tasks import (
    CURRENT_STATUSES,
    CurrentTaskResult,
    TaskRepositoryError,
    add_task,
    add_tasks,
    build_completion_request,
    edit_task,
    list_current_tasks,
    list_tasks,
    row_to_event,
    row_to_internal_task,
    validate_current_status_filter,
)
from task_governance_tool.stored_task_validation import fetch_validated_current_task_row
from task_governance_tool.task_values import (
    TaskValidationError,
    validate_task_id,
)
from task_governance_tool.task_registration import (
    TASK_REGISTRATION_FIELDS,
    TASK_REGISTRATION_INPUT_LIMIT,
    decode_task_registration,
)
from task_governance_tool.verification_receipts import (
    VerificationReceiptError,
    add_verification_receipt,
)
from task_governance_tool.verification_results import (
    VERIFICATION_RESULT_INPUT_LIMIT,
    decode_verification_result,
)
from task_governance_tool.verification_runner_selection import (
    select_current_verification_runner_basis,
)
RUNNER_PLAN_UNCONFIRMED_WARNING = {
    "code": "task_applied_runner_plan_unconfirmed",
    "message": (
        "Task update completed but Runner Plan disposition is unconfirmed; "
        "apply an explicit Plan action before relying on Runner execution"
    ),
}
RUNNER_PLAN_USAGE_ERROR_CODES = frozenset(
    {
        "invalid_argument",
        "invalid_option_combination",
        "privacy_rejected",
        "runner_plan_action_required",
        "runner_plan_entry_required",
    }
)

@dataclass(frozen=True)
class CommandContext:
    command: str
    repo: str
    repo_explicit: bool
    json_output: bool
    read_only: bool
    args: argparse.Namespace
    caller: CallerIdentity = field(default=CallerIdentity(None), repr=False)
    target_override: DatabaseTarget | None = None
    read_connection_override: sqlite3.Connection | None = field(
        default=None,
        repr=False,
        compare=False,
    )


def command_name(args: argparse.Namespace) -> str:
    if args.command == "backup" and args.backup_command:
        return f"backup.{args.backup_command}"
    if args.command == "task" and args.task_command:
        return f"task.{args.task_command}"
    if args.command == "handoff" and args.handoff_command:
        return f"handoff.{args.handoff_command}"
    if args.command == "review" and args.review_entity:
        if args.review_entity == "prepare":
            return "review.prepare"
        if args.review_action:
            return f"review.{args.review_entity}.{args.review_action}"
    if args.command == "verification" and args.verification_entity:
        if args.verification_action:
            return (
                f"verification.{args.verification_entity}."
                f"{args.verification_action}"
            )
    if args.command:
        return args.command
    return "help"


def make_context(
    args: argparse.Namespace,
    *,
    target_override: DatabaseTarget | None = None,
) -> CommandContext:
    return CommandContext(
        command=command_name(args),
        repo=getattr(args, "repo", "."),
        repo_explicit=hasattr(args, "repo"),
        json_output=bool(getattr(args, "json", False)),
        read_only=bool(getattr(args, "read_only", False)),
        args=args,
        caller=capture_caller_identity(),
        target_override=target_override,
    )


def resolve_context_target(context: CommandContext) -> DatabaseTarget:
    if context.target_override is not None:
        return context.target_override
    raise StorageError(
        "internal_error",
        "database target basis is unavailable",
    )


def uses_operation_local_admission(context: CommandContext) -> bool:
    return (
        context.command.startswith("task.")
        or context.command.startswith("review.")
        or context.command == "verification.receipt.add"
        or context.command in {"handoff.record", "handoff.list", "handoff.show", "handoff.withdraw"}
    )


def context_read_connection(
    context: CommandContext,
    target: DatabaseTarget,
) -> Any:
    if context.read_connection_override is not None:
        return nullcontext(context.read_connection_override)
    return closing(connect_initialized_readonly(target, operation_local=uses_operation_local_admission(context)))


def state_resolution_failure_result(
    context: CommandContext,
    *,
    code: str,
    message: str,
    project_id: str | None,
) -> CommandResult:
    command = context.command
    if command == "task.add" and getattr(context.args, "from_stdin", False):
        data: dict[str, Any] = {"tasks": []}
    elif command == "task.list":
        data: dict[str, Any] = {"tasks": [], "count": 0, "limit": 0}
    elif command == "task.next":
        data = (
            compact_next_empty_data()
            if bool(getattr(context.args, "compact", False))
            else task_next_empty_data()
        )
    elif command == "task.current":
        data = task_current_result_data(context)
    elif command == "task.context":
        data = task_context_empty_data()
    elif command == "task.effort":
        data = task_effort_empty_data()
    elif command == "task.show":
        data = task_show_empty_data()
    elif command == "task.checkpoint":
        data = task_checkpoint_empty_data()
    elif command == "task.edit":
        data = task_edit_empty_data()
    elif command == "task.complete":
        data = (
            task_completion_check_empty_data(
                None
            )
            if bool(getattr(context.args, "check", False))
            else task_edit_empty_data()
        )
    elif command.startswith("handoff."):
        data = handoff_empty_data(command)
    elif command.startswith("review."):
        data = review_empty_data(command, from_stdin=bool(getattr(context.args, "from_stdin", False)))
    elif command == "verification.receipt.add":
        data = verification_receipt_empty_data()
    else:
        data = {}
    return CommandResult(
        ok=False,
        command=command,
        project_id=project_id,
        data=data,
        errors=[{"code": code, "message": message}],
        exit_code=EXIT_TOOL_ERROR,
    )


def handle_command(context: CommandContext) -> CommandResult:
    if context.target_override is None and context.command in {"task.show", "task.context"}:
        from task_governance_tool.sqlite_admission import retained_task_read
        with retained_task_read():
            return _handle_command(context)
    return _handle_command(context)


def _handle_command(context: CommandContext) -> CommandResult:
    if context.command == "backup.protect":
        from task_governance_tool.protection import run_protection
        return run_protection(context, cli_script_path())
    if context.command == "setup":
        return handle_setup(context)
    if context.command == "doctor":
        return handle_doctor(context)

    if context.target_override is None:
        scope_inspection = inspect_project_scope(
            repo=context.repo,
            repo_explicit=context.repo_explicit,
            script_path=cli_script_path(),
            include_runtime=False,
            include_package=False,
            include_ignore=False,
        )
        scope_issue = scope_inspection.first_issue(allowed_codes=STRUCTURAL_CODES)
        if scope_issue is not None:
            return state_resolution_failure_result(
                context,
                code=scope_issue.code,
                message=scope_issue.message,
                project_id=None,
            )
        scope = scope_inspection.scope
        if scope is None:
            return state_resolution_failure_result(
                context,
                code="unsupported_install_layout",
                message=PREFLIGHT_MESSAGES["unsupported_install_layout"],
                project_id=None,
            )
        completion_review_task = None
        if context.command == "task.complete" or (
            context.command == "task.edit" and str(getattr(context.args, "status", "")).strip() == "done"
        ):
            try:
                completion_review_task = validate_task_id(getattr(context.args, "task_id", ""))
            except TaskValidationError as exc:
                return state_resolution_failure_result(context, code=exc.code, message=exc.message, project_id=None)
        resolution = resolve_project_state(
            skill_root=scope.skill_root,
            repo=scope.canonical_repo,
            review_task_id=completion_review_task,
            operation_local=uses_operation_local_admission(context),
            retain_read_connection=(
                context.command
                in {
                    "task.list",
                    "task.next",
                    "task.current",
                    "task.context",
                    "task.effort",
                    "task.show",
                    "handoff.list",
                    "handoff.show",
                    "review.prepare",
                }
                or (
                    context.command == "task.complete"
                    and bool(getattr(context.args, "check", False))
                )
            ),
        )
        error_code = consumer_error_code(resolution)
        if error_code is not None or resolution.target is None:
            if resolution.read_connection is not None:
                resolution.read_connection.close()
            code = error_code or "project_state_unreadable"
            message = (
                "project state is not set up; run setup first"
                if code == "db_not_initialized"
                else PROJECT_STATE_MESSAGES.get(
                    code,
                    "project state could not be read safely",
                )
            )
            return state_resolution_failure_result(
                context,
                code=code,
                message=message,
                project_id=resolution.project_id,
            )
        context = replace(
            context,
            target_override=resolution.target,
            read_connection_override=resolution.read_connection,
        )
    from task_governance_tool.debug_log import allow_output, span
    allow_output()
    try:
        with span(dispatch_stateful_command, context=context):
            result = dispatch_stateful_command(context)
    finally:
        if context.read_connection_override is not None:
            context.read_connection_override.close()
    return replace(result, maintenance_target=context.target_override)


def dispatch_stateful_command(context: CommandContext) -> CommandResult:
    if context.command == "task.add":
        return handle_task_add(context)
    elif context.command == "task.list":
        return handle_task_list(context)
    elif context.command == "task.next":
        return handle_task_next(context)
    elif context.command == "task.current":
        return handle_task_current(context)
    elif context.command == "task.context":
        return handle_task_context(context)
    elif context.command == "task.effort":
        return handle_task_effort(context)
    elif context.command == "task.show":
        return handle_task_show(context)
    elif context.command == "task.checkpoint":
        return handle_task_checkpoint(context)
    elif context.command == "task.edit":
        return handle_task_edit(context)
    elif context.command == "task.complete":
        return handle_task_complete(context)
    elif context.command.startswith("handoff."):
        return handle_handoff_command(context)
    elif context.command == "review.prepare":
        return handle_review_prepare(context)
    elif context.command.startswith("review."):
        return handle_review_command(context)
    elif context.command == "verification.receipt.add":
        return handle_verification_receipt_add(context)
    return error_result(
        context.command,
        "internal_error",
        f"{context.command}: handler not implemented yet",
        EXIT_TOOL_ERROR,
    )


_CLI_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "taskgov.py"


def set_cli_script_path(script_path: str | Path) -> None:
    global _CLI_SCRIPT_PATH
    script = Path(script_path).expanduser()
    if not script.is_absolute():
        script = Path.cwd() / script
    _CLI_SCRIPT_PATH = script.absolute()


def cli_script_path() -> Path:
    return _CLI_SCRIPT_PATH


def handle_setup(context: CommandContext, *, runner_candidate=False) -> CommandResult:
    from task_governance_tool.setup import run_setup
    from task_governance_tool.setup_feature_config import FEATURES, CANDIDATE_FEATURES

    service_result = run_setup(
        repo=context.repo,
        repo_explicit=context.repo_explicit,
        script_path=cli_script_path(),
        read_only=context.read_only,
        backup_interval_minutes=getattr(
            context.args,
            "backup_interval_minutes",
            None,
        ),
        backup_generations=getattr(
            context.args,
            "backup_generations",
            None,
        ),
        confirmation_token=getattr(
            context.args,
            "confirm_relocation",
            None,
        ),
        feature_selections={name: value == "on" for name in (CANDIDATE_FEATURES if runner_candidate else FEATURES)
            if (value := getattr(context.args, name, None)) is not None},
        **({"runner_candidate": True} if runner_candidate else {}),
    )
    return CommandResult(
        ok=service_result.ok,
        command=context.command,
        project_id=service_result.project_id,
        data=service_result.data,
        errors=(
            [
                {
                    "code": service_result.error_code,
                    "message": service_result.error_message,
                }
            ]
            if service_result.error_code is not None
            and service_result.error_message is not None
            else []
        ),
        text=service_result.text,
        exit_code=(
            EXIT_SUCCESS if service_result.ok else EXIT_TOOL_ERROR
        ),
    )


def handle_doctor(context: CommandContext) -> CommandResult:
    from task_governance_tool.doctor import run_doctor

    service_result = run_doctor(
        repo=context.repo,
        repo_explicit=context.repo_explicit,
        script_path=cli_script_path(),
    )
    return CommandResult(
        ok=service_result.ok,
        command=context.command,
        project_id=service_result.project_id,
        data=service_result.data,
        warnings=service_result.warnings,
        errors=service_result.errors,
        text=service_result.text,
        exit_code=(
            EXIT_SUCCESS if service_result.ok else EXIT_TOOL_ERROR
        ),
    )


def task_add_input(args: argparse.Namespace) -> dict[str, Any]:
    task_input = {
        "title": getattr(args, "title", ""),
        "description": getattr(args, "description", ""),
        "kind": getattr(args, "kind", "optional"),
        "lane": getattr(args, "lane", ""),
        "lane_order": getattr(args, "lane_order", None),
        "priority": getattr(args, "priority", "normal"),
        "status": getattr(args, "status", "ready"),
        "blocked_reason": getattr(args, "blocked_reason", ""),
        "review_tier": getattr(args, "review_tier", 1),
        "verification": getattr(args, "verification", ""),
        "tags": getattr(args, "tags", ""),
    }
    for field in (
        "verification_not_required_reason",
        "contract_scope",
        "contract_acceptance",
        "contract_constraints",
        "contract_authority_ref",
        "contract_change_reason",
    ):
        if hasattr(args, field):
            task_input[field] = getattr(args, field)
    return task_input


def validation_failure_result(
    context: CommandContext,
    *,
    project_id: str | None,
    exc: TaskValidationError | TaskRepositoryError,
) -> CommandResult:
    exit_code = EXIT_TOOL_ERROR if exc.code == "internal_error" else EXIT_USAGE
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data={"tasks": []} if context.command == "task.add" and getattr(context.args, "from_stdin", False) else {},
        errors=[{"code": exc.code, "message": exc.message}],
        exit_code=exit_code,
    )


def registration_context_projection(entry: dict[str, Any], selected: dict[str, Any] | None) -> dict[str, Any]:
    """Reference only exact validated registration fields in this response's read."""
    if selected is None:
        return entry

    def matches(original: dict[str, Any], observed: dict[str, Any]) -> bool:
        if not all(key in observed for key in original):
            return False
        # JSON equality preserves scalar types, including nested ownership flags.
        return json.dumps(original, sort_keys=True) == json.dumps(
            {key: observed[key] for key in original}, sort_keys=True,
        )

    result = dict(entry)
    task = entry["task"]
    if matches(task, selected["task"]):
        result["task"] = {"task_id": task["task_id"],
                          "task_ref": "/data/context_preparation/context/selected/task"}
    event = entry["event"]
    matching_events = [index for index, observed in enumerate(selected["events"])
                       if matches(event, observed)]
    if len(matching_events) == 1:
        result["event"] = {"task_event_id": event["task_event_id"],
                           "event_ref": f"/data/context_preparation/context/selected/events/{matching_events[0]}"}
    return result


def prepare_registered_folders(project: ValidatedDirectory | None, task_ids: tuple[str, ...]) -> dict:
    """Only the committed set may use the pre-existing work root."""
    if project is not None:
        try:
            from task_governance_tool.task_work_folders import prepare_task_folders
            return prepare_task_folders(project, task_ids, read_only=False, prepare_root=False)
        except Exception:
            # Never disguise a successful registration as a failed write.
            pass
    return dict(status="incomplete", root=TASK_WORK_ROOT, root_status="not_checked",
                error="folder_unavailable", tasks=[
                    dict(task_id=key, path=task_folder_path(key), status="not_checked") for key in task_ids
                ])


def handle_task_add(context: CommandContext, *, runner_candidate=False) -> CommandResult:
    target = resolve_context_target(context)
    if context.read_only:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            errors=[
                {
                    "code": "invalid_argument",
                    "message": "task add cannot run with --read-only because it writes the database",
                }
            ],
            exit_code=EXIT_USAGE,
        )

    batch = bool(getattr(context.args, "from_stdin", False))
    effort_profile = load_effort_profile(skill_root_from_script(cli_script_path()))
    try:
        if batch:
            try:
                raw = sys.stdin.buffer.read(TASK_REGISTRATION_INPUT_LIMIT + 1)
            except (AttributeError, OSError, ValueError) as exc:
                raise TaskValidationError("invalid_argument", "could not read structured Task registration") from exc
            task_inputs = decode_task_registration(raw)
        else:
            task_input = task_add_input(context.args)
        # Retain only the identity across the writer. Recheck it before folder work.
        try:
            project = inspect_physical_directory(target.project.canonical_repo)
        except StatePathError:
            project = None
        with closing(connect_initialized(target, operation_local=True)) as connection:
            with connection:
                if batch:
                    results = add_tasks(connection, target.project, task_inputs=task_inputs,
                                        runner_candidate=runner_candidate,
                                        effort_profile=effort_profile, database_target=target, caller=context.caller)
                else:
                    result = add_task(
                        connection,
                        target.project,
                        effort_profile=effort_profile,
                        database_target=target,
                        caller=context.caller,
                        **task_input,
                    )
    except TaskValidationError as exc:
        return validation_failure_result(
            context,
            project_id=target.project.project_id,
            exc=exc,
        )
    except TaskRepositoryError as exc:
        return validation_failure_result(
            context,
            project_id=target.project.project_id,
            exc=exc,
        )
    except StorageError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data={"tasks": []} if batch else {},
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(
            exc,
            fallback_message="could not add task",
        )
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data={"tasks": []} if batch else {},
            errors=[{"code": mapped.code, "message": mapped.message}],
            exit_code=EXIT_TOOL_ERROR,
        )

    if batch:
        entries = []
        for index, item in enumerate(results):
            entry = {"input_index": index, "task": item.task, "event": item.event}
            if item.contract_write is not None:
                entry["contract_write"] = item.contract_write
            entries.append(entry)
        data = {"tasks": entries}
    else:
        data = {"task": result.task, "event": result.event}
        if result.contract_write is not None:
            data["contract_write"] = result.contract_write
    # Registration is committed and its writer is closed. Preparation failure
    # must not turn a durable registration into an apparent failed write.
    original_entries = entries if batch else [data]
    folders = prepare_registered_folders(project, tuple(entry["task"]["task_id"] for entry in original_entries))
    prepared = prepare_registered_task_context(context, target)
    data["context_preparation"] = {
        "status": "ready" if prepared.ok else "failed",
        "context": prepared.data if prepared.ok else None,
        "errors": prepared.errors,
    }
    selected = prepared.data["selected"] if prepared.ok else None
    projected = [registration_context_projection(entry, selected) for entry in original_entries]
    text = "\n".join((f"Input {entry['input_index']}:\n" if batch else "") + task_add_text(
        entry["task"], entry["event"], entry.get("contract_write"),
        task_in_context="task_ref" in projection["task"],
    ) for entry, projection in zip(original_entries, projected))
    if batch:
        data["tasks"] = projected
    else:
        data = projected[0]
    data["task_folders"] = folders
    text += "\n" + registration_folders_text(folders)
    text += "\nContext preparation: " + ("ready\n" + prepared.text if prepared.ok else
        "failed; registration committed. Retry task context, not task add.\n" +
        "\n".join(f"{error['code']}: {error['message']}" for error in prepared.errors))
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=data,
        text=text,
        warnings=prepared.warnings if prepared.ok else [],
        exit_code=EXIT_SUCCESS,
        mutation_outcome=MutationOutcome(
            state_changed=True,
            viewer_relevant=True,
        ),
    )


def prepare_registered_task_context(
    context: CommandContext, target: DatabaseTarget,
) -> CommandResult:
    try:
        # Preserve ordinary structural admission before reusing the fixed context
        # composition, including its existing live Runner read-release path.
        with closing(connect_initialized_readonly(target, operation_local=True)) as connection:
            return handle_task_context(replace(
                context, command="task.context", args=argparse.Namespace(),
                read_only=True, read_connection_override=connection,
            ), selected_task_ref="/data/context_preparation/context/selected/task")
    except StorageError as exc:
        errors = [{"code": exc.code, "message": exc.message}]
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(exc, fallback_message="could not prepare task context")
        errors = [{"code": mapped.code, "message": mapped.message}]
    except Exception:
        errors = [{"code": "internal_error", "message": "could not prepare task context"}]
    return CommandResult(
        ok=False, command="task.context", project_id=target.project.project_id,
        data=task_context_empty_data(), errors=errors, exit_code=EXIT_TOOL_ERROR,
    )


def task_list_input(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "status": getattr(args, "status", None),
        "kind": getattr(args, "kind", None),
        "lane": getattr(args, "lane", None),
        "priority": getattr(args, "priority", None),
        "tag": getattr(args, "tag", None),
        "limit": getattr(args, "limit", None),
        "include_done": bool(getattr(args, "include_done", False)),
    }


def handle_task_list(context: CommandContext) -> CommandResult:
    target = resolve_context_target(context)
    try:
        with context_read_connection(context, target) as connection:
            result = list_tasks(connection, target.project, caller=context.caller, **task_list_input(context.args))
    except TaskValidationError as exc:
        return validation_failure_result(
            context,
            project_id=target.project.project_id,
            exc=exc,
        )
    except StorageError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data={"tasks": [], "count": 0, "limit": 0},
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        code = "database_busy" if _is_transient_sqlite_lock(exc) else "internal_error"
        message = (
            DATABASE_BUSY_MESSAGE
            if code == "database_busy"
            else "could not list tasks"
        )
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data={"tasks": [], "count": 0, "limit": 0},
            errors=[{"code": code, "message": message}],
            exit_code=EXIT_TOOL_ERROR,
        )

    data = {"tasks": result.tasks, "count": result.count, "limit": result.limit}
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=data,
        text=task_list_text(result.tasks, result.count, result.limit),
        exit_code=EXIT_SUCCESS,
    )


def task_next_input(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "kind": getattr(args, "kind", None),
        "lane": getattr(args, "lane", None),
        "priority": getattr(args, "priority", None),
        "limit": getattr(args, "limit", None),
    }


def task_next_empty_data() -> dict[str, Any]:
    return {"tasks": [], "count": 0, "limit": 0, "selection_rules": {}}


def task_next_failure_result(
    context: CommandContext,
    *,
    project_id: str | None,
    code: str,
    message: str,
    exit_code: int,
) -> CommandResult:
    data = (
        compact_next_empty_data()
        if bool(getattr(context.args, "compact", False))
        else task_next_empty_data()
    )
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data=data,
        errors=[{"code": code, "message": message}],
        exit_code=exit_code,
    )


def handle_task_next(context: CommandContext) -> CommandResult:
    read = _read_task_next(context)
    if isinstance(read, CommandResult):
        return read
    return _task_next_result(context, *read)


def _read_task_next(
    context: CommandContext,
) -> tuple[TaskNextResult, int] | CommandResult:
    """Read the validated bounded batch before any display omission."""
    target = resolve_context_target(context)
    try:
        with context_read_connection(context, target) as connection:
            result = select_next_tasks(connection, target.project, caller=context.caller, **task_next_input(context.args))
            paused_count = count_tasks(
                connection,
                target.project.project_id,
            )["paused"]
    except TaskValidationError as exc:
        return task_next_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_USAGE,
        )
    except StorageError as exc:
        return task_next_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        code = "database_busy" if _is_transient_sqlite_lock(exc) else "internal_error"
        return task_next_failure_result(
            context,
            project_id=target.project.project_id,
            code=code,
            message=(
                DATABASE_BUSY_MESSAGE
                if code == "database_busy"
                else "could not select next tasks"
            ),
            exit_code=EXIT_TOOL_ERROR,
        )

    return result, int(paused_count)


def _task_next_result(
    context: CommandContext,
    result: TaskNextResult,
    paused_count: int,
) -> CommandResult:
    target = resolve_context_target(context)
    data = {
        "tasks": result.tasks,
        "count": result.count,
        "limit": result.limit,
        "selection_rules": result.selection_rules,
    }
    warnings = []
    if paused_count > 0:
        paused_summary = (
            "1 paused task exists"
            if paused_count == 1
            else f"{paused_count} paused tasks exist"
        )
        warnings.append(
            {
                "code": "paused_tasks_present",
                "message": (
                    f"{paused_summary}; "
                    "run taskgov task current --status paused"
                ),
            }
        )
    command_result = CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=data,
        warnings=warnings,
        text=task_next_text(result.tasks, result.count, result.limit, warnings),
        exit_code=EXIT_SUCCESS,
    )
    if bool(getattr(context.args, "compact", False)):
        command_result = fit_bounded_json_identity(
            command_result,
            compact_next_empty_data(
                limit=result.limit,
                total_matching=result.total_matching,
                truncated=bool(result.tasks),
            ),
            max_bytes=COMPACT_NEXT_MAX_BYTES,
        )
        try:
            compact_data = build_compact_next_data(
                result.tasks,
                total_matching=result.total_matching,
                limit=result.limit,
                serialized_size=lambda candidate: serialized_json_size(
                    command_result,
                    candidate,
                ),
            )
        except CompactProjectionError:
            return task_next_failure_result(
                context,
                project_id=target.project.project_id,
                code="internal_error",
                message="could not build compact next-task output",
                exit_code=EXIT_TOOL_ERROR,
            )
        command_result = replace(command_result, data=compact_data)
    return command_result


def task_current_empty_data(
    statuses: Sequence[str] = CURRENT_STATUSES,
) -> dict[str, Any]:
    return {
        "tasks": [],
        "count": 0,
        "limit": 0,
        "statuses": list(statuses),
    }


def task_current_result_data(
    context: CommandContext,
    statuses: Sequence[str] = CURRENT_STATUSES,
) -> dict[str, Any]:
    if bool(getattr(context.args, "compact", False)):
        return compact_current_empty_data(statuses)
    return task_current_empty_data(statuses)


def handle_task_current(context: CommandContext) -> CommandResult:
    read = _read_task_current(context)
    if isinstance(read, CommandResult):
        return read
    return _task_current_result(context, read)


def _read_task_current(
    context: CommandContext,
) -> CurrentTaskResult | CommandResult:
    """Read the validated bounded batch before any display omission."""
    target = resolve_context_target(context)
    try:
        status_filter = validate_current_status_filter(
            getattr(context.args, "status", None)
        )
    except TaskValidationError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_current_result_data(context),
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=EXIT_USAGE,
        )
    effective_statuses = (
        CURRENT_STATUSES if status_filter is None else (status_filter,)
    )
    try:
        with context_read_connection(context, target) as connection:
            result = list_current_tasks(
                connection,
                target.project,
                limit=getattr(context.args, "limit", None),
                status=status_filter,
                caller=context.caller,
                for_context=bool(getattr(context.args, "for_context", False)),
            )
    except TaskValidationError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_current_result_data(context, effective_statuses),
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=EXIT_USAGE,
        )
    except TaskRepositoryError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_current_result_data(context, effective_statuses),
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=(
                EXIT_TOOL_ERROR if exc.code == "internal_error" else EXIT_USAGE
            ),
        )
    except StorageError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_current_result_data(context, effective_statuses),
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        code = "database_busy" if _is_transient_sqlite_lock(exc) else "internal_error"
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_current_result_data(context, effective_statuses),
            errors=[
                {
                    "code": code,
                    "message": (
                        DATABASE_BUSY_MESSAGE
                        if code == "database_busy"
                        else "could not list current tasks"
                    ),
                }
            ],
            exit_code=EXIT_TOOL_ERROR,
        )
    return result


def _task_current_result(
    context: CommandContext,
    result: CurrentTaskResult,
) -> CommandResult:
    target = resolve_context_target(context)
    data = {
        "tasks": result.tasks,
        "count": result.count,
        "limit": result.limit,
        "statuses": list(result.statuses),
    }
    command_result = CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=data,
        text=task_current_text(result.tasks, result.count, result.limit),
        exit_code=EXIT_SUCCESS,
    )
    if bool(getattr(context.args, "compact", False)):
        command_result = fit_bounded_json_identity(
            command_result,
            compact_current_empty_data(
                result.statuses,
                limit=result.limit,
                total_matching=result.total_matching,
                truncated=bool(result.tasks),
            ),
            max_bytes=COMPACT_CURRENT_MAX_BYTES,
        )
        try:
            compact_data = build_compact_current_data(
                result.tasks,
                total_matching=result.total_matching,
                limit=result.limit,
                statuses=result.statuses,
                serialized_size=lambda candidate: serialized_json_size(
                    command_result,
                    candidate,
                ),
            )
        except CompactProjectionError:
            return CommandResult(
                ok=False,
                command=context.command,
                project_id=target.project.project_id,
                data=compact_current_empty_data(result.statuses),
                errors=[
                    {
                        "code": "internal_error",
                        "message": "could not build compact current-task output",
                    }
                ],
                exit_code=EXIT_TOOL_ERROR,
            )
        command_result = replace(command_result, data=compact_data)
    return command_result


def task_effort_empty_data(task_id: str | None = None) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "enabled": False,
        "profile": {"id": None, "version": None, "hash": None},
        "measurements": {key: None for key in METRIC_ORDER},
        "thresholds": {},
        "exceeded": [],
        "basis": {
            "status": "not_captured",
            "revision": None,
            "clean": None,
            "captured_at": None,
            "activity_generation": None,
        },
        "observation": {
            "revision": None,
            "clean": None,
            "observed_at": None,
        },
        "coverage": {key: "unavailable" for key in METRIC_ORDER},
        "attribution": "unknown",
        "unknown_reasons": [],
        "warning_key": WARNING_KEY,
        "suggested_action": "continue",
    }


def handle_task_effort(context: CommandContext) -> CommandResult:
    target = resolve_context_target(context)
    raw_task_id = getattr(context.args, "task_id", "")
    try:
        task_id = validate_task_id(raw_task_id)
        profile = load_effort_profile(skill_root_from_script(cli_script_path()))
        with context_read_connection(context, target) as connection:
            result = build_effort_advisory(
                connection,
                target.project,
                task_id,
                profile,
                database_target=target,
            )
    except TaskValidationError as exc:
        return validation_failure_result(
            context,
            project_id=target.project.project_id,
            exc=exc,
        )
    except EffortAdvisoryError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_effort_empty_data(task_id),
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=EXIT_USAGE if exc.code == "not_found" else EXIT_TOOL_ERROR,
        )
    except StorageError as exc:
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_effort_empty_data(raw_task_id),
            errors=[{"code": exc.code, "message": exc.message}],
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        code = "database_busy" if _is_transient_sqlite_lock(exc) else "internal_error"
        return CommandResult(
            ok=False,
            command=context.command,
            project_id=target.project.project_id,
            data=task_effort_empty_data(raw_task_id),
            errors=[
                {
                    "code": code,
                    "message": (
                        DATABASE_BUSY_MESSAGE
                        if code == "database_busy"
                        else "could not inspect task effort"
                    ),
                }
            ],
            exit_code=EXIT_TOOL_ERROR,
        )

    return CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=result.data,
        warnings=result.warnings,
        text=task_effort_text(result.data),
        exit_code=EXIT_SUCCESS,
    )


def task_show_empty_data() -> dict[str, Any]:
    return {
        "task": None,
        "events": [],
        "suggested_next_action": "",
        "review_evidence": None,
        "verification_evidence": None,
        "handoff_summary": None,
        "contract": None,
        "latest_checkpoint": None,
        "completion_history": None,
    }


def task_show_failure_result(
    context: CommandContext,
    *,
    project_id: str,
    code: str,
    message: str,
    exit_code: int,
) -> CommandResult:
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data=task_show_empty_data(),
        errors=[{"code": code, "message": message}],
        exit_code=exit_code,
    )


def handle_task_show(context: CommandContext, *, current_checkpoint: tuple[sqlite3.Connection, str, dict[str, Any] | None] | None = None, selected_task_read: ValidatedTaskRead | None = None) -> CommandResult:
    return read_task_detail(context, current_checkpoint=current_checkpoint,
        selected_task_read=selected_task_read, public_display=True)


def read_task_detail(context: CommandContext, *, current_checkpoint: tuple[sqlite3.Connection, str, dict[str, Any] | None] | None = None, selected_task_read: ValidatedTaskRead | None = None, public_display: bool = False, runner_selector=None, open_initial=None, runner_candidate=False) -> CommandResult:
    """Shared validated detail; internal finalization does not consume usage/display."""
    from task_governance_tool import review_answer_audit
    from task_governance_tool.review_wait_runtime.review_wait_repository import review_read
    target = resolve_context_target(context)
    audit = bool(getattr(context.args, "audit", False))
    if public_display and audit:
        from task_governance_tool.usage_evidence_service import read_task_usage
    try:
        collection_selectors = review_answer_audit.selection(context.args)
        task_id = validate_task_id(getattr(context.args, "task_id", ""))
        initial = context.read_connection_override
        if initial is None:
            initial = (open_initial or connect_initialized_task_readonly)(target)
        with review_read(initial) as connection:
            if selected_task_read is not None:
                observed_row = inspect_validated_task_read(
                    selected_task_read, connection, target.project.project_id, task_id,
                )
                observed_read = selected_task_read
            else:
                observed_row = fetch_validated_current_task_row(
                    connection, project_id=target.project.project_id, task_id=task_id,
                )
                observed_read = (
                    retain_validated_task_read(connection, observed_row)
                    if observed_row is not None and connection.in_transaction else None
                )
            if observed_row is None:
                raise TaskRepositoryError("not_found", "task was not found")
            observed_task = row_to_internal_task(observed_row)
            if runner_candidate:
                from .runner_procedure_edit import describe
                procedure = describe(connection, observed_task)
            runner_selection_required = (
                str(observed_task.get("status", "")) != "done"
                and observed_task.get(
                    "review_target_runner_basis_version", 0
                )
                == 2
            )
            if not runner_selection_required:
                result = show_task(
                    connection,
                    target.project,
                    task_id,
                    include_current_context=not audit,
                    caller=context.caller,
                    validated_task_read=observed_read,
                    checkpoint_read=((current_checkpoint[2],) if selected_task_read is not None
                        and current_checkpoint is not None
                        and current_checkpoint[0] is connection and connection.in_transaction
                        and current_checkpoint[1] == task_id else None),
                )
                if public_display and audit:
                    usage = read_task_usage(target, connection, task_id, audit=audit)
                collection_registration = review_answer_audit.read(connection, target.project.project_id,
                    task_id, collection_selectors)

        if runner_selection_required:
            runner_selection = (runner_selector or select_current_verification_runner_basis)(
                target,
                task=observed_task,
            )
            with review_read(connect_initialized_task_readonly(target)) as connection:
                current_row = fetch_validated_current_task_row(
                    connection, project_id=target.project.project_id, task_id=task_id,
                )
                current_task = row_to_internal_task(current_row) if current_row is not None else None
                if runner_candidate and current_task is not None:
                    procedure = describe(connection, current_task)
                current_read = (
                    retain_validated_task_read(connection, current_row)
                    if current_row is not None and connection.in_transaction else None
                )
                result = show_task(
                    connection,
                    target.project,
                    task_id,
                    runner_selection=(
                        runner_selection if current_task == observed_task else None
                    ),
                    include_current_context=not audit,
                    caller=context.caller,
                    validated_task_read=current_read,
                )
                if public_display and audit:
                    usage = read_task_usage(target, connection, task_id, audit=audit)
                collection_registration = review_answer_audit.read(connection, target.project.project_id,
                    task_id, collection_selectors)
    except TaskValidationError as exc:
        return task_show_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_TOOL_ERROR if exc.code == "internal_error" else EXIT_USAGE
            ),
        )
    except TaskRepositoryError as exc:
        if exc.code != "not_found":
            return task_show_failure_result(
                context,
                project_id=target.project.project_id,
                code=exc.code,
                message=exc.message,
                exit_code=(
                    EXIT_TOOL_ERROR
                    if exc.code == "internal_error"
                    else EXIT_USAGE
                ),
            )
        return task_show_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_USAGE,
        )
    except VerificationReceiptError as exc:
        return task_show_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except HandoffError:
        return task_show_failure_result(
            context,
            project_id=target.project.project_id,
            code="internal_error",
            message="could not show task",
            exit_code=EXIT_TOOL_ERROR,
        )
    except StorageError as exc:
        return task_show_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        code = "database_busy" if _is_transient_sqlite_lock(exc) else "internal_error"
        return task_show_failure_result(
            context,
            project_id=target.project.project_id,
            code=code,
            message=(
                DATABASE_BUSY_MESSAGE
                if code == "database_busy"
                else "could not show task"
            ),
            exit_code=EXIT_TOOL_ERROR,
        )

    data = build_task_show_data(result, audit=audit)
    if runner_candidate:
        data["runner_procedure"] = procedure
    if collection_selectors is not None:
        data["collection_registration"] = collection_registration
    if not public_display:
        return CommandResult(ok=True, command=context.command,
            project_id=target.project.project_id, data=data, text="", exit_code=EXIT_SUCCESS)
    data["task_folder_path"] = task_folder_path(result.task["task_id"])
    if audit:
        data["usage"] = usage
    effort_profile = load_effort_profile(skill_root_from_script(cli_script_path()))
    data["effort_advisory_enabled"] = bool(
        effort_profile.valid and effort_profile.enabled
    )
    warnings = []
    if effort_profile.present and not effort_profile.valid:
        warnings.append(
            {
                "code": "effort_advisory_profile_invalid",
                "message": "Effort Advisory configuration is invalid; advisory remains disabled.",
                "suggested_action": "continue",
            }
        )
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=data,
        warnings=warnings,
        text=task_show_text(
            result.task,
            result.events,
            result.suggested_next_action,
            result.review_evidence,
            result.handoff_summary,
            result.contract,
            result.completion_history,
            result.completion_history_latest_summary,
            audit=audit,
            folder_path=data["task_folder_path"],
        ),
        exit_code=EXIT_SUCCESS,
    )


def task_context_empty_data() -> dict[str, Any]:
    return {
        "selection": "none",
        "current": None,
        "next": None,
        "selected": None,
    }


def task_context_failure_result(
    context: CommandContext,
    failure: CommandResult,
) -> CommandResult:
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=failure.project_id,
        data=task_context_empty_data(),
        errors=failure.errors,
        exit_code=failure.exit_code,
    )


def context_candidate_projection(
    component: dict[str, Any] | None,
    selected: dict[str, Any] | None,
    *,
    selected_task_ref: str,
) -> dict[str, Any] | None:
    """Share exact Task fields only; retain candidate-only observations."""
    if component is None or selected is None:
        return component
    selected_task = selected["task"]
    projected = []
    for row in component["tasks"]:
        if row["task_id"] != selected_task["task_id"]:
            projected.append(row)
            continue
        repeated = {
            key for key, value in row.items()
            if key != "task_id" and key in selected_task
            and json.dumps(value, sort_keys=True)
            == json.dumps(selected_task[key], sort_keys=True)
        }
        if repeated:
            projected.append({
                **{key: value for key, value in row.items() if key not in repeated},
                "task_ref": selected_task_ref,
            })
        else:
            projected.append(row)
    return {**component, "tasks": projected}


def handle_task_context(
    context: CommandContext,
    *,
    selected_task_ref: str = "/data/selected/task",
) -> CommandResult:
    """Select from bounded read batches, not their compact display prefixes."""
    current_context = replace(
        context,
        command="task.current",
        args=argparse.Namespace(compact=True, for_context=True),
    )
    current_read = _read_task_current(current_context)
    if isinstance(current_read, CommandResult):
        return task_context_failure_result(context, current_read)
    current = _task_current_result(current_context, current_read)
    if not current.ok:
        return task_context_failure_result(context, current)

    selected_task = next(
        (
            task
            for task in current_read.tasks
            if task["status"] in {"in_progress", "review_pending"}
        ),
        None,
    )
    selection = "current" if selected_task is not None else "none"
    next_result = None
    if selected_task is None:
        next_context = replace(
            context,
            command="task.next",
            args=argparse.Namespace(compact=True),
        )
        next_read = _read_task_next(next_context)
        if isinstance(next_read, CommandResult):
            return task_context_failure_result(context, next_read)
        next_result = _task_next_result(next_context, *next_read)
        if not next_result.ok:
            return task_context_failure_result(context, next_result)
        if next_read[0].tasks:
            selected_task = next_read[0].tasks[0]
            selection = "next"

    selected = None
    if selected_task is not None:
        # The existing handler owns Runner physical selection and the fresh
        # Task comparison after it releases the retained SQLite read.
        selected_task_read = None
        if (context.read_connection_override is not None
                and context.read_connection_override.in_transaction):
            selected_rows = (current_read.validated_rows if selection == "current"
                             else next_read[0].validated_rows)
            selected_row = next((row for row in selected_rows
                                 if row["task_id"] == selected_task["task_id"]), None)
            if selected_row is not None:
                selected_task_read = retain_validated_task_read(
                    context.read_connection_override, selected_row,
                )
        selected = handle_task_show(
            replace(
                context,
                command="task.show",
                args=argparse.Namespace(task_id=selected_task["task_id"]),
            ),
            current_checkpoint=(
                (context.read_connection_override, selected_task["task_id"], selected_task["latest_checkpoint"])
                if selection == "current" and context.read_connection_override is not None
                and context.read_connection_override.in_transaction else None
            ),
            selected_task_read=selected_task_read,
        )
        if not selected.ok:
            return task_context_failure_result(context, selected)

    warnings = []
    for result in (current, next_result, selected):
        if result is not None:
            for warning in result.warnings:
                if warning not in warnings:
                    warnings.append(warning)
    if context.caller.session_id is None:
        warnings.append({"code": "session_identity_required", "message": "caller identity is unavailable; owned work cannot be selected"})
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=resolve_context_target(context).project.project_id,
        data={
            "selection": selection,
            "current": context_candidate_projection(
                current.data, selected.data if selected is not None else None,
                selected_task_ref=selected_task_ref,
            ),
            "next": context_candidate_projection(
                next_result.data if next_result is not None else None,
                selected.data if selected is not None else None,
                selected_task_ref=selected_task_ref,
            ),
            "selected": selected.data if selected is not None else None,
        },
        warnings=warnings,
        text=task_context_text(
            selection,
            current.data,
            selected.text if selected is not None else "",
            warnings,
        ),
        exit_code=EXIT_SUCCESS,
    )


def task_checkpoint_empty_data() -> dict[str, Any]:
    return {
        "checkpoint": None,
        "created": False,
        "replayed": False,
        "event": None,
    }


def task_checkpoint_failure_result(
    context: CommandContext,
    *,
    project_id: str,
    code: str,
    message: str,
    exit_code: int,
) -> CommandResult:
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data=task_checkpoint_empty_data(),
        errors=[{"code": code, "message": message}],
        exit_code=exit_code,
    )


def handle_task_checkpoint(context: CommandContext) -> CommandResult:
    target = resolve_context_target(context)
    project_id = target.project.project_id
    if context.read_only:
        return task_checkpoint_failure_result(
            context,
            project_id=project_id,
            code="invalid_argument",
            message=(
                "task checkpoint cannot run with --read-only because it writes "
                "the database"
            ),
            exit_code=EXIT_USAGE,
        )

    try:
        with closing(connect_initialized(target, operation_local=True)) as connection:
            with connection:
                result = record_checkpoint(
                    connection,
                    target.project,
                    getattr(context.args, "task_id", ""),
                    summary=getattr(context.args, "summary", ""),
                    next_action=getattr(context.args, "next_action", ""),
                    unresolved_risks=getattr(
                        context.args,
                        "unresolved_risk",
                        None,
                    ),
                    database_target=target,
                    caller=context.caller,
                )
    except (TaskValidationError, TaskRepositoryError) as exc:
        return task_checkpoint_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_TOOL_ERROR if exc.code == "internal_error" else EXIT_USAGE
            ),
        )
    except StorageError as exc:
        return task_checkpoint_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(
            exc,
            fallback_message="could not record checkpoint",
        )
        return task_checkpoint_failure_result(
            context,
            project_id=project_id,
            code=mapped.code,
            message=mapped.message,
            exit_code=EXIT_TOOL_ERROR,
        )

    data = {
        "checkpoint": result.checkpoint,
        "created": result.created,
        "replayed": result.replayed,
        "event": result.event,
    }
    action = "recorded" if result.created else "replayed"
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=project_id,
        data=data,
        text=(
            f"Checkpoint {result.checkpoint['checkpoint_id']}: {action} "
            f"for task {result.checkpoint['task_id']}"
        ),
        exit_code=EXIT_SUCCESS,
        mutation_outcome=MutationOutcome(
            state_changed=result.created,
            viewer_relevant=True,
        ),
    )


EDIT_ARGUMENT_FIELDS = (
    "title",
    "description",
    "kind",
    "lane",
    "lane_order",
    "priority",
    "status",
    "blocked_reason",
    "pause_reason",
    "review_tier",
    "verification",
    "verification_not_required_reason",
    "tags",
    "add_note",
    "reopen_reason",
    "review_tier_change_reason",
    "completion_commit_hash",
    "completion_evidence_kind",
    "completion_revision",
    "completion_evidence_reason",
    "external_revision_approved",
    "commit_not_required",
    "verification_complete",
    "review_complete",
    "contract_scope",
    "contract_acceptance",
    "contract_constraints",
    "contract_authority_ref",
    "contract_change_reason",
)


def task_edit_empty_data() -> dict[str, Any]:
    return {"task": None, "changed_fields": [], "event": None}


def task_edit_input(args: argparse.Namespace) -> dict[str, Any]:
    return {field: getattr(args, field) for field in EDIT_ARGUMENT_FIELDS if hasattr(args, field)}


def read_runner_plan_draft_stdin(*, limit: int | None = None) -> bytes:
    from task_governance_tool.verification_runner_plan_edit import (
        PLAN_BLOB_UTF8_BYTE_LIMIT,
        VerificationRunnerPlanError,
    )

    if limit is None:
        limit = PLAN_BLOB_UTF8_BYTE_LIMIT
    stream = getattr(sys.stdin, "buffer", None)
    if stream is None:
        raise VerificationRunnerPlanError(
            code="invalid_argument",
            message="arguments are invalid",
        )
    try:
        payload = stream.read(limit + 1)
    except (OSError, TypeError, ValueError) as exc:
        raise VerificationRunnerPlanError(
            code="invalid_argument",
            message="arguments are invalid",
        ) from exc
    if type(payload) is not bytes or len(payload) > limit:
        raise VerificationRunnerPlanError(
            code="invalid_argument",
            message="arguments are invalid",
        )
    return payload


def task_edit_failure_result(
    context: CommandContext,
    *,
    project_id: str | None,
    code: str,
    message: str,
    exit_code: int,
) -> CommandResult:
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data=task_edit_empty_data(),
        errors=[{"code": code, "message": message}],
        exit_code=exit_code,
    )


def write_task_projection(task: dict[str, Any], changed_fields: list[str]) -> dict[str, Any]:
    """Omit unchanged context fields from already validated write results."""
    return {
        key: value for key, value in task.items()
        if key not in {
            "description", "verification", "kind", "lane", "lane_order",
            "priority", "tags", "created_at",
        } or key in changed_fields
    }


def _candidate_procedure_input(action: str | None, approval: bool) -> dict:
    from .verification_procedure import PROCEDURE_DOCUMENT_LIMIT, decode_procedure_document

    if approval and action not in (None, "replace"):
        raise TaskValidationError("invalid_argument", "only replace can select a new procedure")
    if not approval and action not in ("replace", "rebind"):
        return {}
    if action == "rebind" and sys.stdin.isatty():
        raise TaskValidationError("invalid_argument", "rebind requires the retained reference on stdin")
    raw = read_runner_plan_draft_stdin(limit=PROCEDURE_DOCUMENT_LIMIT)
    if action == "rebind" and not raw.strip():
        raise TaskValidationError("invalid_argument", "supply the task show rebind reference on stdin")
    return {"verification_procedure": decode_procedure_document(raw)}


def handle_task_edit(context: CommandContext, *, runner_candidate=False) -> CommandResult:
    from task_governance_tool.verification_runner_plan_edit import (
        RUNNER_PLAN_ACTIONS,
        VerificationRunnerPlanError,
        edit_task_with_runner_plan,
        validate_runner_plan_action_options,
    )

    target = resolve_context_target(context)
    if context.read_only:
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code="invalid_argument",
            message="task edit cannot run with --read-only because it writes the database",
            exit_code=EXIT_USAGE,
        )

    runner_plan_action = getattr(context.args, "runner_plan_action", None)
    edit_input = task_edit_input(context.args)
    try:
        procedure_stdin = getattr(context.args, "verification_procedure_from_stdin", False)
        if runner_candidate:
            edit_input.update(_candidate_procedure_input(runner_plan_action, procedure_stdin))
        elif procedure_stdin:
            from task_governance_tool.verification_procedure import decode_verification_procedure_input

            if runner_plan_action is not None:
                raise TaskValidationError("invalid_argument", "a verification procedure and a Runner Plan action need separate operations")
            edit_input["verification_procedure"] = decode_verification_procedure_input(read_runner_plan_draft_stdin())
        if not runner_candidate and runner_plan_action in RUNNER_PLAN_ACTIONS:
            validate_runner_plan_action_options(edit_input)
        runner_plan_draft_blob = (
            read_runner_plan_draft_stdin()
            if not runner_candidate and runner_plan_action == "replace"
            else None
        )
    except (TaskValidationError, VerificationRunnerPlanError) as exc:
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_USAGE,
        )

    effort_profile = load_effort_profile(skill_root_from_script(cli_script_path()))
    try:
        runner_selector = (
            lambda task, completion_revision: (
                select_current_verification_runner_basis(
                    target,
                    task=task,
                    completion_revision=completion_revision,
                )
            )
        )
        if not runner_candidate and runner_plan_action is None and target.canonical_fixed is not True:
            with closing(connect_initialized(
                target,
                operation_local=True,
                review_task_id=(getattr(context.args, "task_id", None)
                                if str(edit_input.get("status", "")).strip() == "done" else None),
            )) as connection:
                with connection:
                    result = edit_task(
                        connection,
                        target.project,
                        getattr(context.args, "task_id", ""),
                        effort_profile=effort_profile,
                        database_target=target,
                        runner_selector=runner_selector,
                        operation_local=True,
                        caller=context.caller,
                        **edit_input,
                    )
            runner_plan_update = None
            task_mutation = "committed" if result.event is not None else "none"
        else:
            coordinated = edit_task_with_runner_plan(
                target,
                getattr(context.args, "task_id", ""),
                runner_plan_action=runner_plan_action,
                runner_plan_draft_blob=runner_plan_draft_blob,
                effort_profile=effort_profile,
                runner_selector=runner_selector,
                caller=context.caller,
                **({"runner_candidate": True} if runner_candidate else {}),
                **edit_input,
            )
            result = coordinated.edit_result
            runner_plan_update = coordinated.runner_plan_update
            task_mutation = coordinated.task_mutation
    except TaskValidationError as exc:
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_USAGE,
        )
    except TaskRepositoryError as exc:
        exit_code = (
            EXIT_TOOL_ERROR
            if exc.code in {"internal_error", "invalid_verification_evidence"}
            else EXIT_USAGE
        )
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=exit_code,
        )
    except VerificationReceiptError as exc:
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_TOOL_ERROR
                if exc.code in {"internal_error", "invalid_verification_evidence"}
                else EXIT_USAGE
            ),
        )
    except VerificationRunnerPlanError as exc:
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_USAGE
                if exc.code in RUNNER_PLAN_USAGE_ERROR_CODES
                else EXIT_TOOL_ERROR
            ),
        )
    except StorageError as exc:
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(
            exc,
            fallback_message="could not edit task",
        )
        return task_edit_failure_result(
            context,
            project_id=target.project.project_id,
            code=mapped.code,
            message=mapped.message,
            exit_code=EXIT_TOOL_ERROR,
        )

    event = (row_to_event(result.event, include_note_body="note_body" in result.event,
                         deduplicate_note_summary=True) if result.event is not None else None)
    data = {"task": write_task_projection(result.task, result.changed_fields), "changed_fields": result.changed_fields, "event": event}
    if result.task["status"] == "done":
        data["usage"] = {"status": "pending", "coverage": "registered_only"}
    if result.contract_write is not None:
        data["contract_write"] = result.contract_write
    warnings: list[dict[str, str]] = []
    if result.task["status"] == "in_progress" and "status" in edit_input:
        data["task_folder_path"] = task_folder_path(result.task["task_id"])
    text = task_edit_text(
        result.task,
        result.changed_fields,
        result.event,
        result.contract_write,
        folder_path=data.get("task_folder_path"),
    )
    if runner_plan_update is not None:
        data["runner_plan_update"] = {
            "action": runner_plan_update.action,
            "status": runner_plan_update.status,
        }
        text = (
            f"{text}\nRunner Plan: "
            f"{runner_plan_update.action} {runner_plan_update.status}"
        )
        if runner_plan_update.status == "unconfirmed":
            warnings.append(dict(RUNNER_PLAN_UNCONFIRMED_WARNING))
            text = f"{text}\n{RUNNER_PLAN_UNCONFIRMED_WARNING['message']}"
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=data,
        warnings=warnings,
        text=text,
        exit_code=EXIT_SUCCESS,
        mutation_outcome=MutationOutcome(
            state_changed=task_mutation == "committed",
            viewer_relevant=True,
        ),
    )


COMPLETE_ARGUMENT_FIELDS = (
    "completion_evidence_kind",
    "completion_revision",
    "completion_evidence_reason",
    "external_revision_approved",
    "commit_not_required",
    "verification_complete",
    "review_complete",
)


def task_complete_input(args: argparse.Namespace) -> dict[str, Any]:
    return {
        field: getattr(args, field)
        for field in COMPLETE_ARGUMENT_FIELDS
        if hasattr(args, field)
    }


def task_completion_check_empty_data(
    task_id: str | None = None,
) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "ready": False,
        "status": "",
        "blocking_codes": [],
        "contract_revision": 0,
        "review_target_generation": 0,
        "completion_evidence_kind": "none",
        "suggested_action": "inspect the command error before retrying",
    }


def task_completion_check_data(
    *,
    request: Any,
    basis: Any,
    plan: Any | None,
    blocking_code: str | None,
) -> dict[str, Any]:
    ready = blocking_code is None
    if ready:
        suggested_action = (
            "run task complete with the same evidence and confirmations"
        )
    elif blocking_code == "completion_check_stale":
        suggested_action = "run task complete --check again"
    else:
        suggested_action = f"resolve {blocking_code} before completing the task"
    evidence_kind = (
        plan.resolution.completion_evidence_kind
        if plan is not None
        else request.completion_evidence_kind
        or str(basis.task["completion_evidence_kind"])
    )
    return {
        "task_id": request.task_id,
        "ready": ready,
        "status": str(basis.task["status"]),
        "blocking_codes": [] if ready else [str(blocking_code)],
        "contract_revision": int(basis.task["current_contract_revision"]),
        "review_target_generation": int(
            basis.task["review_target_generation"]
        ),
        "completion_evidence_kind": evidence_kind,
        "suggested_action": suggested_action,
    }


def task_complete_failure_result(
    context: CommandContext,
    *,
    project_id: str | None,
    task_id: str | None,
    code: str,
    message: str,
    exit_code: int,
) -> CommandResult:
    data = (
        task_completion_check_empty_data(task_id)
        if bool(getattr(context.args, "check", False))
        else task_edit_empty_data()
    )
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data=data,
        errors=[{"code": code, "message": message}],
        exit_code=exit_code,
    )


def completion_domain_error_result(
    context: CommandContext,
    *,
    project_id: str | None,
    task_id: str | None,
    exc: TaskValidationError | TaskRepositoryError,
) -> CommandResult:
    exit_code = (
        EXIT_TOOL_ERROR
        if isinstance(exc, TaskRepositoryError)
        and exc.code in {"internal_error", "invalid_verification_evidence"}
        else EXIT_USAGE
    )
    return task_complete_failure_result(
        context,
        project_id=project_id,
        task_id=task_id,
        code=exc.code,
        message=exc.message,
        exit_code=exit_code,
    )


def handle_task_complete(context: CommandContext, *, finalization_basis=None, git_validation=None,
                         completion_write_scope=None) -> CommandResult:
    from task_governance_tool.completion_workflow import (
        COMPLETION_BLOCKING_CODES,
        check_completion_request,
        execute_completion_request,
    )

    raw_task_id = getattr(context.args, "task_id", "")
    check_only = bool(getattr(context.args, "check", False))
    input_preflight_error: TaskValidationError | TaskRepositoryError | None = None
    try:
        request = build_completion_request(
            raw_task_id,
            **task_complete_input(context.args),
        )
    except (TaskValidationError, TaskRepositoryError) as exc:
        if exc.code in COMPLETION_BLOCKING_CODES:
            try:
                task_id = validate_task_id(raw_task_id)
            except TaskValidationError as task_id_error:
                return completion_domain_error_result(
                    context,
                    project_id=None,
                    task_id=None,
                    exc=task_id_error,
                )
            request = CompletionRequest(
                task_id=task_id,
                verification_complete=bool(
                    getattr(context.args, "verification_complete", False)
                ),
                review_complete=bool(
                    getattr(context.args, "review_complete", False)
                ),
            )
            input_preflight_error = exc
        else:
            return completion_domain_error_result(
                context,
                project_id=None,
                task_id=None,
                exc=exc,
            )

    target = resolve_context_target(context)
    if context.read_only and not check_only:
        return task_complete_failure_result(
            context,
            project_id=target.project.project_id,
            task_id=request.task_id,
            code="invalid_argument",
            message=(
                "task complete cannot run with --read-only unless --check "
                "is supplied"
            ),
            exit_code=EXIT_USAGE,
        )

    try:
        if check_only:
            if finalization_basis is not None:
                finalization_basis.require_target(target)
            outcome = check_completion_request(
                target,
                request,
                input_error=input_preflight_error,
                initial_connection=context.read_connection_override,
                caller=context.caller,
                finalization_basis=finalization_basis,
                git_validation=git_validation,
                runner_selector=lambda task, completion_revision: (
                    select_current_verification_runner_basis(
                        target,
                        task=task,
                        completion_revision=completion_revision,
                        git_validation=git_validation,
                    )
                ),
            )
            data = task_completion_check_data(
                request=request,
                basis=outcome.basis,
                plan=outcome.plan,
                blocking_code=outcome.blocking_code,
            )
            command_result = CommandResult(
                ok=True,
                command=context.command,
                project_id=target.project.project_id,
                data=data,
                text=task_completion_check_text(data),
                exit_code=EXIT_SUCCESS,
            )
            return command_result

        effort_profile = load_effort_profile(
            skill_root_from_script(cli_script_path())
        )
        if finalization_basis is not None:
            finalization_basis.require_target(target)
        result = execute_completion_request(
            target,
            request,
            effort_profile=effort_profile,
            input_error=input_preflight_error,
            caller=context.caller,
            finalization_basis=finalization_basis,
            git_validation=git_validation,
            completion_write_scope=completion_write_scope,
            runner_selector=lambda task, completion_revision: (
                select_current_verification_runner_basis(
                    target,
                    task=task,
                    completion_revision=completion_revision,
                    git_validation=git_validation,
                )
            ),
        )
    except (TaskValidationError, TaskRepositoryError) as exc:
        return completion_domain_error_result(
            context,
            project_id=target.project.project_id,
            task_id=request.task_id,
            exc=exc,
        )
    except VerificationReceiptError as exc:
        return task_complete_failure_result(
            context,
            project_id=target.project.project_id,
            task_id=request.task_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_TOOL_ERROR
                if exc.code in {"internal_error", "invalid_verification_evidence"}
                else EXIT_USAGE
            ),
        )
    except StorageError as exc:
        return task_complete_failure_result(
            context,
            project_id=target.project.project_id,
            task_id=request.task_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(
            exc,
            fallback_message=(
                "could not inspect completion readiness"
                if check_only
                else "could not complete task"
            ),
        )
        return task_complete_failure_result(
            context,
            project_id=target.project.project_id,
            task_id=request.task_id,
            code=mapped.code,
            message=mapped.message,
            exit_code=EXIT_TOOL_ERROR,
        )

    data = {
        "task": write_task_projection(result.task, result.changed_fields),
        "changed_fields": result.changed_fields,
        "event": result.event,
        "usage": {"status": "pending", "coverage": "registered_only"},
    }
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=target.project.project_id,
        data=data,
        text=task_edit_text(
            result.task,
            result.changed_fields,
            result.event,
            completed=True,
        ),
        exit_code=EXIT_SUCCESS,
        mutation_outcome=MutationOutcome(
            state_changed=True,
            viewer_relevant=True,
        ),
    )


def _is_transient_sqlite_lock(exc: sqlite3.Error) -> bool:
    return is_sqlite_busy_or_locked(exc)


def _bounded_packet_text(context: CommandContext, data: dict) -> str:
    text = format_review_packet_text(data)
    if not context.json_output and len((text + "\n").encode("utf-8")) > REVIEW_PACKET_MAX_BYTES:
        raise ReviewPacketError("review_packet_too_large", OVERSIZED_PACKET_MESSAGE)
    return text


def handle_review_prepare(
    context: CommandContext, *, defer_text: bool = False,
) -> CommandResult:
    target = resolve_context_target(context)
    project_id = target.project.project_id
    try:
        data = prepare_review_packet(
            target,
            getattr(context.args, "task_id", ""),
            initial_connection=context.read_connection_override,
            verification_receipt_id=getattr(context.args, "verification_receipt_id", None),
            expected_binding=getattr(context.args, "expected_binding", None),
        )
        # A committed target retains validated Packet data before attempting
        # presentation. Standalone preparation keeps its existing text path.
        text = "" if defer_text else _bounded_packet_text(context, data)
        result = CommandResult(
            ok=True,
            command=context.command,
            project_id=project_id,
            data=data,
            text=text,
            exit_code=EXIT_SUCCESS,
        )
        json_size = serialized_json_size(result, data)
        if context.json_output and json_size > REVIEW_PACKET_MAX_BYTES:
            raise ReviewPacketError(
                "review_packet_too_large",
                OVERSIZED_PACKET_MESSAGE,
            )
        return result
    except (
        ReviewPacketError,
        VerificationReceiptError,
        TaskRepositoryError,
        TaskValidationError,
    ) as exc:
        return review_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_TOOL_ERROR
                if exc.code == "internal_error"
                else EXIT_USAGE
            ),
        )
    except StorageError as exc:
        return review_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(
            exc,
            fallback_message="could not prepare review context",
        )
        return review_failure_result(
            context,
            project_id=project_id,
            code=mapped.code,
            message=mapped.message,
            exit_code=EXIT_TOOL_ERROR,
        )


def review_empty_data(command: str, *, from_stdin: bool = False) -> dict[str, Any]:
    if command == "review.finding.resolve" and from_stdin:
        return {"findings": []}
    if command == "review.prepare":
        return {}
    if command == "review.target.set":
        return {"task": None, "changed_fields": [], "event": None}
    if command == "review.receipt.add":
        return {"receipt": None, "event": None}
    if command == "review.result.add":
        return {"receipts": []}
    return {"finding": None, "event": None}


def review_failure_result(
    context: CommandContext,
    *,
    project_id: str,
    code: str,
    message: str,
    exit_code: int,
    field: str | None = None,
) -> CommandResult:
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data=review_empty_data(context.command, from_stdin=bool(getattr(context.args, "from_stdin", False))),
        errors=[{"code": code, "message": message, **({"field": field} if field else {})}],
        exit_code=exit_code,
    )


def read_review_results_stdin():
    stream = getattr(sys.stdin, "buffer", None)
    try:
        if stream is None:
            raise ValueError
        raw = stream.read(REVIEW_RESULTS_INPUT_LIMIT + 1)
    except (OSError, TypeError, ValueError) as exc:
        raise ReviewEvidenceError(
            code="invalid_review_evidence",
            message="structured review results are invalid",
        ) from exc
    from task_governance_tool.review_session_transport import decode_submission
    return decode_submission(raw)


def _open_review_command_writer(target, task_id, before_registration_write):
    if before_registration_write is not None:
        before_registration_write()
    return closing(connect_initialized(target, operation_local=True, review_task_id=task_id))


@contextmanager
def _review_command_effect(target, task_id, finding_ids):
    from task_governance_tool.review_effect_scope import generation_effect, task_effect
    from task_governance_tool.reviews import read_finding_effect_basis

    if target.canonical_fixed and finding_ids:
        def read_facts():
            with closing(connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)) as connection:
                return tuple(read_finding_effect_basis(connection, target.project.project_id, finding_id)
                             for finding_id in finding_ids)

        observed = read_facts()
        task_id = task_id if task_id is not None else observed[0][0]
        if any(owner != task_id for owner, _ in observed):
            raise ReviewEvidenceError("invalid_review_evidence", "review finding belongs to a different Task")
        with task_effect(target, task_id) as effect:
            if read_facts() != observed:
                raise ReviewEvidenceError("invalid_review_evidence", "review finding owner changed")
            for generation in sorted({generation for _, generation in observed}):
                effect.mark(generation)
            yield task_id
    elif task_id is not None:
        with generation_effect(target, task_id):
            yield task_id
    else:
        yield None


def _failed_review_guidance(guidance, preparation):
    """A saved verification stands, but the required Packet is unavailable."""
    result = dict(guidance, review="unavailable", completion="unavailable")
    # Keep a known earlier review obstruction. A completion dependency or
    # an unknown host cannot hide the observed preparation failure.
    if guidance["review"] == "available" or guidance["reason"] in (None, "dependency_unknown"):
        code = preparation["errors"][0]["code"]
        action = ("inspect_saved_target" if not preparation["binding"] or code == "review_packet_stale"
                  else "inspect_review_preparation")
        result.update(reason=code, next_action=action)
    return result


def _runner_guidance_text(guidance):
    line = "Runner " + " · ".join(f"{key}={value}" for key, value in guidance.items() if key != "timeout")
    if "timeout" in guidance:
        limit = guidance["timeout"]
        line += f"\n{limit['limit_seconds'] // 60}-minute execution limit reached"
        for key in ("completed", "stopped", "unstarted", "cleanup"):
            value = limit[key]
            line += f" · {key}={value if value is not None else 'unknown'}"
    return line


def handle_review_command(context: CommandContext, *, submission=None, finalization_basis=None,
                          registration_recovery=None, before_registration_write=None,
                          registration_write_scope=None, runner_admission=None) -> CommandResult:
    from task_governance_tool.review_answer_transport import CollectedSubmission
    from task_governance_tool.runner_execution_choice import ExecutionValidationError
    from task_governance_tool.verification_runner_service import (
        VerificationRunnerServiceError,
        set_review_target_with_optional_runner,
    )

    target = resolve_context_target(context)
    project_id = target.project.project_id
    if context.read_only:
        return review_failure_result(
            context,
            project_id=project_id,
            code="invalid_argument",
            message=f"{context.command.replace('.', ' ')} cannot run with --read-only because it writes the database",
            exit_code=EXIT_USAGE,
        )

    collection_warnings = []
    try:
        payload = (
            (submission if submission is not None else read_review_results_stdin())
            if context.command == "review.result.add"
            else None
        )
        if registration_recovery is not None and (context.command != "review.result.add" or type(payload) is not CollectedSubmission):
            from task_governance_tool.review_answer_transport import input_error
            raise input_error("registration_unknown", reason="effect_unknown")
        finding_batch = context.command == "review.finding.resolve" and bool(getattr(context.args, "from_stdin", False))
        if finding_batch:
            try:
                raw = sys.stdin.buffer.read(FINDING_RESOLUTIONS_INPUT_LIMIT + 1)
            except (AttributeError, OSError, ValueError) as exc:
                raise ReviewEvidenceError("invalid_review_evidence", "could not read structured Finding resolutions") from exc
            payload = decode_finding_resolutions(raw)
        if context.command == "review.target.set":
            result = set_review_target_with_optional_runner(
                target,
                getattr(context.args, "task_id", ""),
                kind=getattr(context.args, "kind", ""),
                revision=getattr(context.args, "revision", None),
                caller=context.caller,
                **({"allow_runner": False} if getattr(context.args, "records_only", False) else {}),
                **({"admission": runner_admission} if runner_admission is not None else {}),
            )
            data = {
                "task": write_task_projection(result.task, result.changed_fields),
                "changed_fields": result.changed_fields,
                "event": result.event,
                "verification_route": result.verification_route,
                "blocking_code": result.blocking_code,
            }
            if runner_admission is not None and result.guidance is not None:
                data["runner_guidance"] = result.guidance
        elif context.command == "review.result.add" and type(payload) is CollectedSubmission:
            from task_governance_tool.review_answer_registration import register
            data, collection_warnings = register(context, target, payload, finalization_basis=finalization_basis,
                registration_recovery=registration_recovery,
                **({"write_scope": registration_write_scope} if registration_write_scope is not None else {}),
                **({"before_registration_write": before_registration_write}
                   if before_registration_write is not None else {}))
        else:
            selected_task_id = payload["task_id"] if finding_batch else getattr(context.args, "task_id", None)
            if selected_task_id is not None:
                selected_task_id = validate_task_id(selected_task_id)
            worker_admission = nullcontext()
            if context.command == "review.result.add":
                if finalization_basis is not None:
                    finalization_basis.require_target(target)
                if payload.continuation is not None:
                    from task_governance_tool.review_handoff_continuation import legacy_worker_registration
                    worker_admission = legacy_worker_registration(context.repo, target, selected_task_id,
                        context.caller, payload, integrated=finalization_basis is not None)
            finding_ids = ()
            if context.command == "review.finding.resolve":
                finding_ids = (tuple(item["finding_id"] for item in payload["resolutions"]) if finding_batch
                               else (getattr(context.args, "finding_id", ""),))
            with (_review_command_effect(target, selected_task_id, finding_ids) as effect_task_id,
                  worker_admission as worker_checked_sessions,
                  _open_review_command_writer(target, effect_task_id, before_registration_write) as connection):
                with connection:
                    if context.command == "review.result.add":
                        if finalization_basis is not None:
                            from task_governance_tool.review_resume import confirm_registration
                            confirm_registration()
                        data = add_review_results(
                            connection,
                            target.project,
                            context.args.task_id,
                            payload.document,
                            user_approved_reviewers=context.args.user_approved_reviewers,
                            database_target=target,
                            caller=context.caller,
                            session_bindings=payload.bindings,
                            finalization_basis=finalization_basis,
                            continuation_identity=payload.continuation,
                            retained_receipt_ids=payload.retained_receipt_ids,
                            retained_originals=payload.retained_originals,
                            worker_checked_sessions=worker_checked_sessions,
                        )
                    elif context.command == "review.receipt.add":
                        result = add_review_receipt(
                            connection,
                            target.project,
                            getattr(context.args, "task_id", ""),
                            reviewer=getattr(context.args, "reviewer", ""),
                            kind=getattr(context.args, "kind", ""),
                            verdict=getattr(context.args, "verdict", ""),
                            summary=getattr(context.args, "summary", ""),
                            user_approved=bool(
                                getattr(context.args, "user_approved", False)
                            ),
                            reviewer_class=getattr(
                                context.args,
                                "reviewer_class",
                                None,
                            ),
                            model_state=getattr(context.args, "model_state", None),
                            declared_model_id=getattr(
                                context.args,
                                "declared_model_id",
                                None,
                            ),
                            skill_state=getattr(context.args, "skill_state", None),
                            declared_skill_id=getattr(
                                context.args,
                                "declared_skill_id",
                                None,
                            ),
                            declared_skill_version=getattr(
                                context.args,
                                "declared_skill_version",
                                None,
                            ),
                            review_profiles=getattr(
                                context.args,
                                "review_profiles",
                                None,
                            ),
                            review_lenses=getattr(
                                context.args,
                                "review_lenses",
                                None,
                            ),
                            context_relation=getattr(
                                context.args,
                                "context_relation",
                                None,
                            ),
                            review_methods=getattr(
                                context.args,
                                "review_methods",
                                None,
                            ),
                            database_target=target,
                            caller=context.caller,
                        )
                        data = {"receipt": result.receipt, "event": result.event}
                    elif context.command == "review.finding.add":
                        result = add_review_finding(
                            connection,
                            target.project,
                            getattr(context.args, "task_id", ""),
                            receipt_id=getattr(context.args, "receipt_id", ""),
                            severity=getattr(context.args, "severity", ""),
                            summary=getattr(context.args, "summary", ""),
                            database_target=target,
                            caller=context.caller,
                        )
                        data = {"finding": result.finding, "event": result.event}
                    elif finding_batch:
                        results = resolve_review_findings(
                            connection, target.project, payload["task_id"],
                            resolutions=payload["resolutions"], database_target=target,
                            caller=context.caller,
                            reassessment_receipt=getattr(context.args, "reassessment_receipt", None),
                        )
                        data = {"findings": [{"finding": item.finding, "event": item.event} for item in results]}
                    else:
                        result = resolve_review_finding(
                            connection,
                            target.project,
                            getattr(context.args, "finding_id", ""),
                            resolution=getattr(context.args, "resolution", ""),
                            database_target=target,
                            caller=context.caller,
                            reassessment_receipt=getattr(context.args, "reassessment_receipt", None),
                        )
                        data = {"finding": result.finding, "event": result.event}
    except (ExecutionValidationError, VerificationRunnerServiceError) as exc:
        failure = review_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_USAGE if isinstance(exc, ExecutionValidationError) else EXIT_TOOL_ERROR,
        )
        if runner_admission is not None and context.command == "review.target.set" and exc.guidance is not None:
            failure.data["runner_guidance"] = exc.guidance
            failure = replace(failure, text=exc.message + "\n" + _runner_guidance_text(exc.guidance))
        return failure
    except (TaskValidationError, ReviewEvidenceError) as exc:
        return review_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_USAGE,
            field=exc.field if context.command == "review.result.add" and isinstance(exc, ReviewResultInputError) else None,
        )
    except TaskRepositoryError as exc:
        return review_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR if exc.code == "internal_error" else EXIT_USAGE,
        )
    except StorageError as exc:
        return review_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(
            exc,
            fallback_message="could not record structured review evidence",
        )
        return review_failure_result(
            context,
            project_id=project_id,
            code=mapped.code,
            message=mapped.message,
            exit_code=EXIT_TOOL_ERROR,
        )

    warnings = list(collection_warnings)
    if context.command == "review.target.set":
        preparation = {"status": "not_applicable", "binding": None, "packet": None, "errors": []}
        if result.verification_route in {"not_required", "runner_pass"}:
            preparation["binding"] = result.preparation_binding
            try:
                if result.preparation_binding is None:
                    raise ValueError("missing saved Packet binding")
                packet_result = handle_review_prepare(replace(
                    context, command="review.prepare", read_connection_override=None,
                    args=argparse.Namespace(
                        task_id=result.task["task_id"],
                        expected_binding=result.preparation_binding,
                    ),
                ), defer_text=True)
                preparation.update(
                    status="ready" if packet_result.ok else "failed",
                    packet=packet_result.data if packet_result.ok else None,
                    errors=packet_result.errors,
                )
                warnings.extend(packet_result.warnings)
            except Exception:
                preparation.update(status="failed", errors=[{
                    "code": "internal_error", "message": "could not prepare review context",
                }])
        data["review_preparation"] = preparation
    try:
        packet_text = None
        if context.command == "review.target.set" and preparation["packet"] is not None:
            try:
                packet_text = _bounded_packet_text(context, preparation["packet"])
            except ReviewPacketError as exc:
                # A measured size rejection is still a preparation failure.
                # Other rendering failures leave the already prepared data
                # intact and reach the saved-outcome display warning below.
                preparation.update(status="failed", packet=None, errors=[{
                    "code": exc.code, "message": exc.message,
                }])
        if "runner_guidance" in data and preparation["status"] == "failed":
            data["runner_guidance"] = _failed_review_guidance(data["runner_guidance"], preparation)
        text = review_text(context.command, data)
        if "runner_guidance" in data:
            text += "\n" + _runner_guidance_text(data["runner_guidance"])
        if context.command == "review.target.set":
            text += f"\nReview preparation: {preparation['status']}"
            if packet_text is not None:
                text += "\n" + packet_text
            elif preparation["status"] == "failed":
                text += "\n" + "\n".join(
                    f"{error['code']}: {error['message']}" for error in preparation["errors"]
                )
                if preparation["binding"] is not None:
                    text += f"\nPreparation binding: {preparation['binding']}"
    except Exception:
        # Every handler above has committed before presentation. Preserve the
        # saved data and any preparation outcome; never invite a blind replay.
        text = "Review results recorded; text display unavailable. Do not resubmit; inspect recorded evidence if needed."
        warnings.append({"code": "review_result_display_failed", "message": text})
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=project_id,
        data=data,
        text=text,
        warnings=warnings,
        exit_code=EXIT_SUCCESS,
        mutation_outcome=MutationOutcome(
            state_changed=True,
            viewer_relevant=True,
        ),
    )


def verification_receipt_empty_data() -> dict[str, Any]:
    return {"receipt": None}


def verification_receipt_failure_result(
    context: CommandContext,
    *,
    project_id: str,
    code: str,
    message: str,
    exit_code: int,
) -> CommandResult:
    return CommandResult(
        ok=False,
        command=context.command,
        project_id=project_id,
        data=verification_receipt_empty_data(),
        errors=[{"code": code, "message": message}],
        exit_code=exit_code,
    )


def _verification_receipt_presentation(
    context: CommandContext, receipt: dict, preparation: dict, warnings: list,
) -> str:
    """Render committed results without confusing presentation and preparation."""
    display_failed = False
    packet_text = None
    if preparation["packet"] is not None:
        packet = preparation["packet"]
        try:
            packet_text = format_review_packet_text(packet)
        except Exception:
            # Use only the already validated public Packet, never exception
            # details or another read/preparation. Its JSON envelope keeps the
            # existing budget even when the text formatter cannot run.
            display_failed = True
            packet_result = CommandResult(
                ok=True, command="review.prepare",
                project_id=receipt["project_id"], data=packet,
            )
            if serialized_json_size(packet_result, packet) <= REVIEW_PACKET_MAX_BYTES:
                packet_text = json.dumps(packet, ensure_ascii=True, separators=(",", ":"))
        if packet_text is None or (
            not context.json_output
            and len((packet_text + "\n").encode("utf-8")) > REVIEW_PACKET_MAX_BYTES
        ):
            # An actual measured overflow still rejects the Packet. It cannot
            # undo the saved Receipt, and is not a formatter failure waiver.
            preparation.update(status="failed", packet=None, errors=[{
                "code": "review_packet_too_large", "message": OVERSIZED_PACKET_MESSAGE,
            }])
            packet_text = None
    try:
        text = verification_receipt_text(receipt)
    except Exception:
        display_failed = True
        text = f"Verification receipt recorded: {receipt['verification_receipt_id']}"
    text += f"\nReview preparation: {preparation['status']}"
    if packet_text is not None:
        text += "\n" + packet_text
    else:
        text += "\n" + "\n".join(
            f"{error['code']}: {error['message']}" for error in preparation["errors"]
        )
    if display_failed:
        message = "Verification receipt recorded; text display unavailable. Do not resubmit."
        warnings.append({"code": "verification_receipt_display_failed", "message": message})
        text += "\n" + message
    return text


def _observe_receipt_runner_inputs(target):
    from task_governance_tool.verification_runner_service import (
        VerificationRunnerServiceError, _observe_runner_launch_inputs,
    )

    def stale():
        return VerificationReceiptError("evidence_basis_stale", "current evidence basis must be captured again")

    try:
        observe_git, confirm_package = _observe_runner_launch_inputs(target)
    except VerificationRunnerServiceError as exc:
        raise stale() from exc

    def finish():
        try:
            confirm_git = observe_git()
        except VerificationRunnerServiceError as exc:
            raise stale() from exc

        def confirm():
            try:
                confirm_git()
            except VerificationRunnerServiceError as exc:
                raise stale() from exc
            if not confirm_package():
                raise stale()

        return confirm

    return finish


def handle_verification_receipt_add(context: CommandContext) -> CommandResult:
    from task_governance_tool.review_effect_scope import task_effect

    target = resolve_context_target(context)
    project_id = target.project.project_id
    if context.read_only:
        return verification_receipt_failure_result(
            context,
            project_id=project_id,
            code="invalid_argument",
            message=(
                "verification receipt add cannot run with --read-only because "
                "it writes the database"
            ),
            exit_code=EXIT_USAGE,
        )

    try:
        if getattr(context.args, "from_stdin", False):
            try:
                raw = sys.stdin.buffer.read(VERIFICATION_RESULT_INPUT_LIMIT + 1)
            except (AttributeError, OSError, TypeError, ValueError) as exc:
                raise VerificationReceiptError(
                    "invalid_verification_evidence",
                    "structured verification result is invalid",
                    "verification_result",
                ) from exc
            values = decode_verification_result(raw, task_id=context.args.task_id)
        else:
            values = {
                key: getattr(context.args, key, "")
                for key in (
                    "result", "duration_ms", "scope_coverage",
                    "expected_target_generation",
                )
            }
        selected_task_id = validate_task_id(getattr(context.args, "task_id", ""))
        with closing(connect_initialized(target, operation_local=True, review_task_id=selected_task_id,
                                         no_wait=target.canonical_fixed)) as connection:
            result = add_verification_receipt(
                connection,
                target.project,
                selected_task_id,
                **values,
                database_target=target,
                caller=context.caller,
                runner_selector=lambda task: select_current_verification_runner_basis(target, task=task),
                runner_inputs_observer=lambda: _observe_receipt_runner_inputs(target),
                write_scope=lambda: task_effect(target, selected_task_id),
            )
    except (TaskValidationError, VerificationReceiptError) as exc:
        invalid_stored_receipt = (
            isinstance(exc, VerificationReceiptError)
            and exc.code == "invalid_verification_evidence"
            and exc.field is None
        )
        return verification_receipt_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_TOOL_ERROR
                if exc.code == "internal_error" or invalid_stored_receipt
                else EXIT_USAGE
            ),
        )
    except TaskRepositoryError as exc:
        return verification_receipt_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=(
                EXIT_TOOL_ERROR if exc.code == "internal_error" else EXIT_USAGE
            ),
        )
    except StorageError as exc:
        return verification_receipt_failure_result(
            context,
            project_id=project_id,
            code=exc.code,
            message=exc.message,
            exit_code=EXIT_TOOL_ERROR,
        )
    except sqlite3.Error as exc:
        mapped = operational_sqlite_error(
            exc,
            fallback_message="could not record verification evidence",
        )
        return verification_receipt_failure_result(
            context,
            project_id=project_id,
            code=mapped.code,
            message=mapped.message,
            exit_code=EXIT_TOOL_ERROR,
        )

    receipt = result.receipt
    preparation = {"status": "blocked", "packet": None, "errors": [{
        "code": "verification_receipt_blocking",
        "message": "current verification evidence does not satisfy the required result and coverage",
    }]}
    packet_warnings = []
    if receipt["result"] == "pass" and receipt["scope_coverage"] == "full":
        # The Receipt transaction is committed and closed. A later read failure
        # cannot turn it into a failed registration or authorize resubmission.
        try:
            packet_result = handle_review_prepare(replace(
                context, command="review.prepare", read_connection_override=None,
                args=argparse.Namespace(
                    task_id=receipt["task_id"],
                    verification_receipt_id=receipt["verification_receipt_id"],
                ),
            ), defer_text=True)
            preparation = {
                "status": "ready" if packet_result.ok else "failed",
                "packet": packet_result.data if packet_result.ok else None,
                "errors": packet_result.errors,
            }
            packet_warnings = list(packet_result.warnings)
        except Exception:
            preparation = {"status": "failed", "packet": None, "errors": [{
                "code": "internal_error", "message": "could not prepare review context",
            }]}
    text = _verification_receipt_presentation(context, receipt, preparation, packet_warnings)
    return CommandResult(
        ok=True,
        command=context.command,
        project_id=project_id,
        data={"receipt": receipt, "review_preparation": preparation},
        text=text,
        warnings=packet_warnings,
        exit_code=EXIT_SUCCESS,
        mutation_outcome=MutationOutcome(
            state_changed=True,
            viewer_relevant=False,
        ),
    )


def bounded_json_limit_from_args(args: argparse.Namespace) -> int | None:
    if not bool(getattr(args, "json", False)):
        return None
    if (
        getattr(args, "command", None) == "review"
        and getattr(args, "review_entity", None) == "prepare"
    ):
        return REVIEW_PACKET_MAX_BYTES
    leaf = getattr(args, "task_command", None)
    if getattr(args, "command", None) != "task":
        return None
    if leaf == "current" and bool(getattr(args, "compact", False)):
        return COMPACT_CURRENT_MAX_BYTES
    if leaf == "next" and bool(getattr(args, "compact", False)):
        return COMPACT_NEXT_MAX_BYTES
    if leaf == "complete" and bool(getattr(args, "check", False)):
        return COMPLETION_CHECK_MAX_BYTES
    return None


def lexical_json_requested(argv: Sequence[str]) -> bool:
    for token in argv:
        if token == "--":
            return False
        if (
            len("--j") <= len(token) <= len("--json")
            and "--json".startswith(token)
        ):
            return True
    return False


def lexical_removed_db_option(argv: Sequence[str]) -> bool:
    return any(token == "--db" or token.startswith("--db=") for token in argv)


def apply_post_commit_maintenance(
    context: CommandContext,
    result: CommandResult,
) -> CommandResult:
    outcome = result.mutation_outcome
    if not result.ok or outcome is None or not outcome.state_changed:
        return result
    try:
        if result.maintenance_target is None:
            raise RuntimeError("post-commit target basis is unavailable")
        warnings = run_post_commit_maintenance(
            result.maintenance_target,
            outcome,
        )
    except Exception:
        warnings = [
            {
                "code": "evidence_projection_failed",
                "message": EVIDENCE_WARNING_MESSAGES["failed"],
            }
        ]
        if outcome.viewer_relevant:
            warnings.append(
                {
                    "code": "viewer_refresh_failed",
                    "message": VIEWER_WARNING_MESSAGES["failed"],
                }
            )
    if not warnings:
        return result
    warning_text = "\n".join(warning["message"] for warning in warnings)
    return replace(
        result,
        warnings=[*result.warnings, *warnings],
        text=(
            f"{result.text}\n{warning_text}"
            if result.text
            else warning_text
        ),
    )


def _committed_review_result(result: CommandResult) -> bool:
    return result.ok and result.command in {
        "review.target.set", "review.receipt.add", "review.result.add",
        "review.finding.add", "review.finding.resolve",
    }


def main(
    argv: Sequence[str] | None = None,
    *,
    _target_override: DatabaseTarget | None = None,
    _maintenance_enabled: bool = True,
) -> int:
    raw_argv = tuple(argv if argv is not None else sys.argv[1:])
    parser = cli_parser.build_parser()
    try:
        if lexical_removed_db_option(raw_argv):
            raise CommandLineError(
                "invalid_option",
                "option is not available",
                exit_code=EXIT_TOOL_ERROR,
            )
        args = parser.parse_args(raw_argv)
        if args.records_only:
            from task_governance_tool.task_record_policy import RecordPolicyError, validate_record_arguments
            try:
                validate_record_arguments("taskgov.py", raw_argv)
            except RecordPolicyError:
                raise CommandLineError("record_operation_not_allowed", "operation requires the existing authorization route", exit_code=EXIT_TOOL_ERROR)
        if args.command is None:
            parser.print_help()
            return EXIT_SUCCESS
        if (
            args.command == "setup"
            and bool(getattr(args, "read_only", False))
            and getattr(args, "confirm_relocation", None) is not None
        ):
            raise CommandLineError(
                "invalid_option_combination",
                "--confirm-relocation cannot be used with --read-only",
                exit_code=EXIT_USAGE,
            )
        if args.command == "task" and args.task_command is None:
            raise CommandLineError(
                "invalid_argument",
                "task requires a subcommand: add, list, next, current, context, effort, show, checkpoint, edit, or complete",
            )
        if (
            args.command == "task"
            and getattr(args, "task_command", None) in {"current", "next"}
            and bool(getattr(args, "compact", False))
            and not bool(getattr(args, "json", False))
        ):
            raise CommandLineError(
                "invalid_option_combination",
                "--compact requires --json",
                exit_code=EXIT_TOOL_ERROR,
            )
        if args.command == "handoff" and args.handoff_command is None:
            raise CommandLineError(
                "invalid_argument",
                "handoff requires a subcommand: record, list, show, or withdraw",
            )
        if args.command == "review" and (
            getattr(args, "review_entity", None) is None
            or (
                getattr(args, "review_entity", None) != "prepare"
                and getattr(args, "review_action", None) is None
            )
        ):
            raise CommandLineError(
                "invalid_argument",
                "review requires prepare, target set, receipt add, result add, finding add, or finding resolve",
            )
        if args.command == "verification" and (
            getattr(args, "verification_entity", None) is None
            or getattr(args, "verification_action", None) is None
        ):
            raise CommandLineError(
                "invalid_argument",
                "verification requires receipt add",
            )
        if command_name(args) == "review.finding.resolve":
            supplied = (args.finding_id is not None, args.resolution is not None)
            if args.from_stdin and any(supplied):
                raise CommandLineError("invalid_option_combination", "--from-stdin cannot be combined with individual Finding options")
            if not args.from_stdin and not all(supplied):
                raise CommandLineError("invalid_argument", "arguments are invalid")
        if command_name(args) == "task.add" and args.from_stdin:
            if any(hasattr(args, key) for key in TASK_REGISTRATION_FIELDS | {
                "contract_scope", "contract_acceptance", "contract_constraints",
                "contract_authority_ref", "contract_change_reason",
            }):
                raise CommandLineError("invalid_option_combination", "--from-stdin cannot be combined with individual Task options")
        if command_name(args) == "verification.receipt.add":
            supplied = [
                getattr(args, key, None) is not None
                for key in (
                    "result", "duration_ms", "scope_coverage",
                    "expected_target_generation",
                )
            ]
            if args.from_stdin and any(supplied):
                raise CommandLineError(
                    "invalid_option_combination",
                    "--from-stdin cannot be combined with verification result options",
                )
            if not args.from_stdin and not all(supplied):
                raise CommandLineError("invalid_argument", "arguments are invalid")
        if (
            args.command == "review"
            and getattr(args, "review_entity", None) == "target"
            and getattr(args, "review_action", None) == "set"
            and str(getattr(args, "kind", "")).strip() != "git_snapshot"
            and getattr(args, "revision", None) is None
        ):
            raise CommandLineError(
                "invalid_argument",
                "review target set requires --revision unless --kind is git_snapshot",
            )
        from task_governance_tool.debug_log import operation_scope, span
        # Explicit inspection remains entirely write-free, even with logging
        # enabled. Other admitted calls flush only after handlers/maintenance
        # have unwound their connections; no argument values enter the label.
        diagnostics = operation_scope(Path(getattr(args, "repo", ".")),
                           entrypoint=cli_script_path(), operation=command_name(args),
                           repo_explicit=hasattr(args, "repo"),
                           read_only=args.command == "doctor" or bool(getattr(args, "read_only", False)))
        with diagnostics, span(main):
            context = make_context(args, target_override=_target_override)
            result = handle_command(context)
            if _maintenance_enabled:
                with span(apply_post_commit_maintenance):
                    result = apply_post_commit_maintenance(context, result)
            try:
                exit_code = emit_result(
                    result,
                    json_output=context.json_output,
                    max_json_bytes=bounded_json_limit_from_args(args),
                )
                if _committed_review_result(result):
                    sys.stdout.flush()
                return exit_code
            except Exception:
                if not _committed_review_result(result):
                    raise
                # Even serialization/stream failure cannot roll back saved rows.
                # Do not attempt another stdout response or invite blind replay.
                try:
                    # Keep Python's later buffered-stream finalization from writing
                    # to the failed destination again. Only this failed command's
                    # stdout descriptor changes; stderr retains its diagnostic.
                    with open(os.devnull, "wb") as sink:
                        os.dup2(sink.fileno(), sys.stdout.fileno())
                except (OSError, ValueError, AttributeError):
                    pass  # An embedded caller may supply a stream without a fd.
                try:
                    print("Review results recorded, but output failed. Do not resubmit; inspect recorded evidence before retrying.", file=sys.stderr)
                except Exception:
                    pass  # Both output channels may be unavailable.
                return EXIT_TOOL_ERROR
    except CommandLineError as exc:
        json_output = lexical_json_requested(raw_argv)
        if not json_output and exc.code in {"invalid_command", "invalid_option"}:
            print(f"taskgov: {exc.message}", file=sys.stderr)
            return exc.exit_code
        result = error_result("parse", exc.code, exc.message, exc.exit_code)
        return emit_result(
            result,
            json_output=json_output,
            max_json_bytes=(
                COMPLETION_CHECK_MAX_BYTES if json_output else None
            ),
        )
