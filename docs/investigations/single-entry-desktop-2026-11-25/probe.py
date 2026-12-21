"""Isolated Desktop probe for parent identity, Runner admission, and notification.

The smoke test saves only call identity. When an isolated Taskgov offer is
present, the MCP server can invoke the real Runner, persist Taskgov state and
send the bound result to the same test parent. Use a dedicated test project.
"""

import argparse
import json
import os
from pathlib import Path
import re
import runpy
import sys
from uuid import UUID


TOOL = "taskgov_proof_observe_start"
FIELDS = ("event", "session_id", "turn_id", "tool_use_id")
TOOL_ID = re.compile(r"[a-zA-Z0-9_-]{1,160}")
TRACE_LIMIT = 4096


def valid_uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except ValueError:
        return False


def valid_call(value):
    return type(value) is str and TOOL_ID.fullmatch(value) is not None


def candidate_path(scratch, call):
    return scratch / (call + ".json")


def record(scratch, stage, **facts):
    """Evidence is confined to this fixture and never includes wire identity values."""
    path = scratch / "mcp-trace.jsonl"
    if not path.exists() or path.stat().st_size < TRACE_LIMIT:
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"stage": stage, **facts}, separators=(",", ":")) + "\n")


class ProofInput:
    def __init__(self, stream, scratch):
        self.stream = stream
        self.scratch = scratch

    def readline(self, limit):
        line = self.stream.readline(limit)
        try:
            request = json.loads(line)
        except (UnicodeError, ValueError):
            return line
        if type(request) is not dict:
            return line
        method = request.get("method")
        if method in ("initialize", "tools/list"):
            record(self.scratch, method)
        if method == "tools/call":
            params = request.get("params")
            if type(params) is dict and params.get("name") == TOOL:
                arguments = params.get("arguments")
                record(self.scratch, "hook_call",
                       metadata_present=type(params.get("_meta")) is dict,
                       argument_shape=type(arguments) is dict and set(arguments) == set(FIELDS))
        return line


def prepare(scratch):
    thread = os.environ.get("CODEX_THREAD_ID")
    call = os.environ.get("CODEX_TOOL_CALL_ID")
    if not valid_uuid(thread) or not valid_call(call):
        print('{"probe":"shell_context_unavailable","parent_may_end":false}')
        return 1
    with candidate_path(scratch, call).open("x", encoding="utf-8") as output:
        json.dump({"thread": thread}, output, separators=(",", ":"))
    print('{"probe":"shell_identity_captured","parent_may_end":false}')
    return 0


def observe_shell(metadata, repo, turn, call, *, verified_only=False):
    from task_governance_tool.review_wait_runtime.host_server_selection import AutoServer
    from task_governance_tool.review_wait_runtime.review_wait_host import (
        HostAdapterError, PublicMcpHost, parse_read_thread,
    )

    class ParentReader(PublicMcpHost):
        def __init__(self, *, metadata, **options):
            self._metadata = metadata
            self._parent_id = metadata["threadId"]
            self._configure_relay(**options)

        def check(self):
            args = dict(threadId=self._parent_id, hostId="local", turnLimit=1,
                        includeOutputs=False, maxOutputCharsPerItem=1)
            return self._validated_read_thread(args, validate)

    def validate(history):
        snapshot = parse_read_thread(history, metadata["threadId"])
        if (snapshot.turn_id != turn or snapshot.status != "inProgress"
                or snapshot.thread_status != "active"):
            return "public_parent_or_turn_mismatch"
        commands = [item for item in history["turns"][0]["items"]
                    if type(item) is dict and item.get("id") == call]
        if (len(commands) != 1 or commands[0].get("type") != "commandExecution"
                or commands[0].get("status") != "completed" or commands[0].get("exitCode") != 0):
            return "public_shell_call_unconfirmed"
        cwd = commands[0].get("cwd")
        if type(cwd) is not str or Path(cwd) != repo:
            return "public_workspace_mismatch"
        return snapshot if verified_only else "public_hook_shell_joined"

    try:
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        observer = ParentReader.from_environment(metadata=metadata, server_path=AutoServer(repo),
            codex_home=home, confirmed_timezone="Asia/Tokyo", timezone_source="host_node_intl",
            timeout_seconds=10)
        return observer.check()
    except HostAdapterError as error:
        reason = error.boundary_reason or error.code
        if reason in {"host_transport_unavailable", "host_server_selection_unavailable",
                      "host_tool_error", "host_response_invalid", "host_response_timeout",
                      "host_launch_failed", "host_initialize_failed", "host_response_eof"}:
            return reason
        return "public_observation_unavailable"


