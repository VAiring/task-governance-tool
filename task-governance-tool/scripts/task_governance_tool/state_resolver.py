"""Bounded read-only resolution of the one project-local generated state.

The resolver deliberately does not create directories, initialize SQLite, acquire
artifact locks, or repair legacy state.  It establishes enough immutable context
for setup and ordinary consumers to make their separately owned decisions.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Literal
from .sqlite_admission import admission_scope, observe_retained_task_connection
from .viewer_projection_repository import ProjectionState

from task_governance_tool.strict_path import resolve_strict_path

from task_governance_tool.state_paths import (
    EVIDENCE_BUNDLE_MAX_BYTES,
    EVIDENCE_BUNDLES_DIRECTORY_NAME,
    EVIDENCE_DIRECTORY_NAME,
    EVIDENCE_INDEX_FILENAME,
    EVIDENCE_INDEX_MAX_BYTES,
    EVIDENCE_BASELINE_MAX_BYTES,
    EVIDENCE_LOCK_FILENAME,
    EVIDENCE_MAX_BUNDLE_FILES,
    PACKAGE_DEPLOYMENT_DIRECTORY_NAME,
    StatePathError,
    ValidatedFile,
    evidence_relative_file_kind,
    hash_physical_file,
    inspect_physical_directory,
    inspect_physical_file,
    path_lexically_exists,
    record_path_read_error,
)
from task_governance_tool.sqlite_connection import close_read_connection, is_confirmed_read_busy, record_sqlite_read_error
from task_governance_tool.state_separation import (
    SeparationError,
    SeparationObservation,
    SeparationRecord,
    inspect_separation,
    separation_paths,
)
from task_governance_tool.project_binding_repository import (
    read_project_binding_state,
    validate_identity_project_id,
)
from task_governance_tool.backup_metadata_repository import (
    MigrationBackupMetadata,
    read_project_maintenance,
    validate_migration_backup_metadata,
)
from task_governance_tool.viewer_metadata_repository import (
    read_viewer_maintenance,
)
from task_governance_tool.storage import (
    SCHEMA_VERSION,
    DatabaseTarget,
    DoctorStorageState,
    ProjectIdentity,
    StorageError,
    StoredTaskVerificationError,
    _physical_integrity_ok,
    _reuse_read_integrity,
    canonicalize_repo,
    connect_readonly,
    current_schema_version,
    is_sqlite_busy_or_locked,
    missing_migration_versions,
    normalized_path_for_hash,
    read_doctor_state,
    sanitize_project_display_name,
    schema_objects_inconsistent_with_version,
    table_exists,
    validate_current_database_binding,
    validate_current_database_structure,
    validate_lower_hex_64,
    validate_operational_journal_state,
    validate_schema18_19_storage_for_recovery,
    validate_schema20_storage_for_recovery,
    validate_schema21_storage_for_recovery,
    validate_schema22_storage_for_recovery,
    validate_sqlite_integer_storage_class,
    validate_stored_task_verification,
)


LayoutState = Literal["missing", "fixed_current_v1", "legacy_projects_v1"]
BindingState = Literal["unbound", "matching", "relocation_required"]

MAX_LEGACY_PROJECT_ENTRIES = 64
LEGACY_PROJECTS_SCHEMA_MAX = 14
MAX_MANAGED_BACKUP_ARTIFACTS = 21
MAX_EXTRA_ARTIFACT_BYTES = 16_777_216

# Closing a separate descriptor cancels this process's SQLite advisory locks
# on POSIX. Only Windows may hash an open database through a separate handle.
_PHYSICAL_HASH_REUSE_SUPPORTED = os.name == "nt"

_BACKUP_FILENAME = re.compile(
    r"^taskgov-backup-v1_(?P<time>\d{8}T\d{6}Z)_"
    r"(?P<token>[0-9a-f]{32})_r(?P<retention>[1-9]|1[0-9]|20)\.sqlite$"
)
_BACKUP_FILENAME_ALIAS = re.compile(_BACKUP_FILENAME.pattern, re.IGNORECASE)
_ROOT_TEMP = re.compile(r"^\.taskgov-restore-[a-z0-9_]{8}\.tmp$")
_BACKUP_TEMP = re.compile(r"^\.taskgov-backup-[a-z0-9_]{8}\.tmp$")
_VIEWER_TEMP = re.compile(r"^\.task-viewer-[a-z0-9_]{8}\.tmp$")
_KNOWN_RESOLVER_ERRORS = frozenset(
    {
        "database_busy",
        "migration_required",
        "project_mismatch",
        "project_state_unreadable",
        "schema_too_new",
        "setup_restore_failed",
        "unsupported_journal_mode",
    }
)


def backup_validation_path(backups: Path) -> Path:
    """The fixed, derived record directory beneath a resolved backup root."""
    return backups / "validation"


@dataclass(frozen=True)
class CanonicalStatePaths:
    """Generated paths with the physical Skill retained separately."""

    skill_root: Path = field(repr=False)
    state_root: Path = field(repr=False)
    transition_lock: Path = field(repr=False)
    fixed_root: Path = field(repr=False)
    database: Path = field(repr=False)
    backups: Path = field(repr=False)
    viewer: Path = field(repr=False)
    evidence_root: Path = field(repr=False)
    evidence_index: Path = field(repr=False)
    evidence_bundles: Path = field(repr=False)
    evidence_lock: Path = field(repr=False)
    verification_runner_root: Path = field(repr=False)
    legacy_projects: Path = field(repr=False)

    @property
    def package_deployment_root(self) -> Path:
        """Operational package publication data, outside recoverable state."""
        return self.state_root / PACKAGE_DEPLOYMENT_DIRECTORY_NAME

    @property
    def package_deployment(self) -> Path:
        return self.package_deployment_root / "pending"

    @property
    def protection(self) -> Path:
        """Explicit captures, excluded from ordinary rotation and restoration."""
        return self.state_root / "protection"

    @property
    def sqlite_diagnostics(self) -> Path:
        """Opt-in local logs are outside the recoverable current-state tree."""
        return self.state_root / "diagnostics" / "sqlite"

    @property
    def viewer_projection(self) -> Path:
        return self.fixed_root / "viewer" / "task-projection.json"

    @property
    def debug_logs(self) -> Path:
        """Separately enabled daily diagnostics, outside recoverable state."""
        return self.state_root / "diagnostics" / "logger"

    @property
    def backup_runtime(self) -> Path:
        """Bounded operational state; never a recovery source."""
        return self.backups / "runtime"

    @property
    def backup_validation(self) -> Path:
        return backup_validation_path(self.backups)

    @property
    def usage_database(self) -> Path:
        return self.fixed_root / "taskgov-usage.sqlite"

    @property
    def usage_root(self) -> Path:
        return self.fixed_root / "usage"

    @property
    def review_wait_root(self) -> Path:
        return self.fixed_root / "review-wait"

    @property
    def review_effects_root(self) -> Path:
        return self.fixed_root / "review-effects"

    def review_effect_task_prefix(self, project_id: str, task_id: str) -> Path:
        from .task_values import validate_task_id

        task_id = validate_task_id(task_id)
        key = hashlib.sha256(f"{project_id}\0{task_id}".encode("ascii")).hexdigest()
        return self.review_effects_root / key

    def review_effect_restore_marker(self, project_id: str) -> Path:
        key = hashlib.sha256(project_id.encode("ascii")).hexdigest()
        return self.review_effects_root / f"restore-{key}.dirty"

    def review_wait_store(self, automation_id: str) -> Path:
        """One permanent association per reservation; caller text is never a path."""
        if (type(automation_id) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", automation_id)):
            raise ValueError("invalid_automation_id")
        digest = hashlib.sha256(automation_id.encode("ascii")).hexdigest()
        return self.review_wait_root / (digest + ".sqlite")

    def review_wait_request_store(self, parent_id: str, task_id: str) -> Path:
        """One serialized request history per parent/Task, separate from timers."""
        from uuid import UUID
        from .task_values import validate_task_id
        if type(parent_id) is not str or str(UUID(parent_id)) != parent_id:
            raise ValueError("invalid_parent_id")
        validate_task_id(task_id)
        digest = hashlib.sha256((parent_id + ":" + task_id).encode("ascii")).hexdigest()
        return self.review_wait_root / ("request-" + digest + ".sqlite")

    def review_finalization_store(self, parent_id: str, task_id: str, generation: int) -> Path:
        """One immutable handoff intent per parent/Task/target generation."""
        request = self.review_wait_request_store(parent_id, task_id)
        if type(generation) is not int or not 1 <= generation < 2**63:
            raise ValueError("invalid_target_generation")
        return request.with_name("finalize-" + request.stem.removeprefix("request-") + f"-{generation}.sqlite")

    def review_finalization_driver_lock(self, parent_id: str, task_id: str, generation: int) -> Path:
        journal = self.review_finalization_store(parent_id, task_id, generation)
        return journal.with_suffix(".driver.lock")

    def review_preparation_store(self, parent_id: str, task_id: str, generation: int) -> Path:
        """Ready physical handoff locations; never a caller-selected state path."""
        finalization = self.review_finalization_store(parent_id, task_id, generation)
        return finalization.with_name("preparation-" + finalization.name.removeprefix("finalize-"))

    def review_commit_subject(self, binding_digest: str) -> Path:
        """Immutable proposed subject for one exact parent, execution and staged target."""
        if type(binding_digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", binding_digest):
            raise ValueError("invalid_subject_binding")
        return self.review_wait_root / ("subject-" + binding_digest + ".json")

    def delegated_verification_store(self, parent_id: str, task_id: str, generation: int) -> Path:
        """One execution offer per original parent, Task and proposed target generation."""
        finalization = self.review_finalization_store(parent_id, task_id, generation)
        return finalization.with_name("verification-" + finalization.name.removeprefix("finalize-"))

    def prior_delegated_verification_generations(self, parent_id: str, task_id: str, before: int, *,
                                                include_sidecars: bool = False) -> tuple[int, ...]:
        """Find earlier offers, optionally including evidence of an orphaned journal."""
        offers, _, _ = self._prior_delegated_generations(parent_id, task_id, before, include_sidecars=include_sidecars)
        return offers

    def prior_delegated_operation_generations(self, parent_id: str, task_id: str, before: int, *, names=None):
        """Find original offers and other retained operational state for the exact parent and Task."""
        offers, related, _ = self.delegated_operation_inventory(parent_id, task_id, before, names=names)
        return offers, related

    def delegated_operation_inventory(self, parent_id: str, task_id: str, before: int, *, names=None,
                                      include_boundary=False):
        """Group selected offers, related generations and source journals from one name inventory."""
        return self._prior_delegated_generations(parent_id, task_id, before, include_sidecars=True,
                                                 include_related=True, names=names, include_boundary=include_boundary)

    def _prior_delegated_generations(self, parent_id, task_id, before, *, include_sidecars, include_related=False,
                                     names=None, include_boundary=False):
        current = self.delegated_verification_store(parent_id, task_id, before)
        last = before if include_boundary else before - 1
        if last == 0:
            return (), (), {}
        family, _, _ = current.stem.rpartition("-")
        suffix = r"(?:-(?:wal|shm|journal))?" if include_sidecars else ""
        generation_pattern = r"-([1-9][0-9]{0,18})"
        name = re.compile(re.escape(family) + generation_pattern + r"\.sqlite" + suffix)
        related = None
        if include_related:
            key = re.escape(family.removeprefix("verification-"))
            simple = r"(?:finalize|preparation|recovered-verification|continuation)-" + key + generation_pattern
            scoped = r"(?:answers|review-launch)-" + key + generation_pattern + r"-[0-9a-f]{64}"
            related = re.compile(r"(?:" + simple + "|" + scoped + r")\.sqlite" + suffix)
        offers, other, sources = set(), set(), {}
        for entry in self.review_wait_names() if names is None else names:
            match = name.fullmatch(entry)
            if match is not None and (generation := int(match[1])) <= last:
                offers.add(generation)
            if related is not None and (match := related.fullmatch(entry)) is not None:
                if (generation := int(match[1] or match[2])) <= last:
                    other.add(generation)
                    if match[2] is not None:
                        store = current.with_name(entry.partition(".sqlite")[0] + ".sqlite")
                        sources.setdefault(generation, set()).add(store)
        return tuple(sorted(offers, reverse=True)), tuple(sorted(other, reverse=True)), sources

    def review_wait_names(self):
        """Take only the names of the present operational directory, without creating it."""
        directory = self.review_wait_root
        if not path_lexically_exists(directory):
            return ()
        inspect_physical_directory(directory, root=self.fixed_root)
        with os.scandir(directory) as entries:
            return tuple(entry.name for entry in entries)

    def delegated_review_recovery_store(self, parent_id: str, task_id: str, generation: int) -> Path:
        original = self.delegated_verification_store(parent_id, task_id, generation)
        return original.with_name("recovered-" + original.name)

    def verification_entry_offer(self, call_digest: str) -> Path:
        """A bounded correlation record for one completed Desktop command."""
        if type(call_digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", call_digest):
            raise ValueError("invalid_entry_call")
        return self.review_wait_root / ("entry-" + call_digest + ".json")

    def verification_resume_observation(self, call_digest: str, *, terminal: bool) -> Path:
        offer = self.verification_entry_offer(call_digest)
        return offer.with_suffix(".result.json" if terminal else ".claim.json")

    def delegated_worker_lease(self, parent_id: str, task_id: str, generation: int, *, recovered=False) -> Path:
        locate = self.delegated_review_recovery_store if recovered else self.delegated_verification_store
        store = locate(parent_id, task_id, generation)
        return store.with_name("worker-" + store.name)

    def worker_review_launch_store(self, parent_id: str, task_id: str, generation: int,
                                  preparation_id: str) -> Path:
        collection = self.review_answer_collection_store(parent_id, task_id, generation, preparation_id)
        return collection.with_name("review-launch-" + collection.name.removeprefix("answers-"))

    def review_continuation_store(self, parent_id: str, task_id: str, generation: int) -> Path:
        """Explicit cross-store transition intent; no worker on read or restart."""
        finalization = self.review_finalization_store(parent_id, task_id, generation)
        return finalization.with_name("continuation-" + finalization.name.removeprefix("finalize-"))

    def review_answer_collection_store(self, parent_id: str, task_id: str, generation: int,
                                      preparation_id: str, continuation_id: str | None = None) -> Path:
        """One bounded collection per immutable preparation/continuation basis."""
        from .review_continuation import identifier
        finalization = self.review_finalization_store(parent_id, task_id, generation)
        if (not identifier(preparation_id, "tg_review_preparation_")
                or continuation_id is not None and not identifier(continuation_id, "tg_review_continuation_")):
            raise ValueError("invalid_review_collection_identity")
        digest = hashlib.sha256((preparation_id + ":" + (continuation_id or "initial")).encode("ascii")).hexdigest()
        return finalization.with_name("answers-" + finalization.stem.removeprefix("finalize-") + "-" + digest + ".sqlite")

    def review_source_operation_inventory(self, parent_id: str, task_id: str, generation: int):
        """Locate retained answer and launch journals, including orphan sidecars."""
        finalization = self.review_finalization_store(parent_id, task_id, generation)
        family = re.escape(finalization.stem.removeprefix("finalize-"))
        name = re.compile(r"((?:answers|review-launch)-" + family + r"-[0-9a-f]{64}\.sqlite)(?:-(?:wal|shm|journal))?")
        return {finalization.with_name(match[1]) for entry in self.review_wait_names()
                if (match := name.fullmatch(entry)) is not None}

    def review_wait_dispatch_store(self, parent_id: str) -> Path:
        """Lock-only namespace shared by this project's same-parent senders."""
        from uuid import UUID
        if type(parent_id) is not str or str(UUID(parent_id)) != parent_id:
            raise ValueError("invalid_parent_id")
        digest = hashlib.sha256(parent_id.encode("ascii")).hexdigest()
        return self.review_wait_root / ("dispatch-" + digest + ".sqlite")


