"""One fail-fast project/Task fence for source effects and their admission."""

from contextlib import ExitStack, closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from secrets import token_hex
from time import monotonic, sleep

from .artifact_lock import ArtifactLockError, zero_wait_artifact_lock
from .sqlite_connection import StorageError, canonical_restore_guard, nonblocking_read_observation
from .state_paths import (StatePathError, create_exclusive_durable_file,
    create_physical_directory_exclusive, inspect_physical_directory,
    path_lexically_exists, read_physical_file_bounded, unlink_validated_file)


_MARKER_BYTES = 32
_MARKER_FORMAT = re.compile(rb"[0-9a-f]{32}")
_held_effect = ContextVar("held_review_effect", default=None)


class TaskEffectBusy(StorageError):
    def __init__(self):
        super().__init__("database_busy", "review effects are busy; run the command again later")


def _unavailable():
    return StorageError("project_state_unreadable", "could not mark review effects for reconciliation")


def _paths(target):
    from .state_resolver import canonical_state_paths

    paths = canonical_state_paths(target.skill_root, repo=Path(target.project.canonical_repo))
    if target.db_path != paths.database:
        raise _unavailable()
    return paths


def _directory(paths):
    path = paths.review_effects_root
    if not path_lexically_exists(path):
        try:
            create_physical_directory_exclusive(path, root=paths.fixed_root)
        except StatePathError:
            # Another Task may have created the shared parent first.
            if not path_lexically_exists(path):
                raise
    return inspect_physical_directory(path, root=paths.fixed_root)


