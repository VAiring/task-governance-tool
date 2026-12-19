"""Isolated protocol/configuration fixtures; never invoke real host operations."""

from __future__ import annotations

from dataclasses import asdict, replace
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from uuid import uuid4

from tools import review_wait_host as host


PARENT = "11111111-1111-4111-8111-111111111111"
CHILD = "22222222-2222-4222-8222-222222222222"
TURN = "33333333-3333-4333-8333-333333333333"
OTHER = "44444444-4444-4444-8444-444444444444"
META = {"threadId": PARENT, "turnId": TURN, "nested": {"preserved": [True, 7]}}
SECRET = "PRIVATE_BODY_MUST_NOT_ESCAPE"
AUTOMATION = "fixture-review-wait"
RULE = "FREQ=DAILY;BYHOUR=12;BYMINUTE=30;BYSECOND=0;COUNT=1"


def turn():
    return {"id": TURN, "status": "completed", "error": None,
            "startedAt": 1, "completedAt": 2, "durationMs": 1}


def read_result():
    return {"schemaVersion": 1, "thread": {"id": CHILD, "kind": "codex", "hostId": "local",
            "title": SECRET, "preview": SECRET, "cwd": SECRET, "createdAt": 1,
            "updatedAt": 2, "status": {"type": "notLoaded"}},
            "page": {"order": "newest_first", "limit": 1, "nextCursor": None, "hasMore": False},
            "turns": [{**turn(), "items": [{"type": "agentMessage", "text": SECRET}]}]}


def wait_result():
    return {"timedOut": False, "wake": {"reason": "turnCompleted", "turnId": TURN,
            "threadId": CHILD, "hostId": "local"},
            "polls": [{"schemaVersion": 1, "cursor": "fixture-cursor", "revision": 1,
                       "changed": True, "thread": {"id": CHILD, "hostId": "local",
                       "status": {"type": "idle"}}, "latestTurn": turn(),
                       "latestAssistantMessageId": "message", "latestAssistantMessage": {"text": SECRET},
                       "latestToolMarkerId": "tool", "latestToolMarker": {"arguments": SECRET}}]}


def config_values():
    return {"version": 1, "id": AUTOMATION, "kind": "heartbeat", "name": "Review fixture",
            "prompt": SECRET, "status": "ACTIVE", "rrule": RULE, "target_thread_id": PARENT,
            "created_at": 1, "updated_at": 2, "notification_policy": "failed_runs_only"}


def write_config(home: Path, values: dict) -> Path:
    path = home / "automations" / AUTOMATION / "automation.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(f"{key} = {json.dumps(value)}" for key, value in values.items()) + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def adapter(home, **changes):
    args = dict(metadata=copy.deepcopy(META), automation_id=AUTOMATION, codex_home=home,
                confirmed_timezone="Asia/Tokyo", timezone_source="host_node_intl",
                reviewer_ids=[CHILD], command=["unused-offline-peer"])
    args.update(changes)
    return host.PublicMcpHost(**args)


def dispatch_result(*pairs, turn_id=TURN, cursor=None):
    """Public structured parent activity, separate from child observations."""
    value = read_result()
    value["thread"].update(id=PARENT, status={"type": "active"})
    value["turns"][0].update(id=turn_id, status="inProgress" if turn_id == TURN else "completed",
        items=[{"type": "subAgentActivity", "id": f"dispatch-{index}", "kind": "started",
                "agentPath": path, "agentThreadId": child} for index, (path, child) in enumerate(pairs)])
    value["page"].update(nextCursor=cursor, hasMore=cursor is not None)
    return value


class ReviewerResolutionTests(unittest.TestCase):
    path = "/root/reviewer_one"
    second = "/root/reviewer_two"

    def resolve(self, references, responses):
        instance = adapter(Path("unused"), reviewer_ids=references)
        with mock.patch.object(instance, "_json_call", side_effect=responses) as call:
            result = instance.resolve_reviewer_ids()
        return result, call

    def test_normal_returned_handles_resolve_in_order_using_parent_dispatch_only(self):
        value = dispatch_result((self.path, CHILD), (self.second, OTHER))
        value["turns"][0]["items"][1]["kind"] = "interacted"
        result, call = self.resolve([self.second, self.path], [value, value])
        self.assertEqual((OTHER, CHILD), result)
        self.assertEqual(2, call.call_count)
        for args, kwargs in call.call_args_list:
            self.assertEqual(("read_thread", {"threadId": PARENT, "hostId": "local", "turnLimit": 1,
                "includeOutputs": False, "maxOutputCharsPerItem": 1}), args)
            self.assertGreater(kwargs["timeout"], 0)
            self.assertLessEqual(kwargs["timeout"], 20)
        self.assertNotIn(SECRET, repr(result))

    def test_uuid_route_needs_no_lookup_and_mixed_route_preserves_uuid(self):
        result, call = self.resolve([CHILD], [])
        self.assertEqual((CHILD,), result)
        call.assert_not_called()
        value = dispatch_result((self.path, OTHER))
        self.assertEqual((CHILD, OTHER), self.resolve([CHILD, self.path], [value, value])[0])

    def test_previous_turn_dispatch_uses_opaque_cursor_and_nearest_mapping(self):
        current = dispatch_result((self.path, CHILD), cursor="opaque-one")
        older = dispatch_result((self.path, PARENT), (self.second, OTHER), turn_id=OTHER)
        result, call = self.resolve([self.path, self.second], [current, older, current])
        self.assertEqual((CHILD, OTHER), result)
        self.assertEqual("opaque-one", call.call_args_list[1].args[1]["cursor"])
        self.assertNotIn("cursor", call.call_args_list[-1].args[1])

    def test_partial_current_items_cannot_select_current_or_older_reviewer(self):
        older = dispatch_result((self.path, OTHER), turn_id=OTHER)
        for reference in (self.path, self.second):
            with self.subTest(reference=reference):
                current = dispatch_result((reference, CHILD), cursor="older-turn")
                current["turns"][0]["nextItemCursor"] = "older-current-items"
                instance = adapter(Path("unused"), reviewer_ids=[self.path])
                with mock.patch.object(instance, "_json_call", side_effect=[current, older, current]) as call:
                    with self.assertRaisesRegex(host.HostAdapterError, "invalid_host_response"):
                        instance.resolve_reviewer_ids()
                    self.assertEqual(call.call_count, 2)
                    self.assertEqual(call.call_args.args[1]["itemCursor"], "older-current-items")
                    self.assertNotIn("cursor", call.call_args.args[1])
                with mock.patch.object(instance, "_json_call", return_value=current):
                    self.assertEqual(instance.read_parent(), host.ChildTurn(PARENT, TURN, "inProgress", "active"))

    def test_item_continuation_precedes_older_turn_and_final_read_checks_active_head(self):
        current = dispatch_result((self.path, CHILD), cursor="older-turn")
        current["turns"][0].update(nextItemCursor="older-items")
        tail = {"threadId": PARENT, "turnId": TURN, "nextItemCursor": None,
                "items": [{"type": "agentMessage", "id": "older-item"}]}
        older = dispatch_result((self.second, OTHER), turn_id=OTHER)
        head = dispatch_result((self.path, CHILD))
        head["turns"][0]["nextItemCursor"] = "older-items"
        responses = [current, tail, older, current, tail, head]
        result, call = self.resolve([self.second, self.path], responses)
        self.assertEqual(result, (OTHER, CHILD))
        self.assertEqual(call.call_args_list[1].args[1], {"threadId": PARENT, "hostId": "local",
            "includeOutputs": False, "maxOutputCharsPerItem": 1, "itemCursor": "older-items", "itemLimit": 100})
        self.assertEqual(call.call_args_list[2].args[1]["cursor"], "older-turn")
        self.assertEqual(call.call_args_list[-1].args[1]["itemLimit"], 100)
        advanced = copy.deepcopy(head)
        advanced_items = advanced["turns"][0]["items"]
        advanced_items.append({"type": "mcpToolCall", "id": "new-read"})
        self.assertEqual(self.resolve([self.second, self.path], responses[:-1] + [advanced])[0],
                         (OTHER, CHILD))
        advanced_items.append(dict(advanced_items[0], id="reassignment", agentThreadId=OTHER))
        with self.assertRaisesRegex(host.HostAdapterError, "reviewer_identity_ambiguous"):
            self.resolve([self.second, self.path], responses[:-1] + [advanced])
        for altered in (dict(head["turns"][0]["items"][0], agentThreadId=OTHER),
                        {"id": head["turns"][0]["items"][0]["id"], "type": "reasoning"}):
            changed = copy.deepcopy(head)
            changed["turns"][0]["items"] = [altered]
            with self.assertRaises(host.HostAdapterError):
                self.resolve([self.second, self.path], responses[:-1] + [changed])
        for change in ({"id": "newer-item"}, {"id": None}):
            moved = copy.deepcopy(head)
            moved["turns"][0]["items"][0].update(change)
            with self.assertRaises(host.HostAdapterError):
                self.resolve([self.second, self.path], responses[:-1] + [moved])

    def test_incomplete_or_conflicting_item_pages_cannot_publish_an_early_match(self):
        current = dispatch_result((self.path, CHILD))
        current["turns"][0]["nextItemCursor"] = "previous"
        activity = dict(current["turns"][0]["items"][0], id="separate", agentThreadId=OTHER)
        tail = {"threadId": PARENT, "turnId": TURN, "items": [activity], "nextItemCursor": None}
        for change in ({}, {"turnId": OTHER}, {"threadId": CHILD}, {"nextItemCursor": "previous"},
                       {"items": []}, {"items": current["turns"][0]["items"]}):
            instance = adapter(Path("unused"), reviewer_ids=[self.path])
            with self.subTest(change=change), mock.patch.object(instance, "_json_call",
                    side_effect=[current, dict(tail, **change)]) as call:
                with self.assertRaises(host.HostAdapterError):
                    instance.resolve_reviewer_ids()
                self.assertEqual(call.call_count, 2)
                self.assertEqual(instance.reviewer_ids, (self.path,))
                self.assertEqual(instance._validated_dispatch_pages, [])

    def test_item_page_budget_and_failure_preserve_unconfirmed_identity(self):
        current = dispatch_result((self.path, CHILD))
        current["turns"][0]["nextItemCursor"] = "0"
        tails = [dict(threadId=PARENT, turnId=TURN, items=[dict(type="reasoning", id=str(n))],
                      nextItemCursor=str(n + 1)) for n in range(host.MAX_REVIEWER_LOOKUP_PAGES - 1)]
        instance = adapter(Path("unused"), reviewer_ids=[self.path])
        with mock.patch.object(instance, "_json_call", side_effect=[current, *tails]) as call:
            with self.assertRaises(host.HostAdapterError):
                instance.resolve_reviewer_ids()
            self.assertEqual(call.call_count, host.MAX_REVIEWER_LOOKUP_PAGES)
        oversized = host.HostAdapterError("host_call_failed", operation="read_thread",
            boundary_reason="host_response_frame_limit", termination="confirmed")
        instance.item_reader = mock.Mock()
        with mock.patch.object(instance, "_json_call", side_effect=[current, oversized]):
            with self.assertRaises(host.HostAdapterError) as caught:
                instance.resolve_reviewer_ids()
        self.assertIs(caught.exception, oversized)
        instance.item_reader.assert_not_called()

    def test_ambiguous_same_turn_and_duplicate_resolved_aliases_fail(self):
        cases = [([self.path], dispatch_result((self.path, CHILD), (self.path, OTHER))),
                 ([self.path, self.second], dispatch_result((self.path, CHILD), (self.second, CHILD))),
                 ([CHILD, self.path], dispatch_result((self.path, CHILD))),
                 ([self.path], dispatch_result((self.path, PARENT)))]
        for refs, value in cases:
            with self.subTest(refs=refs), self.assertRaises(host.HostAdapterError):
                self.resolve(refs, [value])

    def test_unknown_completed_only_and_message_text_never_supply_identity(self):
        for kind in ("completed", "agentMessage", "missing"):
            value = dispatch_result((self.path, CHILD))
            value["turns"][0]["items"][0]["kind"] = kind
            value["turns"][0]["items"].append({"type": "agentMessage", "text":
                f"{self.path} -> {CHILD} {SECRET}"})
            with self.subTest(kind=kind), self.assertRaises(host.HostAdapterError) as caught:
                self.resolve([self.path], [value])
            self.assertEqual("reviewer_identity_unavailable", caught.exception.code)
            self.assertNotIn(SECRET, str(caught.exception))

    def test_misbound_malformed_and_changed_parent_records_fail_closed(self):
        mutations = [lambda v: v["thread"].update(id=OTHER),
                     lambda v: v["thread"].update(hostId="remote"),
                     lambda v: v["thread"].update(status={"type": "idle"}),
                     lambda v: v["turns"][0].update(id=OTHER),
                     lambda v: v["turns"][0]["items"][0].update(agentThreadId="made-up"),
                     lambda v: v["turns"][0]["items"][0].update(unexpected=SECRET)]
        for mutate in mutations:
            value = dispatch_result((self.path, CHILD))
            mutate(value)
            with self.subTest(mutate=mutate), self.assertRaises(host.HostAdapterError):
                self.resolve([self.path], [value])
        valid = dispatch_result((self.path, CHILD))
        for changed in (dispatch_result(), dispatch_result((self.path, CHILD), turn_id=OTHER),
                        dispatch_result((self.path, OTHER)),
                        dispatch_result((self.path, CHILD), (self.path, OTHER))):
            with self.subTest(changed=changed), self.assertRaises(host.HostAdapterError):
                self.resolve([self.path], [valid, changed])

    def test_bounded_pages_cycles_and_deadline_do_not_guess_or_retry(self):
        first = dispatch_result(cursor="cursor-one")
        repeated_cursor = dispatch_result(turn_id=OTHER, cursor="cursor-one")
        for responses in ([first, first], [first, repeated_cursor],
                          [dispatch_result(cursor="")]):
            with self.subTest(responses=responses), self.assertRaises(host.HostAdapterError):
                self.resolve([self.path], responses)
        pages = [first] + [dispatch_result(turn_id=str(uuid4()), cursor=f"cursor-{n}")
                          for n in range(1, host.MAX_REVIEWER_LOOKUP_PAGES)]
        instance = adapter(Path("unused"), reviewer_ids=[self.path])
        with mock.patch.object(instance, "_json_call", side_effect=pages) as call:
            with self.assertRaises(host.HostAdapterError):
                instance.resolve_reviewer_ids()
            self.assertEqual(host.MAX_REVIEWER_LOOKUP_PAGES, call.call_count)
        with mock.patch.object(host.time, "monotonic", side_effect=[0, 21]), \
                mock.patch.object(instance, "_json_call") as call:
            with self.assertRaises(host.HostAdapterError):
                instance.resolve_reviewer_ids()
            call.assert_not_called()
        with self.assertRaises(host.HostAdapterError) as caught:
            self.resolve([self.path], [host.HostAdapterError("host_call_failed")])
        self.assertEqual("host_call_failed", caught.exception.code)
        valid = dispatch_result((self.path, CHILD))
        with mock.patch.object(host.time, "monotonic", side_effect=[0, 1, 21]), \
                mock.patch.object(instance, "_json_call", return_value=valid) as call:
            with self.assertRaises(host.HostAdapterError):
                instance.resolve_reviewer_ids()
            call.assert_called_once()

    def test_invalid_input_and_unresolved_read_cannot_reach_host(self):
        for refs in ([self.path, self.path], ["reviewer_one"], ["/root"],
                     ["/root/../other"], ["/other/reviewer"], ["/root/" + "x" * 1024], [None]):
            with self.subTest(refs=refs), self.assertRaises(host.HostAdapterError):
                adapter(Path("unused"), reviewer_ids=refs)
        instance = adapter(Path("unused"), reviewer_ids=[self.path])
        with mock.patch.object(instance, "_json_call") as call:
            with self.assertRaises(host.HostAdapterError):
                instance.read_child(self.path)
            call.assert_not_called()


