"""Progress for the isolated automatic completion candidate.

The service owns admission, BEGIN IMMEDIATE, all business records and commit.
An operation becomes dispatchable only after a *new* issue and confirmed outer
commit. Reading an operation, including after a lost return, never issues it.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
import re
import secrets
import sqlite3

from .delegated_verification_repository import Offer
from .evidence_ledger import domain_digest
from .review_handoff_transport import destination_key, distinct_case_paths
from .schema_automatic_completion import ACTIVE, BUSINESS_STAGES, OPERATION_PREFIX, PENDING
from .session_identity import is_session_id
from .task_values import SQLITE_INT64_MAX


class Conflict(Exception):
    """The service must roll back its business write and reconcile the bound work."""


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    project_id: str
    task_id: str
    execution_id: str
    parent_id: str
    planned_generation: int
    directory: str
    directory_key: str
    case_path: str
    request_digest: str
    notification_id: str
    state: str = "reserved"
    stage: str = "reservation"
    revision: int = 0
    stop_reason: str | None = None

    @classmethod
    def prepare(cls, repo: Path, offer: Offer) -> Attempt:
        """Before the writer, bind all validated inputs except newly allocated IDs."""
        if type(offer) is not Offer or not offer.auto_finalize:
            raise Conflict()
        fixed = asdict(offer)
        del fixed["attempt_id"], fixed["notification_id"]
        basis = offer.basis
        return cls(offer.attempt_id, basis.project_id, basis.task_id, basis.execution_id,
                   offer.parent_id, basis.target_generation, offer.directory,
                   *destination_key(repo, offer.directory),
                   domain_digest(b"taskgov-automatic-request-v1\0", fixed), offer.notification_id)


def new_operation_id() -> str:
    """Business effects never compete with the original notification UUID."""
    return OPERATION_PREFIX + secrets.token_hex(8)


@dataclass(frozen=True)
class Operation:
    operation_id: str
    stage: str
    source_ref: str
    round_number: int = 0
    slot: int = 0

    def __post_init__(self):
        if self.stage == "notice":
            valid_id = is_session_id(self.operation_id)
        else:
            valid_id = (type(self.operation_id) is str
                        and re.fullmatch(OPERATION_PREFIX + "[0-9a-f]{16}", self.operation_id) is not None)
        if (not valid_id or not _digest(self.source_ref)
                or type(self.round_number) is not int or not 0 <= self.round_number <= SQLITE_INT64_MAX
                or type(self.slot) is not int or not 0 <= self.slot <= 8):
            raise Conflict()


@dataclass(frozen=True)
class Pending:
    project_id: str
    task_id: str
    attempt_id: str | None
    shared_origin: str | None
    operation: Operation


def _digest(value):
    return type(value) is str and re.fullmatch("sha256:[0-9a-f]{64}", value) is not None


@contextmanager
def _change(db: sqlite3.Connection):
    # A top-level SAVEPOINT would silently commit on RELEASE.
    if not db.in_transaction:
        raise Conflict()
    db.execute("SAVEPOINT automatic_progress")
    try:
        yield
        db.execute("RELEASE automatic_progress")
    except BaseException as exc:
        if db.in_transaction:
            db.execute("ROLLBACK TO automatic_progress")
            db.execute("RELEASE automatic_progress")
        if isinstance(exc, sqlite3.IntegrityError):
            raise Conflict() from exc
        raise


_COLUMNS = """attempt_id, project_id, task_id, execution_id, parent_id, planned_generation,
              directory, directory_key, case_path, request_digest, notification_id, state, stage, revision, stop_reason"""
_BY_DIRECTORY = tuple(
    f"""SELECT {_COLUMNS} FROM automatic_attempts
        WHERE project_id=? AND directory_key=? AND case_path {compare} ?
        ORDER BY case_path {order} LIMIT 1"""
    for compare, order in ((">=", "ASC"), ("<", "DESC"))
)
_BY_ACTIVE = f"SELECT {_COLUMNS} FROM automatic_attempts WHERE project_id=? AND task_id=? AND {ACTIVE}"
_BY_PENDING = f"""SELECT attempt_id, shared_origin, operation_id, stage, source_ref, round_number, slot
    FROM automatic_operations WHERE project_id=? AND task_id=? AND {PENDING}"""
_BLOCKING = f"""SELECT 1 FROM automatic_operations
    WHERE project_id=? AND task_id=? AND {PENDING} AND stage IN {BUSINESS_STAGES} LIMIT 1"""


def active(db, project_id, task_id) -> Attempt | None:
    row = db.execute(_BY_ACTIVE, (project_id, task_id)).fetchone()
    return Attempt(*row) if row else None


def pending(db, project_id, task_id) -> tuple[Pending, ...]:
    """Only unresolved work, including operations whose owner released execution."""
    return tuple(Pending(project_id, task_id, attempt, shared, Operation(*parts))
                 for attempt, shared, *parts in db.execute(_BY_PENDING, (project_id, task_id)))


def reservation(db, request: Attempt) -> Attempt | None:
    # Equal component prefixes are contiguous. A conflicting change of
    # case rule shares a prefix with at least one immediate neighbour.
    for query in _BY_DIRECTORY:
        row = db.execute(query, (request.project_id, request.directory_key, request.case_path)).fetchone()
        if row is None:
            continue
        original = Attempt(*row)
        if distinct_case_paths(original.case_path, request.case_path):
            continue
        if (original.case_path != request.case_path or original.directory != request.directory
                or original.task_id != request.task_id or original.execution_id != request.execution_id
                or original.parent_id != request.parent_id or original.planned_generation != request.planned_generation
                or original.request_digest != request.request_digest):
            raise Conflict()
        return original
    return None


def reserve(db, request: Attempt) -> tuple[Attempt, bool]:
    """Return the original on exact replay. A replay cannot acquire execution."""
    with _change(db):
        original = reservation(db, request)
        if original:
            return original, False
        if (request.state != "reserved" or request.stage != "reservation" or request.revision != 0
                or request.stop_reason is not None or not is_session_id(request.notification_id)
                or not is_session_id(request.parent_id)
                or not re.fullmatch("tg_verification_runner_attempt_[0-9a-f]{16}", request.attempt_id)):
            raise Conflict()
        if db.execute(_BLOCKING, (request.project_id, request.task_id)).fetchone():
            raise Conflict()
        db.execute(f"""INSERT INTO automatic_attempts ({_COLUMNS})
            VALUES (:attempt_id,:project_id,:task_id,:execution_id,:parent_id,:planned_generation,
                    :directory,:directory_key,:case_path,:request_digest,:notification_id,:state,:stage,:revision,:stop_reason)""",
                   asdict(request))
        return request, True


def _insert(db, item: Pending):
    op = item.operation
    db.execute("""INSERT INTO automatic_operations
        (operation_id,project_id,task_id,attempt_id,shared_origin,stage,round_number,slot,source_ref)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (op.operation_id, item.project_id, item.task_id, item.attempt_id, item.shared_origin,
         op.stage, op.round_number, op.slot, op.source_ref))


