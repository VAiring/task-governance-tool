"""Bounded operational intent and reconciliation reads; no new core schema.

The lease spans independent effects, never a core or operational transaction.
Alongside structural bindings, hashes, IDs, observations and phases, a new
integrated preparation retains the caller's commit subject.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import json
import os
import re
import sys
import time

from .review_wait_runtime.review_wait_repository import ReviewWaitRepository, RepositoryError, _missing, _identity, review_read
from .review_wait_runtime.review_wait_basis import parse_basis
from .session_identity import is_session_id
from .review_finalization_basis import valid_commit_message
from .completion import FULL_GIT_OBJECT_ID
from .storage import connect_initialized_readonly, current_schema_version
from . import review_session_repository


_SCHEMA = {
    "schema_history": "CREATE TABLE schema_history (version INTEGER PRIMARY KEY CHECK(version = 1), migration_name TEXT NOT NULL CHECK(migration_name = 'review-finalization-v1'))",
    "intent": "CREATE TABLE intent (singleton INTEGER PRIMARY KEY CHECK(singleton = 1), payload TEXT NOT NULL CHECK(length(payload) <= 32768))",
}
_PHASES = {"not_started": 0, "dispatching": 1, "succeeded": 2}
PENDING_REVIEWER = "finalization_reviewer_pending"
LOST_REVIEWER = "finalization_reviewer_lost"
_REVIEWER_BLOCKERS = {None, PENDING_REVIEWER, LOST_REVIEWER, "finalization_reviewer_failed", "finalization_reviewer_unknown",
                     "finalization_reviewer_mismatch"}


def public_reviewer_blocker(blocker):
    if blocker in (PENDING_REVIEWER, LOST_REVIEWER):
        return "finalization_reviewer_unknown"
    return blocker


@dataclass(frozen=True)
class FinalizationRecord:
    basis: dict
    packet_path: str
    packet_digest: str
    result_paths: tuple[str, ...]
    branch: str
    registration: str = "not_started"
    commit: str = "not_started"
    completion: str = "not_started"
    originals: tuple[tuple[str, str], ...] = ()
    receipt_ids: tuple[str, ...] = ()
    candidate: str | None = None
    reviewer_observations: tuple[tuple[str, str, str], ...] = ()
    reviewer_blocker: str | None = None
    continuation_id: str | None = None
    continuation_sequence: int = 0
    preparation_id: str | None = None
    active_sessions: tuple[str, ...] = ()
    retained_receipt_ids: tuple[str, ...] = ()
    original_locations: tuple[tuple[str, str], ...] = ()
    replaced_registration_round: int | None = None
    commit_message: str | None = None
    manual_commit: str | None = None

    @property
    def published_commit(self):
        return (self.manual_commit or self.candidate) if self.commit == "succeeded" else None

    def __post_init__(self):
        try:
            if self.commit_message is not None and not valid_commit_message(self.commit_message):
                raise ValueError
            parse_basis(json.dumps({"ok": True, "status": "review_wait_basis", "basis": self.basis}).encode(),
                        wait_id="finalization", task_id=self.basis["task_id"], parent_thread_id=self.basis["parent_thread_id"])
            if self.basis["target_kind"] != "git_snapshot":
                raise ValueError
            if not re.fullmatch(r"[0-9a-f]{64}", self.packet_digest):
                raise ValueError
            if (type(self.result_paths) is not tuple or not 1 <= len(self.result_paths) <= 8
                    or len(set(self.result_paths)) != len(self.result_paths) or self.packet_path in self.result_paths):
                raise ValueError
            for path in (self.packet_path, *self.result_paths):
                if (type(path) is not str or not path or len(path) > 1024 or "\\" in path
                        or ":" in path or any(p in ("", ".", "..") for p in path.split("/"))
                        or any(ord(c) < 32 for c in path)):
                    raise ValueError
            if (type(self.branch) is not str or not self.branch.startswith("refs/heads/")
                    or len(self.branch) > 4096 or any(ord(c) < 32 for c in self.branch)):
                raise ValueError
            if any(value not in _PHASES for value in (self.registration, self.commit, self.completion)):
                raise ValueError
            if type(self.originals) is not tuple or type(self.receipt_ids) is not tuple:
                raise ValueError
            for pair in self.originals:
                if (type(pair) is not tuple or len(pair) != 2 or not is_session_id(pair[0])
                        or not re.fullmatch(r"[a-f0-9]{64}", pair[1])):
                    raise ValueError
            from .review_continuation import identifier
            continued = self.continuation_id is not None
            if self.replaced_registration_round is not None and (
                not continued or type(self.replaced_registration_round) is not int
                or self.replaced_registration_round != self.continuation_sequence - 1):
                raise ValueError
            if continued:
                if (not identifier(self.continuation_id, "tg_review_continuation_")
                    or not identifier(self.preparation_id, "tg_review_preparation_")
                    or type(self.continuation_sequence) is not int or not 1 <= self.continuation_sequence <= 64
                    or type(self.active_sessions) is not tuple or not 1 <= len(self.active_sessions) <= 8
                    or len(set(self.active_sessions)) != len(self.active_sessions)
                    or any(not is_session_id(value) for value in self.active_sessions)
                    or len(self.active_sessions) != len(self.result_paths)):
                    raise ValueError
            elif (self.preparation_id is not None or self.continuation_sequence != 0 or self.active_sessions
                  or self.retained_receipt_ids or self.original_locations):
                raise ValueError
            if self.registration != "not_started" and (len(self.originals) != len(self.result_paths) if not continued else
                not len(self.result_paths) <= len(self.originals) <= 8):
                raise ValueError
            if self.registration == "succeeded" and len(self.receipt_ids) != len(self.originals):
                raise ValueError
            if self.registration != "succeeded" and self.receipt_ids:
                raise ValueError
            if self.registration == "not_started" and (self.original_locations or self.retained_receipt_ids):
                raise ValueError
            if any(not re.fullmatch(r"tg_review_receipt_[a-f0-9]{16}", value) for value in self.receipt_ids):
                raise ValueError
            if self.candidate is not None and not FULL_GIT_OBJECT_ID.fullmatch(self.candidate):
                raise ValueError
            if self.manual_commit is not None and (not FULL_GIT_OBJECT_ID.fullmatch(self.manual_commit)
                                                    or self.commit != "succeeded"):
                raise ValueError
            if self.commit != "not_started" and ((not continued and self.registration != "succeeded")
                                                 or (self.manual_commit or self.candidate) is None):
                raise ValueError
            if self.completion != "not_started" and self.commit != "succeeded":
                raise ValueError
            validate_reviewer_observations(self.reviewer_observations, allow_empty=True)
            if self.reviewer_blocker not in _REVIEWER_BLOCKERS:
                raise ValueError
            if any(item[2] != "completed" for item in self.reviewer_observations) and self.reviewer_blocker is None:
                raise ValueError
            if type(self.retained_receipt_ids) is not tuple or len(set(self.retained_receipt_ids)) != len(self.retained_receipt_ids) or any(not identifier(value, "tg_review_receipt_") for value in self.retained_receipt_ids):
                raise ValueError
            if type(self.original_locations) is not tuple or len(self.original_locations) > 8:
                raise ValueError
            from .review_handoff_transport import relative_path
            from pathlib import Path
            for location in self.original_locations:
                if type(location) is not tuple or len(location) != 2:
                    raise ValueError
                for value in location:
                    relative_path(Path("structural-root"), value)
            if continued and self.registration != "not_started" and len(self.original_locations) != len(self.originals):
                raise ValueError
        except Exception:
            raise RepositoryError("invalid_snapshot") from None


def require_dispatch_inventory(record, locations, retained):
    """An existing reservation must match even when one inventory is empty."""
    if (record.receipt_ids or record.original_locations != locations
            or record.retained_receipt_ids != retained):
        raise RepositoryError("finalization_registration_incomplete")


def validate_reviewer_observations(observations, *, allow_empty=False):
    if type(observations) is not tuple or not (0 if allow_empty else 1) <= len(observations) <= 8:
        raise RepositoryError("invalid_snapshot")
    for item in observations:
        if (type(item) is not tuple or len(item) != 3 or not is_session_id(item[0])
                or type(item[1]) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/+\-]{0,255}", item[1])
                or item[2] not in ("completed", "failed", "interrupted", "unknown")):
            raise RepositoryError("invalid_snapshot")
    if len({item[0] for item in observations}) != len(observations):
        raise RepositoryError("invalid_snapshot")


def _encode(record):
    if type(record) is not FinalizationRecord:
        raise RepositoryError("invalid_snapshot")
    # Revalidate mutable nested mappings before every durable write.
    FinalizationRecord(**asdict(record))
    value = asdict(record)
    if record.commit_message is None:
        value.pop("commit_message")
    if record.manual_commit is None:
        value.pop("manual_commit")
    if record.replaced_registration_round is None:
        value.pop("replaced_registration_round")
    if record.continuation_id is None:
        for key in ("continuation_id", "continuation_sequence", "preparation_id", "active_sessions", "retained_receipt_ids", "original_locations"):
            value.pop(key)
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if len(raw) > 32768:
        raise RepositoryError("invalid_snapshot")
    return raw


def require_effect_capacity(record):
    """Check encoded widths before dispatch, including the later receipts and published candidate."""
    if record.commit_message is None and record.continuation_id is None:
        return
    payload = json.loads(_encode(record))
    # A continuation may submit captured originals from earlier rounds.
    # Each new receipt can require its own durable reviewer observation.
    slots = len(record.originals) or len(record.result_paths)
    # These strings only measure the wire widths. No projected ID or stage is stored.
    payload.update(originals=[["x" * 36, "x" * 64]] * slots,
                   receipt_ids=["tg_review_receipt_" + "x" * 16] * slots, candidate="x" * 64,
                   reviewer_observations=[["x" * 36, "x" * 256, "interrupted"]] * slots,
                   reviewer_blocker="finalization_reviewer_mismatch",
                   registration="dispatching", commit="dispatching", completion="dispatching",
                   manual_commit="x" * 64)
    if len(json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))) > 32768:
        raise RepositoryError("invalid_snapshot")


class FinalizationRepository(ReviewWaitRepository):
    # A scheduled preflight can read while its old worker retains an observation.
    # SQLite's bounded busy wait settles that short read/commit overlap; it does
    # not replay a transaction or any externally visible finalization operation.
    _connection_timeout = 1

    @contextmanager
    def serial(self, *, initial=None, wait_for_observation=False):
        fresh = _missing(self.path)
        if fresh and (initial is None or not _missing(self.lock_path)):
            raise RepositoryError("state_unreadable")
        # Wait only for a short observation writer's OS-lock admission, never
        # replay a transaction, finalization stage or host effect.
        deadline = time.monotonic() + (1 if wait_for_observation else 0)
        while True:
            manager = self._lease(create_lock=initial is not None)
            try:
                lease = manager.__enter__()
                break
            except RepositoryError as error:
                if error.code != "writer_busy" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        try:
            if _missing(self.path):
                if initial is None or not fresh:
                    raise RepositoryError("state_unreadable")
                payload = _encode(initial)
                descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
                os.close(descriptor)
                with self._connection(write=True) as connection:
                    for statement in _SCHEMA.values():
                        connection.execute(statement)
                    connection.execute("PRAGMA user_version = 1")
                    connection.execute("INSERT INTO schema_history VALUES (1, 'review-finalization-v1')")
                    connection.execute("INSERT INTO intent VALUES (1, ?)", (payload,))
            elif initial is not None:
                raise RepositoryError("state_exists")
            lease._database_identity = _identity(self._inspect())
            lease._check()
            yield lease
            lease._check()
        except BaseException:
            manager.__exit__(*sys.exc_info())
            raise
        else:
            manager.__exit__(None, None, None)

    @staticmethod
    def _load(connection, *, with_parts=False):
        try:
            if connection.execute("PRAGMA user_version").fetchone() == (2,):
                from .review_finalization_continuation_repository import _parts, view
                parts = _parts(connection)
                record = view(parts)
                return (record, parts) if with_parts else record
            objects = connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
            if (objects != [("table", name, name, sql) for name, sql in sorted(_SCHEMA.items())]
                    or connection.execute("PRAGMA user_version").fetchone() != (1,)
                    or connection.execute("SELECT * FROM schema_history").fetchall() != [(1, "review-finalization-v1")]):
                raise ValueError
            rows = connection.execute("SELECT singleton, payload FROM intent").fetchall()
            if len(rows) != 1 or rows[0][0] != 1:
                raise ValueError
            value = json.loads(rows[0][1])
            value["result_paths"] = tuple(value["result_paths"])
            value["receipt_ids"] = tuple(value["receipt_ids"])
            value["originals"] = tuple(tuple(pair) for pair in value["originals"])
            value["reviewer_observations"] = tuple(tuple(item) for item in value["reviewer_observations"])
            if "continuation_id" in value:
                raise ValueError
            record = FinalizationRecord(**value)
            if _encode(record) != rows[0][1]:
                raise ValueError
            return (record, None) if with_parts else record
        except (ValueError, TypeError, KeyError, RecursionError):
            raise RepositoryError("state_unreadable") from None

    def read(self):
        with self._connection() as connection:
            return self._load(connection)

    def advance(self, lease, *, observed_completion=None, observed_registration=False, **changes):
        lease._check()
        if not set(changes) <= {"registration", "commit", "completion", "originals", "receipt_ids", "candidate",
                               "retained_receipt_ids", "original_locations", "manual_commit"}:
            raise RepositoryError("state_transition_invalid")
        with self._connection(write=True) as connection:
            before, parts = self._load(connection, with_parts=True)
            after = replace(before, **changes)
            if changes.get("registration") == "dispatching":
                require_effect_capacity(after)
            for name in ("registration", "commit", "completion"):
                if (name == "registration" and observed_registration and before.registration == "not_started"
                        and after.registration == "succeeded"):
                    continue
                if (name == "commit" and before.commit == "not_started"
                        and after.commit == "succeeded" and after.manual_commit is not None):
                    # A fresh ref observation can recognize a completed manual effect.
                    continue
                if (name == "completion" and before.completion == "not_started"
                        and after.completion == "succeeded"
                        and observed_completion == after.published_commit):
                    # The native completion writer may have already finished.
                    continue
                if not 0 <= _PHASES[getattr(after, name)] - _PHASES[getattr(before, name)] <= 1:
                    raise RepositoryError("state_transition_invalid")
            if before.manual_commit is None and after.manual_commit is not None and before.commit != "not_started":
                raise RepositoryError("state_transition_invalid")
            if before.registration == "dispatching":
                require_dispatch_inventory(before, after.original_locations, after.retained_receipt_ids)
            for name in ("originals", "receipt_ids", "candidate", "retained_receipt_ids", "original_locations", "manual_commit"):
                if getattr(before, name) and getattr(before, name) != getattr(after, name):
                    raise RepositoryError("state_transition_invalid")
            self._save(connection, before, after, parts)
            return after

    @staticmethod
    def _save(connection, before, after, parts):
        if parts is not None:
            from .review_finalization_continuation_repository import save_view
            save_view(connection, before, after, admitted_parts=parts)
        else:
            if after.continuation_id is not None or after.original_locations or after.retained_receipt_ids:
                raise RepositoryError("state_transition_invalid")
            connection.execute("UPDATE intent SET payload = ? WHERE singleton = 1", (_encode(after),))

    def append_round(self, lease, record):
        from .review_finalization_continuation_repository import append
        lease._check()
        with self._connection(write=True) as connection:
            return append(connection, record)

    def read_rounds(self):
        return self.read_with_rounds()[1]

    def read_with_rounds(self, *, observation=False):
        with self._connection(observation=observation) as connection:
            current, parts = self._load(connection, with_parts=True)
            return current, parts[1] if parts is not None else (current,)

    def read_initial_observation(self):
        """Read the original intent without treating a newer round as its result."""
        with self._connection(observation=True) as connection:
            current, parts = self._load(connection, with_parts=True)
            return parts[1][0] if parts is not None else current

    def _update_reviewers(self, lease, transition, *, expected=None):
        """Compare and merge only against the current round inside this write."""
        lease._check()
        with self._connection(write=True) as connection:
            before, parts = self._load(connection, with_parts=True)
            if expected is not None and before != expected:
                raise RepositoryError("review_continuation_conflict")
            after = transition(before)
            if after != before:
                self._save(connection, before, after, parts)
            return after

    def reserve_reviewer(self, lease, reviewer, turn, *, expected=None):
        """Return a one-use settlement bound to this fresh reservation and pair."""
        validate_reviewer_observations(((reviewer, turn, "unknown"),))

        def reserve(before):
            if before.reviewer_blocker is not None:
                raise RepositoryError("state_transition_invalid")
            return replace(before, reviewer_blocker=PENDING_REVIEWER)

        pending = self._update_reviewers(lease, reserve, expected=expected)
        consumed = False

        def finish(current_lease, observation, *, mismatch=False):
            nonlocal consumed
            if consumed or (observation is not None and observation[:2] != (reviewer, turn)):
                raise RepositoryError("state_transition_invalid")
            consumed = True
            rows = () if observation is None else (observation,)
            validate_reviewer_observations(rows, allow_empty=True)

            def settle(before):
                if before != pending:
                    raise RepositoryError("state_transition_invalid")
                # Only this closure may release the pending read, including
                # an unfinished child or permission loss before host I/O.
                return _merge_reviewers(before, rows, mismatch, settling=True)

            return self._update_reviewers(current_lease, settle)

        return pending, finish

    def reviewer_unavailable(self, lease):
        """No known pair. A named successor must never retire this failure."""
        def unavailable(before):
            blocker = "finalization_reviewer_unknown" if (
                before.reviewer_blocker is None or _unattributed(before)
            ) else LOST_REVIEWER
            return replace(before, reviewer_blocker=blocker)

        return self._update_reviewers(lease, unavailable)

    def observe_reviewers(self, lease, observations, *, mismatch=False, expected=None):
        """An independent observation cannot settle another driver's reservation."""
        validate_reviewer_observations(observations, allow_empty=mismatch)
        return self._update_reviewers(lease, lambda before: _merge_reviewers(before, observations, mismatch),
                                      expected=expected)


