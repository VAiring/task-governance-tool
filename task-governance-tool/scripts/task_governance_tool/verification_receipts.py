"""Caller-attested verification Receipt validation, gates, and projections."""

from __future__ import annotations

from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool import task_ownership

import re
import secrets
import sqlite3
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Mapping

from task_governance_tool.completion import FULL_GIT_OBJECT_ID
from task_governance_tool.evidence_ledger import (
    EvidenceSource,
    TargetCaptureBinding,
    build_evidence_reference,
)
from task_governance_tool.reviews import DIFF_FINGERPRINT
from task_governance_tool.verification_receipt_repository import (
    insert_verification_receipt_locked,
    read_verification_receipt_snapshot,
    verification_command_label_is_summary,
)
from task_governance_tool.evidence_repository import (
    persist_evidence_reference_locked,
)
from task_governance_tool.storage import (
    SCHEMA_VERSION,
    CompletionCycle,
    DatabaseTarget,
    ProjectIdentity,
    StorageError,
    begin_initialized_write,
    completion_history_inconsistent,
    stored_task_verification_limit,
    verification_expectation_digest,
)
from task_governance_tool.verification_runner_repository import (
    require_current_verification_runner_selection,
)
from task_governance_tool.verification_runner import (
    VerificationRunnerGateSelection,
)
from task_governance_tool.tasks import (
    TaskRepositoryError,
    read_internal_task,
)
from task_governance_tool.task_values import (
    SQLITE_INT64_MAX,
    TaskValidationError,
    validate_sqlite_int64,
    validate_task_id,
    validate_text,
)


VERIFICATION_RECEIPT_ID_PATTERN = re.compile(
    r"^tg_verification_receipt_[0-9a-f]{16}$"
)
VERIFICATION_RESULTS = ("pass", "fail", "timeout")
VERIFICATION_COVERAGE = ("full", "partial")
VERIFICATION_ACTIVE_STATUSES = {"in_progress", "review_pending"}
PUBLIC_VERIFICATION_RECEIPT_FIELDS = (
    "verification_receipt_id",
    "project_id",
    "task_id",
    "contract_revision",
    "verification_subject",
    "result",
    "duration_ms",
    "scope_coverage",
    "source_revision",
    "created_at",
)
STORED_RECEIPT_MESSAGE = "stored verification evidence is inconsistent"
INTERNAL_VERIFICATION_SUBJECT_LABEL = "taskgov-owned-verification-subject-v1"
AUTHORITY_SNAPSHOT_ID_PATTERN = re.compile(
    r"^tg_authority_snapshot_[0-9a-f]{16}$"
)
CONTRACT_CRITERION_ID_PATTERN = re.compile(
    r"^tg_contract_criterion_[0-9a-f]{16}$"
)
RunnerSelectionProvider = Callable[
    [Mapping[str, Any]],
    VerificationRunnerGateSelection | None,
]


@dataclass
class VerificationReceiptError(Exception):
    code: str
    message: str
    field: str | None = None

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class VerificationReceiptInput:
    result: str
    duration_ms: int
    scope_coverage: str
    expected_target_generation: int


@dataclass(frozen=True)
class VerificationReceiptResult:
    receipt: dict[str, Any]


@dataclass
class TaskShowVerificationDetails:
    """Show-only exact-current Receipt context after existing validation."""

    receipt: dict[str, Any] | None = None


@dataclass(frozen=True)
class VerificationGate:
    required: bool
    satisfied: bool
    blocking_code: str | None
    qualifying_receipt_id: str | None
    verification_basis_kind: str | None = None
    verification_runner_observation_id: str | None = None

    def to_public(self) -> dict[str, Any]:
        return {
            "required": self.required,
            "satisfied": self.satisfied,
            "blocking_code": self.blocking_code,
            "qualifying_receipt_id": self.qualifying_receipt_id,
        }


def _error(code: str, message: str, field: str | None = None) -> VerificationReceiptError:
    return VerificationReceiptError(code=code, message=message, field=field)


def _invalid_stored() -> VerificationReceiptError:
    return _error("invalid_verification_evidence", STORED_RECEIPT_MESSAGE)


def _normalize_choice(
    value: Any,
    *,
    field: str,
    allowed: tuple[str, ...],
    message: str,
) -> str:
    if not isinstance(value, str) or value.strip() not in allowed:
        raise _error("invalid_verification_evidence", message, field)
    return value.strip()


def _normalize_integer(
    value: Any,
    *,
    field: str,
    positive: bool,
    message: str,
) -> int:
    try:
        number = validate_sqlite_int64(value, field=field)
    except TaskValidationError as exc:
        raise _error("invalid_verification_evidence", message, field) from exc
    if number < (1 if positive else 0) or number > SQLITE_INT64_MAX:
        raise _error("invalid_verification_evidence", message, field)
    return number


def normalize_verification_receipt_input(
    *,
    result: Any,
    duration_ms: Any,
    scope_coverage: Any,
    expected_target_generation: Any,
) -> VerificationReceiptInput:
    """Validate caller values in the fixed public fail-fast order."""

    normalized_result = _normalize_choice(
        result,
        field="result",
        allowed=VERIFICATION_RESULTS,
        message="result must be one of pass, fail, or timeout",
    )
    normalized_duration = _normalize_integer(
        duration_ms,
        field="duration_ms",
        positive=False,
        message="duration_ms must be a nonnegative signed-64-bit integer",
    )
    normalized_coverage = _normalize_choice(
        scope_coverage,
        field="scope_coverage",
        allowed=VERIFICATION_COVERAGE,
        message="scope_coverage must be full or partial",
    )
    normalized_generation = _normalize_integer(
        expected_target_generation,
        field="expected_target_generation",
        positive=True,
        message="expected_target_generation must be a positive signed-64-bit integer",
    )
    return VerificationReceiptInput(
        result=normalized_result,
        duration_ms=normalized_duration,
        scope_coverage=normalized_coverage,
        expected_target_generation=normalized_generation,
    )


