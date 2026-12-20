"""Storage path helpers for task-governance-tool."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import uuid
import weakref
from contextvars import ContextVar
from functools import wraps
from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from task_governance_tool.sqlite_admission import admission_scope, retained_version_fact, same_read_fact

if TYPE_CHECKING:
    from task_governance_tool.evidence_projection import _RenderedProjection

from task_governance_tool.evidence_validation_repository import (
    _validate_selected_completion_bundle_history,
    _validate_selected_schema21_completion_bundle_history,
    _validate_evidence_reference_storage,
    _validate_selected_reference_source_chunk,
    _validate_selected_task_evidence_reference_inventory,
    _validate_selected_completion_cycle_evidence,
    _validate_evidence_ledger_rows,
    _validate_one_completion_evidence_bundle_row,
    _validate_completion_evidence_bundle_rows,
    _validated_completion_evidence_projection_bases,
    validate_completion_evidence_bundle_storage,
    validate_selected_task_receipt_evidence,
    _validate_projection_bundle_record,
    read_completion_evidence_bundle,
    read_native_completion_bundle_basis_locked,
    _projection_bundle_record_from_validated_rows,
    _capture_evidence_projection_basis_rows,
    capture_evidence_projection_basis,
)

from task_governance_tool.completion_bundle_repository import (
    _validate_prepared_completion_bundle,
    persist_completion_evidence_bundle_locked,
)
from task_governance_tool.verification_runner_repository import (
    VERIFICATION_RUNNER_RESOLUTION_ID_PATTERN,
    VERIFICATION_RUNNER_ATTEMPT_ID_PATTERN,
    VERIFICATION_RUNNER_SANDBOX_EVENT_ID_PATTERN,
    VERIFICATION_RUNNER_OBSERVATION_ID_PATTERN,
    VERIFICATION_RUNNER_IDENTIFIER_PATTERN,
    VerificationRunnerResolution,
    VerificationRunnerAttempt,
    VerificationRunnerObservation,
    VerificationRunnerSandboxEvent,
    _verification_runner_resolution_digest_projection,
    _verification_runner_attempt_digest_projection,
    _RUNNER_RESULT_PAIRINGS,
    _runner_row_value,
    _runner_resolution_value,
    _runner_attempt_value,
    _runner_observation_value,
    _runner_sandbox_event_value,
    _validate_runner_timestamp,
    _validated_verification_runner_graph,
    _ValidatedRunnerGraph,
    _validated_verification_runner_references,
    _verification_runner_value_dict,
    read_current_verification_runner_target_basis,
    _read_verification_runner_generation_unvalidated,
    read_verification_runner_generation_locked,
    _verification_runner_gate_storage_token,
    _read_current_verification_runner_gate_snapshot,
    read_current_verification_runner_gate_snapshot,
    require_current_verification_runner_selection,
    read_pending_verification_runner_cleanup,
    has_pending_verification_runner_cleanup,
    _verification_runner_current_basis_for_resolution,
    _verification_runner_current_basis_matches,
    insert_verification_runner_resolution_locked,
    _exact_runner_terminal_replay,
    persist_verification_runner_terminal_locked,
    persist_verification_runner_restart_cleanup_locked,
)

from task_governance_tool.evidence_repository import (
    _criterion_id_for_text_locked,
    capture_or_reuse_current_authority_snapshot_locked,
    _snapshot_criterion_links,
    _artifact_manifest_target_key,
    _validate_artifact_manifest_storage,
    _register_expected_evidence_reference,
    _validate_stored_evidence_reference_row,
    _validate_authority_snapshot_storage_classes,
    _validated_contract_criteria_rows,
    _validated_authority_context,
    _criterion_link_relation_valid,
    persist_artifact_manifest_locked,
    persist_evidence_reference_locked,
    read_evidence_reference,
    _validate_prepared_criterion_evidence_link,
    persist_criterion_evidence_link_locked,
    _manifest_evidence_reference_expectation,
    _read_owner_indexed_evidence_references,
    validate_manifest_evidence_references,
)

from task_governance_tool.completion_history_repository import (
    _completion_history_metadata,
    read_completion_histories_for_tasks,
    read_completion_history,
    read_latest_completion_cycle,
)
from task_governance_tool.review_repository import (
    REVIEW_RECEIPT_ID_PATTERN,
    REVIEW_FINDING_ID_PATTERN,
    _REVIEW_RECEIPT_INSERT_FIELDS,
    _iter_validated_review_receipts_with_provenance,
    _validate_review_finding_base_row,
    _review_provenance_from_storage,
    _review_provenance_code_caps,
    _validate_review_receipt_base_row,
    _validate_native_review_receipt_tier,
    validate_stored_review_receipt_projection,
    validate_stored_review_finding_projection,
    _validate_review_provenance_relation,
    read_review_receipt_with_provenance,
    insert_review_receipt_with_provenance_locked,
)
from task_governance_tool.verification_receipt_repository import (
    VERIFICATION_RECEIPT_ID_PATTERN,
    VERIFICATION_COMMAND_OPTION_PATTERN,
    VERIFICATION_SHELL_CONTROL_PATTERN,
    VERIFICATION_PATH_COMMAND_PATTERN,
    VERIFICATION_SCRIPT_COMMAND_PATTERN,
    VERIFICATION_RUNNER_COMMAND_PATTERN,
    VerificationReceiptSnapshot,
    verification_command_label_is_summary,
    invalid_verification_evidence,
    _verification_receipt_int,
    _validate_verification_receipt_row,
    read_verification_receipt_snapshot,
    insert_verification_receipt_locked,
)
from task_governance_tool.evidence_projection_metadata_repository import (
    EVIDENCE_PROJECTION_OUTCOMES,
    EvidenceProjectionState,
    _projection_state_from_row,
    read_evidence_projection_state,
    ensure_evidence_projection_state_row,
    advance_evidence_source_generation_locked,
    _advance_evidence_source_generation_locked,
    record_evidence_projection_outcome_locked,
    record_evidence_projection_outcome,
)
from task_governance_tool.viewer_metadata_repository import (
    ViewerMaintenanceState,
    read_viewer_maintenance,
    ensure_viewer_maintenance_row,
    record_viewer_publication,
    record_viewer_attempt_outcome,
)
from task_governance_tool.backup_metadata_repository import (
    DEFAULT_BACKUP_GENERATIONS,
    DEFAULT_BACKUP_INTERVAL_MINUTES,
    MANAGED_BACKUP_GENERATION_PATTERN,
    MAX_BACKUP_GENERATIONS,
    MAX_BACKUP_INTERVAL_MINUTES,
    MIN_BACKUP_GENERATIONS,
    MIN_BACKUP_INTERVAL_MINUTES,
    ManagedBackupRepositoryState,
    MigrationBackupMetadata,
    ProjectMaintenanceState,
    _begin_backup_metadata_write,
    _begin_managed_backup_repository_write,
    _connect_managed_backup_repository,
    _insert_managed_backup_generation,
    _latest_managed_backup_row,
    _metadata_from_generation_row,
    _update_backup_pointer_from_row,
    _write_backup_success,
    configure_project_maintenance,
    delete_managed_backup_generation,
    ensure_project_maintenance_row,
    import_managed_backup_generations,
    list_managed_backup_generations,
    normalize_managed_backup_pointer,
    read_managed_backup_repository,
    read_project_maintenance,
    record_backup_attempt_outcome,
    record_managed_backup,
    record_setup_backup,
    validate_backup_policy,
    validate_managed_backup_metadata_set,
    validate_migration_backup_metadata,
)
from task_governance_tool.evidence_ledger import (
    EvidenceLedgerError,
    authority_snapshot_basis_digest as canonical_authority_snapshot_basis_digest,
    contract_criterion_digest as canonical_contract_criterion_digest,
    verification_expectation_digest as canonical_verification_expectation_digest,
)
from task_governance_tool.project_binding_repository import (
    BINDING_REASONS,
    CLEANUP_EVIDENCE_BUNDLE_PATTERN,
    CLEANUP_FIXED_ENTRIES,
    CLEANUP_INVENTORY_MAX_BYTES,
    CLEANUP_INVENTORY_MAX_ENTRIES,
    CLEANUP_TEMP_ENTRY_PATTERNS,
    IDENTITY_SCHEMES,
    LEGACY_PROJECT_ID_PATTERN,
    MANAGED_BACKUP_FILENAME_PATTERN,
    PROJECT_ID_HASH_LENGTH,
    ProjectBindingState,
    ProjectPathBinding,
    UUID_PROJECT_ID_PATTERN,
    _read_project_binding_snapshot,
    _recognized_cleanup_entry,
    _validate_target_binding,
    clear_legacy_cleanup_pending,
    compare_and_swap_project_binding,
    read_project_binding_history,
    read_project_binding_state,
    set_legacy_cleanup_pending,
    validate_binding_generation,
    validate_cleanup_inventory,
    validate_identity_project_id,
    validate_project_display_name,
)
from task_governance_tool.sqlite_connection import (
    DATABASE_BUSY_MESSAGE,
    UNSUPPORTED_JOURNAL_MODE_MESSAGE,
    VERIFICATION_SPECIFIED_SQL_FUNCTION,
    StorageError,
    abort_read_connection,
    configure_connection,
    connect,
    connect_existing,
    connect_readonly,
    connect_snapshot_readonly,
    existing_sqlite_sidecars,
    is_sqlite_busy_or_locked,
    operational_sqlite_error,
    sqlite_header_uses_wal,
    sqlite_sidecar_paths,
    validate_operational_journal_state,
    verification_expectation_is_specified,
)
from task_governance_tool.schema_completion_cycles import (
    completion_cycle_history_schema_statements,
)
from task_governance_tool.schema_completion_evidence_bundles import (
    PRIVATE_SCHEMA20_VERSION,
    PRIVATE_SCHEMA21_VERSION,
    _bundle_v20_recreated_object_statements,
    _completion_evidence_bundle_v20_table_sql,
    _criterion_evidence_links_v20_matrix_trigger_sql,
    _task_completion_cycle_evidence_basis_v21_trigger_sql,
    completion_evidence_bundle_schema_statements,
)
from task_governance_tool.schema_evidence_ledger import (
    evidence_ledger_capture_schema_statements,
)
from task_governance_tool.schema_verification_runner import (
    _normalized_schema_sql,
    _verification_runner_index_statements,
    _verification_runner_table_statements,
    _verification_runner_trigger_statements,
)
from task_governance_tool.schema_verification_receipts import (
    _task_completion_cycle_verification_basis_v21_trigger_sql,
    verification_receipt_schema_statements,
)


SCHEMA_VERSION = 40
PRIVATE_SCHEMA20_MIGRATION_NAME = "verification_runner_shadow"
PRIVATE_SCHEMA21_MIGRATION_NAME = "verification_runner_gate_basis"
PRIVATE_SCHEMA22_VERSION = 22
PRIVATE_SCHEMA22_MIGRATION_NAME = "evidence_reservation_cleanup"
VIEWER_MIN_SOURCE_SCHEMA_VERSION = 5
STORED_TASK_VERIFICATION_LIMIT_V17 = 500
STORED_TASK_VERIFICATION_LIMIT_V18 = 1_000
SQLITE_INT64_MAX = (1 << 63) - 1
LOWER_HEX_64_PATTERN = re.compile(r"^[0-9a-f]{64}$")
COMPLETION_CYCLE_ID_PATTERN = re.compile(
    r"^tg_completion_cycle_[0-9a-f]{16}$"
)
ARTIFACT_MANIFEST_ID_PATTERN = re.compile(
    r"^tg_artifact_manifest_[0-9a-f]{16}$"
)
EVIDENCE_REFERENCE_ID_PATTERN = re.compile(
    r"^tg_evidence_reference_[0-9a-f]{16}$"
)
CRITERION_EVIDENCE_LINK_ID_PATTERN = re.compile(
    r"^tg_criterion_evidence_link_[0-9a-f]{16}$"
)
COMPLETION_EVIDENCE_BUNDLE_ID_PATTERN = re.compile(
    r"^tg_completion_evidence_bundle_[0-9a-f]{16}$"
)
SHA256_DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
COMPLETION_EVIDENCE_BUNDLE_MAX_BYTES = 16_777_216
CRITERION_EVIDENCE_RELATIONS = {
    "verification_attestation",
    "review_assessment",
    "review_finding",
    "completion_basis",
    "runner_observation",
}
COMPLETION_BUNDLE_MEMBER_KINDS = {
    "criterion_link",
    "evidence_reference",
}
EVIDENCE_PROJECTION_BATCH_SIZE = 400
EVIDENCE_PROJECTION_INDEX_ENTRY_LIMIT = 100_000
COMPLETION_BUNDLE_OMISSION_BITS = {
    "acceptance_criterion_absent": 1,
    "verification_criterion_absent": 2,
    "artifact_content_not_observed": 4,
    "historical_finding_reference_absent": 8,
}
COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE = 400
SELECTED_TASK_AUTHORITY_VALIDATION_CHUNK_SIZE = 100
_VIEWER_TASK_BATCH_SAVEPOINT_PATTERN = re.compile(
    r"^taskgov_viewer_batch_[0-9a-f]{32}$"
)


class StoredTaskVerificationError(Exception):
    """One sanitized stored-verification rejection usable by recovery callers."""

    def __init__(self, reason: str) -> None:
        super().__init__("stored task verification is not recovery-eligible")
        self.reason = reason


def stored_task_verification_limit(source_schema_version: int) -> int:
    """Return the durable Task verification limit owned by a source schema."""

    if (
        isinstance(source_schema_version, bool)
        or not isinstance(source_schema_version, int)
        or source_schema_version < 1
        or (
            source_schema_version > SCHEMA_VERSION
            and source_schema_version != PRIVATE_SCHEMA22_VERSION
        )
    ):
        raise StorageError(
            "project_state_unreadable",
            "task database schema version is invalid",
        )
    return (
        STORED_TASK_VERIFICATION_LIMIT_V17
        if source_schema_version <= 17
        else STORED_TASK_VERIFICATION_LIMIT_V18
    )


def validate_stored_task_verification(
    connection: sqlite3.Connection,
    source_schema_version: int,
    expected_project_id: str,
) -> None:
    """Validate stored Tasks for recovery without exposing stored bytes.

    Privacy is intentionally checked before the source-schema capacity.  Only
    those two failures for ``verification`` use
    ``StoredTaskVerificationError``; every other Task-row or query fault remains
    a structural storage failure.
    """

    from task_governance_tool.stored_task_validation import (  # Avoid the storage/validator cycle.
        validate_stored_task_rows,
    )

    try:
        rows = connection.execute("SELECT * FROM tasks ORDER BY task_id").fetchall()
    except sqlite3.Error as exc:
        raise stored_task_sqlite_error(exc) from exc
    result = validate_stored_task_rows(
        rows,
        connection=connection,
        source_schema_version=source_schema_version,
        expected_project_id=expected_project_id,
        verification_rejection_is_local=True,
    )
    if result.verification_rejection is not None:
        raise StoredTaskVerificationError(result.verification_rejection)


def _read_validated_current_task_row(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> sqlite3.Row | None:
    """Read and validate one locked/current Task without an import cycle."""

    from task_governance_tool.stored_task_validation import (
        fetch_validated_current_task_row,
    )

    return fetch_validated_current_task_row(
        connection,
        project_id=project_id,
        task_id=task_id,
    )


def _read_task_for_authority_capture(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> sqlite3.Row | None:
    """Validate one locked Task immediately before its authority row exists."""

    from task_governance_tool.stored_task_validation import validate_stored_task_rows

    try:
        row = connection.execute(
            "SELECT * FROM tasks WHERE project_id = ? AND task_id = ?",
            (project_id, task_id),
        ).fetchone()
    except sqlite3.Error as exc:
        raise stored_task_sqlite_error(exc) from exc
    if row is not None:
        validate_stored_task_rows(
            [row],
            connection=connection,
            source_schema_version=current_schema_version(connection),
            expected_project_id=project_id,
        )
    return row


@dataclass(frozen=True)
class ProjectIdentity:
    project_id: str
    canonical_repo: Path
    canonical_path_hash: str
    display_name: str


@dataclass(frozen=True)
class DatabaseTarget:
    project: ProjectIdentity
    db_path: Path
    explicit_db: bool
    binding_path_hash: str | None = None
    binding_generation: int | None = None
    skill_root: Path | None = field(default=None, repr=False, compare=False)
    backups_path: Path | None = field(default=None, repr=False, compare=False)
    viewer_path: Path | None = field(default=None, repr=False, compare=False)
    viewer_projection_path: Path | None = field(default=None, repr=False, compare=False)
    canonical_fixed: bool = False
    usage_database: Path | None = field(default=None, repr=False, compare=False)
    usage_root: Path | None = field(default=None, repr=False, compare=False)
    evidence_root: Path | None = field(default=None, repr=False, compare=False)
    evidence_index: Path | None = field(default=None, repr=False, compare=False)
    evidence_bundles: Path | None = field(default=None, repr=False, compare=False)
    evidence_lock: Path | None = field(default=None, repr=False, compare=False)
    verification_runner_root: Path | None = field(
        default=None,
        repr=False,
        compare=False,
    )

    @property
    def resolved_usage_database(self) -> Path:
        return self.usage_database or (self.db_path.parent / "taskgov-usage.sqlite")

    @property
    def resolved_usage_root(self) -> Path:
        return self.usage_root or (self.db_path.parent / "usage")

    @property
    def resolved_usage_index(self) -> Path:
        return self.resolved_usage_root / "index.json"

    @property
    def resolved_usage_snapshots(self) -> Path:
        return self.resolved_usage_root / "snapshots"

    @property
    def resolved_usage_lock(self) -> Path:
        return self.resolved_usage_root / "taskgov-usage.lock"

    @property
    def resolved_usage_runtime(self) -> Path:
        """Restartable collection control, separate from numerical Evidence."""
        return self.resolved_usage_root / "runtime"

    @property
    def resolved_backups_path(self) -> Path:
        return self.backups_path or (self.db_path.parent / "backups")

    @property
    def resolved_viewer_path(self) -> Path:
        return self.viewer_path or (
            self.db_path.parent / "viewer" / "task-viewer.html"
        )

    @property
    def resolved_viewer_projection_path(self) -> Path:
        return self.viewer_projection_path or self.resolved_viewer_path.with_name("task-projection.json")

    @property
    def resolved_evidence_root(self) -> Path:
        return self.evidence_root or (self.db_path.parent / "evidence")

    @property
    def resolved_evidence_index(self) -> Path:
        return self.evidence_index or (
            self.resolved_evidence_root / "index.json"
        )

    @property
    def resolved_evidence_bundles(self) -> Path:
        return self.evidence_bundles or (
            self.resolved_evidence_root / "bundles"
        )

    @property
    def resolved_evidence_lock(self) -> Path:
        return self.evidence_lock or (
            self.resolved_evidence_root / "taskgov-evidence.lock"
        )

    @property
    def resolved_verification_runner_root(self) -> Path:
        return self.verification_runner_root or (
            self.db_path.parent / "verification-runner"
        )


class _ValidatedViewerTaskBatch:
    """One-shot proof that current Evidence storage validated every Task."""

    __slots__ = ("__weakref__",)


@dataclass(frozen=True)
class _ViewerTaskBatchIssuance:
    connection: sqlite3.Connection = field(repr=False, compare=False)
    project_id: str
    source_schema_version: int
    task_ids: tuple[str, ...]
    task_count: int
    data_version: int
    savepoint_name: str = field(repr=False, compare=False)


_VIEWER_TASK_BATCH_ISSUANCES: dict[
    int,
    tuple[
        weakref.ReferenceType[_ValidatedViewerTaskBatch],
        _ViewerTaskBatchIssuance,
    ],
] = {}
_VIEWER_TASK_BATCH_ISSUANCE_LOCK = threading.Lock()


@dataclass(frozen=True)
class ViewerSnapshotDatabaseValidation:
    source_schema_version: int
    validated_task_batch: _ValidatedViewerTaskBatch | None = field(
        default=None,
        repr=False,
        compare=False,
    )


def _register_validated_viewer_task_batch(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    source_schema_version: int,
    task_ids: tuple[str, ...],
    task_count: int,
    data_version: int,
    savepoint_name: str,
) -> _ValidatedViewerTaskBatch:
    batch = _ValidatedViewerTaskBatch()
    batch_id = id(batch)
    issuance = _ViewerTaskBatchIssuance(
        connection=connection,
        project_id=project_id,
        source_schema_version=source_schema_version,
        task_ids=task_ids,
        task_count=task_count,
        data_version=data_version,
        savepoint_name=savepoint_name,
    )

    def discard(reference: weakref.ReferenceType[_ValidatedViewerTaskBatch]) -> None:
        with _VIEWER_TASK_BATCH_ISSUANCE_LOCK:
            current = _VIEWER_TASK_BATCH_ISSUANCES.get(batch_id)
            if current is not None and current[0] is reference:
                _VIEWER_TASK_BATCH_ISSUANCES.pop(batch_id, None)

    reference = weakref.ref(batch, discard)
    with _VIEWER_TASK_BATCH_ISSUANCE_LOCK:
        _VIEWER_TASK_BATCH_ISSUANCES[batch_id] = (reference, issuance)
    return batch


@dataclass(frozen=True)
class UnboundDatabaseTarget:
    canonical_repo: Path
    canonical_path_hash: str
    display_name: str
    db_path: Path
    explicit_db: bool = True
    skill_root: Path | None = field(default=None, repr=False, compare=False)
    backups_path: Path | None = field(default=None, repr=False, compare=False)
    viewer_path: Path | None = field(default=None, repr=False, compare=False)
    viewer_projection_path: Path | None = field(default=None, repr=False, compare=False)
    canonical_fixed: bool = False
    evidence_root: Path | None = field(default=None, repr=False, compare=False)
    evidence_index: Path | None = field(default=None, repr=False, compare=False)
    evidence_bundles: Path | None = field(default=None, repr=False, compare=False)
    evidence_lock: Path | None = field(default=None, repr=False, compare=False)
    verification_runner_root: Path | None = field(
        default=None,
        repr=False,
        compare=False,
    )

    @property
    def resolved_evidence_root(self) -> Path:
        return self.evidence_root or (self.db_path.parent / "evidence")

    @property
    def resolved_evidence_index(self) -> Path:
        return self.evidence_index or (
            self.resolved_evidence_root / "index.json"
        )

    @property
    def resolved_evidence_bundles(self) -> Path:
        return self.evidence_bundles or (
            self.resolved_evidence_root / "bundles"
        )

    @property
    def resolved_evidence_lock(self) -> Path:
        return self.evidence_lock or (
            self.resolved_evidence_root / "taskgov-evidence.lock"
        )

    @property
    def resolved_verification_runner_root(self) -> Path:
        return self.verification_runner_root or (
            self.db_path.parent / "verification-runner"
        )


@dataclass(frozen=True)
class InitResult:
    target: DatabaseTarget
    created: bool
    migrations_applied: list[int]
    schema_version: int
    warnings: list[dict[str, str]]


@dataclass(frozen=True)
class SetupStorageState:
    schema_version: int | None
    needs_initialize: bool
    needs_migration: bool
    maintenance_enabled: bool
    backup_interval_minutes: int | None
    backup_generations: int | None
    task_ids: tuple[str, ...] | None = field(default=None, repr=False)




@dataclass(frozen=True)
class DoctorStorageState:
    schema_version: int
    project_code: str
    task_counts: dict[str, int]
    maintenance: ProjectMaintenanceState
    viewer: ViewerMaintenanceState
    evidence: EvidenceProjectionState


@dataclass(frozen=True)
class CompletionGateBasis:
    version: int
    kind: str
    required_independent_passes: int | None
    qualifying_independent_passes: int | None
    changes_requested_count: int | None
    open_high_count: int | None
    open_medium_count: int | None
    fresh_review_required_count: int | None
    qualifying_receipt_ids: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True)
class CompletionCycle:
    completion_cycle_id: str
    project_id: str
    task_id: str
    saved_cycle_ordinal: int
    origin: str
    completeness: str
    completed_at: str | None
    recorded_at: str
    contract_revision: int
    review_tier: int
    verification_expectation: str
    verification_attestation: bool | None
    completion_evidence_kind: str
    completion_evidence_revision: str = field(repr=False)
    completion_evidence_reason: str = field(repr=False)
    external_revision_approved: bool
    completion_commit_required: bool
    completion_commit_hash: str = field(repr=False)
    review_target_kind: str
    review_target_value: str = field(repr=False)
    review_target_base_revision: str = field(repr=False)
    review_target_generation: int
    gate_basis: CompletionGateBasis
    verification_basis_version: int = 0
    verification_expectation_digest: str | None = field(
        default=None,
        repr=False,
    )
    verification_receipt_id: str | None = None
    verification_subject_basis_version: int = 0
    subject_authority_snapshot_id: str | None = None
    subject_verification_criterion_id: str | None = None
    evidence_basis_version: int = 0
    completion_evidence_bundle_id: str | None = None
    verification_basis_kind: str | None = None
    verification_runner_observation_id: str | None = None
    verification_not_required_reason: str | None = None


@dataclass(frozen=True)
class NativeCompletionIdentity:
    completion_cycle_id: str
    saved_cycle_ordinal: int
    completion_evidence_bundle_id: str


@dataclass(frozen=True)
class PreparedCriterionEvidenceLink:
    criterion_evidence_link_id: str
    project_id: str
    task_id: str
    criterion_id: str
    evidence_reference_id: str
    relation: str
    assurance_class: str
    producer_class: str
    producer_version: int
    created_at: str


@dataclass(frozen=True)
class PreparedCompletionBundleMember:
    project_id: str
    task_id: str
    completion_evidence_bundle_id: str
    member_kind: str
    ordinal: int
    criterion_evidence_link_id: str | None
    evidence_reference_id: str | None


@dataclass(frozen=True)
class PreparedCompletionFindingSnapshot:
    project_id: str
    task_id: str
    completion_evidence_bundle_id: str
    ordinal: int
    review_finding_id: str
    review_receipt_id: str
    target_generation: int
    severity: str
    summary: str
    status: str
    resolution_summary: str
    created_at: str
    resolved_at: str | None
    evidence_reference_id: str | None
    assurance_class: str
    producer_class: str
    producer_version: int
    digest: str


@dataclass(frozen=True)
class PreparedCompletionEvidenceBundle:
    completion_evidence_bundle_id: str
    project_id: str
    task_id: str
    completion_cycle_id: str
    cycle_ordinal: int
    source_schema_version: int
    bundle_version: int
    contract_revision: int
    authority_snapshot_id: str
    acceptance_criterion_id: str | None
    verification_criterion_id: str | None
    target_kind: str
    target_value: str
    target_base_revision: str
    target_generation: int
    target_capture_version: int
    artifact_manifest_id: str
    verification_receipt_id: str | None
    verification_basis_kind: str | None
    verification_runner_observation_id: str | None
    omission_mask: int
    sealed_at: str
    bundle_digest: str
    payload_size_bytes: int
    criterion_links: tuple[PreparedCriterionEvidenceLink, ...]
    members: tuple[PreparedCompletionBundleMember, ...]
    finding_snapshots: tuple[PreparedCompletionFindingSnapshot, ...]
    continuation_basis_json: str | None = field(default=None, repr=False)




@dataclass(frozen=True)
class NativeCompletionBundleBasis:
    source_schema_version: int
    task: dict[str, Any]
    authority_snapshot: dict[str, Any]
    criteria: tuple[dict[str, Any], ...]
    artifact_manifest: dict[str, Any]
    artifact_entries: tuple[dict[str, Any], ...]
    artifact_reference: dict[str, Any]
    verification_receipt: dict[str, Any] | None
    verification_reference: dict[str, Any] | None
    runner_observation: dict[str, Any] | None
    runner_reference: dict[str, Any] | None
    runner_criterion_link: dict[str, Any] | None
    review_receipts: tuple[dict[str, Any], ...]
    review_references: tuple[dict[str, Any], ...]
    findings: tuple[dict[str, Any], ...]
    finding_references: tuple[dict[str, Any] | None, ...]
    completion_reference: dict[str, Any]
    review_continuation_basis: dict[str, Any] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class EvidenceProjectionBasis:
    source_schema_version: int
    project_id: str
    source_generation: int
    cycles: tuple[CompletionCycle, ...]
    bundles: tuple[PreparedCompletionEvidenceBundle, ...]
    native_bundles: tuple[ProjectionBundleRecord, ...]


@dataclass(frozen=True)
class ProjectionBundleRecord:
    bundle: PreparedCompletionEvidenceBundle
    cycle: CompletionCycle
    task: dict[str, Any]
    authority_snapshot: dict[str, Any]
    criteria: tuple[dict[str, Any], ...]
    artifact_manifest: dict[str, Any]
    artifact_entries: tuple[dict[str, Any], ...]
    evidence_references: tuple[dict[str, Any], ...]
    verification_receipt: dict[str, Any] | None
    runner_observation: dict[str, Any] | None
    review_receipts: tuple[dict[str, Any], ...]
    finding_snapshots: tuple[PreparedCompletionFindingSnapshot, ...]


@dataclass(frozen=True)
class CompletionHistory:
    total: int
    legacy_history_incomplete: bool
    cycles: tuple[CompletionCycle, ...]

    @property
    def returned_count(self) -> int:
        return len(self.cycles)

    @property
    def truncated(self) -> bool:
        return self.returned_count < self.total


@dataclass(frozen=True)
class AuthoritySnapshotBinding:
    authority_snapshot_id: str
    generation: int
    acceptance_criterion_id: str | None
    verification_criterion_id: str | None


def skill_root_from_script(script_path: str | os.PathLike[str]) -> Path:
    script = Path(script_path).resolve()
    return script.parent.parent


def lexical_skill_root_from_script(script_path: str | os.PathLike[str]) -> Path:
    script = Path(script_path).expanduser()
    if not script.is_absolute():
        script = Path.cwd() / script
    return script.absolute().parent.parent


def _linked_install_path_candidates(script_path: Path) -> tuple[Path, ...]:
    skill_root = script_path.parent.parent
    candidates = [script_path, script_path.parent, skill_root]
    if (
        skill_root.name.casefold() == "task-governance-tool"
        and skill_root.parent.name.casefold() == "skills"
        and skill_root.parent.parent.name.casefold() == ".agents"
    ):
        candidates.extend((skill_root.parent, skill_root.parent.parent))
    return tuple(candidates)


def uses_unsupported_linked_install(script_path: str | os.PathLike[str]) -> bool:
    script = Path(script_path).expanduser()
    if not script.is_absolute():
        script = Path.cwd() / script
    script = script.absolute()
    try:
        for candidate in _linked_install_path_candidates(script):
            if candidate.is_symlink():
                return True
            is_junction = getattr(candidate, "is_junction", None)
            if is_junction is not None and is_junction():
                return True
        return False
    except (OSError, RuntimeError):
        return True


def canonicalize_repo(repo: str | os.PathLike[str]) -> Path:
    # Give the nonstrict resolver an absolute input: Windows access-denied
    # fallback can otherwise append a relative component to cwd twice.
    # absolute() preserves '..' for the resolver and does not require existence.
    return Path(repo).expanduser().absolute().resolve(strict=False)


def normalized_path_for_hash(path: Path) -> str:
    normalized = str(path)
    if os.name == "nt":
        normalized = normalized.replace("/", "\\")
        normalized = os.path.normcase(normalized)
    return normalized


def sanitize_project_basename(name: str) -> str:
    sanitized = re.sub(r"[^a-z0-9-]+", "-", name.lower())
    sanitized = re.sub(r"-+", "-", sanitized).strip("-")
    return sanitized or "project"


def sanitize_project_display_name(name: str) -> str:
    """Return the bounded, non-authoritative display form used by schema v14."""
    if not isinstance(name, str):
        name = ""
    sanitized = "".join(
        "\ufffd"
        if (
            ord(character) < 0x20
            or 0x7F <= ord(character) <= 0x9F
            or character in {"\u2028", "\u2029"}
        )
        else character
        for character in name
    )
    return (sanitized or "project")[:200]


def project_identity(repo: str | os.PathLike[str]) -> ProjectIdentity:
    canonical = canonicalize_repo(repo)
    hash_input = normalized_path_for_hash(canonical)
    digest = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()
    raw_display_name = canonical.name or "project"
    display_name = sanitize_project_display_name(raw_display_name)
    prefix = sanitize_project_basename(raw_display_name)
    project_id = f"{prefix}-{digest[:PROJECT_ID_HASH_LENGTH]}"
    return ProjectIdentity(
        project_id=project_id,
        canonical_repo=canonical,
        canonical_path_hash=digest,
        display_name=display_name,
    )


def default_db_path(skill_root: str | os.PathLike[str], project_id: str) -> Path:
    return Path(skill_root).resolve() / "state" / "projects" / project_id / "taskgov.sqlite"


def default_viewer_output_path(
    skill_root: str | os.PathLike[str],
    project_id: str,
) -> Path:
    return (
        Path(skill_root).resolve()
        / "state"
        / "projects"
        / project_id
        / "viewer"
        / "task-viewer.html"
    )


def resolve_database_target(
    *,
    repo: str | os.PathLike[str],
    db: str | os.PathLike[str] | None,
    script_path: str | os.PathLike[str],
) -> DatabaseTarget:
    project = project_identity(repo)
    if db:
        db_path = Path(db).expanduser().resolve(strict=False)
        explicit_db = True
    else:
        db_path = default_db_path(skill_root_from_script(script_path), project.project_id)
        explicit_db = False
    evidence_root = db_path.parent / "evidence"
    return DatabaseTarget(
        project=project,
        db_path=db_path,
        evidence_root=evidence_root,
        evidence_index=evidence_root / "index.json",
        evidence_bundles=evidence_root / "bundles",
        evidence_lock=evidence_root / "taskgov-evidence.lock",
        verification_runner_root=db_path.parent / "verification-runner",
        explicit_db=explicit_db,
    )


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _verification_expectation_digest(exact_text: str) -> str:
    if not isinstance(exact_text, str):
        raise TypeError("verification expectation must be text")
    try:
        return canonical_verification_expectation_digest(exact_text)
    except EvidenceLedgerError as exc:
        raise StorageError(
            "evidence_ledger_inconsistent",
            "stored evidence ledger is inconsistent",
        ) from exc


def verification_expectation_digest(exact_text: str) -> str:
    """Return the v1 domain-separated digest for exact stored verification text."""

    return _verification_expectation_digest(exact_text)


def contract_criterion_digest(kind: str, exact_text: str) -> str:
    try:
        return canonical_contract_criterion_digest(kind, exact_text)
    except EvidenceLedgerError as exc:
        raise StorageError(
            "evidence_ledger_inconsistent",
            "stored evidence ledger is inconsistent",
        ) from exc


def authority_snapshot_basis_digest(values: dict[str, Any]) -> str:
    try:
        return canonical_authority_snapshot_basis_digest(values)
    except EvidenceLedgerError as exc:
        raise StorageError(
            "evidence_ledger_inconsistent",
            "stored evidence ledger is inconsistent",
        ) from exc


def _completion_cycle_matches_exact_verification(
    cycle: CompletionCycle,
    exact_text: object,
) -> bool:
    if not isinstance(exact_text, str):
        return False
    return (
        cycle.verification_expectation_digest
        == _verification_expectation_digest(exact_text)
        and cycle.verification_expectation
        == ("specified" if exact_text.strip() else "unspecified")
    )


def validate_utc_timestamp(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
        value,
    ):
        raise StorageError("internal_error", f"{field} is not a canonical UTC timestamp")
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise StorageError(
            "internal_error",
            f"{field} is not a canonical UTC timestamp",
        ) from exc
    return value


def _unreadable_project_state() -> StorageError:
    return StorageError(
        "project_state_unreadable",
        "project state could not be read safely",
    )


def validate_sqlite_integer_storage_class(value: object) -> int:
    """Require an exact SQLite INTEGER value without coercing its storage class."""

    if type(value) is not int:
        raise _unreadable_project_state()
    return value


def validate_lower_hex_64(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not LOWER_HEX_64_PATTERN.fullmatch(value):
        raise StorageError("internal_error", f"{field} is invalid")
    return value


def validate_viewer_generation(value: object, *, field: str) -> int:
    if (
        type(value) is not int
        or not 0 <= value <= SQLITE_INT64_MAX
    ):
        raise StorageError("internal_error", f"{field} is invalid")
    return value


def stored_task_sqlite_error(exc: sqlite3.Error) -> StorageError:
    """Map Task-row fetch/decode faults without weakening busy semantics."""

    if is_sqlite_busy_or_locked(exc):
        return StorageError("database_busy", DATABASE_BUSY_MESSAGE)
    return StorageError(
        "project_state_unreadable",
        "project state could not be read safely",
    )


def table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def column_exists(connection: sqlite3.Connection, table_name: str, column_name: str) -> bool:
    rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    return column_name in {str(row["name"]) for row in rows}


@retained_version_fact
@same_read_fact
def current_schema_version(connection: sqlite3.Connection) -> int:
    if not table_exists(connection, "schema_migrations"):
        return 0
    row = connection.execute(
        "SELECT MAX(version) AS version, COUNT(*) AS marker_count FROM schema_migrations"
    ).fetchone()
    if row is None or row["marker_count"] == 0:
        return 0
    if type(row["version"]) is not int or row["version"] < 1:
        # A stored zero/negative or coerced marker is not an empty database.
        raise _unreadable_project_state()
    return row["version"]


_MIGRATION_NAMES = (
    "initial_schema",
    "completion_commit_columns",
    "paused_state",
    "typed_completion_evidence",
    "structured_review_evidence",
    "git_snapshot_target_base",
    "local_handoff_outbox",
    "task_contract_revisions",
    "informational_effort_advisory",
    "project_maintenance",
    "managed_backup_generations",
    "task_checkpoints",
    "viewer_maintenance_state",
    "project_identity_bindings",
    "completion_cycle_history",
    "completion_cycle_capture_activation",
    "verification_receipts",
    "evidence_ledger_capture",
    "completion_evidence_bundles",
    "verification_runner_shadow",
    "verification_runner_gate_basis",
    "evidence_reservation_cleanup",
    "verification_declaration",
    "task_session_ownership",
    "review_receipt_sessions",
    "review_pending_session_slot",
    "review_pending_reacquisition_guard",
    "task_event_note_bodies",
    "review_continuations",
    "collected_review_answers",
    "criterion_link_collector",
    "session_slot_lookup_index",
    "own_review_lookup_indexes",
    "viewer_incremental_tracking",
    "runner_closure_lookup_indexes",
    "viewer_finding_lookup_index",
    "evidence_reference_source_index",
    "integrated_subject_reference",
    "approved_verification_procedures",
    "collection_registration_task_indexes",
)


@same_read_fact
def _validated_migration_versions(connection: sqlite3.Connection) -> frozenset[int]:
    """Read every marker without coercion, repair or timestamp-order inference."""
    versions: set[int] = set()
    for row in connection.execute("SELECT version,name,applied_at FROM schema_migrations"):
        version = row["version"]
        if (type(version) is not int or not 1 <= version <= len(_MIGRATION_NAMES)
                or version in versions or type(row["name"]) is not str
                or row["name"] != _MIGRATION_NAMES[version - 1]):
            raise _unreadable_project_state()
        try:
            validate_utc_timestamp(row["applied_at"], field="migration timestamp")
        except StorageError:
            raise _unreadable_project_state() from None
        versions.add(version)
    return frozenset(versions)


def missing_migration_versions(
    connection: sqlite3.Connection,
    version: int,
) -> list[int]:
    """Return gaps only after validating the complete stored marker history."""
    if not table_exists(connection, "schema_migrations"):
        return list(range(1, max(version, 0) + 1))
    present = _validated_migration_versions(connection)
    # A caller validating an older supported prefix must not hide a gap in
    # retained later history. Its own source-version admission remains separate.
    maximum = max(version, max(present, default=0))
    return [candidate for candidate in range(1, maximum + 1) if candidate not in present]


def initial_schema_sql() -> str:
    return """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_meta (
  project_id TEXT PRIMARY KEY,
  canonical_path_hash TEXT NOT NULL,
  display_name TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  task_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL CHECK (kind IN ('sequential', 'optional')),
  lane TEXT NOT NULL DEFAULT '',
  lane_order INTEGER,
  priority TEXT NOT NULL CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
  status TEXT NOT NULL CHECK (status IN (
    'ready',
    'in_progress',
    'blocked',
    'review_pending',
    'done',
    'cancelled'
  )),
  blocked_reason TEXT NOT NULL DEFAULT '',
  review_tier INTEGER NOT NULL CHECK (review_tier IN (0, 1, 2)),
  verification TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  CHECK (status != 'blocked' OR blocked_reason != ''),
  CHECK (kind != 'sequential' OR lane != ''),
  CHECK (kind != 'sequential' OR lane_order IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS task_events (
  task_event_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  summary TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS tool_events (
  tool_event_id TEXT PRIMARY KEY,
  project_id TEXT,
  command TEXT NOT NULL,
  status TEXT NOT NULL,
  summary TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_project_status ON tasks(project_id, status);
CREATE INDEX IF NOT EXISTS idx_tasks_project_kind ON tasks(project_id, kind);
CREATE INDEX IF NOT EXISTS idx_tasks_project_lane_order ON tasks(project_id, lane, lane_order);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_project_lane_order_unique
  ON tasks(project_id, lane, lane_order)
  WHERE kind = 'sequential';
CREATE INDEX IF NOT EXISTS idx_task_events_task_created ON task_events(task_id, created_at);
"""


def completion_commit_schema_sql() -> str:
    return """
CREATE INDEX IF NOT EXISTS idx_tasks_project_completion_commit
  ON tasks(project_id, completion_commit_hash)
  WHERE completion_commit_hash != '';
"""


def paused_tasks_schema_sql() -> str:
    return """
CREATE TABLE tasks_v3 (
  task_id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL CHECK (kind IN ('sequential', 'optional')),
  lane TEXT NOT NULL DEFAULT '',
  lane_order INTEGER,
  priority TEXT NOT NULL CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
  status TEXT NOT NULL CHECK (status IN (
    'ready',
    'in_progress',
    'paused',
    'blocked',
    'review_pending',
    'done',
    'cancelled'
  )),
  blocked_reason TEXT NOT NULL DEFAULT '',
  pause_reason TEXT NOT NULL DEFAULT '',
  review_tier INTEGER NOT NULL CHECK (review_tier IN (0, 1, 2)),
  verification TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  completed_at TEXT,
  completion_commit_required INTEGER NOT NULL DEFAULT 1
    CHECK (completion_commit_required IN (0, 1)),
  completion_commit_hash TEXT NOT NULL DEFAULT '',
  CHECK (status != 'blocked' OR blocked_reason != ''),
  CHECK (
    (status = 'paused' AND pause_reason != '') OR
    (status != 'paused' AND pause_reason = '')
  ),
  CHECK (kind != 'sequential' OR lane != ''),
  CHECK (kind != 'sequential' OR lane_order IS NOT NULL)
);
"""


def create_task_indexes(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE INDEX idx_tasks_project_status ON tasks(project_id, status)")
    connection.execute("CREATE INDEX idx_tasks_project_kind ON tasks(project_id, kind)")
    connection.execute(
        "CREATE INDEX idx_tasks_project_lane_order ON tasks(project_id, lane, lane_order)"
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX idx_tasks_project_lane_order_unique
          ON tasks(project_id, lane, lane_order)
          WHERE kind = 'sequential'
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_tasks_project_completion_commit
          ON tasks(project_id, completion_commit_hash)
          WHERE completion_commit_hash != ''
        """
    )


def empty_counts() -> dict[str, int]:
    return {
        "active": 0,
        "paused": 0,
        "blocked": 0,
        "review_pending": 0,
        "done": 0,
        "next_actionable": 0,
        "handoff_pending": 0,
    }


_SCHEMA_TABLE_INTRODUCED_VERSION = {
    "schema_migrations": 1,
    "project_meta": 1,
    "tasks": 1,
    "task_events": 1,
    "tool_events": 1,
    "review_receipts": 5,
    "review_findings": 5,
    "handoff_records": 7,
    "task_contract_revisions": 8,
    "task_verification_procedures": 39,
    "task_effort_activity": 9,
    "task_effort_bases": 9,
    "project_maintenance": 10,
    "managed_backup_generations": 11,
    "task_checkpoints": 12,
    "viewer_maintenance_state": 13,
    "viewer_projection_state": 34,
    "viewer_task_revisions": 34,
    "project_path_binding_history": 14,
    "task_completion_cycles": 15,
    "verification_receipts": 17,
    "authority_snapshots": 18,
    "contract_criteria": 18,
    "authority_snapshot_criteria": 18,
    "review_receipt_provenance": 18,
    "review_receipt_provenance_codes": 18,
    "artifact_manifests": 18,
    "artifact_manifest_entries": 18,
    "evidence_references": 18,
    "criterion_evidence_links": 19,
    "completion_evidence_bundles": 19,
    "completion_bundle_members": 19,
    "completion_bundle_finding_snapshots": 19,
    "evidence_projection_state": 19,
    "verification_runner_resolutions": 20,
    "verification_runner_attempts": 20,
    "verification_runner_sandbox_events": 20,
    "verification_runner_observations": 20,
    "task_executions": 24,
    "task_ownership": 24,
    "task_owner_transitions": 24,
    "task_execution_cycles": 24,
    "review_receipt_sessions": 25,
}

_SCHEMA_INDEX_INTRODUCED_VERSION = {
    "idx_tasks_project_status": 1,
    "idx_tasks_project_kind": 1,
    "idx_tasks_project_lane_order": 1,
    "idx_tasks_project_lane_order_unique": 1,
    "idx_task_events_task_created": 1,
    "idx_tasks_project_completion_commit": 2,
    "idx_review_receipts_task_target_verdict": 5,
    "idx_review_receipts_task_reviewer_generation": 5,
    "idx_review_findings_status_severity_receipt": 5,
    "idx_handoff_project_state_created": 7,
    "idx_handoff_project_source": 7,
    "idx_handoff_due_claim": 7,
    "idx_contract_project_task_revision": 8,
    "idx_effort_bases_project": 9,
    "idx_managed_backup_project_published": 11,
    "idx_checkpoints_project_task_created": 12,
    "idx_tasks_project_task_identity": 15,
    "idx_review_receipts_completion_cycle_reference": 15,
    "idx_task_completion_cycles_task_ordinal": 15,
    "idx_task_events_completion_cycle": 15,
    "idx_verification_receipts_task_generation": 17,
    "idx_verification_receipts_exact_basis": 17,
    "idx_verification_receipts_recent": 17,
    "idx_authority_snapshots_task_generation": 18,
    "idx_contract_criteria_task_kind_digest": 18,
    "idx_review_provenance_receipt": 18,
    "idx_artifact_manifests_target": 18,
    "idx_evidence_references_source": 18,
    "idx_criterion_evidence_links_reference": 19,
    "idx_completion_evidence_bundles_task_cycle": 19,
    "idx_completion_bundle_members_reference": 19,
    "idx_completion_bundle_finding_snapshots_order": 19,
    "idx_verification_runner_resolutions_parent": 20,
    "idx_verification_runner_resolutions_task_generation": 20,
    "idx_verification_runner_attempts_parent": 20,
    "idx_verification_runner_attempts_task_generation": 20,
    "idx_verification_runner_attempts_resolution": 20,
    "idx_verification_runner_sandbox_events_attempt_kind": 20,
    "idx_verification_runner_observations_parent": 20,
    "idx_verification_runner_observations_task_generation": 20,
    "idx_verification_runner_observations_resolution": 20,
    "idx_verification_runner_observations_attempt": 20,
    "idx_task_executions_identity": 24,
    "idx_task_ownership_active_session": 24,
    "idx_task_owner_transitions_task": 24,
    "idx_review_receipt_sessions_session": 25,
    "idx_task_ownership_held_actor": 32,
    "idx_review_continuations_task_history": 33,
    "idx_review_dispatches_task": 33,
    "idx_review_dispatch_entries_receipt": 33,
    "idx_viewer_task_revisions_generation": 34,
    "idx_runner_attempt_resolution_reverse": 35,
    "idx_runner_observation_resolution_reverse": 35,
    "idx_runner_observation_attempt_reverse": 35,
    "idx_runner_cleanup_attempt_reverse": 35,
    "idx_runner_cleanup_observation_reverse": 35,
    "idx_evidence_reference_source_reverse": 35,
    "idx_evidence_reference_runner_generation": 35,
    "idx_criterion_link_reference_reverse": 35,
    "idx_review_findings_receipt": 36,
    "idx_viewer_cycles_task_ordinal": 36,
    "idx_evidence_references_source_identity": 37,
    "idx_evidence_references_task_kind": 37,
    "idx_review_dispatch_entry_task": 40,
    "idx_review_collection_source_task": 40,
}

_SCHEMA_TRIGGER_INTRODUCED_VERSION = {
    "trg_artifact_manifests_migration_origin_insert": 38,
    "trg_task_events_note_body_owner_insert": 28,
    "trg_task_events_note_body_immutable": 28,
    "trg_task_events_note_body_no_delete": 28,
    "trg_task_owner_transitions_policy_insert": 26,
    "trg_task_ownership_slot_insert": 26,
    "trg_task_ownership_slot_update": 26,
    "trg_task_executions_no_update": 24,
    "trg_task_executions_no_delete": 24,
    "trg_task_owner_transitions_no_update": 24,
    "trg_task_owner_transitions_no_delete": 24,
    "trg_task_execution_cycles_no_update": 24,
    "trg_task_execution_cycles_no_delete": 24,
    "trg_task_execution_cycles_owner_insert": 24,
    "trg_review_receipt_sessions_owner_insert": 25,
    "trg_review_receipt_sessions_no_update": 25,
    "trg_review_receipt_sessions_no_delete": 25,
    "trg_task_completion_cycles_verification_declaration_insert": 23,
    "trg_project_maintenance_enabled_at_immutable": 10,
    "trg_task_events_viewer_generation": 13,
    "trg_viewer_task_revision_insert": 34,
    "trg_viewer_task_revision_update": 34,
    "trg_viewer_projection_insert": 34,
    "trg_viewer_projection_update": 34,
    "trg_viewer_task_revisions_no_delete": 34,
    "trg_viewer_projection_state_no_delete": 34,
    "trg_project_meta_identity_immutable": 14,
    "trg_project_meta_no_delete": 14,
    "trg_project_meta_cleanup_insert_valid": 14,
    "trg_project_meta_cleanup_update_valid": 14,
    "trg_project_path_binding_history_no_update": 14,
    "trg_project_path_binding_history_no_delete": 14,
    "trg_task_completion_cycles_no_update": 15,
    "trg_task_completion_cycles_no_delete": 15,
    "trg_tasks_completion_history_coverage_immutable": 15,
    "trg_task_events_completion_cycle_link_immutable": 15,
    "trg_verification_receipts_no_update": 17,
    "trg_verification_receipts_no_delete": 17,
    "trg_verification_receipts_locked_basis_insert": 17,
    "trg_task_completion_cycles_verification_basis_insert": 17,
    "trg_authority_snapshots_no_update": 18,
    "trg_authority_snapshots_no_delete": 18,
    "trg_contract_criteria_no_update": 18,
    "trg_contract_criteria_no_delete": 18,
    "trg_authority_snapshot_criteria_no_update": 18,
    "trg_authority_snapshot_criteria_no_delete": 18,
    "trg_review_receipt_provenance_no_update": 18,
    "trg_review_receipt_provenance_no_delete": 18,
    "trg_review_receipt_provenance_codes_no_update": 18,
    "trg_review_receipt_provenance_codes_no_delete": 18,
    "trg_artifact_manifests_no_update": 18,
    "trg_artifact_manifests_no_delete": 18,
    "trg_artifact_manifest_entries_no_update": 18,
    "trg_artifact_manifest_entries_no_delete": 18,
    "trg_evidence_references_no_update": 18,
    "trg_evidence_references_no_delete": 18,
    "trg_review_receipts_provenance_basis_insert": 18,
    "trg_verification_receipts_subject_basis_insert": 18,
    "trg_task_completion_cycles_subject_basis_insert": 18,
    "trg_criterion_evidence_links_no_update": 19,
    "trg_criterion_evidence_links_no_delete": 19,
    "trg_completion_evidence_bundles_no_update": 19,
    "trg_completion_evidence_bundles_no_delete": 19,
    "trg_completion_bundle_members_no_update": 19,
    "trg_completion_bundle_members_no_delete": 19,
    "trg_completion_bundle_finding_snapshots_no_update": 19,
    "trg_completion_bundle_finding_snapshots_no_delete": 19,
    "trg_criterion_evidence_links_matrix_insert": 19,
    "trg_completion_bundle_members_matrix_insert": 19,
    "trg_completion_bundle_finding_snapshots_matrix_insert": 19,
    "trg_task_completion_cycles_evidence_basis_insert": 19,
    "trg_verification_runner_resolutions_no_update": 20,
    "trg_verification_runner_resolutions_no_delete": 20,
    "trg_verification_runner_attempts_no_update": 20,
    "trg_verification_runner_attempts_no_delete": 20,
    "trg_verification_runner_sandbox_events_no_update": 20,
    "trg_verification_runner_sandbox_events_no_delete": 20,
    "trg_verification_runner_observations_no_update": 20,
    "trg_verification_runner_observations_no_delete": 20,
    "trg_verification_runner_resolutions_parent_insert": 20,
    "trg_verification_runner_attempts_parent_insert": 20,
    "trg_verification_runner_sandbox_events_parent_insert": 20,
    "trg_verification_runner_observations_parent_insert": 20,
}

_SCHEMA_COLUMN_INTRODUCED_VERSION = {
    "column:artifact_manifests.integrated_subject_reference": 38,
    "column:task_owner_transitions.policy_version": 26,
    "column:tasks.verification_not_required_reason": 23,
    "column:task_completion_cycles.verification_not_required_reason": 23,
    "column:tasks.completion_commit_required": 2,
    "column:tasks.completion_commit_hash": 2,
    "column:tasks.pause_reason": 3,
    "column:tasks.completion_evidence_kind": 4,
    "column:tasks.completion_evidence_revision": 4,
    "column:tasks.completion_evidence_reason": 4,
    "column:tasks.external_revision_approved": 4,
    "column:tasks.review_target_kind": 5,
    "column:tasks.review_target_value": 5,
    "column:tasks.review_target_generation": 5,
    "column:tasks.review_target_base_revision": 6,
    "column:review_receipts.target_base_revision": 6,
    "column:tasks.current_contract_revision": 8,
    "column:project_meta.effort_activity_generation": 9,
    "column:project_meta.identity_scheme": 14,
    "column:project_meta.binding_generation": 14,
    "column:project_meta.binding_reason": 14,
    "column:project_meta.binding_updated_at": 14,
    "column:project_meta.legacy_cleanup_pending": 14,
    "column:project_meta.legacy_cleanup_inventory": 14,
    "column:project_meta.legacy_cleanup_fingerprint": 14,
    "column:tasks.completion_history_coverage": 15,
    "column:task_events.completion_cycle_id": 15,
    "column:task_events.note_body": 28,
    "column:task_completion_cycles.verification_basis_version": 17,
    "column:task_completion_cycles.verification_expectation_digest": 17,
    "column:task_completion_cycles.verification_receipt_id": 17,
    "column:tasks.current_authority_snapshot_id": 18,
    "column:tasks.current_authority_snapshot_generation": 18,
    "column:tasks.review_target_capture_version": 18,
    "column:tasks.review_target_authority_snapshot_id": 18,
    "column:tasks.review_target_acceptance_criterion_id": 18,
    "column:tasks.review_target_verification_criterion_id": 18,
    "column:tasks.review_target_artifact_manifest_id": 18,
    "column:review_receipts.review_provenance_basis_version": 18,
    "column:review_receipts.review_provenance_id": 18,
    "column:verification_receipts.verification_subject_basis_version": 18,
    "column:verification_receipts.subject_authority_snapshot_id": 18,
    "column:verification_receipts.subject_verification_criterion_id": 18,
    "column:task_completion_cycles.verification_subject_basis_version": 18,
    "column:task_completion_cycles.subject_authority_snapshot_id": 18,
    "column:task_completion_cycles.subject_verification_criterion_id": 18,
    "column:task_completion_cycles.evidence_basis_version": 19,
    "column:task_completion_cycles.completion_evidence_bundle_id": 19,
    "column:tasks.review_target_runner_basis_version": 20,
    "column:task_completion_cycles.verification_basis_kind": 20,
    "column:task_completion_cycles.verification_runner_observation_id": 20,
    "column:completion_evidence_bundles.verification_basis_kind": 20,
    "column:completion_evidence_bundles.verification_runner_observation_id": 20,
    "column:review_receipts.judgment_revision": 29,
    "column:completion_evidence_bundles.continuation_basis_json": 29,
}

# Later-schema objects stay recognizable to predecessor inspection; schema 29
# composes the same exact continuation object inventory for native admission.
from task_governance_tool.schema_review_continuation import relation_statements as _continuation_relations
for _statement in _continuation_relations():
    _match = re.match(r"CREATE\s+(?:UNIQUE\s+)?(TABLE|INDEX|TRIGGER)\s+([a-z0-9_]+)", _statement, re.IGNORECASE)
    if _match is None:
        raise AssertionError("continuation object inventory is incomplete")
    {"TABLE": _SCHEMA_TABLE_INTRODUCED_VERSION, "INDEX": _SCHEMA_INDEX_INTRODUCED_VERSION,
     "TRIGGER": _SCHEMA_TRIGGER_INTRODUCED_VERSION}[_match.group(1).upper()][_match.group(2)] = 29
del _statement, _match

from task_governance_tool.schema_review_answers import relation_statements as _answer_relations
for _statement in _answer_relations():
    _match = re.match(r"CREATE\s+(?:UNIQUE\s+)?(TABLE|INDEX|TRIGGER)\s+([a-z0-9_]+)", _statement, re.IGNORECASE)
    if _match is None:
        raise AssertionError("answer object inventory is incomplete")
    {"TABLE": _SCHEMA_TABLE_INTRODUCED_VERSION, "INDEX": _SCHEMA_INDEX_INTRODUCED_VERSION,
     "TRIGGER": _SCHEMA_TRIGGER_INTRODUCED_VERSION}[_match.group(1).upper()][_match.group(2)] = 30
del _statement, _match

_EVIDENCE_LEDGER_REQUIRED_COLUMNS = {
    "authority_snapshots": {
        "authority_snapshot_id", "project_id", "task_id", "generation",
        "task_title", "task_description", "review_tier", "verification",
        "verification_digest", "contract_revision", "contract_state",
        "contract_scope", "contract_acceptance", "contract_constraints",
        "contract_authority_ref", "basis_digest", "producer_class",
        "producer_version", "created_at",
    },
    "contract_criteria": {
        "criterion_id", "project_id", "task_id", "criterion_kind",
        "criterion_text", "digest", "created_at",
    },
    "authority_snapshot_criteria": {
        "project_id", "task_id", "authority_snapshot_id", "criterion_kind",
        "criterion_id",
    },
    "review_receipt_provenance": {
        "review_provenance_id", "review_receipt_id", "project_id", "task_id",
        "provenance_version", "reviewer_class", "model_state",
        "declared_model_id", "skill_state", "declared_skill_id",
        "declared_skill_version", "context_relation", "assurance_class",
        "producer_class", "producer_version", "digest", "created_at",
    },
    "review_receipt_provenance_codes": {
        "project_id", "task_id", "review_provenance_id", "code_kind",
        "ordinal", "code",
    },
    "artifact_manifests": {
        "artifact_manifest_id", "project_id", "task_id", "state",
        "object_format", "comparison_base", "target_kind", "target_value",
        "target_base_revision", "target_generation", "authority_snapshot_id",
        "acceptance_criterion_id", "verification_criterion_id",
        "omission_code", "entry_count", "digest", "created_at",
    },
    "artifact_manifest_entries": {
        "project_id", "task_id", "artifact_manifest_id", "ordinal",
        "entry_kind", "old_path", "new_path", "before_mode",
        "before_object_id", "after_mode", "after_object_id",
    },
    "evidence_references": {
        "evidence_reference_id", "project_id", "task_id", "source_kind",
        "source_state", "source_id", "assurance_class", "producer_class",
        "producer_version", "contract_revision", "authority_snapshot_id",
        "acceptance_criterion_id", "verification_criterion_id", "target_kind",
        "target_value", "target_base_revision", "target_generation",
        "completion_cycle_id", "digest", "created_at",
    },
    "criterion_evidence_links": {
        "criterion_evidence_link_id", "project_id", "task_id",
        "criterion_id", "evidence_reference_id", "relation",
        "assurance_class", "producer_class", "producer_version",
        "created_at",
    },
    "completion_evidence_bundles": {
        "completion_evidence_bundle_id", "project_id", "task_id",
        "completion_cycle_id", "cycle_ordinal", "source_schema_version",
        "bundle_version", "contract_revision", "authority_snapshot_id",
        "acceptance_criterion_id", "verification_criterion_id",
        "target_kind", "target_value", "target_base_revision",
        "target_generation", "target_capture_version",
        "artifact_manifest_id", "verification_receipt_id",
        "verification_basis_kind", "verification_runner_observation_id",
        "omission_mask", "sealed_at", "bundle_digest",
        "payload_size_bytes",
    },
    "completion_bundle_members": {
        "project_id", "task_id", "completion_evidence_bundle_id",
        "member_kind", "ordinal", "criterion_evidence_link_id",
        "evidence_reference_id",
    },
    "completion_bundle_finding_snapshots": {
        "project_id", "task_id", "completion_evidence_bundle_id",
        "ordinal", "review_finding_id", "review_receipt_id",
        "target_generation", "severity", "summary", "status",
        "resolution_summary", "created_at", "resolved_at",
        "evidence_reference_id", "assurance_class", "producer_class",
        "producer_version", "digest",
    },
    "evidence_projection_state": {
        "project_id", "source_generation", "published_generation",
        "index_digest", "last_success_at", "last_outcome_code",
        "last_outcome_at",
    },
}

def _schema_requirement_introduced_version(requirement: str) -> int:
    kind, name = requirement.split(":", 1)
    if kind == "table":
        return _SCHEMA_TABLE_INTRODUCED_VERSION[name]
    if kind == "index":
        return _SCHEMA_INDEX_INTRODUCED_VERSION[name]
    if kind == "trigger":
        return _SCHEMA_TRIGGER_INTRODUCED_VERSION[name]
    if kind == "column":
        table_name = name.split(".", 1)[0]
        return _SCHEMA_COLUMN_INTRODUCED_VERSION.get(
            requirement,
            _SCHEMA_TABLE_INTRODUCED_VERSION[table_name],
        )
    raise AssertionError(f"unknown schema requirement kind: {kind}")


def _schema_requirement_is_present(
    connection: sqlite3.Connection,
    requirement: str,
) -> bool:
    kind, name = requirement.split(":", 1)
    if kind == "column":
        table_name, column_name = name.split(".", 1)
        table_row = connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name = ? COLLATE NOCASE",
            (table_name,),
        ).fetchone()
        if table_row is None:
            return False
        return (
            connection.execute(
                "SELECT 1 FROM pragma_table_xinfo(?, 'main') "
                "WHERE name = ? COLLATE NOCASE",
                (str(table_row[0]), column_name),
            ).fetchone()
            is not None
        )
    if kind not in {"table", "index", "trigger"}:
        raise AssertionError(f"unknown schema requirement kind: {kind}")
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ? COLLATE NOCASE",
            (name,),
        ).fetchone()
        is not None
    )


def newer_schema_markers_present(
    connection: sqlite3.Connection,
    schema_version: int,
) -> list[str]:
    """Return known later-migration markers inconsistent with a declared version."""
    markers = (
        *(
            (f"table:{name}", introduced_version)
            for name, introduced_version in _SCHEMA_TABLE_INTRODUCED_VERSION.items()
        ),
        *(
            (f"index:{name}", introduced_version)
            for name, introduced_version in _SCHEMA_INDEX_INTRODUCED_VERSION.items()
        ),
        *(
            (f"trigger:{name}", introduced_version)
            for name, introduced_version in _SCHEMA_TRIGGER_INTRODUCED_VERSION.items()
        ),
        *(
            (name, introduced_version)
            for name, introduced_version in _SCHEMA_COLUMN_INTRODUCED_VERSION.items()
        ),
    )
    detected = [
        marker
        for marker, introduced_version in markers
        if introduced_version > schema_version
        if _schema_requirement_is_present(connection, marker)
    ]
    if schema_version < PRIVATE_SCHEMA20_VERSION:
        matrix_trigger = connection.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'trigger' "
            "AND name = 'trg_criterion_evidence_links_matrix_insert'"
        ).fetchone()
        if (
            matrix_trigger is not None
            and matrix_trigger["sql"] is not None
            and _normalized_schema_sql(str(matrix_trigger["sql"]))
            == _normalized_schema_sql(
                _criterion_evidence_links_v20_matrix_trigger_sql()
            )
        ):
            detected.append(
                "trigger:trg_criterion_evidence_links_matrix_insert"
            )
    return detected


def required_schema_objects_missing(
    connection: sqlite3.Connection,
    *,
    schema_version: int = SCHEMA_VERSION,
) -> list[str]:
    required_tables = set(_SCHEMA_TABLE_INTRODUCED_VERSION)
    required_indexes = set(_SCHEMA_INDEX_INTRODUCED_VERSION)
    required_triggers = set(_SCHEMA_TRIGGER_INTRODUCED_VERSION)
    table_rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    index_rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
    trigger_rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'trigger'"
    ).fetchall()
    tables = {str(row["name"]) for row in table_rows}
    indexes = {str(row["name"]) for row in index_rows}
    triggers = {str(row["name"]) for row in trigger_rows}
    missing = [f"table:{name}" for name in sorted(required_tables - tables)]
    missing.extend(f"index:{name}" for name in sorted(required_indexes - indexes))
    missing.extend(f"trigger:{name}" for name in sorted(required_triggers - triggers))
    if "tasks" in tables:
        task_column_rows = connection.execute("PRAGMA table_info(tasks)").fetchall()
        task_columns = {str(row["name"]) for row in task_column_rows}
        required_task_columns = {
            "task_id",
            "project_id",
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
            "tags",
            "created_at",
            "updated_at",
            "completed_at",
            "completion_commit_required",
            "completion_commit_hash",
            "completion_evidence_kind",
            "completion_evidence_revision",
            "completion_evidence_reason",
            "external_revision_approved",
            "review_target_kind",
            "review_target_value",
            "review_target_generation",
            "review_target_base_revision",
            "current_contract_revision",
            "completion_history_coverage",
            "current_authority_snapshot_id",
            "current_authority_snapshot_generation",
            "review_target_capture_version",
            "review_target_authority_snapshot_id",
            "review_target_acceptance_criterion_id",
            "review_target_verification_criterion_id",
            "review_target_artifact_manifest_id",
        }
        missing.extend(
            f"column:tasks.{name}" for name in sorted(required_task_columns - task_columns)
        )
    if "task_events" in tables:
        event_column_rows = connection.execute("PRAGMA table_info(task_events)").fetchall()
        event_columns = {str(row["name"]) for row in event_column_rows}
        required_event_columns = {
            "task_event_id",
            "task_id",
            "project_id",
            "event_type",
            "summary",
            "created_at",
            "completion_cycle_id",
        }
        missing.extend(
            f"column:task_events.{name}"
            for name in sorted(required_event_columns - event_columns)
        )
    if "task_completion_cycles" in tables:
        cycle_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(task_completion_cycles)"
            ).fetchall()
        }
        required_cycle_columns = {
            "completion_cycle_id",
            "project_id",
            "task_id",
            "saved_cycle_ordinal",
            "origin",
            "completeness",
            "completed_at",
            "recorded_at",
            "contract_revision",
            "review_tier",
            "verification_expectation",
            "verification_attestation",
            "verification_basis_version",
            "verification_expectation_digest",
            "verification_receipt_id",
            "verification_subject_basis_version",
            "subject_authority_snapshot_id",
            "subject_verification_criterion_id",
            "evidence_basis_version",
            "completion_evidence_bundle_id",
            "completion_evidence_kind",
            "completion_evidence_revision",
            "completion_evidence_reason",
            "external_revision_approved",
            "completion_commit_required",
            "completion_commit_hash",
            "review_target_kind",
            "review_target_value",
            "review_target_base_revision",
            "review_target_generation",
            "gate_basis_version",
            "review_basis_kind",
            "required_independent_passes",
            "qualifying_independent_passes",
            "changes_requested_count",
            "open_high_count",
            "open_medium_count",
            "fresh_review_required_count",
            "qualifying_receipt_id_1",
            "qualifying_receipt_id_2",
        }
        missing.extend(
            f"column:task_completion_cycles.{name}"
            for name in sorted(required_cycle_columns - cycle_columns)
        )
    if "verification_receipts" in tables:
        receipt_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(verification_receipts)"
            ).fetchall()
        }
        required_receipt_columns = {
            "verification_receipt_id",
            "project_id",
            "task_id",
            "contract_revision",
            "verification_expectation_digest",
            "command_label",
            "result",
            "duration_ms",
            "scope_coverage",
            "target_kind",
            "target_value",
            "target_base_revision",
            "target_generation",
            "created_at",
            "verification_subject_basis_version",
            "subject_authority_snapshot_id",
            "subject_verification_criterion_id",
        }
        missing.extend(
            f"column:verification_receipts.{name}"
            for name in sorted(required_receipt_columns - receipt_columns)
        )
    if "project_meta" in tables:
        project_column_rows = connection.execute("PRAGMA table_info(project_meta)").fetchall()
        project_columns = {str(row["name"]) for row in project_column_rows}
        required_project_columns = {
            "project_id",
            "canonical_path_hash",
            "display_name",
            "created_at",
            "updated_at",
            "effort_activity_generation",
            "identity_scheme",
            "binding_generation",
            "binding_reason",
            "binding_updated_at",
            "legacy_cleanup_pending",
            "legacy_cleanup_inventory",
            "legacy_cleanup_fingerprint",
        }
        missing.extend(
            f"column:project_meta.{name}"
            for name in sorted(required_project_columns - project_columns)
        )
    if "project_path_binding_history" in tables:
        history_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(project_path_binding_history)"
            ).fetchall()
        }
        required_history_columns = {
            "project_id",
            "binding_generation",
            "previous_path_hash",
            "canonical_path_hash",
            "display_name",
            "reason",
            "confirmation_token_digest",
            "bound_at",
        }
        missing.extend(
            f"column:project_path_binding_history.{name}"
            for name in sorted(required_history_columns - history_columns)
        )
    required_review_columns = {
        "review_receipts": {
            "review_receipt_id",
            "task_id",
            "project_id",
            "reviewer_key",
            "receipt_kind",
            "verdict",
            "target_kind",
            "target_value",
            "target_base_revision",
            "target_generation",
            "summary",
            "user_approved",
            "created_at",
            "review_provenance_basis_version",
            "review_provenance_id",
        },
        "review_findings": {
            "review_finding_id",
            "review_receipt_id",
            "severity",
            "status",
            "summary",
            "resolution_summary",
            "created_at",
            "resolved_at",
        },
    }
    for table_name, required_columns in required_review_columns.items():
        if table_name not in tables:
            continue
        column_rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
        columns = {str(row["name"]) for row in column_rows}
        missing.extend(
            f"column:{table_name}.{name}"
            for name in sorted(required_columns - columns)
        )
    if "handoff_records" in tables:
        handoff_column_rows = connection.execute(
            "PRAGMA table_info(handoff_records)"
        ).fetchall()
        handoff_columns = {str(row["name"]) for row in handoff_column_rows}
        required_handoff_columns = {
            "handoff_id",
            "project_id",
            "source_task_id",
            "source_contract_revision",
            "idempotency_key",
            "occurrence_id",
            "summary",
            "rationale",
            "state",
            "adapter_key",
            "adapter_version",
            "delivery_attempts",
            "last_delivery_code",
            "next_attempt_at",
            "claim_token",
            "claim_expires_at",
            "receiver_receipt",
            "withdraw_reason",
            "created_at",
            "updated_at",
            "handed_off_at",
            "withdrawn_at",
        }
        missing.extend(
            f"column:handoff_records.{name}"
            for name in sorted(required_handoff_columns - handoff_columns)
        )
    if "task_contract_revisions" in tables:
        contract_column_rows = connection.execute(
            "PRAGMA table_info(task_contract_revisions)"
        ).fetchall()
        contract_columns = {str(row["name"]) for row in contract_column_rows}
        required_contract_columns = {
            "contract_revision_id",
            "task_id",
            "project_id",
            "revision",
            "scope",
            "acceptance",
            "constraints_text",
            "authority_ref",
            "change_reason",
            "created_at",
        }
        missing.extend(
            f"column:task_contract_revisions.{name}"
            for name in sorted(required_contract_columns - contract_columns)
        )
    required_effort_columns = {
        "task_effort_activity": {
            "task_id",
            "project_id",
            "generation",
        },
        "task_effort_bases": {
            "task_id",
            "project_id",
            "basis_head",
            "basis_clean",
            "captured_at",
            "project_generation",
            "subject_generation",
            "other_active_at_capture",
        },
    }
    for table_name, required_columns in required_effort_columns.items():
        if table_name not in tables:
            continue
        column_rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
        columns = {str(row["name"]) for row in column_rows}
        missing.extend(
            f"column:{table_name}.{name}"
            for name in sorted(required_columns - columns)
        )
    if "project_maintenance" in tables:
        maintenance_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(project_maintenance)"
            ).fetchall()
        }
        required_maintenance_columns = {
            "project_id",
            "enabled_at",
            "backup_interval_minutes",
            "backup_generations",
            "applied_backup_generations",
            "backup_last_success_at",
            "backup_last_outcome_code",
            "backup_last_outcome_at",
            "latest_backup_generation_id",
            "viewer_last_success_at",
            "viewer_last_outcome_code",
            "viewer_last_outcome_at",
        }
        missing.extend(
            f"column:project_maintenance.{name}"
            for name in sorted(required_maintenance_columns - maintenance_columns)
        )
    if "managed_backup_generations" in tables:
        generation_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(managed_backup_generations)"
            ).fetchall()
        }
        required_generation_columns = {
            "generation_id",
            "project_id",
            "published_at",
            "publication_retention",
        }
        missing.extend(
            f"column:managed_backup_generations.{name}"
            for name in sorted(required_generation_columns - generation_columns)
        )
    if "task_checkpoints" in tables:
        checkpoint_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(task_checkpoints)"
            ).fetchall()
        }
        required_checkpoint_columns = {
            "checkpoint_id",
            "task_id",
            "project_id",
            "contract_revision",
            "summary",
            "next_action",
            "unresolved_risks_json",
            "created_at",
        }
        missing.extend(
            f"column:task_checkpoints.{name}"
            for name in sorted(required_checkpoint_columns - checkpoint_columns)
        )
    if "viewer_maintenance_state" in tables:
        viewer_columns = {
            str(row["name"])
            for row in connection.execute(
                "PRAGMA table_info(viewer_maintenance_state)"
            ).fetchall()
        }
        required_viewer_columns = {
            "project_id",
            "source_generation",
            "rendered_generation",
            "last_success_at",
            "last_outcome_code",
            "last_outcome_at",
        }
        missing.extend(
            f"column:viewer_maintenance_state.{name}"
            for name in sorted(required_viewer_columns - viewer_columns)
        )
    for table_name, required_columns in _EVIDENCE_LEDGER_REQUIRED_COLUMNS.items():
        if table_name not in tables:
            continue
        columns = {
            str(row["name"])
            for row in connection.execute(
                f"PRAGMA table_info({_quoted_identifier(table_name)})"
            ).fetchall()
        }
        missing.extend(
            f"column:{table_name}.{name}"
            for name in sorted(required_columns - columns)
        )
    if schema_version >= 26 and not _schema_requirement_is_present(
        connection, "column:task_owner_transitions.policy_version"
    ):
        missing.append("column:task_owner_transitions.policy_version")
    return [requirement for requirement in missing
            if _schema_requirement_introduced_version(requirement) <= schema_version]


def schema_objects_inconsistent_with_version(
    connection: sqlite3.Connection,
    schema_version: int,
) -> list[str]:
    """Reject missing own-version structure and markers from later migrations."""
    return [
        *required_schema_objects_missing(
            connection,
            schema_version=schema_version,
        ),
        *newer_schema_markers_present(connection, schema_version),
    ]


def apply_initial_schema_migration(connection: sqlite3.Connection) -> None:
    applied_at = utc_now()
    connection.executescript(initial_schema_sql())
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
        (1, "initial_schema", applied_at),
    )


def apply_completion_commit_migration(connection: sqlite3.Connection) -> None:
    applied_at = utc_now()
    if not column_exists(connection, "tasks", "completion_commit_required"):
        connection.execute(
            """
            ALTER TABLE tasks
              ADD COLUMN completion_commit_required INTEGER NOT NULL DEFAULT 1
              CHECK (completion_commit_required IN (0, 1))
            """
        )
    if not column_exists(connection, "tasks", "completion_commit_hash"):
        connection.execute(
            """
            ALTER TABLE tasks
              ADD COLUMN completion_commit_hash TEXT NOT NULL DEFAULT ''
            """
        )
    connection.executescript(completion_commit_schema_sql())
    connection.execute(
        "INSERT OR IGNORE INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
        (2, "completion_commit_columns", applied_at),
    )


def apply_paused_state_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Rebuild the task parent table safely while preserving task-event links."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "paused-state migration requires no active transaction",
        )
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0:
            raise StorageError("internal_error", "could not disable foreign key enforcement")
        connection.execute("BEGIN IMMEDIATE")
        task_ids_before = [
            str(row["task_id"])
            for row in connection.execute("SELECT task_id FROM tasks ORDER BY task_id").fetchall()
        ]
        event_links_before = [
            (str(row["task_event_id"]), str(row["task_id"]))
            for row in connection.execute(
                "SELECT task_event_id, task_id FROM task_events ORDER BY task_event_id"
            ).fetchall()
        ]
        connection.execute("DROP TABLE IF EXISTS tasks_v3")
        connection.execute(paused_tasks_schema_sql())
        connection.execute(
            """
            INSERT INTO tasks_v3(
              task_id, project_id, title, description, kind, lane, lane_order,
              priority, status, blocked_reason, pause_reason, review_tier,
              verification, tags, created_at, updated_at, completed_at,
              completion_commit_required, completion_commit_hash
            )
            SELECT
              task_id, project_id, title, description, kind, lane, lane_order,
              priority, status, blocked_reason, '', review_tier,
              verification, tags, created_at, updated_at, completed_at,
              completion_commit_required, completion_commit_hash
              FROM tasks
            """
        )
        if fail_stage == "after_copy":
            raise StorageError("internal_error", "injected paused-state migration failure")
        connection.execute("DROP TABLE tasks")
        connection.execute("ALTER TABLE tasks_v3 RENAME TO tasks")
        create_task_indexes(connection)
        task_ids_after = [
            str(row["task_id"])
            for row in connection.execute("SELECT task_id FROM tasks ORDER BY task_id").fetchall()
        ]
        event_links_after = [
            (str(row["task_event_id"]), str(row["task_id"]))
            for row in connection.execute(
                "SELECT task_event_id, task_id FROM task_events ORDER BY task_event_id"
            ).fetchall()
        ]
        if task_ids_after != task_ids_before or event_links_after != event_links_before:
            raise StorageError("internal_error", "paused-state migration changed task or event identities")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise StorageError("internal_error", "paused-state migration produced foreign key violations")
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (3, "paused_state", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError("internal_error", "injected paused-state migration failure")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
            raise StorageError("internal_error", "could not restore foreign key enforcement")


def apply_completion_evidence_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> int:
    """Add typed completion evidence while preserving every legacy projection."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "completion-evidence migration requires no active transaction",
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        if not column_exists(connection, "tasks", "completion_evidence_kind"):
            connection.execute(
                """
                ALTER TABLE tasks
                  ADD COLUMN completion_evidence_kind TEXT NOT NULL DEFAULT 'none'
                  CHECK (completion_evidence_kind IN (
                    'none', 'git_commit', 'external_revision',
                    'commit_not_required', 'legacy_unverified'
                  ))
                """
            )
        if not column_exists(connection, "tasks", "completion_evidence_revision"):
            connection.execute(
                """
                ALTER TABLE tasks
                  ADD COLUMN completion_evidence_revision TEXT NOT NULL DEFAULT ''
                """
            )
        if not column_exists(connection, "tasks", "completion_evidence_reason"):
            connection.execute(
                """
                ALTER TABLE tasks
                  ADD COLUMN completion_evidence_reason TEXT NOT NULL DEFAULT ''
                """
            )
        if not column_exists(connection, "tasks", "external_revision_approved"):
            connection.execute(
                """
                ALTER TABLE tasks
                  ADD COLUMN external_revision_approved INTEGER NOT NULL DEFAULT 0
                  CHECK (external_revision_approved IN (0, 1))
                """
            )

        inconsistent_count = int(
            connection.execute(
                """
                SELECT COUNT(*)
                  FROM tasks
                 WHERE completion_commit_required = 0
                   AND completion_commit_hash != ''
                """
            ).fetchone()[0]
        )
        connection.execute(
            """
            UPDATE tasks
               SET completion_evidence_kind = CASE
                     WHEN completion_commit_required = 1 AND completion_commit_hash = ''
                       THEN 'none'
                     WHEN completion_commit_required = 0 AND completion_commit_hash = ''
                       THEN 'commit_not_required'
                     ELSE 'legacy_unverified'
                   END,
                   completion_evidence_revision = CASE
                     WHEN completion_commit_hash != '' THEN completion_commit_hash
                     ELSE ''
                   END,
                   completion_evidence_reason = '',
                   external_revision_approved = 0
            """
        )
        if fail_stage == "after_mapping":
            raise StorageError("internal_error", "injected completion-evidence migration failure")
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (4, "typed_completion_evidence", utc_now()),
        )
        connection.commit()
        return inconsistent_count
    except Exception:
        connection.rollback()
        raise


def apply_review_evidence_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add append-only structured review evidence without synthesizing history."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "review-evidence migration requires no active transaction",
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        if not column_exists(connection, "tasks", "review_target_kind"):
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN review_target_kind TEXT NOT NULL DEFAULT ''"
            )
        if not column_exists(connection, "tasks", "review_target_value"):
            connection.execute(
                "ALTER TABLE tasks ADD COLUMN review_target_value TEXT NOT NULL DEFAULT ''"
            )
        if not column_exists(connection, "tasks", "review_target_generation"):
            connection.execute(
                """
                ALTER TABLE tasks
                  ADD COLUMN review_target_generation INTEGER NOT NULL DEFAULT 0
                  CHECK (review_target_generation >= 0)
                """
            )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS review_receipts (
              review_receipt_id TEXT PRIMARY KEY,
              task_id TEXT NOT NULL,
              project_id TEXT NOT NULL,
              reviewer_key TEXT NOT NULL,
              receipt_kind TEXT NOT NULL CHECK (receipt_kind IN (
                'independent', 'self_review_fallback', 'not_required'
              )),
              verdict TEXT NOT NULL CHECK (verdict IN (
                'pass', 'changes_requested', 'not_required'
              )),
              target_kind TEXT NOT NULL CHECK (target_kind IN (
                'git_commit', 'diff_fingerprint', 'external_revision'
              )),
              target_value TEXT NOT NULL,
              target_generation INTEGER NOT NULL CHECK (target_generation > 0),
              summary TEXT NOT NULL DEFAULT '',
              user_approved INTEGER NOT NULL DEFAULT 0 CHECK (user_approved IN (0, 1)),
              created_at TEXT NOT NULL,
              UNIQUE (task_id, target_generation, reviewer_key),
              CHECK (reviewer_key != ''),
              CHECK (target_value != ''),
              CHECK (
                (receipt_kind = 'independent'
                  AND verdict IN ('pass', 'changes_requested')
                  AND user_approved = 0) OR
                (receipt_kind = 'self_review_fallback'
                  AND verdict IN ('pass', 'changes_requested')) OR
                (receipt_kind = 'not_required'
                  AND verdict = 'not_required'
                  AND user_approved = 0
                  AND summary != '')
              ),
              FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS review_findings (
              review_finding_id TEXT PRIMARY KEY,
              review_receipt_id TEXT NOT NULL,
              severity TEXT NOT NULL CHECK (severity IN ('high', 'medium', 'low')),
              status TEXT NOT NULL CHECK (status IN ('open', 'resolved')),
              summary TEXT NOT NULL,
              resolution_summary TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL,
              resolved_at TEXT,
              FOREIGN KEY (review_receipt_id) REFERENCES review_receipts(review_receipt_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_review_receipts_task_target_verdict
              ON review_receipts(
                task_id, target_generation, target_kind, target_value, verdict
              )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_review_receipts_task_reviewer_generation
              ON review_receipts(task_id, target_generation, reviewer_key)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_review_findings_status_severity_receipt
              ON review_findings(status, severity, review_receipt_id)
            """
        )
        if fail_stage == "after_schema":
            raise StorageError("internal_error", "injected review-evidence migration failure")
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (5, "structured_review_evidence", utc_now()),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def git_snapshot_review_receipts_schema_sql() -> str:
    return """
CREATE TABLE review_receipts_v6 (
  review_receipt_id TEXT PRIMARY KEY,
  task_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  reviewer_key TEXT NOT NULL,
  receipt_kind TEXT NOT NULL CHECK (receipt_kind IN (
    'independent', 'self_review_fallback', 'not_required'
  )),
  verdict TEXT NOT NULL CHECK (verdict IN (
    'pass', 'changes_requested', 'not_required'
  )),
  target_kind TEXT NOT NULL CHECK (target_kind IN (
    'git_commit', 'diff_fingerprint', 'external_revision', 'git_snapshot'
  )),
  target_value TEXT NOT NULL,
  target_base_revision TEXT NOT NULL DEFAULT '',
  target_generation INTEGER NOT NULL CHECK (target_generation > 0),
  summary TEXT NOT NULL DEFAULT '',
  user_approved INTEGER NOT NULL DEFAULT 0 CHECK (user_approved IN (0, 1)),
  created_at TEXT NOT NULL,
  UNIQUE (task_id, target_generation, reviewer_key),
  CHECK (reviewer_key != ''),
  CHECK (target_value != ''),
  CHECK (
    (target_kind = 'git_snapshot' AND target_base_revision != '') OR
    (target_kind != 'git_snapshot' AND target_base_revision = '')
  ),
  CHECK (
    (receipt_kind = 'independent'
      AND verdict IN ('pass', 'changes_requested')
      AND user_approved = 0) OR
    (receipt_kind = 'self_review_fallback'
      AND verdict IN ('pass', 'changes_requested')) OR
    (receipt_kind = 'not_required'
      AND verdict = 'not_required'
      AND user_approved = 0
      AND summary != '')
  ),
  FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);
"""


def create_review_receipt_indexes(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE INDEX idx_review_receipts_task_target_verdict
          ON review_receipts(
            task_id, target_generation, target_kind, target_value,
            target_base_revision, verdict
          )
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_review_receipts_task_reviewer_generation
          ON review_receipts(task_id, target_generation, reviewer_key)
        """
    )


def apply_git_snapshot_schema_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add target-base storage while preserving receipt and finding identities."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "git-snapshot migration requires no active transaction",
        )
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0:
            raise StorageError("internal_error", "could not disable foreign key enforcement")
        connection.execute("BEGIN IMMEDIATE")
        if not column_exists(connection, "tasks", "review_target_base_revision"):
            connection.execute(
                """
                ALTER TABLE tasks
                  ADD COLUMN review_target_base_revision TEXT NOT NULL DEFAULT ''
                """
            )

        receipt_rows_before = [
            tuple(row)
            for row in connection.execute(
                """
                SELECT review_receipt_id, task_id, project_id, reviewer_key,
                       receipt_kind, verdict, target_kind, target_value,
                       target_generation, summary, user_approved, created_at
                  FROM review_receipts
                 ORDER BY review_receipt_id
                """
            ).fetchall()
        ]
        finding_links_before = [
            (str(row["review_finding_id"]), str(row["review_receipt_id"]))
            for row in connection.execute(
                """
                SELECT review_finding_id, review_receipt_id
                  FROM review_findings
                 ORDER BY review_finding_id
                """
            ).fetchall()
        ]
        connection.execute("DROP TABLE IF EXISTS review_receipts_v6")
        connection.execute(git_snapshot_review_receipts_schema_sql())
        connection.execute(
            """
            INSERT INTO review_receipts_v6(
              review_receipt_id, task_id, project_id, reviewer_key, receipt_kind,
              verdict, target_kind, target_value, target_base_revision,
              target_generation, summary, user_approved, created_at
            )
            SELECT
              review_receipt_id, task_id, project_id, reviewer_key, receipt_kind,
              verdict, target_kind, target_value, '', target_generation,
              summary, user_approved, created_at
              FROM review_receipts
            """
        )
        if fail_stage == "after_copy":
            raise StorageError("internal_error", "injected git-snapshot migration failure")
        connection.execute("DROP TABLE review_receipts")
        connection.execute("ALTER TABLE review_receipts_v6 RENAME TO review_receipts")
        create_review_receipt_indexes(connection)

        receipt_rows_after = [
            tuple(row)
            for row in connection.execute(
                """
                SELECT review_receipt_id, task_id, project_id, reviewer_key,
                       receipt_kind, verdict, target_kind, target_value,
                       target_generation, summary, user_approved, created_at
                  FROM review_receipts
                 ORDER BY review_receipt_id
                """
            ).fetchall()
        ]
        finding_links_after = [
            (str(row["review_finding_id"]), str(row["review_receipt_id"]))
            for row in connection.execute(
                """
                SELECT review_finding_id, review_receipt_id
                  FROM review_findings
                 ORDER BY review_finding_id
                """
            ).fetchall()
        ]
        if (
            receipt_rows_after != receipt_rows_before
            or finding_links_after != finding_links_before
        ):
            raise StorageError(
                "internal_error",
                "git-snapshot migration changed review evidence identities",
            )
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise StorageError(
                "internal_error",
                "git-snapshot migration produced foreign key violations",
            )
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (6, "git_snapshot_target_base", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError("internal_error", "injected git-snapshot migration failure")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.execute("PRAGMA foreign_keys = ON")
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
            raise StorageError("internal_error", "could not restore foreign key enforcement")


def apply_handoff_outbox_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add the local handoff outbox without changing existing task data."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "handoff-outbox migration requires no active transaction",
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            CREATE TABLE handoff_records (
              handoff_id TEXT PRIMARY KEY,
              project_id TEXT NOT NULL,
              source_task_id TEXT NOT NULL,
              source_contract_revision INTEGER NOT NULL DEFAULT 0
                CHECK (source_contract_revision >= 0),
              idempotency_key TEXT NOT NULL,
              occurrence_id TEXT NOT NULL DEFAULT '',
              summary TEXT NOT NULL,
              rationale TEXT NOT NULL DEFAULT '',
              state TEXT NOT NULL CHECK (state IN (
                'pending_handoff',
                'handed_off',
                'handoff_withdrawn_by_user'
              )),
              adapter_key TEXT NOT NULL DEFAULT '',
              adapter_version TEXT NOT NULL DEFAULT '',
              delivery_attempts INTEGER NOT NULL DEFAULT 0
                CHECK (delivery_attempts >= 0),
              last_delivery_code TEXT NOT NULL DEFAULT '',
              next_attempt_at TEXT,
              claim_token TEXT NOT NULL DEFAULT '',
              claim_expires_at TEXT,
              receiver_receipt TEXT NOT NULL DEFAULT '',
              withdraw_reason TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              handed_off_at TEXT,
              withdrawn_at TEXT,
              UNIQUE (project_id, idempotency_key),
              FOREIGN KEY (source_task_id) REFERENCES tasks(task_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_handoff_project_state_created
              ON handoff_records(project_id, state, created_at, handoff_id)
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_handoff_project_source
              ON handoff_records(project_id, source_task_id, created_at, handoff_id)
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_handoff_due_claim
              ON handoff_records(project_id, state, claim_expires_at)
            """
        )
        if fail_stage == "after_schema":
            raise StorageError("internal_error", "injected handoff-outbox migration failure")
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (7, "local_handoff_outbox", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError("internal_error", "injected handoff-outbox migration failure")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def apply_task_contract_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add immutable Task Contract revisions without rewriting legacy task rows."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "task-contract migration requires no active transaction",
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            ALTER TABLE tasks
              ADD COLUMN current_contract_revision INTEGER NOT NULL DEFAULT 0
              CHECK (current_contract_revision >= 0)
            """
        )
        if fail_stage == "after_task_column":
            raise StorageError("internal_error", "injected task-contract migration failure")
        connection.execute(
            """
            CREATE TABLE task_contract_revisions (
              contract_revision_id TEXT PRIMARY KEY,
              task_id TEXT NOT NULL,
              project_id TEXT NOT NULL,
              revision INTEGER NOT NULL CHECK (revision > 0),
              scope TEXT NOT NULL,
              acceptance TEXT NOT NULL,
              constraints_text TEXT NOT NULL DEFAULT '',
              authority_ref TEXT NOT NULL DEFAULT '',
              change_reason TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL,
              UNIQUE (task_id, revision),
              FOREIGN KEY (task_id) REFERENCES tasks(task_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_contract_project_task_revision
              ON task_contract_revisions(project_id, task_id, revision)
            """
        )
        if fail_stage == "after_schema":
            raise StorageError("internal_error", "injected task-contract migration failure")
        nonzero_pointer_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM tasks WHERE current_contract_revision != 0"
            ).fetchone()[0]
        )
        if nonzero_pointer_count:
            raise StorageError(
                "internal_error",
                "task-contract migration did not preserve revision-zero compatibility",
            )
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (8, "task_contract_revisions", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError("internal_error", "injected task-contract migration failure")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def apply_effort_advisory_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add the minimal basis and activity data required by Effort Advisory."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "effort-advisory migration requires no active transaction",
        )
    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            ALTER TABLE project_meta
              ADD COLUMN effort_activity_generation INTEGER NOT NULL DEFAULT 0
              CHECK (effort_activity_generation >= 0)
            """
        )
        if fail_stage == "after_project_column":
            raise StorageError("internal_error", "injected effort-advisory migration failure")
        connection.execute(
            """
            CREATE TABLE task_effort_activity (
              task_id TEXT PRIMARY KEY,
              project_id TEXT NOT NULL,
              generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
              FOREIGN KEY (task_id) REFERENCES tasks(task_id),
              FOREIGN KEY (project_id) REFERENCES project_meta(project_id)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE task_effort_bases (
              task_id TEXT PRIMARY KEY,
              project_id TEXT NOT NULL,
              basis_head TEXT NOT NULL,
              basis_clean INTEGER NOT NULL CHECK (basis_clean IN (0, 1)),
              captured_at TEXT NOT NULL,
              project_generation INTEGER NOT NULL CHECK (project_generation >= 0),
              subject_generation INTEGER NOT NULL CHECK (subject_generation >= 0),
              other_active_at_capture INTEGER NOT NULL
                CHECK (other_active_at_capture IN (0, 1)),
              FOREIGN KEY (task_id) REFERENCES tasks(task_id),
              FOREIGN KEY (project_id) REFERENCES project_meta(project_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_effort_bases_project
              ON task_effort_bases(project_id, captured_at, task_id)
            """
        )
        if fail_stage == "after_schema":
            raise StorageError("internal_error", "injected effort-advisory migration failure")
        legacy_counts = (
            int(connection.execute("SELECT COUNT(*) FROM task_effort_activity").fetchone()[0]),
            int(connection.execute("SELECT COUNT(*) FROM task_effort_bases").fetchone()[0]),
            int(
                connection.execute(
                    "SELECT COUNT(*) FROM project_meta WHERE effort_activity_generation != 0"
                ).fetchone()[0]
            ),
        )
        if legacy_counts != (0, 0, 0):
            raise StorageError(
                "internal_error",
                "effort-advisory migration did not preserve a strict disabled baseline",
            )
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (9, "informational_effort_advisory", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError("internal_error", "injected effort-advisory migration failure")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def apply_project_maintenance_migration(
    connection: sqlite3.Connection,
    *,
    setup_backup: MigrationBackupMetadata | None = None,
    fail_stage: str | None = None,
) -> None:
    """Add the partial one-row maintenance state used by setup and doctor."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "project-maintenance migration requires no active transaction",
        )
    existing_version = current_schema_version(connection)
    if existing_version >= 10:
        maintenance_missing = {
            item
            for item in required_schema_objects_missing(connection)
            if item == "table:project_maintenance"
            or item == "trigger:trg_project_maintenance_enabled_at_immutable"
            or item.startswith("column:project_maintenance.")
        }
        if (
            missing_migration_versions(connection, existing_version)
            or maintenance_missing
        ):
            raise StorageError(
                "migration_required",
                "project-maintenance migration is incomplete",
            )
        return
    if setup_backup is not None:
        validate_migration_backup_metadata(setup_backup)

    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            CREATE TABLE project_maintenance (
              project_id TEXT PRIMARY KEY,
              enabled_at TEXT,
              backup_interval_minutes INTEGER
                CHECK (
                  backup_interval_minutes IS NULL
                  OR backup_interval_minutes BETWEEN 1 AND 1440
                ),
              backup_generations INTEGER
                CHECK (
                  backup_generations IS NULL
                  OR backup_generations BETWEEN 1 AND 20
                ),
              applied_backup_generations INTEGER
                CHECK (
                  applied_backup_generations IS NULL
                  OR applied_backup_generations BETWEEN 1 AND 20
                ),
              backup_last_success_at TEXT,
              backup_last_outcome_code TEXT
                CHECK (
                  backup_last_outcome_code IS NULL
                  OR backup_last_outcome_code IN ('succeeded', 'deferred', 'failed')
                ),
              backup_last_outcome_at TEXT,
              latest_backup_generation_id TEXT
                CHECK (
                  latest_backup_generation_id IS NULL
                  OR (
                    length(latest_backup_generation_id) = 42
                    AND latest_backup_generation_id GLOB
                      'tg_backup_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'
                  )
                ),
              viewer_last_success_at TEXT,
              viewer_last_outcome_code TEXT
                CHECK (
                  viewer_last_outcome_code IS NULL
                  OR viewer_last_outcome_code IN ('succeeded', 'deferred', 'failed')
                ),
              viewer_last_outcome_at TEXT,
              FOREIGN KEY (project_id) REFERENCES project_meta(project_id),
              CHECK (
                (enabled_at IS NULL
                  AND backup_interval_minutes IS NULL
                  AND backup_generations IS NULL)
                OR
                (enabled_at IS NOT NULL
                  AND backup_interval_minutes IS NOT NULL
                  AND backup_generations IS NOT NULL)
              ),
              CHECK (
                (backup_last_outcome_code IS NULL
                  AND backup_last_outcome_at IS NULL)
                OR
                (backup_last_outcome_code IS NOT NULL
                  AND backup_last_outcome_at IS NOT NULL)
              ),
              CHECK (
                (viewer_last_outcome_code IS NULL
                  AND viewer_last_outcome_at IS NULL)
                OR
                (viewer_last_outcome_code IS NOT NULL
                  AND viewer_last_outcome_at IS NOT NULL)
              ),
              CHECK (
                (backup_last_success_at IS NULL
                  AND latest_backup_generation_id IS NULL
                  AND applied_backup_generations IS NULL)
                OR
                (backup_last_success_at IS NOT NULL
                  AND latest_backup_generation_id IS NOT NULL
                  AND applied_backup_generations IS NOT NULL)
              )
            )
            """
        )
        connection.execute(
            """
            CREATE TRIGGER trg_project_maintenance_enabled_at_immutable
            BEFORE UPDATE OF enabled_at ON project_maintenance
            WHEN OLD.enabled_at IS NOT NULL AND NEW.enabled_at IS NOT OLD.enabled_at
            BEGIN
              SELECT RAISE(ABORT, 'project maintenance enabled_at is immutable');
            END
            """
        )
        if fail_stage == "after_schema":
            raise StorageError(
                "internal_error",
                "injected project-maintenance migration failure",
            )

        project_rows = connection.execute(
            "SELECT project_id FROM project_meta ORDER BY project_id"
        ).fetchall()
        if len(project_rows) > 1:
            raise StorageError(
                "internal_error",
                "project-maintenance migration found multiple project identities",
            )
        if setup_backup is not None and not project_rows:
            raise StorageError(
                "internal_error",
                "setup backup metadata requires existing project identity",
            )
        if project_rows:
            project_id = str(project_rows[0]["project_id"])
            if setup_backup is None:
                connection.execute(
                    "INSERT INTO project_maintenance(project_id) VALUES (?)",
                    (project_id,),
                )
            else:
                connection.execute(
                    """
                    INSERT INTO project_maintenance(
                      project_id, applied_backup_generations,
                      backup_last_success_at, backup_last_outcome_code,
                      backup_last_outcome_at, latest_backup_generation_id
                    ) VALUES (?, ?, ?, 'succeeded', ?, ?)
                    """,
                    (
                        project_id,
                        setup_backup.publication_retention,
                        setup_backup.published_at,
                        setup_backup.published_at,
                        setup_backup.generation_id,
                    ),
                )
        if fail_stage == "after_row":
            raise StorageError(
                "internal_error",
                "injected project-maintenance migration failure",
            )
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (10, "project_maintenance", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected project-maintenance migration failure",
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def apply_managed_backup_generations_migration(
    connection: sqlite3.Connection,
    *,
    managed_backups: tuple[MigrationBackupMetadata, ...] = (),
    fail_stage: str | None = None,
) -> None:
    """Add the bounded managed-generation set and seed validated setup copies."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "managed-backup migration requires no active transaction",
        )
    existing_version = current_schema_version(connection)
    if existing_version >= 11:
        generation_missing = {
            item
            for item in required_schema_objects_missing(connection)
            if item == "table:managed_backup_generations"
            or item == "index:idx_managed_backup_project_published"
            or item.startswith("column:managed_backup_generations.")
        }
        if (
            missing_migration_versions(connection, existing_version)
            or generation_missing
        ):
            raise StorageError(
                "migration_required",
                "managed-backup migration is incomplete",
            )
        return

    validated = validate_managed_backup_metadata_set(managed_backups)

    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            CREATE TABLE managed_backup_generations (
              generation_id TEXT PRIMARY KEY
                CHECK (
                  length(generation_id) = 42
                  AND generation_id GLOB
                    'tg_backup_[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]'
                ),
              project_id TEXT NOT NULL,
              published_at TEXT NOT NULL
                CHECK (
                  length(published_at) = 20
                  AND published_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
                ),
              publication_retention INTEGER NOT NULL
                CHECK (publication_retention BETWEEN 1 AND 20),
              FOREIGN KEY (project_id) REFERENCES project_meta(project_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_managed_backup_project_published
              ON managed_backup_generations(
                project_id, published_at, generation_id
              )
            """
        )
        if fail_stage == "after_schema":
            raise StorageError(
                "internal_error",
                "injected managed-backup migration failure",
            )

        project_rows = connection.execute(
            "SELECT project_id FROM project_meta ORDER BY project_id"
        ).fetchall()
        if len(project_rows) > 1:
            raise StorageError(
                "internal_error",
                "managed-backup migration found multiple project identities",
            )
        if validated and not project_rows:
            raise StorageError(
                "internal_error",
                "managed-backup seed requires existing project identity",
            )
        if project_rows:
            project_id = str(project_rows[0]["project_id"])
            maintenance = connection.execute(
                """
                SELECT applied_backup_generations, backup_last_success_at,
                       latest_backup_generation_id
                  FROM project_maintenance
                 WHERE project_id = ?
                """,
                (project_id,),
            ).fetchone()
            if maintenance is None:
                raise StorageError(
                    "internal_error",
                    "managed-backup migration requires maintenance state",
                )
            latest_id = (
                str(maintenance["latest_backup_generation_id"])
                if maintenance["latest_backup_generation_id"] is not None
                else None
            )
            if latest_id is None:
                if validated:
                    raise StorageError(
                        "internal_error",
                        "managed-backup seed has no matching latest generation",
                    )
            else:
                latest = next(
                    (
                        metadata
                        for metadata in validated
                        if metadata.generation_id == latest_id
                    ),
                    None,
                )
                applied_backup_generations = validate_sqlite_integer_storage_class(
                    maintenance["applied_backup_generations"]
                )
                if (
                    latest is None
                    or latest.published_at
                    != str(maintenance["backup_last_success_at"])
                    or latest.publication_retention
                    != applied_backup_generations
                ):
                    raise StorageError(
                        "internal_error",
                        "managed-backup seed does not match latest generation",
                    )
            for metadata in validated:
                _insert_managed_backup_generation(
                    connection,
                    project_id,
                    metadata,
                    allow_existing=False,
                )
        if fail_stage == "after_rows":
            raise StorageError(
                "internal_error",
                "injected managed-backup migration failure",
            )
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (11, "managed_backup_generations", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected managed-backup migration failure",
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def apply_task_checkpoints_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add the append-only typed continuation checkpoint store."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "task-checkpoint migration requires no active transaction",
        )
    existing_version = current_schema_version(connection)
    if existing_version >= 12:
        checkpoint_missing = {
            item
            for item in required_schema_objects_missing(connection)
            if item == "table:task_checkpoints"
            or item == "index:idx_checkpoints_project_task_created"
            or item.startswith("column:task_checkpoints.")
        }
        if (
            missing_migration_versions(connection, existing_version)
            or checkpoint_missing
        ):
            raise StorageError(
                "migration_required",
                "task-checkpoint migration is incomplete",
            )
        return

    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            CREATE TABLE task_checkpoints (
              checkpoint_id TEXT PRIMARY KEY
                CHECK (
                  length(CAST(checkpoint_id AS BLOB)) BETWEEN 1 AND 128
                ),
              task_id TEXT NOT NULL,
              project_id TEXT NOT NULL,
              contract_revision INTEGER NOT NULL
                CHECK (contract_revision >= 0),
              summary TEXT NOT NULL
                CHECK (
                  length(CAST(summary AS BLOB)) BETWEEN 1 AND 1024
                ),
              next_action TEXT NOT NULL
                CHECK (
                  length(CAST(next_action AS BLOB)) BETWEEN 1 AND 1024
                ),
              unresolved_risks_json TEXT NOT NULL DEFAULT '[]'
                CHECK (
                  length(CAST(unresolved_risks_json AS BLOB))
                    BETWEEN 2 AND 24601
                ),
              created_at TEXT NOT NULL
                CHECK (
                  length(created_at) = 20
                  AND created_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
                ),
              FOREIGN KEY (task_id) REFERENCES tasks(task_id),
              FOREIGN KEY (project_id) REFERENCES project_meta(project_id)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX idx_checkpoints_project_task_created
              ON task_checkpoints(
                project_id, task_id, created_at, checkpoint_id
              )
            """
        )
        if fail_stage == "after_schema":
            raise StorageError(
                "internal_error",
                "injected task-checkpoint migration failure",
            )
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (12, "task_checkpoints", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected task-checkpoint migration failure",
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def apply_viewer_maintenance_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add bounded source/render generations for the canonical Viewer."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "Viewer-maintenance migration requires no active transaction",
        )
    existing_version = current_schema_version(connection)
    if existing_version >= 13:
        viewer_missing = {
            item
            for item in required_schema_objects_missing(connection)
            if item == "table:viewer_maintenance_state"
            or item == "trigger:trg_task_events_viewer_generation"
            or item.startswith("column:viewer_maintenance_state.")
        }
        if (
            missing_migration_versions(connection, existing_version)
            or viewer_missing
        ):
            raise StorageError(
                "migration_required",
                "Viewer-maintenance migration is incomplete",
            )
        return
    if existing_version != 12:
        raise StorageError(
            "migration_required",
            "Viewer-maintenance migration requires schema version 12",
        )
    if missing_migration_versions(connection, existing_version):
        raise StorageError(
            "migration_required",
            "Viewer-maintenance migration requires complete schema version 12 history",
        )

    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(
            """
            CREATE TABLE viewer_maintenance_state (
              project_id TEXT PRIMARY KEY,
              source_generation INTEGER NOT NULL
                CHECK (source_generation >= 0),
              rendered_generation INTEGER
                CHECK (
                  rendered_generation IS NULL
                  OR (
                    rendered_generation >= 0
                    AND rendered_generation <= source_generation
                  )
                ),
              last_success_at TEXT,
              last_outcome_code TEXT
                CHECK (
                  last_outcome_code IS NULL
                  OR last_outcome_code IN ('succeeded', 'deferred', 'failed')
                ),
              last_outcome_at TEXT,
              FOREIGN KEY (project_id) REFERENCES project_meta(project_id),
              CHECK (
                last_success_at IS NULL
                OR (
                  length(last_success_at) = 20
                  AND last_success_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
                )
              ),
              CHECK (
                last_outcome_at IS NULL
                OR (
                  length(last_outcome_at) = 20
                  AND last_outcome_at GLOB
                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'
                )
              ),
              CHECK (
                (last_outcome_code IS NULL AND last_outcome_at IS NULL)
                OR
                (last_outcome_code IS NOT NULL AND last_outcome_at IS NOT NULL)
              )
            )
            """
        )
        connection.execute(
            """
            CREATE TRIGGER trg_task_events_viewer_generation
            AFTER INSERT ON task_events
            BEGIN
              UPDATE viewer_maintenance_state
                 SET source_generation = source_generation + 1
               WHERE project_id = NEW.project_id
                 AND source_generation < 9223372036854775807;
              SELECT CASE
                WHEN changes() != 1
                THEN RAISE(ABORT, 'Viewer generation state is unavailable')
              END;
            END
            """
        )
        if fail_stage == "after_schema":
            raise StorageError(
                "internal_error",
                "injected Viewer-maintenance migration failure",
            )

        project_rows = connection.execute(
            "SELECT project_id FROM project_meta ORDER BY project_id"
        ).fetchall()
        if len(project_rows) > 1:
            raise StorageError(
                "internal_error",
                "Viewer-maintenance migration found multiple project identities",
            )
        if project_rows:
            project_id = str(project_rows[0]["project_id"])
            legacy = connection.execute(
                """
                SELECT viewer_last_success_at, viewer_last_outcome_code,
                       viewer_last_outcome_at
                  FROM project_maintenance
                 WHERE project_id = ?
                """,
                (project_id,),
            ).fetchone()
            if legacy is None:
                raise StorageError(
                    "migration_required",
                    "Viewer-maintenance migration requires maintenance state",
                )
            last_success_at = (
                validate_utc_timestamp(
                    str(legacy["viewer_last_success_at"]),
                    field="Viewer success time",
                )
                if legacy["viewer_last_success_at"] is not None
                else None
            )
            last_outcome_code = (
                str(legacy["viewer_last_outcome_code"])
                if legacy["viewer_last_outcome_code"] is not None
                else None
            )
            if last_outcome_code not in {
                None,
                "succeeded",
                "deferred",
                "failed",
            }:
                raise StorageError(
                    "migration_required",
                    "Viewer-maintenance outcome is invalid",
                )
            last_outcome_at = (
                validate_utc_timestamp(
                    str(legacy["viewer_last_outcome_at"]),
                    field="Viewer outcome time",
                )
                if legacy["viewer_last_outcome_at"] is not None
                else None
            )
            if (last_outcome_code is None) != (last_outcome_at is None):
                raise StorageError(
                    "migration_required",
                    "Viewer-maintenance outcome is incomplete",
                )
            connection.execute(
                """
                INSERT INTO viewer_maintenance_state(
                  project_id, source_generation, rendered_generation,
                  last_success_at, last_outcome_code, last_outcome_at
                ) VALUES (?, 0, NULL, ?, ?, ?)
                """,
                (
                    project_id,
                    last_success_at,
                    last_outcome_code,
                    last_outcome_at,
                ),
            )
        if fail_stage == "after_row":
            raise StorageError(
                "internal_error",
                "injected Viewer-maintenance migration failure",
            )
        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (13, "viewer_maintenance_state", utc_now()),
        )
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected Viewer-maintenance migration failure",
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def apply_project_identity_bindings_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add stable identity and append-only path-binding metadata."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "project-identity migration requires no active transaction",
        )
    existing_version = current_schema_version(connection)
    if existing_version >= 14:
        if missing_migration_versions(connection, existing_version) or (
            required_schema_objects_missing(
                connection,
                schema_version=existing_version,
            )
        ):
            raise StorageError(
                "migration_required",
                "project-identity migration is incomplete",
            )
        return
    if existing_version != 13:
        raise StorageError(
            "migration_required",
            "project-identity migration requires schema version 13",
        )
    if missing_migration_versions(connection, existing_version):
        raise StorageError(
            "migration_required",
            "project-identity migration requires complete schema version 13 history",
        )

    migration_time = utc_now()
    connection.execute("BEGIN IMMEDIATE")
    try:
        project_rows = connection.execute(
            """
            SELECT project_id, canonical_path_hash, display_name, created_at,
                   updated_at
              FROM project_meta
             ORDER BY project_id
            """
        ).fetchall()
        if len(project_rows) > 1:
            raise _unreadable_project_state()

        new_columns = (
            (
                "identity_scheme",
                """
                ALTER TABLE project_meta
                  ADD COLUMN identity_scheme TEXT NOT NULL DEFAULT 'legacy_path_v1'
                  CHECK (identity_scheme IN ('legacy_path_v1', 'uuid_v1'))
                """,
            ),
            (
                "binding_generation",
                """
                ALTER TABLE project_meta
                  ADD COLUMN binding_generation INTEGER NOT NULL DEFAULT 1
                  CHECK (binding_generation >= 1)
                """,
            ),
            (
                "binding_reason",
                """
                ALTER TABLE project_meta
                  ADD COLUMN binding_reason TEXT NOT NULL DEFAULT 'legacy_migration'
                  CHECK (
                    binding_reason IN (
                      'legacy_migration', 'fresh_setup', 'confirmed_relocation'
                    )
                  )
                """,
            ),
            (
                "binding_updated_at",
                """
                ALTER TABLE project_meta
                  ADD COLUMN binding_updated_at TEXT NOT NULL
                  DEFAULT '1970-01-01T00:00:00Z'
                """,
            ),
            (
                "legacy_cleanup_pending",
                """
                ALTER TABLE project_meta
                  ADD COLUMN legacy_cleanup_pending INTEGER NOT NULL DEFAULT 0
                  CHECK (legacy_cleanup_pending IN (0, 1))
                """,
            ),
            (
                "legacy_cleanup_inventory",
                """
                ALTER TABLE project_meta
                  ADD COLUMN legacy_cleanup_inventory TEXT
                  CHECK (
                    legacy_cleanup_inventory IS NULL
                    OR length(legacy_cleanup_inventory) BETWEEN 1 AND 16384
                  )
                """,
            ),
            (
                "legacy_cleanup_fingerprint",
                """
                ALTER TABLE project_meta
                  ADD COLUMN legacy_cleanup_fingerprint TEXT
                  CHECK (
                    legacy_cleanup_fingerprint IS NULL
                    OR (
                      length(legacy_cleanup_fingerprint) = 64
                      AND legacy_cleanup_fingerprint NOT GLOB '*[^0-9a-f]*'
                    )
                  )
                """,
            ),
        )
        for column_name, statement in new_columns:
            if column_exists(connection, "project_meta", column_name):
                raise StorageError(
                    "migration_required",
                    "project-identity migration is incomplete",
                )
            connection.execute(statement)

        if fail_stage == "after_columns":
            raise StorageError(
                "internal_error",
                "injected project-identity migration failure",
            )

        connection.execute(
            """
            CREATE TABLE project_path_binding_history (
              project_id TEXT NOT NULL,
              binding_generation INTEGER NOT NULL
                CHECK (binding_generation >= 1),
              previous_path_hash TEXT,
              canonical_path_hash TEXT NOT NULL,
              display_name TEXT NOT NULL
                CHECK (length(display_name) BETWEEN 1 AND 200),
              reason TEXT NOT NULL
                CHECK (
                  reason IN (
                    'legacy_migration', 'fresh_setup', 'confirmed_relocation'
                  )
                ),
              confirmation_token_digest TEXT,
              bound_at TEXT NOT NULL,
              PRIMARY KEY (project_id, binding_generation),
              FOREIGN KEY (project_id) REFERENCES project_meta(project_id),
              CHECK (
                length(canonical_path_hash) = 64
                AND canonical_path_hash NOT GLOB '*[^0-9a-f]*'
              ),
              CHECK (
                previous_path_hash IS NULL
                OR (
                  length(previous_path_hash) = 64
                  AND previous_path_hash NOT GLOB '*[^0-9a-f]*'
                )
              ),
              CHECK (
                confirmation_token_digest IS NULL
                OR (
                  length(confirmation_token_digest) = 64
                  AND confirmation_token_digest NOT GLOB '*[^0-9a-f]*'
                )
              ),
              CHECK (
                (binding_generation = 1 AND previous_path_hash IS NULL)
                OR
                (binding_generation > 1 AND previous_path_hash IS NOT NULL)
              ),
              CHECK (
                (
                  reason = 'confirmed_relocation'
                  AND binding_generation > 1
                  AND confirmation_token_digest IS NOT NULL
                )
                OR
                (
                  reason != 'confirmed_relocation'
                  AND confirmation_token_digest IS NULL
                )
              )
            )
            """
        )

        trigger_statements = (
            """
            CREATE TRIGGER trg_project_meta_identity_immutable
            BEFORE UPDATE ON project_meta
            WHEN NEW.project_id != OLD.project_id
              OR NEW.identity_scheme != OLD.identity_scheme
              OR NEW.created_at != OLD.created_at
            BEGIN
              SELECT RAISE(ABORT, 'project identity metadata is immutable');
            END
            """,
            """
            CREATE TRIGGER trg_project_meta_no_delete
            BEFORE DELETE ON project_meta
            BEGIN
              SELECT RAISE(ABORT, 'project metadata cannot be deleted');
            END
            """,
            """
            CREATE TRIGGER trg_project_meta_cleanup_insert_valid
            BEFORE INSERT ON project_meta
            WHEN NOT (
              (
                NEW.legacy_cleanup_pending = 0
                AND NEW.legacy_cleanup_inventory IS NULL
                AND NEW.legacy_cleanup_fingerprint IS NULL
              )
              OR
              (
                NEW.legacy_cleanup_pending = 1
                AND NEW.legacy_cleanup_inventory IS NOT NULL
                AND NEW.legacy_cleanup_fingerprint IS NOT NULL
                AND length(NEW.legacy_cleanup_fingerprint) = 64
                AND NEW.legacy_cleanup_fingerprint NOT GLOB '*[^0-9a-f]*'
              )
            )
            BEGIN
              SELECT RAISE(ABORT, 'legacy cleanup metadata is invalid');
            END
            """,
            """
            CREATE TRIGGER trg_project_meta_cleanup_update_valid
            BEFORE UPDATE ON project_meta
            WHEN NOT (
              (
                NEW.legacy_cleanup_pending = 0
                AND NEW.legacy_cleanup_inventory IS NULL
                AND NEW.legacy_cleanup_fingerprint IS NULL
              )
              OR
              (
                NEW.legacy_cleanup_pending = 1
                AND NEW.legacy_cleanup_inventory IS NOT NULL
                AND NEW.legacy_cleanup_fingerprint IS NOT NULL
                AND length(NEW.legacy_cleanup_fingerprint) = 64
                AND NEW.legacy_cleanup_fingerprint NOT GLOB '*[^0-9a-f]*'
              )
            )
            BEGIN
              SELECT RAISE(ABORT, 'legacy cleanup metadata is invalid');
            END
            """,
            """
            CREATE TRIGGER trg_project_path_binding_history_no_update
            BEFORE UPDATE ON project_path_binding_history
            BEGIN
              SELECT RAISE(ABORT, 'project binding history is append-only');
            END
            """,
            """
            CREATE TRIGGER trg_project_path_binding_history_no_delete
            BEFORE DELETE ON project_path_binding_history
            BEGIN
              SELECT RAISE(ABORT, 'project binding history is append-only');
            END
            """,
        )
        for statement in trigger_statements:
            connection.execute(statement)

        for row in project_rows:
            project_id = str(row["project_id"])
            canonical_hash = str(row["canonical_path_hash"])
            display_name = sanitize_project_display_name(str(row["display_name"]))
            validate_identity_project_id(project_id, "legacy_path_v1")
            validate_lower_hex_64(canonical_hash, field="canonical path hash")
            validate_project_display_name(display_name)
            validate_utc_timestamp(str(row["created_at"]), field="project creation time")
            validate_utc_timestamp(str(row["updated_at"]), field="project update time")
            connection.execute(
                """
                UPDATE project_meta
                   SET display_name = ?,
                       binding_updated_at = ?
                 WHERE project_id = ?
                """,
                (display_name, migration_time, project_id),
            )
            connection.execute(
                """
                INSERT INTO project_path_binding_history(
                  project_id, binding_generation, previous_path_hash,
                  canonical_path_hash, display_name, reason,
                  confirmation_token_digest, bound_at
                ) VALUES (?, 1, NULL, ?, ?, 'legacy_migration', NULL, ?)
                """,
                (project_id, canonical_hash, display_name, migration_time),
            )

        if fail_stage == "after_history":
            raise StorageError(
                "internal_error",
                "injected project-identity migration failure",
            )

        connection.execute(
            "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
            (14, "project_identity_bindings", migration_time),
        )
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected project-identity migration failure",
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise


_R3A_SCHEMA20_COLUMN_ALTERS = (
    """ALTER TABLE tasks
         ADD COLUMN review_target_runner_basis_version INTEGER NOT NULL DEFAULT 0
         CHECK (review_target_runner_basis_version IN (0, 2))""",
    """ALTER TABLE task_completion_cycles
         ADD COLUMN verification_basis_kind TEXT""",
    """ALTER TABLE task_completion_cycles
         ADD COLUMN verification_runner_observation_id TEXT""",
)


def _verification_runner_shadow_schema_statements() -> tuple[str, ...]:
    return (
        *_R3A_SCHEMA20_COLUMN_ALTERS,
        _completion_evidence_bundle_v20_table_sql(),
        *_verification_runner_table_statements(),
        *_verification_runner_index_statements(),
        *_verification_runner_trigger_statements(),
        _criterion_evidence_links_v20_matrix_trigger_sql(),
    )


def _rebuild_completion_evidence_bundle_v20(
    connection: sqlite3.Connection,
) -> None:
    connection.execute("DROP TRIGGER trg_completion_evidence_bundles_no_update")
    connection.execute("DROP TRIGGER trg_completion_evidence_bundles_no_delete")
    connection.execute("DROP INDEX idx_completion_evidence_bundles_task_cycle")
    connection.execute(
        "ALTER TABLE completion_evidence_bundles "
        "RENAME TO completion_evidence_bundles_v19"
    )
    connection.execute(_completion_evidence_bundle_v20_table_sql())
    prefix = (
        "completion_evidence_bundle_id",
        "project_id",
        "task_id",
        "completion_cycle_id",
        "cycle_ordinal",
        "source_schema_version",
        "bundle_version",
        "contract_revision",
        "authority_snapshot_id",
        "acceptance_criterion_id",
        "verification_criterion_id",
        "target_kind",
        "target_value",
        "target_base_revision",
        "target_generation",
        "target_capture_version",
        "artifact_manifest_id",
        "verification_receipt_id",
    )
    trailing = (
        "omission_mask",
        "sealed_at",
        "bundle_digest",
        "payload_size_bytes",
    )
    destination = (
        *prefix,
        "verification_basis_kind",
        "verification_runner_observation_id",
        *trailing,
    )
    connection.execute(
        "INSERT INTO completion_evidence_bundles("
        + ",".join(destination)
        + ") SELECT "
        + ",".join(prefix)
        + ",NULL,NULL,"
        + ",".join(trailing)
        + " FROM completion_evidence_bundles_v19"
    )
    connection.execute("DROP TABLE completion_evidence_bundles_v19")
    for statement in _bundle_v20_recreated_object_statements():
        connection.execute(statement)


def _schema20_statement_identity(statement: str) -> tuple[str, str, str]:
    normalized = _normalized_schema_sql(statement)
    match = re.match(
        r"CREATE\s+(TABLE|(?:UNIQUE\s+)?INDEX|TRIGGER)\s+([a-z0-9_]+)",
        normalized,
        flags=re.IGNORECASE,
    )
    if match is None:
        raise AssertionError("private schema-v20 object inventory is incomplete")
    raw_kind, name = match.groups()
    kind = "index" if "INDEX" in raw_kind.upper() else raw_kind.lower()
    table_match = re.search(
        r"\bON\s+([a-z0-9_]+)\b",
        normalized,
        flags=re.IGNORECASE,
    )
    table_name = name if kind == "table" else (
        table_match.group(1) if table_match is not None else ""
    )
    return kind, name, table_name


def _schema20_expected_objects() -> dict[str, tuple[str, str, str]]:
    inherited_bundle_objects = tuple(
        statement
        for statement in completion_evidence_bundle_schema_statements()
        if _normalized_schema_sql(statement).startswith("CREATE ")
    )
    statements = (
        *inherited_bundle_objects,
        _completion_evidence_bundle_v20_table_sql(),
        *_verification_runner_table_statements(),
        *_verification_runner_index_statements(),
        *_verification_runner_trigger_statements(),
        *_bundle_v20_recreated_object_statements(),
        _criterion_evidence_links_v20_matrix_trigger_sql(),
    )
    result: dict[str, tuple[str, str, str]] = {}
    for statement in statements:
        kind, name, table_name = _schema20_statement_identity(statement)
        result[name] = (kind, table_name, _normalized_schema_sql(statement))
    return result


def _schema21_expected_objects() -> dict[str, tuple[str, str, str]]:
    """Return every owned object whose exact SQL is fixed by migration 21."""

    result = _schema20_expected_objects()
    statements = (
        _completion_evidence_bundle_v20_table_sql(
            schema_version=PRIVATE_SCHEMA21_VERSION,
        ),
        *_verification_runner_table_statements(
            schema_version=PRIVATE_SCHEMA21_VERSION,
        ),
        *_verification_runner_index_statements(),
        *_verification_runner_trigger_statements(
            schema_version=PRIVATE_SCHEMA21_VERSION,
        ),
        *_bundle_v20_recreated_object_statements(),
        _task_completion_cycle_verification_basis_v21_trigger_sql(),
        _task_completion_cycle_evidence_basis_v21_trigger_sql(),
        _criterion_evidence_links_v20_matrix_trigger_sql(),
    )
    for statement in statements:
        kind, name, table_name = _schema20_statement_identity(statement)
        result[name] = (kind, table_name, _normalized_schema_sql(statement))
    return result


_SCHEMA22_REBUILT_TABLES = (
    "evidence_references",
    "criterion_evidence_links",
    "completion_evidence_bundles",
)
_SCHEMA22_TEMP_TABLES = tuple(
    f"{table_name}_v21" for table_name in _SCHEMA22_REBUILT_TABLES
)


def _schema22_replacement_statements() -> tuple[str, ...]:
    """Return the private v22 Evidence replacements, not a migration path."""

    statements: list[str] = []
    for legacy_statements, table_name in (
        (evidence_ledger_capture_schema_statements(), "evidence_references"),
        (completion_evidence_bundle_schema_statements(), "criterion_evidence_links"),
    ):
        for statement in legacy_statements:
            if not _normalized_schema_sql(statement).startswith("CREATE "):
                continue
            kind, name, owner = _schema20_statement_identity(statement)
            if owner != table_name or name == "trg_criterion_evidence_links_matrix_insert":
                continue
            if kind == "table":
                # Derive only the six closed SQL allow-lists; legacy DDL stays intact.
                statement = (
                    statement.replace(", 'derived_analysis'", "")
                    .replace(", 'llm_derived'", "")
                    .replace(", 'batch_analyzer'", "")
                )
            statements.append(statement)
    return (
        *statements,
        _completion_evidence_bundle_v20_table_sql(
            schema_version=PRIVATE_SCHEMA21_VERSION,
        ).replace("source_schema_version = 21", "source_schema_version IN (21, 22)"),
        *_bundle_v20_recreated_object_statements(),
        _criterion_evidence_links_v20_matrix_trigger_sql(),
        _task_completion_cycle_evidence_basis_v21_trigger_sql().replace(
            "bundle.source_schema_version = 21", "bundle.source_schema_version = 22",
        ),
    )


def _schema22_expected_objects() -> dict[str, tuple[str, str, str]]:
    result = _schema21_expected_objects()
    for statement in _schema22_replacement_statements():
        kind, name, table_name = _schema20_statement_identity(statement)
        result[name] = (kind, table_name, _normalized_schema_sql(statement))
    return result


def _validate_schema22_owned_contract(connection: sqlite3.Connection) -> None:
    """Recognize exact private v22 owned DDL without admitting stored rows."""

    if _owned_schema_sql_fingerprint(
        connection,
        schema_version=PRIVATE_SCHEMA22_VERSION,
    ) != _SCHEMA22_OWNED_SCHEMA_FINGERPRINT:
        raise _unreadable_project_state()
    if _unowned_rebuilt_table_attachments(
        connection,
        table_names=tuple(dict.fromkeys(
            (*_SCHEMA21_REBUILT_TABLES, *_SCHEMA22_REBUILT_TABLES)
        )),
        expected_objects=_SCHEMA22_EXPECTED_OBJECTS,
    ) or _schema21_temporary_table_present(connection) or (
        _schema22_migration_temporary_name_collision(connection)
    ):
        raise _unreadable_project_state()


def _schema22_migration_temporary_name_collision(
    connection: sqlite3.Connection,
) -> bool:
    return _catalog_name_present(connection, _SCHEMA22_TEMP_TABLES, kinds=("table", "index", "view"))


def _catalog_name_present(
    connection: sqlite3.Connection, names: tuple[str, ...], *, kinds: tuple[str, ...] = (),
) -> bool:
    placeholders = ", ".join("?" for _ in names)
    query = f"SELECT 1 FROM sqlite_master WHERE name COLLATE NOCASE IN ({placeholders})"
    if kinds:
        type_slots = ", ".join("?" for _ in kinds)
        query += f" AND type IN ({type_slots})"
    return connection.execute(query + " LIMIT 1", (*names, *kinds)).fetchone() is not None


def _attached_schema_names(
    connection: sqlite3.Connection, table_names: tuple[str, ...], *, ordered: bool = False,
) -> sqlite3.Cursor:
    placeholders = ", ".join("?" for _ in table_names)
    query = (
        "SELECT name FROM sqlite_master "
        "WHERE type IN ('index', 'trigger') AND sql IS NOT NULL "
        f"AND tbl_name IN ({placeholders})"
    )
    return connection.execute(query + (" ORDER BY name" if ordered else ""), table_names)


def _validate_rebuild_catalog(
    connection: sqlite3.Connection, owned_names: set[str], rebuilds: Iterable[tuple[Iterable[str], str]],
    *, additional_tables: Iterable[str] = (),
) -> None:
    """Check only the old names and explicit attachments guarded by this version."""
    old_names = []
    tables = set(additional_tables)
    for rebuilt_tables, suffix in rebuilds:
        for table in rebuilt_tables:
            old_names.append(table + suffix)
            tables.add(table)
    if _catalog_name_present(connection, tuple(old_names)):
        raise _unreadable_project_state()
    if any(row["name"] not in owned_names for row in _attached_schema_names(connection, tuple(sorted(tables)))):
        raise _unreadable_project_state()


def _unowned_rebuilt_table_attachments(
    connection: sqlite3.Connection,
    *,
    table_names: tuple[str, ...],
    expected_objects: Iterable[tuple[str, tuple[str, str, str]]],
) -> tuple[str, ...]:
    expected_names = {
        name
        for name, (_kind, table_name, _sql) in expected_objects
        if table_name in table_names
    }
    return tuple(
        str(row["name"])
        for row in _attached_schema_names(connection, table_names, ordered=True)
        if str(row["name"]) not in expected_names
    )


def _validate_schema21_owned_contract(connection: sqlite3.Connection) -> None:
    if required_schema_objects_missing(
        connection,
        schema_version=PRIVATE_SCHEMA21_VERSION,
    ):
        raise _unreadable_project_state()
    expected_objects = _SCHEMA21_EXPECTED_OBJECTS
    if _owned_schema_sql_fingerprint(
        connection,
        schema_version=PRIVATE_SCHEMA21_VERSION,
    ) != _SCHEMA21_OWNED_SCHEMA_FINGERPRINT:
        raise _unreadable_project_state()

    task_columns = _validate_schema20_column(
        connection,
        table_name="tasks",
        column_name="review_target_runner_basis_version",
        declared_type="INTEGER",
        notnull=1,
        default="0",
    )
    cycle_columns = _validate_schema20_column(
        connection,
        table_name="task_completion_cycles",
        column_name="verification_basis_kind",
        declared_type="TEXT",
        notnull=0,
        default=None,
    )
    _validate_schema20_column(
        connection,
        table_name="task_completion_cycles",
        column_name="verification_runner_observation_id",
        declared_type="TEXT",
        notnull=0,
        default=None,
    )
    expected_bundle_columns = tuple(
        _EVIDENCE_LEDGER_REQUIRED_COLUMNS["completion_evidence_bundles"]
    )
    actual_bundle_columns = tuple(
        str(row["name"])
        for row in connection.execute(
            "PRAGMA table_xinfo(completion_evidence_bundles)"
        ).fetchall()
    )
    if (
        task_columns[-1:] != ("review_target_runner_basis_version",)
        or cycle_columns[-2:] != (
            "verification_basis_kind",
            "verification_runner_observation_id",
        )
        or set(actual_bundle_columns) != set(expected_bundle_columns)
        or len(actual_bundle_columns) != len(expected_bundle_columns)
    ):
        raise _unreadable_project_state()

    rebuilt_tables = (
        "completion_evidence_bundles",
        "verification_runner_resolutions",
        "verification_runner_attempts",
        "verification_runner_observations",
    )
    if _unowned_rebuilt_table_attachments(
        connection,
        table_names=rebuilt_tables,
        expected_objects=expected_objects,
    ):
        raise _unreadable_project_state()
    if _schema21_temporary_table_present(connection):
        raise _unreadable_project_state()
    if (
        sum(version <= 21 for version in _SCHEMA_TABLE_INTRODUCED_VERSION.values()) != 35
        or sum(version <= 21 for version in _SCHEMA_INDEX_INTRODUCED_VERSION.values()) != 42
        or sum(version <= 21 for version in _SCHEMA_TRIGGER_INTRODUCED_VERSION.values()) != 59
    ):
        raise AssertionError("schema-v21 owned object inventory is incomplete")


def _validate_schema20_column(
    connection: sqlite3.Connection,
    *,
    table_name: str,
    column_name: str,
    declared_type: str,
    notnull: int,
    default: str | None,
) -> tuple[str, ...]:
    rows = connection.execute(
        f"PRAGMA table_xinfo({_quoted_identifier(table_name)})"
    ).fetchall()
    row = next(
        (candidate for candidate in rows if str(candidate["name"]) == column_name),
        None,
    )
    if (
        row is None
        or str(row["type"]).upper() != declared_type
        or int(row["notnull"]) != notnull
        or row["dflt_value"] != default
        or int(row["pk"]) != 0
        or int(row["hidden"]) != 0
    ):
        raise _unreadable_project_state()
    return tuple(str(candidate["name"]) for candidate in rows)


def _validate_schema20_owned_contract(connection: sqlite3.Connection) -> None:
    if required_schema_objects_missing(
        connection,
        schema_version=PRIVATE_SCHEMA20_VERSION,
    ):
        raise _unreadable_project_state()
    if _owned_schema_sql_fingerprint(
        connection,
        schema_version=PRIVATE_SCHEMA20_VERSION,
    ) != _SCHEMA20_OWNED_SCHEMA_FINGERPRINT:
        raise _unreadable_project_state()

    task_columns = _validate_schema20_column(
        connection,
        table_name="tasks",
        column_name="review_target_runner_basis_version",
        declared_type="INTEGER",
        notnull=1,
        default="0",
    )
    cycle_columns = _validate_schema20_column(
        connection,
        table_name="task_completion_cycles",
        column_name="verification_basis_kind",
        declared_type="TEXT",
        notnull=0,
        default=None,
    )
    _validate_schema20_column(
        connection,
        table_name="task_completion_cycles",
        column_name="verification_runner_observation_id",
        declared_type="TEXT",
        notnull=0,
        default=None,
    )
    bundle_columns = tuple(
        str(row["name"])
        for row in connection.execute(
            "PRAGMA table_xinfo(completion_evidence_bundles)"
        ).fetchall()
    )
    expected_bundle_columns = (
        "completion_evidence_bundle_id",
        "project_id",
        "task_id",
        "completion_cycle_id",
        "cycle_ordinal",
        "source_schema_version",
        "bundle_version",
        "contract_revision",
        "authority_snapshot_id",
        "acceptance_criterion_id",
        "verification_criterion_id",
        "target_kind",
        "target_value",
        "target_base_revision",
        "target_generation",
        "target_capture_version",
        "artifact_manifest_id",
        "verification_receipt_id",
        "verification_basis_kind",
        "verification_runner_observation_id",
        "omission_mask",
        "sealed_at",
        "bundle_digest",
        "payload_size_bytes",
    )
    if (
        task_columns[-1:] != ("review_target_runner_basis_version",)
        or cycle_columns[-2:] != (
            "verification_basis_kind",
            "verification_runner_observation_id",
        )
        or bundle_columns != expected_bundle_columns
    ):
        raise _unreadable_project_state()
    if _unowned_rebuilt_table_attachments(
        connection,
        table_names=("completion_evidence_bundles",),
        expected_objects=_SCHEMA20_EXPECTED_OBJECTS,
    ) or _schema21_migration_temporary_name_collision(connection):
        raise _unreadable_project_state()


_read_integrity_scope = ContextVar("taskgov_read_integrity_scope", default=None)


def _reuse_read_integrity(function):
    """Own one lexical read's successes; nested readers join, never export it."""
    @wraps(function)
    def scoped(*args, **kwargs):
        if _read_integrity_scope.get() is not None:
            return function(*args, **kwargs)
        records = {}
        token = _read_integrity_scope.set(records)
        try:
            return function(*args, **kwargs)
        finally:
            _read_integrity_scope.reset(token)
            for connection, (name, _, _, _) in records.items():
                try:
                    connection.execute(f"RELEASE {name}")
                except sqlite3.Error:
                    pass  # The owning reader may already have closed.
            records.clear()
    return scoped


def _physical_integrity_ok(connection: sqlite3.Connection, check: str) -> bool:
    if check not in {"quick_check", "integrity_check", "foreign_key_check"}:
        raise _unreadable_project_state()
    records = _read_integrity_scope.get()
    successes = None
    if (records is not None and connection.in_transaction
            and connection.execute("PRAGMA query_only").fetchone()[0] == 1):
        schema_cookie = connection.execute("PRAGMA schema_version").fetchone()[0]
        previous = records.pop(connection, None)
        if previous is not None:
            name, changes, previous_schema, previous_successes = previous
            try:
                # A rollback/commit followed by BEGIN cannot keep this token.
                connection.execute(f"RELEASE {name}")
            except sqlite3.Error as exc:
                if is_sqlite_busy_or_locked(exc):
                    raise
                previous_successes = set()
            if changes != connection.total_changes or previous_schema != schema_cookie:
                previous_successes = set()
            successes = previous_successes
        else:
            successes = set()
        name = "taskgov_integrity_" + secrets.token_hex(8)
        connection.execute(f"SAVEPOINT {name}")
        records[connection] = (name, connection.total_changes, schema_cookie, successes)
        if check in successes:
            return True
    elif records is not None:
        previous = records.pop(connection, None)
        if previous is not None:
            try:
                connection.execute(f"RELEASE {previous[0]}")
            except sqlite3.Error as exc:
                if is_sqlite_busy_or_locked(exc):
                    raise
    cursor = connection.execute("PRAGMA " + check)
    if check == "foreign_key_check":
        passed = cursor.fetchone() is None
    else:
        rows = cursor.fetchall()
        passed = (len(rows) == 1 and str(rows[0][0]) == "ok"
                  if check == "quick_check" else
                  bool(rows) and all(str(row[0]) == "ok" for row in rows))
    if passed and successes is not None:
        successes.add(check)
    return passed


def _schema20_integrity_checks(connection: sqlite3.Connection) -> None:
    for check in ("quick_check", "integrity_check", "foreign_key_check"):
        if not _physical_integrity_ok(connection, check):
            raise _unreadable_project_state()


def _validate_schema20_admitted_rows(
    connection: sqlite3.Connection,
    *,
    allow_native_bundle_v2: bool,
) -> None:
    try:
        _validated_verification_runner_references(connection)
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc
    cycle_basis_predicate = "verification_runner_observation_id IS NOT NULL"
    bundle_basis_predicate = "verification_runner_observation_id IS NOT NULL"
    if not allow_native_bundle_v2:
        cycle_basis_predicate += " OR verification_basis_kind IS NOT NULL"
        bundle_basis_predicate += " OR verification_basis_kind IS NOT NULL"
    forbidden_runner_basis = sum(
        int(row[0])
        for row in (
            connection.execute(
                "SELECT COUNT(*) FROM tasks "
                "WHERE review_target_runner_basis_version != 0"
            ).fetchone(),
            connection.execute(
                "SELECT COUNT(*) FROM task_completion_cycles WHERE "
                + cycle_basis_predicate
            ).fetchone(),
            connection.execute(
                "SELECT COUNT(*) FROM completion_evidence_bundles WHERE "
                + bundle_basis_predicate
            ).fetchone(),
        )
        if row is not None
    )
    if forbidden_runner_basis:
        raise _unreadable_project_state()


def validate_current_schema20_admitted_rows(
    connection: sqlite3.Connection,
) -> None:
    """Admit only the closed audit-only Runner graph and null gate basis."""

    _validate_schema20_admitted_rows(
        connection,
        allow_native_bundle_v2=True,
    )


def validate_schema20_storage(
    connection: sqlite3.Connection,
    *,
    allow_native_bundle_v2: bool = False,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate the exact schema-v20 storage foundation and its admitted rows."""

    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 20"
    ).fetchone()
    if (
        current_schema_version(connection) != PRIVATE_SCHEMA20_VERSION
        or missing_migration_versions(connection, PRIVATE_SCHEMA20_VERSION)
        or marker is None
        or str(marker["name"]) != PRIVATE_SCHEMA20_MIGRATION_NAME
        or connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version > 20 LIMIT 1"
        ).fetchone()
        is not None
    ):
        raise _unreadable_project_state()
    _validate_schema20_owned_contract(connection)
    try:
        validate_completion_cycle_storage(connection)
        validate_evidence_ledger_storage(
            connection,
            _privacy_success_cache=_privacy_success_cache,
        )
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc

    _validate_schema20_admitted_rows(
        connection,
        allow_native_bundle_v2=allow_native_bundle_v2,
    )
    _schema20_integrity_checks(connection)


def validate_schema18_19_storage(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate the complete schema-v18 or schema-v19 publication source."""

    version = current_schema_version(connection)
    if (
        version not in {18, 19}
        or missing_migration_versions(connection, version)
        or schema_objects_inconsistent_with_version(connection, version)
    ):
        raise _unreadable_project_state()
    try:
        validate_completion_cycle_storage(connection)
        validate_evidence_ledger_storage(
            connection,
            _privacy_success_cache=_privacy_success_cache,
        )
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc


def validate_schema18_19_storage_for_recovery(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate v18/v19 state while preserving one Task-local rejection."""

    version = current_schema_version(connection)
    if (
        version not in {18, 19}
        or missing_migration_versions(connection, version)
        or schema_objects_inconsistent_with_version(connection, version)
    ):
        raise _unreadable_project_state()
    task_rejection: StoredTaskVerificationError | None = None
    try:
        validate_evidence_ledger_storage_for_recovery(
            connection,
            _privacy_success_cache=_privacy_success_cache,
        )
    except StoredTaskVerificationError as exc:
        task_rejection = exc
    validate_completion_cycle_storage(connection)
    if task_rejection is not None:
        raise task_rejection


def validate_schema20_storage_for_recovery(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate complete v20 state while preserving one Task-local rejection."""

    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 20"
    ).fetchone()
    if (
        current_schema_version(connection) != PRIVATE_SCHEMA20_VERSION
        or missing_migration_versions(connection, PRIVATE_SCHEMA20_VERSION)
        or marker is None
        or str(marker["name"]) != PRIVATE_SCHEMA20_MIGRATION_NAME
        or connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version > 20 LIMIT 1"
        ).fetchone()
        is not None
    ):
        raise _unreadable_project_state()
    _validate_schema20_owned_contract(connection)
    task_rejection: StoredTaskVerificationError | None = None
    try:
        validate_evidence_ledger_storage_for_recovery(
            connection,
            _privacy_success_cache=_privacy_success_cache,
        )
    except StoredTaskVerificationError as exc:
        task_rejection = exc
    _validate_schema20_admitted_rows(
        connection,
        allow_native_bundle_v2=True,
    )
    try:
        validate_completion_cycle_storage(connection)
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc
    _schema20_integrity_checks(connection)
    if task_rejection is not None:
        raise task_rejection


def _private_schema20_failure(fail_stage: str | None, stage: str) -> None:
    if fail_stage == stage:
        raise StorageError(
            "internal_error",
            "injected private schema-v20 rehearsal failure",
        )


def _migrate_schema20_connection(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
    allow_native_bundle_v2_reentry: bool = False,
) -> bool:
    """Apply or validate migration 20 on one caller-owned connection."""

    source_version = PRIVATE_SCHEMA20_VERSION - 1
    foreign_keys_disabled = False
    try:
        version = current_schema_version(connection)
        if version == PRIVATE_SCHEMA20_VERSION:
            connection.execute("BEGIN")
            try:
                if current_schema_version(connection) != PRIVATE_SCHEMA20_VERSION:
                    raise _unreadable_project_state()
                validate_schema20_storage(
                    connection,
                    allow_native_bundle_v2=allow_native_bundle_v2_reentry,
                )
            finally:
                connection.rollback()
            return False
        if version != source_version:
            raise StorageError(
                "migration_required",
                "schema-v20 migration requires complete schema version 19",
            )

        connection.execute("PRAGMA foreign_keys = OFF")
        foreign_keys_disabled = True
        connection.execute("PRAGMA legacy_alter_table = ON")
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0:
            raise _unreadable_project_state()
        connection.execute("BEGIN IMMEDIATE")
        try:
            if (
                current_schema_version(connection) != source_version
                or missing_migration_versions(connection, source_version)
                or schema_objects_inconsistent_with_version(
                    connection,
                    source_version,
                )
            ):
                raise StorageError(
                    "migration_required",
                    "schema-v20 migration requires complete schema version 19",
                )
            validate_completion_cycle_storage(connection)
            validate_evidence_ledger_storage(connection)
            _schema20_integrity_checks(connection)
            preserved_tables = tuple(
                table_name
                for table_name, introduced_version in (
                    _SCHEMA_TABLE_INTRODUCED_VERSION.items()
                )
                if (
                    table_name != "schema_migrations"
                    and introduced_version <= source_version
                )
            )
            before = _selected_table_projection_snapshot(
                connection,
                preserved_tables,
            )
            column_basis = {name: value[0] for name, value in before.items()}

            for statement in _R3A_SCHEMA20_COLUMN_ALTERS:
                connection.execute(statement)
            _private_schema20_failure(fail_stage, "after_columns")
            _rebuild_completion_evidence_bundle_v20(connection)
            _private_schema20_failure(fail_stage, "after_bundle")
            for statement in _verification_runner_table_statements():
                connection.execute(statement)
            _private_schema20_failure(fail_stage, "after_runner_tables")
            for statement in (
                *_verification_runner_index_statements(),
                *_verification_runner_trigger_statements(),
            ):
                connection.execute(statement)
            connection.execute(
                "DROP TRIGGER trg_criterion_evidence_links_matrix_insert"
            )
            connection.execute(_criterion_evidence_links_v20_matrix_trigger_sql())
            _private_schema20_failure(fail_stage, "after_objects")

            after = _selected_table_projection_snapshot(
                connection,
                preserved_tables,
                column_basis=column_basis,
            )
            if after != before:
                raise _unreadable_project_state()
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) "
                "VALUES (20, ?, ?)",
                (PRIVATE_SCHEMA20_MIGRATION_NAME, utc_now()),
            )
            _private_schema20_failure(fail_stage, "after_marker")
            validate_schema20_storage(connection)
            _private_schema20_failure(fail_stage, "before_commit")
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise
    except sqlite3.Error as exc:
        if is_sqlite_busy_or_locked(exc):
            raise StorageError("database_busy", DATABASE_BUSY_MESSAGE) from exc
        raise _unreadable_project_state() from exc
    finally:
        if foreign_keys_disabled:
            connection.execute("PRAGMA legacy_alter_table = OFF")
            connection.execute("PRAGMA foreign_keys = ON")
            if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
                raise _unreadable_project_state()


def rehearse_schema20_storage(
    db_path: Path,
    *,
    fail_stage: str | None = None,
) -> None:
    """Migrate one caller-owned disposable v19 database in place, privately."""

    allowed_stages = {
        None,
        "after_columns",
        "after_bundle",
        "after_runner_tables",
        "after_objects",
        "after_marker",
        "before_commit",
    }
    path = Path(db_path)
    if (
        fail_stage not in allowed_stages
        or not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
    ):
        raise StorageError(
            "internal_error",
            "private schema-v20 rehearsal target is invalid",
        )
    validate_operational_journal_state(path)
    try:
        connection = connect_existing(path)
    except sqlite3.Error as exc:
        raise operational_sqlite_error(
            exc,
            fallback_message="could not open private rehearsal database",
        ) from exc

    try:
        _migrate_schema20_connection(connection, fail_stage=fail_stage)
    finally:
        connection.close()


_SCHEMA21_REBUILT_TABLES = (
    "completion_evidence_bundles",
    "verification_runner_resolutions",
    "verification_runner_attempts",
    "verification_runner_observations",
)
_SCHEMA21_TEMP_TABLES = tuple(
    f"{table_name}_v20" for table_name in _SCHEMA21_REBUILT_TABLES
)


def _schema21_migration_temporary_name_collision(
    connection: sqlite3.Connection,
) -> bool:
    return _catalog_name_present(connection, _SCHEMA21_TEMP_TABLES, kinds=("table", "index", "view"))


def _schema21_temporary_table_present(connection: sqlite3.Connection) -> bool:
    return _catalog_name_present(connection, _SCHEMA21_TEMP_TABLES, kinds=("table",))


def _schema21_preserved_object_snapshot(
    connection: sqlite3.Connection,
) -> tuple[tuple[str, str, str, str], ...]:
    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
        "ORDER BY type, name"
    ).fetchall()
    changed_names = {
        "trg_task_completion_cycles_verification_basis_insert",
        "trg_task_completion_cycles_evidence_basis_insert",
    }
    return tuple(
        (str(row["type"]), str(row["name"]), str(row["tbl_name"]), str(row["sql"]))
        for row in rows
        if str(row["name"]) not in changed_names
        if str(row["tbl_name"]) not in _SCHEMA21_REBUILT_TABLES
    )


def _schema21_failure(fail_stage: str | None, stage: str) -> None:
    if fail_stage == stage:
        raise StorageError(
            "internal_error",
            "injected private schema-v21 rehearsal failure",
        )


def _validate_schema21_admitted_rows(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> tuple[sqlite3.Row, ...]:
    try:
        _validated_verification_runner_references(connection)
        validate_completion_cycle_storage(connection)
        return _validate_evidence_ledger_storage_with_task_rows(
            connection,
            privacy_success_cache=_privacy_success_cache,
        )
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc


def validate_current_schema21_admitted_rows(
    connection: sqlite3.Connection,
) -> _ValidatedRunnerGraph:
    """Validate the schema-v21 Runner graph at the normal current boundary."""

    try:
        return _ValidatedRunnerGraph(*_validated_verification_runner_graph(connection))
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc


def validate_schema21_storage(connection, *, _privacy_success_cache=None) -> None:
    _validate_schema21_storage_with_task_rows(
        connection, _privacy_success_cache=_privacy_success_cache)


def _validate_schema21_storage_with_task_rows(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> tuple[sqlite3.Row, ...]:
    """Validate the exact schema-v21 storage and closed tagged graph."""

    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 21"
    ).fetchone()
    if (
        current_schema_version(connection) != PRIVATE_SCHEMA21_VERSION
        or missing_migration_versions(connection, PRIVATE_SCHEMA21_VERSION)
        or marker is None
        or str(marker["name"]) != PRIVATE_SCHEMA21_MIGRATION_NAME
        or connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version > 21 LIMIT 1"
        ).fetchone()
        is not None
    ):
        raise _unreadable_project_state()
    _validate_schema21_owned_contract(connection)
    task_rows = _validate_schema21_admitted_rows(
        connection,
        _privacy_success_cache=_privacy_success_cache,
    )
    _schema20_integrity_checks(connection)
    return task_rows


def validate_schema22_storage(connection, *, _privacy_success_cache=None) -> None:
    _validate_schema22_storage_with_task_rows(
        connection, _privacy_success_cache=_privacy_success_cache)


def _validate_schema22_storage_with_task_rows(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> tuple[sqlite3.Row, ...]:
    """Validate explicit v22 storage with unchanged retained Evidence semantics."""

    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 22"
    ).fetchone()
    if (
        current_schema_version(connection) != PRIVATE_SCHEMA22_VERSION
        or missing_migration_versions(connection, PRIVATE_SCHEMA22_VERSION)
        or marker is None
        or str(marker["name"]) != PRIVATE_SCHEMA22_MIGRATION_NAME
        or connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version > 22 LIMIT 1"
        ).fetchone()
        is not None
    ):
        raise _unreadable_project_state()
    _validate_schema22_owned_contract(connection)
    task_rows = _validate_schema21_admitted_rows(
        connection,
        _privacy_success_cache=_privacy_success_cache,
    )
    _schema20_integrity_checks(connection)
    return task_rows


def validate_schema21_storage_for_recovery(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate v21 while preserving the bounded Task-local recovery exception."""

    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 21"
    ).fetchone()
    if (
        current_schema_version(connection) != PRIVATE_SCHEMA21_VERSION
        or missing_migration_versions(connection, PRIVATE_SCHEMA21_VERSION)
        or marker is None
        or str(marker["name"]) != PRIVATE_SCHEMA21_MIGRATION_NAME
        or connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version > 21 LIMIT 1"
        ).fetchone()
        is not None
    ):
        raise _unreadable_project_state()
    _validate_schema21_owned_contract(connection)
    task_rejection: StoredTaskVerificationError | None = None
    try:
        validate_evidence_ledger_storage_for_recovery(
            connection,
            _privacy_success_cache=_privacy_success_cache,
        )
    except StoredTaskVerificationError as exc:
        task_rejection = exc
    _validated_verification_runner_references(connection)
    validate_completion_cycle_storage(connection)
    _schema20_integrity_checks(connection)
    if task_rejection is not None:
        raise task_rejection


def validate_schema22_storage_for_recovery(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate v22 while retaining the existing Task-local recovery exception."""

    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 22"
    ).fetchone()
    if (
        current_schema_version(connection) != PRIVATE_SCHEMA22_VERSION
        or missing_migration_versions(connection, PRIVATE_SCHEMA22_VERSION)
        or marker is None
        or str(marker["name"]) != PRIVATE_SCHEMA22_MIGRATION_NAME
        or connection.execute(
            "SELECT 1 FROM schema_migrations WHERE version > 22 LIMIT 1"
        ).fetchone()
        is not None
    ):
        raise _unreadable_project_state()
    _validate_schema22_owned_contract(connection)
    task_rejection: StoredTaskVerificationError | None = None
    try:
        validate_evidence_ledger_storage_for_recovery(
            connection,
            _privacy_success_cache=_privacy_success_cache,
        )
    except StoredTaskVerificationError as exc:
        task_rejection = exc
    _validated_verification_runner_references(connection)
    validate_completion_cycle_storage(connection)
    _schema20_integrity_checks(connection)
    if task_rejection is not None:
        raise task_rejection


def _schema22_preserved_object_snapshot(
    connection: sqlite3.Connection,
) -> tuple[tuple[str, str, str, str], ...]:
    rows = connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master "
        "WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
        "ORDER BY type, name"
    ).fetchall()
    return tuple(
        (str(row["type"]), str(row["name"]), str(row["tbl_name"]), str(row["sql"]))
        for row in rows
        if str(row["name"]) != "trg_task_completion_cycles_evidence_basis_insert"
        if str(row["tbl_name"]) not in _SCHEMA22_REBUILT_TABLES
    )


def _migrate_schema22_connection(connection: sqlite3.Connection) -> bool:
    """Migrate complete v21, or validation-only reenter explicit v22 storage."""

    if connection.in_transaction:
        raise StorageError(
            "internal_error", "schema-v22 migration requires no active transaction"
        )
    foreign_keys_disabled = False
    legacy_alter_enabled = False
    try:
        if (
            int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1
            or int(connection.execute("PRAGMA legacy_alter_table").fetchone()[0])
            != 0
        ):
            raise _unreadable_project_state()
        version = current_schema_version(connection)
        if version == PRIVATE_SCHEMA22_VERSION:
            connection.execute("BEGIN")
            try:
                validate_schema22_storage(connection)
            finally:
                connection.rollback()
            return False
        if version != PRIVATE_SCHEMA21_VERSION:
            raise StorageError(
                "migration_required",
                "schema-v22 migration requires complete schema version 21",
            )

        connection.execute("PRAGMA foreign_keys = OFF")
        foreign_keys_disabled = True
        connection.execute("PRAGMA legacy_alter_table = ON")
        legacy_alter_enabled = True
        if (
            int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0
            or int(connection.execute("PRAGMA legacy_alter_table").fetchone()[0])
            != 1
        ):
            raise _unreadable_project_state()
        connection.execute("BEGIN IMMEDIATE")
        try:
            validate_schema21_storage(connection)
            if _unowned_rebuilt_table_attachments(
                connection,
                table_names=_SCHEMA22_REBUILT_TABLES,
                expected_objects=_SCHEMA22_EXPECTED_OBJECTS,
            ) or _schema22_migration_temporary_name_collision(connection):
                raise _unreadable_project_state()
            preserved_tables = tuple(
                str(row["name"])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%' "
                    "AND name != 'schema_migrations' ORDER BY name"
                ).fetchall()
            )
            before = _selected_table_projection_snapshot(connection, preserved_tables)
            column_basis = {name: value[0] for name, value in before.items()}
            preserved_objects = _schema22_preserved_object_snapshot(connection)
            connection.execute(
                "DROP TRIGGER trg_task_completion_cycles_evidence_basis_insert"
            )
            for table_name, temporary_name in zip(
                _SCHEMA22_REBUILT_TABLES, _SCHEMA22_TEMP_TABLES, strict=True
            ):
                connection.execute(
                    f"ALTER TABLE {_quoted_identifier(table_name)} "
                    f"RENAME TO {_quoted_identifier(temporary_name)}"
                )
            replacements = _schema22_replacement_statements()
            for statement in replacements:
                kind, _name, _table_name = _schema20_statement_identity(statement)
                if kind == "table":
                    connection.execute(statement)
            for table_name, temporary_name in zip(
                _SCHEMA22_REBUILT_TABLES, _SCHEMA22_TEMP_TABLES, strict=True
            ):
                projection = ", ".join(
                    _quoted_identifier(column) for column in column_basis[table_name]
                )
                connection.execute(
                    f"INSERT INTO {_quoted_identifier(table_name)} ({projection}) "
                    f"SELECT {projection} FROM {_quoted_identifier(temporary_name)}"
                )
            for temporary_name in reversed(_SCHEMA22_TEMP_TABLES):
                connection.execute(f"DROP TABLE {_quoted_identifier(temporary_name)}")
            for statement in replacements:
                kind, _name, _table_name = _schema20_statement_identity(statement)
                if kind != "table":
                    connection.execute(statement)
            if _selected_table_projection_snapshot(
                connection, preserved_tables, column_basis=column_basis
            ) != before or _schema22_preserved_object_snapshot(
                connection
            ) != preserved_objects:
                raise _unreadable_project_state()
            _validate_schema22_owned_contract(connection)
            _schema20_integrity_checks(connection)
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) "
                "VALUES (22, ?, ?)",
                (PRIVATE_SCHEMA22_MIGRATION_NAME, utc_now()),
            )
            validate_schema22_storage(connection)
            # Admitted external marker triggers must not change business rows.
            if _selected_table_projection_snapshot(
                connection, preserved_tables, column_basis=column_basis
            ) != before:
                raise _unreadable_project_state()
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise
    except sqlite3.Error as exc:
        if is_sqlite_busy_or_locked(exc):
            raise StorageError("database_busy", DATABASE_BUSY_MESSAGE) from exc
        raise _unreadable_project_state() from exc
    finally:
        if legacy_alter_enabled:
            connection.execute("PRAGMA legacy_alter_table = OFF")
        if foreign_keys_disabled:
            connection.execute("PRAGMA foreign_keys = ON")
        if (
            int(connection.execute("PRAGMA legacy_alter_table").fetchone()[0]) != 0
            or int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1
        ):
            raise _unreadable_project_state()


def _migrate_schema21_connection(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> bool:
    """Apply or validation-only reenter migration 21 on a caller connection."""

    foreign_keys_disabled = False
    legacy_alter_enabled = False
    try:
        if (
            int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1
            or int(connection.execute("PRAGMA legacy_alter_table").fetchone()[0])
            != 0
        ):
            raise _unreadable_project_state()
        version = current_schema_version(connection)
        if version == PRIVATE_SCHEMA21_VERSION:
            connection.execute("BEGIN")
            try:
                validate_schema21_storage(connection)
            finally:
                connection.rollback()
            return False
        if version != PRIVATE_SCHEMA20_VERSION:
            raise StorageError(
                "migration_required",
                "schema-v21 migration requires complete schema version 20",
            )

        connection.execute("PRAGMA foreign_keys = OFF")
        foreign_keys_disabled = True
        connection.execute("PRAGMA legacy_alter_table = ON")
        legacy_alter_enabled = True
        if (
            int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0
            or int(connection.execute("PRAGMA legacy_alter_table").fetchone()[0])
            != 1
        ):
            raise _unreadable_project_state()
        connection.execute("BEGIN IMMEDIATE")
        try:
            if (
                current_schema_version(connection) != PRIVATE_SCHEMA20_VERSION
                or missing_migration_versions(connection, PRIVATE_SCHEMA20_VERSION)
            ):
                raise _unreadable_project_state()
            validate_schema20_storage(
                connection,
                allow_native_bundle_v2=True,
            )

            preserved_tables = tuple(
                str(row["name"])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%' "
                    "AND name != 'schema_migrations' ORDER BY name"
                ).fetchall()
            )
            before = _selected_table_projection_snapshot(
                connection,
                preserved_tables,
            )
            column_basis = {name: value[0] for name, value in before.items()}
            preserved_objects = _schema21_preserved_object_snapshot(connection)
            connection.execute(
                "DROP TRIGGER trg_task_completion_cycles_verification_basis_insert"
            )
            connection.execute(
                "DROP TRIGGER trg_task_completion_cycles_evidence_basis_insert"
            )
            _schema21_failure(fail_stage, "after_cycle_guards")

            for table_name, temporary_name in zip(
                _SCHEMA21_REBUILT_TABLES,
                _SCHEMA21_TEMP_TABLES,
                strict=True,
            ):
                connection.execute(
                    f"ALTER TABLE {_quoted_identifier(table_name)} "
                    f"RENAME TO {_quoted_identifier(temporary_name)}"
                )
            _schema21_failure(fail_stage, "after_renames")

            runner_tables = _verification_runner_table_statements(
                schema_version=PRIVATE_SCHEMA21_VERSION,
            )
            for statement in runner_tables[:3]:
                connection.execute(statement)
            connection.execute(
                _completion_evidence_bundle_v20_table_sql(
                    schema_version=PRIVATE_SCHEMA21_VERSION,
                )
            )
            _schema21_failure(fail_stage, "after_tables")

            copy_order = (
                "verification_runner_resolutions",
                "verification_runner_attempts",
                "verification_runner_observations",
                "completion_evidence_bundles",
            )
            for table_name in copy_order:
                columns = column_basis[table_name]
                projection = ", ".join(
                    _quoted_identifier(column) for column in columns
                )
                connection.execute(
                    f"INSERT INTO {_quoted_identifier(table_name)} ({projection}) "
                    f"SELECT {projection} FROM "
                    f"{_quoted_identifier(table_name + '_v20')}"
                )
            _schema21_failure(fail_stage, "after_copy")

            for temporary_name in (
                "completion_evidence_bundles_v20",
                "verification_runner_observations_v20",
                "verification_runner_attempts_v20",
                "verification_runner_resolutions_v20",
            ):
                connection.execute(
                    f"DROP TABLE {_quoted_identifier(temporary_name)}"
                )
            _schema21_failure(fail_stage, "after_drop_old")

            for statement in _verification_runner_index_statements():
                _kind, _name, table_name = _schema20_statement_identity(statement)
                if table_name in _SCHEMA21_REBUILT_TABLES:
                    connection.execute(statement)
            for statement in _verification_runner_trigger_statements(
                schema_version=PRIVATE_SCHEMA21_VERSION,
            ):
                _kind, _name, table_name = _schema20_statement_identity(statement)
                if table_name in _SCHEMA21_REBUILT_TABLES:
                    connection.execute(statement)
            for statement in _bundle_v20_recreated_object_statements():
                connection.execute(statement)
            connection.execute(
                _task_completion_cycle_verification_basis_v21_trigger_sql()
            )
            connection.execute(
                _task_completion_cycle_evidence_basis_v21_trigger_sql()
            )
            _schema21_failure(fail_stage, "after_objects")

            after = _selected_table_projection_snapshot(
                connection,
                preserved_tables,
                column_basis=column_basis,
            )
            if after != before or _schema21_preserved_object_snapshot(
                connection
            ) != preserved_objects:
                raise _unreadable_project_state()
            _validate_schema21_owned_contract(connection)
            _schema20_integrity_checks(connection)
            connection.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) "
                "VALUES (21, ?, ?)",
                (PRIVATE_SCHEMA21_MIGRATION_NAME, utc_now()),
            )
            _schema21_failure(fail_stage, "after_marker")
            validate_schema21_storage(connection)
            _schema21_failure(fail_stage, "before_commit")
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise
    except sqlite3.Error as exc:
        if is_sqlite_busy_or_locked(exc):
            raise StorageError("database_busy", DATABASE_BUSY_MESSAGE) from exc
        raise _unreadable_project_state() from exc
    finally:
        if legacy_alter_enabled:
            connection.execute("PRAGMA legacy_alter_table = OFF")
        if foreign_keys_disabled:
            connection.execute("PRAGMA foreign_keys = ON")
        if (
            int(connection.execute("PRAGMA legacy_alter_table").fetchone()[0])
            != 0
            or int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1
        ):
            raise _unreadable_project_state()


def rehearse_schema21_storage(
    db_path: Path,
    *,
    fail_stage: str | None = None,
) -> None:
    """Migrate one caller-owned disposable v20 database in place."""

    allowed_stages = {
        None,
        "after_cycle_guards",
        "after_renames",
        "after_tables",
        "after_copy",
        "after_drop_old",
        "after_objects",
        "after_marker",
        "before_commit",
    }
    path = Path(db_path)
    if (
        fail_stage not in allowed_stages
        or not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
    ):
        raise StorageError(
            "internal_error",
            "private schema-v21 rehearsal target is invalid",
        )
    validate_operational_journal_state(path)
    try:
        connection = connect_existing(path)
    except sqlite3.Error as exc:
        raise operational_sqlite_error(
            exc,
            fallback_message="could not open private schema-v21 rehearsal database",
        ) from exc
    try:
        _migrate_schema21_connection(connection, fail_stage=fail_stage)
    finally:
        connection.close()


def _owned_schema_sql_fingerprint(
    connection: sqlite3.Connection,
    *,
    schema_version: int,
) -> str:
    if schema_version not in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40,
        PRIVATE_SCHEMA20_VERSION,
        PRIVATE_SCHEMA21_VERSION,
        PRIVATE_SCHEMA22_VERSION,
    }:
        raise AssertionError("owned schema fingerprint version is unsupported")
    owned_names = tuple(
        sorted(
            {
                name
                for inventory in (
                    _SCHEMA_TABLE_INTRODUCED_VERSION,
                    _SCHEMA_INDEX_INTRODUCED_VERSION,
                    _SCHEMA_TRIGGER_INTRODUCED_VERSION,
                )
                for name, introduced_version in inventory.items()
                if introduced_version <= schema_version
            }
        )
    )
    expected_count = sum(
        1
        for inventory in (
            _SCHEMA_TABLE_INTRODUCED_VERSION,
            _SCHEMA_INDEX_INTRODUCED_VERSION,
            _SCHEMA_TRIGGER_INTRODUCED_VERSION,
        )
        for introduced_version in inventory.values()
        if introduced_version <= schema_version
    )
    if len(owned_names) != expected_count:
        raise AssertionError("owned schema object inventory contains a duplicate name")
    placeholders = ", ".join("?" for _ in owned_names)
    rows = tuple(
        (
            str(row["type"]),
            str(row["name"]),
            str(row["tbl_name"]),
            _normalized_schema_sql(str(row["sql"])),
        )
        for row in connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE sql IS NOT NULL "
            f"AND name IN ({placeholders}) ORDER BY type, name",
            owned_names,
        ).fetchall()
    )
    if len(rows) != expected_count:
        raise _unreadable_project_state()
    payload = json.dumps(
        rows,
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(b"taskgov-owned-schema-v1\0" + payload).hexdigest()


_SCHEMA20_OWNED_SCHEMA_FINGERPRINT = (
    "7e138accb34abb126f55767193bcfb2466b9c920d14b4699e150eeae7baaec63"
)
_SCHEMA21_OWNED_SCHEMA_FINGERPRINT = (
    "8b7aa6d9619c2e98118c9c9c0ed8979a7e56c7ef9c5d3de51980f41a35f80558"
)
_SCHEMA22_OWNED_SCHEMA_FINGERPRINT = (
    "711309d9dcf8dbf9513ef5c1dadeef9faf96c11436b4ef21c06388838f8f9b71"
)
_SCHEMA20_EXPECTED_OBJECTS = tuple(_schema20_expected_objects().items())
_SCHEMA21_EXPECTED_OBJECTS = tuple(_schema21_expected_objects().items())
_SCHEMA22_EXPECTED_OBJECTS = tuple(_schema22_expected_objects().items())


class _Schema33OwnedValidation:
    """Complete owned validation, usable only inside one synchronous admission."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        if current_schema_version(connection) == 40:
            from task_governance_tool.schema_collection_task_indexes import validate_owned_contract
        elif current_schema_version(connection) == 39:
            from task_governance_tool.schema_verification_procedures import validate_owned_contract
        elif current_schema_version(connection) == 38:
            from task_governance_tool.schema_integrated_subject import validate_owned_contract
        elif current_schema_version(connection) == 37:
            from task_governance_tool.schema_evidence_reference_index import validate_owned_contract
        elif current_schema_version(connection) == 36:
            from task_governance_tool.schema_viewer_finding_index import validate_owned_contract
        elif current_schema_version(connection) == 35:
            from task_governance_tool.schema_runner_lookup_indexes import validate_owned_contract
        elif current_schema_version(connection) == 34:
            from task_governance_tool.schema_viewer_projection import validate_owned_contract
        else:
            from task_governance_tool.schema_own_review_indexes import validate_owned_contract

        self.connection: sqlite3.Connection | None = connection
        self.schema_cookie = connection.execute("PRAGMA schema_version").fetchone()[0]
        self.in_transaction = connection.in_transaction
        validate_owned_contract(connection)
        self.require(connection)

    def require(self, connection: sqlite3.Connection) -> None:
        if (
            self.connection is not connection
            or connection.in_transaction != self.in_transaction
            or connection.execute("PRAGMA schema_version").fetchone()[0] != self.schema_cookie
        ):
            raise _unreadable_project_state()

    def close(self) -> None:
        self.connection = None


def _validate_completion_evidence_bundle_schema_contract(
    connection: sqlite3.Connection,
    *,
    _owned_contract: _Schema33OwnedValidation | None = None,
) -> None:
    version = current_schema_version(connection)
    if version in {33, 34, 35, 36, 37, 38, 39, 40}:
        if version == 40:
            from task_governance_tool.schema_collection_task_indexes import validate_owned_contract
        elif version == 39:
            from task_governance_tool.schema_verification_procedures import validate_owned_contract
        elif version == 38:
            from task_governance_tool.schema_integrated_subject import validate_owned_contract
        elif version == 37:
            from task_governance_tool.schema_evidence_reference_index import validate_owned_contract
        elif version == 36:
            from task_governance_tool.schema_viewer_finding_index import validate_owned_contract
        elif version == 35:
            from task_governance_tool.schema_runner_lookup_indexes import validate_owned_contract
        elif version == 34:
            from task_governance_tool.schema_viewer_projection import validate_owned_contract
        else:
            from task_governance_tool.schema_own_review_indexes import validate_owned_contract
        if _owned_contract is None:
            validate_owned_contract(connection)
        else:
            _owned_contract.require(connection)
        return
    if version == 32:
        from task_governance_tool.schema_session_slot_index import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 31:
        from task_governance_tool.schema_criterion_link_collector import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 30:
        from task_governance_tool.schema_review_answers import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 29:
        from task_governance_tool.schema_review_continuation import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 28:
        from task_governance_tool.schema_task_event_notes import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 27:
        from task_governance_tool.schema_session_slot_reacquisition import validate_owned_contract
        validate_owned_contract(connection)
        return
    elif version == 26:
        from task_governance_tool.schema_session_slot import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 25:
        from task_governance_tool.schema_review_sessions import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 24:
        from task_governance_tool.schema_task_ownership import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == 23:
        from task_governance_tool.schema_verification_declaration import validate_owned_contract
        validate_owned_contract(connection)
        return
    if version == PRIVATE_SCHEMA20_VERSION:
        _validate_schema20_owned_contract(connection)
        return
    if version == PRIVATE_SCHEMA21_VERSION:
        _validate_schema21_owned_contract(connection)
        return
    if version == PRIVATE_SCHEMA22_VERSION:
        _validate_schema22_owned_contract(connection)
        return
    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 19"
    ).fetchone()
    if marker is None or str(marker["name"]) != "completion_evidence_bundles":
        raise evidence_ledger_inconsistent()
    if required_schema_objects_missing(connection, schema_version=19):
        raise evidence_ledger_inconsistent()

    statements = completion_evidence_bundle_schema_statements()
    for statement in statements[:5]:
        match = re.match(
            r"\s*CREATE\s+TABLE\s+([a-z0-9_]+)\b",
            statement,
            flags=re.IGNORECASE,
        )
        if match is None:
            raise AssertionError("completion Bundle table inventory is incomplete")
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (match.group(1),),
        ).fetchone()
        if (
            row is None
            or row["sql"] is None
            or _normalized_schema_sql(str(row["sql"]))
            != _normalized_schema_sql(statement)
        ):
            raise evidence_ledger_inconsistent()

    cycle_columns = {
        str(row["name"]): row
        for row in connection.execute(
            "PRAGMA table_xinfo(task_completion_cycles)"
        ).fetchall()
    }
    evidence_basis = cycle_columns.get("evidence_basis_version")
    bundle_id = cycle_columns.get("completion_evidence_bundle_id")
    if (
        evidence_basis is None
        or str(evidence_basis["type"]).upper() != "INTEGER"
        or int(evidence_basis["notnull"]) != 1
        or str(evidence_basis["dflt_value"]) != "0"
        or int(evidence_basis["pk"]) != 0
        or int(evidence_basis["hidden"]) != 0
        or bundle_id is None
        or str(bundle_id["type"]).upper() != "TEXT"
        or int(bundle_id["notnull"]) != 0
        or bundle_id["dflt_value"] is not None
        or int(bundle_id["pk"]) != 0
        or int(bundle_id["hidden"]) != 0
    ):
        raise evidence_ledger_inconsistent()
    cycle_table = connection.execute(
        "SELECT sql FROM sqlite_master "
        "WHERE type = 'table' AND name = 'task_completion_cycles'"
    ).fetchone()
    if cycle_table is None or cycle_table["sql"] is None:
        raise evidence_ledger_inconsistent()
    normalized_cycle_sql = _normalized_schema_sql(str(cycle_table["sql"]))
    required_cycle_fragments = (
        "evidence_basis_version INTEGER NOT NULL DEFAULT 0 "
        "CHECK (evidence_basis_version IN (0, 1))",
        "completion_evidence_bundle_id TEXT REFERENCES "
        "completion_evidence_bundles(completion_evidence_bundle_id) "
        "DEFERRABLE INITIALLY DEFERRED",
    )
    if any(
        normalized_cycle_sql.count(fragment) != 1
        for fragment in required_cycle_fragments
    ):
        raise evidence_ledger_inconsistent()

    expected_indexes: dict[str, str] = {}
    expected_triggers: dict[str, str] = {}
    for statement in statements:
        normalized = _normalized_schema_sql(statement)
        index_match = re.match(
            r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+([a-z0-9_]+)\b",
            normalized,
            flags=re.IGNORECASE,
        )
        if index_match is not None:
            expected_indexes[index_match.group(1)] = normalized
        trigger_match = re.match(
            r"CREATE\s+TRIGGER\s+([a-z0-9_]+)\b",
            normalized,
            flags=re.IGNORECASE,
        )
        if trigger_match is not None:
            expected_triggers[trigger_match.group(1)] = normalized

    actual_indexes = {
        str(row["name"]): _normalized_schema_sql(str(row["sql"]))
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
        if str(row["name"]) in expected_indexes and row["sql"] is not None
    }
    actual_triggers = {
        str(row["name"]): _normalized_schema_sql(str(row["sql"]))
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
        if str(row["name"]) in expected_triggers and row["sql"] is not None
    }
    if actual_indexes != expected_indexes or actual_triggers != expected_triggers:
        raise evidence_ledger_inconsistent()

    bundle_foreign_key = (
        "completion_evidence_bundles",
        (("completion_evidence_bundle_id", "completion_evidence_bundle_id"),),
        "NO ACTION",
        "NO ACTION",
        "NONE",
    )
    if bundle_foreign_key not in _foreign_key_signatures(
        connection,
        "task_completion_cycles",
    ):
        raise evidence_ledger_inconsistent()


def _completion_history_trigger_definitions() -> dict[str, str]:
    expected_names = {
        "trg_task_completion_cycles_no_update",
        "trg_task_completion_cycles_no_delete",
        "trg_tasks_completion_history_coverage_immutable",
        "trg_task_events_completion_cycle_link_immutable",
    }
    definitions: dict[str, str] = {}
    for statement in completion_cycle_history_schema_statements():
        match = re.match(
            r"\s*CREATE\s+TRIGGER\s+([a-z0-9_]+)\b",
            statement,
            flags=re.IGNORECASE,
        )
        if match is not None and match.group(1) in expected_names:
            definitions[match.group(1)] = _normalized_schema_sql(statement)
    if set(definitions) != expected_names:
        raise AssertionError("completion history trigger inventory is incomplete")
    return definitions


def _verification_receipt_trigger_definitions(
    *,
    schema_version: int | None = None,
) -> dict[str, str]:
    expected_names = {
        "trg_verification_receipts_no_update",
        "trg_verification_receipts_no_delete",
        "trg_verification_receipts_locked_basis_insert",
        "trg_task_completion_cycles_verification_basis_insert",
    }
    definitions: dict[str, str] = {}
    statements = list(verification_receipt_schema_statements())
    if schema_version in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, PRIVATE_SCHEMA21_VERSION, PRIVATE_SCHEMA22_VERSION}:
        statements = [
            (
                _task_completion_cycle_verification_basis_v21_trigger_sql()
                if "trg_task_completion_cycles_verification_basis_insert"
                in _normalized_schema_sql(statement)
                else statement
            )
            for statement in statements
        ]
    for statement in statements:
        match = re.match(
            r"\s*CREATE\s+TRIGGER\s+([a-z0-9_]+)\b",
            statement,
            flags=re.IGNORECASE,
        )
        if match is not None and match.group(1) in expected_names:
            definitions[match.group(1)] = _normalized_schema_sql(statement)
    if set(definitions) != expected_names:
        raise AssertionError("verification Receipt trigger inventory is incomplete")
    return definitions


_MIGRATION_PRESERVATION_TABLES = (
    "project_meta",
    "tasks",
    "task_events",
    "tool_events",
    "review_receipts",
    "review_findings",
    "handoff_records",
    "task_contract_revisions",
    "task_effort_activity",
    "task_effort_bases",
    "project_maintenance",
    "managed_backup_generations",
    "task_checkpoints",
    "viewer_maintenance_state",
    "project_path_binding_history",
)


def _quoted_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _migration_preservation_snapshot(
    connection: sqlite3.Connection,
    *,
    column_basis: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, tuple[tuple[str, ...], int, str]]:
    result: dict[str, tuple[tuple[str, ...], int, str]] = {}
    for table_name in _MIGRATION_PRESERVATION_TABLES:
        columns = (
            column_basis[table_name]
            if column_basis is not None
            else tuple(
                str(row["name"])
                for row in connection.execute(
                    f"PRAGMA table_info({_quoted_identifier(table_name)})"
                ).fetchall()
            )
        )
        if not columns:
            raise StorageError(
                "migration_required",
                "completion-history migration requires complete schema version 14",
            )
        projection = ", ".join(_quoted_identifier(column) for column in columns)
        rows = [
            list(row)
            for row in connection.execute(
                f"SELECT {projection} FROM {_quoted_identifier(table_name)} "
                "ORDER BY rowid"
            ).fetchall()
        ]
        payload = json.dumps(
            rows,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        result[table_name] = (
            columns,
            len(rows),
            hashlib.sha256(payload).hexdigest(),
        )
    return result


def completion_history_inconsistent() -> StorageError:
    return StorageError(
        "completion_history_inconsistent",
        "stored completion history is inconsistent",
    )


def evidence_ledger_inconsistent() -> StorageError:
    return StorageError(
        "evidence_ledger_inconsistent",
        "stored evidence ledger is inconsistent",
    )


def verification_runner_state_invalid() -> StorageError:
    return StorageError(
        "runner_state_invalid",
        "verification runner state could not be changed safely",
    )


def evidence_ledger_sqlite_error(exc: sqlite3.Error) -> StorageError:
    if is_sqlite_busy_or_locked(exc):
        return operational_sqlite_error(
            exc,
            fallback_message="could not read evidence ledger",
        )
    return evidence_ledger_inconsistent()


def evidence_ledger_boundary_error(exc: BaseException) -> StorageError:
    if isinstance(exc, sqlite3.Error):
        return evidence_ledger_sqlite_error(exc)
    if isinstance(exc, StorageError) and exc.code == "database_busy":
        return exc
    return evidence_ledger_inconsistent()


def _require_evidence_writer(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction:
        raise StorageError(
            "internal_error",
            "evidence ledger writes require an active transaction",
        )


def read_current_target_ledger_binding_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> dict[str, Any]:
    _require_evidence_writer(connection)
    task = _read_validated_current_task_row(
        connection,
        project_id=project_id,
        task_id=task_id,
    )
    if task is None:
        raise evidence_ledger_inconsistent()
    fields = (
        "review_target_kind",
        "review_target_value",
        "review_target_base_revision",
        "review_target_generation",
        "review_target_capture_version",
        "review_target_authority_snapshot_id",
        "review_target_acceptance_criterion_id",
        "review_target_verification_criterion_id",
        "review_target_artifact_manifest_id",
    )
    return {field: task[field] for field in fields}


def _completion_int(
    value: object,
    *,
    minimum: int = 0,
    maximum: int = SQLITE_INT64_MAX,
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise completion_history_inconsistent()
    return value


def _completion_bool(value: object) -> bool:
    numeric = _completion_int(value, maximum=1)
    return bool(numeric)


def _validate_completion_target(
    *,
    kind: str,
    value: str,
    base_revision: str,
    generation: int,
) -> None:
    from task_governance_tool.completion import FULL_GIT_OBJECT_ID
    from task_governance_tool.reviews import DIFF_FINGERPRINT

    if len(value) > 500 or len(base_revision) > 500:
        raise completion_history_inconsistent()
    _completion_int(generation)
    if kind == "":
        if value or base_revision or generation != 0:
            raise completion_history_inconsistent()
        return
    if generation <= 0 or not value or value != value.strip():
        raise completion_history_inconsistent()
    if kind == "git_snapshot":
        if (
            DIFF_FINGERPRINT.fullmatch(value) is None
            or FULL_GIT_OBJECT_ID.fullmatch(base_revision) is None
            or set(base_revision) == {"0"}
        ):
            raise completion_history_inconsistent()
        return
    if base_revision:
        raise completion_history_inconsistent()
    if kind == "git_commit":
        if FULL_GIT_OBJECT_ID.fullmatch(value) is None or set(value) == {"0"}:
            raise completion_history_inconsistent()
    elif kind == "diff_fingerprint":
        if DIFF_FINGERPRINT.fullmatch(value) is None:
            raise completion_history_inconsistent()
    elif kind != "external_revision":
        raise completion_history_inconsistent()


def _validate_completion_evidence(
    cycle: CompletionCycle,
) -> None:
    from task_governance_tool.completion import (
        CompletionEvidenceError,
        WRITABLE_EVIDENCE_KINDS,
        validate_evidence_matrix,
    )

    if (
        len(cycle.completion_evidence_revision) > 500
        or len(cycle.completion_evidence_reason) > 1000
        or len(cycle.completion_commit_hash) > 500
    ):
        raise completion_history_inconsistent()
    evidence = {
        "completion_evidence_kind": cycle.completion_evidence_kind,
        "completion_evidence_revision": cycle.completion_evidence_revision,
        "completion_evidence_reason": cycle.completion_evidence_reason,
        "external_revision_approved": int(cycle.external_revision_approved),
        "completion_commit_required": int(cycle.completion_commit_required),
        "completion_commit_hash": cycle.completion_commit_hash,
    }
    try:
        validate_evidence_matrix(
            evidence,
            allow_legacy=cycle.completeness == "partial",
        )
    except (CompletionEvidenceError, TypeError, ValueError) as exc:
        raise completion_history_inconsistent() from exc
    if cycle.origin == "native_done" and (
        cycle.completion_evidence_kind not in WRITABLE_EVIDENCE_KINDS
    ):
        raise completion_history_inconsistent()
    if cycle.completion_evidence_kind in {
        "external_revision",
        "legacy_unverified",
    } and (
        not cycle.completion_evidence_revision
        or cycle.completion_evidence_revision
        != cycle.completion_evidence_revision.strip()
    ):
        raise completion_history_inconsistent()


def _validate_completion_gate_basis(
    basis: CompletionGateBasis,
    *,
    review_tier: int,
) -> None:
    _completion_int(basis.version, maximum=2)
    if basis.version == 0:
        if (
            basis.kind != "unknown"
            or basis.required_independent_passes is not None
            or basis.qualifying_independent_passes is not None
            or basis.changes_requested_count is not None
            or basis.open_high_count is not None
            or basis.open_medium_count is not None
            or basis.fresh_review_required_count is not None
            or basis.qualifying_receipt_ids
        ):
            raise completion_history_inconsistent()
        return

    required = {0: 0, 1: 1, 2: 2}[review_tier]
    if basis.required_independent_passes != required:
        raise completion_history_inconsistent()
    counts = (
        basis.qualifying_independent_passes,
        basis.changes_requested_count,
        basis.open_high_count,
        basis.open_medium_count,
        basis.fresh_review_required_count,
    )
    if any(value is None for value in counts):
        raise completion_history_inconsistent()
    for value in counts:
        _completion_int(value)
    if (
        basis.changes_requested_count != 0
        or basis.open_high_count != 0
        or basis.open_medium_count != 0
        or basis.fresh_review_required_count != 0
    ):
        raise completion_history_inconsistent()
    if any(
        not isinstance(receipt_id, str) or not receipt_id
        for receipt_id in basis.qualifying_receipt_ids
    ):
        raise completion_history_inconsistent()
    if basis.kind == "independent_passes":
        if (
            review_tier not in {1, 2}
            or basis.qualifying_independent_passes < required
            or len(basis.qualifying_receipt_ids) != required
        ):
            raise completion_history_inconsistent()
    elif basis.kind == "self_review_fallback":
        if (
            review_tier not in {1, 2}
            or basis.qualifying_independent_passes >= required
            or len(basis.qualifying_receipt_ids) != 1
        ):
            raise completion_history_inconsistent()
    elif basis.kind == "not_required":
        if review_tier != 0 or len(basis.qualifying_receipt_ids) != 1:
            raise completion_history_inconsistent()
    else:
        raise completion_history_inconsistent()


def _cycle_from_row(row: sqlite3.Row) -> CompletionCycle:
    row_fields = set(row.keys())
    receipt_ids = tuple(
        str(row[field_name])
        for field_name in (
            "qualifying_receipt_id_1",
            "qualifying_receipt_id_2",
        )
        if row[field_name] is not None
    )
    attestation_value = row["verification_attestation"]
    if attestation_value is None:
        attestation: bool | None = None
    else:
        attestation = _completion_bool(attestation_value)
    basis = CompletionGateBasis(
        version=_completion_int(row["gate_basis_version"], maximum=2),
        kind=str(row["review_basis_kind"]),
        required_independent_passes=(
            _completion_int(row["required_independent_passes"], maximum=2)
            if row["required_independent_passes"] is not None
            else None
        ),
        qualifying_independent_passes=(
            _completion_int(row["qualifying_independent_passes"])
            if row["qualifying_independent_passes"] is not None
            else None
        ),
        changes_requested_count=(
            _completion_int(row["changes_requested_count"])
            if row["changes_requested_count"] is not None
            else None
        ),
        open_high_count=(
            _completion_int(row["open_high_count"])
            if row["open_high_count"] is not None
            else None
        ),
        open_medium_count=(
            _completion_int(row["open_medium_count"])
            if row["open_medium_count"] is not None
            else None
        ),
        fresh_review_required_count=(
            _completion_int(row["fresh_review_required_count"])
            if row["fresh_review_required_count"] is not None
            else None
        ),
        qualifying_receipt_ids=receipt_ids,
    )
    cycle = CompletionCycle(
        completion_cycle_id=str(row["completion_cycle_id"]),
        project_id=str(row["project_id"]),
        task_id=str(row["task_id"]),
        saved_cycle_ordinal=_completion_int(
            row["saved_cycle_ordinal"],
            minimum=1,
        ),
        origin=str(row["origin"]),
        completeness=str(row["completeness"]),
        completed_at=(
            str(row["completed_at"])
            if row["completed_at"] is not None
            else None
        ),
        recorded_at=str(row["recorded_at"]),
        contract_revision=_completion_int(row["contract_revision"]),
        review_tier=_completion_int(row["review_tier"], maximum=2),
        verification_expectation=str(row["verification_expectation"]),
        verification_attestation=attestation,
        verification_basis_version=(
            _completion_int(
                row["verification_basis_version"],
                maximum=1,
            )
            if "verification_basis_version" in row_fields
            else 0
        ),
        verification_expectation_digest=(
            str(row["verification_expectation_digest"])
            if (
                "verification_expectation_digest" in row_fields
                and row["verification_expectation_digest"] is not None
            )
            else None
        ),
        verification_receipt_id=(
            str(row["verification_receipt_id"])
            if (
                "verification_receipt_id" in row_fields
                and row["verification_receipt_id"] is not None
            )
            else None
        ),
        verification_subject_basis_version=(
            _completion_int(
                row["verification_subject_basis_version"],
                maximum=1,
            )
            if "verification_subject_basis_version" in row_fields
            else 0
        ),
        subject_authority_snapshot_id=(
            str(row["subject_authority_snapshot_id"])
            if (
                "subject_authority_snapshot_id" in row_fields
                and row["subject_authority_snapshot_id"] is not None
            )
            else None
        ),
        subject_verification_criterion_id=(
            str(row["subject_verification_criterion_id"])
            if (
                "subject_verification_criterion_id" in row_fields
                and row["subject_verification_criterion_id"] is not None
            )
            else None
        ),
        evidence_basis_version=(
            _completion_int(
                row["evidence_basis_version"],
                maximum=1,
            )
            if "evidence_basis_version" in row_fields
            else 0
        ),
        completion_evidence_bundle_id=(
            str(row["completion_evidence_bundle_id"])
            if (
                "completion_evidence_bundle_id" in row_fields
                and row["completion_evidence_bundle_id"] is not None
            )
            else None
        ),
        verification_basis_kind=(
            str(row["verification_basis_kind"])
            if (
                "verification_basis_kind" in row_fields
                and row["verification_basis_kind"] is not None
            )
            else None
        ),
        verification_runner_observation_id=(
            str(row["verification_runner_observation_id"])
            if (
                "verification_runner_observation_id" in row_fields
                and row["verification_runner_observation_id"] is not None
            )
            else None
        ),
        completion_evidence_kind=str(row["completion_evidence_kind"]),
        verification_not_required_reason=(row["verification_not_required_reason"]
            if "verification_not_required_reason" in row_fields else None),
        completion_evidence_revision=str(row["completion_evidence_revision"]),
        completion_evidence_reason=str(row["completion_evidence_reason"]),
        external_revision_approved=_completion_bool(
            row["external_revision_approved"]
        ),
        completion_commit_required=_completion_bool(
            row["completion_commit_required"]
        ),
        completion_commit_hash=str(row["completion_commit_hash"]),
        review_target_kind=str(row["review_target_kind"]),
        review_target_value=str(row["review_target_value"]),
        review_target_base_revision=str(row["review_target_base_revision"]),
        review_target_generation=_completion_int(
            row["review_target_generation"]
        ),
        gate_basis=basis,
    )
    _validate_completion_cycle(cycle)
    return cycle


def _validate_completion_cycle(cycle: CompletionCycle) -> None:
    reason = cycle.verification_not_required_reason
    if reason is not None:
        from task_governance_tool.task_values import validate_text, TaskValidationError
        try:
            if type(reason) is not str or reason != reason.strip():
                raise completion_history_inconsistent()
            validate_text("verification_not_required_reason", reason, limit=1000)
        except TaskValidationError as exc:
            raise completion_history_inconsistent() from exc
        if (cycle.origin != "native_done" or cycle.evidence_basis_version != 1 or
            bool(reason) != (cycle.verification_basis_kind == "not_required")):
            raise completion_history_inconsistent()
    if COMPLETION_CYCLE_ID_PATTERN.fullmatch(cycle.completion_cycle_id) is None:
        raise completion_history_inconsistent()
    if not cycle.project_id or not cycle.task_id:
        raise completion_history_inconsistent()
    _completion_int(cycle.saved_cycle_ordinal, minimum=1)
    _completion_int(cycle.contract_revision)
    _completion_int(cycle.review_tier, maximum=2)
    try:
        validate_utc_timestamp(
            cycle.recorded_at,
            field="completion cycle record time",
        )
        if cycle.completed_at is not None:
            validate_utc_timestamp(
                cycle.completed_at,
                field="completion cycle completion time",
            )
    except StorageError as exc:
        raise completion_history_inconsistent() from exc
    if cycle.verification_expectation not in {"specified", "unspecified"}:
        raise completion_history_inconsistent()
    _completion_int(cycle.verification_basis_version, maximum=1)
    _completion_int(cycle.verification_subject_basis_version, maximum=1)
    _completion_int(cycle.evidence_basis_version, maximum=1)
    if cycle.verification_basis_kind is None:
        if cycle.verification_runner_observation_id is not None:
            raise completion_history_inconsistent()
    elif cycle.verification_basis_kind == "caller_attestation":
        if (
            cycle.origin != "native_done"
            or cycle.verification_expectation != "specified"
            or cycle.verification_receipt_id is None
            or cycle.verification_runner_observation_id is not None
        ):
            raise completion_history_inconsistent()
    elif cycle.verification_basis_kind == "not_required":
        if (
            cycle.origin != "native_done"
            or cycle.verification_expectation != "unspecified"
            or cycle.verification_receipt_id is not None
            or cycle.verification_runner_observation_id is not None
        ):
            raise completion_history_inconsistent()
    elif cycle.verification_basis_kind == "runner_observation":
        if (
            cycle.origin != "native_done"
            or cycle.verification_expectation != "specified"
            or cycle.verification_receipt_id is not None
            or cycle.verification_runner_observation_id is None
            or VERIFICATION_RUNNER_OBSERVATION_ID_PATTERN.fullmatch(
                cycle.verification_runner_observation_id
            )
            is None
        ):
            raise completion_history_inconsistent()
    else:
        raise completion_history_inconsistent()
    if cycle.evidence_basis_version == 0:
        if cycle.completion_evidence_bundle_id is not None:
            raise completion_history_inconsistent()
    elif (
        cycle.origin != "native_done"
        or cycle.completion_evidence_bundle_id is None
        or COMPLETION_EVIDENCE_BUNDLE_ID_PATTERN.fullmatch(
            cycle.completion_evidence_bundle_id
        )
        is None
    ):
        raise completion_history_inconsistent()
    if cycle.verification_subject_basis_version == 0:
        if (
            cycle.subject_authority_snapshot_id is not None
            or cycle.subject_verification_criterion_id is not None
        ):
            raise completion_history_inconsistent()
    elif cycle.verification_expectation == "specified":
        if (
            cycle.subject_authority_snapshot_id is None
            or cycle.subject_verification_criterion_id is None
        ):
            raise completion_history_inconsistent()
    elif (
        cycle.subject_authority_snapshot_id is not None
        or cycle.subject_verification_criterion_id is not None
    ):
        raise completion_history_inconsistent()
    if cycle.verification_basis_version == 0:
        if (
            cycle.verification_expectation_digest is not None
            or cycle.verification_receipt_id is not None
        ):
            raise completion_history_inconsistent()
    else:
        if (
            cycle.origin != "native_done"
            or cycle.verification_expectation_digest is None
            or LOWER_HEX_64_PATTERN.fullmatch(
                cycle.verification_expectation_digest
            )
            is None
        ):
            raise completion_history_inconsistent()
        if cycle.verification_expectation == "specified":
            if cycle.verification_basis_kind == "runner_observation":
                if cycle.verification_receipt_id is not None:
                    raise completion_history_inconsistent()
            elif (
                cycle.verification_receipt_id is None
                or VERIFICATION_RECEIPT_ID_PATTERN.fullmatch(
                    cycle.verification_receipt_id
                )
                is None
            ):
                raise completion_history_inconsistent()
        elif cycle.verification_receipt_id is not None:
            raise completion_history_inconsistent()
    _validate_completion_evidence(cycle)
    _validate_completion_target(
        kind=cycle.review_target_kind,
        value=cycle.review_target_value,
        base_revision=cycle.review_target_base_revision,
        generation=cycle.review_target_generation,
    )
    _validate_completion_gate_basis(
        cycle.gate_basis,
        review_tier=cycle.review_tier,
    )
    if cycle.origin == "native_done":
        _validate_completion_projection_relationship(cycle)
        if (
            cycle.completeness != "complete"
            or cycle.completed_at is None
            or cycle.verification_attestation is not True
            or not cycle.review_target_kind
            or cycle.gate_basis.version not in (1, 2)
        ):
            raise completion_history_inconsistent()
    elif cycle.origin == "legacy_current_done":
        if (
            cycle.completeness != "partial"
            or cycle.verification_attestation is not None
            or cycle.gate_basis.version != 0
        ):
            raise completion_history_inconsistent()
    else:
        raise completion_history_inconsistent()


def _validate_cycle_verification_receipt_projection(
    cycle: CompletionCycle,
    receipt: dict[str, Any] | None,
    *,
    validate_complete_receipt: bool = True,
) -> None:
    if cycle.verification_basis_version == 0:
        if receipt is not None:
            raise completion_history_inconsistent()
        return
    if cycle.verification_basis_kind == "runner_observation":
        if receipt is not None or cycle.verification_receipt_id is not None:
            raise completion_history_inconsistent()
        return
    if cycle.verification_expectation == "unspecified":
        if receipt is not None or cycle.verification_receipt_id is not None:
            raise completion_history_inconsistent()
        return
    if receipt is None:
        raise completion_history_inconsistent()
    if validate_complete_receipt:
        try:
            validated = _validate_verification_receipt_row(receipt)
        except StorageError as exc:
            raise completion_history_inconsistent() from exc
    else:
        validated = receipt
    required_link_fields = {
        "verification_receipt_id",
        "project_id",
        "task_id",
        "contract_revision",
        "verification_expectation_digest",
        "result",
        "scope_coverage",
        "target_kind",
        "target_value",
        "target_base_revision",
        "target_generation",
    }
    if not required_link_fields <= set(validated):
        raise completion_history_inconsistent()
    if (
        validated["verification_receipt_id"]
        != cycle.verification_receipt_id
        or validated["project_id"] != cycle.project_id
        or validated["task_id"] != cycle.task_id
        or validated["contract_revision"] != cycle.contract_revision
        or validated["verification_expectation_digest"]
        != cycle.verification_expectation_digest
        or validated["target_kind"] != cycle.review_target_kind
        or validated["target_value"] != cycle.review_target_value
        or validated["target_base_revision"]
        != cycle.review_target_base_revision
        or validated["target_generation"]
        != cycle.review_target_generation
        or validated["result"] != "pass"
        or validated["scope_coverage"] != "full"
    ):
        raise completion_history_inconsistent()
    if cycle.verification_subject_basis_version == 1 and (
        not {
            "verification_subject_basis_version",
            "subject_authority_snapshot_id",
            "subject_verification_criterion_id",
        }
        <= set(validated)
        or validated["verification_subject_basis_version"] != 1
        or validated["subject_authority_snapshot_id"]
        != cycle.subject_authority_snapshot_id
        or validated["subject_verification_criterion_id"]
        != cycle.subject_verification_criterion_id
    ):
        raise completion_history_inconsistent()


def _validate_cycle_verification_receipt(
    connection: sqlite3.Connection,
    cycle: CompletionCycle,
) -> None:
    receipt: dict[str, Any] | None = None
    if cycle.verification_receipt_id is not None:
        row = connection.execute(
            """
            SELECT *
              FROM verification_receipts
             WHERE verification_receipt_id = ?
            """,
            (cycle.verification_receipt_id,),
        ).fetchone()
        if row is not None:
            receipt = dict(row)
    _validate_cycle_verification_receipt_projection(cycle, receipt)


def _validate_continuation_cycle_receipts(connection: sqlite3.Connection, cycle: CompletionCycle) -> tuple[str, ...]:
    from .review_continuation_evidence import decode_graph_json
    from .review_continuation_evidence_repository import validate_frozen_against_core
    if current_schema_version(connection) < 29 or cycle.completion_evidence_bundle_id is None:
        raise completion_history_inconsistent()
    row = connection.execute("SELECT * FROM completion_evidence_bundles WHERE completion_evidence_bundle_id=?",
        (cycle.completion_evidence_bundle_id,)).fetchone()
    if (row is None or (row["source_schema_version"],row["bundle_version"]) not in ((29,3),(30,4),(31,4),(32,4),(33,4),(34,4),(35,4),(36,4),(37,4),(38,4),(39,4),(40,4))
        or row["project_id"] != cycle.project_id or row["task_id"] != cycle.task_id
        or row["completion_cycle_id"] != cycle.completion_cycle_id):
        raise completion_history_inconsistent()
    graph = decode_graph_json(row["continuation_basis_json"])
    if graph["version"] != (2 if row["bundle_version"] == 4 else 1):
        raise completion_history_inconsistent()
    validate_frozen_against_core(connection, graph)
    frozen_basis = json.loads(graph["continuations"][0]["basis_json"])
    expected = dict(project_id=cycle.project_id, task_id=cycle.task_id, contract_revision=cycle.contract_revision,
        review_tier=cycle.review_tier, authority_snapshot_id=row["authority_snapshot_id"],
        acceptance_criterion_id=row["acceptance_criterion_id"], verification_criterion_id=row["verification_criterion_id"],
        artifact_manifest_id=row["artifact_manifest_id"], target_kind=cycle.review_target_kind, target_value=cycle.review_target_value,
        target_base_revision=cycle.review_target_base_revision, target_generation=cycle.review_target_generation)
    if any(frozen_basis[key] != value for key, value in expected.items()):
        raise completion_history_inconsistent()
    receipts = {receipt["review_receipt_id"]: receipt for receipt in graph["receipts"]}
    heads = [receipts[key] for key in graph["effective_receipt_ids"]]
    passes = [item["review_receipt_id"] for item in heads if item["receipt_kind"] == "independent"
        and item["verdict"] == "pass" and item["user_approved"] == 0]
    required = {0: 0, 1: 1, 2: 2}[cycle.review_tier]
    if cycle.review_tier in (1, 2) and len(passes) >= required:
        kind, selected = "independent_passes", tuple(passes[:required])
    else:
        kind = "not_required" if cycle.review_tier == 0 else "self_review_fallback"
        verdict = "not_required" if cycle.review_tier == 0 else "pass"
        eligible = sorted(item["review_receipt_id"] for item in heads if item["receipt_kind"] == kind
            and item["verdict"] == verdict and item["user_approved"] == int(cycle.review_tier == 2))
        if not eligible:
            raise completion_history_inconsistent()
        selected = (eligible[0],)
    if (cycle.gate_basis.kind != kind or cycle.gate_basis.qualifying_receipt_ids != selected
        or cycle.gate_basis.qualifying_independent_passes != len(passes)
        or cycle.gate_basis.required_independent_passes != required):
        raise completion_history_inconsistent()
    return tuple(passes)


def _validate_cycle_receipts(
    connection: sqlite3.Connection,
    cycle: CompletionCycle,
) -> tuple[str, ...]:
    if cycle.verification_basis_version == 1:
        _validate_cycle_verification_receipt(connection, cycle)
    basis = cycle.gate_basis
    if basis.version == 0:
        return ()
    if basis.version == 2:
        return _validate_continuation_cycle_receipts(connection, cycle)
    target_parameters = (
        cycle.project_id,
        cycle.task_id,
        cycle.review_target_kind,
        cycle.review_target_value,
        cycle.review_target_base_revision,
        cycle.review_target_generation,
    )
    independent_rows = connection.execute(
        """
        SELECT review_receipt_id, reviewer_key
          FROM review_receipts
         WHERE project_id = ?
           AND task_id = ?
           AND target_kind = ?
           AND target_value = ?
           AND target_base_revision = ?
           AND target_generation = ?
           AND receipt_kind = 'independent'
           AND verdict = 'pass'
           AND user_approved = 0
         ORDER BY reviewer_key COLLATE BINARY ASC,
                  review_receipt_id COLLATE BINARY ASC
        """,
        target_parameters,
    ).fetchall()
    reviewer_keys = [str(row["reviewer_key"]) for row in independent_rows]
    changes_requested = int(
        connection.execute(
            """
            SELECT COUNT(*)
              FROM review_receipts
             WHERE project_id = ?
               AND task_id = ?
               AND target_kind = ?
               AND target_value = ?
               AND target_base_revision = ?
               AND target_generation = ?
               AND verdict = 'changes_requested'
            """,
            target_parameters,
        ).fetchone()[0]
    )

    fallback_receipt_id: str | None = None
    not_required_receipt_id: str | None = None
    if basis.kind == "self_review_fallback":
        expected_approval = 1 if cycle.review_tier == 2 else 0
        fallback = connection.execute(
            """
            SELECT review_receipt_id
              FROM review_receipts
             WHERE project_id = ?
               AND task_id = ?
               AND target_kind = ?
               AND target_value = ?
               AND target_base_revision = ?
               AND target_generation = ?
               AND receipt_kind = 'self_review_fallback'
               AND verdict = 'pass'
               AND user_approved = ?
             ORDER BY review_receipt_id COLLATE BINARY ASC
             LIMIT 1
            """,
            (*target_parameters, expected_approval),
        ).fetchone()
        fallback_receipt_id = (
            str(fallback["review_receipt_id"]) if fallback is not None else None
        )
    elif basis.kind == "not_required":
        not_required = connection.execute(
            """
            SELECT review_receipt_id
              FROM review_receipts
             WHERE project_id = ?
               AND task_id = ?
               AND target_kind = ?
               AND target_value = ?
               AND target_base_revision = ?
               AND target_generation = ?
               AND receipt_kind = 'not_required'
               AND verdict = 'not_required'
               AND user_approved = 0
               AND summary != ''
             ORDER BY review_receipt_id COLLATE BINARY ASC
             LIMIT 1
            """,
            target_parameters,
        ).fetchone()
        not_required_receipt_id = (
            str(not_required["review_receipt_id"])
            if not_required is not None
            else None
        )
    _validate_cycle_receipt_projection(
        cycle,
        independent_count=len(independent_rows),
        distinct_independent_reviewers=len(set(reviewer_keys)),
        independent_receipt_ids=tuple(
            str(row["review_receipt_id"]) for row in independent_rows[:2]
        ),
        changes_requested_count=changes_requested,
        fallback_receipt_id=fallback_receipt_id,
        not_required_receipt_id=not_required_receipt_id,
    )
    return tuple(str(row["review_receipt_id"]) for row in independent_rows)


def _validate_cycle_receipt_projection(
    cycle: CompletionCycle,
    *,
    independent_count: int,
    distinct_independent_reviewers: int,
    independent_receipt_ids: tuple[str, ...],
    changes_requested_count: int,
    fallback_receipt_id: str | None,
    not_required_receipt_id: str | None,
) -> None:
    basis = cycle.gate_basis
    if (
        basis.version != 1
        or independent_count != distinct_independent_reviewers
        or independent_count != basis.qualifying_independent_passes
        or changes_requested_count != basis.changes_requested_count
    ):
        raise completion_history_inconsistent()

    if basis.kind == "independent_passes":
        expected = independent_receipt_ids[
            : basis.required_independent_passes
        ]
    elif basis.kind == "self_review_fallback":
        expected = (
            (fallback_receipt_id,)
            if fallback_receipt_id is not None
            else ()
        )
    else:
        expected = (
            (not_required_receipt_id,)
            if not_required_receipt_id is not None
            else ()
        )
    if expected != basis.qualifying_receipt_ids:
        raise completion_history_inconsistent()


def _validate_current_completion_verification(task, cycle: CompletionCycle) -> None:
    """Compare current verification only with the Task's actual latest cycle."""
    if (str(task["status"]) == "done" and cycle.verification_basis_version == 1
            and not _completion_cycle_matches_exact_verification(cycle, task["verification"])):
        raise completion_history_inconsistent()


def _validate_cycle_receipts_batch(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    cycles: tuple[CompletionCycle, ...],
) -> None:
    """Admit histories whose supplied window includes every Task's latest cycle.

    Arbitrary historical chunks use _validate_cycle_receipt_links_batch and
    compare their actual latest cycle once, after the complete stream is read.
    """
    _validate_cycle_receipt_links_batch(connection, project_id=project_id, cycles=cycles)
    latest_by_task: dict[str, CompletionCycle] = {}
    for cycle in cycles:
        latest = latest_by_task.get(cycle.task_id)
        if (
            latest is None
            or cycle.saved_cycle_ordinal > latest.saved_cycle_ordinal
        ):
            latest_by_task[cycle.task_id] = cycle
    exact_basis = {
        task_id: cycle
        for task_id, cycle in latest_by_task.items()
        if cycle.verification_basis_version == 1
    }
    rows_by_task: dict[str, sqlite3.Row] = {}
    task_ids = tuple(sorted(exact_basis))
    for offset in range(
        0,
        len(task_ids),
        COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE,
    ):
        chunk = task_ids[
            offset : offset + COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE
        ]
        placeholders = ", ".join("?" for _ in chunk)
        task_rows = connection.execute(
            f"""
            SELECT task_id, status, verification
              FROM tasks
             WHERE project_id = ?
               AND task_id IN ({placeholders})
             ORDER BY task_id COLLATE BINARY
            """,
            (project_id, *chunk),
        ).fetchall()
        rows_by_task.update(
            {str(row["task_id"]): row for row in task_rows}
        )
    if len(rows_by_task) != len(exact_basis):
        raise completion_history_inconsistent()
    for task_id, cycle in exact_basis.items():
        row = rows_by_task.get(task_id)
        if row is None:
            raise completion_history_inconsistent()
        _validate_current_completion_verification(row, cycle)


def _validate_cycle_receipt_links_batch(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    cycles: tuple[CompletionCycle, ...],
) -> None:
    """Validate each supplied historical cycle; no newest-cycle assumption."""
    for cycle in cycles:
        if cycle.gate_basis.version == 2:
            _validate_continuation_cycle_receipts(connection, cycle)
    receipt_subject_projection = (
        """
                   , receipt.verification_subject_basis_version AS receipt_subject_basis_version
                   , receipt.subject_authority_snapshot_id AS receipt_subject_authority_snapshot_id
                   , receipt.subject_verification_criterion_id AS receipt_subject_verification_criterion_id
        """
        if current_schema_version(connection) >= 18
        else """
                   , 0 AS receipt_subject_basis_version
                   , NULL AS receipt_subject_authority_snapshot_id
                   , NULL AS receipt_subject_verification_criterion_id
        """
    )
    verification_cycles = tuple(
        cycle
        for cycle in cycles
        if cycle.verification_basis_version == 1
    )
    for offset in range(
        0,
        len(verification_cycles),
        COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE,
    ):
        chunk = verification_cycles[
            offset : offset + COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE
        ]
        placeholders = ", ".join("?" for _ in chunk)
        cycle_ids = tuple(cycle.completion_cycle_id for cycle in chunk)
        rows = connection.execute(
            f"""
            SELECT cycle.completion_cycle_id,
                   receipt.verification_receipt_id AS receipt_id,
                   receipt.project_id AS receipt_project_id,
                   receipt.task_id AS receipt_task_id,
                   receipt.contract_revision AS receipt_contract_revision,
                   receipt.verification_expectation_digest AS receipt_digest,
                   receipt.result AS receipt_result,
                   receipt.scope_coverage AS receipt_scope_coverage,
                   receipt.target_kind AS receipt_target_kind,
                   receipt.target_value AS receipt_target_value,
                   receipt.target_base_revision AS receipt_target_base_revision,
                   receipt.target_generation AS receipt_target_generation
                   {receipt_subject_projection}
              FROM task_completion_cycles AS cycle
              LEFT JOIN verification_receipts AS receipt
                ON receipt.verification_receipt_id =
                   cycle.verification_receipt_id
             WHERE cycle.project_id = ?
               AND cycle.completion_cycle_id IN ({placeholders})
             ORDER BY cycle.completion_cycle_id COLLATE BINARY
            """,
            (project_id, *cycle_ids),
        ).fetchall()
        rows_by_cycle = {
            str(row["completion_cycle_id"]): row for row in rows
        }
        if len(rows_by_cycle) != len(chunk):
            raise completion_history_inconsistent()
        for cycle in chunk:
            row = rows_by_cycle.get(cycle.completion_cycle_id)
            if row is None or cycle.project_id != project_id:
                raise completion_history_inconsistent()
            receipt = None
            if row["receipt_id"] is not None:
                receipt = {
                    "verification_receipt_id": row["receipt_id"],
                    "project_id": row["receipt_project_id"],
                    "task_id": row["receipt_task_id"],
                    "contract_revision": row[
                        "receipt_contract_revision"
                    ],
                    "verification_expectation_digest": row[
                        "receipt_digest"
                    ],
                    "result": row["receipt_result"],
                    "scope_coverage": row["receipt_scope_coverage"],
                    "target_kind": row["receipt_target_kind"],
                    "target_value": row["receipt_target_value"],
                    "target_base_revision": row[
                        "receipt_target_base_revision"
                    ],
                    "target_generation": row[
                        "receipt_target_generation"
                    ],
                    "verification_subject_basis_version": row[
                        "receipt_subject_basis_version"
                    ],
                    "subject_authority_snapshot_id": row[
                        "receipt_subject_authority_snapshot_id"
                    ],
                    "subject_verification_criterion_id": row[
                        "receipt_subject_verification_criterion_id"
                    ],
                }
            _validate_cycle_verification_receipt_projection(
                cycle,
                receipt,
                validate_complete_receipt=False,
            )

    native_cycles = tuple(
        cycle for cycle in cycles if cycle.gate_basis.version == 1
    )
    for offset in range(
        0,
        len(native_cycles),
        COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE,
    ):
        chunk = native_cycles[
            offset : offset + COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE
        ]
        placeholders = ", ".join("?" for _ in chunk)
        cycle_ids = tuple(cycle.completion_cycle_id for cycle in chunk)
        aggregate_rows = connection.execute(
            f"""
            SELECT cycle.completion_cycle_id,
                   COUNT(
                     CASE
                       WHEN receipt.receipt_kind = 'independent'
                        AND receipt.verdict = 'pass'
                        AND receipt.user_approved = 0
                       THEN 1
                     END
                   ) AS independent_count,
                   COUNT(
                     DISTINCT CASE
                       WHEN receipt.receipt_kind = 'independent'
                        AND receipt.verdict = 'pass'
                        AND receipt.user_approved = 0
                       THEN receipt.reviewer_key
                     END
                   ) AS distinct_independent_reviewers,
                   COUNT(
                     CASE
                       WHEN receipt.verdict = 'changes_requested' THEN 1
                     END
                   ) AS changes_requested_count
              FROM task_completion_cycles AS cycle
              LEFT JOIN review_receipts AS receipt
                ON receipt.project_id = cycle.project_id
               AND receipt.task_id = cycle.task_id
               AND receipt.target_kind = cycle.review_target_kind
               AND receipt.target_value = cycle.review_target_value
               AND receipt.target_base_revision =
                     cycle.review_target_base_revision
               AND receipt.target_generation =
                     cycle.review_target_generation
             WHERE cycle.project_id = ?
               AND cycle.completion_cycle_id IN ({placeholders})
             GROUP BY cycle.completion_cycle_id
            """,
            (project_id, *cycle_ids),
        ).fetchall()
        aggregate_by_cycle = {
            str(row["completion_cycle_id"]): row for row in aggregate_rows
        }

        ranked_rows = connection.execute(
            f"""
            WITH qualifying_receipts AS (
              SELECT
                cycle.completion_cycle_id,
                receipt.review_receipt_id,
                CASE
                  WHEN receipt.receipt_kind = 'independent'
                  THEN 'independent'
                  WHEN receipt.receipt_kind = 'self_review_fallback'
                  THEN 'self_review_fallback'
                  ELSE 'not_required'
                END AS receipt_class,
                CASE
                  WHEN receipt.receipt_kind = 'independent'
                  THEN receipt.reviewer_key
                  ELSE ''
                END AS reviewer_sort_key
                FROM task_completion_cycles AS cycle
                JOIN review_receipts AS receipt
                  ON receipt.project_id = cycle.project_id
                 AND receipt.task_id = cycle.task_id
                 AND receipt.target_kind = cycle.review_target_kind
                 AND receipt.target_value = cycle.review_target_value
                 AND receipt.target_base_revision =
                       cycle.review_target_base_revision
                 AND receipt.target_generation =
                       cycle.review_target_generation
               WHERE cycle.project_id = ?
                 AND cycle.completion_cycle_id IN ({placeholders})
                 AND (
                   (
                     receipt.receipt_kind = 'independent'
                     AND receipt.verdict = 'pass'
                     AND receipt.user_approved = 0
                   )
                   OR (
                     receipt.receipt_kind = 'self_review_fallback'
                     AND receipt.verdict = 'pass'
                     AND receipt.user_approved = CASE
                       WHEN cycle.review_tier = 2 THEN 1 ELSE 0
                     END
                   )
                   OR (
                     receipt.receipt_kind = 'not_required'
                     AND receipt.verdict = 'not_required'
                     AND receipt.user_approved = 0
                     AND receipt.summary != ''
                   )
                 )
            ),
            ranked_receipts AS (
              SELECT
                completion_cycle_id,
                receipt_class,
                review_receipt_id,
                ROW_NUMBER() OVER (
                  PARTITION BY completion_cycle_id, receipt_class
                  ORDER BY reviewer_sort_key COLLATE BINARY ASC,
                           review_receipt_id COLLATE BINARY ASC
                ) AS receipt_rank
                FROM qualifying_receipts
            )
            SELECT
              completion_cycle_id,
              receipt_class,
              review_receipt_id
              FROM ranked_receipts
             WHERE (
               receipt_class = 'independent' AND receipt_rank <= 2
             ) OR (
               receipt_class != 'independent' AND receipt_rank = 1
             )
             ORDER BY completion_cycle_id COLLATE BINARY,
                      receipt_class COLLATE BINARY,
                      receipt_rank
            """,
            (project_id, *cycle_ids),
        ).fetchall()
        selections_by_cycle: dict[str, dict[str, list[str]]] = {}
        for row in ranked_rows:
            cycle_selections = selections_by_cycle.setdefault(
                str(row["completion_cycle_id"]),
                {},
            )
            cycle_selections.setdefault(str(row["receipt_class"]), []).append(
                str(row["review_receipt_id"])
            )

        for cycle in chunk:
            aggregate = aggregate_by_cycle.get(cycle.completion_cycle_id)
            if aggregate is None or cycle.project_id != project_id:
                raise completion_history_inconsistent()
            selections = selections_by_cycle.get(
                cycle.completion_cycle_id,
                {},
            )
            fallback_ids = selections.get("self_review_fallback", ())
            not_required_ids = selections.get("not_required", ())
            _validate_cycle_receipt_projection(
                cycle,
                independent_count=_completion_int(
                    aggregate["independent_count"]
                ),
                distinct_independent_reviewers=_completion_int(
                    aggregate["distinct_independent_reviewers"]
                ),
                independent_receipt_ids=tuple(
                    selections.get("independent", ())
                ),
                changes_requested_count=_completion_int(
                    aggregate["changes_requested_count"]
                ),
                fallback_receipt_id=(
                    fallback_ids[0] if fallback_ids else None
                ),
                not_required_receipt_id=(
                    not_required_ids[0] if not_required_ids else None
                ),
            )


def _validate_completion_history_marker(
    connection: sqlite3.Connection,
) -> None:
    row = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 15"
    ).fetchone()
    if row is None or str(row["name"]) != "completion_cycle_history":
        raise completion_history_inconsistent()


def _validate_completion_capture_activation_marker(
    connection: sqlite3.Connection,
) -> None:
    row = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 16"
    ).fetchone()
    if (
        row is None
        or str(row["name"])
        != "completion_cycle_capture_activation"
    ):
        raise completion_history_inconsistent()


def _validate_verification_receipt_marker(
    connection: sqlite3.Connection,
) -> None:
    row = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 17"
    ).fetchone()
    if row is None or str(row["name"]) != "verification_receipts":
        raise invalid_verification_evidence()


def _foreign_key_signatures(
    connection: sqlite3.Connection,
    table_name: str,
) -> list[tuple[str, tuple[tuple[str, str], ...], str, str, str]]:
    groups: dict[int, list[sqlite3.Row]] = {}
    for row in connection.execute(
        f"PRAGMA foreign_key_list({_quoted_identifier(table_name)})"
    ).fetchall():
        groups.setdefault(int(row["id"]), []).append(row)
    signatures = []
    for rows in groups.values():
        ordered = sorted(rows, key=lambda row: int(row["seq"]))
        first = ordered[0]
        signatures.append(
            (
                str(first["table"]),
                tuple(
                    (str(row["from"]), str(row["to"]))
                    for row in ordered
                ),
                str(first["on_update"]),
                str(first["on_delete"]),
                str(first["match"]),
            )
        )
    return sorted(signatures, key=repr)


def _validate_completion_history_schema_contract(
    connection: sqlite3.Connection,
) -> None:
    receipt_prefix = (
        ("project_id", "project_id"),
        ("task_id", "task_id"),
        ("review_target_kind", "target_kind"),
        ("review_target_value", "target_value"),
        ("review_target_base_revision", "target_base_revision"),
        ("review_target_generation", "target_generation"),
    )
    expected_cycle_foreign_keys = [
            (
                "tasks",
                (
                    ("project_id", "project_id"),
                    ("task_id", "task_id"),
                ),
                "NO ACTION",
                "NO ACTION",
                "NONE",
            ),
            (
                "review_receipts",
                (*receipt_prefix, ("qualifying_receipt_id_1", "review_receipt_id")),
                "NO ACTION",
                "NO ACTION",
                "NONE",
            ),
            (
                "review_receipts",
                (*receipt_prefix, ("qualifying_receipt_id_2", "review_receipt_id")),
                "NO ACTION",
                "NO ACTION",
                "NONE",
            ),
        ]
    if current_schema_version(connection) >= 17:
        expected_cycle_foreign_keys.append(
            (
                "verification_receipts",
                (("verification_receipt_id", "verification_receipt_id"),),
                "NO ACTION",
                "NO ACTION",
                "NONE",
            )
        )
    if current_schema_version(connection) >= 18:
        expected_cycle_foreign_keys.extend(
            [
                (
                    "authority_snapshots",
                    (("subject_authority_snapshot_id", "authority_snapshot_id"),),
                    "NO ACTION", "NO ACTION", "NONE",
                ),
                (
                    "contract_criteria",
                    (("subject_verification_criterion_id", "criterion_id"),),
                    "NO ACTION", "NO ACTION", "NONE",
                ),
            ]
        )
    if current_schema_version(connection) >= 19:
        expected_cycle_foreign_keys.append(
            (
                "completion_evidence_bundles",
                (
                    (
                        "completion_evidence_bundle_id",
                        "completion_evidence_bundle_id",
                    ),
                ),
                "NO ACTION",
                "NO ACTION",
                "NONE",
            )
        )
    expected_cycle_foreign_keys = sorted(
        expected_cycle_foreign_keys,
        key=repr,
    )
    expected_event_foreign_keys = sorted(
        [
            (
                "tasks",
                (("task_id", "task_id"),),
                "NO ACTION",
                "NO ACTION",
                "NONE",
            ),
            (
                "task_completion_cycles",
                (("completion_cycle_id", "completion_cycle_id"),),
                "NO ACTION",
                "NO ACTION",
                "NONE",
            ),
        ],
        key=repr,
    )
    if (
        _foreign_key_signatures(connection, "task_completion_cycles")
        != expected_cycle_foreign_keys
        or _foreign_key_signatures(connection, "task_events")
        != expected_event_foreign_keys
    ):
        raise completion_history_inconsistent()

    expected_indexes = {
        "idx_tasks_project_task_identity": (
            "tasks",
            1,
            0,
            ("project_id", "task_id"),
        ),
        "idx_review_receipts_completion_cycle_reference": (
            "review_receipts",
            1,
            0,
            (
                "project_id",
                "task_id",
                "target_kind",
                "target_value",
                "target_base_revision",
                "target_generation",
                "review_receipt_id",
            ),
        ),
        "idx_task_completion_cycles_task_ordinal": (
            "task_completion_cycles",
            1,
            0,
            ("project_id", "task_id", "saved_cycle_ordinal"),
        ),
        "idx_task_events_completion_cycle": (
            "task_events",
            0,
            1,
            ("completion_cycle_id",),
        ),
    }
    for index_name, (
        table_name,
        expected_unique,
        expected_partial,
        expected_columns,
    ) in expected_indexes.items():
        index_row = next(
            (
                row
                for row in connection.execute(
                    f"PRAGMA index_list({_quoted_identifier(table_name)})"
                ).fetchall()
                if str(row["name"]) == index_name
            ),
            None,
        )
        columns = tuple(
            str(row["name"])
            for row in connection.execute(
                f"PRAGMA index_info({_quoted_identifier(index_name)})"
            ).fetchall()
        )
        if (
            index_row is None
            or int(index_row["unique"]) != expected_unique
            or int(index_row["partial"]) != expected_partial
            or columns != expected_columns
        ):
            raise completion_history_inconsistent()

    expected_triggers = _completion_history_trigger_definitions()
    actual_triggers = {
        str(row["name"]): _normalized_schema_sql(str(row["sql"]))
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
        if str(row["name"]) in expected_triggers and row["sql"] is not None
    }
    if actual_triggers != expected_triggers:
        raise completion_history_inconsistent()


def _validate_verification_receipt_schema_contract(
    connection: sqlite3.Connection,
) -> None:
    table_row = connection.execute(
        """
        SELECT sql
          FROM sqlite_master
         WHERE type = 'table' AND name = 'verification_receipts'
        """
    ).fetchone()
    expected_table_sql = _normalized_schema_sql(
        verification_receipt_schema_statements()[0]
    )
    if (
        table_row is None
        or table_row["sql"] is None
        or (
            current_schema_version(connection) == 17
            and _normalized_schema_sql(str(table_row["sql"]))
            != expected_table_sql
        )
    ):
        raise invalid_verification_evidence()

    expected_receipt_foreign_keys = [
        (
            "tasks",
            (
                ("project_id", "project_id"),
                ("task_id", "task_id"),
            ),
            "NO ACTION",
            "NO ACTION",
            "NONE",
        )
    ]
    if current_schema_version(connection) >= 18:
        expected_receipt_foreign_keys.extend(
            [
                (
                    "authority_snapshots",
                    (("subject_authority_snapshot_id", "authority_snapshot_id"),),
                    "NO ACTION", "NO ACTION", "NONE",
                ),
                (
                    "contract_criteria",
                    (("subject_verification_criterion_id", "criterion_id"),),
                    "NO ACTION", "NO ACTION", "NONE",
                ),
            ]
        )
        expected_receipt_foreign_keys = sorted(
            expected_receipt_foreign_keys,
            key=repr,
        )
    if (
        _foreign_key_signatures(connection, "verification_receipts")
        != expected_receipt_foreign_keys
    ):
        raise invalid_verification_evidence()

    expected_indexes = {
        "idx_verification_receipts_task_generation": (
            1,
            0,
            ("project_id", "task_id", "target_generation"),
        ),
        "idx_verification_receipts_exact_basis": (
            0,
            0,
            (
                "project_id",
                "task_id",
                "contract_revision",
                "verification_expectation_digest",
                "target_kind",
                "target_value",
                "target_base_revision",
                "target_generation",
            ),
        ),
        "idx_verification_receipts_recent": (
            0,
            0,
            (
                "project_id",
                "task_id",
                "created_at",
                "verification_receipt_id",
            ),
        ),
    }
    receipt_indexes = connection.execute(
        "PRAGMA index_list(verification_receipts)"
    ).fetchall()
    for index_name, (
        expected_unique,
        expected_partial,
        expected_columns,
    ) in expected_indexes.items():
        index_row = next(
            (
                row
                for row in receipt_indexes
                if str(row["name"]) == index_name
            ),
            None,
        )
        columns = tuple(
            str(row["name"])
            for row in connection.execute(
                f"PRAGMA index_info({_quoted_identifier(index_name)})"
            ).fetchall()
        )
        if (
            index_row is None
            or int(index_row["unique"]) != expected_unique
            or int(index_row["partial"]) != expected_partial
            or columns != expected_columns
        ):
            raise invalid_verification_evidence()

    cycle_columns = {
        str(row["name"]): row
        for row in connection.execute(
            "PRAGMA table_info(task_completion_cycles)"
        ).fetchall()
    }
    basis_column = cycle_columns.get("verification_basis_version")
    digest_column = cycle_columns.get("verification_expectation_digest")
    receipt_column = cycle_columns.get("verification_receipt_id")
    if (
        basis_column is None
        or str(basis_column["type"]).upper() != "INTEGER"
        or int(basis_column["notnull"]) != 1
        or str(basis_column["dflt_value"]) not in {"0", "'0'"}
        or digest_column is None
        or str(digest_column["type"]).upper() != "TEXT"
        or int(digest_column["notnull"]) != 0
        or digest_column["dflt_value"] is not None
        or receipt_column is None
        or str(receipt_column["type"]).upper() != "TEXT"
        or int(receipt_column["notnull"]) != 0
        or receipt_column["dflt_value"] is not None
    ):
        raise invalid_verification_evidence()

    cycle_table_row = connection.execute(
        """
        SELECT sql
          FROM sqlite_master
         WHERE type = 'table' AND name = 'task_completion_cycles'
        """
    ).fetchone()
    if cycle_table_row is None or cycle_table_row["sql"] is None:
        raise invalid_verification_evidence()
    normalized_cycle_table_sql = _normalized_schema_sql(
        str(cycle_table_row["sql"])
    )
    for statement in verification_receipt_schema_statements()[4:7]:
        normalized_statement = _normalized_schema_sql(statement)
        _prefix, separator, column_definition = normalized_statement.partition(
            " ADD COLUMN "
        )
        if not separator or column_definition not in normalized_cycle_table_sql:
            raise invalid_verification_evidence()

    expected_triggers = _verification_receipt_trigger_definitions(
        schema_version=current_schema_version(connection),
    )
    actual_triggers = {
        str(row["name"]): _normalized_schema_sql(str(row["sql"]))
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
        if str(row["name"]) in expected_triggers and row["sql"] is not None
    }
    if actual_triggers != expected_triggers:
        raise invalid_verification_evidence()


def _validate_verification_receipt_rows(
    connection: sqlite3.Connection,
) -> None:
    task_bases = {
        (str(row["project_id"]), str(row["task_id"])): row
        for row in connection.execute(
            """
            SELECT project_id, task_id, verification,
                   current_contract_revision,
                   review_target_kind, review_target_value,
                   review_target_base_revision, review_target_generation
              FROM tasks
             ORDER BY project_id COLLATE BINARY, task_id COLLATE BINARY
            """
        ).fetchall()
    }
    seen_generations: set[tuple[str, str, int]] = set()
    for row in connection.execute(
        """
        SELECT *
          FROM verification_receipts
         ORDER BY project_id COLLATE BINARY,
                  task_id COLLATE BINARY,
                  target_generation,
                  verification_receipt_id COLLATE BINARY
        """
    ).fetchall():
        receipt = _validate_verification_receipt_row(dict(row))
        generation_key = (
            receipt["project_id"],
            receipt["task_id"],
            receipt["target_generation"],
        )
        if generation_key in seen_generations:
            raise invalid_verification_evidence()
        seen_generations.add(generation_key)
        task_basis = task_bases.get(
            (receipt["project_id"], receipt["task_id"])
        )
        if task_basis is None:
            raise invalid_verification_evidence()
        try:
            current_generation = _verification_receipt_int(
                task_basis["review_target_generation"]
            )
        except StorageError as exc:
            raise invalid_verification_evidence() from exc
        if receipt["target_generation"] == current_generation:
            exact_verification = task_basis["verification"]
            if (
                not isinstance(exact_verification, str)
                or not exact_verification.strip()
                or receipt["contract_revision"]
                != task_basis["current_contract_revision"]
                or receipt["verification_expectation_digest"]
                != _verification_expectation_digest(exact_verification)
                or receipt["target_kind"] != task_basis["review_target_kind"]
                or receipt["target_value"] != task_basis["review_target_value"]
                or receipt["target_base_revision"]
                != task_basis["review_target_base_revision"]
            ):
                raise invalid_verification_evidence()
    if not _physical_integrity_ok(connection, "foreign_key_check"):
        raise invalid_verification_evidence()


def validate_verification_receipt_storage(
    connection: sqlite3.Connection,
) -> None:
    """Validate schema-v17 Receipt structure and all immutable rows."""

    _validate_verification_receipt_marker(connection)
    _validate_verification_receipt_schema_contract(connection)
    _validate_verification_receipt_rows(connection)


def _validate_completion_history_structure(
    connection: sqlite3.Connection,
) -> None:
    """Validate completion-history markers, foreign keys, and indexes."""

    _validate_completion_history_marker(connection)
    if current_schema_version(connection) >= 16:
        _validate_completion_capture_activation_marker(connection)
    _validate_completion_history_schema_contract(connection)
    if current_schema_version(connection) >= 17:
        _validate_verification_receipt_marker(connection)
        _validate_verification_receipt_schema_contract(connection)


def validate_completion_cycle_storage(
    connection: sqlite3.Connection,
) -> None:
    """Validate immutable-cycle matrices without replaying migration assertions."""

    _validate_completion_history_structure(connection)
    if current_schema_version(connection) >= 17:
        _validate_verification_receipt_rows(connection)
    task_rows = connection.execute(
        """
        SELECT project_id, task_id, status, verification,
               completion_history_coverage
          FROM tasks
         ORDER BY project_id COLLATE BINARY, task_id COLLATE BINARY
        """
    ).fetchall()
    task_owners: dict[str, str] = {}
    for row in task_rows:
        project_id = str(row["project_id"])
        task_id = str(row["task_id"])
        if (
            not project_id
            or not task_id
            or str(row["completion_history_coverage"])
            not in {"legacy_unknown", "complete"}
            or task_id in task_owners
        ):
            raise completion_history_inconsistent()
        task_owners[task_id] = project_id

    rows = connection.execute(
        """
        SELECT *
          FROM task_completion_cycles
         ORDER BY project_id COLLATE BINARY,
                  task_id COLLATE BINARY,
                  saved_cycle_ordinal
        """
    ).fetchall()
    expected_ordinals: dict[tuple[str, str], int] = {}
    cycle_owners: dict[str, tuple[str, str, str]] = {}
    cycles_by_project: dict[str, list[CompletionCycle]] = {}
    latest_cycles: dict[tuple[str, str], CompletionCycle] = {}
    for row in rows:
        cycle = _cycle_from_row(row)
        if task_owners.get(cycle.task_id) != cycle.project_id:
            raise completion_history_inconsistent()
        owner = (cycle.project_id, cycle.task_id)
        expected = expected_ordinals.get(owner, 1)
        if cycle.saved_cycle_ordinal != expected:
            raise completion_history_inconsistent()
        expected_ordinals[owner] = expected + 1
        latest_cycles[owner] = cycle
        cycles_by_project.setdefault(cycle.project_id, []).append(cycle)
        cycle_owners[cycle.completion_cycle_id] = (
            cycle.project_id,
            cycle.task_id,
            cycle.origin,
        )
    for project_id, cycles in cycles_by_project.items():
        _validate_cycle_receipts_batch(
            connection,
            project_id=project_id,
            cycles=tuple(cycles),
        )
    for row in task_rows:
        owner = (str(row["project_id"]), str(row["task_id"]))
        latest = latest_cycles.get(owner)
        if (
            str(row["status"]) == "done"
            and latest is not None
            and latest.verification_basis_version == 1
        ):
            if not _completion_cycle_matches_exact_verification(
                latest,
                row["verification"],
            ):
                raise completion_history_inconsistent()

    event_rows = connection.execute(
        """
        SELECT task_event_id, project_id, task_id, event_type,
               completion_cycle_id
          FROM task_events
         WHERE completion_cycle_id IS NOT NULL
         ORDER BY completion_cycle_id COLLATE BINARY,
                  event_type COLLATE BINARY,
                  task_event_id COLLATE BINARY
        """
    ).fetchall()
    linked_counts: dict[tuple[str, str], int] = {}
    completion_event_types = {"task_updated", "review_tier_changed"}
    for row in event_rows:
        cycle_id = str(row["completion_cycle_id"])
        owner = cycle_owners.get(cycle_id)
        event_type = str(row["event_type"])
        if (
            owner is None
            or owner[:2] != (
                str(row["project_id"]),
                str(row["task_id"]),
            )
            or event_type
            not in {*completion_event_types, "task_reopened"}
            or (
                event_type in completion_event_types
                and owner[2] != "native_done"
            )
        ):
            raise completion_history_inconsistent()
        link_kind = (
            "completion"
            if event_type in completion_event_types
            else "task_reopened"
        )
        key = (cycle_id, link_kind)
        linked_counts[key] = linked_counts.get(key, 0) + 1
        if linked_counts[key] > 1:
            raise completion_history_inconsistent()
    for cycle_id, (_, _, origin) in cycle_owners.items():
        completion_links = linked_counts.get((cycle_id, "completion"), 0)
        if (
            origin == "native_done"
            and completion_links != 1
            or origin == "legacy_current_done"
            and completion_links != 0
        ):
            raise completion_history_inconsistent()

    if not _physical_integrity_ok(connection, "foreign_key_check"):
        raise completion_history_inconsistent()


def _select_completion_gate_basis_for_projection_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    task_projection: dict[str, Any],
) -> CompletionGateBasis:
    """Select one deterministic review basis for a validated Task projection."""

    if not connection.in_transaction or int(
        connection.execute("PRAGMA query_only").fetchone()[0]
    ):
        raise StorageError(
            "internal_error",
            "completion gate basis requires an active writer transaction",
        )
    task = task_projection
    if current_schema_version(connection) >= 29:
        from .review_continuation_evidence_repository import completion_selection_locked
        continued = completion_selection_locked(connection, task)
        if continued is not None:
            _validate_completion_gate_basis(continued, review_tier=task["review_tier"])
            return continued
    tier = _completion_int(task["review_tier"], maximum=2)
    target_kind = str(task["review_target_kind"])
    target_value = str(task["review_target_value"])
    target_base = str(task["review_target_base_revision"])
    target_generation = _completion_int(task["review_target_generation"])
    _validate_completion_target(
        kind=target_kind,
        value=target_value,
        base_revision=target_base,
        generation=target_generation,
    )
    if not target_kind:
        raise completion_history_inconsistent()
    parameters = (
        project_id,
        task_id,
        target_kind,
        target_value,
        target_base,
        target_generation,
    )
    independent_rows = connection.execute(
        """
        SELECT review_receipt_id, reviewer_key
          FROM review_receipts
         WHERE project_id = ?
           AND task_id = ?
           AND target_kind = ?
           AND target_value = ?
           AND target_base_revision = ?
           AND target_generation = ?
           AND receipt_kind = 'independent'
           AND verdict = 'pass'
           AND user_approved = 0
         ORDER BY reviewer_key COLLATE BINARY ASC,
                  review_receipt_id COLLATE BINARY ASC
        """,
        parameters,
    ).fetchall()
    reviewers = [str(row["reviewer_key"]) for row in independent_rows]
    if len(reviewers) != len(set(reviewers)):
        raise completion_history_inconsistent()
    qualifying = len(independent_rows)
    changes_requested = int(
        connection.execute(
            """
            SELECT COUNT(*)
              FROM review_receipts
             WHERE project_id = ?
               AND task_id = ?
               AND target_kind = ?
               AND target_value = ?
               AND target_base_revision = ?
               AND target_generation = ?
               AND verdict = 'changes_requested'
            """,
            parameters,
        ).fetchone()[0]
    )
    finding_counts = {
        str(row["kind"]): int(row["count"])
        for row in connection.execute(
            """
            SELECT
              CASE
                WHEN finding.status = 'open' THEN finding.severity
                ELSE 'fresh_review_required'
              END AS kind,
              COUNT(*) AS count
              FROM review_findings AS finding
              JOIN review_receipts AS receipt
                ON receipt.review_receipt_id = finding.review_receipt_id
             WHERE receipt.project_id = ?
               AND receipt.task_id = ?
               AND finding.severity IN ('high', 'medium')
               AND (
                 finding.status = 'open'
                 OR (
                   finding.status = 'resolved'
                   AND receipt.target_generation >= ?
                 )
               )
             GROUP BY kind
            """,
            (project_id, task_id, target_generation),
        ).fetchall()
    }
    open_high = finding_counts.get("high", 0)
    open_medium = finding_counts.get("medium", 0)
    fresh_review_required = finding_counts.get("fresh_review_required", 0)
    if (
        changes_requested
        or open_high
        or open_medium
        or fresh_review_required
    ):
        raise completion_history_inconsistent()

    required = {0: 0, 1: 1, 2: 2}[tier]
    if tier in {1, 2} and qualifying >= required:
        kind = "independent_passes"
        receipt_ids = tuple(
            str(row["review_receipt_id"])
            for row in independent_rows[:required]
        )
    elif tier in {1, 2}:
        expected_approval = 1 if tier == 2 else 0
        fallback = connection.execute(
            """
            SELECT review_receipt_id
              FROM review_receipts
             WHERE project_id = ?
               AND task_id = ?
               AND target_kind = ?
               AND target_value = ?
               AND target_base_revision = ?
               AND target_generation = ?
               AND receipt_kind = 'self_review_fallback'
               AND verdict = 'pass'
               AND user_approved = ?
             ORDER BY review_receipt_id COLLATE BINARY ASC
             LIMIT 1
            """,
            (*parameters, expected_approval),
        ).fetchone()
        if fallback is None:
            raise completion_history_inconsistent()
        kind = "self_review_fallback"
        receipt_ids = (str(fallback["review_receipt_id"]),)
    else:
        not_required = connection.execute(
            """
            SELECT review_receipt_id
              FROM review_receipts
             WHERE project_id = ?
               AND task_id = ?
               AND target_kind = ?
               AND target_value = ?
               AND target_base_revision = ?
               AND target_generation = ?
               AND receipt_kind = 'not_required'
               AND verdict = 'not_required'
               AND user_approved = 0
               AND summary != ''
             ORDER BY review_receipt_id COLLATE BINARY ASC
             LIMIT 1
            """,
            parameters,
        ).fetchone()
        if not_required is None:
            raise completion_history_inconsistent()
        kind = "not_required"
        receipt_ids = (str(not_required["review_receipt_id"]),)

    basis = CompletionGateBasis(
        version=1,
        kind=kind,
        required_independent_passes=required,
        qualifying_independent_passes=qualifying,
        changes_requested_count=changes_requested,
        open_high_count=open_high,
        open_medium_count=open_medium,
        fresh_review_required_count=fresh_review_required,
        qualifying_receipt_ids=receipt_ids,
    )
    _validate_completion_gate_basis(basis, review_tier=tier)
    return basis


def select_completion_gate_basis_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> CompletionGateBasis:
    """Select one deterministic current review basis inside a writer."""

    task = _read_validated_current_task_row(
        connection,
        project_id=project_id,
        task_id=task_id,
    )
    if task is None:
        raise completion_history_inconsistent()
    return _select_completion_gate_basis_for_projection_locked(
        connection,
        project_id=project_id,
        task_id=task_id,
        task_projection=dict(task),
    )


def _validate_completion_projection_relationship(cycle: CompletionCycle) -> None:
    if not cycle.review_target_kind:
        return
    kind = cycle.completion_evidence_kind
    revision = cycle.completion_evidence_revision
    if cycle.review_target_kind == "git_commit":
        valid = kind == "git_commit" and revision == cycle.review_target_value
    elif cycle.review_target_kind == "git_snapshot":
        valid = kind == "git_commit"
    elif cycle.review_target_kind == "external_revision":
        valid = (
            kind == "external_revision"
            and revision == cycle.review_target_value
        )
    else:
        valid = kind == "commit_not_required"
    if not valid:
        raise completion_history_inconsistent()


def _require_completion_cycle_writer(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction or int(
        connection.execute("PRAGMA query_only").fetchone()[0]
    ):
        raise StorageError(
            "internal_error",
            "completion cycle insertion requires an active writer transaction",
        )


def _next_completion_cycle_ordinal_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> int:
    ordinal_row = connection.execute(
        """
        SELECT MAX(saved_cycle_ordinal)
          FROM task_completion_cycles
         WHERE project_id = ? AND task_id = ?
        """,
        (project_id, task_id),
    ).fetchone()
    previous_ordinal = (
        _completion_int(ordinal_row[0], minimum=1)
        if ordinal_row is not None and ordinal_row[0] is not None
        else 0
    )
    if previous_ordinal == SQLITE_INT64_MAX:
        raise completion_history_inconsistent()
    return previous_ordinal + 1


def _legacy_completion_cycle_from_task_projection(
    task_projection: dict[str, Any],
    *,
    project_id: str,
    task_id: str,
    ordinal: int,
    recorded_at: str,
    completion_cycle_id: str | None = None,
) -> CompletionCycle:
    if str(task_projection.get("status", "")) != "done":
        raise completion_history_inconsistent()
    completed_at = task_projection.get("completed_at")
    if completed_at is None:
        raise completion_history_inconsistent()
    basis = CompletionGateBasis(
        version=0,
        kind="unknown",
        required_independent_passes=None,
        qualifying_independent_passes=None,
        changes_requested_count=None,
        open_high_count=None,
        open_medium_count=None,
        fresh_review_required_count=None,
        qualifying_receipt_ids=(),
    )
    cycle = CompletionCycle(
        completion_cycle_id=(
            completion_cycle_id
            or f"tg_completion_cycle_{secrets.token_hex(8)}"
        ),
        project_id=project_id,
        task_id=task_id,
        saved_cycle_ordinal=ordinal,
        origin="legacy_current_done",
        completeness="partial",
        completed_at=str(completed_at),
        recorded_at=recorded_at,
        contract_revision=_completion_int(
            task_projection.get("current_contract_revision")
        ),
        review_tier=_completion_int(
            task_projection.get("review_tier"),
            maximum=2,
        ),
        verification_expectation=(
            "specified"
            if str(task_projection.get("verification", "")).strip()
            else "unspecified"
        ),
        verification_attestation=None,
        verification_basis_version=0,
        verification_expectation_digest=None,
        verification_receipt_id=None,
        completion_evidence_kind=str(
            task_projection.get("completion_evidence_kind", "")
        ),
        completion_evidence_revision=str(
            task_projection.get("completion_evidence_revision", "")
        ),
        completion_evidence_reason=str(
            task_projection.get("completion_evidence_reason", "")
        ),
        external_revision_approved=_completion_bool(
            task_projection.get("external_revision_approved")
        ),
        completion_commit_required=_completion_bool(
            task_projection.get("completion_commit_required")
        ),
        completion_commit_hash=str(
            task_projection.get("completion_commit_hash", "")
        ),
        review_target_kind=str(
            task_projection.get("review_target_kind", "")
        ),
        review_target_value=str(
            task_projection.get("review_target_value", "")
        ),
        review_target_base_revision=str(
            task_projection.get("review_target_base_revision", "")
        ),
        review_target_generation=_completion_int(
            task_projection.get("review_target_generation")
        ),
        gate_basis=basis,
    )
    _validate_completion_cycle(cycle)
    return cycle


def _persist_completion_cycle_locked(
    connection: sqlite3.Connection,
    cycle: CompletionCycle,
    *,
    operation_local: bool = False,
) -> CompletionCycle:
    _require_completion_cycle_writer(connection)
    _validate_completion_cycle(cycle)
    _validate_cycle_receipts(connection, cycle)
    basis = cycle.gate_basis
    receipt_ids = (*basis.qualifying_receipt_ids, None, None)
    parameters = {
        "completion_cycle_id": cycle.completion_cycle_id,
        "project_id": cycle.project_id,
        "task_id": cycle.task_id,
        "saved_cycle_ordinal": cycle.saved_cycle_ordinal,
        "origin": cycle.origin,
        "completeness": cycle.completeness,
        "completed_at": cycle.completed_at,
        "recorded_at": cycle.recorded_at,
        "contract_revision": cycle.contract_revision,
        "review_tier": cycle.review_tier,
        "verification_expectation": cycle.verification_expectation,
        "verification_attestation": (
            int(cycle.verification_attestation)
            if cycle.verification_attestation is not None
            else None
        ),
        "verification_basis_version": cycle.verification_basis_version,
        "verification_expectation_digest": (
            cycle.verification_expectation_digest
        ),
        "verification_receipt_id": cycle.verification_receipt_id,
        "verification_subject_basis_version": (
            cycle.verification_subject_basis_version
        ),
        "subject_authority_snapshot_id": cycle.subject_authority_snapshot_id,
        "subject_verification_criterion_id": (
            cycle.subject_verification_criterion_id
        ),
        "evidence_basis_version": cycle.evidence_basis_version,
        "completion_evidence_bundle_id": (
            cycle.completion_evidence_bundle_id
        ),
        "verification_basis_kind": cycle.verification_basis_kind,
        "verification_runner_observation_id": (
            cycle.verification_runner_observation_id
        ),
        "completion_evidence_kind": cycle.completion_evidence_kind,
        "completion_evidence_revision": cycle.completion_evidence_revision,
        "completion_evidence_reason": cycle.completion_evidence_reason,
        "external_revision_approved": int(
            cycle.external_revision_approved
        ),
        "completion_commit_required": int(
            cycle.completion_commit_required
        ),
        "completion_commit_hash": cycle.completion_commit_hash,
        "review_target_kind": cycle.review_target_kind,
        "review_target_value": cycle.review_target_value,
        "review_target_base_revision": cycle.review_target_base_revision,
        "review_target_generation": cycle.review_target_generation,
        "gate_basis_version": basis.version,
        "review_basis_kind": basis.kind,
        "required_independent_passes": (
            basis.required_independent_passes
        ),
        "qualifying_independent_passes": (
            basis.qualifying_independent_passes
        ),
        "changes_requested_count": basis.changes_requested_count,
        "open_high_count": basis.open_high_count,
        "open_medium_count": basis.open_medium_count,
        "fresh_review_required_count": (
            basis.fresh_review_required_count
        ),
        "qualifying_receipt_id_1": receipt_ids[0],
        "qualifying_receipt_id_2": receipt_ids[1],
    }
    has_verification_basis = column_exists(
        connection,
        "task_completion_cycles",
        "verification_basis_version",
    )
    if not has_verification_basis and (
        cycle.verification_basis_version != 0
        or cycle.verification_expectation_digest is not None
        or cycle.verification_receipt_id is not None
    ):
        raise completion_history_inconsistent()
    verification_columns = (
        ", verification_basis_version, verification_expectation_digest, "
        "verification_receipt_id"
        if has_verification_basis
        else ""
    )
    verification_values = (
        ", :verification_basis_version, :verification_expectation_digest, "
        ":verification_receipt_id"
        if has_verification_basis
        else ""
    )
    has_subject_basis = column_exists(
        connection,
        "task_completion_cycles",
        "verification_subject_basis_version",
    )
    if not has_subject_basis and (
        cycle.verification_subject_basis_version != 0
        or cycle.subject_authority_snapshot_id is not None
        or cycle.subject_verification_criterion_id is not None
    ):
        raise completion_history_inconsistent()
    subject_columns = (
        ", verification_subject_basis_version, subject_authority_snapshot_id, "
        "subject_verification_criterion_id"
        if has_subject_basis
        else ""
    )
    subject_values = (
        ", :verification_subject_basis_version, :subject_authority_snapshot_id, "
        ":subject_verification_criterion_id"
        if has_subject_basis
        else ""
    )
    has_evidence_basis = column_exists(
        connection,
        "task_completion_cycles",
        "evidence_basis_version",
    )
    if not has_evidence_basis and (
        cycle.evidence_basis_version != 0
        or cycle.completion_evidence_bundle_id is not None
    ):
        raise completion_history_inconsistent()
    evidence_columns = (
        ", evidence_basis_version, completion_evidence_bundle_id"
        if has_evidence_basis
        else ""
    )
    evidence_values = (
        ", :evidence_basis_version, :completion_evidence_bundle_id"
        if has_evidence_basis
        else ""
    )
    has_runner_basis = column_exists(
        connection,
        "task_completion_cycles",
        "verification_basis_kind",
    )
    if not has_runner_basis and (
        cycle.verification_basis_kind is not None
        or cycle.verification_runner_observation_id is not None
    ):
        raise completion_history_inconsistent()
    runner_columns = (
        ", verification_basis_kind, verification_runner_observation_id"
        if has_runner_basis
        else ""
    )
    runner_values = (
        ", :verification_basis_kind, :verification_runner_observation_id"
        if has_runner_basis
        else ""
    )
    declaration_columns = declaration_values = ""
    if current_schema_version(connection) >= 23:
        declaration_columns = ", verification_not_required_reason"
        declaration_values = ", :verification_not_required_reason"
        parameters["verification_not_required_reason"] = cycle.verification_not_required_reason
    try:
        connection.execute(
            f"""
            INSERT INTO task_completion_cycles(
              completion_cycle_id, project_id, task_id, saved_cycle_ordinal,
              origin, completeness, completed_at, recorded_at,
              contract_revision, review_tier, verification_expectation,
              verification_attestation, completion_evidence_kind,
              completion_evidence_revision, completion_evidence_reason,
              external_revision_approved, completion_commit_required,
              completion_commit_hash, review_target_kind, review_target_value,
              review_target_base_revision, review_target_generation,
              gate_basis_version, review_basis_kind,
              required_independent_passes, qualifying_independent_passes,
              changes_requested_count, open_high_count, open_medium_count,
              fresh_review_required_count, qualifying_receipt_id_1,
              qualifying_receipt_id_2{verification_columns}{subject_columns}
              {evidence_columns}{runner_columns}{declaration_columns}
            ) VALUES (
              :completion_cycle_id, :project_id, :task_id,
              :saved_cycle_ordinal, :origin, :completeness, :completed_at,
              :recorded_at, :contract_revision, :review_tier,
              :verification_expectation, :verification_attestation,
              :completion_evidence_kind, :completion_evidence_revision,
              :completion_evidence_reason, :external_revision_approved,
              :completion_commit_required, :completion_commit_hash,
              :review_target_kind, :review_target_value,
              :review_target_base_revision, :review_target_generation,
              :gate_basis_version, :review_basis_kind,
              :required_independent_passes, :qualifying_independent_passes,
              :changes_requested_count, :open_high_count, :open_medium_count,
              :fresh_review_required_count, :qualifying_receipt_id_1,
              :qualifying_receipt_id_2{verification_values}{subject_values}
              {evidence_values}{runner_values}{declaration_values}
            )
            """,
            parameters,
        )
    except sqlite3.IntegrityError as exc:
        raise completion_history_inconsistent() from exc
    stored = connection.execute(
        "SELECT * FROM task_completion_cycles WHERE completion_cycle_id = ?",
        (cycle.completion_cycle_id,),
    ).fetchone()
    if stored is None:
        raise completion_history_inconsistent()
    persisted = _cycle_from_row(stored)
    _validate_cycle_receipts(connection, persisted)
    if persisted != cycle:
        raise completion_history_inconsistent()
    if has_evidence_basis:
        _advance_evidence_source_generation_locked(
            connection,
            project_id=cycle.project_id,
        )
        if cycle.origin == "native_done" or operation_local:
            _validate_selected_completion_cycle_evidence(
                connection, project_id=cycle.project_id, cycles=(persisted,),
            )
            _validate_selected_schema21_completion_bundle_history(connection, cycles=(persisted,))
        else:
            _validate_completion_evidence_bundle_rows(connection)
    return persisted


def insert_completion_cycle_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    recorded_at: str,
    operation_local: bool = False,
) -> CompletionCycle:
    """Archive the locked current-done projection without caller-owned content."""

    _require_completion_cycle_writer(connection)
    current = _read_validated_current_task_row(
        connection,
        project_id=project_id,
        task_id=task_id,
    )
    if current is None:
        raise completion_history_inconsistent()
    cycle = _legacy_completion_cycle_from_task_projection(
        dict(current),
        project_id=project_id,
        task_id=task_id,
        ordinal=_next_completion_cycle_ordinal_locked(
            connection,
            project_id=project_id,
            task_id=task_id,
        ),
        recorded_at=recorded_at,
    )
    return _persist_completion_cycle_locked(
        connection, cycle, operation_local=operation_local,
    )


def _require_completion_capture_activation_locked(
    connection: sqlite3.Connection,
) -> int:
    schema_version = current_schema_version(connection)
    if (
        schema_version not in {SCHEMA_VERSION, PRIVATE_SCHEMA22_VERSION}
        or missing_migration_versions(connection, schema_version)
    ):
        raise StorageError(
            "migration_required",
            f"completion capture requires schema version {SCHEMA_VERSION}",
        )
    if required_schema_objects_missing(
        connection,
        schema_version=schema_version,
    ):
        raise completion_history_inconsistent()
    _validate_completion_history_structure(connection)
    return schema_version


def allocate_native_completion_identity_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> NativeCompletionIdentity:
    """Allocate one unpersisted native cycle/Bundle identity under a writer."""

    _require_completion_cycle_writer(connection)
    _require_completion_capture_activation_locked(connection)
    return NativeCompletionIdentity(
        completion_cycle_id=f"tg_completion_cycle_{secrets.token_hex(8)}",
        saved_cycle_ordinal=_next_completion_cycle_ordinal_locked(
            connection,
            project_id=project_id,
            task_id=task_id,
        ),
        completion_evidence_bundle_id=(
            f"tg_completion_evidence_bundle_{secrets.token_hex(8)}"
        ),
    )


def prepare_native_completion_cycle_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    task_projection: dict[str, Any],
    recorded_at: str,
    verification_expectation_digest: str,
    verification_receipt_id: str | None,
    verification_subject_basis_version: int = 0,
    subject_authority_snapshot_id: str | None = None,
    subject_verification_criterion_id: str | None = None,
    verification_basis_kind: str | None = None,
    verification_runner_observation_id: str | None = None,
    completion_identity: NativeCompletionIdentity | None = None,
) -> CompletionCycle:
    """Prepare but do not persist one exact native completion cycle."""

    _require_completion_cycle_writer(connection)
    _require_completion_capture_activation_locked(connection)
    if completion_identity is None:
        raise completion_history_inconsistent()
    if (
        COMPLETION_CYCLE_ID_PATTERN.fullmatch(
            completion_identity.completion_cycle_id
        )
        is None
        or type(completion_identity.saved_cycle_ordinal) is not int
        or completion_identity.saved_cycle_ordinal < 1
        or COMPLETION_EVIDENCE_BUNDLE_ID_PATTERN.fullmatch(
            completion_identity.completion_evidence_bundle_id
        )
        is None
    ):
        raise completion_history_inconsistent()
    locked = _read_validated_current_task_row(
        connection,
        project_id=project_id,
        task_id=task_id,
    )
    if locked is None:
        raise completion_history_inconsistent()
    locked_task = dict(locked)
    proposed = dict(task_projection)
    if (
        str(locked_task.get("status", "")) == "done"
        or str(proposed.get("status", "")) != "done"
        or str(proposed.get("project_id", "")) != project_id
        or str(proposed.get("task_id", "")) != task_id
    ):
        raise completion_history_inconsistent()
    protected_fields = (
        "current_contract_revision",
        "review_target_kind",
        "review_target_value",
        "review_target_base_revision",
        "review_target_generation",
        "review_target_capture_version",
        "review_target_authority_snapshot_id",
        "review_target_acceptance_criterion_id",
        "review_target_verification_criterion_id",
        "review_target_artifact_manifest_id",
        "review_target_runner_basis_version",
        "verification",
    )
    if any(
        proposed.get(field_name) != locked_task.get(field_name)
        for field_name in protected_fields
    ):
        raise completion_history_inconsistent()

    basis = _select_completion_gate_basis_for_projection_locked(
        connection,
        project_id=project_id,
        task_id=task_id,
        task_projection=proposed,
    )
    completed_at = proposed.get("completed_at")
    if completed_at is None:
        raise completion_history_inconsistent()
    exact_verification = proposed.get("verification")
    marker = locked_task.get("review_target_runner_basis_version", 0)
    has_runner_basis = column_exists(
        connection,
        "task_completion_cycles",
        "verification_basis_kind",
    )
    selected_basis_kind = (
        verification_basis_kind
        if verification_basis_kind is not None
        else (
            "caller_attestation"
            if str(exact_verification or "").strip()
            else "not_required"
        )
        if has_runner_basis
        else None
    )
    expected_marker_zero_kind = (
        (
            "caller_attestation"
            if exact_verification.strip()
            else "not_required"
        )
        if has_runner_basis
        else None
    )
    exact_subject = (
        1,
        (
            locked_task.get("review_target_authority_snapshot_id")
            if str(exact_verification or "").strip()
            else None
        ),
        (
            locked_task.get("review_target_verification_criterion_id")
            if str(exact_verification or "").strip()
            else None
        ),
    )
    if (
        not isinstance(exact_verification, str)
        or not isinstance(verification_expectation_digest, str)
        or LOWER_HEX_64_PATTERN.fullmatch(
            verification_expectation_digest
        )
        is None
        or verification_expectation_digest
        != _verification_expectation_digest(exact_verification)
        or marker not in {0, 2}
        or (
            marker == 0
            and (
                selected_basis_kind != expected_marker_zero_kind
                or verification_runner_observation_id is not None
            )
        )
        or (
            marker == 2
            and (
                not has_runner_basis
                or not exact_verification.strip()
                or selected_basis_kind
                not in {"caller_attestation", "runner_observation"}
            )
        )
        or (
            not has_runner_basis
            and exact_verification.strip()
            and (
                verification_receipt_id is None
                or VERIFICATION_RECEIPT_ID_PATTERN.fullmatch(
                    verification_receipt_id
                )
                is None
            )
        )
        or (
            not has_runner_basis
            and not exact_verification.strip()
            and verification_receipt_id is not None
        )
        or (
            selected_basis_kind == "caller_attestation"
            and (
                verification_receipt_id is None
                or VERIFICATION_RECEIPT_ID_PATTERN.fullmatch(
                    verification_receipt_id
                )
                is None
                or verification_runner_observation_id is not None
            )
        )
        or (
            selected_basis_kind == "not_required"
            and (
                verification_receipt_id is not None
                or verification_runner_observation_id is not None
            )
        )
        or (
            selected_basis_kind == "runner_observation"
            and (
                verification_receipt_id is not None
                or type(verification_runner_observation_id) is not str
                or VERIFICATION_RUNNER_OBSERVATION_ID_PATTERN.fullmatch(
                    verification_runner_observation_id
                )
                is None
            )
        )
        or locked_task.get("review_target_capture_version") != 1
        or locked_task.get("review_target_authority_snapshot_id") is None
        or locked_task.get("review_target_artifact_manifest_id") is None
        or (
            bool(exact_verification.strip())
            != (
                locked_task.get("review_target_verification_criterion_id")
                is not None
            )
        )
        or (
            verification_subject_basis_version,
            subject_authority_snapshot_id,
            subject_verification_criterion_id,
        )
        != exact_subject
    ):
        raise completion_history_inconsistent()
    cycle = CompletionCycle(
        completion_cycle_id=completion_identity.completion_cycle_id,
        project_id=project_id,
        task_id=task_id,
        saved_cycle_ordinal=completion_identity.saved_cycle_ordinal,
        origin="native_done",
        completeness="complete",
        completed_at=str(completed_at),
        recorded_at=recorded_at,
        contract_revision=_completion_int(
            proposed.get("current_contract_revision")
        ),
        review_tier=_completion_int(
            proposed.get("review_tier"),
            maximum=2,
        ),
        verification_expectation=(
            "specified"
            if str(proposed.get("verification", "")).strip()
            else "unspecified"
        ),
        verification_attestation=True,
        verification_basis_version=1,
        verification_expectation_digest=(
            verification_expectation_digest
        ),
        verification_receipt_id=verification_receipt_id,
        verification_subject_basis_version=(
            verification_subject_basis_version
        ),
        subject_authority_snapshot_id=subject_authority_snapshot_id,
        subject_verification_criterion_id=(
            subject_verification_criterion_id
        ),
        evidence_basis_version=1,
        completion_evidence_bundle_id=(
            completion_identity.completion_evidence_bundle_id
        ),
        verification_basis_kind=selected_basis_kind,
        verification_not_required_reason=(
            proposed.get("verification_not_required_reason")
            if current_schema_version(connection) >= 23 else None
        ),
        verification_runner_observation_id=(
            verification_runner_observation_id
        ),
        completion_evidence_kind=str(
            proposed.get("completion_evidence_kind", "")
        ),
        completion_evidence_revision=str(
            proposed.get("completion_evidence_revision", "")
        ),
        completion_evidence_reason=str(
            proposed.get("completion_evidence_reason", "")
        ),
        external_revision_approved=_completion_bool(
            proposed.get("external_revision_approved")
        ),
        completion_commit_required=_completion_bool(
            proposed.get("completion_commit_required")
        ),
        completion_commit_hash=str(
            proposed.get("completion_commit_hash", "")
        ),
        review_target_kind=str(
            proposed.get("review_target_kind", "")
        ),
        review_target_value=str(
            proposed.get("review_target_value", "")
        ),
        review_target_base_revision=str(
            proposed.get("review_target_base_revision", "")
        ),
        review_target_generation=_completion_int(
            proposed.get("review_target_generation")
        ),
        gate_basis=basis,
    )
    if cycle.saved_cycle_ordinal != _next_completion_cycle_ordinal_locked(
        connection,
        project_id=project_id,
        task_id=task_id,
    ):
        raise completion_history_inconsistent()
    return cycle


def insert_native_completion_cycle_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    task_projection: dict[str, Any],
    recorded_at: str,
    verification_expectation_digest: str,
    verification_receipt_id: str | None,
    verification_subject_basis_version: int = 0,
    subject_authority_snapshot_id: str | None = None,
    subject_verification_criterion_id: str | None = None,
    verification_basis_kind: str | None = None,
    verification_runner_observation_id: str | None = None,
    completion_identity: NativeCompletionIdentity | None = None,
    completion_bundle: PreparedCompletionEvidenceBundle | None = None,
    prepared_cycle: CompletionCycle | None = None,
) -> CompletionCycle:
    """Validate and atomically persist one prepared Bundle/native cycle."""

    if completion_identity is None or completion_bundle is None:
        raise completion_history_inconsistent()
    if prepared_cycle is None:
        cycle = prepare_native_completion_cycle_locked(
            connection,
            project_id=project_id,
            task_id=task_id,
            task_projection=task_projection,
            recorded_at=recorded_at,
            verification_expectation_digest=verification_expectation_digest,
            verification_receipt_id=verification_receipt_id,
            verification_subject_basis_version=(
                verification_subject_basis_version
            ),
            subject_authority_snapshot_id=subject_authority_snapshot_id,
            subject_verification_criterion_id=(
                subject_verification_criterion_id
            ),
            verification_basis_kind=verification_basis_kind,
            verification_runner_observation_id=(
                verification_runner_observation_id
            ),
            completion_identity=completion_identity,
        )
    else:
        _require_completion_cycle_writer(connection)
        _require_completion_capture_activation_locked(connection)
        cycle = prepared_cycle
        _validate_completion_cycle(cycle)
        expected_gate_basis = _select_completion_gate_basis_for_projection_locked(
            connection,
            project_id=project_id,
            task_id=task_id,
            task_projection=task_projection,
        )
        expected_completed_at = task_projection.get("completed_at")
        expected_verification = task_projection.get("verification")
        if (
            (current_schema_version(connection) >= 23 and
             cycle.verification_not_required_reason != task_projection.get("verification_not_required_reason"))
            or
            type(expected_completed_at) is not str
            or type(expected_verification) is not str
            or cycle.project_id != project_id
            or cycle.task_id != task_id
            or cycle.completion_cycle_id
            != completion_identity.completion_cycle_id
            or cycle.saved_cycle_ordinal
            != completion_identity.saved_cycle_ordinal
            or cycle.completion_evidence_bundle_id
            != completion_identity.completion_evidence_bundle_id
            or cycle.origin != "native_done"
            or cycle.completeness != "complete"
            or cycle.completed_at != expected_completed_at
            or cycle.recorded_at != recorded_at
            or cycle.contract_revision
            != _completion_int(task_projection.get("current_contract_revision"))
            or cycle.review_tier
            != _completion_int(task_projection.get("review_tier"), maximum=2)
            or cycle.verification_expectation
            != ("specified" if expected_verification.strip() else "unspecified")
            or cycle.verification_attestation is not True
            or cycle.verification_basis_version != 1
            or cycle.verification_expectation_digest
            != verification_expectation_digest
            or cycle.verification_receipt_id != verification_receipt_id
            or cycle.verification_subject_basis_version
            != verification_subject_basis_version
            or cycle.subject_authority_snapshot_id
            != subject_authority_snapshot_id
            or cycle.subject_verification_criterion_id
            != subject_verification_criterion_id
            or cycle.verification_basis_kind != verification_basis_kind
            or cycle.verification_runner_observation_id
            != verification_runner_observation_id
            or cycle.evidence_basis_version != 1
            or cycle.completion_evidence_kind
            != str(task_projection.get("completion_evidence_kind", ""))
            or cycle.completion_evidence_revision
            != str(task_projection.get("completion_evidence_revision", ""))
            or cycle.completion_evidence_reason
            != str(task_projection.get("completion_evidence_reason", ""))
            or cycle.external_revision_approved
            != _completion_bool(
                task_projection.get("external_revision_approved")
            )
            or cycle.completion_commit_required
            != _completion_bool(
                task_projection.get("completion_commit_required")
            )
            or cycle.completion_commit_hash
            != str(task_projection.get("completion_commit_hash", ""))
            or cycle.review_target_kind
            != str(task_projection.get("review_target_kind", ""))
            or cycle.review_target_value
            != str(task_projection.get("review_target_value", ""))
            or cycle.review_target_base_revision
            != str(task_projection.get("review_target_base_revision", ""))
            or cycle.review_target_generation
            != _completion_int(task_projection.get("review_target_generation"))
            or cycle.gate_basis != expected_gate_basis
            or cycle.saved_cycle_ordinal
            != _next_completion_cycle_ordinal_locked(
                connection,
                project_id=project_id,
                task_id=task_id,
            )
        ):
            raise completion_history_inconsistent()
    persist_completion_evidence_bundle_locked(
        connection,
        bundle=completion_bundle,
        expected_cycle=cycle,
    )
    persisted_cycle = _persist_completion_cycle_locked(connection, cycle)
    _validate_projection_bundle_record(
        _prepared_projection_bundle_record_locked(
            connection,
            bundle=completion_bundle,
            expected_cycle=persisted_cycle,
        )
    )
    return persisted_cycle


def _completion_projection_signature(
    cycle: CompletionCycle,
) -> tuple[object, ...]:
    return (
        cycle.completed_at,
        cycle.contract_revision,
        cycle.review_tier,
        cycle.verification_expectation,
        cycle.completion_evidence_kind,
        cycle.completion_evidence_revision,
        cycle.completion_evidence_reason,
        cycle.external_revision_approved,
        cycle.completion_commit_required,
        cycle.completion_commit_hash,
        cycle.review_target_kind,
        cycle.review_target_value,
        cycle.review_target_base_revision,
        cycle.review_target_generation,
    )


def _match_current_done_completion_cycle_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    validate_structure: bool,
) -> tuple[str, CompletionCycle | None, bool, bool]:
    _require_completion_cycle_writer(connection)
    if validate_structure:
        version = current_schema_version(connection)
        if (
            version not in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 15, 16, 17, 18, 19, 20, 21, PRIVATE_SCHEMA22_VERSION}
            or missing_migration_versions(connection, version)
            or schema_objects_inconsistent_with_version(connection, version)
        ):
            raise completion_history_inconsistent()
        _validate_completion_history_structure(connection)
    current = _read_validated_current_task_row(
        connection,
        project_id=project_id,
        task_id=task_id,
    )
    if current is None:
        raise completion_history_inconsistent()
    task_projection = dict(current)
    coverage = str(
        task_projection.get("completion_history_coverage", "")
    )
    if coverage not in {"legacy_unknown", "complete"}:
        raise completion_history_inconsistent()

    latest = read_latest_completion_cycle(
        connection,
        project_id=project_id,
        task_id=task_id,
    )
    completed_at = task_projection.get("completed_at")
    projection = _legacy_completion_cycle_from_task_projection(
        task_projection,
        project_id=project_id,
        task_id=task_id,
        ordinal=(latest.saved_cycle_ordinal if latest is not None else 1),
        recorded_at=(
            latest.recorded_at
            if latest is not None
            else str(completed_at)
        ),
        completion_cycle_id=(
            latest.completion_cycle_id
            if latest is not None
            else "tg_completion_cycle_0000000000000000"
        ),
    )
    projection_matches = (
        latest is not None
        and _completion_projection_signature(projection)
        == _completion_projection_signature(latest)
    )
    if latest is not None and latest.verification_basis_version == 1:
        if (latest.verification_not_required_reason is not None and
            latest.verification_not_required_reason != task_projection.get("verification_not_required_reason")):
            projection_matches = False
        if not _completion_cycle_matches_exact_verification(
            latest,
            task_projection.get("verification"),
        ):
            projection_matches = False
    reopen_linked = False
    if latest is not None:
        completion_event_types = {"task_updated", "review_tier_changed"}
        completion_links = 0
        reopen_links = 0
        for row in connection.execute(
            """
            SELECT project_id, task_id, event_type
              FROM task_events
             WHERE completion_cycle_id = ?
            """,
            (latest.completion_cycle_id,),
        ).fetchall():
            event_type = str(row["event_type"])
            if (
                str(row["project_id"]) != project_id
                or str(row["task_id"]) != task_id
            ):
                raise completion_history_inconsistent()
            if event_type in completion_event_types:
                if latest.origin != "native_done":
                    raise completion_history_inconsistent()
                completion_links += 1
            elif event_type == "task_reopened":
                reopen_links += 1
            else:
                raise completion_history_inconsistent()
        if (
            completion_links > 1
            or reopen_links > 1
            or (
                latest.origin == "native_done"
                and completion_links != 1
            )
            or (
                latest.origin == "legacy_current_done"
                and completion_links != 0
            )
        ):
            raise completion_history_inconsistent()
        reopen_linked = reopen_links == 1
    return coverage, latest, projection_matches, reopen_linked


def match_current_done_completion_cycle_locked(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
) -> tuple[str, CompletionCycle | None, bool, bool]:
    """Compare the locked done projection with its latest saved cycle."""

    return _match_current_done_completion_cycle_locked(
        connection,
        project_id=project_id,
        task_id=task_id,
        validate_structure=True,
    )


def _selected_history_runner_generations(
    connection: sqlite3.Connection,
    *,
    cycles: tuple[CompletionCycle, ...],
) -> dict[tuple[str, str, int], dict[str, Any]]:
    """Validate only historical Runner generations that a returned cycle uses."""

    generations: dict[tuple[str, str, int], dict[str, Any]] = {}
    for cycle in cycles:
        if cycle.evidence_basis_version != 1:
            continue
        key = (
            cycle.project_id,
            cycle.task_id,
            cycle.review_target_generation,
        )
        resolution_rows = connection.execute(
            "SELECT gate_eligibility_version "
            "FROM verification_runner_resolutions "
            "WHERE project_id = ? AND task_id = ? AND target_generation = ? "
            "ORDER BY verification_runner_resolution_id LIMIT 2",
            key,
        ).fetchall()
        if len(resolution_rows) > 1:
            raise evidence_ledger_inconsistent()
        eligibility = None
        if resolution_rows:
            eligibility = resolution_rows[0]["gate_eligibility_version"]
            if type(eligibility) is not int or eligibility not in {0, 1}:
                raise evidence_ledger_inconsistent()
        basis_kind = cycle.verification_basis_kind
        runner_backed = basis_kind == "runner_observation" or (
            basis_kind == "caller_attestation" and eligibility == 1
        )
        # Preserved source19/v1 has no Runner tag. The subsequent Bundle
        # validator still checks its original source/version and full basis.
        if basis_kind in {None, "not_required"}:
            if eligibility == 1:
                raise evidence_ledger_inconsistent()
            continue
        if basis_kind not in {"caller_attestation", "runner_observation"}:
            raise evidence_ledger_inconsistent()
        if not runner_backed:
            continue
        _, selected = _validated_verification_runner_graph(
            connection,
            selected_generation=key,
            selected_history_cycle=cycle,
        )
        if set(selected) != {key}:
            raise evidence_ledger_inconsistent()
        existing = generations.get(key)
        if existing is not None and existing != selected[key]:
            raise evidence_ledger_inconsistent()
        generations[key] = selected[key]
    return generations


def apply_completion_cycle_history_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Add schema-v15 immutable completion history and current-done backfill."""

    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "completion-history migration requires no active transaction",
        )
    version = current_schema_version(connection)
    if version >= 15:
        connection.execute("BEGIN")
        try:
            if (
                version != 15
                or missing_migration_versions(connection, version)
                or required_schema_objects_missing(
                    connection,
                    schema_version=15,
                )
            ):
                raise StorageError(
                    "migration_required",
                    "completion-history migration is incomplete",
                )
            validate_completion_cycle_storage(connection)
            connection.commit()
        except StorageError as exc:
            connection.rollback()
            if exc.code == "completion_history_inconsistent":
                raise _unreadable_project_state() from exc
            raise
        except Exception:
            connection.rollback()
            raise
        return
    if (
        version != 14
        or missing_migration_versions(connection, 14)
        or schema_objects_inconsistent_with_version(connection, 14)
    ):
        raise StorageError(
            "migration_required",
            "completion-history migration requires complete schema version 14",
        )
    connection.execute("PRAGMA foreign_keys = ON")
    if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
        raise StorageError(
            "internal_error",
            "completion-history migration requires foreign key enforcement",
        )

    before = _migration_preservation_snapshot(connection)
    column_basis = {
        table_name: snapshot[0]
        for table_name, snapshot in before.items()
    }
    migration_time = utc_now()
    connection.execute("BEGIN IMMEDIATE")
    try:
        statements = completion_cycle_history_schema_statements()
        connection.execute(statements[0])
        if fail_stage == "after_columns":
            raise StorageError(
                "internal_error",
                "injected completion-history migration failure",
            )
        for statement in statements[1:5]:
            connection.execute(statement)
        if fail_stage == "after_cycle_schema":
            raise StorageError(
                "internal_error",
                "injected completion-history migration failure",
            )
        for statement in statements[5:7]:
            connection.execute(statement)
        if fail_stage == "after_event_link":
            raise StorageError(
                "internal_error",
                "injected completion-history migration failure",
            )
        for statement in statements[7:]:
            connection.execute(statement)
        if fail_stage == "after_schema":
            raise StorageError(
                "internal_error",
                "injected completion-history migration failure",
            )

        done_rows = connection.execute(
            """
            SELECT *
              FROM tasks
             WHERE status = 'done'
             ORDER BY task_id COLLATE BINARY ASC
            """
        ).fetchall()
        for row in done_rows:
            task = dict(row)
            completed_at = task.get("completed_at")
            if completed_at is None:
                raise completion_history_inconsistent()
            try:
                validate_utc_timestamp(
                    str(completed_at),
                    field="legacy completion time",
                )
            except StorageError as exc:
                raise completion_history_inconsistent() from exc
            insert_completion_cycle_locked(
                connection,
                project_id=str(task["project_id"]),
                task_id=str(task["task_id"]),
                recorded_at=migration_time,
            )
        if fail_stage == "after_backfill":
            raise StorageError(
                "internal_error",
                "injected completion-history migration failure",
            )

        task_count = int(
            connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        )
        unknown_count = int(
            connection.execute(
                """
                SELECT COUNT(*)
                  FROM tasks
                 WHERE completion_history_coverage = 'legacy_unknown'
                """
            ).fetchone()[0]
        )
        done_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM tasks WHERE status = 'done'"
            ).fetchone()[0]
        )
        cycle_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM task_completion_cycles"
            ).fetchone()[0]
        )
        invalid_cycle_count = int(
            connection.execute(
                """
                SELECT COUNT(*)
                  FROM task_completion_cycles AS cycle
                  JOIN tasks AS task
                    ON task.project_id = cycle.project_id
                   AND task.task_id = cycle.task_id
                 WHERE task.status != 'done'
                    OR cycle.saved_cycle_ordinal != 1
                    OR cycle.origin != 'legacy_current_done'
                    OR cycle.completeness != 'partial'
                """
            ).fetchone()[0]
        )
        linked_event_count = int(
            connection.execute(
                """
                SELECT COUNT(*)
                  FROM task_events
                 WHERE completion_cycle_id IS NOT NULL
                """
            ).fetchone()[0]
        )
        after = _migration_preservation_snapshot(
            connection,
            column_basis=column_basis,
        )
        if (
            task_count != unknown_count
            or done_count != cycle_count
            or invalid_cycle_count
            or linked_event_count
            or after != before
        ):
            raise completion_history_inconsistent()

        connection.execute(
            """
            INSERT INTO schema_migrations(version, name, applied_at)
            VALUES (15, 'completion_cycle_history', ?)
            """,
            (migration_time,),
        )
        validate_completion_cycle_storage(connection)
        quick_rows = [
            str(row[0])
            for row in connection.execute("PRAGMA quick_check").fetchall()
        ]
        if quick_rows != ["ok"]:
            raise completion_history_inconsistent()
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise completion_history_inconsistent()
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected completion-history migration failure",
            )
        connection.commit()
    except StorageError as exc:
        connection.rollback()
        if exc.code == "completion_history_inconsistent":
            raise _unreadable_project_state() from exc
        raise
    except sqlite3.IntegrityError as exc:
        connection.rollback()
        raise _unreadable_project_state() from exc
    except Exception:
        connection.rollback()
        raise


def apply_completion_cycle_capture_activation_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Atomically reconcile v15 current completions and record marker 16."""

    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "completion-capture activation requires no active transaction",
        )
    version = current_schema_version(connection)
    if version >= 16:
        connection.execute("BEGIN")
        try:
            if (
                version not in {16, 17, 18, 19}
                or missing_migration_versions(connection, version)
                or required_schema_objects_missing(
                    connection,
                    schema_version=version,
                )
            ):
                raise StorageError(
                    "migration_required",
                    "completion-capture activation is incomplete",
                )
            validate_completion_cycle_storage(connection)
            quick_rows = [
                str(row[0])
                for row in connection.execute("PRAGMA quick_check").fetchall()
            ]
            if quick_rows != ["ok"]:
                raise completion_history_inconsistent()
            connection.commit()
        except StorageError as exc:
            connection.rollback()
            if exc.code == "completion_history_inconsistent":
                raise _unreadable_project_state() from exc
            raise
        except Exception:
            connection.rollback()
            raise
        return
    if (
        version != 15
        or missing_migration_versions(connection, 15)
        or schema_objects_inconsistent_with_version(connection, 15)
    ):
        raise StorageError(
            "migration_required",
            "completion-capture activation requires complete schema version 15",
        )
    connection.execute("PRAGMA foreign_keys = ON")
    if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
        raise StorageError(
            "internal_error",
            "completion-capture activation requires foreign key enforcement",
        )

    activation_time = utc_now()
    connection.execute("BEGIN IMMEDIATE")
    try:
        validate_completion_cycle_storage(connection)
        nonlegacy_count = int(
            connection.execute(
                """
                SELECT COUNT(*)
                  FROM tasks
                 WHERE completion_history_coverage != 'legacy_unknown'
                """
            ).fetchone()[0]
        )
        if nonlegacy_count:
            raise completion_history_inconsistent()

        before = _migration_preservation_snapshot(connection)
        cycle_count_before = int(
            connection.execute(
                "SELECT COUNT(*) FROM task_completion_cycles"
            ).fetchone()[0]
        )
        inserted_count = 0
        done_rows = connection.execute(
            """
            SELECT project_id, task_id
              FROM tasks
             WHERE status = 'done'
             ORDER BY task_id COLLATE BINARY ASC
            """
        ).fetchall()
        for row in done_rows:
            project_id = str(row["project_id"])
            task_id = str(row["task_id"])
            (
                coverage,
                latest,
                projection_matches,
                reopen_linked,
            ) = _match_current_done_completion_cycle_locked(
                connection,
                project_id=project_id,
                task_id=task_id,
                validate_structure=False,
            )
            if coverage != "legacy_unknown":
                raise completion_history_inconsistent()
            if (
                latest is None
                or not projection_matches
                or reopen_linked
            ):
                insert_completion_cycle_locked(
                    connection,
                    project_id=project_id,
                    task_id=task_id,
                    recorded_at=activation_time,
                )
                inserted_count += 1
                if fail_stage == "after_first_reconciliation":
                    raise StorageError(
                        "internal_error",
                        "injected completion-capture activation failure",
                    )
        if fail_stage == "after_reconciliation":
            raise StorageError(
                "internal_error",
                "injected completion-capture activation failure",
            )

        after = _migration_preservation_snapshot(connection)
        cycle_count_after = int(
            connection.execute(
                "SELECT COUNT(*) FROM task_completion_cycles"
            ).fetchone()[0]
        )
        if (
            after != before
            or cycle_count_after - cycle_count_before != inserted_count
        ):
            raise completion_history_inconsistent()

        connection.execute(
            """
            INSERT INTO schema_migrations(version, name, applied_at)
            VALUES (16, 'completion_cycle_capture_activation', ?)
            """,
            (activation_time,),
        )
        if fail_stage == "after_marker":
            raise StorageError(
                "internal_error",
                "injected completion-capture activation failure",
            )
        validate_completion_cycle_storage(connection)
        quick_rows = [
            str(row[0])
            for row in connection.execute("PRAGMA quick_check").fetchall()
        ]
        if quick_rows != ["ok"]:
            raise completion_history_inconsistent()
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise completion_history_inconsistent()
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected completion-capture activation failure",
            )
        connection.commit()
    except StorageError as exc:
        connection.rollback()
        if exc.code == "completion_history_inconsistent":
            raise _unreadable_project_state() from exc
        raise
    except sqlite3.IntegrityError as exc:
        connection.rollback()
        raise _unreadable_project_state() from exc
    except Exception:
        connection.rollback()
        raise


def _completion_cycle_projection_snapshot(
    connection: sqlite3.Connection,
    *,
    columns: tuple[str, ...] | None = None,
) -> tuple[tuple[str, ...], int, str]:
    selected_columns = columns or tuple(
        str(row["name"])
        for row in connection.execute(
            "PRAGMA table_info(task_completion_cycles)"
        ).fetchall()
    )
    if not selected_columns:
        raise completion_history_inconsistent()
    projection = ", ".join(
        _quoted_identifier(column) for column in selected_columns
    )
    rows = [
        list(row)
        for row in connection.execute(
            f"SELECT {projection} FROM task_completion_cycles ORDER BY rowid"
        ).fetchall()
    ]
    payload = json.dumps(
        rows,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return (
        selected_columns,
        len(rows),
        hashlib.sha256(payload).hexdigest(),
    )


def apply_verification_receipts_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Atomically add schema-v17 immutable Verification Receipts."""

    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "verification-Receipt migration requires no active transaction",
        )
    version = current_schema_version(connection)
    if version >= 17:
        connection.execute("BEGIN")
        try:
            if (
                version != 17
                or missing_migration_versions(connection, version)
                or required_schema_objects_missing(
                    connection,
                    schema_version=17,
                )
            ):
                raise StorageError(
                    "migration_required",
                    "verification-Receipt migration is incomplete",
                )
            validate_completion_cycle_storage(connection)
            quick_rows = [
                str(row[0])
                for row in connection.execute("PRAGMA quick_check").fetchall()
            ]
            if quick_rows != ["ok"]:
                raise invalid_verification_evidence()
            connection.commit()
        except StorageError as exc:
            connection.rollback()
            if exc.code in {
                "completion_history_inconsistent",
                "invalid_verification_evidence",
            }:
                raise _unreadable_project_state() from exc
            raise
        except Exception:
            connection.rollback()
            raise
        return
    if (
        version != 16
        or missing_migration_versions(connection, 16)
        or schema_objects_inconsistent_with_version(connection, 16)
    ):
        raise StorageError(
            "migration_required",
            "verification-Receipt migration requires complete schema version 16",
        )
    connection.execute("PRAGMA foreign_keys = ON")
    if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
        raise StorageError(
            "internal_error",
            "verification-Receipt migration requires foreign key enforcement",
        )

    before = _migration_preservation_snapshot(connection)
    column_basis = {
        table_name: snapshot[0]
        for table_name, snapshot in before.items()
    }
    cycle_before = _completion_cycle_projection_snapshot(connection)
    migration_time = utc_now()
    connection.execute("BEGIN IMMEDIATE")
    try:
        statements = verification_receipt_schema_statements()
        for statement in statements[:4]:
            connection.execute(statement)
        if fail_stage == "after_receipt_schema":
            raise StorageError(
                "internal_error",
                "injected verification-Receipt migration failure",
            )
        for statement in statements[4:7]:
            connection.execute(statement)
        if fail_stage == "after_cycle_columns":
            raise StorageError(
                "internal_error",
                "injected verification-Receipt migration failure",
            )
        for statement in statements[7:]:
            connection.execute(statement)
        if fail_stage == "after_triggers":
            raise StorageError(
                "internal_error",
                "injected verification-Receipt migration failure",
            )

        receipt_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM verification_receipts"
            ).fetchone()[0]
        )
        nonlegacy_cycle_count = int(
            connection.execute(
                """
                SELECT COUNT(*)
                  FROM task_completion_cycles
                 WHERE verification_basis_version != 0
                    OR verification_expectation_digest IS NOT NULL
                    OR verification_receipt_id IS NOT NULL
                """
            ).fetchone()[0]
        )
        after = _migration_preservation_snapshot(
            connection,
            column_basis=column_basis,
        )
        cycle_after = _completion_cycle_projection_snapshot(
            connection,
            columns=cycle_before[0],
        )
        if (
            receipt_count
            or nonlegacy_cycle_count
            or after != before
            or cycle_after != cycle_before
        ):
            raise invalid_verification_evidence()

        connection.execute(
            """
            INSERT INTO schema_migrations(version, name, applied_at)
            VALUES (17, 'verification_receipts', ?)
            """,
            (migration_time,),
        )
        if fail_stage == "after_marker":
            raise StorageError(
                "internal_error",
                "injected verification-Receipt migration failure",
            )
        validate_completion_cycle_storage(connection)
        quick_rows = [
            str(row[0])
            for row in connection.execute("PRAGMA quick_check").fetchall()
        ]
        if quick_rows != ["ok"]:
            raise invalid_verification_evidence()
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise invalid_verification_evidence()
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected verification-Receipt migration failure",
            )
        connection.commit()
    except StorageError as exc:
        connection.rollback()
        if exc.code in {
            "completion_history_inconsistent",
            "invalid_verification_evidence",
        }:
            raise _unreadable_project_state() from exc
        raise
    except sqlite3.IntegrityError as exc:
        connection.rollback()
        raise _unreadable_project_state() from exc
    except Exception:
        connection.rollback()
        raise


def _sqlite_projection_value_token(value: object) -> tuple[str, str]:
    if value is None:
        return ("null", "")
    if type(value) is int:
        return ("integer", str(value))
    if type(value) is float:
        return ("real", value.hex())
    if type(value) is str:
        return ("text", value)
    if type(value) is bytes:
        return ("blob", value.hex())
    raise evidence_ledger_inconsistent()


def _selected_table_projection_snapshot(
    connection: sqlite3.Connection,
    tables: tuple[str, ...],
    *,
    column_basis: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, tuple[tuple[str, ...], int, str]]:
    result: dict[str, tuple[tuple[str, ...], int, str]] = {}
    for table_name in tables:
        columns = (
            column_basis[table_name]
            if column_basis is not None
            else tuple(
                str(row["name"])
                for row in connection.execute(
                    f"PRAGMA table_info({_quoted_identifier(table_name)})"
                ).fetchall()
            )
        )
        if not columns:
            raise evidence_ledger_inconsistent()
        projection = ", ".join(_quoted_identifier(name) for name in columns)
        rows = sorted(
            tuple(_sqlite_projection_value_token(value) for value in row)
            for row in connection.execute(
                f"SELECT {projection} FROM {_quoted_identifier(table_name)}"
            ).fetchall()
        )
        payload = json.dumps(
            rows,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        result[table_name] = (
            columns,
            len(rows),
            hashlib.sha256(payload).hexdigest(),
        )
    return result


def apply_evidence_ledger_capture_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Atomically add schema-v18 capture storage and current legacy snapshots."""

    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "evidence-ledger migration requires no active transaction",
        )
    version = current_schema_version(connection)
    if version >= 18:
        connection.execute("BEGIN")
        try:
            if version not in {18, 19} or missing_migration_versions(
                connection,
                18,
            ):
                raise StorageError(
                    "migration_required",
                    "evidence-ledger migration is incomplete",
                )
            validate_evidence_ledger_storage(connection)
            validate_completion_cycle_storage(connection)
            if [
                str(row[0])
                for row in connection.execute("PRAGMA quick_check").fetchall()
            ] != ["ok"]:
                raise evidence_ledger_inconsistent()
            connection.commit()
        except StorageError as exc:
            connection.rollback()
            if exc.code in {
                "evidence_ledger_inconsistent",
                "completion_history_inconsistent",
                "invalid_verification_evidence",
            }:
                raise _unreadable_project_state() from exc
            raise
        except Exception:
            connection.rollback()
            raise
        return
    if (
        version != 17
        or missing_migration_versions(connection, 17)
        or schema_objects_inconsistent_with_version(connection, 17)
    ):
        raise StorageError(
            "migration_required",
            "evidence-ledger migration requires complete schema version 17",
        )

    from task_governance_tool.tasks import TaskRepositoryError
    from task_governance_tool.stored_task_validation import validate_stored_task_rows

    connection.execute("BEGIN IMMEDIATE")
    try:
        task_rows = connection.execute(
            "SELECT * FROM tasks ORDER BY task_id"
        ).fetchall()
        task_validation = validate_stored_task_rows(
            task_rows,
            connection=connection,
            source_schema_version=17,
            expected_project_id=(
                str(task_rows[0]["project_id"])
                if task_rows
                else "__empty_project__"
            ),
        )
        expected_contracts: set[tuple[str, str, int]] = set()
        selected_contract_rows: list[sqlite3.Row] = []
        for task_row in task_rows:
            project_id = task_row["project_id"]
            task_id = task_row["task_id"]
            revision = task_row["current_contract_revision"]
            if (
                type(project_id) is not str
                or not project_id
                or type(task_id) is not str
                or not task_id
                or type(revision) is not int
            ):
                raise _unreadable_project_state()
            if revision > 0:
                expected_contracts.add((project_id, task_id, revision))
                contract_row = task_validation.current_contract_rows.get(task_id)
                if contract_row is None:
                    raise _unreadable_project_state()
                selected_contract_rows.append(contract_row)
        _validated_contract_revision_rows(
            selected_contract_rows,
            expected_keys=expected_contracts,
        )
        validate_completion_cycle_storage(connection)
        preserved_tables = (
            *_MIGRATION_PRESERVATION_TABLES,
            "task_completion_cycles",
            "verification_receipts",
        )
        before = _selected_table_projection_snapshot(
            connection,
            preserved_tables,
        )
        old_columns = {name: value[0] for name, value in before.items()}
        migration_time = utc_now()
    except TaskRepositoryError as exc:
        connection.rollback()
        raise _unreadable_project_state() from exc
    except StorageError as exc:
        connection.rollback()
        if exc.code in {
            "evidence_ledger_inconsistent",
            "completion_history_inconsistent",
            "invalid_verification_evidence",
        }:
            raise _unreadable_project_state() from exc
        raise
    except sqlite3.IntegrityError as exc:
        connection.rollback()
        raise _unreadable_project_state() from exc
    except Exception:
        connection.rollback()
        raise

    try:
        statements = evidence_ledger_capture_schema_statements()
        for statement in statements[:8]:
            connection.execute(statement)
        if fail_stage == "after_tables":
            raise StorageError("internal_error", "injected evidence-ledger migration failure")
        for statement in statements[8:23]:
            connection.execute(statement)
        if fail_stage == "after_columns":
            raise StorageError("internal_error", "injected evidence-ledger migration failure")
        for statement in statements[23:]:
            connection.execute(statement)
        if fail_stage == "after_objects":
            raise StorageError("internal_error", "injected evidence-ledger migration failure")

        for row in connection.execute(
            "SELECT project_id, task_id FROM tasks ORDER BY task_id"
        ).fetchall():
            capture_or_reuse_current_authority_snapshot_locked(
                connection,
                project_id=str(row["project_id"]),
                task_id=str(row["task_id"]),
                producer_class="legacy_migration",
                created_at=migration_time,
            )
        if fail_stage == "after_snapshots":
            raise StorageError("internal_error", "injected evidence-ledger migration failure")

        after = _selected_table_projection_snapshot(
            connection,
            preserved_tables,
            column_basis=old_columns,
        )
        if after != before:
            raise evidence_ledger_inconsistent()
        invented_count = sum(
            int(connection.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()[0])
            for table_name in (
                "review_receipt_provenance",
                "review_receipt_provenance_codes",
                "artifact_manifests",
                "artifact_manifest_entries",
                "evidence_references",
            )
        )
        nonlegacy_review = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM review_receipts
                 WHERE review_provenance_basis_version != 0
                    OR review_provenance_id IS NOT NULL
                """
            ).fetchone()[0]
        )
        nonlegacy_subject = sum(
            int(connection.execute(
                f"""
                SELECT COUNT(*) FROM {table_name}
                 WHERE verification_subject_basis_version != 0
                    OR subject_authority_snapshot_id IS NOT NULL
                    OR subject_verification_criterion_id IS NOT NULL
                """
            ).fetchone()[0])
            for table_name in ("verification_receipts", "task_completion_cycles")
        )
        capture_bindings = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM tasks
                 WHERE review_target_capture_version != 0
                    OR review_target_authority_snapshot_id IS NOT NULL
                    OR review_target_acceptance_criterion_id IS NOT NULL
                    OR review_target_verification_criterion_id IS NOT NULL
                    OR review_target_artifact_manifest_id IS NOT NULL
                """
            ).fetchone()[0]
        )
        if invented_count or nonlegacy_review or nonlegacy_subject or capture_bindings:
            raise evidence_ledger_inconsistent()

        connection.execute(
            """
            INSERT INTO schema_migrations(version, name, applied_at)
            VALUES (18, 'evidence_ledger_capture', ?)
            """,
            (migration_time,),
        )
        if fail_stage == "after_marker":
            raise StorageError("internal_error", "injected evidence-ledger migration failure")
        validate_evidence_ledger_storage(connection)
        validate_completion_cycle_storage(connection)
        if [
            str(row[0])
            for row in connection.execute("PRAGMA quick_check").fetchall()
        ] != ["ok"]:
            raise evidence_ledger_inconsistent()
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise evidence_ledger_inconsistent()
        if fail_stage == "before_commit":
            raise StorageError("internal_error", "injected evidence-ledger migration failure")
        connection.commit()
    except StorageError as exc:
        connection.rollback()
        if exc.code in {
            "evidence_ledger_inconsistent",
            "completion_history_inconsistent",
            "invalid_verification_evidence",
        }:
            raise _unreadable_project_state() from exc
        raise
    except sqlite3.IntegrityError as exc:
        connection.rollback()
        raise _unreadable_project_state() from exc
    except Exception:
        connection.rollback()
        raise


def apply_completion_evidence_bundle_migration(
    connection: sqlite3.Connection,
    *,
    fail_stage: str | None = None,
) -> None:
    """Atomically add schema-v19 Bundle storage without inventing history."""

    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "completion Bundle migration requires no active transaction",
        )
    version = current_schema_version(connection)
    if version >= 19:
        connection.execute("BEGIN")
        try:
            if version != 19 or missing_migration_versions(connection, 19):
                raise StorageError(
                    "migration_required",
                    "completion Bundle migration is incomplete",
                )
            validate_evidence_ledger_storage(connection)
            validate_completion_cycle_storage(connection)
            if [
                str(row[0])
                for row in connection.execute("PRAGMA quick_check").fetchall()
            ] != ["ok"]:
                raise evidence_ledger_inconsistent()
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise evidence_ledger_inconsistent()
            connection.commit()
        except StorageError as exc:
            connection.rollback()
            if exc.code in {
                "evidence_ledger_inconsistent",
                "completion_history_inconsistent",
                "invalid_verification_evidence",
            }:
                raise _unreadable_project_state() from exc
            raise
        except sqlite3.Error as exc:
            connection.rollback()
            raise _unreadable_project_state() from exc
        except Exception:
            connection.rollback()
            raise
        return
    if (
        version != 18
        or missing_migration_versions(connection, 18)
        or schema_objects_inconsistent_with_version(connection, 18)
    ):
        raise StorageError(
            "migration_required",
            "completion Bundle migration requires complete schema version 18",
        )

    connection.execute("BEGIN IMMEDIATE")
    try:
        validate_evidence_ledger_storage(connection)
        validate_completion_cycle_storage(connection)
        preserved_tables = tuple(
            table_name
            for table_name, introduced_version in (
                _SCHEMA_TABLE_INTRODUCED_VERSION.items()
            )
            if table_name != "schema_migrations" and introduced_version <= 18
        )
        before = _selected_table_projection_snapshot(
            connection,
            preserved_tables,
        )
        old_columns = {name: value[0] for name, value in before.items()}
        project_rows = connection.execute(
            "SELECT project_id FROM project_meta ORDER BY project_id"
        ).fetchall()
        initial_generations: dict[str, int] = {}
        for project_row in project_rows:
            project_id = project_row["project_id"]
            if type(project_id) is not str or not project_id:
                raise evidence_ledger_inconsistent()
            count_row = connection.execute(
                """
                SELECT COUNT(*) AS cycle_count
                  FROM task_completion_cycles
                 WHERE project_id = ?
                """,
                (project_id,),
            ).fetchone()
            cycle_count = None if count_row is None else count_row["cycle_count"]
            if type(cycle_count) is not int or not 0 <= cycle_count <= SQLITE_INT64_MAX:
                raise evidence_ledger_inconsistent()
            initial_generations[project_id] = cycle_count
        migration_time = utc_now()

        statements = completion_evidence_bundle_schema_statements()
        for statement in statements[:5]:
            connection.execute(statement)
        if fail_stage == "after_tables":
            raise StorageError(
                "internal_error",
                "injected completion Bundle migration failure",
            )
        for statement in statements[5:7]:
            connection.execute(statement)
        if fail_stage == "after_columns":
            raise StorageError(
                "internal_error",
                "injected completion Bundle migration failure",
            )
        for statement in statements[7:]:
            connection.execute(statement)
        if fail_stage == "after_objects":
            raise StorageError(
                "internal_error",
                "injected completion Bundle migration failure",
            )

        for project_id, source_generation in initial_generations.items():
            connection.execute(
                """
                INSERT INTO evidence_projection_state(
                  project_id, source_generation, published_generation,
                  index_digest, last_success_at, last_outcome_code,
                  last_outcome_at
                ) VALUES (?, ?, NULL, NULL, NULL, NULL, NULL)
                """,
                (project_id, source_generation),
            )
        if fail_stage == "after_state":
            raise StorageError(
                "internal_error",
                "injected completion Bundle migration failure",
            )

        after = _selected_table_projection_snapshot(
            connection,
            preserved_tables,
            column_basis=old_columns,
        )
        if after != before:
            raise evidence_ledger_inconsistent()
        invented_count = sum(
            int(
                connection.execute(
                    f"SELECT COUNT(*) FROM {_quoted_identifier(table_name)}"
                ).fetchone()[0]
            )
            for table_name in (
                "criterion_evidence_links",
                "completion_evidence_bundles",
                "completion_bundle_members",
                "completion_bundle_finding_snapshots",
            )
        )
        nonlegacy_cycles = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM task_completion_cycles
                 WHERE evidence_basis_version != 0
                    OR completion_evidence_bundle_id IS NOT NULL
                """
            ).fetchone()[0]
        )
        if invented_count or nonlegacy_cycles:
            raise evidence_ledger_inconsistent()

        connection.execute(
            """
            INSERT INTO schema_migrations(version, name, applied_at)
            VALUES (19, 'completion_evidence_bundles', ?)
            """,
            (migration_time,),
        )
        if fail_stage == "after_marker":
            raise StorageError(
                "internal_error",
                "injected completion Bundle migration failure",
            )
        validate_evidence_ledger_storage(connection)
        validate_completion_cycle_storage(connection)
        if [
            str(row[0])
            for row in connection.execute("PRAGMA quick_check").fetchall()
        ] != ["ok"]:
            raise evidence_ledger_inconsistent()
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise evidence_ledger_inconsistent()
        if fail_stage == "before_commit":
            raise StorageError(
                "internal_error",
                "injected completion Bundle migration failure",
            )
        connection.commit()
    except StorageError as exc:
        connection.rollback()
        if exc.code in {
            "evidence_ledger_inconsistent",
            "completion_history_inconsistent",
            "invalid_verification_evidence",
        }:
            raise _unreadable_project_state() from exc
        raise
    except sqlite3.Error as exc:
        connection.rollback()
        raise _unreadable_project_state() from exc
    except Exception:
        connection.rollback()
        raise


def _apply_post22_migrations(connection: sqlite3.Connection) -> list[int]:
    """The current ordered tail; no command other than setup calls migrations."""
    applied: list[int] = []
    if SCHEMA_VERSION >= 23 and current_schema_version(connection) <= 23:
        from task_governance_tool.schema_verification_declaration import migrate
        if migrate(connection):
            applied.append(23)
    if SCHEMA_VERSION >= 24 and current_schema_version(connection) <= 24:
        from task_governance_tool.schema_task_ownership import migrate
        if migrate(connection):
            applied.append(24)
    if SCHEMA_VERSION >= 25 and current_schema_version(connection) <= 25:
        from task_governance_tool.schema_review_sessions import migrate
        if migrate(connection):
            applied.append(25)
    if SCHEMA_VERSION >= 26 and current_schema_version(connection) <= 26:
        from task_governance_tool.schema_session_slot import migrate
        if migrate(connection):
            applied.append(26)
    if SCHEMA_VERSION >= 27 and current_schema_version(connection) <= 27:
        from task_governance_tool.schema_session_slot_reacquisition import migrate
        if migrate(connection):
            applied.append(27)
    if SCHEMA_VERSION >= 28 and current_schema_version(connection) <= 28:
        from task_governance_tool.schema_task_event_notes import migrate
        if migrate(connection):
            applied.append(28)
    if SCHEMA_VERSION >= 29 and current_schema_version(connection) <= 29:
        from task_governance_tool.schema_review_continuation import migrate
        if migrate(connection):
            applied.append(29)
    if SCHEMA_VERSION >= 30 and current_schema_version(connection) <= 30:
        from task_governance_tool.schema_review_answers import migrate
        if migrate(connection):
            applied.append(30)
    if SCHEMA_VERSION >= 31 and current_schema_version(connection) <= 31:
        from task_governance_tool.schema_criterion_link_collector import migrate
        if migrate(connection):
            applied.append(31)
    if SCHEMA_VERSION >= 32 and current_schema_version(connection) <= 32:
        from task_governance_tool.schema_session_slot_index import migrate
        if migrate(connection):
            applied.append(32)
    if SCHEMA_VERSION >= 33 and current_schema_version(connection) <= 33:
        from task_governance_tool.schema_own_review_indexes import migrate
        if migrate(connection):
            applied.append(33)
    if SCHEMA_VERSION >= 34 and current_schema_version(connection) <= 34:
        from task_governance_tool.schema_viewer_projection import migrate
        if migrate(connection):
            applied.append(34)
    if SCHEMA_VERSION >= 35 and current_schema_version(connection) <= 35:
        from task_governance_tool.schema_runner_lookup_indexes import migrate
        if migrate(connection):
            applied.append(35)
    if SCHEMA_VERSION >= 36 and current_schema_version(connection) <= 36:
        from task_governance_tool.schema_viewer_finding_index import migrate
        if migrate(connection):
            applied.append(36)
    if SCHEMA_VERSION >= 37 and current_schema_version(connection) <= 37:
        from task_governance_tool.schema_evidence_reference_index import migrate
        if migrate(connection):
            applied.append(37)
    if SCHEMA_VERSION >= 38 and current_schema_version(connection) <= 38:
        from task_governance_tool.schema_integrated_subject import migrate
        if migrate(connection):
            applied.append(38)
    if SCHEMA_VERSION >= 39 and current_schema_version(connection) <= 39:
        from task_governance_tool.schema_verification_procedures import migrate
        if migrate(connection):
            applied.append(39)
    if SCHEMA_VERSION >= 40:
        from task_governance_tool.schema_collection_task_indexes import migrate
        if migrate(connection):
            applied.append(40)
    return applied


def apply_migrations(
    connection: sqlite3.Connection,
    *,
    setup_backup: MigrationBackupMetadata | None = None,
    managed_backups: tuple[MigrationBackupMetadata, ...] = (),
) -> tuple[list[int], list[dict[str, str]]]:
    version = current_schema_version(connection)
    if version > SCHEMA_VERSION:
        raise StorageError(
            "migration_required",
            f"database schema version {version} is newer than supported version {SCHEMA_VERSION}",
        )
    if version > 0 and missing_migration_versions(connection, version):
        raise StorageError(
            "migration_required",
            (
                "database migration history is incomplete; restore a valid "
                "database backup or inspect the migration history"
            ),
        )
    if version > 0 and schema_objects_inconsistent_with_version(
        connection,
        version,
    ):
        raise StorageError(
            "migration_required",
            "database schema is inconsistent with its declared version",
        )
    if version in {22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40} and SCHEMA_VERSION >= 23:
        return _apply_post22_migrations(connection), []
    if version == PRIVATE_SCHEMA22_VERSION:
        _migrate_schema22_connection(connection)
        return [], []
    if version == PRIVATE_SCHEMA21_VERSION:
        if SCHEMA_VERSION >= PRIVATE_SCHEMA22_VERSION:
            migrated = _migrate_schema22_connection(connection)
            applied = [PRIVATE_SCHEMA22_VERSION] if migrated else []
            applied.extend(_apply_post22_migrations(connection))
            return applied, []
        _migrate_schema21_connection(connection)
        return [], []
    if version == PRIVATE_SCHEMA20_VERSION:
        if SCHEMA_VERSION >= PRIVATE_SCHEMA21_VERSION:
            applied = []
            if _migrate_schema21_connection(connection):
                applied.append(PRIVATE_SCHEMA21_VERSION)
            if SCHEMA_VERSION >= PRIVATE_SCHEMA22_VERSION:
                if _migrate_schema22_connection(connection):
                    applied.append(PRIVATE_SCHEMA22_VERSION)
            applied.extend(_apply_post22_migrations(connection))
            return applied, []
        _migrate_schema20_connection(
            connection,
            allow_native_bundle_v2_reentry=True,
        )
        return [], []

    applied: list[int] = []
    warnings: list[dict[str, str]] = []
    if version < 1:
        apply_initial_schema_migration(connection)
        applied.append(1)
        version = 1
    if version < 2:
        apply_completion_commit_migration(connection)
        applied.append(2)
        version = 2
    if version < 3:
        if connection.in_transaction:
            connection.commit()
        apply_paused_state_migration(connection)
        applied.append(3)
        version = 3
    if version < 4:
        inconsistent_count = apply_completion_evidence_migration(connection)
        applied.append(4)
        if inconsistent_count:
            warnings.append(
                {
                    "code": "legacy_completion_evidence_preserved",
                    "message": (
                        f"preserved {inconsistent_count} inconsistent legacy completion "
                        "record(s) as legacy_unverified"
                    ),
                }
            )
        version = 4
    if version < 5:
        apply_review_evidence_migration(connection)
        applied.append(5)
        version = 5
    if version < 6:
        apply_git_snapshot_schema_migration(connection)
        applied.append(6)
        version = 6
    if version < 7:
        apply_handoff_outbox_migration(connection)
        applied.append(7)
        version = 7
    if version < 8:
        apply_task_contract_migration(connection)
        applied.append(8)
        version = 8
    if version < 9:
        apply_effort_advisory_migration(connection)
        applied.append(9)
        version = 9
    if version < 10:
        apply_project_maintenance_migration(
            connection,
            setup_backup=setup_backup,
        )
        applied.append(10)
        version = 10
    if version < 11:
        apply_managed_backup_generations_migration(
            connection,
            managed_backups=managed_backups,
        )
        applied.append(11)
        version = 11
    if version < 12:
        apply_task_checkpoints_migration(connection)
        applied.append(12)
        version = 12
    if version < 13:
        apply_viewer_maintenance_migration(connection)
        applied.append(13)
        version = 13
    if version < 14:
        apply_project_identity_bindings_migration(connection)
        applied.append(14)
        version = 14
    if version < 15:
        apply_completion_cycle_history_migration(connection)
        applied.append(15)
        version = 15
    if version < 16:
        apply_completion_cycle_capture_activation_migration(connection)
        applied.append(16)
        version = 16
    else:
        apply_completion_cycle_capture_activation_migration(connection)
    if version < 17:
        apply_verification_receipts_migration(connection)
        applied.append(17)
        version = 17
    elif version == 17:
        apply_verification_receipts_migration(connection)
    if version < 18:
        apply_evidence_ledger_capture_migration(connection)
        applied.append(18)
        version = 18
    else:
        apply_evidence_ledger_capture_migration(connection)
    if connection.in_transaction:
        connection.commit()
    if version < 19:
        apply_completion_evidence_bundle_migration(connection)
        applied.append(19)
        version = 19
    elif version == 19:
        apply_completion_evidence_bundle_migration(connection)
    if connection.in_transaction:
        connection.commit()
    if version < PRIVATE_SCHEMA20_VERSION:
        if _migrate_schema20_connection(connection):
            applied.append(PRIVATE_SCHEMA20_VERSION)
        version = PRIVATE_SCHEMA20_VERSION
    if SCHEMA_VERSION >= PRIVATE_SCHEMA21_VERSION and version < PRIVATE_SCHEMA21_VERSION:
        if _migrate_schema21_connection(connection):
            applied.append(PRIVATE_SCHEMA21_VERSION)
        version = PRIVATE_SCHEMA21_VERSION
    if SCHEMA_VERSION >= PRIVATE_SCHEMA22_VERSION and version < PRIVATE_SCHEMA22_VERSION:
        if _migrate_schema22_connection(connection):
            applied.append(PRIVATE_SCHEMA22_VERSION)
    applied.extend(_apply_post22_migrations(connection))
    return applied, warnings


def ensure_project_meta(
    connection: sqlite3.Connection,
    project: ProjectIdentity,
    *,
    identity_scheme: str = "legacy_path_v1",
    binding_reason: str = "legacy_migration",
    timestamp: str | None = None,
    fail_stage: str | None = None,
) -> None:
    now = validate_utc_timestamp(
        timestamp or utc_now(),
        field="project binding time",
    )
    display_name = validate_project_display_name(
        sanitize_project_display_name(project.display_name)
    )
    validate_lower_hex_64(project.canonical_path_hash, field="canonical path hash")
    validate_identity_project_id(project.project_id, identity_scheme)
    expected_reason = (
        "legacy_migration" if identity_scheme == "legacy_path_v1" else "fresh_setup"
    )
    if binding_reason != expected_reason:
        raise StorageError("internal_error", "initial project binding reason is invalid")

    version = current_schema_version(connection)
    rows = connection.execute(
        "SELECT project_id FROM project_meta ORDER BY project_id"
    ).fetchall()
    if version < 14:
        if identity_scheme != "legacy_path_v1":
            raise StorageError(
                "internal_error",
                "UUID project identity requires schema version 14",
            )
        if rows:
            existing_project_id = str(rows[0]["project_id"])
            if len(rows) != 1:
                raise _unreadable_project_state()
            try:
                validate_identity_project_id(
                    existing_project_id,
                    "legacy_path_v1",
                )
            except StorageError as exc:
                raise _unreadable_project_state() from exc
            if existing_project_id != project.project_id:
                raise StorageError(
                    "project_mismatch",
                    "task database belongs to a different project",
                )
            connection.execute(
                """
                UPDATE project_meta
                   SET canonical_path_hash = ?, display_name = ?, updated_at = ?
                 WHERE project_id = ?
                """,
                (
                    project.canonical_path_hash,
                    display_name,
                    now,
                    project.project_id,
                ),
            )
            return
        connection.execute(
            """
            INSERT INTO project_meta(
              project_id, canonical_path_hash, display_name, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                project.project_id,
                project.canonical_path_hash,
                display_name,
                now,
                now,
            ),
        )
        return

    if rows:
        binding = read_project_binding_state(connection)
        if binding.project_id != project.project_id:
            raise StorageError(
                "project_mismatch",
                "task database belongs to a different project",
            )
        if (
            binding.identity_scheme != identity_scheme
            or binding.canonical_path_hash != project.canonical_path_hash
        ):
            raise _unreadable_project_state()
        return

    connection.execute(
        """
        INSERT INTO project_meta(
          project_id, canonical_path_hash, display_name, created_at, updated_at,
          identity_scheme, binding_generation, binding_reason,
          binding_updated_at, legacy_cleanup_pending,
          legacy_cleanup_inventory, legacy_cleanup_fingerprint
        ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, 0, NULL, NULL)
        """,
        (
            project.project_id,
            project.canonical_path_hash,
            display_name,
            now,
            now,
            identity_scheme,
            binding_reason,
            now,
        ),
    )
    if fail_stage == "after_project_row":
        raise StorageError(
            "internal_error",
            "injected project metadata initialization failure",
        )
    connection.execute(
        """
        INSERT INTO project_path_binding_history(
          project_id, binding_generation, previous_path_hash,
          canonical_path_hash, display_name, reason,
          confirmation_token_digest, bound_at
        ) VALUES (?, 1, NULL, ?, ?, ?, NULL, ?)
        """,
        (
            project.project_id,
            project.canonical_path_hash,
            display_name,
            binding_reason,
            now,
        ),
    )
    if fail_stage == "after_history_row":
        raise StorageError(
            "internal_error",
            "injected project metadata initialization failure",
        )


def read_project_meta_id(connection: sqlite3.Connection) -> str | None:
    row = connection.execute("SELECT project_id FROM project_meta ORDER BY project_id LIMIT 1").fetchone()
    if row is None:
        return None
    return str(row["project_id"])






def _validate_evidence_ledger_schema_contract(
    connection: sqlite3.Connection,
    *,
    _owned_contract: _Schema33OwnedValidation | None = None,
) -> None:
    marker = connection.execute(
        "SELECT name FROM schema_migrations WHERE version = 18"
    ).fetchone()
    if marker is None or str(marker["name"]) != "evidence_ledger_capture":
        raise evidence_ledger_inconsistent()
    missing = required_schema_objects_missing(connection, schema_version=18)
    if missing:
        raise evidence_ledger_inconsistent()
    statements = evidence_ledger_capture_schema_statements()
    for statement in statements[:8]:
        match = re.match(
            r"\s*CREATE\s+TABLE\s+([a-z0-9_]+)\b",
            statement,
            flags=re.IGNORECASE,
        )
        if match is None:
            raise AssertionError("evidence-ledger table inventory is incomplete")
        if match.group(1) == "artifact_manifests" and current_schema_version(connection) >= 38:
            from .schema_integrated_subject import SUBJECT_COLUMN
            statement = statement.replace("created_at TEXT NOT NULL,", "created_at TEXT NOT NULL, " + SUBJECT_COLUMN + ",")
        expected_sql = _normalized_schema_sql(statement)
        if (
            match.group(1) == "evidence_references"
            and current_schema_version(connection) in {PRIVATE_SCHEMA22_VERSION, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}
        ):
            expected_sql = dict(_SCHEMA22_EXPECTED_OBJECTS)["evidence_references"][2]
            if current_schema_version(connection) in {30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
                expected_sql = expected_sql.replace("'trusted_caller',", "'trusted_caller', 'taskgov_answer_collector',")
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
            (match.group(1),),
        ).fetchone()
        if (
            row is None
            or row["sql"] is None
            or _normalized_schema_sql(str(row["sql"]))
            != expected_sql
        ):
            raise evidence_ledger_inconsistent()

    alter_statements: list[
        tuple[str, str, str, str, int, str | None, int]
    ] = []
    index_statements: list[
        tuple[str, str, tuple[str, ...], int, int, str]
    ] = []
    for statement in statements:
        normalized_statement = _normalized_schema_sql(statement)
        if re.match(r"^ALTER\s+TABLE\b", normalized_statement, re.IGNORECASE):
            match = re.fullmatch(
                r"ALTER\s+TABLE\s+([a-z0-9_]+)\s+ADD\s+COLUMN\s+"
                r"([a-z0-9_]+)\s+([a-z0-9_]+)(?:\s+(.*))?",
                normalized_statement,
                flags=re.IGNORECASE,
            )
            if match is None:
                raise AssertionError(
                    "evidence-ledger ALTER COLUMN inventory is incomplete"
                )
            table_name, column_name, declared_type, remainder = match.groups()
            remainder = remainder or ""
            expected_definition = _normalized_schema_sql(
                " ".join(
                    value
                    for value in (column_name, declared_type, remainder)
                    if value
                )
            )
            default_match = re.search(
                r"\bDEFAULT\s+(.+?)(?=\s+(?:CONSTRAINT|PRIMARY|NOT|UNIQUE|"
                r"CHECK|REFERENCES|COLLATE|GENERATED)\b|$)",
                remainder,
                flags=re.IGNORECASE,
            )
            alter_statements.append(
                (
                    table_name,
                    column_name,
                    declared_type.upper(),
                    expected_definition,
                    int(
                        re.search(
                            r"\bNOT\s+NULL\b",
                            remainder,
                            re.IGNORECASE,
                        )
                        is not None
                    ),
                    (
                        _normalized_schema_sql(default_match.group(1))
                        if default_match is not None
                        else None
                    ),
                    int(
                        re.search(
                            r"\bPRIMARY\s+KEY\b",
                            remainder,
                            re.IGNORECASE,
                        )
                        is not None
                    ),
                )
            )
            continue
        if re.match(
            r"^CREATE\s+(?:UNIQUE\s+)?INDEX\b",
            normalized_statement,
            re.IGNORECASE,
        ):
            match = re.fullmatch(
                r"CREATE\s+(UNIQUE\s+)?INDEX\s+([a-z0-9_]+)\s+ON\s+"
                r"([a-z0-9_]+)\s*\(([^()]*)\)(?:\s+(WHERE)\s+.+)?",
                normalized_statement,
                flags=re.IGNORECASE,
            )
            if match is None:
                raise AssertionError(
                    "evidence-ledger index inventory is incomplete"
                )
            unique, index_name, table_name, raw_columns, where = match.groups()
            columns = tuple(
                value.strip() for value in raw_columns.split(",")
            )
            if not columns or any(
                re.fullmatch(r"[a-z0-9_]+", value, re.IGNORECASE) is None
                for value in columns
            ):
                raise AssertionError(
                    "evidence-ledger index column inventory is incomplete"
                )
            index_statements.append(
                (
                    index_name,
                    table_name,
                    columns,
                    int(unique is not None),
                    int(where is not None),
                    normalized_statement,
                )
            )

    base_constraint_suffixes: dict[str, str] = {}
    base_columns: dict[str, tuple[int, tuple[str, ...]]] = {}
    for base_version, base_statement in (
        (3, paused_tasks_schema_sql()),
        (6, git_snapshot_review_receipts_schema_sql()),
        (17, verification_receipt_schema_statements()[0]),
        (15, completion_cycle_history_schema_statements()[3]),
    ):
        normalized_base = _normalized_schema_sql(base_statement)
        table_match = re.match(
            r"CREATE\s+TABLE\s+([a-z0-9_]+)\s*\(",
            normalized_base,
            flags=re.IGNORECASE,
        )
        constraint_match = re.search(
            r",\s+(?=(?:UNIQUE|CHECK|FOREIGN\s+KEY)\s*\()",
            normalized_base,
            flags=re.IGNORECASE,
        )
        if table_match is None or constraint_match is None:
            raise AssertionError(
                "evidence-ledger base table inventory is incomplete"
            )
        table_name = re.sub(r"_v[0-9]+$", "", table_match.group(1))
        base_constraint_suffixes[table_name] = normalized_base[
            constraint_match.start() :
        ]
        column_names = tuple(
            match.group(1)
            for line in base_statement.splitlines()
            if (
                match := re.match(
                    r"^\s+([a-z0-9_]+)\s+(?:TEXT|INTEGER)\b",
                    line,
                    flags=re.IGNORECASE,
                )
            )
        )
        if not column_names:
            raise AssertionError(
                "evidence-ledger base column inventory is incomplete"
            )
        base_columns[table_name] = (base_version, column_names)
    if set(base_constraint_suffixes) != {
        contract[0] for contract in alter_statements
    } or set(base_columns) != set(base_constraint_suffixes):
        raise AssertionError(
            "evidence-ledger ALTER table inventory is incomplete"
        )

    current_owned_checked = False
    table_sql: dict[str, str] = {}
    table_columns: dict[str, dict[str, sqlite3.Row]] = {}
    table_foreign_keys: dict[
        str,
        list[tuple[str, tuple[tuple[str, str], ...], str, str, str]],
    ] = {}
    for (
        table_name,
        column_name,
        expected_type,
        expected_definition,
        expected_notnull,
        expected_default,
        expected_pk,
    ) in alter_statements:
        if table_name not in table_sql:
            table_row = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                (table_name,),
            ).fetchone()
            if table_row is None or table_row["sql"] is None:
                raise evidence_ledger_inconsistent()
            table_sql[table_name] = _normalized_schema_sql(
                str(table_row["sql"])
            )
            expected_definitions = tuple(
                contract[3]
                for contract in alter_statements
                if contract[0] == table_name
            )
            later_definitions: tuple[str, ...] = ()
            later_columns: tuple[str, ...] = ()
            if (
                current_schema_version(connection) >= 19
                and table_name == "task_completion_cycles"
            ):
                later_definitions = (
                    _normalized_schema_sql(
                        "evidence_basis_version INTEGER NOT NULL DEFAULT 0 "
                        "CHECK (evidence_basis_version IN (0, 1))"
                    ),
                    _normalized_schema_sql(
                        "completion_evidence_bundle_id TEXT REFERENCES "
                        "completion_evidence_bundles("
                        "completion_evidence_bundle_id) DEFERRABLE "
                        "INITIALLY DEFERRED"
                    ),
                )
                later_columns = (
                    "evidence_basis_version",
                    "completion_evidence_bundle_id",
                )
            if current_schema_version(connection) >= PRIVATE_SCHEMA20_VERSION:
                if table_name == "tasks":
                    later_definitions = (
                        _normalized_schema_sql(
                            "review_target_runner_basis_version INTEGER NOT NULL "
                            "DEFAULT 0 CHECK "
                            "(review_target_runner_basis_version IN (0, 2))"
                        ),
                    )
                    later_columns = ("review_target_runner_basis_version",)
                elif table_name == "task_completion_cycles":
                    later_definitions = (
                        *later_definitions,
                        _normalized_schema_sql("verification_basis_kind TEXT"),
                        _normalized_schema_sql(
                            "verification_runner_observation_id TEXT"
                        ),
                    )
                    later_columns = (
                        *later_columns,
                        "verification_basis_kind",
                        "verification_runner_observation_id",
                    )
            if current_schema_version(connection) >= 23 and table_name in {"tasks", "task_completion_cycles"}:
                from task_governance_tool.schema_verification_declaration import TASK_COLUMN, CYCLE_COLUMN
                declaration_sql = TASK_COLUMN if table_name == "tasks" else CYCLE_COLUMN
                later_definitions = (*later_definitions, _normalized_schema_sql(declaration_sql.split("ADD COLUMN ", 1)[1]))
                later_columns = (*later_columns, "verification_not_required_reason")
            expected_suffix = (
                ", "
                + ", ".join((*expected_definitions, *later_definitions))
                + base_constraint_suffixes[table_name]
            )
            continuation_table = (current_schema_version(connection) >= 29
                                  and table_name in {"review_receipts", "task_completion_cycles"})
            if continuation_table:
                # The exact schema-29 fingerprint owns the changed constraints;
                # all old column/FK contracts are still checked below.
                if current_schema_version(connection) == 40:
                    from task_governance_tool.schema_collection_task_indexes import validate_owned_contract
                elif current_schema_version(connection) == 39:
                    from task_governance_tool.schema_verification_procedures import validate_owned_contract
                elif current_schema_version(connection) == 38:
                    from task_governance_tool.schema_integrated_subject import validate_owned_contract
                elif current_schema_version(connection) == 37:
                    from task_governance_tool.schema_evidence_reference_index import validate_owned_contract
                elif current_schema_version(connection) == 36:
                    from task_governance_tool.schema_viewer_finding_index import validate_owned_contract
                elif current_schema_version(connection) == 35:
                    from task_governance_tool.schema_runner_lookup_indexes import validate_owned_contract
                elif current_schema_version(connection) == 34:
                    from task_governance_tool.schema_viewer_projection import validate_owned_contract
                elif current_schema_version(connection) == 33:
                    from task_governance_tool.schema_own_review_indexes import validate_owned_contract
                elif current_schema_version(connection) == 32:
                    from task_governance_tool.schema_session_slot_index import validate_owned_contract
                elif current_schema_version(connection) == 31:
                    from task_governance_tool.schema_criterion_link_collector import validate_owned_contract
                elif current_schema_version(connection) == 30:
                    from task_governance_tool.schema_review_answers import validate_owned_contract
                else:
                    from task_governance_tool.schema_review_continuation import validate_owned_contract
                if current_schema_version(connection) not in {33, 34, 35, 36, 37, 38, 39, 40}:
                    validate_owned_contract(connection)
                elif _owned_contract is not None:
                    _owned_contract.require(connection)
                elif not current_owned_checked:
                    validate_owned_contract(connection)
                    current_owned_checked = True
            elif not table_sql[table_name].endswith(expected_suffix):
                raise evidence_ledger_inconsistent()
            base_version, expected_columns = base_columns[table_name]
            expected_columns += tuple(
                marker.split(".", 1)[1]
                for marker, introduced_version in (
                    _SCHEMA_COLUMN_INTRODUCED_VERSION.items()
                )
                if marker.startswith(f"column:{table_name}.")
                if base_version < introduced_version < 18
            )
            expected_columns += tuple(
                contract[1]
                for contract in alter_statements
                if contract[0] == table_name
            )
            expected_columns += later_columns
            if current_schema_version(connection) >= 29 and table_name == "review_receipts":
                expected_columns += ("judgment_revision",)
            column_rows = connection.execute(
                f"PRAGMA table_xinfo({_quoted_identifier(table_name)})"
            ).fetchall()
            if (
                tuple(str(row["name"]) for row in column_rows)
                != expected_columns
                or any(
                    int(row["cid"]) != ordinal or int(row["hidden"]) != 0
                    for ordinal, row in enumerate(column_rows)
                )
            ):
                raise evidence_ledger_inconsistent()
            table_columns[table_name] = {
                str(row["name"]): row for row in column_rows
            }
            table_foreign_keys[table_name] = _foreign_key_signatures(
                connection,
                table_name,
            )
        column_row = table_columns[table_name].get(column_name)
        if (
            column_row is None
            or str(column_row["type"]).upper() != expected_type
            or int(column_row["notnull"]) != expected_notnull
            or (
                None
                if column_row["dflt_value"] is None
                else _normalized_schema_sql(str(column_row["dflt_value"]))
            )
            != expected_default
            or int(column_row["pk"]) != expected_pk
        ):
            raise evidence_ledger_inconsistent()

        reference_match = re.search(
            r"\bREFERENCES\s+([a-z0-9_]+)\s*\(\s*([a-z0-9_]+)\s*\)",
            expected_definition,
            flags=re.IGNORECASE,
        )
        expected_foreign_keys = []
        if reference_match is not None:
            expected_foreign_keys.append(
                (
                    reference_match.group(1),
                    ((column_name, reference_match.group(2)),),
                    "NO ACTION",
                    "NO ACTION",
                    "NONE",
                )
            )
        if current_schema_version(connection) in {30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40} and table_name == "review_receipts" and column_name == "review_provenance_id":
            expected_foreign_keys = []
        actual_foreign_keys = [
            signature
            for signature in table_foreign_keys[table_name]
            if any(
                source_column == column_name
                for source_column, _target_column in signature[1]
            )
        ]
        if actual_foreign_keys != expected_foreign_keys:
            raise evidence_ledger_inconsistent()

    for (
        index_name,
        table_name,
        expected_columns,
        expected_unique,
        expected_partial,
        expected_sql,
    ) in index_statements:
        index_sql_row = connection.execute(
            "SELECT tbl_name, sql FROM sqlite_master "
            "WHERE type = 'index' AND name = ?",
            (index_name,),
        ).fetchone()
        index_row = next(
            (
                row
                for row in connection.execute(
                    f"PRAGMA index_list({_quoted_identifier(table_name)})"
                ).fetchall()
                if str(row["name"]) == index_name
            ),
            None,
        )
        actual_columns = tuple(
            str(row["name"])
            for row in connection.execute(
                f"PRAGMA index_info({_quoted_identifier(index_name)})"
            ).fetchall()
        )
        if (
            index_sql_row is None
            or str(index_sql_row["tbl_name"]) != table_name
            or index_sql_row["sql"] is None
            or _normalized_schema_sql(str(index_sql_row["sql"])) != expected_sql
            or index_row is None
            or int(index_row["unique"]) != expected_unique
            or int(index_row["partial"]) != expected_partial
            or str(index_row["origin"]) != "c"
            or actual_columns != expected_columns
        ):
            raise evidence_ledger_inconsistent()

    expected_triggers = {
        match.group(1): _normalized_schema_sql(statement)
        for statement in statements
        if (
            match := re.match(
                r"\s*CREATE\s+TRIGGER\s+([a-z0-9_]+)\b",
                statement,
                flags=re.IGNORECASE,
            )
        )
    }
    if current_schema_version(connection) in {30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
        name = "trg_review_receipts_provenance_basis_insert"
        expected_triggers[name] = expected_triggers[name].replace("NEW.review_provenance_basis_version = 1", "NEW.review_provenance_basis_version IN (1,2)")
    actual_triggers = {
        str(row["name"]): _normalized_schema_sql(str(row["sql"]))
        for row in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
        if str(row["name"]) in expected_triggers and row["sql"] is not None
    }
    if actual_triggers != expected_triggers:
        raise evidence_ledger_inconsistent()


def _validated_contract_revision_rows(
    rows: Any,
    *,
    expected_keys: set[tuple[str, str, int]],
) -> dict[tuple[str, str, int], sqlite3.Row]:
    """Validate the exact Contract revisions selected by current authority."""

    from task_governance_tool.contract_content import _validate_stored_contract
    from task_governance_tool.tasks import TaskRepositoryError

    contracts: dict[tuple[str, str, int], sqlite3.Row] = {}
    try:
        for row in rows:
            contract_revision_id = row["contract_revision_id"]
            project_id = row["project_id"]
            task_id = row["task_id"]
            revision = row["revision"]
            created_at = row["created_at"]
            if (
                type(contract_revision_id) is not str
                or not contract_revision_id
                or type(project_id) is not str
                or not project_id
                or type(task_id) is not str
                or not task_id
                or type(revision) is not int
                or revision <= 0
                or revision > SQLITE_INT64_MAX
                or any(
                    type(row[field]) is not str
                    for field in (
                        "scope",
                        "acceptance",
                        "constraints_text",
                        "authority_ref",
                        "change_reason",
                    )
                )
                or type(created_at) is not str
            ):
                raise evidence_ledger_inconsistent()
            validate_utc_timestamp(
                created_at,
                field="Task Contract creation time",
            )
            _validate_stored_contract(
                row,
                project_id=project_id,
                task_id=task_id,
                revision=revision,
            )
            key = (project_id, task_id, revision)
            if key not in expected_keys or key in contracts:
                raise evidence_ledger_inconsistent()
            contracts[key] = row
    except (sqlite3.Error, StorageError, TaskRepositoryError) as exc:
        raise evidence_ledger_boundary_error(exc) from exc
    if set(contracts) != expected_keys:
        raise evidence_ledger_inconsistent()
    return contracts


def validate_selected_task_authority_storage(
    connection: sqlite3.Connection,
    task_rows: list[sqlite3.Row] | tuple[sqlite3.Row, ...],
    *,
    expected_project_id: str,
    current_contract_rows: dict[str, sqlite3.Row | None],
) -> None:
    """Validate only the current authority basis for one selected Task batch."""

    if not task_rows:
        return
    if len(task_rows) > SELECTED_TASK_AUTHORITY_VALIDATION_CHUNK_SIZE:
        try:
            task_ids = [row["task_id"] for row in task_rows]
        except (IndexError, KeyError) as exc:
            raise evidence_ledger_boundary_error(exc) from exc
        if (
            any(type(task_id) is not str or not task_id for task_id in task_ids)
            or len(task_ids) != len(set(task_ids))
            or set(current_contract_rows) != set(task_ids)
        ):
            raise evidence_ledger_inconsistent()
        for offset in range(
            0,
            len(task_rows),
            SELECTED_TASK_AUTHORITY_VALIDATION_CHUNK_SIZE,
        ):
            chunk = task_rows[
                offset : offset + SELECTED_TASK_AUTHORITY_VALIDATION_CHUNK_SIZE
            ]
            chunk_task_ids = {row["task_id"] for row in chunk}
            validate_selected_task_authority_storage(
                connection,
                chunk,
                expected_project_id=expected_project_id,
                current_contract_rows={
                    task_id: current_contract_rows[task_id]
                    for task_id in chunk_task_ids
                },
            )
        return
    selected: dict[str, sqlite3.Row] = {}
    selected_task_ids: set[str] = set()
    selected_manifest_ids: set[str] = set()
    for task in task_rows:
        try:
            project_id = task["project_id"]
            task_id = task["task_id"]
            snapshot_id = task["current_authority_snapshot_id"]
            generation = task["current_authority_snapshot_generation"]
            capture_version = task["review_target_capture_version"]
            target_kind = task["review_target_kind"]
            target_value = task["review_target_value"]
            target_base_revision = task["review_target_base_revision"]
            target_generation = task["review_target_generation"]
            target_snapshot_id = task["review_target_authority_snapshot_id"]
            target_acceptance_id = task[
                "review_target_acceptance_criterion_id"
            ]
            target_verification_id = task[
                "review_target_verification_criterion_id"
            ]
            target_manifest_id = task["review_target_artifact_manifest_id"]
        except (IndexError, KeyError) as exc:
            raise evidence_ledger_boundary_error(exc) from exc
        if (
            type(project_id) is not str
            or project_id != expected_project_id
            or type(task_id) is not str
            or not task_id
            or task_id in selected_task_ids
            or type(snapshot_id) is not str
            or re.fullmatch(r"tg_authority_snapshot_[0-9a-f]{16}", snapshot_id)
            is None
            or type(generation) is not int
            or generation <= 0
            or snapshot_id in selected
            or type(capture_version) is not int
            or capture_version not in {0, 1}
        ):
            raise evidence_ledger_inconsistent()
        target_bindings = (
            target_snapshot_id,
            target_acceptance_id,
            target_verification_id,
            target_manifest_id,
        )
        if capture_version == 0:
            if any(value is not None for value in target_bindings):
                raise evidence_ledger_inconsistent()
        elif (
            type(target_kind) is not str
            or not target_kind
            or type(target_value) is not str
            or not target_value
            or type(target_base_revision) is not str
            or type(target_generation) is not int
            or target_generation <= 0
            or type(target_snapshot_id) is not str
            or re.fullmatch(
                r"tg_authority_snapshot_[0-9a-f]{16}", target_snapshot_id
            )
            is None
            or (
                target_acceptance_id is not None
                and (
                    type(target_acceptance_id) is not str
                    or re.fullmatch(
                        r"tg_contract_criterion_[0-9a-f]{16}",
                        target_acceptance_id,
                    )
                    is None
                )
            )
            or (
                target_verification_id is not None
                and (
                    type(target_verification_id) is not str
                    or re.fullmatch(
                        r"tg_contract_criterion_[0-9a-f]{16}",
                        target_verification_id,
                    )
                    is None
                )
            )
            or type(target_manifest_id) is not str
            or re.fullmatch(
                r"tg_artifact_manifest_[0-9a-f]{16}", target_manifest_id
            )
            is None
        ):
            raise evidence_ledger_inconsistent()
        else:
            selected_manifest_ids.add(target_manifest_id)
        selected[snapshot_id] = task
        selected_task_ids.add(task_id)

    if set(current_contract_rows) != selected_task_ids:
        raise evidence_ledger_inconsistent()

    selected_json = json.dumps(
        sorted(selected),
        ensure_ascii=True,
        separators=(",", ":"),
    )
    try:
        snapshot_rows = connection.execute(
            """
            WITH selected_snapshot_ids(value) AS (
                SELECT value FROM json_each(?)
            )
            SELECT * FROM authority_snapshots
             WHERE authority_snapshot_id IN (
                   SELECT value FROM selected_snapshot_ids
             )
             ORDER BY authority_snapshot_id
            """,
            (selected_json,),
        ).fetchall()
        link_rows = connection.execute(
            """
            WITH selected_snapshot_ids(value) AS (
                SELECT value FROM json_each(?)
            )
            SELECT link.project_id AS link_project_id,
                   link.task_id AS link_task_id,
                   link.authority_snapshot_id,
                   link.criterion_kind AS link_kind,
                   link.criterion_id AS link_criterion_id,
                   criterion.project_id AS criterion_project_id,
                   criterion.task_id AS criterion_task_id,
                   criterion.criterion_kind,
                   criterion.criterion_text,
                   criterion.digest
              FROM authority_snapshot_criteria AS link
              LEFT JOIN contract_criteria AS criterion
                ON criterion.criterion_id = link.criterion_id
             WHERE link.authority_snapshot_id IN (
                   SELECT value FROM selected_snapshot_ids
             )
             ORDER BY link.authority_snapshot_id, link.criterion_kind
            """,
            (selected_json,),
        ).fetchall()
    except sqlite3.Error as exc:
        raise evidence_ledger_sqlite_error(exc) from exc

    snapshots: dict[str, sqlite3.Row] = {}
    for snapshot in snapshot_rows:
        snapshot_id = snapshot["authority_snapshot_id"]
        if type(snapshot_id) is not str or snapshot_id in snapshots:
            raise evidence_ledger_inconsistent()
        snapshots[snapshot_id] = snapshot
    links: dict[str, dict[str, sqlite3.Row]] = {
        snapshot_id: {} for snapshot_id in selected
    }
    for link in link_rows:
        snapshot_id = link["authority_snapshot_id"]
        kind = link["link_kind"]
        if (
            type(snapshot_id) is not str
            or snapshot_id not in links
            or kind not in {"acceptance", "verification"}
            or kind in links[snapshot_id]
        ):
            raise evidence_ledger_inconsistent()
        links[snapshot_id][kind] = link
    for snapshot_id, task in selected.items():
        snapshot = snapshots.get(snapshot_id)
        if snapshot is None:
            raise evidence_ledger_inconsistent()
        snapshot_links = links[snapshot_id]
        acceptance = snapshot_links.get("acceptance")
        verification = snapshot_links.get("verification")
        for kind, link in snapshot_links.items():
            criterion_id = link["link_criterion_id"]
            criterion_text = link["criterion_text"]
            if (
                type(criterion_id) is not str
                or re.fullmatch(
                    r"tg_contract_criterion_[0-9a-f]{16}",
                    criterion_id,
                )
                is None
                or link["link_project_id"] != expected_project_id
                or link["criterion_project_id"] != expected_project_id
                or link["link_task_id"] != task["task_id"]
                or link["criterion_task_id"] != task["task_id"]
                or link["criterion_kind"] != kind
                or type(criterion_text) is not str
                or link["digest"]
                != contract_criterion_digest(kind, criterion_text)
            ):
                raise evidence_ledger_inconsistent()

        task_verification = task["verification"]
        contract_revision = task["current_contract_revision"]
        contract_state = snapshot["contract_state"]
        contract = current_contract_rows[task["task_id"]]
        acceptance_id = (
            acceptance["link_criterion_id"] if acceptance is not None else None
        )
        verification_id = (
            verification["link_criterion_id"]
            if verification is not None
            else None
        )
        if contract is None:
            live_contract = ("contract_unspecified", "", "", "", "")
        else:
            try:
                live_contract = (
                    "contract_specified",
                    contract["scope"],
                    contract["acceptance"],
                    contract["constraints_text"],
                    contract["authority_ref"],
                )
                contract_identity = (
                    contract["project_id"],
                    contract["task_id"],
                    contract["revision"],
                )
            except (IndexError, KeyError) as exc:
                raise evidence_ledger_boundary_error(exc) from exc
            if (
                contract_identity
                != (expected_project_id, task["task_id"], contract_revision)
                or type(contract_identity[0]) is not str
                or type(contract_identity[1]) is not str
                or type(contract_identity[2]) is not int
                or any(type(value) is not str for value in live_contract[1:])
            ):
                raise evidence_ledger_inconsistent()
        if (
            type(task_verification) is not str
            or type(contract_revision) is not int
            or contract_revision < 0
            or type(snapshot["generation"]) is not int
            or snapshot["generation"]
            != task["current_authority_snapshot_generation"]
            or snapshot["project_id"] != expected_project_id
            or snapshot["task_id"] != task["task_id"]
            or snapshot["task_title"] != task["title"]
            or snapshot["task_description"] != task["description"]
            or snapshot["review_tier"] != task["review_tier"]
            or snapshot["verification"] != task_verification
            or snapshot["verification_digest"]
            != _verification_expectation_digest(task_verification)
            or snapshot["contract_revision"] != contract_revision
            or (
                snapshot["contract_state"],
                snapshot["contract_scope"],
                snapshot["contract_acceptance"],
                snapshot["contract_constraints"],
                snapshot["contract_authority_ref"],
            )
            != live_contract
            or (bool(task_verification.strip()) != (verification is not None))
            or (
                verification is not None
                and verification["criterion_text"] != task_verification
            )
            or (
                acceptance is not None
                and acceptance["criterion_text"]
                != snapshot["contract_acceptance"]
            )
            or (
                contract_revision == 0
                and (
                    contract_state != "contract_unspecified"
                    or any(
                        snapshot[name]
                        for name in (
                            "contract_scope",
                            "contract_acceptance",
                            "contract_constraints",
                            "contract_authority_ref",
                        )
                    )
                    or acceptance is not None
                )
            )
            or (
                contract_revision > 0
                and (
                    contract_state != "contract_specified"
                    or type(snapshot["contract_acceptance"]) is not str
                    or not snapshot["contract_acceptance"]
                    or acceptance is None
                )
            )
        ):
            raise evidence_ledger_inconsistent()
        digest_values = {
            "project_id": expected_project_id,
            "task_id": task["task_id"],
            "task_title": snapshot["task_title"],
            "task_description": snapshot["task_description"],
            "review_tier": snapshot["review_tier"],
            "verification": snapshot["verification"],
            "verification_digest": snapshot["verification_digest"],
            "contract_revision": snapshot["contract_revision"],
            "contract_state": contract_state,
            "contract_scope": snapshot["contract_scope"],
            "contract_acceptance": snapshot["contract_acceptance"],
            "contract_constraints": snapshot["contract_constraints"],
            "contract_authority_ref": snapshot["contract_authority_ref"],
            "acceptance_criterion_id": acceptance_id,
            "verification_criterion_id": verification_id,
            "producer_class": snapshot["producer_class"],
            "producer_version": snapshot["producer_version"],
        }
        if snapshot["basis_digest"] != authority_snapshot_basis_digest(
            digest_values
        ):
            raise evidence_ledger_inconsistent()

    manifest_links = {
        snapshot_id: {
            kind: row["link_criterion_id"]
            for kind, row in snapshot_links.items()
        }
        for snapshot_id, snapshot_links in links.items()
    }
    manifests, manifests_by_target = _validate_artifact_manifest_storage(
        connection,
        snapshots=snapshots,
        links=manifest_links,
        manifest_ids=selected_manifest_ids,
    )
    for snapshot_id, task in selected.items():
        if task["review_target_capture_version"] != 1:
            continue
        manifest_id = task["review_target_artifact_manifest_id"]
        manifest_record = manifests.get(manifest_id)
        manifest = manifest_record.row if manifest_record is not None else None
        snapshot_links = manifest_links[snapshot_id]
        acceptance_id = snapshot_links.get("acceptance")
        verification_id = snapshot_links.get("verification")
        if (
            manifest is None
            or task["review_target_authority_snapshot_id"] != snapshot_id
            or task["review_target_acceptance_criterion_id"] != acceptance_id
            or task["review_target_verification_criterion_id"] != verification_id
            or manifest["project_id"] != expected_project_id
            or manifest["task_id"] != task["task_id"]
            or manifest["target_kind"] != task["review_target_kind"]
            or manifest["target_value"] != task["review_target_value"]
            or manifest["target_base_revision"]
            != task["review_target_base_revision"]
            or manifest["target_generation"] != task["review_target_generation"]
            or manifest["authority_snapshot_id"] != snapshot_id
            or manifest["acceptance_criterion_id"] != acceptance_id
            or manifest["verification_criterion_id"] != verification_id
        ):
            raise evidence_ledger_inconsistent()

    validate_manifest_evidence_references(
        connection,
        manifests=manifests,
        selected_project_id=expected_project_id,
    )
    _validate_selected_task_evidence_reference_inventory(
        connection,
        expected_project_id=expected_project_id,
        selected_task_ids=selected_task_ids,
    )


@dataclass(frozen=True)
class _ValidatedManifestRecord:
    row: dict[str, Any]
    binding: Any
    source: Any
    contract_revision: int
    entries: tuple | None = None


@dataclass(frozen=True)
class _ExpectedEvidenceReference:
    source: Any
    project_id: str
    task_id: str
    contract_revision: int
    binding: Any
    completion_cycle_id: str | None = None


def _selected_storage_rows_by_ids(
    connection: sqlite3.Connection,
    *,
    table_name: str,
    id_field: str,
    selected_ids: set[str] | None,
) -> list[sqlite3.Row]:
    if selected_ids is None:
        return connection.execute(
            f"SELECT * FROM {_quoted_identifier(table_name)} "
            f"ORDER BY {_quoted_identifier(id_field)}"
        ).fetchall()
    selected_json = json.dumps(
        sorted(selected_ids),
        ensure_ascii=True,
        separators=(",", ":"),
    )
    rows = connection.execute(
        f"""
        WITH selected_ids(value) AS (
            SELECT value FROM json_each(?)
        )
        SELECT stored.*
          FROM {_quoted_identifier(table_name)} AS stored
          JOIN selected_ids AS selected
            ON selected.value = stored.{_quoted_identifier(id_field)}
         ORDER BY stored.{_quoted_identifier(id_field)}
        """,
        (selected_json,),
    ).fetchall()
    if {
        row[id_field] for row in rows if type(row[id_field]) is str
    } != selected_ids:
        raise evidence_ledger_inconsistent()
    return rows


_SELECTED_TASK_EVIDENCE_REFERENCE_INVENTORY_SQL = """
    WITH selected_task_ids(value) AS (
        SELECT value FROM json_each(?)
    ), selected_task_aliases(value) AS (
        SELECT value FROM selected_task_ids
        UNION ALL
        SELECT CAST(value AS BLOB) FROM selected_task_ids
    ), selected_project_aliases(value) AS (
        SELECT ?
        UNION ALL
        SELECT CAST(? AS BLOB)
    )
    SELECT reference.*
      FROM selected_project_aliases AS selected_project
     CROSS JOIN selected_task_aliases AS selected_task
     CROSS JOIN evidence_references AS reference
           INDEXED BY idx_evidence_references_source
     WHERE reference.project_id = selected_project.value
       AND reference.task_id = selected_task.value
"""


_AUTHORITY_TASK_PRIVACY_REUSE_FIELDS = frozenset(
    {"title", "description", "verification"}
)


def _validate_evidence_ledger_stored_privacy(
    field: str,
    value: str,
    *,
    privacy_success_cache: set[tuple[str, str, str]],
    legacy_m19_7_stored: bool = False,
) -> None:
    privacy_mode = "legacy_m19_7_stored" if legacy_m19_7_stored else "ordinary"
    privacy_key = (privacy_mode, field, value)
    if privacy_key in privacy_success_cache:
        return
    from task_governance_tool.task_values import (
        TaskValidationError,
        reject_private_or_raw_content,
        validate_legacy_m19_7_stored_text,
    )

    try:
        if legacy_m19_7_stored:
            validate_legacy_m19_7_stored_text(field, value)
        else:
            reject_private_or_raw_content(field, value)
    except TaskValidationError as exc:
        raise evidence_ledger_boundary_error(exc) from exc
    privacy_success_cache.add(privacy_key)


def _selected_contract_revision_rows(
    connection: sqlite3.Connection,
    required_keys: set[tuple[str, str, int]],
) -> list[sqlite3.Row]:
    if not required_keys:
        return []
    selected_json = json.dumps(
        [list(key) for key in sorted(required_keys)],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    try:
        return connection.execute(
            """
            WITH required_contracts(value) AS (
                SELECT value FROM json_each(?)
            )
            SELECT contract.*
              FROM task_contract_revisions AS contract
              JOIN required_contracts AS required
                ON contract.project_id = json_extract(required.value, '$[0]')
               AND contract.task_id = json_extract(required.value, '$[1]')
               AND contract.revision = json_extract(required.value, '$[2]')
             ORDER BY contract.project_id, contract.task_id, contract.revision
            """,
            (selected_json,),
        ).fetchall()
    except sqlite3.Error as exc:
        raise evidence_ledger_sqlite_error(exc) from exc


@dataclass(frozen=True)
class _ValidatedAuthorityContext:
    snapshots: dict[str, sqlite3.Row]
    criteria: dict[str, sqlite3.Row]
    links: dict[str, dict[str, str]]
    generation_state: dict[tuple[str, str], tuple[int, int]]
    contracts_by_revision: dict[tuple[str, str, int], sqlite3.Row]
    ordinary_privacy_successes: frozenset[tuple[str, str]] = field(
        repr=False,
        compare=False,
    )


def _validate_stored_verification_subject_rows(
    rows: list[sqlite3.Row],
    *,
    table_name: str,
    snapshots: dict[str, sqlite3.Row],
    criteria: dict[str, sqlite3.Row],
    links: dict[str, dict[str, str]],
) -> None:
    for row in rows:
        basis = row["verification_subject_basis_version"]
        snapshot_id = row["subject_authority_snapshot_id"]
        criterion_id = row["subject_verification_criterion_id"]
        if type(basis) is not int or basis not in {0, 1}:
            raise evidence_ledger_inconsistent()
        if basis == 0:
            if snapshot_id is not None or criterion_id is not None:
                raise evidence_ledger_inconsistent()
        elif table_name == "verification_receipts":
            if (
                snapshot_id is None
                or criterion_id is None
                or str(row["command_label"])
                != "taskgov-owned-verification-subject-v1"
            ):
                raise evidence_ledger_inconsistent()
        elif str(row["verification_expectation"]) == "specified":
            if snapshot_id is None or criterion_id is None:
                raise evidence_ledger_inconsistent()
        elif snapshot_id is not None or criterion_id is not None:
            raise evidence_ledger_inconsistent()
        if basis == 1 and snapshot_id is not None:
            snapshot = snapshots.get(str(snapshot_id))
            criterion = criteria.get(str(criterion_id))
            if (
                snapshot is None
                or criterion is None
                or str(snapshot["project_id"]) != str(row["project_id"])
                or str(snapshot["task_id"]) != str(row["task_id"])
                or str(criterion["project_id"]) != str(row["project_id"])
                or str(criterion["task_id"]) != str(row["task_id"])
                or str(criterion["criterion_kind"]) != "verification"
                or links.get(str(snapshot_id), {}).get("verification")
                != str(criterion_id)
            ):
                raise evidence_ledger_inconsistent()




def _completion_bundle_version_basis_valid(
    *,
    source_schema_version: object,
    bundle_version: object,
    verification_basis_kind: object,
    verification_runner_observation_id: object,
    verification_receipt_id: object,
    cycle: CompletionCycle,
) -> bool:
    if type(source_schema_version) is not int or type(bundle_version) is not int:
        return False
    if bundle_version != 4 and (bundle_version == 3) != (cycle.gate_basis.version == 2):
        return False
    if (source_schema_version, bundle_version) == (19, 1):
        return (
            verification_basis_kind is None
            and verification_runner_observation_id is None
            and cycle.verification_basis_kind is None
            and cycle.verification_runner_observation_id is None
        )
    if (source_schema_version, bundle_version) not in {(20, 2), (21, 2), (22, 2), (23, 2), (24, 2), (25, 2), (26, 2), (27, 2), (28, 2), (29, 2), (29, 3), (30,4), (31,4),(32,4),(33,4),(34,4),(35,4),(36,4),(37,4),(38,4),(39,4),(40,4)}:
        return False
    if verification_basis_kind != cycle.verification_basis_kind:
        return False
    if verification_basis_kind == "runner_observation":
        return (
            source_schema_version in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40,
                PRIVATE_SCHEMA21_VERSION, PRIVATE_SCHEMA22_VERSION,
            }
            and verification_receipt_id is None
            and verification_runner_observation_id is not None
            and verification_runner_observation_id
            == cycle.verification_runner_observation_id
        )
    if (
        verification_runner_observation_id is not None
        or cycle.verification_runner_observation_id is not None
    ):
        return False
    return (
        verification_basis_kind == "caller_attestation"
        and verification_receipt_id is not None
    ) or (
        verification_basis_kind == "not_required"
        and verification_receipt_id is None
    )


def _validate_evidence_ledger_storage_with_task_rows(
    connection: sqlite3.Connection,
    *,
    privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> tuple[sqlite3.Row, ...]:
    _validate_privacy_success_cache(privacy_success_cache)
    _validate_evidence_ledger_schema_contract(connection)
    task_rows = _validate_evidence_ledger_rows(
        connection,
        privacy_success_cache=privacy_success_cache,
    )
    if current_schema_version(connection) >= 19:
        validate_completion_evidence_bundle_storage(connection)
    return task_rows


def validate_evidence_ledger_storage(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate the complete current Evidence storage and row relations."""

    _validate_evidence_ledger_storage_with_task_rows(
        connection,
        privacy_success_cache=_privacy_success_cache,
    )


def _validate_privacy_success_cache(_privacy_success_cache) -> None:
    if _privacy_success_cache is not None and (
        type(_privacy_success_cache) is not set
        or any(
            type(item) is not tuple
            or len(item) != 3
            or any(type(value) is not str for value in item)
            or item[0] not in {"ordinary", "legacy_m19_7_stored"}
            for item in _privacy_success_cache
        )
    ):
        raise evidence_ledger_inconsistent()


def validate_evidence_ledger_storage_for_recovery(
    connection: sqlite3.Connection,
    *,
    _privacy_success_cache: set[tuple[str, str, str]] | None = None,
) -> None:
    """Validate current Evidence storage with the Task-local recovery exception."""

    if _privacy_success_cache is not None and (
        type(_privacy_success_cache) is not set
        or any(
            type(item) is not tuple
            or len(item) != 3
            or any(type(value) is not str for value in item)
            or item[0] not in {"ordinary", "legacy_m19_7_stored"}
            for item in _privacy_success_cache
        )
    ):
        raise evidence_ledger_inconsistent()
    _validate_evidence_ledger_schema_contract(connection)
    task_rejection: StoredTaskVerificationError | None = None
    try:
        _validate_evidence_ledger_rows(
            connection,
            verification_rejection_is_local=True,
            privacy_success_cache=_privacy_success_cache,
        )
    except StoredTaskVerificationError as exc:
        task_rejection = exc
    if current_schema_version(connection) >= 19:
        validate_completion_evidence_bundle_storage(connection)
    if task_rejection is not None:
        raise task_rejection


def _prepared_row(value: object, fields: set[str]) -> dict[str, Any]:
    try:
        result = {name: getattr(value, name) for name in fields}
    except (AttributeError, TypeError) as exc:
        raise evidence_ledger_inconsistent() from exc
    if set(result) != fields:
        raise evidence_ledger_inconsistent()
    return result


def _prepared_projection_bundle_record_locked(
    connection: sqlite3.Connection,
    *,
    bundle: PreparedCompletionEvidenceBundle,
    expected_cycle: CompletionCycle,
) -> ProjectionBundleRecord:
    completion_reference = _completion_basis_reference(
        connection,
        project_id=bundle.project_id,
        task_id=bundle.task_id,
        source_kind="completion_evidence",
        source_id=expected_cycle.completion_cycle_id,
    )
    if completion_reference is None:
        raise evidence_ledger_inconsistent()
    basis = read_native_completion_bundle_basis_locked(
        connection,
        project_id=bundle.project_id,
        task_id=bundle.task_id,
        cycle=expected_cycle,
        completion_reference=completion_reference,
    )
    references = (
        dict(basis.artifact_reference),
        *(
            (dict(basis.verification_reference),)
            if basis.verification_reference is not None
            else ()
        ),
        *(
            (dict(basis.runner_reference),)
            if basis.runner_reference is not None
            else ()
        ),
        *(dict(value) for value in basis.review_references),
        *(
            dict(value)
            for value in basis.finding_references
            if value is not None
        ),
        dict(basis.completion_reference),
    )
    return ProjectionBundleRecord(
        bundle=bundle,
        cycle=expected_cycle,
        task=dict(basis.task),
        authority_snapshot=dict(basis.authority_snapshot),
        criteria=tuple(dict(value) for value in basis.criteria),
        artifact_manifest=dict(basis.artifact_manifest),
        artifact_entries=tuple(
            dict(value) for value in basis.artifact_entries
        ),
        evidence_references=references,
        verification_receipt=(
            dict(basis.verification_receipt)
            if basis.verification_receipt is not None
            else None
        ),
        runner_observation=(
            dict(basis.runner_observation)
            if basis.runner_observation is not None
            else None
        ),
        review_receipts=tuple(
            {
                "receipt": dict(value["receipt"]),
                "provenance": value["provenance"],
            }
            for value in basis.review_receipts
        ),
        finding_snapshots=bundle.finding_snapshots,
    )












def _completion_basis_reference(
    connection: sqlite3.Connection,
    *,
    project_id: str,
    task_id: str,
    source_kind: str,
    source_id: str,
    required: bool = True,
) -> dict[str, Any] | None:
    rows = connection.execute(
        """
        SELECT * FROM evidence_references
         WHERE project_id = ? AND task_id = ?
           AND source_kind = ? AND source_id = ?
         ORDER BY evidence_reference_id
         LIMIT 2
        """,
        (project_id, task_id, source_kind, source_id),
    ).fetchall()
    if len(rows) > 1 or (required and not rows):
        raise evidence_ledger_inconsistent()
    return dict(rows[0]) if rows else None


def _fetch_bounded_projection_rows(
    cursor: sqlite3.Cursor,
    *,
    maximum: int | None = None,
) -> list[sqlite3.Row]:
    from task_governance_tool.debug_log import aggregate
    with aggregate(_fetch_bounded_projection_rows, unit='items') as measurement:
        rows: list[sqlite3.Row] = []
        measurement.count(0)
        while True:
            batch = cursor.fetchmany(EVIDENCE_PROJECTION_BATCH_SIZE)
            if not batch:
                break
            rows.extend(batch)
            measurement.count(len(batch))
            if maximum is not None and len(rows) > maximum:
                measurement.mark('limit')
                raise evidence_ledger_inconsistent()
        return rows




@admission_scope
@same_read_fact
def _validate_current_schema_contract(
    connection: sqlite3.Connection,
) -> int:
    from task_governance_tool.debug_log import aggregate
    with aggregate(_validate_current_schema_contract, unit='items') as measurement:
        version = current_schema_version(connection)
        if version != SCHEMA_VERSION:
            raise StorageError(
                "migration_required",
                (
                    f"database schema version {version} does not match supported "
                    f"version {SCHEMA_VERSION}; run setup to migrate"
                ),
            )

        if missing_migration_versions(connection, version):
            raise _unreadable_project_state()

        if version in {33, 34, 35, 36, 37, 38, 39, 40}:
            if version == 40:
                from task_governance_tool.schema_collection_task_indexes import MIGRATION_NAME
            elif version == 39:
                from task_governance_tool.schema_verification_procedures import MIGRATION_NAME
            elif version == 38:
                from task_governance_tool.schema_integrated_subject import MIGRATION_NAME
            elif version == 37:
                from task_governance_tool.schema_evidence_reference_index import MIGRATION_NAME
            elif version == 36:
                from task_governance_tool.schema_viewer_finding_index import MIGRATION_NAME
            elif version == 35:
                from task_governance_tool.schema_runner_lookup_indexes import MIGRATION_NAME
            elif version == 34:
                from task_governance_tool.schema_viewer_projection import MIGRATION_NAME
            else:
                from task_governance_tool.schema_own_review_indexes import MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = ?", (version,)).fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            owned_contract = _Schema33OwnedValidation(connection)
            try:
                return _validate_current_evidence_schema_contracts(
                    connection, version, _owned_contract=owned_contract,
                )
            finally:
                owned_contract.close()
        elif version == 32:
            from task_governance_tool.schema_session_slot_index import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 32").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 31:
            from task_governance_tool.schema_criterion_link_collector import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 31").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 30:
            from task_governance_tool.schema_review_answers import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 30").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 29:
            from task_governance_tool.schema_review_continuation import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 29").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 28:
            from task_governance_tool.schema_task_event_notes import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 28").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 27:
            from task_governance_tool.schema_session_slot_reacquisition import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 27").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 26:
            from task_governance_tool.schema_session_slot import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 26").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 25:
            from task_governance_tool.schema_review_sessions import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 25").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 24:
            from task_governance_tool.schema_task_ownership import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 24").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == 23:
            from task_governance_tool.schema_verification_declaration import validate_owned_contract, MIGRATION_NAME
            marker = connection.execute("SELECT name FROM schema_migrations WHERE version = 23").fetchone()
            if marker is None or marker["name"] != MIGRATION_NAME:
                raise _unreadable_project_state()
            validate_owned_contract(connection)
        elif version == PRIVATE_SCHEMA22_VERSION:
            marker = connection.execute(
                "SELECT name FROM schema_migrations WHERE version = 22"
            ).fetchone()
            if (
                marker is None
                or str(marker["name"]) != PRIVATE_SCHEMA22_MIGRATION_NAME
                or connection.execute(
                    "SELECT 1 FROM schema_migrations WHERE version > 22 LIMIT 1"
                ).fetchone()
                is not None
            ):
                raise _unreadable_project_state()
            _validate_schema22_owned_contract(connection)
        elif version == PRIVATE_SCHEMA21_VERSION:
            marker = connection.execute(
                "SELECT name FROM schema_migrations WHERE version = 21"
            ).fetchone()
            if (
                marker is None
                or str(marker["name"]) != PRIVATE_SCHEMA21_MIGRATION_NAME
                or connection.execute(
                    "SELECT 1 FROM schema_migrations WHERE version > 21 LIMIT 1"
                ).fetchone()
                is not None
            ):
                raise _unreadable_project_state()
            _validate_schema21_owned_contract(connection)
        elif schema_objects_inconsistent_with_version(connection, version):
            raise _unreadable_project_state()
        return _validate_current_evidence_schema_contracts(connection, version)


def _validate_current_evidence_schema_contracts(
    connection: sqlite3.Connection,
    version: int,
    *,
    _owned_contract: _Schema33OwnedValidation | None = None,
) -> int:
    # This closed read-only call chain never changes transactions or DDL. The
    # schema-33 result is invalidated by its caller on every exit, not retained
    # by a connection or handed to later row validation/publication stages.
    try:
        _validate_completion_history_structure(connection)
        _validate_evidence_ledger_schema_contract(connection, _owned_contract=_owned_contract)
        _validate_completion_evidence_bundle_schema_contract(connection, _owned_contract=_owned_contract)
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc
    return version


@dataclass(frozen=True)
class _CurrentSchemaAdmission:
    version: int
    runner_graph: _ValidatedRunnerGraph | None


def _validate_current_schema_structure(
    connection: sqlite3.Connection,
    *,
    review_task: tuple[str, str] | None = None,
    operation_local: bool = False,
) -> _CurrentSchemaAdmission:
    """Validate admitted rows, with completion's explicit review-only scope."""
    from task_governance_tool.debug_log import aggregate
    with aggregate(_validate_current_schema_structure, unit='items') as measurement:
        measurement.mark('local' if operation_local else 'full_scan')

        version = _validate_current_schema_contract(connection)
        runner_graph = None
        if version >= 34:
            from task_governance_tool.viewer_projection_repository import read_state, validate_all_rows
            if operation_local:
                for project in connection.execute("SELECT project_id FROM project_meta"):
                    read_state(connection, project[0])
            else:
                validate_all_rows(connection)
        if not operation_local and version == PRIVATE_SCHEMA20_VERSION:
            validate_current_schema20_admitted_rows(connection)
        elif not operation_local and version in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, PRIVATE_SCHEMA21_VERSION, PRIVATE_SCHEMA22_VERSION}:
            runner_graph = validate_current_schema21_admitted_rows(connection)
        if not operation_local and version in {24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
            from task_governance_tool.task_ownership import validate_storage_rows
            validate_storage_rows(connection)
        if not operation_local or review_task is not None:
            _validate_review_storage_rows(connection, version, review_task=review_task)
        if not operation_local and version in {28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
            from task_governance_tool.schema_task_event_notes import validate_note_rows
            validate_note_rows(connection)
        return _CurrentSchemaAdmission(version, runner_graph)


def _validate_review_storage_rows(connection, version, *, review_task=None) -> None:
    """Validate review relations in one admitted global or selected scope."""
    if version in {25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
        from task_governance_tool.review_session_repository import read_bindings
        if review_task is None:
            read_bindings(connection)
        else:
            cursor = connection.execute(
                "SELECT review_receipt_id, project_id FROM review_receipts WHERE task_id=?",
                (review_task[1],),
            )
            while rows := cursor.fetchmany(COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE):
                if any(type(row[0]) is not str or row[1] != review_task[0] for row in rows):
                    raise evidence_ledger_inconsistent()
                read_bindings(connection, receipt_ids={row[0] for row in rows})
    _validate_collected_review_storage_rows(connection, version, review_task=review_task)


def _validate_collected_review_storage_rows(connection, version, *, review_task=None) -> None:
    """Collected-source and judgment admission, separate from session bindings."""
    if version in {30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
        from task_governance_tool.review_answer_repository import validate_storage_rows
        from task_governance_tool.review_continuation_repository import validate_judgment_storage
        validate_storage_rows(connection, review_task=review_task)
        validate_judgment_storage(connection, review_task=review_task)


def validate_task_review_storage(connection, *, project_id, task_id, source_schema_version) -> None:
    """Selected detail keeps complete own review admission in its existing snapshot."""
    _validate_review_storage_rows(connection, source_schema_version, review_task=(project_id, task_id))


def _validate_current_project_rows(
    connection: sqlite3.Connection,
    project_id: str,
    *,
    full_audit: bool = True,
) -> None:
    if read_project_maintenance(connection, project_id) is None:
        raise _unreadable_project_state()
    if read_viewer_maintenance(connection, project_id) is None:
        raise _unreadable_project_state()
    try:
        evidence = read_evidence_projection_state(
            connection,
            project_id=project_id,
        )
        if not full_audit:
            return
        cycle_count = connection.execute(
            "SELECT COUNT(*) FROM task_completion_cycles WHERE project_id = ?",
            (project_id,),
        ).fetchone()[0]
        if type(cycle_count) is not int or evidence.source_generation != cycle_count:
            raise evidence_ledger_inconsistent()
    except StorageError as exc:
        if exc.code == "database_busy":
            raise
        raise _unreadable_project_state() from exc


@admission_scope
def validate_current_database_structure(
    connection: sqlite3.Connection,
    project_id: str,
    *,
    review_task_id: str | None = None,
    operation_local: bool = False,
    _full_project_audit: bool | None = None,
) -> int:
    """Require complete current-schema rows without checking a caller basis."""
    admitted = _validate_current_schema_structure(
        connection, review_task=(project_id, review_task_id) if review_task_id is not None else None,
        operation_local=operation_local,
    )
    _validate_current_project_rows(connection, project_id,
        full_audit=not operation_local if _full_project_audit is None else _full_project_audit)
    return admitted.version


def validate_current_database_binding(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> None:
    """Require one current binding to match the resolver-owned caller basis."""
    binding = read_project_binding_state(connection)
    _validate_target_binding(binding, target)


def validate_current_database(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
    *,
    review_task_id: str | None = None,
    operation_local: bool = False,
) -> int:
    """Require the supported schema and matching project without migrating."""
    return _admit_current_database(
        connection, target, review_task_id=review_task_id,
        operation_local=operation_local,
    ).version


@admission_scope
def _admit_current_database(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
    *,
    review_task_id: str | None = None,
    operation_local: bool = False,
) -> _CurrentSchemaAdmission:
    """Retain admission values only for the immediate read-only composition."""
    admitted = _validate_current_schema_structure(
        connection,
        review_task=(target.project.project_id, review_task_id) if review_task_id is not None else None,
        operation_local=operation_local,
    )
    binding = read_project_binding_state(connection)
    _validate_target_binding(binding, target)
    _validate_current_project_rows(connection, binding.project_id, full_audit=not operation_local)
    return admitted


def capture_current_evidence_projection(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> _RenderedProjection:
    """Fully admit and render one query-only snapshot without exporting proof."""
    from task_governance_tool.evidence_validation_repository import (
        _capture_evidence_projection,
    )

    if (
        not connection.in_transaction
        or connection.execute("PRAGMA query_only").fetchone()[0] != 1
    ):
        raise evidence_ledger_inconsistent()
    admitted = _admit_current_database(connection, target)
    return _capture_evidence_projection(
        connection, project_id=target.project.project_id,
        _validated_runner_graph=admitted.runner_graph,
    )


@admission_scope
def _validate_current_task_read_database(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> int:
    """Validate schema, binding, and project rows for one Task-local read."""

    version = _validate_current_schema_contract(connection)
    binding = read_project_binding_state(connection)
    _validate_target_binding(binding, target)
    _validate_current_project_rows(connection, binding.project_id, full_audit=False)
    return version


def validate_managed_backup_source_database(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> int:
    """Validate the stable v11 backup repository on a migration source."""
    version = current_schema_version(connection)
    if version == SCHEMA_VERSION:
        return validate_current_database(connection, target)
    if version < 11 or version > SCHEMA_VERSION:
        raise StorageError(
            "migration_required",
            "managed backup state requires schema version 11 or newer",
        )
    if missing_migration_versions(connection, version):
        raise StorageError(
            "migration_required",
            "managed backup migration history is incomplete",
        )
    if schema_objects_inconsistent_with_version(connection, version):
        raise StorageError(
            "migration_required",
            "managed backup source schema is inconsistent with its declared version",
        )
    existing_project_id = read_project_meta_id(connection)
    if existing_project_id is None:
        raise StorageError(
            "migration_required",
            "database project metadata is missing; run setup to repair",
        )
    if existing_project_id != target.project.project_id:
        raise StorageError(
            "project_mismatch",
            "task database belongs to a different project",
        )
    if read_project_maintenance(connection, existing_project_id) is None:
        raise StorageError(
            "migration_required",
            "database project maintenance state is missing; run setup to repair",
        )
    return version


def connect_initialized(
    target: DatabaseTarget,
    *,
    managed_backup_source: bool = False,
    review_task_id: str | None = None,
    operation_local: bool = False,
    no_wait: bool = False,
) -> sqlite3.Connection:
    """Open a current, project-matching database without taking a write lock."""
    from .review_effect_scope import task_effect_is_held

    no_wait = no_wait or task_effect_is_held()
    validate_operational_journal_state(target.db_path)
    if not target.db_path.exists():
        raise StorageError(
            "db_not_initialized",
            "project state is not set up; run setup first",
        )
    try:
        connection = (connect_existing(target.db_path, timeout=0) if no_wait
                      else connect_existing(target.db_path))
    except sqlite3.Error as exc:
        if not target.db_path.exists():
            raise StorageError(
                "db_not_initialized",
                "project state is not set up; run setup first",
            ) from exc
        raise operational_sqlite_error(
            exc,
            fallback_message="could not open database",
        ) from exc
    try:
        if managed_backup_source:
            validate_managed_backup_source_database(connection, target)
        elif review_task_id is None and not operation_local:
            validate_current_database(connection, target)
        else:
            validate_current_database(connection, target, review_task_id=review_task_id, operation_local=operation_local)
    except sqlite3.Error as exc:
        connection.close()
        raise operational_sqlite_error(
            exc,
            fallback_message="could not inspect database",
        ) from exc
    except Exception:
        connection.close()
        raise
    return connection


def begin_initialized_write(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
    *,
    managed_backup_source: bool = False,
    review_task_id: str | None = None,
    operation_local: bool = False,
) -> None:
    """Acquire the short writer transaction and revalidate its database owner."""
    if connection.in_transaction:
        raise StorageError(
            "internal_error",
            "write transaction was acquired before preflight completed",
        )
    try:
        connection.execute("BEGIN IMMEDIATE")
        if managed_backup_source:
            validate_managed_backup_source_database(connection, target)
        elif review_task_id is None and not operation_local:
            validate_current_database(connection, target)
        else:
            validate_current_database(connection, target, review_task_id=review_task_id, operation_local=operation_local)
    except sqlite3.Error as exc:
        connection.rollback()
        raise operational_sqlite_error(
            exc,
            fallback_message="could not start database write",
        ) from exc
    except Exception:
        connection.rollback()
        raise


def _connect_validated_readonly(
    target: DatabaseTarget,
    *,
    validator: Callable[[sqlite3.Connection, DatabaseTarget], object],
    deadline: float | None = None,
) -> sqlite3.Connection:
    """Open one read-only transaction under the supplied storage boundary."""

    try:
        connection = (connect_readonly(target.db_path) if deadline is None
                      else connect_readonly(target.db_path, timeout=0.05))
    except StorageError:
        raise
    except sqlite3.Error as exc:
        if not target.db_path.exists():
            raise StorageError(
                "db_not_initialized",
                "project state is not set up; run setup first",
            ) from exc
        raise operational_sqlite_error(
            exc,
            fallback_message="could not open database",
            readonly=True,
        ) from exc
    try:
        if deadline is not None:
            from time import monotonic
            connection.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
            if monotonic() >= deadline:
                raise StorageError("database_busy", "numerical collection budget exhausted")
        validator(connection, target)
        if deadline is not None and monotonic() >= deadline:
            raise StorageError("database_busy", "numerical collection budget exhausted")
    except Exception as exc:
        abort_read_connection(connection, exc, rollback=True)
        if isinstance(exc, sqlite3.Error):
            raise operational_sqlite_error(
                exc, fallback_message="could not inspect database", readonly=True,
            ) from exc
        raise
    return connection


def connect_initialized_readonly(
    target: DatabaseTarget,
    *,
    managed_backup_source: bool = False,
    deadline: float | None = None,
    review_task_id: str | None = None,
    operation_local: bool = False,
) -> sqlite3.Connection:
    """Open a validated read, optionally limiting completion review admission."""

    return _connect_validated_readonly(
        target,
        validator=(
            validate_managed_backup_source_database
            if managed_backup_source
            else validate_current_database if review_task_id is None and not operation_local
            else lambda connection, target: validate_current_database(
                connection, target, review_task_id=review_task_id,
                operation_local=operation_local,
            )
        ),
        deadline=deadline,
    )


def connect_initialized_task_readonly(
    target: DatabaseTarget,
) -> sqlite3.Connection:
    """Open one schema-valid read transaction for selected-Task validation."""

    return _connect_validated_readonly(
        target,
        validator=_validate_current_task_read_database,
    )






def _validate_snapshot_database_state(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> tuple[int, tuple[sqlite3.Row, ...] | None]:
    """Revalidate schema and project identity inside a viewer read transaction."""
    query_only = int(connection.execute("PRAGMA query_only").fetchone()[0])
    if not connection.in_transaction or query_only != 1:
        raise StorageError(
            "internal_error",
            "viewer snapshot requires an active query-only transaction",
        )

    version = current_schema_version(connection)
    if version < VIEWER_MIN_SOURCE_SCHEMA_VERSION or version > SCHEMA_VERSION:
        raise StorageError(
            "migration_required",
            (
                f"database schema version {version} is not supported by "
                "Viewer snapshot version 4"
            ),
        )
    if missing_migration_versions(connection, version):
        raise StorageError(
            "migration_required",
            "database migration history is incomplete",
        )
    if schema_objects_inconsistent_with_version(connection, version):
        raise StorageError(
            "migration_required",
            "database schema is inconsistent with its declared version",
        )
    # Compose current admission here, not in a separate capture preflight.
    # The complete ledger below already validates global session bindings.
    # No proof or caller-controlled bypass leaves this fixed read call chain.
    current_admitted = version == SCHEMA_VERSION
    if current_admitted:
        validate_current_database(connection, target, operation_local=True)
    if version == PRIVATE_SCHEMA20_VERSION:
        validate_current_schema20_admitted_rows(connection)
    validated_task_rows: tuple[sqlite3.Row, ...] | None = None
    if version >= 15:
        try:
            if not current_admitted:
                _validate_completion_history_structure(connection)
            if version >= 18:
                validated_task_rows = (
                    _validate_evidence_ledger_storage_with_task_rows(connection)
                )
        except StorageError as exc:
            if exc.code == "database_busy":
                raise
            raise _unreadable_project_state() from exc

    # Validate collection structures introduced in v30 at their source version.
    _validate_collected_review_storage_rows(connection, version)
    if version in {24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
        from task_governance_tool.task_ownership import validate_storage_rows
        validate_storage_rows(connection)
    if not current_admitted and version in {25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
        from task_governance_tool.review_session_repository import read_bindings
        read_bindings(connection)

    if version in {28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40}:
        from task_governance_tool.schema_task_event_notes import validate_note_rows
        validate_note_rows(connection)
    required_tables = {
        "schema_migrations",
        "project_meta",
        "tasks",
        "task_events",
        "review_receipts",
        "review_findings",
    }
    table_rows = connection.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).fetchall()
    tables = {str(row["name"]) for row in table_rows}
    if required_tables - tables:
        raise StorageError(
            "migration_required",
            "database schema is incomplete for Viewer snapshot version 4",
        )

    from task_governance_tool.tasks import VIEWER_TASK_FIELDS

    task_columns = {
        str(row["name"])
        for row in connection.execute("PRAGMA table_info(tasks)").fetchall()
    }
    if set(VIEWER_TASK_FIELDS) - task_columns:
        raise StorageError(
            "migration_required",
            "database task schema is incomplete for Viewer snapshot version 4",
        )
    receipt_columns = {
        str(row["name"])
        for row in connection.execute("PRAGMA table_info(review_receipts)").fetchall()
    }
    required_receipt_columns = {
        "review_receipt_id",
        "task_id",
        "project_id",
        "reviewer_key",
        "receipt_kind",
        "verdict",
        "target_kind",
        "target_value",
        "target_generation",
        "summary",
        "user_approved",
        "created_at",
    }
    if version >= 6:
        required_receipt_columns.add("target_base_revision")
    if required_receipt_columns - receipt_columns:
        raise StorageError(
            "migration_required",
            "database review schema is incomplete for Viewer snapshot version 4",
        )

    if current_admitted:
        existing_project_id = target.project.project_id
    elif version >= 14:
        binding = read_project_binding_state(connection)
        _validate_target_binding(binding, target)
        existing_project_id = binding.project_id
    else:
        existing_project_id = read_project_meta_id(connection)
        if existing_project_id is None:
            raise StorageError(
                "migration_required",
                "database project metadata is missing",
            )
    if existing_project_id != target.project.project_id:
        raise StorageError(
            "project_mismatch",
            "task database belongs to a different project",
        )
    return version, validated_task_rows


def validate_snapshot_database(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> int:
    """Revalidate one Viewer source while preserving the legacy int result."""

    version, _ = _validate_snapshot_database_state(connection, target)
    return version


def validate_snapshot_database_for_viewer(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> ViewerSnapshotDatabaseValidation:
    """Validate a Viewer source and issue one current Evidence Task proof."""

    version, task_rows = _validate_snapshot_database_state(connection, target)
    if version not in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 18, 19, 20, 21, PRIVATE_SCHEMA22_VERSION}:
        return ViewerSnapshotDatabaseValidation(source_schema_version=version)
    if task_rows is None:
        raise _unreadable_project_state()

    savepoint_name = f"taskgov_viewer_batch_{secrets.token_hex(16)}"
    if _VIEWER_TASK_BATCH_SAVEPOINT_PATTERN.fullmatch(savepoint_name) is None:
        raise _unreadable_project_state()
    try:
        data_version = connection.execute("PRAGMA data_version").fetchone()[0]
        if type(data_version) is not int or data_version < 0:
            raise _unreadable_project_state()
        connection.execute(f"SAVEPOINT {savepoint_name}")
    except sqlite3.Error as exc:
        raise stored_task_sqlite_error(exc) from exc
    task_ids = tuple(row["task_id"] for row in task_rows)
    task_count = len(task_rows)
    return ViewerSnapshotDatabaseValidation(
        source_schema_version=version,
        validated_task_batch=_register_validated_viewer_task_batch(
            connection,
            project_id=target.project.project_id,
            source_schema_version=version,
            task_ids=task_ids,
            task_count=task_count,
            data_version=data_version,
            savepoint_name=savepoint_name,
        ),
    )


def _consume_validated_viewer_task_batch(
    connection: sqlite3.Connection,
    batch: _ValidatedViewerTaskBatch,
    *,
    project_id: str,
    source_schema_version: int,
    task_rows: list[sqlite3.Row],
) -> None:
    """Consume one exact current Evidence proof after the Viewer Task query."""

    if type(batch) is not _ValidatedViewerTaskBatch:
        raise _unreadable_project_state()
    with _VIEWER_TASK_BATCH_ISSUANCE_LOCK:
        registered = _VIEWER_TASK_BATCH_ISSUANCES.pop(id(batch), None)
    if registered is None or registered[0]() is not batch:
        raise _unreadable_project_state()
    issuance = registered[1]
    try:
        query_only = int(connection.execute("PRAGMA query_only").fetchone()[0])
        data_version = connection.execute("PRAGMA data_version").fetchone()[0]
        task_ids = tuple(row["task_id"] for row in task_rows)
        task_project_ids = tuple(row["project_id"] for row in task_rows)
    except (IndexError, KeyError, TypeError, sqlite3.Error) as exc:
        if isinstance(exc, sqlite3.Error):
            raise stored_task_sqlite_error(exc) from exc
        raise _unreadable_project_state() from exc
    if (
        type(issuance.project_id) is not str
        or not issuance.project_id
        or type(issuance.source_schema_version) is not int
        or type(issuance.task_ids) is not tuple
        or any(type(task_id) is not str for task_id in issuance.task_ids)
        or type(issuance.task_count) is not int
        or issuance.task_count < 0
        or type(issuance.data_version) is not int
        or issuance.data_version < 0
        or type(issuance.savepoint_name) is not str
        or _VIEWER_TASK_BATCH_SAVEPOINT_PATTERN.fullmatch(issuance.savepoint_name)
        is None
        or issuance.connection is not connection
        or not connection.in_transaction
        or query_only != 1
        or type(data_version) is not int
        or data_version != issuance.data_version
        or source_schema_version not in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 18, 19, 20, 21, PRIVATE_SCHEMA22_VERSION}
        or issuance.source_schema_version != source_schema_version
        or type(project_id) is not str
        or not project_id
        or issuance.project_id != project_id
        or len(task_rows) != issuance.task_count
        or any(type(task_id) is not str for task_id in task_ids)
        or any(value != project_id for value in task_project_ids)
        or tuple(sorted(task_ids)) != issuance.task_ids
    ):
        raise _unreadable_project_state()
    try:
        connection.execute(f"RELEASE SAVEPOINT {issuance.savepoint_name}")
    except sqlite3.Error as exc:
        raise stored_task_sqlite_error(exc) from exc


def count_tasks(connection: sqlite3.Connection, project_id: str) -> dict[str, int]:
    from task_governance_tool.selection import count_next_tasks

    counts = empty_counts()
    counts["active"] = int(
        connection.execute(
            """
            SELECT COUNT(*) AS count
              FROM tasks
             WHERE project_id = ?
               AND status IN ('ready', 'in_progress', 'paused', 'blocked', 'review_pending')
            """,
            (project_id,),
        ).fetchone()["count"]
    )
    for status, key in (
        ("paused", "paused"),
        ("blocked", "blocked"),
        ("review_pending", "review_pending"),
        ("done", "done"),
    ):
        counts[key] = int(
            connection.execute(
                "SELECT COUNT(*) AS count FROM tasks WHERE project_id = ? AND status = ?",
                (project_id, status),
            ).fetchone()["count"]
        )
    counts["next_actionable"] = count_next_tasks(connection, project_id)
    counts["handoff_pending"] = int(
        connection.execute(
            """
            SELECT COUNT(*) AS count
              FROM handoff_records
             WHERE project_id = ?
               AND state = 'pending_handoff'
            """,
            (project_id,),
        ).fetchone()["count"]
    )
    return counts


def read_backup_preview_task_ids(
    connection: sqlite3.Connection, project_id: str,
) -> tuple[str, ...] | None:
    """Project only IDs from the pinned, validated recovery snapshot."""
    try:
        return tuple(row[0] for row in connection.execute(
            "SELECT task_id FROM tasks WHERE project_id = ? ORDER BY task_id",
            (project_id,),
        ))
    except sqlite3.Error:
        # An unavailable folder preview is neither an empty project nor a
        # reason to change core recovery selection.
        return None


@_reuse_read_integrity
def read_setup_state(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> SetupStorageState:
    try:
        version = current_schema_version(connection)
        if version == 0:
            return SetupStorageState(
                schema_version=None,
                needs_initialize=True,
                needs_migration=False,
                maintenance_enabled=False,
                backup_interval_minutes=None,
                backup_generations=None,
                task_ids=(),
            )
        if version > SCHEMA_VERSION:
            raise StorageError(
                "schema_too_new",
                "task database schema is newer than this taskgov version",
            )
        if missing_migration_versions(connection, version):
            raise StorageError(
                "project_state_unreadable",
                "project state could not be read safely",
            )
        if schema_objects_inconsistent_with_version(connection, version):
            raise StorageError(
                "project_state_unreadable",
                "project state could not be read safely",
            )
        if not table_exists(connection, "project_meta"):
            raise StorageError(
                "project_state_unreadable",
                "project state could not be read safely",
            )
        if version >= 14:
            binding = read_project_binding_state(connection)
            _validate_target_binding(binding, target)
            existing_project_id = binding.project_id
        else:
            existing_project_id = read_project_meta_id(connection)
            if existing_project_id is None:
                raise StorageError(
                    "project_state_unreadable",
                    "project state could not be read safely",
                )
        if version < 14 and existing_project_id != target.project.project_id:
            raise StorageError(
                "project_mismatch",
                "task database belongs to a different project",
            )
        validated_task_rows = None
        if version == PRIVATE_SCHEMA20_VERSION:
            validate_current_schema20_admitted_rows(connection)
        elif version == PRIVATE_SCHEMA21_VERSION:
            validated_task_rows = _validate_schema21_storage_with_task_rows(connection)
        elif version == PRIVATE_SCHEMA22_VERSION:
            validated_task_rows = _validate_schema22_storage_with_task_rows(connection)
        elif version == 23:
            from task_governance_tool.schema_verification_declaration import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 40:
            from task_governance_tool.schema_collection_task_indexes import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 39:
            from task_governance_tool.schema_verification_procedures import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 38:
            from task_governance_tool.schema_integrated_subject import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 37:
            from task_governance_tool.schema_evidence_reference_index import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 36:
            from task_governance_tool.schema_viewer_finding_index import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 35:
            from task_governance_tool.schema_runner_lookup_indexes import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 34:
            from task_governance_tool.schema_viewer_projection import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 33:
            from task_governance_tool.schema_own_review_indexes import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 32:
            from task_governance_tool.schema_session_slot_index import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 31:
            from task_governance_tool.schema_criterion_link_collector import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 30:
            from task_governance_tool.schema_review_answers import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 29:
            from task_governance_tool.schema_review_continuation import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 28:
            from task_governance_tool.schema_task_event_notes import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 27:
            from task_governance_tool.schema_session_slot_reacquisition import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 26:
            from task_governance_tool.schema_session_slot import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 25:
            from task_governance_tool.schema_review_sessions import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        elif version == 24:
            from task_governance_tool.schema_task_ownership import _validate_storage_with_task_rows
            validated_task_rows = _validate_storage_with_task_rows(connection)
        from task_governance_tool.stored_task_validation import validate_stored_task_rows

        if validated_task_rows is None:
            try:
                task_rows = connection.execute(
                    "SELECT * FROM tasks ORDER BY task_id"
                ).fetchall()
            except sqlite3.Error as exc:
                raise stored_task_sqlite_error(exc) from exc
            validate_stored_task_rows(
                task_rows,
                connection=connection,
                source_schema_version=version,
                expected_project_id=target.project.project_id,
            )
        elif any(row["project_id"] != target.project.project_id for row in validated_task_rows):
            raise _unreadable_project_state()
        else:
            task_rows = validated_task_rows
        if version == SCHEMA_VERSION and validated_task_rows is None:
            try:
                validate_completion_cycle_storage(connection)
                validate_evidence_ledger_storage(connection)
            except StorageError as exc:
                if exc.code == "database_busy":
                    raise
                raise _unreadable_project_state() from exc
        maintenance = None
        if version >= 10:
            maintenance_missing = {
                item
                for item in required_schema_objects_missing(connection)
                if item == "table:project_maintenance"
                or item
                == "trigger:trg_project_maintenance_enabled_at_immutable"
                or item.startswith("column:project_maintenance.")
            }
            if maintenance_missing:
                raise StorageError(
                    "project_state_unreadable",
                    "project state could not be read safely",
                )
            maintenance = read_project_maintenance(
                connection,
                target.project.project_id,
            )
            if maintenance is None:
                raise StorageError(
                    "project_state_unreadable",
                    "project state could not be read safely",
                )
        if version < SCHEMA_VERSION:
            return SetupStorageState(
                schema_version=version,
                needs_initialize=False,
                needs_migration=True,
                task_ids=tuple(row["task_id"] for row in task_rows),
                maintenance_enabled=bool(
                    maintenance is not None and maintenance.enabled
                ),
                backup_interval_minutes=(
                    maintenance.backup_interval_minutes
                    if maintenance is not None
                    else None
                ),
                backup_generations=(
                    maintenance.backup_generations
                    if maintenance is not None
                    else None
                ),
            )
        if required_schema_objects_missing(connection):
            raise StorageError(
                "project_state_unreadable",
                "project state could not be read safely",
            )
        if maintenance is None:
            raise StorageError(
                "project_state_unreadable",
                "project state could not be read safely",
            )
        if (
            read_viewer_maintenance(
                connection,
                target.project.project_id,
            )
            is None
        ):
            raise StorageError(
                "project_state_unreadable",
                "project state could not be read safely",
            )
        return SetupStorageState(
            schema_version=version,
            needs_initialize=False,
            needs_migration=False,
            task_ids=tuple(row["task_id"] for row in task_rows),
            maintenance_enabled=maintenance.enabled,
            backup_interval_minutes=maintenance.backup_interval_minutes,
            backup_generations=maintenance.backup_generations,
        )
    except sqlite3.Error as exc:
        raise operational_sqlite_error(
            exc,
            fallback_message="project state could not be read safely",
        ) from exc


def inspect_setup_state(target: DatabaseTarget) -> SetupStorageState:
    validate_operational_journal_state(target.db_path)
    if not target.db_path.exists():
        return SetupStorageState(
            schema_version=None,
            needs_initialize=True,
            needs_migration=False,
            maintenance_enabled=False,
            backup_interval_minutes=None,
            backup_generations=None,
            task_ids=(),
        )
    try:
        with closing(connect_readonly(target.db_path)) as connection:
            return read_setup_state(connection, target)
    except sqlite3.Error as exc:
        raise operational_sqlite_error(
            exc,
            fallback_message="project state could not be read safely",
        ) from exc


def read_doctor_state(
    connection: sqlite3.Connection,
    target: DatabaseTarget,
) -> DoctorStorageState:
    setup_state = read_setup_state(connection, target)
    if setup_state.needs_initialize:
        raise StorageError("setup_required", "project state is not set up")
    if setup_state.needs_migration:
        raise StorageError(
            "migration_required",
            "task database requires setup migration",
        )
    maintenance = read_project_maintenance(
        connection,
        target.project.project_id,
    )
    if maintenance is None:
        raise StorageError(
            "project_state_unreadable",
            "project state could not be read safely",
        )
    viewer = read_viewer_maintenance(
        connection,
        target.project.project_id,
    )
    if viewer is None:
        raise StorageError(
            "project_state_unreadable",
            "project state could not be read safely",
        )
    evidence = read_evidence_projection_state(
        connection,
        project_id=target.project.project_id,
    )
    return DoctorStorageState(
        schema_version=setup_state.schema_version,
        project_code="ready" if maintenance.enabled else "setup_required",
        task_counts=count_tasks(connection, target.project.project_id),
        maintenance=maintenance,
        viewer=viewer,
        evidence=evidence,
    )


def _is_exact_empty_completion_history_database(db_path: Path) -> bool:
    """Recognize only the exact unbound schema-construction interval."""
    if db_path.is_symlink() or not db_path.is_file():
        return False
    try:
        with closing(connect_readonly(db_path)) as connection:
            version = current_schema_version(connection)
            if (
                version not in {23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 15, 16, 17, 18, 19, 20, 21, PRIVATE_SCHEMA22_VERSION}
                or missing_migration_versions(connection, version)
                or schema_objects_inconsistent_with_version(connection, version)
            ):
                return False
            _validate_completion_history_structure(connection)
            if version == 40:
                from .schema_collection_task_indexes import validate_owned_contract
                validate_owned_contract(connection)
            elif version == 39:
                from .schema_verification_procedures import validate_owned_contract
                validate_owned_contract(connection)
            elif version == 38:
                from .schema_integrated_subject import validate_owned_contract
                validate_owned_contract(connection)
            object_counts = {
                str(row["type"]): int(row["count"])
                for row in connection.execute(
                    """
                    SELECT type, COUNT(*) AS count
                      FROM sqlite_master
                     WHERE name NOT GLOB 'sqlite_*'
                     GROUP BY type
                    """
                ).fetchall()
            }
            expected_object_counts = {
                kind: sum(introduced <= version for introduced in inventory.values())
                for kind, inventory in (
                    ("table", _SCHEMA_TABLE_INTRODUCED_VERSION),
                    ("index", _SCHEMA_INDEX_INTRODUCED_VERSION),
                    ("trigger", _SCHEMA_TRIGGER_INTRODUCED_VERSION),
                )
            }
            if object_counts != expected_object_counts:
                return False
            if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                return False
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                return False
            tables = [
                str(row["name"])
                for row in connection.execute(
                    """
                    SELECT name
                      FROM sqlite_master
                     WHERE type = 'table'
                       AND name NOT GLOB 'sqlite_*'
                     ORDER BY name
                    """
                ).fetchall()
            ]
            for table_name in tables:
                if table_name == "schema_migrations":
                    continue
                if int(
                    connection.execute(
                        f'SELECT COUNT(*) FROM "{table_name}"'
                    ).fetchone()[0]
                ):
                    return False
            return (
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM schema_migrations"
                    ).fetchone()[0]
                )
                == version
            )
    except (OSError, sqlite3.Error, StorageError):
        return False


def _initialize_database_with_identity(
    target: DatabaseTarget,
    *,
    identity_scheme: str,
    binding_reason: str,
    binding_timestamp: str | None = None,
    setup_backup: MigrationBackupMetadata | None = None,
    managed_backups: tuple[MigrationBackupMetadata, ...] = (),
    fail_stage: str | None = None,
) -> InitResult:
    created = not target.db_path.exists()
    project_identity_preexisting = False
    try:
        validate_operational_journal_state(target.db_path)
        target.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect(target.db_path)) as connection:
            with connection:
                if table_exists(connection, "project_meta"):
                    project_rows = connection.execute(
                        "SELECT project_id FROM project_meta ORDER BY project_id"
                    ).fetchall()
                    if len(project_rows) > 1:
                        raise _unreadable_project_state()
                    existing_project_id = (
                        str(project_rows[0]["project_id"])
                        if project_rows
                        else None
                    )
                    project_identity_preexisting = existing_project_id is not None
                    if existing_project_id is not None:
                        if current_schema_version(connection) >= 14:
                            existing_project_id = read_project_binding_state(
                                connection
                            ).project_id
                        else:
                            try:
                                validate_identity_project_id(
                                    existing_project_id,
                                    "legacy_path_v1",
                                )
                            except StorageError as exc:
                                raise _unreadable_project_state() from exc
                    if existing_project_id is not None and (
                        existing_project_id != target.project.project_id
                    ):
                        raise StorageError(
                            "project_mismatch",
                            "task database belongs to a different project",
                        )
                migrations_applied, warnings = apply_migrations(
                    connection,
                    setup_backup=setup_backup,
                    managed_backups=managed_backups,
                )
                ensure_project_meta(
                    connection,
                    target.project,
                    identity_scheme=identity_scheme,
                    binding_reason=binding_reason,
                    timestamp=binding_timestamp,
                    fail_stage=fail_stage,
                )
                ensure_evidence_projection_state_row(
                    connection,
                    project_id=target.project.project_id,
                )
                ensure_project_maintenance_row(
                    connection,
                    target.project.project_id,
                )
                if not project_identity_preexisting:
                    ensure_viewer_maintenance_row(
                        connection,
                        target.project.project_id,
                    )
                    if current_schema_version(connection) >= 34:
                        from task_governance_tool.viewer_projection_repository import initialize_locked
                        initialize_locked(connection, target.project.project_id)
                version = validate_current_database(connection, target)
    except StorageError:
        raise
    except OSError as exc:
        raise StorageError("internal_error", "could not prepare database path") from exc
    except sqlite3.Error as exc:
        raise operational_sqlite_error(
            exc,
            fallback_message="could not open or initialize database",
        ) from exc
    return InitResult(
        target=target,
        created=created,
        migrations_applied=migrations_applied,
        schema_version=version,
        warnings=warnings,
    )


def initialize_database(
    target: DatabaseTarget,
    *,
    setup_backup: MigrationBackupMetadata | None = None,
    managed_backups: tuple[MigrationBackupMetadata, ...] = (),
) -> InitResult:
    """Initialize the still-active M17.1 legacy production target."""
    return _initialize_database_with_identity(
        target,
        identity_scheme="legacy_path_v1",
        binding_reason="legacy_migration",
        setup_backup=setup_backup,
        managed_backups=managed_backups,
    )


def migrate_bound_database(
    target: DatabaseTarget,
    *,
    setup_backup: MigrationBackupMetadata | None = None,
    managed_backups: tuple[MigrationBackupMetadata, ...] = (),
) -> InitResult:
    """Migrate an existing bound database without changing its identity scheme."""

    try:
        with closing(connect(target.db_path)) as connection:
            version = current_schema_version(connection)
            if version >= 14:
                identity_scheme = read_project_binding_state(
                    connection,
                    expected_project_id=target.project.project_id,
                ).identity_scheme
            else:
                identity_scheme = "legacy_path_v1"
    except StorageError:
        raise
    except (OSError, sqlite3.Error) as exc:
        raise _unreadable_project_state() from exc
    if identity_scheme == "legacy_path_v1":
        binding_reason = "legacy_migration"
    elif identity_scheme == "uuid_v1":
        binding_reason = "fresh_setup"
    else:
        raise _unreadable_project_state()
    return _initialize_database_with_identity(
        target,
        identity_scheme=identity_scheme,
        binding_reason=binding_reason,
        setup_backup=setup_backup,
        managed_backups=managed_backups,
    )


def initialize_uuid_database(
    target: DatabaseTarget | UnboundDatabaseTarget,
    *,
    project_id_factory: Callable[[], str] | None = None,
    clock: Callable[[], str] | None = None,
    fail_stage: str | None = None,
) -> InitResult:
    """Bind and initialize one explicitly selected, previously unbound fixed DB."""
    if isinstance(target, UnboundDatabaseTarget):
        canonical_repo = target.canonical_repo
        canonical_path_hash = target.canonical_path_hash
        display_name = target.display_name
    elif isinstance(target, DatabaseTarget):
        # Retain the M17.1 explicitly injected repository/test seam.
        canonical_repo = target.project.canonical_repo
        canonical_path_hash = target.project.canonical_path_hash
        display_name = target.project.display_name
    else:
        raise StorageError("internal_error", "fixed database target is invalid")

    db_path = Path(target.db_path)
    sidecar_paths = tuple(
        Path(f"{db_path}{suffix}") for suffix in ("-journal", "-wal", "-shm")
    )
    current_directory_existed = db_path.parent.exists()
    state_directory_existed = db_path.parent.parent.exists()
    project_state_root = Path(canonical_repo) / ".taskgov"
    supported_location = (
        # Retain the established explicitly injected repository/test seam.
        (db_path.parent.name.casefold() == "current"
         and db_path.parent.parent.name.casefold() == "state")
        or db_path == project_state_root / "current" / "taskgov.sqlite"
        or db_path == project_state_root / ".state-separation" / "candidate" / "taskgov.sqlite"
    )
    if (
        target.explicit_db is not True
        or not db_path.is_absolute()
        or db_path.name.casefold() != "taskgov.sqlite"
        or not supported_location
    ):
        raise StorageError("internal_error", "fixed database target is invalid")
    try:
        db_path.lstat()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise StorageError(
            "internal_error",
            "fixed database target could not be inspected",
        ) from exc
    else:
        raise StorageError(
            "internal_error",
            "fixed database target is already initialized",
        )
    if any(os.path.lexists(path) for path in sidecar_paths):
        raise StorageError(
            "internal_error",
            "fixed database target is already initialized",
        )

    factory = project_id_factory or (lambda: uuid.uuid4().hex)
    raw_project_id = factory()
    if not isinstance(raw_project_id, str) or not re.fullmatch(
        r"[0-9a-f]{32}",
        raw_project_id,
    ):
        raise StorageError("internal_error", "UUID project identity is invalid")
    project_id = f"tg_project_{raw_project_id}"
    validate_identity_project_id(project_id, "uuid_v1")
    binding_time = validate_utc_timestamp(
        (clock or utc_now)(),
        field="project binding time",
    )
    validate_lower_hex_64(
        canonical_path_hash,
        field="canonical path hash",
    )
    display_name = validate_project_display_name(
        sanitize_project_display_name(display_name)
    )
    uuid_project = ProjectIdentity(
        project_id=project_id,
        canonical_repo=canonical_repo,
        canonical_path_hash=canonical_path_hash,
        display_name=display_name,
    )
    uuid_target = DatabaseTarget(
        project=uuid_project,
        db_path=db_path,
        evidence_root=target.resolved_evidence_root,
        evidence_index=target.resolved_evidence_index,
        evidence_bundles=target.resolved_evidence_bundles,
        evidence_lock=target.resolved_evidence_lock,
        verification_runner_root=target.resolved_verification_runner_root,
        explicit_db=target.explicit_db,
        binding_path_hash=canonical_path_hash,
        binding_generation=1,
        skill_root=target.skill_root,
        backups_path=target.backups_path,
        viewer_path=target.viewer_path,
        viewer_projection_path=target.viewer_projection_path,
        canonical_fixed=target.canonical_fixed,
    )
    try:
        return _initialize_database_with_identity(
            uuid_target,
            identity_scheme="uuid_v1",
            binding_reason="fresh_setup",
            binding_timestamp=binding_time,
            fail_stage=fail_stage,
        )
    except Exception:
        if (
            not any(os.path.lexists(path) for path in sidecar_paths)
            and _is_exact_empty_completion_history_database(db_path)
        ):
            try:
                db_path.unlink()
            except OSError as exc:
                raise _unreadable_project_state() from exc
            for directory, existed_before in (
                (db_path.parent, current_directory_existed),
                (db_path.parent.parent, state_directory_existed),
            ):
                if not existed_before:
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
        raise


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)