class ParserTests(unittest.TestCase):
    def test_read_and_wait_retain_only_latest_identity_and_observed_state(self):
        observed = host.parse_read_thread(read_result(), CHILD)
        self.assertEqual(asdict(observed), {"child_id": CHILD, "turn_id": TURN,
                                          "status": "completed", "thread_status": "notLoaded"})
        waited = host.parse_wait_threads(wait_result(), [CHILD])
        self.assertEqual(waited.turns[0].status, "completed")
        self.assertEqual(waited.cursors, ((CHILD, "fixture-cursor"),))
        self.assertNotIn(SECRET, repr(observed) + repr(waited))
        self.assertFalse(hasattr(observed, "terminal"))

    def test_historical_completed_turn_is_not_promoted_over_active_state(self):
        value = read_result()
        value["thread"]["status"] = {"type": "active", "activeFlags": ["waitingForApproval"]}
        result = host.parse_read_thread(value, CHILD)
        self.assertEqual((result.status, result.thread_status), ("completed", "active"))

    def test_wait_accepts_optional_boolean_cursor_reset_and_returns_new_cursor(self):
        for reset in (False, True):
            with self.subTest(reset=reset):
                value = wait_result()
                value["polls"][0].update(cursorReset=reset, cursor="replacement-cursor")
                waited = host.parse_wait_threads(value, [CHILD])
                self.assertEqual(waited.cursors, ((CHILD, "replacement-cursor"),))
                self.assertEqual(waited.turns, host.parse_wait_threads(wait_result(), [CHILD]).turns)
                self.assertNotIn(SECRET, repr(waited))

    def test_wait_rejects_non_boolean_cursor_reset_and_unknown_poll_fields(self):
        for reset in (None, 0, 1, "true", [], {}):
            value = wait_result()
            value["polls"][0]["cursorReset"] = reset
            with self.subTest(reset=reset), self.assertRaises(host.HostAdapterError):
                host.parse_wait_threads(value, [CHILD])
        value = wait_result()
        value["polls"][0].update(cursorReset=True, unexpected=SECRET)
        with self.assertRaises(host.HostAdapterError):
            host.parse_wait_threads(value, [CHILD])

    def test_failed_interrupted_and_inprogress_are_distinct_observations(self):
        for state in ["failed", "interrupted", "inProgress"]:
            value = read_result()
            value["turns"][0]["status"] = state
            if state != "inProgress":
                value["turns"][0]["error"] = {"message": SECRET}
            result = host.parse_read_thread(value, CHILD)
            self.assertEqual(result.status, state)
            self.assertNotIn(SECRET, repr(result))

    def test_contradictory_turn_error_is_rejected_before_status_projection(self):
        for state, thread in (("completed", "idle"), ("completed", "notLoaded"), ("inProgress", "active")):
            for error in ({}, {"message": SECRET}):
                read = read_result()
                wait = wait_result()
                for item, current in ((read, read["turns"][0]), (wait["polls"][0], wait["polls"][0]["latestTurn"])):
                    item["thread"]["status"]["type"] = thread
                    current.update(status=state, error=error)
                for parse, value, expected in ((host.parse_read_thread, read, CHILD),
                                               (host.parse_wait_threads, wait, [CHILD])):
                    with self.subTest(state=state, thread=thread, parser=parse.__name__):
                        with self.assertRaises(host.HostAdapterError) as caught:
                            parse(value, expected)
                        self.assertNotIn(SECRET, str(caught.exception))

    def test_closed_read_schema_rejects_unknown_or_misbound_results(self):
        mutations = [lambda x: x.update(schemaVersion=True), lambda x: x.update(schemaVersion=2),
                     lambda x: x.update(unknown=SECRET), lambda x: x["thread"].update(id=OTHER),
                     lambda x: x["thread"].update(hostId="remote"),
                     lambda x: x["thread"].update(status={"type": []}),
                     lambda x: x["page"].update(order="oldest_first"),
                     lambda x: x["turns"][0].update(status=[]), lambda x: x.update(turns=[])]
        for mutate in mutations:
            value = read_result()
            mutate(value)
            with self.subTest(value=value), self.assertRaises(host.HostAdapterError) as caught:
                host.parse_read_thread(value, CHILD)
            self.assertNotIn(SECRET, str(caught.exception))

    def test_thread_configuration_metadata_is_typed_optional_and_not_runtime_provenance(self):
        expected = host.parse_read_thread(read_result(), CHILD)
        for metadata in ({"model": "gpt-6.1-sol", "reasoningEffort": "high"},
                         {"model": None, "reasoningEffort": None}, {"model": ""},
                         {"reasoningEffort": "future-effort"}):
            value = read_result()
            value["thread"].update(metadata)
            self.assertEqual(host.parse_read_thread(value, CHILD), expected)
        for field in ("model", "reasoningEffort"):
            for invalid in (False, 1, [], {}, "x" * 4097):
                value = read_result()
                value["thread"][field] = invalid
                with self.subTest(field=field, value=type(invalid).__name__), self.assertRaises(host.HostAdapterError):
                    host.parse_read_thread(value, CHILD)
        value = read_result()
        value["thread"].update(model="gpt-6.1-sol", reasoningEffort="high", unknown=SECRET)
        with self.assertRaises(host.HostAdapterError):
            host.parse_read_thread(value, CHILD)

    def test_wait_partial_errors_missing_polls_and_duplicate_children_are_unknown(self):
        mutations = [lambda x: x.update(errors=[{"message": SECRET}]), lambda x: x.update(polls=[]),
                     lambda x: x["polls"].append(copy.deepcopy(x["polls"][0])),
                     lambda x: x["polls"][0].update(latestTurn=None),
                     lambda x: x["polls"][0]["thread"].update(id=OTHER),
                     lambda x: x["polls"][0].update(schemaVersion=2)]
        for mutate in mutations:
            value = wait_result()
            mutate(value)
            with self.subTest(value=value), self.assertRaises(host.HostAdapterError):
                host.parse_wait_threads(value, [CHILD])


