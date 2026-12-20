"""Explicit Setup prepares missing work folders without taking ownership of their contents."""

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tests.m14_test_support import (
    make_current_physical_install,
    repository_git_environment,
    tree_snapshot,
)
from tests.test_task_ownership import X, Y
from task_governance_tool import setup, storage, tasks, task_work_folders as folders
from task_governance_tool.state_paths import inspect_physical_directory


class _DirectoryDescriptors:
    """On Windows, model POSIX handles over real temporary directories."""

    name = "posix"
    O_DIRECTORY, O_NOFOLLOW, O_RDONLY = 1, 2, 0

    def __init__(self):
        self.paths = {}

    def _path(self, name, fd):
        if self.paths and (fd is None or Path(name).name != name):
            raise AssertionError("Expected a single name relative to the pinned parent")
        return Path(name) if fd is None else self.paths[fd] / name

    def open(self, name, flags, *, dir_fd=None):
        path = self._path(name, dir_fd)
        if flags != self.O_DIRECTORY | self.O_NOFOLLOW or path.is_symlink() or not path.is_dir():
            raise NotADirectoryError
        fd = len(self.paths) + 1
        self.paths[fd] = path
        return fd

    def stat(self, name, *, dir_fd, follow_symlinks):
        if follow_symlinks:
            raise AssertionError("Unexpected link traversal")
        return self._path(name, dir_fd).stat(follow_symlinks=follow_symlinks)

    def fstat(self, fd):
        return self.paths[fd].stat()

    def mkdir(self, name, mode, *, dir_fd):
        self._path(name, dir_fd).mkdir(mode)

    def close(self, fd):
        del self.paths[fd]


class WorkFolderBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name).resolve()
        self.project = inspect_physical_directory(self.repo)
        self.root = self.repo / "task-work"

    def prepare(self, *ids, preview=False):
        return folders.prepare_task_folders(
            self.project, ids, read_only=preview, prepare_root=True,
        )

    def test_old_ids_are_distinct_single_components_under_the_fixed_root(self):
        ids = ("A", "a", "../outside", "NUL", "x:y", "名前", "x" * 128)
        planned = self.prepare(*ids, preview=True)
        self.assertFalse(self.root.exists())
        result = self.prepare(*ids)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(list(self.root.iterdir())), len(ids))
        for plan, row in zip(planned["tasks"], result["tasks"], strict=True):
            self.assertRegex(row["path"], r"^task-work/id-[a-f0-9]{64}$")
            self.assertEqual(row, {**plan, "status": "created"})
            self.assertTrue((self.repo / row["path"]).is_dir())

    def test_conflicting_root_and_nested_repository_are_never_adopted(self):
        self.root.write_bytes(b"keep")
        self.assertEqual(self.prepare("x")["root_status"], "conflict")
        self.assertEqual(self.root.read_bytes(), b"keep")
        self.root.rename(self.repo / "saved")
        self.root.mkdir()
        (self.root / ".git").mkdir()
        conflict = self.prepare("x")
        self.assertEqual(conflict["root_status"], "conflict")
        self.assertEqual(conflict["tasks"][0]["status"], "not_checked")
        self.assertEqual(list(self.root.iterdir()), [self.root / ".git"])

    def test_linklike_parent_and_child_are_rejected_without_writing_outside(self):
        import stat
        from types import SimpleNamespace

        # Exercise Windows reparse recognition even without symlink privileges.
        self.root.mkdir()
        child = self.repo / folders.task_folder_path("x")
        child.mkdir()
        original = Path.lstat
        for obstructed, expected in ((self.root, "not_checked"), (child, "conflict")):
            def observe(path):
                if path == obstructed:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
                return original(path)

            with mock.patch.object(Path, "lstat", observe), mock.patch.object(os, "mkdir") as mkdir:
                result = self.prepare("x")
                self.assertEqual(result["error"], "folder_conflict")
                self.assertEqual(result["tasks"][0]["status"], expected)
                mkdir.assert_not_called()

    def test_failure_does_not_erase_previous_success_or_stop_the_rest(self):
        original = os.mkdir
        blocked = self.repo / folders.task_folder_path("b")

        def deny_one(path, *args, **kwargs):
            if Path(path).name == blocked.name:
                raise PermissionError("private cause")
            return original(path, *args, **kwargs)

        with mock.patch.object(os, "mkdir", deny_one):
            result = self.prepare("a", "b", "c")
        self.assertEqual([t["status"] for t in result["tasks"]], ["created", "failed", "created"])
        self.assertEqual(result["error"], "folder_unavailable")
        self.assertNotIn("private cause", str(result))
        retry = self.prepare("a", "b", "c")
        self.assertEqual([t["status"] for t in retry["tasks"]], ["existing", "created", "existing"])

    def test_project_replaced_after_admission_never_gets_a_work_root(self):
        repo = self.repo / "project"
        repo.mkdir()
        admitted = inspect_physical_directory(repo)
        repo.rename(self.repo / "old")
        repo.mkdir()
        for preview in (True, False):
            report = folders.prepare_task_folders(admitted, ("a",), read_only=preview, prepare_root=True)
            self.assertEqual(report["error"], "folder_conflict")
            self.assertEqual(report["tasks"][0]["status"], "not_checked")
            self.assertEqual(list(repo.iterdir()), [])

    def test_nested_git_appearing_after_creation_stops_the_batch(self):
        first = self.repo / folders.task_folder_path("a")
        second = self.repo / folders.task_folder_path("b")
        original = os.mkdir

        def create(path, *args, **kwargs):
            original(path, *args, **kwargs)
            if Path(path).name == first.name:
                original(self.root / ".git")

        with mock.patch.object(os, "mkdir", create):
            report = self.prepare("a", "b")
        self.assertEqual(report["error"], "folder_conflict")
        self.assertEqual(report["root_status"], "conflict")
        self.assertEqual([r["status"] for r in report["tasks"]], ["created", "not_checked"])
        self.assertTrue(first.is_dir())
        self.assertFalse(second.exists())
        (self.root / ".git").rename(self.repo / "marker")
        self.assertEqual([r["status"] for r in self.prepare("a", "b")["tasks"]], ["existing", "created"])

    def test_parent_substitution_at_mkdir_cannot_redirect_creation(self):
        self.root.mkdir()
        other = self.repo / "other"
        other.mkdir()
        retained = self.repo / "retained"
        original = os.mkdir
        child = self.repo / folders.task_folder_path("a")
        attempts = []

        def create(path, *args, **kwargs):
            if Path(path).name == child.name:
                attempts.append(path)
                if os.name == "nt":
                    with self.assertRaises(PermissionError):
                        self.root.rename(retained)
                else:
                    self.root.rename(retained)
                    self.root.symlink_to(other, target_is_directory=True)
            original(path, *args, **kwargs)

        with mock.patch.object(os, "mkdir", create):
            report = self.prepare("a", "b")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(list(other.iterdir()), [])
        if os.name == "nt":
            self.assertEqual(report["status"], "ready")
            self.assertTrue(child.is_dir())
            self.root.rename(retained)  # Handles released on exit.
        else:
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual(report["tasks"][1]["status"], "not_checked")
            self.assertTrue((retained / child.name).is_dir())

    def test_posix_work_root_stays_bound_to_the_pinned_project(self):
        # Run with native descriptors where available. Always exercise the
        # gap between admitting the project and looking up the work root.
        files = os if os.name == "posix" else _DirectoryDescriptors()
        pin = folders._pin
        for existing, prepare_root, swap in (
            (True, True, True), (True, False, True), (False, True, True),
            (False, True, False), (True, False, False),
        ):
            with self.subTest(existing=existing, prepare=prepare_root, swap=swap), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp).resolve() / "project"
                repo.mkdir()
                admitted = inspect_physical_directory(repo)
                moved = repo.with_name("original")
                root = repo / "task-work"
                if existing:
                    root.mkdir()

                def pin_and_swap(stack, parent, **kwargs):
                    fd = pin(stack, parent, **kwargs)
                    if swap and parent == admitted:
                        repo.rename(moved)
                        if files is not os:
                            files.paths[fd] = moved
                        root.mkdir(parents=True)
                    return fd

                with mock.patch.object(folders, "os", files), mock.patch.object(folders, "_pin", pin_and_swap):
                    result = folders.prepare_task_folders(
                        admitted, ("a", "b"), read_only=False, prepare_root=prepare_root,
                    )
                if files is not os:
                    self.assertEqual(files.paths, {})
                if swap:
                    self.assertEqual(list(root.iterdir()), [])
                    self.assertEqual(result["status"], "incomplete")
                    self.assertEqual([row["status"] for row in result["tasks"]], ["not_checked"] * 2)
                else:
                    self.assertEqual(result["status"], "ready")
                    self.assertEqual([row["status"] for row in result["tasks"]], ["created"] * 2)

    def test_pin_failure_keeps_preview_available_and_never_falls_back_to_a_path_write(self):
        self.root.mkdir()
        with mock.patch.object(folders, "_pin", side_effect=PermissionError) as pin:
            self.assertEqual(self.prepare("a", preview=True)["status"], "preview")
            pin.assert_not_called()
            report = self.prepare("a")
        self.assertEqual(report["error"], "folder_unavailable")
        self.assertEqual(report["tasks"][0]["status"], "not_checked")
        self.assertEqual(list(self.root.iterdir()), [])

    def test_git_query_failure_stops_folder_work_for_the_whole_batch(self):
        (self.repo / ".git").mkdir()
        with mock.patch.object(subprocess, "run", side_effect=[
            subprocess.CompletedProcess([], 0), subprocess.TimeoutExpired("git", 2),
        ]) as run:
            result = self.prepare("a", "b")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(result["error"], "git_unavailable")
        self.assertFalse(self.root.exists())


