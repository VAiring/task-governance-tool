"""Collect a bound final answer through short operational facts and shared I/O.

The service grants no host, Git, registration or completion permission. Its
admission callback checks the caller's live preparation/basis outside SQLite.
Neither construction nor inspection retries an interrupted effect.
"""

from copy import deepcopy
from contextlib import ExitStack, contextmanager, nullcontext
from uuid import uuid4

from .review_answer import AnswerError, decode_answer
from . import review_answer_values as values
from . import review_handoff_transport as files


def source(operation, version=1):
    return dict(adapter=values.PARENT_ADAPTER, version=version, operation=operation)


def worker_source(operation):
    return dict(adapter=values.WORKER_ADAPTER, version=2, operation=operation)


def bound_answer_source(binding):
    return {**binding["binding_source"], "operation": "answer_observation"}


def _fail(classification="collection_unavailable", reason="missing"):
    raise AnswerError(classification, reason=reason)


def _failure(classification="collection_unavailable", reason="missing"):
    return dict(**{"class": classification}, field=None, reason=reason)


def _ordinal(record):
    correction = record["correction"]
    if correction is None:
        return 0
    if correction["effect"] != "accepted" or correction["correction_turn_id"] is None:
        _fail(reason="effect_unknown")
    return 1


def _attempt(record, ordinal):
    return record["attempts"][ordinal]


class AnswerTurnInProgress(AnswerError):
    """Validated running host turn; never a complete answer observation."""
    def __init__(self, reviewer_session_id, turn_id):
        super().__init__("collection_unavailable", reason="incomplete")
        self.reviewer_session_id = reviewer_session_id
        self.turn_id = turn_id


class CollectionInvalidated(AnswerError):
    """Positive observation that the accepted tracking material is obsolete."""

    def __init__(self):
        super().__init__("binding_mismatch", reason="identity")


