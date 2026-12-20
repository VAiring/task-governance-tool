"""Fixed public host operations for an admitted single-call review wait."""

from uuid import uuid4
import json
import time
import threading
import re

from task_governance_tool.task_values import TaskValidationError, validate_choice, validate_task_id, validate_text
from .review_wait_host import (PublicMcpHost, HostAdapterError, _automation_id, _uuid,
                              thread_page, annotate_read_failure, unknown_host_effect)
from . import review_wait_mcp_relay as protocol


def _host_text_length(value):
    # The public desktop host limits JavaScript strings in UTF-16 code units.
    return len(value.encode("utf-16-le", errors="surrogatepass")) // 2


def fallback_prompt(task_id, *, legacy=False):
    validate_task_id(task_id)
    occurrence = "" if legacy else "この通知が終了済み・置換済みの待機に属する場合は、その待機を再開しないでください。"
    return (
        f"元Task {task_id} の独立レビューを確認する時刻です。保存済みの元Packet・レビュー依頼と"
        "実際のレビュワーを使って既存のレビュー結果処理を続けてください。"
        f"{occurrence}"
        "健全な未完了レビューがある場合は、同じTaskと実レビュワーを渡す review_wait_wait を"
        "一度呼んで再待機してください。予約の作成・削除や個別ACK・状態確認は不要です。"
        "この通知をPASSやTask完了の証拠にせず、不明な操作を再試行しないでください。"
        "変化や要対応事項がなければ静かに終了し、完了・失敗・ユーザー対応が必要な場合に知らせてください。"
    )


NOTIFICATION_OBSERVATION_GUIDANCE = (
    "\nこの通知のworker観測は送信前の時点です。送信中は同一workerが稼働し、"
    "送信結果がacceptedまたはunknownなら、受領を最大120秒かつ元の20分期限内で観測します。"
    "受領確認、観測不能、取消、期限到達など既存の終了条件で観測を終了します。"
    "これは将来の終了条件の説明であり、終了確認ではありません。本通知自身の送信結果・受領はまだ未確定です。"
    "古い観測を現在状態に読み替えず、要求phase、worker、timer/send/receipt、runtime、"
    "観測範囲内の担当と処理を分けて報告し、範囲外はunknownを保持してください。追加ACK/stopは不要です。"
)


REPAIR_GUIDANCE = ("指摘の原因と本来満たすべき条件を特定してください。今回のTask内で同じ条件を使う"
                   "別の入口と状態を確認し、修正結果を確かめてから再レビューしてください。")


def _reports_change_request(result, *, issued_reviewers=None):
    reviews = result.get("reviews")
    if not isinstance(reviews, dict):
        return False  # The finalizer could not match current Task and target.
    counts = reviews.get("counts")
    requested = counts.get("changes_requested_current_generation") if isinstance(counts, dict) else None
    if type(requested) is int and requested > 0:
        return True
    target = result.get("target") or {}
    findings = reviews.get("current_findings")
    receipts = reviews.get("current_receipts")
    if isinstance(receipts, list) and isinstance(findings, list):
        effective = {row["review_receipt_id"] for row in receipts if isinstance(row, dict)
                     and isinstance(row.get("review_receipt_id"), str) and row.get("judgment_state") == "effective"}
        for finding in findings:
            if (isinstance(finding, dict) and finding.get("target_generation") == target.get("target_generation")
                    and isinstance(finding.get("review_receipt_id"), str) and finding["review_receipt_id"] in effective
                    and finding.get("status") == "open" and finding.get("severity") in ("high", "medium")):
                return True

    # Originals can arrive separately before atomic registration. Once registered,
    # the current judgments above take precedence over the immutable original text.
    stages = result.get("stages")
    if (not isinstance(stages, dict) or stages.get("registration") not in ("not_started", "dispatching")
            or result.get("observed_registered_receipt_ids") != []):
        return False
    originals = result.get("originals")
    if not isinstance(receipts, list) or not isinstance(originals, list):
        return False
    judged = set()
    for row in receipts:
        if not isinstance(row, dict) or not isinstance(row.get("reviewer_key"), str):
            return False
        if not (result.get("continuation_id") and row.get("judgment_state") == "pending_reassessment"):
            judged.add(row["reviewer_key"])
    for original in originals:
        if not isinstance(original, dict) or original.get("status") != "available":
            continue
        review = original.get("review")
        if not isinstance(review, dict):
            continue
        # Legacy reports preserve the original strings. Compare using registration's
        # text and choice rules without rewriting the original in the delivered body.
        try:
            reviewer = validate_text("reviewer_key", review.get("reviewer"), required=True, limit=500)
            validate_choice("receipt_kind", review.get("kind"), ("independent",), "invalid_review_evidence")
            validate_choice("verdict", review.get("verdict"), ("changes_requested",), "invalid_review_evidence")
        except TaskValidationError:
            continue
        if reviewer not in judged and (issued_reviewers is None or reviewer in issued_reviewers):
            return True
    return False