class ProofSession:
    operations = {TOOL: {field: {"type": "string"} for field in FIELDS}}
    tool_operations = {TOOL: TOOL}

    def __init__(self, scratch, *, runtime=None):
        self.scratch = scratch
        self.runtime = runtime
        self.session = None

    def catalogue(self):
        return [{
            "name": TOOL,
            "description": "Correlate the synthetic entry command with its Desktop lifecycle event.",
            "inputSchema": {"type": "object", "properties": self.operations[TOOL],
                            "required": list(FIELDS), "additionalProperties": False},
        }]

    def close(self):
        return ({"ok": True} if self.session is None else self.session.close())

    def handle(self, operation, arguments, metadata):
        from task_governance_tool.review_wait_runtime.review_wait_host import (
            HostAdapterError, admit_executor_metadata, executor_turn_id,
        )

        if operation != TOOL or arguments["event"] != "PostToolUse":
            record(self.scratch, "event_unmatched")
            return {"ok": True}
        thread, turn, call = (arguments[key] for key in FIELDS[1:])
        if not valid_uuid(thread) or not valid_uuid(turn) or not valid_call(call):
            return self.result("hook_identity_unavailable")
        try:
            path = candidate_path(self.scratch, call)
            if path.is_symlink() or path.stat().st_size > 512:
                return self.result("invalid_fixture_offer")
            with path.open(encoding="utf-8") as source:
                candidate = json.load(source)
        except FileNotFoundError:
            record(self.scratch, "shell_call_unmatched")
            return {"ok": True}
        if type(candidate) is not dict or candidate.get("thread") != thread:
            return self.result("original_call_mismatch")
        try:
            actual = admit_executor_metadata(metadata)
            if actual["threadId"] != thread:
                return self.result("executor_thread_mismatch")
            try:
                observed_turn = executor_turn_id(actual)
            except HostAdapterError as error:
                if error.executor_context == "turn_missing":
                    record(self.scratch, "executor_turn_missing")
                    observed_turn = None
                else:
                    raise
        except HostAdapterError:
            return self.result("executor_identity_rejected")
        if observed_turn is not None and observed_turn != turn:
            return self.result("executor_turn_mismatch")
        if set(candidate) == {"thread"}:
            return self.result(observe_shell(actual, self.scratch.parent, turn, call))
        return self.start_worker(actual, turn, call, candidate)

    def start_worker(self, metadata, turn, call, candidate):
        from task_governance_tool.delegated_verification import DelegatedVerification
        from task_governance_tool.entry_proof import ROOT, VERIFICATION_RUNNER_ATTEMPT_ID_PATTERN
        from task_governance_tool.review_wait_runtime.host_server_selection import AutoServer
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
        from task_governance_tool.task_values import validate_task_id

        repo = self.scratch.parent
        if (set(candidate) != {"thread", "task_id", "target_generation", "attempt_id"}
                or type(candidate["target_generation"]) is not int or candidate["target_generation"] <= 0
                or type(candidate["attempt_id"]) is not str
                or not VERIFICATION_RUNNER_ATTEMPT_ID_PATTERN.fullmatch(candidate["attempt_id"])
                or repo != ROOT):
            return self.result("invalid_fixture_offer")
        try:
            validate_task_id(candidate["task_id"])
            control = self.fixture_control(candidate["task_id"])
            event_turn = control["turn_id"] if control.get("mode") == "stale_turn" else turn
            snapshot = observe_shell(metadata, repo, event_turn, call, verified_only=True)
            if type(snapshot) is str:
                return self.result(snapshot)
            if self.session is None:
                home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
                config = ProjectConfig(repo, AutoServer(repo), home, "Asia/Tokyo")
                self.session = ProjectReviewWaitSession(config, runtime_identity=self.runtime)
            if not self.session._policy_enabled():
                return self.result("worker_policy_disabled")
            self.session._location(enabling=True)
            if self.session.verification_delegation is None:
                self.session.verification_delegation = DelegatedVerification(
                    compatible=lambda: self.session._runtime().get("comparison") == "matching")
            arguments = {key: value for key, value in candidate.items() if key != "thread"}
            decision = self.session.verification_delegation.handle(self.session.config, arguments, metadata,
                                                                  observed_caller=snapshot)
        except Exception as error:
            code = getattr(error, "code", "")
            return self.result(code if code in {"caller_mismatch", "review_target_mismatch",
                                                "handoff_unavailable", "runtime_identity_unavailable"}
                               else "worker_admission_unavailable")
        if (decision.get("ok") is True and decision.get("parent_may_end") is True
                and decision.get("status") == "accepted" and
                all(decision.get(key) == value for key, value in arguments.items())):
            if control.get("mode") == "drop_ack":
                record(self.scratch, "acceptance_reply_dropped", worker_accepted=True)
                return {"ok": True}
            return self.result("worker_accepted", accepted=True)
        code = decision.get("error")
        return self.result(code if code in {"runtime_identity_unavailable", "review_wait_not_enabled"}
                           else "worker_acceptance_unconfirmed")

    def fixture_control(self, task):
        """Negative controls are read only from the physical test fixture."""
        path = self.scratch / "control.json"
        try:
            if path.is_symlink() or path.stat().st_size > 512:
                raise ValueError
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if type(data) is not dict or data.get("task_id") != task:
            return {}
        if (data.get("mode") == "stale_turn" and set(data) == {"task_id", "mode", "turn_id"}
                and valid_uuid(data["turn_id"])):
            return data
        if data.get("mode") == "drop_ack" and set(data) == {"task_id", "mode"}:
            return data
        if data.get("mode") == "none" and set(data) == {"task_id", "mode"}:
            return {}
        raise ValueError

    def result(self, status, *, accepted=False):
        record(self.scratch, status, parent_may_end=accepted)
        acknowledgement = dict(status=status, parent_may_end=accepted)
        message = "Taskgov entry probe: " + json.dumps(acknowledgement, separators=(",", ":"))
        return {
            "ok": True,
            **({"continue": False, "stopReason": message}
               if accepted or status == "public_hook_shell_joined" else {}),
            "systemMessage": message,
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": message,
            },
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("prepare", "serve"))
    parser.add_argument("--scratch", required=True, type=Path)
    parser.add_argument("--scripts", type=Path)
    args = parser.parse_args()
    args.scratch = args.scratch.resolve(strict=True)
    if not args.scratch.is_dir():
        parser.error("the scratch directory must already exist")
    if args.operation == "prepare":
        return prepare(args.scratch)
    if args.scripts is None:
        parser.error("the isolated MCP service needs the trial package's installed scripts path")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(args.scripts))
    runtime = runpy.run_path(str(args.scripts / "review_wait_server.py"),
                            run_name="taskgov_entry_proof_bootstrap")["runtime_identity"]
    from task_governance_tool.review_wait_runtime import review_wait_server

    call = review_wait_server._call

    def hook_reply(params, service):
        result = call(params, service)
        if not result["isError"]:
            body = json.loads(result["content"][0]["text"])
            body.pop("ok", None)
            result = {
                "content": [{"type": "text", "text": json.dumps(body, separators=(",", ":"))}],
                "structuredContent": body,
                "isError": False,
            }
        return result

    review_wait_server._call = hook_reply

    prompt_input = ProofInput(sys.stdin.buffer, args.scratch)
    from task_governance_tool.storage import SCHEMA_VERSION
    record(args.scratch, "server_started",
           runtime=runtime.inspect(loaded_schema=SCHEMA_VERSION).get("comparison"))
    return review_wait_server.serve(prompt_input, sys.stdout.buffer, ProofSession(args.scratch, runtime=runtime))


if __name__ == "__main__":
    raise SystemExit(main())