@dataclass(frozen=True)
class CurrentRootObservation:
    """Current governed root values; none of them is durable identity."""

    canonical_repo: Path = field(repr=False)
    canonical_path_hash: str = field(repr=False)
    display_name: str


@dataclass(frozen=True)
class StoredProjectObservation:
    """Validated identity and binding read from one coherent database snapshot."""

    project_id: str
    identity_scheme: str
    binding_generation: int
    canonical_path_hash: str = field(repr=False)
    display_name: str
    source_schema_version: int
    binding_lineage: tuple[str, ...] = field(repr=False)
    legacy_cleanup_pending: bool = False


@dataclass(frozen=True)
class ManagedBackupObservation:
    """One validated managed backup without a publicly printable path."""

    metadata: MigrationBackupMetadata
    source_schema_version: int
    recovery_content_valid: bool
    identity: tuple[int, int, int, int] = field(repr=False)
    path: Path = field(repr=False)
    stored_project: StoredProjectObservation = field(repr=False)
    generation_rows: tuple[MigrationBackupMetadata, ...] = field(repr=False)
    maintenance_pointer: MigrationBackupMetadata | None = field(repr=False)
    viewer_projection: ProjectionState | None = field(default=None, repr=False)
    content_sha256: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class LegacySourceObservation:
    """Validated legacy-layout input reserved for setup-owned publication."""

    primary_present: bool
    source_schema_version: int
    managed_backups: tuple[ManagedBackupObservation, ...]
    recognized_entries: tuple[str, ...]
    root: Path = field(repr=False)
    source_database: Path = field(repr=False)
    source_target: DatabaseTarget = field(repr=False)
    lock_target: DatabaseTarget = field(repr=False)


@dataclass(frozen=True)
class FixedRecoveryObservation:
    """Validated fixed-layout backup selected while the primary is absent."""

    selected: ManagedBackupObservation
    managed_backups: tuple[ManagedBackupObservation, ...]


@dataclass(frozen=True)
class LayoutMigrationObservation:
    """Setup-only source and transition context; never an active target."""

    action: Literal["fresh", "migrate", "resume", "repair_barrier"]
    source: ProjectStateResolution | None = field(repr=False)
    transition: SeparationObservation = field(repr=False)


@dataclass(frozen=True)
class ProjectStateResolution:
    """One immutable resolver result shared by setup and DB-backed consumers."""

    paths: CanonicalStatePaths
    current_root: CurrentRootObservation
    layout: LayoutState
    binding: BindingState
    stored_project: StoredProjectObservation | None = None
    target: DatabaseTarget | None = field(default=None, repr=False)
    legacy_source: LegacySourceObservation | None = field(default=None, repr=False)
    fixed_recovery: FixedRecoveryObservation | None = field(
        default=None,
        repr=False,
    )
    doctor_state: DoctorStorageState | None = field(default=None, repr=False)
    read_connection: sqlite3.Connection | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    error_code: str | None = None
    layout_migration: LayoutMigrationObservation | None = field(
        default=None,
        repr=False,
    )

    @property
    def project_id(self) -> str | None:
        return (
            self.stored_project.project_id
            if self.stored_project is not None
            else None
        )

    @property
    def source_schema_version(self) -> int | None:
        return (
            self.stored_project.source_schema_version
            if self.stored_project is not None
            else None
        )


@dataclass(frozen=True)
class _FileStamp:
    device: int
    inode: int
    size: int
    modified_ns: int


class DatabaseValidationReuse:
    """One caller-owned operation's physical continuity and optional global proof.

    This stores no connection or native row observations. Each resolver call
    still opens its own read snapshot and admits current physical/layout and
    project binding state. Callers clear it when their bounded operation exits.
    """

    def __init__(self) -> None:
        self._scope: tuple | None = None
        self._validated: ValidatedFile | None = None
        self._identity: tuple[int, int] | None = None

    def clear(self) -> None:
        self._scope = None
        self._validated = None
        self._identity = None

    def _select(self, paths, current_root, transition) -> None:
        scope = (paths, current_root, transition)
        if self._scope != scope:
            self.clear()
            self._scope = scope

    def _check_identity(self, observed: _FileStamp) -> None:
        if self._identity is not None and self._identity != (
                observed.device, observed.inode):
            # A known replacement cannot continue one admitted operation, even
            # on platforms where every admission repeats full validation.
            self.clear()
            raise _ResolverFailure("project_state_unreadable")

    def _matches(self, observed: ValidatedFile) -> bool:
        return self._validated == observed

    def _record_success(self, stamp: _FileStamp, fingerprint: ValidatedFile | None) -> None:
        self._identity = (stamp.device, stamp.inode)
        self._validated = fingerprint


@dataclass(frozen=True)
class _DatabaseObservation:
    stored_project: StoredProjectObservation
    generation_rows: tuple[MigrationBackupMetadata, ...]
    maintenance_pointer: MigrationBackupMetadata | None
    stamp: _FileStamp = field(repr=False)
    recovery_content_valid: bool = True
    viewer_projection: ProjectionState | None = field(default=None, repr=False)
    content_sha256: str | None = field(default=None, repr=False)
    doctor_state: DoctorStorageState | None = field(default=None, repr=False)
    read_connection: sqlite3.Connection | None = field(
        default=None,
        repr=False,
        compare=False,
    )


@dataclass
class _ResolverFailure(Exception):
    code: str


def _state_paths_at(skill_root: Path, state_root: Path) -> CanonicalStatePaths:
    canonical_skill = Path(skill_root).expanduser().resolve(strict=False)
    fixed_root = state_root / "current"
    evidence_root = fixed_root / EVIDENCE_DIRECTORY_NAME
    return CanonicalStatePaths(
        skill_root=canonical_skill,
        state_root=state_root,
        transition_lock=state_root / "taskgov-state.lock",
        fixed_root=fixed_root,
        database=fixed_root / "taskgov.sqlite",
        backups=fixed_root / "backups",
        viewer=fixed_root / "viewer" / "task-viewer.html",
        evidence_root=evidence_root,
        evidence_index=evidence_root / EVIDENCE_INDEX_FILENAME,
        evidence_bundles=evidence_root / EVIDENCE_BUNDLES_DIRECTORY_NAME,
        evidence_lock=evidence_root / EVIDENCE_LOCK_FILENAME,
        verification_runner_root=fixed_root / "verification-runner",
        legacy_projects=state_root / "projects",
    )