def _finalization_notice(probe, parent_thread_id, task_id, result, *, previous_header, wait_observation, encode_call,
                         issued_reviewers=None):
    """Render the report and its receipt header using the actual relay frame limit."""
    _uuid(probe)
    if result.get("task_id") != task_id:
        raise HostAdapterError("host_call_failed")
    target = result.get("target")
    if (type(target) is not dict or set(target) != {"contract_revision", "target_kind", "target_value",
                                                   "target_base_revision", "target_generation"}
            or type(target["contract_revision"]) is not int or target["contract_revision"] < 0
            or type(target["target_generation"]) is not int or target["target_generation"] < 1
            or target["target_kind"] != "git_snapshot"
            or type(target["target_value"]) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", target["target_value"])
            or type(target["target_base_revision"]) is not str
            or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", target["target_base_revision"])):
        raise HostAdapterError("host_call_failed")
    value = dict(result)
    if wait_observation is not None:
        value["wait_observation"] = wait_observation
    value["delivery"] = {"source_body": "complete", "omitted_fields": [],
                         "receipt_scope": "notification_correlation_only"}
    identity = {"version": 1, "notification_id": probe, "parent_thread_id": parent_thread_id,
                "task_id": task_id, "target": target}
    if result.get("continuation_id") is not None:
        from task_governance_tool.review_continuation import identifier
        if (not identifier(result["continuation_id"], "tg_review_continuation_")
            or type(result.get("continuation_sequence")) is not int or not 1 <= result["continuation_sequence"] <= 64):
            raise HostAdapterError("host_call_failed")
        identity.update(version=2, continuation_id=result["continuation_id"],
            continuation_sequence=result["continuation_sequence"])
    prefix = (f"レビュー結果通知 {probe}。元Task {task_id} の処理結果です。\n"
              + "通知照合: " + json.dumps(identity, ensure_ascii=False, separators=(",", ":")) + "\n")
    # The complete identity must precede the variable body in a bounded read.
    if _host_text_length(prefix) > 2000:
        raise HostAdapterError("host_call_failed")
    if previous_header is not None and previous_header != prefix:
        raise HostAdapterError("host_call_failed")  # Refresh never rebinds the target.
    suffix = (
        "\n実際に届いた本文で元Task・対象世代の一致、status=completed、各段階の成功とTaskのdone、"
        "報告に必要な実結果が確認でき、未解決の矛盾や要対応事項がなければ、追加のガイド読取り・"
        "定例状態照会・成功済み処理の再実行なしで直接報告してください。"
        "低重大度・解消済みも含む全Finding、警告、制限、not_recordedの事実を隠さず伝えてください。"
        "completion_gateは完了前の観測です。summary_refは同じ応答内のJSON Pointerで示す本文を参照し、追加読取りは不要です。"
        "それらの存在だけで直接報告の対象外にはなりません。ok=true、レビュー終了やPASS、送信受付、"
        "通知照合、delivery.source_body=completeというラベルだけでは完了や未読内容を証明できません。"
        "不完全・不明・失敗・矛盾・判断や修正が必要な結果は"
        "references/task_workflow.md#continue-after-reviews の既存手順を使ってください。"
        "個別ACKや通知の再送は不要です。次のTaskの正本読取りと既存ゲートは引き続き必要です。"
    )
    if _reports_change_request(result, issued_reviewers=issued_reviewers):
        suffix += "\n" + REPAIR_GUIDANCE
    if wait_observation is not None:
        suffix += NOTIFICATION_OBSERVATION_GUIDANCE
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    (prefix + raw + suffix).encode("utf-8")  # Reject invalid text before size-only fallback.
    try:
        encode_call("send_message_to_thread", {"threadId": parent_thread_id,
            "hostId": "local", "prompt": prefix + raw + suffix})
    except protocol.RelayError:
        # This is the actual local relay frame bound, not an assumed host
        # send limit. Do not present this exceptional notice as full delivery.
        included = {"ok", "status", "task_id", "target", "task_title", "stages", "registered_receipt_ids",
                    "commit_id", "candidate_commit_id", "task_status", "blocking_code", "next_action", "unavailable"}
        value = {key: item for key, item in result.items() if key in included}
        if wait_observation is not None:
            value["wait_observation"] = wait_observation
        value["delivery"] = {"source_body": "incomplete", "omitted_fields": sorted(set(result) - included),
            "receipt_scope": "notification_correlation_only", "limitation": "local_relay_frame_limit",
            "max_frame_bytes": protocol.MAX_MESSAGE_BYTES,
            "recovery": "Full result delivery failed before sending: the encoded public tool call exceeds the local relay frame limit. Use the retained finalization_command with --check to recover the omitted results. Do not treat this notice as complete delivery."}
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        encode_call("send_message_to_thread", {"threadId": parent_thread_id,
            "hostId": "local", "prompt": prefix + raw + suffix})
    return prefix + raw + suffix, prefix, value


class ParentNotificationHost(PublicMcpHost):
    """One-shot sending and public receipt matching for a fixed same-parent body."""

    def _init_notification_state(self):
        self._sent_probes = set()
        self._prompt_lock = threading.RLock()
        self._receipt_headers = {}

    def _receipt_read_limit(self, probe):
        return 4096

    def send_direct_probe(self, probe_id):
        with self._prompt_lock:
            probe = _uuid(probe_id, "invalid_probe_id")
            if probe in self._sent_probes:
                raise HostAdapterError("host_call_failed")
            # Freeze before invoking transport, including rejected/unknown
            # outcomes. Receipt must compare the exact attempted notification.
            self._sent_probes.add(probe)
            return super().send_direct_probe(probe)

    def observe_receipt(self, probe, send_parent_turn, *, deadline=None):
        """Find the first receipt after this attempt's fresh pre-send turn.

        Neither unrelated user input nor a plain assistant echo is a receipt.
        A newest-first scan must reach the pre-send fence before choosing its
        oldest match. Missing history, cycles or exhaustion stay unconfirmed.
        Cursors, fence and event bodies are transient; restart never resumes it.
        """
        _uuid(probe)
        _uuid(send_parent_turn)
        self._validated_receipt_pages = []
        try:
            return self._observe_receipt(probe, send_parent_turn, deadline=deadline)
        except HostAdapterError as error:
            raise annotate_read_failure(error, "notification_receipt", len(self._validated_receipt_pages))

    def _read_receipt_page(self, probe, maximum, cursor, remaining):
        """Expose only state/navigation and a validated event-match boolean."""
        arguments = {"threadId": self.parent_thread_id, "hostId": "local", "turnLimit": 1,
                     "includeOutputs": True, "maxOutputCharsPerItem": maximum}
        if cursor is not None:
            arguments["cursor"] = cursor
        def validate(value):
            page = thread_page(value, self.parent_thread_id)
            return page, self._receipt_event(value, probe, maximum)
        result = self._validated_read_thread(arguments, validate, timeout=remaining)
        self._validated_receipt_pages.append(result)
        return result

    def _observe_receipt(self, probe, send_parent_turn, *, deadline=None):
        maximum = self._receipt_read_limit(probe)
        bound = time.monotonic() + self._timeout
        if deadline is not None:
            bound = min(bound, deadline)
        cursor, candidate = None, None
        seen_turns, seen_cursors = set(), set()
        for _ in range(16):
            remaining = bound - time.monotonic()
            if remaining <= 0:
                return None
            page, matching_event = self._read_receipt_page(probe, maximum, cursor, remaining)
            parent = page.snapshot
            if time.monotonic() >= bound or parent.turn_id in seen_turns:
                return None
            if parent.turn_id == send_parent_turn:
                return candidate  # Never accept an event in/before the fence.
            seen_turns.add(parent.turn_id)
            if matching_event:
                candidate = parent.turn_id
            cursor = page.next_cursor
            if (not page.has_more or type(cursor) is not str or not cursor
                    or len(cursor) > 4096 or cursor in seen_cursors):
                return None
            seen_cursors.add(cursor)
        return None

    def _receipt_frame(self, probe):
        envelope = ("<codex_delegation>\n  <source_thread_id>" + self.parent_thread_id
                    + "</source_thread_id>\n  <input>")
        expected = envelope + self._direct_prompt(probe) + "</input>\n</codex_delegation>"
        return envelope, expected

    def _receipt_event(self, value, probe, maximum):
        """A truncated prefix establishes correlation, not full-body integrity."""
        envelope, expected = self._receipt_frame(probe)
        for item in value["turns"][0]["items"]:
            if (type(item) is dict and item.get("type") == "functionCallOutput"
                    and item.get("name") == "send_message_to_thread"
                    and item.get("namespace") == "codex_app"):
                output = item.get("output")
                if (type(output) is dict and output.get("truncated") is False
                        and output.get("text") == expected):
                    return True
                if type(output) is not dict or output.get("truncated") is not True:
                    continue
                text = output.get("text")
                original = output.get("originalChars")
                header = self._receipt_headers.get(probe)
                # Public read_thread returns a UTF-16 prefix and originalChars.
                # Require the whole identity, the matching visible prefix and
                # host-reported length. Neither a prose echo nor sender digest
                # authenticates a receipt; event/parent/new-turn checks do that.
                if (header is not None and type(text) is str and type(original) is int
                        and original == _host_text_length(expected) > maximum
                        and _host_text_length(text) == maximum
                        and text.startswith(envelope + header)
                        and expected.encode("utf-16-le", errors="surrogatepass").startswith(
                            text.encode("utf-16-le", errors="surrogatepass"))):
                    return True
        return False


class ManagedHost(ParentNotificationHost):
    def __init__(self, *, task_id, **kwargs):
        self.task_id = validate_task_id(task_id)
        self._finalization_prompts = {}
        self._init_notification_state()
        self._wait_observations = {}
        self._finalization_results = {}
        super().__init__(**kwargs)

    def _receipt_read_limit(self, probe):
        return 20000 if probe in self._finalization_prompts or probe in self._wait_observations else 4096

    def set_wait_observation(self, probe, observed):
        with self._prompt_lock:
            _uuid(probe)
            if (probe in self._sent_probes or observed["identity"]["task_id"] != self.task_id
                    or observed["identity"]["parent_thread_id"] != self.parent_thread_id
                    or observed["identity"]["probe_id"] != probe):
                raise HostAdapterError("host_call_failed")
            # Copy/freeze all nested values before sending; no later observation
            # or receipt update rewrites the attempted body.
            self._wait_observations[probe] = json.loads(json.dumps(observed, allow_nan=False))
            if probe in self._finalization_results:
                self._set_finalization_result(probe, self._finalization_results[probe])

    def set_finalization_result(self, probe, result):
        with self._prompt_lock:
            self._set_finalization_result(probe, result)

    def _set_finalization_result(self, probe, result):
        if probe in self._sent_probes:
            raise HostAdapterError("host_call_failed")
        prompt, header, _ = _finalization_notice(probe, self.parent_thread_id, self.task_id, result,
            previous_header=self._receipt_headers.get(probe), wait_observation=self._wait_observations.get(probe),
            encode_call=self._tool_call_bytes)
        self._finalization_results[probe] = result
        self._finalization_prompts[probe] = prompt
        self._receipt_headers[probe] = header

    def set_wait_failure(self, probe, binding, reason, *, continuation_id=None, continuation_sequence=0):
        """Fixed failure notice, correlated by the same immutable probe header.

        It asserts no review verdict, registration, Git or Task completion.
        The worker has already proven exact basis, idle parent and timer deletion.
        """
        from .review_wait_direct_repository import DIRECT_REASONS
        from task_governance_tool.review_continuation import identifier
        _uuid(probe)
        if (binding.task_id != self.task_id or binding.parent_thread_id != self.parent_thread_id
            or reason not in DIRECT_REASONS or type(continuation_sequence) is not int
            or continuation_id is None and continuation_sequence != 0
            or continuation_id is not None and (not identifier(continuation_id, "tg_review_continuation_")
                or type(continuation_sequence) is not int or not 1 <= continuation_sequence <= 64)):
            raise HostAdapterError("host_call_failed")
        target = {key: getattr(binding, key) for key in ("contract_revision", "target_kind", "target_value",
            "target_base_revision", "target_generation")}
        identity = dict(version=2, notification_id=probe, parent_thread_id=self.parent_thread_id,
            task_id=self.task_id, target=target, continuation_id=continuation_id, continuation_sequence=continuation_sequence)
        prefix = (f"レビュー待機失効通知 {probe}。元Task {self.task_id} の待機は継続していません。\n"
            + "通知照合: " + json.dumps(identity, ensure_ascii=False, separators=(",", ":")) + "\n")
        body = dict(ok=False, status="attention_required", task_id=self.task_id, reason=reason,
            timer_cleanup="deleted", next_action="Preserve original results and known stages. Inspect the reported boundary; use explicit continuation only after known worker cleanup. Do not replay unknown effects.")
        prompt = prefix + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\nこの通知はPASSやTask完了の証拠ではありません。追加ACKや再送は不要です。"
        self._tool_call_bytes("send_message_to_thread", {"threadId": self.parent_thread_id, "hostId": "local", "prompt": prompt})
        with self._prompt_lock:
            if probe in self._sent_probes or probe in self._finalization_prompts:
                raise HostAdapterError("host_call_failed")
            self._finalization_prompts[probe] = prompt
            self._receipt_headers[probe] = prefix

    def create_heartbeat(self, rule):
        """The caller has already saved creation intent; one call, no retries."""
        try:
            self._created_name = "Taskgov review wait " + uuid4().hex
            texts = self._call("automation_update", {
                "mode": "create", "kind": "heartbeat", "destination": "thread",
                "targetThreadId": self.parent_thread_id,
                "name": self._created_name,
                "prompt": fallback_prompt(self.task_id), "rrule": rule, "status": "PAUSED",
            })
            if len(texts) != 2:
                raise ValueError
            receipt = protocol.strict_json_loads(texts[1])
            if (type(receipt) is not dict or set(receipt) != {"automationId", "mode", "status"}
                    or receipt["mode"] != "create" or receipt["status"] != "PAUSED"):
                raise ValueError
            automation = _automation_id(receipt["automationId"])
            if len(automation) > 128:
                raise ValueError
            self._automation_id = automation
            return automation
        except Exception as error:
            raise unknown_host_effect("heartbeat_create_unknown", error) from None

    def verify_created(self, rule, *, recovery=False):
        config = self._view_config()
        if (config.snapshot.status != "PAUSED" or config.snapshot.rule != rule
                or config.name != getattr(self, "_created_name", config.name)
                or (config.prompt != fallback_prompt(self.task_id)
                    and not (recovery and config.prompt == fallback_prompt(self.task_id, legacy=True)))):
            raise HostAdapterError("heartbeat_changed")
        return config.snapshot

    def _direct_prompt(self, probe):
        if probe in self._finalization_prompts:
            return self._finalization_prompts[probe]
        prompt = (
            f"レビュー待機通知 {probe}。元Task {self.task_id} の独立レビューが終了し、"
            "待機予約の削除を確認しました。保存済みの元Task・Packetのレビュー原本を回収し、"
            "既存のレビュー結果処理を続けてください。個別ACKやroutine status/viewは不要です。"
            "この通知自体はPASSやTask完了の証拠ではありません。予約の再作成や通知の再送は不要です。"
        )
        if probe in self._wait_observations:
            prompt += "\n待機観測: " + json.dumps(self._wait_observations[probe], ensure_ascii=False,
                allow_nan=False, separators=(",", ":")) + NOTIFICATION_OBSERVATION_GUIDANCE
        return prompt
