"""One authenticated, interrupted registration per command. Observations never grant authority."""

from contextvars import Context, ContextVar
from contextlib import contextmanager
from hashlib import sha256
import json
import re
import threading
import time

from .state_paths import (create_exclusive_durable_file, path_lexically_exists,
                          read_physical_file_bounded, StatePathError)
from .review_handoff_scope import ReviewHandoffIgnoreRequired, ReviewHandoffScopeError, error_code, resolve
from .review_handoff_transport import HandoffError, require_ignored


_active = ContextVar("review_resume", default=None)
_authority = ContextVar("resume_write_authority", default=None)
_registration = ContextVar("resume_registration", default=None)
_STAGES = frozenset({"admission", "authority", "parent_command", "reviewer", "originals",
                     "task", "registration", "report", "result"})
_WORKER_REASONS = frozenset({
    "database_busy", "observation_busy", "shell_call_unconfirmed", "caller_mismatch", "invalid_host_response",
    "finalization_unavailable", "finalization_reviewer_mismatch", "finalization_reviewer_failed",
    "finalization_reviewer_unavailable", "finalization_reviewer_unknown", "writer_busy",
    "finalization_findings_require_judgment", "finalization_registration_unknown",
    "finalization_registration_incomplete", "reconciliation_required", "handoff_file_changed",
    "collection_unavailable", "binding_mismatch", "registration_unknown",
    "finalization_originals_unavailable", "review_target_mismatch", "review_continuation_conflict",
    "task_ownership_changed", "review_required", "review_unable", "service_closed",
    "verification_entry_hook_unavailable", "verification_entry_tool_not_allowed",
    "target_unavailable", "host_unavailable", "host_timeout", "host_call_failed", "unknown",
})
_REASONS = _WORKER_REASONS | {"resume_busy", "resume_claim_unconfirmed", "resume_start_unconfirmed"}
_LIMIT = 512


def _terminal_outcome(stage, reason):
    if type(stage) is not str or stage not in _STAGES:
        return False
    if stage == "result":
        return reason is None
    return type(reason) is str and reason in _WORKER_REASONS


def _fixed(code):
    return code if type(code) is str and code in _REASONS else "unknown"


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _binding(finalizer, attempt, basis):
    identity = [finalizer.caller.require(), finalizer.task_id, finalizer.generation, attempt, basis]
    return sha256(_encode(identity)).hexdigest()


def _path(finalizer, attempt, terminal):
    return finalizer.resolution.paths.verification_resume_observation(attempt, terminal=terminal)


def _renew(finalizer):
    current = resolve(finalizer.repo, writing=True)
    admitted = finalizer.resolution
    if current.paths != admitted.paths or current.stored_project != admitted.stored_project:
        raise ReviewHandoffScopeError()


@contextmanager
def explicit_writes(finalizer, observe_policy):
    from .review_wait_runtime.review_wait_repository import classify_resume_reads
    token = _authority.set((finalizer, observe_policy))
    try:
        with classify_resume_reads():
            yield
    finally:
        _authority.reset(token)


def renew_state(finalizer):
    authority = _authority.get()
    if authority is not None:
        if authority[0] is not finalizer:
            raise ReviewHandoffScopeError()
        _renew(finalizer)


def observe_permission():
    authority = _authority.get()
    return authority[1]() if authority is not None else lambda: None


@contextmanager
def registration_permission(confirm):
    confirm()
    token = _registration.set(confirm)
    try:
        yield
    finally:
        _registration.reset(token)


def confirm_registration():
    confirm = _registration.get()
    if confirm is not None:
        confirm()


def require_unused_attempt(paths, attempt):
    """Neither half of a historical observation can be reused for another launch."""
    try:
        for terminal in (False, True):
            if path_lexically_exists(paths.verification_resume_observation(attempt, terminal=terminal)):
                raise HandoffError("resume_claim_unconfirmed")
    except (OSError, StatePathError) as error:
        raise HandoffError("resume_claim_unconfirmed") from error


def _save(finalizer, attempt, terminal, value, *, claim=None):
    _renew(finalizer)
    path = _path(finalizer, attempt, terminal)
    # Git can classify a directory and its contents differently under negation.
    require_ignored(finalizer.repo, path.relative_to(finalizer.repo).as_posix(), require_observed_git=True)
    paths = finalizer.resolution.paths
    if terminal:
        if not _terminal_outcome(value["stage"], value["reason"]):
            raise HandoffError("invalid_entry_offer")
        # A late return belongs only to the physical claim created by this worker.
        _, current = read_physical_file_bounded(_path(finalizer, attempt, False),
            root=paths.fixed_root, max_bytes=_LIMIT)
        if current != claim:
            raise HandoffError("resume_claim_unconfirmed")
    else:
        require_unused_attempt(paths, attempt)
    return create_exclusive_durable_file(path, _encode(value), root=paths.fixed_root, max_bytes=_LIMIT)