def _stored_integer(value: Any, *, positive: bool = False) -> int:
    if type(value) is not int or value < (1 if positive else 0) or value > SQLITE_INT64_MAX:
        raise _invalid_stored()
    return value


def _stored_text(value: Any, *, field: str, required: bool, limit: int) -> str:
    try:
        text = validate_text(field, value, required=required, limit=limit)
    except TaskValidationError as exc:
        raise _invalid_stored() from exc
    return text


def _source_revision_from_values(
    *,
    kind: Any,
    value: Any,
    base_revision: Any,
    generation: Any,
    allow_missing: bool,
) -> dict[str, Any] | None:
    if not all(isinstance(item, str) for item in (kind, value, base_revision)):
        raise _invalid_stored()
    target_kind = str(kind)
    target_value = str(value)
    target_base = str(base_revision)
    target_generation = _stored_integer(generation)
    if not target_kind:
        if target_value or target_base:
            raise _invalid_stored()
        if not allow_missing or target_generation < 0:
            raise _invalid_stored()
        return None
    if target_generation <= 0 or not target_value or target_value != target_value.strip():
        raise _invalid_stored()
    if target_kind == "git_snapshot":
        if (
            DIFF_FINGERPRINT.fullmatch(target_value) is None
            or FULL_GIT_OBJECT_ID.fullmatch(target_base) is None
            or set(target_base) == {"0"}
        ):
            raise _invalid_stored()
        public_base: str | None = target_base
    elif target_kind == "git_commit":
        if (
            target_base
            or FULL_GIT_OBJECT_ID.fullmatch(target_value) is None
            or set(target_value) == {"0"}
        ):
            raise _invalid_stored()
        public_base = None
    elif target_kind == "diff_fingerprint":
        if target_base or DIFF_FINGERPRINT.fullmatch(target_value) is None:
            raise _invalid_stored()
        public_base = None
    elif target_kind == "external_revision":
        if target_base:
            raise _invalid_stored()
        _stored_text(
            target_value,
            field="review_target_value",
            required=True,
            limit=500,
        )
        public_base = None
    else:
        raise _invalid_stored()
    return {
        "kind": target_kind,
        "value": target_value,
        "base_revision": public_base,
        "generation": target_generation,
    }