class ConfigFixture:
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.path = write_config(self.home, config_values())

    def read(self):
        return host._read_config(self.home, AUTOMATION, PARENT, "Asia/Tokyo", "host_node_intl")


class ConfigTests(ConfigFixture, unittest.TestCase):
    def test_optional_host_hash_is_not_retained_or_used_as_identity(self):
        original = self.read()
        for digest in ("0" * 64, "abcdef0123456789" * 4):
            write_config(self.home, {**config_values(), "model_prompt_sha256": digest})
            self.assertEqual(self.read(), original)
            self.assertNotIn("model_prompt_sha256", json.dumps(asdict(self.read())))
        write_config(self.home, config_values())
        self.assertEqual(self.read(), original)

    def test_optional_host_hash_requires_exact_bounded_shape(self):
        for value in ("", "a" * 63, "a" * 65, "A" * 64, "g" * 64,
                      "a" * 64 + "\n", 1, True, [], ["a" * 64]):
            write_config(self.home, {**config_values(), "model_prompt_sha256": value})
            with self.subTest(value=value), self.assertRaisesRegex(
                    host.HostAdapterError, "^automation_config_invalid$"):
                self.read()
        # A TOML table is also invalid, with no rejected value in the error.
        write_config(self.home, config_values())
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write('[model_prompt_sha256]\nprivate = "' + SECRET + '"\n')
        with self.assertRaisesRegex(host.HostAdapterError, "^automation_config_invalid$"):
            self.read()

    def test_host_hash_does_not_relax_required_or_identity_fields(self):
        values = {**config_values(), "model_prompt_sha256": "a" * 64}
        for key in ("version", "id", "kind", "name", "prompt", "status", "rrule",
                    "target_thread_id", "created_at", "updated_at"):
            write_config(self.home, {k: v for k, v in values.items() if k != key})
            with self.subTest(missing=key), self.assertRaisesRegex(
                    host.HostAdapterError, "^automation_config_invalid$"):
                self.read()
        for changes in ({"other_hash": "a" * 64}, {"id": "other"}, {"target_thread_id": OTHER},
                        {"kind": "cron"}, {"version": 2}, {"status": "DELETED"},
                        {"model": "other-model"}, {"reasoning_effort": "high"},
                        {"notification_policy": "unknown"}, {"updated_at": 0}):
            write_config(self.home, {**values, **changes})
            with self.subTest(changes=changes), self.assertRaisesRegex(
                    host.HostAdapterError, "^automation_config_invalid$"):
                self.read()
        for changes in ({"prompt": "changed"}, {"name": "changed"}):
            write_config(self.home, values)
            original = self.read().snapshot.identity_digest
            write_config(self.home, {**values, **changes})
            self.assertNotEqual(self.read().snapshot.identity_digest, original)

    def test_exact_file_has_no_prompt_or_inferred_due_in_public_snapshot(self):
        snapshot = self.read().snapshot
        self.assertEqual(snapshot.rule, RULE)
        self.assertEqual(snapshot.parent_thread_id, PARENT)
        self.assertEqual(len(snapshot.identity_digest), 64)
        self.assertNotIn(SECRET, json.dumps(asdict(snapshot)))
        self.assertFalse(any("due" in key or "next" in key for key in asdict(snapshot)))

    def test_unknown_fields_wrong_identity_or_status_fail_closed(self):
        for change in [{"id": "other"}, {"target_thread_id": OTHER}, {"kind": "cron"},
                       {"status": "DELETED"}, {"unexpected": SECRET}, {"model": "other-model"},
                       {"version": 2}, {"notification_policy": "unknown"}, {"updated_at": 0}]:
            write_config(self.home, {**config_values(), **change})
            with self.subTest(change=change), self.assertRaises(host.HostAdapterError):
                self.read()

    def test_prompt_and_policy_are_in_immutable_digest_but_rule_and_status_are_not(self):
        original = self.read().snapshot.identity_digest
        for change in [{"prompt": "changed"}, {"name": "changed"}]:
            write_config(self.home, {**config_values(), **change})
            self.assertNotEqual(self.read().snapshot.identity_digest, original)
        values = config_values()
        del values["notification_policy"]
        write_config(self.home, values)
        self.assertNotEqual(self.read().snapshot.identity_digest, original)
        write_config(self.home, {**config_values(), "status": "PAUSED", "rrule": host.SHORTEN_RULE})
        self.assertEqual(self.read().snapshot.identity_digest, original)

    def test_link_oversize_and_path_tamper_are_rejected(self):
        other = self.home / "other.toml"
        os.link(self.path, other)
        with self.assertRaises(host.HostAdapterError):
            self.read()
        other.unlink()
        self.path.write_bytes(b"x" * (host.MAX_CONFIG_BYTES + 1))
        with self.assertRaises(host.HostAdapterError):
            self.read()
        for bad in ["../fixture", "a/b", "a\\b", "a:stream", "CON"]:
            with self.subTest(bad=bad), self.assertRaises(host.HostAdapterError):
                host._read_config(self.home, bad, PARENT, "Asia/Tokyo", "host_node_intl")

    def test_file_change_between_admission_and_open_is_rejected(self):
        original = os.open

        def changed(path, flags):
            self.path.write_text("changed", encoding="utf-8")
            return original(path, flags)

        with mock.patch.object(host.os, "open", side_effect=changed), self.assertRaises(host.HostAdapterError):
            self.read()

    def test_symlink_is_rejected_where_creation_is_supported(self):
        actual = self.home / "actual.toml"
        self.path.rename(actual)
        try:
            self.path.symlink_to(actual)
        except OSError:
            actual.rename(self.path)
            self.skipTest("symlink creation unavailable to this test process")
        with self.assertRaises(host.HostAdapterError):
            self.read()


class DeleteHeartbeatTests(ConfigFixture, unittest.TestCase):
    def simulated(self, *, retain_config=False, receipt_change=None, failure=None, remove_directory=False):
        service = adapter(self.home)
        calls = []

        def call(name, args, **kwargs):
            self.assertEqual("automation_update", name)
            calls.append(args)
            if args["mode"] == "view":
                return ("Rendered card",)
            self.assertEqual({"mode": "delete", "id": AUTOMATION}, args)
            if not retain_config:
                self.path.unlink()
                if remove_directory:
                    self.path.parent.rmdir()
            if failure:
                raise host.HostAdapterError(failure)
            receipt = {"automationId": AUTOMATION, "mode": "delete", "deleteStatus": "deleted",
                       "snapshot": {"kind": "heartbeat", "name": config_values()["name"], "rrule": RULE}}
            if receipt_change:
                receipt_change(receipt)
            return ("Deleted automation in the app.", json.dumps(receipt))

        service._call = call
        return service, calls

    def test_public_delete_receipt_and_absence_confirm_once(self):
        service, calls = self.simulated()
        before = service.view_heartbeat()
        self.assertIsNone(service.delete_heartbeat(before))
        self.assertEqual(["view", "view", "delete"], [c["mode"] for c in calls])
        self.assertFalse(self.path.exists())

    def test_removed_automation_directory_is_valid_absence(self):
        service, _ = self.simulated(remove_directory=True)
        self.assertIsNone(service.delete_heartbeat(service.view_heartbeat()))

    def test_config_remaining_after_success_receipt_is_unknown(self):
        service, calls = self.simulated(retain_config=True)
        with self.assertRaisesRegex(host.HostAdapterError, "heartbeat_delete_unknown"):
            service.delete_heartbeat(service.view_heartbeat())
        self.assertEqual(1, sum(c["mode"] == "delete" for c in calls))

    def test_absence_without_exact_receipt_never_confirms(self):
        for mutate in (lambda r: r.update(deleteStatus="missing"), lambda r: r.update(automationId="wrong"),
                lambda r: r["snapshot"].update(rrule="wrong"), lambda r: r.update(extra=SECRET)):
            write_config(self.home, config_values())
            service, _ = self.simulated(receipt_change=mutate)
            with self.assertRaisesRegex(host.HostAdapterError, "heartbeat_delete_unknown"):
                service.delete_heartbeat(service.view_heartbeat())

    def test_response_loss_after_effect_is_unknown_without_second_call(self):
        service, calls = self.simulated(failure="host_cleanup_unknown")
        with self.assertRaisesRegex(host.HostAdapterError, "heartbeat_delete_unknown"):
            service.delete_heartbeat(service.view_heartbeat())
        self.assertFalse(self.path.exists())
        self.assertEqual(1, sum(c["mode"] == "delete" for c in calls))

    def test_changed_identity_or_cleanup_only_cannot_delete(self):
        service, calls = self.simulated()
        before = service.view_heartbeat()
        with self.assertRaises(host.HostAdapterError):
            service.delete_heartbeat(replace(before, cleanup_only=True))
        write_config(self.home, {**config_values(), "prompt": "changed"})
        with self.assertRaisesRegex(host.HostAdapterError, "heartbeat_changed"):
            service.delete_heartbeat(before)
        self.assertFalse(any(c["mode"] == "delete" for c in calls))

    def test_missing_enclosing_automations_root_is_not_confirmed_absence(self):
        service, _ = self.simulated(remove_directory=True)
        original = service._call

        def call(name, args, **kwargs):
            value = original(name, args, **kwargs)
            if args["mode"] == "delete":
                self.path.parent.parent.rmdir()
            return value

        service._call = call
        with self.assertRaisesRegex(host.HostAdapterError, "heartbeat_delete_unknown"):
            service.delete_heartbeat(service.view_heartbeat())


