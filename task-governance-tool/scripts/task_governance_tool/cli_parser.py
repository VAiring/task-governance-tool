"""Public CLI parser construction and sanitized parse errors."""

from __future__ import annotations

import argparse
from typing import Any

from task_governance_tool import __version__
from task_governance_tool.task_values import TASK_VERIFICATION_INPUT_LIMIT


EXIT_USAGE = 1
EXIT_TOOL_ERROR = 2


class TaskgovArgumentParser(argparse.ArgumentParser):
    _task_edit_parser = False
    _edit_diagnostics = False
    _runner_option = None

    def add_runner_choice(self, option, **kwargs):
        self._runner_option = self.add_argument(option, action="append", **kwargs).dest

    def parse_known_args(self, args=None, namespace=None):
        # Bind diagnostics to the parser/parsed command, never to arbitrary
        # tokens that might merely be option values. Reset on every parse.
        self._edit_diagnostics = self._task_edit_parser
        parsed, remaining = super().parse_known_args(args, namespace)
        self._edit_diagnostics = self._task_edit_parser or (
            getattr(parsed, "command", None) == "task"
            and getattr(parsed, "task_command", None) == "edit"
        )
        if self._runner_option is not None:
            values = getattr(parsed, self._runner_option, None)
            if values:
                setattr(parsed, self._runner_option, _runner_choice(self._runner_option, values))
        return parsed, remaining

    def error(self, message: str) -> None:
        if self._edit_diagnostics:
            if message.startswith("unrecognized arguments:"):
                safe_message = (
                    "task edit has unrecognized arguments; use task edit --help "
                    "for supported option names"
                )
            elif message.startswith("ambiguous option:"):
                safe_message = (
                    "task edit option is ambiguous; use the full option name "
                    "from task edit --help"
                )
            elif message == "the following arguments are required: task_id":
                safe_message = "task edit requires task_id from task context or task add"
            else:
                safe_message = "task edit arguments are invalid; use task edit --help"
                for action in self._actions:
                    if action.option_strings and message == (
                        f"argument {'/'.join(action.option_strings)}: expected one argument"
                    ):
                        # The emitted name comes only from this parser's fixed
                        # action registry; no part of argparse's input is echoed.
                        safe_message = (
                            f"missing value for {action.option_strings[0]}; "
                            "supply its value before the next option"
                        )
                        break
            raise CommandLineError("invalid_argument", safe_message)
        raise CommandLineError("invalid_argument", "arguments are invalid")

    def _check_value(self, action: argparse.Action, value: Any) -> None:
        if (
            isinstance(action, RootCommandSubparsersAction)
            and value not in action.choices
        ):
            raise CommandLineError(
                "invalid_command",
                "command is not available",
                exit_code=EXIT_TOOL_ERROR,
            )
        super()._check_value(action, value)


class RootCommandSubparsersAction(argparse._SubParsersAction):
    """Marker for fixed, non-echoing root-command validation."""


class CommandLineError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int = EXIT_USAGE,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code


def add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo",
        default=argparse.SUPPRESS,
        help="target project root; defaults to current directory",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="emit machine-readable JSON",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        default=argparse.SUPPRESS,
        help="prohibit database creation, migration, or writes",
    )