def unknown_attempt(attempt):
    if type(attempt) is not str or not re.fullmatch("[0-9a-f]{64}", attempt):
        return None
    return {"ok": False, "status": "unavailable",
            "resume_observation": {"resume_id": attempt, "outcome": "unknown"},
            "next_action": "Keep pending work active. Check this resume ID later. Do not replay unknown effects."}


def inspect_return(repo, task_id, caller, generation, attempt):
    """Defer current-generation discovery and journal access until a worker returned."""
    from .review_finalization import Finalizer

    admitted = resolve(repo, writing=True)

    def current():
        finalizer = Finalizer(repo, task_id, caller, generation=generation)
        if (finalizer.resolution.paths != admitted.paths
                or finalizer.resolution.stored_project != admitted.stored_project):
            raise ReviewHandoffScopeError()
        return finalizer

    return _inspect(admitted.paths, attempt, current)


def inspect_attempt(finalizer, attempt):
    return _inspect(finalizer.resolution.paths if finalizer.journal is not None else None,
                    attempt, lambda: finalizer)


def _inspect(paths, attempt, current):
    """Keep a bounded historical observation separate from fresh native evidence."""
    from .review_finalization import resume_basis_digest
    from .review_handoff_transport import fail

    unknown = unknown_attempt(attempt)
    if unknown is None:
        fail("invalid_entry_offer")
    observation = unknown["resume_observation"]

    def load(terminal):
        return read_physical_file_bounded(paths.verification_resume_observation(attempt, terminal=terminal),
            root=paths.fixed_root, max_bytes=_LIMIT)[0]

    # The native report takes the same finalization lease as the writer.
    # Wait for this worker's return before entering that report path.
    if paths is None:
        return unknown
    try:
        raw = load(True)
        row = json.loads(raw)
        if (type(row) is not dict or set(row) != {"binding", "stage", "reason", "elapsed_ms"}
                or type(row["binding"]) is not str or not re.fullmatch("[0-9a-f]{64}", row["binding"])
                or not _terminal_outcome(row["stage"], row["reason"])
                or type(row["elapsed_ms"]) is not int or not 0 <= row["elapsed_ms"] < 2**63
                or raw != _encode(row) or load(False) != _encode({"binding": row["binding"]})):
            return unknown
        finalizer = current()
        if finalizer.journal is None:
            return unknown
        basis = resume_basis_digest(finalizer.journal.read_observation())
        binding = _binding(finalizer, attempt, basis)
    except Exception:
        return unknown
    if row["binding"] != binding:
        return unknown
    observation.update(outcome="returned", stage=row["stage"], reason=row["reason"], elapsed_ms=row["elapsed_ms"])
    report = finalizer.execute(check=True, expected_resume_basis=basis)
    mark_missing_maintenance(report, finalizer)
    return {**report, "resume_observation": observation}


def mark_missing_maintenance(report, finalizer):
    """Maintenance observations belong to the executing process only."""
    marker = "prior_maintenance_warnings"
    stages = report["stages"]
    maintenance = (("registration", "review.result.add"), ("completion", "task.complete"))
    if marker not in report.get("unavailable", ()) and any(
            stages.get(stage, "not_started") != "not_started" and command not in finalizer.core.observed_maintenance
            for stage, command in maintenance):
        report["unavailable"] = [*report.get("unavailable", ()), marker]