class ExternalDeletionEvidenceTests(ConfigFixture, unittest.TestCase):
    def test_absence_is_scoped_to_original_physical_store(self):
        digest = self.read().snapshot.store_digest
        root = self.path.parent.parent
        other = self.home / "other" / "automations"
        other.mkdir(parents=True)
        (root / "unrelated").mkdir()
        self.assertFalse(host._config_absent(root, AUTOMATION, digest))
        with self.assertRaises(host.HostAdapterError):
            host._config_absent(other, AUTOMATION, digest)
        self.path.unlink()
        self.assertTrue(host._config_absent(root, AUTOMATION, digest))
        self.path.parent.rmdir()
        self.assertTrue(host._config_absent(root, AUTOMATION, digest))
        root.rename(self.home / "original-store")
        with self.assertRaises(host.HostAdapterError):
            host._config_absent(root, AUTOMATION, digest)
        root.mkdir()
        with self.assertRaises(host.HostAdapterError):
            host._config_absent(root, AUTOMATION, digest)

    def test_absence_refuses_denied_unsafe_and_changing_paths(self):
        root, digest = self.path.parent.parent, self.read().snapshot.store_digest
        for error in (PermissionError(), OSError("sharing violation")):
            with mock.patch.object(host, "_physical", side_effect=error), self.assertRaises(host.HostAdapterError):
                host._config_absent(root, AUTOMATION, digest)
        with self.assertRaises(host.HostAdapterError):
            host._config_absent(root, "../other", digest)
        physical = host._physical
        def disappear(path, **kwargs):
            result = physical(path, **kwargs)
            if path == self.path:
                self.path.unlink()
            return result
        with mock.patch.object(host, "_physical", side_effect=disappear), self.assertRaises(host.HostAdapterError):
            host._config_absent(root, AUTOMATION, digest)

    """Current refusal boundaries, not a simulated external-recovery protocol."""

    def test_missing_config_and_old_receipt_do_not_authorize_another_delete(self):
        service = adapter(self.home)
        with mock.patch.object(service, "_call", return_value=("card",)):
            before = service.view_heartbeat()
        self.path.unlink()  # External removal only in this disposable fixture.
        old_receipt = {"automationId": AUTOMATION, "mode": "delete", "deleteStatus": "deleted",
                       "snapshot": {"kind": "heartbeat", "name": config_values()["name"], "rrule": RULE}}
        for response in (("card",), ("Deleted", json.dumps(old_receipt))):
            with self.subTest(response=response), mock.patch.object(service, "_call", return_value=response) as call:
                with self.assertRaisesRegex(host.HostAdapterError, "automation_config_unavailable"):
                    service.delete_heartbeat(before)
                self.assertEqual(call.call_args_list, [mock.call("automation_update", {"mode": "view", "id": AUTOMATION})])

    def test_not_found_permission_and_transport_errors_are_not_deletion_proof(self):
        service = adapter(self.home)
        with mock.patch.object(service, "_call", return_value=("card",)):
            before = service.view_heartbeat()
        original = self.path.read_bytes()
        responses = [
            {"isError": True, "content": [{"type": "text", "text": message}]}
            for message in ("not found", "permission denied", SECRET)
        ] + [{"isError": False, "content": []}, {"isError": False, "content": [{"type": "text"}]}]
        for response in responses:
            with self.subTest(response=response), mock.patch.object(service, "_request", return_value=response) as request:
                with self.assertRaises(host.HostAdapterError) as error:
                    service.delete_heartbeat(before)
                self.assertEqual(error.exception.code, "host_call_failed")
                self.assertIn(error.exception.boundary_reason, {"host_tool_error", "host_response_invalid"})
                self.assertNotIn(SECRET, str(error.exception))
                self.assertEqual(request.call_count, 1)
                self.assertEqual(request.call_args.args[1]["mode"], "view")
        with mock.patch.object(service, "_request", side_effect=host.HostAdapterError(
                "host_call_failed", boundary_reason="host_response_timeout",
                operation="automation_update", termination="confirmed")) as request:
            with self.assertRaises(host.HostAdapterError) as error:
                service.delete_heartbeat(before)
            self.assertEqual(error.exception.boundary_reason, "host_response_timeout")
            self.assertEqual(request.call_count, 1)
        self.assertEqual(self.path.read_bytes(), original)

    def test_same_name_replacement_and_other_parent_fail_before_mutation(self):
        service = adapter(self.home)
        with mock.patch.object(service, "_call", return_value=("card",)):
            before = service.view_heartbeat()
        for changes in ({"created_at": 3, "updated_at": 4}, {"target_thread_id": OTHER}):
            write_config(self.home, {**config_values(), **changes})
            with self.subTest(changes=changes), mock.patch.object(service, "_call", return_value=("card",)) as call:
                with self.assertRaises(host.HostAdapterError):
                    service.delete_heartbeat(before)
                self.assertEqual(call.call_args_list, [mock.call("automation_update", {"mode": "view", "id": AUTOMATION})])


class AdmissionAndUpdateTests(ConfigFixture, unittest.TestCase):
    def simulated(self, *, stale_after_view=False, wrong_receipt=False, auxiliary_after=None):
        service = adapter(self.home)
        calls = []

        def call(name, args, **kwargs):
            calls.append((name, copy.deepcopy(args)))
            self.assertEqual(name, "automation_update")
            if args["mode"] == "view":
                if stale_after_view:
                    write_config(self.home, {**config_values(), "updated_at": 3})
                return ("Rendered automation card in the app.",)
            self.assertEqual(args["mode"], "update")
            self.assertEqual(args["id"], AUTOMATION)
            self.assertEqual(args["name"], config_values()["name"])
            self.assertEqual(args["prompt"], SECRET)
            self.assertEqual(args["targetThreadId"], PARENT)
            self.assertEqual(args["notificationPolicy"], "failed_runs_only")
            extra = {} if auxiliary_after is None else {"model_prompt_sha256": auxiliary_after}
            write_config(self.home, {**config_values(), **extra, "rrule": args["rrule"],
                                    "status": args["status"], "updated_at": 3})
            return ("Updated automation in the app.", json.dumps({"automationId": "wrong" if wrong_receipt else AUTOMATION,
                    "mode": "update", "status": args["status"]}))

        service._call = mock.Mock(side_effect=call)
        return service, calls

    def test_auxiliary_change_on_update_is_not_identity_or_outbound_data(self):
        for auxiliary_after in (None, "b" * 64):
            write_config(self.home, {**config_values(), "model_prompt_sha256": "a" * 64})
            service, calls = self.simulated(auxiliary_after=auxiliary_after)
            before = service.view_heartbeat()
            after = service.update_heartbeat(before, "shorten")
            self.assertEqual(after.identity_digest, before.identity_digest)
            self.assertEqual(after.rule, host.SHORTEN_RULE)
            self.assertTrue(all("model_prompt_sha256" not in args for _, args in calls))

    def test_updates_preserve_identity_and_read_back_exact_status_rule(self):
        for action, rule, expected_status, expected_rule in [
                ("shorten", None, "ACTIVE", host.SHORTEN_RULE),
                ("pause", None, "PAUSED", RULE), ("arm", RULE, "ACTIVE", RULE)]:
            write_config(self.home, {**config_values(), "status": "PAUSED" if action == "arm" else "ACTIVE"})
            service, calls = self.simulated()
            before = service.view_heartbeat()
            after = service.update_heartbeat(before, action, rrule=rule)
            self.assertEqual((after.status, after.rule), (expected_status, expected_rule))
            self.assertEqual(after.identity_digest, before.identity_digest)
            self.assertEqual([args["mode"] for _, args in calls], ["view", "view", "update", "view"])

    def test_stale_snapshot_prevents_write_and_uncertain_receipt_is_explicit(self):
        before = self.read().snapshot
        service, calls = self.simulated(stale_after_view=True)
        with self.assertRaisesRegex(host.HostAdapterError, "heartbeat_changed"):
            service.update_heartbeat(before, "shorten")
        self.assertEqual([args["mode"] for _, args in calls], ["view"])
        write_config(self.home, config_values())
        service, _ = self.simulated(wrong_receipt=True)
        with self.assertRaisesRegex(host.HostAdapterError, "heartbeat_update_unknown"):
            service.update_heartbeat(before, "shorten")

    def test_dispatch_failure_is_unknown_without_retry_or_private_error(self):
        service = adapter(self.home)
        before = self.read().snapshot
        with mock.patch.object(service, "_view_config", return_value=self.read()), \
                mock.patch.object(service, "_call", side_effect=RuntimeError(SECRET)) as call:
            with self.assertRaisesRegex(host.HostAdapterError, "^heartbeat_update_unknown$") as caught:
                service.update_heartbeat(before, "shorten")
            self.assertEqual(call.call_count, 1)
            self.assertNotIn(SECRET, str(caught.exception))

    def test_nonfixed_modes_rules_identity_and_missing_context_are_rejected(self):
        service = adapter(self.home)
        before = self.read().snapshot
        with mock.patch.object(service, "_call") as call:
            for action, rule in [("create", None), ("delete", None), ("shorten", RULE),
                                 ("arm", RULE), ("arm", "FREQ=MINUTELY;INTERVAL=1"),
                                 ("arm", "FREQ=DAILY;BYHOUR=30;BYMINUTE=0;BYSECOND=0;COUNT=1")]:
                with self.subTest(action=action), self.assertRaises(host.HostAdapterError):
                    service.update_heartbeat(before, action, rrule=rule)
            with self.assertRaises(host.HostAdapterError):
                service.update_heartbeat(replace(before, id="another"), "pause")
            with self.assertRaises(host.HostAdapterError):
                service.read_child(OTHER)
            call.assert_not_called()
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": PARENT}):
            for metadata in [{}, {"thread_id": PARENT}, {"threadId": "invented"}]:
                with self.assertRaises(host.HostAdapterError):
                    adapter(self.home, metadata=metadata)
        with self.assertRaises(host.HostAdapterError):
            adapter(self.home, confirmed_timezone="", timezone_source="client_guess")

    def test_pins_are_read_only_and_wait_batches_are_limited_to_eight(self):
        from uuid import UUID
        children = [str(UUID(int=i)) for i in range(1, 65)]
        service = adapter(self.home, reviewer_ids=children)
        self.assertEqual(service.parent_thread_id, PARENT)
        self.assertEqual(service.automation_id, AUTOMATION)
        self.assertEqual(service.reviewer_ids, tuple(children))
        with self.assertRaises(AttributeError):
            service.parent_thread_id = OTHER
        with mock.patch.object(service, "_json_call") as call:
            with self.assertRaises(host.HostAdapterError):
                service.wait_children(children[:9])
            call.assert_not_called()

    def test_read_and_wait_requests_remain_bounded_and_do_not_reuse_discovery_identity(self):
        service = adapter(self.home)
        with mock.patch.object(service, "_json_call", return_value=read_result()) as call:
            service.read_child(CHILD)
            self.assertEqual(call.call_args.args, ("read_thread", {"threadId": CHILD, "hostId": "local",
                "turnLimit": 1, "includeOutputs": False, "maxOutputCharsPerItem": 1}))
        with mock.patch.object(service, "_json_call", return_value=wait_result()) as call:
            service.wait_children([CHILD], cursors={CHILD: "prior"})
            self.assertEqual(call.call_args.args[1], {"targets": [{"threadId": CHILD, "hostId": "local",
                                                                 "afterCursor": "prior"}], "timeoutMs": 0})

    def test_conflicting_executor_aliases_are_rejected_without_rewriting(self):
        for key in ["openai/threadId", "openai/thread_id", "codexThreadId", "codex_thread_id", "thread_id"]:
            with self.subTest(key=key), self.assertRaisesRegex(host.HostAdapterError, "^caller_mismatch$"):
                adapter(self.home, metadata={**META, key: OTHER})
        for embedded in [{"thread_id": OTHER}, {"thread": {"id": OTHER}}]:
            for value in (embedded, json.dumps(embedded)):
                with self.subTest(embedded=value), self.assertRaisesRegex(host.HostAdapterError, "^caller_mismatch$"):
                    adapter(self.home, metadata={**META, "x-codex-turn-metadata": value})
        metadata = {**META, "openai/threadId": PARENT,
                    "x-codex-turn-metadata": json.dumps({"thread_id": PARENT, "thread": {"id": PARENT}})}
        self.assertIs(host.admit_executor_metadata(metadata), metadata)
        self.assertEqual(adapter(self.home, metadata=metadata)._metadata, metadata)
        metadata["x-codex-turn-metadata"] = {"thread_id": PARENT, "turn_id": CHILD}
        self.assertIs(host.admit_executor_metadata(metadata), metadata)
        self.assertEqual(adapter(self.home, metadata=metadata)._metadata, metadata)
        for metadata in [{**META, "x-codex-turn-metadata": "PRIVATE_BAD_JSON"},
                         {**META, "x-codex-turn-metadata": []},
                         {**META, "x-codex-turn-metadata": None},
                         {**META, "extra": "x" * 16384}, {"thread_id": PARENT},
                         {"x-codex-turn-metadata": {"thread_id": PARENT}}]:
            with self.assertRaisesRegex(host.HostAdapterError, "^executor_context_required$"):
                adapter(self.home, metadata=metadata)

    def test_fresh_timezone_drift_and_reader_failure_prevent_update(self):
        reader = mock.Mock(return_value="Asia/Tokyo")
        service = adapter(self.home, timezone_reader=reader)
        with mock.patch.object(service, "_call", return_value=("card",)) as call:
            before = service.view_heartbeat()
            reader.return_value = "UTC"
            with self.assertRaisesRegex(host.HostAdapterError, "^timezone_changed$"):
                service.update_heartbeat(before, "shorten")
            self.assertTrue(all(args.args[1]["mode"] == "view" for args in call.call_args_list))
            reader.side_effect = RuntimeError(SECRET)
            with self.assertRaisesRegex(host.HostAdapterError, "^timezone_unavailable$"):
                service.view_heartbeat()
        self.assertEqual(3, reader.call_count)

    def test_timezone_drift_after_dispatched_update_remains_unknown(self):
        service, calls = self.simulated()
        service._timezone_reader = mock.Mock(side_effect=["Asia/Tokyo", "Asia/Tokyo", "UTC"])
        before = service.view_heartbeat()
        with self.assertRaisesRegex(host.HostAdapterError, "^heartbeat_update_unknown$"):
            service.update_heartbeat(before, "shorten")
        self.assertEqual(1, sum(args["mode"] == "update" for _, args in calls))

    def test_cleanup_pauses_same_timer_when_timezone_changes_or_is_unavailable(self):
        for failure in ("UTC", RuntimeError(SECRET)):
            with self.subTest(kind=type(failure).__name__):
                write_config(self.home, config_values())
                service, calls = self.simulated()
                reader = mock.Mock()
                if isinstance(failure, Exception):
                    reader.side_effect = failure
                else:
                    reader.return_value = failure
                service._timezone_reader = reader
                before = service.view_heartbeat(for_pause=True)
                self.assertTrue(before.cleanup_only)
                self.assertEqual(before.timezone, "Asia/Tokyo")  # identity, not a current-zone observation
                after = service.update_heartbeat(before, "pause")
                self.assertEqual((after.status, after.id, after.rule), ("PAUSED", AUTOMATION, RULE))
                self.assertTrue(after.cleanup_only)
                self.assertEqual(after.identity_digest, before.identity_digest)
                reader.assert_not_called()
                self.assertEqual([args["mode"] for _, args in calls], ["view", "view", "update", "view"])

    def test_cleanup_snapshot_never_authorizes_active_write_or_stale_identity(self):
        service, calls = self.simulated()
        service._timezone_reader = mock.Mock(side_effect=RuntimeError(SECRET))
        before = service.view_heartbeat(for_pause=True)
        for action, snapshot, rule in [("shorten", before, None),
                                       ("arm", replace(before, status="PAUSED"), RULE)]:
            with self.subTest(action=action), self.assertRaisesRegex(host.HostAdapterError, "^unsupported_heartbeat_update$"):
                service.update_heartbeat(snapshot, action, rrule=rule)
        self.assertEqual([args["mode"] for _, args in calls], ["view"])
        write_config(self.home, {**config_values(), "prompt": "changed immutable fixture", "updated_at": 3})
        with self.assertRaisesRegex(host.HostAdapterError, "^heartbeat_changed$"):
            service.update_heartbeat(before, "pause")
        self.assertTrue(all(args["mode"] == "view" for _, args in calls))

    def test_cleanup_view_still_rejects_wrong_parent_and_nonboolean_mode(self):
        service = adapter(self.home, timezone_reader=lambda: "UTC")
        with mock.patch.object(service, "_call", return_value=("card",)):
            with self.assertRaises(host.HostAdapterError):
                service.view_heartbeat(for_pause=1)
            write_config(self.home, {**config_values(), "target_thread_id": OTHER})
            with self.assertRaises(host.HostAdapterError):
                service.view_heartbeat(for_pause=True)

    def test_production_factory_pins_same_node_timezone_reader(self):
        reader = mock.Mock(return_value="Asia/Tokyo")
        args = dict(metadata=META, automation_id=AUTOMATION, codex_home=self.home,
                    confirmed_timezone="Asia/Tokyo", timezone_source="host_node_intl", reviewer_ids=[CHILD])
        server = self.home / "server.mjs"
        server.write_text("offline fixture", encoding="utf-8")
        with mock.patch.dict(os.environ, {"CODEX_MCP_NODE_PATH": sys.executable,
                                         "CODEX_APP_TOOLS_PIPE_PATH": "offline-fixture"}), \
                mock.patch.object(host, "_node_timezone_reader", return_value=reader) as factory:
            service = host.PublicMcpHost.from_environment(server_path=server, **args)
            factory.assert_called_once_with(Path(sys.executable))
            with mock.patch.object(service, "_call", return_value=("card",)):
                service.view_heartbeat()
            reader.assert_called_once_with()
            with self.assertRaisesRegex(host.HostAdapterError, "^timezone_not_admitted$"):
                host.PublicMcpHost.from_environment(server_path=server, **args, timezone_reader=reader)