class CollectionService:
    def __init__(self, repo, repository, *, original_paths, admit_basis, check_worker_binding=None,
                 hold_worker_effect=None, effect_scope=nullcontext, write_admission=None):
        if not callable(admit_basis) or type(original_paths) not in (tuple, list) or not 1 <= len(original_paths) <= 8:
            _fail("binding_mismatch", "identity")
        # Prepared names are structural here; ignored physical checks occur at
        # each I/O boundary, not during a read-only service construction.
        if len(set(original_paths)) != len(original_paths):
            _fail("binding_mismatch", "identity")
        for path in original_paths:
            files.relative_path(repo, path)
        self.repo, self.repository = repo, repository
        self.original_paths = tuple(original_paths)
        self.admit_basis = admit_basis
        self.check_worker_binding = check_worker_binding
        self.hold_worker_effect = hold_worker_effect
        self.effect_scope = effect_scope
        self.write_admission = write_admission

    @contextmanager
    def _write_serial(self, *, check_material=True):
        scope = self.write_admission(self.effect_scope) if check_material and self.write_admission else self.effect_scope()
        with scope, self.repository.serial() as lease:
            yield lease

    def require_parent_dispatch(self):
        if self.check_worker_binding is not None:
            _fail("binding_mismatch", "conflict")

    def _check_issued_binding(self, slot, binding):
        worker = binding["binding_source"]["adapter"] == values.WORKER_ADAPTER
        if worker != (self.check_worker_binding is not None):
            _fail("binding_mismatch", "conflict")
        if worker:
            self.check_worker_binding(slot, binding)

    def check_basis(self, basis, slot, *, lease=None, persist_invalidation=True):
        """Close proven obsolete tracking; inspection rejects without writing.

        Unavailable observations never close an arm. Effect callers supply an
        already-held source lease so invalidation does not reacquire that lock.
        """
        if basis["version"] == 2 and self._record(slot)["tracking_state"] == "invalidated":
            raise CollectionInvalidated()
        try:
            self.admit_basis(basis, slot)
        except CollectionInvalidated:
            if basis["version"] == 2 and persist_invalidation:
                self._invalidate_basis(basis, slot, lease=lease)
            raise

    def _invalidate_basis(self, basis, slot, *, lease=None):
        """Retain only a positively observed obsolete tracking basis."""
        if lease is None:
            with self._write_serial(check_material=False) as acquired:
                return self._invalidate_basis(basis, slot, lease=acquired)
        record = self._record(slot)
        if record["version"] == 2 and record["basis"] == basis and record["tracking_state"] != "invalidated":
            def invalidated(row):
                row["tracking_state"] = "invalidated"
                return row
            self.repository.update(lease, slot, invalidated)

    def _record(self, slot, *, records=None):
        if records is None:
            records = self.repository.read()
        if type(slot) is not int or not 1 <= slot <= len(records) or len(records) != len(self.original_paths):
            _fail("binding_mismatch", "identity")
        return records[slot - 1]

    @contextmanager
    def _qualified_effect(self, lease, entries):
        """Recheck active follow-up sources under their already-held collection lease."""
        if self.hold_worker_effect is None or not entries:
            yield
            return
        with self.hold_worker_effect(tuple(reviewer for _, _, reviewer in entries)):
            for slot, basis, _ in entries:
                self.check_basis(basis, slot, lease=lease)
            yield

    def bind(self, slot, binding):
        with self._write_serial() as lease:
            record = self._record(slot)
            self.check_basis(record["basis"], slot, lease=lease)
            if record.get("tracking_state") == "invalidated":
                _fail("binding_mismatch", "identity")
            binding = values.validate_binding(binding, record["basis"])
            if binding["slot"] != slot:
                _fail("binding_mismatch", "identity")
            self._check_issued_binding(slot, binding)
            if record["binding"] is not None:
                if record["binding"] != binding:
                    _fail("binding_mismatch", "conflict")
                return record
            def change(row):
                row["binding"] = binding
                if row["version"] == 1:
                    row["attempts"][0]["turn_id"] = binding["initial_turn_id"]
                return row
            with self._qualified_effect(lease, ((slot, record["basis"], binding["reviewer_session_id"]),)):
                return self.repository.update(lease, slot, change)

    def bind_observed(self, records, bindings, observations):
        """Publish the whole observed assignment after checking its original slots again."""
        with self._write_serial() as lease:
            if self.repository.read() != records:
                _fail("binding_mismatch", "conflict")
            changes = {}
            effects = []
            for slot, (record, binding, observation) in enumerate(zip(records, bindings, observations, strict=True), 1):
                self.check_basis(record["basis"], slot, lease=lease)
                self._check_issued_binding(slot, binding)
                if record.get("tracking_state") == "invalidated" or binding["slot"] != slot:
                    _fail("binding_mismatch", "identity")
                if record["binding"] is not None:
                    if record["binding"] != binding:
                        _fail("binding_mismatch", "conflict")
                    continue
                def change(row, binding=binding, observation=observation):
                    row["binding"] = binding
                    row["initial_observation"] = observation
                    if row["version"] == 1:
                        row["attempts"][0]["turn_id"] = binding["initial_turn_id"]
                    return row
                changes[slot] = change
                effects.append((slot, record["basis"], binding["reviewer_session_id"]))
            with self._qualified_effect(lease, effects):
                return self.repository.update_many(lease, changes)

    def _observation(self, record, observation):
        if type(observation) is not dict or observation.get("complete") is not True:
            _fail(reason="incomplete")
        if record["binding"] is None:
            _fail("binding_mismatch", "identity")
        expected = {"source_identity", "complete", "terminal", "answer_source", "terminal_source"}
        if "failure" in observation:
            if (record["version"] != 2 or record["binding"]["binding_source"]["adapter"] != values.WORKER_ADAPTER
                    or observation.get("terminal") != "completed"
                    or observation["failure"] != _failure("capacity_exceeded", "bound")):
                _fail(reason="shape")
            expected.add("failure")
        else:
            expected.add("answer_bytes")
        if set(observation) != expected:
            _fail(reason="shape")
        identity = observation["source_identity"]
        ordinal = _ordinal(record)
        if (type(identity) is not dict or set(identity) != {"reviewer_session_id", "turn_id", "message_id"}
                or identity["reviewer_session_id"] != record["binding"]["reviewer_session_id"]
                or record["version"] == 1 and identity["turn_id"] != record["attempts"][ordinal]["turn_id"]):
            _fail("binding_mismatch", "identity")
        values._identity(identity)
        if record["version"] == 2 and not values.tracking_turn_matches(record["binding"], identity["turn_id"]):
            _fail("binding_mismatch", "identity")
        adapter = record["binding"]["binding_source"]["adapter"]
        values.validate_source(observation["answer_source"], "answer_observation", adapter=adapter)
        if observation["answer_source"]["version"] != record["version"]:
            _fail("binding_mismatch", "identity")
        terminal = observation["terminal"]
        if terminal not in ("unknown", "in_progress", "completed", "failed", "interrupted"):
            _fail(reason="shape")
        if terminal == "unknown":
            if observation["terminal_source"] is not None:
                _fail(reason="shape")
        else:
            values.validate_source(observation["terminal_source"], "terminal_observation", adapter=adapter)
            if observation["terminal_source"]["version"] != record["version"]:
                _fail("binding_mismatch", "identity")
        return ordinal, identity

    def observe(self, slot, observation):
        """Accept one observation; duplicate bodies do not repeat publication."""
        if self._record(slot)["version"] == 2:
            return self._observe_tracking(slot, observation)
        with self._write_serial() as lease, ExitStack() as effect:
            record = self._record(slot)
            self.check_basis(record["basis"], slot, lease=lease)
            ordinal, identity = self._observation(record, observation)
            attempt = _attempt(record, ordinal)
            if (attempt["terminal"] in ("completed", "failed", "interrupted")
                    and observation["terminal"] != attempt["terminal"]):
                _fail("binding_mismatch", "conflict")
            if record["registration"]["state"] != "not_started":
                _fail("registration_unknown", "effect_unknown")
            if attempt["observation"] == "conflict":
                _fail("binding_mismatch", "conflict")
            effect.enter_context(self._qualified_effect(lease, ((slot, record["basis"], identity["reviewer_session_id"]),)))
            if attempt["source_identity"] is not None and attempt["source_identity"] != identity:
                return self._latch_conflict(lease, slot, ordinal)
            # A shape/privacy-unknown failure has no comparable body/hash.
            # Returning it does not call two unknown observations duplicates.
            if (attempt["observation"] == "complete" and attempt["failure"] is not None
                    and attempt["observed_digest"] is None):
                raise AnswerError(**self._error_kwargs(attempt["failure"]))
            decoded, failure, digest = None, None, None
            try:
                decoded = decode_answer(observation["answer_bytes"])
                digest = decoded.original_digest
            except AnswerError as error:
                failure, digest = error.failure, error.observed_digest
            if attempt["observed_digest"] is not None:
                if digest != attempt["observed_digest"]:
                    return self._latch_conflict(lease, slot, ordinal)
                if attempt["failure"] is not None:
                    raise AnswerError(**self._error_kwargs(attempt["failure"]))
            def observed(row):
                current = row["attempts"][ordinal]
                current.update(source_identity=deepcopy(identity), observation="complete", observed_digest=digest, failure=failure)
                if current["terminal"] not in ("completed", "failed", "interrupted"):
                    current.update(terminal=observation["terminal"], terminal_source=observation["terminal_source"])
                return row
            record = self.repository.update(lease, slot, observed)
            if failure is not None:
                raise AnswerError(**self._error_kwargs(failure), privacy_admissible=digest is not None, observed_digest=digest)
            publication = record["attempts"][ordinal]["publication"]
            if publication is not None:
                if publication["state"] != "saved":
                    # Read-only restart/repeated delivery never adopts residue.
                    _fail("save_unknown", "effect_unknown")
                self._readback(record, slot, ordinal, require_terminal=False)
                return record
            original = dict(path=self.original_paths[slot - 1], byte_length=len(decoded.raw), digest=decoded.original_digest,
                payload_start=decoded.payload_start, payload_length=decoded.payload_length, payload_digest=decoded.payload_digest)
            # A correction never overwrites the invalid initial answer (which
            # was not published). There is one accepted original path per slot.
            values._validate_original_with_answer(original, decoded)
            path = files.checked_path(self.repo, original["path"])
            self.check_basis(record["basis"], slot, lease=lease)
            def intent(row):
                row["attempts"][ordinal]["publication"] = dict(state="intent", original=original)
                return row
            record = self.repository.update(lease, slot, intent)
            try:
                self.check_basis(record["basis"], slot, lease=lease)
                # Privacy and the full original are revalidated immediately
                # before I/O; no transaction spans this operation.
                decode_answer(decoded.raw)
                files.write_exclusive(path, decoded.raw)
                if files.read_bounded(files.checked_path(self.repo, original["path"]), 262144) != decoded.raw:
                    _fail("save_unknown", "conflict")
                self.check_basis(record["basis"], slot, lease=lease)
                def saved(row):
                    row["attempts"][ordinal]["publication"]["state"] = "saved"
                    return row
                return self.repository.update(lease, slot, saved)
            except Exception:
                def uncertain(row):
                    row["attempts"][ordinal]["publication"]["state"] = "unknown"
                    return row
                self.repository.update(lease, slot, uncertain)
                _fail("save_unknown", "effect_unknown")

    def _observe_tracking(self, slot, observation):
        """Freeze the first valid completed result, independently of verdict."""
        with self._write_serial() as lease, ExitStack() as effect:
            record = self._record(slot)
            self.check_basis(record["basis"], slot, lease=lease)
            if record["tracking_state"] == "invalidated":
                _fail("binding_mismatch", "identity")
            if record["tracking_state"] == "frozen":
                # No later candidate, including a valid different verdict,
                # changes an accepted source or triggers another file effect.
                if record["binding"]["binding_source"]["adapter"] == values.WORKER_ADAPTER:
                    _, identity = self._observation(record, observation)
                    saved = record["attempts"][0]
                    if (identity != saved["source_identity"] or observation["terminal"] != saved["terminal"]
                            or "failure" in observation
                            or decode_answer(observation["answer_bytes"]).original_digest != saved["observed_digest"]):
                        _fail("binding_mismatch", "conflict")
                return record
            ordinal, identity = self._observation(record, observation)
            if record["registration"]["state"] != "not_started":
                _fail("registration_unknown", "effect_unknown")
            prior_failure = values.worker_terminal_failure(record)
            if prior_failure is not None:
                raise AnswerError(**self._error_kwargs(prior_failure))
            failure, decoded = observation.get("failure"), None
            if failure is None:
                try:
                    decoded = decode_answer(observation["answer_bytes"])
                except AnswerError as error:
                    failure = error.failure
            if failure is None and observation["terminal"] != "completed":
                failure = _failure(reason="incomplete")
            effect.enter_context(self._qualified_effect(lease, ((slot, record["basis"], identity["reviewer_session_id"]),)))
            if failure is not None:
                def rejected(row):
                    row["attempts"][0].update(turn_id=identity["turn_id"], source_identity=deepcopy(identity),
                        observation="complete", observed_digest=None, terminal=observation["terminal"],
                        terminal_source=observation["terminal_source"], publication=None, failure=failure)
                    return row
                self.check_basis(record["basis"], slot, lease=lease)
                self.repository.update(lease, slot, rejected)
                raise AnswerError(**self._error_kwargs(failure))
            original = dict(path=self.original_paths[slot - 1], byte_length=len(decoded.raw),
                digest=decoded.original_digest, payload_start=decoded.payload_start,
                payload_length=decoded.payload_length, payload_digest=decoded.payload_digest)
            values._validate_original_with_answer(original, decoded)
            path = files.checked_path(self.repo, original["path"])
            self.check_basis(record["basis"], slot, lease=lease)
            def freeze(row):
                row["tracking_state"] = "frozen"
                row["attempts"][0].update(turn_id=identity["turn_id"], source_identity=deepcopy(identity),
                    observation="complete", observed_digest=decoded.original_digest, terminal="completed",
                    terminal_source=observation["terminal_source"],
                    publication=dict(state="intent", original=original), failure=None)
                return row
            # Source, digest and publication intent commit together. A crash
            # cannot cause restart to choose a different final response.
            record = self.repository.update(lease, slot, freeze)
            try:
                self.check_basis(record["basis"], slot, lease=lease)
                decode_answer(decoded.raw)
                files.write_exclusive(path, decoded.raw)
                if files.read_bounded(files.checked_path(self.repo, original["path"]), 262144) != decoded.raw:
                    _fail("save_unknown", "conflict")
                self.check_basis(record["basis"], slot, lease=lease)
                def saved(row):
                    row["attempts"][0]["publication"]["state"] = "saved"
                    return row
                return self.repository.update(lease, slot, saved)
            except CollectionInvalidated:
                raise
            except Exception:
                def uncertain(row):
                    row["attempts"][0]["publication"]["state"] = "unknown"
                    return row
                self.repository.update(lease, slot, uncertain)
                _fail("save_unknown", "effect_unknown")

    def invalidate(self, slot):
        """Latch a proven obsolete tracking arm; transport failure is not proof."""
        with self._write_serial(check_material=False) as lease:
            record = self._record(slot)
            if record["version"] != 2:
                _fail("binding_mismatch", "identity")
            def change(row):
                row["tracking_state"] = "invalidated"
                return row
            return self.repository.update(lease, slot, change)

    @staticmethod
    def _error_kwargs(failure):
        return dict(classification=failure["class"], field=failure["field"], reason=failure["reason"])

    def _latch_conflict(self, lease, slot, ordinal):
        def change(row):
            row["attempts"][ordinal]["observation"] = "conflict"
            row["attempts"][ordinal]["failure"] = _failure("binding_mismatch", "conflict")
            return row
        self.repository.update(lease, slot, change)
        _fail("binding_mismatch", "conflict")

    def _readback(self, record, slot, ordinal, *, require_terminal=True):
        item = self._readback_item(record, slot, ordinal, require_terminal=require_terminal)
        return item.raw, item.metadata

    def _readback_item(self, record, slot, ordinal, *, require_terminal=True, historical=False):
        invalidated = record.get("tracking_state") == "invalidated"
        if invalidated and not historical:
            _fail("binding_mismatch", "identity")
        attempt = record["attempts"][ordinal]
        if attempt["publication"] is not None and attempt["publication"]["state"] != "saved":
            _fail("save_unknown", "effect_unknown")
        if attempt["failure"] is not None:
            raise AnswerError(**self._error_kwargs(attempt["failure"]))
        if (attempt["observation"] != "complete"
                or attempt["publication"] is None or attempt["publication"]["state"] != "saved"
                or require_terminal and attempt["terminal"] != "completed"):
            _fail(reason="incomplete")
        self._check_issued_binding(slot, record["binding"])
        original = attempt["publication"]["original"]
        if original["path"] != self.original_paths[slot - 1]:
            _fail("binding_mismatch", "identity")
        raw = files.read_bounded(files.checked_path(self.repo, original["path"], require_observed_git=historical), 262144)
        answer = values._decode_original(original, raw)
        correction = record["correction"]
        metadata = dict(basis=record["basis"], binding=record["binding"], attempt=ordinal,
            source_identity=attempt["source_identity"], original=original, answer_source=bound_answer_source(record["binding"]),
            terminal=attempt["terminal"], terminal_source=attempt["terminal_source"], correction_binding=None)
        if ordinal == 1:
            metadata["correction_binding"] = dict(intent_id=correction["intent_id"],
                initial_turn_id=record["binding"]["initial_turn_id"], correction_turn_id=correction["correction_turn_id"],
                source=correction["binding_source"])
        if require_terminal:
            values._validate_metadata_with_answer(metadata, answer)
        # Preserve framing key order while detaching the caller's saved record.
        from .review_answer_transport import CollectedItem
        historical_registration = None
        if historical:
            registration = record["registration"]
            historical_registration = (registration["state"], registration["submission_digest"], registration["receipt_id"])
        return CollectedItem(slot, raw, deepcopy(metadata), answer, historical_registration)

    def readback(self, slot, *, require_terminal=True):
        """Confirm exact saved bytes; hook-only reads preserve pending terminal facts."""
        item = self._confirmed_readback(slot, require_terminal=require_terminal)
        return item.raw, item.metadata

    def readback_item(self, slot):
        """Lend decoded bytes from this fresh completed-original observation."""
        return self._confirmed_readback(slot, require_terminal=True)

    def readback_items(self, slots, *, historical=False):
        """Read one complete source group between two fresh admissions.

        A batch shares no success with the next read. Records, original bytes
        and Packet admission are all confirmed again after physical I/O.
        """
        from .review_answer_handoff import check_collection_bases
        selected = tuple(slots)
        before = self.repository.read()
        if (not selected or len(set(selected)) != len(selected)
                or len(before) != len(self.original_paths)
                or any(type(slot) is not int or not 1 <= slot <= len(before) for slot in selected)):
            _fail("binding_mismatch", "identity")
        entries = tuple((self, before[slot - 1]["basis"], slot) for slot in selected)
        check_collection_bases(entries, persist_invalidation=False, historical=historical,
                               inventory=(self, before))
        items = tuple(self._readback_item(before[slot - 1], slot, _ordinal(before[slot - 1]), historical=historical)
                      for slot in selected)
        check_collection_bases(entries, persist_invalidation=False, historical=historical)
        if self.repository.read() != before:
            _fail("binding_mismatch", "conflict")
        for item in items:
            path = files.checked_path(self.repo, item.metadata["original"]["path"], require_observed_git=historical)
            if files.read_bounded(path, 262144) != item.raw:
                _fail("save_unknown", "conflict")
        return items

    def _confirmed_readback(self, slot, *, require_terminal):
        record = self._record(slot)
        self.check_basis(record["basis"], slot, persist_invalidation=False)
        ordinal = _ordinal(record)
        result = self._readback_item(record, slot, ordinal, require_terminal=require_terminal)
        self.check_basis(record["basis"], slot, persist_invalidation=False)
        if self._record(slot) != record:
            _fail("binding_mismatch", "conflict")
        # The helper's subsequent framing performs the second whole-batch
        # confirmation. This last local comparison closes this read's I/O.
        original = record["attempts"][ordinal]["publication"]["original"]
        if files.read_bounded(files.checked_path(self.repo, original["path"]), 262144) != result.raw:
            _fail("save_unknown", "conflict")
        return result

    def reconcile_publication(self, slot):
        """Explicit recovery only: adopt exact complete residue, never rewrite."""
        with self._write_serial() as lease, ExitStack() as effect:
            record = self._record(slot)
            self.check_basis(record["basis"], slot, lease=lease)
            ordinal = _ordinal(record)
            attempt = record["attempts"][ordinal]
            if (attempt["publication"] is None or attempt["publication"]["state"] not in ("intent", "unknown")
                    or attempt["observed_digest"] is None or attempt["failure"] is not None):
                _fail("save_unknown", "effect_unknown")
            original = attempt["publication"]["original"]
            if original["path"] != self.original_paths[slot - 1]:
                _fail("binding_mismatch", "identity")
            reviewer = record["binding"]["reviewer_session_id"]
            effect.enter_context(self._qualified_effect(lease, ((slot, record["basis"], reviewer),)))
            try:
                raw = files.read_bounded(files.checked_path(self.repo, original["path"]), 262144)
                values.validate_original(original, raw)
            except Exception:
                # Missing, partial, changed or unsafe residue does not settle
                # the saved effect and never authorizes a new publication.
                _fail("save_unknown", "effect_unknown")
            self.check_basis(record["basis"], slot, lease=lease)
            def change(row):
                row["attempts"][ordinal]["publication"]["state"] = "saved"
                return row
            try:
                return self.repository.update(lease, slot, change)
            except Exception:
                _fail("save_unknown", "effect_unknown")

    def recover(self, slot, host, *, explicit_recovery=False, require_terminal=True):
        """Recover one exact source; only the parent may reconcile saved intent."""
        record = self._record(slot)
        self.check_basis(record["basis"], slot)
        if record["version"] == 2:
            return self._recover_tracking(slot, record, host, explicit_recovery=explicit_recovery,
                                          allow_pending=require_terminal is False)
        if record["binding"] is None:
            _fail("binding_mismatch", "identity")
        ordinal = _ordinal(record)
        attempt = record["attempts"][ordinal]
        if attempt["publication"] is not None and attempt["publication"]["state"] != "saved":
            # An unresolved save precedes stored failures, just as in readback.
            # A conflict must remain latched and cannot authorize reconciliation.
            if explicit_recovery is not True or attempt["failure"] is not None:
                _fail("save_unknown", "effect_unknown")
            record = self.reconcile_publication(slot)
            attempt = record["attempts"][ordinal]
        if attempt["observation"] in ("complete", "conflict") and attempt["failure"] is not None:
            raise AnswerError(**self._error_kwargs(attempt["failure"]),
                privacy_admissible=attempt["observed_digest"] is not None,
                observed_digest=attempt["observed_digest"])
        if attempt["publication"] is not None:
            if (require_terminal and attempt["publication"]["state"] == "saved"
                    and attempt["terminal"] in ("unknown", "in_progress")):
                terminal = host.observe_terminal(basis_digest=values.basis_digest(record["basis"]), slot=slot,
                    attempt=ordinal, reviewer_session_id=record["binding"]["reviewer_session_id"],
                    turn_id=attempt["turn_id"])
                self.observe_terminal(slot, terminal)
            return self.readback(slot, require_terminal=require_terminal)
        identity = attempt["source_identity"]
        try:
            observed = host.observe_answer(basis_digest=values.basis_digest(record["basis"]), slot=slot, attempt=ordinal,
                reviewer_session_id=record["binding"]["reviewer_session_id"], turn_id=attempt["turn_id"],
                expected_message_id=identity["message_id"] if identity else None)
        except Exception as error:
            failure = error.failure if isinstance(error, AnswerError) else _failure(reason="transport_unavailable")
            # Persist only a fixed failure fact, never a rejected host body or
            # a hash of incomplete/shape-unknown content. This is not a retry.
            with self._write_serial() as lease:
                current = self._record(slot)
                self.check_basis(current["basis"], slot, lease=lease)
                if (_ordinal(current) == ordinal and current["binding"] == record["binding"]
                        and current["attempts"][ordinal]["observation"] in ("missing", "unavailable")
                        and current["registration"]["state"] == "not_started"):
                    def unavailable(row):
                        row["attempts"][ordinal].update(observation="unavailable", failure=failure)
                        return row
                    reviewer = current["binding"]["reviewer_session_id"]
                    with self._qualified_effect(lease, ((slot, current["basis"], reviewer),)):
                        self.repository.update(lease, slot, unavailable)
            raise AnswerError(**self._error_kwargs(failure)) from None
        self.observe(slot, observed)
        return self.readback(slot, require_terminal=require_terminal)

    def _confirm_tracking_pending(self, slot, record, pending):
        # The host read ran outside the lease. A pending response must not hide
        # a changed selection, an invalidation or a concurrent publication.
        with self._write_serial() as lease:
            current = self._record(slot)
            self.check_basis(record["basis"], slot, lease=lease)
            if current["basis"] != record["basis"] or current["binding"] != record["binding"]:
                _fail("binding_mismatch", "conflict")
            publication = current["attempts"][0]["publication"]
            if publication is not None:
                if publication["state"] != "saved":
                    _fail("save_unknown", "effect_unknown")
                return self.readback(slot)
            if current != record:
                _fail("binding_mismatch", "conflict")
            if (current["tracking_state"] != "watching"
                    or current["registration"]["state"] != "not_started"
                    or pending.reviewer_session_id != current["binding"]["reviewer_session_id"]):
                _fail("binding_mismatch", "identity")
            values.session(pending.turn_id)
            if not values.tracking_turn_matches(current["binding"], pending.turn_id):
                _fail("binding_mismatch", "identity")
            # No answer bytes/digest, failure overwrite, terminal claim or write.
            return pending

    def _recover_tracking(self, slot, record, host, *, explicit_recovery=False, allow_pending=False):
        if record["binding"] is None or record["tracking_state"] == "invalidated":
            _fail("binding_mismatch", "identity")
        attempt = record["attempts"][0]
        if record["tracking_state"] == "frozen":
            if attempt["publication"]["state"] != "saved":
                if explicit_recovery is not True:
                    _fail("save_unknown", "effect_unknown")
                self.reconcile_publication(slot)
            return self.readback(slot)
        if record["binding"]["binding_source"]["adapter"] == values.WORKER_ADAPTER:
            # The launching worker observes the exact issued turn. Parent and
            # hook recovery cannot substitute the latest turn of that chat.
            failure = values.worker_terminal_failure(record)
            if failure is not None:
                raise AnswerError(**self._error_kwargs(failure))
            _fail(reason="observer_unavailable")
        tracking = record["binding"]["tracking"]
        try:
            observed = host.observe_latest_answer(basis_digest=values.basis_digest(record["basis"]),
                slot=slot, reviewer_session_id=record["binding"]["reviewer_session_id"],
                boundary_turn_id=tracking["boundary_turn_id"], boundary=tracking["boundary"])
        except Exception as error:
            if allow_pending and type(error) is AnswerTurnInProgress:
                return self._confirm_tracking_pending(slot, record, error)
            failure = error.failure if isinstance(error, AnswerError) else _failure(reason="transport_unavailable")
            with self._write_serial() as lease:
                current = self._record(slot)
                self.check_basis(current["basis"], slot, lease=lease)
                if (current["tracking_state"] == "watching" and current["binding"] == record["binding"]
                        and current["registration"]["state"] == "not_started"):
                    def unavailable(row):
                        row["attempts"][0].update(observation="unavailable", failure=failure)
                        return row
                    reviewer = current["binding"]["reviewer_session_id"]
                    with self._qualified_effect(lease, ((slot, current["basis"], reviewer),)):
                        self.repository.update(lease, slot, unavailable)
            raise AnswerError(**self._error_kwargs(failure)) from None
        self.observe(slot, observed)
        return self.readback(slot)

    def observe_terminal(self, slot, observation):
        with self._write_serial() as lease:
            record = self._record(slot)
            self.check_basis(record["basis"], slot, lease=lease)
            ordinal = _ordinal(record)
            attempt = record["attempts"][ordinal]
            if (type(observation) is not dict or set(observation) != {"reviewer_session_id", "turn_id", "terminal", "terminal_source"}
                    or record["binding"] is None or observation["reviewer_session_id"] != record["binding"]["reviewer_session_id"]
                    or observation["turn_id"] != attempt["turn_id"]):
                _fail("binding_mismatch", "identity")
            if attempt["terminal"] in ("completed", "failed", "interrupted"):
                if observation["terminal"] != attempt["terminal"]:
                    _fail("binding_mismatch", "conflict")
                return record
            def change(row):
                row["attempts"][ordinal].update(terminal=observation["terminal"], terminal_source=observation["terminal_source"])
                return row
            reviewer = record["binding"]["reviewer_session_id"]
            with self._qualified_effect(lease, ((slot, record["basis"], reviewer),)):
                return self.repository.update(lease, slot, change)

    def correction(self, slot, host, *, observer=None):
        """Reserve one format correction; a possible send is never repeated."""
        with self._write_serial() as lease:
            record = self._record(slot)
            self.check_basis(record["basis"], slot, lease=lease)
            if record["version"] != 1:
                _fail(reason="shape")
            if record["correction"] is not None:
                return record
            initial = record["attempts"][0]
            if (record["registration"]["state"] != "not_started" or initial["failure"] is None
                    or initial["failure"]["class"] != "format_invalid" or initial["observed_digest"] is None):
                _fail(reason="shape")
            intent = dict(intent_id="tg_review_correction_" + uuid4().hex[:16],
                initial_source_identity=initial["source_identity"], initial_digest=initial["observed_digest"],
                effect="not_sent", correction_turn_id=None, binding_source=None, failure=None)
            def reserve(row):
                row["correction"] = intent
                return row
            record = self.repository.update(lease, slot, reserve)
        try:
            observed = observer is not None and observer(record) is True
        except Exception:
            observed = False
        with self._write_serial() as lease:
            current = self._record(slot)
            if current != record:
                return current
            try:
                if not observed:
                    _fail(reason="observer_unavailable")
                self.check_basis(record["basis"], slot, lease=lease)
            except Exception:
                def unavailable(row):
                    row["correction"]["failure"] = _failure(reason="observer_unavailable")
                    return row
                return self.repository.update(lease, slot, unavailable)
            def dispatched(row):
                row["correction"]["effect"] = "unknown"
                return row
            record = self.repository.update(lease, slot, dispatched)
        try:
            result = host.send_correction(basis_digest=values.basis_digest(record["basis"]), slot=slot,
                initial_turn_id=record["binding"]["initial_turn_id"], correction_intent_id=intent["intent_id"],
                diagnostic=initial["failure"])
        except Exception:
            return record
        if type(result) is not dict or set(result) != {"effect", "correction_turn_id", "source"}:
            return record
        # A known refusal still consumes this correction opportunity.
        effect = result["effect"]
        if effect not in ("accepted", "failed", "unknown", "not_sent"):
            return record
        with self._write_serial(check_material=False) as lease:
            current = self._record(slot)
            if current != record:
                return current
            def settled(row):
                correction = row["correction"]
                correction.update(effect=effect, correction_turn_id=result["correction_turn_id"], binding_source=result["source"])
                if effect in ("not_sent", "failed", "unknown"):
                    correction["failure"] = _failure(reason="effect_unknown" if effect == "unknown" else "transport_unavailable")
                if effect == "accepted" and result["correction_turn_id"] is not None:
                    row["attempts"].append(dict(ordinal=1, turn_id=result["correction_turn_id"], source_identity=None,
                        observation="missing", observed_digest=None, terminal="unknown", terminal_source=None,
                        publication=None, failure=None))
                return row
            # A malformed acknowledgement after a possible send must retain
            # the durable unknown intent, not invent a binding or retry.
            try:
                candidate = settled(deepcopy(record))
                values.validate_record(candidate)
            except AnswerError:
                return record
            return self.repository.update(lease, slot, lambda _row: candidate)

    def mark_registration(self, slots, submission_digest):
        with self._write_serial() as lease:
            return self.mark_registration_locked(lease, slots, submission_digest)

    def mark_registration_locked(self, lease, slots, submission_digest, *, replacements=None):
        """Save admitted source-slot intent before core I/O.

        Continuations may capture a subset of an older source store. The
        composer/core own the complete consumer inventory across source stores.
        """
        records = self.repository.read()
        slots = tuple(slots)
        if (not slots or any(type(slot) is not int or not 1 <= slot <= len(records) for slot in slots)
                or slots != tuple(sorted(set(slots)))):
            _fail("binding_mismatch", "identity")
        for slot in slots:
            record = records[slot - 1]
            self.check_basis(record["basis"], slot, lease=lease)
            self._readback(record, slot, _ordinal(record))
            if record["registration"]["state"] != "not_started" and (not replacements or slot not in replacements):
                _fail("registration_unknown", "effect_unknown")
        def dispatched(slot):
            def change(row):
                if row["registration"]["state"] != "not_started":
                    row.setdefault("retired_registrations", []).append(dict(
                        continuation_id=replacements[slot], registration=dict(row["registration"])))
                row["registration"] = dict(state="dispatched", submission_digest=submission_digest, receipt_id=None)
                return row
            return change
        return self.repository.update_many(lease, {slot: dispatched(slot) for slot in slots})

    @contextmanager
    def admission(self, slots=None):
        """Compatibility projection of the same source admission."""
        with self.admission_items(slots) as (lease, items):
            yield lease, tuple((item.raw, item.metadata) for item in items)

    @contextmanager
    def admission_items(self, slots=None):
        """Finish all I/O before yielding frozen inputs for the core writer.

        Write callers already hold the Task fence. Never acquire a
        preparation/request/finalization lease beneath the collection lease.
        """
        with self.repository.serial_snapshot() as (lease, records):
            selected = tuple(range(1, len(records) + 1)) if slots is None else tuple(slots)
            if (not selected or len(set(selected)) != len(selected)
                    or len(records) != len(self.original_paths)
                    or any(type(slot) is not int or not 1 <= slot <= len(records) for slot in selected)):
                _fail("binding_mismatch", "identity")
            from .review_answer_handoff import check_collection_bases
            entries = tuple((self, records[slot - 1]["basis"], slot) for slot in selected)
            check_collection_bases(entries, persist_invalidation=False, inventory=(self, records))
            results = tuple(self._readback_item(records[slot - 1], slot, _ordinal(records[slot - 1]))
                            for slot in selected)
            if self.repository.read() != records:
                _fail("binding_mismatch", "conflict")
            yield lease, results

    def confirm_registration(self, slot, submission_digest, receipt_id):
        """Caller supplies an exact public successful response/reconciliation."""
        with self._write_serial(check_material=False) as lease:
            return self.confirm_registration_locked(lease, slot, submission_digest, receipt_id)

    def confirm_registration_locked(self, lease, slot, submission_digest, receipt_id):
        record = self._record(slot)
        if (record["registration"]["state"] not in ("dispatched", "unknown", "registered")
                or record["registration"]["submission_digest"] != submission_digest):
            _fail("registration_unknown", "effect_unknown")
        def confirmed(row):
            row["registration"].update(state="registered", receipt_id=receipt_id)
            return row
        return self.repository.update(lease, slot, confirmed)

    def unknown_registration_locked(self, lease, slots, submission_digest):
        def uncertain(row):
            if (row["registration"]["state"] not in ("dispatched", "unknown")
                    or row["registration"]["submission_digest"] != submission_digest):
                _fail("registration_unknown", "effect_unknown")
            row["registration"]["state"] = "unknown"
            return row
        return self.repository.update_many(lease, {slot: uncertain for slot in slots})