def _unattributed(record):
    return (record.reviewer_blocker == "finalization_reviewer_unknown"
            and all(row[2] == "completed" for row in record.reviewer_observations))


def _merge_reviewers(before, observations, mismatch, *, settling=False):
    """Merge exact pairs, keeping any independent unresolved read."""
    blocker = None if settling else before.reviewer_blocker
    if blocker == PENDING_REVIEWER:
        if not mismatch and all(row in before.reviewer_observations for row in observations):
            return before
        blocker = LOST_REVIEWER
    retained = {row[0]: row for row in before.reviewer_observations}
    original_ids = {row[0] for row in before.originals}
    for row in observations:
        old = retained.get(row[0])
        if original_ids and row[0] not in original_ids:
            # No judgment for a bound actor can qualify this different actor.
            blocker = LOST_REVIEWER
            continue
        if old is not None and old[1] != row[1]:
            if old[2] != "completed":
                continue  # This actor already requires a selected successor.
            mismatch = True
            # Keep the bound turn. Failure on a different turn cannot be
            # attributed to it, but this actor no longer has confirmed readiness.
            if row[2] != "completed":
                retained[row[0]] = (old[0], old[1], "unknown")
            continue
        if old is None or old[2] == "completed":
            retained[row[0]] = row
    statuses = {row[2] for row in retained.values()}
    if _unattributed(before):
        if statuses - {"completed"}:
            blocker = LOST_REVIEWER
    elif mismatch and blocker != LOST_REVIEWER:
        # Named failures remain in the rows. Only this code records a turn change.
        blocker = "finalization_reviewer_mismatch"
    elif blocker is None:
        if statuses & {"failed", "interrupted"}:
            blocker = "finalization_reviewer_failed"
        elif "unknown" in statuses:
            blocker = "finalization_reviewer_unknown"
    return replace(before, reviewer_observations=tuple(sorted(retained.values())), reviewer_blocker=blocker)


