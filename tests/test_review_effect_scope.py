"""Physical Task fences exercised with the installed public review writer."""

from contextlib import closing, contextmanager
from dataclasses import replace
import json
import os
import subprocess
import sys
import threading
from unittest import TestCase, mock
from uuid import uuid4

from task_governance_tool.review_effect_scope import task_effect, task_effect_is_held
from task_governance_tool.state_resolver import resolve_project_state
from tests import test_delegated_verification_integration as delegated_fixture
from tests import test_review_handoff_preparation as preparation_fixture
from tests.test_review_results import FINGERPRINT, document, encode, receipt


_HOLD = r"""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from task_governance_tool.review_effect_scope import generation_effect
from task_governance_tool.review_handoff_scope import resolve
target = resolve(Path.cwd(), writing=True).target
with generation_effect(target, sys.argv[2], 1):
    print("held", flush=True)
    sys.stdin.readline()
"""


_FALLBACK_RECEIPT = r"""
import json
from pathlib import Path
import subprocess
import sys

scripts, stage, task, *arguments = sys.argv[1:]
scripts = Path(scripts)
sys.path.insert(0, str(scripts))
from task_governance_tool import cli, verification_runner_selection as selection, verification_runner_service as runner
from task_governance_tool.review_effect_scope import task_effect_is_held
from task_governance_tool.verification_runner_runtime import VerificationRunnerRuntimeError

def unavailable(*args, **kwargs):
    raise VerificationRunnerRuntimeError("runtime_unavailable", "Isolated fallback fixture")

cli.set_cli_script_path(scripts / "taskgov.py")
if stage == "target":
    runner.observe_fixed_package_runtime = unavailable
    raise SystemExit(cli.main(["review", "target", "set", task, "--kind", "git_snapshot", "--json"]))

physical = selection._stored_runner_physical_basis_matches
run = subprocess.run
observed = []
active = False

def observe_physical(*args, **kwargs):
    global active
    active = True
    try:
        return physical(*args, **kwargs)
    finally:
        active = False

def observe_git(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if active and "check-ignore" in command and "--no-index" in command and not observed:
        observation = {"git": result.returncode, "task_effect": task_effect_is_held()}
        if stage == "compete":
            writer = run([sys.executable, "-I", "-S", "-B", str(scripts / "taskgov.py"), "task", "edit",
                          task, "--title", "Separate authorized writer", "--json"], capture_output=True, timeout=55)
            observation.update(writer=writer.returncode, errors=json.loads(writer.stdout)["errors"])
        observed.append(observation)
    return result

selection._stored_runner_physical_basis_matches = observe_physical
subprocess.run = observe_git
code = cli.main(["verification", "receipt", "add", task, *arguments, "--json"])
print(json.dumps(observed), file=sys.stderr)
raise SystemExit(code)
"""


_SAVE_DURING_IGNORE = r"""
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys

scripts, mode, task, packet, output, owner, *receipt = sys.argv[1:]
sys.path.insert(0, scripts)
from task_governance_tool import review_handoff, usage_lifecycle
from task_governance_tool.review_effect_scope import task_effect_is_held

run = subprocess.run
register = usage_lifecycle.register_reviewer
root = Path.cwd()
observations = []
usage = []

def subprocess_call(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if "check-ignore" not in command or command[-1] not in {output, output + ".session.json"}:
        return result
    observation = {"path": command[-1], "git": result.returncode, "task_effect": task_effect_is_held()}
    if not observations and mode in {"receipt", "retired"}:
        arguments = receipt if mode == "receipt" else [
            "review", "target", "set", task, "--kind", "diff_fingerprint",
            "--revision", "sha256:" + "2" * 64]
        writer = run([sys.executable, "-I", "-S", "-B", str(Path(scripts) / "taskgov.py"), *arguments, "--json"],
                     env={**os.environ, "CODEX_THREAD_ID": owner}, capture_output=True, timeout=45)
        public = json.loads(writer.stdout)
        observation.update(writer=writer.returncode, errors=public["errors"])
    if command[-1] == output:
        if mode == "withdrawn":
            ignore = root / ".gitignore"
            ignore.write_bytes(ignore.read_bytes().replace(b"/reviews/", b"/other/"))
        elif mode == "packet":
            path = root / packet
            path.write_bytes(path.read_bytes() + b"\n")
        elif mode == "packed":
            before = git("rev-parse", "HEAD")
            git("pack-refs", "--all")
            observation.update(ref_preserved=git("rev-parse", "HEAD") == before,
                               packed=(root / ".git/packed-refs").is_file())
        elif (mode in {"advanced", "detached", "reftable_advanced"}
              and not any(row.get("ref_advanced") for row in observations)):
            before = git("rev-parse", "HEAD")
            tree = git("rev-parse", "HEAD^{tree}")
            child = git("-c", "user.name=Save Fixture", "-c", "user.email=save@example.invalid",
                        "commit-tree", tree, "-p", before, "-m", "Same tree")
            options = ("--no-deref",) if mode == "detached" else ()
            git("update-ref", *options, "HEAD", child, before)
            observation.update(ref_advanced=git("rev-parse", "HEAD") == child != before,
                               tree_preserved=git("rev-parse", "HEAD^{tree}") == tree)
        elif mode in {"branch", "reftable_branch"}:
            git("symbolic-ref", "refs/heads/save-alias", "refs/heads/save-other")
            observation["ignored_after_switch"] = run(
                ["git", "check-ignore", "--quiet", "--", output], capture_output=True).returncode
    observations.append(observation)
    return result

def git(*args):
    return run(["git", *args], capture_output=True, check=True).stdout.decode("ascii").strip()

def register_usage(*args):
    usage.append(task_effect_is_held())
    return register(*args)

subprocess.run = subprocess_call
usage_lifecycle.register_reviewer = register_usage
with redirect_stdout(io.StringIO()) as stdout:
    exit_code = review_handoff.main(["save", "--repo", str(root), "--packet", packet, "--output", output])
print(json.dumps({"code": exit_code, "result": json.loads(stdout.getvalue()), "git": observations, "usage": usage}))
"""


_PACKET_CHECKOUT_CHANGE = r"""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import subprocess
import sys

scripts, directory, mode, task, revision = sys.argv[1:]
sys.path.insert(0, scripts)
from task_governance_tool import review_handoff, review_handoff_preparation, review_handoff_transport
from task_governance_tool.review_effect_scope import task_effect_is_held

root = Path.cwd()
destination = root / directory
packet = destination / "packet.json"
run = subprocess.run
capture = review_handoff_preparation._capture
mkdir = Path.mkdir
write = review_handoff_transport.write_exclusive
paths = []
effects = []
source_calls = []

def git(*args):
    return run(["git", *args], capture_output=True, check=True).stdout.decode("ascii").strip()

def before_packet(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if ("check-ignore" in command and command[-1] == directory + "/packet.json"
            and destination.is_dir() and not packet.exists()):
        paths.append({"git": result.returncode, "held": task_effect_is_held(), "directory_exists": True})
        if len(paths) == 1:
            if mode == "withdraw":
                git("symbolic-ref", "HEAD", "refs/heads/refuse-packet")
            else:
                before = git("rev-parse", "HEAD")
                tree = git("rev-parse", "HEAD^{tree}")
                child = git("-c", "user.name=Packet Fixture", "-c", "user.email=packet@example.invalid",
                            "commit-tree", tree, "-p", before, "-m", "Same tree")
                git("update-ref", "HEAD", child, before)
        return result
    return result

def capture_source(command, raw, started):
    status, response = capture(command, raw, started)
    source_calls.append(status)
    return status, response

def count_mkdir(path, *args, **kwargs):
    if path == destination:
        effects.append("mkdir")
    return mkdir(path, *args, **kwargs)

def count_write(path, raw):
    if path == packet:
        effects.append("packet")
    return write(path, raw)

subprocess.run = before_packet
review_handoff_preparation._capture = capture_source
Path.mkdir = count_mkdir
review_handoff_transport.write_exclusive = count_write
with redirect_stdout(io.StringIO()) as output:
    code = review_handoff.main(["prepare", "--repo", str(root), "--directory", directory,
        "target", task, "--kind", "diff_fingerprint", "--revision", revision])
print(json.dumps({"code": code, "result": json.loads(output.getvalue()), "git": paths, "effects": effects,
                  "source_calls": source_calls}))
"""


_LOCATOR_CHECKOUT_CHANGE = r"""
import io
import json
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
import subprocess
import sys

scripts, directory, mode, task, revision = sys.argv[1:]
sys.path.insert(0, scripts)
from task_governance_tool import review_handoff, review_handoff_preparation, review_handoff_transport, review_preparation
from task_governance_tool.review_answer_collection_repository import CollectionRepository
from task_governance_tool.review_handoff_scope import resolve
from task_governance_tool.review_preparation_repository import PreparationRepository
from task_governance_tool.review_effect_scope import task_effect_is_held

root = Path.cwd()
run = subprocess.run
capture = review_handoff_preparation._capture
publish_ready = review_preparation.publish_ready
lease = PreparationRepository._lease
load = PreparationRepository._load.__func__
require_ignore = review_handoff_transport.require_current_ignore
initialize = CollectionRepository.initialize
write = review_handoff_transport.write_exclusive
mkdir = Path.mkdir
source_calls = []
git_reads = []
changes = []
lock_ids = []
locator = {}
packet_effects = []
collections = []
transactions = []

def record_mkdir(path, *args, **kwargs):
    if path == root / directory:
        packet_effects.append("mkdir")
    return mkdir(path, *args, **kwargs)

def record_packet(path, raw):
    if path == root / directory / "packet.json":
        packet_effects.append("packet")
    return write(path, raw)

def git(*args, check=True):
    return run(["git", *args], capture_output=True, check=check)

def change(where, path):
    before = git("rev-parse", "HEAD").stdout.decode("ascii").strip()
    tree = git("rev-parse", "HEAD^{tree}").stdout.decode("ascii").strip()
    if "withdraw" in mode:
        git("symbolic-ref", "HEAD", "refs/heads/refuse-locator")
    else:
        child = git("-c", "user.name=Locator Fixture", "-c", "user.email=locator@example.invalid",
                    "commit-tree", tree, "-p", before, "-m", "Same tree").stdout.decode("ascii").strip()
        git("update-ref", "HEAD", child, before)
    changes.append({"where": where, "database_present": path.exists(),
                    "lock_present": path.with_name(path.name + ".lock").exists(),
                    "held": task_effect_is_held(), "tree_preserved": git("rev-parse", "HEAD^{tree}").stdout.decode("ascii").strip() == tree})

def source(command, raw, started):
    code, response = capture(command, raw, started)
    source_calls.append(code)
    return code, response

def record_collection(repository, slots, **kwargs):
    rows = initialize(repository, slots, **kwargs)
    collections.append({"id": slots[0]["preparation_id"], "slots": len(rows)})
    return rows

def publish(repo, packet_path, result_paths, caller, **kwargs):
    packet = repo / packet_path
    raw = packet.read_bytes()
    basis = json.loads(raw)
    path = resolve(repo, writing=False).paths.review_preparation_store(
        caller.require(), task, basis["review_target"]["generation"])
    def observed_git(command, *args, **options):
        result = run(command, *args, **options)
        if "check-ignore" in command and command[-1] == result_paths[-1]:
            git_reads.append({"exit": result.returncode, "held": task_effect_is_held()})
            if mode == "prelock" and len(git_reads) == 2:
                change("prelock", path)
        return result

    @contextmanager
    def observed_lease(repository, **options):
        with lease(repository, **options) as current:
            if repository.path == path:
                if not repository.path.exists():
                    lock_ids.append(list(current._identity))
                if mode in {"postlock", "withdraw"} and not changes:
                    change("postlock", repository.path)
            yield current

    def observed_admission(observation):
        if mode.startswith("collection") and not changes:
            change("collection", path)
        return require_ignore(observation)

    def observed_load(cls, connection):
        rows, current = load(cls, connection)
        if connection.in_transaction and mode.startswith("commit") and len(transactions) < 2:
            transactions.append({"id": current.preparation_id, "rows": len(rows),
                                 "identity": [path.stat().st_dev, path.stat().st_ino]})
            if not changes:
                change("commit", path)
        return rows, current

    subprocess.run = observed_git
    PreparationRepository._lease = observed_lease
    PreparationRepository._load = classmethod(observed_load)
    review_handoff_transport.require_current_ignore = observed_admission
    try:
        return publish_ready(repo, packet_path, result_paths, caller, **kwargs)
    finally:
        subprocess.run = run
        PreparationRepository._lease = lease
        PreparationRepository._load = classmethod(load)
        review_handoff_transport.require_current_ignore = require_ignore
        locator.update(present=path.is_file(), packet_exact=packet.read_bytes() == raw,
                       before_publish_packet_exists=True, originals=sum((repo / name).exists() for name in result_paths))
        if path.is_file():
            locator["bytes"] = path.stat().st_size
            if locator["bytes"]:
                rows, current = PreparationRepository(path).read()
                locator.update(records=len(rows), current=current.preparation_id)

review_handoff_preparation._capture = source
review_preparation.publish_ready = publish
review_handoff_transport.write_exclusive = record_packet
CollectionRepository.initialize = record_collection
Path.mkdir = record_mkdir
with redirect_stdout(io.StringIO()) as stdout:
    status = review_handoff.main(["prepare", "--repo", str(root), "--directory", directory,
                                 "target", task, "--kind", "diff_fingerprint", "--revision", revision])
result = json.loads(stdout.getvalue())
print(json.dumps({"code": status, "operation": result["operation_status"], "status": result["handoff"]["status"],
                  "errors": [error["code"] for error in result["errors"]], "source_calls": source_calls,
                  "issued": len(result["handoff"].get("review_requests", ())), "git": git_reads,
                  "changes": changes, "lock_ids": lock_ids, "locator": locator, "packet_effects": packet_effects,
                  "collections": collections, "transactions": transactions}))
"""