class _Trace:
    def __init__(self, task, generation, attempt):
        self.identity = {"task_id": task, "target_generation": generation, "resume_id": attempt}
        self.start = time.monotonic_ns()
        self.stage = "admission"
        self.failure = None
        self.contention = None
        self.original_failure = None
        self.entered = set()

    def elapsed(self):
        return min(max(0, time.monotonic_ns() - self.start) // 1_000_000, 2**63-1)

    def log(self, outcome, *, urgent=False):
        try:
            from . import debug_log
            logger = debug_log._current.get()
            if logger is None or not logger.usable(active=True):
                return
            if (not re.fullmatch(r"tg_task_[0-9a-f]{16}", self.identity["task_id"])
                    or not re.fullmatch(r"[0-9a-f]{64}", self.identity["resume_id"])
                    or type(self.identity["target_generation"]) is not int
                    or not 0 < self.identity["target_generation"] < 2**63):
                return
            if logger.wait_identity is None:
                logger.bind_wait(self.identity.copy())
            logger.emit("review.resume", {**self.identity, "stage": self.stage, "outcome": outcome,
                "reason": self.failure, "elapsed_ms": self.elapsed()},
                failed=self.failure is not None or outcome == "observation_unavailable",
                important=True)
            if urgent:
                logger.checkpoint(urgent=True)
        except BaseException:
            pass


@contextmanager
def observe_intake(offer, attempt):
    from .review_wait_runtime.review_wait_repository import classify_resume_reads

    trace = _Trace(offer["task_id"], offer["target_generation"], attempt)
    token = _active.set(trace)
    try:
        trace.log("requested")
        with classify_resume_reads(intake=True):
            yield
    except Exception as error:
        # A failed projection cannot supply a report. Use the same retained
        # public stop as the worker without masking an ignore refusal.
        if trace.contention is not None and not isinstance(error, ReviewHandoffIgnoreRequired):
            raise HandoffError(trace.contention) from error
        failed(error_code(error))
        raise
    finally:
        _active.reset(token)


def stage(name):
    trace = _active.get()
    if trace is not None and trace.failure is None and name in _STAGES:
        trace.stage = name
        if name not in trace.entered:
            trace.entered.add(name)
            trace.log("entered")


@contextmanager
def checking_originals():
    """Restore the caller's stage only after the material checks succeed."""
    trace = _active.get()
    previous = trace.stage if trace is not None else None
    stage("originals")
    yield
    if previous is not None:
        stage(previous)


def observe_originals(reports):
    """Remember a partial read until it stops recovery or is superseded by proof."""
    trace = _active.get()
    if trace is not None and trace.failure is None:
        trace.original_failure = next((item["code"] for item in reports or ()
            if item["status"] == "unavailable" and _fixed(item.get("code")) != "unknown"), None)


def failed(code, *, fallback="unknown"):
    trace = _active.get()
    if trace is not None and trace.contention is None and _fixed(code) in ("database_busy", "observation_busy"):
        # The public stop survives both diagnostic ordering and later report failures.
        trace.contention = code
    if trace is not None and trace.failure is None:
        if trace.original_failure is not None:
            trace.stage = "originals"
            code = trace.original_failure
        trace.failure = _fixed(code)
        if trace.failure == "unknown":
            trace.failure = _fixed(fallback)
        # Keep the first failure even when recording it also fails.
        trace.log("stopped", urgent=True)


class ResumeWorker:
    """At most one active recovery per service. The native driver still excludes other processes."""
    def __init__(self):
        self.lock = threading.Lock()
        self.starting = False
        self.stopping = threading.Event()
        self.thread = None
        self.closed = False

    def start(self, session, finalizer, attempt, basis, execute):
        binding = _binding(finalizer, attempt, basis)

        def run():
            trace = _Trace(finalizer.task_id, finalizer.generation, attempt)
            with session._worker_scope():
                from .debug_log import allow_output
                allow_output()
                _active.set(trace)
                trace.log("started", urgent=True)
                try:
                    report = execute()
                    if not report.get("ok"):
                        failed(report.get("blocking_code"))
                    else:
                        stage("result")
                except Exception as exc:
                    failed(error_code(exc))
                    if isinstance(exc, ReviewHandoffIgnoreRequired):
                        trace.log("observation_unavailable")
                        trace.log("returned")
                        return
                try:
                    _save(finalizer, attempt, True, {"binding": binding, "stage": trace.stage,
                          "reason": trace.contention or trace.failure, "elapsed_ms": trace.elapsed()}, claim=claim)
                except Exception:
                    trace.log("observation_unavailable")
                trace.log("returned")

        with self.lock:
            if self.stopping.is_set() or session.closed:
                return "service_closed"
            if self.starting or self.thread is not None and self.thread.is_alive():
                return "resume_busy"
            self.starting = True
        try:
            try:
                claim = _save(finalizer, attempt, False, {"binding": binding})
            except ReviewHandoffScopeError as error:
                # Resolution precedes any attempt to create the claim.
                return "database_busy" if error.code == "database_busy" else "resume_claim_unconfirmed"
            except (OSError, StatePathError, HandoffError, ValueError):
                return "resume_claim_unconfirmed"
            thread = threading.Thread(target=Context().run, args=(run,), daemon=True)
            with self.lock:
                if self.stopping.is_set() or session.closed:
                    return "service_closed"
                try:
                    thread.start()
                except RuntimeError:
                    return "resume_start_unconfirmed"
                self.thread = thread
            intake = _active.get()
            if intake is not None:
                intake.log("accepted")
            return "resume_accepted"
        finally:
            with self.lock:
                self.starting = False

    def close(self):
        deadline = time.monotonic() + 1
        self.stopping.set()
        if not self.lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return False
        try:
            self.closed = True
            thread = self.thread
            starting = self.starting
        finally:
            self.lock.release()
        if thread is None:
            return not starting
        if thread is not threading.current_thread():
            thread.join(timeout=max(0, deadline - time.monotonic()))
        return not starting and not thread.is_alive()
