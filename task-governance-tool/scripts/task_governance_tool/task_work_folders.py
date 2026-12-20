"""Fixed, project-local work folders. Only Setup may prepare the shared root."""

from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path

from .physical_read_guards import PhysicalReadChanged, pin_windows_directory
from .project_scope import TASK_WORK_ROOT, task_folder_path, work_folder_issue
from .state_paths import (
    StatePathError, ValidatedDirectory, inspect_physical_directory, path_lexically_exists,
)


def _confirm(parent: ValidatedDirectory, *, work_root: bool) -> None:
    path = parent.path
    if not parent.identity.inode or inspect_physical_directory(path, root=Path(path.anchor)) != parent:
        raise StatePathError()
    if work_root and path_lexically_exists(path / ".git"):
        raise StatePathError()


def _require_identity(directory: ValidatedDirectory, details: os.stat_result) -> None:
    if (details.st_dev, details.st_ino) != (directory.identity.device, directory.identity.inode):
        raise StatePathError()


def _pin(stack: ExitStack, parent: ValidatedDirectory, *, work_root: bool, project_fd: int | None) -> int | None:
    """Keep the checked parent for creation. The project already covers the work root's ancestors."""
    path = parent.path
    descriptor = None
    if os.name == "nt":
        if not work_root:
            for ancestor in reversed(path.parents):
                if ancestor != ancestor.parent:
                    stack.enter_context(pin_windows_directory(ancestor))
        stack.enter_context(pin_windows_directory(path))
    else:
        # An absolute second lookup would silently discard the project handle.
        if work_root and project_fd is None:
            raise StatePathError()
        name = path.name if work_root else path
        descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=project_fd)
        stack.callback(os.close, descriptor)
        _require_identity(parent, os.fstat(descriptor))
    _confirm(parent, work_root=work_root)
    return descriptor


def _directory(path: Path, *, create: bool, parent_fd: int | None) -> tuple[str, ValidatedDirectory | None]:
    """Observe one physical directory. Never replace or remove a competing entry."""
    created = False
    if not path_lexically_exists(path):
        if not create:
            return "missing", None
        try:
            if parent_fd is None:
                path.mkdir(mode=0o700)  # Windows holds the entire physical chain against rename.
            else:
                os.mkdir(path.name, mode=0o700, dir_fd=parent_fd)
            created = True
        except FileExistsError:
            pass  # Check a concurrent creator by the same rules.
    observed = inspect_physical_directory(path, root=path.parent)
    if parent_fd is not None:
        # Existing, newly created and concurrently created entries must all
        # belong to the parent used for creation, at both levels.
        _require_identity(observed, os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False))
    if path_lexically_exists(path / ".git"):
        raise StatePathError()
    return ("created" if created else "existing"), observed


def _failure(exc: Exception) -> str:
    return "failed" if isinstance(exc, OSError) or isinstance(exc.__cause__, OSError) else "conflict"


def _prepare_children(
    project: ValidatedDirectory, root: ValidatedDirectory, rows: list[dict],
    *, read_only: bool, root_fd: int | None,
) -> None:
    for row in rows:
        # Loss of the shared parent stops this batch. A child conflict is local.
        _require_identity(project, project.path.lstat())
        _confirm(root, work_root=True)
        try:
            child = project.path / row["path"]
            row["status"], _ = _directory(child, create=not read_only, parent_fd=root_fd)
        except (OSError, StatePathError) as exc:
            row["status"] = _failure(exc)
    _confirm(root, work_root=True)


def prepare_task_folders(
    project: ValidatedDirectory, task_ids: tuple[str, ...], *, read_only: bool, prepare_root: bool,
) -> dict:
    """Use the admitted project and supplied IDs without querying the DB or listing user files."""
    tasks = [
        {"task_id": key, "path": task_folder_path(key), "status": "not_checked"}
        for key in task_ids
    ]
    report = dict(status="incomplete", root=TASK_WORK_ROOT, root_status="not_checked", error=None, tasks=tasks)
    repo = project.path
    root_check_started = False
    try:
        _confirm(project, work_root=False)
        report["error"] = work_folder_issue(repo)
        if report["error"]:
            return report
        with ExitStack() as handles:
            project_fd = None if read_only else _pin(handles, project, work_root=False, project_fd=None)
            root_check_started = True
            state, root = _directory(repo / TASK_WORK_ROOT, create=prepare_root and not read_only,
                                     parent_fd=project_fd)
            report["root_status"] = state
            if root is None:
                if not prepare_root:
                    report["error"] = "folder_unavailable"
                    return report
                for item in tasks:
                    item["status"] = "missing"
            else:
                root_fd = None if read_only else _pin(handles, root, work_root=True, project_fd=project_fd)
                _prepare_children(project, root, tasks, read_only=read_only, root_fd=root_fd)
            _confirm(project, work_root=False)
    except (OSError, StatePathError, PhysicalReadChanged) as exc:
        # Registration cannot report a defect in a root it never reached.
        # Setup also owns preparation of the root, including its parent.
        if not prepare_root and not root_check_started:
            report["error"] = "folder_unavailable"
            return report
        report["root_status"] = _failure(exc)
    outcomes = {report["root_status"], *(item["status"] for item in tasks)}
    if "failed" in outcomes:
        report["error"] = "folder_unavailable"
    elif "conflict" in outcomes:
        report["error"] = "folder_conflict"
    else:
        report["status"] = "preview" if read_only else "ready"
    return report