def completed_mismatch_actors(record):
    """A completed turn mismatch can be qualified by the exact native judgments."""
    if (record.reviewer_blocker != "finalization_reviewer_mismatch" or not record.reviewer_observations
            or any(status != "completed" for _, _, status in record.reviewer_observations)):
        return frozenset()
    return frozenset(actor for actor, _, _ in record.reviewer_observations)


def prior_reviewer_blocker(rounds, current, *, basis, heads, continuations):
    """Observe which earlier failure an exact successor has yet to settle."""
    if current.continuation_id is None:
        return None
    by_actor = {row.session_id: row for row in heads}
    by_continuation = {row.continuation_id: row for row in continuations}
    for previous in rounds:
        if previous.continuation_id == current.continuation_id:
            break
        if previous.reviewer_blocker is None:
            continue
        if previous.reviewer_blocker in (PENDING_REVIEWER, LOST_REVIEWER):
            return "finalization_reviewer_unknown"
        observations = previous.reviewer_observations
        failed = [actor for actor, _, status in observations if status != "completed"]
        if previous.reviewer_blocker == "finalization_reviewer_mismatch":
            # The journal does not identify which completed turns changed.
            if not observations or any(actor not in by_actor for actor, _, _ in observations):
                return previous.reviewer_blocker
        elif not failed:
            return previous.reviewer_blocker
        for actor in failed:
            head = by_actor.get(actor)
            successor = by_continuation.get(head.continuation_id) if head is not None else None
            if (successor is None or successor.state != "registered"
                    or successor.preparation_id != current.preparation_id or successor.basis != basis
                    or successor.sequence <= previous.continuation_sequence
                    or not any(choice.session_id == actor for choice in successor.selected)):
                return previous.reviewer_blocker
    return None