class TimezoneReaderTests(unittest.TestCase):
    def test_node_reader_is_bounded_sanitized_and_requires_cleanup(self):
        for response, clean, expected in [({"timezone": "Asia/Tokyo"}, True, True),
                                           ({"timezone": "Asia/Tokyo"}, False, False),
                                           ({"unknown": SECRET}, True, False),
                                           ({"timezone": None}, True, False)]:
            child = mock.Mock()
            child.result.return_value = response
            child.close.return_value = clean
            with mock.patch.object(host.relay, "_ChildSession", return_value=child) as launch:
                reader = host._node_timezone_reader(Path("fixture-node"))
                if expected:
                    self.assertEqual(reader(), "Asia/Tokyo")
                else:
                    with self.assertRaisesRegex(host.HostAdapterError, "^timezone_unavailable$"):
                        reader()
                child.close.assert_called_once_with()
                argv, cwd, deadline, cleanup = launch.call_args.args
                self.assertEqual(argv[:2], ("fixture-node", "-e"))
                self.assertIn("Intl.DateTimeFormat().resolvedOptions().timeZone", argv[2])
                self.assertIsNone(cwd)
                self.assertEqual(1, cleanup)
                child.send.assert_not_called()


class ExecutorTurnTests(unittest.TestCase):
    def test_actual_turn_forms_and_matching_aliases_preserve_metadata(self):
        for extra in ({"turnId": TURN}, {"openai/turnId": TURN}, {"openai/turn_id": TURN},
                      {"codexTurnId": TURN}, {"codex_turn_id": TURN}, {"turn_id": TURN},
                      {"turn": {"id": TURN}},
                      {"x-codex-turn-metadata": {"thread_id": PARENT, "turn_id": TURN}},
                      {"x-codex-turn-metadata": json.dumps({"thread_id": PARENT, "turn_id": TURN})}):
            metadata = {"threadId": PARENT, **extra}
            original = copy.deepcopy(metadata)
            self.assertEqual(host.executor_turn_id(metadata), TURN)
            self.assertEqual(metadata, original)
        metadata = {**META, "openai/turnId": TURN, "openai/turn_id": TURN,
                    "codexTurnId": TURN, "codex_turn_id": TURN, "turn_id": TURN,
                    "turn": {"id": TURN},
                    "x-codex-turn-metadata": {"turn_id": TURN, "turn": {"id": TURN}}}
        original = copy.deepcopy(metadata)
        self.assertEqual(host.executor_turn_id(metadata), TURN)
        self.assertEqual(metadata, original)

    def test_missing_malformed_and_conflicting_turns_have_no_identity_fallback(self):
        malformed = [{"threadId": PARENT},
                     {"threadId": PARENT, "x-codex-turn-metadata": {"turn": {"id": TURN}}},
                     {**META, "turnId": "mcp-turn-2"}, {**META, "turnId": None},
                     {**META, "turn": []}, {**META, "turn": {}},
                     {**META, "x-codex-turn-metadata": {"turn_id": None}},
                     {**META, "x-codex-turn-metadata": {"turn": []}},
                     {"turnId": TURN}, {**META, "openai/threadId": OTHER}]
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": PARENT, "CODEX_TURN_ID": TURN}):
            for metadata in malformed:
                with self.subTest(metadata=metadata), self.assertRaises(host.HostAdapterError):
                    host.executor_turn_id(metadata)
        conflicting = [{**META, key: OTHER} for key in
                       ("openai/turnId", "openai/turn_id", "codexTurnId", "codex_turn_id", "turn_id")]
        conflicting += [{**META, "turn": {"id": OTHER}}]
        for embedded in ({"turn_id": OTHER}, {"turn": {"id": OTHER}}):
            conflicting.extend({**META, "x-codex-turn-metadata": value}
                               for value in (embedded, json.dumps(embedded)))
        for metadata in conflicting:
            with self.subTest(metadata=metadata), self.assertRaisesRegex(host.HostAdapterError, "^caller_mismatch$"):
                host.executor_turn_id(metadata)