def canonical_state_paths(skill_root: Path, *, repo: Path) -> CanonicalStatePaths:
    """Derive generated paths from the validated governed project root."""

    return _state_paths_at(skill_root, canonicalize_repo(repo) / ".taskgov")


def backup_runtime_target(skill_root: Path, *, repo: Path, project_id: str,
                          binding_path_hash: str, binding_generation: int) -> DatabaseTarget:
    """Reconstitute only fixed paths; the backup repository admits live identity.

    This internal child boundary does not run whole-project recovery discovery.
    Its caller must validate the attempt record and then read_control before
    capture. It cannot migrate, select a recovery candidate or infer a rebind.
    """
    paths = canonical_state_paths(skill_root, repo=repo)
    observed = observe_current_root(repo)
    if observed.canonical_path_hash != binding_path_hash:
        raise StorageError("project_relocation_required", "backup binding changed")
    from task_governance_tool.storage import ProjectIdentity
    return DatabaseTarget(
        project=ProjectIdentity(project_id, observed.canonical_repo,
                                observed.canonical_path_hash, observed.display_name),
        db_path=paths.database, explicit_db=False,
        binding_path_hash=binding_path_hash, binding_generation=binding_generation,
        skill_root=paths.skill_root, backups_path=paths.backups,
        viewer_path=paths.viewer, viewer_projection_path=paths.viewer_projection, canonical_fixed=True,
    )


def package_state_paths(skill_root: Path) -> CanonicalStatePaths:
    """Derive the retired package-state source and permanent fence location."""

    canonical_skill = Path(skill_root).expanduser().resolve(strict=False)
    return _state_paths_at(canonical_skill, canonical_skill / "state")


def observe_current_root(repo: Path) -> CurrentRootObservation:
    """Derive only binding input and display metadata from the current root."""

    canonical_repo = canonicalize_repo(repo)
    normalized = normalized_path_for_hash(canonical_repo)
    canonical_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    return CurrentRootObservation(
        canonical_repo=canonical_repo,
        canonical_path_hash=canonical_hash,
        display_name=sanitize_project_display_name(
            canonical_repo.name or "project"
        ),
    )


def consumer_error_code(resolution: ProjectStateResolution) -> str | None:
    """Map internal resolver state to the public consumer boundary."""

    if resolution.error_code is not None:
        return resolution.error_code
    if resolution.binding == "relocation_required":
        return "project_relocation_required"
    if resolution.layout_migration is not None:
        return (
            "db_not_initialized"
            if resolution.layout_migration.action == "fresh"
            else "migration_required"
        )
    if (
        resolution.layout == "fixed_current_v1"
        and resolution.source_schema_version != SCHEMA_VERSION
    ):
        return "migration_required"
    if resolution.layout == "legacy_projects_v1":
        return "migration_required"
    if resolution.layout == "missing" or resolution.fixed_recovery is not None:
        return "db_not_initialized"
    return None


def resolve_project_state(
    *,
    skill_root: Path,
    repo: Path,
    include_doctor_state: bool = False,
    retain_read_connection: bool = False,
    validation_reuse: DatabaseValidationReuse | None = None,
    review_task_id: str | None = None,
    operation_local: bool = False,
    deadline: float | None = None,
) -> ProjectStateResolution:
    """Admit activated state or report setup work without exposing old targets."""
    from task_governance_tool.debug_log import aggregate
    with aggregate(resolve_project_state, unit='items') as measurement:
        measurement.mark('local' if operation_local else 'full_scan')

        review_task_id = None if include_doctor_state else review_task_id
        operation_local = False if include_doctor_state else operation_local
        reusable = (validation_reuse if retain_read_connection and not include_doctor_state
                    and (review_task_id is None or operation_local) else None)
        if reusable is not None and operation_local:
            # Local admission keeps only the existing physical identity pin. It
            # never consumes or publishes a certificate of global validation.
            reusable._validated = None
        if validation_reuse is not None and reusable is None:
            validation_reuse.clear()
        try:
            resolution = _resolve_separated_state(
                skill_root=skill_root,
                repo=repo,
                setup_mode=False,
                include_doctor_state=include_doctor_state,
                retain_read_connection=retain_read_connection,
                validation_reuse=reusable,
                review_task_id=review_task_id,
                operation_local=operation_local,
                deadline=deadline,
            )
        except BaseException:
            if validation_reuse is not None:
                validation_reuse.clear()
            raise
        if validation_reuse is not None and (
                resolution.error_code is not None or resolution.binding != "matching"
                or resolution.target is None or resolution.read_connection is None):
            validation_reuse.clear()
        return resolution


def resolve_setup_project_state(
    *,
    skill_root: Path,
    repo: Path,
) -> ProjectStateResolution:
    """Resolve Setup with role-appropriate primary/artifact validation."""

    return _resolve_separated_state(
        skill_root=skill_root,
        repo=repo,
        setup_mode=True,
        include_doctor_state=False,
        retain_read_connection=False,
    )


def resolve_package_project_state(
    *,
    skill_root: Path,
    repo: Path,
    separation_record: SeparationRecord | None = None,
    held_locks: dict[Path, bytes] | None = None,
) -> ProjectStateResolution:
    """Deeply observe an old source for setup, including lock-held revalidation."""

    return _resolve_with_paths(
        package_state_paths(skill_root),
        observe_current_root(repo),
        include_legacy=True,
        validate_fixed_artifacts=True,
        repair_evidence_artifacts=True,
        include_doctor_state=False,
        retain_read_connection=False,
        separation_record=separation_record,
        held_locks=held_locks,
    )


def _resolve_separated_state(
    *,
    skill_root: Path,
    repo: Path,
    setup_mode: bool,
    include_doctor_state: bool,
    retain_read_connection: bool,
    validation_reuse: DatabaseValidationReuse | None = None,
    review_task_id: str | None = None,
    operation_local: bool = False,
    deadline: float | None = None,
) -> ProjectStateResolution:
    paths = canonical_state_paths(skill_root, repo=repo)
    old_paths = package_state_paths(skill_root)
    current_root = observe_current_root(repo)
    try:
        transition = inspect_separation(
            state_root=paths.state_root,
            old_database=old_paths.database,
        )
    except SeparationError as exc:
        return _error_resolution(paths, current_root, exc.code)
    except (OSError, RuntimeError, ValueError, StatePathError):
        return _error_resolution(paths, current_root, "project_state_unreadable")

    if transition.state in {"activated", "repair_barrier"}:
        reusable = validation_reuse if transition.state == "activated" else None
        if reusable is not None:
            reusable._select(paths, current_root, transition)
        resolution = _resolve_with_paths(
            paths,
            current_root,
            include_legacy=False,
            validate_fixed_artifacts=setup_mode,
            repair_evidence_artifacts=setup_mode,
            include_doctor_state=(
                include_doctor_state and transition.state == "activated"
            ),
            retain_read_connection=(
                retain_read_connection and transition.state == "activated"
            ),
            validation_reuse=reusable,
            review_task_id=(review_task_id if transition.state == "activated" and not setup_mode else None),
            operation_local=(operation_local if transition.state == "activated" and not setup_mode else False),
            deadline=deadline,
        )
        if resolution.error_code is not None:
            return resolution
        if (
            transition.record is None
            or resolution.project_id != transition.record.project_id
        ):
            if resolution.read_connection is not None:
                resolution.read_connection.close()
            return _error_resolution(paths, current_root, "project_state_unreadable")
        if transition.state == "activated":
            return resolution
        return replace(
            resolution,
            target=None,
            fixed_recovery=None,
            doctor_state=None,
            read_connection=None,
            layout_migration=LayoutMigrationObservation(
                action="repair_barrier",
                source=None,
                transition=transition,
            ),
        )

    if transition.state not in {"absent", "pending"}:
        return _error_resolution(paths, current_root, "project_state_unreadable")
    source: ProjectStateResolution | None = None
    if transition.state == "absent" or (
        transition.record is not None
        and transition.record.source_layout is not None
        and not transition.marker_matches
    ):
        source = _resolve_with_paths(
            old_paths,
            current_root,
            include_legacy=True,
            validate_fixed_artifacts=setup_mode,
            repair_evidence_artifacts=setup_mode,
            include_doctor_state=False,
            retain_read_connection=False,
            separation_record=transition.record if setup_mode else None,
        )
        if source.error_code is not None:
            return _error_resolution(paths, current_root, source.error_code)
        if transition.record is not None and (
            source.project_id != transition.record.project_id
            or source.layout != transition.record.source_layout
            or source.source_schema_version != transition.record.source_schema_version
            or source.stored_project is None
            or source.stored_project.canonical_path_hash
            != transition.record.source_path_hash
            or (
                source.stored_project.binding_generation
                if source.source_schema_version is not None
                and source.source_schema_version >= 14
                else 0
            )
            != transition.record.source_binding_generation
        ):
            return _error_resolution(paths, current_root, "project_state_unreadable")

    fresh = (
        transition.state == "absent"
        and source is not None
        and source.layout == "missing"
    )
    action = "fresh" if fresh else (
        "resume" if transition.state == "pending" else "migrate"
    )
    return ProjectStateResolution(
        paths=paths,
        current_root=current_root,
        layout=source.layout if source is not None else "missing",
        binding=source.binding if source is not None else "unbound",
        stored_project=source.stored_project if source is not None else None,
        layout_migration=LayoutMigrationObservation(
            action=action,
            source=(source if setup_mode and not fresh else None),
            transition=transition,
        ),
    )


def resolve_staged_project_state(
    *,
    stage_root: Path,
    repo: Path,
    skill_root: Path,
) -> ProjectStateResolution:
    """Validate one private fixed-layout stage without legacy fallback."""

    return _resolve_with_paths(
        _private_state_paths(stage_root, skill_root=skill_root),
        observe_current_root(repo),
        include_legacy=False,
        validate_fixed_artifacts=True,
        repair_evidence_artifacts=False,
        include_doctor_state=False,
        retain_read_connection=False,
    )


def _private_state_paths(root: Path, *, skill_root: Path) -> CanonicalStatePaths:
    fixed_root = Path(root).resolve(strict=False)
    state_root = fixed_root.parent
    evidence_root = fixed_root / EVIDENCE_DIRECTORY_NAME
    return CanonicalStatePaths(
        skill_root=Path(skill_root).expanduser().resolve(strict=False),
        state_root=state_root,
        transition_lock=state_root / "taskgov-state.lock",
        fixed_root=fixed_root,
        database=fixed_root / "taskgov.sqlite",
        backups=fixed_root / "backups",
        viewer=fixed_root / "viewer" / "task-viewer.html",
        evidence_root=evidence_root,
        evidence_index=evidence_root / EVIDENCE_INDEX_FILENAME,
        evidence_bundles=evidence_root / EVIDENCE_BUNDLES_DIRECTORY_NAME,
        evidence_lock=evidence_root / EVIDENCE_LOCK_FILENAME,
        verification_runner_root=fixed_root / "verification-runner",
        legacy_projects=state_root / "projects",
    )


