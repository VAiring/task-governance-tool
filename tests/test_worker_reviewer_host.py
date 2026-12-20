"""Worker reviewer host evidence from bounded public App Server exchanges."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import queue
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase, mock
from uuid import uuid4

from tests import m14_test_support
from task_governance_tool.review_answer import AnswerError, INPUT_LIMIT
from task_governance_tool.review_answer_collection import AnswerTurnInProgress, worker_source
from task_governance_tool.review_wait_runtime import worker_reviewer_host as api
from task_governance_tool.state_resolver import observe_current_root


class WorkerHostTests(TestCase):
    def setUp(self):
        self.root = Path.cwd().resolve()
        self.thread, self.turn = str(uuid4()), str(uuid4())
        self.meta = dict(id=self.thread, cwd=str(self.root), ephemeral=False, turns=[], status={"type":"idle"})
        self.options = dict(cwd=str(self.root), approvalPolicy="never", sandbox={"type":"readOnly"},
                            model="test-model", reasoningEffort="medium", thread=self.meta)
        self.request = "Read the issued Packet for this slot"
        self.digest = "sha256:" + sha256(self.request.encode("utf-8")).hexdigest()
        self.source = dict(type="userMessage", id="user-1",
                           content=[dict(type="text", text=self.request, text_elements=[])])
        self.final = dict(type="agentMessage", id="answer-1", phase="final_answer", text='{"verdict":"pass"}')
        self.pages = [[self.source], [self.final]]
        self.status = "completed"
        self.extra_turn = None
        self.empty = False
        self.calls = []
        self.authorize_read = mock.Mock()
        self.host = self.make_host(self.rpc)

    def make_host(self, exchange, **kwargs):
        return api.WorkerReviewerHost(self.root, exchange, authorize_read=self.authorize_read, **kwargs)

    def rpc(self, method, params):
        self.calls.append((method, deepcopy(params)))
        if method in ("thread/start", "thread/resume"):
            return self.options
        if method == "turn/start":
            self.empty = False
            return {"turn": {"id": self.turn, "status":"inProgress", "error":None}}
        if method == "thread/read":
            return {"thread":self.meta}
        if method == "thread/turns/list":
            if self.empty:
                return dict(data=[], nextCursor=None)
            turns = [dict(id=self.turn, status=self.status, error=None, items=[], itemsView="notLoaded")]
            if self.extra_turn:
                turns.append(self.extra_turn)
            return dict(data=turns, nextCursor=None)
        if method == "thread/items/list":
            if isinstance(params["cursor"], dict):
                self.assertEqual(params["cursor"], {"type":"item", "itemId":self.pages[-1][-1]["id"]})
                return dict(data=[], nextCursor=None)
            i = int(params["cursor"] or "0")
            return dict(data=[dict(turnId=self.turn, item=t) for t in self.pages[i]],
                        nextCursor=str(i+1) if i+1 < len(self.pages) else None)
        self.fail(method)

    def test_initial_launch_and_readback(self):
        self.empty = True
        reviewer = self.host.create_reviewer(model="test-model", effort="medium")
        self.assertEqual(reviewer, self.thread)
        self.assertEqual(self.host.start_review(reviewer, self.request, effort="medium"), self.turn)
        self.assertEqual([m for m, _ in self.calls], ["thread/start", "thread/read", "thread/turns/list", "turn/start"])
        self.assertEqual(self.calls[0][1]["sandbox"], "read-only")
        self.assertEqual(self.calls[0][1]["config"], {"model_reasoning_effort":"medium"})
        self.assertEqual(self.calls[0][1]["historyMode"], "legacy")
        self.assertEqual(self.calls[3][1]["input"], [{"type":"text","text":self.request}])
        self.assertEqual(self.calls[3][1]["approvalPolicy"], "never")
        self.pages[0].append(dict(type="commandExecution",id="read",truncated=True))
        self.pages[1].insert(0, dict(type="agentMessage",id="progress",phase="commentary",text="work"))
        self.source["content"][0]["text_elements"] = [dict(byteRange={"start":0,"end":4}, placeholder="Read")]
        observation = self.host.observe(reviewer, self.turn, self.digest)
        self.assertEqual(observation, dict(source_identity=dict(reviewer_session_id=reviewer,
            turn_id=self.turn, message_id="answer-1"), answer_bytes=self.final["text"].encode(),
            complete=True, terminal="completed", answer_source=worker_source("answer_observation"),
            terminal_source=worker_source("terminal_observation")))
        self.assertEqual(sum(m == "thread/turns/list" for m, _ in self.calls), 3)

    def test_historical_first_turn_checks_original_cwd_after_physical_relocation(self):
        with TemporaryDirectory() as temporary:
            original = Path(temporary).resolve() / "original"
            moved = original.with_name("relocated")
            original.mkdir()
            original_hash = observe_current_root(original).canonical_path_hash
            self.meta["cwd"] = str(original)
            original.rename(moved)
            host = api.WorkerReviewerHost(moved, self.rpc, authorize_read=self.authorize_read)
            for status, expected in (("completed", "completed"), ("failed", "failed"),
                                     ("interrupted", "interrupted"), ("inProgress", "in_progress")):
                with self.subTest(status=status):
                    self.status = status
                    self.assertEqual(host.read_issued_first_turn(self.thread, self.turn,
                                                                project_path_hash=original_hash), expected)
            self.assertEqual({method for method, _ in self.calls}, {"thread/read", "thread/turns/list"})
            current_hash = observe_current_root(moved).canonical_path_hash
            with self.assertRaises(AnswerError) as caught:
                host.read_issued_first_turn(self.thread, self.turn, project_path_hash=current_hash)
            self.assertEqual(caught.exception.failure["class"], "binding_mismatch")

    def test_later_turn_needs_separate_proof_and_never_supplies_the_initial_answer(self):
        from task_governance_tool.delegated_review_history import (
            IssuedFirstTurn, _first_turn_status, observe_issued_first_turn,
        )

        first = str(uuid4())
        assignment = IssuedFirstTurn("attempt", "prep", "dispatch", self.digest, self.thread, first,
                                     observe_current_root(self.root).canonical_path_hash)
        self.extra_turn = dict(id=first, status="completed", error=None, items=[], itemsView="notLoaded")
        observed = observe_issued_first_turn(self.host, assignment)
        self.assertEqual((observed.status, observed.later_turn_id), ("completed", self.turn))
        for saved in (None, "completed"):
            self.assertEqual(_first_turn_status(assignment, saved, (observed,)), "conflict")
        with self.assertRaises(AnswerError) as caught:
            self.host.observe(self.thread, first, self.digest)
        self.assertEqual(caught.exception.failure["class"], "binding_mismatch")
        self.assertEqual({name for name, _ in self.calls}, {"thread/read", "thread/turns/list"})
        for status in ("failed", "interrupted", "inProgress"):
            self.status = status
            self.assertEqual(observe_issued_first_turn(self.host, assignment).status, "conflict")
        self.status = "completed"
        for invalid in (dict(id=self.turn), dict(status="inProgress"), dict(items=[{}]), dict(truncated=True)):
            with self.subTest(invalid=invalid), mock.patch.object(self, "extra_turn", {**self.extra_turn, **invalid}):
                self.assertEqual(observe_issued_first_turn(self.host, assignment).status, "conflict")
        self.turn = first
        self.assertEqual(observe_issued_first_turn(self.host, assignment).status, "conflict")

    def test_only_the_registered_supplement_explains_the_second_turn(self):
        from types import SimpleNamespace
        from task_governance_tool.prior_notice_answers import Dispatch, _registered_supplements, files

        later = str(uuid4())
        selected = SimpleNamespace(action="supplement", session_id=self.thread)
        row = SimpleNamespace(state="registered", selected=(selected,), continuation_id="round",
                              results=((self.thread, "receipt", "a" * 64),))
        boundary = dict(kind="continuation", boundary="exclusive", boundary_turn_id=self.turn)
        binding = dict(slot=1, reviewer_session_id=self.thread, tracking=boundary)
        identity = dict(reviewer_session_id=self.thread, turn_id=later)
        source = dict(binding=binding, attempts=[dict(source_identity=identity)])
        entry = dict(source_continuation_id="round", original_digest="sha256:" + "a" * 64, **identity)
        dispatch = Dispatch("project", "task", "prep", "submission", entry)

        def matches(dispatches=(dispatch,)):
            return _registered_supplements([row], {("round", 1): (source,)}, dispatches)

        pinned, expected = matches()
        self.assertEqual(pinned[0].entry["receipt_id"], "receipt")
        self.assertEqual(expected, {(self.thread, self.turn, later)})
        with mock.patch.object(selected, "action", "reassess"):
            self.assertFalse(matches()[1])
        with mock.patch.dict(vars(row), dict(state="superseded", results=())):
            self.assertFalse(matches(())[1])
            with self.assertRaises(files.HandoffError):
                matches()
        for obj, changes in ((entry, dict(receipt_id="other")), (entry, dict(original_digest="sha256:" + "b" * 64)),
                             (binding, dict(slot=2)), (binding, dict(reviewer_session_id=str(uuid4()))),
                             (boundary, dict(boundary="inclusive")), (entry, dict(source_continuation_id=None)),
                             (entry, dict(turn_id=str(uuid4()))), (entry, dict(reviewer_session_id=str(uuid4())))):
            with self.subTest(changes=changes), mock.patch.dict(obj, changes), self.assertRaises(files.HandoffError):
                matches()

    def test_returned_history_conflicts_cannot_fall_back_to_saved_terminal(self):
        from task_governance_tool.delegated_review_history import (
            IssuedFirstTurn, _first_turn_status, observe_issued_first_turn,
        )

        assignment = IssuedFirstTurn("attempt", "prep", "dispatch", self.digest, self.thread, self.turn,
                                     observe_current_root(self.root).canonical_path_hash)
        first = self.rpc("thread/turns/list", {})["data"][0]
        later = dict(first, id=str(uuid4()))
        for page in (dict(data=[dict(first, id=str(uuid4())), later, first], nextCursor=None),
                     dict(data=[dict(later, status="inProgress"), first]),
                     dict(data=[later, first], nextCursor=None, truncated=True),
                     dict(data=[dict(first, status="inProgress")], nextCursor=42)):
            with self.subTest(page=page):
                host = self.make_host(lambda method, params: page if method == "thread/turns/list"
                                      else self.rpc(method, params))
                observed = observe_issued_first_turn(host, assignment)
                self.assertEqual(observed.status, "conflict")
                self.assertEqual(_first_turn_status(assignment, "completed", (observed,)), "conflict")

    def test_matching_malformed_history_result_prevents_saved_terminal_fallback_at_both_entries(self):
        from types import SimpleNamespace
        from task_governance_tool import delegated_verification as delegation
        from task_governance_tool.delegated_review_history import IssuedFirstTurn, _first_turn_status

        assignment = IssuedFirstTurn("attempt", "prep", "dispatch", self.digest, self.thread, self.turn,
                                     observe_current_root(self.root).canonical_path_hash)
        readers = {
            "reservation": lambda: delegation._reservation_turn_reader(self.root, self.authorize_read),
            "worker": lambda: api.open_worker_review_host(
                self.root, self.root, stopped=lambda: False, authorize_read=self.authorize_read),
        }
        settings = SimpleNamespace(environ={"CODEX_HOME": str(self.root)})
        for entry, reader in readers.items():
            for method in ("thread/read", "thread/turns/list"):
                replies = [dict(id=1, result=dict(codexHome=str(self.root), userAgent="fixture"))]
                if method == "thread/turns/list":
                    replies.append(dict(id=2, result=dict(thread=self.meta)))
                serial = len(replies) + 1
                cases = [(dict(id=serial, result=value), "conflict") for value in (None, [], "invalid", 1, False)]
                cases.append((api.relay.RelayError(response_reason="response_timeout"), "completed"))
                if method == "thread/read":
                    for status in ("idle", "active"):
                        thread = dict(self.meta, status={"type": status}, cwd=str(self.root / "\ud800"))
                        cases.append((dict(id=serial, result=dict(thread=thread)), "conflict"))
                else:
                    message = (f"thread {self.thread} is not materialized yet; thread/turns/list "
                               "is unavailable before first user message")
                    before = dict(code=-32600, message=message)
                    for error in (before, dict(before, data=None)):
                        cases.append((dict(id=serial, error=error), "conflict"))
                    for error in (dict(before, data={}), dict(before, code=-32601, data=None),
                                  dict(before, message=message.replace(self.thread, self.turn), data=None)):
                        cases.append((dict(id=serial, error=error), "completed"))
                for reply, expected in cases:
                    with self.subTest(entry=entry, method=method, reply=reply):
                        child = mock.Mock()
                        child.close.return_value = True
                        child._message.side_effect = [*replies, reply]
                        with (mock.patch.object(delegation, "os", settings),
                              mock.patch.object(api.item_reader, "installed_runtime", return_value=self.root / "codex.exe"),
                              mock.patch.object(api.item_reader, "_ItemSession", return_value=child),
                              mock.patch.object(api, "_WorkerSession", return_value=child)):
                            observed = delegation._read_first_turns((assignment,), reader)
                        for later in (None, str(uuid4())):
                            self.assertEqual(_first_turn_status(assignment, "completed", observed, later), expected)
                        self.assertEqual(json.loads(child.send.call_args.args[0])["method"], method)

    def test_wrong_project_unreadable_assignment_and_non_readonly_host_refused(self):
        self.extra_turn = dict(id=str(uuid4()))
        with self.assertRaises(AnswerError):
            self.host.start_review(self.thread, self.request)
        self.assertNotIn("turn/start", [m for m, _ in self.calls])
        self.extra_turn = None
        self.meta["cwd"] = str(self.root.parent)
        with self.assertRaises(AnswerError):
            self.host.observe(self.thread,self.turn,self.digest)
        self.meta["cwd"] = str(self.root)
        self.options["sandbox"]["networkAccess"] = True
        with self.assertRaises(AnswerError):
            self.host.create_reviewer(model=None, effort=None)
        params = self.calls[-1][1]
        self.assertNotIn("model", params)
        self.assertNotIn("config", params)

    def test_each_paginated_history_request_requires_current_collection_permission(self):
        self.host.observe(self.thread, self.turn, self.digest)
        requests = list(self.calls)
        self.assertEqual([method for method, _ in requests],
                         ["thread/read", "thread/turns/list", "thread/items/list", "thread/items/list",
                          "thread/items/list", "thread/turns/list"])
        for before_request in range(len(requests)):
            with self.subTest(before_request=before_request):
                self.calls.clear()
                def authorize():
                    if len(self.calls) >= before_request:
                        raise AnswerError("collection_unavailable", reason="incomplete")
                self.authorize_read.side_effect = authorize
                with self.assertRaises(AnswerError) as stopped:
                    self.host.observe(self.thread, self.turn, self.digest)
                self.assertEqual(stopped.exception.failure["class"], "collection_unavailable")
                self.assertEqual(self.calls, requests[:before_request])

    def test_complete_final_answer_size_measured_in_utf8_bytes(self):
        for length in (INPUT_LIMIT - 1, INPUT_LIMIT, INPUT_LIMIT + 1):
            with self.subTest(length=length):
                self.final["text"] = "あ" + "x" * (length - 3)
                observed = self.host.observe(self.thread, self.turn, self.digest)
                identity = dict(reviewer_session_id=self.thread, turn_id=self.turn, message_id="answer-1")
                expected = dict(source_identity=identity, complete=True, terminal="completed",
                                answer_source=worker_source("answer_observation"),
                                terminal_source=worker_source("terminal_observation"))
                if length > INPUT_LIMIT:
                    expected["failure"] = {"class": "capacity_exceeded", "field": None, "reason": "bound"}
                else:
                    expected["answer_bytes"] = self.final["text"].encode("utf-8")
                self.assertEqual(observed, expected)

    def test_oversized_item_requires_unique_final_and_confirmed_terminal_turn(self):
        self.final["text"] = "x" * (INPUT_LIMIT + 1)
        self.pages[1].append(dict(self.final, id="other"))
        with self.assertRaises(AnswerError) as duplicate:
            self.host.observe(self.thread, self.turn, self.digest)
        self.assertEqual(duplicate.exception.failure["reason"], "conflict")
        self.pages[1].pop()
        def change_status(method, params):
            result = self.rpc(method, params)
            if method == "thread/items/list" and isinstance(params["cursor"], dict):
                self.status = "interrupted"
            return result
        host = self.make_host(change_status)
        with self.assertRaises(AnswerError) as interrupted:
            host.observe(self.thread, self.turn, self.digest)
        self.assertEqual(interrupted.exception.failure["class"], "collection_unavailable")

    def test_recovered_empty_reviewer_resumes_before_first_work_turn(self):
        self.meta["status"] = {"type":"notLoaded"}
        def exchange(method, params):
            if method == "thread/resume":
                self.meta["status"] = {"type":"idle"}
            if method == "thread/turns/list":
                self.calls.append((method, deepcopy(params)))
                return dict(data=[], nextCursor=None)
            return self.rpc(method, params)
        checks = []
        host = self.make_host(exchange,
            authorize_effect=lambda: checks.append(len(self.calls)))
        self.assertEqual(host.start_review(self.thread, self.request, model="test-model", effort="medium"), self.turn)
        self.assertEqual([m for m, _ in self.calls],
                         ["thread/read", "thread/turns/list", "thread/resume", "thread/read", "thread/turns/list", "turn/start"])
        self.assertEqual(self.calls[2][1]["threadId"], self.thread)
        self.assertEqual(self.calls[2][1]["config"], {"model_reasoning_effort":"medium"})
        self.assertEqual(self.calls[5][1]["effort"], "medium")
        self.assertEqual([self.calls[i][1]["model"] for i in (2, 5)], ["test-model"] * 2)
        self.assertEqual(checks, [2, 5])
        self.options["model"] = "different"
        with self.assertRaises(api.ReviewDispatchRefused) as refused:
            host.start_review(self.thread, self.request, model="test-model", effort="medium")
        self.assertEqual(refused.exception.failure["class"], "binding_mismatch")
        self.assertEqual(self.calls[-1][0], "thread/resume")

    def test_effects_check_current_authority_after_each_recovery_read_or_resume(self):
        permitted = True
        def authorize():
            if not permitted:
                raise AnswerError("collection_unavailable", reason="incomplete")
        for revoke in ("thread/turns/list", "thread/resume"):
            self.calls.clear()
            permitted = True
            def exchange(method, params):
                nonlocal permitted
                if method == "thread/turns/list":
                    self.calls.append((method, params))
                    result = dict(data=[], nextCursor=None)
                else:
                    result = self.rpc(method, params)
                if method == revoke:
                    permitted = False
                return result
            host = self.make_host(exchange, authorize_effect=authorize)
            with self.subTest(revoke=revoke), self.assertRaises(AnswerError):
                host.start_review(self.thread, self.request)
            self.assertNotIn("turn/start", [method for method, _ in self.calls])
            if revoke == "thread/turns/list":
                self.assertNotIn("thread/resume", [method for method, _ in self.calls])
        host = self.make_host(self.rpc, authorize_effect=authorize)
        with self.assertRaises(AnswerError):
            host.create_reviewer()
        self.assertNotIn("thread/start", [method for method, _ in self.calls])
        self.assertEqual(host.observe(self.thread, self.turn, self.digest)["terminal"], "completed")

    def test_intervening_turn_blocks_initial_request_on_fresh_and_recovered_chats(self):
        for fresh in (True, False):
            with self.subTest(fresh=fresh):
                self.calls.clear()
                self.empty = True
                def race(method, params):
                    result = self.rpc(method, params)
                    if method in ("thread/start", "thread/resume"):
                        self.empty = False
                    return result
                host = self.make_host(race)
                reviewer = host.create_reviewer() if fresh else self.thread
                with self.assertRaises(AnswerError):
                    host.start_review(reviewer, self.request)
                self.assertEqual(self.calls[-1][0], "thread/turns/list")
                self.assertNotIn("turn/start", [method for method, _ in self.calls])

    def test_unclear_history_at_initial_boundary_never_authorizes_send(self):
        for error, count in ((AnswerError("collection_unavailable", reason="transport_unavailable"), 1),
                             (ConnectionError(), 1), (TimeoutError(), 2)):
            with self.subTest(error=type(error).__name__):
                self.calls.clear()
                def unavailable(method, params):
                    reply = self.rpc(method, params)
                    if method == "thread/turns/list":
                        raise error
                    return reply
                host = self.make_host(unavailable)
                reviewer = host.create_reviewer()
                with self.assertRaises(api.ReviewDispatchRefused) as refused:
                    host.start_review(reviewer, self.request)
                self.assertEqual(refused.exception.failure, {
                    "class": "collection_unavailable", "field": None, "reason": "transport_unavailable"})
                self.assertEqual([method for method, _ in self.calls],
                                 ["thread/start", "thread/read"] + ["thread/turns/list"] * count)

    def test_timeout_retries_only_the_same_pre_dispatch_read_under_current_authority(self):
        reads = ["thread/read", "thread/turns/list"]
        for fresh in (True, False):
            expected = (["thread/start"] if fresh else [*reads, "thread/resume"]) + reads + ["turn/start"]
            for index, method in enumerate(expected):
                if method not in reads:
                    continue
                for timeouts in (1, 2):
                    with self.subTest(fresh=fresh, index=index, timeouts=timeouts):
                        self.empty = True
                        self.calls.clear()
                        self.authorize_read.reset_mock()
                        def exchange(action, params):
                            reply = self.rpc(action, params)
                            if index < len(self.calls) <= index + timeouts:
                                self.assertEqual(action, method)
                                raise api._HistoryReadTimeout("collection_unavailable", reason="transport_unavailable")
                            return reply
                        host = self.make_host(exchange)
                        reviewer = host.create_reviewer() if fresh else self.thread
                        if timeouts == 1:
                            self.assertEqual(host.start_review(reviewer, self.request), self.turn)
                            actual = expected[:index] + [method] + expected[index:]
                        else:
                            with self.assertRaises(api.ReviewDispatchRefused) as refused:
                                host.start_review(reviewer, self.request)
                            self.assertEqual(refused.exception.failure["reason"], "transport_unavailable")
                            actual = expected[:index] + [method, method]
                        self.assertEqual([m for m, _ in self.calls], actual)
                        self.assertEqual(self.calls[index], self.calls[index + 1])
                        self.assertEqual(self.authorize_read.call_count, sum(m in reads for m in actual))

    def test_collection_permission_withdrawn_after_timed_out_read_prevents_its_retry(self):
        def exchange(method, params):
            self.calls.append((method, params))
            self.authorize_read.side_effect = AnswerError("collection_unavailable", reason="incomplete")
            raise api._HistoryReadTimeout("collection_unavailable", reason="transport_unavailable")
        host = self.make_host(exchange)
        with self.assertRaises(api.ReviewDispatchRefused) as refused:
            host.start_review(self.thread, self.request)
        self.assertEqual(refused.exception.failure["reason"], "incomplete")
        self.assertEqual([m for m, _ in self.calls], ["thread/read"])
        self.assertEqual(self.authorize_read.call_count, 2)

    def test_first_turn_uses_the_current_stdio_reply_after_a_late_empty_reply(self):
        for occupied in (True, False):
            with self.subTest(occupied=occupied):
                child = mock.Mock()
                child._message.side_effect = [
                    {"id": 1, "result": {"codexHome": str(self.root)}},
                    {"id": 2, "result": self.options},
                    {"id": 3, "result": {"thread": self.meta}},
                    api.relay.RelayError(response_reason="response_timeout"),
                    {"id": 4, "result": {"data": [], "nextCursor": None}},
                    {"id": 5, "result": {"data": [dict(id=self.turn)] if occupied else [], "nextCursor": None}},
                    {"id": 6, "result": {"turn": {"id": self.turn, "status": "inProgress", "error": None}}},
                ]
                with (mock.patch.object(api.item_reader, "installed_runtime", return_value=self.root / "codex.exe"),
                      mock.patch.object(api, "_WorkerSession", return_value=child),
                      api.open_worker_review_host(self.root, self.root, stopped=lambda: False,
                                                  authorize_read=self.authorize_read) as host):
                    reviewer = host.create_reviewer()
                    expected = ["initialize", "initialized", "thread/start", "thread/read",
                                "thread/turns/list", "thread/turns/list"]
                    if occupied:
                        with self.assertRaises(api.ReviewDispatchRefused) as refused:
                            host.start_review(reviewer, self.request)
                        self.assertEqual(refused.exception.failure["class"], "binding_mismatch")
                    else:
                        self.assertEqual(host.start_review(reviewer, self.request), self.turn)
                        expected.append("turn/start")
                requests = [json.loads(call.args[0]) for call in child.send.call_args_list]
                self.assertEqual([request["method"] for request in requests], expected)
                self.assertEqual(requests[4]["params"], requests[5]["params"])

    def test_first_turn_and_resume_recheck_emptiness_after_each_reservation_wait(self):
        reads = ["thread/read", "thread/turns/list"]
        for fresh in (True, False):
            for occupied in (True, False):
                with self.subTest(fresh=fresh, occupied=occupied):
                    self.empty = True
                    self.calls.clear()
                    waits = 0
                    def authorize():
                        nonlocal waits
                        if not self.calls or waits >= 2:
                            return False
                        waits += 1
                        if waits == 2 and occupied:
                            self.empty = False
                        return True
                    host = self.make_host(self.rpc, authorize_effect=authorize)
                    reviewer = host.create_reviewer() if fresh else self.thread
                    expected = (["thread/start"] if fresh else []) + reads * 3
                    if occupied:
                        with self.assertRaises(api.ReviewDispatchRefused) as refused:
                            host.start_review(reviewer, self.request)
                        self.assertEqual(refused.exception.failure["class"], "binding_mismatch")
                    else:
                        self.assertEqual(host.start_review(reviewer, self.request), self.turn)
                        if not fresh:
                            expected += ["thread/resume", *reads]
                        expected.append("turn/start")
                    self.assertEqual(waits, 2)
                    self.assertEqual([m for m, _ in self.calls], expected)

    def test_uncertain_host_effect_is_never_retried_or_reported_as_unsent(self):
        for effect in ("thread/start", "thread/resume", "turn/start"):
            with self.subTest(effect=effect):
                self.calls.clear()
                self.empty = True
                def exchange(method, params):
                    reply = self.rpc(method, params)
                    if method == effect:
                        raise AnswerError("collection_unavailable", reason="transport_unavailable")
                    return reply
                host = self.make_host(exchange)
                with self.assertRaises(AnswerError) as unknown:
                    if effect == "thread/start":
                        host.create_reviewer()
                    else:
                        host.start_review(self.thread, self.request)
                self.assertNotIsInstance(unknown.exception, api.ReviewDispatchRefused)
                methods = [m for m, _ in self.calls]
                self.assertEqual(methods.count(effect), 1)
                self.assertEqual(methods[-1], effect)

    def test_observation_timeout_is_left_to_the_collection_owner(self):
        def exchange(method, params):
            self.calls.append((method, params))
            raise api._HistoryReadTimeout("collection_unavailable", reason="transport_unavailable")
        with self.assertRaises(api._HistoryReadTimeout):
            self.make_host(exchange).observe(self.thread, self.turn, self.digest)
        self.assertEqual([m for m, _ in self.calls], ["thread/read"])

    def test_pre_dispatch_revocation_stops_at_each_fresh_and_recovered_history_boundary(self):
        reads = ["thread/read", "thread/turns/list"]
        self.empty = True
        for fresh in (True, False):
            expected = (["thread/start"] if fresh else [*reads, "thread/resume"]) + reads + ["turn/start"]
            for legacy_before_first in (True, False):
                for cut in range(1 if fresh else 0, len(expected)):
                    with self.subTest(fresh=fresh, legacy_before_first=legacy_before_first, cut=cut):
                        self.calls.clear()
                        checks = []
                        def authorize_read():
                            checks.append("read")
                            if len(self.calls) >= cut:
                                raise AnswerError("collection_unavailable", reason="incomplete")
                        def authorize_effect():
                            checks.append("effect")
                            if len(self.calls) >= cut:
                                raise api.ReviewDispatchRefused("collection_unavailable", reason="incomplete")
                        def exchange(method, params):
                            result = self.rpc(method, params)
                            if legacy_before_first and method == "thread/turns/list":
                                raise api._BeforeFirstMessage("collection_unavailable", reason="incomplete")
                            return result
                        host = api.WorkerReviewerHost(self.root, exchange, authorize_read=authorize_read,
                                                      authorize_effect=authorize_effect)
                        reviewer = host.create_reviewer() if fresh else self.thread
                        with self.assertRaises(api.ReviewDispatchRefused) as denied:
                            host.start_review(reviewer, self.request)
                        self.assertEqual(denied.exception.failure["class"], "collection_unavailable")
                        self.assertEqual([method for method, _ in self.calls], expected[:cut])
                        self.assertEqual(checks, ["read" if method in reads else "effect"
                                                  for method in expected[:cut + 1]])

    def test_initial_history_recognizes_only_host_evidence_for_the_requested_id(self):
        before = (f"thread {self.thread} is not materialized yet; thread/turns/list "
                  "is unavailable before first user message")
        exact = dict(code=-32600, message=before)
        for error, allowed in ((exact, True), (dict(exact, data=None), False), (dict(exact, code=-32601), False),
                (dict(exact, message=before.replace(self.thread, self.turn)), False),
                (dict(code=-32601, message="list_turns is not supported yet"), False),
                (dict(code=-32600, message="unknown thread"), False)):
            child = mock.Mock()
            child.close.return_value = True
            child._message.side_effect = [
                {"id":1, "result":{"codexHome":str(self.root)}},
                {"id":2, "result":{"thread":self.meta}},
                {"id":3, "error":error}]
            with (self.subTest(error=error),
                  mock.patch.object(api.item_reader, "installed_runtime", return_value=self.root/"codex.exe"),
                  mock.patch.object(api, "_WorkerSession", return_value=child),
                  api.open_worker_review_host(self.root, self.root, authorize_read=self.authorize_read, stopped=lambda:False) as host):
                if allowed:
                    host._require_empty(self.thread)
                else:
                    with self.assertRaises(AnswerError):
                        host._require_empty(self.thread)

    def test_conflict_after_last_page_or_changed_turn_rejects_answer(self):
        def tail_changed(method, params):
            if method == "thread/items/list" and isinstance(params["cursor"], dict):
                return dict(data=[dict(turnId=self.turn,item=dict(self.final,id="extra"))], nextCursor=None)
            return self.rpc(method, params)
        with self.assertRaises(AnswerError):
            self.make_host(tail_changed).observe(self.thread,self.turn,self.digest)
        def turn_changed(method, params):
            reply = self.rpc(method, params)
            if method == "thread/items/list" and isinstance(params["cursor"], dict):
                self.extra_turn = dict(id=str(uuid4()))
            return reply
        with self.assertRaises(AnswerError):
            self.make_host(turn_changed).observe(self.thread,self.turn,self.digest)

    def test_nonterminal_incomplete_and_changed_turns(self):
        self.status = "inProgress"
        with self.assertRaises(AnswerTurnInProgress) as caught:
            self.host.observe(self.thread, self.turn, self.digest)
        self.assertEqual(caught.exception.turn_id, self.turn)
        for status in ("failed","interrupted"):
            with self.subTest(status=status), self.assertRaises(AnswerError):
                self.status = status
                self.host.observe(self.thread, self.turn, self.digest)
        self.status = "completed"
        self.final["truncated"] = True
        with self.assertRaises(AnswerError):
            self.host.observe(self.thread, self.turn, self.digest)
        del self.final["truncated"]
        self.extra_turn = dict(id=str(uuid4()))
        with self.assertRaises(AnswerError):
            self.host.observe(self.thread, self.turn, self.digest)

    def test_wrong_request_additional_input_and_conflicting_finals(self):
        for pages, digest in [
            ([[self.source],[self.final]], "sha256:" + "c"*64),
            ([[self.source],[dict(self.source,id="user-2"),self.final]],self.digest),
            ([[self.source],[self.final,dict(self.final,id="other")]],self.digest),
            ([[self.source],[dict(self.final,id=self.source["id"])]],self.digest),
            ([[dict(self.source,content=self.source["content"]+[{"type":"image","url":"about:blank"}])],[self.final]],self.digest),
            ([[self.final],[self.source]],self.digest),
        ]:
            with self.subTest(digest=digest, pages=pages), self.assertRaises(AnswerError):
                self.pages = pages
                self.host.observe(self.thread, self.turn, digest)

    def test_session_drops_unsolicited_progress_and_refuses_approval(self):
        session = object.__new__(api._WorkerSession)
        session.messages = queue.Queue(1)
        session.failed = threading.Event()
        session.failure_reason = None
        session.failure_lock = threading.Lock()
        session.response_bytes = api.relay.MAX_READ_RESPONSE_BYTES
        for _ in range(100):
            session._publish(b'{"method":"item/agentMessage/delta","params":{"delta":"private"},"emittedAtMs":123}\n')
        self.assertTrue(session.messages.empty())
        self.assertFalse(session.failed.is_set())
        response = b'{"id":4,"result":{}}\n'
        session._publish(response)
        self.assertEqual(session.messages.get_nowait(), response)
        session._publish(b'{"id":5,"method":"item/commandExecution/requestApproval","params":{}}\n')
        self.assertEqual(session.failure_reason, "server_request_unsupported")

    def test_session_initialization_checks_home_and_closes(self):
        child = mock.Mock()
        child._message.return_value = {"id":1,"result":{"codexHome":str(self.root.parent)}}
        child.close.return_value = True
        with (mock.patch.object(api.item_reader,"installed_runtime", return_value=self.root/"codex.exe"),
              mock.patch.object(api, "_WorkerSession", return_value=child)):
            with self.assertRaises(AnswerError):
                with api.open_worker_review_host(self.root, self.root, authorize_read=self.authorize_read, stopped=lambda: False):
                    self.fail("different home")
        child.close.assert_called_once_with()
        first = json.loads(child.send.call_args.args[0])
        self.assertEqual(first["method"], "initialize")

    def test_stdio_read_ignores_only_the_late_reply_to_an_expired_request(self):
        child = mock.Mock()
        child._message.side_effect = [
            {"id": 1, "result": {"codexHome": str(self.root)}},
            api.relay.RelayError(response_reason="response_timeout"),
            {"id": 2, "result": {"value": "expired"}},
            {"id": 3, "result": {"value": "current"}},
            {"id": 2, "result": {"value": "duplicate"}},
        ]
        with (mock.patch.object(api.item_reader, "installed_runtime", return_value=self.root / "codex.exe"),
              mock.patch.object(api, "_WorkerSession", return_value=child),
              api.open_worker_review_host(self.root, self.root, stopped=lambda: False,
                                          authorize_read=self.authorize_read) as host):
            params = {"threadId": self.thread, "includeTurns": False}
            with self.assertRaises(api._HistoryReadTimeout):
                host._read("thread/read", params)
            self.assertEqual(host._read("thread/read", params), {"value": "current"})
            with self.assertRaises(AnswerError) as duplicate:
                host._read("thread/read", params)
            self.assertNotIsInstance(duplicate.exception, api._HistoryReadTimeout)
        self.assertEqual([json.loads(c.args[0])["method"] for c in child.send.call_args_list],
                         ["initialize", "initialized", "thread/read", "thread/read", "thread/read"])

    def test_stdio_effect_timeout_preserves_its_unknown_result_and_next_request_identity(self):
        child = mock.Mock()
        child._message.side_effect = [
            {"id": 1, "result": {"codexHome": str(self.root)}},
            api.relay.RelayError(response_reason="response_timeout"),
            {"id": 2, "result": self.options},
            {"id": 3, "result": {"thread": self.meta}},
        ]
        with (mock.patch.object(api.item_reader, "installed_runtime", return_value=self.root / "codex.exe"),
              mock.patch.object(api, "_WorkerSession", return_value=child),
              api.open_worker_review_host(self.root, self.root, stopped=lambda: False,
                                          authorize_read=self.authorize_read) as host):
            with self.assertRaises(AnswerError) as lost:
                host.create_reviewer()
            self.assertNotIsInstance(lost.exception, (api._HistoryReadTimeout, api.ReviewDispatchRefused))
            self.assertEqual(host._read("thread/read", {"threadId": self.thread}), {"thread": self.meta})
        self.assertEqual([json.loads(c.args[0])["method"] for c in child.send.call_args_list],
                         ["initialize", "initialized", "thread/start", "thread/read"])

    def test_incomplete_stdio_write_prevents_another_dispatch_on_that_stream(self):
        child = mock.Mock()
        child._message.return_value = {"id": 1, "result": {"codexHome": str(self.root)}}
        child.send.side_effect = [None, None, api.relay.RelayError(response_reason="response_timeout")]
        with (mock.patch.object(api.item_reader, "installed_runtime", return_value=self.root / "codex.exe"),
              mock.patch.object(api, "_WorkerSession", return_value=child),
              api.open_worker_review_host(self.root, self.root, stopped=lambda: False,
                                          authorize_read=self.authorize_read) as host):
            with self.assertRaises(AnswerError) as lost:
                host.create_reviewer()
            self.assertNotIsInstance(lost.exception, api.ReviewDispatchRefused)
            with self.assertRaises(api.ReviewDispatchRefused):
                host.create_reviewer()
        self.assertEqual(child.send.call_count, 3)