class DirectProbeTests(unittest.TestCase):
    @staticmethod
    def arguments(probe_id=OTHER):
        return {"threadId": PARENT, "hostId": "local", "prompt": (
            "これは同じ親チャットへの直接復帰を確認する実験通知です。"
            f"検証 ID は {probe_id} です。"
            f'review_wait_direct_ack(probe_id="{probe_id}") を呼び、受信を確認してください。'
            "確認結果を報告する以外に、通知・予約・再送を起動しないでください。")}

    @staticmethod
    def child(response, *, clean=True):
        child = mock.Mock()
        child.result.side_effect = [
            {"protocolVersion": host.relay.PROTOCOL_VERSION, "capabilities": {"tools": {}},
             "serverInfo": {"name": "offline", "version": "1"}}, response]
        child.close.return_value = clean
        return child

    def test_parent_read_has_no_destination_input_and_discards_private_fields(self):
        value = read_result()
        value["thread"]["id"] = PARENT
        service = adapter(Path.cwd())
        with mock.patch.object(service, "_json_call", return_value=value) as call:
            observed = service.read_parent()
            call.assert_called_once_with("read_thread", {"threadId": PARENT, "hostId": "local",
                "turnLimit": 1, "includeOutputs": False, "maxOutputCharsPerItem": 1})
            self.assertEqual(observed, host.ChildTurn(PARENT, TURN, "completed", "notLoaded"))
            self.assertNotIn(SECRET, repr(observed))
        with mock.patch.object(service, "_json_call", return_value=read_result()):
            with self.assertRaises(host.HostAdapterError):
                service.read_parent()
        self.assertEqual(service.reviewer_ids, (CHILD,))

    def test_parent_state_is_fresh_bounded_and_never_uses_self_wait_or_item_text(self):
        service = adapter(Path.cwd())
        value = read_result()
        value['thread'].update(id=PARENT, status={'type': 'active'})
        value['turns'][0]['items'] = [{'type': 'agentMessage', 'text': 'idle completed ' + SECRET}] * 10000
        with mock.patch.object(service, '_json_call', return_value=value) as call:
            observed = service.read_parent()
        self.assertEqual((observed.status, observed.thread_status), ('completed', 'active'))
        self.assertNotIn(SECRET, repr(observed))
        call.assert_called_once_with('read_thread', {'threadId': PARENT, 'hostId': 'local',
            'turnLimit': 1, 'includeOutputs': False, 'maxOutputCharsPerItem': 1})
        error = host.HostAdapterError('host_call_failed', boundary_reason='host_response_timeout',
                                      operation='read_thread', termination='confirmed')
        with mock.patch.object(service, '_json_call', side_effect=error) as call:
            with self.assertRaises(host.HostAdapterError) as caught:
                service.read_parent()
        self.assertIs(caught.exception, error)
        self.assertEqual(call.call_count, 1)  # No fallback or stale snapshot.
        for mutate in (lambda v: v['thread'].update(id=OTHER),
                       lambda v: v['page'].update(order='oldest_first'),
                       lambda v: v.update(turns=[])):
            invalid = copy.deepcopy(value)
            mutate(invalid)
            with mock.patch.object(service, '_json_call', return_value=invalid), self.assertRaises(host.HostAdapterError) as caught:
                service.read_parent()
            self.assertEqual(host.host_failure(caught.exception), {
                'operation': 'read_thread', 'reason': 'host_response_invalid', 'termination': 'confirmed'})

    def test_same_parent_send_preserves_context_and_only_reports_transport_acceptance(self):
        metadata = {**META, "x-codex-turn-metadata": json.dumps({"thread_id": PARENT, "turn_id": TURN})}
        for is_error, expected in [(False, "accepted"), (True, "rejected")]:
            child = self.child({"content": [{"type": "text", "text": SECRET}], "isError": is_error})
            with mock.patch.object(host.relay, "_ChildSession", return_value=child) as launch:
                service = adapter(Path.cwd(), metadata=metadata)
                result = service.send_direct_probe(OTHER)
            self.assertEqual(result, expected)
            self.assertNotIn(SECRET, result)
            launch.assert_called_once()
            child.close.assert_called_once_with()
            frames = [host.relay.strict_json_loads(call.args[0]) for call in child.send.call_args_list]
            self.assertEqual([frame["method"] for frame in frames],
                             ["initialize", "notifications/initialized", "tools/call"])
            self.assertEqual(frames[-1]["params"], {"name": "send_message_to_thread",
                "arguments": self.arguments(), "_meta": metadata})
            self.assertEqual(service._metadata, metadata)

    def test_malformed_transport_and_cleanup_outcomes_are_unknown_without_retry(self):
        good = {"content": [{"type": "text", "text": SECRET}], "isError": False}
        malformed = [{"content": []}, {**good, "isError": 0}, {**good, "content": None},
                     {**good, "content": [{"type": "text", "text": 1}]},
                     {**good, "content": [{"type": "other", "text": SECRET}]},
                     {**good, "unexpected": SECRET}]
        for response, clean in [(value, True) for value in malformed] + [(good, False),
                ({**good, "isError": True}, False)]:
            child = self.child(response, clean=clean)
            with self.subTest(response=response, clean=clean), \
                    mock.patch.object(host.relay, "_ChildSession", return_value=child) as launch:
                self.assertEqual(adapter(Path.cwd()).send_direct_probe(OTHER), "unknown")
            launch.assert_called_once()
            child.close.assert_called_once_with()
            self.assertEqual(child.send.call_count, 3)
        for boundary in ("launch", "response", "cleanup"):
            child = self.child(good)
            if boundary == "response":
                child.result.side_effect = RuntimeError(SECRET)
            if boundary == "cleanup":
                child.close.side_effect = RuntimeError(SECRET)
            with mock.patch.object(host.relay, "_ChildSession",
                    side_effect=RuntimeError(SECRET) if boundary == "launch" else None,
                    return_value=child) as launch:
                self.assertEqual(adapter(Path.cwd()).send_direct_probe(OTHER), "unknown")
            launch.assert_called_once()
        with mock.patch.object(host.relay, "_ChildSession", return_value=self.child(
                {"content": [], "isError": False})):
            self.assertEqual(adapter(Path.cwd()).send_direct_probe(OTHER), "accepted")

    def test_bad_probe_or_executor_turn_cannot_dispatch_and_timer_call_stays_closed(self):
        with mock.patch.object(host.relay, "_ChildSession") as launch:
            service = adapter(Path.cwd())
            for probe in ("invented", None, {}, "urn:uuid:" + OTHER):
                with self.assertRaisesRegex(host.HostAdapterError, "^invalid_probe_id$"):
                    service.send_direct_probe(probe)
            for metadata in ({"threadId": PARENT}, {**META, "openai/turnId": OTHER}):
                with self.assertRaises(host.HostAdapterError):
                    adapter(Path.cwd(), metadata=metadata).send_direct_probe(OTHER)
            with self.assertRaisesRegex(host.HostAdapterError, "^host_call_failed$"):
                service._call("send_message_to_thread", self.arguments())
            launch.assert_not_called()