_HOLD_DIRECT_READ = r"""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from task_governance_tool.review_wait_runtime.review_wait_direct_repository import DirectRepository
journal = DirectRepository(Path(sys.argv[2]))
load = journal._load
def hold(connection):
    result = load(connection)
    print("held", flush=True)
    sys.stdin.readline()
    return result
journal._load = hold
journal.read()
"""


_PACKET_WRITER_DURING_IGNORE = r"""
import io
import json
from pathlib import Path
from contextlib import redirect_stdout
import subprocess
import sys
sys.path.insert(0, sys.argv[1])
from task_governance_tool import review_handoff, review_handoff_preparation, review_handoff_transport
from task_governance_tool.review_effect_scope import task_effect_is_held
mode, directory, task = sys.argv[2:5]
capture = review_handoff_preparation._capture
ignore = review_handoff_transport.require_ignored
source_ready = False
existing_checks = 0
trace = []

def source(*args, **kwargs):
    global source_ready
    result = capture(*args, **kwargs)
    source_ready = True
    return result

def check(repo, name, **kwargs):
    global existing_checks
    if source_ready and name == directory + "/packet.json":
        exists = (repo / name).exists()
        existing_checks += int(exists)
        selected = existing_checks == 2 if mode == "locator" else not exists
        if not trace and selected:
            traced = {"held": task_effect_is_held(), "packet_present": exists}
            def write(*arguments):
                result = subprocess.run([sys.executable, "-I", "-S", "-B", str(Path(sys.argv[1]) / "taskgov.py"),
                    *arguments, "--json"], cwd=repo, capture_output=True, timeout=20)
                return json.loads(result.stdout)
            if mode == "normal":
                traced["same"] = write("task", "edit", task, "--priority", "high")
            else:
                traced["same"] = write("review", "target", "set", task, "--kind", "diff_fingerprint",
                                       "--revision", "sha256:" + "2" * 64)
            trace.append(traced)
    return ignore(repo, name, **kwargs)

review_handoff_preparation._capture = source
review_handoff_transport.require_ignored = check
with redirect_stdout(io.StringIO()) as output:
    code = review_handoff.main(sys.argv[5:])
print(json.dumps({"code": code, "trace": trace, "report": json.loads(output.getvalue())}))
"""


_PAUSE_WRITER = r"""
import os
import sys
sys.path.insert(0, sys.argv[1])
mode, *argv = sys.argv[2:]

def pause_after(operation):
    def run(*args, **kwargs):
        result = operation(*args, **kwargs)
        print("paused", file=sys.stderr, flush=True)
        sys.stdin.readline()
        return result
    return run

if mode in {"receipt", "interrupt-before", "interrupt-after", "retire"}:
    from task_governance_tool import cli
    if mode == "receipt":
        cli._open_review_command_writer = pause_after(cli._open_review_command_writer)
    elif mode == "interrupt-before":
        cli._open_review_command_writer = lambda *_args, **_kwargs: os._exit(79)
    elif mode == "retire":
        from task_governance_tool import review_effect_scope
        review_effect_scope.mark_retiring_target = pause_after(review_effect_scope.mark_retiring_target)
    else:
        cli.review_text = lambda *_args, **_kwargs: os._exit(79)
    raise SystemExit(cli.main(argv))
from task_governance_tool import review_finalization_subject, review_handoff, verification_runner_service

def pause_before(operation):
    def run(*args, **kwargs):
        print("paused", file=sys.stderr, flush=True)
        sys.stdin.readline()
        return operation(*args, **kwargs)
    return run

if mode == "pre-offer":
    verification_runner_service.capture_delegated_runner_preflight = pause_after(
        verification_runner_service.capture_delegated_runner_preflight)
else:
    review_finalization_subject.reserve_offer_subject = pause_before(review_finalization_subject.reserve_offer_subject)
raise SystemExit(review_handoff.main(argv))
"""


def receipt_args(task_id, reviewer):
    return ("review", "receipt", "add", task_id, "--reviewer", reviewer,
        "--kind", "independent", "--verdict", "pass", "--summary", "Observed review",
        "--reviewer-class", "human", "--model-state", "not_applicable", "--skill-state", "not_applicable",
        "--context-relation", "external_context", "--review-profile", "general", "--review-lens", "correctness",
        "--review-method", "review_packet_inspection")


