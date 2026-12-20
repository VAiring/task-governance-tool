"""Public manual capture -> procedure invalidation -> authenticated Runner admission."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import test_delegated_verification_integration as installed
from tests.test_m242_runner_service import row_counts
from tests import m14_test_support
from task_governance_tool.review_capture_origin import is_manual_capture
from task_governance_tool.state_resolver import canonical_state_paths
from tools.test_lanes import isolated_cli_caller
from tools import release_contract_entry


class ReleaseSnapshotInventoryTests(unittest.TestCase):
    def fixture(self, directory):
        root = Path(directory)
        original = root / "original"
        source = root / "source"
        original.mkdir()
        source.mkdir()
        environment = release_contract_entry.safe_git_environment()
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        safe_directory = original.resolve().as_posix()
        if safe_directory.startswith("//"):
            safe_directory = "%(prefix)/" + safe_directory

        def git(*args):
            return subprocess.run(["git", "-c", f"safe.directory={safe_directory}",
                "-C", str(original), *args], env=environment,
                stdin=subprocess.DEVNULL, check=True, capture_output=True).stdout

        git("init", "--quiet", "--template=")
        files = {".gitattributes": b"* -text\n", ".gitignore": b"ignored.txt\n",
                 "tracked.txt": b"fixed material\n", "ignored.txt": b"tracked despite ignore\n"}
        for name, content in files.items():
            (original / name).write_bytes(content)
            (source / name).write_bytes(content)
        git("add", "--force", "--", ".")
        # Obtain the expectation from the independent original index, never source.
        return source, git("write-tree").decode("ascii").strip(), files

    def test_matching_tree_delegates_all_checks_and_leaves_copy_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            source, expected, files = self.fixture(directory)
            checker = mock.Mock()
            checker.return_value.to_data.return_value = {"ok": False, "issues": ["sentinel"]}
            with mock.patch.object(release_contract_entry.release_contract,
                                   "check_release_contract", checker):
                result = release_contract_entry.check_snapshot(source, expected)
            self.assertEqual(result, {"ok": False, "issues": ["sentinel"]})
            checker.assert_called_once_with(source, tracked_paths=tuple(sorted(files)))
            self.assertEqual({p.name: p.read_bytes() for p in source.iterdir()}, files)

    def test_wrong_tree_changed_and_extra_material_never_reach_checker(self):
        for alteration in ("wrong_tree", "changed", "extra", "missing"):
            with self.subTest(alteration=alteration), tempfile.TemporaryDirectory() as directory:
                source, expected, _ = self.fixture(directory)
                if alteration == "wrong_tree":
                    expected = ("0" if expected[0] != "0" else "1") + expected[1:]
                elif alteration == "changed":
                    (source / "tracked.txt").write_bytes(b"changed\n")
                elif alteration == "extra":
                    (source / "extra.txt").write_bytes(b"extra\n")
                else:
                    (source / "tracked.txt").unlink()
                with mock.patch.object(release_contract_entry.release_contract,
                                       "check_release_contract") as checker:
                    with self.assertRaisesRegex(release_contract_entry.SnapshotInventoryError,
                                                "snapshot_tree_mismatch"):
                        release_contract_entry.check_snapshot(source, expected)
                    checker.assert_not_called()

    def test_missing_expectation_and_source_metadata_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source, expected, _ = self.fixture(directory)
            with self.assertRaisesRegex(release_contract_entry.SnapshotInventoryError,
                                        "invalid_expected_tree"):
                release_contract_entry.snapshot_tracked_paths(source, "")
            (source / ".git").write_text("gitdir: elsewhere", encoding="utf-8")
            with self.assertRaisesRegex(release_contract_entry.SnapshotInventoryError,
                                        "source_has_git_metadata"):
                release_contract_entry.snapshot_tracked_paths(source, expected)


class VerificationFixtureCallerTests(unittest.TestCase):
    def test_fixture_caller_is_restored_on_success_and_failure_including_absence(self):
        for previous in (None, "", "00000000-0000-4000-8000-000000000099"):
            environment = {"UNRELATED_EMPTY": ""}
            with self.subTest(previous=previous), mock.patch.object(os, "environ", environment):
                if previous is None:
                    os.environ.pop("CODEX_THREAD_ID", None)
                else:
                    os.environ["CODEX_THREAD_ID"] = previous
                with isolated_cli_caller():
                    self.assertEqual(os.environ["CODEX_THREAD_ID"], "00000000-0000-4000-8000-000000000001")
                    os.environ["UNRELATED_CHANGE"] = "preserved"
                    os.environ.pop("CODEX_THREAD_ID")  # Negative fixtures can still model absence.
                self.assertEqual(os.environ.get("CODEX_THREAD_ID"), previous)
                self.assertEqual(os.environ["UNRELATED_EMPTY"], "")
                self.assertEqual(os.environ["UNRELATED_CHANGE"], "preserved")
                with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                    with isolated_cli_caller():
                        raise RuntimeError("fixture failure")
                self.assertEqual(os.environ.get("CODEX_THREAD_ID"), previous)


class ManualCaptureTransitionTests(unittest.TestCase):
    def case(self):
        return installed.InstalledDelegatedVerificationTests().prepared_case(
            0, standard=True, prepare_offer=False)

    def capture_and_invalidate(self, scripts, repo, cli, task):
        plan = json.loads((scripts.parent / "config/verification-runner.json").read_bytes())
        draft = {"version": plan["version"], "steps": plan["entries"][0]["steps"]}
        cli("task", "edit", task, "--runner-plan-action", "detach")
        selected = cli("review", "target", "set", task, "--kind", "git_snapshot")
        self.assertEqual(selected["verification_route"], "receipt_required")
        old = selected["task"]["review_target_generation"]
        cli("task", "edit", task, "--verification-procedure-from-stdin",
            data={"kind": "inline", "draft": draft})
        shown = cli("task", "show", task)["task"]
        self.assertEqual(shown["review_target_kind"], "")
        self.assertGreater(shown["review_target_generation"], old)
        return old

    def reserve(self, execute, scripts, repo, task, *, expected=0, call=installed.ENTRY_CALL):
        return execute(scripts / "review_handoff.py", "prepare-finalization", "--repo", str(repo),
            "--directory", "reviews/promoted", "--commit-message", "Verify the manually captured change",
            "--reviewer-model", "fixture", "--reviewer-effort", "high", "target", task,
            "--kind", "git_snapshot", expected_code=expected,
            env={**os.environ, "CODEX_THREAD_ID": installed.PARENT, "CODEX_TOOL_CALL_ID": call})

    def test_manual_capture_survives_procedure_edit_and_launches_once_with_replay(self):
        with self.case() as (repo, scripts, cli, execute, task):
            paths = canonical_state_paths(scripts.parent, repo=repo)
            old = self.capture_and_invalidate(scripts, repo, cli, task)
            with closing(sqlite3.connect(paths.database)) as connection:
                connection.row_factory = sqlite3.Row
                manifest = dict(connection.execute("SELECT * FROM artifact_manifests WHERE task_id=? "
                    "AND target_generation=?", (task, old)).fetchone())
                self.assertTrue(is_manual_capture(manifest))
                for field in ("artifact_manifest_id", "task_id", "target_generation", "target_value",
                              "authority_snapshot_id", "verification_criterion_id"):
                    altered = {**manifest, field: manifest[field] + 1 if type(manifest[field]) is int
                               else str(manifest[field]) + "changed"}
                    self.assertFalse(is_manual_capture(altered), field)
            before = row_counts(paths.database)
            offer = self.reserve(execute, scripts, repo, task)
            self.assertEqual(offer["status"], "awaiting_host_hook")
            self.assertEqual(self.reserve(execute, scripts, repo, task, call=installed.ENTRY_CALL + "_replay"), offer)
            self.assertEqual(row_counts(paths.database), before)
            worker_env = {k: v for k, v in os.environ.items() if k != "CODEX_THREAD_ID"}
            result = execute(Path(installed.__file__).resolve(), "--installed", str(scripts), str(repo),
                env=worker_env, data={"offer": offer, "review": True, "verdicts": ["pass", "changes_requested"],
                                      "observe_effects": True})
            self.assertEqual(result["runner"], "pass", result)
            self.assertEqual(result["effects"]["after_operation"]["calls"]["runner_create"], 1)
            self.assertEqual(result["effects"]["after_replay"]["calls"]["runner_create"], 1)
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"],
                             before["verification_runner_attempts"] + 1)
            with closing(sqlite3.connect(paths.database)) as connection:
                connection.row_factory = sqlite3.Row
                after = dict(connection.execute("SELECT * FROM artifact_manifests WHERE task_id=? "
                    "AND target_generation=?", (task, old)).fetchone())
                self.assertEqual(after, manifest)

    def test_legacy_null_reference_cannot_be_backfilled_from_missing_runner(self):
        with self.case() as (repo, scripts, cli, execute, task):
            paths = canonical_state_paths(scripts.parent, repo=repo)
            old = self.capture_and_invalidate(scripts, repo, cli, task)
            with closing(sqlite3.connect(paths.database)) as connection, connection:
                connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
                connection.execute("UPDATE artifact_manifests SET integrated_subject_reference=NULL "
                                   "WHERE task_id=? AND target_generation=?", (task, old))
            before = row_counts(paths.database)
            rejected = self.reserve(execute, scripts, repo, task, expected=1)
            self.assertEqual(rejected["code"], "historical_runner_record_missing")
            self.assertIn("manual completion procedure", rejected["next_action"])
            self.assertEqual(row_counts(paths.database), before)
            self.assertEqual(before["verification_runner_attempts"], 0)

    def test_authenticated_admission_rechecks_old_origin_and_starts_nothing_if_lost(self):
        with self.case() as (repo, scripts, cli, execute, task):
            paths = canonical_state_paths(scripts.parent, repo=repo)
            old = self.capture_and_invalidate(scripts, repo, cli, task)
            offer = self.reserve(execute, scripts, repo, task)
            with closing(sqlite3.connect(paths.database)) as connection, connection:
                connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
                connection.execute("UPDATE artifact_manifests SET integrated_subject_reference=NULL "
                                   "WHERE task_id=? AND target_generation=?", (task, old))
            before = row_counts(paths.database)
            worker_env = {k: v for k, v in os.environ.items() if k != "CODEX_THREAD_ID"}
            result = execute(Path(installed.__file__).resolve(), "--installed", str(scripts), str(repo),
                env=worker_env, data={"offer": offer, "probe_intake": True, "observe_effects": True})
            self.assertFalse(result["ack"]["parent_may_end"], result)
            self.assertEqual(result["ack"].get("reason", result["ack"].get("status")),
                             "historical_runner_record_missing", result)
            self.assertEqual(result["effects"]["after_operation"]["calls"]["runner_create"], 0)
            self.assertEqual(row_counts(paths.database), before)
