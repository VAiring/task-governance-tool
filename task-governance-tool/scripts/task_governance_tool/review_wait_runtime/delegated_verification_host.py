"""Public same-parent notification for an admitted verification and review result."""

import json
import re

from task_governance_tool.completion import FULL_GIT_OBJECT_ID
from task_governance_tool.review_continuation import identifier
from task_governance_tool.task_values import SQLITE_INT64_MAX
from . import review_wait_mcp_relay as protocol
from .managed_host import ParentNotificationHost, REPAIR_GUIDANCE, _finalization_notice, _host_text_length
from .review_wait_host import ChildTurn, HostAdapterError, _uuid, admit_executor_metadata, executor_turn_id


FAILURE_ACTIONS = {
    "runtime_unavailable": "Runnerの実行環境を確認できず、検証コマンドは起動していません。同じ固定対象を手動で検証し、その結果をVerification Receiptに記録できます。",
    "process_setup_failed": "Runnerの起動準備に失敗し、検証コマンドは起動していません。同じ固定対象を手動で検証し、その結果をVerification Receiptに記録できます。",
    "verification_failed": "検証結果を確認し、固定対象の修正が必要か判断してください。",
    "target_changed": "現在の対象と受付時の固定対象を照合し、作業を続ける対象を確認してください。",
    "preparation_stale": "元の検証試行は合格しています。受付時から変わったTask・契約の内容を確認し、現在の内容でレビュー資料を準備し直すか判断してください。",
    "target_unavailable": "検証開始前にGitの対象を確認できませんでした。Gitの状態を読み取れることを確認し、受付時の固定対象と照合してください。",
    "git_reconciliation_required": "受付後、Gitの対象を10分間照合できませんでした。Gitの読み取りを復旧し、元のRunner試行とレビュー準備の公開状況を照合してください。準備の復旧には元の完了経路を使用してください。",
    "verification_unknown": "保存済みの検証試行と結果を照合してください。結果が不明な試行を再実行しないでください。",
    "runner_unavailable": "元TaskのRunner設定と利用条件を確認してください。",
    "handoff_unavailable": "元Taskの検証結果とレビュー依頼の発行状況を確認してください。発行済みの依頼があれば、受付時の固定対象と照合してください。",
    "handoff_ignore_required": "レビュー出力先のGit除外を復旧し、元の受付と保存済み記録を確認してください。",
    "reconciliation_required": "元の検証試行と保存済みの準備を照合し、現在の対象で引き渡せるか確認してください。",
    "review_answer_attention": "該当する枠と取得済みの原本を確認してください。形式不備の枠は、同じ担当に追補を依頼するか元の親が判断してください。起動結果が不明な枠は元の起動記録を照合してください。",
}

_SLOT_ACTIONS = {
    "format_invalid": "元の担当へ形式の追補を依頼するか、親が判断してください。",
    "privacy_rejected": "原本の収集はプライバシー検査で拒否されました。保存可能な証跡を確認してください。",
    "capacity_exceeded": "原本が収集上限を超えました。元の担当と取得方法を確認してください。",
    "save_unknown": "元の保存意図と公開済みの原本を照合してください。",
    "registration_unknown": "元の登録意図と登録済みReceiptを照合してください。",
    "binding_mismatch": "発行済みの枠を、元の担当・チャット・初回ターンと照合してください。",
    "launch_unknown": "元の起動記録とチャットを照合してください。",
    "in_progress": "通知時点で実行中です。元の割当で回収を続けられます。",
    "collection_pending": "回答の回収を保留しています。同じ受付を再提示すると、元の担当と初回ターンから回収を再開できます。",
}


def failure_action(reason, issues=()):
    if reason != "review_answer_attention" or not issues:
        return FAILURE_ACTIONS[reason]
    return " ".join(f"枠{item['slot']} " + _SLOT_ACTIONS.get(item["reason"],
                    FAILURE_ACTIONS.get(item["reason"], "元の担当と回答の取得状況を確認してください。"))
                    for item in issues)


def admitted_turn(metadata, observed_caller=None):
    if observed_caller is None:
        return executor_turn_id(metadata)
    actual = admit_executor_metadata(metadata)
    if (type(observed_caller) is not ChildTurn or observed_caller.child_id != actual["threadId"]
            or observed_caller.status != "inProgress" or observed_caller.thread_status != "active"):
        raise HostAdapterError("caller_mismatch")
    turn = _uuid(observed_caller.turn_id)
    try:
        executor_turn = executor_turn_id(actual)
    except HostAdapterError as error:
        if error.executor_context == "turn_missing":
            return turn
        raise
    if executor_turn != turn:
        raise HostAdapterError("caller_mismatch")
    return turn