def _write_marker(path, *, root):
    if path_lexically_exists(path):
        data, _ = read_physical_file_bounded(path, root=root, max_bytes=_MARKER_BYTES)
        if _MARKER_FORMAT.fullmatch(data) is None:
            raise _unavailable()
    token = token_hex(_MARKER_BYTES // 2)
    temporary = create_exclusive_durable_file(path.with_name(f".{token}.tmp"), token.encode("ascii"),
                                               root=root, max_bytes=_MARKER_BYTES)
    try:
        os.replace(temporary.path, path)
    except OSError:
        with suppress(StatePathError, OSError):
            unlink_validated_file(temporary, root=root)
        raise


@dataclass(frozen=True)
class TaskEffect:
    prefix: Path
    root: Path
    marked: set[int] = field(default_factory=set)

    def mark(self, generation):
        if type(generation) is not int or not 0 <= generation < 2**63:
            raise _unavailable()
        if generation in self.marked:
            return
        self._mark(f".{generation}.dirty")
        self.marked.add(generation)

    def mark_history(self):
        """Invalidate all prior observations when a retained effect has no provable generation."""
        self._mark(".history.dirty")

    def _mark(self, suffix):
        path = self.prefix.with_suffix(suffix)
        try:
            _write_marker(path, root=self.root)
        except (OSError, StatePathError) as exc:
            raise _unavailable() from exc


def task_effect_is_held():
    return _held_effect.get() is not None


def _require_task_effect(target, task_id):
    held = _held_effect.get()
    if held is None or held.prefix != _paths(target).review_effect_task_prefix(target.project.project_id, task_id):
        raise _unavailable()
    return held


@contextmanager
def native_intent_reservation(target, task_id):
    """Keep native eligibility stable through an operational intent commit."""
    from .storage import begin_initialized_write, connect_initialized

    if target.canonical_fixed:
        _require_task_effect(target, task_id)
    with closing(connect_initialized(target, operation_local=True, review_task_id=task_id, no_wait=True)) as connection:
        begin_initialized_write(connection, target, operation_local=True, review_task_id=task_id)
        # Closing discards the reservation. This boundary writes no native rows.
        yield connection


@contextmanager
def review_restore_guard(target, *, pin_file=False):
    """Keep an admitted read stop through file or directory descriptor release."""
    read_stop = None
    try:
        with ExitStack() as scope:
            scope.enter_context(canonical_restore_guard(target))
            if pin_file and os.name == "nt":
                # Keep the admitted core file present across journal-only
                # updates as well. The Windows descriptor denies deletion.
                from .sqlite_file_access import file_reader

                try:
                    scope.enter_context(file_reader(target.db_path))
                except OSError as exc:
                    raise _unavailable() from exc
            try:
                yield
            except Exception as exc:
                from .review_wait_runtime.review_wait_repository import classified_read_stop
                read_stop = classified_read_stop(exc)
                raise
    except OSError:
        if read_stop is not None:
            from .review_wait_runtime.review_wait_repository import unconfirmed_release
            unconfirmed_release(read_stop)
        raise


@contextmanager
def task_effect(target, task_id):
    """Acquire above source/generation leases. Nested effects borrow this Task only."""
    if not target.canonical_fixed:
        yield None
        return
    paths = _paths(target)
    prefix = paths.review_effect_task_prefix(target.project.project_id, task_id)
    held = _held_effect.get()
    if held is not None:
        if held.prefix != prefix:
            raise _unavailable()
        yield held
        return
    try:
        with review_restore_guard(target, pin_file=True), nonblocking_read_observation():
            _directory(paths)
            with zero_wait_artifact_lock(prefix.with_suffix(".lock"), require_single_link=True):
                held = TaskEffect(prefix, paths.fixed_root)
                token = _held_effect.set(held)
                try:
                    yield held
                finally:
                    _held_effect.reset(token)
    except ArtifactLockError as exc:
        if exc.contended:
            raise TaskEffectBusy() from exc
        raise _unavailable() from exc
    except StatePathError as exc:
        raise _unavailable() from exc


@contextmanager
def admit_known_result(acquire, *, contended, timeout, stopping):
    """Allow a bounded wait for admission before saving a known external result."""
    deadline = monotonic() + timeout
    with ExitStack() as scope:
        while True:
            try:
                entered = scope.enter_context(acquire())
            except Exception as exc:
                remaining = deadline - monotonic()
                if not contended(exc) or remaining <= 0 or stopping():
                    raise
                sleep(min(0.01, remaining))
                if monotonic() >= deadline or stopping():
                    raise
            else:
                break
        # A failure after this point may concern a write, not fence admission.
        yield entered


@contextmanager
def generation_effect(target, task_id, generation=None):
    """Mark before lower leases or writes. Resolve a mutable generation inside the fence."""
    with task_effect(target, task_id) as held:
        if held is not None:
            if generation is None:
                from .review_wait_runtime.review_wait_repository import preserve_resume_contention, review_read
                from .storage import connect_initialized_readonly
                from .tasks import read_internal_task

                try:
                    snapshot = connect_initialized_readonly(target, operation_local=True, review_task_id=task_id)
                except StorageError as exc:
                    # Preserve the admission stop before the CLI projects storage errors.
                    preserve_resume_contention(exc)
                    raise
                with review_read(snapshot) as connection:
                    task = read_internal_task(connection, target.project.project_id, task_id)
                if task is not None:
                    generation = task["review_target_generation"]
            if generation:
                held.mark(generation)
        yield


def mark_retiring_target(target, previous, proposed):
    """Use the native writer's qualified before/after basis under the existing Task fence."""
    generation = previous["review_target_generation"]
    if target is None or not target.canonical_fixed or generation == proposed["review_target_generation"]:
        return
    _require_task_effect(target, previous["task_id"]).mark(generation)


def mark_target_capture(target, current, generation):
    """Mark both sides of a native target replacement before persisting it."""
    if target is None or not target.canonical_fixed:
        return
    held = _require_task_effect(target, current["task_id"])
    if current["review_target_kind"]:
        held.mark(current["review_target_generation"])
    held.mark(generation)


def observe_task_effect_history(target, task_id):
    """Bind one fresh external history read through its local Task admission."""
    if not target.canonical_fixed:
        return lambda: True
    paths = _paths(target)
    prefix = paths.review_effect_task_prefix(target.project.project_id, task_id)
    restore = paths.review_effect_restore_marker(target.project.project_id)

    def read_current():
        try:
            if not path_lexically_exists(paths.review_effects_root):
                return ()
            directory = inspect_physical_directory(paths.review_effects_root, root=paths.fixed_root)
            with os.scandir(directory.path) as entries:
                names = tuple(Path(entry.path) for entry in entries
                              if entry.name.startswith(prefix.name + ".") and entry.name.endswith(".dirty"))
            if path_lexically_exists(restore):
                names += (restore,)
            current = []
            for path in sorted(names):
                raw, _ = read_physical_file_bounded(path, root=paths.fixed_root, max_bytes=_MARKER_BYTES)
                if _MARKER_FORMAT.fullmatch(raw) is None:
                    raise _unavailable()
                current.append((path, raw))
            return tuple(current)
        except (OSError, StatePathError) as exc:
            raise _unavailable() from exc

    observed = read_current()
    return lambda: read_current() == observed


def invalidate_project_effects(target):
    """Called by official restore immediately before publishing the checked DB."""
    if not target.canonical_fixed:
        return
    paths = _paths(target)
    try:
        _directory(paths)
        _write_marker(paths.review_effect_restore_marker(target.project.project_id), root=paths.fixed_root)
    except (OSError, StatePathError) as exc:
        raise _unavailable() from exc
