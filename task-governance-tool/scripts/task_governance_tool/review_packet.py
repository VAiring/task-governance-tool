"""Bounded, read-only review packet preparation."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any

from task_governance_tool.completion import (
    CompletionEvidenceError,
    FULL_GIT_OBJECT_ID,
    resolve_git_commit,
)
from task_governance_tool.contracts import read_current_contract
from task_governance_tool.git_snapshot import (
    GitSnapshotError,
    capture_git_snapshot,
    parse_commit_tree_and_parents,
    run_git_bytes,
    split_nul_records,
)
from task_governance_tool.reviews import (
    DIFF_FINGERPRINT,
    REVIEW_TARGET_KINDS,
    ReviewEvidenceError,
    validate_stored_review_target,
)
from task_governance_tool.storage import (
    DatabaseTarget,
    StorageError,
    connect_initialized_readonly,
    current_schema_version,
    stored_task_verification_limit,
    validate_task_review_storage,
)
from task_governance_tool.tasks import (
    TaskRepositoryError,
    read_internal_task,
    row_to_show_task,
)
from task_governance_tool.review_packet_binding import review_packet_binding
from task_governance_tool.review_results import (
    review_result_instructions,
    review_result_template,
)
from task_governance_tool.task_values import (
    STATUSES,
    TEXT_LIMITS,
    TaskValidationError,
    reject_private_or_raw_content,
    validate_choice,
    validate_review_tier,
    validate_sqlite_int64,
    validate_task_id,
    validate_text,
)
from task_governance_tool.verification_receipts import (
    _validated_packet_receipt_snapshot,
    require_packet_verification_receipt,
    validate_verification_receipt_id,
)


REVIEW_PACKET_MAX_BYTES = 32_768
REVIEW_PACKET_MAX_PATHS = 100
REVIEW_PACKET_MAX_PATH_BYTES = 240
REVIEW_PACKET_MAX_AGGREGATE_PATH_BYTES = 16_384
REVIEW_PACKET_MAX_GIT_SUBPROCESSES = 10

REVIEW_FOCUS = (
    "Contract compliance",
    "state-transition and completion-gate integrity",
    "privacy and target-project safety",
    "verification sufficiency and regression risk",
    "performance as input or history grows: trace repeated reads, validation and full scans in the changed operation",
)
# Retain this exact focus for preparations that already bind it to a request.
SNAPSHOT_EXPORT_FOCUS = (
    "If the fixed reader or live Git is inaccessible, read the saved Packet and the "
    "owner-supplied ../material.json relative to its directory, when available. "
    "Independently verify the Task and generation, base commit and tree, stage-0 "
    "fingerprint, complete changed paths, diffs and required source blobs. Report "
    "inaccessible live evidence. A confirmed mismatch or insufficient material precludes PASS."
)


def snapshot_export_packet_digest(packet, packet_digest):
    """An issued Packet opts into the export instructions when it carries this focus."""
    if packet["review_target"]["kind"] == "git_snapshot" and SNAPSHOT_EXPORT_FOCUS in packet["review_focus"]:
        return packet_digest
    return None


TARGET_INSPECTION_FOCUS = {
    "git_snapshot": (
        "Exact target: inspect only the matching stage-0 index against "
        "review_target.base_revision, using the cached diff and index blobs; "
        "exclude unstaged and untracked worktree content"
    ),
    "git_commit": (
        "Exact target: inspect review_target.value as the canonical commit "
        "against its first parent, or the empty tree for a root commit, and "
        "read that commit's tree and blobs rather than ambient HEAD or "
        "worktree content"
    ),
    "diff_fingerprint": (
        "Exact target: do not return PASS unless the orchestrator provides "
        "the exact review material plus evidence binding it to "
        "review_target.value; the fingerprint alone cannot retrieve content"
    ),
    "external_revision": (
        "Exact target: do not return PASS unless exact external material is "
        "bound to review_target.value; taskgov does not retrieve external "
        "artifacts"
    ),
}
REQUIRED_OUTPUT = (
    "Return one version-1 JSON result by completing result_template "
    "according to result_instructions",
)


def independent_reviewer_view(packet: dict[str, Any]) -> dict[str, Any]:
    """Project an already validated full Packet for an explicitly assigned role.

    No inference from tier, no mutation of delivery data or unfinished claims.
    This is display only; save/submit continue to consume the full Packet.
    """
    return {
        **{key: value for key, value in packet.items() if key != "receipt_command"},
        "result_instructions": review_result_instructions(independent=True),
    }

MISSING_TARGET_MESSAGE = (
    "review target is required before preparing a review packet"
)
STALE_PACKET_MESSAGE = "review context changed while preparing the packet"
UNSAFE_PATH_MESSAGE = "review packet contains an unsafe project path"
OVERSIZED_PACKET_MESSAGE = "review packet exceeds the supported size"
WINDOWS_DRIVE_PATH = re.compile(r"[A-Za-z]:")


@dataclass
class ReviewPacketError(Exception):
    code: str
    message: str

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class ReviewPacketBasis:
    task: dict[str, Any] = field(repr=False)
    contract: dict[str, Any] = field(repr=False)
    review_target: dict[str, Any] = field(repr=False)
    stability_token: tuple[Any, ...] = field(repr=False)
    internal_task: dict[str, Any] = field(repr=False, default_factory=dict)
    verification_evidence: dict[str, Any] | None = field(repr=False, default=None)
    preparation_binding: str = field(repr=False, default="")
    review_session_context: dict[str, Any] | None = field(repr=False, default=None)


def packet_error(code: str, message: str) -> ReviewPacketError:
    return ReviewPacketError(code=code, message=message)


def _stored_context_error(exc: Exception) -> ReviewPacketError:
    return packet_error("internal_error", "stored review context is invalid")


def _read_basis(
    target: DatabaseTarget,
    task_id: str,
    *,
    revalidation: bool,
    connection: sqlite3.Connection | None = None,
    verification_receipt_id: str | None = None,
    include_verification: bool = False,
    runner_selection=None,
    continuation_id=None,
) -> ReviewPacketBasis:
    from .review_wait_runtime.review_wait_repository import review_read

    try:
        manager = (
            nullcontext(connection)
            if connection is not None
            else review_read(connect_initialized_readonly(target, operation_local=True))
        )
        with manager as active_connection:
            stored = read_internal_task(
                active_connection,
                target.project.project_id,
                task_id,
            )
            if stored is None:
                if revalidation:
                    raise packet_error(
                        "review_packet_stale",
                        STALE_PACKET_MESSAGE,
                    )
                raise TaskRepositoryError("not_found", "task was not found")

            validate_task_review_storage(active_connection, project_id=target.project.project_id,
                task_id=task_id, source_schema_version=current_schema_version(active_connection))
            target_kind = str(stored["review_target_kind"])
            if not target_kind:
                if revalidation:
                    raise packet_error(
                        "review_packet_stale",
                        STALE_PACKET_MESSAGE,
                    )
                raise packet_error(
                    "review_target_missing",
                    MISSING_TARGET_MESSAGE,
                )

            task = {
                "task_id": validate_task_id(stored["task_id"]),
                "title": validate_text(
                    "title",
                    stored["title"],
                    required=True,
                    limit=TEXT_LIMITS["title"],
                ),
                "status": validate_choice(
                    "status",
                    stored["status"],
                    STATUSES,
                    "invalid_status",
                ),
                "verification": validate_text(
                    "verification",
                    stored["verification"],
                    limit=stored_task_verification_limit(
                        current_schema_version(active_connection)
                    ),
                ),
                "verification_not_required_reason": validate_text(
                    "verification_not_required_reason",
                    stored.get("verification_not_required_reason", ""), limit=1000,
                ),
                "review_tier": validate_review_tier(
                    stored["review_tier"],
                ),
            }
            if (
                str(stored["project_id"]) != target.project.project_id
                or task["task_id"] != task_id
            ):
                raise ValueError("stored task identity mismatch")

            current_contract = read_current_contract(
                active_connection,
                project_id=target.project.project_id,
                task_id=task_id,
                current_revision=stored["current_contract_revision"],
            )
            contract = {
                "revision": current_contract["revision"],
                "scope": current_contract["scope"],
                "acceptance": current_contract["acceptance"],
                "constraints": current_contract["constraints"],
                "authority_ref": current_contract["authority_ref"],
            }

            normalized_kind = validate_choice(
                "review_target_kind",
                target_kind,
                REVIEW_TARGET_KINDS,
                "invalid_review_evidence",
            )
            target_value = validate_text(
                "review_target_value",
                stored["review_target_value"],
                required=True,
                limit=TEXT_LIMITS["review_target_value"],
            )
            base_revision = validate_text(
                "review_target_base_revision",
                stored["review_target_base_revision"],
                limit=128,
            )
            generation = validate_sqlite_int64(
                stored["review_target_generation"],
                field="review_target_generation",
            )
            if generation <= 0:
                raise ValueError("review target generation must be positive")

            validate_stored_review_target(stored)
            # The final Packet read may bind an ID and display a summary from
            # the same validated Receipt set. Initial and standalone reads stay fresh.
            verified = (
                _validated_packet_receipt_snapshot(active_connection, task=stored)
                if verification_receipt_id is not None and include_verification else None
            )
            if verification_receipt_id is not None:
                require_packet_verification_receipt(
                    active_connection, task=stored, receipt_id=verification_receipt_id,
                    _validated_snapshot=verified,
                )
            if normalized_kind == "git_commit":
                if (
                    FULL_GIT_OBJECT_ID.fullmatch(target_value) is None
                    or set(target_value) == {"0"}
                ):
                    raise ValueError("stored Git commit target is invalid")
            elif (
                normalized_kind == "diff_fingerprint"
                and DIFF_FINGERPRINT.fullmatch(target_value) is None
            ):
                raise ValueError("stored diff fingerprint target is invalid")

            review_target = {
                "kind": normalized_kind,
                "value": target_value,
                "base_revision": base_revision,
                "generation": generation,
            }
            stability_token = (
                target.project.project_id,
                task_id,
                contract["revision"],
                review_target["kind"],
                review_target["value"],
                review_target["base_revision"],
                review_target["generation"],
                stored.get("review_target_artifact_manifest_id"),
            )
            session_context = None
            if current_schema_version(active_connection) >= 25:
                from task_governance_tool.task_ownership import read_basis
                ownership = read_basis(active_connection, project_id=target.project.project_id, task_id=task_id)
                session_context = {"version": 1, "project_id": target.project.project_id,
                                   "execution_id": ownership.execution_id}
                stability_token += (ownership.execution_id,)
                if current_schema_version(active_connection) >= 29:
                    from task_governance_tool.review_continuation_repository import packet_context
                    continued_context = packet_context(active_connection, task=stored, preparing_id=continuation_id)
                    if continued_context is not None:
                        session_context = continued_context
                    # A new pending round cannot race Packet construction even
                    # though Task material and target generation stay unchanged.
                    stability_token += (json.dumps(continued_context, sort_keys=True, separators=(",", ":")),)
            packet_basis = ReviewPacketBasis(
                task=task,
                contract=contract,
                review_target=review_target,
                stability_token=stability_token,
                internal_task=dict(stored),
                verification_evidence=(
                    _review_verification(active_connection, stored, runner_selection,
                                         _validated_snapshot=verified)
                    if include_verification else None
                ),
                review_session_context=session_context,
                preparation_binding=review_packet_binding(
                    row_to_show_task(stored), current_contract["revision"],
                ),
            )
            if include_verification and session_context is not None:
                from .review_finalization_capture import record_packet_proof
                record_packet_proof(active_connection, target, stored, ownership, packet_basis, runner_selection)
            return packet_basis
    except ReviewPacketError:
        raise
    except StorageError as exc:
        if revalidation and exc.code == "project_mismatch":
            raise packet_error(
                "review_packet_stale",
                STALE_PACKET_MESSAGE,
            ) from exc
        raise
    except TaskRepositoryError as exc:
        if revalidation:
            raise packet_error(
                "review_packet_stale",
                STALE_PACKET_MESSAGE,
            ) from exc
        raise
    except TaskValidationError as exc:
        if exc.code.startswith("review_continuation_"):
            raise packet_error(exc.code, "review continuation context is unavailable") from exc
        if revalidation:
            raise packet_error("review_packet_stale", STALE_PACKET_MESSAGE) from exc
        raise _stored_context_error(exc) from exc
    except (
        ReviewEvidenceError,
        KeyError,
        TypeError,
        ValueError,
    ) as exc:
        if revalidation:
            raise packet_error(
                "review_packet_stale",
                STALE_PACKET_MESSAGE,
            ) from exc
        raise _stored_context_error(exc) from exc


def _observe_git_snapshot(
    target: DatabaseTarget,
    review_target: dict[str, Any],
) -> tuple[bytes, ...]:
    try:
        snapshot = capture_git_snapshot(target.project.canonical_repo)
    except GitSnapshotError as exc:
        raise packet_error(exc.code, exc.message) from exc
    if (
        snapshot.base_revision != review_target["base_revision"]
        or snapshot.fingerprint != review_target["value"]
    ):
        raise packet_error(
            "review_target_mismatch",
            "current Git snapshot does not match the stored review target",
        )
    return snapshot.changed_paths


def _observe_git_commit(
    target: DatabaseTarget,
    review_target: dict[str, Any],
) -> tuple[bytes, ...]:
    try:
        canonical_commit = resolve_git_commit(
            target.project.canonical_repo,
            review_target["value"],
        )
    except CompletionEvidenceError as exc:
        raise packet_error(
            exc.code,
            "Git review target could not be resolved as an existing commit",
        ) from exc
    if canonical_commit != review_target["value"]:
        raise packet_error(
            "invalid_review_evidence",
            "stored Git review target is not canonical",
        )

    try:
        commit_payload = run_git_bytes(
            target.project.canonical_repo,
            ["cat-file", "commit", canonical_commit],
            code="invalid_review_evidence",
            field="review_target_value",
            message="Git review target could not be inspected",
        )
        _, parents = parse_commit_tree_and_parents(
            commit_payload,
            object_id_length=len(canonical_commit),
            code="invalid_review_evidence",
            field="review_target_value",
            message="Git review target topology is unsupported",
        )
        arguments = [
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            "-z",
            "--no-renames",
            "--no-ext-diff",
        ]
        if parents:
            arguments.extend([parents[0], canonical_commit, "--"])
        else:
            arguments.extend(["--root", canonical_commit, "--"])
        payload = run_git_bytes(
            target.project.canonical_repo,
            arguments,
            code="invalid_review_evidence",
            field="review_target_value",
            message="Git review target changes could not be inspected",
        )
        return tuple(
            split_nul_records(
                payload,
                code="invalid_review_evidence",
                field="review_target_value",
                message="Git review target change output is malformed",
            )
        )
    except GitSnapshotError as exc:
        raise packet_error(exc.code, exc.message) from exc


def _observe_target(
    target: DatabaseTarget,
    review_target: dict[str, Any],
) -> tuple[bool, tuple[bytes, ...]]:
    kind = review_target["kind"]
    if kind == "git_snapshot":
        return True, _observe_git_snapshot(target, review_target)
    if kind == "git_commit":
        return True, _observe_git_commit(target, review_target)
    return False, ()


def _decode_safe_project_path(raw_path: bytes) -> str:
    try:
        path = raw_path.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise packet_error(
            "review_packet_path_unsafe",
            UNSAFE_PATH_MESSAGE,
        ) from exc
    parts = path.split("/")
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or WINDOWS_DRIVE_PATH.match(path) is not None
        or any(part in {"", ".", ".."} for part in parts)
        or any(
            unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
            for character in path
        )
    ):
        raise packet_error(
            "review_packet_path_unsafe",
            UNSAFE_PATH_MESSAGE,
        )
    try:
        reject_private_or_raw_content("review_packet_path", path)
    except TaskValidationError as exc:
        raise packet_error(
            "review_packet_path_unsafe",
            UNSAFE_PATH_MESSAGE,
        ) from exc
    return path


def project_changed_paths(
    raw_paths: tuple[bytes, ...] | list[bytes],
) -> tuple[list[str], int, bool]:
    ordered = sorted(raw_paths)
    if any(left == right for left, right in zip(ordered, ordered[1:])):
        raise packet_error(
            "invalid_review_evidence",
            "Git review target contains duplicate changed paths",
        )

    decoded = [
        (raw_path, _decode_safe_project_path(raw_path))
        for raw_path in ordered
    ]
    retained: list[str] = []
    retained_bytes = 0
    for raw_path, path in decoded:
        if (
            len(retained) >= REVIEW_PACKET_MAX_PATHS
            or len(raw_path) > REVIEW_PACKET_MAX_PATH_BYTES
            or (
                retained_bytes + len(raw_path)
                > REVIEW_PACKET_MAX_AGGREGATE_PATH_BYTES
            )
        ):
            continue
        retained.append(path)
        retained_bytes += len(raw_path)
    total = len(decoded)
    return retained, total, len(retained) != total


def _review_verification(connection, task, runner_selection, *, _validated_snapshot=None):
    from task_governance_tool.review_verification import read_review_verification
    return read_review_verification(connection, task=task, runner_selection=runner_selection,
                                    _validated_snapshot=_validated_snapshot)


def prepare_review_packet(
    target: DatabaseTarget,
    task_id: Any,
    *,
    initial_connection: sqlite3.Connection | None = None,
    verification_receipt_id: Any = None,
    expected_binding: Any = None,
    _continuation_id: str | None = None,
    require_observed_git: bool = False,
    _runner_selection=None,
    _observe_local_basis=None,
) -> dict[str, Any]:
    normalized_task_id = validate_task_id(task_id)
    if _runner_selection is not None and (expected_binding is None or not require_observed_git):
        raise packet_error("invalid_review_evidence", "invalid review preparation binding")
    if expected_binding is not None and (
        not isinstance(expected_binding, str)
        or DIFF_FINGERPRINT.fullmatch(expected_binding) is None
        or verification_receipt_id is not None
    ):
        raise packet_error("invalid_review_evidence", "invalid review preparation binding")
    receipt_id = (
        validate_verification_receipt_id(verification_receipt_id)
        if verification_receipt_id is not None else None
    )
    basis = _read_basis(
        target,
        normalized_task_id,
        revalidation=expected_binding is not None,
        connection=initial_connection,
        verification_receipt_id=receipt_id,
        continuation_id=_continuation_id,
    )
    if initial_connection is not None:
        initial_connection.close()
    if expected_binding is not None and basis.preparation_binding != expected_binding:
        raise packet_error("review_packet_stale", STALE_PACKET_MESSAGE)

    # Reuse the existing no-launch selector outside SQLite, only for a live
    # Runner target. Its current-basis check is repeated by the evidence reader.
    runner_selection = _runner_selection
    if (runner_selection is None and basis.internal_task.get("status") != "done"
            and basis.internal_task.get("review_target_runner_basis_version") == 2):
        from task_governance_tool.verification_runner_selection import select_current_verification_runner_basis
        runner_selection = select_current_verification_runner_basis(
            target, task=basis.internal_task, require_observed_git=require_observed_git,
        )

    observation_error: ReviewPacketError | None = None
    changed_paths_available = False
    raw_paths: tuple[bytes, ...] = ()
    try:
        changed_paths_available, raw_paths = _observe_target(
            target,
            basis.review_target,
        )
    except ReviewPacketError as exc:
        observation_error = exc

    current = _read_basis(
        target,
        normalized_task_id,
        revalidation=True,
        verification_receipt_id=receipt_id,
        include_verification=True,
        runner_selection=runner_selection,
        continuation_id=_continuation_id,
    )
    if (current.stability_token != basis.stability_token
            or current.preparation_binding != basis.preparation_binding) or (
        expected_binding is not None and current.preparation_binding != expected_binding
    ):
        raise packet_error(
            "review_packet_stale",
            STALE_PACKET_MESSAGE,
        )
    if observation_error is not None:
        raise observation_error
    if _observe_local_basis is not None:
        _observe_local_basis(current, runner_selection)

    changed_paths, changed_paths_total, changed_paths_truncated = (
        project_changed_paths(raw_paths)
        if changed_paths_available
        else ([], 0, False)
    )
    receipt_command = (
        f"taskgov review result add {normalized_task_id} --json"
    )
    return {
        "task": basis.task,
        "contract": basis.contract,
        "review_target": basis.review_target,
        "verification_evidence": current.verification_evidence,
        **({"review_session_context": basis.review_session_context} if basis.review_session_context is not None else {}),
        "changed_paths_available": changed_paths_available,
        "changed_paths": changed_paths,
        "changed_paths_total": changed_paths_total,
        "changed_paths_truncated": changed_paths_truncated,
        "review_focus": [
            *REVIEW_FOCUS,
            *([SNAPSHOT_EXPORT_FOCUS] if basis.review_target["kind"] == "git_snapshot" else []),
            TARGET_INSPECTION_FOCUS[basis.review_target["kind"]],
        ],
        "required_output": list(REQUIRED_OUTPUT),
        "result_template": review_result_template(
            normalized_task_id, basis.contract["revision"], basis.review_target,
        ),
        "result_instructions": review_result_instructions(),
        "receipt_command": receipt_command,
    }


def _quoted(value: Any) -> str:
    return (
        json.dumps(str(value), ensure_ascii=False)
        .replace("\u0085", "\\u0085")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def format_review_packet_text(data: dict[str, Any]) -> str:
    task = data["task"]
    contract = data["contract"]
    target = data["review_target"]
    if data["changed_paths_available"]:
        changed_path_summary = (
            f"{len(data['changed_paths'])}/{data['changed_paths_total']}"
            + (" (truncated)" if data["changed_paths_truncated"] else "")
        )
        changed_path_lines = [
            f"- {path}" for path in data["changed_paths"]
        ]
    else:
        changed_path_summary = "unavailable"
        changed_path_lines = []

    lines = [
        (
            f"Task: {task['task_id']} | {_quoted(task['title'])} "
            f"| review_tier={task['review_tier']}"
        ),
        f"Status: {task['status']}",
        f"Verification: {_quoted(task['verification'])}",
        f"Verification not required reason: {_quoted(task['verification_not_required_reason'])}",
        f"Contract revision: {contract['revision']}",
        f"Scope: {_quoted(contract['scope'])}",
        f"Acceptance: {_quoted(contract['acceptance'])}",
        f"Constraints: {_quoted(contract['constraints'])}",
        f"Authority reference: {_quoted(contract['authority_ref'])}",
        (
            f"Review target: kind={target['kind']} "
            f"value={_quoted(target['value'])} "
            f"base_revision={_quoted(target['base_revision'])} "
            f"generation={target['generation']}"
        ),
        f"Changed paths: {changed_path_summary}",
        *changed_path_lines,
        "Review focus:",
        *(f"- {item}" for item in data["review_focus"]),
        "Required output:",
        *(f"- {item}" for item in data["required_output"]),
        "Result template (unfinished; complete before registration):",
        json.dumps(data["result_template"], ensure_ascii=True, separators=(",", ":")),
        "Result instructions:",
        *(f"- {item}" for item in data["result_instructions"]),
        f"Receipt command: {data['receipt_command']}",
    ]
    if "verification_evidence" in data:
        lines.append("Verification evidence (point-in-time): " + json.dumps(
            data["verification_evidence"], ensure_ascii=True, separators=(",", ":")))
    return "\n".join(lines)