def _current_verification_subject(
    task: Mapping[str, Any],
    *,
    expectation: str,
    source_revision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not expectation.strip() or source_revision is None:
        return None
    try:
        capture_version = task["review_target_capture_version"]
        snapshot_id = task["review_target_authority_snapshot_id"]
        criterion_id = task["review_target_verification_criterion_id"]
    except (KeyError, TypeError) as exc:
        raise _invalid_stored() from exc
    if type(capture_version) is not int or capture_version not in {0, 1}:
        raise _invalid_stored()
    if capture_version == 0:
        if snapshot_id is not None or criterion_id is not None:
            raise _invalid_stored()
        return None
    if (
        not isinstance(snapshot_id, str)
        or AUTHORITY_SNAPSHOT_ID_PATTERN.fullmatch(snapshot_id) is None
        or not isinstance(criterion_id, str)
        or CONTRACT_CRITERION_ID_PATTERN.fullmatch(criterion_id) is None
    ):
        raise _invalid_stored()
    return {
        "basis_version": 1,
        "kind": "task_verification_criterion",
        "authority_snapshot_id": snapshot_id,
        "verification_criterion_id": criterion_id,
        "legacy_caller_label": None,
    }


def _task_basis(
    task: Mapping[str, Any],
) -> tuple[
    str,
    int,
    str,
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    try:
        expectation = _stored_text(
            task["verification"],
            field="verification",
            required=False,
            limit=stored_task_verification_limit(SCHEMA_VERSION),
        )
        contract_revision = _stored_integer(task["current_contract_revision"])
        source_revision = _source_revision_from_values(
            kind=task["review_target_kind"],
            value=task["review_target_value"],
            base_revision=task["review_target_base_revision"],
            generation=task["review_target_generation"],
            allow_missing=True,
        )
    except (KeyError, TypeError) as exc:
        raise _invalid_stored() from exc
    return (
        expectation,
        contract_revision,
        verification_expectation_digest(expectation),
        source_revision,
        _current_verification_subject(
            task,
            expectation=expectation,
            source_revision=source_revision,
        ),
    )


def _public_receipt(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        receipt_id = str(row["verification_receipt_id"])
        project_id = str(row["project_id"])
        task_id = str(row["task_id"])
        contract_revision = _stored_integer(row["contract_revision"])
        digest = str(row["verification_expectation_digest"])
        command_label = str(row["command_label"])
        row_keys = set(row.keys())
        subject_basis = (
            _stored_integer(row["verification_subject_basis_version"])
            if "verification_subject_basis_version" in row_keys
            else 0
        )
        subject_snapshot_id = (
            row["subject_authority_snapshot_id"]
            if "subject_authority_snapshot_id" in row_keys
            else None
        )
        subject_criterion_id = (
            row["subject_verification_criterion_id"]
            if "subject_verification_criterion_id" in row_keys
            else None
        )
        result = str(row["result"])
        duration_ms = _stored_integer(row["duration_ms"])
        coverage = str(row["scope_coverage"])
        source_revision = _source_revision_from_values(
            kind=row["target_kind"],
            value=row["target_value"],
            base_revision=row["target_base_revision"],
            generation=row["target_generation"],
            allow_missing=False,
        )
        created_at = str(row["created_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid_stored() from exc
    if subject_basis == 0:
        if subject_snapshot_id is not None or subject_criterion_id is not None:
            raise _invalid_stored()
        try:
            legacy_label = _stored_text(
                command_label,
                field="command_label",
                required=True,
                limit=200,
            )
        except VerificationReceiptError:
            raise
        if not verification_command_label_is_summary(legacy_label):
            raise _invalid_stored()
        verification_subject = {
            "basis_version": 0,
            "kind": "legacy_caller_label",
            "authority_snapshot_id": None,
            "verification_criterion_id": None,
            "legacy_caller_label": legacy_label,
        }
    elif subject_basis == 1:
        if (
            command_label != INTERNAL_VERIFICATION_SUBJECT_LABEL
            or not isinstance(subject_snapshot_id, str)
            or AUTHORITY_SNAPSHOT_ID_PATTERN.fullmatch(subject_snapshot_id)
            is None
            or not isinstance(subject_criterion_id, str)
            or CONTRACT_CRITERION_ID_PATTERN.fullmatch(subject_criterion_id)
            is None
        ):
            raise _invalid_stored()
        verification_subject = {
            "basis_version": 1,
            "kind": "task_verification_criterion",
            "authority_snapshot_id": subject_snapshot_id,
            "verification_criterion_id": subject_criterion_id,
            "legacy_caller_label": None,
        }
    else:
        raise _invalid_stored()
    if (
        VERIFICATION_RECEIPT_ID_PATTERN.fullmatch(receipt_id) is None
        or not project_id
        or not task_id
        or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        or result not in VERIFICATION_RESULTS
        or coverage not in VERIFICATION_COVERAGE
        or source_revision is None
        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", created_at)
    ):
        raise _invalid_stored()
    public = {
        "verification_receipt_id": receipt_id,
        "project_id": project_id,
        "task_id": task_id,
        "contract_revision": contract_revision,
        "verification_subject": verification_subject,
        "result": result,
        "duration_ms": duration_ms,
        "scope_coverage": coverage,
        "source_revision": source_revision,
        "created_at": created_at,
    }
    if tuple(public) != PUBLIC_VERIFICATION_RECEIPT_FIELDS:
        raise AssertionError("verification Receipt public allow-list drifted")
    return public


def _snapshot_for_task(
    connection: sqlite3.Connection,
    *,
    task: Mapping[str, Any],
    project_id: str,
    task_id: str,
) -> tuple[
    Any,
    str,
    int,
    str,
    dict[str, Any] | None,
    dict[str, Any] | None,
]:
    (
        expectation,
        contract_revision,
        digest,
        source_revision,
        current_subject,
    ) = _task_basis(task)
    target = source_revision or {
        "kind": "",
        "value": "",
        "base_revision": None,
        "generation": int(task["review_target_generation"]),
    }
    snapshot = read_verification_receipt_snapshot(
        connection,
        project_id=project_id,
        task_id=task_id,
        contract_revision=contract_revision,
        verification_expectation_digest=digest,
        target_kind=str(target["kind"]),
        target_value=str(target["value"]),
        target_base_revision=str(target["base_revision"] or ""),
        target_generation=int(target["generation"]),
        recent_limit=10,
    )
    return (
        snapshot,
        expectation,
        contract_revision,
        digest,
        source_revision,
        current_subject,
    )


def _validated_rows(rows: tuple[dict[str, Any], ...]) -> tuple[dict[str, Any], ...]:
    return tuple(_public_receipt(row) for row in rows)


def _validate_snapshot_rows(
    *,
    raw_same_generation: tuple[dict[str, Any], ...],
    raw_exact: tuple[dict[str, Any], ...],
    raw_recent: tuple[dict[str, Any], ...],
    project_id: str,
    task_id: str,
    expectation: str,
    contract_revision: int,
    digest: str,
    source_revision: dict[str, Any] | None,
    current_subject: dict[str, Any] | None,
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    same_generation = _validated_rows(raw_same_generation)
    exact = _validated_rows(raw_exact)
    recent = _validated_rows(raw_recent)
    if len(same_generation) > 1 or len(exact) > 1 or len(recent) > 10:
        raise _invalid_stored()
    if not expectation.strip() and same_generation:
        raise _invalid_stored()
    for raw, public in (
        *tuple(zip(raw_same_generation, same_generation)),
        *tuple(zip(raw_exact, exact)),
        *tuple(zip(raw_recent, recent)),
    ):
        if public["project_id"] != project_id or public["task_id"] != task_id:
            raise _invalid_stored()
    for raw, public in (
        *tuple(zip(raw_same_generation, same_generation)),
        *tuple(zip(raw_exact, exact)),
    ):
        if (
            public["contract_revision"] != contract_revision
            or str(raw.get("verification_expectation_digest")) != digest
            or public["source_revision"] != source_revision
            or (
                current_subject is not None
                and public["verification_subject"] != current_subject
            )
        ):
            raise _invalid_stored()
    same_ids = tuple(
        row["verification_receipt_id"] for row in same_generation
    )
    exact_ids = tuple(row["verification_receipt_id"] for row in exact)
    if same_ids != exact_ids:
        raise _invalid_stored()
    expected_recent = tuple(
        sorted(
            recent,
            key=lambda row: (
                row["created_at"],
                row["verification_receipt_id"],
            ),
            reverse=True,
        )
    )
    if recent != expected_recent:
        raise _invalid_stored()
    return exact, recent


@dataclass(frozen=True)
class _ValidatedPacketReceiptSnapshot:
    """One Task's validated Receipt set, scoped to one Packet read transaction."""

    connection: sqlite3.Connection
    task_basis: tuple[Any, ...]
    snapshot: Any
    expectation: str
    contract_revision: int
    digest: str
    source_revision: dict[str, Any] | None
    current_subject: dict[str, Any] | None
    exact_rows: tuple[dict[str, Any], ...]
    recent_rows: tuple[dict[str, Any], ...]


def _packet_task_basis(task: Mapping[str, Any]) -> tuple[Any, ...]:
    return (str(task["project_id"]), str(task["task_id"]), str(task["status"]), *_task_basis(task))


def _validated_packet_receipt_snapshot(
    connection: sqlite3.Connection, *, task: Mapping[str, Any],
) -> _ValidatedPacketReceiptSnapshot:
    """Collect and validate once inside the final coherent Packet snapshot."""
    project_id, task_id, *_ = _packet_task_basis(task)
    snapshot, expectation, revision, digest, source, subject = _snapshot_for_task(
        connection, task=task, project_id=project_id, task_id=task_id,
    )
    exact, recent = _validate_snapshot_rows(
        raw_same_generation=tuple(snapshot.same_generation), raw_exact=tuple(snapshot.exact_current),
        raw_recent=tuple(snapshot.recent), project_id=project_id, task_id=task_id,
        expectation=expectation, contract_revision=revision, digest=digest,
        source_revision=source, current_subject=subject,
    )
    return _ValidatedPacketReceiptSnapshot(connection, _packet_task_basis(task), snapshot,
        expectation, revision, digest, source, subject, exact, recent)


def _require_packet_snapshot_context(
    connection: sqlite3.Connection, task: Mapping[str, Any],
    snapshot: _ValidatedPacketReceiptSnapshot,
) -> None:
    if (not connection.in_transaction or snapshot.connection is not connection
            or snapshot.task_basis != _packet_task_basis(task)):
        raise _invalid_stored()


def _gate_from_exact(
    *,
    expectation: str,
    source_revision: dict[str, Any] | None,
    current_subject: dict[str, Any] | None,
    exact_rows: tuple[dict[str, Any], ...],
    runner_basis_version: int = 0,
    runner_mode: str | None = None,
    runner_observation_id: str | None = None,
    allow_legacy_subject: bool = False,
    not_required_reason: str = "",
    legacy_blank: bool = False,
) -> VerificationGate:
    if not expectation.strip():
        if not not_required_reason.strip() and not legacy_blank:
            return VerificationGate(True, False, "verification_requirement_unspecified", None)
        return VerificationGate(
            False,
            True,
            None,
            None,
            verification_basis_kind="not_required",
        )
    if source_revision is None:
        return VerificationGate(True, False, "review_target_required", None)
    if current_subject is None and not allow_legacy_subject:
        return VerificationGate(True, False, "evidence_basis_stale", None)
    if runner_basis_version == 2:
        if runner_mode in {None, "stale"}:
            return VerificationGate(True, False, "evidence_basis_stale", None)
        if runner_mode == "runner_observation":
            if exact_rows or not runner_observation_id:
                raise _invalid_stored()
            return VerificationGate(
                True,
                True,
                None,
                None,
                verification_basis_kind="runner_observation",
                verification_runner_observation_id=runner_observation_id,
            )
        if runner_mode == "blocking":
            if exact_rows:
                raise _invalid_stored()
            return VerificationGate(
                True,
                False,
                "verification_receipt_blocking",
                None,
            )
        if runner_mode != "m21_fallback":
            raise _invalid_stored()
        runner_basis_version = 0
    if runner_basis_version != 0:
        raise _invalid_stored()
    if not exact_rows:
        return VerificationGate(True, False, "verification_receipt_required", None)
    if len(exact_rows) != 1:
        raise _invalid_stored()
    row = exact_rows[0]
    if row["result"] == "pass" and row["scope_coverage"] == "full":
        return VerificationGate(
            True,
            True,
            None,
            str(row["verification_receipt_id"]),
            verification_basis_kind="caller_attestation",
        )
    return VerificationGate(True, False, "verification_receipt_blocking", None)


def validate_verification_receipt_id(value: Any) -> str:
    if not isinstance(value, str) or VERIFICATION_RECEIPT_ID_PATTERN.fullmatch(value) is None:
        raise _error("invalid_verification_evidence", "verification Receipt ID is invalid")
    return value


def require_packet_verification_receipt(
    connection: sqlite3.Connection,
    *,
    task: Mapping[str, Any],
    receipt_id: str,
    _validated_snapshot: _ValidatedPacketReceiptSnapshot | None = None,
) -> dict[str, Any]:
    """Bind Packet preparation to one immutable exact-current pass/full Receipt.

    This checks the Receipt arm, not the final completion/Runner selector.
    Both Packet reads call it on their own coherent current Task basis.
    """
    if _validated_snapshot is None:
        snapshot, expectation, revision, digest, source, subject = _snapshot_for_task(
            connection, task=task, project_id=str(task["project_id"]),
            task_id=str(task["task_id"]),
        )
        exact, _recent = _validate_snapshot_rows(
            raw_same_generation=tuple(snapshot.same_generation),
            raw_exact=tuple(snapshot.exact_current), raw_recent=tuple(snapshot.recent),
            project_id=str(task["project_id"]), task_id=str(task["task_id"]),
            expectation=expectation, contract_revision=revision, digest=digest,
            source_revision=source, current_subject=subject,
        )
    else:
        _require_packet_snapshot_context(connection, task, _validated_snapshot)
        exact = _validated_snapshot.exact_rows
        subject = _validated_snapshot.current_subject
    if (
        task["status"] not in VERIFICATION_ACTIVE_STATUSES
        or subject is None
        or len(exact) != 1
        or exact[0]["verification_receipt_id"] != receipt_id
    ):
        raise _error(
            "verification_basis_stale",
            "verification Receipt no longer matches the review context",
        )
    receipt = exact[0]
    if receipt["result"] != "pass" or receipt["scope_coverage"] != "full":
        raise _error(
            "verification_receipt_blocking",
            "current verification evidence does not satisfy the required result and coverage",
        )
    return receipt


def _task_runner_basis_version(task: Mapping[str, Any]) -> int:
    """Read the closed schema-v21 Task discriminator without activating it."""

    try:
        value = task["review_target_runner_basis_version"]
    except (IndexError, KeyError):
        value = 0
    if type(value) is not int or value not in {0, 2}:
        raise _invalid_stored()
    return value


def _validated_runner_mode(
    connection: sqlite3.Connection,
    *,
    task: Mapping[str, Any],
    runner_selection: VerificationRunnerGateSelection | None,
) -> str | None:
    marker = _task_runner_basis_version(task)
    if marker == 0:
        if runner_selection is not None:
            raise _invalid_stored()
        return None
    if runner_selection is None:
        return "stale"
    try:
        project_id = str(task["project_id"])
        task_id = str(task["task_id"])
        target_generation = int(task["review_target_generation"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _invalid_stored() from exc
    if (
        runner_selection.project_id != project_id
        or runner_selection.task_id != task_id
        or runner_selection.target_generation != target_generation
    ):
        return "stale"
    if runner_selection.mode == "stale":
        return "stale"
    try:
        require_current_verification_runner_selection(
            connection,
            selection=runner_selection,
        )
    except StorageError as exc:
        if exc.code == "runner_state_invalid":
            return "stale"
        raise
    return runner_selection.mode


def _validate_done_cycle(
    task: Mapping[str, Any],
    cycle: CompletionCycle | None,
    *,
    expectation: str,
    contract_revision: int,
    digest: str,
    source_revision: dict[str, Any] | None,
    gate: VerificationGate,
) -> VerificationGate:
    if cycle is None:
        raise completion_history_inconsistent()
    if (cycle.verification_not_required_reason is not None and
        cycle.verification_not_required_reason != task.get("verification_not_required_reason")):
        raise completion_history_inconsistent()
    if cycle.verification_basis_version == 0:
        if (
            cycle.verification_expectation_digest is not None
            or cycle.verification_receipt_id is not None
            or cycle.contract_revision != contract_revision
            or cycle.verification_expectation
            != ("specified" if expectation.strip() else "unspecified")
            or cycle.review_target_kind != str(task["review_target_kind"])
            or cycle.review_target_value != str(task["review_target_value"])
            or cycle.review_target_base_revision
            != str(task["review_target_base_revision"])
            or cycle.review_target_generation
            != int(task["review_target_generation"])
        ):
            raise completion_history_inconsistent()
        return VerificationGate(False, True, None, None)
    if (
        cycle.verification_basis_version != 1
        or cycle.contract_revision != contract_revision
        or cycle.verification_expectation_digest != digest
        or cycle.verification_expectation
        != ("specified" if expectation.strip() else "unspecified")
        or cycle.review_target_kind != str(task["review_target_kind"])
        or cycle.review_target_value != str(task["review_target_value"])
        or cycle.review_target_base_revision
        != str(task["review_target_base_revision"])
        or cycle.review_target_generation != int(task["review_target_generation"])
    ):
        raise completion_history_inconsistent()
    if cycle.verification_basis_kind == "runner_observation":
        if (
            not expectation.strip()
            or cycle.evidence_basis_version != 1
            or cycle.verification_receipt_id is not None
            or not isinstance(cycle.verification_runner_observation_id, str)
            or not cycle.verification_runner_observation_id
        ):
            raise completion_history_inconsistent()
        # Storage has already revalidated the immutable graph and Bundle.
        # Historical replay never binds it to the currently installed package
        # or supplies private basis data for a new completion write.
        return VerificationGate(True, True, None, None)
    if expectation.strip():
        if (
            not gate.satisfied
            or gate.qualifying_receipt_id is None
            or cycle.verification_receipt_id != gate.qualifying_receipt_id
        ):
            raise completion_history_inconsistent()
    elif cycle.verification_receipt_id is not None:
        raise completion_history_inconsistent()
    return gate


def read_verification_evidence(
    connection: sqlite3.Connection,
    *,
    task: Mapping[str, Any],
    completion_cycle: CompletionCycle | None = None,
    runner_selection: VerificationRunnerGateSelection | None = None,
    task_show_details: TaskShowVerificationDetails | None = None,
    _validated_snapshot: _ValidatedPacketReceiptSnapshot | None = None,
) -> dict[str, Any]:
    """Return the bounded JSON-only Task-show projection."""

    project_id = str(task["project_id"])
    task_id = str(task["task_id"])
    if _validated_snapshot is None:
        (
            snapshot,
            expectation,
            contract_revision,
            digest,
            source_revision,
            current_subject,
        ) = _snapshot_for_task(
            connection, task=task, project_id=project_id, task_id=task_id,
        )
        total = _stored_integer(snapshot.total)
        exact_rows, recent_rows = _validate_snapshot_rows(
            raw_same_generation=tuple(snapshot.same_generation),
            raw_exact=tuple(snapshot.exact_current), raw_recent=tuple(snapshot.recent),
            project_id=project_id, task_id=task_id, expectation=expectation,
            contract_revision=contract_revision, digest=digest,
            source_revision=source_revision, current_subject=current_subject,
        )
    else:
        _require_packet_snapshot_context(connection, task, _validated_snapshot)
        snapshot = _validated_snapshot.snapshot
        expectation = _validated_snapshot.expectation
        contract_revision = _validated_snapshot.contract_revision
        digest = _validated_snapshot.digest
        source_revision = _validated_snapshot.source_revision
        current_subject = _validated_snapshot.current_subject
        exact_rows, recent_rows = _validated_snapshot.exact_rows, _validated_snapshot.recent_rows
        total = _stored_integer(snapshot.total)
    if total < len(exact_rows) or total < len(recent_rows):
        raise _invalid_stored()
    done = str(task["status"]) == "done"
    runner_basis_version = 0 if done else _task_runner_basis_version(task)
    runner_mode = (
        None
        if done
        else _validated_runner_mode(
            connection,
            task=task,
            runner_selection=runner_selection,
        )
    )
    gate = _gate_from_exact(
        expectation=expectation,
        source_revision=source_revision,
        current_subject=current_subject,
        exact_rows=exact_rows,
        runner_basis_version=runner_basis_version,
        runner_mode=runner_mode,
        runner_observation_id=(
            runner_selection.verification_runner_observation_id
            if runner_selection is not None
            else None
        ),
        allow_legacy_subject=done,
        not_required_reason=str(task.get("verification_not_required_reason", "")),
        legacy_blank=done or SCHEMA_VERSION < 23,
    )
    if str(task["status"]) == "done":
        gate = _validate_done_cycle(
            task,
            completion_cycle,
            expectation=expectation,
            contract_revision=contract_revision,
            digest=digest,
            source_revision=source_revision,
            gate=gate,
        )
    qualifying = sum(
        row["result"] == "pass" and row["scope_coverage"] == "full"
        for row in exact_rows
    )
    blocking = len(exact_rows) - qualifying
    if task_show_details is not None:
        task_show_details.receipt = (
            {
                key: exact_rows[0][key]
                for key in (
                    "verification_receipt_id", "result", "duration_ms",
                    "scope_coverage", "created_at",
                )
            }
            if exact_rows else None
        )
    return {
        "expectation": expectation,
        "contract_revision": contract_revision,
        "source_revision": source_revision,
        "current_verification_subject": current_subject,
        "gate": gate.to_public(),
        "counts": {
            "receipts_total": total,
            "receipts_exact_current": len(exact_rows),
            "qualifying_exact_current": qualifying,
            "blocking_exact_current": blocking,
        },
        "recent_receipts": list(recent_rows),
    }


def current_verification_gate(
    connection: sqlite3.Connection,
    *,
    task: Mapping[str, Any],
    runner_selection: VerificationRunnerGateSelection | None = None,
) -> VerificationGate:
    """Evaluate only the active completion gate from one coherent DB snapshot."""

    (
        snapshot,
        expectation,
        _revision,
        _digest,
        source_revision,
        current_subject,
    ) = _snapshot_for_task(
        connection,
        task=task,
        project_id=str(task["project_id"]),
        task_id=str(task["task_id"]),
    )
    exact_rows, _recent_rows = _validate_snapshot_rows(
        raw_same_generation=tuple(snapshot.same_generation),
        raw_exact=tuple(snapshot.exact_current),
        raw_recent=tuple(snapshot.recent),
        project_id=str(task["project_id"]),
        task_id=str(task["task_id"]),
        expectation=expectation,
        contract_revision=_revision,
        digest=_digest,
        source_revision=source_revision,
        current_subject=current_subject,
    )
    total = _stored_integer(snapshot.total)
    if total < len(exact_rows) or total < len(_recent_rows):
        raise _invalid_stored()
    return _gate_from_exact(
        expectation=expectation,
        source_revision=source_revision,
        current_subject=current_subject,
        exact_rows=exact_rows,
        not_required_reason=str(task.get("verification_not_required_reason", "")),
        runner_basis_version=_task_runner_basis_version(task),
        legacy_blank=SCHEMA_VERSION < 23,
        runner_mode=_validated_runner_mode(
            connection,
            task=task,
            runner_selection=runner_selection,
        ),
        runner_observation_id=(
            runner_selection.verification_runner_observation_id
            if runner_selection is not None
            else None
        ),
    )


def enforce_verification_gate(
    connection: sqlite3.Connection,
    *,
    task: Mapping[str, Any],
    runner_selection: VerificationRunnerGateSelection | None = None,
) -> VerificationGate:
    gate = current_verification_gate(
        connection,
        task=task,
        runner_selection=runner_selection,
    )
    if gate.blocking_code == "verification_requirement_unspecified":
        raise _error("verification_requirement_unspecified", "declare verification or an explicit not-required reason before completion")
    if gate.blocking_code == "review_target_required":
        raise _error(
            "review_target_required",
            "task completion requires a current structured review target",
            "review_target_kind",
        )
    if gate.blocking_code == "evidence_basis_stale":
        raise _error(
            "evidence_basis_stale",
            "current evidence basis must be captured again",
        )
    if gate.blocking_code == "verification_receipt_required":
        raise _error(
            "verification_receipt_required",
            "current verification evidence is required",
        )
    if gate.blocking_code == "verification_receipt_blocking":
        raise _error(
            "verification_receipt_blocking",
            "current verification evidence does not satisfy the required result and coverage",
        )
    if not gate.satisfied:
        raise _invalid_stored()
    return gate


def _validate_add_prerequisites(
    *,
    task: Mapping[str, Any],
    values: VerificationReceiptInput,
) -> tuple[
    str,
    int,
    str,
    dict[str, Any],
    dict[str, Any],
]:
    status = str(task.get("status", ""))
    if status == "done":
        raise TaskRepositoryError(
            "done_task_requires_reopen",
            "done task writes require an explicit reopen",
        )
    if status not in VERIFICATION_ACTIVE_STATUSES:
        raise _error(
            "invalid_status_transition",
            "verification evidence may be recorded only for an in-progress or review-pending task",
            "status",
        )
    try:
        expectation = _stored_text(
            task["verification"],
            field="verification",
            required=False,
            limit=stored_task_verification_limit(SCHEMA_VERSION),
        )
        contract_revision = _stored_integer(task["current_contract_revision"])
    except (KeyError, TypeError) as exc:
        raise _invalid_stored() from exc
    digest = verification_expectation_digest(expectation)
    if not expectation.strip():
        raise _error(
            "verification_expectation_required",
            "task verification must be specified before recording verification evidence",
            "verification",
        )
    try:
        source_revision = _source_revision_from_values(
            kind=task["review_target_kind"],
            value=task["review_target_value"],
            base_revision=task["review_target_base_revision"],
            generation=task["review_target_generation"],
            allow_missing=True,
        )
    except (KeyError, TypeError) as exc:
        raise _invalid_stored() from exc
    if source_revision is None:
        raise _error(
            "review_target_required",
            "set a current review target before recording verification evidence",
            "review_target_kind",
        )
    if source_revision["generation"] != values.expected_target_generation:
        raise _error(
            "verification_basis_stale",
            "verification target changed after the reported run",
            "expected_target_generation",
        )
    current_subject = _current_verification_subject(
        task,
        expectation=expectation,
        source_revision=source_revision,
    )
    if current_subject is None:
        raise _error(
            "evidence_basis_stale",
            "current evidence basis must be captured again",
        )
    return (
        expectation,
        contract_revision,
        digest,
        source_revision,
        current_subject,
    )


def _validate_add_basis(
    connection: sqlite3.Connection,
    *,
    task: Mapping[str, Any],
    project_id: str,
    task_id: str,
    values: VerificationReceiptInput,
    runner_selection: VerificationRunnerGateSelection | None = None,
) -> tuple[
    str,
    int,
    str,
    dict[str, Any],
    dict[str, Any],
    VerificationRunnerGateSelection | None,
]:
    (
        expectation,
        contract_revision,
        digest,
        source_revision,
        current_subject,
    ) = _validate_add_prerequisites(task=task, values=values)
    if (
        _validated_runner_mode(
            connection,
            task=task,
            runner_selection=runner_selection,
        )
        not in {None, "m21_fallback"}
    ):
        raise _error(
            "evidence_basis_stale",
            "current evidence basis must be captured again",
        )
    snapshot = read_verification_receipt_snapshot(
        connection,
        project_id=project_id,
        task_id=task_id,
        contract_revision=contract_revision,
        verification_expectation_digest=digest,
        target_kind=str(source_revision["kind"]),
        target_value=str(source_revision["value"]),
        target_base_revision=str(source_revision["base_revision"] or ""),
        target_generation=int(source_revision["generation"]),
        recent_limit=10,
    )
    same_generation_rows = tuple(getattr(snapshot, "same_generation", ()))
    if not same_generation_rows:
        same_generation_rows = tuple(
            row
            for row in (*snapshot.exact_current, *snapshot.recent)
            if row.get("target_generation") == source_revision["generation"]
        )
    public_same_generation = _validated_rows(same_generation_rows)
    for row in same_generation_rows:
        if (
            str(row.get("project_id")) != project_id
            or str(row.get("task_id")) != task_id
            or int(row.get("contract_revision", -1)) != contract_revision
            or str(row.get("verification_expectation_digest")) != digest
            or _public_receipt(row)["source_revision"] != source_revision
        ):
            raise _invalid_stored()
    if public_same_generation:
        raise _error(
            "verification_receipt_already_recorded",
            "verification evidence is already recorded for the current target",
        )
    return (
        expectation,
        contract_revision,
        digest,
        source_revision,
        current_subject,
        runner_selection,
    )


def add_verification_receipt(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    task_id: Any,
    *,
    result: Any,
    duration_ms: Any,
    scope_coverage: Any,
    expected_target_generation: Any,
    database_target: DatabaseTarget | None = None,
    runner_selector: RunnerSelectionProvider | None = None,
    runner_inputs_observer=None,
    write_scope=None,
    caller: CallerIdentity = CallerIdentity(None),
) -> VerificationReceiptResult:
    """Append one immutable aggregate Receipt without changing Task state."""

    normalized_task_id = validate_task_id(task_id)
    values = normalize_verification_receipt_input(
        result=result,
        duration_ms=duration_ms,
        scope_coverage=scope_coverage,
        expected_target_generation=expected_target_generation,
    )
    if connection.in_transaction:
        raise _error(
            "internal_error",
            "verification receipt recording requires an idle database connection",
        )
    try:
        connection.execute("BEGIN DEFERRED")
        observed = read_internal_task(
            connection,
            project.project_id,
            normalized_task_id,
        )
        if observed is None:
            raise TaskRepositoryError("not_found", "task was not found")
        ownership = task_ownership.capture_basis(connection, project_id=project.project_id, task_id=normalized_task_id)
        runner_selection_required = _task_runner_basis_version(observed) == 2
        if runner_selection_required:
            _validate_add_prerequisites(task=observed, values=values)
        else:
            _validate_add_basis(
                connection,
                task=observed,
                project_id=project.project_id,
                task_id=normalized_task_id,
                values=values,
            )
        connection.commit()
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise

    runner_selection = None
    confirm_runner_inputs = None
    if runner_selection_required:
        finish_runner_inputs = runner_inputs_observer() if runner_inputs_observer is not None else None
        runner_selection = (
            runner_selector(observed) if runner_selector is not None else None
        )
        if finish_runner_inputs is not None:
            confirm_runner_inputs = finish_runner_inputs()
        try:
            connection.execute("BEGIN DEFERRED")
            current = read_internal_task(
                connection,
                project.project_id,
                normalized_task_id,
            )
            if current is None:
                raise TaskRepositoryError("not_found", "task was not found")
            *_, runner_selection = _validate_add_basis(
                connection,
                task=current,
                project_id=project.project_id,
                task_id=normalized_task_id,
                values=values,
                runner_selection=runner_selection,
            )
            connection.commit()
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise

    # Preserve caller-owned transactions for direct repository users. Public
    # writers supply the Task scope and commit the effect before releasing it.
    with (write_scope() if write_scope is not None else nullcontext()) as effect:
        with connection if write_scope is not None else nullcontext():
            return _persist_verification_receipt(connection, project, normalized_task_id, values,
                database_target, ownership, caller, runner_selection, confirm_runner_inputs, effect)


def _persist_verification_receipt(connection, project, normalized_task_id, values, database_target,
                                  ownership, caller, runner_selection, confirm_runner_inputs, effect):
    if database_target is not None:
        begin_initialized_write(connection, database_target, operation_local=True, review_task_id=normalized_task_id)
    else:
        connection.execute("BEGIN IMMEDIATE")
    locked = read_internal_task(connection, project.project_id, normalized_task_id)
    if locked is None:
        raise TaskRepositoryError("not_found", "task was not found")
    if ownership is not None:
        task_ownership.require_mutation(connection, ownership, caller)
    from .review_finalization_capture import require_expected_receipt
    require_expected_receipt(connection, database_target, locked, ownership, caller)
    (
        _expectation,
        contract_revision,
        digest,
        source_revision,
        current_subject,
        _locked_runner_selection,
    ) = _validate_add_basis(
        connection,
        task=locked,
        project_id=project.project_id,
        task_id=normalized_task_id,
        values=values,
        runner_selection=runner_selection,
    )
    if confirm_runner_inputs is not None:
        confirm_runner_inputs()
    if effect is not None:
        effect.mark(source_revision["generation"])
    try:
        stored = insert_verification_receipt_locked(
            connection,
            project_id=project.project_id,
            task_id=normalized_task_id,
            contract_revision=contract_revision,
            verification_expectation_digest=digest,
            command_label=INTERNAL_VERIFICATION_SUBJECT_LABEL,
            result=values.result,
            duration_ms=values.duration_ms,
            scope_coverage=values.scope_coverage,
            target_kind=str(source_revision["kind"]),
            target_value=str(source_revision["value"]),
            target_base_revision=str(source_revision["base_revision"] or ""),
            target_generation=int(source_revision["generation"]),
            verification_subject_basis_version=1,
            subject_authority_snapshot_id=str(
                current_subject["authority_snapshot_id"]
            ),
            subject_verification_criterion_id=str(
                current_subject["verification_criterion_id"]
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise _invalid_stored() from exc
    receipt = _public_receipt(stored)
    if receipt["source_revision"] != source_revision:
        raise _invalid_stored()
    binding = TargetCaptureBinding(
        target_kind=str(source_revision["kind"]),
        target_value=str(source_revision["value"]),
        target_base_revision=str(source_revision["base_revision"] or ""),
        target_generation=int(source_revision["generation"]),
        authority_snapshot_id=str(current_subject["authority_snapshot_id"]),
        acceptance_criterion_id=(
            str(locked["review_target_acceptance_criterion_id"])
            if locked["review_target_acceptance_criterion_id"] is not None
            else None
        ),
        verification_criterion_id=str(
            current_subject["verification_criterion_id"]
        ),
    )
    source = EvidenceSource(
        source_kind="verification_receipt",
        source_state="recorded",
        source_id=str(stored["verification_receipt_id"]),
        source_projection={
            "verification_receipt_id": str(
                stored["verification_receipt_id"]
            ),
            "subject_basis_version": 1,
            "authority_snapshot_id": str(
                current_subject["authority_snapshot_id"]
            ),
            "verification_criterion_id": str(
                current_subject["verification_criterion_id"]
            ),
            "result": str(stored["result"]),
            "duration_ms": int(stored["duration_ms"]),
            "scope_coverage": str(stored["scope_coverage"]),
            "created_at": str(stored["created_at"]),
        },
    )
    reference = build_evidence_reference(
        source=source,
        project_id=project.project_id,
        task_id=normalized_task_id,
        contract_revision=contract_revision,
        binding=binding,
    )
    persist_evidence_reference_locked(
        connection,
        reference={
            "evidence_reference_id": (
                f"tg_evidence_reference_{secrets.token_hex(8)}"
            ),
            "project_id": project.project_id,
            "task_id": normalized_task_id,
            "source_kind": source.source_kind,
            "source_state": source.source_state,
            "source_id": source.source_id,
            "assurance_class": reference.attribution.assurance_class,
            "producer_class": reference.attribution.producer_class,
            "producer_version": reference.attribution.producer_version,
            "contract_revision": contract_revision,
            "authority_snapshot_id": binding.authority_snapshot_id,
            "acceptance_criterion_id": binding.acceptance_criterion_id,
            "verification_criterion_id": binding.verification_criterion_id,
            "target_kind": binding.target_kind,
            "target_value": binding.target_value,
            "target_base_revision": binding.target_base_revision,
            "target_generation": binding.target_generation,
            "completion_cycle_id": None,
            "digest": reference.digest,
            "created_at": str(stored["created_at"]),
        },
    )
    return VerificationReceiptResult(receipt=receipt)