def resolve_retained_source_snapshot(
    *, source_root: Path, repo: Path, skill_root: Path,
) -> ProjectStateResolution:
    """Observe setup's immutable retained DB, never select or admit active state.

    The coordinator owns the sealed complete inventory and recorded source
    basis. Its selected snapshot retains pre-publication repository rows, so
    only the normalized candidate may use the full staged backup envelope.
    """
    paths = _private_state_paths(source_root, skill_root=skill_root)
    current_root = observe_current_root(repo)
    try:
        inspect_physical_directory(Path(source_root), root=current_root.canonical_repo)
        inspect_physical_file(paths.database, root=paths.fixed_root)
        _validate_optional_regular_file(paths.transition_lock)
        validate_operational_journal_state(paths.database)
        database = _inspect_database(
            paths.database, mutable=False, classify_recovery_content=True,
        )
        if not database.recovery_content_valid:
            raise _ResolverFailure("project_state_unreadable")
        return _fixed_resolution(paths, current_root, database, fixed_recovery=None)
    except _ResolverFailure as exc:
        return _error_resolution(paths, current_root, exc.code)
    except StorageError as exc:
        return _error_resolution(paths, current_root, _storage_error_code(exc))
    except (OSError, RuntimeError, ValueError, StatePathError, sqlite3.Error):
        return _error_resolution(paths, current_root, "project_state_unreadable")


def _resolve_with_paths(
    paths: CanonicalStatePaths,
    current_root: CurrentRootObservation,
    *,
    include_legacy: bool,
    validate_fixed_artifacts: bool,
    repair_evidence_artifacts: bool,
    include_doctor_state: bool,
    retain_read_connection: bool,
    validation_reuse: DatabaseValidationReuse | None = None,
    review_task_id: str | None = None,
    operation_local: bool = False,
    deadline: float | None = None,
    separation_record: SeparationRecord | None = None,
    held_locks: dict[Path, bytes] | None = None,
) -> ProjectStateResolution:
    try:
        _validate_optional_directory(paths.state_root)
        _validate_optional_regular_file(paths.transition_lock)
        legacy_retry = (include_legacy and validate_fixed_artifacts
                        and _sealed_legacy_retirement_retry(
                            paths, current_root, separation_record, held_locks=held_locks,
                        ))
        fixed = None if legacy_retry else _resolve_fixed(
            paths,
            current_root,
            validate_artifacts=validate_fixed_artifacts,
            repair_evidence_artifacts=repair_evidence_artifacts,
            include_doctor_state=include_doctor_state,
            retain_read_connection=retain_read_connection,
            validation_reuse=validation_reuse,
            review_task_id=review_task_id,
            operation_local=operation_local,
            deadline=deadline,
        )
        if fixed is not None:
            return fixed
        if include_legacy:
            return _resolve_legacy(
                paths,
                current_root,
                setup_mode=validate_fixed_artifacts,
            )
        raise _ResolverFailure("project_state_unreadable")
    except (_ResolverFailure, SeparationError) as exc:
        return _error_resolution(paths, current_root, exc.code)
    except StorageError as exc:
        return _error_resolution(
            paths,
            current_root,
            _storage_error_code(exc),
        )
    except sqlite3.Error as exc:
        return _error_resolution(
            paths,
            current_root,
            "database_busy"
            if is_sqlite_busy_or_locked(exc)
            else "project_state_unreadable",
        )
    except (OSError, RuntimeError, ValueError, StatePathError):
        return _error_resolution(
            paths,
            current_root,
            "project_state_unreadable",
        )


def _error_resolution(
    paths: CanonicalStatePaths,
    current_root: CurrentRootObservation,
    code: str,
) -> ProjectStateResolution:
    return ProjectStateResolution(
        paths=paths,
        current_root=current_root,
        layout="missing",
        binding="unbound",
        error_code=(
            code if code in _KNOWN_RESOLVER_ERRORS else "project_state_unreadable"
        ),
    )


def _storage_error_code(exc: StorageError) -> str:
    if is_confirmed_read_busy(exc):
        return "database_busy"
    if exc.code in {
        "database_busy",
        "migration_required",
        "unsupported_journal_mode",
        "schema_too_new",
    }:
        return exc.code
    return "project_state_unreadable"


def _is_reparse(details: os.stat_result) -> bool:
    attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISLNK(details.st_mode) or bool(
        getattr(details, "st_file_attributes", 0) & attribute
    )


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        record_path_read_error(exc)
        raise _ResolverFailure("project_state_unreadable") from exc


def _stamp(path: Path) -> _FileStamp:
    details = _lstat(path)
    if (
        details is None
        or _is_reparse(details)
        or not stat.S_ISREG(details.st_mode)
    ):
        raise _ResolverFailure("project_state_unreadable")
    return _FileStamp(
        device=int(details.st_dev),
        inode=int(details.st_ino),
        size=int(details.st_size),
        modified_ns=int(details.st_mtime_ns),
    )


def _validate_optional_directory(path: Path) -> bool:
    details = _lstat(path)
    if details is None:
        return False
    if _is_reparse(details) or not stat.S_ISDIR(details.st_mode):
        raise _ResolverFailure("project_state_unreadable")
    return True


def _validate_optional_regular_file(path: Path) -> bool:
    details = _lstat(path)
    if details is None:
        return False
    if _is_reparse(details) or not stat.S_ISREG(details.st_mode):
        raise _ResolverFailure("project_state_unreadable")
    return True


def _require_contained(path: Path, parent: Path) -> None:
    try:
        resolve_strict_path(path).relative_to(resolve_strict_path(parent))
    except (OSError, RuntimeError, ValueError) as exc:
        raise _ResolverFailure("project_state_unreadable") from exc


def _sealed_legacy_retirement_retry(
    paths: CanonicalStatePaths, current_root: CurrentRootObservation,
    record: SeparationRecord | None, *, held_locks: dict[Path, bytes] | None,
) -> bool:
    """Recognize only a sealed Setup's pre-marker empty destination.

    Normal source selection never supplies this record. Do not infer ownership
    from an empty directory, or use the retained copy as a fallback source.
    Setup still validates the source/candidate DBs and repeats this under locks.
    """
    if (record is None or record.phase != "private"
            or record.source_layout != "legacy_projects_v1"
            or record.retained_digest is None or record.candidate_digest is None
            or not _validate_optional_directory(paths.fixed_root)):
        return False
    if paths != package_state_paths(paths.skill_root):
        raise SeparationError()
    inspect_physical_directory(paths.fixed_root, root=paths.state_root)
    if any(paths.fixed_root.iterdir()):
        raise SeparationError()
    from task_governance_tool.setup_state_inventory import inspect_inventory, inspect_retired_source
    from task_governance_tool.verification_runner_lifecycle import VerificationRunnerLifecycleError

    prepared = separation_paths(canonical_state_paths(
        paths.skill_root, repo=current_root.canonical_repo,
    ).state_root)
    # The existing bounded inspector verifies the sole legacy source's original
    # fingerprint and retained seal, including unexpected competing material.
    try:
        inspect_retired_source(paths.state_root, prepared.source, record, held_locks=held_locks)
        if inspect_inventory(prepared.candidate, strict=True).digest != record.candidate_digest:
            raise SeparationError()
    except VerificationRunnerLifecycleError as exc:
        raise SeparationError() from exc
    return True


def _resolve_fixed(
    paths: CanonicalStatePaths,
    current_root: CurrentRootObservation,
    *,
    validate_artifacts: bool,
    repair_evidence_artifacts: bool,
    include_doctor_state: bool,
    retain_read_connection: bool,
    validation_reuse: DatabaseValidationReuse | None = None,
    review_task_id: str | None = None,
    operation_local: bool = False,
    deadline: float | None = None,
) -> ProjectStateResolution | None:
    fixed_exists = _validate_optional_directory(paths.fixed_root)
    if not fixed_exists:
        return None
    _require_contained(paths.fixed_root, paths.state_root)
    primary_exists = _validate_optional_regular_file(paths.database)

    if primary_exists:
        database = _inspect_database(
            paths.database,
            doctor_current_root=(
                current_root if include_doctor_state else None
            ),
            mutable=True,
            retain_connection=retain_read_connection,
            consumer_current_root=(
                current_root if retain_read_connection else None
            ),
            validation_reuse=validation_reuse,
            review_task_id=review_task_id,
            operation_local=operation_local,
            deadline=deadline,
        )
        if not validate_artifacts:
            return _fixed_resolution(
                paths,
                current_root,
                database,
                fixed_recovery=None,
            )
        # A healthy authoritative primary needs physical/envelope safety only.
        # Recovery, relocation and old-layout publication still need contents.
        shallow_backups = (paths.state_root.name == ".taskgov"
            and database.stored_project.canonical_path_hash == current_root.canonical_path_hash
            and not database.stored_project.legacy_cleanup_pending)
        if shallow_backups:
            backup_files, recognized = _backup_inventory(paths.backups)
            backups = []
            backup_stamps = tuple(item.stamp for item in backup_files)
            _validate_primary_backup_inventory(backup_files, database)
        else:
            backups, recognized = _inspect_backup_directory(paths.backups)
            backup_stamps = tuple(item._database.stamp for item in backups)
        recognized.extend(_inspect_viewer_directory(paths.viewer.parent))
        _inspect_evidence_directory(
            paths.evidence_root,
            owner_root=paths.fixed_root,
            database_stamps=(
                database.stamp,
                *backup_stamps,
            ),
            allow_oversized_repair=repair_evidence_artifacts,
        )
        recognized.extend(_inspect_root_owned_entries(paths.fixed_root))
        source_size = database.stamp.size
        recognized.extend(
            _inspect_fixed_temporaries(paths, source_size=source_size)
        )
        _validate_recognized_artifacts(
            paths.fixed_root,
            recognized,
            source_size=source_size,
        )
        if not shallow_backups:
            _validate_backup_set(backups, database, primary_present=True)
            _classify_recovery_backups(backups)
        return _fixed_resolution(
            paths,
            current_root,
            database,
            fixed_recovery=None,
        )

    validate_operational_journal_state(paths.database)
    backups, recognized = _inspect_backup_directory(paths.backups, audit=include_doctor_state)
    recognized.extend(_inspect_viewer_directory(paths.viewer.parent))
    _inspect_evidence_directory(
        paths.evidence_root,
        owner_root=paths.fixed_root,
        database_stamps=tuple(item._database.stamp for item in backups),
        allow_oversized_repair=repair_evidence_artifacts,
    )
    root_owned = _inspect_root_owned_entries(paths.fixed_root)
    recognized.extend(root_owned)
    if backups:
        structural_head = backups[-1]
        if "taskgov.sqlite-journal" in root_owned:
            raise _ResolverFailure("project_state_unreadable")
        source_size = structural_head._database.stamp.size
        recognized.extend(
            _inspect_fixed_temporaries(paths, source_size=source_size)
        )
        _validate_recognized_artifacts(
            paths.fixed_root,
            recognized,
            source_size=source_size,
        )
        _validate_backup_set(
            backups,
            structural_head._database,
            primary_present=False,
        )
        backups = _classify_recovery_backups(backups)
        structural_head = backups[-1]
        if (
            structural_head.stored_project.canonical_path_hash
            != current_root.canonical_path_hash
        ):
            raise _ResolverFailure("project_state_unreadable")
        eligible = [
            item
            for item in backups
            if (
                item._database.recovery_content_valid
                and _same_recovery_binding(
                    item.stored_project,
                    structural_head.stored_project,
                )
            )
        ]
        if not eligible:
            raise _ResolverFailure(
                "setup_restore_failed"
                if validate_artifacts
                else "project_state_unreadable"
            )
        selected = eligible[-1]
        destination_target = _database_target(
            selected.stored_project,
            current_root,
            paths.database,
            explicit_db=False,
            paths=paths,
        )
        return ProjectStateResolution(
            paths=paths,
            current_root=current_root,
            layout="fixed_current_v1",
            binding="matching",
            stored_project=selected.stored_project,
            target=destination_target,
            fixed_recovery=FixedRecoveryObservation(
                selected=selected.public,
                managed_backups=tuple(item.public for item in backups),
            ),
        )

    # An existing fixed destination without a primary or usable recovery
    # generation is residue, not authorization to initialize or inspect legacy.
    raise _ResolverFailure("project_state_unreadable")


