"""Start before the Packet-producing command, not with a prepared Packet file."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.m14_test_support import file_snapshot, make_current_physical_install as make_physical_install
from tests.test_review_results import encode, receipt, FINGERPRINT
from task_governance_tool import review_handoff_transport as handoff_transport
from task_governance_tool import review_handoff as handoff
from task_governance_tool import review_handoff_preparation as preparation
from task_governance_tool import review_handoff_scope as handoff_scope
from task_governance_tool.review_results import review_result_instructions


def request_commands(request):
    """Select the generated invocations for shell execution in transport tests."""
    (read,) = (line for line in request.splitlines()
              if "--packet=" in line and "--output=" not in line
              and shlex.split(line.removeprefix("& "))[3:4] == ["read"])
    (save,) = (line for line in request.splitlines() if "--output=" in line)
    return read, save.removeprefix("'@ | ").removesuffix(" <<'TASKGOV_REVIEW_RESULT'")


LEGACY_INTEGRATED_FIXTURE = r'''
import sys

sys.path.insert(0, sys.argv[1])
from task_governance_tool import review_handoff, review_handoff_preparation
from task_governance_tool.delegated_verification import prepare_offer
from task_governance_tool.session_identity import capture_caller_identity

def prepare(repo, args):
    if args.source_operation == "delegate":
        return prepare_offer(repo, args, capture_caller_identity())
    return review_handoff_preparation._prepare_packet_handoff(repo, args)

review_handoff_preparation.prepare = prepare
raise SystemExit(review_handoff.main(sys.argv[2:]))
'''


class PreparationFixture(unittest.TestCase):
    def setUp(self, *, source_schema=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.install = make_physical_install(Path(temporary.name).resolve(), git_managed=True)
        self.root = self.install.project_root
        with (self.root / ".gitignore").open("a", encoding="utf-8") as target:
            target.write("/reviews/\n/-reviews/\n")
        if source_schema is not None:
            from tests.test_setup import _switch_physical_fixture_schema
            from task_governance_tool.storage import SCHEMA_VERSION
            _switch_physical_fixture_schema(self.install, SCHEMA_VERSION, source_schema)
        self.cli("setup")
        self.helper = self.install.skill_root / "scripts/review_handoff.py"

    def cli(self, *args):
        result = self.install.run(*args, "--json")
        self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
        return json.loads(result.stdout)["data"]

    def task(self, verification=""):
        declaration = (["--verification", verification] if verification else
                       ["--verification-not-required", "Isolated transport fixture without executable changes"])
        task_id = self.cli("task", "add", "--title", "Full pipeline 日本語", "--review-tier", "2",
                           "--status", "in_progress", *declaration)["task"]["task_id"]
        self.cli("task", "edit", task_id, "--status", "review_pending")
        return task_id

    @staticmethod
    def review_environment(index=0):
        return {**os.environ, "CODEX_THREAD_ID": f"00000000-0000-4000-8000-{200 + index:012d}"}

    def invoke(self, *args, raw=None, reviewer=None):
        return subprocess.run([sys.executable, "-I", "-S", str(self.helper), *args],
                              input=raw, capture_output=True, cwd=self.root, check=False,
                              env=None if reviewer is None else self.review_environment(reviewer))

    def invoke_legacy_integrated(self, *args, raw=None, reviewer=None):
        """Seed retained pre-upgrade state inside the physical test install."""
        return subprocess.run([sys.executable, "-I", "-S", "-B", "-c", LEGACY_INTEGRATED_FIXTURE,
                               str(self.helper.parent), *args], input=raw, capture_output=True,
                              cwd=self.root, check=False,
                              env=None if reviewer is None else self.review_environment(reviewer))

    def prepare(self, task, action="target", options=None, directory="reviews/g1", raw=None):
        options = options if options is not None else ["--kind", "diff_fingerprint", "--revision", FINGERPRINT]
        completed = self.invoke("prepare", "--repo", str(self.root), "--directory=" + directory,
                                action, task, *options, raw=raw)
        return completed, json.loads(completed.stdout)


class ReviewRequestLayoutTests(unittest.TestCase):
    def test_export_guidance_depends_on_issued_packet_and_survives_recovery(self):
        from task_governance_tool.review_packet import SNAPSHOT_EXPORT_FOCUS, snapshot_export_packet_digest
        args = SimpleNamespace(directory="reviews/assigned", reviewers=2, task_id="tg_task_0123456789abcdef")
        path = args.directory + "/packet.json"
        digest = hashlib.sha256(b"immutable packet bytes").hexdigest()
        def requests(**kwargs):
            return preparation._requests(Path.cwd(), args, path, **kwargs)["review_requests"]

        for kind in ("git_snapshot", "git_commit", "diff_fingerprint", "external_revision"):
            for focus in (["old focus"], [SNAPSHOT_EXPORT_FOCUS]):
                packet = {"review_target": {"kind": kind}, "review_focus": focus}
                enabled = kind == "git_snapshot" and SNAPSHOT_EXPORT_FOCUS in focus
                selected = snapshot_export_packet_digest(packet, digest)
                for protocol in (True, False):
                    with self.subTest(kind=kind, enabled=enabled, collected=protocol):
                        issued = requests(collected=protocol, export_packet_digest=selected)
                        for row in issued:
                            self.assertEqual("material.json" in row["request"], enabled)
                            self.assertEqual(digest in row["request"], enabled)
                            self.assertEqual("Save command:" in row["request"], not protocol)
                        if protocol:
                            saved = "sha256:" + hashlib.sha256(issued[0]["request"].encode()).hexdigest()
                            self.assertEqual(requests(collected=True, export_packet_digest=digest,
                                                      issued_request_digest=saved), issued)

    def test_initial_parent_guidance_uses_returned_handles_before_extra_contact(self):
        from task_governance_tool.review_wait_runtime.project_server import ProjectReviewWaitSession
        args = SimpleNamespace(directory="reviews/reading", reviewers=2,
                               records_only=False, task_id="tg_task_0123456789abcdef")
        with mock.patch("task_governance_tool.setup_feature_config.read_choices", return_value=(None, {})):
            generated = preparation._requests(Path.cwd(), args, "reviews/reading/packet.json", collected=True)
        instructions = generated["answer_collection"]["instructions"]
        wait = next(tool for tool in ProjectReviewWaitSession.catalogue() if tool["name"] == "review_wait_wait")
        for text in (instructions, wait["description"]):
            for required in ("actual returned /root/...", "prepared slot order", "before any extra",
                             "initial_binding_interacted", "initial_dispatch_unobserved", "answer_collection.unavailable"):
                self.assertIn(required, text)
        self.assertIn("canonical reviewer UUIDs only, not /root/... handles", instructions)

    def test_both_answer_protocols_request_all_diffs_and_only_needed_context(self):
        for collected in (False, True):
            args = SimpleNamespace(directory="reviews/reading", reviewers=1,
                                   records_only=False, task_id="tg_task_0123456789abcdef")
            with self.subTest(collected=collected), \
                 mock.patch("task_governance_tool.setup_feature_config.read_choices", return_value=(None, {})):
                request = preparation._requests(Path.cwd(), args, "reviews/reading/packet.json",
                                                collected=collected)["review_requests"][0]["request"]
                for requirement in ("every changed entry", "complete diff", "affected context",
                                    "dependencies", "governing sections", "not a blanket prerequisite",
                                    "project mandatory reading rules", "full files when needed"):
                    self.assertIn(requirement, request)
                self.assertIn("Read command:", request)
                self.assertEqual("Save command:" in request, not collected)
                prefix = request.split("\n\nRead command:\n", 1)[0]
                self.assertIn("output capacity in both execution and outer return for up to 100000 response bytes", prefix)
                self.assertIn("token limits are not byte limits", prefix)
                self.assertIn("One response per call without batching or echoing", prefix)

    def test_collected_requests_prepare_connection_once_in_the_child_context(self):
        from task_governance_tool.review_answer_preparation import INSTRUCTIONS
        task_id = "tg_task_0123456789abcdef"
        for platform in ("nt", "posix"):
            for records_only in (False, True):
                with self.subTest(platform=platform, records_only=records_only):
                    args = SimpleNamespace(directory="reviews/bootstrap", reviewers=2,
                                           records_only=records_only, task_id=task_id)
                    with mock.patch.object(preparation, "os", SimpleNamespace(name=platform)), \
                         mock.patch("task_governance_tool.setup_feature_config.read_choices", return_value=(None, {})):
                        generated = preparation._requests(Path.cwd(), args, "reviews/bootstrap/packet.json", collected=True)
                        legacy = preparation._requests(Path.cwd(), args, "reviews/bootstrap/packet.json")
                    for row in generated["review_requests"]:
                        request = row["request"]
                        prefix, rest = request.split("\n\nRead command:\n", 1)
                        self.assertEqual(request.count("review_wait_inspect"), 1)
                        self.assertIn('once with {"task_id":"' + task_id + '"}', prefix)
                        self.assertIn("your own tool context", prefix)
                        self.assertIn("If unavailable or failed, continue the review", prefix)
                        self.assertIn("without raw diagnostics", prefix)
                        self.assertIn("Do not retry, reconnect, change settings, call collection", prefix)
                        self.assertIn("Do not repeat it when rereading material", prefix)
                        self.assertNotIn("review_wait_inspect", rest)
                        self.assertNotIn("Save command:", request)
                        self.assertEqual(row["result_path"].rsplit("/", 1)[0], args.directory)
                    self.assertEqual(generated["review_requests"][0]["request"], generated["review_requests"][1]["request"])
                    self.assertTrue(all("review_wait_inspect" not in row["request"] for row in legacy["review_requests"]))
        self.assertNotIn("review_wait_inspect", " ".join(INSTRUCTIONS))

    def test_connection_instruction_rejects_non_task_input(self):
        from task_governance_tool.review_answer_preparation import answer_request
        from task_governance_tool.task_values import TaskValidationError
        for task_id in (None, "", 123, "x" * 129):
            with self.subTest(task_id=task_id), self.assertRaises(TaskValidationError):
                answer_request("fixed read", task_id)
        # Keep the existing text-ID contract; encode its values as JSON instead
        # of interpolating them into tool arguments or inventing a stricter ID.
        task_id = 'legacy-"quoted"-日本語'
        request = answer_request("fixed read", task_id)
        encoded = request.split("once with ", 1)[1].split(", if available.", 1)[0]
        self.assertEqual(json.loads(encoded), {"task_id": task_id})

    def test_shared_rules_precede_case_commands_without_changing_bindings(self):
        prefixes = []
        for platform in ("nt", "posix"):
            for records_only in (False, True):
                for case, directory in enumerate(("reviews/first", "-reviews/日本語's ‘quoted’; $x & case")):
                    repo = Path("project-" + str(case)).absolute()
                    packet = directory + "/packet.json"
                    args = SimpleNamespace(directory=directory, reviewers=case + 1,
                                           records_only=records_only, task_id="case-" + str(case))
                    # Replace only this module's OS selector, not pathlib's host.
                    with mock.patch.object(preparation, "os", SimpleNamespace(name=platform)), \
                         mock.patch.object(preparation, "_shell", wraps=preparation._shell) as shell, \
                         mock.patch("task_governance_tool.setup_feature_config.read_choices", return_value=(None, {})):
                        result = preparation._requests(repo, args, packet)
                    entry = str(Path(preparation.__file__).parent.parent / "review_handoff.py")
                    base = [sys.executable, *(["-I", "-S", "-B"] if records_only else ["-B"]),
                            entry, *(["--records-only"] if records_only else [])]
                    common = ["--repo=" + str(repo), "--packet=" + packet]
                    expected_calls = [[*base, "read", *common]]
                    for index, row in enumerate(result["review_requests"], 1):
                        self.assertEqual(set(row), {"result_path", "request"})
                        output = directory + f"/review-{index}.json"
                        self.assertEqual(row["result_path"], output)
                        prefix, commands = row["request"].split("\n\nRead command:\n")
                        read, save = commands.split("\n\nSave command:\n")
                        prefixes.append(prefix)
                        for value in (str(repo), directory, packet, output, str(sys.executable)):
                            self.assertNotIn(value, prefix)
                        self.assertEqual(row["request"].count("<completed original JSON>"), 1)
                        expected_calls.append([*base, "save", *common, "--output=" + output])
                        if platform == "posix":
                            self.assertEqual(shlex.split(read), expected_calls[0])
                            self.assertEqual(shlex.split(save.split(" <<'TASKGOV_REVIEW_RESULT'", 1)[0]), expected_calls[-1])
                            self.assertTrue(save.endswith("\nTASKGOV_REVIEW_RESULT"))
                        else:
                            self.assertTrue(read.startswith("& "))
                            self.assertTrue(save.startswith("$OutputEncoding = [Console]::InputEncoding = "))
                            self.assertIn("\n'@ | & ", save)
                    expected_calls.append([*base, "submit", *common, "--", *(row["result_path"] for row in result["review_requests"])])
                    self.assertEqual([call.args[0] for call in shell.call_args_list], expected_calls)
        self.assertEqual(len(set(prefixes)), 1)
        # The entry binds the role, read/save and failures before the first read
        # can supply the shared procedure. It no longer repeats that procedure.
        self.assertIn("result_instructions", prefixes[0])
        for result_detail in ("provenance.model_state", "declared_model_id", "file/line",
                              "severity order", "model/Skill identity or version",
                              "save/validation code", "Finding count", "reset targets"):
            self.assertNotIn(result_detail, prefixes[0])
        for rule in ("complete exact target under current project authority",
                     "Run the fixed read below",
                     "output capacity in both execution and outer return for up to 100000 response bytes",
                     "token limits are not byte limits",
                     "section/page/range", "Recover only missing required fixed-target content",
                     "report the insufficiency to the caller before judgment"):
            self.assertIn(rule, prefixes[0])


class ConfigIncludeInventoryTests(unittest.TestCase):
    def test_inventory_requires_complete_native_records_and_success(self):
        from task_governance_tool import review_handoff_git_inputs as git_inputs

        root = Path.cwd()
        complete = b"file:.git/config\0includeif.onbranch:fixture.path\nleaf.config\0"

        def observe(chunks, status):
            def emit(_repo, _arguments, consume):
                for chunk in chunks:
                    consume(chunk)
                return status

            with mock.patch.object(git_inputs, "_stream_git_output", side_effect=emit):
                return git_inputs._config_includes(root, root)

        self.assertEqual(observe((), 1), (set(), set(), False))
        self.assertEqual(observe((complete[:6], complete[6:37], complete[37:] + complete), 0),
                         ({root / ".git/config"}, {root / ".git/leaf.config"}, True))
        key_only = b"file:.git/local.config\0includeif.onbranch:later.path\0"
        explicit_empty = b"file:.git/include.config\0includeif.gitdir:/other/.path\n\0"
        self.assertEqual(observe((key_only, explicit_empty), 0),
                         ({root / ".git/local.config", root / ".git/include.config"}, set(), True))
        for chunks, status in (((complete[:-1],), 0), ((b"file:.git/config\0",), 0),
                               ((b"file:.git/config\0unrelated.key\nleaf.config\0",), 0),
                               ((b"file:.git/config\0include.path\0",), 0),
                               ((b"file:.git/config\0includeif.path\0",), 0),
                               ((key_only,), 128),
                               ((complete,), 1), ((complete,), 128)):
            with self.subTest(chunks=chunks, status=status), self.assertRaises(git_inputs.GitInputsUnavailable):
                observe(chunks, status)


class InstalledPreparationTests(PreparationFixture):
    def test_delegate_reports_admission_refusals_without_reserving_or_launching(self):
        from tests.test_m242_runner_service import git, row_counts

        config = self.root / ".codex"
        config.mkdir(exist_ok=True)
        (config / "config.toml").write_text('[mcp_servers.taskgov_review_wait]\ncommand="fixture-only"\n',
                                           encoding="utf-8")
        with (self.root / ".gitignore").open("a", encoding="utf-8") as ignore:
            ignore.write("/.agents/\n/.codex/\n")
        script = self.root / "check.py"
        script.write_text("raise SystemExit(1)\n", encoding="utf-8")
        git(self.root, "add", "--", ".gitignore", "check.py")
        git(self.root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture base")
        script.write_text("raise SystemExit(0)\n", encoding="utf-8")
        git(self.root, "add", "--", "check.py")
        directory = "reviews/offer"

        def refused(task, expected, *, reviewer=0):
            before = self.install.state_snapshot()
            completed = self.invoke_legacy_integrated("prepare-finalization", "--repo", str(self.root), "--directory", directory,
                                    "--commit-message", "Verify the staged fixture", "delegate", task, reviewer=reviewer)
            self.assertEqual(completed.returncode, 1)
            self.assertEqual(completed.stderr, b"")
            response = json.loads(completed.stdout)
            self.assertEqual(set(response), {"ok", "code", "message"})
            self.assertFalse(response["ok"])
            self.assertEqual(response["code"], expected)
            self.assertNotIn(str(self.root), response["message"])
            self.assertEqual(self.install.state_snapshot(), before)
            self.assertFalse((self.root / directory).exists())
            self.assertFalse(any(row_counts(self.install.db_path).values()))

        # PhysicalInstall.run copies this mapping for each child. Replacing the
        # mapping preserves native empty environment values used by Git on Windows.
        parent_environment = self.review_environment()
        with mock.patch.object(os, "environ", parent_environment):
            selected = self.cli("setup", "--review-wait", "on", "--verification-runner", "on")
            self.assertEqual(selected["optional_features"]["features"]["verification_runner"]["effective"], "on")
            task = self.cli("task", "add", "--title", "Delegated admission", "--verification", "Run the fixed check",
                            "--contract-scope", "Verify the fixed change",
                            "--contract-acceptance", "Record the actual result")["task"]["task_id"]
            refused("tg_task_" + "0" * 16, "not_found")
            refused(task, "task_not_owned")
            self.cli("task", "edit", task, "--status", "in_progress")
            refused(task, "task_not_owned", reviewer=1)
            plan = self.install.skill_root / "config/verification-runner.json"
            self.assertEqual(json.loads(plan.read_bytes())["entries"], [])
            refused(task, "delegated_runner_unavailable")
            step = {"step_id": "check", "mode": "script", "entrypoint": "check.py", "argv": [], "cwd": ".",
                    "timeout_seconds": 20, "cpu_seconds": 10, "windows_limits": {"memory_mib": 192, "process_limit": 2},
                    "output_byte_limit": 1048576}
            edited = subprocess.run([sys.executable, "-I", "-S", str(self.install.entrypoint), "task", "edit", task,
                                     "--repo", str(self.root), "--runner-plan-action", "replace", "--json"],
                                    input=json.dumps({"version": 2, "steps": [step]}).encode("utf-8"),
                                    cwd=self.root, env=parent_environment, capture_output=True, check=False)
            self.assertEqual(edited.returncode, 0, edited.stdout or edited.stderr)
            self.cli("setup", "--verification-runner", "off")
            disabled_plan = json.loads(plan.read_bytes())
            self.assertFalse(disabled_plan["trusted_local"])
            self.assertEqual([entry["task_id"] for entry in disabled_plan["entries"]], [task])
            refused(task, "delegated_runner_unavailable")

    def test_review_prepare_skips_unrelated_command_imports_in_fresh_process(self):
        task = self.task()
        completed, prepared = self.prepare(task)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        before = file_snapshot(self.root)
        for restriction in ([], ["--records-only"]):
            with self.subTest(restriction=restriction):
                result = subprocess.run(
                    [sys.executable, "-I", "-S", "-B", "-X", "importtime",
                     str(self.install.entrypoint), *restriction,
                     "review", "prepare", task, "--repo", str(self.root), "--json"],
                    cwd=self.root, capture_output=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
                packet = json.loads(result.stdout)["data"]
                saved = json.loads((self.root / prepared["handoff"]["packet_path"]).read_bytes())
                self.assertEqual(packet["review_target"], saved["review_target"])
                self.assertEqual(packet["contract"], saved["contract"])
                imports = {line.rsplit(b"|", 1)[-1].strip().decode("ascii")
                           for line in result.stderr.splitlines()
                           if line.startswith(b"import time:") and b"|" in line}
                self.assertIn("task_governance_tool.review_packet", imports)
                self.assertTrue(imports.isdisjoint({
                    "task_governance_tool.setup", "task_governance_tool.doctor",
                    "task_governance_tool.verification_runner_plan_edit",
                    "task_governance_tool.verification_runner_service",
                    "task_governance_tool.completion_workflow",
                }), imports)
                self.assertEqual(before, file_snapshot(self.root))

    def test_native_directory_modes_preserve_existing_parent(self):
        parent = self.root / "reviews"
        parent.mkdir()
        before = stat.S_IMODE(parent.stat().st_mode)
        completed, result = self.prepare(self.task(), directory="reviews/new/ancestors/g1")
        self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
        self.assertEqual(result["handoff"]["status"], "ready")
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), before)
        if os.name != "nt":
            for path in (parent / "new", parent / "new/ancestors", parent / "new/ancestors/g1"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        # Windows mode bits do not prove DACL inheritance; its native suite
        # reads the ACL instead. The POSIX mode assertion runs only on POSIX.

    def test_padded_task_id_remains_canonical_through_target_receipt_and_recovery(self):
        task = self.task("Focused checks")
        padded = " \t" + task + "\t "
        completed, result = self.prepare(padded)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertEqual(result["source"]["task_id"], task)
        completed, result = self.prepare(padded, "receipt", ["--from-stdin"], raw=encode({
            "version": 1, "task_id": task, "result": "pass", "duration_ms": 1,
            "scope_coverage": "full", "expected_target_generation": 1}))
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertEqual(result["source"]["task_id"], task)
        completed, result = self.prepare(padded, "recover", ["--verification-receipt-id",
            result["source"]["verification_receipt_id"]], "reviews/recovery")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        packet = json.loads((self.root / result["handoff"]["packet_path"]).read_bytes())
        self.assertEqual(packet["task"]["task_id"], task)

    def test_generated_posix_arguments_preserve_hyphen_leading_paths(self):
        task = self.task()
        completed, result = self.prepare(task, directory="-reviews/日本語 quoted's path")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        packet_path = result["handoff"]["packet_path"]
        packet = json.loads((self.root / packet_path).read_bytes())
        # Exercise POSIX shell quoting/argv on every host; Windows also executes
        # its own generated command in the separate native PowerShell test.
        args = mock.Mock(directory="-reviews/日本語 quoted's path", reviewers=1)
        with mock.patch.object(preparation, "_shell", side_effect=shlex.join), \
             mock.patch.object(preparation, "__file__", str(self.install.skill_root /
                 "scripts/task_governance_tool/review_handoff_preparation.py")):
            generated = preparation._requests(self.root, args, packet_path)
        payload = packet["result_template"]
        payload["receipts"] = [receipt("quoted-path-reviewer")]
        read, save = request_commands(generated["review_requests"][0]["request"])
        for command, raw, reviewer in ((read, None, 0),
                                       (save, encode(payload), 0),
                                       (generated["submit_command"], None, None)):
            invoked = subprocess.run(shlex.split(command), input=raw, capture_output=True,
                                     cwd=self.root, check=False,
                                     env=None if reviewer is None else self.review_environment(reviewer))
            self.assertEqual(invoked.returncode, 0, invoked.stdout or invoked.stderr)
        self.assertEqual((self.root / generated["review_requests"][0]["result_path"]).read_bytes(), encode(payload))

    def test_installed_target_through_original_registration_and_stale_rejection(self):
        task = self.task()
        completed, result = self.prepare(task)
        self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
        self.assertEqual(result["operation_status"], "succeeded")
        self.assertEqual(result["source"]["verification_route"], "not_required")
        context = result["handoff"]
        self.assertEqual({"status", "packet_path", "review_requests", "review_wait", "submit_command", "preparation"}, set(context))
        self.assertEqual(set(context["preparation"]), {"preparation_id", "route"})
        self.assertRegex(context["preparation"]["preparation_id"], r"^tg_review_preparation_[0-9a-f]{16}$")
        self.assertEqual(context["preparation"]["route"], "manual")
        self.assertEqual("references/review_wait.md#normal-wait", context["review_wait"]["guide"])
        packet = json.loads((self.root / context["packet_path"]).read_bytes())
        self.assertEqual(packet["task"]["task_id"], task)
        self.assertEqual(len(context["review_requests"]), 2)
        original_paths = []
        originals = []
        for index, request in enumerate(context["review_requests"]):
            self.assertEqual(set(request), {"result_path", "request"})
            read, save = request_commands(request["request"])
            self.assertEqual(request["request"].count(read), 1)
            self.assertEqual(request["request"].count(save), 1)
            self.assertNotIn(context["submit_command"], request["request"])
            self.assertNotIn("--role", request["request"])
            displayed = self.invoke("read", "--repo", str(self.root), "--packet", context["packet_path"],
                                    reviewer=index)
            self.assertEqual(displayed.returncode, 0, displayed.stdout)
            payload = json.loads(displayed.stdout)["result_template"]
            self.assertEqual(payload, packet["result_template"])
            payload["receipts"] = [receipt("reviewer-" + str(index), findings=[{
                "severity": "low", "summary": "example.py:1 日本語 🚀 retained"}])]
            raw = b"\n " + encode(payload) + b"\n"
            originals.append(raw)
            original_paths.append(request["result_path"])
            saved = self.invoke("save", "--repo", str(self.root), "--packet", context["packet_path"],
                                "--output", request["result_path"], raw=raw, reviewer=index)
            self.assertEqual(saved.returncode, 0, saved.stdout)
            self.assertEqual(json.loads(saved.stdout)["finding_count"], 1)
        args = ["submit", "--repo", str(self.root), "--packet", context["packet_path"], *original_paths]
        submitted = self.invoke(*args)
        self.assertEqual(submitted.returncode, 0, submitted.stdout)
        self.assertEqual(len(json.loads(submitted.stdout)["data"]["receipts"]), 2)
        self.assertNotEqual(self.invoke(*args).returncode, 0)
        self.assertEqual(self.cli("task", "show", task)["review_evidence"]["counts"]["receipts_current_generation"], 2)
        self.cli("review", "target", "set", task, "--kind", "diff_fingerprint", "--revision", FINGERPRINT)
        self.assertNotEqual(self.invoke(*args).returncode, 0)
        for path, raw in zip(original_paths, originals):
            self.assertEqual((self.root / path).read_bytes(), raw)
        self.assertEqual(sorted(path.name for path in (self.root / "reviews/g1").iterdir()),
                         ["packet.json", "review-1.json", "review-1.json.session.json",
                          "review-2.json", "review-2.json.session.json"])

    def test_receipt_required_then_manual_and_structured_receipt_and_recovery(self):
        for from_stdin in (False, True):
            with self.subTest(from_stdin=from_stdin):
                task = self.task("Focused checks")
                directory = "reviews/stdin" if from_stdin else "reviews/manual"
                completed, result = self.prepare(task, directory=directory)
                self.assertEqual(completed.returncode, 0, completed.stdout)
                self.assertEqual(result["source"]["verification_route"], "receipt_required")
                self.assertEqual(result["handoff"]["status"], "not_applicable")
                self.assertFalse((self.root / directory).exists())
                generation = result["source"]["review_target"]["generation"]
                raw = encode({"version": 1, "task_id": task, "result": "pass", "duration_ms": 10,
                              "scope_coverage": "full", "expected_target_generation": generation}) if from_stdin else None
                options = ["--from-stdin"] if from_stdin else ["--result", "pass", "--duration-ms", "10",
                    "--scope-coverage", "full", "--expected-target-generation", str(generation)]
                completed, result = self.prepare(task, "receipt", options, directory, raw)
                self.assertEqual(completed.returncode, 0, completed.stdout)
                receipt_id = result["source"]["verification_receipt_id"]
                completed, recovered = self.prepare(task, "recover", ["--verification-receipt-id", receipt_id], directory + "-recovery")
                self.assertEqual(completed.returncode, 0, completed.stdout)
                # CLI serializers can order keys differently; the complete Packet
                # object (unlike original reviewer bytes) is the transport contract.
                earlier = json.loads((self.root / result["handoff"]["packet_path"]).read_bytes())
                later = json.loads((self.root / recovered["handoff"]["packet_path"]).read_bytes())
                # The read timestamp advances; every evidence fact and binding
                # must remain identical on bound preparation recovery.
                self.assertGreaterEqual(later["verification_evidence"].pop("observed_at"),
                                        earlier["verification_evidence"].pop("observed_at"))
                self.assertEqual(later, earlier)
                # Release the combined execution/review slot between input forms.
                self.cli("task", "edit", task, "--status", "ready")

    def test_bound_recovery_does_not_write_another_target_and_conflicting_binding_fails(self):
        task = self.task()
        _, result = self.prepare(task)
        binding = result["source"]["preparation_binding"]
        completed, recovered = self.prepare(task, "recover", ["--expected-binding", binding], "reviews/recovery")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.assertEqual(json.loads((self.root / recovered["handoff"]["packet_path"]).read_bytes())["review_target"]["generation"], 1)
        completed, failed = self.prepare(task, "recover", ["--expected-binding", binding,
            "--verification-receipt-id", "invalid"], "reviews/invalid")
        self.assertNotEqual(completed.returncode, 0)
        self.assertFalse((self.root / "reviews/invalid").exists())

    def test_actual_source_failure_and_blocked_receipt_do_not_create_handoff(self):
        task = self.task("Focused checks")
        completed, failed = self.prepare(task, options=["--kind", "git_snapshot", "--revision", "forbidden"])
        self.assertNotEqual(completed.returncode, 0)
        # This service rejection actually precedes a write, but its envelope
        # cannot prove that. Do not infer a phase from the error code.
        self.assertEqual(failed["operation_status"], "unknown")
        self.assertEqual(failed["warnings"][-1]["code"], "handoff_outcome_unknown")
        self.assertNotIn("review_requests", failed["handoff"])
        self.assertFalse((self.root / "reviews").exists())
        self.prepare(task)
        completed, blocked = self.prepare(task, "receipt", ["--result", "fail", "--duration-ms", "10",
            "--scope-coverage", "full", "--expected-target-generation", "1"])
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(blocked["operation_status"], "succeeded", blocked)
        self.assertEqual(blocked["handoff"]["status"], "blocked")
        self.assertTrue(blocked["source"]["verification_receipt_id"])
        self.assertFalse((self.root / "reviews").exists())

    def test_public_parser_rejection_is_failed_without_target_or_runner_write(self):
        task = self.task()
        completed, failed = self.prepare(task, options=["--kind", "git_commit"])
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(failed["operation_status"], "failed")
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["source_exit_code"], 1)
        self.assertEqual(self.cli("task", "show", task)["task"]["review_target_generation"], 0)
        self.assertFalse((self.root / "reviews").exists())

    def test_complete_public_packet_is_required_before_save_or_registration(self):
        task = self.task()
        completed, ready = self.prepare(task)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        context = ready["handoff"]
        packet_path = self.root / context["packet_path"]
        packet = json.loads(packet_path.read_bytes())
        original = copy.deepcopy(packet["result_template"])
        original["receipts"] = [receipt()]
        result_path = context["review_requests"][0]["result_path"]
        (self.root / result_path).write_bytes(encode(original))
        mutations = {
            "verification_missing": lambda p: p["task"].pop("verification"),
            "verification_reason_missing": lambda p: p["task"].pop("verification_not_required_reason"),
            "scope_missing": lambda p: p["contract"].pop("scope"),
            "acceptance_missing": lambda p: p["contract"].pop("acceptance"),
            "scope_type": lambda p: p["contract"].update(scope=[]),
            "authority_type": lambda p: p["contract"].update(authority_ref=None),
            "authority_size": lambda p: p["contract"].update(authority_ref="x" * 501),
            "authority_multiline": lambda p: p["contract"].update(authority_ref="first\nsecond"),
            "authority_private": lambda p: p["contract"].update(authority_ref="password=never-retain"),
            "authority_legacy_counter": lambda p: p["contract"].update(authority_ref="dispatch_authorization=7"),
            "unknown_contract_field": lambda p: p["contract"].update(unknown="context"),
            "conflicting_declaration": lambda p: p["task"].update(verification="Run checks"),
            "empty_instructions": lambda p: p.update(result_instructions=[]),
            "target_template_mismatch": lambda p: p["review_target"].update(generation=2),
        }
        run = subprocess.run
        for name, mutate in mutations.items():
            with self.subTest(case=name):
                broken = copy.deepcopy(packet)
                mutate(broken)
                packet_path.write_bytes(encode(broken))
                with self.assertRaises((handoff_transport.HandoffError, handoff.TaskValidationError)):
                    preparation._packet(broken, task)
                with self.assertRaises((handoff_transport.HandoffError, handoff.TaskValidationError)):
                    preparation.read_for_reviewer(self.root, context["packet_path"])
                with self.assertRaises((handoff_transport.HandoffError, handoff.TaskValidationError)):
                    handoff.save(self.root, context["packet_path"], "reviews/g1/unsaved.json", encode(original), ())
                self.assertFalse((self.root / "reviews/g1/unsaved.json").exists())
                output = io.StringIO()
                with mock.patch.object(handoff.subprocess, "run", wraps=run) as calls, redirect_stdout(output):
                    code = handoff.main(["submit", "--repo", str(self.root), "--packet",
                                         context["packet_path"], result_path])
                self.assertEqual(code, 1, output.getvalue())
                self.assertFalse(json.loads(output.getvalue())["ok"])
                self.assertFalse(any("review" in call.args[0] and "result" in call.args[0]
                                     for call in calls.call_args_list), calls.call_args_list)
                self.assertEqual((self.root / result_path).read_bytes(), encode(original))


class DelegatedPreparationTests(unittest.TestCase):
    def test_missing_execution_ownership_refuses_before_reserving_an_attempt(self):
        from task_governance_tool import delegated_verification as delegated
        from task_governance_tool import verification_entry
        from task_governance_tool import verification_runner_service as runner

        args = ["prepare-finalization", "--repo", str(Path.cwd()), "--directory", "reviews/new",
                "--commit-message", "Update the staged fixture", "target", "tg_task_0123456789abcdef",
                "--kind", "git_snapshot"]
        parent = handoff.CallerIdentity("11111111-1111-4111-8111-111111111111")
        with (redirect_stdout(io.StringIO()) as stdout,
              mock.patch.object(preparation.session_identity, "capture_caller_identity", return_value=parent),
              mock.patch.dict(os.environ, {"CODEX_TOOL_CALL_ID": "call_fixture"}),
              mock.patch.object(verification_entry, "resolve"),
              mock.patch("task_governance_tool.review_answer_hook_setup.setup_verification_entry_hook", return_value=("on", False)),
              mock.patch.object(delegated, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(delegated, "answer_collection_allowed", return_value=True),
              mock.patch.object(delegated, "resolve"),
              mock.patch.object(runner, "connect_initialized_readonly"),
              mock.patch.object(runner, "read_review_target_authority_basis", return_value=SimpleNamespace(ownership=None)),
              mock.patch.object(runner, "new_delegated_runner_attempt_id") as reserve,
              mock.patch.object(runner, "run_delegated_verification") as launch):
            self.assertEqual(handoff.main(args), 1)
            self.assertEqual(json.loads(stdout.getvalue())["code"], "delegated_runner_unavailable")
            reserve.assert_not_called()
            launch.assert_not_called()

    def test_expected_offer_errors_expose_only_the_sanitized_code(self):
        from task_governance_tool.git_snapshot import GitSnapshotError
        from task_governance_tool.sqlite_connection import StorageError
        from task_governance_tool.state_paths import StatePathError
        from task_governance_tool.verification_runner_service import VerificationRunnerServiceError

        args = ["prepare-finalization", "--repo", str(Path.cwd()), "--directory", "reviews/new",
                "--commit-message", "Update the staged fixture", "target", "tg_task_0123456789abcdef",
                "--kind", "git_snapshot"]
        detail = "private exception detail"
        for failure, code in (
            (StorageError("database_busy", detail), "database_busy"),
            (GitSnapshotError("git_command_failed", detail, "private field"), "git_command_failed"),
            (StatePathError("state_path_invalid", detail), "state_path_invalid"),
            (VerificationRunnerServiceError(detail, detail), "handoff_state_unavailable"),
        ):
            with (self.subTest(code=code), redirect_stdout(io.StringIO()) as stdout,
                  mock.patch("task_governance_tool.verification_entry.reserve", side_effect=failure)):
                self.assertEqual(handoff.main(args), 1)
                result = json.loads(stdout.getvalue())
                self.assertEqual((result["ok"], result["code"]), (False, code))
                self.assertNotIn("private", stdout.getvalue())

    def test_only_standard_integrated_target_can_offer_a_new_attempt(self):
        args = ["prepare-finalization", "--repo", str(Path.cwd()), "--directory", "reviews/new",
                "--commit-message", "Update the staged fixture"]
        task = "tg_task_0123456789abcdef"
        standard = [*args, "target", task, "--kind", "git_snapshot"]
        parent = handoff.CallerIdentity("11111111-1111-4111-8111-111111111111")
        with mock.patch("task_governance_tool.verification_entry.reserve",
                        return_value={"ok": True, "status": "awaiting_host_hook", "parent_may_end": False}) as offer, \
             mock.patch.object(preparation.session_identity, "capture_caller_identity", return_value=parent), \
             mock.patch.object(preparation, "_capture") as source_command, redirect_stdout(io.StringIO()):
            self.assertEqual(handoff.main(standard), 0)
            repo, request, caller = offer.call_args.args
            self.assertEqual((repo, request.operation, request.source_operation, caller),
                             (Path.cwd(), "prepare-finalization", "target", parent))
            self.assertEqual(handoff.main(["--records-only", *standard]), 1)
            self.assertEqual(handoff.main([*args, "delegate", task, "--launch-reviewers", "--auto-finalize"]), 1)
            self.assertEqual(offer.call_count, 1)
            source_command.assert_not_called()

    def test_publish_uses_exact_bound_runner_pass_and_structural_locator(self):
        from task_governance_tool import review_finalization_git, review_packet, review_wait_basis
        from task_governance_tool.delegated_verification_repository import Offer
        from task_governance_tool.verification_runner_service import DelegatedRunnerBasis
        caller = handoff.CallerIdentity("11111111-1111-4111-8111-111111111111")
        digest = "sha256:" + "c" * 64
        basis = DelegatedRunnerBasis("project", "tg_task_0123456789abcdef", "tg_execution_0123456789abcdef",
            4, 2, 3, "sha256:" + "a" * 64, "b" * 40, digest, digest, digest, digest)
        offer = Offer(basis, caller.require(), "f" * 64, 1, "reviews/test", 2, "refs/heads/fixture",
            "tg_verification_runner_attempt_" + "a" * 16, "22222222-2222-4222-8222-222222222222",
            commit_message="Keep the original staged subject")
        target = SimpleNamespace(project=SimpleNamespace(project_id=basis.project_id),
                                 binding_path_hash=offer.project_path_hash, binding_generation=1)
        snapshot = {"kind": "git_snapshot", "value": basis.target_value, "generation": 3,
                    "base_revision": basis.target_base_revision}
        observed = {"ok": True, "basis": {"project_id": "project", "task_id": basis.task_id,
            "parent_thread_id": caller.require(), "ownership_generation": 4, "execution_id": basis.execution_id,
            "project_path_hash": offer.project_path_hash, "project_binding_generation": 1,
            "contract_revision": 2, **{"target_" + k: v for k, v in snapshot.items()}}}
        packet = {"review_target": snapshot, "contract": {"revision": 2},
                  "review_session_context": {"version": 1, "project_id": "project", "execution_id": basis.execution_id},
                  "verification_evidence": {"source_kind": "runner_observation", "gate": {"satisfied": True}}}
        binding = "sha256:" + "d" * 64
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(review_finalization_git, "require_no_pending_merge"))
            match = stack.enter_context(mock.patch.object(review_finalization_git, "matching_snapshot"))
            stack.enter_context(mock.patch.object(review_wait_basis, "wait_basis", return_value=observed))
            prepare = stack.enter_context(mock.patch.object(review_packet, "prepare_review_packet", return_value=packet))
            stack.enter_context(mock.patch.object(preparation, "_packet", return_value=b"validated"))
            stack.enter_context(mock.patch.object(preparation, "_publication_paths", return_value=()))
            publish = stack.enter_context(mock.patch.object(preparation, "_publish_packet", return_value={
                "preparation": {"preparation_id": "prepared", "route": "integrated"}}))
            command = stack.enter_context(mock.patch.object(preparation, "_capture"))
            begin = mock.Mock(return_value=True)
            reply = preparation.publish_pass_handoff(Path.cwd(), offer, target=target, caller=caller,
                                                     preparation_binding=binding, begin_publication=begin)
            self.assertEqual(reply, {"preparation_id": "prepared", "packet_digest": hashlib.sha256(b"validated").hexdigest()})
            prepare.assert_called_once_with(target, basis.task_id, expected_binding=binding, require_observed_git=True)
            match.assert_called_once_with(Path.cwd(), base=basis.target_base_revision, fingerprint=basis.target_value,
                                          expected_branch=offer.branch)
            self.assertEqual(publish.call_args.kwargs["expected_basis"], observed["basis"])
            self.assertEqual(publish.call_args.kwargs["expected_branch"], offer.branch)
            self.assertEqual(publish.call_args.args[1].commit_message, offer.commit_message)
            begin.return_value = False
            self.assertIsNone(preparation.publish_pass_handoff(Path.cwd(), offer, target=target, caller=caller,
                preparation_binding=binding, begin_publication=begin))
            self.assertEqual(begin.call_count, 2)
            for source, satisfied in (("caller_attestation", True), ("not_required", True), ("unavailable", False)):
                packet["verification_evidence"] = {"source_kind": source, "gate": {"satisfied": satisfied}}
                with self.subTest(source=source), self.assertRaises(handoff_transport.HandoffError):
                    preparation.publish_pass_handoff(Path.cwd(), offer, target=target, caller=caller,
                                                     preparation_binding=binding, begin_publication=begin)
            observed["basis"]["ownership_generation"] += 1
            with self.assertRaises(handoff_transport.HandoffError):
                preparation.publish_pass_handoff(Path.cwd(), offer, target=target, caller=caller,
                                                 preparation_binding=binding, begin_publication=begin)
            self.assertEqual(begin.call_count, 2)
            self.assertEqual(publish.call_count, 1)
            command.assert_not_called()


class RunnerPreparationOutcomeTests(unittest.TestCase):
    """Real public parser/service and isolated storage; inject only boundary faults.

    The capture bridge replaces the process boundary to permit fault injection,
    not the CLI envelope, transactions, or their persisted observations.
    """

    def invoke(self, fixture, *, lose_response=False):
        from tests.m14_test_support import run_taskgov_internal
        envelopes = []

        def captured(command, raw, started):
            self.assertIsNone(raw)
            started()
            completed = run_taskgov_internal(*command[3:], "--db", str(fixture.db),
                                            maintenance_enabled=False)
            envelopes.append(json.loads(completed.stdout))
            return completed.returncode, b"" if lose_response else completed.stdout.encode("utf-8")

        output = io.StringIO()
        with mock.patch.object(preparation, "_capture", side_effect=captured) as capture, redirect_stdout(output):
            code = handoff.main(["prepare", "--repo", str(fixture.repo), "--directory", "reviews/g1",
                                 "target", fixture.task_id, "--kind", "git_snapshot"])
        capture.assert_called_once()
        result = json.loads(output.getvalue())
        self.assertEqual(code, 1, result)
        self.assertFalse(result["ok"])
        self.assertEqual(result["operation_status"], "unknown")
        self.assertNotEqual(result["source_exit_code"], 0)
        self.assertNotIn("review_requests", result["handoff"])
        self.assertFalse((fixture.repo / "reviews").exists())
        self.assertNotIn("private fault", output.getvalue())
        if not lose_response:
            self.assertEqual(result["errors"], envelopes[0]["errors"])
            self.assertEqual(result["warnings"][:-1], envelopes[0]["warnings"])
            self.assertEqual(result["warnings"][-1]["code"], "handoff_outcome_unknown")
            self.assertEqual(result["errors"][0]["code"], "runner_state_invalid")
        return result

    def test_pre_t1_post_t1_cleanup_and_lost_response_match_persisted_state(self):
        from tests.test_m242_runner_service import RunnerServiceFixture, passing_process_result, row_counts
        from task_governance_tool import verification_runner_service as service

        for case in ("pre_t1", "post_t1", "cleanup", "lost_response"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                fixture = RunnerServiceFixture(Path(temporary))
                (fixture.repo / ".gitignore").write_text("/reviews/\n", encoding="utf-8")
                prepared = fixture.prepared()
                with ExitStack() as stack:
                    stack.enter_context(mock.patch.object(service, "_prepare_runner", return_value=prepared))
                    if case == "pre_t1":
                        fault = stack.enter_context(mock.patch.object(service, "_revalidate_prepared_runner",
                                                                      side_effect=service._state_invalid()))
                    elif case == "cleanup":
                        for name, options in (
                            ("materialize_runner_target", {"return_value": None}),
                            ("_basis_is_current", {"return_value": True}),
                            ("observe_fixed_package_runtime", {"return_value": Path(sys.executable).resolve()}),
                            ("run_process_request", {"side_effect": passing_process_result}),
                            ("cleanup_attempt_tree", {"side_effect": RuntimeError("private fault")}),
                        ):
                            fault = stack.enter_context(mock.patch.object(service, name, **options))
                    else:
                        fault = stack.enter_context(mock.patch.object(service, "_run_intent_under_lock",
                                                                      side_effect=RuntimeError("private fault")))
                    self.invoke(fixture, lose_response=case == "lost_response")
                    fault.assert_called_once()
                generation = 0 if case == "pre_t1" else 1
                self.assertEqual(fixture.authority().task["review_target_generation"], generation)
                self.assertEqual(row_counts(fixture.db)["verification_runner_attempts"], generation)
                if generation:
                    self.assertEqual(fixture.generation(1)["state"], "pending")
                if case == "post_t1":
                    # A separately requested target call may persist cleanup,
                    # then refuse without advancing a generation or launching.
                    # This explicit test call is not a helper retry.
                    with mock.patch.object(service, "_prepare_runner", return_value=fixture.prepared()), \
                         mock.patch.object(service, "_run_intent_under_lock") as launch:
                        self.invoke(fixture)
                    launch.assert_not_called()
                    self.assertEqual(fixture.authority().task["review_target_generation"], 1)
                    self.assertEqual(fixture.generation(1)["state"], "restart_cleaned")


class ReviewerDisplayTests(PreparationFixture):
    def test_first_read_refreshes_verification_without_transcription_or_extra_lookup(self):
        from task_governance_tool.review_verification import validate_review_verification
        task = self.task(verification="Declared expectation, not proof of execution")
        self.prepare(task)  # Receipt-required, so capture the ordinary public Packet.
        packet = self.cli("review", "prepare", task, "--read-only")
        self.assertEqual(packet["verification_evidence"]["source_kind"], "unavailable")
        directory = self.root / "reviews" / "verification"
        directory.mkdir(parents=True)
        packet_path = "reviews/verification/packet.json"
        self.cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "42",
                 "--scope-coverage", "full", "--expected-target-generation", "1")
        for legacy in (False, True):
            saved = copy.deepcopy(packet)
            if legacy:
                del saved["verification_evidence"]
            path = self.root / packet_path
            path.write_bytes(encode(saved))
            original = path.read_bytes()
            with mock.patch.object(preparation, "__file__", str(self.install.skill_root /
                    "scripts/task_governance_tool/review_handoff_preparation.py")), \
                 mock.patch.object(handoff_scope, "__file__", str(self.install.skill_root /
                    "scripts/task_governance_tool/review_handoff_scope.py")), \
                 mock.patch.object(preparation, "_capture", wraps=preparation._capture) as capture:
                view = preparation.read_for_reviewer(self.root, packet_path)
            capture.assert_called_once()
            self.assertEqual(path.read_bytes(), original)
            summary = view["verification_evidence"]
            validate_review_verification(summary)
            self.assertEqual(summary["source_kind"], "caller_attestation")
            self.assertTrue(summary["gate"]["satisfied"])
            self.assertEqual(summary["current_receipt"]["duration_ms"], 42)
            self.assertIn("not an execution result", view["verification_guidance"])
            self.assertNotIn("recent_receipts", summary)
            self.assertNotIn("review_evidence", view)
            for mutation in (lambda x: x.update(raw_output="not permitted"),
                             lambda x: x.update(source_kind="other_reviewer_pass"),
                             lambda x: x["current_receipt"].update(duration_ms=True),
                             lambda x: x["gate"].update(qualifying_receipt_id=None, satisfied=False)):
                invalid = copy.deepcopy(view)
                mutation(invalid["verification_evidence"])
                with self.assertRaises((ValueError, TypeError)):
                    validate_review_verification(invalid["verification_evidence"])
                malformed_packet = copy.deepcopy(packet)
                malformed_packet["verification_evidence"] = invalid["verification_evidence"]
                with self.assertRaises(handoff_transport.HandoffError):
                    handoff_transport.decode_packet(encode(malformed_packet))

    def read(self, packet, *options):
        return self.invoke("read", "--repo", str(self.root), "--packet", packet, *options)

    def test_authority_reference_and_legacy_packet_round_trip_without_reconstruction(self):
        cases = (("", False), ("docs/absent.md#根拠@abc123", False),
                 ("conversation:example:approved", False), ("external-id:review-42", True))
        for index, (reference, legacy) in enumerate(cases):
            with self.subTest(reference=reference, legacy=legacy):
                task = self.cli("task", "add", "--title", "Reference transport", "--review-tier", "2",
                    "--status", "in_progress", "--verification-not-required", "Isolated context fixture",
                    "--contract-scope", "Copy reference", "--contract-acceptance", "Preserve raw value",
                    "--contract-authority-ref", reference)["task"]["task_id"]
                self.cli("task", "edit", task, "--status", "review_pending")
                completed, prepared = self.prepare(task, directory=f"reviews/reference-{index}")
                self.assertEqual(completed.returncode, 0, completed.stdout)
                context = prepared["handoff"]
                path = self.root / context["packet_path"]
                packet = json.loads(path.read_bytes())
                self.assertEqual(packet["contract"]["authority_ref"], reference)
                old_shape = copy.deepcopy(packet)
                del old_shape["contract"]["authority_ref"]
                added_bytes = len(encode(packet)) - len(encode(old_shape))
                self.assertEqual(added_bytes, len(encode({"authority_ref": reference})) - 1)
                if legacy:
                    packet = old_shape
                    path.write_bytes(encode(packet))
                original_packet = path.read_bytes()
                with mock.patch.object(preparation, "__file__", str(self.install.skill_root /
                        "scripts/task_governance_tool/review_handoff_preparation.py")), \
                     mock.patch.object(handoff_scope, "__file__", str(self.install.skill_root /
                        "scripts/task_governance_tool/review_handoff_scope.py")), \
                     mock.patch.object(preparation, "_capture", wraps=preparation._capture) as source:
                    view = preparation.read_for_reviewer(self.root, context["packet_path"])
                source.assert_called_once()  # No extra lookup for the reference.
                self.assertEqual(view["contract"], packet["contract"])
                self.assertEqual(view["result_template"], packet["result_template"])
                original = copy.deepcopy(view["result_template"])
                original["receipts"] = [receipt(f"reference-reviewer-{index}")]
                raw = b"\n " + encode(original) + b"\n"
                output = context["review_requests"][0]["result_path"]
                saved = self.invoke("save", "--repo", str(self.root), "--packet", context["packet_path"],
                                    "--output", output, raw=raw, reviewer=index)
                if legacy:
                    # Reading the older shape remains supported. Editing an
                    # already admitted ready Packet cannot reuse its locator.
                    # Genuine locator-free legacy transport is covered by the
                    # standalone handoff compatibility fixtures.
                    self.assertNotEqual(saved.returncode, 0)
                    self.assertEqual(json.loads(saved.stdout)["code"], "review_packet_stale")
                    self.assertFalse((self.root / output).exists())
                else:
                    self.assertEqual(saved.returncode, 0, saved.stdout)
                    submitted = self.invoke("submit", "--repo", str(self.root), "--packet", context["packet_path"], output)
                    self.assertEqual(submitted.returncode, 0, submitted.stdout)
                    self.assertEqual((self.root / output).read_bytes(), raw)
                self.assertEqual(path.read_bytes(), original_packet)
                print(f"AUTHORITY_REF legacy={legacy} added_packet_bytes={added_bytes}; "
                      "reference_only_lookup=unneeded_when_present; read_source_calls=1; tokens=unmeasured")
                # Optional compatibility must not hide a mismatching supplied
                # reference, nor any of the old Contract or target fields.
                for change in (lambda p: p["contract"].update(authority_ref="different-ref"),
                               lambda p: p["contract"].update(scope="Different scope"),
                               lambda p: p["contract"].update(revision=2),
                               lambda p: p["review_target"].update(generation=2)):
                    broken = copy.deepcopy(packet)
                    change(broken)
                    # Keep the template structurally consistent: this checks
                    # live comparison, not only the pure shape validator.
                    from task_governance_tool.review_results import review_result_template
                    broken["result_template"] = review_result_template(task, broken["contract"]["revision"], broken["review_target"])
                    path.write_bytes(encode(broken))
                    failed = self.read(context["packet_path"])
                    self.assertNotEqual(failed.returncode, 0, failed.stdout)
                    self.assertEqual(json.loads(failed.stdout)["code"], "review_packet_stale")
                path.write_bytes(original_packet)
                self.cli("task", "edit", task, "--status", "ready")

    def test_complete_packet_display_and_original_registration_conserve_meaning(self):
        from task_governance_tool.review_results import normalize_review_results
        task = self.task()
        _, prepared = self.prepare(task)
        packet_path = prepared["handoff"]["packet_path"]
        original_packet = (self.root / packet_path).read_bytes()
        packet = json.loads(original_packet)
        before = file_snapshot(self.root)
        result = self.read(packet_path)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(file_snapshot(self.root), before)
        view = json.loads(result.stdout)
        self.assertEqual(result.stdout, encode(view) + b"\n")
        self.assertIn("日本語".encode("utf-8"), result.stdout)
        self.assertEqual(set(view), (set(packet) - {"receipt_command"}) |
                         {"review_material", "context_check", "warnings", "verification_guidance"})
        for key in packet.keys() - {"result_instructions", "receipt_command", "verification_evidence"}:
            self.assertEqual(view[key], packet[key], key)
        self.assertEqual(view["context_check"], "matched_at_read")
        self.assertEqual(view["verification_evidence"]["source_kind"], "not_required")
        self.assertFalse(view["verification_evidence"]["gate"]["required"])
        self.assertIsNone(view["verification_evidence"]["current_receipt"])
        self.assertEqual(view["result_instructions"], review_result_instructions(independent=True))
        # required_output is only a route to the complete format instructions;
        # the generated read already supplies them without another lookup.
        output_route, = view["required_output"]
        self.assertIn("result_template", output_route)
        self.assertIn("result_instructions", output_route)
        instructions = " ".join(view["result_instructions"])
        for preserved in ("all Findings", "including low", "file/line", "risks",
                          "corrections", "role is uncertain", "unknown declarations unknown",
                          "review_material", "verification_guidance", "verification_evidence",
                          "fixed save command", "ok=true,status=saved", "lost acknowledgement",
                          "never overwrite or blindly repeat save"):
            self.assertIn(preserved, instructions)
        self.assertEqual(view["review_material"]["status"], "requires_supplied_material")
        self.assertEqual(view["result_template"]["receipts"], packet["result_template"]["receipts"])
        self.assertIsNone(view["result_template"]["receipts"][0]["kind"])
        with self.assertRaises(handoff.ReviewEvidenceError):
            normalize_review_results(view["result_template"], review_tier=2)
        original = copy.deepcopy(view["result_template"])
        original["receipts"] = [receipt("independent-view", verdict="changes_requested", findings=[
            {"severity": "medium", "summary": "example.py:1 Fix the boundary"},
            {"severity": "low", "summary": "example.py:2 Preserve this too"}])]
        raw = b"\n " + encode(original) + b"\n"
        old_original = copy.deepcopy(packet["result_template"])
        old_original["receipts"] = copy.deepcopy(original["receipts"])
        self.assertEqual(raw, b"\n " + encode(old_original) + b"\n")
        saved = self.invoke("save", "--repo", str(self.root), "--packet", packet_path,
                            "--output", "reviews/g1/review-1.json", raw=raw, reviewer=0)
        self.assertEqual(saved.returncode, 0, saved.stdout)
        submitted = self.invoke("submit", "--repo", str(self.root), "--packet", packet_path,
                                "reviews/g1/review-1.json")
        self.assertEqual(submitted.returncode, 0, submitted.stdout)
        registered = json.loads(submitted.stdout)["data"]["receipts"][0]
        self.assertEqual(registered["receipt"]["verdict"], "changes_requested")
        self.assertEqual([(f["finding"]["severity"], f["finding"]["summary"]) for f in registered["findings"]],
                         [(f["severity"], f["summary"]) for f in original["receipts"][0]["findings"]])
        self.assertEqual((self.root / "reviews/g1/review-1.json").read_bytes(), raw)
        self.assertEqual((self.root / packet_path).read_bytes(), original_packet)
        self.assertEqual(sorted(p.name for p in (self.root / "reviews/g1").iterdir()),
                         ["packet.json", "review-1.json", "review-1.json.session.json"])
        print(f"REVIEWER_VIEW packet_bytes={len(encode(packet))}->{len(encode(view))}; "
              "outer_read/save/submit_calls=1/1/1->1/1/1; "
              "display_helper_calls=0->1; registration_cli_calls=1->1; tokens=unmeasured")

    def test_removed_role_incomplete_packet_and_output_loss_never_yield_success(self):
        _, prepared = self.prepare(self.task())
        relative = prepared["handoff"]["packet_path"]
        path = self.root / relative
        raw = path.read_bytes()
        help_result = self.invoke("read", "--help")
        self.assertEqual(help_result.returncode, 0, help_result.stdout)
        self.assertNotIn(b"--role", help_result.stdout)
        for required in (b"--repo", b"--packet"):
            self.assertIn(required, help_result.stdout)
        before = file_snapshot(self.root)
        for options in (("--role", "independent"), ("--role", "unknown"), ("--role", "self_review_fallback")):
            failed = self.read(relative, *options)
            self.assertNotEqual(failed.returncode, 0)
            self.assertFalse(json.loads(failed.stdout)["ok"])
        self.assertEqual(file_snapshot(self.root), before)
        invalid = [b"{", raw[:-1], raw + b" " * handoff_transport.PACKET_LIMIT]
        for change in (lambda p: p["contract"].pop("scope"),
                       lambda p: p["result_template"]["review_target"].update(generation=8),
                       lambda p: p["task"].update(review_tier=None),
                       lambda p: p.update(required_output=[])):
            packet = json.loads(raw)
            change(packet)
            invalid.append(encode(packet))
        for broken in invalid:
            path.write_bytes(broken)
            failed = self.read(relative)
            self.assertNotEqual(failed.returncode, 0)
            self.assertFalse(json.loads(failed.stdout)["ok"])
            self.assertNotIn("result_template", json.loads(failed.stdout))
        path.write_bytes(raw)
        bounded = json.loads(raw)
        bounded.update(changed_paths_available=True, changed_paths=["first.py"],
                       changed_paths_total=2, changed_paths_truncated=True)
        path.write_bytes(encode(bounded))
        view = self.read(relative)
        self.assertNotEqual(view.returncode, 0, view.stdout)
        self.assertEqual(json.loads(view.stdout)["code"], "review_packet_stale")
        path.write_bytes(raw)
        with mock.patch.object(handoff_transport, "emit_json", return_value=False), \
             mock.patch.object(handoff_transport, "write_exclusive") as write, \
             mock.patch.object(preparation, "_capture", wraps=preparation._capture) as source:
            code = handoff.main(["read", "--repo", str(self.root), "--packet", relative])
        self.assertEqual(code, 1)
        write.assert_not_called()
        source.assert_called_once()
        self.assertEqual(source.call_args.args[0][3:5], ["review", "prepare"])
        self.assertEqual(path.read_bytes(), raw)


class ReviewerMaterialTests(PreparationFixture):
    def git(self, *args):
        from task_governance_tool.completion import safe_git_command, safe_git_environment
        result = subprocess.run([*safe_git_command(self.root), *args], capture_output=True,
                                env=safe_git_environment(), check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def committed_fixture(self):
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.root / "source.py").write_text("value = 1\n", encoding="utf-8")
        (self.root / "AGENTS.md").write_text("Read SPEC.md.\n", encoding="utf-8")
        (self.root / "SPEC.md").write_text("The value must be 2.\n", encoding="utf-8")
        self.git("add", "--", ".gitignore", "source.py", "AGENTS.md", "SPEC.md")
        self.git("commit", "--quiet", "-m", "Fixture basis")
        return self.git("rev-parse", "HEAD").decode().strip()

    def test_first_snapshot_request_locates_fixed_material_without_live_git(self):
        base = self.committed_fixture()
        (self.root / "source.py").write_bytes(b"value = 2\n")
        self.git("add", "--", "source.py")
        (self.root / "source.py").write_bytes(b"private unstaged text\n")
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "00000000-0000-4000-8000-000000000001"}):
            task = self.task()
            completed, prepared = self.prepare(task, options=["--kind", "git_snapshot"])
        self.assertEqual(completed.returncode, 0, completed.stdout)
        handoff = prepared["handoff"]
        packet_path = self.root / handoff["packet_path"]
        packet = json.loads(packet_path.read_bytes())
        index_path = packet_path.parent.parent / "material.json"
        self.assertFalse(index_path.exists())
        fixed = {"task_id": task, "target": packet["review_target"], "base": base,
                 "commit": self.git("cat-file", "commit", base).hex(),
                 "tree": self.git("cat-file", "tree", base + "^{tree}").hex(),
                 "index": self.git("ls-files", "--stage", "-z").hex(),
                 "diff": self.git("diff", "--cached", base).decode(),
                 "source": self.git("show", ":source.py").decode(),
                 "rules": self.git("show", ":SPEC.md").decode()}
        index_path.write_bytes(encode(fixed))
        def git_object_id(kind, body):
            algorithm = "sha1" if len(base) == 40 else "sha256"
            return hashlib.new(algorithm, kind + b" " + str(len(body)).encode() + b"\0" + body).hexdigest()

        for row in handoff["review_requests"]:
            request = row["request"].split("\n\nRead command:", 1)[0]
            fields = dict(line.split(": ", 1) for line in request.splitlines()
                          if line.startswith(("Saved Packet: ", "Expected Packet SHA-256: ", "Owner-supplied snapshot index ")))
            # The reviewer has only the text of the initial assignment and file reads.
            received = Path(fields["Saved Packet"]).read_bytes()
            self.assertEqual(hashlib.sha256(received).hexdigest(), fields["Expected Packet SHA-256"])
            material = json.loads(Path(fields["Owner-supplied snapshot index (if provided)"]).read_bytes())
            assigned = json.loads(received)
            self.assertEqual(material["task_id"], assigned["task"]["task_id"])
            self.assertEqual(material["target"], assigned["review_target"])
            commit = bytes.fromhex(material["commit"])
            self.assertEqual(git_object_id(b"commit", commit), assigned["review_target"]["base_revision"])
            self.assertEqual(commit.splitlines()[0], b"tree " + git_object_id(b"tree", bytes.fromhex(material["tree"])).encode())
            manifest = bytearray(b"taskgov-git-snapshot-v1\0" + material["base"].encode() + b"\0")
            blobs = {}
            for entry in bytes.fromhex(material["index"]).split(b"\0")[:-1]:
                header, path = entry.split(b"\t", 1)
                mode, oid, stage = header.split()
                self.assertEqual(stage, b"0")
                manifest.extend(b"\0".join((mode, oid, path, b"")))
                blobs[path.decode()] = oid.decode()
            self.assertEqual("sha256:" + hashlib.sha256(manifest).hexdigest(), material["target"]["value"])
            self.assertEqual(assigned["changed_paths"], ["source.py"])
            self.assertEqual(git_object_id(b"blob", material["source"].encode()), blobs["source.py"])
            self.assertEqual(git_object_id(b"blob", material["rules"].encode()), blobs["SPEC.md"])
            self.assertIn("+value = 2", material["diff"])
            self.assertNotIn("private unstaged", material["diff"])
            self.assertEqual(material["rules"].splitlines(), ["The value must be 2."])
            self.assertNotEqual(git_object_id(b"blob", b"changed export"), blobs["source.py"])
            self.assertNotEqual(hashlib.sha256(received + b" ").hexdigest(), fields["Expected Packet SHA-256"])
            self.assertNotEqual(dict(material["target"], generation=0), assigned["review_target"])
            self.assertIn("missing required proof or unreadable material prevents PASS", request)

    def displayed(self, packet, *, details=False):
        options = ["--material-details"] if details else []
        return self.invoke("read", "--repo", str(self.root), "--packet", packet, *options)

    def material_read(self, command, *, environment=None, posix=False, raw=None, decode_text=True):
        if os.name == "nt" and not posix:
            import base64
            arguments = ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                         base64.b64encode(command.encode("utf-16le")).decode("ascii")]
        elif os.name == "nt":
            # Portable POSIX argv preservation; native /bin/sh runs on POSIX.
            arguments = shlex.split(command)
        else:
            arguments = ["/bin/sh", "-c", command]
        result = subprocess.run(arguments, input=raw, capture_output=True, env=environment, check=False)
        # Existing content-oracle cases compare exact recovered bytes. Protocol
        # and partial-page assertions use invoke() directly in delivery tests.
        if result.returncode == 0 and decode_text:
            try:
                page = json.loads(result.stdout)
            except (ValueError, UnicodeError):
                page = {}
            if isinstance(page, dict) and page.get("status") == "complete" and "text" in page:
                result.stdout = page["text"].encode("utf-8")
        return result

    def inventory(self, material):
        result = self.material_read(material["inventory_command"])
        self.assertEqual(result.returncode, 0, result.stdout)
        return json.loads(result.stdout)

    def material_document(self, command, *, expected_identity=None):
        chunks, position, identity, digest, total = [], 0, expected_identity, None, None
        self.assertTrue(command)
        while command:
            result = self.material_read(command, decode_text=False)
            self.assertEqual(result.returncode, 0, result.stdout)
            page = json.loads(result.stdout)
            self.assertEqual(page["start"], position)
            if identity is not None:
                self.assertEqual(page["identity"], identity)
            if digest is not None:
                self.assertEqual(page["content_sha256"], digest)
                self.assertEqual(page["total_bytes"], total)
            identity, digest = page["identity"], page["content_sha256"]
            total = page["total_bytes"]
            chunks.append(page["text"].encode())
            self.assertEqual(page["end"], position + len(chunks[-1]))
            self.assertLessEqual(page["end"], total)
            more = page["end"] < total
            self.assertEqual(page["status"], "partial" if position or more else "complete")
            self.assertEqual(page["next_start"], page["end"] if more else None)
            self.assertEqual(bool(page["next_command"]), more)
            if more:
                self.assertGreater(page["end"], position)
            position = page["end"]
            command = page["next_command"]
        complete = b"".join(chunks)
        self.assertEqual(len(complete), page["total_bytes"])
        self.assertEqual(hashlib.sha256(complete).hexdigest(), digest)
        return complete

    def material_for_content(self, result, packet, *, repo=None):
        """Opt-in content oracle; protocol/limit tests keep their raw responses."""
        self.assertEqual(result.returncode, 0, result.stdout)
        view = json.loads(result.stdout)
        raw = ((repo or self.root) / packet).read_bytes()
        target = json.loads(raw)["review_target"]
        self.assertEqual(view["review_target"], target)
        if view.get("status") != "partial":
            return view["review_material"]
        digest = hashlib.sha256(raw).hexdigest()
        self.assertEqual(view["packet_sha256"], digest)
        material = json.loads(self.material_document(
            view["material_command"], expected_identity={"packet_sha256": digest, "section": "material"}))
        entries, total = [], None
        command = material["changes_command"]
        while command:
            response = self.material_read(command, decode_text=False)
            self.assertEqual(response.returncode, 0, response.stdout)
            page = json.loads(response.stdout)
            self.assertEqual(page["status"], "list")
            self.assertEqual(page["packet_sha256"], digest)
            self.assertEqual(page["review_target"], target)
            self.assertEqual(page["dependency_revision"], material["dependency_revision"])
            self.assertEqual(page["start"], len(entries))
            if total is not None:
                self.assertEqual(page["total"], total)
            total = page["total"]
            entries.extend(page["entries"])
            self.assertEqual(page["end"], len(entries))
            self.assertLessEqual(page["end"], total)
            self.assertEqual(page["remaining"], total - len(entries))
            more = len(entries) < total
            self.assertEqual(page["next_start"], len(entries) if more else None)
            self.assertEqual(bool(page["next_command"]), more)
            if more:
                self.assertTrue(page["entries"])
            command = page["next_command"]
        self.assertEqual(len(entries), total)
        self.assertEqual([row["ordinal"] for row in entries], list(range(len(entries))))
        material["changes"] = entries
        return material

    def test_complete_matching_authority_is_reused_without_detail_lookup_before_save(self):
        base = self.committed_fixture()
        # This already-held complete authority has an exact immutable source,
        # unlike an ambient file or inherited prose with no version binding.
        held_agents = self.git("show", base + ":AGENTS.md")
        held_agents_id = self.git("rev-parse", base + ":AGENTS.md").decode().strip()
        (self.root / "source.py").write_bytes(b"value = 2\n")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        context = prepared["handoff"]
        packet = context["packet_path"]
        original_packet = (self.root / packet).read_bytes()
        before = file_snapshot(self.root)
        displayed = self.displayed(packet)
        self.assertEqual(displayed.returncode, 0, displayed.stdout)
        view = json.loads(displayed.stdout)
        material = view["review_material"]
        self.assertEqual(material["verification_workspace"]["status"], "optional")
        self.assertNotIn("prepare_command", material["verification_workspace"])
        self.assertNotIn("cleanup_command", material["verification_workspace"])
        self.assertEqual(material["dependency_revision"], base)
        self.assertNotIn("unchanged_inventory", material)
        self.assertEqual(held_agents, b"Read SPEC.md.\n")
        # Normal material does not depend on the optional inventory traversal.
        with mock.patch.object(preparation, "_dependency_inventory", side_effect=AssertionError("unexpected inventory scan")):
            selectors = preparation._review_material(self.root, view["review_target"])
        self.assertEqual(selectors["changes"], material["changes"])
        self.assertNotIn("unchanged_inventory", selectors)
        # Omit the matching complete body; retrieve the still-needed rule and
        # all changed sides/diffs through the unchanged normal collect command.
        collected = self.material_read(material["collect_command"].replace(
            "<selected dependency paths as JSON array>", '["SPEC.md"]'))
        self.assertEqual(collected.returncode, 0, collected.stderr)
        delivery = json.loads(collected.stdout)
        self.assertNotIn(held_agents_id, delivery["bodies"])
        spec, = delivery["dependencies"]
        self.assertEqual((spec["path"], spec["revision"]), ("SPEC.md", base))
        self.assertEqual(delivery["bodies"][spec["body_id"]]["text"], "The value must be 2.\n")
        changed, = delivery["changes"]
        for side, text in (("before", "value = 1\n"), ("after", "value = 2\n")):
            self.assertEqual(delivery["bodies"][changed[side]["body_id"]]["text"], text)
        self.assertIn("+value = 2", delivery["patches"][changed["diff"]["patch_id"]]["text"])
        self.assertEqual(file_snapshot(self.root), before)
        self.assertEqual(view["result_instructions"], review_result_instructions(independent=True))
        payload = copy.deepcopy(view["result_template"])
        payload["receipts"] = [receipt("normal-material-reuse")]
        raw = encode(payload)
        output = context["review_requests"][0]["result_path"]
        saved = self.invoke("save", "--repo", str(self.root), "--packet", packet,
                            "--output", output, raw=raw, reviewer=0)
        self.assertEqual(saved.returncode, 0, saved.stdout)
        submitted = self.invoke("submit", "--repo", str(self.root), "--packet", packet, output)
        self.assertEqual(submitted.returncode, 0, submitted.stdout)
        self.assertEqual(json.loads(submitted.stdout)["data"]["receipts"][0]["receipt"]["verdict"], "pass")
        self.assertEqual((self.root / packet).read_bytes(), original_packet)
        self.assertEqual((self.root / output).read_bytes(), raw)

    def test_complete_small_diff_and_needed_context_do_not_require_large_unchanged_bodies(self):
        self.committed_fixture()
        prefix = b"# unchanged context\n" * 600
        suffix = b"# unrelated tail\n" * 1500
        before_body = prefix + b"value = 1\n" + suffix
        after_body = prefix + b"value = 2\n" + suffix
        (self.root / "source.py").write_bytes(before_body)
        self.git("-c", "core.autocrlf=false", "add", "--", "source.py")
        self.git("commit", "--quiet", "-m", "Large unchanged context")
        (self.root / "source.py").write_bytes(after_body)
        self.git("-c", "core.autocrlf=false", "add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        original_packet = (self.root / packet).read_bytes()
        view = json.loads(self.displayed(packet).stdout)
        material = view["review_material"]
        # Ambient contents cannot replace either fixed side or its needed range.
        (self.root / "source.py").write_bytes(b"ambient replacement\n")
        before_reads = file_snapshot(self.root)
        listed = self.material_read(material["changes_command"])
        self.assertEqual(listed.returncode, 0, listed.stdout)
        entries = json.loads(listed.stdout)["entries"]
        self.assertEqual(len(entries), 1)
        result = self.material_read(material["collect_command"].replace(
            "<selected dependency paths as JSON array>", '["AGENTS.md", "SPEC.md"]'))
        self.assertEqual(result.returncode, 0, result.stdout)
        collected = json.loads(result.stdout)
        self.assertEqual(collected["status"], "partial")
        self.assertEqual((collected["changes_total"], collected["remaining"], collected["next_start"]), (1, 0, None))
        change, = collected["changes"]
        for side in ("before", "after"):
            self.assertEqual(change[side]["object_id"], entries[0][side + "_object_id"])
            self.assertEqual(collected["bodies"][change[side]["body_id"]], {"status": "range_required"})
        self.assertEqual(change["diff"]["status"], "provided")
        patch = collected["patches"][change["diff"]["patch_id"]]["text"].encode()
        self.assertEqual(patch, self.git("diff", "--no-ext-diff", "--no-textconv",
            change["before"]["object_id"], change["after"]["object_id"], "--"))
        for dependency, expected in zip(collected["dependencies"], (b"Read SPEC.md.\n", b"The value must be 2.\n")):
            self.assertEqual(collected["bodies"][dependency["body_id"]]["text"].encode(), expected)
        # Only the required after-side window is obtained; unrelated suffix
        # pages remain explicitly unread, not a claimed complete file.
        start = len(prefix) - 80
        body_command = collected["blob_command"].replace("<object_id>", change["after"]["object_id"])
        result = self.material_read(body_command + " --start=" + str(start), decode_text=False)
        self.assertEqual(result.returncode, 0, result.stdout)
        context = json.loads(result.stdout)
        self.assertEqual(context["status"], "partial")
        self.assertEqual(context["content_sha256"], hashlib.sha256(after_body).hexdigest())
        self.assertEqual((context["start"], context["total_bytes"]), (start, len(after_body)))
        self.assertEqual(context["text"].encode(), after_body[start:context["end"]])
        self.assertIn("value = 2\n", context["text"])
        self.assertLess(context["end"], context["total_bytes"])
        stale = self.material_read(body_command + " --start=" + str(start)
                                   + " --content-sha256=" + "0" * 64, decode_text=False)
        self.assertNotEqual(stale.returncode, 0)
        self.assertEqual(json.loads(stale.stdout)["code"], "review_material_range_mismatch")
        self.assertNotIn(b"value = 2", stale.stdout)
        self.assertIn("Missing unrelated full bodies alone do not block review", collected["instructions"])
        self.assertIn("missing required context or diffs", collected["instructions"])
        self.assertEqual((self.root / packet).read_bytes(), original_packet)
        self.assertEqual(file_snapshot(self.root), before_reads)

    def test_conditional_material_details_recover_only_needed_content_and_revalidate(self):
        old = self.committed_fixture()
        old_spec = self.git("show", old + ":SPEC.md")
        (self.root / "SPEC.md").write_bytes(b"The value must now be 3.\n")
        (self.root / "later.py").write_bytes(b"dependency = True\n")
        self.git("add", "--", "SPEC.md", "later.py")
        self.git("commit", "--quiet", "-m", "Current rules and later dependency")
        current = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / "source.py").write_bytes(b"value = 3\n")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        before = file_snapshot(self.root)
        normal_result = self.displayed(packet)
        self.assertEqual(normal_result.returncode, 0, normal_result.stdout)
        normal = json.loads(normal_result.stdout)
        material = normal["review_material"]
        self.assertNotEqual(material["dependency_revision"], old)
        self.assertEqual(material["dependency_revision"], current)
        detailed_result = self.material_read(material["recovery_command"])
        self.assertEqual(detailed_result.returncode, 0, detailed_result.stderr)
        detailed = json.loads(detailed_result.stdout)
        details = detailed["review_material"]
        self.assertGreaterEqual(detailed["verification_evidence"].pop("observed_at"),
                                normal["verification_evidence"].pop("observed_at"))
        self.assertEqual({k: v for k, v in normal.items() if k != "review_material"},
                         {k: v for k, v in detailed.items() if k != "review_material"})
        self.assertNotIn("unchanged_inventory", material)
        self.assertNotIn("unchanged_inventory", details)
        self.assertEqual(self.inventory(details)["status"], "list")
        for name in ("changes", "comparison_base", "dependency_revision", "collect_command"):
            self.assertEqual(material[name], details[name])
        for name in ("blob_command", "blob_batch_command", "diff_command", "dependency_command", "directory_command"):
            self.assertNotIn(name, material)
            self.assertIn(name, details)
        self.assertLess(len(normal_result.stdout), len(detailed_result.stdout))
        for condition in ("immutable object identity", "incomplete/unknown", "truncat",
                          "Project reread obligations", "before/after context", "Known paths need no inventory",
                          "Only explicit inventory_command"):
            self.assertIn(condition, " ".join(material["instructions"]))
        # Wrong-version, unknown, missing or truncated prior text cannot replace
        # the selected immutable body. Recovery returns it without successful siblings.
        for path, expected in (("SPEC.md", b"The value must now be 3.\n"),
                               ("later.py", b"dependency = True\n")):
            recovered = self.material_read(details["dependency_command"].replace("<project-relative-path>", path))
            self.assertEqual((recovered.returncode, recovered.stdout), (0, expected), recovered.stderr)
            self.assertNotEqual(recovered.stdout, old_spec)
            self.assertNotIn(b"value = 3", recovered.stdout)
        missing = self.material_read(details["dependency_command"].replace("<project-relative-path>", "absent.py"))
        self.assertNotEqual(missing.returncode, 0)
        self.assertEqual(json.loads(missing.stdout)["status"], "incomplete")
        self.assertEqual(file_snapshot(self.root), before)
        (self.root / "source.py").write_bytes(b"value = 4\n")
        self.git("add", "--", "source.py")
        stale = self.material_read(material["recovery_command"])
        self.assertNotEqual(stale.returncode, 0)
        self.assertEqual(json.loads(stale.stdout)["code"], "review_target_mismatch")

    def test_inventory_discovers_unchanged_tests_and_batches_selected_exact_blobs(self):
        self.committed_fixture()
        sources = {"checks/behavior.py": "# 日本語\r\nfrom source import value\r\nassert value == 2\r\n".encode("utf-8"),
                   "support/values.py": b"expected = 2"}
        for path, raw in sources.items():
            (self.root / path).parent.mkdir(exist_ok=True)
            (self.root / path).write_bytes(raw)
        self.git("-c", "core.autocrlf=false", "add", "--", *sources)
        self.git("commit", "--quiet", "-m", "Unchanged review dependencies")
        base = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / "source.py").write_bytes(b"value = 2\n")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        (self.root / "checks/behavior.py").write_bytes(b"unreviewed ambient replacement\n")
        packet = prepared["handoff"]["packet_path"]
        material = self.material_for_content(self.displayed(packet, details=True), packet)
        inventory = self.inventory(material)
        self.assertEqual(inventory["status"], "list")
        self.assertEqual(material["dependency_revision"], base)
        self.assertEqual(inventory["remaining"], 0)
        self.assertEqual(inventory["total"], inventory["end"])
        listed = {row["path"]: row for row in inventory["entries"]}
        self.assertNotIn("source.py", listed)
        selected = [material["changes"][0]["after_object_id"],
                    listed["checks/behavior.py"]["object_id"], listed["support/values.py"]["object_id"]]
        before = file_snapshot(self.root)
        actual = self.material_read(material["blob_batch_command"], raw=("\n".join(selected) + "\n").encode())
        self.assertEqual(actual.returncode, 0, actual.stderr)
        batch = json.loads(actual.stdout)
        self.assertEqual(batch["status"], "complete")
        self.assertEqual(batch["object_ids"], selected)
        self.assertEqual([batch["bodies"][oid]["text"].encode() for oid in selected], [b"value = 2\n", *sources.values()])
        self.assertEqual(file_snapshot(self.root), before)

    def test_collect_supplies_exact_deduplicated_bodies_and_patch_without_extra_parent_input(self):
        self.committed_fixture()
        text = "# 日本語\r\nvalue = 2"
        paths = ["O‘Brien; $x & 日本語.md", "same.md"]
        for path in paths:
            (self.root / path).write_bytes(text.encode())
        self.git("-c", "core.autocrlf=false", "add", "--", *paths)
        self.git("commit", "--quiet", "-m", "Known dependencies")
        base = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / "source.py").write_bytes(text.encode())
        self.git("-c", "core.autocrlf=false", "add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        view = json.loads(self.displayed(packet).stdout)
        self.assertNotIn(text, json.dumps(view, ensure_ascii=False))
        material = view["review_material"]
        selected = [*paths, "source.py", "AGENTS.md", paths[0]]
        command = material["collect_command"].replace(
            "<selected dependency paths as JSON array>", json.dumps(selected, ensure_ascii=False))
        (self.root / "source.py").write_text("unreviewed ambient value", encoding="utf-8")
        before = file_snapshot(self.root)
        actual = self.material_read(command, environment=dict(os.environ, GIT_DIR="absent.git", GIT_NO_LAZY_FETCH="0"))
        self.assertEqual(actual.returncode, 0, actual.stderr)
        collected = json.loads(actual.stdout)
        self.assertEqual(collected["status"], "complete")
        self.assert_lossless_collection(collected, material["changes"])
        self.assertEqual(collected["review_target"], view["review_target"])
        self.assertEqual(len(collected["dependencies"]), 4)
        change, = collected["changes"]
        oid = change["after"]["object_id"]
        self.assertEqual(collected["bodies"][oid], {"status": "provided", "text": text, "byte_count": len(text.encode())})
        self.assertEqual(len(collected["bodies"]), 3)
        for dep in collected["dependencies"][:3]:
            self.assertEqual(dep["body_id"], oid)
            self.assertEqual(dep["side"], "dependency")
        self.assertEqual(collected["dependencies"][0]["revision"], base)
        self.assertEqual(collected["dependencies"][2]["revision"], view["review_target"]["value"])
        self.assertEqual(change["before"]["revision"], base)
        self.assertEqual(change["after"]["side"], "after")
        self.assertEqual(collected["bodies"][change["before"]["object_id"]]["text"].encode(),
                         self.git("cat-file", "blob", change["before"]["object_id"]))
        self.assertEqual(collected["patches"][change["diff"]["patch_id"]]["text"].encode(),
                         self.git("diff", "--no-ext-diff", "--no-textconv", change["before"]["object_id"], oid, "--"))
        self.assertEqual(file_snapshot(self.root), before)

    def assert_lossless_collection(self, collected, manifest):
        """Compare with the prior presentation, not another product consumer."""
        old = copy.deepcopy(collected)
        del old["patches"]
        for row, old_row, entry in zip(collected["changes"], old["changes"], manifest, strict=True):
            self.assertEqual(set(row), {"ordinal", "kind", "before", "after", "diff"})
            self.assertEqual((row["ordinal"], row["kind"]), (entry["ordinal"], entry["kind"]))
            for side, path_key in (("before", "old_path"), ("after", "new_path")):
                source = row[side]
                if entry[path_key] is None:
                    self.assertIsNone(source)
                    continue
                self.assertEqual(set(source), {"path", "revision", "revision_kind", "side",
                                               "mode", "object_id", "body_id", "status"})
                self.assertEqual((source["path"], source["mode"], source["object_id"], source["side"]),
                                 (entry[path_key], entry[side + "_mode"], entry[side + "_object_id"], side))
            old_row.update(entry)
            if row["diff"].get("patch_id"):
                patch = collected["patches"][row["diff"]["patch_id"]]
                expected = self.git("diff", "--no-ext-diff", "--no-textconv",
                                    row["before"]["object_id"], row["after"]["object_id"], "--")
                self.assertEqual(patch, {"status": "provided", "byte_count": len(expected),
                                         "text": expected.decode("utf-8")})
                old_row["diff"] = {"format": "git_patch", **patch}
        # Compare structural UTF-8 delivery bytes with identical guidance. This
        # is not a tokenizer measurement or a general performance assertion.
        sizes = tuple(len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
                      for value in (old, collected))
        self.assertLess(sizes[1], sizes[0])
        return sizes

    def test_collect_shares_only_complete_identical_patches_with_all_source_mappings(self):
        from task_governance_tool import review_material_collection as collection
        self.committed_fixture()
        initial = {"a.txt": b"same old\r\n", "b.txt": b"same old\r\n",
                   "c.txt": b"different old\n", "d.txt": b"mode one\n", "e.txt": b"mode two\n"}
        for path, raw in initial.items():
            (self.root / path).write_bytes(raw)
        self.git("-c", "core.autocrlf=false", "add", "--", *initial)
        self.git("commit", "--quiet", "-m", "Duplicate and distinct patch sources")
        base = self.git("rev-parse", "HEAD").decode().strip()
        for path in ("a.txt", "b.txt", "c.txt"):
            (self.root / path).write_bytes(b"same new\r\nwithout final newline")
        self.git("-c", "core.autocrlf=false", "add", "--", "a.txt", "b.txt", "c.txt")
        self.git("update-index", "--chmod=+x", "d.txt", "e.txt")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        view = json.loads(self.displayed(packet).stdout)
        material = view["review_material"]
        actual = self.material_read(material["collect_command"].replace(
            "<selected dependency paths as JSON array>", '["a.txt","b.txt","c.txt","AGENTS.md"]'))
        self.assertEqual(actual.returncode, 0, actual.stderr)
        collected = json.loads(actual.stdout)
        self.assert_lossless_collection(collected, material["changes"])
        rows = {row["after"]["path"]: row for row in collected["changes"]}
        self.assertEqual(len(collected["patches"]), 3)
        self.assertEqual(rows["a.txt"]["diff"], rows["b.txt"]["diff"])
        self.assertNotEqual(rows["a.txt"]["diff"], rows["c.txt"]["diff"])
        self.assertEqual(rows["d.txt"]["diff"], rows["e.txt"]["diff"])
        self.assertEqual(collected["patches"][rows["d.txt"]["diff"]["patch_id"]]["text"], "")
        for row in rows.values():
            self.assertEqual((row["before"]["revision"], row["before"]["revision_kind"]), (base, "git_treeish"))
            self.assertEqual((row["after"]["revision"], row["after"]["revision_kind"]),
                             (view["review_target"]["value"], "git_snapshot"))
        self.assertEqual(len({row["body_id"] for row in collected["dependencies"][:3]}), 1)
        digest = hashlib.sha256((self.root / packet).read_bytes()).hexdigest()
        unique_bytes = max(sum(row["byte_count"] for row in collected[table].values()) for table in ("bodies", "patches"))
        # Exact capacity admits duplicate references without charging or reading
        # their patch twice. One byte less preserves explicit incomplete delivery.
        with mock.patch.object(collection, "TOTAL_BYTE_LIMIT", unique_bytes):
            bounded = collection.collect_material(self.root, packet, digest, io.BytesIO(b'["a.txt","b.txt","c.txt","AGENTS.md"]'))
        # Imported source and physical fixture have different executable paths;
        # the delivery and target mappings must still be identical.
        self.assertEqual({k:v for k,v in bounded.items() if not k.endswith("_command")},
                         {k:v for k,v in collected.items() if not k.endswith("_command")})
        with mock.patch.object(collection, "TOTAL_BYTE_LIMIT", unique_bytes - 1):
            limited = collection.collect_material(self.root, packet, digest, io.BytesIO(b'["a.txt","b.txt","c.txt","AGENTS.md"]'))
        self.assertEqual(limited["status"], "partial")
        self.assertTrue(any(row["diff"]["status"] == "range_required" for row in limited["changes"]))

    def test_collect_modes_rename_deleted_paths_and_whole_file_diffs(self):
        base = self.committed_fixture()
        blob = self.git("rev-parse", base + ":SPEC.md").decode().strip()
        self.git("mv", "--", "source.py", "renamed.py")
        self.git("rm", "--", "SPEC.md")
        self.git("update-index", "--chmod=+x", "AGENTS.md")
        self.git("update-index", "--add", "--cacheinfo", f"120000,{blob},link-text")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{base},submodule")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        material = json.loads(self.displayed(prepared["handoff"]["packet_path"]).stdout)["review_material"]
        command = material["collect_command"].replace("<selected dependency paths as JSON array>",
                                                     '["source.py","SPEC.md","renamed.py","link-text"]')
        actual = self.material_read(command)
        collected = json.loads(actual.stdout)
        self.assertEqual(collected["status"], "incomplete")
        self.assert_lossless_collection(collected, material["changes"])
        deps = {row["path"]: row for row in collected["dependencies"]}
        self.assertEqual(deps["source.py"]["status"], "absent_at_target")
        self.assertEqual(deps["SPEC.md"]["status"], "absent_at_target")
        self.assertEqual(deps["renamed.py"]["status"], "provided")
        self.assertEqual(deps["link-text"]["mode"], "120000")
        self.assertEqual(collected["bodies"][blob]["text"], "The value must be 2.\n")
        changes = collected["changes"]
        rename = next(row for row in changes if row["kind"] == "rename" and row["after"]["path"] == "renamed.py")
        self.assertEqual((rename["before"]["path"], rename["after"]["path"]), ("source.py", "renamed.py"))
        self.assertEqual(rename["before"]["body_id"], rename["after"]["body_id"])
        submodule = next(row for row in changes if row["after"] and row["after"]["path"] == "submodule")
        self.assertEqual(submodule["after"]["status"], "submodule_unavailable")
        self.assertEqual(submodule["diff"]["status"], "source_unavailable")

    def test_collect_large_binary_missing_and_later_dependency_recovery(self):
        self.committed_fixture()
        from task_governance_tool import review_material_collection as collection
        contents = {"large.md": b"x" * (collection.BODY_BYTE_LIMIT + 1),
                    "binary.bin": b"\xff\0", "missing.md": b"missing", "later.md": b"later dependency"}
        for path, raw in contents.items():
            (self.root / path).write_bytes(raw)
        self.git("add", "--", *contents)
        self.git("commit", "--quiet", "-m", "Recovery fixtures")
        base = self.git("rev-parse", "HEAD").decode().strip()
        missing = self.git("rev-parse", base + ":missing.md").decode().strip()
        (self.root / "source.py").write_bytes(b"value = 2\n")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        material = self.material_for_content(self.displayed(packet, details=True), packet)
        object_path = self.root / ".git" / "objects" / missing[:2] / missing[2:]
        object_path.chmod(stat.S_IWRITE | stat.S_IREAD)
        object_path.unlink()
        digest = hashlib.sha256((self.root / packet).read_bytes()).hexdigest()
        result = self.invoke("material", "--repo", str(self.root), "collect", "--packet=" + packet,
                             "--packet-sha256=" + digest, raw=b'["large.md","binary.bin","missing.md"]')
        self.assertNotEqual(result.returncode, 0)
        collected = json.loads(result.stdout)
        self.assertEqual(collected["status"], "incomplete")
        self.assertEqual([row["status"] for row in collected["dependencies"]], ["range_required", "non_text", "unavailable"])
        self.assertTrue(all("text" not in collected["bodies"][row["object_id"]] for row in collected["dependencies"]))
        self.assertEqual(collected["changes"][0]["after"]["status"], "provided")
        for path in ("large.md", "later.md"):
            recovered = self.invoke("material", "--repo", str(self.root), "dependency", base, "--path=" + path)
            parts = []
            position = 0
            while True:
                self.assertEqual(recovered.returncode, 0, recovered.stderr)
                page = json.loads(recovered.stdout)
                self.assertEqual(page["start"], position)
                parts.append(page["text"].encode())
                position = page["end"]
                if page["next_start"] is None:
                    break
                recovered = self.invoke("material", "--repo", str(self.root), "dependency", base,
                                        "--path=" + path, "--start=" + str(position),
                                        "--content-sha256=" + page["content_sha256"])
            self.assertEqual(b"".join(parts), contents[path])

    def test_collect_rejects_invalid_input_changed_packet_and_target_without_bodies(self):
        self.committed_fixture()
        (self.root / "source.py").write_bytes(b"value = 2\n")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        raw_packet = (self.root / packet).read_bytes()
        arguments = ("material", "--repo", str(self.root), "collect", "--packet=" + packet,
                     "--packet-sha256=" + hashlib.sha256(raw_packet).hexdigest())
        snapshot = file_snapshot(self.root)
        for raw in (b"", b"{}", b'[1]', b'["../SPEC.md"]', b'["HEAD:SPEC.md"]', b'\xff', b'["SPEC.md",null]'):
            result = self.invoke(*arguments, raw=raw)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["status"], "incomplete")
            self.assertNotIn(b"Traceback", result.stderr)
        self.assertEqual(file_snapshot(self.root), snapshot)
        (self.root / packet).write_bytes(raw_packet + b"\n")
        result = self.invoke(*arguments, raw=b"[]")
        self.assertEqual(json.loads(result.stdout)["code"], "review_packet_stale")
        (self.root / packet).write_bytes(raw_packet)
        (self.root / "source.py").write_bytes(b"value = 3\n")
        self.git("add", "--", "source.py")
        result = self.invoke(*arguments, raw=b"[]")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["code"], "review_target_mismatch")

    def test_collect_commit_add_delete_and_aggregate_budget(self):
        from task_governance_tool import review_material_collection as collection
        base = self.committed_fixture()
        self.git("rm", "--", "source.py")
        (self.root / "added.py").write_bytes(b"new content without LF")
        self.git("add", "--", "added.py")
        self.git("commit", "--quiet", "-m", "Whole-file change")
        revision = self.git("rev-parse", "HEAD").decode().strip()
        _, prepared = self.prepare(self.task(), options=["--kind", "git_commit", "--revision", revision])
        packet = prepared["handoff"]["packet_path"]
        digest = hashlib.sha256((self.root / packet).read_bytes()).hexdigest()
        self.git("commit", "--quiet", "--allow-empty", "-m", "Later HEAD")
        result = collection.collect_material(self.root, packet, digest, io.BytesIO(b'["SPEC.md"]'))
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["dependencies"][0]["revision"], revision)
        for entry in result["changes"]:
            self.assertEqual(entry["diff"]["format"], "whole_file")
            self.assertEqual(entry["diff"]["operation"], entry["kind"])
            side = entry["after"] or entry["before"]
            self.assertEqual(entry["diff"]["body_id"], side["object_id"])
            self.assertEqual(result["bodies"][side["object_id"]]["text"].encode(), self.git("cat-file", "blob", side["object_id"]))
        with mock.patch.object(collection, "TOTAL_BYTE_LIMIT", 25):
            bounded = collection.collect_material(self.root, packet, digest, io.BytesIO(b'["SPEC.md"]'))
        self.assertEqual(bounded["status"], "partial")
        self.assertEqual(bounded["dependencies"][0]["status"], "range_required")
        self.assertLessEqual(sum(row.get("byte_count", 0) for row in bounded["bodies"].values()), 25)

    def test_directory_discovery_keeps_tree_coordinates_from_nested_project(self):
        from task_governance_tool.artifact_manifest import observe_staged_git_manifest

        self.committed_fixture()
        for path in ("checks/behavior.py", "nested/local.py", "nested/checks/behavior.py"):
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_bytes(b"original = True\n")
        self.git("add", "--", "checks", "nested")
        self.git("commit", "--quiet", "-m", "Nested project and sibling checks")
        revision = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / "source.py").write_bytes(b"value = 2\n")
        self.git("add", "--", "source.py")
        snapshot = observe_staged_git_manifest(self.root / "nested")
        targets = [
            {"kind": "git_commit", "value": revision, "base_revision": ""},
            {"kind": "git_snapshot", "value": snapshot.target_value,
             "base_revision": snapshot.target_base_revision},
        ]
        # The governed project fixes coordinates; ambient edits select no material.
        (self.root / "checks/behavior.py").write_bytes(b"ambient = False\n")
        before = file_snapshot(self.root)
        for target in targets:
            material = preparation._review_material(self.root / "nested", target)
            self.assertEqual(material["dependency_revision"], revision)
            for directory in ("", "checks"):
                with self.subTest(kind=target["kind"], directory=directory):
                    command = material["directory_command"].replace("<project-relative-directory>", directory)
                    actual = self.material_read(command)
                    expected = self.git("ls-tree", "--full-tree", "--no-abbrev", revision + ":nested/" + directory, "--")
                    self.assertTrue(expected)
                    self.assertEqual(actual.returncode, 0, actual.stderr)
                    self.assertEqual(actual.stdout, expected)
        self.assertEqual(file_snapshot(self.root), before)

    def test_nested_material_and_manual_completion_use_only_governed_paths(self):
        self.committed_fixture()
        nested = make_physical_install(self.root / "nested")
        project = nested.project_root
        helper = nested.skill_root / "scripts/review_handoff.py"
        prefix = project.relative_to(self.root).as_posix()
        (project / ".gitignore").write_text("/.taskgov/\n/.agents/\n/reviews/\n", encoding="utf-8")

        def cli(*args, success=True):
            result = nested.run(*args, "--json")
            self.assertEqual(result.returncode == 0, success, result.stdout or result.stderr)
            return json.loads(result.stdout)

        def invoke(*args, raw=None):
            return subprocess.run([sys.executable, "-I", "-S", str(helper), args[0],
                                   "--repo", str(project), *args[1:]], input=raw, capture_output=True,
                                  cwd=self.root, check=False)

        for name, body in {"AGENTS.md": "Nested rules.\n", "only-sub.md": "Only here.\n",
                           "source.py": "before\n", "remove.py": "removed\n",
                           "old.py": "renamed\n"}.items():
            (project / name).write_text(body, encoding="utf-8")
        (self.root / "only-root.md").write_text("Outside rules.\n", encoding="utf-8")
        self.git("add", "--", prefix, "only-root.md")
        self.git("commit", "--quiet", "-m", "Nested authority and sources")
        base = self.git("rev-parse", "HEAD").decode().strip()
        cli("setup")
        task_id = cli("task", "add", "--title", "Nested completion", "--status", "in_progress",
                      "--review-tier", "1", "--verification", "Focused nested fixture")["data"]["task"]["task_id"]
        (project / "source.py").write_text("after\n", encoding="utf-8")
        (project / "remove.py").unlink()
        (project / "old.py").rename(project / "new.py")
        (self.root / "source.py").write_text("outside change\n", encoding="utf-8")
        self.git("add", "--", prefix, "source.py")
        target = cli("review", "target", "set", task_id, "--kind", "git_snapshot")["data"]
        generation = target["task"]["review_target_generation"]
        prepared = invoke("prepare", "--directory", "reviews/snapshot", "receipt", task_id,
                          "--result", "pass", "--duration-ms", "1", "--scope-coverage", "full",
                          "--expected-target-generation", str(generation))
        self.assertEqual(prepared.returncode, 0, prepared.stdout)
        snapshot_packet = json.loads(prepared.stdout)["handoff"]["packet_path"]

        def inspect(packet):
            from task_governance_tool import review_workspace
            with self.assertRaises(handoff_transport.HandoffError) as unsupported:
                review_workspace._observation(project, json.loads((project / packet).read_bytes()))
            self.assertEqual(unsupported.exception.code, "review_workspace_nested_git_unsupported")
            read = invoke("read", "--packet", packet, "--material-details")
            self.assertEqual(read.returncode, 0, read.stdout)
            material = self.material_for_content(read, packet, repo=project)
            self.assertEqual(len(material["changes"]), 3)
            self.assertEqual({(row["kind"], row["old_path"], row["new_path"]) for row in material["changes"]},
                             {("modify", "source.py", "source.py"), ("delete", "remove.py", None),
                              ("rename", "old.py", "new.py")})
            listing = invoke("material", "inventory", "--packet=" + packet,
                             "--packet-sha256=" + hashlib.sha256((project / packet).read_bytes()).hexdigest())
            self.assertEqual(listing.returncode, 0, listing.stdout)
            inventory = {row["path"] for row in json.loads(listing.stdout)["entries"]}
            self.assertIn("AGENTS.md", inventory)
            self.assertIn("only-sub.md", inventory)
            self.assertNotIn("only-root.md", inventory)
            self.assertNotIn("SPEC.md", inventory)
            revision = material["dependency_revision"]
            for name, body in (("AGENTS.md", b"Nested rules.\n"), ("only-sub.md", b"Only here.\n")):
                result = invoke("material", "dependency", revision, "--path=" + name)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["text"].encode(), body)
            absent = invoke("material", "dependency", revision, "--path=only-root.md")
            self.assertNotEqual(absent.returncode, 0)
            listing = invoke("material", "directory", revision, "--path=")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            self.assertIn(b"only-sub.md", listing.stdout)
            self.assertNotIn(b"only-root.md", listing.stdout)
            original = (project / packet).read_bytes()
            delivery = invoke("material", "collect", "--packet", packet,
                              "--packet-sha256", hashlib.sha256(original).hexdigest(),
                              raw=encode(["AGENTS.md", "only-sub.md", "only-root.md", "source.py",
                                          "remove.py", "old.py", "new.py"]))
            self.assertEqual(delivery.returncode, 1, delivery.stdout)
            body = json.loads(delivery.stdout)
            deps = {row["path"]: row for row in body["dependencies"]}
            for name, text in (("AGENTS.md", "Nested rules.\n"), ("source.py", "after\n"),
                               ("new.py", "renamed\n")):
                self.assertEqual(body["bodies"][deps[name]["body_id"]]["text"], text)
            for name in ("only-root.md", "remove.py", "old.py"):
                self.assertEqual(deps[name]["status"], "absent_at_target")

        inspect(snapshot_packet)
        cli("review", "receipt", "add", task_id, "--reviewer", "fixture-human", "--kind", "independent",
            "--verdict", "pass", "--reviewer-class", "human", "--model-state", "not_applicable",
            "--skill-state", "not_applicable", "--context-relation", "external_context")
        self.git("commit", "--quiet", "-m", "Reviewed nested and unrelated changes")
        revision = self.git("rev-parse", "HEAD").decode().strip()
        completed = cli("task", "complete", task_id, "--completion-evidence-kind", "git_commit",
                        "--completion-revision", revision, "--verification-complete", "--review-complete")
        self.assertEqual(completed["data"]["task"]["status"], "done")
        self.assertEqual(self.git("rev-parse", "HEAD^").decode().strip(), base)

        commit_task = cli("task", "add", "--title", "Nested immutable commit", "--status", "in_progress",
                          "--review-tier", "1", "--verification-not-required", "Read-only fixture")["data"]["task"]["task_id"]
        prepared = invoke("prepare", "--directory", "reviews/commit", "target", commit_task,
                          "--kind", "git_commit", "--revision", revision)
        self.assertEqual(prepared.returncode, 0, prepared.stdout)
        inspect(json.loads(prepared.stdout)["handoff"]["packet_path"])

    def test_bounded_inventory_can_discover_omitted_new_dependency_at_fixed_revision(self):
        self.committed_fixture()
        (self.root / "later").mkdir()
        for index in range(135):
            (self.root / f"aaa-{index:03}.py").write_text("value = 0\n", encoding="utf-8")
        (self.root / "later/needed.py").write_text("required = True\n", encoding="utf-8")
        self.git("add", "--", "later", *(f"aaa-{index:03}.py" for index in range(135)))
        self.git("commit", "--quiet", "-m", "Larger dependency tree")
        revision = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / "source.py").write_text("from later.needed import required\n", encoding="utf-8")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        material = self.material_for_content(self.displayed(packet), packet)
        self.assertNotIn("unchanged_inventory", material)
        self.assertEqual(material["dependency_revision"], revision)
        # A known path is usable before any inventory or discovery operation;
        # ambient edits/new files cannot replace or extend its immutable tree.
        (self.root / "later/needed.py").write_text("ambient = True\n", encoding="utf-8")
        (self.root / "later/ambient.py").write_text("not in target\n", encoding="utf-8")
        collected = self.material_read(material["collect_command"].replace(
            "<selected dependency paths as JSON array>", '["later/needed.py"]'))
        self.assertEqual(collected.returncode, 0, collected.stderr)
        delivery = json.loads(collected.stdout)
        dependency, = delivery["dependencies"]
        self.assertEqual(dependency["revision"], revision)
        self.assertEqual(delivery["bodies"][dependency["body_id"]]["text"], "required = True\n")
        detailed = self.material_read(material["recovery_command"])
        self.assertEqual(detailed.returncode, 0, detailed.stderr)
        material = self.material_for_content(detailed, packet)
        inventory = self.inventory(material)
        self.assertGreater(inventory["remaining"], 0)
        self.assertLess(inventory["end"], inventory["total"])
        self.assertLessEqual(inventory["end"], preparation.INVENTORY_ENTRY_LIMIT)
        self.assertLessEqual(len(encode(inventory["entries"])), preparation.INVENTORY_BYTE_LIMIT)
        self.assertNotIn("later/needed.py", [row["path"] for row in inventory["entries"]])
        root = self.material_document(material["directory_command"].replace("<project-relative-directory>", ""))
        self.assertIn(b"later", root)
        actual = self.material_read(material["directory_command"].replace("<project-relative-directory>", "later"))
        self.assertEqual(actual.returncode, 0, actual.stderr)
        self.assertIn(b"needed.py", actual.stdout)
        self.assertNotIn(b"ambient.py", actual.stdout)
        expected_id = self.git("rev-parse", material["dependency_revision"] + ":later/needed.py").strip()
        self.assertIn(expected_id, actual.stdout)
        actual = self.material_read(material["blob_command"].replace("<object_id>", expected_id.decode()))
        self.assertEqual(actual.stdout.replace(b"\r\n", b"\n"), b"required = True\n")
        # Byte bounds are independent of count bounds; no false complete prefix.
        with mock.patch.object(preparation, "INVENTORY_BYTE_LIMIT", 2):
            bounded = preparation._dependency_inventory(self.root, material["dependency_revision"], material["changes"])
        self.assertEqual(bounded["entries"], [])
        self.assertEqual(bounded["total"], inventory["total"])
        self.assertTrue(bounded["truncated"])

    def test_inventory_modes_deletions_and_rename_do_not_restore_old_material(self):
        base = self.committed_fixture()
        blob = self.git("rev-parse", base + ":SPEC.md").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{blob},link-text")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{base},submodule")
        self.git("commit", "--quiet", "-m", "Special-mode fixture")
        self.git("mv", "--", "source.py", "renamed.py")
        self.git("rm", "--", "SPEC.md")
        self.git("update-index", "--chmod=+x", "AGENTS.md")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        for details in (False, True):
            with self.subTest(details=details):
                material = self.material_for_content(self.displayed(packet, details=details), packet)
                rows = {row["path"]: row for row in self.inventory(material)["entries"]}
                self.assertEqual(rows["link-text"]["mode"], "120000")
                self.assertEqual(rows["submodule"]["mode"], "160000")
                self.assertTrue(set(rows).isdisjoint({"source.py", "renamed.py", "SPEC.md", "AGENTS.md"}))
                self.assertEqual({entry["kind"] for entry in material["changes"]}, {"delete", "rename", "modify"})

    def test_snapshot_material_uses_immutable_objects_and_excludes_ambient_files(self):
        base = self.committed_fixture()
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        (self.root / "source.py").write_text("value = 999\n", encoding="utf-8")
        (self.root / "untracked.py").write_text("not reviewed\n", encoding="utf-8")
        before = file_snapshot(self.root)
        result = self.displayed(packet, details=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(file_snapshot(self.root), before)
        material = self.material_for_content(result, packet)
        self.assertEqual(material["status"], "git_objects_verified")
        self.assertEqual(material["dependency_revision"], base)
        self.assertEqual(len(material["changes"]), 1)
        entry = material["changes"][0]
        self.assertEqual(entry["new_path"], "source.py")
        self.assertEqual(self.git("cat-file", "blob", entry["after_object_id"]), b"value = 2\n")
        self.assertEqual(self.git("show", base + ":SPEC.md"), b"The value must be 2.\n")
        self.assertIn(b"+value = 2", self.git("diff", "--no-ext-diff", "--no-textconv",
                      entry["before_object_id"], entry["after_object_id"], "--"))
        # Execute the emitted object command with replacement refs present.
        self.git("replace", entry["after_object_id"], entry["before_object_id"])
        command = material["blob_command"].replace("<object_id>", entry["after_object_id"])
        actual = self.material_read(command)
        self.assertEqual(actual.returncode, 0, actual.stderr)
        self.assertEqual(actual.stdout.replace(b"\r\n", b"\n"), b"value = 2\n")
        # Subsequent mutations cannot silently become the old Packet's target.
        self.git("add", "--", "source.py")
        failed = self.displayed(packet)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(json.loads(failed.stdout)["code"], "review_target_mismatch")

    def test_material_commands_preserve_path_literals_and_sanitized_environment(self):
        self.committed_fixture()
        paths = ("docs/O'Brien; $x & 日本語.md", "docs/x'; echo unintended; '.md",
                 *(f"docs/O{quote}Brien.md" for quote in "‘’‚‛′＇"))
        (self.root / "docs").mkdir()
        for index, path in enumerate(paths):
            (self.root / path).write_text(f"dependency {index}\n", encoding="utf-8")
        self.git("add", "--", "docs")
        self.git("commit", "--quiet", "-m", "Quoted dependencies")
        revision = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        material = self.material_for_content(self.displayed(packet, details=True), packet)
        environment = dict(os.environ, GIT_DIR=str(self.root / "absent.git"),
                           GIT_OBJECT_DIRECTORY=str(self.root / "absent-objects"),
                           GIT_NO_LAZY_FETCH="0", GIT_OPTIONAL_LOCKS="1",
                           GIT_NO_REPLACE_OBJECTS="0", GIT_TERMINAL_PROMPT="1")
        before = file_snapshot(self.root)
        for index, path in enumerate(paths):
            escaped = (path.translate({ord(quote): quote * 2 for quote in "'‘’‚‛"})
                       if os.name == "nt" else path.replace("'", "'\"'\"'"))
            command = material["dependency_command"].replace("<project-relative-path>", escaped)
            actual = self.material_read(command, environment=environment)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(actual.stdout.replace(b"\r\n", b"\n"), f"dependency {index}\n".encode())
            # Fully bound generated arguments use the same literal rule.
            actual = self.material_read(preparation._material_command(self.root, "dependency", revision, "--path=" + path),
                                        environment=environment)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(actual.stdout.replace(b"\r\n", b"\n"), f"dependency {index}\n".encode())
            with mock.patch.object(preparation, "_shell", side_effect=shlex.join):
                template = preparation._material_command(self.root, "dependency", revision, "--path=<project-relative-path>")
            command = template.replace("<project-relative-path>", path.replace("'", "'\"'\"'"))
            actual = self.material_read(command, environment=environment, posix=True)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(actual.stdout.replace(b"\r\n", b"\n"), f"dependency {index}\n".encode())
        entry = material["changes"][0]
        command = material["diff_command"].replace("<before_object_id>", entry["before_object_id"]).replace(
            "<after_object_id>", entry["after_object_id"])
        actual = self.material_read(command, environment=environment)
        self.assertEqual(actual.returncode, 0, actual.stderr)
        self.assertIn(b"+value = 2", actual.stdout)
        self.assertEqual(file_snapshot(self.root), before)

    def test_missing_unchanged_dependency_is_not_lazily_fetched(self):
        base = self.committed_fixture()
        missing = self.git("rev-parse", base + ":SPEC.md").decode().strip()
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        self.git("config", "remote.fixture.promisor", "true")
        # An unavailable local-only remote: this test never uses a network URL.
        self.git("config", "remote.fixture.url", str(self.root / "absent-local-remote"))
        object_path = self.root / ".git" / "objects" / missing[:2] / missing[2:]
        object_path.chmod(stat.S_IWRITE | stat.S_IREAD)
        object_path.unlink()
        result = self.displayed(prepared["handoff"]["packet_path"], details=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        material = self.material_for_content(result, prepared["handoff"]["packet_path"])
        before = file_snapshot(self.root)
        actual = self.material_read(material["dependency_command"].replace("<project-relative-path>", "SPEC.md"),
                                    environment=dict(os.environ, GIT_NO_LAZY_FETCH="0"))
        self.assertNotEqual(actual.returncode, 0)
        self.assertEqual(json.loads(actual.stdout)["status"], "incomplete")
        self.assertNotIn(b"promisor", actual.stderr.lower())
        self.assertNotIn(b"remote", actual.stderr.lower())
        self.assertEqual(file_snapshot(self.root), before)
        # Missing batch objects stay explicit, retaining complete siblings.
        available = material["changes"][0]["after_object_id"]
        body = b"value = 2\n"
        actual = self.material_read(material["blob_batch_command"],
                                    raw=(available + "\n" + missing + "\n").encode())
        self.assertEqual(actual.returncode, 1, actual.stderr)
        batch = json.loads(actual.stdout)
        self.assertEqual(batch["bodies"][available]["text"].encode(), body)
        self.assertEqual(batch["bodies"][missing]["status"], "unavailable")
        recovered = self.material_read(material["blob_command"].replace("<object_id>", available))
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertEqual(recovered.stdout, body)
        self.assertEqual(file_snapshot(self.root), before)

    def test_short_material_commands_match_previous_fixed_wrapper_bytes_and_failures(self):
        base = self.committed_fixture()
        before_id = self.git("rev-parse", base + ":source.py").decode().strip()
        (self.root / "source.py").write_bytes("# 日本語\r\nvalue = 2".encode("utf-8"))
        self.git("-c", "core.autocrlf=false", "add", "--", "source.py")
        after_id = self.git("rev-parse", ":source.py").decode().strip()
        # These overrides must not enable external diff/text conversion.
        self.git("config", "diff.external", "missing-external-command")
        self.git("config", "diff.default.textconv", "missing-textconv-command")
        program = (
            "import subprocess,sys;from pathlib import Path;"
            "sys.path.insert(0,sys.argv[1]);"
            "from task_governance_tool.completion import safe_git_command,safe_git_environment;"
            "sys.exit(subprocess.call([*safe_git_command(Path(sys.argv[2])),*sys.argv[3:]],"
            "env=safe_git_environment()))"
        )  # Previous fixed wrapper from the Task's input revision, test-only oracle.
        missing = "f" * 40
        cases = [
            (("blob", after_id), ["cat-file", "blob", after_id], None),
            (("blob", missing), ["cat-file", "blob", missing], None),
            (("diff", before_id, after_id), ["diff", "--no-ext-diff", "--no-textconv", before_id, after_id, "--"], None),
            (("dependency", base, "--path=source.py"), ["show", base + ":source.py"], None),
            (("dependency", base, "--path=absent.py"), ["show", base + ":absent.py"], None),
            (("directory", base, "--path="), ["-c", "core.quotePath=false", "ls-tree", "--full-tree", "--no-abbrev", base + ":", "--"], None),
            (("batch",), ["cat-file", "--batch"], (after_id + "\n" + missing + "\n" + base + "\n").encode()),
        ]
        snapshot = file_snapshot(self.root)
        for short, arguments, raw in cases:
            with self.subTest(operation=short):
                old_command = preparation._shell([sys.executable, "-I", "-S", "-B", "-c", program,
                    str(self.helper.parent), str(self.root), *arguments])
                new_command = preparation._material_command(self.root, *short)
                self.assertLess(len(new_command.encode("utf-8")), len(old_command.encode("utf-8")))
                self.assertNotIn("import ", new_command)
                old = self.material_read(old_command, raw=raw)
                new = self.material_read(new_command, raw=raw)
                if short[0] == "batch":
                    page = json.loads(new.stdout)
                    self.assertEqual(page["status"], "incomplete")
                    self.assertEqual(page["bodies"][after_id]["text"].encode(), self.git("cat-file", "blob", after_id))
                    self.assertEqual(page["bodies"][missing]["status"], "unavailable")
                    self.assertEqual(page["bodies"][base]["status"], "unavailable")
                elif old.returncode == 0:
                    self.assertEqual((new.returncode, new.stdout), (0, old.stdout))
                else:
                    self.assertNotEqual(new.returncode, 0)
                    self.assertEqual(json.loads(new.stdout)["status"], "incomplete")
        self.assertEqual(file_snapshot(self.root), snapshot)

    def test_material_rejects_ambient_selectors_unsafe_paths_and_arbitrary_commands(self):
        base = self.committed_fixture()
        oid = self.git("rev-parse", base + ":SPEC.md").decode().strip()
        invalid = [
            ("blob", "HEAD:SPEC.md"), ("blob", oid[:8]), ("blob", "--not-an-object"),
            ("diff", base, "HEAD"), ("dependency", "HEAD", "--path=SPEC.md"),
            ("checkout", base), ("blob", oid, "--output=unexpected"),
            *(("dependency", base, "--path=" + path) for path in
              ("", "../SPEC.md", "./SPEC.md", "/SPEC.md", "a//b", "C:/SPEC.md", "a\\b", "NUL", "a\nb")),
            ("directory", base, "--path=../"),
        ]
        snapshot = file_snapshot(self.root)
        help_result = self.invoke("material", "--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn(b"blob,batch,diff,dependency,directory", help_result.stdout)
        for arguments in invalid:
            with self.subTest(arguments=arguments):
                result = self.invoke("material", "--repo", str(self.root), *arguments)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(b"The value must be", result.stdout)
        for raw in (b"HEAD\n", b"--help\n", b"\n", b"\xff\n", b"f" * 100 + b"\n",
                    (oid + "\nHEAD\n").encode()):
            with self.subTest(raw=raw):
                result = self.invoke("material", "--repo", str(self.root), "batch", raw=raw)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)["status"], "incomplete")
                self.assertNotIn(b"Traceback", result.stderr)
        for raw in (oid.encode(), (oid + "\r\n").encode()):
            result = self.invoke("material", "--repo", str(self.root), "batch", raw=raw)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"The value must be 2.", result.stdout)
        self.assertEqual(file_snapshot(self.root), snapshot)

    def test_material_link_is_text_and_child_environment_is_sanitized(self):
        from task_governance_tool.completion import safe_git_environment
        from types import SimpleNamespace

        base = self.committed_fixture()
        oid = self.git("rev-parse", base + ":SPEC.md").decode().strip()
        self.git("update-index", "--add", "--cacheinfo", f"120000,{oid},link")
        self.git("commit", "--quiet", "-m", "Immutable link text")
        revision = self.git("rev-parse", "HEAD").decode().strip()
        (self.root / "link").write_bytes(b"ambient must not be read")
        actual = self.invoke("material", "--repo", str(self.root), "dependency", revision, "--path=link")
        self.assertEqual(actual.returncode, 0, actual.stderr)
        self.assertEqual(json.loads(actual.stdout)["text"].encode(), b"The value must be 2.\n")
        environment = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="diff.external",
                           GIT_CONFIG_VALUE_0="unwanted", GIT_NO_LAZY_FETCH="0")
        other = self.git("rev-parse", revision + ":AGENTS.md").decode().strip()
        original_environment = dict(os.environ)
        actual = self.material_read(preparation._material_command(self.root, "diff", oid, other), environment=environment)
        self.assertEqual(actual.returncode, 0, actual.stdout)
        self.assertEqual(actual.stdout, self.git("diff", "--no-ext-diff", "--no-textconv", oid, other, "--"))
        self.assertEqual(dict(os.environ), original_environment)

    def test_commit_root_and_first_parent_material_ignore_new_head(self):
        root = self.committed_fixture()
        task = self.task()
        for index, revision in enumerate((root,)):
            _, prepared = self.prepare(task, options=["--kind", "git_commit", "--revision", revision],
                                       directory=f"reviews/commit{index}")
            (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
            self.git("add", "--", "source.py")
            self.git("commit", "--quiet", "-m", "Later commit")
            result = self.displayed(prepared["handoff"]["packet_path"])
            self.assertEqual(result.returncode, 0, result.stdout)
            material = self.material_for_content(result, prepared["handoff"]["packet_path"])
            self.assertEqual(material["dependency_revision"], root)
            self.assertTrue(all(e["kind"] == "add" for e in material["changes"]))
            collected = self.material_read(material["collect_command"].replace(
                "<selected dependency paths as JSON array>", "[]"))
            self.assertEqual(collected.returncode, 0, collected.stderr)
            self.assertTrue(all(entry["diff"]["format"] == "whole_file"
                                for entry in json.loads(collected.stdout)["changes"]))
        current = self.git("rev-parse", "HEAD").decode().strip()
        _, prepared = self.prepare(task, options=["--kind", "git_commit", "--revision", current],
                                   directory="reviews/second")
        result = self.displayed(prepared["handoff"]["packet_path"])
        self.assertEqual(result.returncode, 0, result.stdout)
        packet = prepared["handoff"]["packet_path"]
        material = self.material_for_content(result, packet)
        self.assertEqual(material["comparison_base"], root)
        self.assertEqual(material["dependency_revision"], current)
        self.assertNotIn("unchanged_inventory", material)
        detailed = self.material_read(material["recovery_command"])
        self.assertEqual(detailed.returncode, 0, detailed.stderr)
        inventory = self.inventory(self.material_for_content(detailed, packet))
        self.assertIn("SPEC.md", [row["path"] for row in inventory["entries"]])

    def test_live_contract_and_generation_drift_and_opaque_targets(self):
        task = self.cli("task", "add", "--title", "Contract drift", "--status", "in_progress",
                        "--review-tier", "2", "--contract-scope", "Initial scope",
                        "--verification-not-required", "Isolated transport fixture without executable changes",
                        "--contract-acceptance", "Focused acceptance")["task"]["task_id"]
        _, prepared = self.prepare(task)
        packet = prepared["handoff"]["packet_path"]
        self.cli("task", "edit", task, "--contract-scope", "Changed accepted scope",
                 "--contract-acceptance", "Focused acceptance",
                 "--contract-authority-ref", f"user_instruction:{task}:2",
                 "--contract-change-reason", "Fixture authority")
        failed = self.displayed(packet)
        self.assertNotEqual(failed.returncode, 0)
        # A semantic Contract revision clears the live target by contract.
        self.assertEqual(json.loads(failed.stdout)["code"], "review_target_missing")
        # The independent opaque-target case needs a free owner slot; a
        # review-pending Task now retains it just like an executing Task.
        self.cli("task", "edit", task, "--status", "cancelled")
        _, prepared = self.prepare(self.task(), options=["--kind", "external_revision", "--revision", "approved-revision"],
                                   directory="reviews/external")
        result = self.displayed(prepared["handoff"]["packet_path"])
        self.assertEqual(result.returncode, 0, result.stdout)
        material = json.loads(result.stdout)["review_material"]
        self.assertEqual(material["status"], "requires_supplied_material")
        self.assertIsNone(material["changes"])
        task = json.loads((self.root / prepared["handoff"]["packet_path"]).read_bytes())["task"]["task_id"]
        self.cli("review", "target", "set", task, "--kind", "external_revision", "--revision", "approved-revision")
        failed = self.displayed(prepared["handoff"]["packet_path"])
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(json.loads(failed.stdout)["code"], "review_packet_stale")

    def test_complete_delta_recovers_bounded_packet_paths_and_modes(self):
        self.committed_fixture()
        for number in range(101):
            (self.root / f"added-{number:03}.py").write_text(f"n = {number}\n", encoding="utf-8")
        self.git("add", "--", *(f"added-{number:03}.py" for number in range(101)))
        self.git("mv", "--", "source.py", "renamed.py")
        self.git("update-index", "--chmod=+x", "SPEC.md")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        result = self.displayed(packet)
        self.assertEqual(result.returncode, 0, result.stdout)
        view = json.loads(result.stdout)
        self.assertEqual(len(view["review_material"]["changes"]), 103)
        from task_governance_tool.review_delivery import transport_size
        self.assertGreater(transport_size(view), 24000)
        self.assertLessEqual(transport_size(view), 100000)
        raw = (self.root / packet).read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        self.assertTrue(json.loads(raw)["changed_paths_truncated"])
        entries, start = [], 0
        from task_governance_tool.review_delivery import fits
        while True:
            result = self.invoke("material", "--repo", str(self.root), "changes", "--packet=" + packet,
                                 "--packet-sha256=" + digest, "--start=" + str(start))
            self.assertEqual(result.returncode, 0, result.stdout)
            page = json.loads(result.stdout)
            self.assertTrue(fits(page))
            self.assertEqual(page["status"], "list")
            self.assertEqual((page["start"], page["total"]), (start, 103))
            self.assertEqual(page["packet_sha256"], digest)
            self.assertEqual(page["end"] - start, len(page["entries"]))
            entries.extend(page["entries"])
            if page["next_start"] is None:
                break
            start = page["next_start"]
        self.assertEqual(len(entries), 103)
        self.assertEqual(len({entry["ordinal"] for entry in entries}), 103)
        rename = next(e for e in entries if e["kind"] == "rename")
        self.assertEqual((rename["old_path"], rename["new_path"]), ("source.py", "renamed.py"))
        mode = next(e for e in entries if e["new_path"] == "SPEC.md")
        self.assertEqual((mode["before_mode"], mode["after_mode"]), ("100644", "100755"))

    def test_material_above_old_limit_is_complete_in_one_collection_and_read(self):
        self.committed_fixture()
        content = b"x" * 5444
        (self.root / "source.py").write_bytes(content)
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        digest = hashlib.sha256((self.root / packet).read_bytes()).hexdigest()
        before_snapshot = file_snapshot(self.root)
        result = self.invoke("material", "--repo", str(self.root), "collect", "--packet=" + packet,
                             "--packet-sha256=" + digest, raw=encode(["AGENTS.md", "SPEC.md"]))
        self.assertEqual(result.returncode, 0, result.stdout)
        page = json.loads(result.stdout)
        self.assertEqual(page["status"], "complete")
        self.assertIsNone(page["next_command"])
        self.assertEqual(len(page["dependencies"]), 2)
        row, = page["changes"]
        object_id = row["after"]["object_id"]
        self.assertEqual(page["bodies"][object_id]["text"].encode(), content)
        self.assertEqual(row["diff"]["status"], "provided")
        for table in (page["bodies"], page["patches"]):
            self.assertTrue(all(value["status"] == "provided" for value in table.values()))
            self.assertLessEqual(sum(value["byte_count"] for value in table.values()), 20000)
        result = self.invoke("material", "--repo", str(self.root), "blob", object_id)
        self.assertEqual(result.returncode, 0, result.stdout)
        body = json.loads(result.stdout)
        self.assertEqual(body["status"], "complete")
        self.assertEqual(body["text"].encode(), content)
        self.assertIsNone(body["next_command"])
        self.assertEqual(file_snapshot(self.root), before_snapshot)

    def test_individual_budgets_fit_but_combined_transport_requires_split(self):
        self.committed_fixture()
        (self.root / "source.py").write_bytes(b'"' * 8000)
        self.git("add", "--", "source.py")
        self.git("commit", "--quiet", "-m", "Escaped body fixture")
        (self.root / "source.py").write_bytes(b"\\" * 8000)
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        digest = hashlib.sha256((self.root / packet).read_bytes()).hexdigest()
        result = self.invoke("material", "--repo", str(self.root), "collect", "--packet=" + packet,
                             "--packet-sha256=" + digest, raw=b"[]")
        self.assertEqual(result.returncode, 0, result.stdout)
        page = json.loads(result.stdout)
        from task_governance_tool.review_delivery import fits
        self.assertTrue(fits(page))
        self.assertEqual(page["status"], "partial")
        row, = page["changes"]
        ids = [row[side]["object_id"] for side in ("before", "after")]
        self.assertEqual(sum(len(self.git("cat-file", "blob", oid)) for oid in ids), 16000)
        self.assertLessEqual(len(self.git("diff", "--no-ext-diff", "--no-textconv", *ids, "--")), 20000)
        self.assertTrue(all(body["status"] == "range_required" and "text" not in body for body in page["bodies"].values()))
        self.assertEqual(row["diff"]["status"], "range_required")
        self.assertEqual(page["patches"], {})
        for oid in ids:
            body = self.invoke("material", "--repo", str(self.root), "blob", oid)
            self.assertEqual(body.returncode, 0, body.stdout)
            delivered = json.loads(body.stdout)
            self.assertTrue(fits(delivered))
            self.assertEqual(delivered["status"], "complete")
            self.assertEqual(delivered["text"].encode(), self.git("cat-file", "blob", oid))

    def test_real_large_ranges_collection_pages_and_resume_identity_are_read_only(self):
        self.committed_fixture()
        (self.root / "source.py").write_bytes(b"a" * 16000)
        names = [f"deps/p{index:02}日本語.md" for index in range(22)]
        (self.root / "deps").mkdir()
        for index, name in enumerate(names):
            (self.root / name).write_text(f"dependency {index}\r\n", encoding="utf-8", newline="")
        self.git("add", "--", "source.py", "deps")
        self.git("commit", "--quiet", "-m", "Large immutable fixtures")
        (self.root / "source.py").write_bytes(("日本語" * 2500).encode())
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(self.task(), options=["--kind", "git_snapshot"])
        packet = prepared["handoff"]["packet_path"]
        digest = hashlib.sha256((self.root / packet).read_bytes()).hexdigest()
        material = json.loads(self.displayed(packet).stdout)["review_material"]
        entry, = material["changes"]
        before_snapshot = file_snapshot(self.root)
        from task_governance_tool.review_delivery import fits

        for action, selectors, arguments in (
            ("blob", [entry["before_object_id"]], ["cat-file", "blob", entry["before_object_id"]]),
            ("blob", [entry["after_object_id"]], ["cat-file", "blob", entry["after_object_id"]]),
            ("diff", [entry["before_object_id"], entry["after_object_id"]],
             ["diff", "--no-ext-diff", "--no-textconv", entry["before_object_id"], entry["after_object_id"], "--"]),
        ):
            expected = self.git(*arguments)
            offset, parts, content_hash = 0, [], None
            while True:
                options = ["--content-sha256=" + content_hash] if content_hash else []
                response = self.invoke("material", "--repo", str(self.root), action, *selectors,
                                       "--start=" + str(offset), *options)
                self.assertEqual(response.returncode, 0, response.stdout)
                page = json.loads(response.stdout)
                self.assertTrue(fits(page))
                self.assertEqual(page["start"], offset)
                self.assertEqual(page["content_sha256"], hashlib.sha256(expected).hexdigest())
                self.assertLessEqual(len(page["text"].encode()), 20000)
                parts.append(page["text"].encode())
                self.assertEqual(b"".join(parts), expected[:page["end"]])
                if page["next_start"] is None:
                    break
                offset, content_hash = page["next_start"], page["content_sha256"]
            self.assertEqual(b"".join(parts), expected)
            failed = self.invoke("material", "--repo", str(self.root), action, *selectors,
                                 "--start=0", "--content-sha256=" + "0" * 64)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(json.loads(failed.stdout)["code"], "review_material_range_mismatch")

        selection = encode(names)
        start, selection_hash, seen = 0, None, []
        while True:
            options = ["--selection-sha256=" + selection_hash] if selection_hash else []
            response = self.invoke("material", "--repo", str(self.root), "collect", "--packet=" + packet,
                                   "--packet-sha256=" + digest, "--start=" + str(start), *options, raw=selection)
            self.assertEqual(response.returncode, 0, response.stdout)
            page = json.loads(response.stdout)
            self.assertTrue(fits(page))
            self.assertEqual((page["start"], page["total"]), (start, 23))
            self.assertLessEqual(sum(row.get("byte_count", 0) for row in page["bodies"].values()), 20000)
            self.assertLessEqual(sum(row.get("byte_count", 0) for row in page["patches"].values()), 20000)
            seen.extend(row["path"] for row in page["dependencies"])
            self.assertEqual(page["status"], "partial")
            selection_hash = page["selection_sha256"]
            if page["next_start"] is None:
                break
            start = page["next_start"]
        self.assertEqual(seen, names)
        invalid = self.invoke("material", "--repo", str(self.root), "collect", "--packet=" + packet,
                              "--packet-sha256=" + digest, "--start=20", "--selection-sha256=" + selection_hash, raw=encode(names[::-1]))
        self.assertEqual(json.loads(invalid.stdout)["code"], "review_material_range_mismatch")
        self.assertEqual(file_snapshot(self.root), before_snapshot)

    def test_unavailable_response_or_git_material_returns_no_partial_view(self):
        task = self.task()
        _, prepared = self.prepare(task)
        packet = prepared["handoff"]["packet_path"]
        for raw in (None, b"{", b"{}"):
            with mock.patch.object(preparation, "_capture", return_value=(0, raw)):
                with self.assertRaises((handoff_transport.HandoffError, ValueError)):
                    preparation.read_for_reviewer(self.root, packet)
        self.committed_fixture()
        (self.root / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "--", "source.py")
        _, prepared = self.prepare(task, options=["--kind", "git_snapshot"], directory="reviews/git")
        from task_governance_tool.artifact_manifest import ArtifactManifestError
        with mock.patch("task_governance_tool.artifact_manifest.observe_staged_git_manifest",
                        side_effect=ArtifactManifestError("artifact_manifest_stale", "fixture")):
            with self.assertRaises(handoff_transport.HandoffError):
                preparation.read_for_reviewer(self.root, prepared["handoff"]["packet_path"])

    def test_complete_packet_alternative_routes_keep_explicit_approval_and_tier_zero(self):
        for tier, kind in ((2, "self_review_fallback"), (0, "not_required")):
            task = self.cli("task", "add", "--title", "Alternative route", "--review-tier", str(tier),
                            "--status", "in_progress", "--verification-not-required",
                            "Isolated transport fixture without executable changes")["task"]["task_id"]
            _, prepared = self.prepare(task, directory=f"reviews/tier{tier}")
            packet_path = prepared["handoff"]["packet_path"]
            packet = json.loads((self.root / packet_path).read_bytes())
            self.assertEqual(packet["result_instructions"], review_result_instructions())
            payload = copy.deepcopy(packet["result_template"])
            payload["receipts"] = [receipt("alternative", kind=kind)]
            if tier == 0:
                payload["receipts"][0].update(verdict="not_required", provenance=None)
            raw = encode(payload)
            output = prepared["handoff"]["review_requests"][0]["result_path"]
            approvals = ["--user-approved-reviewer", "alternative"] if tier == 2 else []
            if tier == 2:
                failed = self.invoke("save", "--repo", str(self.root), "--packet", packet_path,
                                     "--output", output, raw=raw)
                self.assertNotEqual(failed.returncode, 0)
            saved = self.invoke("save", "--repo", str(self.root), "--packet", packet_path,
                                "--output", output, *approvals, raw=raw)
            self.assertEqual(saved.returncode, 0, saved.stdout)
            submitted = self.invoke("submit", "--repo", str(self.root), "--packet", packet_path,
                                    *approvals, output)
            self.assertEqual(submitted.returncode, 0, submitted.stdout)
            self.assertEqual(json.loads(submitted.stdout)["data"]["receipts"][0]["receipt"]["receipt_kind"], kind)
            self.cli("task", "edit", task, "--status", "review_pending")
            # End this fixture's execution before acquiring the next tier case;
            # review-pending retains the same session/project slot as execution.
            self.cli("task", "edit", task, "--status", "ready")


class MaterialContentRecoveryTests(unittest.TestCase):
    """The opt-in oracle must reject incomplete or differently bound pages."""

    material_document = ReviewerMaterialTests.material_document
    material_for_content = ReviewerMaterialTests.material_for_content

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        raw = b'{"review_target":{"kind":"git_snapshot","generation":1}}'
        (self.root / "packet.json").write_bytes(raw)
        self.target = json.loads(raw)["review_target"]
        self.digest = hashlib.sha256(raw).hexdigest()
        self.material = {"dependency_revision": "fixed-base", "changes_command": "changes-0"}
        body = json.dumps(self.material).encode()
        content_hash = hashlib.sha256(body).hexdigest()
        self.pages = []
        for start, end in ((0, 17), (17, len(body))):
            more = end < len(body)
            self.pages.append({
                "status": "partial", "identity": {"packet_sha256": self.digest, "section": "material"},
                "content_sha256": content_hash, "start": start, "end": end, "total_bytes": len(body),
                "text": body[start:end].decode(), "next_start": end if more else None,
                "next_command": "material-17" if more else None})
        for start in (0, 1):
            self.pages.append({
                "status": "list", "review_target": self.target, "packet_sha256": self.digest,
                "dependency_revision": "fixed-base", "entries": [{"ordinal": start}],
                "start": start, "end": start + 1, "total": 2, "remaining": 1 - start,
                "next_start": 1 if start == 0 else None,
                "next_command": "changes-1" if start == 0 else None})
        self.view = {"status": "partial", "packet_sha256": self.digest,
                     "review_target": self.target, "material_command": "material-0"}

    @staticmethod
    def response(value):
        return SimpleNamespace(returncode=0, stdout=json.dumps(value).encode())

    def recover(self, pages):
        self.material_read = mock.Mock(side_effect=[self.response(page) for page in pages])
        return self.material_for_content(self.response(self.view), "packet.json")

    def test_opt_in_content_recovery_follows_only_returned_commands(self):
        material = self.recover(self.pages)
        self.assertEqual(material, {**self.material, "changes": [{"ordinal": 0}, {"ordinal": 1}]})
        self.assertEqual(self.material_read.call_args_list, [
            mock.call(command, decode_text=False)
            for command in ("material-0", "material-17", "changes-0", "changes-1")])
        complete = {"review_target": self.target, "review_material": material}
        self.material_read.reset_mock()
        self.assertEqual(self.material_for_content(self.response(complete), "packet.json"), material)
        self.material_read.assert_not_called()

    def test_content_recovery_rejects_missing_mixed_or_reordered_pages(self):
        mutations = (
            (0, "identity", {"packet_sha256": "wrong", "section": "material"}),
            (1, "identity", {"packet_sha256": self.digest, "section": "context"}),
            (1, "content_sha256", "wrong"), (1, "total_bytes", 999),
            (0, "content_sha256", "0" * 64), (1, "start", 18),
            (1, "end", 18), (0, "next_start", 18), (0, "next_command", None),
            (1, "text", "x" * len(self.pages[1]["text"])),
            (2, "packet_sha256", "wrong"), (3, "review_target", {}),
            (2, "dependency_revision", "other-base"), (3, "total", 3),
            (3, "start", 0), (3, "end", 3), (2, "next_start", 2),
            (2, "next_command", None), (3, "entries", []),
            (3, "entries", [{"ordinal": 0}]), (2, "remaining", 0),
        )
        for index, key, value in mutations:
            with self.subTest(page=index, field=key, value=value):
                pages = copy.deepcopy(self.pages)
                pages[index][key] = value
                with self.assertRaises(AssertionError):
                    self.recover(pages)
        for key, value in (("packet_sha256", "wrong"), ("review_target", {})):
            with self.subTest(navigation=key):
                with mock.patch.dict(self.view, {key: value}), self.assertRaises(AssertionError):
                    self.recover(self.pages)


class DirectPacketReviewerTests(unittest.TestCase):
    def test_package_only_non_git_direct_packet_returns_original_without_shared_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            install = make_physical_install(Path(temporary).resolve(), git_managed=False)
            def cli(*args):
                completed = install.run(*args, "--json")
                self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
                return json.loads(completed.stdout)["data"]
            cli("setup")
            task = cli("task", "add", "--title", "Direct independent review", "--review-tier", "2",
                       "--status", "in_progress", "--verification-not-required", "Isolated transport fixture without executable changes")["task"]["task_id"]
            packet = cli("review", "target", "set", task, "--kind", "diff_fingerprint",
                         "--revision", FINGERPRINT)["review_preparation"]["packet"]
            # Reviewer receives this complete object, not a file or helper commands.
            # Retrieve only its own packaged procedure. Semantic review checks
            # the transport condition; no natural-language canary duplicates it.
            guide = subprocess.run([sys.executable, "-I", "-S",
                str(install.skill_root / "scripts/read_reference.py"),
                "references/task_workflow.md#independent-reviewer"],
                cwd=install.project_root, capture_output=True, check=False)
            self.assertEqual(guide.returncode, 0, guide.stderr)
            self.assertIn(b"## Independent Reviewer", guide.stdout)
            self.assertNotIn(b"### Prepare And Record Reviews", guide.stdout)
            payload = copy.deepcopy(packet["result_template"])
            payload["receipts"] = [receipt("direct-reviewer", findings=[
                {"severity": "low", "summary": "example.py:1 Retain this direct-path Finding"}])]
            returned_original = b"\n " + encode(payload) + b"\n"
            # Parent registers those exact bytes through the existing public CLI.
            submitted = subprocess.run([sys.executable, "-I", "-S", str(install.entrypoint),
                "review", "result", "add", task, "--json"], cwd=install.project_root,
                input=returned_original, capture_output=True, check=False)
            self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
            data = json.loads(submitted.stdout)["data"]
            row = data["receipts"][0]
            self.assertEqual(data["review_gate"]["basis"], {
                "task_id": task, "contract_revision": packet["contract"]["revision"],
                "review_target": packet["review_target"],
            })
            self.assertEqual(row["findings"][0]["finding"]["summary"], payload["receipts"][0]["findings"][0]["summary"])
            self.assertFalse((install.project_root / ".git").exists())
            self.assertFalse((install.project_root / "reviews").exists())


class PreparationFailureTests(PreparationFixture):
    # Reuse the real source response for injected transport/file failure checks,
    # not a handwritten Packet. No fixture file precedes the source invocation.
    def setUp(self):
        super().setUp()
        self.task_id = self.task()
        completed = self.install.run("review", "target", "set", self.task_id, "--kind", "diff_fingerprint",
                                     "--revision", FINGERPRINT, "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.response = json.loads(completed.stdout)

    def run_injected(self, response=None, code=0, directory="reviews/g1", capture_error=None):
        def captured(command, raw, started):
            started()
            if capture_error:
                raise capture_error
            return code, encode(self.response) if response is None else response
        output = io.StringIO()
        with mock.patch.object(preparation, "_capture", side_effect=captured) as capture, \
             mock.patch.object(handoff_scope, "__file__", str(self.install.skill_root /
                 "scripts/task_governance_tool/review_handoff_scope.py")), redirect_stdout(output):
            exit_code = handoff.main(["prepare", "--repo", str(self.root), "--directory", directory,
                "target", self.task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT])
        return exit_code, json.loads(output.getvalue()), capture

    def test_simulated_os_choice_applies_to_every_missing_directory(self):
        from task_governance_tool import review_preparation

        (self.root / "reviews").mkdir()
        mkdir = Path.mkdir
        caller = handoff.session_identity.capture_caller_identity()
        for name in ("nt", "posix"):
            with self.subTest(os_name=name):
                variant = mock.Mock(wraps=os)
                variant.name = name  # Do not change the host os.name used by pathlib.
                seen = []

                def create(path, *args, **kwargs):
                    seen.append((path, args, kwargs))
                    return mkdir(path, *args, **kwargs)

                with mock.patch.object(preparation, "os", variant), \
                     mock.patch.object(Path, "mkdir", create), \
                     mock.patch.object(review_preparation, "publish_ready", return_value=None) as publish:
                    code, result, capture = self.run_injected(directory=f"reviews/{name}/middle/g1")
                self.assertEqual(code, 0, result)
                capture.assert_called_once()
                publish.assert_called_once_with(self.root, f"reviews/{name}/middle/g1/packet.json",
                    [f"reviews/{name}/middle/g1/review-{index}.json" for index in (1, 2)],
                    caller, route="manual", collection_requests=())
                expected = {} if name == "nt" else {"mode": 0o700}
                self.assertEqual(seen, [(self.root / path, (), expected) for path in
                    (f"reviews/{name}", f"reviews/{name}/middle", f"reviews/{name}/middle/g1")])
        # OS-selection coverage only; not a native POSIX permission observation.
        # InstalledPreparationTests and test_review_preparation separately cover
        # real locator publication under its physical package admission.

    def test_malformed_or_incomplete_capture_has_unknown_outcome_and_no_files(self):
        for raw in (b"", b"{", b"{}", b"\xef\xbb\xbf{}", b'{"ok":true,"ok":false}', b"null"):
            with self.subTest(raw=raw):
                code, result, capture = self.run_injected(raw)
                self.assertEqual(code, 1)
                self.assertEqual(result["operation_status"], "unknown")
                capture.assert_called_once()
                self.assertFalse((self.root / "reviews").exists())
        code, result, capture = self.run_injected(capture_error=KeyboardInterrupt())
        self.assertEqual(result["operation_status"], "unknown")
        capture.assert_called_once()

    def test_preparation_failure_preserves_committed_outcome_binding_and_warnings(self):
        changed = copy.deepcopy(self.response)
        changed["warnings"] = [{"code": "viewer_update_failed", "message": "Viewer update failed"}]
        changed["data"]["review_preparation"].update(status="failed", packet=None,
            errors=[{"code": "internal_error", "message": "could not prepare review context"}])
        code, result, capture = self.run_injected(encode(changed))
        self.assertEqual(code, 1)
        self.assertEqual(result["operation_status"], "succeeded")
        self.assertEqual(result["source"]["preparation_binding"], changed["data"]["review_preparation"]["binding"])
        self.assertEqual(result["warnings"], changed["warnings"])
        capture.assert_called_once()
        self.assertFalse((self.root / "reviews").exists())

    def test_packet_missing_or_mismatched_never_dispatches_reviewers(self):
        for change in (
            lambda p: p.pop("required_output"),
            lambda p: p["task"].pop("verification"),
            lambda p: p["contract"].pop("scope"),
            lambda p: p["result_template"]["review_target"].update(generation=9),
            lambda p: p["review_target"].update(base_revision="incorrect"),
            lambda p: p.update(review_focus=[]),
        ):
            changed = copy.deepcopy(self.response)
            change(changed["data"]["review_preparation"]["packet"])
            code, result, capture = self.run_injected(encode(changed))
            self.assertEqual(code, 1)
            self.assertEqual(result["operation_status"], "succeeded")
            self.assertNotIn("review_requests", result["handoff"])
            self.assertFalse((self.root / "reviews").exists())

    def test_stored_constraints_compatibility_does_not_relax_other_privacy(self):
        cases = (("constraints", "dispatch_authorization=07"),
                 ("constraints", '{"dispatch_authorization":"7"}'),
                 ("constraints", "dispatch_authorization=7 token=opaque-value"),
                 ("scope", "dispatch_authorization=7"),
                 ("acceptance", '{"dispatch_authorization":7}'))
        for field, text in cases:
            with self.subTest(field=field, text=text):
                changed = copy.deepcopy(self.response)
                changed["data"]["review_preparation"]["packet"]["contract"][field] = text
                _, result, capture = self.run_injected(encode(changed))
                self.assertEqual(result["operation_status"], "succeeded")
                self.assertEqual(result["errors"][0]["code"], "privacy_rejected")
                self.assertNotIn("review_requests", result["handoff"])
                capture.assert_called_once()
                self.assertFalse((self.root / "reviews").exists())
        for text in ("dispatch_authorization=7", '{"dispatch_authorization":7}'):
            rejected = self.install.run("task", "add", "--title", "New caller input",
                "--contract-scope", "Bounded scope", "--contract-acceptance", "Focused checks",
                "--contract-constraints", text, "--json")
            self.assertEqual(rejected.returncode, 1)
            self.assertEqual(json.loads(rejected.stdout)["errors"][0]["code"], "privacy_rejected")

    def test_exit_mismatch_and_source_start_failure_never_claim_success(self):
        _, result, capture = self.run_injected(code=1)
        self.assertEqual(result["operation_status"], "unknown")
        capture.assert_called_once()
        output = io.StringIO()
        with mock.patch.object(preparation, "_capture", side_effect=PermissionError("private details")), redirect_stdout(output):
            code = handoff.main(["prepare", "--repo", str(self.root), "--directory", "reviews/g1",
                "target", self.task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.getvalue())["operation_status"], "not_started")
        self.assertFalse((self.root / "reviews").exists())

    def test_preflight_bad_or_existing_directories_never_invoke_source(self):
        (self.root / "reviews").mkdir()
        for directory in ("../escape", ".taskgov/copy", ".agents/copy", "reviews", "unignored", "reviews/NUL", "reviews/a:ads"):
            code, result, capture = self.run_injected(directory=directory)
            self.assertEqual(code, 1, directory)
            self.assertEqual(result["operation_status"], "not_started")
            capture.assert_not_called()
        stat = Path.lstat
        def reparse(path):
            if path == self.root / "reviews":
                value = mock.Mock(st_mode=0o040700, st_file_attributes=1024)
                return value
            return stat(path)
        with mock.patch.object(Path, "lstat", reparse):
            _, result, capture = self.run_injected()
        self.assertEqual(result["operation_status"], "not_started")
        capture.assert_not_called()

    def test_write_and_readback_failures_keep_source_success_and_residue(self):
        for index, method in enumerate(("write_exclusive", "read_bounded")):
            with mock.patch.object(handoff_transport, method, side_effect=PermissionError("private failure detail")):
                _, result, capture = self.run_injected(directory=f"reviews/fail-{index}")
            self.assertEqual(result["operation_status"], "succeeded")
            self.assertNotIn("review_requests", result["handoff"])
            self.assertNotIn("private failure detail", json.dumps(result))
            self.assertTrue((self.root / f"reviews/fail-{index}").is_dir())
            self.assertEqual((self.root / f"reviews/fail-{index}/packet.json").exists(), method == "read_bounded")
            capture.assert_called_once()

    def test_partial_packet_and_raced_directory_are_retained_without_requests(self):
        write = os.write
        count = []
        def partial(descriptor, raw):
            count.append(True)
            if len(count) == 1:
                return write(descriptor, raw[:8])
            raise OSError("private error")
        transport_os = SimpleNamespace(**vars(os))
        transport_os.write = partial
        with mock.patch.object(handoff_transport, "os", transport_os):
            _, result, capture = self.run_injected(directory="reviews/partial")
        self.assertEqual(result["operation_status"], "succeeded")
        self.assertNotIn("review_requests", result["handoff"])
        self.assertEqual((self.root / "reviews/partial/packet.json").stat().st_size, 8)
        capture.assert_called_once()
        def raced(command, raw, started):
            started()
            (self.root / "reviews/raced").mkdir()
            return 0, encode(self.response)
        output = io.StringIO()
        with mock.patch.object(preparation, "_capture", side_effect=raced) as capture, redirect_stdout(output):
            handoff.main(["prepare", "--repo", str(self.root), "--directory", "reviews/raced",
                "target", self.task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT])
        self.assertEqual(json.loads(output.getvalue())["operation_status"], "succeeded")
        self.assertFalse((self.root / "reviews/raced/packet.json").exists())
        capture.assert_called_once()

    def own_current_target(self):
        key = "CODEX_THREAD_ID"
        previous = os.environ.get(key)

        def restore():
            if previous is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous

        self.addCleanup(restore)
        os.environ[key] = self.review_environment(10)[key]
        self.task_id = self.task()
        completed = self.install.run("review", "target", "set", self.task_id, "--kind", "diff_fingerprint",
                                     "--revision", FINGERPRINT, "--json")
        self.assertEqual(completed.returncode, 0, completed.stdout)
        self.response = json.loads(completed.stdout)

    def assert_locator_preserves_the_prior_pointer_when_ignore_is_withdrawn(self, *, mapped=False, large=False):
        from contextlib import contextmanager
        from task_governance_tool.physical_read_guards import observe_path_identity
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        self.own_current_target()
        ignore = self.root / ".gitignore"
        if large:
            ignore.write_bytes(ignore.read_bytes() + b"# existing ignored entries\n" * 3200)
            self.assertGreater(ignore.stat().st_size, 64 * 1024)
        _, original, _ = self.run_injected(directory="reviews/original")
        locator = original["handoff"]["preparation"]
        ownership = self.cli("task", "show", self.task_id)["task"]["ownership"]
        self.assertTrue(ownership["is_completion_owner"])
        owner = ownership["completion_session_id"]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        repository = PreparationRepository(paths.review_preparation_store(owner, self.task_id, 1))
        before = repository.read_current()
        acquire = PreparationRepository._lease
        packet = self.root / "reviews/replacement/packet.json"
        observed = []

        @contextmanager
        def revoke(repo, *args, **options):
            with acquire(repo, *args, **options) as lease:
                if repo.path == repository.path and packet.is_file() and not observed:
                    withdraw()
                yield lease

        def withdraw():
            command = ["git", "check-ignore", "--quiet", "--", "reviews/replacement/packet.json"]
            observed.append(subprocess.run(command, cwd=self.root).returncode)
            initial = ignore.stat()
            identity = observe_path_identity(ignore)
            if mapped:
                from task_governance_tool.review_handoff_git_inputs import observe_rule_contents

                config = self.root / ".git" / "fixture-config"
                config.write_bytes(b"#" * (64 * 1024))
                bodies = observe_rule_contents(((config, observe_path_identity(config)), (ignore, identity)))
                self.assertEqual({path for path, _size, _digest in bodies}, {ignore, config})
                writer = (
                    "import mmap\nfrom pathlib import Path\np=Path('.gitignore')\n"
                    "with p.open('r+b') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_WRITE) as view:\n"
                    "    view[:]=bytes(view).replace(b'/reviews/', b'/blocked/')\n    view.flush()\n"
                )
            else:
                writer = (
                    "import os; from pathlib import Path; p=Path('.gitignore'); s=p.stat(); "
                    "p.write_bytes(p.read_bytes().replace(b'/reviews/', b'/blocked/')); "
                    "os.utime(p,ns=(s.st_atime_ns,s.st_mtime_ns))"
                )
            subprocess.run([sys.executable, "-I", "-S", "-B", "-c", writer], cwd=self.root, check=True)
            changed = ignore.stat()
            self.assertTrue(os.path.samestat(initial, changed))
            self.assertEqual((initial.st_size, initial.st_mtime_ns), (changed.st_size, changed.st_mtime_ns))
            if mapped:
                self.assertEqual(observe_path_identity(ignore), identity)
            observed.append(subprocess.run(command, cwd=self.root).returncode)

        with mock.patch.object(PreparationRepository, "_lease", revoke):
            _, result, _ = self.run_injected(directory="reviews/replacement")
        self.assertEqual(observed, [0, 1])
        self.assertEqual([error["code"] for error in result["errors"]], ["handoff_ignore_required"])
        self.assertNotIn("review_requests", result["handoff"])
        self.assertTrue(packet.is_file())
        self.assertEqual(repository.read_current(), before)
        self.assertEqual(before.preparation_id, locator["preparation_id"])

    def test_locator_preserves_the_prior_pointer_when_ignore_is_withdrawn(self):
        self.assert_locator_preserves_the_prior_pointer_when_ignore_is_withdrawn()

    @unittest.skipUnless(os.name == "nt", "requires Windows mapped-write observation")
    def test_locator_preserves_the_prior_pointer_when_mapped_ignore_is_withdrawn(self):
        self.assert_locator_preserves_the_prior_pointer_when_ignore_is_withdrawn(mapped=True)

    @unittest.skipUnless(os.name == "nt", "requires Windows mapped-write observation")
    def test_locator_preserves_the_prior_pointer_when_large_mapped_ignore_is_withdrawn(self):
        self.assert_locator_preserves_the_prior_pointer_when_ignore_is_withdrawn(mapped=True, large=True)

    def test_preparation_accepts_large_unchanged_configuration_with_nested_includes(self):
        from contextlib import contextmanager
        from task_governance_tool.review_effect_scope import task_effect_is_held
        from task_governance_tool.review_handoff_git_inputs import observe_git_ignore_inputs
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        self.own_current_target()
        config = self.root / ".git/config"
        nested = config.with_name("nested-include.config")
        nested.write_bytes(b"[taskgovreviewdiagnostic]\n")
        included = config.with_name("extra-include.config")
        included.write_text("[include]\npath = nested-include.config\n", encoding="ascii")
        late_include = config.with_name("late-include.config")
        late_include.write_bytes(b"[core]\nexcludesFile = .git/late-allow.rules\n")
        allow = config.with_name("late-allow.rules")
        allow.write_bytes(b"/late-include-reviews/\n")
        config.with_name("late-revoke.rules").write_bytes(b"/unrelated-directory/\n")
        branch = subprocess.check_output(["git", "symbolic-ref", "--short", "HEAD"], cwd=self.root).strip()
        with config.open("ab") as stream:
            stream.write(b'\n[includeIf "onbranch:' + branch + b'"]\npath = extra-include.config\n'
                         b'[taskgovreviewdiagnostic]\n')
            for index in range(5100):
                stream.write(f"    testsetting{index:05d}{'a' * 36} = true\n".encode("ascii"))
            stream.write(b'\n[includeIf "gitdir:/unmatched-taskgov-review-fixture/**"]\n'
                         b'path = ~taskgov_review_unknown_user/optional.gitconfig\n'
                         b'path = hidden<include\n')
            for index in range(1500):
                stream.write((f'\n[includeIf "gitdir:/separate-projects/{index:04d}/{"x" * 95}/**"]\n'
                              '    path = never-applied.config\n').encode("ascii"))
            stream.write(b'\n[includeIf "onbranch:' + branch + b'"]\npath = late-include.config\n')
        inventory = subprocess.run(["git", "config", "--null", "--includes", "--show-origin", "--name-only", "--list"],
                                   cwd=self.root, capture_output=True, check=True)
        self.assertGreater(len(inventory.stdout), 262144)
        include_inventory = subprocess.run(["git", "config", "--null", "--includes", "--show-origin", "--get-regexp",
                                           r"^(include\.path|includeif\..*\.path)$"],
                                           cwd=self.root, capture_output=True, check=True).stdout
        self.assertGreater(len(include_inventory), 262144)
        self.assertTrue(include_inventory.endswith(b"late-include.config\0"))
        self.assertEqual(subprocess.run(["git", "check-ignore", "--quiet", "--", "reviews/large/packet.json"],
                                       cwd=self.root).returncode, 0)

        packet = self.root / "reviews/large/packet.json"
        observed = observe_git_ignore_inputs(self.root, (packet,))
        self.assertTrue({config, included, nested, late_include, allow} <= {path for path, _ in observed.inputs})
        self.assertEqual({path for path, _ in observed.conditional_inputs if path.name == "never-applied.config"},
                         {config.with_name("never-applied.config")})
        exit_code, result, _ = self.run_injected(directory="reviews/large")
        self.assertEqual(exit_code, 0, result)
        self.assertEqual(result["handoff"]["status"], "ready")
        self.assertEqual(len(result["handoff"]["review_requests"]), 2)
        self.assertTrue(packet.is_file())

        owner = self.cli("task", "show", self.task_id)["task"]["ownership"]["completion_session_id"]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        locator = PreparationRepository(paths.review_preparation_store(owner, self.task_id, 1))
        before = locator.read_current()
        lease = PreparationRepository._lease
        prepare_packet = self.root / "late-include-reviews/change/packet.json"
        probe = ["git", "check-ignore", "--quiet", "--", prepare_packet.relative_to(self.root).as_posix()]
        observed_permission = []
        held_git = []
        popen = subprocess.Popen

        def observe_git(command, *args, **kwargs):
            if command[0] == "git" and "--get-regexp" in command:
                held_git.append(task_effect_is_held())
            return popen(command, *args, **kwargs)

        @contextmanager
        def revoke(repository, **kwargs):
            with lease(repository, **kwargs) as active:
                if repository.path == locator.path and prepare_packet.is_file() and not observed_permission:
                    observed_permission.append(subprocess.run(probe, cwd=self.root).returncode)
                    late_include.write_bytes(b"[core]\nexcludesFile = .git/late-revoke.rules\n")
                    observed_permission.append(subprocess.run(probe, cwd=self.root).returncode)
                yield active

        with (mock.patch.object(PreparationRepository, "_lease", revoke),
              mock.patch.object(subprocess, "Popen", side_effect=observe_git)):
            exit_code, refused, _ = self.run_injected(directory="late-include-reviews/change")
        self.assertEqual(observed_permission, [0, 1], refused)
        self.assertTrue(held_git)
        self.assertFalse(any(held_git))
        self.assertEqual(exit_code, 1, refused)
        self.assertEqual([item["code"] for item in refused["errors"]], ["handoff_ignore_required"])
        self.assertNotIn("review_requests", refused["handoff"])
        self.assertTrue(prepare_packet.is_file())
        self.assertEqual(locator.read_current(), before)

    def test_preparation_retains_native_config_permissions_without_location_variables(self):
        from contextlib import contextmanager
        from task_governance_tool import review_handoff_git_inputs as git_inputs
        from task_governance_tool.review_effect_scope import task_effect_is_held
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        self.own_current_target()
        home = self.root / "fixture-home"
        xdg = home / ".config"
        fallback = xdg / "git/ignore"
        fallback.parent.mkdir(parents=True)
        fallback.write_bytes(b"/system-reviews/\n")
        prefix = self.root / "portable-git"
        system = prefix / "etc/gitconfig"
        system.parent.mkdir(parents=True)
        system.write_bytes(b"[fixture]\n" + b"    anunrelatedbutlongsettingname = true\n" * 5000)
        if os.name == "nt":
            from task_governance_tool.physical_read_guards import _open_windows

            unused_system = prefix / "mingw64/etc/gitconfig"
            unused_system.parent.mkdir(parents=True)
            unused_system.write_bytes(b"# Not read by Git for Windows\n")
            handle, close = _open_windows(unused_system, 0x80000000, 0, 0x00200000)
            self.addCleanup(close, handle)
        rules = self.root / "nonmatching.rules"
        rules.write_bytes(b"/another-directory/\n")
        environment = {**git_inputs.safe_git_environment(), "HOME": str(home), "XDG_CONFIG_HOME": str(xdg),
                       "GIT_CONFIG_SYSTEM": str(system)}
        variables = {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"}
        run, popen = subprocess.run, subprocess.Popen
        git_prefix = prefix / "mingw64" if os.name == "nt" else prefix
        helper_path = git_prefix / "libexec/git-core"
        lease = PreparationRepository._lease
        owner = self.cli("task", "show", self.task_id)["task"]["ownership"]["completion_session_id"]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        locator_path = paths.review_preparation_store(owner, self.task_id, 1)
        observations, held_commands, var_calls, prefix_calls, exec_calls = [], [], [], [], []
        state = dict(emulate=False, literal=False, relative_helpers=False, mode=None, directory=None)

        def git_run(command, *args, **kwargs):
            if command[-2:-1] == ["var"] and command[-1] in variables:
                var_calls.append(command[-1])
                if state["emulate"]:
                    return subprocess.CompletedProcess(command, 129, stdout=b"",
                        stderr=b"usage: git var (-l | <variable>)\n")
            if "taskgov.observedpath=%(prefix)/etc/gitconfig" in command:
                held_commands.append(task_effect_is_held())
                prefix_calls.append(state["literal"])
                configured = "%(prefix)/etc/gitconfig" if state["literal"] else str(git_prefix / "etc/gitconfig")
                return subprocess.CompletedProcess(command, 0, stdout=os.fsencode(configured) + b"\0")
            if command[-1] == "--exec-path":
                held_commands.append(task_effect_is_held())
                exec_calls.append(command[-1])
                reported = Path("relative/libexec/git-core") if state["relative_helpers"] else helper_path
                return subprocess.CompletedProcess(command, 0, stdout=os.fsencode(reported) + b"\n")
            return run(command, *args, **kwargs)

        def git_process(command, *args, **kwargs):
            if command[0] == "git":
                if kwargs.get("env") is not environment:
                    held_commands.append(task_effect_is_held())
                kwargs["env"] = {**(kwargs.get("env") or environment),
                                 **{key: environment[key] for key in ("HOME", "XDG_CONFIG_HOME", "GIT_CONFIG_SYSTEM")}}
            return popen(command, *args, **kwargs)

        @contextmanager
        def change_system(repository, **kwargs):
            with lease(repository, **kwargs) as active:
                if repository.path == locator_path and state["mode"] and not observations:
                    directory = state["directory"]
                    packet = self.root / directory / "packet.json"
                    self.assertTrue(packet.is_file())
                    command = ["git", "check-ignore", "--quiet", "--", packet.relative_to(self.root).as_posix()]
                    before = run(command, cwd=self.root, env=environment).returncode
                    system.write_text(f"[core]\nexcludesFile = {rules.as_posix()}\n", encoding="utf-8")
                    after = run(command, cwd=self.root, env=environment).returncode
                    observations.append((before, after))
                yield active

        # Legacy home expansion needs the same HOME/XDG as native decisions.
        safe_env = git_inputs.safe_git_environment
        def config_environment():
            return {**safe_env(), "HOME": str(home), "XDG_CONFIG_HOME": str(xdg)}

        with (mock.patch.object(subprocess, "run", side_effect=git_run),
              mock.patch.object(subprocess, "Popen", side_effect=git_process),
              mock.patch.object(git_inputs, "safe_git_environment", side_effect=config_environment),
              mock.patch.object(PreparationRepository, "_lease", change_system)):
            cli = ["git", "config", "--system", "--no-includes", "--show-origin", "--null", "--name-only", "--list"]
            self.assertGreater(len(run(cli, cwd=self.root, env=environment, capture_output=True, check=True).stdout),
                               262144)
            for mode in ("native", "legacy", "legacy-comments", "legacy-literal"):
                state["emulate"] = mode != "native"
                state["literal"] = mode == "legacy-literal"
                if mode in ("legacy-comments", "legacy-literal"):
                    system.write_bytes(b"# Existing empty system scope\n")
                var_calls.clear()
                prefix_calls.clear()
                exec_calls.clear()
                code, response, _ = self.run_injected(directory=f"reviews/{mode}")
                self.assertEqual((code, response["handoff"]["status"]), (0, "ready"), response)
                self.assertEqual(len(response["handoff"]["review_requests"]), 2)
                self.assertEqual(set(var_calls), variables)
                self.assertEqual(set(prefix_calls), {state["literal"]} if mode.startswith("legacy-") else set())
                self.assertEqual(bool(exec_calls), state["literal"])
            locator = PreparationRepository(locator_path)
            before = locator.read_current()
            for mode in ("absent", "comments_only", "literal"):
                with self.subTest(mode=mode):
                    state.update(mode=mode, literal=mode == "literal", directory="system-reviews/" + mode)
                    observations.clear()
                    prefix_calls.clear()
                    exec_calls.clear()
                    if mode == "absent":
                        system.unlink()
                    else:
                        system.write_bytes(b"# Existing empty system scope\n")
                    code, response, _ = self.run_injected(directory=state["directory"])
                    self.assertEqual(observations, [(0, 1)], response)
                    self.assertEqual(code, 1, response)
                    self.assertEqual([error["code"] for error in response["errors"]], ["handoff_ignore_required"])
                    self.assertNotIn("review_requests", response["handoff"])
                    self.assertTrue((self.root / state["directory"] / "packet.json").is_file())
                    self.assertEqual(locator.read_current(), before)
                    self.assertEqual(set(prefix_calls), {state["literal"]} if mode != "absent" else set())
                    self.assertEqual(bool(exec_calls), state["literal"])

            state["relative_helpers"] = True
            with self.assertRaises(git_inputs.GitInputsUnavailable):
                git_inputs._legacy_standard_system_config(self.root)

        self.assertTrue(held_commands)
        self.assertFalse(any(held_commands))

    def test_preparation_accepts_valueless_conditions_only_when_git_does(self):
        from task_governance_tool.review_handoff_git_inputs import observe_git_ignore_inputs
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        self.own_current_target()
        config = self.root / ".git/config"
        base = config.read_bytes()
        branch = "fixture-later-invalid-include"
        branch_key = b"includeif.onbranch:fixture-later-invalid-include.path"
        directory_key = b"includeif.gitdir:/unrelated-fixture/.path"

        def git(*arguments):
            return subprocess.run(["git", *arguments], cwd=self.root, capture_output=True)

        head = git("symbolic-ref", "HEAD")
        self.assertEqual(head.returncode, 0, head.stderr)
        self.assertNotEqual(head.stdout.strip(), b"refs/heads/" + branch.encode("ascii"))

        def configure(suffix):
            setting = b"    path" + suffix + b"\n"
            config.write_bytes(base + f'\n[includeIf "onbranch:{branch}"]\n'.encode("ascii") + setting
                               + b'\n[includeIf "gitdir:/unrelated-fixture/"]\n' + setting)

        def inventory():
            return git("config", "--null", "--includes", "--show-origin", "--get-regexp",
                       r"^(include\.path|includeif\..*\.path)$")

        for suffix, tag in ((b"", "missing"), (b" =", "empty")):
            with self.subTest(tag=tag):
                configure(suffix)
                native = inventory()
                self.assertEqual(native.returncode, 0, native.stderr)
                delimiter = b"\n" if suffix else b""
                for key in (branch_key, directory_key):
                    self.assertIn(key + delimiter, native.stdout.split(b"\0"))
                directory = "reviews/conditional-" + tag
                name = directory + "/packet.json"
                self.assertEqual(git("check-ignore", "--quiet", "--", name).returncode, 0)
                code, response, _ = self.run_injected(directory=directory)
                self.assertEqual((code, response["handoff"]["status"]), (0, "ready"), response)
                self.assertEqual(len(response["handoff"]["review_requests"]), 2)
                self.assertTrue((self.root / name).is_file())

        owner = self.cli("task", "show", self.task_id)["task"]["ownership"]["completion_session_id"]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        locator = PreparationRepository(paths.review_preparation_store(owner, self.task_id, 1))
        prior = locator.read_current()

        def refuse(directory):
            name = directory + "/packet.json"
            self.assertEqual(inventory().returncode, 128)
            self.assertEqual(git("check-ignore", "--quiet", "--", name).returncode, 128)
            code, response, _ = self.run_injected(directory=directory)
            self.assertEqual((code, response["operation_status"], response["handoff"]["status"]),
                             (1, "not_started", "failed"), response)
            self.assertEqual([error["code"] for error in response["errors"]], ["handoff_ignore_required"])
            self.assertNotIn("review_requests", response["handoff"])
            self.assertFalse((self.root / name).exists())
            self.assertEqual(locator.read_current(), prior)

        configure(b"")
        observed = observe_git_ignore_inputs(self.root, (self.root / "reviews/conditional-active/packet.json",))
        self.assertTrue(observed.unchanged())
        self.assertEqual(git("symbolic-ref", "HEAD", "refs/heads/" + branch).returncode, 0)
        self.assertFalse(observed.unchanged())
        refuse("reviews/conditional-active")
        config.write_bytes(base)
        self.assertEqual(git("symbolic-ref", "HEAD", os.fsdecode(head.stdout.strip())).returncode, 0)
        config.write_bytes(base + b"\n[include]\n    path\n")
        refuse("reviews/unconditional")

    def test_preparation_uses_only_the_effective_exclude_file_and_rechecks_its_selection(self):
        from contextlib import contextmanager
        from task_governance_tool.review_handoff_git_inputs import observe_git_ignore_inputs
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        self.own_current_target()
        xdg = self.root / ".git/fixture-xdg"
        fallback = xdg / "git/ignore"
        fallback.parent.mkdir(parents=True)
        fallback.write_bytes(b"/default-packets/\n")
        xdg_key = "XDG_CONFIG_HOME"
        existing_xdg = os.environ.get(xdg_key)
        if existing_xdg is None:
            self.addCleanup(os.environ.pop, xdg_key, None)
        else:
            self.addCleanup(os.environ.__setitem__, xdg_key, existing_xdg)
        os.environ[xdg_key] = str(xdg)
        active_name = ".git/taskgov-active.rules"
        active = self.root / active_name
        alternate_name = ".git/taskgov-alternate.rules"
        (self.root / alternate_name).write_bytes(b"/unrelated-packets/\n")
        rules = b"/excluded-packets/\n"
        active.write_bytes(rules)
        inactive_name = "unused<exclude"
        configuration = self.root / ".git/config"
        active_source = configuration.with_name("taskgov-effective.config")
        active_source.write_text(f"[core]\nexcludesFile = {active_name}\n", encoding="ascii")

        def config(*arguments):
            subprocess.run(["git", "config", *arguments], cwd=self.root, check=True)

        def select_excludes(name):
            with configuration.open("ab") as source:
                source.write(f"\n[core]\nexcludesFile = {name}\n".encode("ascii"))

        default_output = self.root / "default-packets/review.json"

        def check_default():
            command = ["git", "check-ignore", "--quiet", "--", "default-packets/review.json"]
            return subprocess.run(command, cwd=self.root).returncode

        self.assertEqual(check_default(), 0)
        self.assertIn(fallback, dict(observe_git_ignore_inputs(self.root, (default_output,)).inputs))
        config("--add", "core.excludesFile", inactive_name)
        branch = subprocess.check_output(["git", "symbolic-ref", "--short", "HEAD"], cwd=self.root).strip()
        with configuration.open("ab") as source:
            source.write(b'\n[includeIf "onbranch:' + branch + b'"]\npath = taskgov-effective.config\n')
        status, prepared, _ = self.run_injected(directory="excluded-packets/original")
        self.assertEqual(status, 0, prepared)
        original = self.root / "excluded-packets/original/packet.json"
        self.assertTrue(original.is_file())
        self.assertEqual(len(prepared["handoff"]["review_requests"]), 2)
        observed = observe_git_ignore_inputs(self.root, (original,))
        inputs = dict(observed.inputs)
        self.assertIn(active, inputs)
        self.assertIn(configuration, inputs)
        self.assertIn(active_source, inputs)
        self.assertNotIn(self.root / inactive_name, inputs)
        self.assertNotIn(fallback, inputs)
        self.assertEqual(check_default(), 1)

        task = self.cli("task", "show", self.task_id)["task"]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        key = task["ownership"]["completion_session_id"], self.task_id, task["review_target_generation"]
        repository = PreparationRepository(paths.review_preparation_store(*key))
        prior = repository.read_current()
        lease = PreparationRepository._lease

        for change in ("rules", "selection"):
            with self.subTest(change=change):
                directory = f"excluded-packets/{change}"
                packet = self.root / directory / "packet.json"
                git_statuses = []

                @contextmanager
                def revoke(candidate, *args, **kwargs):
                    with lease(candidate, *args, **kwargs) as admitted:
                        if candidate.path == repository.path and packet.is_file() and not git_statuses:
                            command = ["git", "check-ignore", "--quiet", "--", f"{directory}/packet.json"]
                            git_statuses.append(subprocess.run(command, cwd=self.root).returncode)
                            if change == "rules":
                                active.write_bytes(b"/different-packets/\n")
                            else:
                                select_excludes(alternate_name)
                            git_statuses.append(subprocess.run(command, cwd=self.root).returncode)
                        yield admitted

                with mock.patch.object(PreparationRepository, "_lease", revoke):
                    code, result, _ = self.run_injected(directory=directory)
                self.assertNotEqual(code, 0, result)
                self.assertEqual(git_statuses, [0, 1], result)
                self.assertEqual([item["code"] for item in result["errors"]], ["handoff_ignore_required"])
                self.assertNotIn("review_requests", result["handoff"])
                self.assertTrue(packet.is_file())
                self.assertEqual(repository.read_current(), prior)
                active.write_bytes(rules)

        select_excludes("")
        self.assertEqual(check_default(), 1)
        no_excludes = dict(observe_git_ignore_inputs(self.root, (default_output,)).inputs)
        self.assertNotIn(fallback, no_excludes)
        self.assertNotIn(active, no_excludes)
        self.assertNotIn(self.root / alternate_name, no_excludes)

    @unittest.skipUnless(os.name == "nt", "requires a name rejected by Windows Git file access")
    def test_preparation_uses_other_rules_when_git_skips_an_unreadable_standard_exclude(self):
        from contextlib import contextmanager
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        self.own_current_target()

        def select_exclude(name):
            subprocess.run(["git", "config", "core.excludesFile", name], cwd=self.root, check=True)

        def git_checks(directory):
            return [subprocess.run(
                ["git", "check-ignore", "--quiet", "--", f"{directory}/{name}"],
                cwd=self.root, capture_output=True,
            ) for name in ("", "packet.json", "review-1.json", "review-2.json")]

        original = "reviews/unreadable-exclude"
        unusable = "unused<exclude"
        select_exclude(unusable)
        self.assertFalse(os.access(self.root / unusable, os.R_OK))
        native_checks = git_checks(original)
        self.assertEqual([result.returncode for result in native_checks], [0] * 4)
        self.assertTrue(all(result.stderr for result in native_checks))
        completed, ready = self.prepare(self.task_id, directory=original)
        self.assertEqual(completed.returncode, 0, ready)
        self.assertEqual(ready["handoff"]["status"], "ready")
        self.assertEqual(len(ready["handoff"]["review_requests"]), 2)
        self.assertTrue((self.root / original / "packet.json").is_file())

        task = self.cli("task", "show", self.task_id)["task"]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        key = task["ownership"]["completion_session_id"], self.task_id, task["review_target_generation"]
        repository = PreparationRepository(paths.review_preparation_store(*key))
        prior = repository.read_current()
        self.assertEqual(prior.preparation_id, ready["handoff"]["preparation"]["preparation_id"])

        readable = ".git/taskgov-readable-exclude"
        exclude = self.root / readable
        exclude.write_bytes(b"/unrelated-directory/\n")
        select_exclude(readable)
        directory = "reviews/lost-exclude"
        packet = self.root / directory / "packet.json"
        lease = PreparationRepository._lease
        statuses = []

        @contextmanager
        def remove_readable(candidate, *args, **kwargs):
            with lease(candidate, *args, **kwargs) as admitted:
                if candidate.path == repository.path and packet.is_file() and not statuses:
                    statuses.append([result.returncode for result in git_checks(directory)])
                    exclude.unlink()
                    statuses.append([result.returncode for result in git_checks(directory)])
                yield admitted

        installed_scripts = self.install.skill_root / "scripts/task_governance_tool"
        output = io.StringIO()
        with mock.patch.object(PreparationRepository, "_lease", remove_readable), \
             mock.patch.object(preparation, "__file__", str(installed_scripts / "review_handoff_preparation.py")), \
             mock.patch.object(handoff_scope, "__file__", str(installed_scripts / "review_handoff_scope.py")), \
             redirect_stdout(output):
            code = handoff.main(["prepare", "--repo", str(self.root), "--directory", directory,
                                 "recover", self.task_id, "--expected-binding", ready["source"]["preparation_binding"]])
        failed = json.loads(output.getvalue())
        self.assertEqual(failed["operation_status"], "succeeded", failed)
        self.assertEqual(statuses, [[0] * 4, [0] * 4], failed)
        self.assertNotEqual(code, 0, failed)
        self.assertEqual([item["code"] for item in failed["errors"]], ["handoff_ignore_required"])
        self.assertNotIn("review_requests", failed["handoff"])
        self.assertTrue(packet.is_file())
        self.assertEqual(repository.read_current(), prior)

    @unittest.skipUnless(os.name == "nt", "requires Windows read sharing")
    def test_preparation_observes_worktree_config_only_when_git_activates_it(self):
        from task_governance_tool.physical_read_guards import _open_windows
        from task_governance_tool.review_handoff_git_inputs import observe_git_ignore_inputs

        self.own_current_target()
        config = self.root / ".git/config.worktree"
        config.write_text("[core]\nexcludesFile = .git/worktree.rules\n", encoding="ascii")
        (self.root / ".git/worktree.rules").write_bytes(b"/worktree-reviews/\n")
        unused = "reviews/inactive-worktree-config"
        common_exclude = self.root / ".git/info/exclude"
        common_exclude.write_bytes(common_exclude.read_bytes() + b"\n/reviews/\n")
        handle, close = _open_windows(config, 0x80000000, 0, 0x00200000)
        try:
            for filename in ("", "packet.json", "review-1.json", "review-2.json"):
                native = subprocess.run(["git", "check-ignore", "--quiet", "--", f"{unused}/{filename}"],
                                        cwd=self.root, capture_output=True)
                self.assertEqual((native.returncode, native.stderr), (0, b""))
            completed, ready = self.prepare(self.task_id, directory=unused)
            self.assertEqual(completed.returncode, 0, ready)
            self.assertEqual(len(ready["handoff"]["review_requests"]), 2)
            self.assertTrue((self.root / unused / "packet.json").is_file())
            self.assertNotIn(config, dict(observe_git_ignore_inputs(self.root, (self.root / unused / "packet.json",)).inputs))
        finally:
            close(handle)

        def enable(value):
            subprocess.run(["git", "config", "--local", "extensions.worktreeConfig", value], cwd=self.root, check=True)

        enable("true")
        active = "worktree-reviews/active/packet.json"
        command = ["git", "check-ignore", "--quiet", "--", active]
        self.assertEqual(subprocess.run(command, cwd=self.root).returncode, 0)
        observed = observe_git_ignore_inputs(self.root, (self.root / active,))
        self.assertIn(config, dict(observed.inputs))
        self.assertTrue(observed.unchanged())
        enable("false")
        self.assertEqual(subprocess.run(command, cwd=self.root).returncode, 1)
        self.assertFalse(observed.unchanged())

    @unittest.skipUnless(os.name == "nt", "requires Windows read sharing")
    def test_preparation_binds_only_the_per_directory_rules_git_can_use(self):
        from contextlib import contextmanager
        from task_governance_tool.physical_read_guards import _open_windows
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        self.own_current_target()
        root_ignore = self.root / ".gitignore"
        common_exclude = self.root / ".git/info/exclude"
        common_exclude.write_bytes(common_exclude.read_bytes() + b"\n" + root_ignore.read_bytes())
        root_ignore.write_bytes(b"# Other worktree rules\n/index-reviews/\n")
        nested = self.root / "reviews/zone/.gitignore"
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b"!/probe/\n")

        def git_checks(directory):
            return [subprocess.run(
                ["git", "check-ignore", "--verbose", "--", f"{directory}/{name}"],
                cwd=self.root, capture_output=True,
            ) for name in ("", "packet.json", "review-1.json", "review-2.json")]

        @contextmanager
        def obstruct(path):
            handle, close = _open_windows(path, 0x80000000, 0, 0x00200000)
            try:
                yield
            finally:
                close(handle)

        for rule, directory, warned in ((root_ignore, "reviews/open-skips", True),
                                        (nested, "reviews/zone/probe", False)):
            with self.subTest(rule=rule.name, pruned=not warned), obstruct(rule):
                native = git_checks(directory)
                self.assertEqual([result.returncode for result in native], [0] * 4)
                self.assertTrue(all(b".git/info/exclude:" in result.stdout for result in native))
                self.assertEqual([bool(result.stderr) for result in native], [warned] * 4)
                completed, ready = self.prepare(self.task_id, directory=directory)
                self.assertEqual(completed.returncode, 0, ready)
                self.assertEqual(len(ready["handoff"]["review_requests"]), 2)
                self.assertTrue((self.root / directory / "packet.json").is_file())

        task = self.cli("task", "show", self.task_id)["task"]
        paths = canonical_state_paths(self.install.skill_root, repo=self.root)
        key = task["ownership"]["completion_session_id"], self.task_id, task["review_target_generation"]
        repository = PreparationRepository(paths.review_preparation_store(*key))
        prior = repository.read_current()
        self.assertEqual(prior.preparation_id, ready["handoff"]["preparation"]["preparation_id"])
        directory = "reviews/zone/withdrawal"
        packet = self.root / directory / "packet.json"
        lease = PreparationRepository._lease
        statuses = []

        @contextmanager
        def withdraw(candidate, *args, **kwargs):
            with lease(candidate, *args, **kwargs) as admitted:
                if candidate.path == repository.path and packet.is_file() and not statuses:
                    statuses.append([result.returncode for result in git_checks(directory)])
                    rules = common_exclude.read_bytes()
                    self.assertIn(b"/reviews/", rules)
                    common_exclude.write_bytes(rules.replace(b"/reviews/", b"/other/"))
                    statuses.append([result.returncode for result in git_checks(directory)])
                yield admitted

        installed_scripts = self.install.skill_root / "scripts/task_governance_tool"
        output = io.StringIO()
        with obstruct(nested), mock.patch.object(PreparationRepository, "_lease", withdraw), \
             mock.patch.object(preparation, "__file__", str(installed_scripts / "review_handoff_preparation.py")), \
             mock.patch.object(handoff_scope, "__file__", str(installed_scripts / "review_handoff_scope.py")), \
             redirect_stdout(output):
            code = handoff.main(["prepare", "--repo", str(self.root), "--directory", directory,
                                 "recover", self.task_id, "--expected-binding", ready["source"]["preparation_binding"]])
        failed = json.loads(output.getvalue())
        self.assertEqual((failed["operation_status"], statuses), ("succeeded", [[0] * 4, [1] * 4]), failed)
        self.assertNotEqual(code, 0, failed)
        self.assertEqual([item["code"] for item in failed["errors"]], ["handoff_ignore_required"])
        self.assertNotIn("review_requests", failed["handoff"])
        self.assertTrue(packet.is_file())
        self.assertEqual(repository.read_current(), prior)

        subprocess.run(["git", "add", "--", ".gitignore"], cwd=self.root, check=True)
        subprocess.run(["git", "update-index", "--skip-worktree", "--", ".gitignore"], cwd=self.root, check=True)
        with obstruct(root_ignore):
            fallback = "index-reviews/probe"
            native = git_checks(fallback)
            self.assertEqual([result.returncode for result in native], [0] * 4)
            self.assertTrue(all(result.stdout.startswith(b".gitignore:") for result in native))
            completed, ready = self.prepare(self.task_id, directory=fallback)
            self.assertEqual(completed.returncode, 0, ready)
            self.assertEqual(len(ready["handoff"]["review_requests"]), 2)

    def test_packet_is_not_written_if_the_observed_index_changes(self):
        from contextlib import contextmanager

        self.own_current_target()
        admission = preparation._packet_file_admission
        name = "reviews/index-change/packet.json"
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], input=b"Fixture\n", cwd=self.root,
                              capture_output=True, check=True).stdout.decode("ascii").strip()
        observed = []

        @contextmanager
        def track(*args, **options):
            with admission(*args, **options):
                if options.get("check_verification"):
                    command = ["git", "check-ignore", "--quiet", "--", name]
                    observed.append(subprocess.run(command, cwd=self.root).returncode)
                    subprocess.run(["git", "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}"],
                                   cwd=self.root, check=True)
                    observed.append(subprocess.run(command, cwd=self.root).returncode)
                yield

        with mock.patch.object(preparation, "_packet_file_admission", track):
            _, result, _ = self.run_injected(directory="reviews/index-change")
        self.assertEqual(observed, [0, 1])
        self.assertFalse((self.root / name).exists())
        self.assertEqual([error["code"] for error in result["errors"]], ["handoff_ignore_required"])
        self.assertNotIn("review_requests", result["handoff"])

    def test_prepare_keeps_public_ignore_errors_before_source_dispatch(self):
        run = subprocess.run
        for outcome, expected in (
            (1, "handoff_ignore_required"),
            (128, "handoff_ignore_required"),
            (subprocess.TimeoutExpired("git", 2), "handoff_io_or_input_failed"),
            (PermissionError(), "handoff_io_or_input_failed"),
        ):
            def check_ignore(args, **kwargs):
                if "check-ignore" in args and args[-1] == "reviews/g1/review-2.json":
                    if isinstance(outcome, Exception):
                        raise outcome
                    return subprocess.CompletedProcess(args, outcome)
                return run(args, **kwargs)

            with self.subTest(outcome=outcome), mock.patch.object(subprocess, "run", side_effect=check_ignore):
                code, result, capture = self.run_injected()
                self.assertEqual((code, result["operation_status"], result["errors"][0]["code"]),
                                 (1, "not_started", expected))
                capture.assert_not_called()
                self.assertFalse((self.root / "reviews/g1").exists())

    def test_changed_packet_readback_and_preflight_ignore_failure_do_not_dispatch(self):
        read = handoff_transport.read_bounded
        def changed(path, limit):
            return read(path, limit) + b" "
        with mock.patch.object(handoff_transport, "read_bounded", side_effect=changed):
            _, result, capture = self.run_injected()
        self.assertEqual(result["operation_status"], "succeeded")
        self.assertNotIn("review_requests", result["handoff"])
        self.assertTrue((self.root / "reviews/g1/packet.json").exists())
        with mock.patch.object(handoff_transport, "require_ignored", side_effect=handoff_transport.HandoffError("handoff_ignore_required")):
            _, result, capture = self.run_injected(directory="reviews/denied")
        self.assertEqual(result["operation_status"], "not_started")
        capture.assert_not_called()

    def test_lost_acknowledgement_never_replays_the_source(self):
        def captured(command, raw, started):
            started()
            return 0, encode(self.response)
        with mock.patch.object(preparation, "_capture", side_effect=captured) as capture, \
             mock.patch.object(handoff_transport, "emit_json", return_value=False):
            result = handoff.main(["prepare", "--repo", str(self.root), "--directory", "reviews/g1",
                "target", self.task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT])
        self.assertEqual(result, 1)
        capture.assert_called_once()
        self.assertTrue((self.root / "reviews/g1/packet.json").is_file())

    def test_capture_drains_excess_without_persisting_or_replaying(self):
        process = mock.Mock(stdout=io.BytesIO(b"x" * (preparation.RESPONSE_LIMIT + 1)), stdin=None)
        process.wait.return_value = 0
        with mock.patch.object(preparation.subprocess, "Popen", return_value=process) as launch:
            code, raw = preparation._capture(["fixed-entry"], None, lambda: None)
        self.assertEqual(code, 0)
        self.assertIsNone(raw)
        launch.assert_called_once()
        process.wait.assert_called_once()


class SharedPatchDeliveryTests(unittest.TestCase):
    def test_exact_equality_keeps_headers_line_endings_and_unique_budget(self):
        from task_governance_tool import review_material_collection as collection
        payloads = iter((b"header A\n+same\n", b"header A\n+same\n",
                         b"header B\n+same\n", b"header A\r\n+same\r\n"))
        def stream(repo, arguments, consume):
            consume(next(payloads))
        bodies = collection._Bodies(Path("unused"))
        with mock.patch.object(collection, "run_git_stream", side_effect=stream) as read:
            first = bodies.patch("a", "b")
            self.assertEqual(first, bodies.patch("a", "b"))
            self.assertEqual(first, bodies.patch("c", "d"))
            self.assertNotEqual(first, bodies.patch("e", "f"))
            self.assertNotEqual(first, bodies.patch("g", "h"))
        self.assertEqual(read.call_count, 4)
        self.assertEqual(len(bodies.patches), 3)
        self.assertEqual(collection.TOTAL_BYTE_LIMIT - bodies.patch_remaining,
                         sum(row["byte_count"] for row in bodies.patches.values()))

    def test_failed_patch_has_no_shared_or_partial_text_and_keeps_status(self):
        from task_governance_tool import review_material_collection as collection
        cases = ((b"long", 10, 3, "range_required"), (b"long", 3, 10, "range_required"),
                 (b"\xff", 10, 10, "non_text"), (b"\0", 10, 10, "non_text"))
        for raw, total, per_body, status in cases:
            with self.subTest(status=status), mock.patch.object(collection, "BODY_BYTE_LIMIT", per_body):
                bodies = collection._Bodies(Path("unused"))
                bodies.patch_remaining = total
                with mock.patch.object(collection, "run_git_stream", side_effect=lambda repo, args, consume: consume(raw)) as read:
                    expected = {"format": "git_patch", "status": status}
                    self.assertEqual(bodies.patch("a", "b"), expected)
                    self.assertEqual(bodies.patch("a", "b"), expected)
                read.assert_called_once()
                self.assertEqual(bodies.patches, {})
                self.assertEqual(bodies.patch_remaining, total)


class CollectionPageWorkTests(unittest.TestCase):
    """Count extra lookup work separately from required fresh observation."""

    def setUp(self):
        from task_governance_tool import review_material_collection as collection
        from task_governance_tool.artifact_manifest import ArtifactLeaf
        self.collection = collection
        self.leaf = ArtifactLeaf
        self.target = {"kind": "git_snapshot", "value": "snapshot", "base_revision": "1" * 40}
        self.observed = SimpleNamespace(before_leaves=(), after_leaves=(), comparison_base="1" * 40)
        self.raw = b"fixed Packet bytes"
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.visited = []
        self.tree_names = ["dep.txt", *(f"dep-{i:04}.txt" for i in range(999))]

        def tree(repo, revision, *, object_id_length, consume_entry):
            for name in self.tree_names:
                self.visited.append(name)
                consume_entry(SimpleNamespace(path=name.encode(), mode=b"100644", object_id=b"f" * 40))

        def patched(target, name, **kwargs):
            patch = mock.patch.object(target, name, **kwargs)
            value = patch.start()
            self.addCleanup(patch.stop)
            return value

        patched(collection.files, "checked_path", return_value=Path("unused-packet"))
        self.packet_reads = patched(collection.files, "read_bounded", return_value=self.raw)
        patched(collection.files, "decode_packet", return_value={"review_target": self.target})
        self.observe = patched(preparation, "_observe_material", return_value=self.observed)
        self.tree = patched(collection, "stream_tree_entries", side_effect=tree)
        self.blobs = patched(collection, "run_git_stream", side_effect=lambda repo, args, consume: consume(b"body\n"))

    def changes(self, count):
        self.observed.after_leaves = tuple(
            self.leaf(f"change-{i:03}.txt", "100644", f"{i + 1:040x}") for i in range(count)
        )

    def collect(self, paths, start=0, selection_sha256=None):
        return self.collection.collect_material(
            Path("unused-repo"), "packet.json", self.digest, io.BytesIO(encode(paths)),
            start=start, selection_sha256=selection_sha256,
        )

    def test_change_only_pages_skip_extra_tree_but_keep_fresh_observation(self):
        self.changes(40)
        pages = []
        for start, expected_visits in ((0, 0), (20, 0), (40, 1000), (41, 0)):
            before_visits = len(self.visited)
            before_observations = self.observe.call_count
            before_reads = self.packet_reads.call_count
            page = self.collect(["dep.txt", "dep.txt"], start)
            self.assertEqual(len(self.visited) - before_visits, expected_visits)
            self.assertEqual(self.observe.call_count - before_observations, 1)
            self.assertEqual(self.packet_reads.call_count - before_reads, 2)
            self.assertEqual((page["start"], page["total"]), (start, 41))
            pages.append(page)
        self.assertEqual([row["after"]["path"] for page in pages for row in page["changes"]],
                         [f"change-{i:03}.txt" for i in range(40)])
        self.assertEqual([row["ordinal"] for page in pages for row in page["changes"]], list(range(40)))
        self.assertEqual([row["after"]["object_id"] for page in pages for row in page["changes"]],
                         [f"{i + 1:040x}" for i in range(40)])
        for page in pages:
            self.assertTrue(all(body == {"status": "provided", "byte_count": 5, "text": "body\n"}
                                for body in page["bodies"].values()))
        self.assertEqual([row["path"] for page in pages for row in page["dependencies"]], ["dep.txt"])
        self.assertEqual([page["next_start"] for page in pages], [20, 40, None, None])
        self.assertEqual(pages[-1]["changes"], [])
        self.assertEqual(pages[-1]["dependencies"], [])
        self.assertEqual(len({page["selection_sha256"] for page in pages}), 1)

    def test_empty_collection_and_out_of_range_offsets_keep_existing_rules(self):
        page = self.collect([])
        self.assertEqual((page["status"], page["total"], page["start"], page["end"]),
                         ("complete", 0, 0, 0))
        self.assertIsNone(page["next_start"])
        self.assertEqual(self.observe.call_count, 1)
        self.assertEqual(self.packet_reads.call_count, 2)
        for start in (-1, 1):
            with self.assertRaises(handoff_transport.HandoffError) as error:
                self.collect([], start)
            self.assertEqual(error.exception.code, "handoff_invalid_arguments")
        self.tree.assert_not_called()
        self.blobs.assert_not_called()

    def test_boundary_and_dependency_only_pages_preserve_selection_order(self):
        self.changes(19)
        paths = ["dep.txt", *(f"dep-{i:04}.txt" for i in range(24))]
        pages = [self.collect(paths, start) for start in (0, 20, 40)]
        self.assertEqual([(len(page["changes"]), len(page["dependencies"])) for page in pages],
                         [(19, 1), (0, 20), (0, 4)])
        self.assertEqual([row["path"] for page in pages for row in page["dependencies"]], paths)
        self.assertTrue(all(row["body_id"] == "f" * 40 and row["status"] == "provided"
                            for page in pages for row in page["dependencies"]))
        self.assertEqual(self.tree.call_count, 3)
        # A different page/call repeats the lookup; no earlier proof is reused.
        self.assertEqual(len(self.visited), 3000)
        self.assertEqual([page["end"] for page in pages], [20, 40, 44])

    def test_selected_changed_renamed_and_deleted_paths_do_not_scan_base_tree(self):
        self.observed.before_leaves = (self.leaf("old.txt", "100644", "a" * 40),
                                       self.leaf("deleted.txt", "100644", "b" * 40))
        self.observed.after_leaves = (self.leaf("renamed.txt", "100644", "a" * 40),)
        page = self.collect(["old.txt", "renamed.txt", "deleted.txt"])
        self.tree.assert_not_called()
        self.assertEqual([row["status"] for row in page["dependencies"]],
                         ["absent_at_target", "provided", "absent_at_target"])
        self.assertEqual({row["kind"] for row in page["changes"]}, {"rename", "delete"})

    def test_unknown_dependency_and_fixed_revision_are_preserved(self):
        for kind in ("git_snapshot", "git_commit"):
            with self.subTest(kind=kind):
                self.target.update(kind=kind, value="2" * 40,
                                   base_revision="1" * 40 if kind == "git_snapshot" else "")
                page = self.collect(["dep.txt", "missing.txt"])
                self.assertEqual(self.tree.call_args.args[1],
                                 "1" * 40 if kind == "git_snapshot" else "2" * 40)
                self.assertEqual([row["status"] for row in page["dependencies"]],
                                 ["provided", "absent_at_target"])

    def test_whole_input_and_selection_are_validated_even_outside_page(self):
        self.changes(40)
        for paths in (["dep.txt", "../unsafe"], ["dep.txt", None], {"dep.txt": 1}):
            with self.subTest(paths=paths), self.assertRaises(handoff_transport.HandoffError):
                self.collect(paths)
        with self.assertRaises(handoff_transport.HandoffError) as error:
            self.collect(["dep.txt"], selection_sha256="0" * 64)
        self.assertEqual(error.exception.code, "review_material_range_mismatch")
        self.observe.assert_not_called()
        self.tree.assert_not_called()
        self.blobs.assert_not_called()

    def test_packet_reread_and_fresh_target_failures_still_reject_change_only_page(self):
        self.changes(40)
        self.packet_reads.side_effect = [self.raw, self.raw + b"changed"]
        with self.assertRaises(handoff_transport.HandoffError) as error:
            self.collect(["dep.txt"])
        self.assertEqual(error.exception.code, "handoff_file_changed")
        self.packet_reads.side_effect = None
        self.observe.side_effect = handoff_transport.HandoffError("review_target_mismatch")
        with self.assertRaises(handoff_transport.HandoffError) as error:
            self.collect(["dep.txt"])
        self.assertEqual(error.exception.code, "review_target_mismatch")
        self.tree.assert_not_called()


class LegacyPacketPreparationTests(unittest.TestCase):
    def test_packet_rejects_legacy_done_contract_drift(self):
        from tests.test_m22_evidence_ledger_storage import initialize_v17_fixture, seed_v17_contract_constraints
        from task_governance_tool.storage import connect, apply_migrations, StorageError
        from task_governance_tool.review_packet import prepare_review_packet
        with tempfile.TemporaryDirectory() as temporary:
            target, task_id = initialize_v17_fixture(Path(temporary))
            with closing(connect(target.db_path)) as connection:
                seed_v17_contract_constraints(connection, project_id=target.project.project_id,
                                             task_id=task_id, constraints="dispatch_authorization=7")
                apply_migrations(connection)
            with self.assertRaises(StorageError) as failed:
                prepare_review_packet(target, task_id)
            self.assertEqual(failed.exception.code, "completion_history_inconsistent")

    def test_migrated_public_packet_preserves_both_stored_constraints_forms(self):
        from tests.test_m22_evidence_ledger_storage import initialize_v17_fixture, seed_v17_contract_constraints
        from task_governance_tool.storage import connect, apply_migrations
        from task_governance_tool.review_packet import prepare_review_packet

        for constraints in ("dispatch_authorization=7", '{"dispatch_authorization":7}'):
            with self.subTest(constraints=constraints), tempfile.TemporaryDirectory() as temporary:
                target, _ = initialize_v17_fixture(Path(temporary))
                with closing(connect(target.db_path)) as connection:
                    # Add this Contract to the live legacy Task, not after a
                    # different Task's immutable completion. The latter creates
                    # a real Contract/cycle mismatch when evidence is projected.
                    task_id = connection.execute("SELECT task_id FROM tasks WHERE status = 'ready'").fetchone()[0]
                    connection.execute("UPDATE tasks SET review_target_kind = 'external_revision', "
                        "review_target_value = 'legacy-live', review_target_generation = 1 WHERE task_id = ?", (task_id,))
                    seed_v17_contract_constraints(connection, project_id=target.project.project_id,
                                                 task_id=task_id, constraints=constraints)
                    apply_migrations(connection)
                # Real migrated storage and public Packet producer, no invented
                # Packet/constraints normalization in the transport regression.
                packet = prepare_review_packet(target, task_id)
                transported = json.loads(preparation._packet(packet, task_id))
                self.assertEqual(transported, packet)
                self.assertEqual(transported["contract"]["constraints"], constraints)
                self.assertFalse(transported["verification_evidence"]["gate"]["satisfied"])


if __name__ == "__main__":
    unittest.main()
