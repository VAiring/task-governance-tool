"""Closed pre-review failure delivery through an offline public-MCP peer."""

import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from tests import test_review_wait_host as fixture
from task_governance_tool.review_wait_runtime import review_wait_mcp_relay as protocol
from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
from task_governance_tool.review_wait_runtime.review_wait_host import HostAdapterError


PARENT, ORIGIN, PROBE, RECEIVED = fixture.PARENT, fixture.TURN, fixture.OTHER, fixture.CHILD
BASIS = dict(parent_thread_id=PARENT, task_id="tg_task_1111111111111111", target_generation=2,
             target_value="sha256:" + "a" * 64, target_base_revision="b" * 40,
             reason="verification_failed")


def make_host(metadata=None):
    return DelegatedVerificationHost(metadata=fixture.META if metadata is None else metadata,
        codex_home=Path.cwd(), confirmed_timezone="UTC", timezone_source="host_os", command=["offline-peer"])


def open_parent(host):
    with mock.patch.object(host, "_json_call", return_value=fixture.dispatch_result()):
        host.require_active_parent()


def peer(value):
    return fixture.DirectProbeTests.child({"content": [{"type": "text", "text": json.dumps(value)}], "isError": False})


class DelegatedVerificationHostTests(unittest.TestCase):
    def test_registered_repair_proof_uses_the_body_chosen_for_parent_visibility(self):
        basis = SimpleNamespace(task_id=BASIS["task_id"], contract_revision=1, target_generation=2,
            target_base_revision=BASIS["target_base_revision"], target_value=BASIS["target_value"])
        offer = SimpleNamespace(basis=basis, parent_id=PARENT, auto_finalize=True, notification_id=PROBE, reviewers=2)
        target = {**vars(basis), "target_kind": "git_snapshot"}
        del target["task_id"]
        first, second = ["tg_review_receipt_" + digit * 16 for digit in "ab"]
        receipts = [dict(review_receipt_id=first, judgment_state="effective", verdict="changes_requested"),
                    dict(review_receipt_id=second, judgment_state="effective", verdict="pass")]
        evidence = dict(counts={"changes_requested_current_generation": 1}, current_receipts=receipts)
        report = dict(task_id=basis.task_id, target=target, reviews=evidence, stages={"registration": "succeeded"},
            registered_receipt_ids=[first, second], observed_registered_receipt_ids=[first, second])
        host = make_host()
        open_parent(host)
        self.assertEqual(host.prepare_finalization(offer, report), (first, second))
        for updates in ({"recorded_work": "😀" * 11000}, {"recorded_work": "日" * 90000},
                        {"observed_registered_receipt_ids": [first]},
                        {"reviews": {**evidence, "current_receipts": [dict(receipts[0], judgment_state="superseded")]}}):
            with self.subTest(fields=tuple(updates)):
                self.assertEqual(host.prepare_finalization(offer, {**report, **updates}), ())

    def test_live_integrated_receipt_requires_the_exact_event_and_its_utf16_length(self):
        basis = SimpleNamespace(task_id=BASIS["task_id"], contract_revision=1, target_generation=2,
            target_base_revision=BASIS["target_base_revision"], target_value=BASIS["target_value"])
        offer = SimpleNamespace(basis=basis, parent_id=PARENT, auto_finalize=True, notification_id=PROBE, reviewers=2)
        target = {**vars(basis), "target_kind": "git_snapshot"}
        del target["task_id"]
        report = dict(task_id=basis.task_id, target=target, recorded_work="😀" * 11000)
        host = make_host()
        open_parent(host)
        host.prepare_finalization(offer, report)
        maximum = host._receipt_read_limit(PROBE)
        envelope, expected = host._receipt_frame(PROBE)
        if ord(expected.encode("utf-16-le")[:maximum * 2].decode("utf-16-le", "surrogatepass")[-1]) != 0xD83D:
            report["recorded_work"] = "a" + report["recorded_work"]
            host.prepare_finalization(offer, report)
            envelope, expected = host._receipt_frame(PROBE)
        transport = fixture.DirectProbeTests.child({"content": [], "isError": False})
        with mock.patch.object(protocol, "_ChildSession", return_value=transport) as send:
            self.assertEqual(host.send_direct_probe(PROBE), "accepted")
            send.assert_called_once()
        encoded = expected.encode("utf-16-le")
        prefix = encoded[:maximum * 2].decode("utf-16-le", "surrogatepass")
        self.assertEqual(ord(prefix[-1]), 0xD83D)  # The host can split a surrogate pair at the cap.
        shortened = {"truncated": True, "text": prefix, "originalChars": len(encoded) // 2}
        event = {"type": "functionCallOutput", "namespace": "codex_app", "name": "send_message_to_thread"}

        for name, output, parent, cursor, result in (
                ("complete", {"truncated": False, "text": expected}, PARENT, "earlier", RECEIVED),
                ("shortened", shortened, PARENT, "earlier", RECEIVED),
                ("wrong length", {**shortened, "originalChars": shortened["originalChars"] - 1}, PARENT, "earlier", None),
                ("wrong prefix", {**shortened, "text": prefix[:-2] + "z" + prefix[-1]}, PARENT, "earlier", None),
                ("missing header", {**shortened, "text": envelope + prefix[:maximum - len(envelope)]}, PARENT, "earlier", None),
                ("wrong parent", shortened, RECEIVED, "earlier", None),
                ("missing fence", shortened, PARENT, None, None)):
            with self.subTest(name=name):
                received = fixture.dispatch_result(turn_id=RECEIVED, cursor=cursor)
                received["thread"]["id"] = parent
                received["turns"][0]["items"] = [{**event, "output": output}]
                with mock.patch.object(protocol, "_ChildSession",
                        side_effect=[peer(received), peer(fixture.dispatch_result())]):
                    if parent != PARENT:
                        with self.assertRaises(HostAdapterError):
                            host.observe_receipt(PROBE, ORIGIN)
                    else:
                        self.assertEqual(host.observe_receipt(PROBE, ORIGIN), result)

        restarted = make_host()
        open_parent(restarted)
        restarted.prepare_finalization(offer, report)
        with mock.patch.object(protocol, "_ChildSession") as calls:
            self.assertIsNone(restarted.observe_receipt(PROBE, ORIGIN))
            calls.assert_not_called()
        self.assertEqual(json.loads(transport.send.call_args.args[0])["params"]["arguments"]["prompt"],
                         host._direct_prompt(PROBE))

    def test_integrated_report_uses_the_same_parent_target_and_one_send(self):
        host = make_host()
        basis = SimpleNamespace(task_id=BASIS["task_id"], contract_revision=1, target_generation=2,
                                target_base_revision=BASIS["target_base_revision"], target_value=BASIS["target_value"])
        offer = SimpleNamespace(basis=basis, parent_id=PARENT, auto_finalize=True, notification_id=PROBE, reviewers=2)
        target = dict(contract_revision=1, target_generation=2, target_base_revision=basis.target_base_revision,
                      target_value=basis.target_value, target_kind="git_snapshot")
        report = dict(task_id=basis.task_id, target=target, status="completed", task_status="done",
                      commit_id="d" * 40, maintenance_warnings=["test warning"])
        with self.assertRaises(HostAdapterError):
            host.prepare_finalization(offer, report)
        open_parent(host)
        for mismatch in ({"target": {**target, "target_generation": 3}}, {"task_id": "tg_task_2222222222222222"},
                         {"continuation_id": "tg_review_continuation_1111111111111111"}):
            with self.subTest(mismatch=mismatch), self.assertRaises(HostAdapterError):
                host.prepare_finalization(offer, {**report, **mismatch})
        guidance = "原因と本来満たすべき条件"
        blocked = dict(task_id=basis.task_id, target=target, status="attention_required", task_status="in_progress",
                       reviews={"counts": {"changes_requested_current_generation": 2}})
        host.prepare_finalization(offer, blocked)
        self.assertEqual(host._direct_prompt(PROBE).count(guidance), 1)
        host.prepare_finalization(offer, report)
        message = host._direct_prompt(PROBE)
        self.assertNotIn(guidance, message)
        identity, body = message.splitlines()[1:3]
        self.assertEqual(json.loads(identity.split(": ", 1)[1])["target"], target)
        payload = json.loads(body)
        self.assertEqual({key: payload[key] for key in report}, report)
        self.assertEqual(payload["delivery"]["source_body"], "complete")
        self.assertEqual(host._receipt_read_limit(PROBE), 20000)
        with mock.patch.object(protocol, "_ChildSession",
                return_value=fixture.DirectProbeTests.child({"content": [], "isError": False})) as transport:
            self.assertEqual(host.send_direct_probe(PROBE), "accepted")
            with self.assertRaises(HostAdapterError):
                host.prepare_finalization(offer, report)
            with self.assertRaises(HostAdapterError):
                host.send_direct_probe(PROBE)
            transport.assert_called_once()

    def test_full_and_compact_reports_use_issued_originals_or_current_native_judgments(self):
        basis = SimpleNamespace(task_id=BASIS["task_id"], contract_revision=1, target_generation=2,
            target_base_revision=BASIS["target_base_revision"], target_value=BASIS["target_value"])
        offer = SimpleNamespace(basis=basis, parent_id=PARENT, auto_finalize=True, notification_id=PROBE, reviewers=1)
        target = {**vars(basis), "target_kind": "git_snapshot"}
        del target["task_id"]
        original = dict(status="available", review=dict(reviewer="worker-a", kind="independent",
                                                       verdict="changes_requested"))
        for compact in (False, True):
            for issued, registered, expected in (((), False, False), (("worker-a",), False, True),
                                                 (("worker-b",), False, False), ((), True, True)):
                with self.subTest(compact=compact, issued=issued, registered=registered):
                    host = make_host()
                    open_parent(host)
                    receipt_ids = ["tg_review_receipt_" + "a" * 16] if registered else []
                    report = dict(task_id=basis.task_id, target=target, originals=[original],
                        registered_receipt_ids=receipt_ids, observed_registered_receipt_ids=receipt_ids,
                        stages={"registration": "succeeded" if registered else "not_started"},
                        reviews={"counts": {"changes_requested_current_generation": int(registered)}, "current_receipts": []},
                        recorded_work="日" * 90000 if compact else "")
                    host.prepare_finalization(offer, report, issued_reviewers=issued)
                    prompt = host._direct_prompt(PROBE)
                    self.assertEqual("修正結果を確かめてから再レビュー" in prompt, expected)
                    body = json.loads(prompt.splitlines()[2])
                    self.assertEqual(body["delivery"]["source_body"], "incomplete" if compact else "complete")
                    self.assertEqual(body["registered_receipt_ids"], receipt_ids)
                    self.assertEqual("reviews" in body, not compact)
                    self.assertEqual(body["delivery"]["receipt_scope"], "notification_correlation_only")

    def test_intake_requires_the_actual_active_calling_turn(self):
        for metadata in ({}, {"threadId": PARENT}, {**fixture.META, "openai/threadId": RECEIVED}):
            with self.subTest(metadata=metadata), self.assertRaises(HostAdapterError):
                make_host(metadata)
        host = make_host()
        with self.assertRaises(HostAdapterError):
            host.prepare_failure(PROBE, **BASIS)
        for change in ({"turn_id": RECEIVED}, {"status": "idle"}, {"thread_id": RECEIVED}):
            value = fixture.dispatch_result(turn_id=change.get("turn_id", ORIGIN))
            value["thread"].update(id=change.get("thread_id", PARENT), status={"type": change.get("status", "active")})
            with self.subTest(change=change), mock.patch.object(host, "_json_call", return_value=value):
                with self.assertRaises(HostAdapterError):
                    host.require_active_parent()
        open_parent(host)
        with self.assertRaises(HostAdapterError):
            host.prepare_failure(PROBE, **{**BASIS, "parent_thread_id": RECEIVED})

    def test_slot_notice_keeps_issue_and_action_with_or_without_repair_basis(self):
        issues = [{"slot": 1, "reason": "format_invalid"}]
        for has_basis in (False, True):
            host = make_host()
            open_parent(host)
            host.prepare_failure(PROBE, **{**BASIS, "reason": "review_answer_attention"},
                                 review_issues=issues, repair_guidance=has_basis)
            notice = json.loads(host._direct_prompt(PROBE).splitlines()[1])
            self.assertEqual(notice["review_issues"], issues)
            self.assertIn("枠1", notice["next_action"])
            self.assertEqual("修正結果を確かめてから再レビュー" in notice["next_action"], has_basis)
            self.assertNotIn("registered_receipt_ids", notice)

    def test_only_an_immutable_closed_failure_can_be_prepared(self):
        host = make_host()
        open_parent(host)
        for field, value in (("task_id", "free text"), ("target_generation", True),
                             ("target_value", "other"), ("target_base_revision", "other"), ("reason", "arbitrary")):
            with self.subTest(field=field), self.assertRaises(HostAdapterError):
                host.prepare_failure(PROBE, **{**BASIS, field: value})
        host.prepare_failure(PROBE, **BASIS)
        host.prepare_failure(PROBE, **BASIS)
        with self.assertRaises(HostAdapterError):
            host.prepare_failure(PROBE, **{**BASIS, "reason": "target_changed"})
        with self.assertRaises(HostAdapterError):
            host.prepare_failure(ORIGIN, **BASIS)

    def test_only_proven_prelaunch_notices_offer_manual_verification(self):
        from task_governance_tool.delegated_verification_repository import FAILURE_REASONS

        for reason in FAILURE_REASONS:
            with self.subTest(reason=reason):
                host = make_host()
                open_parent(host)
                host.prepare_failure(PROBE, **{**BASIS, "reason": reason})
                message = host._direct_prompt(PROBE)
                self.assertIn("自動レビューの起動は0件", message)
                notice = json.loads(message.split("\n", 1)[1])
                self.assertEqual((notice["reason"], notice["parent_thread_id"]), (reason, PARENT))
                confirmed_no_launch = reason in {"runtime_unavailable", "process_setup_failed"}
                self.assertEqual("手動で検証" in notice["next_action"], confirmed_no_launch)
                self.assertEqual("Verification Receipt" in notice["next_action"], confirmed_no_launch)

    def test_one_send_and_exact_post_fence_receipt_use_original_parent_metadata(self):
        host = make_host()
        active = peer(fixture.dispatch_result())
        transport = fixture.DirectProbeTests.child({"content": [], "isError": False})
        with mock.patch.object(protocol, "_ChildSession", side_effect=[active, transport]) as launch:
            host.require_active_parent()
            host.prepare_failure(PROBE, **BASIS)
            self.assertEqual(host.send_direct_probe(PROBE), "accepted")
            with self.assertRaises(HostAdapterError):
                host.send_direct_probe(PROBE)
            self.assertEqual(launch.call_count, 2)
        sent = json.loads(transport.send.call_args.args[0])["params"]
        self.assertEqual((sent["name"], sent["_meta"], sent["arguments"]["threadId"]),
                         ("send_message_to_thread", fixture.META, PARENT))
        message = sent["arguments"]["prompt"]
        body = json.loads(message.split("\n", 1)[1])
        self.assertEqual((body["notification_id"], body["task_id"], body["target"]["target_generation"],
                          body["reason"], body["status"]),
                         (PROBE, BASIS["task_id"], 2, "verification_failed", "attention_required"))
        received = fixture.dispatch_result(turn_id=RECEIVED, cursor="earlier")
        event = {"type": "functionCallOutput", "namespace": "codex_app", "name": "send_message_to_thread",
                 "output": {"truncated": False, "text": f"<codex_delegation>\n  <source_thread_id>{PARENT}</source_thread_id>\n  <input>{message}</input>\n</codex_delegation>"}}
        fence = fixture.dispatch_result()
        for candidate, match in ((event, RECEIVED), ({**event, "type": "userMessage"}, None),
                                 ({**event, "output": {**event["output"], "text": message}}, None),
                                 ({**event, "output": {**event["output"], "truncated": True}}, None)):
            received["turns"][0]["items"] = [candidate]
            with self.subTest(match=match), mock.patch.object(protocol, "_ChildSession",
                    side_effect=[peer(received), peer(fence)]):
                self.assertEqual(host.observe_receipt(PROBE, ORIGIN), match)

    def test_no_other_recipient_operation_or_content_reaches_transport(self):
        host = make_host()
        open_parent(host)
        host.prepare_failure(PROBE, **BASIS)
        with mock.patch.object(protocol, "_ChildSession") as launch:
            for operation, arguments in (
                ("send_message_to_thread", {"threadId": PARENT, "hostId": "local", "prompt": "arbitrary"}),
                ("send_message_to_thread", {"threadId": RECEIVED, "hostId": "local", "prompt": host._direct_prompt(PROBE)}),
                ("automation_update", {"threadId": PARENT, "hostId": "local"}),
                ("read_thread", {"threadId": RECEIVED, "hostId": "local", "turnLimit": 1, "includeOutputs": False,
                                 "maxOutputCharsPerItem": 1}),
                ("read_thread", {"threadId": PARENT, "hostId": "local", "turnLimit": 10, "includeOutputs": True,
                                 "maxOutputCharsPerItem": 20000})):
                with self.subTest(operation=operation):
                    with self.assertRaises(HostAdapterError):
                        host._request(operation, arguments)
                    with self.assertRaises(HostAdapterError):
                        host._tool_call_bytes(operation, arguments)
            launch.assert_not_called()