def _fixed_resolution(
    paths: CanonicalStatePaths,
    current_root: CurrentRootObservation,
    database: _DatabaseObservation,
    *,
    fixed_recovery: FixedRecoveryObservation | None,
) -> ProjectStateResolution:
    stored = database.stored_project
    binding: BindingState = (
        "matching"
        if stored.canonical_path_hash == current_root.canonical_path_hash
        else "relocation_required"
    )
    read_connection = database.read_connection
    if binding != "matching" and read_connection is not None:
        read_connection.close()
        read_connection = None
    return ProjectStateResolution(
        paths=paths,
        current_root=current_root,
        layout="fixed_current_v1",
        binding=binding,
        stored_project=stored,
        target=_database_target(
            stored,
            current_root,
            paths.database,
            explicit_db=False,
            paths=paths,
        ),
        fixed_recovery=fixed_recovery,
        doctor_state=database.doctor_state,
        read_connection=read_connection,
    )


def _resolve_legacy(
    paths: CanonicalStatePaths,
    current_root: CurrentRootObservation,
    *,
    setup_mode: bool,
) -> ProjectStateResolution:
    if not _validate_optional_directory(paths.legacy_projects):
        return _missing_resolution(paths, current_root)
    _require_contained(paths.legacy_projects, paths.state_root)
    try:
        entries: list[Path] = []
        for entry in paths.legacy_projects.iterdir():
            entries.append(entry)
            if len(entries) > MAX_LEGACY_PROJECT_ENTRIES:
                raise _ResolverFailure("project_state_unreadable")
    except OSError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc
    if not entries:
        return _missing_resolution(paths, current_root)
    if len(entries) != 1:
        raise _ResolverFailure("project_state_unreadable")

    candidate = entries[0]
    if not _validate_optional_directory(candidate):
        raise _ResolverFailure("project_state_unreadable")
    _require_contained(candidate, paths.legacy_projects)
    primary = candidate / "taskgov.sqlite"
    primary_present = _validate_optional_regular_file(primary)
    if not primary_present:
        validate_operational_journal_state(primary)
    backups_path = candidate / "backups"
    backups, recognized = _inspect_backup_directory(backups_path)
    viewer_path = candidate / "viewer"
    recognized.extend(_inspect_viewer_directory(viewer_path))
    if primary_present:
        database = _inspect_database(primary, mutable=True)
    elif backups:
        database = backups[-1]._database
    else:
        raise _ResolverFailure("project_state_unreadable")
    evidence_recognized = _inspect_evidence_directory(
        candidate / EVIDENCE_DIRECTORY_NAME,
        owner_root=candidate,
        database_stamps=(
            database.stamp,
            *(item._database.stamp for item in backups),
        ),
    )
    source_size = database.stamp.size
    root_owned = _inspect_root_owned_entries(candidate)
    if not primary_present and "taskgov.sqlite-journal" in root_owned:
        raise _ResolverFailure("project_state_unreadable")
    recognized.extend(root_owned)
    recognized.extend(
        _inspect_single_temporary(
            candidate,
            pattern=_ROOT_TEMP,
            relative_prefix="",
            source_size=source_size,
        )
    )
    _validate_recognized_artifacts(
        candidate,
        recognized,
        source_size=source_size,
    )
    recognized.extend(evidence_recognized)
    recognized.extend(
        _inspect_single_temporary(
            backups_path,
            pattern=_BACKUP_TEMP,
            relative_prefix="backups/",
            source_size=source_size,
        )
    )
    recognized.extend(
        _inspect_single_temporary(
            viewer_path,
            pattern=_VIEWER_TEMP,
            relative_prefix="viewer/",
            source_size=source_size,
        )
    )

    stored = database.stored_project
    if stored.source_schema_version > LEGACY_PROJECTS_SCHEMA_MAX:
        raise _ResolverFailure("project_state_unreadable")
    if candidate.name != stored.project_id:
        raise _ResolverFailure("project_mismatch")
    if stored.identity_scheme != "legacy_path_v1":
        raise _ResolverFailure("project_state_unreadable")
    _validate_backup_set(
        backups,
        database,
        primary_present=primary_present,
    )

    if primary_present and setup_mode:
        _classify_recovery_backups(backups)

    if not primary_present:
        backups = _classify_recovery_backups(backups)
        structural_head = backups[-1]
        database = structural_head._database
        stored = database.stored_project
        if stored.canonical_path_hash != current_root.canonical_path_hash:
            raise _ResolverFailure("project_state_unreadable")
        eligible = [
            item
            for item in backups
            if (
                item._database.recovery_content_valid
                and _same_recovery_binding(
                    item.stored_project,
                    structural_head.stored_project,
                )
            )
        ]
        if not eligible:
            raise _ResolverFailure(
                "setup_restore_failed"
                if setup_mode
                else "project_state_unreadable"
            )
        database = eligible[-1]._database
        stored = database.stored_project

    binding: BindingState = (
        "matching"
        if stored.canonical_path_hash == current_root.canonical_path_hash
        else "relocation_required"
    )
    if not primary_present and binding == "relocation_required":
        raise _ResolverFailure("project_state_unreadable")
    source_database = (
        primary
        if primary_present
        else next(
            item.path
            for item in backups
            if item._database is database
        )
    )
    source_target = _database_target(
        stored,
        current_root,
        source_database,
        explicit_db=True,
        skill_root=paths.skill_root,
        backups_path=backups_path,
        viewer_path=viewer_path / "task-viewer.html",
    )
    lock_target = _database_target(
        stored,
        current_root,
        primary,
        explicit_db=True,
        skill_root=paths.skill_root,
        backups_path=backups_path,
        viewer_path=viewer_path / "task-viewer.html",
    )
    if primary_present:
        recognized.append("taskgov.sqlite")
    return ProjectStateResolution(
        paths=paths,
        current_root=current_root,
        layout="legacy_projects_v1",
        binding=binding,
        stored_project=stored,
        legacy_source=LegacySourceObservation(
            primary_present=primary_present,
            source_schema_version=stored.source_schema_version,
            managed_backups=tuple(item.public for item in backups),
            recognized_entries=tuple(
                sorted(set(recognized), key=lambda value: value.encode("utf-8"))
            ),
            root=candidate,
            source_database=source_database,
            source_target=source_target,
            lock_target=lock_target,
        ),
    )


def _missing_resolution(
    paths: CanonicalStatePaths,
    current_root: CurrentRootObservation,
) -> ProjectStateResolution:
    return ProjectStateResolution(
        paths=paths,
        current_root=current_root,
        layout="missing",
        binding="unbound",
    )


def _database_target(
    stored: StoredProjectObservation,
    current_root: CurrentRootObservation,
    database: Path,
    *,
    explicit_db: bool,
    paths: CanonicalStatePaths | None = None,
    skill_root: Path | None = None,
    backups_path: Path | None = None,
    viewer_path: Path | None = None,
) -> DatabaseTarget:
    if paths is not None:
        skill_root = paths.skill_root
        backups_path = paths.backups
        viewer_path = paths.viewer
        evidence_root = paths.evidence_root
        evidence_index = paths.evidence_index
        evidence_bundles = paths.evidence_bundles
        evidence_lock = paths.evidence_lock
        verification_runner_root = paths.verification_runner_root
    else:
        artifact_root = (
            backups_path.parent
            if backups_path is not None
            else database.parent
        )
        evidence_root = artifact_root / EVIDENCE_DIRECTORY_NAME
        evidence_index = evidence_root / EVIDENCE_INDEX_FILENAME
        evidence_bundles = evidence_root / EVIDENCE_BUNDLES_DIRECTORY_NAME
        evidence_lock = evidence_root / EVIDENCE_LOCK_FILENAME
        verification_runner_root = artifact_root / "verification-runner"
    return DatabaseTarget(
        project=ProjectIdentity(
            project_id=stored.project_id,
            canonical_repo=current_root.canonical_repo,
            canonical_path_hash=current_root.canonical_path_hash,
            display_name=current_root.display_name,
        ),
        db_path=database,
        evidence_root=evidence_root,
        evidence_index=evidence_index,
        evidence_bundles=evidence_bundles,
        evidence_lock=evidence_lock,
        verification_runner_root=verification_runner_root,
        explicit_db=explicit_db,
        binding_path_hash=stored.canonical_path_hash,
        binding_generation=stored.binding_generation,
        skill_root=skill_root,
        backups_path=backups_path,
        viewer_path=viewer_path,
        viewer_projection_path=(paths.viewer_projection if paths is not None
                                else artifact_root / "viewer" / "task-projection.json"),
        canonical_fixed=(paths is not None),
        usage_database=paths.usage_database if paths is not None else artifact_root / "taskgov-usage.sqlite",
        usage_root=paths.usage_root if paths is not None else artifact_root / "usage",
    )


