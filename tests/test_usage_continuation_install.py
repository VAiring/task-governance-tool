"""Physical Hook return followed by an actual independent MCP process lifetime."""

from contextlib import closing
import json
import os
import subprocess
import sys
from time import monotonic, sleep
import unittest

from tests import test_usage_lifecycle_install as lifecycle_support
from tests.m14_test_support import file_snapshot
from task_governance_tool import usage_continuation_state as state
from task_governance_tool.artifact_lock import ArtifactLockError


class ContinuationInstallTests(unittest.TestCase):
    setUp = lifecycle_support.UsageLifecycleInstallTests.setUp
    cli = lifecycle_support.UsageLifecycleInstallTests.cli
    log = lifecycle_support.UsageLifecycleInstallTests.log
    hook = lifecycle_support.UsageLifecycleInstallTests.hook
    add = lifecycle_support.UsageLifecycleInstallTests.add

    def launch(self):
        process = subprocess.Popen([sys.executable, "-I", "-S", "-B",
            str(self.install.skill_root / "scripts/review_wait_server.py"), "--repo", str(self.root),
            "--server", str(self.root / "unused-server.mjs"), "--codex-home", str(self.host), "--timezone", "UTC"],
            cwd=self.root, env={**os.environ, "CODEX_HOME": str(self.host)},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        self.addCleanup(self.stop, process, interrupted=True)
        return process

    def stop(self, process, *, interrupted=False):
        if process.stdin is not None:
            process.stdin.close()
            process.stdin = None
        try:
            output, error = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()  # Only the test-owned isolated service, never a host service.
            output, error = process.communicate(timeout=5)
            self.fail("isolated service did not close")
        self.assertEqual((output, error), (b"", b""))
        # Deliberate shutdown may exhaust the bounded join while an admitted
        # thread is still leaving. The server must not falsely confirm cleanup.
        self.assertIn(process.returncode, (0, 1) if interrupted else (0,))

    def status(self):
        try:
            with state.lease(self.target, "state") as root:
                return state.read(root, self.target)
        except ArtifactLockError:
            return None

    def test_real_entries_resume_after_hook_return_and_service_restart(self):
        self.check_restart("SessionStart")

    def test_parent_stop_survives_service_downtime_and_restart(self):
        from task_governance_tool.session_identity import CallerIdentity
        from tests.test_usage_collection import THREAD
        self.repository.register_session(CallerIdentity(THREAD))
        start = self.add()
        self.check_restart("Stop", start)
        # The service must reconstruct ownership from the real Core operation,
        # including the first publication, without any subsequent event.
        from task_governance_tool.storage import connect_initialized_readonly
        from task_governance_tool.usage_evidence import snapshot
        with closing(connect_initialized_readonly(self.target)) as core:
            full = self.repository.attribution(core)
        expected = [snapshot(self.repository.basis[0], item) for item in full["components"]]
        self.assertEqual(sum(item["response_count"] for item in expected), 4)
        index = json.loads(self.target.resolved_usage_index.read_bytes())
        self.assertCountEqual(index["current_snapshot_ids"], [item["snapshot_id"] for item in expected])
        for item in expected:
            path = self.target.resolved_usage_snapshots / (item["snapshot_id"] + ".json")
            self.assertEqual(json.loads(path.read_bytes()), item)
        with self.repository.connection() as connection:
            self.assertEqual(index["unattributed"], {kind: self.repository._totals(connection, full[field])
                for kind, field in (("unknown", "unknown_response_keys"), ("unassigned", "unassigned_response_keys"))})

    def check_restart(self, event, start=None):
        self.log({2: [start]} if start else {})
        with state.lease(self.target, "execution", create=True):
            self.hook(event)
            accepted = self.status()
            self.assertIsNotNone(accepted)
            self.assertEqual(accepted["status"], "requested")
            self.assertEqual([item["event"] for item in accepted["intakes"]], [event])
            self.assertEqual(self.repository.summary()["models"], [])
            first, duplicate = self.launch(), self.launch()
            sleep(0.5)
            self.stop(first, interrupted=True)
            self.stop(duplicate, interrupted=True)
        # A Core revision after intake must be admitted with no additional Hook.
        if start:
            self.cli("task", "edit", start["data"]["task"]["task_id"], "--title", "Concurrent Core revision")
        else:
            self.add("Concurrent Core revision")
        core = self.target.db_path.read_bytes()
        sealed = file_snapshot(self.target.resolved_evidence_root)
        process = self.launch()
        until = monotonic() + 75
        while monotonic() < until:
            self.assertIsNone(process.poll(), "service ended before catch-up")
            sleep(min(1.0, max(0, until - monotonic())))
        # Observe once at the unchanged deadline. Polling this zero-wait lease
        # itself can interrupt the worker's checkpoint/acknowledgment. Dedicated
        # unit tests cover contention; this test covers an independent lifetime.
        result = self.status()
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "caught_up", result)
        self.assertEqual(result["request"], accepted["request"])
        self.assertEqual(self.repository.summary()["models"][0]["response_count"], 5)
        index = json.loads(self.target.resolved_usage_index.read_bytes())
        self.assertEqual(self.target.db_path.read_bytes(), core)
        self.assertEqual(file_snapshot(self.target.resolved_evidence_root), sealed)
        self.stop(process)
        from task_governance_tool.usage_evidence_service import refresh_usage
        self.assertEqual(refresh_usage(self.target)["publication"], "current")
        self.assertEqual(json.loads(self.target.resolved_usage_index.read_bytes()), index)


if __name__ == "__main__":
    unittest.main()
