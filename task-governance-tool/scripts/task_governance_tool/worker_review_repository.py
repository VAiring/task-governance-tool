"""One-shot worker reviewer launches for an already published preparation.

Only the issuing basis, digests, opaque dispatch IDs and host identities are
durable. The caller obtains exact request bytes from the preparation owner and
compares their digest before sending. An intent without an acknowledged ID is
a consumed effect, including after restart.
"""

from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from . import review_answer_values as answers
from . import review_continuation as continuation
from .delegated_verification_repository import PREPARATION_REFUSALS, _staged_file
from .no_replace import rename_no_replace
from .review_wait_runtime.request_repository import ParentDispatchRepository
from .review_wait_runtime.review_wait_repository import RepositoryError, ReviewWaitRepository, _missing
from .session_identity import is_session_id
from .state_paths import StatePathError, unlink_validated_file


_SCHEMA = {
    "basis": "CREATE TABLE basis (singleton INTEGER PRIMARY KEY CHECK(singleton=1), preparation TEXT NOT NULL, attempt TEXT NOT NULL, parent TEXT NOT NULL, parent_turn TEXT NOT NULL, execution_digest TEXT NOT NULL, packet_digest TEXT NOT NULL)",
    "slots": "CREATE TABLE slots (slot INTEGER PRIMARY KEY CHECK(slot BETWEEN 1 AND 8), dispatch TEXT NOT NULL UNIQUE, basis_digest TEXT NOT NULL, request_digest TEXT NOT NULL)",
    "events": "CREATE TABLE events (seq INTEGER PRIMARY KEY CHECK(seq BETWEEN 1 AND 32), slot INTEGER NOT NULL REFERENCES slots(slot), event TEXT NOT NULL, value TEXT)",
}


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class LaunchBasis:
    preparation_id: str
    attempt_id: str
    parent_id: str
    parent_turn: str
    execution_digest: str
    packet_digest: str

    def __post_init__(self):
        if (not continuation.identifier(self.preparation_id, "tg_review_preparation_")
                or not continuation.identifier(self.attempt_id, "tg_verification_runner_attempt_")
                or not is_session_id(self.parent_id) or not is_session_id(self.parent_turn)
                or not _digest(self.execution_digest) or not _digest(self.packet_digest)):
            raise RepositoryError("invalid_snapshot")


@dataclass(frozen=True)
class LaunchSlot:
    slot: int
    dispatch_id: str
    basis_digest: str
    request_digest: str
    phase: str = "issued"
    reviewer_id: str | None = None
    turn_id: str | None = None
    refusal: str | None = None

    def transition(self, event, value):
        if self.phase == "issued" and event == "reserve_thread" and value is None:
            return replace(self, phase="thread_pending")
        if self.phase == "thread_pending" and event == "thread_started" and is_session_id(value):
            return replace(self, phase="thread_started", reviewer_id=value)
        if self.phase == "thread_started" and event == "reserve_turn" and value is None:
            return replace(self, phase="turn_pending")
        if self.phase == "turn_pending" and event == "turn_started" and is_session_id(value):
            return replace(self, phase="bound", turn_id=value)
        if (self.phase in {"thread_pending", "turn_pending"} and event == "dispatch_refused"
                and value in PREPARATION_REFUSALS | {"binding_mismatch", "collection_unavailable"}):
            return replace(self, phase="refused", refusal=value)
        raise RepositoryError("state_transition_invalid")


@dataclass(frozen=True)
class LaunchJournal:
    basis: LaunchBasis
    slots: tuple[LaunchSlot, ...]

    def same_issuance(self, other):
        return (self.basis == other.basis and
                tuple((s.slot, s.dispatch_id, s.basis_digest, s.request_digest) for s in self.slots)
                == tuple((s.slot, s.dispatch_id, s.basis_digest, s.request_digest) for s in other.slots))

    def advance(self, slot, event, value):
        if type(slot) is not int or not 1 <= slot <= len(self.slots):
            raise RepositoryError("binding_mismatch")
        current = self.slots[slot - 1]
        updated = current.transition(event, value)
        if value is not None and (value in (self.basis.parent_id, self.basis.parent_turn)
                or any(value in (other.reviewer_id, other.turn_id) for other in self.slots)):
            raise RepositoryError("binding_mismatch")
        return replace(self, slots=self.slots[:slot - 1] + (updated,) + self.slots[slot:])


def _issuance(progress, prep, digests):
    offer = progress.offer
    expected = offer.handoff_basis()
    expected["parent_session_id"] = expected.pop("parent_thread_id")
    if (progress.preparation_id != prep.preparation_id
            or offer.worker_review is None or prep.worker_attempt_id != offer.attempt_id
            or prep.route != "integrated" or any(prep.basis.get(k) != v for k, v in expected.items())
            or len(prep.result_paths) != offer.reviewers
            or type(digests) not in (list, tuple) or len(digests) != len(prep.result_paths)
            or not all(_digest(digest) for digest in digests)):
        raise RepositoryError("binding_mismatch")
    basis = LaunchBasis(prep.preparation_id, offer.attempt_id, offer.parent_id, progress.parent_turn,
                        "sha256:" + continuation.basis_digest(prep.basis), "sha256:" + prep.packet_digest)
    if prep.collection_bases:
        if tuple(row["request_digest"] for row in prep.collection_bases) != tuple(digests):
            raise RepositoryError("binding_mismatch")
        issued = tuple((answers.basis_digest(row), row["request_digest"]) for row in prep.collection_bases)
    else:
        issued = tuple((basis.execution_digest, digest) for digest in digests)
    return basis, issued


