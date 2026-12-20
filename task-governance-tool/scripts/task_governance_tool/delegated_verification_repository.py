"""An immutable integrated verification offer and a short, one-way effect journal."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import UUID, uuid5

from .no_replace import rename_no_replace
from .review_answer import AnswerError
from .review_continuation import identifier
from .review_handoff_transport import HandoffError, relative_path
from .review_wait_runtime.request_repository import ParentDispatchRepository
from .review_wait_runtime.review_wait_repository import MAX_DATABASE_BYTES, ReviewWaitRepository, RepositoryError, _missing
from .state_paths import StatePathError, hash_physical_file, unlink_validated_file
from .task_values import TaskValidationError, validate_text
from .session_identity import is_session_id
from .verification_runner_service import DelegatedRunnerBasis


_SCHEMA = {
    "offer": "CREATE TABLE offer (singleton INTEGER PRIMARY KEY CHECK(singleton=1), payload TEXT NOT NULL CHECK(length(payload)<=8192))",
    "events": "CREATE TABLE events (sequence INTEGER PRIMARY KEY CHECK(sequence BETWEEN 1 AND 8), kind TEXT NOT NULL, value TEXT NOT NULL CHECK(length(value)<=128))",
}
_WORKER_SCHEMA = {**_SCHEMA, "events": _SCHEMA["events"].replace("BETWEEN 1 AND 8", "BETWEEN 1 AND 9")}
FAILURE_REASONS = {"verification_failed", "target_changed", "target_unavailable", "verification_unknown", "runner_unavailable",
                   "handoff_unavailable", "handoff_ignore_required", "preparation_stale", "runtime_unavailable",
                   "process_setup_failed", "git_reconciliation_required"}

# One bounded result per issued slot; the original diagnostics remain in collection storage.
PREPARATION_REFUSALS = FAILURE_REASONS | {"reconciliation_required"}
# Short spellings keep the immutable 1..8-slot event within its original 128-byte bound.
_RESULT_TOKENS = {"capacity_exceeded": "capacity", "collection_unavailable": "collection",
                  "collection_pending": "pending",
                  "registration_unknown": "registration", "privacy_rejected": "privacy",
                  "reconciliation_required": "reconcile", "git_reconciliation_required": "git",
                  "preparation_stale": "stale_packet", "process_setup_failed": "setup",
                  "runtime_unavailable": "runtime", "runner_unavailable": "runner",
                  "verification_failed": "verify_fail", "verification_unknown": "verify_unknown",
                  "target_unavailable": "target_read", "handoff_unavailable": "handoff",
                  "handoff_ignore_required": "ignore",
                  "review_changes_requested": "changes", "binding_mismatch": "mismatch"}
_TOKEN_RESULTS = {short: code for code, short in _RESULT_TOKENS.items()}
PENDING_REVIEW_RESULTS = frozenset({"collection_pending", "in_progress"})
REVIEW_RESULTS = {"ok", "format_invalid", "privacy_unknown", "unavailable", "binding_error", "launch_unknown",
                  "save_unknown", "review_unable", "in_progress"} | _RESULT_TOKENS.keys() | PREPARATION_REFUSALS

_RECEIPT_PREFIX = "tg_review_receipt_"
_DISPATCH_FORMAT = "v1:"


def notification_dispatch_value(turn, repair_receipt_ids):
    """Fit the fence and up to eight exact Receipt IDs in one existing event."""
    if (not is_session_id(turn) or type(repair_receipt_ids) is not tuple
            or len(repair_receipt_ids) > 8
            or any(not identifier(item, _RECEIPT_PREFIX) for item in repair_receipt_ids)
            or len(set(repair_receipt_ids)) != len(repair_receipt_ids)):
        raise RepositoryError("state_transition_invalid")
    payload = UUID(turn).bytes + bytes.fromhex("".join(item.removeprefix(_RECEIPT_PREFIX)
                                                       for item in repair_receipt_ids))
    return _DISPATCH_FORMAT + urlsafe_b64encode(payload).decode("ascii")


def _notification_dispatch(value):
    if is_session_id(value):
        return value, None  # Original journals did not carry a proof decision.
    if value.startswith(_DISPATCH_FORMAT):
        try:
            payload = urlsafe_b64decode(value.removeprefix(_DISPATCH_FORMAT))
            if 16 <= len(payload) <= 80 and (len(payload) - 16) % 8 == 0:
                turn = str(UUID(bytes=payload[:16]))
                ids = tuple(_RECEIPT_PREFIX + payload[offset:offset + 8].hex()
                            for offset in range(16, len(payload), 8))
                if notification_dispatch_value(turn, ids) == value:
                    return turn, ids
        except (ValueError, Base64Error):
            pass
    raise RepositoryError("state_transition_invalid")


@dataclass(frozen=True)
class WorkerReviewGrant:
    model: str | None = None
    effort: str | None = None

    def __post_init__(self):
        from .review_answer_values import validate_assignment
        validate_assignment(self.assignment())

    def assignment(self):
        return dict(kind="independent", review_profiles=[], review_lenses=[], requested_model=self.model,
                    requested_effort=self.effort, requested_skill=None, context_relation=None)


@dataclass(frozen=True)
class Offer:
    basis: DelegatedRunnerBasis
    parent_id: str
    project_path_hash: str
    project_binding_generation: int
    directory: str
    reviewers: int
    branch: str
    attempt_id: str
    notification_id: str
    worker_review: WorkerReviewGrant | None = None
    auto_finalize: bool = False
    commit_message: str | None = None
    rereview_of_generation: int | None = None

    def __post_init__(self):
        b = self.basis
        if self.rereview_of_generation is not None and (
            not self.auto_finalize or type(self.rereview_of_generation) is not int
            or self.rereview_of_generation < 1 or self.rereview_of_generation + 1 != b.target_generation
        ):
            raise RepositoryError("invalid_snapshot")
        from .review_finalization_basis import valid_commit_message
        if self.commit_message is not None and not valid_commit_message(self.commit_message):
            raise RepositoryError("invalid_snapshot")
        if (type(self.auto_finalize) is not bool or (self.auto_finalize and self.worker_review is None)
                or self.worker_review is not None and type(self.worker_review) is not WorkerReviewGrant
                or type(b) is not DelegatedRunnerBasis or not is_session_id(self.parent_id)
                or not is_session_id(self.notification_id)
                or not re.fullmatch(r"tg_verification_runner_attempt_[0-9a-f]{16}", self.attempt_id)
                or not re.fullmatch(r"tg_task_[0-9a-f]{16}", b.task_id)
                or not re.fullmatch(r"tg_execution_[0-9a-f]{16}", b.execution_id)
                or not re.fullmatch(r"[0-9a-f]{64}", self.project_path_hash)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", b.target_value)
                or not all(re.fullmatch(r"sha256:[0-9a-f]{64}", digest) for digest in
                           (b.plan_digest, b.plan_raw_digest, b.runner_implementation_digest, b.runner_policy_digest))
                or (b.plan_publication_source_digest is not None
                    and (not self.auto_finalize or not isinstance(b.plan_publication_source_digest, str)
                         or not re.fullmatch(r"sha256:[0-9a-f]{64}", b.plan_publication_source_digest)
                         or b.plan_publication_source_digest == b.plan_raw_digest))
                or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", b.target_base_revision)
                or not all(type(n) is int and 1 <= n < 2**63 for n in (
                    b.execution_generation, b.target_generation, self.project_binding_generation))
                or type(b.contract_revision) is not int or not 0 <= b.contract_revision < 2**63
                or type(self.reviewers) is not int or not 1 <= self.reviewers <= 8
                or not self.branch.startswith("refs/heads/") or len(self.branch) > 1024
                or any(ord(c) < 32 for c in self.branch)):
            raise ValueError("invalid_verification_offer")
        validate_text("project_id", b.project_id, required=True, limit=500)
        relative_path(Path("structural-root"), self.directory + "/packet.json")
        if self.commit_message is not None and len(_encode(self)) > 8192:
            raise HandoffError("handoff_invalid_input")

    def handoff_basis(self):
        b = self.basis
        return {"project_id": b.project_id, "task_id": b.task_id, "parent_thread_id": self.parent_id,
                "project_path_hash": self.project_path_hash, "project_binding_generation": self.project_binding_generation,
                "execution_id": b.execution_id, "ownership_generation": b.execution_generation,
                "contract_revision": b.contract_revision, "target_kind": "git_snapshot", "target_generation": b.target_generation,
                "target_value": b.target_value, "target_base_revision": b.target_base_revision}

    def has_same_authority(self, other):
        own_basis, other_basis = self.handoff_basis(), other.handoff_basis()
        return all(own_basis[key] == other_basis[key] for key in (
            "project_id", "task_id", "execution_id", "ownership_generation", "parent_thread_id",
            "project_path_hash", "project_binding_generation"))


@dataclass(frozen=True)
class Progress:
    offer: Offer
    phase: str = "offered"
    parent_turn: str | None = None
    binding: str | None = None
    preparation_id: str | None = None
    reason: str | None = None
    fence: str | None = None
    transport: str | None = None
    receipt: str | None = None
    review_results: tuple[str, ...] = ()
    settled_results: tuple[str, ...] = ()
    finalization_outcome: str | None = None
    failed_during_publication: bool = False
    notice_repair_receipt_ids: tuple[str, ...] | None = None

    def review_issues(self, *, as_notified=False):
        results = self.review_results if as_notified else self.settled_results or self.review_results
        return [{"slot": number, "reason": code} for number, code in enumerate(results, 1) if code != "ok"]

    def has_running_reviews(self):
        return not self.settled_results and not PENDING_REVIEW_RESULTS.isdisjoint(self.review_results)

    def can_publish_preparation(self):
        return self.phase in {"claiming", "accepted", "publishing"}

    def can_launch_reviews(self):
        return self.phase == "ready" and self.offer.worker_review is not None

    @property
    def status(self):
        # Settled originals are usable even while the earlier notice awaits a receipt.
        if self.settled_results == ("ok",) * self.offer.reviewers:
            return "answers_ready"
        return self.phase

    def needs_notification_reconciliation(self):
        return self.phase in {"failed", "report_ready", "dispatching", "sent"} and self.transport != "rejected"

    @property
    def auto_finalizing(self):
        # Settled originals after a collection attention notice belong to manual recovery.
        return self.offer.auto_finalize and (self.phase == "answers_ready" or self.finalization_outcome is not None)

    def has_prepared_reply(self):
        if self.auto_finalizing:
            return False
        return self.status == "answers_ready" or self.phase == "ready" and self.offer.worker_review is None

    def can_recover_unissued_handoff(self):
        recoverable = (self.reason == "handoff_unavailable" or
                       self.reason == "git_reconciliation_required" and self.failed_during_publication)
        return (recoverable and self.binding is not None and self.preparation_id is None
                and self.phase in {"failed", "dispatching", "sent", "received"})

    def can_recover_automatic_review(self):
        return self.offer.auto_finalize and self.can_recover_unissued_handoff()

    @staticmethod
    def encode_results(outcomes):
        if not outcomes or any(code not in REVIEW_RESULTS for code in outcomes):
            raise RepositoryError("state_transition_invalid")
        return ",".join(_RESULT_TOKENS.get(code, code) for code in outcomes)

    def advance(self, event, value):
        if type(value) is not str or len(value) > 128:
            raise RepositoryError("state_transition_invalid")
        if self.phase == "offered" and event == "claim" and is_session_id(value):
            return replace(self, phase="claiming", parent_turn=value)
        if self.phase == "claiming" and event == "accepted" and re.fullmatch(r"sha256:[0-9a-f]{64}", value):
            return replace(self, phase="accepted", binding=value)
        if self.phase == "accepted" and event == "publish" and value == self.binding:
            return replace(self, phase="publishing")
        if self.phase == "publishing" and event == "ready" and re.fullmatch(r"tg_review_preparation_[0-9a-f]{16}", value):
            return replace(self, phase="ready", preparation_id=value)
        if self.can_launch_reviews() and event == "review_results":
            results = tuple(_TOKEN_RESULTS.get(token, token) for token in value.split(","))
            if len(results) == self.offer.reviewers and set(results) <= REVIEW_RESULTS:
                if "in_progress" in results and {"launch_unknown", "collection_pending"}.isdisjoint(results):
                    raise RepositoryError("state_transition_invalid")
                if all(code == "ok" for code in results):
                    return replace(self, phase="answers_ready", review_results=results)
                return replace(self, phase="failed", reason="review_answer_attention", review_results=results)
        if self.has_running_reviews() and event == "review_settled":
            results = tuple(_TOKEN_RESULTS.get(token, token) for token in value.split(","))
            if (len(results) == len(self.review_results) and set(results) <= REVIEW_RESULTS - PENDING_REVIEW_RESULTS
                    and all(old in PENDING_REVIEW_RESULTS or new == old for old, new in zip(self.review_results, results))):
                return replace(self, settled_results=results)
        if self.can_launch_reviews() and event == "review_preparation_refused" and value in PREPARATION_REFUSALS:
            return replace(self, phase="failed", reason=value)
        if self.can_publish_preparation() and event == "failed" and value in FAILURE_REASONS:
            return replace(self, phase="failed", reason=value, failed_during_publication=self.phase == "publishing")
        # Only the original, uninterrupted all-answer result can hand the finish
        # to the worker. An earlier attention notice already used its send right.
        if (self.phase == "answers_ready" and self.offer.auto_finalize and event == "finalization_result"
                and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value, re.ASCII)):
            return replace(self, phase="report_ready", finalization_outcome=value)
        if self.phase in {"failed", "report_ready"} and event == "dispatch":
            fence, repair_receipts = _notification_dispatch(value)
            if repair_receipts and (self.phase != "report_ready" or len(repair_receipts) != self.offer.reviewers):
                raise RepositoryError("state_transition_invalid")
            return replace(self, phase="dispatching", fence=fence, notice_repair_receipt_ids=repair_receipts)
        if self.phase == "dispatching" and event == "sent" and value in {"accepted", "rejected", "unknown"}:
            return replace(self, phase="sent", transport=value)
        if (self.phase in {"dispatching", "sent"} and self.transport != "rejected" and event == "received"
                and is_session_id(value) and value != self.fence):
            return replace(self, phase="received", receipt=value)
        raise RepositoryError("state_transition_invalid")


def _encode(offer):
    value = asdict(offer)
    if offer.basis.plan_publication_source_digest is None:
        del value["basis"]["plan_publication_source_digest"]
    if offer.commit_message is None:
        del value["commit_message"]
    if offer.rereview_of_generation is None:
        del value["rereview_of_generation"]
    if not offer.auto_finalize:
        del value["auto_finalize"]
    if offer.worker_review is None:
        del value["worker_review"]
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _staged_file(path, original):
    candidate = hash_physical_file(path, root=path.parent, max_bytes=MAX_DATABASE_BYTES)
    if (candidate.identity.device, candidate.identity.inode) != (original.st_dev, original.st_ino):
        raise RepositoryError("state_unreadable")
    return candidate


class DelegationRepository(ReviewWaitRepository):
    _connection_timeout = 1

    def __init__(self, path, *, effect_target=None):
        super().__init__(path)
        self.effect_target = effect_target

    @contextmanager
    def effect_scope(self, offer, *, mark=True):
        from .review_effect_scope import TaskEffectBusy, generation_effect, task_effect

        if self.effect_target is None:
            manager = nullcontext()
        elif mark:
            manager = generation_effect(self.effect_target, offer.basis.task_id, offer.basis.target_generation)
        else:
            manager = task_effect(self.effect_target, offer.basis.task_id)
        try:
            with manager:
                yield
        except TaskEffectBusy as exc:
            raise RepositoryError("writer_busy") from exc

    def create_offer(self, offer):
        self._create(offer, ())

    @staticmethod
    def recovered_offer(original):
        if not original.can_recover_automatic_review():
            raise RepositoryError("binding_mismatch")
        # Preserve the old failure's send and receipt evidence. A recovered
        # review has its own result correlation, with the same Runner attempt.
        return replace(original.offer, notification_id=str(uuid5(UUID(original.offer.notification_id),
                                                                  "taskgov-recovered-initial-review")))

    @classmethod
    def matches_recovered_progress(cls, original, current, preparation_id):
        return (current.offer == cls.recovered_offer(original)
                and current.binding == original.binding and current.parent_turn == original.parent_turn
                and current.preparation_id == preparation_id)

    def create_recovered_review(self, original, preparation_id):
        self._create(self.recovered_offer(original), (("claim", original.parent_turn), ("accepted", original.binding),
                     ("publish", original.binding), ("ready", preparation_id)))

    def _create(self, offer, events):
        raw = _encode(offer)
        expected = Progress(offer)
        for event, value in events:
            expected = expected.advance(event, value)
        root = self.path.parent
        try:
            # This uses the journal's own .lock and publishes its full byte before admission.
            with ParentDispatchRepository(self.path).serial():
                if not _missing(self.path):
                    raise RepositoryError("state_exists")
                if any(not _missing(Path(str(self.path) + suffix)) for suffix in ("-journal", "-wal", "-shm")):
                    raise RepositoryError("state_unreadable")
                with tempfile.NamedTemporaryFile(dir=root, prefix=".offer-", suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    original = os.fstat(stream.fileno())
                try:
                    staged = DelegationRepository(temporary)
                    staged.lock_path = self.lock_path  # The same lease protects construction and publication.
                    with staged._connection(write=True) as con:
                        schema = _WORKER_SCHEMA if offer.worker_review is not None else _SCHEMA
                        for ddl in schema.values():
                            con.execute(ddl)
                        con.execute("PRAGMA user_version = 2" if offer.worker_review is not None else "PRAGMA user_version = 1")
                        con.execute("INSERT INTO offer VALUES (1, ?)", (raw,))
                        if events:
                            con.executemany("INSERT INTO events(kind,value) VALUES (?,?)", events)
                        if self._load(con) != expected:
                            raise RepositoryError("state_unreadable")
                    rename_no_replace(_staged_file(temporary, original), self.path, root=root)
                finally:
                    if not _missing(temporary):
                        unlink_validated_file(_staged_file(temporary, original), root=root)
        except StatePathError:
            raise RepositoryError("state_unreadable") from None

    @staticmethod
    def _load(con, *, offer_only=False):
        objects = con.execute("SELECT name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        version = con.execute("PRAGMA user_version").fetchone()
        if (version, objects) not in (((1,), sorted(_SCHEMA.items())), ((2,), sorted(_WORKER_SCHEMA.items()))):
            raise RepositoryError("state_unreadable")
        try:
            (raw,), = con.execute("SELECT payload FROM offer WHERE singleton=1").fetchall()
            data = json.loads(raw)
            data["basis"] = DelegatedRunnerBasis(**data["basis"])
            if "worker_review" in data:
                data["worker_review"] = WorkerReviewGrant(**data["worker_review"])
            offer = Offer(**data)
            if _encode(offer) != raw or (offer.auto_finalize and version != (2,)):
                raise ValueError
            if offer_only:
                return offer
            progress = Progress(offer)
            for i, (seq, event, value) in enumerate(con.execute("SELECT sequence,kind,value FROM events ORDER BY sequence"), 1):
                if seq != i:
                    raise ValueError
                progress = progress.advance(event, value)
            return progress
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError, RepositoryError, HandoffError,
                TaskValidationError, AnswerError):
            raise RepositoryError("state_unreadable") from None

    def read_offer(self):
        """Observe the immutable reservation without reading historical transitions."""
        with self._connection(observation=True) as con:
            return self._load(con, offer_only=True)

    def advance(self, before, event, value):
        """A single committed transition wins the right to the corresponding effect."""
        with self.effect_scope(before.offer), self.writer():
            # Even COMMIT can wait behind a rollback-journal reader. A send
            # must release the parent lease and refresh its checks if this occurs.
            with self._connection(write=True, classify_busy=True, no_wait=(event == "dispatch")) as con:
                current = self._load(con)
                if current != before:
                    raise RepositoryError("binding_mismatch")
                after = current.advance(event, value)
                if (event == "review_results" and after.has_running_reviews()
                        and con.execute("PRAGMA user_version").fetchone() == (1,)):
                    # Older worker journals have eight event slots. Preserve their
                    # complete history before the extra observation becomes possible.
                    con.execute("ALTER TABLE events RENAME TO original_events")
                    con.execute(_WORKER_SCHEMA["events"])
                    con.execute("INSERT INTO events SELECT sequence,kind,value FROM original_events")
                    con.execute("DROP TABLE original_events")
                    con.execute("PRAGMA user_version = 2")
                con.execute("INSERT INTO events(kind,value) VALUES (?,?)", (event, value))
                return after