class HostBoundaryTests(unittest.TestCase):
    GOOD = {"content": [{"type": "text", "text": SECRET}], "isError": False}

    def test_empty_read_or_timer_content_is_invalid_before_every_cleanup_outcome(self):
        for operation in ('read_thread', 'wait_threads', 'automation_update'):
            for outcome in ('clean', 'false', 'raises'):
                child = DirectProbeTests.child({'content': [], 'isError': False}, clean=outcome == 'clean')
                if outcome == 'raises':
                    child.close.side_effect = RuntimeError(SECRET)
                with self.subTest(operation=operation, outcome=outcome), \
                        mock.patch.object(host.relay, '_ChildSession', return_value=child) as launch:
                    with self.assertRaises(host.HostAdapterError) as caught:
                        adapter(Path.cwd())._call(operation, {})
                self.assertEqual(host.host_failure(caught.exception), {
                    'operation': operation, 'reason': 'host_response_invalid',
                    'termination': 'confirmed' if outcome == 'clean' else 'unresolved'})
                self.assertNotIn(SECRET, json.dumps(vars(caught.exception)))
                launch.assert_called_once()
                child.close.assert_called_once_with()
                self.assertEqual(child.send.call_count, 3)

    def assert_boundary(self, service, reason):
        with self.assertRaises(host.HostAdapterError) as caught:
            service._call("automation_update", {"mode": "view", "id": AUTOMATION})
        error = caught.exception
        self.assertEqual(error.code, "host_call_failed")
        self.assertEqual(str(error), "host_call_failed")
        self.assertEqual(error.args, ("host_call_failed",))
        self.assertEqual(error.boundary_reason, reason)
        self.assertNotIn(SECRET, json.dumps(vars(error)))

    def test_exception_keeps_legacy_code_and_only_fixed_optional_diagnostics(self):
        expected = {"host_launch_failed", "host_initialize_failed", "host_response_unavailable",
                    "host_cleanup_unknown", "host_tool_error", "host_response_invalid",
                    "host_server_selection_unavailable", "host_server_selection_changed", "host_server_incompatible"}
        expected |= {"host_" + reason for reason in host.relay.RESPONSE_FAILURE_REASONS}
        self.assertEqual(host.HOST_BOUNDARY_REASONS, expected)
        self.assertIsInstance(host.HOST_BOUNDARY_REASONS, frozenset)
        for reason in expected:
            error = host.HostAdapterError("host_call_failed", boundary_reason=reason)
            self.assertEqual(error.boundary_reason, reason)
            self.assertEqual(str(error), "host_call_failed")
        for reason in (None, SECRET, {}, [], 1):
            self.assertIsNone(host.HostAdapterError("host_call_failed", boundary_reason=reason).boundary_reason)

    def test_launch_initialize_and_response_failures_remain_distinguishable(self):
        for boundary in ("launch", "initialize_response", "initialize_shape", "initialize_send",
                         "tool_response", "tool_send"):
            child = DirectProbeTests.child(self.GOOD)
            if boundary == "initialize_response":
                child.result.side_effect = RuntimeError(SECRET)
            elif boundary == "initialize_shape":
                child.result.side_effect = [{"private": SECRET}]
            elif boundary == "initialize_send":
                child.send.side_effect = RuntimeError(SECRET)
            elif boundary == "tool_response":
                initialized = child.result.side_effect
                child.result.side_effect = [next(initialized), host.relay.RelayError(SECRET)]
            elif boundary == "tool_send":
                child.send.side_effect = [None, None, OSError(SECRET)]
            reason = ("host_launch_failed" if boundary == "launch" else
                      "host_initialize_failed" if boundary.startswith("initialize") else
                      "host_response_unavailable")
            with self.subTest(boundary=boundary), mock.patch.object(host.relay, "_ChildSession",
                    side_effect=OSError(SECRET) if boundary == "launch" else None,
                    return_value=child) as launch:
                self.assert_boundary(adapter(Path.cwd()), reason)
            launch.assert_called_once()
            if boundary != "launch":
                child.close.assert_called_once_with()

    def test_valid_tool_failure_is_not_reported_as_permission_denial(self):
        child = DirectProbeTests.child({**self.GOOD, "isError": True})
        with mock.patch.object(host.relay, "_ChildSession", return_value=child):
            self.assert_boundary(adapter(Path.cwd()), "host_tool_error")
        child.close.assert_called_once_with()

    def test_closed_protocol_reason_survives_unresolved_termination(self):
        for detail in host.relay.RESPONSE_FAILURE_REASONS:
            for phase, clean, expected in [
                ("response", True, "host_" + detail),
                ("initialize", True, "host_" + detail if detail in {
                    "response_frame_limit", "response_drain_limit", "response_queue_limit"} else "host_initialize_failed"),
                ("response", False, "host_" + detail),
            ]:
                child = DirectProbeTests.child(self.GOOD, clean=clean)
                error = host.relay.RelayError(response_reason=detail)
                initialized = next(child.result.side_effect)
                child.result.side_effect = ([initialized, error] if phase == "response" else error)
                with self.subTest(detail=detail, phase=phase, clean=clean), \
                        mock.patch.object(host.relay, "_ChildSession", return_value=child):
                    self.assert_boundary(adapter(Path.cwd()), expected)
                child.close.assert_called_once_with()

    def test_spoofed_or_unknown_protocol_reason_does_not_refine_host_failure(self):
        for error in (ValueError(SECRET), host.relay.RelayError(SECRET)):
            error.response_reason = ("rpc_invalid_params" if type(error) is ValueError else SECRET)
            child = DirectProbeTests.child(self.GOOD)
            child.result.side_effect = [next(child.result.side_effect), error]
            with mock.patch.object(host.relay, "_ChildSession", return_value=child):
                self.assert_boundary(adapter(Path.cwd()), "host_response_unavailable")

    def test_invalid_initialize_reason_type_retains_safe_first_boundary(self):
        for reason in ([], {}, True):
            error = host.relay.RelayError()
            error.response_reason = reason
            child = DirectProbeTests.child(self.GOOD)
            child.result.side_effect = error
            with self.subTest(reason=reason), mock.patch.object(host.relay, "_ChildSession", return_value=child):
                self.assert_boundary(adapter(Path.cwd()), "host_initialize_failed")

    def test_invalid_result_or_content_has_only_fixed_shape_reason(self):
        for response in (None, [], {"content": []}, {**self.GOOD, "isError": 1},
                         {**self.GOOD, "content": []}, {**self.GOOD, "content": None},
                         {**self.GOOD, "content": [{"type": "text", "text": SECRET, "private": SECRET}]},
                         {**self.GOOD, "content": [{"type": "text", "text": 1}]},
                         {"isError": True, "content": [{"type": "other", "text": SECRET}]}):
            child = DirectProbeTests.child(response)
            with self.subTest(response=response), \
                    mock.patch.object(host.relay, "_ChildSession", return_value=child):
                self.assert_boundary(adapter(Path.cwd()), "host_response_invalid")
            child.close.assert_called_once_with()

    def test_termination_failure_does_not_replace_communication_failure(self):
        for boundary in ("initialize", "response", "tool_error", "invalid_content", "success"):
            for close_raises in (False, True):
                response = ({**self.GOOD, "isError": True} if boundary == "tool_error" else
                            {**self.GOOD, "content": None} if boundary == "invalid_content" else self.GOOD)
                child = DirectProbeTests.child(response, clean=False)
                if boundary == "initialize":
                    child.result.side_effect = RuntimeError(SECRET)
                elif boundary == "response":
                    initialized = child.result.side_effect
                    child.result.side_effect = [next(initialized), RuntimeError(SECRET)]
                if close_raises:
                    child.close.side_effect = RuntimeError(SECRET)
                with self.subTest(boundary=boundary, close_raises=close_raises), \
                        mock.patch.object(host.relay, "_ChildSession", return_value=child) as launch:
                    reason = {"initialize": "host_initialize_failed", "response": "host_response_unavailable",
                              "tool_error": "host_tool_error", "invalid_content": "host_response_invalid",
                              "success": "host_cleanup_unknown"}[boundary]
                    self.assert_boundary(adapter(Path.cwd()), reason)
                child.close.assert_called_once_with()
                launch.assert_called_once()


class DownstreamCorrelationTests(unittest.TestCase):
    ALIASES = ("openai/toolCallId", "openai/tool_call_id", "codexCallId",
               "codex_call_id", "callId", "call_id")
    GOOD = {"content": [{"type": "text", "text": "ok"}], "isError": False}

    def test_only_outer_call_aliases_are_removed_from_each_transient_copy(self):
        common = {**META, "openai/threadId": PARENT, "openai/turnId": TURN,
                  "x-codex-turn-metadata": json.dumps({"thread_id": PARENT, "turn_id": TURN}),
                  "opaque": {"private": SECRET}}
        variants = [{}, *[{key: "outer-call"} for key in self.ALIASES],
                    {"call": {"id": "outer-call", "keep": SECRET}},
                    {"call": "opaque"},
                    {**{key: "outer-call" for key in self.ALIASES}, "call": {"id": "outer-call"}}]
        for extra in variants:
            metadata = copy.deepcopy({**common, **extra})
            original = copy.deepcopy(metadata)
            child = DirectProbeTests.child(self.GOOD)
            with self.subTest(extra=extra), mock.patch.object(host.relay, "_ChildSession", return_value=child):
                service = adapter(Path.cwd(), metadata=metadata)
                service._call("automation_update", {"mode": "view", "id": AUTOMATION})
            forwarded = json.loads(child.send.call_args_list[-1].args[0])["params"]["_meta"]
            expected = copy.deepcopy(metadata)
            for key in self.ALIASES:
                expected.pop(key, None)
            if isinstance(expected.get("call"), dict):
                expected["call"].pop("id", None)
            self.assertEqual(forwarded, expected)
            self.assertEqual(metadata, original)
            self.assertEqual(service._metadata, original)

    def test_two_child_reads_and_reservation_view_do_not_share_the_outer_claim(self):
        # Model the unmodified public wrapper's selection/fallback and the app's
        # duplicate guard, which does not include the downstream tool name.
        claimed, calls = set(), []
        aliases = self.ALIASES

        class Peer:
            def send(self, data):
                self.frame = json.loads(data)

            def result(self, request_id, **kwargs):
                if request_id == 1:
                    return {"protocolVersion": host.relay.PROTOCOL_VERSION, "capabilities": {"tools": {}},
                            "serverInfo": {"name": "offline", "version": "1"}}
                call = self.frame["params"]
                metadata = call["_meta"]
                call_id = next((metadata[k] for k in aliases if isinstance(metadata.get(k), str)
                                and metadata[k].strip()), None)
                if call_id is None and isinstance(metadata.get("call"), dict):
                    call_id = metadata["call"].get("id")
                call_id = call_id or "mcp-call-" + str(uuid4())
                key = ("local", metadata["threadId"], metadata["turnId"], call_id)
                if key in claimed:
                    raise host.relay.RelayError(response_reason="rpc_error")
                claimed.add(key)
                calls.append(call)
                if call["name"] == "read_thread":
                    value = read_result()
                    value["thread"]["id"] = call["arguments"]["threadId"]
                    return {"content": [{"type": "text", "text": json.dumps(value)}], "isError": False}
                if call != {"name": "automation_update", "arguments": {"mode": "view", "id": AUTOMATION},
                            "_meta": metadata}:
                    raise AssertionError("unexpected operation")
                return DownstreamCorrelationTests.GOOD

            def close(self):
                return True

        metadata = {**META, **{key: "outer-call" for key in aliases}, "call": {"id": "outer-call"}}
        original = copy.deepcopy(metadata)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            write_config(home, {**config_values(), "status": "PAUSED"})
            service = adapter(home, metadata=metadata, reviewer_ids=[CHILD, OTHER])
            with mock.patch.object(host.relay, "_ChildSession", side_effect=lambda *a, **kw: Peer()) as launch:
                self.assertEqual(service.read_child(CHILD).child_id, CHILD)
                self.assertEqual(service.read_child(OTHER).child_id, OTHER)
                self.assertEqual(service.view_heartbeat().status, "PAUSED")
            self.assertEqual(launch.call_count, 3)
        self.assertEqual([c["name"] for c in calls], ["read_thread", "read_thread", "automation_update"])
        self.assertEqual(len(claimed), 3)
        self.assertTrue(all(key[1:3] == (PARENT, TURN) and key[3] != "outer-call" for key in claimed))
        self.assertEqual(metadata, original)

    def test_direct_error_or_unknown_does_not_get_a_second_correlation_attempt(self):
        metadata = {**META, **{key: "outer-call" for key in self.ALIASES}, "call": {"id": "outer-call"}}
        for failure, expected in [("rejected", "rejected"), ("rpc", "unknown"), ("cleanup", "unknown")]:
            child = DirectProbeTests.child({**self.GOOD, "isError": failure == "rejected"},
                                          clean=failure != "cleanup")
            if failure == "rpc":
                child.result.side_effect = [next(child.result.side_effect),
                    host.relay.RelayError(response_reason="rpc_error")]
            with self.subTest(failure=failure), mock.patch.object(host.relay, "_ChildSession", return_value=child) as launch:
                self.assertEqual(adapter(Path.cwd(), metadata=metadata).send_direct_probe(OTHER), expected)
            launch.assert_called_once()
            self.assertEqual(child.send.call_count, 3)  # handshake + one call
            child.close.assert_called_once_with()


PEER = r'''
import json,sys
expected=json.loads(sys.argv[1]); response=json.loads(sys.argv[2]); mode=sys.argv[3]
for line in sys.stdin.buffer:
 request=json.loads(line)
 if request['method']=='initialize':
  value={'protocolVersion':request['params']['protocolVersion'],'capabilities':{'tools':{}},'serverInfo':{'name':'offline','version':'1'}}
 elif request['method']=='notifications/initialized':continue
 else:
  if request['params']!=expected:sys.exit(7)
  if mode=='error':response={'content':[{'type':'text','text':'PRIVATE_BODY_MUST_NOT_ESCAPE'}],'isError':True}
  value=response
 print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':value}),flush=True)
'''