class WorkerReviewRepository(ReviewWaitRepository):
    _connection_timeout = 1

    @staticmethod
    def _load(con):
        objects = con.execute("SELECT name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        if objects != sorted(_SCHEMA.items()) or con.execute("PRAGMA user_version").fetchone() != (1,):
            raise RepositoryError("state_unreadable")
        try:
            (row,) = con.execute("SELECT * FROM basis").fetchall()
            if row[0] != 1:
                raise ValueError
            basis = LaunchBasis(*row[1:])
            slots = tuple(LaunchSlot(*row) for row in con.execute("SELECT * FROM slots ORDER BY slot"))
            if not 1 <= len(slots) <= 8 or any(
                slot.slot != i or type(slot.dispatch_id) is not str
                or not re.fullmatch(r"tg_review_launch_[0-9a-f]{32}", slot.dispatch_id)
                or not _digest(slot.basis_digest) or not _digest(slot.request_digest)
                for i, slot in enumerate(slots, 1)
            ):
                raise ValueError
            state = LaunchJournal(basis, slots)
            for i, (seq, slot, event, value) in enumerate(con.execute("SELECT * FROM events ORDER BY seq"), 1):
                if seq != i:
                    raise ValueError
                state = state.advance(slot, event, value)
            return state
        except (TypeError, ValueError, RepositoryError):
            raise RepositoryError("state_unreadable") from None

    def initialize(self, progress, preparation, request_digests):
        """Bind exact issued slots before any host operation. Reopen never resets one."""
        if progress.phase != "ready":
            raise RepositoryError("binding_mismatch")
        basis, issued = _issuance(progress, preparation, request_digests)
        with ParentDispatchRepository(self.path).serial():
            if _missing(self.path):
                self._create(basis, issued)
            return self._read_issued(basis, issued)

    def read_issued(self, progress, preparation):
        """Check the retained launch inventory against this original worker preparation."""
        digests = tuple(row["request_digest"] for row in preparation.collection_bases)
        basis, issued = _issuance(progress, preparation, digests)
        return self._read_issued(basis, issued)

    def _read_issued(self, basis, issued):
        state = self.read_observation()
        if state.basis != basis or tuple((s.basis_digest, s.request_digest) for s in state.slots) != issued:
            raise RepositoryError("binding_mismatch")
        return state

    def check_binding(self, preparation, number, binding):
        """Prove one initial assignment from a published owner and its settled launch."""
        journal = self.read_observation()
        basis = journal.basis
        if (basis.preparation_id != preparation.preparation_id or basis.attempt_id != preparation.worker_attempt_id
                or basis.parent_id != preparation.basis["parent_session_id"]
                or basis.execution_digest != "sha256:" + continuation.basis_digest(preparation.basis)
                or basis.packet_digest != "sha256:" + preparation.packet_digest
                or len(journal.slots) != len(preparation.collection_bases) or not 1 <= number <= len(journal.slots)):
            raise RepositoryError("binding_mismatch")
        slot = journal.slots[number - 1]
        issued = preparation.collection_bases[number - 1]
        if (slot.phase != "bound" or slot.basis_digest != answers.basis_digest(issued)
                or slot.request_digest != issued["request_digest"] or binding["basis_digest"] != slot.basis_digest
                or binding["slot"] != slot.slot or binding["parent_session_id"] != basis.parent_id
                or binding["reviewer_key"] != slot.reviewer_id or binding["reviewer_session_id"] != slot.reviewer_id
                or binding["tracking"]["dispatch_id"] != slot.dispatch_id
                or binding["tracking"]["boundary_turn_id"] != slot.turn_id):
            raise RepositoryError("binding_mismatch")

    def _create(self, basis, issued):
        if any(not _missing(Path(str(self.path) + suffix)) for suffix in ("-journal", "-wal", "-shm")):
            raise RepositoryError("state_unreadable")
        root = self.path.parent
        with tempfile.NamedTemporaryFile(dir=root, prefix=".review-launch-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            original = os.fstat(stream.fileno())
        try:
            staged = WorkerReviewRepository(temporary)
            staged.lock_path = self.lock_path
            with staged._connection(write=True) as con:
                for ddl in _SCHEMA.values():
                    con.execute(ddl)
                con.execute("PRAGMA user_version=1")
                con.execute("INSERT INTO basis VALUES (1,?,?,?,?,?,?)", (
                    basis.preparation_id, basis.attempt_id, basis.parent_id, basis.parent_turn,
                    basis.execution_digest, basis.packet_digest))
                con.executemany("INSERT INTO slots VALUES (?,?,?,?)", (
                    (i, "tg_review_launch_" + uuid4().hex, basis_digest, request_digest)
                    for i, (basis_digest, request_digest) in enumerate(issued, 1)))
                self._load(con)
            rename_no_replace(_staged_file(temporary, original), self.path, root=root)
        except StatePathError:
            raise RepositoryError("state_unreadable") from None
        finally:
            if not _missing(temporary):
                unlink_validated_file(_staged_file(temporary, original), root=root)

    def advance(self, before, slot, event, value=None):
        """Only a successful durable reservation grants its caller one host invocation."""
        with self.writer() as lease:
            lease._check()
            with self._connection(write=True, classify_busy=True) as con:
                current = self._load(con)
                if current != before:
                    raise RepositoryError("binding_mismatch")
                after = current.advance(slot, event, value)
                con.execute("INSERT INTO events(slot,event,value) VALUES (?,?,?)", (slot, event, value))
            lease._check()
            return after