def _registered_repair_receipts(value, target_generation, reviewers):
    """Only actually rendered, effective facts about the exact registered batch qualify."""
    ids = value.get("observed_registered_receipt_ids")
    reviews = value.get("reviews")
    if (not isinstance(ids, list) or len(ids) != reviewers
            or ids != value.get("registered_receipt_ids")
            or any(not identifier(item, "tg_review_receipt_") for item in ids)
            or len(set(ids)) != len(ids) or not isinstance(reviews, dict)):
        return ()
    effective = {row["review_receipt_id"]: row.get("verdict") for row in reviews.get("current_receipts", ())
                 if isinstance(row, dict) and row.get("judgment_state") == "effective"
                 and row.get("review_receipt_id") in ids}
    if "changes_requested" in effective.values() or any(
            isinstance(row, dict) and row.get("review_receipt_id") in effective
            and row.get("target_generation") == target_generation
            and row.get("status") == "open" and row.get("severity") in {"high", "medium"}
            for row in reviews.get("current_findings", ())):
        return tuple(ids)
    return ()


class DelegatedVerificationHost(ParentNotificationHost):
    """A parent-bound host with one closed notice. The delegation journal owns effects."""

    def __init__(self, *, metadata, codex_home, confirmed_timezone, timezone_source,
                 command, cwd=None, timeout_seconds=20, timezone_reader=None, observed_caller=None):
        self._metadata = protocol.strict_json_loads(protocol._encode(admit_executor_metadata(metadata)))
        self._parent_id = self._metadata["threadId"]
        self._caller_turn = admitted_turn(self._metadata, observed_caller)
        self._observed_caller = observed_caller
        self._caller_checked = False
        self._notice_id = None
        self._notice_text = None
        self._failure_notice_base = None
        self._variable_notice = False
        self._send_started = False
        self._init_notification_state()
        self._configure_relay(codex_home=codex_home, confirmed_timezone=confirmed_timezone,
            timezone_source=timezone_source, command=command, cwd=cwd, timeout_seconds=timeout_seconds,
            timezone_reader=timezone_reader)

    def require_active_parent(self):
        """Fresh intake check before persisting an acceptance or starting a worker."""
        parent = self.read_parent()
        if (parent.child_id != self.parent_thread_id or parent.turn_id != self._caller_turn
                or parent.status != "inProgress" or parent.thread_status != "active"):
            raise HostAdapterError("caller_mismatch")
        self._caller_checked = True

    def _require_direct_send_turn(self):
        if self._observed_caller is not None and not self._caller_checked:
            raise HostAdapterError("caller_mismatch")
        return admitted_turn(self._metadata, self._observed_caller)

    def open_reviewers(self, repo, *, stopped, authorize_read, authorize_effect):
        from .worker_reviewer_host import open_worker_review_host
        return open_worker_review_host(repo, self._codex_home, stopped=stopped, authorize_read=authorize_read,
                                       authorize_effect=authorize_effect)

    def prepare_failure(self, notification_id, *, parent_thread_id, task_id,
                        target_generation, target_value, target_base_revision, reason, review_issues=None,
                        published_preparation=False, repair_guidance=False, resume_receipt=False):
        """Build the bound failure notice with fresh advice until sending starts."""
        probe = _uuid(notification_id, "invalid_probe_id")
        if not self._caller_checked or parent_thread_id != self.parent_thread_id:
            raise HostAdapterError("caller_mismatch")
        if (not identifier(task_id, "tg_task_")
                or type(target_generation) is not int or not 1 <= target_generation <= SQLITE_INT64_MAX
                or type(target_value) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", target_value)
                or type(target_base_revision) is not str or not FULL_GIT_OBJECT_ID.fullmatch(target_base_revision)
                or type(reason) is not str or reason not in FAILURE_ACTIONS):
            raise HostAdapterError("invalid_host_configuration")
        notice = {
            "notification_id": probe, "parent_thread_id": self.parent_thread_id, "task_id": task_id,
            "target": {"target_kind": "git_snapshot", "target_generation": target_generation,
                       "target_value": target_value, "target_base_revision": target_base_revision},
            "status": "attention_required", "reason": reason, "next_action": FAILURE_ACTIONS[reason],
        }
        heading = ("委譲した検証のレビュー準備を確認してください。" if published_preparation
                   else "委譲した検証の結果をお知らせします。自動レビューの起動は0件です。")
        if reason == "review_answer_attention":
            from ..delegated_verification_repository import REVIEW_RESULTS
            if (type(review_issues) is not list or not 1 <= len(review_issues) <= 8
                    or any(type(item) is not dict or set(item) != {"slot", "reason"}
                           or type(item["slot"]) is not int or not 1 <= item["slot"] <= 8
                           or type(item["reason"]) is not str or item["reason"] not in REVIEW_RESULTS - {"ok"}
                           for item in review_issues)
                    or len({item["slot"] for item in review_issues}) != len(review_issues)):
                raise HostAdapterError("invalid_host_configuration")
            heading = "委譲したレビューで元の親による確認が必要です。"
            notice["review_issues"] = review_issues
            notice["next_action"] = failure_action(reason, review_issues)
        elif review_issues is not None or repair_guidance:
            raise HostAdapterError("invalid_host_configuration")
        base = heading + "\n" + json.dumps(notice, ensure_ascii=False, separators=(",", ":"))
        message = base
        if repair_guidance:
            notice["next_action"] += " " + REPAIR_GUIDANCE
            message = heading + "\n" + json.dumps(notice, ensure_ascii=False, separators=(",", ":"))
        with self._prompt_lock:
            if self._notice_id is not None and (probe != self._notice_id or base != self._failure_notice_base):
                raise HostAdapterError("caller_mismatch")
            if probe in self._sent_probes:
                if not resume_receipt and message != self._notice_text:
                    raise HostAdapterError("caller_mismatch")
                # Only this sending host can keep matching the attempted body.
                return
            self._failure_notice_base = base
            self._notice_id, self._notice_text = probe, message
            self._variable_notice = reason == "review_answer_attention"

    def prepare_finalization(self, offer, report, *, issued_reviewers=()):
        """Bind only the retained initial-round report to this offer's parent and target."""
        basis = offer.basis
        target = dict(contract_revision=basis.contract_revision, target_kind="git_snapshot",
                      target_value=basis.target_value, target_base_revision=basis.target_base_revision,
                      target_generation=basis.target_generation)
        if (not offer.auto_finalize or not self._caller_checked or self.parent_thread_id != offer.parent_id
                or report.get("target") != target or report.get("continuation_id") is not None):
            raise HostAdapterError("caller_mismatch")
        probe = offer.notification_id
        with self._prompt_lock:
            if (probe in self._sent_probes or self._notice_id is not None
                    and (self._notice_id != probe or probe not in self._receipt_headers)):
                raise HostAdapterError("host_call_failed")
            prompt, header, rendered = _finalization_notice(probe, self.parent_thread_id, basis.task_id, report,
                previous_header=self._receipt_headers.get(probe), wait_observation=None,
                encode_call=super()._tool_call_bytes, issued_reviewers=issued_reviewers)
            self._receipt_headers[probe] = header
            self._notice_id, self._notice_text = probe, prompt
            self._variable_notice = True
            envelope, _ = self._receipt_frame(probe)
            if (prompt.endswith("\n" + REPAIR_GUIDANCE)
                    and _host_text_length(envelope + prompt) <= self._receipt_read_limit(probe)):
                # A shortened parent read may correlate without exposing guidance at the end.
                return _registered_repair_receipts(rendered, basis.target_generation, offer.reviewers)
            return ()

    def has_attempted_notice(self, probe):
        """Only the live sender retains the attempted slot-attention body."""
        with self._prompt_lock:
            return probe == self._notice_id and probe in self._sent_probes

    def observe_receipt(self, probe, send_parent_turn, *, deadline=None):
        if self._variable_notice and not self.has_attempted_notice(probe):
            return None
        return super().observe_receipt(probe, send_parent_turn, deadline=deadline)

    def _receipt_read_limit(self, probe):
        return 20000 if probe in self._receipt_headers else super()._receipt_read_limit(probe)

    def _direct_prompt(self, probe):
        if self._notice_id is None or probe != self._notice_id:
            raise HostAdapterError("invalid_probe_id")
        return self._notice_text

    def send_direct_probe(self, probe_id):
        self._direct_prompt(probe_id)
        return super().send_direct_probe(probe_id)

    def _admit_call(self, name, args):
        if (type(args) is not dict or args.get("threadId") != self.parent_thread_id
                or args.get("hostId") != "local"):
            raise HostAdapterError("unsupported_host_operation")
        if name == "read_thread":
            fields = {"threadId", "hostId", "turnLimit", "includeOutputs", "maxOutputCharsPerItem"}
            if (type(args.get("turnLimit")) is int and args["turnLimit"] == 1
                    and type(args.get("maxOutputCharsPerItem")) is int):
                if set(args) == fields and args["includeOutputs"] is False and args["maxOutputCharsPerItem"] == 1:
                    return
                if (self._notice_id is not None and args.get("includeOutputs") is True
                        and args["maxOutputCharsPerItem"] == self._receipt_read_limit(self._notice_id)
                        and (set(args) == fields or set(args) == fields | {"cursor"}
                             and type(args["cursor"]) is str and 0 < len(args["cursor"]) <= 4096)):
                    return
        elif (name == "send_message_to_thread" and set(args) == {"threadId", "hostId", "prompt"}
                and self._notice_id is not None and self._notice_id in self._sent_probes
                and args["prompt"] == self._notice_text):
            return
        raise HostAdapterError("unsupported_host_operation")

    def _request(self, name, arguments, *, timeout=None):
        self._admit_call(name, arguments)
        if name == "send_message_to_thread":
            with self._prompt_lock:
                if self._send_started:
                    raise HostAdapterError("host_call_failed")
                self._send_started = True
        return super()._request(name, arguments, timeout=timeout)

    def _tool_call_bytes(self, name, arguments):
        self._admit_call(name, arguments)
        return super()._tool_call_bytes(name, arguments)