def issue_shared(db, project_id, task_id, origin, operation: Operation) -> Pending:
    """Only for an admitted shared effect that crosses the service's lock boundary."""
    with _change(db):
        if not _digest(origin) or operation.stage == "notice":
            raise Conflict()
        item = Pending(project_id, task_id, None, origin, operation)
        _insert(db, item)
        return item


def _resolve(db, item: Pending, result_ref: str) -> bool:
    """A repeat must name the same operation, source and authoritative result."""
    if not _digest(result_ref):
        raise Conflict()
    op = item.operation
    row = db.execute("""SELECT project_id,task_id,attempt_id,shared_origin,stage,source_ref,
                        round_number,slot,result_ref FROM automatic_operations WHERE operation_id=?""",
                     (op.operation_id,)).fetchone()
    if row is None or tuple(row[:-1]) != (
            item.project_id, item.task_id, item.attempt_id, item.shared_origin,
            op.stage, op.source_ref, op.round_number, op.slot):
        raise Conflict()
    if row[-1] == result_ref:
        return False
    if row[-1] is not None or db.execute(f"""UPDATE automatic_operations SET result_ref=?
            WHERE operation_id=? AND {PENDING}""", (result_ref, op.operation_id)).rowcount != 1:
        raise Conflict()
    return True


def reconcile(db, item: Pending, result_ref: str) -> bool:
    """Shared or late result only. No execution authority or next step is granted."""
    with _change(db):
        if item.attempt_id is not None:
            current = active(db, item.project_id, item.task_id)
            if current and current.attempt_id == item.attempt_id:
                raise Conflict()
        return _resolve(db, item, result_ref)


def advance(db, expected: Attempt, *, state: str, stage: str, stop_reason: str | None = None,
            issue: Operation | None = None, resolved: tuple[Operation, str] | None = None) -> Attempt:
    """Apply one service decision. Record any successor obligation in the same writer."""
    with _change(db):
        current = active(db, expected.project_id, expected.task_id)
        if current != expected or expected.revision >= SQLITE_INT64_MAX:
            raise Conflict()
        # Resolve only previously issued work. If the successor conflicts,
        # the savepoint restores the unresolved predecessor as well.
        if resolved is not None:
            operation, result_ref = resolved
            if not _resolve(db, Pending(expected.project_id, expected.task_id, expected.attempt_id,
                                        None, operation), result_ref):
                raise Conflict()
        if issue is not None:
            if issue.stage == "notice":
                if issue.operation_id != expected.notification_id or state not in ("stopped", "handed_off", "finished"):
                    raise Conflict()
            elif issue.stage != stage or state not in ("reserved", "admitted", "running"):
                raise Conflict()
            _insert(db, Pending(expected.project_id, expected.task_id, expected.attempt_id, None, issue))
        count = db.execute("""UPDATE automatic_attempts SET state=?, stage=?, stop_reason=?, revision=revision+1
            WHERE attempt_id=? AND state=? AND revision=?""",
            (state, stage, stop_reason, expected.attempt_id, expected.state, expected.revision)).rowcount
        if count != 1:
            raise Conflict()
        return replace(expected, state=state, stage=stage, stop_reason=stop_reason, revision=expected.revision+1)