class TaskWorkFolderSetupTests(unittest.TestCase):
    def install(self, *, git=False):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = make_current_physical_install(Path(temporary.name).resolve(), git_managed=git)
        self.root = self.project.project_root / "task-work"

    def run_setup(self, *, preview=False):
        result = setup.run_setup(
            repo=str(self.project.project_root), repo_explicit=True,
            script_path=self.project.entrypoint, read_only=preview,
            backup_interval_minutes=None, backup_generations=None,
        )
        self.assertTrue(result.ok, result)
        if preview:
            self.assertEqual(result.data["completed_writes"], [])
        folders = result.data["task_folders"]
        self.assertEqual(folders["root"], "task-work")
        return folders

    def test_rejected_package_never_imports_the_missing_or_modified_folder_module(self):
        self.install()
        module = self.project.skill_root / "scripts/task_governance_tool/task_work_folders.py"
        module.rename(self.project.project_root / "original.py")
        for damage in ("missing", "modified"):
            if damage == "modified":
                module.write_text("raise RuntimeError('fixture')\n", encoding="utf-8")
            for flags in (("--read-only",), ()):
                with self.subTest(damage=damage, flags=flags):
                    result = self.project.run("setup", "--json", *flags)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    payload = json.loads(result.stdout)
                    self.assertEqual([row["code"] for row in payload["errors"]], ["package_core_modified"])
                    self.assertEqual(payload["data"]["task_folders"], {
                        "status": "not_attempted", "root": "task-work", "root_status": "not_checked",
                        "error": None, "tasks": [],
                    })
                    self.assertFalse(self.root.exists())
                    self.assertFalse(self.project.db_path.exists())

    def test_failure_after_successful_preflight_preserves_the_core_result(self):
        self.install()
        with mock.patch.object(folders, "prepare_task_folders", side_effect=ImportError("private")):
            report = self.run_setup()
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["error"], "inventory_unavailable")
        self.assertTrue(self.project.db_path.is_file())
        self.assertFalse(self.root.exists())
        self.assertEqual(self.run_setup()["root_status"], "created")

    def test_fresh_preview_and_empty_project_apply(self):
        self.install()
        before = tree_snapshot(self.project.project_root)
        self.assertEqual(self.run_setup(preview=True), {
            "status": "preview", "root": "task-work", "root_status": "missing",
            "error": None, "tasks": [],
        })
        self.assertEqual(tree_snapshot(self.project.project_root), before)
        self.assertEqual(self.run_setup(), {
            "status": "ready", "root": "task-work", "root_status": "created",
            "error": None, "tasks": [],
        })
        self.assertTrue(self.root.is_dir())
        self.assertEqual(list(self.root.iterdir()), [])

    def seed_all_states(self):
        """Use the repository writers to model Tasks predating folder creation."""
        from tests.test_viewer_incremental_scale import extend_native_history

        target = self.project.target
        ids = []
        with closing(storage.connect_initialized(target)) as connection:
            for count in (64, 37):
                with connection:
                    batch = tasks.add_tasks(connection, target.project, caller=X, task_inputs=[
                        dict(title="Same title", review_tier=0,
                             verification_not_required_reason="Isolated folder fixture")
                        for _ in range(count)
                    ])
                ids.extend(item.task["task_id"] for item in batch)

            def change(task_id, status, caller=X, **fields):
                with connection:
                    tasks.edit_task(connection, target.project, task_id, caller=caller,
                                    status=status, **fields)

            done, paused, blocked, cancelled, pending, active = ids[:6]
            change(done, "in_progress")
            extend_native_history(target, done, X, 1)
            change(paused, "in_progress")
            change(paused, "paused", pause_reason="Fixture handover")
            change(blocked, "blocked", blocked_reason="Fixture dependency")
            change(cancelled, "cancelled")
            change(pending, "in_progress", Y)
            change(pending, "review_pending", Y)
            change(active, "in_progress")
        return ids

    def test_all_states_beyond_list_limit_and_repair_preserve_material(self):
        self.install()
        self.run_setup()
        ids = self.seed_all_states()
        self.root.rmdir()
        preview = self.run_setup(preview=True)
        self.assertFalse(self.root.exists())
        self.assertCountEqual(preview["tasks"], [
            {"task_id": key, "path": f"task-work/{key}", "status": "missing"} for key in ids
        ])

        # Simulate a previous partial run with one populated folder and one obstruction.
        occupied = self.root / ids[0]
        occupied.mkdir(parents=True)
        note = occupied / "notes.txt"
        note.write_bytes(b"original")
        obstruction = self.root / ids[1]
        obstruction.write_bytes(b"keep")
        before = tree_snapshot(self.root)
        self.assertEqual(self.run_setup(preview=True)["status"], "incomplete")
        self.assertEqual(tree_snapshot(self.root), before)
        partial = self.run_setup()
        self.assertEqual(partial["status"], "incomplete")
        observed = {row["task_id"]: row["status"] for row in partial["tasks"]}
        self.assertEqual(observed, {ids[0]: "existing", ids[1]: "conflict",
                                    **dict.fromkeys(ids[2:], "created")})
        self.assertEqual(obstruction.read_bytes(), b"keep")
        self.assertEqual(note.read_bytes(), b"original")

        obstruction.rename(self.root / "preserved")
        repaired = self.run_setup()
        self.assertEqual(repaired["status"], "ready")
        self.assertEqual([item["task_id"] for item in repaired["tasks"]
                          if item["status"] == "created"], [ids[1]])
        self.assertTrue(all((self.root / key).is_dir() for key in ids))
        target = self.project.target
        with closing(storage.connect_initialized(target)) as connection:
            with connection:
                tasks.edit_task(connection, target.project, ids[5], status="ready", caller=X)
            with connection:
                tasks.edit_task(connection, target.project, ids[0], status="in_progress",
                                reopen_reason="Additional fixture work", caller=X)
            with connection:
                tasks.edit_task(connection, target.project, ids[0], title="Changed title", caller=X)
        before = tree_snapshot(self.root)
        replay = self.run_setup()
        self.assertEqual(replay["status"], "ready")
        self.assertCountEqual(replay["tasks"], [
            {"task_id": key, "path": f"task-work/{key}", "status": "existing"} for key in ids
        ])
        self.assertEqual(tree_snapshot(self.root), before)
        self.assertEqual(note.read_bytes(), b"original")

    def test_git_ignore_and_tracking_failures_leave_core_setup_available(self):
        self.install(git=True)
        ignore = self.project.project_root / ".gitignore"
        original = ignore.read_text(encoding="utf-8")
        ignore.write_text(original + "!/task-work/\n", encoding="utf-8")
        failed = self.run_setup()
        self.assertEqual((failed["status"], failed["error"]), ("incomplete", "git_ignore_required"))
        self.assertFalse(self.root.exists())
        self.assertTrue(self.project.db_path.is_file())

        ignore.write_text(original + "/task-work/\n", encoding="utf-8")
        self.assertEqual(self.run_setup()["root_status"], "created")
        tracked = self.root / "tracked.txt"
        tracked.write_bytes(b"preserve")
        subprocess.run(
            ["git", "add", "--force", "--", "task-work/tracked.txt"],
            cwd=self.project.project_root, env=repository_git_environment(), check=True, timeout=10,
        )
        target = self.project.target
        with closing(storage.connect_initialized(target)) as connection, connection:
            added = tasks.add_task(connection, target.project, title="Missing folder", caller=X)
        before = tree_snapshot(self.root)
        for preview in (True, False):
            result = self.run_setup(preview=preview)
            self.assertEqual((result["status"], result["error"]), ("incomplete", "git_tracked"))
            self.assertFalse((self.root / added.task["task_id"]).exists())
            self.assertEqual(tree_snapshot(self.root), before)