def registered_originals(target, record, receipt_ids):
    """Match actual immutable core bindings after a lost registration response."""
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=record.basis["task_id"])) as connection:
        return registered_originals_in(connection, record, receipt_ids)


def observed_legacy_registration(target, record, root, rounds, transitions, initial, continued, collected_initial):
    """Select the exact legacy round attributed by the native history reader."""
    from .delegated_registration_history import observe_original_registrations

    basis = record.basis
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=basis["task_id"])) as connection:
        history = observe_original_registrations(connection, basis["project_id"], basis["task_id"],
            basis["target_generation"], preparation=root, finalization_rounds=rounds, request_rounds=transitions,
            legacy_initial=initial, continued_originals=continued, collected_initial=collected_initial)
    current = next((item for item in history.rounds if item.continuation_id == record.continuation_id), None)
    if current is not None and current.state == "not_started":
        return None
    if current is None or current.state != "recorded" or not current.receipt_ids:
        raise RepositoryError("finalization_registration_incomplete")
    return current


def require_recorded_legacy_approval(target, record, receipt_id, source):
    """A conditional legacy parse supplies no grant without the exact native Receipt."""
    from .review_answer_repository import historical_registration_receipts
    from .review_session_repository import ReviewSessionTarget, read_binding_targets

    basis = record.basis
    expected = ReviewSessionTarget(**{key: basis[key] for key in ReviewSessionTarget.__dataclass_fields__})
    binding = source.bound.binding
    if source.bound.target != expected or binding.execution_id != basis["execution_id"]:
        raise RepositoryError("finalization_registration_incomplete")
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=basis["task_id"])) as connection:
        actual = read_binding_targets(connection, {receipt_id})
        receipt = historical_registration_receipts(connection, basis["project_id"], basis["task_id"], (receipt_id,)).get(receipt_id)
        if (actual != ((receipt_id, expected, binding),) or receipt is None
                or not receipt.approves_legacy_original(source.required_approval,
                    (binding.session_id, binding.original_result_digest))):
            raise RepositoryError("finalization_registration_incomplete")


