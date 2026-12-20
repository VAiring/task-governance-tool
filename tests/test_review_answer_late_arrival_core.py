"""Atomic native checks for the late-initial transport admission."""
import copy
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import sqlite3
import unittest
from unittest import mock

from tests.review_answer_fixture_support import review_fixture
from tests.test_delegated_registration_history import observed_collected_originals
from tests.test_review_evidence import receipt_add
from tests.verification_receipt_test_support import set_target
from task_governance_tool import storage, review_continuation as cv
from task_governance_tool import review_continuation_repository as cr
from task_governance_tool import review_answer_values as av
from task_governance_tool import review_collected_results as results
from task_governance_tool import review_session_transport as legacy
from task_governance_tool.delegated_registration_history import observe_original_registrations
from task_governance_tool.review_answer_repository import read_continuation_dispatch, read_registration
from task_governance_tool.review_answer_transport import (
    CollectedItem, LegacyItem, InitialOriginal, frame_collected_submission,
    decode_collected_submission,
)
from task_governance_tool.review_handoff_originals import IssuedOriginal
from task_governance_tool.task_values import TaskValidationError
from task_governance_tool.reviews import ReviewEvidenceError


class LateInitialCoreTests(unittest.TestCase):
    def setUp(self):
        self.fx = self.enterContext(review_fixture(schema_version=31))

    def prepare(self, actor, *, previous=None, prior=None):
        metadata, _ = self.fx.metadata()
        with closing(storage.connect_initialized(self.fx.target)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            record = cr.admit_locked(connection, basis=self.fx.basis,
                preparation_id=metadata["basis"]["preparation_id"], route="manual",
                selected=(cv.SelectedReviewer(actor, "reassess" if prior else "supplement", prior,
                                              "Complete assigned review"),),
                caller=self.fx.caller,
                retirement=cv.RetirementProof(previous.continuation_id,
                    cv.basis_digest(self.fx.basis), None, None) if previous else None)
            return cr.advance_prepared_locked(connection, record, self.fx.caller)

    def batch(self, *, previous=None, legacy_initial=False):
        metadata, answer = self.fx.metadata()
        record = self.prepare(metadata["source_identity"]["reviewer_session_id"], previous=previous)
        context = dict(continuation_id=record.continuation_id, sequence=record.sequence,
                       selection_digest=cv.selection_digest(record.selected))
        metadata["basis"]["continuation"] = context
        metadata["binding"]["basis_digest"] = av.basis_digest(metadata["basis"])
        selected = CollectedItem(1, answer.raw, metadata, answer)
        late_meta, late_answer = self.fx.metadata(2)
        late_meta["original"]["path"] = "reviews/initial-2.json"
        if legacy_initial:
            actor = late_meta["source_identity"]["reviewer_session_id"]
            raw, sidecar = self.fx.original(actor)
            late = LegacyItem(2, raw, "sha256:" + sha256(
                json.dumps(self.fx.packet).encode()).hexdigest(), sidecar,
                legacy.validate_metadata(sidecar, raw))
            reference = InitialOriginal(actor, "sha256:" + late.session_binding.original_result_digest,
                                        "sha256:" + legacy.metadata_digest(sidecar))
        else:
            late = CollectedItem(2, late_answer.raw, late_meta, late_answer)
            reference = InitialOriginal(late.session_binding.session_id,
                late_meta["original"]["digest"], av.metadata_digest(late_meta))
        raw = frame_collected_submission(record.preparation_id, (selected, late),
                                        continuation=context, retained_originals=(reference,))
        return record, decode_collected_submission(raw)

    def register(self, batch):
        with closing(storage.connect_initialized(self.fx.target)) as connection, connection:
            return results.add_collected_review_results(connection, self.fx.target.project,
                self.fx.task_id, batch, caller=self.fx.caller, database_target=self.fx.target)

    def snapshot(self):
        with closing(storage.connect_initialized(self.fx.target)) as connection:
            tables = ("review_receipts", "review_findings", "review_collection_sources",
                      "review_collection_dispatches", "review_collection_dispatch_entries")
            return {table: connection.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                    for table in tables}

    def test_dispatch_failure_rolls_back_all_receipts_sources_and_consumer_state(self):
        record, batch = self.batch()
        before = self.snapshot()
        with mock.patch.object(results, "record_dispatch_locked", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.register(batch)
        self.assertEqual(self.snapshot(), before)
        with closing(storage.connect_initialized(self.fx.target)) as connection:
            current = cr.read_continuations(connection, project_id=self.fx.basis["project_id"],
                                           task_id=self.fx.task_id)
            self.assertEqual(current, (record,))
        registered = self.register(batch)
        self.assertIsNone(registered["review_gate"]["blocking_code"])
        again = self.register(batch)
        self.assertEqual([r["receipt"]["review_receipt_id"] for r in again["receipts"]],
                         [r["receipt"]["review_receipt_id"] for r in registered["receipts"]])

    def test_initial_legacy_source_registers_without_synthetic_capture(self):
        record, batch = self.batch(legacy_initial=True)
        registered = self.register(batch)
        self.assertIsNone(registered["review_gate"]["blocking_code"])
        with closing(storage.connect_initialized(self.fx.target)) as connection:
            current = cr.read_continuations(connection, project_id=self.fx.basis["project_id"],
                                           task_id=self.fx.task_id)[-1]
            dispatch = read_continuation_dispatch(connection, current)
            self.assertEqual([r["protocol"] for r in dispatch["entries"]],
                             ["review-answer-v1", "legacy-review-result-v1"])
            self.assertEqual(cr.read_retained_originals(connection, record.continuation_id), ())
            nodes = cr.read_judgments(connection, basis=self.fx.basis)
            initial = next(row for row in nodes if row.session_id == batch.items[1].session_binding.session_id)
            self.assertIsNone(initial.continuation_id)

    def test_history_requires_canonical_late_initial_order_without_finalization_journal(self):
        record, batch = self.batch()
        metadata, answer = self.fx.metadata(3)
        metadata["original"]["path"] = "reviews/initial-3.json"
        late = CollectedItem(3, answer.raw, metadata, answer)
        reference = InitialOriginal(late.session_binding.session_id, metadata["original"]["digest"], av.metadata_digest(metadata))
        retained = (*batch.retained_originals, reference)
        selected, earlier = batch.items
        with self.assertRaises(ReviewEvidenceError) as reversed_input:
            frame_collected_submission(record.preparation_id,
                (selected, replace(late, slot=2), replace(earlier, slot=3)),
                continuation=batch.continuation, retained_originals=retained)
        self.assertEqual(reversed_input.exception.code, "binding_mismatch")
        raw = frame_collected_submission(record.preparation_id, (*batch.items, late),
            continuation=batch.continuation, retained_originals=retained)
        batch = decode_collected_submission(raw)
        registered = self.register(batch)
        ids = {row["receipt"]["review_receipt_id"] for row in registered["receipts"]}
        self.assertEqual(len(ids), 3)
        key = {name: self.fx.basis[name] for name in ("project_id", "task_id")}
        generation = self.fx.basis["target_generation"]
        selector = dict(preparation_id=batch.preparation_id, submission_digest=batch.submission_digest)
        proof = observed_collected_originals(selected.metadata, earlier.metadata, late.metadata)
        continued = {record.continuation_id: proof[record.continuation_id]}
        initial = replace(proof[None], result_paths=("reviews/initial-1.json", *proof[None].result_paths),
                          originals=(IssuedOriginal("conflict"), *proof[None].originals))
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
                native = read_registration(source, **key, **selector)
                observed = observe_original_registrations(source, *key.values(), generation,
                    continued_originals=continued, collected_initial=initial)
                saved = continued[record.continuation_id]
                selected_original, = saved.originals
                invalidated = replace(saved, originals=(replace(selected_original,
                    historical_registration=("registered", batch.submission_digest, native["entries"][0]["receipt_id"])),))
                retained = observe_original_registrations(source, *key.values(), generation,
                    continued_originals={record.continuation_id: invalidated}, collected_initial=initial)
                unregistered = replace(saved, originals=(replace(selected_original,
                    historical_registration=("not_started", None, None)),))
                unsettled = observe_original_registrations(source, *key.values(), generation,
                    continued_originals={record.continuation_id: unregistered}, collected_initial=initial)
                absent = replace(initial, originals=(*initial.originals[:2], IssuedOriginal("conflict")))
                missing = observe_original_registrations(source, *key.values(), generation,
                    continued_originals=continued, collected_initial=absent)
                source.backup(restored)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual(set(observed.rounds[-1].receipt_ids), ids)
            self.assertEqual(retained, observed)
            self.assertEqual((unsettled.state, unsettled.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual(set(unsettled.native_receipt_ids), ids)
            self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual(set(missing.native_receipt_ids), ids)
            self.assertEqual(native["status"], "recorded")
            entries = native["entries"]
            entries[1], entries[2] = dict(entries[2], slot=2), dict(entries[1], slot=3)
            triggers = restored.execute("""SELECT name FROM sqlite_schema WHERE type='trigger'
                AND tbl_name IN ('review_collection_dispatches', 'review_collection_dispatch_entries')""")
            for row in triggers.fetchall():
                identifier = row["name"].replace('"', '""')
                restored.execute(f'DROP TRIGGER "{identifier}"')

            def canonical(value):
                return json.dumps(value, separators=(",", ":"), sort_keys=True)

            restored.execute("""UPDATE review_collection_dispatches SET inventory_json=?
                WHERE preparation_id=? AND submission_digest=?""", (canonical(entries), *selector.values()))
            restored.execute("""DELETE FROM review_collection_dispatch_entries
                WHERE preparation_id=? AND submission_digest=? AND slot IN (2, 3)""", tuple(selector.values()))
            restored.executemany("""INSERT INTO review_collection_dispatch_entries
                (preparation_id,submission_digest,slot,review_receipt_id,entry_json) VALUES (?,?,?,?,?)""",
                [(*selector.values(), item["slot"], item["receipt_id"], canonical(item)) for item in entries[1:]])
            restored.commit()
            restored.execute("PRAGMA query_only=ON")
            changes = restored.total_changes
            self.assertEqual(read_registration(restored, **key, **selector)["status"], "recorded")
            wrong = observe_original_registrations(restored, *key.values(), generation,
                continued_originals=continued, collected_initial=initial)
            self.assertEqual((wrong.state, wrong.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual(wrong.rounds[-1].receipt_ids, ())
            self.assertEqual(set(wrong.native_receipt_ids), ids)
            self.assertEqual(restored.total_changes, changes)

    def test_continued_dispatch_requires_all_original_slots_without_finalization_journal(self):
        record, batch = self.batch()
        selected, late = batch.items
        ids = tuple(row["receipt"]["review_receipt_id"] for row in self.register(batch)["receipts"])
        healthy, missing = ids
        key = {name: self.fx.basis[name] for name in ("project_id", "task_id")}
        generation = self.fx.basis["target_generation"]
        selector = dict(preparation_id=batch.preparation_id, submission_digest=batch.submission_digest)
        proof = observed_collected_originals(selected.metadata, late.metadata)
        observed = dict(continued_originals={record.continuation_id: proof[record.continuation_id]},
                        collected_initial=replace(proof[None], result_paths=("reviews/initial-1.json", *proof[None].result_paths),
                            originals=(IssuedOriginal("conflict"), *proof[None].originals)))
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
                dispatch = read_registration(source, **key, **selector)
                complete = observe_original_registrations(source, *key.values(), generation, **observed)
                source.backup(restored)
            self.assertEqual(complete.state, "recorded", complete)
            self.assertEqual(complete.rounds[-1].receipt_ids, ids)
            tables = ("review_collection_dispatches", "review_collection_dispatch_entries", "review_collection_sources",
                      "review_receipts", "review_receipt_sessions", "review_receipt_judgments", "evidence_references")
            for row in restored.execute("SELECT name FROM sqlite_schema WHERE type='trigger' AND tbl_name IN (?,?,?,?,?,?,?)",
                                        tables).fetchall():
                identifier = row["name"].replace('"', '""')
                restored.execute(f'DROP TRIGGER "{identifier}"')
            for table in tables[1:-1]:
                restored.execute(f"DELETE FROM {table} WHERE review_receipt_id=?", (missing,))
            restored.execute("DELETE FROM evidence_references WHERE source_kind='review_receipt' AND source_id=?", (missing,))
            restored.execute("UPDATE review_collection_dispatches SET inventory_json=? WHERE preparation_id=? AND submission_digest=?",
                             (json.dumps(dispatch["entries"][:1], sort_keys=True, separators=(",", ":")), *selector.values()))
            restored.commit()
            restored.execute("PRAGMA query_only=ON")
            changes = restored.total_changes
            self.assertEqual(read_registration(restored, **key, **selector)["status"], "recorded")
            partial = observe_original_registrations(restored, *key.values(), generation, **observed)
            self.assertEqual((partial.state, partial.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual(partial.native_receipt_ids, (healthy,))
            self.assertEqual(partial.rounds[-1].receipt_ids, ())
            self.assertEqual(restored.total_changes, changes)

    def test_unbound_receipt_remains_effective_without_filling_an_issued_slot(self):
        retained = receipt_add(self.fx.db, self.fx.repo, self.fx.task_id, "unselected-judgment")
        self.assertEqual(retained.returncode, 0, retained.stdout)
        retained_id = json.loads(retained.stdout)["data"]["receipt"]["review_receipt_id"]
        record, prepared = self.batch()
        selected, late = prepared.items
        raw = frame_collected_submission(record.preparation_id, (selected,), continuation=prepared.continuation,
                                         retained_receipt_ids=(retained_id,))
        registered = self.register(decode_collected_submission(raw))
        self.assertTrue(registered["review_gate"]["satisfied"])
        inserted, = (row["receipt"]["review_receipt_id"] for row in registered["receipts"])
        proof = observed_collected_originals(selected.metadata, late.metadata)
        initial = replace(proof[None], result_paths=("reviews/initial-1.json", *proof[None].result_paths),
                          originals=(IssuedOriginal("conflict"), *proof[None].originals))
        key = tuple(self.fx.basis[name] for name in ("project_id", "task_id", "target_generation"))
        with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
            covered = observe_original_registrations(source, *key, continued_originals={record.continuation_id:
                proof[record.continuation_id]}, collected_initial=initial)
        self.assertEqual((covered.state, covered.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual((covered.rounds[-1].state, covered.rounds[-1].receipt_ids), ("unresolved", ()))
        self.assertEqual(set(covered.native_receipt_ids), {inserted, retained_id})
        self.assertEqual(dict(covered.effective_results), dict.fromkeys((inserted, retained_id), "pass"))
        self.assertFalse(covered.initial_results)

    def follow_up(self, prior, retained):
        metadata, answer = self.fx.metadata(1)
        actor = metadata["source_identity"]["reviewer_session_id"]
        record = self.prepare(actor, prior=prior)
        context = dict(continuation_id=record.continuation_id, sequence=record.sequence,
                       selection_digest=cv.selection_digest(record.selected))
        turn = "20000000-0000-4000-8000-000000000099"
        metadata["basis"]["continuation"] = context
        metadata["binding"].update(basis_digest=av.basis_digest(metadata["basis"]), initial_turn_id=turn)
        metadata["source_identity"].update(turn_id=turn, message_id="reassessment-answer")
        metadata["original"]["path"] = "reviews/reassessment-a.json"
        item = CollectedItem(1, answer.raw, metadata, answer)
        raw = frame_collected_submission(record.preparation_id, (item,), continuation=context, retained_receipt_ids=(retained,))
        registered = self.register(decode_collected_submission(raw))
        (current,) = (row["receipt"]["review_receipt_id"] for row in registered["receipts"])
        self.assertTrue(registered["review_gate"]["satisfied"])
        return record, metadata, current

    def test_bound_initial_head_fills_its_issued_slot_before_a_continuation(self):
        items = []
        for slot in (1, 2):
            metadata, answer = self.fx.metadata(slot)
            metadata["original"]["path"] = f"reviews/initial-{slot}.json"
            items.append(CollectedItem(slot, answer.raw, metadata, answer))
        initial_batch = decode_collected_submission(frame_collected_submission(items[0].metadata["basis"]["preparation_id"], items))
        original = tuple(row["receipt"]["review_receipt_id"] for row in self.register(initial_batch)["receipts"])
        record, metadata, current = self.follow_up(*original)
        proof = observed_collected_originals(*(item.metadata for item in items), metadata)
        key = tuple(self.fx.basis[name] for name in ("project_id", "task_id", "target_generation"))
        with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
            state = observe_original_registrations(source, *key, collected_initial=proof[None],
                continued_originals={record.continuation_id: proof[record.continuation_id]})
        self.assertEqual(state.state, "recorded", state)
        self.assertEqual(tuple(row.receipt_ids for row in state.rounds), (original, (current,)))
        self.assertEqual(set(state.native_receipt_ids), {*original, current})

    def test_bound_head_from_earlier_continuation_fills_its_issued_slot(self):
        previous, batch = self.batch()
        original = tuple(row["receipt"]["review_receipt_id"] for row in self.register(batch)["receipts"])
        record, metadata, current = self.follow_up(*original)
        proof = observed_collected_originals(*(item.metadata for item in batch.items), metadata)
        initial = proof.pop(None)
        # The prior continuation's late original supplies its authentic initial
        # slot even when the separate initial round never registered.
        initial = replace(initial, result_paths=("reviews/initial-1.json", *initial.result_paths),
                          originals=(IssuedOriginal("conflict"), *initial.originals))
        key = tuple(self.fx.basis[name] for name in ("project_id", "task_id", "target_generation"))
        with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
            state = observe_original_registrations(source, *key, collected_initial=initial, continued_originals=proof)
        self.assertEqual(state.state, "recorded", state)
        self.assertEqual(state.rounds[1].continuation_id, previous.continuation_id)
        self.assertEqual(tuple(row.receipt_ids for row in state.rounds), ((), original, (current,)))
        self.assertEqual(set(state.native_receipt_ids), {*original, current})

    def test_restored_mixed_entry_cannot_claim_a_different_submission_digest(self):
        _, batch = self.batch(legacy_initial=True)
        self.register(batch)
        key = {name: self.fx.basis[name] for name in ("project_id", "task_id")}
        selector = dict(preparation_id=batch.preparation_id, submission_digest=batch.submission_digest)
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
                current = cr.read_continuations(source, **key)[-1]
                inventory = read_registration(source, **key, **selector)
                source.backup(restored)
            self.assertEqual(inventory["status"], "recorded")
            entries = inventory["entries"]
            late = entries[-1]
            self.assertEqual(late["protocol"], "legacy-review-result-v1")
            # Model a restore in which both JSON inventories agree, including
            # the false digest. Keep the real dispatch keys and source rows.
            triggers = restored.execute("""SELECT name FROM sqlite_schema
                WHERE type='trigger' AND tbl_name IN ('review_collection_dispatches', 'review_collection_dispatch_entries')""")
            for row in triggers.fetchall():
                identifier = row["name"].replace('"', '""')
                restored.execute(f'DROP TRIGGER "{identifier}"')
            late["submission_digest"] = "sha256:" + "f" * 64
            restored.execute("""UPDATE review_collection_dispatches SET inventory_json=?
                WHERE preparation_id=? AND submission_digest=?""",
                (json.dumps(entries, separators=(",", ":"), sort_keys=True), *selector.values()))
            restored.execute("""UPDATE review_collection_dispatch_entries SET entry_json=?
                WHERE preparation_id=? AND submission_digest=? AND slot=?""",
                (json.dumps(late, separators=(",", ":"), sort_keys=True), *selector.values(), late["slot"]))
            restored.commit()
            restored.execute("PRAGMA query_only=ON")
            changes = restored.total_changes
            result = read_registration(restored, **key, **selector)
            self.assertEqual((result["status"], result["reason"]), ("conflict", "source_mismatch"))
            with self.assertRaises(storage.StorageError):
                read_continuation_dispatch(restored, current)
            observed = observe_original_registrations(restored, key["project_id"], key["task_id"],
                                                      self.fx.basis["target_generation"])
            self.assertEqual((observed.state, observed.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual(set(observed.native_receipt_ids), {entry["receipt_id"] for entry in entries})
            self.assertEqual(restored.total_changes, changes)

    def test_previously_selected_actor_cannot_be_reintroduced_as_initial(self):
        old_meta, _ = self.fx.metadata(2)
        old = self.prepare(old_meta["source_identity"]["reviewer_session_id"])
        _, batch = self.batch(previous=old)
        before = self.snapshot()
        with self.assertRaises(TaskValidationError):
            self.register(batch)
        self.assertEqual(self.snapshot(), before)

    def test_history_excludes_prior_selection_but_keeps_later_reassessment_of_a_late_result(self):
        third, _ = self.fx.metadata(3)
        previous = self.prepare(third["source_identity"]["reviewer_session_id"])
        record, batch = self.batch(previous=previous)
        outcome = self.register(batch)
        late = batch.items[1]
        late_actor = late.session_binding.session_id
        with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
            late_receipt = next(node.receipt_id for node in cr.read_judgments(source, basis=self.fx.basis)
                                if node.session_id == late_actor)
        expected = {row["receipt"]["review_receipt_id"] for row in outcome["receipts"]}
        successor = self.prepare(late_actor, prior=late_receipt)
        proof = observed_collected_originals(*(item.metadata for item in batch.items))
        physical_initial = replace(proof[None], result_paths=("reviews/initial-1.json", *proof[None].result_paths),
                                   originals=(IssuedOriginal("conflict"), *proof[None].originals))
        key = {name: self.fx.basis[name] for name in ("project_id", "task_id")}

        def observe(connection):
            return observe_original_registrations(connection, *key.values(), self.fx.basis["target_generation"],
                continued_originals={record.continuation_id: proof[record.continuation_id]},
                collected_initial=physical_initial)

        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            with closing(storage.connect_initialized_readonly(self.fx.target)) as source:
                healthy = observe(source)
                source.backup(restored)
            self.assertEqual(healthy.rounds[2].state, "recorded", healthy)
            self.assertEqual(set(healthy.rounds[2].receipt_ids), expected)
            self.assertEqual(healthy.rounds[3].continuation_id, successor.continuation_id)
            self.assertEqual(set(healthy.native_receipt_ids), expected)

            # Keep the restored predecessor canonical while changing only
            # who was selected before this same native dispatch.
            choice = replace(previous.selected[0], session_id=late_actor)
            triggers = restored.execute("""SELECT name FROM sqlite_schema WHERE type='trigger'
                AND tbl_name IN ('review_continuations', 'review_continuation_reviewers')""").fetchall()
            for trigger in triggers:
                identifier = trigger["name"].replace('"', '""')
                restored.execute(f'DROP TRIGGER "{identifier}"')
            restored.execute("""UPDATE review_continuations SET selection_digest=? WHERE continuation_id=?""",
                             (cv.selection_digest((choice,)), previous.continuation_id))
            restored.execute("""UPDATE review_continuation_reviewers SET session_id=? WHERE continuation_id=?""",
                             (late_actor, previous.continuation_id))
            restored.commit()
            restored.execute("PRAGMA query_only=ON")
            changes = restored.total_changes
            persisted = cr.read_continuations(restored, **key)
            self.assertEqual((persisted[0].state, persisted[0].selected), ("superseded", (choice,)))
            self.assertEqual(read_continuation_dispatch(restored, persisted[1])["status"], "recorded")
            conflicting = observe(restored)
            self.assertEqual((conflicting.state, conflicting.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual((conflicting.rounds[2].state, conflicting.rounds[2].receipt_ids), ("unresolved", ()))
            self.assertEqual(set(conflicting.native_receipt_ids), expected)
            self.assertEqual(restored.total_changes, changes)

    def test_new_continuation_invalidates_prepared_late_batch(self):
        record, batch = self.batch()
        self.prepare(batch.items[0].session_binding.session_id, previous=record)
        before = self.snapshot()
        with self.assertRaises(TaskValidationError):
            self.register(batch)
        self.assertEqual(self.snapshot(), before)

    def test_recomputed_selection_and_changed_target_fail_without_effects(self):
        _, batch = self.batch()
        value = json.loads(batch.raw)
        context = value["continuation"]
        context["selection_digest"] = "f" * 64
        metadata = value["items"][0]["metadata"]
        metadata["basis"]["continuation"] = copy.deepcopy(context)
        metadata["binding"]["basis_digest"] = av.basis_digest(metadata["basis"])
        forged = decode_collected_submission(json.dumps(value, separators=(",", ":")).encode())
        before = self.snapshot()
        with self.assertRaises(TaskValidationError):
            self.register(forged)
        self.assertEqual(self.snapshot(), before)
        set_target(self.fx.db, self.fx.repo, self.fx.task_id, fingerprint="sha256:" + "e" * 64)
        with self.assertRaises(ReviewEvidenceError) as rejected:
            self.register(batch)
        self.assertEqual(rejected.exception.code, "review_target_mismatch")
        self.assertEqual(self.snapshot(), before)