@_reuse_read_integrity
@admission_scope
def _inspect_database(
    path: Path,
    *,
    doctor_current_root: CurrentRootObservation | None = None,
    mutable: bool = False,
    retain_connection: bool = False,
    consumer_current_root: CurrentRootObservation | None = None,
    classify_recovery_content: bool = False,
    validation_reuse: DatabaseValidationReuse | None = None,
    review_task_id: str | None = None,
    operation_local: bool = False,
    deadline: float | None = None,
    content_proof=None,
) -> _DatabaseObservation:
    from task_governance_tool.debug_log import aggregate
    with aggregate(_inspect_database, unit='bytes') as measurement:
        before = _stamp(path)
        measurement.count(before.size)
        connection: sqlite3.Connection | None = None
        recovery_content_valid = True
        fingerprint: ValidatedFile | None = None
        try:
            if deadline is None:
                connection = connect_readonly(path)
            else:
                from time import monotonic
                if monotonic() >= deadline:
                    raise _ResolverFailure("project_state_unreadable")
                connection = connect_readonly(path, timeout=0.05)
                connection.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
            if retain_connection:
                observe_retained_task_connection(connection)
            # This schema read acquires the snapshot's SQLite read lock; deferred
            # BEGIN alone would not protect the exact physical bytes below from an
            # ordinary rollback-journal writer committing during the observation.
            version = current_schema_version(connection)
            if content_proof is not None:
                from .backup_validation import ValidationRecord
                if (type(content_proof) is not ValidationRecord or not content_proof.reusable
                        or content_proof.schema != version or mutable
                        or validation_reuse is not None or not classify_recovery_content):
                    raise _ResolverFailure("project_state_unreadable")
            if version > SCHEMA_VERSION:
                raise _ResolverFailure("schema_too_new")
            if (
                version < 1
                or content_proof is None and missing_migration_versions(connection, version)
                or not table_exists(connection, "project_meta")
            ):
                raise _ResolverFailure("project_state_unreadable")
            if (
                content_proof is None and version < SCHEMA_VERSION
                and schema_objects_inconsistent_with_version(connection, version)
            ):
                raise _ResolverFailure("project_state_unreadable")
            reuse_validated = content_proof is not None
            if validation_reuse is not None and version == SCHEMA_VERSION:
                if (not connection.in_transaction
                        or connection.execute("PRAGMA query_only").fetchone()[0] != 1):
                    raise _ResolverFailure("project_state_unreadable")
                validation_reuse._check_identity(before)
                if _PHYSICAL_HASH_REUSE_SUPPORTED and not operation_local:
                    fingerprint = hash_physical_file(path, root=path.parent)
                    reuse_validated = validation_reuse._matches(fingerprint)
            measurement.mark('reused' if reuse_validated else 'revalidated')
            ordinary_current = (
                operation_local and version == SCHEMA_VERSION
                and doctor_current_root is None and not classify_recovery_content
                and content_proof is None
            )
            if not reuse_validated and not ordinary_current:
                if (not _physical_integrity_ok(connection, "quick_check")
                        or not _physical_integrity_ok(connection, "foreign_key_check")):
                    raise _ResolverFailure("project_state_unreadable")

            if version >= 14:
                stored = _read_bound_project(connection, version)
                if version == SCHEMA_VERSION and not reuse_validated:
                    validate_current_database_structure(
                        connection,
                        stored.project_id,
                        review_task_id=review_task_id,
                        _full_project_audit=not ordinary_current,
                        # Recovery's exact-schema audit below runs on this very
                        # connection/snapshot. Do not duplicate its row traversal.
                        # A matching current Doctor read below performs the exact
                        # global audit on this connection, including these rows.
                        operation_local=(operation_local or classify_recovery_content or (
                            doctor_current_root is not None
                            and stored.canonical_path_hash == doctor_current_root.canonical_path_hash
                        )),
                    )
                elif version != SCHEMA_VERSION and read_viewer_maintenance(
                    connection,
                    stored.project_id,
                ) is None:
                    raise _ResolverFailure("project_state_unreadable")
            else:
                stored = _read_legacy_project(connection, version)
                if (
                    version >= 13
                    and read_viewer_maintenance(
                        connection,
                        stored.project_id,
                    )
                    is None
                ):
                    raise _ResolverFailure("project_state_unreadable")
            if content_proof is not None and stored.project_id != content_proof.project_id:
                raise _ResolverFailure("project_state_unreadable")
            generations = _read_generation_rows(
                connection,
                stored.project_id,
                version,
            )
            pointer = _read_maintenance_pointer(
                connection,
                stored.project_id,
                version,
            )
            viewer_projection = None
            if version >= 34:
                from .viewer_projection_repository import read_state
                viewer_projection = read_state(connection, stored.project_id)
            if classify_recovery_content and content_proof is None:
                try:
                    if version == 40:
                        from task_governance_tool.schema_collection_task_indexes import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 39:
                        from task_governance_tool.schema_verification_procedures import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 38:
                        from task_governance_tool.schema_integrated_subject import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 37:
                        from task_governance_tool.schema_evidence_reference_index import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 36:
                        from task_governance_tool.schema_viewer_finding_index import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 35:
                        from task_governance_tool.schema_runner_lookup_indexes import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 34:
                        from task_governance_tool.schema_viewer_projection import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 33:
                        from task_governance_tool.schema_own_review_indexes import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 32:
                        from task_governance_tool.schema_session_slot_index import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 31:
                        from task_governance_tool.schema_criterion_link_collector import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 30:
                        from task_governance_tool.schema_review_answers import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 29:
                        from task_governance_tool.schema_review_continuation import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 28:
                        from task_governance_tool.schema_task_event_notes import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 27:
                        from task_governance_tool.schema_session_slot_reacquisition import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 26:
                        from task_governance_tool.schema_session_slot import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 25:
                        from task_governance_tool.schema_review_sessions import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 24:
                        from task_governance_tool.schema_task_ownership import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 23:
                        from task_governance_tool.schema_verification_declaration import validate_storage
                        validate_storage(connection, recovery=True)
                    elif version == 22:
                        validate_schema22_storage_for_recovery(connection)
                    elif version == 21:
                        validate_schema21_storage_for_recovery(connection)
                    elif version == 20:
                        validate_schema20_storage_for_recovery(connection)
                    elif version in {18, 19}:
                        validate_schema18_19_storage_for_recovery(connection)
                    else:
                        validate_stored_task_verification(
                            connection,
                            version,
                            stored.project_id,
                        )
                except StoredTaskVerificationError:
                    recovery_content_valid = False
            validation_root = consumer_current_root or doctor_current_root
            if version == SCHEMA_VERSION and validation_root is not None:
                validate_current_database_binding(
                    connection,
                    _database_target(
                        stored,
                        validation_root,
                        path,
                        explicit_db=False,
                    ),
                )
            doctor_state = None
            if (
                doctor_current_root is not None
                and version == SCHEMA_VERSION
                and stored.canonical_path_hash
                == doctor_current_root.canonical_path_hash
            ):
                doctor_state = read_doctor_state(
                    connection,
                    _database_target(
                        stored,
                        doctor_current_root,
                        path,
                        explicit_db=False,
                    ),
                )
        except _ResolverFailure as exc:
            busy = is_confirmed_read_busy(exc.__cause__)
            close_read_connection(connection, busy=busy)
            if busy and exc.code != "database_busy":
                raise _ResolverFailure("database_busy") from exc
            raise
        except StatePathError as exc:
            if connection is not None:
                connection.close()
            raise _ResolverFailure("project_state_unreadable") from exc
        except StorageError as exc:
            close_read_connection(connection, busy=is_confirmed_read_busy(exc))
            raise _ResolverFailure(_storage_error_code(exc)) from exc
        except sqlite3.Error as exc:
            record_sqlite_read_error(exc)
            close_read_connection(connection, busy=is_confirmed_read_busy(exc))
            raise _ResolverFailure(
                "database_busy"
                if is_sqlite_busy_or_locked(exc)
                else "project_state_unreadable"
            ) from exc
        except Exception:
            if connection is not None:
                connection.close()
            raise
        try:
            after = _stamp(path)
        except Exception:
            connection.close()
            raise
        if (
            (before.device, before.inode) != (after.device, after.inode)
            or (not mutable and after != before)
            or fingerprint is not None and (
                after.device, after.inode, after.size, after.modified_ns
            ) != (
                fingerprint.identity.device, fingerprint.identity.inode,
                fingerprint.identity.size, fingerprint.identity.modified_ns
            )
        ):
            connection.close()
            raise _ResolverFailure("project_state_unreadable")
        keep_connection = retain_connection and (version == SCHEMA_VERSION or classify_recovery_content)
        retained_connection = connection if keep_connection else None
        if not keep_connection:
            try:
                connection.close()
            except sqlite3.Error as exc:
                if is_confirmed_read_busy(exc):
                    raise _ResolverFailure("database_busy") from exc
                raise
        if validation_reuse is not None and version == SCHEMA_VERSION:
            validation_reuse._record_success(after, fingerprint)
        return _DatabaseObservation(
            stored_project=stored,
            generation_rows=generations,
            maintenance_pointer=pointer,
            doctor_state=doctor_state,
            stamp=after,
            recovery_content_valid=recovery_content_valid,
            viewer_projection=viewer_projection,
            read_connection=retained_connection,
        )


def _read_legacy_project(
    connection: sqlite3.Connection,
    version: int,
) -> StoredProjectObservation:
    rows = connection.execute(
        """
        SELECT project_id, canonical_path_hash, display_name
          FROM project_meta
         ORDER BY project_id
        """
    ).fetchall()
    if len(rows) != 1:
        raise _ResolverFailure("project_state_unreadable")
    project_id = str(rows[0]["project_id"])
    canonical_hash = str(rows[0]["canonical_path_hash"])
    try:
        validate_identity_project_id(project_id, "legacy_path_v1")
        validate_lower_hex_64(canonical_hash, field="canonical path hash")
    except StorageError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc
    return StoredProjectObservation(
        project_id=project_id,
        identity_scheme="legacy_path_v1",
        binding_generation=1,
        canonical_path_hash=canonical_hash,
        display_name=sanitize_project_display_name(
            str(rows[0]["display_name"])
        ),
        source_schema_version=version,
        binding_lineage=(canonical_hash,),
    )


def _read_bound_project(
    connection: sqlite3.Connection,
    version: int,
) -> StoredProjectObservation:
    try:
        binding = read_project_binding_state(connection)
        rows = connection.execute(
            """
            SELECT canonical_path_hash
              FROM project_path_binding_history
             WHERE project_id = ?
             ORDER BY binding_generation
            """,
            (binding.project_id,),
        ).fetchall()
    except StorageError as exc:
        raise _ResolverFailure(_storage_error_code(exc)) from exc
    lineage = tuple(str(row["canonical_path_hash"]) for row in rows)
    if len(lineage) != binding.binding_generation:
        raise _ResolverFailure("project_state_unreadable")
    return StoredProjectObservation(
        project_id=binding.project_id,
        identity_scheme=binding.identity_scheme,
        binding_generation=binding.binding_generation,
        canonical_path_hash=binding.canonical_path_hash,
        display_name=binding.display_name,
        source_schema_version=version,
        binding_lineage=lineage,
        legacy_cleanup_pending=binding.legacy_cleanup_pending,
    )