class TransportTests(unittest.TestCase):
    def test_real_pipe_exchange_failure_and_termination_are_independent(self):
        peer = r'''
import json, sys
mode = sys.argv[1]
for line in sys.stdin:
    request = json.loads(line)
    if request['method'] == 'initialize':
        value = {'protocolVersion': request['params']['protocolVersion'], 'capabilities': {'tools': {}},
                 'serverInfo': {'name': 'offline', 'version': '1'}}
    elif request['method'] == 'notifications/initialized':
        continue
    else:
        if mode in ('malformed', 'nonzero'):
            print('PRIVATE_BODY_MUST_NOT_ESCAPE', flush=True)
            if mode == 'nonzero': sys.exit(3)
            continue
        if mode == 'partial':
            sys.stdout.write('{'); sys.stdout.flush(); continue
        value = {'content': [{'type': 'text', 'text': '{}' if mode == 'extra' else 'PRIVATE_BODY_MUST_NOT_ESCAPE'}],
                 'isError': False}
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': value}), flush=True)
    if request['method'] == 'tools/call' and mode == 'extra':
        print('{"jsonrpc":"2.0","id":2,"result":{}}', flush=True)
'''
        cases = [('malformed', 'host_response_json_invalid', 'confirmed'),
                 ('nonzero', 'host_response_json_invalid', 'unresolved'),
                 ('partial', 'host_response_timeout', 'confirmed'),
                 ('extra', 'host_response_extra', 'confirmed'),
                 ('inner', 'host_response_json_invalid', 'confirmed')]
        for mode, reason, termination in cases:
            service = adapter(Path.cwd(), command=[sys.executable, '-B', '-u', '-c', peer, mode],
                              timeout_seconds=0.5)
            children = []
            original = subprocess.Popen
            def launch(*args, **kwargs):
                child = original(*args, **kwargs)
                children.append(child)
                return child
            with self.subTest(mode=mode), mock.patch.object(host.relay.subprocess, 'Popen', side_effect=launch):
                with self.assertRaises(host.HostAdapterError) as caught:
                    service._json_call('wait_threads', {'targets': [{'threadId': CHILD, 'hostId': 'local'}],
                                                       'timeoutMs': 0})
            self.assertEqual(host.host_failure(caught.exception), {
                'operation': 'wait_threads', 'reason': reason, 'termination': termination})
            self.assertNotIn(SECRET, json.dumps(vars(caught.exception)))
            self.assertIsNotNone(children[0].poll())
            self.assertTrue(all(stream.closed for stream in
                                (children[0].stdin, children[0].stdout, children[0].stderr)))

    def test_fresh_state_snapshots_do_not_read_or_latch_history(self):
        from task_governance_tool.review_wait_runtime.review_wait_direct import _terminal
        service = adapter(Path.cwd())
        previous = None
        for status, thread_status, ended in [('completed', 'active', False), ('inProgress', 'active', False),
                                           ('failed', 'idle', True), ('interrupted', 'systemError', True),
                                           ('completed', 'idle', True)]:
            value = read_result()
            value['turns'][0].update(id=str(uuid4()), status=status)
            value['thread']['status']['type'] = thread_status
            with mock.patch.object(service, '_json_call', return_value=value) as call:
                observed = service.read_child(CHILD)
            call.assert_called_once_with('read_thread', {'threadId': CHILD, 'hostId': 'local',
                'turnLimit': 1, 'includeOutputs': False, 'maxOutputCharsPerItem': 1})
            self.assertEqual(_terminal(observed), ended)
            self.assertNotEqual(observed.turn_id, previous)
            previous = observed.turn_id
        for mutate in (lambda v: v.update(turns=[]),
                       lambda v: v['turns'].append(copy.deepcopy(v['turns'][0])),
                       lambda v: v['thread'].update(id=OTHER),
                       lambda v: v['turns'][0].update(id='invalid')):
            value = read_result()
            mutate(value)
            with mock.patch.object(service, '_json_call', return_value=value), self.assertRaises(host.HostAdapterError):
                service.read_child(CHILD)

    def test_direct_probe_real_offline_pipes_preserve_exact_arguments_and_reap(self):
        expected = {"name": "send_message_to_thread", "arguments": DirectProbeTests.arguments(), "_meta": META}
        response = {"content": [{"type": "text", "text": SECRET}], "isError": False}
        original = subprocess.Popen
        children = []

        def launch(*args, **kwargs):
            process = original(*args, **kwargs)
            children.append(process)
            return process

        for mode, outcome in [("success", "accepted"), ("error", "rejected")]:
            service = adapter(Path.cwd(), command=[sys.executable, "-B", "-u", "-c", PEER,
                              json.dumps(expected), json.dumps(response), mode], timeout_seconds=2)
            with mock.patch.object(host.relay.subprocess, "Popen", side_effect=launch):
                self.assertEqual(service.send_direct_probe(OTHER), outcome)
            self.assertIsNotNone(children[-1].poll())
            self.assertTrue(all(stream.closed for stream in [children[-1].stdin, children[-1].stdout, children[-1].stderr]))
        self.assertEqual(len(children), 2)

    def test_real_pipes_forward_unchanged_context_and_sanitize_errors_then_reap(self):
        arguments = {"threadId": CHILD, "hostId": "local", "turnLimit": 1,
                     "includeOutputs": False, "maxOutputCharsPerItem": 1}
        expected = {"name": "read_thread", "arguments": arguments, "_meta": META}
        response = {"content": [{"type": "text", "text": json.dumps(read_result())}], "isError": False}
        original = subprocess.Popen
        children = []

        def launch(*args, **kwargs):
            process = original(*args, **kwargs)
            children.append(process)
            return process

        for mode in ["success", "error"]:
            service = adapter(Path.cwd(), command=[sys.executable, "-B", "-u", "-c", PEER,
                              json.dumps(expected), json.dumps(response), mode], timeout_seconds=2)
            with mock.patch.object(host.relay.subprocess, "Popen", side_effect=launch):
                if mode == "success":
                    self.assertEqual(service.read_child(CHILD).status, "completed")
                else:
                    with self.assertRaisesRegex(host.HostAdapterError, "^host_call_failed$"):
                        service.read_child(CHILD)
            self.assertIsNotNone(children[-1].poll())
            self.assertTrue(all(stream.closed for stream in [children[-1].stdin, children[-1].stdout, children[-1].stderr]))


class ParentTurnStateReadTests(unittest.TestCase):
    """Model the host's caller-turn cancellation without a Desktop connection."""

    def exchange(self, operation, moment, event_thread=PARENT, event_turn=TURN, *, clean=True):
        service = adapter(Path.cwd())
        calls, events = [], []
        caller_ended, subscribed = False, False
        subscriptions, event_subscriptions = [], []

        def end_turn():
            nonlocal caller_ended
            events.append((event_thread, event_turn))
            event_subscriptions.append(subscribed)
            if subscribed and (event_thread, event_turn) == (PARENT, TURN):
                caller_ended = True

        if moment == 'before':
            end_turn()

        class Peer:
            def send(self, data):
                self.frame = json.loads(data)

            def result(self, request_id, **kwargs):
                nonlocal subscribed
                if request_id == 1:
                    return {"protocolVersion": host.relay.PROTOCOL_VERSION, "capabilities": {"tools": {}},
                            "serverInfo": {"name": "offline", "version": "1"}}
                call = self.frame['params']
                calls.append(call)
                subscribed = call['name'] == 'wait_threads'
                if subscribed:
                    subscriptions.append('subscribe')
                try:
                    if moment == 'during':
                        end_turn()
                    if caller_ended:
                        raise host.relay.RelayError(response_reason='rpc_error')
                    value = read_result() if call['name'] == 'read_thread' else wait_result()
                    return {"content": [{"type": "text", "text": json.dumps(value)}], "isError": False}
                finally:
                    if subscribed:
                        subscriptions.append('unsubscribe')
                    subscribed = False

            def close(self):
                if moment == 'after':
                    end_turn()
                return clean

        with mock.patch.object(host.relay, '_ChildSession', return_value=Peer()) as launch:
            try:
                result = (service.read_child(CHILD) if operation == 'read_thread'
                          else service.wait_children([CHILD], timeout_ms=0))
            except host.HostAdapterError as error:
                result = error
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(events, [(event_thread, event_turn)])
        self.assertFalse(subscribed)
        self.assertEqual(subscriptions, ['subscribe', 'unsubscribe'] if operation == 'wait_threads' else [])
        self.assertEqual(event_subscriptions, [operation == 'wait_threads' and moment == 'during'])
        self.assertEqual(caller_ended, operation == 'wait_threads' and moment == 'during'
                         and (event_thread, event_turn) == (PARENT, TURN))
        self.assertEqual(calls[0]['_meta']['threadId'], PARENT)
        self.assertEqual(calls[0]['_meta']['turnId'], TURN)
        self.assertEqual(calls[0]['_meta']['nested'], META['nested'])
        return result, calls[0]

    def test_old_wait_route_is_cancelled_only_during_its_calling_turn_end(self):
        for moment in ('before', 'during', 'after'):
            for thread, turn in ((PARENT, TURN), (OTHER, TURN), (PARENT, OTHER)):
                with self.subTest(moment=moment, event_thread=thread, event_turn=turn):
                    result, _ = self.exchange('wait_threads', moment, thread, turn)
                    if moment == 'during' and (thread, turn) == (PARENT, TURN):
                        self.assertIsInstance(result, host.HostAdapterError)
                        self.assertEqual(host.host_failure(result), {
                            'operation': 'wait_threads', 'reason': 'host_rpc_error', 'termination': 'confirmed'})
                    else:
                        self.assertIsInstance(result, host.WaitSnapshot)

    def test_dedicated_reviewer_read_survives_before_during_and_after_parent_turn_end(self):
        for moment in ('before', 'during', 'after'):
            for thread, turn in ((PARENT, TURN), (OTHER, TURN), (PARENT, OTHER)):
                with self.subTest(moment=moment, event_thread=thread, event_turn=turn):
                    result, call = self.exchange('read_thread', moment, thread, turn)
                    self.assertEqual(result, host.ChildTurn(CHILD, TURN, 'completed', 'notLoaded'))
                    self.assertEqual(call['name'], 'read_thread')
                    self.assertEqual(call['arguments'], {'threadId': CHILD, 'hostId': 'local',
                        'turnLimit': 1, 'includeOutputs': False, 'maxOutputCharsPerItem': 1})
                    self.assertNotIn(SECRET, repr(result))

    def test_ending_parent_does_not_mask_unconfirmed_helper_cleanup(self):
        result, _ = self.exchange('read_thread', 'during', clean=False)
        self.assertEqual(host.host_failure(result), {
            'operation': 'read_thread', 'reason': 'host_cleanup_unknown', 'termination': 'unresolved'})

    def test_invalid_reviewer_read_is_sanitized_and_not_retried(self):
        service = adapter(Path.cwd())
        value = read_result()
        value['thread']['id'] = OTHER
        with mock.patch.object(service, '_json_call', return_value=value) as call:
            with self.assertRaises(host.HostAdapterError) as caught:
                service.read_child(CHILD)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(host.host_failure(caught.exception), {
            'operation': 'read_thread', 'reason': 'host_response_invalid', 'termination': 'confirmed'})
        self.assertIsNone(host.read_failure(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