class ReviewEffectScopeTests(TestCase):
    setUp = preparation_fixture.PreparationFixture.setUp

    def cli(self, *args, caller=0):
        result = self.public(*args, caller=caller)
        self.assertTrue(result["ok"], result)
        return result["data"]

    def task(self, caller=0):
        return self.cli("task", "add", "--title", "Physical writer", "--review-tier", "2",
            "--status", "in_progress", "--verification-not-required", "Isolated review fixture",
            caller=caller)["task"]["task_id"]

    def select(self, task_id, caller=0):
        selected = self.cli("review", "target", "set", task_id, "--kind", "diff_fingerprint",
                            "--revision", FINGERPRINT, caller=caller)
        self.assertEqual(selected["task"]["review_target_generation"], 1)

    def public(self, *args, raw=None, caller=0):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", str(self.install.entrypoint), *args, "--json"],
            cwd=self.root, input=raw, capture_output=True, timeout=20,
            env=preparation_fixture.PreparationFixture.review_environment(caller))
        self.assertTrue(result.stdout, result.stderr.decode(errors="replace"))
        return json.loads(result.stdout)

    def add_receipt(self, task_id, reviewer, caller=0):
        return self.public(*receipt_args(task_id, reviewer), caller=caller)

    def test_issued_save_keeps_git_outside_the_task_writer(self):
        modes = ("unchanged", "receipt", "withdrawn", "packet", "retired", "mark", "packed", "advanced", "detached", "branch")
        self._check_issued_save_modes(modes)

    def test_issued_save_refreshes_changed_checkout_storage_before_writing(self):
        help_result = subprocess.run(["git", "refs", "migrate", "-h"], cwd=self.root, capture_output=True)
        if b"--ref-format" not in help_result.stdout + help_result.stderr:
            self.skipTest("This Git lacks native reftable migration")
        self._check_issued_save_modes(("reftable_advanced", "reftable_branch"), reftable=True)

    def _check_issued_save_modes(self, modes, *, reftable=False):
        ignore = self.root / ".gitignore"
        original_rules = ignore.read_bytes()

        def git(*args):
            return subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True).stdout.decode("ascii").strip()

        def configure_branch_permission():
            git("branch", "save-other", "save-allowed")
            git("symbolic-ref", "refs/heads/save-alias", "refs/heads/save-allowed")
            git("symbolic-ref", "HEAD", "refs/heads/save-alias")
            ignore.write_bytes(b"".join(line for line in original_rules.splitlines(keepends=True)
                                        if line.rstrip(b"\r\n") != b"/reviews/"))
            (self.root / ".git/branch-ignore").write_bytes(b"/reviews/\n")
            (self.root / ".git/branch-config").write_text("[core]\n\texcludesFile = .git/branch-ignore\n", encoding="utf-8")
            git("config", "--local", "--add", "includeIf.onbranch:save-allowed.path", "branch-config")

        git("symbolic-ref", "HEAD", "refs/heads/save-allowed")
        git("add", "--", ".gitignore")
        git("-c", "user.name=Save Fixture", "-c", "user.email=save@example.invalid", "commit", "-qm", "Save fixture")
        if reftable:
            git("refs", "migrate", "--ref-format=reftable", "--no-reflog")
            self.assertEqual(git("rev-parse", "--show-ref-format"), "reftable")
            configure_branch_permission()
        for caller, mode in enumerate(modes):
            with self.subTest(mode=mode):
                if mode == "detached":
                    git("update-ref", "--no-deref", "HEAD", git("rev-parse", "HEAD"))
                elif mode == "branch":
                    configure_branch_permission()
                task_id = self.task(caller=caller)
                self.cli("task", "edit", task_id, "--status", "review_pending", caller=caller)
                env = preparation_fixture.PreparationFixture.review_environment(caller)
                prepared = subprocess.run(
                    [sys.executable, "-I", "-S", "-B", str(self.helper), "prepare", "--repo", str(self.root),
                     "--directory", f"reviews/{mode}", "target", task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT],
                    cwd=self.root, env=env, capture_output=True, timeout=60)
                handoff = json.loads(prepared.stdout)["handoff"]
                self.assertEqual((prepared.returncode, handoff["preparation"]["route"]), (0, "manual"))
                packet_path = handoff["packet_path"]
                output = handoff["review_requests"][0]["result_path"]
                packet_file = self.root / packet_path
                packet_bytes = packet_file.read_bytes()
                packet = json.loads(packet_bytes)
                self.assertTrue(packet["review_session_context"]["execution_id"])
                raw = encode({**packet["result_template"], "receipts": [receipt("isolated-reviewer")]})
                destination = self.root / output
                sidecar = self.root / (output + ".session.json")
                marker = self.marker(task_id)
                if mode == "mark":
                    marker.write_bytes(b"invalid-marker")
                saved = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", _SAVE_DURING_IGNORE,
                    str(self.helper.parent), mode, task_id, packet_path, output, env["CODEX_THREAD_ID"],
                    *receipt_args(task_id, "concurrent-reviewer")], cwd=self.root, input=raw,
                    env=preparation_fixture.PreparationFixture.review_environment(10 + caller),
                    capture_output=True, timeout=90, check=True)
                report = json.loads(saved.stdout)
                paths = [output + ".session.json", output]
                if mode == "reftable_advanced":
                    paths *= 2
                self.assertEqual([row["path"] for row in report["git"]], paths, report)
                self.assertTrue(all(row["git"] == 0 and not row["task_effect"] for row in report["git"]), report)
                if mode in {"receipt", "retired"}:
                    self.assertEqual((report["git"][0]["writer"], report["git"][0]["errors"]), (0, []))
                if mode in {"unchanged", "receipt", "packed", "advanced", "detached", "reftable_advanced"}:
                    self.assertEqual((report["code"], report["result"]["status"], report["usage"]), (0, "saved", [False]))
                    self.assertEqual((destination.read_bytes(), packet_file.read_bytes()), (raw, packet_bytes))
                    self.assertEqual(json.loads(sidecar.read_bytes()), report["result"]["review_session"])
                else:
                    failures = {"withdrawn": "handoff_ignore_required", "packet": "handoff_file_changed",
                                "retired": "review_continuation_basis_changed", "mark": "handoff_state_unavailable",
                                "branch": "handoff_ignore_required", "reftable_branch": "handoff_ignore_required"}
                    self.assertEqual((report["code"], report["result"]["code"], report["usage"]), (1, failures[mode], []))
                    self.assertFalse(destination.exists())
                    self.assertFalse(sidecar.exists())
                if mode == "mark":
                    self.assertEqual(marker.read_bytes(), b"invalid-marker")
                if mode == "withdrawn":
                    ignore.write_bytes(original_rules)
                if mode == "packed":
                    self.assertTrue(report["git"][-1]["ref_preserved"] and report["git"][-1]["packed"])
                if mode in {"advanced", "detached", "reftable_advanced"}:
                    changed, = [row for row in report["git"] if "ref_advanced" in row]
                    self.assertTrue(changed["ref_advanced"] and changed["tree_preserved"])
                if mode in {"branch", "reftable_branch"}:
                    self.assertEqual(report["git"][-1]["ignored_after_switch"], 1)
                current = self.cli("task", "show", task_id, caller=caller)
                self.assertEqual(current["review_evidence"]["counts"]["receipts_current_generation"], int(mode == "receipt"))
                self.assertEqual(current["task"]["review_target_generation"], 2 if mode == "retired" else 1)

    def count(self, task_id):
        return self.cli("task", "show", task_id)["review_evidence"]["counts"]["receipts_current_generation"]

    def resolution(self):
        return resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)

    def marker(self, task_id, generation=1):
        scope = self.resolution()
        prefix = scope.paths.review_effect_task_prefix(scope.target.project.project_id, task_id)
        return prefix.with_suffix(f".{generation}.dirty")

    @contextmanager
    def holder(self, task_id):
        command = [sys.executable, "-I", "-S", "-B", "-c", _HOLD, str(self.helper.parent), task_id]
        with subprocess.Popen(command, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as child:
            try:
                self.assertEqual(child.stdout.readline().strip(), b"held")
                yield
            finally:
                _, error = child.communicate(b"release\n", timeout=20)
                self.assertEqual(child.returncode, 0, error.decode(errors="replace"))

    def test_same_task_receipts_serialize_in_both_orders_without_blocking_another_task(self):
        first, second = self.task(), self.task(caller=1)
        self.select(first)
        self.select(second, caller=1)
        initial = self.marker(first).read_bytes()
        with self.holder(first):
            blocked = self.add_receipt(first, "contended")
            self.assertEqual([item["code"] for item in blocked["errors"]], ["database_busy"])
            self.assertEqual(self.count(first), 0)
            self.assertTrue(self.add_receipt(second, "other-task", caller=1)["ok"])
            self.assertEqual(self.count(second), 1)
            marked_without_effect = self.marker(first).read_bytes()
        self.assertNotEqual(marked_without_effect, initial)
        self.assertTrue(self.add_receipt(first, "same-task")["ok"])
        stored_mark = self.marker(first).read_bytes()
        self.assertNotEqual(stored_mark, marked_without_effect)
        with self.holder(first):
            self.assertEqual(self.count(first), 1)
            self.assertNotEqual(self.marker(first).read_bytes(), stored_mark)
        self.assertEqual(self.count(first), 1)

    def test_read_only_and_failed_mark_preserve_effects(self):
        task_id = self.task()
        scope = self.resolution()
        self.assertFalse(scope.paths.review_effects_root.exists())
        self.assertEqual(self.count(task_id), 0)
        self.assertFalse(scope.paths.review_effects_root.exists())
        self.select(task_id)
        marker = self.marker(task_id)
        marker.write_bytes(b"unreadable marker")
        before = {item.name: item.read_bytes() for item in scope.paths.review_effects_root.iterdir()}
        failed = self.add_receipt(task_id, "single")
        self.assertEqual([item["code"] for item in failed["errors"]], ["project_state_unreadable"])
        legacy = encode(document(task_id, receipts=[receipt("legacy")]))
        failed = self.public("review", "result", "add", task_id, raw=legacy)
        self.assertEqual([item["code"] for item in failed["errors"]], ["project_state_unreadable"])
        self.assertEqual(self.count(task_id), 0)
        self.assertEqual(before, {item.name: item.read_bytes() for item in scope.paths.review_effects_root.iterdir()})

    def test_process_interruption_before_and_after_native_receipt_commit(self):
        task_id = self.task()
        self.select(task_id)
        marker = self.marker(task_id)
        token = marker.read_bytes()
        for mode, count in (("interrupt-before", 0), ("interrupt-after", 1)):
            with self.subTest(mode=mode):
                result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", _PAUSE_WRITER,
                    str(self.helper.parent), mode, *receipt_args(task_id, mode), "--json"], cwd=self.root,
                    env=preparation_fixture.PreparationFixture.review_environment(), capture_output=True, timeout=30)
                self.assertEqual(result.returncode, 79, (result.stdout, result.stderr))
                self.assertEqual(self.count(task_id), count)
                updated = marker.read_bytes()
                self.assertNotEqual(updated, token)
                token = updated
        with self.holder(task_id):
            self.assertEqual(self.count(task_id), 1)

    def test_old_finding_resolution_marks_its_receipt_generation(self):
        task_id = self.task()
        self.select(task_id)
        stored = self.add_receipt(task_id, "older")
        self.assertTrue(stored["ok"], stored)
        receipt_id = stored["data"]["receipt"]["review_receipt_id"]
        findings = [self.cli("review", "finding", "add", task_id, "--receipt-id", receipt_id,
            "--severity", "low", "--summary", summary)["finding"]["review_finding_id"]
            for summary in ("First correction", "Second correction")]
        self.cli("review", "target", "set", task_id, "--kind", "diff_fingerprint", "--revision", "sha256:" + "b" * 64)
        old, current = self.marker(task_id), self.marker(task_id, 2)
        before = old.read_bytes(), current.read_bytes()
        scalar = self.cli("review", "finding", "resolve", findings[0], "--resolution", "Confirmed correction")
        self.assertEqual(scalar["finding"]["status"], "resolved")
        after_scalar = old.read_bytes()
        self.assertNotEqual(after_scalar, before[0])
        batch = self.public("review", "finding", "resolve", "--from-stdin", raw=encode({
            "version": 1, "task_id": task_id,
            "resolutions": [{"finding_ids": [findings[1]], "resolution": "Second confirmed correction"}],
        }))
        self.assertTrue(batch["ok"], batch)
        self.assertNotEqual(old.read_bytes(), after_scalar)
        self.assertEqual(current.read_bytes(), before[1])
        # A legacy receipt can use generation zero. It is a storage marker key,
        # independent of the positive-generation constraint on Runner offers.
        with task_effect(self.resolution().target, task_id) as effect:
            effect.mark(0)
        self.assertEqual(len(self.marker(task_id, 0).read_bytes()), 32)

    def test_public_reopen_marks_old_generation_and_preserves_uncertain_effects(self):
        task_id = self.task()
        self.select(task_id)
        for reviewer in ("first", "second"):
            self.assertTrue(self.add_receipt(task_id, reviewer)["ok"])
        self.cli("task", "edit", task_id, "--status", "done", "--commit-not-required",
                 "--verification-complete", "--review-complete")
        reopen = ("task", "edit", task_id, "--status", "in_progress", "--reopen-reason", "Continue isolated work")

        def state():
            return self.cli("task", "show", task_id, "--audit", "--read-only")

        before = state()
        self.assertEqual((before["task"]["status"], before["task"]["review_target_generation"]), ("done", 1))
        self.assertEqual(before["completion_history"]["total"], 1)
        marker = self.marker(task_id)
        with self.holder(task_id):
            held_bytes = marker.read_bytes()
            blocked = self.public(*reopen)
            self.assertEqual([error["code"] for error in blocked["errors"]], ["database_busy"])
            self.assertEqual(state(), before)
            self.assertEqual(marker.read_bytes(), held_bytes)
            self.assertFalse(self.marker(task_id, 2).exists())

        broken = b"unavailable prior generation"
        marker.write_bytes(broken)
        blocked = self.public(*reopen)
        self.assertEqual([error["code"] for error in blocked["errors"]], ["project_state_unreadable"])
        self.assertEqual(state(), before)
        self.assertEqual(marker.read_bytes(), broken)
        self.assertFalse(self.marker(task_id, 2).exists())

        marker.write_bytes(held_bytes)
        reopened = self.cli(*reopen)
        self.assertEqual(reopened["task"]["status"], "in_progress")
        self.assertNotEqual(marker.read_bytes(), held_bytes)
        self.assertFalse(self.marker(task_id, 2).exists())
        after = state()
        self.assertEqual((after["task"]["status"], after["task"]["review_target_generation"]), ("in_progress", 2))
        self.assertEqual(after["completion_history"]["cycles"], before["completion_history"]["cycles"])
        self.assertEqual([event["event_type"] for event in after["events"]][:1], ["task_reopened"])
        self.assertTrue(after["task"]["ownership"]["is_owner"])

    def test_public_reopen_marks_legacy_generation_zero(self):
        from task_governance_tool.storage import connect, insert_completion_cycle_locked
        from tests.test_completion_cycle_activation import make_captureless_done

        task_id = self.cli("task", "add", "--title", "Legacy done", "--status", "ready",
                           "--review-tier", "0", "--verification-not-required", "Isolated fixture")["task"]["task_id"]
        target = self.resolution().target
        # Construct the same captureless pre-activation row as the legacy
        # reopen fixture. Restore the trigger before any installed CLI reads it.
        with closing(connect(target.db_path)) as connection, connection:
            name = "trg_tasks_completion_history_coverage_immutable"
            ddl = connection.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
            connection.execute(f"DROP TRIGGER {name}")
            make_captureless_done(connection, project_id=target.project.project_id, task_id=task_id,
                                  completed_at="2026-10-23T00:00:00Z")
            connection.execute("UPDATE tasks SET completion_history_coverage='legacy_unknown' WHERE task_id=?", (task_id,))
            connection.execute(ddl)
            insert_completion_cycle_locked(connection, project_id=target.project.project_id, task_id=task_id,
                                           recorded_at="2026-10-23T00:00:00Z", operation_local=True)

        before = self.cli("task", "show", task_id, "--audit", "--read-only")
        self.assertEqual((before["task"]["status"], before["task"]["review_target_generation"]), ("done", 0))
        marker = self.marker(task_id, 0)
        self.assertFalse(marker.exists())
        result = self.cli("task", "edit", task_id, "--status", "in_progress", "--reopen-reason", "Continue legacy work")
        self.assertEqual(result["task"]["status"], "in_progress")
        self.assertRegex(marker.read_bytes(), rb"^[0-9a-f]{32}$")
        self.assertFalse(self.marker(task_id, 1).exists())
        after = self.cli("task", "show", task_id, "--audit", "--read-only")
        self.assertEqual((after["task"]["status"], after["task"]["review_target_generation"]), ("in_progress", 1))
        history = after["completion_history"]
        self.assertTrue(history["legacy_history_incomplete"])
        self.assertEqual(history["total"], 1)
        self.assertEqual(history["cycles"], before["completion_history"]["cycles"])

    def test_public_edits_mark_only_native_target_retirement(self):
        task_id = self.cli("task", "add", "--title", "Authority fixture", "--status", "in_progress",
            "--verification-not-required", "Isolated fixture", "--review-tier", "1", "--contract-scope", "Original scope",
            "--contract-acceptance", "Original acceptance", "--contract-authority-ref", "roadmap:authority-fixture")["task"]["task_id"]
        self.select(task_id)
        self.assertTrue(self.add_receipt(task_id, "first")["ok"])
        contract = ("task", "edit", task_id, "--contract-scope", "Changed scope", "--contract-acceptance", "Original acceptance",
                    "--contract-authority-ref", "roadmap:authority-fixture", "--contract-change-reason", "Approve isolated change")
        metadata = ("task", "edit", task_id, "--title", "New authority title")

        def show():
            return self.cli("task", "show", task_id, "--audit", "--read-only")

        before = show()
        marker = self.marker(task_id)
        with self.holder(task_id):
            held_bytes = marker.read_bytes()
            for args in (contract, metadata):
                response = self.public(*args)
                self.assertEqual([error["code"] for error in response["errors"]], ["database_busy"])
            self.assertEqual(show(), before)
            self.assertEqual(marker.read_bytes(), held_bytes)

        broken = b"invalid retirement marker"
        marker.write_bytes(broken)
        for args in (contract, metadata):
            response = self.public(*args)
            self.assertEqual([error["code"] for error in response["errors"]], ["project_state_unreadable"])
            self.assertEqual(show(), before)
            self.assertEqual(marker.read_bytes(), broken)
        replay = self.cli("task", "edit", task_id, "--contract-scope", "Original scope",
                          "--contract-acceptance", "Original acceptance")
        self.assertFalse(replay["contract_write"]["recorded"])
        self.assertEqual(show(), before)
        self.assertEqual(marker.read_bytes(), broken)

        marker.write_bytes(held_bytes)
        self.cli(*metadata)
        edited = show()
        self.assertEqual((edited["task"]["title"], edited["task"]["review_target_generation"], edited["task"]["review_target_value"]),
                         ("New authority title", 2, ""))
        self.assertNotEqual(marker.read_bytes(), held_bytes)
        self.assertFalse(self.marker(task_id, 2).exists())
        self.cli("review", "target", "set", task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT)
        self.assertTrue(self.add_receipt(task_id, "second")["ok"])
        old = self.marker(task_id, 3)
        old_bytes = old.read_bytes()
        command = [sys.executable, "-I", "-S", "-B", "-c", _PAUSE_WRITER,
                   str(self.helper.parent), "retire", *contract, "--json"]
        with subprocess.Popen(command, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=preparation_fixture.PreparationFixture.review_environment()) as writer:
            try:
                self.assertEqual(writer.stderr.readline().strip(), b"paused")
                self.assertNotEqual(old.read_bytes(), old_bytes)
                racing_receipt = self.add_receipt(task_id, "during retirement")
                self.assertEqual([error["code"] for error in racing_receipt["errors"]], ["database_busy"])
                self.assertEqual(show()["task"]["review_target_generation"], 3)
            finally:
                output, error = writer.communicate(b"continue\n", timeout=25)
            self.assertEqual(writer.returncode, 0, output or error)
            self.assertTrue(json.loads(output)["ok"])
        revised = show()
        self.assertEqual((revised["contract"]["revision"], revised["task"]["review_target_generation"], revised["task"]["review_target_value"]),
                         (2, 4, ""))
        self.assertNotEqual(old.read_bytes(), old_bytes)
        self.assertFalse(self.marker(task_id, 4).exists())
        self.assertEqual(revised["review_evidence"]["counts"]["receipts_current_generation"], 0)
        self.assertEqual(revised["review_evidence"]["counts"]["receipts_total"], 2)

    def managed_wait_fixture(self, task_id, host):
        from datetime import datetime, timezone
        from task_governance_tool.review_wait_basis_repository import read_wait_basis
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
        from task_governance_tool.review_wait_runtime.review_wait_controller import WaitBinding
        from task_governance_tool.storage import connect_initialized_readonly

        scope = self.resolution()
        with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task_id)) as connection:
            raw = read_wait_basis(connection, project_id=scope.target.project.project_id, task_id=task_id)
        binding = WaitBinding(wait_id="request", **{key: raw[key] for key in WaitBinding.__dataclass_fields__ if key != "wait_id"})
        request_path = scope.paths.review_wait_request_store(binding.parent_thread_id, task_id)
        session = ProjectReviewWaitSession(ProjectConfig(self.root, self.root / "server.mjs", self.root, "UTC"),
            managed_host_factory=lambda **_: host,
            clock=lambda: datetime(2026, 12, 7, 1, tzinfo=timezone.utc))
        self.addCleanup(session.close)
        session.skill = self.install.skill_root
        session._policy_enabled = lambda: True
        session._bind_answers = lambda *args, **kwargs: None
        session._answer_tracking = lambda *_args: {}
        return scope, binding, request_path, session

    def test_managed_wait_intent_and_unknown_result_share_the_short_task_fence(self):
        from task_governance_tool.review_wait_runtime.managed_wait import _ManagedRequestWriter
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError

        task_id = self.task()
        self.select(task_id)
        other_task = self.task(caller=1)
        parent_turn, reviewer, reviewer_turn = str(uuid4()), str(uuid4()), str(uuid4())
        host = mock.Mock(read_child=lambda _: ChildTurn(reviewer, reviewer_turn, "inProgress", "active"))
        scope, binding, request_path, session = self.managed_wait_fixture(task_id, host)
        host.read_parent = lambda: ChildTurn(binding.parent_thread_id, parent_turn, "inProgress", "active")
        metadata = {"threadId": binding.parent_thread_id, "turnId": parent_turn}
        args = {"task_id": task_id, "reviewer_ids": [reviewer]}
        marker = self.marker(task_id)
        real_reads = []
        paused = ("task", "edit", task_id, "--status", "paused", "--pause-reason", "Isolated pause")

        def create(_rule):
            request = RequestRepository(request_path)
            real_reads.append(request.read()[1].phase)
            self.assertFalse(task_effect_is_held())
            with self.assertRaisesRegex(RepositoryError, "writer_busy"), request.serial():
                self.fail("another request writer acquired the same permit")
            # A separate process can acquire this Task while Host is in progress.
            with self.holder(task_id):
                real_reads.append(marker.read_bytes())
            self.cli(*paused)
            self.cli("task", "edit", other_task, "--priority", "high", caller=1)
            raise RuntimeError("fixture reports no known timer creation outcome")

        host.create_heartbeat.side_effect = create
        self.assertFalse(request_path.exists())
        self.assertTrue(session.handle("inspect", {"task_id": task_id}, metadata)["ok"])
        self.assertFalse(request_path.exists())
        self.cli(*paused)
        pause_first = session.handle("wait", args, metadata)
        self.assertFalse(pause_first["ok"], pause_first)
        host.create_heartbeat.assert_not_called()
        self.assertFalse(request_path.exists())
        self.cli("task", "edit", task_id, "--status", "in_progress")
        with self.holder(task_id):
            before = marker.read_bytes()
            refused = session.handle("wait", args, metadata)
            self.assertFalse(refused["ok"], refused)
            host.create_heartbeat.assert_not_called()
            self.assertEqual(marker.read_bytes(), before)
            if request_path.exists():
                self.assertEqual(RequestRepository(request_path).read(), (0, None))
        original = marker.read_bytes()
        real_binding = _ManagedRequestWriter._current_binding
        rejected_states = []

        def pause_before_intent(writer):
            current = real_binding(writer)
            self.assertTrue(task_effect_is_held())
            rejected = self.public(*paused)
            rejected_states.extend(error["code"] for error in rejected["errors"])
            self.assertEqual(self.cli("task", "show", task_id)["task"]["status"], "in_progress")
            self.assertEqual(self.cli("task", "show", other_task, "--read-only", caller=1)["task"]["status"], "in_progress")
            return current

        with mock.patch.object(_ManagedRequestWriter, "_current_binding", pause_before_intent):
            result = session.handle("wait", args, metadata)
        self.assertEqual(rejected_states, ["database_busy"])
        self.assertEqual(result["error"], "heartbeat_create_unknown", result)
        self.assertEqual(real_reads[0], "creating")
        self.assertEqual(len(real_reads), 2)
        self.assertEqual(self.cli("task", "show", task_id)["task"]["status"], "paused")
        self.assertEqual(self.cli("task", "show", other_task, caller=1)["task"]["priority"], "high")
        self.assertNotEqual(marker.read_bytes(), real_reads[1])
        self.assertNotEqual(marker.read_bytes(), original)
        request = RequestRepository(request_path)
        count, saved = request.read()
        self.assertEqual((count, saved.phase, saved.automation_id), (1, "unknown", None))
        marked = marker.read_bytes()
        self.assertFalse(session.handle("wait", args, metadata)["ok"])
        self.assertEqual(request.read(), (count, saved))
        self.assertEqual(marker.read_bytes(), marked)
        host.create_heartbeat.assert_called_once()

    def test_stopping_precontroller_wait_marks_history_without_inventing_a_generation(self):
        from types import SimpleNamespace
        from task_governance_tool.review_wait_runtime.managed_wait import basis_digest
        from task_governance_tool.review_wait_runtime.request_repository import RequestRecord, RequestRepository

        task_id = self.task()
        self.select(task_id)
        host = mock.Mock(view_heartbeat=lambda **_: SimpleNamespace(status="PAUSED", rule="fixture"))
        scope, binding, request_path, session = self.managed_wait_fixture(task_id, host)
        scope.paths.review_wait_root.mkdir(exist_ok=True)
        request = RequestRepository(request_path)
        parent_turn = str(uuid4())
        metadata = {"threadId": binding.parent_thread_id, "turnId": parent_turn}
        with request.serial(create=True) as lease:
            request.append(lease, RequestRecord(basis_digest(binding), parent_turn, ((str(uuid4()), str(uuid4())),)))
            request.advance(lease, "created", automation_id="created-before-controller")
        self.cli("task", "edit", task_id, "--title", "Change after timer intent")
        old = self.marker(task_id)
        token = old.read_bytes()
        prefix = scope.paths.review_effect_task_prefix(scope.target.project.project_id, task_id)
        history_marker = prefix.with_suffix(".history.dirty")

        def delete(*_args, **_kwargs):
            self.assertFalse(task_effect_is_held())
            self.assertEqual(request.read()[1].phase, "closing")
            self.assertRegex(history_marker.read_bytes(), rb"^[0-9a-f]{32}$")

        host.delete_heartbeat.side_effect = delete
        result = session.handle("stop", {"task_id": task_id}, metadata)
        self.assertEqual((result["ok"], result["status"]), (True, "stopped"), result)
        self.assertEqual(request.read()[1].phase, "closed")
        self.assertEqual(old.read_bytes(), token)
        self.assertFalse(self.marker(task_id, 2).exists())
        host.delete_heartbeat.assert_called_once()

    def test_managed_wait_saves_known_timer_once_after_physical_fence_contention(self):
        from types import SimpleNamespace
        from task_governance_tool import review_effect_scope as effects
        from task_governance_tool.review_wait_runtime.managed_host import ManagedHost
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

        task_id = self.task()
        self.select(task_id)
        parent_turn, reviewer, reviewer_turn = str(uuid4()), str(uuid4()), str(uuid4())
        host = mock.Mock(read_child=lambda _: ChildTurn(reviewer, reviewer_turn, "inProgress", "active"))
        scope, binding, request_path, session = self.managed_wait_fixture(task_id, host)
        host.task_id, host.parent_thread_id = task_id, binding.parent_thread_id
        host.read_parent = lambda: ChildTurn(binding.parent_thread_id, parent_turn, "inProgress", "active")
        host.create_heartbeat = lambda rule: ManagedHost.create_heartbeat(host, rule)
        automation = "known-fixture-timer"
        metadata = {"threadId": binding.parent_thread_id, "turnId": parent_turn}
        arguments = {"task_id": task_id, "reviewer_ids": [reviewer]}
        session._ensure_root(scope.paths)
        request = RequestRepository(request_path)
        self.assertFalse(request_path.exists())
        held, busy = threading.Event(), threading.Event()
        errors, observed_waits, saved_results = [], [], []

        def hold():
            try:
                with self.holder(task_id):
                    held.set()
                    if not busy.wait(10):
                        raise AssertionError("result writer never reached the physical fence")
            except Exception as error:
                errors.append(error)
                held.set()

        child = threading.Thread(target=hold)
        actual_effect, sleep = effects.task_effect, effects.sleep

        @contextmanager
        def observe_busy(target, selected_task):
            try:
                with actual_effect(target, selected_task) as effect:
                    yield effect
            except effects.TaskEffectBusy:
                busy.set()
                raise

        def observe_wait(seconds):
            observed_waits.append(task_effect_is_held())
            sleep(seconds)

        def create(method, payload):
            self.assertEqual((method, payload["mode"], payload["status"]), ("automation_update", "create", "PAUSED"))
            self.assertFalse(task_effect_is_held())
            self.assertEqual(request.read()[1].phase, "creating")
            child.start()
            self.assertTrue(held.wait(10))
            return "card", json.dumps({"automationId": automation, "mode": "create", "status": "PAUSED"})

        def verify(_rule, *, recovery=False):
            if not recovery:
                saved_results.append(request.read())
                raise RuntimeError("fixture defers preparation after storing the known ID")

        def delete(*_args, **_kwargs):
            self.assertFalse(task_effect_is_held())
            self.assertEqual(request.read()[1].phase, "closing")

        host._call.side_effect = create
        host.verify_created.side_effect = verify
        host.view_heartbeat.side_effect = [RuntimeError("initial cleanup unavailable"),
                                           SimpleNamespace(status="PAUSED", rule="fixture")]
        host.delete_heartbeat.side_effect = delete
        with mock.patch.object(effects, "task_effect", observe_busy), mock.patch.object(effects, "sleep", observe_wait):
            result = session.handle("wait", arguments, metadata)
        if child.ident is not None:
            child.join(10)
        self.assertTrue(busy.is_set())
        self.assertFalse(child.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(observed_waits)
        self.assertFalse(any(observed_waits))
        self.assertFalse(result["ok"], result)
        (sequence, saved), = saved_results
        self.assertEqual((sequence, saved.phase, saved.automation_id), (1, "created", automation))
        self.assertEqual((request.read()[0], request.read()[1].automation_id), (1, automation))
        stopped = session.handle("stop", {"task_id": task_id}, metadata)
        self.assertEqual((stopped["ok"], stopped.get("status")), (True, "stopped"), stopped)
        self.assertEqual((request.read()[0], request.read()[1].phase), (1, "closed"))
        host._call.assert_called_once()
        host.delete_heartbeat.assert_called_once()

    def test_managed_wait_does_not_replay_known_result_after_uncertain_local_write(self):
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError

        task_id = self.task()
        self.select(task_id)
        parent_turn, reviewer, reviewer_turn = str(uuid4()), str(uuid4()), str(uuid4())
        host = mock.Mock(read_child=lambda _: ChildTurn(reviewer, reviewer_turn, "inProgress", "active"),
                         create_heartbeat=mock.Mock(return_value="unconfirmed-write-timer"))
        _, binding, request_path, session = self.managed_wait_fixture(task_id, host)
        host.read_parent = lambda: ChildTurn(binding.parent_thread_id, parent_turn, "inProgress", "active")
        metadata = {"threadId": binding.parent_thread_id, "turnId": parent_turn}
        args = {"task_id": task_id, "reviewer_ids": [reviewer]}
        advance = RequestRepository.advance
        saved = []

        def lose_write_response(repository, lease, phase, **details):
            result = advance(repository, lease, phase, **details)
            if phase == "created":
                saved.append(result)
                raise RepositoryError("state_unreadable")
            return result

        with mock.patch.object(RequestRepository, "advance", lose_write_response):
            result = session.handle("wait", args, metadata)
            self.assertFalse(result["ok"], result)
            self.assertFalse(session.handle("wait", args, metadata)["ok"])
        record, = saved
        self.assertEqual(RequestRepository(request_path).read(), (1, record))
        self.assertEqual((record.phase, record.automation_id), ("created", "unconfirmed-write-timer"))
        host.create_heartbeat.assert_called_once()
        host.verify_created.assert_not_called()

    def test_canonical_direct_writers_mark_the_original_controller_generation(self):
        from datetime import timedelta
        from task_governance_tool.review_wait_runtime.continuation_cleanup_repository import observe_closed_occurrence
        from task_governance_tool.review_wait_runtime.managed_wait import basis_digest
        from task_governance_tool.review_wait_runtime.request_repository import RequestRecord
        from task_governance_tool.review_wait_runtime.review_wait_controller import Reservation, ReviewWaitController, Reviewer
        from task_governance_tool.review_wait_runtime.review_wait_direct import binding_digest
        from task_governance_tool.review_wait_runtime.review_wait_direct_repository import DirectRecord, instant
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError, ReviewWaitRepository

        task_id, other = self.task(), self.task(caller=1)
        self.select(task_id)
        host = mock.Mock()
        scope, binding, _, session = self.managed_wait_fixture(task_id, host)
        session._ensure_root(scope.paths)
        timer, turn, probe_id, worker_id = "older-direct-timer", str(uuid4()), str(uuid4()), str(uuid4())
        reviewer = Reviewer(str(uuid4()), str(uuid4()))
        controller = ReviewWaitController(replace(binding, wait_id=timer), (reviewer,),
            Reservation(timer, binding.parent_thread_id, "FREQ=DAILY;BYHOUR=1;BYMINUTE=10;BYSECOND=0;COUNT=1",
                        "UTC", "PAUSED", "a" * 64))
        path = scope.paths.review_wait_store(timer)
        ReviewWaitRepository.create(path, controller)
        old_session = session._session(path, task_id, timer, managed=True)
        old_session._load()
        probe = old_session._direct()
        journal = probe.repository
        before_files = {path.name for path in scope.paths.review_wait_root.iterdir()}
        self.assertFalse(journal.exists())
        self.assertEqual(probe._summary(), {"ok": True, "state": None, "worker_alive": False})
        self.assertEqual({path.name for path in scope.paths.review_wait_root.iterdir()}, before_files)
        now = session.clock()
        record = DirectRecord(probe_id, binding_digest(controller), turn, "waiting", instant(now),
            instant(now + timedelta(minutes=20)), version=2, timer_phase="arming", timer_rule=controller.reservation.rule,
            timer_updated_at=1, timer_due_at=instant(now + timedelta(minutes=10)), worker_id=worker_id)
        old_marker, fresh_marker = self.marker(task_id), self.marker(task_id, 2)
        original = old_marker.read_bytes()
        old_marker.write_bytes(b"invalid marker")
        with self.assertRaisesRegex(RepositoryError, "state_unreadable"):
            journal.create_record(record)
        self.assertEqual({path.name for path in scope.paths.review_wait_root.iterdir()}, before_files)
        old_marker.write_bytes(original)
        journal.create_record(record)
        self.assertNotEqual(old_marker.read_bytes(), original)
        journal.update(probe_id, timer_phase="active", timer_updated_at=2)
        self.cli("review", "target", "set", task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT)
        new_target_mark = fresh_marker.read_bytes()

        worker = threading.Thread(target=lambda: None)
        worker.start()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        joins, actual_join = [], worker.join

        def join(timeout):
            joins.append(task_effect_is_held())
            actual_join(timeout)

        worker.join = join
        probe._worker, probe._owned_probe_id, probe._owned_worker_id = worker, probe_id, worker_id
        with self.holder(task_id):
            busy_mark = old_marker.read_bytes()
            with self.assertRaisesRegex(RepositoryError, "writer_busy"):
                journal.update(probe_id, timer_phase="deleting")
            probe._confirm_termination(worker, record, 0)
            self.assertEqual(probe._worker_stop_persistence, "failed")
            self.assertIsNone(journal.read().worker_stopped_at)
            self.assertEqual(old_marker.read_bytes(), busy_mark)
            self.cli("task", "edit", other, "--priority", "high", caller=1)

        old_marker.write_bytes(b"invalid marker")
        retained = journal.path.read_bytes()
        with self.assertRaisesRegex(RepositoryError, "state_unreadable"):
            journal.update(probe_id, timer_phase="deleting")
        probe._confirm_termination(worker, record, 0)
        self.assertEqual(probe._worker_stop_persistence, "failed")
        self.assertEqual((journal.path.read_bytes(), old_marker.read_bytes()), (retained, b"invalid marker"))
        old_marker.write_bytes(busy_mark)
        journal.update(probe_id, timer_phase="deleting")
        from task_governance_tool import review_effect_scope as effects
        from time import sleep

        release = threading.Event()
        admissions = []

        def wait_for_reader(seconds):
            if not admissions:
                admissions.append(task_effect_is_held())
                with task_effect(scope.target, task_id):
                    release.set()
            sleep(seconds)

        command = [sys.executable, "-I", "-S", "-B", "-c", _HOLD_DIRECT_READ,
                   str(self.helper.parent), str(journal.path)]
        host_delete = mock.Mock()
        with subprocess.Popen(command, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as holder:
            self.assertEqual(holder.stdout.readline().strip(), b"held")

            def release_after_busy():
                if release.wait(5):
                    sleep(0.15)
                holder.stdin.write(b"release\n")
                holder.stdin.flush()

            releaser = threading.Thread(target=release_after_busy)
            releaser.start()
            try:
                # Deliver one success to the same writer used after Direct Host deletion.
                host_delete()
                with mock.patch.object(effects, "sleep", wait_for_reader):
                    self.assertEqual(journal.update(probe_id, timer_phase="deleted").timer_phase, "deleted")
            finally:
                release.set()
                releaser.join(10)
                self.assertFalse(releaser.is_alive())
                _, error = holder.communicate(timeout=10)
                self.assertEqual(holder.returncode, 0, error.decode(errors="replace"))
        self.assertEqual(admissions, [False])
        host_delete.assert_called_once()
        journal.update(probe_id, status="dispatching")
        advance = journal._connection
        entered = []

        @contextmanager
        def lose_record_ack(**options):
            with advance(**options) as connection:
                yield connection
            if options.get("write"):
                entered.append(True)
                raise RepositoryError("writer_busy")  # An error after commit is outside admission.

        with mock.patch.object(journal, "_connection", lose_record_ack):
            with self.assertRaisesRegex(RepositoryError, "writer_busy"):
                journal.update(probe_id, status="accepted")
        self.assertEqual(entered, [True])
        self.assertEqual(journal.read().status, "accepted")
        request = RequestRecord(basis_digest(controller.binding), turn, ((reviewer.reviewer_id, reviewer.turn_id),),
                               automation_id=timer, phase="started")
        placement = (binding.project_id, binding.project_path_hash, binding.project_binding_generation)
        observe = lambda: observe_closed_occurrence(scope.paths, binding.parent_thread_id, task_id, request,
                                                   expected_placement=placement)
        self.assertEqual(observe().state, "unknown")
        before_confirm = old_marker.read_bytes()
        probe._confirm_termination(worker, record, 0)
        self.assertEqual(probe._worker_stop_persistence, "confirmed")
        self.assertEqual(observe().worker_stop_identity, journal.read().worker_stop_identity)
        self.assertEqual(observe().state, "settled")
        self.assertNotEqual(old_marker.read_bytes(), before_confirm)
        self.assertEqual(fresh_marker.read_bytes(), new_target_mark)
        self.assertEqual(joins, [False, False, False])

    def test_packet_git_observation_allows_the_task_writer_and_rechecks_publication(self):
        from task_governance_tool.review_preparation_repository import PreparationRepository

        cases = (("normal", None), ("packet", "review_packet_stale"),
                 ("locator", "review_continuation_basis_changed"))
        for caller, (mode, reason) in enumerate(cases):
            with self.subTest(mode=mode):
                task_id = self.task(caller=caller)
                directory = f"reviews/fresh-{mode}"
                command = [sys.executable, "-I", "-S", "-B", "-c", _PACKET_WRITER_DURING_IGNORE,
                    str(self.helper.parent), mode, directory, task_id, "prepare", "--repo", str(self.root),
                    "--directory", directory, "target", task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT]
                completed = subprocess.run(command, cwd=self.root, capture_output=True, timeout=90,
                                           env=preparation_fixture.PreparationFixture.review_environment(caller))
                self.assertEqual(completed.returncode, 0, completed.stderr.decode(errors="replace"))
                observed = json.loads(completed.stdout)
                trace, = observed["trace"]
                self.assertFalse(trace["held"])
                self.assertTrue(trace["same"]["ok"], trace["same"])
                self.assertEqual(trace["packet_present"], mode == "locator")
                report = observed["report"]
                self.assertEqual(report["operation_status"], "succeeded")
                parent = self.cli("task", "show", task_id, caller=caller)["task"]["ownership"]["owner_session_id"]
                journal_path = self.resolution().paths.review_preparation_store(parent, task_id, 1)
                packet = self.root / directory / "packet.json"
                if reason is None:
                    self.assertEqual((observed["code"], report["handoff"]["status"]), (0, "ready"))
                    self.assertTrue(packet.is_file())
                    self.assertEqual(PreparationRepository(journal_path).read_current().preparation_id,
                                     report["handoff"]["preparation"]["preparation_id"])
                else:
                    self.assertEqual([error["code"] for error in report["errors"]], [reason])
                    self.assertEqual(packet.exists(), mode == "locator")
                    self.assertFalse(journal_path.exists())
                    self.assertEqual(self.cli("task", "show", task_id, caller=caller)["task"]["review_target_generation"], 2)

    def test_notice_reads_parent_under_dispatch_permit_before_taking_task_fence(self):
        from task_governance_tool import delegated_verification as service
        from task_governance_tool.delegated_verification_repository import DelegationRepository, Offer
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.verification_runner_service import DelegatedRunnerBasis

        task_id = self.task()
        scope = self.resolution()
        scope.paths.review_wait_root.mkdir(exist_ok=True)
        digest = "sha256:" + "a" * 64
        basis = DelegatedRunnerBasis(scope.target.project.project_id, task_id, "tg_execution_" + "4" * 16,
                                     1, 1, 1, digest, "a" * 40, digest, digest, digest, digest)
        worker = service.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(worker.close)
        serial = service.ParentDispatchRepository.serial
        for competing in (True, False):
            with self.subTest(competing=competing):
                parent_id, turn_id = str(uuid4()), str(uuid4())
                parent = ChildTurn(parent_id, turn_id, "completed", "idle")
                offer = Offer(basis, parent_id, "a" * 64, 1, "reviews/g1", 2, "refs/heads/work",
                              "tg_verification_runner_attempt_" + "7" * 16, str(uuid4()))
                journal = DelegationRepository(scope.paths.delegated_verification_store(parent_id, task_id, 1),
                                               effect_target=scope.target)
                journal.create_offer(offer)
                state = journal.advance(journal.read(), "claim", turn_id)
                state = journal.advance(state, "accepted", digest)
                state = journal.advance(state, "failed", "verification_failed")
                permit_held = False
                events = []

                @contextmanager
                def acquire(repository):
                    nonlocal parent, permit_held
                    if competing:
                        # A different operation starts the new turn during
                        # its own permit, before this worker enters it.
                        with serial(repository):
                            parent = replace(parent, turn_id=str(uuid4()), status="inProgress", thread_status="active")
                    with serial(repository):
                        permit_held = True
                        try:
                            yield
                        finally:
                            permit_held = False

                def read_parent():
                    events.append(("read", permit_held, task_effect_is_held()))
                    return parent

                def send(notification_id):
                    self.assertEqual(notification_id, offer.notification_id)
                    events.append(("send", permit_held, task_effect_is_held()))
                    return "accepted"

                advance = journal.advance

                def record(*values):
                    events.append((values[1], permit_held, task_effect_is_held()))
                    return advance(*values)

                host = mock.Mock(read_parent=read_parent, send_direct_probe=send)
                with (mock.patch.object(service.ParentDispatchRepository, "serial", acquire),
                      mock.patch.object(journal, "advance", record),
                      closing(worker._dispatch_notice(scope.paths, journal, host, state, lambda: True,
                                                     None, 0.01, None)) as result):
                    if competing:
                        self.assertEqual(next(result), 0.01)
                        self.assertEqual(journal.read(), state)
                        self.assertEqual(events, [("read", False, False), ("read", True, False)])
                    else:
                        with self.assertRaises(StopIteration) as settled:
                            next(result)
                        dispatching, delivery = settled.exception.value
                        self.assertEqual((dispatching.fence, delivery), (turn_id, "accepted"))
                        self.assertEqual(journal.read(), dispatching)
                        self.assertEqual(events, [("read", False, False), ("read", True, False),
                                                  ("dispatch", True, True), ("send", True, False)])
                    self.assertFalse(permit_held)

    def test_notice_refresh_allows_the_public_writer_and_refuses_stale_evidence(self):
        from task_governance_tool import review_handoff_scope, review_handoff_transport as transport
        from task_governance_tool.session_identity import CallerIdentity

        scope = self.resolution()
        ignore = self.root / ".gitignore"
        original_rules = ignore.read_bytes()
        packet = self.root / "reviews/g1/packet.json"
        packet.parent.mkdir(parents=True)
        packet.write_bytes(b'{"fixture":1}')
        native_ignored = transport._read_ignored_names
        run = subprocess.run
        run(["git", "add", "--", ".gitignore"], cwd=self.root, capture_output=True, check=True)
        fixtures = (("regular", "unchanged"), ("split", "unchanged"), ("split", "receipt"),
                    ("split", "ignore"), ("split", "original"))
        for caller, (layout, mode) in enumerate(fixtures):
            with self.subTest(layout=layout, mode=mode):
                if layout == "split" and mode == "unchanged":
                    run(["git", "update-index", "--split-index"], cwd=self.root, capture_output=True, check=True)
                    shared = run(["git", "rev-parse", "--shared-index-path"], cwd=self.root,
                                 capture_output=True, check=True).stdout.strip()
                    self.assertTrue(shared, "The notification fixture needs a real split index")
                worker, journal, state, host = self._delegated_notice_fixture(scope, caller, issued=True)
                offer = state.offer
                task_id, parent_id = offer.basis.task_id, offer.parent_id
                report = dict(unavailable=[], stages={}, commit_id=None, task_status="in_progress")
                seen = []
                state_authority = worker._observe_notice_authority
                notice_git = []
                observing_state = False

                def git_calls(args, *options, **kwargs):
                    if "check-ignore" in args or "--shared-index-path" in args:
                        self.assertFalse(task_effect_is_held(), args)
                    if observing_state:
                        notice_git.append(args)
                    return run(args, *options, **kwargs)

                def report_ignore(repo, names):
                    allowed = native_ignored(repo, names)
                    if not seen:
                        self.assertEqual(len(allowed), 3)
                        seen.append(mode)
                        if mode == "receipt":
                            self.assertTrue(self.add_receipt(task_id, "during-notice-git", caller=caller)["ok"])
                        elif mode == "ignore":
                            ignore.write_bytes(original_rules.replace(b"/reviews/", b"/other/"))
                    return allowed

                def refresh():
                    worker._published_preparation(self.root, offer, CallerIdentity(parent_id),
                                                 require_unused=False, for_delivery=True)
                    self.assertEqual(transport.read_bounded(packet, transport.PACKET_LIMIT), b'{"fixture":1}')
                    return report

                def observe_authority(*args):
                    nonlocal observing_state
                    observing_state = True
                    try:
                        proof = state_authority(*args)
                    finally:
                        observing_state = False
                    if mode == "original":
                        packet.write_bytes(b'{"fixture":2}')
                    return proof

                with (mock.patch.object(review_handoff_scope, "__file__", str(self.install.skill_root /
                            "scripts/task_governance_tool/review_handoff_scope.py")),
                      mock.patch.object(worker, "_notice_policy_enabled", return_value=True),
                      mock.patch.object(worker, "_observe_notice_authority", side_effect=observe_authority),
                      mock.patch.object(worker._closed, "wait", return_value=True),
                      mock.patch.object(transport, "_read_ignored_names", side_effect=report_ignore),
                      mock.patch.object(subprocess, "run", side_effect=git_calls)):
                    worker._notify_finalization(self.root, scope, journal, host, state, report, admitted=lambda: True,
                        refresh=refresh, confirm_basis=lambda _status: self._admitted_notice_fixture(), on_receipt=lambda _: None)
                self.assertEqual(seen, [mode])
                if mode != "ignore":
                    self.assertTrue(any("--no-index" in args for args in notice_git))
                self.assertFalse(any("--shared-index-path" in args for args in notice_git))
                if mode == "unchanged":
                    host.send_direct_probe.assert_called_once_with(offer.notification_id)
                    sent = journal.read()
                    self.assertEqual((sent.phase, sent.fence), ("received", state.parent_turn))
                else:
                    host.prepare_finalization.assert_not_called()
                    host.send_direct_probe.assert_not_called()
                    self.assertEqual(journal.read(), state)
                    ignore.write_bytes(original_rules)
                    packet.write_bytes(b'{"fixture":1}')

    def test_fixed_failure_notice_uses_state_permission_without_an_index(self):
        from task_governance_tool import review_handoff_scope

        scope = self.resolution()
        ignore = self.root / ".gitignore"
        original_rules = ignore.read_bytes()
        index = self.root / ".git/index"
        run = subprocess.run
        run(["git", "add", "--", ".gitignore"], cwd=self.root, capture_output=True, check=True)
        original_index = index.read_bytes()
        unreadable_index = b"not a Git index"
        ignore_state = ["git", "check-ignore", "--quiet", "--no-index", "--", ".taskgov/"]

        for caller, withdraw in enumerate((False, True)):
            with self.subTest(withdraw=withdraw):
                worker, journal, state, host = self._delegated_notice_fixture(scope, caller, issued=False)
                self.assertIsNone(state.preparation_id)
                index.write_bytes(unreadable_index)
                try:
                    self.assertEqual(run(ignore_state, cwd=self.root, capture_output=True).returncode, 0)
                    self.assertNotEqual(run(["git", "rev-parse", "--shared-index-path"], cwd=self.root,
                                            capture_output=True).returncode, 0)
                    authority = worker._observe_notice_authority
                    authorities = []

                    def observe_authority():
                        self.assertFalse(task_effect_is_held())
                        proof = authority(self.root, scope, state.offer)
                        self.assertIsNotNone(proof)
                        authorities.append(proof)
                        if withdraw:
                            ignore.write_bytes(original_rules.replace(b"/.taskgov/", b"/state-other/"))
                            self.assertEqual(run(ignore_state, cwd=self.root, capture_output=True).returncode, 1)
                        return proof

                    with (mock.patch.object(review_handoff_scope, "__file__", str(self.install.skill_root /
                                "scripts/task_governance_tool/review_handoff_scope.py")),
                          mock.patch.object(worker, "_notice_policy_enabled", return_value=True),
                          mock.patch.object(worker._closed, "wait", return_value=True)):
                        worker._notify(scope.paths, journal, host, state,
                            admitted=lambda: worker._delivery_enabled(self.root, state.offer),
                            observe_admission=observe_authority)
                    self.assertEqual(len(authorities), 1)
                    self.assertEqual(index.read_bytes(), unreadable_index)
                    self.assertFalse((self.root / state.offer.directory).exists())
                    if withdraw:
                        host.send_direct_probe.assert_not_called()
                        self.assertEqual(journal.read(), state)
                    else:
                        host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
                        sent = journal.read()
                        self.assertEqual((sent.phase, sent.fence), ("received", state.parent_turn))
                finally:
                    index.write_bytes(original_index)
                    ignore.write_bytes(original_rules)

    def test_reftable_branch_revocation_stops_normal_path_and_fixed_notice_permissions(self):
        from task_governance_tool import review_handoff_scope, review_handoff_transport as transport

        run = subprocess.run

        def git(*args, check=True):
            return run(["git", *args], cwd=self.root, capture_output=True, check=check)

        help_result = git("refs", "migrate", "-h", check=False)
        if b"--ref-format" not in help_result.stdout + help_result.stderr:
            self.skipTest("This Git lacks native reftable migration")
        scope = self.resolution()
        worker, journal, state, host = self._delegated_notice_fixture(scope, 0, issued=False)
        task_id = state.offer.basis.task_id
        marker = self.marker(task_id)
        before_marker = marker.read_bytes()
        git("symbolic-ref", "HEAD", "refs/heads/allow-notice")
        git("add", "--", ".gitignore")
        git("-c", "user.name=Notice Fixture", "-c", "user.email=notice@example.invalid", "commit", "-qm", "Notice fixture")
        git("branch", "refuse-notice")
        git("refs", "migrate", "--ref-format=reftable", "--no-reflog")
        ignore = self.root / ".gitignore"
        ignore.write_bytes(b"".join(line for line in ignore.read_bytes().splitlines(keepends=True)
                                    if line.rstrip(b"\r\n") not in {b"/reviews/", b"/.taskgov/"}))
        (self.root / ".git/branch-ignore").write_bytes(b"/reviews/\n/.taskgov/\n")
        (self.root / ".git/branch-config").write_text("[core]\n\texcludesFile = .git/branch-ignore\n", encoding="utf-8")
        git("config", "--local", "--add", "includeIf.onbranch:allow-notice.path", "branch-config")
        path = "reviews/probe.json"
        checked = transport.ignore_inputs(self.root, (path,))
        self.assertEqual(git("check-ignore", "--quiet", "--", path).returncode, 0)
        checked = transport.confirm_ignore_observation(checked)
        revision = transport.observe_ignored_paths(self.root, (path,), revision_bound=True)
        self.assertEqual(git("check-ignore", "--quiet", "--no-index", "--", ".taskgov/").returncode, 0)
        observed = []

        def revoke():
            self.assertFalse(task_effect_is_held())
            proof = worker._observe_notice_authority(self.root, scope, state.offer)
            self.assertIsNotNone(proof)
            git("symbolic-ref", "HEAD", "refs/heads/refuse-notice")
            self.assertEqual(git("check-ignore", "--quiet", "--", path, check=False).returncode, 1)
            self.assertEqual(git("check-ignore", "--quiet", "--no-index", "--", ".taskgov/", check=False).returncode, 1)
            with self.assertRaises(transport.HandoffCheckoutStorageChanged):
                transport.require_current_ignore(checked)
            with self.assertRaises(transport.HandoffIgnoreUnavailable):
                revision.require(self.root, (path,))
            observed.append(proof)
            return proof

        def stop(_delay):
            self.assertFalse(task_effect_is_held())
            return True

        with (mock.patch.object(review_handoff_scope, "__file__", str(self.install.skill_root /
                    "scripts/task_governance_tool/review_handoff_scope.py")),
              mock.patch.object(worker, "_notice_policy_enabled", return_value=True),
              mock.patch.object(worker._closed, "wait", side_effect=stop)):
            worker._notify(scope.paths, journal, host, state, admitted=lambda: worker._delivery_enabled(self.root, state.offer),
                           observe_admission=revoke)
        self.assertEqual(len(observed), 1)
        self.assertEqual(journal.read(), state)
        self.assertEqual(marker.read_bytes(), before_marker)
        host.send_direct_probe.assert_not_called()

    def test_packet_reobserves_reftable_before_the_next_unwritten_step(self):
        def git(*args, check=True):
            return subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=check)

        help_result = git("refs", "migrate", "-h", check=False)
        if b"--ref-format" not in help_result.stdout + help_result.stderr:
            self.skipTest("This Git lacks native reftable migration")
        git("symbolic-ref", "HEAD", "refs/heads/allow-packet")
        git("add", "--", ".gitignore")
        git("-c", "user.name=Packet Fixture", "-c", "user.email=packet@example.invalid", "commit", "-qm", "Packet fixture")
        git("branch", "refuse-packet")
        git("refs", "migrate", "--ref-format=reftable", "--no-reflog")
        ignore = self.root / ".gitignore"
        ignore.write_bytes(b"".join(line for line in ignore.read_bytes().splitlines(keepends=True)
                                    if line.rstrip(b"\r\n") != b"/reviews/"))
        (self.root / ".git/branch-ignore").write_bytes(b"/reviews/\n")
        (self.root / ".git/branch-config").write_text("[core]\n\texcludesFile = .git/branch-ignore\n", encoding="utf-8")
        git("config", "--local", "--add", "includeIf.onbranch:allow-packet.path", "branch-config")

        for caller, mode in enumerate(("advance", "withdraw")):
            with self.subTest(mode=mode):
                task_id = self.task(caller=caller)
                self.cli("task", "edit", task_id, "--status", "review_pending", caller=caller)
                directory = f"reviews/{mode}"
                process = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", _PACKET_CHECKOUT_CHANGE,
                    str(self.helper.parent), directory, mode, task_id, FINGERPRINT],
                    cwd=self.root, capture_output=True, timeout=90, check=True,
                    env=preparation_fixture.PreparationFixture.review_environment(caller))
                observed = json.loads(process.stdout)
                self.assertTrue(observed["git"], observed)
                self.assertTrue(all(row["git"] == 0 and not row["held"] for row in observed["git"]), observed)
                self.assertEqual(observed["source_calls"], [0], observed)
                self.assertEqual(observed["result"]["operation_status"], "succeeded", observed)
                self.assertEqual(self.cli("task", "show", task_id, caller=caller)["task"]["review_target_generation"], 1)
                if mode == "advance":
                    self.assertEqual((observed["code"], observed["effects"]), (0, ["mkdir", "packet"]), observed)
                    self.assertEqual(len(observed["git"]), 2)
                    self.assertTrue((self.root / directory / "packet.json").is_file())
                    handoff = observed["result"]["handoff"]
                    self.assertTrue(handoff["preparation"]["preparation_id"])
                else:
                    result = observed["result"]
                    self.assertEqual((observed["code"], result["ok"], result["handoff"]["status"], observed["effects"]),
                                     (1, False, "failed", ["mkdir"]), observed)
                    self.assertEqual([error["code"] for error in result["errors"]], ["handoff_ignore_required"], observed)
                    self.assertNotIn("review_requests", result["handoff"])
                    self.assertEqual(git("check-ignore", "--quiet", "--", directory + "/packet.json",
                                         check=False).returncode, 1)
                    self.assertFalse((self.root / directory / "packet.json").exists())

    def test_locator_reobserves_checkout_before_creating_first_pointer(self):
        self._assert_locator_checkout_changes(("unchanged", "prelock", "postlock", "withdraw"))

    def test_locator_reobserves_before_collection_and_after_confirmed_rollback(self):
        self._assert_locator_checkout_changes(("collection", "collection_withdraw", "commit", "commit_withdraw"),
                                               collected=True)

    def _assert_locator_checkout_changes(self, modes, *, collected=False):
        def git(*args, check=True):
            return subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=check)

        help_result = git("refs", "migrate", "-h", check=False)
        if b"--ref-format" not in help_result.stdout + help_result.stderr:
            self.skipTest("This Git lacks native reftable migration")
        git("symbolic-ref", "HEAD", "refs/heads/allow-locator")
        git("add", "--", ".gitignore")
        git("-c", "user.name=Locator Fixture", "-c", "user.email=locator@example.invalid", "commit", "-qm", "Locator fixture")
        git("branch", "refuse-locator")
        git("refs", "migrate", "--ref-format=reftable", "--no-reflog")
        ignore = self.root / ".gitignore"
        ignore.write_bytes(b"".join(line for line in ignore.read_bytes().splitlines(keepends=True)
                                    if line.rstrip(b"\r\n") != b"/reviews/"))
        (self.root / ".git/branch-ignore").write_bytes(b"/reviews/\n")
        (self.root / ".git/branch-config").write_text("[core]\n excludesfile = .git/branch-ignore\n", encoding="utf-8")
        git("config", "--local", "--add", "includeIf.onbranch:allow-locator.path", "branch-config")
        if collected:
            setup = self.install.run("setup", "--review-answer-collection", "on", "--json")
            self.assertEqual(setup.returncode, 0, setup.stdout or setup.stderr)

        for caller, mode in enumerate(modes):
            with self.subTest(mode=mode):
                git("symbolic-ref", "HEAD", "refs/heads/allow-locator")
                task_id = self.task(caller=caller)
                self.cli("task", "edit", task_id, "--status", "review_pending", caller=caller)
                directory = f"reviews/{mode}"
                process = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", _LOCATOR_CHECKOUT_CHANGE,
                    str(self.helper.parent), directory, mode, task_id, FINGERPRINT],
                    cwd=self.root, capture_output=True, timeout=90, check=True,
                    env=preparation_fixture.PreparationFixture.review_environment(caller))
                observed = json.loads(process.stdout)
                self.assertEqual((observed["operation"], observed["source_calls"]), ("succeeded", [0]), observed)
                self.assertTrue(all(item["exit"] == 0 and not item["held"] for item in observed["git"]), observed)
                self.assertEqual(observed["packet_effects"], ["mkdir", "packet"], observed)
                self.assertTrue(observed["locator"]["packet_exact"], observed)
                self.assertEqual(observed["locator"]["originals"], 0)
                self.assertEqual(self.cli("task", "show", task_id, caller=caller)["task"]["review_target_generation"], 1)
                if mode != "unchanged":
                    change, = observed["changes"]
                    phase = "postlock" if mode == "withdraw" else mode.split("_")[0]
                    self.assertEqual(change, dict(where=phase, database_present=phase == "commit",
                        lock_present=phase in {"postlock", "commit"}, held=phase != "prelock", tree_preserved=True))
                else:
                    self.assertEqual(observed["changes"], [])
                if "withdraw" in mode:
                    self.assertEqual((observed["code"], observed["status"], observed["issued"]), (1, "failed", 0), observed)
                    self.assertEqual(observed["errors"], ["handoff_ignore_required"])
                    self.assertEqual(observed["locator"]["present"], mode == "commit_withdraw")
                    if mode == "commit_withdraw":
                        self.assertEqual(observed["locator"]["bytes"], 0)
                    self.assertEqual(git("check-ignore", "--quiet", "--", directory + "/packet.json",
                                         check=False).returncode, 1)
                    self.assertEqual(len(observed["lock_ids"]), 0 if mode == "collection_withdraw" else 1)
                else:
                    self.assertEqual((observed["code"], observed["status"], observed["issued"]), (0, "ready", 2), observed)
                    self.assertEqual(observed["locator"]["records"], 1)
                    if mode == "commit":
                        self.assertEqual(len(observed["transactions"]), 2)
                        self.assertEqual(observed["transactions"][0], observed["transactions"][1])
                    if not collected:
                        self.assertEqual(len(observed["lock_ids"]), 2 if mode == "postlock" else 1)
                        self.assertEqual(observed["lock_ids"][0], observed["lock_ids"][-1])
                        self.assertEqual(len(observed["git"]), 2 if mode == "unchanged" else 3, observed)
                if collected:
                    expected_collections = 0 if mode == "collection_withdraw" else 1
                    self.assertEqual(len(observed["collections"]), expected_collections, observed)
                    if expected_collections:
                        collection, = observed["collections"]
                        self.assertEqual(collection["slots"], 2)
                        locator_id = (observed["transactions"][0]["id"] if mode.startswith("commit")
                                      else observed["locator"]["current"])
                        self.assertEqual(collection["id"], locator_id)
                if mode.startswith("commit"):
                    self.assertEqual(len(observed["transactions"]), 1 if mode == "commit_withdraw" else 2)
                    self.assertTrue(all(row["rows"] == 1 for row in observed["transactions"]), observed)

    def _delegated_notice_fixture(self, scope, caller, *, issued):
        from task_governance_tool import delegated_verification as service
        from task_governance_tool.delegated_verification_repository import DelegationRepository, Offer, WorkerReviewGrant
        from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
        from task_governance_tool.verification_runner_service import DelegatedRunnerBasis

        scope.paths.review_wait_root.mkdir(exist_ok=True)
        task_id = self.task(caller=caller)
        self.select(task_id, caller=caller)
        parent_id = self.cli("task", "show", task_id, caller=caller)["task"]["ownership"]["owner_session_id"]
        turn, received = str(uuid4()), str(uuid4())
        digest = "sha256:" + "a" * 64
        basis = DelegatedRunnerBasis(scope.target.project.project_id, task_id, "tg_execution_" + "4" * 16,
            1, 1, 1, digest, "a" * 40, digest, digest, digest, digest)
        offer = Offer(basis, parent_id, scope.target.binding_path_hash, scope.target.binding_generation,
            "reviews/g1", 2, "refs/heads/work", "tg_verification_runner_attempt_" + "7" * 16, str(uuid4()),
            WorkerReviewGrant(), True, commit_message="Verify notice qualification")
        journal = DelegationRepository(scope.paths.delegated_verification_store(parent_id, task_id, 1),
                                       effect_target=scope.target)
        journal.create_offer(offer)
        state = journal.advance(journal.read(), "claim", turn)
        state = journal.advance(state, "accepted", digest)
        if issued:
            for event, value in (("publish", digest), ("ready", "tg_review_preparation_" + "a" * 16),
                                 ("review_results", "ok,ok"), ("finalization_result", "finalization_unavailable")):
                state = journal.advance(state, event, value)
        else:
            state = journal.advance(state, "failed", "verification_failed")
        worker = self.enterContext(closing(service.DelegatedVerification(
            compatible=lambda: True, launch_matches=lambda *_: True)))

        def send(_):
            self.assertFalse(task_effect_is_held())
            return "accepted"

        host = mock.Mock(read_parent=mock.Mock(return_value=ChildTurn(parent_id, turn, "completed", "idle")),
                         prepare_finalization=mock.Mock(return_value=()), send_direct_probe=mock.Mock(side_effect=send),
                         observe_receipt=mock.Mock(return_value=received))
        return worker, journal, state, host

    @contextmanager
    def _admitted_notice_fixture(self):
        self.assertTrue(task_effect_is_held())
        yield True