def _read_generation_rows(
    connection: sqlite3.Connection,
    project_id: str,
    version: int,
) -> tuple[MigrationBackupMetadata, ...]:
    if version < 11:
        return ()
    if not table_exists(connection, "managed_backup_generations"):
        raise _ResolverFailure("project_state_unreadable")
    rows = connection.execute(
        """
        SELECT generation_id, project_id, published_at, publication_retention
          FROM managed_backup_generations
         ORDER BY published_at, generation_id
        """
    ).fetchall()
    if len(rows) > MAX_MANAGED_BACKUP_ARTIFACTS:
        raise _ResolverFailure("project_state_unreadable")
    result: list[MigrationBackupMetadata] = []
    seen: set[str] = set()
    for row in rows:
        if str(row["project_id"]) != project_id:
            raise _ResolverFailure("project_state_unreadable")
        metadata = MigrationBackupMetadata(
            generation_id=str(row["generation_id"]),
            published_at=str(row["published_at"]),
            publication_retention=validate_sqlite_integer_storage_class(
                row["publication_retention"]
            ),
        )
        try:
            validate_migration_backup_metadata(metadata)
        except StorageError as exc:
            raise _ResolverFailure("project_state_unreadable") from exc
        if metadata.generation_id in seen:
            raise _ResolverFailure("project_state_unreadable")
        seen.add(metadata.generation_id)
        result.append(metadata)
    return tuple(result)


def _read_maintenance_pointer(
    connection: sqlite3.Connection,
    project_id: str,
    version: int,
) -> MigrationBackupMetadata | None:
    if version < 10:
        return None
    try:
        maintenance = read_project_maintenance(connection, project_id)
    except StorageError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc
    if maintenance is None:
        raise _ResolverFailure("project_state_unreadable")
    values = (
        maintenance.latest_backup_generation_id,
        maintenance.backup_last_success_at,
        maintenance.applied_backup_generations,
    )
    if values == (None, None, None):
        return None
    if any(value is None for value in values):
        raise _ResolverFailure("project_state_unreadable")
    metadata = MigrationBackupMetadata(
        generation_id=str(values[0]),
        published_at=str(values[1]),
        publication_retention=validate_sqlite_integer_storage_class(values[2]),
    )
    try:
        return validate_migration_backup_metadata(metadata)
    except StorageError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc


@dataclass(frozen=True)
class _BackupCandidate:
    metadata: MigrationBackupMetadata
    path: Path = field(repr=False)
    _database: _DatabaseObservation = field(repr=False)

    @property
    def key(self) -> tuple[str, str]:
        return (self.metadata.published_at, self.metadata.generation_id)

    @property
    def stored_project(self) -> StoredProjectObservation:
        return self._database.stored_project

    @property
    def public(self) -> ManagedBackupObservation:
        stamp = self._database.stamp
        return ManagedBackupObservation(
            metadata=self.metadata,
            source_schema_version=self.stored_project.source_schema_version,
            recovery_content_valid=self._database.recovery_content_valid,
            identity=(
                stamp.device,
                stamp.inode,
                stamp.size,
                stamp.modified_ns,
            ),
            path=self.path,
            stored_project=self.stored_project,
            generation_rows=self._database.generation_rows,
            maintenance_pointer=self._database.maintenance_pointer,
            viewer_projection=self._database.viewer_projection,
            content_sha256=self._database.content_sha256,
        )


@dataclass(frozen=True)
class _BackupFile:
    metadata: MigrationBackupMetadata
    path: Path
    stamp: _FileStamp

    @property
    def key(self):
        return self.metadata.published_at, self.metadata.generation_id


def _backup_inventory(
    directory: Path,
) -> tuple[list[_BackupFile], list[str]]:
    if not _validate_optional_directory(directory):
        return [], []
    from .backup_validation import inventory
    inventory(directory)
    candidates: list[_BackupFile] = []
    recognized: list[str] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc
    for entry in entries:
        name = entry.name
        folded_name = name.casefold()
        if any(
            folded_name.endswith(suffix)
            and _BACKUP_FILENAME_ALIAS.fullmatch(name[: -len(suffix)])
            is not None
            for suffix in ("-journal", "-wal", "-shm")
        ):
            raise _ResolverFailure("project_state_unreadable")
    for entry in entries:
        name = entry.name
        metadata = _parse_backup_filename(name)
        if metadata is not None:
            stamp = _stamp(entry)
            if entry.lstat().st_nlink != 1:
                raise _ResolverFailure("project_state_unreadable")
            candidates.append(_BackupFile(metadata, entry, stamp))
            recognized.append(f"backups/{name}")
            continue
        if name == "taskgov-backup.lock":
            _stamp(entry)
            recognized.append("backups/taskgov-backup.lock")
            continue
    if len(candidates) > MAX_MANAGED_BACKUP_ARTIFACTS:
        raise _ResolverFailure("project_state_unreadable")
    generation_ids = [item.metadata.generation_id for item in candidates]
    if len(generation_ids) != len(set(generation_ids)):
        raise _ResolverFailure("project_state_unreadable")
    candidates.sort(key=lambda item: item.key)
    return candidates, recognized


def _validate_primary_backup_inventory(files, database: _DatabaseObservation) -> None:
    """Current primary metadata, not old artifact content, owns this envelope."""
    physical = {item.metadata.generation_id: item.metadata for item in files}
    rows = {item.generation_id: item for item in database.generation_rows}
    for identity in physical.keys() & rows.keys():
        if physical[identity] != rows[identity]:
            raise _ResolverFailure("project_state_unreadable")
    if database.stored_project.source_schema_version >= 11:
        file_only, row_only = physical.keys() - rows.keys(), rows.keys() - physical.keys()
        if (len(physical.keys() | rows.keys()) > MAX_MANAGED_BACKUP_ARTIFACTS
                or len(file_only) > 1 or len(row_only) > 1 or file_only and row_only
                or database.maintenance_pointer != (database.generation_rows[-1] if rows else None)):
            raise _ResolverFailure("project_state_unreadable")
    elif database.maintenance_pointer is not None:
        pointer = database.maintenance_pointer
        if pointer.generation_id in physical and physical[pointer.generation_id] != pointer:
            raise _ResolverFailure("project_state_unreadable")
        if pointer.generation_id not in physical and not any(
                item.key > (pointer.published_at, pointer.generation_id) for item in files):
            raise _ResolverFailure("project_state_unreadable")


def _inspect_backup_directory(directory: Path, *, audit: bool = False) -> tuple[list[_BackupCandidate], list[str]]:
    from .backup_validation import inspect_artifact
    files, recognized = _backup_inventory(directory)
    candidates = []
    for item in files:
        observed = inspect_artifact(item.path, item.metadata, audit=audit)
        if observed.stamp != item.stamp:
            raise _ResolverFailure("project_state_unreadable")
        candidates.append(_BackupCandidate(item.metadata, item.path, observed))
    return candidates, recognized