def read_registration_origins(connection, receipt_ids):
    """Read the exact native original round of each selected judgment."""
    return {row["review_receipt_id"]: row["continuation_id"] for row in connection.execute(
        "SELECT review_receipt_id,continuation_id FROM review_receipt_judgments WHERE review_receipt_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(receipt_ids)),))}


def registered_originals_in(connection, record, receipt_ids):
    """Match the same ordered original inventory in the caller's core snapshot."""
    receipts = connection.execute("""SELECT * FROM review_receipts
            WHERE project_id=? AND task_id=? AND review_receipt_id IN (SELECT value FROM json_each(?))""",
        (record.basis["project_id"], record.basis["task_id"], json.dumps(sorted(receipt_ids)))).fetchall()
    matching_ids = {row["review_receipt_id"] for row in receipts if all(
        row["target_" + key] == record.basis["target_" + key]
        for key in ("generation", "kind", "value", "base_revision"))}
    bindings = review_session_repository.read_bindings(connection, receipt_ids=matching_ids)
    expected_continuations = None
    judgments = read_registration_origins(connection, receipt_ids) if current_schema_version(connection) >= 29 else {}
    if record.continuation_id is not None:
        from .review_continuation_repository import read_original_sources
        expected_continuations = read_original_sources(connection, record.continuation_id,
                                                       record.active_sessions).continuations
    found = []
    for session, digest in record.originals:
        matches = [key for key, item in bindings.items() if
                   (item.session_id, item.original_result_digest, item.execution_id, item.binding_source)
                   == (session, digest, record.basis["execution_id"], "handoff")
                   and (judgments.get(key) is None if expected_continuations is None else
                        key in judgments and judgments[key] == expected_continuations.get(session))]
        if len(matches) > 1:
            raise RepositoryError("state_unreadable")
        if matches:
            found.append(matches[0])
    if found and len(found) != len(record.originals):
        raise RepositoryError("finalization_registration_incomplete")
    return tuple(found)


def reported_review_evidence(target, record, registered_receipt_ids):
    """Read report-only history; never expand registration/replay identities.

    Roots are this batch's observed originals and explicitly retained Receipts.
    Only registered predecessor edges reachable from those roots add history;
    a pending selection is not a successor judgment. One read transaction owns
    graph validation, receipt selection and complete Finding projection.
    """
    from .evidence_validation_repository import validate_selected_task_receipt_evidence
    from .review_material_repository import review_materials
    from .review_repository import validate_stored_review_finding_projection
    from .storage import COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE
    roles = {key: {"registered"} for key in registered_receipt_ids}
    for key in record.retained_receipt_ids:
        roles.setdefault(key, set()).add("retained")
    if not roles:
        return [], []
    with review_read(connect_initialized_readonly(target, operation_local=True, review_task_id=record.basis["task_id"])) as connection, review_materials(
            connection, project_id=record.basis["project_id"], task_id=record.basis["task_id"]) as materials:
        successors = {}
        if record.continuation_id is not None:
            from .review_continuation import quality_identity
            from .review_continuation_repository import read_continuations, read_judgments
            history = read_continuations(connection, project_id=record.basis["project_id"],
                                        task_id=record.basis["task_id"])
            current = next((row for row in history if row.continuation_id == record.continuation_id), None)
            if (current is None or current.preparation_id != record.preparation_id
                    or current.sequence != record.continuation_sequence
                    or current.basis["parent_session_id"] != record.basis["parent_thread_id"]
                    or any(current.basis[key] != value for key, value in record.basis.items()
                           if key not in ("task_status", "parent_thread_id"))):
                raise RepositoryError("state_unreadable")
            nodes = {row.receipt_id: row for row in read_judgments(connection,
                basis=current.basis, _validated_continuations=history)}
            quality = quality_identity(current.basis)
            pending = list(roles)
            visited = set()
            while pending:
                receipt_id = pending.pop()
                if receipt_id in visited:
                    continue
                node = nodes.get(receipt_id)
                if node is None or node.quality_basis != quality:
                    raise RepositoryError("state_unreadable")
                visited.add(receipt_id)
                if node.prior_receipt_id is not None:
                    prior = node.prior_receipt_id
                    roles.setdefault(prior, set()).add("reassessment_source")
                    successors.setdefault(prior, set()).add(receipt_id)
                    pending.append(prior)
        receipt_ids = sorted(roles)
        receipts = connection.execute("""SELECT * FROM review_receipts
            WHERE project_id=? AND task_id=? AND review_receipt_id IN (SELECT value FROM json_each(?))""",
            (record.basis["project_id"], record.basis["task_id"], json.dumps(receipt_ids))).fetchall()
        if (len(receipts) != len(receipt_ids) or any(
                row["target_" + key] != record.basis["target_" + key]
                for row in receipts for key in ("generation", "kind", "value", "base_revision"))):
            raise RepositoryError("state_unreadable")
        rows = connection.execute("""SELECT finding.*, receipt.target_generation, receipt.reviewer_key
            FROM review_findings AS finding
            JOIN review_receipts AS receipt ON receipt.review_receipt_id=finding.review_receipt_id
            WHERE receipt.project_id=? AND receipt.task_id=? AND receipt.review_receipt_id IN
              (SELECT value FROM json_each(?)) ORDER BY finding.created_at, finding.review_finding_id""",
            (record.basis["project_id"], record.basis["task_id"], json.dumps(receipt_ids))).fetchall()
        size = COMPLETION_RECEIPT_VALIDATION_CHUNK_SIZE
        provenance = {}
        for offset in range(0, len(receipt_ids), size):
            provenance.update(validate_selected_task_receipt_evidence(connection, project_id=record.basis["project_id"],
                task_id=record.basis["task_id"], review_receipt_ids=set(receipt_ids[offset:offset + size]),
                review_finding_ids=set(), verification_receipt_ids=set(), _materials=materials))
        # Finding validation includes its parents. Do not add an unrelated
        # Receipt batch to that union or it could exceed the same bounded API.
        for offset in range(0, len(rows), size):
            validate_selected_task_receipt_evidence(connection, project_id=record.basis["project_id"],
                task_id=record.basis["task_id"], review_receipt_ids=set(),
                review_finding_ids={row["review_finding_id"] for row in rows[offset:offset + size]},
                verification_receipt_ids=set(), _materials=materials)
        for row in rows:
            validate_stored_review_finding_projection(row)
        versions = {row["review_receipt_id"]: row["review_provenance_basis_version"] for row in receipts}
        return ([dict(review_receipt_id=key, roles=sorted(roles[key]),
                      successor_receipt_ids=sorted(successors.get(key, ())),
                      review_details=_review_details(versions[key], provenance[key])) for key in receipt_ids],
                [dict(row) for row in rows])


def _review_details(version, provenance):
    """Project exact claims, without inferring them from legacy summaries."""
    if version != 2:
        return dict(status="not_recorded", provenance_version=version, checks=None, limitations=None)
    payload = provenance["answer_attestation"]["payload"]
    return dict(status="available", provenance_version=2,
                checks=list(payload["checks"]), limitations=list(payload["limitations"]))
