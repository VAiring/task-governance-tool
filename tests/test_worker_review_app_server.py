"""Opt-in, isolated real Windows App Server with a loopback-only Responses fixture."""

import json
import os
import subprocess
import sys
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

def _response(answer):
    item = dict(id="msg_" + uuid4().hex, type="message", role="assistant", status="completed",
                phase="final_answer", content=[dict(type="output_text", text=answer, annotations=[])])
    response = dict(id="resp_" + uuid4().hex, object="response", created_at=1, model="gpt-6.1-sol",
                    status="completed", output=[item], usage={"input_tokens":10,"output_tokens":5,"total_tokens":15})
    location = dict(item_id=item["id"], output_index=0, content_index=0)
    events = [
        dict(type="response.created", response=dict(response,status="in_progress",output=[])),
        dict(type="response.output_item.added", output_index=0, item=dict(item,status="in_progress",content=[])),
        dict(type="response.content_part.added", **location, part=dict(item["content"][0],text="")),
        dict(type="response.output_text.delta", **location, delta=answer),
        dict(type="response.output_text.done", **location, text=answer),
        dict(type="response.content_part.done", **location, part=item["content"][0]),
        dict(type="response.output_item.done", output_index=0, item=item),
        dict(type="response.completed", response=response),
    ]
    return b"".join(("event: " + event["type"] + "\ndata: " +
                     json.dumps(dict(event,sequence_number=i)) + "\n\n").encode() for i,event in enumerate(events))


class _LocalProvider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(403)
            return
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 4*1024*1024:
            self.send_error(400)
            return
        body = json.loads(self.rfile.read(length))
        inputs = [part.get("text") for item in body["input"] if item.get("role") == "user"
                  for part in item.get("content",[]) if part.get("type") == "input_text"]
        # The turns have identical inputs. Route replies only by an observed
        # session ID, as in the prior isolated App Server feasibility trial.
        ids = {v for v in self.headers.values() if v in self.server.slots}
        if len(ids) != 1 or inputs[-1:] != [self.server.request_text]:
            self.send_error(409)
            return
        entered, release, response = self.server.slots[ids.pop()]
        entered.set()
        if not release.wait(150):
            self.send_error(408)
            return
        wire = _response(response)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        try:
            self.wfile.write(wire)
        except ConnectionError:
            pass  # A prior assertion may already have closed the isolated App Server.


_CONFIG = """model = "gpt-6.1-sol"
model_provider = "fixture"
model_reasoning_effort = "medium"
sandbox_mode = "read-only"
approval_policy = "never"
web_search = "disabled"
project_doc_max_bytes = 0
check_for_update_on_startup = false
notify = []
[analytics]
enabled = false
[feedback]
enabled = false
[otel]
exporter = "none"
trace_exporter = "none"
metrics_exporter = "none"
[features]
hooks = false
remote_plugin = false
[model_providers.fixture]
name = "Local deterministic responses"
base_url = "{url}/v1"
wire_api = "responses"
requires_openai_auth = false
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
"""