def _parse_backup_filename(name: str) -> MigrationBackupMetadata | None:
    match = _BACKUP_FILENAME.fullmatch(name)
    if match is None:
        return None
    try:
        timestamp = datetime.strptime(
            match.group("time"),
            "%Y%m%dT%H%M%SZ",
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        metadata = MigrationBackupMetadata(
            generation_id=f"tg_backup_{match.group('token')}",
            published_at=timestamp,
            publication_retention=int(match.group("retention")),
        )
        return validate_migration_backup_metadata(metadata)
    except (StorageError, ValueError):
        return None


def _inspect_viewer_directory(directory: Path) -> list[str]:
    if not _validate_optional_directory(directory):
        return []
    recognized: list[str] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc
    for entry in entries:
        if entry.name in {"task-viewer.html", "task-projection.json"}:
            _stamp(entry)
            recognized.append("viewer/" + entry.name)
        elif entry.name == "taskgov-viewer.lock":
            _stamp(entry)
            recognized.append("viewer/taskgov-viewer.lock")
    return recognized


def _inspect_evidence_directory(
    directory: Path,
    *,
    owner_root: Path,
    database_stamps: tuple[_FileStamp, ...],
    allow_oversized_repair: bool = False,
) -> list[str]:
    """Validate the closed physical tree owned by Evidence projection."""

    if not _validate_optional_directory(directory):
        return []
    _require_contained(directory, owner_root)
    try:
        root_entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc

    file_paths: list[Path] = []
    for entry in root_entries:
        if entry.name == EVIDENCE_BUNDLES_DIRECTORY_NAME:
            if not _validate_optional_directory(entry):
                raise _ResolverFailure("project_state_unreadable")
            _require_contained(entry, directory)
            try:
                file_paths.extend(
                    sorted(entry.iterdir(), key=lambda item: item.name)
                )
            except OSError as exc:
                raise _ResolverFailure("project_state_unreadable") from exc
            continue
        file_paths.append(entry)

    if len(file_paths) > EVIDENCE_MAX_BUNDLE_FILES + 6:
        raise _ResolverFailure("project_state_unreadable")

    bundle_count = 0
    temporary_kinds: set[str] = set()
    database_objects = {
        (item.device, item.inode)
        for item in database_stamps
    }
    recognized: list[str] = []
    for path in file_paths:
        try:
            relative_name = path.relative_to(directory).as_posix()
        except ValueError as exc:
            raise _ResolverFailure("project_state_unreadable") from exc
        kind = evidence_relative_file_kind(relative_name)
        if kind is None:
            raise _ResolverFailure("project_state_unreadable")
        if kind == "bundle":
            bundle_count += 1
            if bundle_count > EVIDENCE_MAX_BUNDLE_FILES:
                raise _ResolverFailure("project_state_unreadable")
        elif kind in {"index_temporary", "bundle_temporary", "baseline_temporary"}:
            if kind in temporary_kinds:
                raise _ResolverFailure("project_state_unreadable")
            temporary_kinds.add(kind)

        _require_contained(path, directory)
        stamp = _stamp(path)
        if (stamp.device, stamp.inode) in database_objects:
            raise _ResolverFailure("project_state_unreadable")
        maximum = (
            1
            if kind == "lock"
            else EVIDENCE_BASELINE_MAX_BYTES
            if kind in {"baseline", "baseline_temporary"}
            else EVIDENCE_INDEX_MAX_BYTES
            if kind in {"index", "index_temporary"}
            else EVIDENCE_BUNDLE_MAX_BYTES
        )
        if stamp.size > maximum and not (
            allow_oversized_repair and kind in {"index", "bundle", "baseline"}
        ):
            raise _ResolverFailure("project_state_unreadable")
        recognized.append(
            f"{EVIDENCE_DIRECTORY_NAME}/{relative_name}"
        )
    return recognized


def _inspect_root_owned_entries(root: Path) -> list[str]:
    recognized: list[str] = []
    try:
        entries = sorted(root.iterdir(), key=lambda item: item.name)
    except OSError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc
    for entry in entries:
        if entry.name == "taskgov.sqlite-journal":
            _stamp(entry)
            recognized.append(entry.name)
    return recognized


def _inspect_fixed_temporaries(
    paths: CanonicalStatePaths,
    *,
    source_size: int,
) -> list[str]:
    recognized = _inspect_single_temporary(
        paths.fixed_root,
        pattern=_ROOT_TEMP,
        relative_prefix="",
        source_size=source_size,
    )
    recognized.extend(
        _inspect_single_temporary(
            paths.backups,
            pattern=_BACKUP_TEMP,
            relative_prefix="backups/",
            source_size=source_size,
        )
    )
    recognized.extend(
        _inspect_single_temporary(
            paths.viewer.parent,
            pattern=_VIEWER_TEMP,
            relative_prefix="viewer/",
            source_size=source_size,
        )
    )
    return recognized


def _validate_recognized_artifacts(
    root: Path,
    relative_names: list[str],
    *,
    source_size: int,
) -> None:
    maximum = source_size + MAX_EXTRA_ARTIFACT_BYTES
    lock_names = {
        "backups/taskgov-backup.lock",
        "viewer/taskgov-viewer.lock",
    }
    for relative_name in relative_names:
        path = root.joinpath(*relative_name.split("/"))
        _require_contained(path, root)
        details = _stamp(path)
        if relative_name in lock_names:
            if details.size not in {0, 1}:
                raise _ResolverFailure("project_state_unreadable")
        elif details.size > maximum:
            raise _ResolverFailure("project_state_unreadable")


def _inspect_single_temporary(
    directory: Path,
    *,
    pattern: re.Pattern[str],
    relative_prefix: str,
    source_size: int,
) -> list[str]:
    if not _validate_optional_directory(directory):
        return []
    try:
        matches = [
            entry
            for entry in directory.iterdir()
            if pattern.fullmatch(entry.name)
        ]
    except OSError as exc:
        raise _ResolverFailure("project_state_unreadable") from exc
    if len(matches) != 1:
        return []
    details = _stamp(matches[0])
    if details.size > source_size + MAX_EXTRA_ARTIFACT_BYTES:
        return []
    return [f"{relative_prefix}{matches[0].name}"]


def _metadata_key(metadata: MigrationBackupMetadata) -> tuple[str, str]:
    return (metadata.published_at, metadata.generation_id)


def _validate_candidate_repository_snapshots(
    backups: list[_BackupCandidate],
    selected: _DatabaseObservation,
) -> None:
    """Validate complete metadata identity and each repository snapshot."""

    physical_by_id = {
        item.metadata.generation_id: item.metadata for item in backups
    }
    generation_registry: dict[str, MigrationBackupMetadata] = {}

    def register(metadata: MigrationBackupMetadata) -> None:
        existing = generation_registry.get(metadata.generation_id)
        if existing is not None and existing != metadata:
            raise _ResolverFailure("project_state_unreadable")
        generation_registry[metadata.generation_id] = metadata

    for metadata in selected.generation_rows:
        register(metadata)
    if selected.maintenance_pointer is not None:
        register(selected.maintenance_pointer)
    for candidate in backups:
        observed_metadata = (
            candidate.metadata,
            *candidate._database.generation_rows,
        )
        if candidate._database.maintenance_pointer is not None:
            observed_metadata += (
                candidate._database.maintenance_pointer,
            )
        for metadata in observed_metadata:
            register(metadata)
    for index, candidate in enumerate(backups):
        database = candidate._database
        version = candidate.stored_project.source_schema_version
        rows = database.generation_rows
        pointer = database.maintenance_pointer
        if version < 10:
            if rows or pointer is not None:
                raise _ResolverFailure("project_state_unreadable")
            continue
        if version == 10:
            if rows:
                raise _ResolverFailure("project_state_unreadable")
            prior = backups[:index]
            if prior and pointer != prior[-1].metadata:
                raise _ResolverFailure("project_state_unreadable")
            if (
                not prior
                and pointer is not None
                and (
                    _metadata_key(pointer) >= candidate.key
                    or pointer.generation_id in physical_by_id
                )
            ):
                raise _ResolverFailure("project_state_unreadable")
            continue

        expected_pointer = rows[-1] if rows else None
        if pointer != expected_pointer or len(rows) > MAX_MANAGED_BACKUP_ARTIFACTS - 1:
            raise _ResolverFailure("project_state_unreadable")
        rows_by_id = {item.generation_id: item for item in rows}
        prefix_by_id = {
            item.metadata.generation_id: item.metadata
            for item in backups[: index + 1]
        }
        for generation_id in rows_by_id.keys() & physical_by_id.keys():
            if rows_by_id[generation_id] != physical_by_id[generation_id]:
                raise _ResolverFailure("project_state_unreadable")
        file_only = set(prefix_by_id) - set(rows_by_id)
        row_only = set(rows_by_id) - set(prefix_by_id)
        if (
            file_only != {candidate.metadata.generation_id}
            or len(row_only) > MAX_MANAGED_BACKUP_ARTIFACTS - 1
            or any(
                _metadata_key(rows_by_id[generation_id]) >= candidate.key
                for generation_id in row_only
            )
        ):
            raise _ResolverFailure("project_state_unreadable")


def _classify_recovery_backups(
    backups: list[_BackupCandidate],
) -> list[_BackupCandidate]:
    """Expose deferred content classification after complete set validation.

    Discovery now obtains structural and content results in one snapshot. Local
    privacy/capacity rejection remains deferred; a later structural fault wins.
    """

    classified: list[_BackupCandidate] = []
    for candidate in backups:
        if candidate._database.content_sha256 is not None:
            classified.append(candidate)
            continue
        database = _inspect_database(
            candidate.path,
            classify_recovery_content=True,
        )
        if replace(database, recovery_content_valid=True) != candidate._database:
            raise _ResolverFailure("project_state_unreadable")
        classified.append(
            _BackupCandidate(
                metadata=candidate.metadata,
                path=candidate.path,
                _database=database,
            )
        )
    return classified


def recovery_database_matches_observation(
    path: Path,
    expected: ManagedBackupObservation,
) -> bool:
    """Validate one private recovery copy against its selected source snapshot."""

    try:
        observed = _inspect_database(
            path,
            classify_recovery_content=True,
        )
    except _ResolverFailure:
        return False
    return recovery_observation_matches(observed, expected)


def recovery_observation_matches(observed: _DatabaseObservation, expected: ManagedBackupObservation) -> bool:
    """Compare source-derived relationships; copies have their own byte identity."""
    return bool(
        observed.stored_project == expected.stored_project
        and observed.generation_rows == expected.generation_rows
        and observed.maintenance_pointer == expected.maintenance_pointer
        and observed.viewer_projection == expected.viewer_projection
        and observed.recovery_content_valid
        == expected.recovery_content_valid
    )


def _same_recovery_binding(
    candidate: StoredProjectObservation,
    structural_head: StoredProjectObservation,
) -> bool:
    return (
        candidate.identity_scheme == structural_head.identity_scheme
        and candidate.binding_generation == structural_head.binding_generation
        and candidate.canonical_path_hash == structural_head.canonical_path_hash
        and candidate.binding_lineage == structural_head.binding_lineage
    )


def validate_backup_reconciliation(
    target: DatabaseTarget, backups: list[_BackupCandidate],
    *, recovery_snapshot: ManagedBackupObservation | None = None,
) -> None:
    """Check current primary/set relationships using already inspected artifacts.

    This bounded metadata read is not a certificate of mutable business rows.
    Callers retain their source admission, artifact lock and fresh effect guards.
    """
    if recovery_snapshot is not None:
        # A private copy of an older selected backup legitimately lacks later
        # generation rows. Admit that exact planned snapshot against the whole
        # recovery set before importing rows; never relax ordinary primary rules.
        if not backups or not recovery_snapshot.recovery_content_valid:
            raise _ResolverFailure("project_state_unreadable")
        head = backups[-1]._database
        _validate_backup_set(backups, head, primary_present=False)
        eligible = [item for item in backups if item._database.recovery_content_valid
                    and _same_recovery_binding(item.stored_project, head.stored_project)]
        if (not eligible or eligible[-1].metadata != recovery_snapshot.metadata
                or recovery_snapshot.stored_project.project_id != target.project.project_id
                or recovery_snapshot.content_sha256 is None
                or eligible[-1]._database.content_sha256 != recovery_snapshot.content_sha256
                or not recovery_observation_matches(eligible[-1]._database, recovery_snapshot)
                or not recovery_database_matches_observation(target.db_path, recovery_snapshot)):
            raise _ResolverFailure("project_state_unreadable")
        return
    with closing(connect_readonly(target.db_path)) as connection:
        version = current_schema_version(connection)
        stored = (_read_bound_project(connection, version) if version >= 14
                  else _read_legacy_project(connection, version))
        selected = _DatabaseObservation(stored,
            _read_generation_rows(connection, stored.project_id, version),
            _read_maintenance_pointer(connection, stored.project_id, version),
            _stamp(target.db_path))
    if stored.project_id != target.project.project_id:
        raise _ResolverFailure("project_state_unreadable")
    _validate_backup_set(backups, selected, primary_present=True)


def _validate_backup_set(
    backups: list[_BackupCandidate],
    selected: _DatabaseObservation,
    *,
    primary_present: bool,
) -> None:
    selected_project = selected.stored_project
    for backup in backups:
        project = backup.stored_project
        if (
            project.project_id != selected_project.project_id
            or project.identity_scheme != selected_project.identity_scheme
            or not _lineage_is_prefix(
                project.binding_lineage,
                selected_project.binding_lineage,
            )
        ):
            raise _ResolverFailure("project_state_unreadable")

    _validate_candidate_repository_snapshots(backups, selected)

    version = selected_project.source_schema_version
    if version >= 11:
        files_by_id = {item.metadata.generation_id: item.metadata for item in backups}
        rows_by_id = {
            item.generation_id: item for item in selected.generation_rows
        }
        for generation_id in files_by_id.keys() & rows_by_id.keys():
            if files_by_id[generation_id] != rows_by_id[generation_id]:
                raise _ResolverFailure("project_state_unreadable")
        file_only = set(files_by_id) - set(rows_by_id)
        row_only = set(rows_by_id) - set(files_by_id)
        expected_pointer = (
            selected.generation_rows[-1]
            if selected.generation_rows
            else None
        )
        if len(set(files_by_id) | set(rows_by_id)) > MAX_MANAGED_BACKUP_ARTIFACTS:
            raise _ResolverFailure("project_state_unreadable")
        if selected.maintenance_pointer != expected_pointer:
            raise _ResolverFailure("project_state_unreadable")
        if primary_present:
            if (
                len(file_only) > 1
                or len(row_only) > 1
                or (file_only and row_only)
            ):
                raise _ResolverFailure("project_state_unreadable")
        else:
            if not backups:
                raise _ResolverFailure("project_state_unreadable")
            newest = backups[-1]
            if (
                file_only != {newest.metadata.generation_id}
                or len(row_only) > 20
            ):
                raise _ResolverFailure("project_state_unreadable")
            if any(
                (
                    rows_by_id[generation_id].published_at,
                    generation_id,
                )
                >= newest.key
                for generation_id in row_only
            ):
                raise _ResolverFailure("project_state_unreadable")
        return

    if version == 10 and selected.maintenance_pointer is not None:
        pointer = selected.maintenance_pointer
        exact = next(
            (
                item
                for item in backups
                if item.metadata.generation_id == pointer.generation_id
            ),
            None,
        )
        if exact is not None and exact.metadata != pointer:
            raise _ResolverFailure("project_state_unreadable")
        if exact is None and not any(
            item.key > (pointer.published_at, pointer.generation_id)
            for item in backups
        ):
            raise _ResolverFailure("project_state_unreadable")


def _lineage_is_prefix(
    older: tuple[str, ...],
    newer: tuple[str, ...],
) -> bool:
    return len(older) <= len(newer) and older == newer[: len(older)]