class ReviewEffectAdmissionTests(TestCase):
    prepared_case = delegated_fixture.InstalledDelegatedVerificationTests.prepared_case

    def test_public_fallback_receipt_observes_plan_before_its_short_writer(self):
        with self.prepared_case(0, prepare_offer=False) as case:
            repo, scripts, cli, execute, task = case
            env = {**os.environ, "CODEX_THREAD_ID": delegated_fixture.PARENT}

            def command(stage, *arguments):
                completed = subprocess.run(
                    [sys.executable, "-I", "-S", "-B", "-c", _FALLBACK_RECEIPT, str(scripts), stage, task, *arguments],
                    cwd=repo, env=env, capture_output=True, timeout=120)
                return completed, json.loads(completed.stdout)

            def next_target():
                completed, outcome = command("target")
                self.assertEqual(completed.returncode, 0, outcome)
                self.assertEqual(outcome["data"]["verification_route"], "receipt_required")
                generation = outcome["data"]["task"]["review_target_generation"]
                return ("--result", "pass", "--duration-ms", "1", "--scope-coverage", "full",
                        "--expected-target-generation", str(generation))

            completed, control = command("control", *next_target())
            self.assertEqual(completed.returncode, 0, control)
            self.assertEqual(json.loads(completed.stderr.splitlines()[-1]), [{"git": 0, "task_effect": False}])
            self.assertIsNotNone(control["data"]["receipt"])

            prepared = execute(scripts / "review_handoff.py", "prepare", "--repo", str(repo),
                               "--directory", "reviews/fallback-receipt", "receipt", task, *next_target())
            self.assertEqual((prepared["source"]["result"], prepared["handoff"]["status"]), ("pass", "ready"), prepared)
            self.assertTrue((repo / "reviews/fallback-receipt/packet.json").is_file())

            arguments = next_target()
            completed, stale = command("compete", *arguments)
            self.assertNotEqual(completed.returncode, 0, stale)
            self.assertEqual(json.loads(completed.stderr.splitlines()[-1]),
                             [{"git": 0, "task_effect": False, "writer": 0, "errors": []}])
            self.assertEqual([item["code"] for item in stale["errors"]], ["review_target_required"])
            audited = cli("task", "show", task, "--audit")
            self.assertEqual(audited["task"]["title"], "Separate authorized writer")
            self.assertEqual(audited["task"]["review_target_generation"], int(arguments[-1]) + 1)
            self.assertEqual(audited["verification_evidence"]["counts"]["receipts_total"], 2)

    @contextmanager
    def paused(self, repo, scripts, environment, mode, arguments, *, exit_code=0):
        command = [sys.executable, "-I", "-S", "-B", "-c", _PAUSE_WRITER, str(scripts), mode, *arguments]
        with subprocess.Popen(command, cwd=repo, env=environment, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            result = []
            try:
                self.assertEqual(child.stderr.readline().strip(), b"paused")
                yield result
            finally:
                output, error = child.communicate(b"continue\n", timeout=30)
                self.assertEqual(child.returncode, exit_code, (output or error).decode(errors="replace"))
                result.append(json.loads(output))

    def test_actual_offer_and_old_receipt_writer_order(self):
        with self.prepared_case(0, standard=True, procedure="add", prepare_offer=False) as case:
            repo, scripts, cli, _execute, task_id = case
            parent = delegated_fixture.PARENT
            environment = {**os.environ, "CODEX_THREAD_ID": parent,
                           "CODEX_TOOL_CALL_ID": delegated_fixture.ENTRY_CALL}
            selected = cli("review", "target", "set", task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT)
            self.assertEqual(selected["task"]["review_target_generation"], 1)
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            # This counterexample targets an installed project with existing
            # review-wait state layout, without adding any prior wait effect.
            scope.paths.review_wait_root.mkdir(exist_ok=True)
            journal = scope.paths.delegated_verification_store(parent, task_id, 2)
            marker = scope.paths.review_effect_task_prefix(scope.target.project.project_id, task_id)
            offer_args = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/after-old",
                          "--commit-message", delegated_fixture.COMMIT_SUBJECT,
                          "--reviewer-model", "fixture", "--reviewer-effort", "high",
                          "target", task_id, "--kind", "git_snapshot")

            def subprocess_result(script, *arguments):
                process = subprocess.run([sys.executable, "-I", "-S", "-B", str(scripts / script), *arguments],
                    cwd=repo, env=environment, capture_output=True, timeout=30)
                self.assertTrue(process.stdout, process.stderr.decode(errors="replace"))
                return json.loads(process.stdout)

            def receipt_count():
                return cli("task", "show", task_id)["review_evidence"]["counts"]["receipts_current_generation"]

            original_mark = marker.with_suffix(".1.dirty").read_bytes()
            with self.paused(repo, scripts, environment, "receipt", (*receipt_args(task_id, "older"), "--json")) as writer:
                self.assertNotEqual(marker.with_suffix(".1.dirty").read_bytes(), original_mark)
                self.assertEqual(receipt_count(), 0)
                blocked = subprocess_result("review_handoff.py", *offer_args)
                self.assertEqual((blocked["ok"], blocked.get("code")), (False, "database_busy"), blocked)
                self.assertFalse(journal.exists())
            self.assertTrue(writer[0]["ok"], writer)
            self.assertEqual(receipt_count(), 1)

            with self.paused(repo, scripts, environment, "offer", offer_args) as publisher:
                self.assertTrue(marker.with_suffix(".2.dirty").is_file())
                self.assertFalse(journal.exists())
                blocked = subprocess_result("taskgov.py", *receipt_args(task_id, "later"), "--json")
                self.assertEqual([item["code"] for item in blocked["errors"]], ["database_busy"])
                self.assertEqual(receipt_count(), 1)
            self.assertEqual(publisher[0]["status"], "awaiting_host_hook", publisher)
            self.assertTrue(journal.is_file())
            self.assertTrue(subprocess_result("taskgov.py", *receipt_args(task_id, "later"), "--json")["ok"])
            self.assertEqual(receipt_count(), 2)

    def test_offer_rechecks_native_authority_before_subject_and_offer_publication(self):
        with self.prepared_case(0, standard=True, procedure="add", prepare_offer=False) as case:
            repo, scripts, cli, execute, task_id = case
            parent = delegated_fixture.PARENT
            environment = {**os.environ, "CODEX_THREAD_ID": parent,
                           "CODEX_TOOL_CALL_ID": delegated_fixture.ENTRY_CALL + "-stale"}
            selected = cli("review", "target", "set", task_id, "--kind", "diff_fingerprint", "--revision", FINGERPRINT)
            self.assertEqual(selected["task"]["review_target_generation"], 1)
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            scope.paths.review_wait_root.mkdir(exist_ok=True)
            marker = scope.paths.review_effect_task_prefix(scope.target.project.project_id, task_id)
            original_mark = marker.with_suffix(".1.dirty").read_bytes()

            def subject_files():
                return {path.name: path.read_bytes() for path in scope.paths.review_wait_root.glob("subject-*.json")}

            def offer_args(directory):
                return ("prepare-finalization", "--repo", str(repo), "--directory", directory,
                        "--commit-message", delegated_fixture.COMMIT_SUBJECT, "--reviewer-model", "fixture",
                        "--reviewer-effort", "high", "target", task_id, "--kind", "git_snapshot")

            before_subjects = subject_files()
            stale = scope.paths.delegated_verification_store(parent, task_id, 2)
            with self.paused(repo, scripts, environment, "pre-offer", offer_args("reviews/stale"), exit_code=1) as rejected:
                cli("task", "edit", task_id, "--title", "Change before reservation")
                self.assertEqual(cli("task", "show", task_id)["task"]["review_target_generation"], 2)
                self.assertNotEqual(marker.with_suffix(".1.dirty").read_bytes(), original_mark)
                self.assertFalse(stale.exists())
            self.assertEqual((rejected[0]["ok"], rejected[0]["code"]), (False, "review_target_mismatch"))
            self.assertFalse(stale.exists())
            self.assertFalse(marker.with_suffix(".2.dirty").is_file())
            self.assertEqual(subject_files(), before_subjects)

            args = offer_args("reviews/current")
            current = scope.paths.delegated_verification_store(parent, task_id, 3)
            latest = {**environment, "CODEX_TOOL_CALL_ID": delegated_fixture.ENTRY_CALL + "-current"}
            with self.paused(repo, scripts, latest, "offer", args) as published:
                blocked = execute(scripts / "taskgov.py", "task", "edit", task_id, "--title", "Change after reservation",
                                  "--json", env=latest, expected_code=2)
                self.assertEqual([item["code"] for item in blocked["errors"]], ["database_busy"])
                self.assertFalse(current.exists())
            self.assertEqual((published[0]["status"], published[0]["target_generation"]), ("awaiting_host_hook", 3))
            self.assertTrue(current.is_file())
            saved_offer, saved_subjects = current.read_bytes(), subject_files()
            self.assertEqual(len(saved_subjects), len(before_subjects) + 1)
            replay = execute(scripts / "review_handoff.py", *args,
                             env={**latest, "CODEX_TOOL_CALL_ID": delegated_fixture.ENTRY_CALL + "-replay"})
            self.assertEqual(replay["attempt_id"], published[0]["attempt_id"])
            cli("task", "edit", task_id, "--title", "Change after reservation")
            self.assertEqual(cli("task", "show", task_id)["task"]["review_target_generation"], 3)
            self.assertEqual(current.read_bytes(), saved_offer)
            self.assertEqual(subject_files(), saved_subjects)
