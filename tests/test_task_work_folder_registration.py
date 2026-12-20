"""Registration creates only committed Task folders. Selection only reports paths."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

from tests.m14_test_support import make_current_physical_install, tree_snapshot
from tests.test_m17_cli_consumer_hardening import _run_cli
from tests.test_task_batch import BinaryInput, document, encode
from tests.test_task_ownership import Y
from task_governance_tool import cli, project_scope, storage, tasks, task_work_folders as folders
from tools.test_lanes import isolated_cli_caller


def folder_row(task_id, status):
    return {"task_id": task_id, "path": f"task-work/{task_id}", "status": status}


class TaskFolderRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(isolated_cli_caller())
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.install = make_current_physical_install(Path(temporary).resolve(), git_managed=True)
        self.repo = self.install.project_root
        self.root = self.repo / "task-work"
        self.ignore = self.repo / ".gitignore"
        with self.ignore.open("a", encoding="utf-8") as stream:
            stream.write("/task-work/\n")
        self.assertEqual(self.success("setup")["task_folders"]["root_status"], "created")

    def success(self, *args):
        result = _run_cli(self.install, *args)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["errors"], [])
        return payload["data"]

    def text(self, *args):
        result = self.install.run(*args, "--repo", str(self.repo))
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        self.assertNotIn(str(self.repo), result.stdout)
        return result.stdout

    def committed_ids(self):
        # Observe the writer's commit through a separate read-only connection.
        with closing(storage.connect_readonly(self.install.db_path)) as reader:
            return [row[0] for row in reader.execute("SELECT task_id FROM tasks ORDER BY rowid")]

    def test_restricted_single_registration_reports_ready_folder_without_starting(self):
        before = tree_snapshot(self.install.skill_root)
        denied = _run_cli(self.install, "--records-only", "task", "add", "--title", "Preview", "--read-only")
        self.assertEqual(denied.returncode, 1, denied.stdout)
        self.assertNotIn("task_folders", json.loads(denied.stdout)["data"])
        self.assertEqual(self.success("task", "list")["count"], 0)
        self.assertEqual(list(self.root.iterdir()), [])
        result = self.install.run("--records-only", "task", "add", "--title", "Pending",
                                  "--repo", str(self.repo), "--json")
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        data = json.loads(result.stdout)["data"]
        key = data["task"]["task_id"]
        self.assertEqual(data["task_folders"], {
            "status": "ready", "root": "task-work", "root_status": "existing",
            "error": None, "tasks": [folder_row(key, "created")],
        })
        selected = data["context_preparation"]["context"]["selected"]
        self.assertEqual(selected["task"]["status"], "ready")
        self.assertEqual(selected["task_folder_path"], f"task-work/{key}")
        self.assertEqual(tree_snapshot(self.root), {key: ("directory",)})
        self.assertIn(f"task-work/{key}", self.text("task", "edit", key, "--status", "in_progress"))
        self.assertEqual(tree_snapshot(self.install.skill_root), before)

    def test_batch_prepares_once_after_commit_even_when_an_older_task_is_selected(self):
        active = self.success("task", "add", "--title", "Active", "--status", "in_progress")
        old_id = active["task"]["task_id"]
        (self.root / old_id).rmdir()
        batch = document(tasks=[
            {"title": "Queued", "status": "blocked", "blocked_reason": "Dependency", "contract": None},
            {"title": "Queued", "contract": None},
        ])
        visible = []
        check = folders.work_folder_issue

        def observe_commit(repo):
            visible.append(self.committed_ids())
            return check(repo)

        with (
            mock.patch.object(sys, "stdin", BinaryInput(encode(batch))),
            mock.patch.object(folders, "work_folder_issue", observe_commit),
            mock.patch.object(project_scope, "_git_path_check", wraps=project_scope._git_path_check) as git_check,
            mock.patch.object(cli, "handle_command", wraps=cli.handle_command) as command,
            mock.patch.object(cli, "handle_task_context", wraps=cli.handle_task_context) as context,
            mock.patch.object(cli, "emit_result", wraps=cli.emit_result) as response,
        ):
            data = self.success("--records-only", "task", "add", "--from-stdin")
        command.assert_called_once()
        context.assert_called_once()
        response.assert_called_once()
        self.assertEqual([(call.args[1], call.args[-1]) for call in git_check.call_args_list], [
            ("check-ignore", "task-work/"), ("ls-files", ":(icase,literal)task-work"),
        ])
        ids = [entry["task"]["task_id"] for entry in data["tasks"]]
        self.assertEqual(visible, [[old_id, *ids]])
        self.assertEqual([entry["task"]["status"] for entry in data["tasks"]], ["blocked", "ready"])
        self.assertEqual(data["task_folders"]["tasks"], [folder_row(key, "created") for key in ids])
        self.assertEqual(tree_snapshot(self.root), {key: ("directory",) for key in ids})
        selected = data["context_preparation"]["context"]["selected"]
        self.assertEqual(selected["task"]["task_id"], old_id)
        self.assertEqual(selected["task_folder_path"], f"task-work/{old_id}")

    def test_rolled_back_single_and_batch_never_attempt_folder_work(self):
        create_event = tasks.create_task_event
        batch = document(tasks=[{"title": title, "contract": None} for title in ("First", "Last")])
        for count, args in ((1, ("--title", "Single")), (2, ("--from-stdin",))):
            seen = []

            def fail_last(connection, **kwargs):
                seen.append(kwargs["task_id"])
                if len(seen) == count:
                    raise sqlite3.OperationalError("fixture event failure")
                return create_event(connection, **kwargs)

            with (
                self.subTest(count=count),
                mock.patch.object(sys, "stdin", BinaryInput(encode(batch))),
                mock.patch.object(tasks, "create_task_event", fail_last),
                mock.patch.object(folders, "work_folder_issue") as check,
            ):
                result = _run_cli(self.install, "task", "add", *args)
                self.assertEqual(len(seen), count)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertEqual(json.loads(result.stdout)["data"], {} if count == 1 else {"tasks": []})
                check.assert_not_called()
                self.assertEqual(self.success("task", "list")["count"], 0)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_middle_folder_is_repaired_only_by_explicit_setup_without_duplicate_tasks(self):
        batch = document(tasks=[{"title": title, "contract": None} for title in ("A", "B", "C")])
        mkdir = os.mkdir
        attempted = []

        def deny_second(path, *args, **kwargs):
            name = Path(path).name
            if name.startswith("tg_task_"):
                attempted.append(name)
                if len(attempted) == 2:
                    raise PermissionError("private failure")
            return mkdir(path, *args, **kwargs)

        with mock.patch.object(sys, "stdin", BinaryInput(encode(batch))), mock.patch.object(os, "mkdir", deny_second):
            data = self.success("task", "add", "--from-stdin")
        ids = [entry["task"]["task_id"] for entry in data["tasks"]]
        self.assertEqual(attempted, ids)
        first, missing, last = ids
        self.assertEqual(data["task_folders"], {
            "status": "incomplete", "root": "task-work", "root_status": "existing",
            "error": "folder_unavailable",
            "tasks": [folder_row(first, "created"), folder_row(missing, "failed"), folder_row(last, "created")],
        })
        self.assertNotIn("private failure", str(data))
        self.assertEqual(data["context_preparation"]["status"], "ready")
        notes = self.root / first / "notes.txt"
        notes.write_bytes(b"keep")
        self.assertFalse((self.root / missing).exists())
        self.assertTrue((self.root / last).is_dir())
        self.success("setup", "--read-only")
        self.assertFalse((self.root / missing).exists())
        repaired = self.success("setup")["task_folders"]
        self.assertEqual(repaired["status"], "ready")
        self.assertCountEqual(repaired["tasks"], [
            folder_row(first, "existing"), folder_row(missing, "created"), folder_row(last, "existing"),
        ])
        self.assertTrue((self.root / missing).is_dir())
        self.assertEqual(notes.read_bytes(), b"keep")
        self.assertCountEqual([item["task_id"] for item in self.success("task", "list")["tasks"]], ids)

    def test_missing_root_reports_committed_ids_and_setup_guidance_without_expanding_permission(self):
        self.root.rmdir()
        data = self.success("--records-only", "task", "add", "--title", "Waiting",
                            "--status", "blocked", "--blocked-reason", "Dependency")
        key = data["task"]["task_id"]
        self.assertEqual(data["task_folders"], {
            "status": "incomplete", "root": "task-work", "root_status": "missing",
            "error": "folder_unavailable", "tasks": [folder_row(key, "not_checked")],
        })
        self.assertIsNone(data["context_preparation"]["context"]["selected"])
        denied = _run_cli(self.install, "--records-only", "setup")
        self.assertEqual(json.loads(denied.stdout)["errors"][0]["code"], "record_operation_not_allowed")
        text = self.text("task", "add", "--title", "Second")
        self.assertIn("setup", text.lower())
        ids = [row["task_id"] for row in self.success("task", "list")["tasks"]]
        self.assertEqual(len(ids), 2)
        second, = set(ids) - {key}
        self.assertIn(f"task-work/{second}", text)
        self.assertFalse(self.root.exists())
        self.assertCountEqual(self.success("setup")["task_folders"]["tasks"],
                              [folder_row(task_id, "created") for task_id in ids])

    def test_registration_rechecks_git_exclusion_and_preserves_existing_material(self):
        notes = self.root / "notes.txt"
        notes.write_bytes(b"keep")
        with self.ignore.open("a", encoding="utf-8") as stream:
            stream.write("!/task-work/\n")
        before = tree_snapshot(self.root)
        rules = self.ignore.read_bytes()
        data = self.success("task", "add", "--title", "New work")
        key = data["task"]["task_id"]
        self.assertEqual(data["task_folders"]["error"], "git_ignore_required")
        self.assertEqual(data["task_folders"]["tasks"], [folder_row(key, "not_checked")])
        self.assertEqual(data["context_preparation"]["context"]["selected"]["task_folder_path"],
                         f"task-work/{key}")
        self.assertEqual(tree_snapshot(self.root), before)
        self.assertEqual(self.ignore.read_bytes(), rules)

    def test_project_loss_after_commit_leaves_the_work_root_unchecked(self):
        batch = document(tasks=[{"title": name, "contract": None} for name in ("A", "B")])
        committed = []
        for operation, args, failure in (
            ("inspect_physical_directory", ("task", "add", "--title", "Single"), PermissionError),
            ("_pin", ("--records-only", "task", "add", "--from-stdin"), folders.StatePathError),
        ):
            observed = []

            def unavailable(*args, **kwargs):
                observed.extend(self.committed_ids())
                raise failure("private failure")

            with (
                self.subTest(operation=operation),
                mock.patch.object(sys, "stdin", BinaryInput(encode(batch))),
                mock.patch.object(folders, operation, unavailable),
                mock.patch.object(folders, "_directory") as inspect_root,
            ):
                data = self.success(*args)
                ids = [entry["task"]["task_id"] for entry in data.get("tasks", [data])]
                committed.extend(ids)
                self.assertEqual(observed, committed)
                inspect_root.assert_not_called()
                self.assertEqual(data["task_folders"], {
                    "status": "incomplete", "root": "task-work", "root_status": "not_checked",
                    "error": "folder_unavailable", "tasks": [folder_row(key, "not_checked") for key in ids],
                })
                self.assertNotIn("private failure", str(data))
                self.assertEqual(data["context_preparation"]["status"], "ready")
                self.assertEqual(list(self.root.iterdir()), [])

    def test_checked_work_root_keeps_its_own_failure_and_conflict(self):
        with mock.patch.object(folders, "_directory", side_effect=PermissionError):
            failed = self.success("task", "add", "--title", "Access")["task_folders"]
        self.assertEqual((failed["root_status"], failed["error"]), ("failed", "folder_unavailable"))
        (self.root / ".git").mkdir()
        conflict = self.success("task", "add", "--title", "Nested")["task_folders"]
        self.assertEqual((conflict["root_status"], conflict["error"]), ("conflict", "folder_conflict"))
        for report in (failed, conflict):
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual(report["tasks"][0]["status"], "not_checked")
        self.assertEqual(list(self.root.iterdir()), [self.root / ".git"])

    def test_unavailable_folder_service_preserves_the_commit_and_context(self):
        with mock.patch.object(folders, "prepare_task_folders", side_effect=ImportError("private failure")):
            data = self.success("task", "add", "--title", "New work")
        key = data["task"]["task_id"]
        self.assertEqual(data["task_folders"], {
            "status": "incomplete", "root": "task-work", "root_status": "not_checked",
            "error": "folder_unavailable", "tasks": [folder_row(key, "not_checked")],
        })
        self.assertNotIn("private failure", str(data))
        self.assertEqual(data["context_preparation"]["context"]["selected"]["task_folder_path"],
                         f"task-work/{key}")
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.success("task", "list")["count"], 1)

    def test_context_failure_keeps_the_folder_and_single_committed_registration(self):
        with mock.patch.object(cli, "handle_task_context", side_effect=RuntimeError("private failure")):
            data = self.success("task", "add", "--title", "New work")
        key = data["task"]["task_id"]
        self.assertEqual(data["context_preparation"]["status"], "failed")
        self.assertEqual(data["task_folders"]["tasks"], [folder_row(key, "created")])
        self.assertEqual(tree_snapshot(self.root), {key: ("directory",)})
        self.assertEqual(self.success("task", "list")["count"], 1)

    def test_start_pause_resume_and_reads_report_the_same_path_without_repair(self):
        key = self.success("task", "add", "--title", "Original")["task"]["task_id"]
        path = f"task-work/{key}"
        (self.repo / path).rmdir()
        with mock.patch.object(folders, "work_folder_issue") as check:
            started = self.success("--records-only", "task", "edit", key, "--status", "in_progress")
            self.assertEqual(started["task_folder_path"], path)
            self.assertNotIn("task_folder_path", self.success("task", "edit", key, "--title", "Renamed"))
            with mock.patch.object(cli, "capture_caller_identity", return_value=Y):
                denied = _run_cli(self.install, "--records-only", "task", "edit", key, "--add-note", "Other")
                self.assertEqual(json.loads(denied.stdout)["errors"][0]["code"], "task_not_owned")
            paused = self.success("task", "edit", key, "--status", "paused", "--pause-reason", "Break")
            self.assertNotIn("task_folder_path", paused)
            self.assertIsNone(self.success("task", "context")["selected"])
            resumed = self.success("task", "edit", key, "--status", "in_progress")
            self.assertEqual(resumed["task_folder_path"], path)
            self.assertEqual(resumed["task"]["ownership"]["execution_id"],
                             started["task"]["ownership"]["execution_id"])
            before = self.install.state_snapshot()
            for flags in ((), ("--audit",)):
                detail = self.success("task", "show", key, "--read-only", *flags)
                self.assertEqual(detail["task_folder_path"], path)
                self.assertNotIn("task_folder_path", detail["task"])
            selected = self.success("task", "context", "--read-only")["selected"]
            self.assertEqual(selected["task_folder_path"], path)
            self.assertEqual(selected["task"]["title"], "Renamed")
            self.assertIn(path, self.text("task", "context", "--read-only"))
            self.assertIn(path, self.text("task", "show", key, "--read-only"))
            self.assertEqual(self.install.state_snapshot(), before)
            check.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])