class _RealReviewers:
    def __init__(self):
        self.launched = []
        self.completed = {}

    @contextmanager
    def open(self, repo, *, stopped, authorize_read, authorize_effect):
        from task_governance_tool.review_answer_collection import AnswerTurnInProgress
        from task_governance_tool.review_wait_runtime.worker_reviewer_host import open_worker_review_host
        with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), _LocalProvider) as server:
            root = Path(tmp).resolve()
            home = root / "home"
            for directory in (home, home/"appdata", home/"local", root/"temp"):
                directory.mkdir()
            url = f"http://127.0.0.1:{server.server_port}"
            (home/"config.toml").write_text(_CONFIG.format(url=url), encoding="utf-8")
            server.request_text, server.slots = None, {}
            local = Thread(target=server.serve_forever, daemon=True)
            local.start()
            env = {k:os.environ[k] for k in ("SystemRoot","WINDIR","COMSPEC","PATHEXT",
                "ProgramFiles","CODEX_APP_RUNTIME_CLI_PATH") if k in os.environ}
            env.update(CODEX_HOME=str(home), HOME=str(home), USERPROFILE=str(home),
                APPDATA=str(home/"appdata"), LOCALAPPDATA=str(home/"local"), TEMP=str(root/"temp"), TMP=str(root/"temp"),
                PATH=str(Path(env["SystemRoot"])/"System32"), HTTP_PROXY=url, HTTPS_PROXY=url,
                ALL_PROXY=url, NO_PROXY="127.0.0.1,localhost")
            try:
                with ExitStack() as stack:
                    # Only the local App Server inherits the synthetic home. The native
                    # worker keeps its ordinary isolated project and Git admission.
                    with mock.patch.dict(os.environ, env, clear=True):
                        host = stack.enter_context(open_worker_review_host(repo, home, stopped=stopped,
                            authorize_read=authorize_read, authorize_effect=authorize_effect))
                    seen, completed = self.launched, self.completed
                    class Peer:
                        def create_reviewer(self, *, model, effort):
                            assert (model, effort) == ("gpt-6.1-sol", "medium")
                            reviewer = host.create_reviewer(model=model, effort=effort)
                            assert reviewer not in server.slots and len(seen) < 2
                            slot = len(seen) + 1
                            answer = json.dumps(dict(verdict=("changes_requested", "unable_to_review")[slot-1],
                                summary=("Fix the fixture behavior", "Insufficient independent evidence")[slot-1],
                                findings=[dict(severity="medium", summary="Recheck fixture output")] if slot == 1 else [],
                                checks=["Inspected fixed fixture material"], limitations=["Loopback review fixture"]))
                            server.slots[reviewer] = Event(), Event(), answer
                            seen.append(dict(slot=slot, reviewer_session_id=reviewer))
                            return reviewer

                        def start_review(self, reviewer, request, *, model, effort):
                            assert seen[-1]["reviewer_session_id"] == reviewer
                            if server.request_text is None:
                                server.request_text = request
                            assert request == server.request_text
                            turn = host.start_review(reviewer, request, model=model, effort=effort)
                            seen[-1].update(turn_id=turn, request_digest="sha256:"+sha256(request.encode()).hexdigest())
                            if len(seen) == 2:
                                server.slots[reviewer][1].set()
                            return turn

                        def observe(self, reviewer, turn, request_digest):
                            record = next(row for row in seen if row["reviewer_session_id"] == reviewer)
                            assert (turn, request_digest) == (record["turn_id"], record["request_digest"])
                            observed = host.observe(reviewer, turn, request_digest)
                            slot = record["slot"]
                            raw = server.slots[reviewer][2]
                            assert observed["answer_bytes"] == raw.encode()
                            assert observed["source_identity"]["turn_id"] == turn
                            assert observed["source_identity"]["reviewer_session_id"] == reviewer
                            if slot == 2:
                                first = seen[0]
                                try:
                                    host.observe(first["reviewer_session_id"], first["turn_id"], first["request_digest"])
                                except AnswerTurnInProgress:
                                    server.slots[first["reviewer_session_id"]][1].set()
                                else:
                                    raise AssertionError("The first reviewer must still be running")
                            completed[slot] = dict(source=observed["source_identity"], answer=raw)
                            return observed
                    yield Peer()
            finally:
                for _, release, _ in server.slots.values():
                    release.set()
                server.shutdown()
                local.join(3)


@skipUnless(os.name == "nt" and os.environ.get("TASKGOV_TEST_WORKER_APP_SERVER") == "1",
            "requires explicitly enabled isolated Windows Desktop App Server fixture")