class _RetiredSetupSwitch(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        raise CommandLineError("invalid_argument",
            "Separate automation switches have retired. Review setup --help and explicitly choose --runner on or --runner off.")


def _runner_choice(name: str, values: list[str]) -> str:
    """Check every occurrence before a single choice reaches a handler."""
    conflict = "choose either --runner on or --runner off"
    if name == "runner_plan_action":
        from .verification_runner_plan_edit import INVALID_OPTION_COMBINATION_MESSAGE, RUNNER_PLAN_ACTIONS

        if "disable" in values:
            raise CommandLineError("invalid_argument", "use setup --runner off for the project")
        if not RUNNER_PLAN_ACTIONS.issuperset(values):
            raise CommandLineError("invalid_argument", "arguments are invalid")
        conflict = INVALID_OPTION_COMBINATION_MESSAGE
    if len(set(values)) != 1:
        raise CommandLineError("invalid_option_combination", conflict)
    return values[0]


def build_parser(*, runner_candidate=False) -> argparse.ArgumentParser:
    parser = TaskgovArgumentParser(
        prog="taskgov",
        description="Local project task-state helper for Codex.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--records-only", action="store_true",
                        help="restrict to ordinary Task records including new Task folders on registration; never launch a Runner or change configuration")
    add_common_options(parser)
    parser.register(
        "action",
        "root_command_parsers",
        RootCommandSubparsersAction,
    )

    subparsers = parser.add_subparsers(
        dest="command",
        action="root_command_parsers",
    )

    setup_parser = subparsers.add_parser(
        "setup",
        help="initialize, migrate, and configure local project state",
        description=(
            "Initialize, migrate, and configure local project state. "
            "For relocation, first use --read-only to preview; submit the "
            "exact token only after explicit current user approval."
        ),
        epilog=(
            "Relocation errors: project_relocation_required, "
            "relocation_token_invalid, relocation_token_expired, "
            "relocation_token_stale, relocation_token_used, "
            "relocation_not_required."
        ),
    )
    add_common_options(setup_parser)
    from .setup_feature_config import FEATURES, CANDIDATE_FEATURES, LEGACY_RUNNER_FEATURES
    if runner_candidate:
        setup_parser.allow_abbrev = False
        setup_parser.add_argument(*("--" + name.replace("_", "-") for name in LEGACY_RUNNER_FEATURES),
            action=_RetiredSetupSwitch, nargs="?", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    for name in CANDIDATE_FEATURES if runner_candidate else FEATURES:
        help_text = "explicitly save/apply this optional choice after core setup; omission preserves it"
        if name == "runner":
            help_text = ("recommend on for verification, review dispatch and waiting, answer collection, "
                         "Git commit and Task completion. Requires explicit consent and separate "
                         "Task and host authorization. Omission preserves the choice")
        add_option = setup_parser.add_runner_choice if name == "runner" else setup_parser.add_argument
        add_option("--" + name.replace("_", "-"), choices=("on", "off"), default=None, help=help_text)
    setup_parser.add_argument(
        "--backup-interval-minutes",
        type=int,
        default=None,
    )
    setup_parser.add_argument(
        "--backup-generations",
        type=int,
        default=None,
    )
    setup_parser.add_argument(
        "--confirm-relocation",
        default=None,
        metavar="TOKEN",
        help=(
            "submit the exact unexpired token only after a current "
            "setup --read-only relocation preview and explicit user approval"
        ),
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="inspect package and project readiness without writing",
    )
    add_common_options(doctor_parser)

    backup_parser = subparsers.add_parser("backup", help="explicit maintenance protection")
    backup_subparsers = backup_parser.add_subparsers(dest="backup_command", required=True)
    protect_parser = backup_subparsers.add_parser("protect",
        help="protect core/Usage and verify isolated recovery; --read-only previews without writing")
    add_common_options(protect_parser)

    task_parser = subparsers.add_parser("task", help="task commands")
    task_subparsers = task_parser.add_subparsers(dest="task_command")
    task_add_parser = task_subparsers.add_parser(
        "add", help="register explicit tasks and prepare their work folders",
        description="Register tasks, then create only their missing folders under an existing, eligible task-work/. "
                    "On folder failure, use setup to fill gaps without repeating registration.",
    )
    add_common_options(task_add_parser)
    task_add_parser.add_argument("--from-stdin", action="store_true", default=False,
                                 help="register one atomic explicit Task set from UTF-8 JSON stdin")
    task_add_parser.add_argument("--title", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--description", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--kind", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--lane", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--order", dest="lane_order", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--priority", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--status", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--blocked-reason", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--review-tier", default=argparse.SUPPRESS)
    task_add_parser.add_argument(
        "--verification",
        default=argparse.SUPPRESS,
        help=(
            "verification expectation "
            f"({TASK_VERIFICATION_INPUT_LIMIT:,} characters or fewer)"
        ),
    )
    task_add_parser.add_argument("--verification-not-required", dest="verification_not_required_reason",
                                 default=argparse.SUPPRESS, metavar="REASON",
                                 help="explicitly declare verification unnecessary with a short reason")
    task_add_parser.add_argument("--tags", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--contract-scope", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--contract-acceptance", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--contract-constraints", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--contract-authority-ref", default=argparse.SUPPRESS)
    task_add_parser.add_argument("--contract-change-reason", default=argparse.SUPPRESS)
    task_list_parser = task_subparsers.add_parser("list", help="list compact task slices")
    add_common_options(task_list_parser)
    task_list_parser.add_argument("--status", default=None)
    task_list_parser.add_argument("--kind", default=None)
    task_list_parser.add_argument("--lane", default=None)
    task_list_parser.add_argument("--priority", default=None)
    task_list_parser.add_argument("--tag", default=None)
    task_list_parser.add_argument("--limit", default=None)
    task_list_parser.add_argument("--include-done", action="store_true", default=False)
    task_next_parser = task_subparsers.add_parser("next", help="show next actionable tasks")
    add_common_options(task_next_parser)
    task_next_parser.add_argument("--kind", default=None)
    task_next_parser.add_argument("--lane", default=None)
    task_next_parser.add_argument("--priority", default=None)
    task_next_parser.add_argument("--limit", default=None)
    task_next_parser.add_argument(
        "--compact",
        action="store_true",
        default=False,
        help="emit the bounded compact JSON projection",
    )
    task_current_parser = task_subparsers.add_parser("current", help="rediscover active or held work")
    add_common_options(task_current_parser)
    task_current_parser.add_argument("--status", default=None)
    task_current_parser.add_argument("--limit", default=None)
    task_current_parser.add_argument(
        "--compact",
        action="store_true",
        default=False,
        help="emit the bounded compact JSON projection",
    )
    task_context_parser = task_subparsers.add_parser(
        "context",
        help="select current or next work and read its full context without writing",
    )
    add_common_options(task_context_parser)
    task_effort_parser = task_subparsers.add_parser(
        "effort",
        help="show an optional informational effort observation",
    )
    add_common_options(task_effort_parser)
    task_effort_parser.add_argument("task_id")
    task_show_parser = task_subparsers.add_parser(
        "show",
        help="show one task, current context, and completion history",
    )
    add_common_options(task_show_parser)
    task_show_parser.add_argument("task_id")
    task_show_parser.add_argument(
        "--audit",
        action="store_true",
        default=False,
        help="include bounded historical events, receipts, and completion details",
    )
    task_show_parser.add_argument("--collection-preparation",
        help="with --audit and --collection-submission, inspect one exact collected registration")
    task_show_parser.add_argument("--collection-submission",
        help="exact prefixed SHA-256 submission digest for collection reconciliation")
    task_checkpoint_parser = task_subparsers.add_parser(
        "checkpoint",
        help="record an optional typed continuation checkpoint",
    )
    add_common_options(task_checkpoint_parser)
    task_checkpoint_parser.add_argument("task_id")
    task_checkpoint_parser.add_argument("--summary", required=True)
    task_checkpoint_parser.add_argument("--next-action", required=True)
    task_checkpoint_parser.add_argument(
        "--unresolved-risk",
        action="append",
        default=None,
    )
    contract_companions = (
        "Only an explicitly authorized --runner-plan-action may accompany a later Contract revision. "
        "Keep metadata, status, review-tier and other edits separate."
        if runner_candidate else
        "Keep later Contract edits separate from metadata, status, review-tier and other edits."
    )
    task_edit_parser = task_subparsers.add_parser(
        "edit", help="update task state or metadata",
        epilog=(
            "Contract edits: always supply --contract-scope and --contract-acceptance together. "
            "A later semantic change also requires --contract-authority-ref (existing explicit "
            "authority) and --contract-change-reason (why the accepted boundary changed). "
            f"{contract_companions} "
            "Initial revision-zero activation instead requires an isolated --status in_progress "
            "transition from ready or blocked and no --contract-change-reason. "
            "Exact canonical content replay is write-free and does not require later authority/reason labels. "
            "For multiple operations, confirm each success before the next; preserve applied edits "
            "after a later failure and resume only the failed operation. Inspect public Task state "
            "before retrying an operation whose result is unknown."
        ),
    )
    task_edit_parser._task_edit_parser = True
    add_common_options(task_edit_parser)
    task_edit_parser.add_argument("task_id")
    task_edit_parser.add_argument("--title", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--description", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--kind", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--lane", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--order", dest="lane_order", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--priority", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--status", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--blocked-reason", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--pause-reason", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--review-tier", default=argparse.SUPPRESS)
    task_edit_parser.add_argument(
        "--verification",
        default=argparse.SUPPRESS,
        help=(
            "verification expectation "
            f"({TASK_VERIFICATION_INPUT_LIMIT:,} characters or fewer)"
        ),
    )
    task_edit_parser.add_argument("--verification-not-required", dest="verification_not_required_reason",
                                  default=argparse.SUPPRESS, metavar="REASON",
                                  help="replace verification with an explicit not-required reason")
    task_edit_parser.add_argument("--tags", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--add-note", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--reopen-reason", default=argparse.SUPPRESS)
    task_edit_parser.add_argument(
        "--review-tier-change-reason",
        default=argparse.SUPPRESS,
    )
    task_edit_parser.add_argument("--completion-commit-hash", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--completion-evidence-kind", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--completion-revision", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--completion-evidence-reason", default=argparse.SUPPRESS)
    task_edit_parser.add_argument(
        "--external-revision-approved",
        action="store_true",
        default=argparse.SUPPRESS,
    )
    task_edit_parser.add_argument("--commit-not-required", action="store_true", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--verification-complete", action="store_true", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--review-complete", action="store_true", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--contract-scope", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--contract-acceptance", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--contract-constraints", default=argparse.SUPPRESS)
    task_edit_parser.add_argument("--contract-authority-ref", default=argparse.SUPPRESS,
                                  help="stable reference to already-explicit authority; required for a later semantic change")
    task_edit_parser.add_argument("--contract-change-reason", default=argparse.SUPPRESS,
                                  help="reason for a later semantic change; distinct from its authority reference")
    task_edit_parser.add_argument(
        "--verification-procedure-from-stdin", action="store_true",
        help=("approve one inline/shared procedure without selecting it. "
              "With replace, approve and select in one read." if runner_candidate else
              "record one approved verification procedure without publishing a Runner Plan"),
    )
    add_action = task_edit_parser.add_runner_choice if runner_candidate else task_edit_parser.add_argument
    add_action(
        "--runner-plan-action",
        metavar="{replace,rebind,detach}" if runner_candidate else "{replace,rebind,detach,disable}",
        default=argparse.SUPPRESS,
        help=("Use alone, with a later Contract revision or with a change to verification text. "
              "Keep completion, reopen and evidence separate. "
              "Use replace to approve and select one inline/shared procedure from stdin. "
              "For rebind, pass the data.runner_procedure.rebind object from task show --json TASK_ID "
              "on stdin to approve and select retained steps. For an authorized change, "
              "keep version and retained. Set contract_revision and criterion_digest for the resulting Task. "
              "Use detach to clear selection without input. "
              "Only setup --runner changes project permission." if runner_candidate else
            "replace, rebind, or detach the selected Task's Runner Plan "
            "entry; disable sets global trusted_local=false while preserving "
            "entries; the first replace on an absent Plan opts the repository "
            "in with trusted_local=true; replace reads one JSON draft from "
            "stdin"
        ),
    )
    task_complete_parser = task_subparsers.add_parser(
        "complete",
        help="check or complete one task through the existing completion gate",
    )
    add_common_options(task_complete_parser)
    task_complete_parser.add_argument("task_id")
    task_complete_parser.add_argument(
        "--check",
        action="store_true",
        default=False,
        help="check completion readiness without writing",
    )
    task_complete_parser.add_argument(
        "--completion-evidence-kind",
        default=argparse.SUPPRESS,
    )
    task_complete_parser.add_argument(
        "--completion-revision",
        default=argparse.SUPPRESS,
    )
    task_complete_parser.add_argument(
        "--completion-evidence-reason",
        default=argparse.SUPPRESS,
    )
    task_complete_parser.add_argument(
        "--external-revision-approved",
        action="store_true",
        default=argparse.SUPPRESS,
    )
    task_complete_parser.add_argument(
        "--commit-not-required",
        action="store_true",
        default=argparse.SUPPRESS,
    )
    task_complete_parser.add_argument(
        "--verification-complete",
        action="store_true",
        default=argparse.SUPPRESS,
    )
    task_complete_parser.add_argument(
        "--review-complete",
        action="store_true",
        default=argparse.SUPPRESS,
    )

    handoff_parser = subparsers.add_parser("handoff", help="local handoff outbox commands")
    handoff_subparsers = handoff_parser.add_subparsers(dest="handoff_command")
    handoff_record_parser = handoff_subparsers.add_parser(
        "record",
        help="durably record one out-of-scope discovery",
    )
    add_common_options(handoff_record_parser)
    handoff_record_parser.add_argument("source_task_id")
    handoff_record_parser.add_argument("--summary", required=True)
    handoff_record_parser.add_argument("--rationale", default="")
    handoff_record_parser.add_argument("--occurrence-id", default=None)
    handoff_list_parser = handoff_subparsers.add_parser(
        "list",
        help="list bounded local handoff records",
    )
    add_common_options(handoff_list_parser)
    handoff_list_parser.add_argument(
        "--state",
        dest="states",
        action="append",
        default=None,
        help="select a handoff state; repeat to include multiple states",
    )
    handoff_list_parser.add_argument("--source-task-id", default=None)
    handoff_list_parser.add_argument("--limit", default=None)
    handoff_show_parser = handoff_subparsers.add_parser(
        "show",
        help="show one local handoff record",
    )
    add_common_options(handoff_show_parser)
    handoff_show_parser.add_argument("handoff_id")
    handoff_withdraw_parser = handoff_subparsers.add_parser(
        "withdraw",
        help="withdraw an undelivered pending handoff by explicit user request",
    )
    add_common_options(handoff_withdraw_parser)
    handoff_withdraw_parser.add_argument("handoff_id")
    handoff_withdraw_parser.add_argument("--reason", required=True)

    review_parser = subparsers.add_parser(
        "review",
        help="bounded review context and structured evidence commands",
    )
    review_subparsers = review_parser.add_subparsers(dest="review_entity")

    review_prepare_parser = review_subparsers.add_parser(
        "prepare",
        help="prepare bounded read-only review context",
    )
    add_common_options(review_prepare_parser)
    review_prepare_parser.add_argument("task_id")
    review_prepare_parser.add_argument(
        "--expected-binding",
        help="retry read-only Packet preparation against the recorded context binding",
    )
    review_prepare_parser.add_argument(
        "--verification-receipt-id",
        help="retry Packet preparation bound to the same recorded verification Receipt",
    )

    review_target_parser = review_subparsers.add_parser("target", help="review target commands")
    review_target_subparsers = review_target_parser.add_subparsers(dest="review_action")
    review_target_set_parser = review_target_subparsers.add_parser(
        "set", help="set and advance a task review target"
    )
    add_common_options(review_target_set_parser)
    review_target_set_parser.add_argument("task_id")
    review_target_set_parser.add_argument("--kind", required=True)
    review_target_set_parser.add_argument(
        "--revision",
        default=None,
        help="target revision; omit when --kind git_snapshot",
    )

    review_receipt_parser = review_subparsers.add_parser("receipt", help="review receipt commands")
    review_receipt_subparsers = review_receipt_parser.add_subparsers(dest="review_action")
    review_receipt_add_parser = review_receipt_subparsers.add_parser(
        "add", help="record a sanitized review receipt"
    )
    add_common_options(review_receipt_add_parser)
    review_receipt_add_parser.add_argument("task_id")
    review_receipt_add_parser.add_argument(
        "--reviewer",
        required=True,
        help=(
            "current-generation stored distinctness key; distinct strings do "
            "not prove reviewer identity, independence, or authenticated "
            "provenance"
        ),
    )
    review_receipt_add_parser.add_argument("--kind", required=True)
    review_receipt_add_parser.add_argument("--verdict", required=True)
    review_receipt_add_parser.add_argument("--summary", default="")
    review_receipt_add_parser.add_argument("--user-approved", action="store_true")
    review_receipt_add_parser.add_argument("--reviewer-class", default=None)
    review_receipt_add_parser.add_argument("--model-state", default=None)
    review_receipt_add_parser.add_argument("--declared-model-id", default=None)
    review_receipt_add_parser.add_argument("--skill-state", default=None)
    review_receipt_add_parser.add_argument("--declared-skill-id", default=None)
    review_receipt_add_parser.add_argument("--declared-skill-version", default=None)
    review_receipt_add_parser.add_argument(
        "--review-profile",
        dest="review_profiles",
        action="append",
        default=None,
    )
    review_receipt_add_parser.add_argument(
        "--review-lens",
        dest="review_lenses",
        action="append",
        default=None,
    )
    review_receipt_add_parser.add_argument("--context-relation", default=None)
    review_receipt_add_parser.add_argument(
        "--review-method",
        dest="review_methods",
        action="append",
        default=None,
    )

    review_result_parser = review_subparsers.add_parser("result", help="structured review result commands")
    review_result_subparsers = review_result_parser.add_subparsers(dest="review_action")
    review_result_add_parser = review_result_subparsers.add_parser(
        "add",
        help="atomically record review receipts and findings from UTF-8 JSON stdin",
        description=(
            "Record a version-1 JSON document or an array of complete documents "
            "for one Task, Contract revision, "
            "and exact review target. Read at most 256 KiB from stdin; "
            "record all receipts and findings or none."
        ),
    )
    add_common_options(review_result_add_parser)
    review_result_add_parser.add_argument("task_id")
    review_result_add_parser.add_argument(
        "--user-approved-reviewer",
        dest="user_approved_reviewers",
        action="append",
        default=[],
        help="explicit current user approval for this Tier-2 self-review PASS reviewer only",
    )

    review_finding_parser = review_subparsers.add_parser("finding", help="review finding commands")
    review_finding_subparsers = review_finding_parser.add_subparsers(dest="review_action")
    review_finding_add_parser = review_finding_subparsers.add_parser(
        "add", help="record a sanitized review finding"
    )
    add_common_options(review_finding_add_parser)
    review_finding_add_parser.add_argument("task_id")
    review_finding_add_parser.add_argument("--receipt-id", required=True)
    review_finding_add_parser.add_argument("--severity", required=True)
    review_finding_add_parser.add_argument("--summary", required=True)
    review_finding_resolve_parser = review_finding_subparsers.add_parser(
        "resolve", help="resolve a review finding while preserving its history"
    )
    add_common_options(review_finding_resolve_parser)
    review_finding_resolve_parser.add_argument("finding_id", nargs="?")
    review_finding_resolve_parser.add_argument("--resolution")
    review_finding_resolve_parser.add_argument("--reassessment-receipt",
        help="explicitly link each selected Finding to its actual registered same-basis successor Receipt")
    review_finding_resolve_parser.add_argument(
        "--from-stdin", action="store_true", default=False,
        help="resolve explicit selected Finding groups atomically from UTF-8 JSON stdin",
    )

    verification_parser = subparsers.add_parser(
        "verification",
        help="verification evidence commands",
    )
    verification_subparsers = verification_parser.add_subparsers(
        dest="verification_entity"
    )
    verification_receipt_parser = verification_subparsers.add_parser(
        "receipt",
        help="verification receipt commands",
    )
    verification_receipt_subparsers = verification_receipt_parser.add_subparsers(
        dest="verification_action"
    )
    verification_receipt_add_parser = verification_receipt_subparsers.add_parser(
        "add",
        help="record sanitized verification evidence",
    )
    add_common_options(verification_receipt_add_parser)
    verification_receipt_add_parser.add_argument("task_id")
    verification_receipt_add_parser.add_argument(
        "--from-stdin", action="store_true",
        help="record one fixed version-1 UTF-8 JSON result from stdin instead of the four result options",
    )
    verification_receipt_add_parser.add_argument("--result")
    verification_receipt_add_parser.add_argument("--duration-ms")
    verification_receipt_add_parser.add_argument("--scope-coverage")
    verification_receipt_add_parser.add_argument(
        "--expected-target-generation",
    )

    return parser
