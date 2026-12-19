"""Official same-home App Server transport for a worker's fixed review slots."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import re
import sys
from time import monotonic

from ..review_answer import AnswerError, INPUT_LIMIT, ReviewDispatchRefused
from ..review_answer_collection import AnswerTurnInProgress, worker_source
from ..review_answer_host import _content_complete, _fail, _host_id, _uuid
from ..review_answer_item_pages import MAX_ITEMS, MAX_PAGES, PAGE_SIZE, _cursor
from . import item_reader
from .item_reader import _BeforeFirstMessage
from . import review_wait_mcp_relay as relay


class _HistoryReadTimeout(AnswerError):
    """A read-only host request was sent but its response deadline elapsed."""


class _WorkerSession(item_reader._ItemSession):
    """Drain model progress while idle. Queue only responses to client requests."""

    def _publish(self, frame):
        if frame is not None:
            try:
                message = relay.strict_json_loads(frame, max_bytes=self.response_bytes)
            except relay.RelayError:
                self._fail_response("response_json_invalid")
                return
            if type(message) is not dict:
                self._fail_response("response_envelope_invalid")
                return
            if "method" in message:
                if "id" in message:
                    # No approval, elicitation or dynamic execution is delegated.
                    self._fail_response("server_request_unsupported")
                elif type(message["method"]) is not str or "result" in message or "error" in message:
                    self._fail_response("response_envelope_invalid")
                return
        super()._publish(frame)


def _same_directory(raw, expected):
    if type(raw) is not str or not Path(raw).is_absolute():
        return False
    try:
        return Path(raw).resolve(strict=True) == expected
    except (ValueError, OSError):
        return False


def _settings(model, effort):
    if model is not None and (type(model) is not str
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+\-]{0,127}", model, re.ASCII)):
        _fail("shape", "binding_mismatch")
    if effort is not None and effort not in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"):
        _fail("shape", "binding_mismatch")


def _request_hash(item):
    _content_complete(item)
    if item.keys() - {"id", "type", "content", "clientId", "startedAtMs", "completedAtMs", "complete", "truncated",
                      "isTruncated", "textTruncated", "contentTruncated", "missingContent", "hasMoreContent"}:
        _fail("shape")
    parts = item.get("content")
    if type(parts) is not list or len(parts) != 1 or type(parts[0]) is not dict:
        _fail("shape")
    part = parts[0]
    if (part.keys() - {"type", "text", "text_elements"} or part.get("type") != "text"
            or type(part.get("text")) is not str):
        _fail("shape")
    try:
        raw = part["text"].encode("utf-8")
    except UnicodeError:
        _fail("unicode")
    spans = part.get("text_elements", [])
    if type(spans) is not list:
        _fail("shape")
    for span in spans:
        if (type(span) is not dict or span.keys() - {"byteRange", "placeholder"}
                or span.get("placeholder") is not None and type(span["placeholder"]) is not str):
            _fail("shape")
        bounds = span.get("byteRange")
        if (type(bounds) is not dict or set(bounds) != {"start", "end"}
                or any(type(n) is not int for n in bounds.values())
                or not 0 <= bounds["start"] <= bounds["end"] <= len(raw)):
            _fail("shape")
    return "sha256:" + sha256(raw).hexdigest()


class WorkerReviewerHost:
    """The caller reserves each effect in its journal before invoking it."""

    def __init__(self, repo, exchange, *, authorize_read, authorize_effect=None):
        self.repo = repo
        self._exchange = exchange
        self._authorize_read = authorize_read
        self._authorize_effect = authorize_effect
        self._created = set()

    def _read(self, method, params, *, before_dispatch=False):
        self._authorize_read()
        try:
            return self._exchange(method, params)
        except (_HistoryReadTimeout, TimeoutError):
            if not before_dispatch:
                raise
        # Only the failed read is repeated. The reservation and any prior
        # confirmed resume still belong to the caller's original attempt.
        self._authorize_read()
        return self._exchange(method, params)

    def _effect(self, method, params):
        if self._authorize_effect is not None:
            while self._authorize_effect() is True and method in ("thread/resume", "turn/start"):
                # A wait for the reservation store can outlive the empty-chat
                # observation. Refresh it before obtaining final authorization.
                self._require_empty(params["threadId"], before_resume=method == "thread/resume")
        return self._exchange(method, params)

    def _thread(self, result, expected=None, *, matches_directory=None):
        _content_complete(result)
        thread = result.get("thread")
        _content_complete(thread)
        reviewer = _uuid(thread.get("id"))
        cwd = thread.get("cwd")
        directory_matches = _same_directory(cwd, self.repo) if matches_directory is None else matches_directory(cwd)
        if (expected is not None and reviewer != expected or not directory_matches
                or thread.get("ephemeral") is not False or thread.get("forkedFromId") is not None
                or thread.get("parentThreadId") is not None):
            _fail("identity", "binding_mismatch")
        return thread

    def _open_result(self, result, model, effort, expected=None):
        thread = self._thread(result, expected)
        sandbox = result.get("sandbox")
        if (not _same_directory(result.get("cwd"), self.repo) or result.get("approvalPolicy") != "never"
                or type(sandbox) is not dict or sandbox.get("type") != "readOnly"
                or sandbox.get("networkAccess", False) is not False
                or model is not None and result.get("model") != model
                or effort is not None and result.get("reasoningEffort") != effort or thread.get("turns") != []):
            _fail("identity", "binding_mismatch")
        return thread["id"]

    def create_reviewer(self, *, model=None, effort=None):
        _settings(model, effort)
        # This history contract exposes the exact pre-first-message state even
        # before an empty persistent thread has been materialized.
        params = dict(cwd=str(self.repo), sandbox="read-only", approvalPolicy="never", ephemeral=False,
                      historyMode="legacy")
        if model is not None:
            params["model"] = model
        if effort is not None:
            params["config"] = {"model_reasoning_effort": effort}
        result = self._effect("thread/start", params)
        reviewer = self._open_result(result, model, effort)
        if reviewer in self._created:
            _fail("conflict", "binding_mismatch")
        self._created.add(reviewer)
        return reviewer

    def _turn_page(self, reviewer, view="notLoaded", *, before_dispatch=False):
        return self._read("thread/turns/list", dict(threadId=reviewer, sortDirection="desc", itemsView=view, limit=2),
                          before_dispatch=before_dispatch)

    @staticmethod
    def _turns(page):
        if _cursor(page, 2) is not None:
            _fail("conflict", "binding_mismatch")
        return page["data"]

    def _require_empty(self, reviewer, *, before_resume=False):
        try:
            current = self._thread(self._read("thread/read", dict(threadId=reviewer, includeTurns=False),
                                              before_dispatch=True), reviewer)
            status = current.get("status")
            if status != {"type": "idle"} and not (before_resume and status == {"type": "notLoaded"}):
                _fail("conflict", "binding_mismatch")
            try:
                turns = self._turns(self._turn_page(reviewer, before_dispatch=True))
            except _BeforeFirstMessage:
                return
            if turns:
                _fail("conflict", "binding_mismatch")
        except AnswerError as exc:
            # This entire observation precedes the next resume or turn/start.
            raise ReviewDispatchRefused(exc.failure["class"], exc.failure["field"], exc.failure["reason"]) from None
        except OSError:
            raise ReviewDispatchRefused("collection_unavailable", reason="transport_unavailable") from None

    def _prepare_first_turn(self, reviewer, model, effort):
        if reviewer not in self._created:
            # Recovery may load only the journal's exact, still-empty dedicated thread.
            self._require_empty(reviewer, before_resume=True)
            params = dict(threadId=reviewer, cwd=str(self.repo), sandbox="read-only", approvalPolicy="never")
            if model is not None:
                params["model"] = model
            if effort is not None:
                params["config"] = {"model_reasoning_effort": effort}
            result = self._effect("thread/resume", params)
            try:
                self._open_result(result, model, effort, reviewer)
            except AnswerError as exc:
                if exc.failure["class"] == "binding_mismatch":
                    raise ReviewDispatchRefused("binding_mismatch", reason=exc.failure["reason"]) from None
                raise
        self._require_empty(reviewer)

    def start_review(self, reviewer_id, request, *, model=None, effort=None):
        reviewer = _uuid(reviewer_id)
        _settings(model, effort)
        if type(request) is not str or not request:
            _fail("shape")
        params = dict(threadId=reviewer, input=[dict(type="text", text=request)], approvalPolicy="never",
                      sandboxPolicy=dict(type="readOnly", networkAccess=False))
        if effort is not None:
            params["effort"] = effort
        if model is not None:
            params["model"] = model
        self._prepare_first_turn(reviewer, model, effort)
        result = self._effect("turn/start", params)
        _content_complete(result)
        turn = result.get("turn")
        _content_complete(turn)
        if turn.get("status") not in ("inProgress", "completed") or turn.get("error") is not None:
            _fail()
        self._created.discard(reviewer)
        return _uuid(turn.get("id"))

    def _one_turn(self, reviewer, turn_id, view="notLoaded", *, allow_ended_errors=False):
        turns = self._turns(self._turn_page(reviewer, view))
        if len(turns) != 1:
            _fail("conflict", "binding_mismatch")
        return self._checked_turn(turns[0], turn_id, view, allow_ended_errors=allow_ended_errors)

    @staticmethod
    def _checked_turn(turn, turn_id, view="notLoaded", *, allow_ended_errors=False):
        _content_complete(turn)
        if turn.get("id") != turn_id:
            _fail("identity", "binding_mismatch")
        status, error = turn.get("status"), turn.get("error")
        ordinary = status in ("inProgress", "completed") and error is None
        ended_error = allow_ended_errors and status in ("failed", "interrupted") and (error is None or type(error) is dict)
        if (turn.get("itemsView") != view or type(turn.get("items")) is not list
                or view == "notLoaded" and turn["items"]
                or "error" not in turn or not (ordinary or ended_error)):
            _fail()
        return turn

    def read_issued_first_turn(self, reviewer_id, turn_id, *, project_path_hash):
        """Observe only the first-turn state of a previously issued assignment."""
        from ..storage import normalized_path_for_hash

        reviewer, turn = _uuid(reviewer_id), _uuid(turn_id)

        def original_directory(raw):
            if type(raw) is not str or "\x00" in raw:
                return False
            path = Path(raw)
            if not path.is_absolute() or ".." in path.parts:
                return False
            # The recorded canonical path may have ceased to exist after a
            # legitimate relocation. Compare its issued spelling without a
            # discovery or resolution against the new checkout.
            return sha256(normalized_path_for_hash(path).encode("utf-8")).hexdigest() == project_path_hash

        try:
            response = self._read("thread/read", dict(threadId=reviewer, includeTurns=False))
        except item_reader._HistoryConflict:
            _fail("conflict", "binding_mismatch")
        try:
            metadata = self._thread(response, reviewer, matches_directory=original_directory)
            status = metadata.get("status")
            active = type(status) is dict and status.get("type") == "active"
            if (not active and status not in ({"type": "idle"}, {"type": "notLoaded"}, {"type": "systemError"})
                    or metadata.get("turns", []) != []):
                _fail("conflict", "binding_mismatch")
        except (AnswerError, UnicodeError):
            _fail("conflict", "binding_mismatch")
        try:
            page = self._turn_page(reviewer)
        except item_reader._HistoryConflict:
            _fail("conflict", "binding_mismatch")
        except Exception:
            # Authorization, transport or shutdown can interrupt the second
            # read. None can erase the active state already observed.
            if active:
                _fail("conflict", "binding_mismatch")
            raise
        try:
            return self._issued_status(metadata, self._turns(page), turn)
        except AnswerError:
            # A returned, inconsistent history cannot be treated as a failed read.
            _fail("conflict", "binding_mismatch")

    def _issued_status(self, metadata, turns, turn):
        if not turns:
            _fail("conflict", "binding_mismatch")
        if len(turns) == 2:
            # Newest first. Only historical admission can authenticate a later
            # turn against a registered supplement. Never read its contents.
            status = self._checked_turn(turns[1], turn, allow_ended_errors=True)["status"]
            _content_complete(turns[0])
            later = _uuid(turns[0].get("id"))
            if (later == turn or status == "inProgress" or self._checked_turn(turns[0], later)["status"] != "completed"
                    or metadata.get("status") not in ({"type": "idle"}, {"type": "notLoaded"})):
                _fail("conflict", "binding_mismatch")
            return status, later
        status = self._checked_turn(turns[0], turn, allow_ended_errors=True)["status"]
        if status == "inProgress":
            return "in_progress"
        thread_status = metadata.get("status")
        if thread_status not in ({"type": "idle"}, {"type": "notLoaded"}, {"type": "systemError"}):
            _fail("incomplete")
        return status

    def _items(self, reviewer, turn, mode):
        if mode == "legacy":
            complete = self._one_turn(reviewer, turn, "full")
            if complete["status"] != "completed":
                _fail()
            yield from complete["items"]
            return
        cursor, last = None, None
        cursors = set()
        for _ in range(MAX_PAGES):
            params = dict(threadId=reviewer, turnId=turn, sortDirection="asc", limit=PAGE_SIZE, cursor=cursor)
            page = self._read("thread/items/list", params)
            cursor = _cursor(page, PAGE_SIZE)
            for row in page["data"]:
                _content_complete(row)
                if row.get("turnId") != turn or type(row.get("item")) is not dict:
                    _fail("identity", "binding_mismatch")
                last = _host_id(row["item"].get("id"))
                yield row["item"]
            if cursor is None:
                break
            if cursor in cursors:
                _fail("conflict")
            cursors.add(cursor)
        else:
            _fail("bound")
        if last is None:
            _fail("missing")
        tail = self._read("thread/items/list", dict(threadId=reviewer, turnId=turn, sortDirection="asc",
                         limit=PAGE_SIZE, cursor={"type": "item", "itemId": last}))
        if _cursor(tail, PAGE_SIZE) is not None or tail["data"]:
            _fail("conflict", "binding_mismatch")

    def observe(self, reviewer_id, turn_id, request_digest):
        reviewer, turn = _uuid(reviewer_id), _uuid(turn_id)
        if type(request_digest) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", request_digest):
            _fail("shape", "binding_mismatch")
        metadata = self._thread(self._read("thread/read", dict(threadId=reviewer, includeTurns=False)), reviewer)
        if self._one_turn(reviewer, turn)["status"] == "inProgress":
            raise AnswerTurnInProgress(reviewer, turn)
        seen, source, answer = set(), None, None
        for item in self._items(reviewer, turn, metadata.get("historyMode")):
            if type(item) is not dict:
                _fail("shape")
            identifier = _host_id(item.get("id"))
            if identifier in seen or len(seen) >= MAX_ITEMS:
                _fail("conflict", "binding_mismatch")
            seen.add(identifier)
            if item.get("type") == "userMessage":
                if source is not None or _request_hash(item) != request_digest:
                    _fail("conflict", "binding_mismatch")
                source = identifier
            elif item.get("type") == "agentMessage" and item.get("phase") == "final_answer":
                _content_complete(item)
                if source is None or answer is not None or type(item.get("text")) is not str:
                    _fail("conflict")
                try:
                    raw = item["text"].encode("utf-8")
                except UnicodeError:
                    _fail("unicode")
                answer = (identifier, raw if len(raw) <= INPUT_LIMIT else None)
                del raw
        if source is None or answer is None:
            _fail("missing")
        if self._one_turn(reviewer, turn)["status"] != "completed":
            _fail()
        observation = dict(source_identity=dict(reviewer_session_id=reviewer, turn_id=turn, message_id=answer[0]),
            complete=True, terminal="completed", answer_source=worker_source("answer_observation"),
            terminal_source=worker_source("terminal_observation"))
        if answer[1] is None:
            observation["failure"] = {"class": "capacity_exceeded", "field": None, "reason": "bound"}
        else:
            observation["answer_bytes"] = answer[1]
        return observation


def _receive_response(child, request_id, expired, method):
    while True:
        message = child._message(relay.MAX_READ_RESPONSE_BYTES)
        item_reader.check_response(message, request_id, method)
        if message["id"] == request_id:
            return message
        if message["id"] not in expired:
            raise relay.RelayError()
        expired.remove(message["id"])


@contextmanager
def open_worker_review_host(repo, codex_home, *, stopped, authorize_read, authorize_effect=None):
    """Keep this owning App Server alive through the final observations."""
    child = None
    try:
        repo, home = Path(repo).resolve(strict=True), Path(codex_home).resolve(strict=True)
        executable = item_reader.installed_runtime(home)
        if stopped():
            _fail()
        child = _WorkerSession((str(executable), "app-server", "--listen", "stdio://"), repo, monotonic() + 60,
                               2, response_bytes=relay.MAX_READ_RESPONSE_BYTES, stdout_bytes=item_reader._TOTAL_BYTES)
        serial = 0
        expired = set()
        stream_writable = True

        def exchange(method, params):
            nonlocal serial, stream_writable
            if stopped() or not stream_writable:
                if method in {"thread/start", "thread/resume", "turn/start"}:
                    raise ReviewDispatchRefused("collection_unavailable", reason="transport_unavailable")
                raise AnswerError("collection_unavailable", reason="transport_unavailable")
            serial += 1
            child.deadline = monotonic() + 60
            try:
                child.send(relay._encode(dict(id=serial, method=method, params=params)))
            except (OSError, relay.RelayError):
                # The stdio frame may have been partially written.
                stream_writable = False
                raise AnswerError("collection_unavailable", reason="transport_unavailable") from None
            try:
                message = _receive_response(child, serial, expired, method)
                if "error" in message:
                    item_reader.check_empty_thread_error(method, params, message["error"])
                    raise relay.RelayError()
            except relay.RelayError as error:
                if error.response_reason == "response_timeout":
                    expired.add(serial)
                    if method in {"thread/read", "thread/turns/list", "thread/items/list"}:
                        raise _HistoryReadTimeout("collection_unavailable", reason="transport_unavailable") from None
                raise AnswerError("collection_unavailable", reason="transport_unavailable") from None
            return message["result"]

        initialized = exchange("initialize", dict(clientInfo=dict(name="taskgov-worker-review", version="1"),
            capabilities=dict(experimentalApi=True, optOutNotificationMethods=item_reader._STARTUP_NOTIFICATIONS)))
        if not _same_directory(initialized.get("codexHome"), home):
            _fail("identity", "binding_mismatch")
        child.send(relay._encode(dict(method="initialized", params={})))
        yield WorkerReviewerHost(repo, exchange, authorize_read=authorize_read, authorize_effect=authorize_effect)
    except (OSError, ValueError, relay.RelayError):
        raise AnswerError("collection_unavailable", reason="transport_unavailable") from None
    finally:
        if child is not None and not child.close() and sys.exc_info()[0] is None:
            raise AnswerError("collection_unavailable", reason="transport_unavailable") from None