class WorkerReviewAppServerTests(TestCase):
    def test_same_request_and_reversed_real_turn_completion(self):
        from tests.test_delegated_verification_integration import DIRECTORY, InstalledDelegatedVerificationTests, PARENT
        from tests import m14_test_support
        from task_governance_tool import review_handoff_scope
        from task_governance_tool.review_answer_handoff import initial_submission
        from task_governance_tool.review_answer_preparation import locate
        from task_governance_tool.review_answer_values import basis_digest
        from task_governance_tool.review_repository import read_review_receipt_with_provenance
        from task_governance_tool.storage import connect_initialized_readonly
        from task_governance_tool.worker_review_repository import WorkerReviewRepository
        fixture = InstalledDelegatedVerificationTests()
        with fixture.prepared_case(0, review=True, model="gpt-6.1-sol", effort="medium") as case:
            repo, scripts, _, execute, _, _, offer, worker_env = case
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), data=offer, env=worker_env)
            self.assertEqual((result["runner"], result["phase"]), ("pass", "answers_ready"), result)
            self.assertEqual(result["order"], [2, 1])
            packet_path = DIRECTORY + "/packet.json"
            raw = (repo / packet_path).read_bytes()
            with mock.patch.object(review_handoff_scope, "__file__", str(scripts / "task_governance_tool/review_handoff_scope.py")):
                scope, prep = locate(repo, packet_path, raw, json.loads(raw))
            self.assertEqual(prep.packet_digest, sha256(raw).hexdigest())
            self.assertEqual(prep.basis["target_kind"], "git_snapshot")
            self.assertEqual(prep.worker_attempt_id, offer["attempt_id"])
            task = offer["task_id"]
            journal = WorkerReviewRepository(scope.paths.worker_review_launch_store(PARENT, task,
                prep.basis["target_generation"], prep.preparation_id)).read_observation()
            self.assertEqual(journal.basis.attempt_id, offer["attempt_id"])
            self.assertEqual(len({slot.dispatch_id for slot in journal.slots}), 2)
            self.assertEqual(len({slot.reviewer_id for slot in journal.slots}), 2)
            self.assertEqual(len({slot.turn_id for slot in journal.slots}), 2)
            self.assertEqual(len({slot.request_digest for slot in journal.slots}), 1)
            for slot, launched, issued in zip(journal.slots, result["launches"], prep.collection_bases, strict=True):
                self.assertEqual((slot.slot, slot.phase, slot.reviewer_id, slot.turn_id, slot.request_digest),
                    (launched["slot"], "bound", launched["reviewer_session_id"], launched["turn_id"], issued["request_digest"]))
                self.assertEqual((slot.request_digest, slot.basis_digest), (launched["request_digest"], basis_digest(issued)))
                source = result["answers"][str(slot.slot)]
                self.assertEqual((repo / prep.result_paths[slot.slot-1]).read_bytes(), source["answer"].encode())
                self.assertEqual(issued["packet_digest"], "sha256:" + prep.packet_digest)
            captured, submission = initial_submission(repo, prep, scope, prep.result_paths)
            self.assertEqual(captured, task)
            registered = subprocess.run([sys.executable, "-I", "-S", "-B", str(scripts / "taskgov.py"),
                "--repo", str(repo), "review", "result", "add", task, "--json"],
                cwd=repo, input=submission, capture_output=True, check=False, env={**worker_env, "CODEX_THREAD_ID":PARENT})
            self.assertEqual(registered.returncode, 0, registered.stdout or registered.stderr)
            native = json.loads(registered.stdout)["data"]
            self.assertFalse(native["review_gate"]["satisfied"])
            rows = native["receipts"]
            self.assertEqual(len({row["receipt"]["review_receipt_id"] for row in rows}), 2)
            with closing(connect_initialized_readonly(scope.target)) as connection:
                for slot, row in zip(journal.slots, rows, strict=True):
                    receipt = row["receipt"]
                    answer = result["answers"][str(slot.slot)]
                    payload = json.loads(answer["answer"])
                    self.assertEqual(receipt["verdict"], payload["verdict"])
                    self.assertEqual([r["finding"]["summary"] for r in row["findings"]],
                                     [r["summary"] for r in payload["findings"]])
                    detail = read_review_receipt_with_provenance(connection,
                        review_receipt_id=receipt["review_receipt_id"])["provenance"]
                    host, original = detail["host_observation"], detail["answer_attestation"]
                    self.assertEqual({k: host[k] for k in answer["source"]}, answer["source"])
                    self.assertEqual((host["slot"], host["preparation_id"]), (slot.slot, prep.preparation_id))
                    self.assertEqual(host["basis_digest"], slot.basis_digest)
                    self.assertEqual(original["request_digest"], slot.request_digest)
                    self.assertEqual(original["original"]["digest"], "sha256:" + sha256(answer["answer"].encode()).hexdigest())
            self.assertEqual((repo / packet_path).read_bytes(), raw)


if __name__ == "__main__" and sys.argv[1:2] == ["--installed"]:
    import runpy
    scripts, repo = map(Path, sys.argv[2:])
    integration = runpy.run_path(str(Path(__file__).with_name("test_delegated_verification_integration.py")))
    real = _RealReviewers()
    result = integration["installed_session"](scripts, repo, json.loads(sys.stdin.buffer.read()),
                                               review=True, reviewer_host=real.open)
    print(json.dumps(dict(**result, launches=real.launched, answers=real.completed, order=list(real.completed))))
