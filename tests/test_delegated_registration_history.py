"""Read historical registration from real writers and isolated restore faults."""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import io
import json
import sqlite3
from types import SimpleNamespace
from unittest import TestCase, mock

from task_governance_tool import storage
from task_governance_tool import review_continuation as cv, review_continuation_repository as cr
from task_governance_tool.delegated_registration_history import observe_original_registrations
from task_governance_tool.delegated_review_history import IssuedFirstTurn, OriginalReviewSlot, OriginalReviewSlots, SavedSlotOriginal
from task_governance_tool.review_answer_collection import worker_source
from task_governance_tool.review_answer_repository import (
    historical_registration_candidates, historical_registration_receipts, read_native_collected_captures, read_registration,
)
from task_governance_tool.review_answer_transport import CollectedItem, decode_collected_submission, frame_collected_submission
from task_governance_tool.review_collected_results import add_collected_review_results
from task_governance_tool.review_answer_values import basis_digest, metadata_digest, source_metadata_projection
from task_governance_tool.review_handoff_originals import IssuedOriginal, IssuedOriginals
from task_governance_tool.review_preparation_repository import PreparationRecord
from tests.review_answer_fixture_support import attach_existing, review_fixture
from tests.test_review_continuation import A, B
from tests.test_review_evidence import receipt_add
from tests.test_review_results import document, encode, receipt
from tests.verification_receipt_test_support import run_taskgov, set_target


def observed_collected_originals(*metadata, preparation=None):
    """Give the core-only writer fixture the existing observer's safe projection."""
    groups = {}
    for item in metadata:
        basis, original = item["basis"], item["original"]
        origin = basis["continuation"]["continuation_id"] if basis["continuation"] is not None else None
        identity = item["source_identity"]["reviewer_session_id"], original["digest"].removeprefix("sha256:")
        proof = IssuedOriginal("observed", identity, collected_metadata=source_metadata_projection(item))
        groups.setdefault(origin, []).append((item["binding"]["slot"], basis, original["path"], proof))
    result = {}
    for origin, group in groups.items():
        ordered = sorted(group)
        basis = ordered[0][1]
        packet = preparation.packet_path if preparation is not None and origin is None else f"reviews/{origin}/packet.json"
        result[origin] = IssuedOriginals(basis["preparation_id"], origin, packet, basis["packet_digest"].removeprefix("sha256:"),
            tuple(path for _, _, path, _ in ordered), tuple(proof for _, _, _, proof in ordered))
    return result


class HistoricalRegistrationTests(TestCase):
    def setUp(self):
        self.fixture = self.enterContext(review_fixture(schema_version=40))
        fixed = self.fixture.basis
        self.key = fixed["project_id"], fixed["task_id"], fixed["target_generation"]

    def snapshot(self):
        files = {path.relative_to(self.fixture.repo): path.read_bytes() for path in self.fixture.repo.rglob("*")
                 if path.is_file() and ".git" not in path.relative_to(self.fixture.repo).parts}
        return self.fixture.db.read_bytes(), files

    def observe(self, **kwargs):
        before = self.snapshot()
        with closing(storage.connect_initialized_readonly(self.fixture.target, operation_local=True)) as connection:
            generation = self.key[2]
            inventory = historical_registration_candidates(connection, self.key[1], generation, generation + 1)
            result = observe_original_registrations(connection, *self.key, inventory=inventory, **kwargs)
        self.assertEqual(self.snapshot(), before)
        return result

    def assert_worker_observation_failures(self, observe, ids):
        for slots, expected in (
            (OriginalReviewSlots("permission_denied", git_ignore_denied=True), ("unresolved", "registration_mismatch")),
            (OriginalReviewSlots("permission_denied"), ("unavailable", "registration_unavailable")),
            (OriginalReviewSlots("unavailable"), ("unavailable", "registration_unavailable")),
        ):
            with self.subTest(slots=slots):
                result = observe(slots)
                self.assertEqual((result.state, result.reason), expected)
                self.assertEqual(set(result.native_receipt_ids), set(ids))
                self.assertNotIn("recorded", (row.state for row in result.rounds))

    def register_collected(self):
        items = []
        for slot, verdict in enumerate(("changes_requested", "pass"), 1):
            metadata, answer = self.fixture.metadata(slot, verdict)
            metadata["original"]["path"] = f"reviews/result-{slot}.json"
            items.append(CollectedItem(slot, answer.raw, metadata, answer))
        first = items[0].metadata["basis"]
        submitted = decode_collected_submission(frame_collected_submission(first["preparation_id"], items))
        with closing(storage.connect_initialized(self.fixture.target)) as connection, connection:
            result = add_collected_review_results(connection, self.fixture.target.project, self.fixture.task_id,
                submitted, caller=self.fixture.caller, database_target=self.fixture.target)
        prep = PreparationRecord(2, first["preparation_id"], self.fixture.basis, "manual",
            "reviews/packet.json", first["packet_digest"].removeprefix("sha256:"),
            tuple(item.metadata["original"]["path"] for item in items), None, "2026-12-06T00:00:00Z",
            tuple(item.metadata["basis"] for item in items))
        physical = observed_collected_originals(*(item.metadata for item in items), preparation=prep)[None]
        return prep, tuple(item["receipt"]["review_receipt_id"] for item in result["receipts"]), physical

    def assert_incomplete_initial_dispatch(self, ids, preparation_id, **observed):
        before = self.snapshot()
        survived, missing = ids
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            with closing(storage.connect_initialized_readonly(self.fixture.target, operation_local=True)) as source:
                inventory = historical_registration_candidates(source, self.key[1], self.key[2], self.key[2])
                _, selectors = inventory.select(source, self.key[1], self.key[2])
                (_, digest), = selectors
                source.backup(restored)
            selector = dict(project_id=self.key[0], task_id=self.key[1], preparation_id=preparation_id, submission_digest=digest)
            dispatch = read_registration(restored, **selector)
            self.assertEqual(dispatch["status"], "recorded")
            self.assertEqual(tuple(entry["receipt_id"] for entry in dispatch["entries"]), ids)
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
                             (json.dumps(dispatch["entries"][:1], sort_keys=True, separators=(",", ":")), preparation_id, digest))
            restored.commit()
            restored.execute("PRAGMA query_only=ON")
            changes = restored.total_changes
            self.assertEqual(read_registration(restored, **selector)["status"], "recorded")
            result = observe_original_registrations(restored, *self.key, preparation_id=preparation_id, **observed)
            self.assertEqual((result.state, result.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual(result.native_receipt_ids, (survived,))
            self.assertFalse(result.initial_results)
            self.assertEqual(restored.total_changes, changes)
        self.assertEqual(self.snapshot(), before)

    def test_manual_native_batch_is_found_without_an_outer_registration_intent(self):
        empty = self.observe()
        self.assertEqual(empty.state, "not_started")
        prep, ids, physical = self.register_collected()
        result = self.observe(preparation=prep, collected_initial=physical)
        self.assertEqual(result.state, "recorded", result)
        self.assertEqual(result.rounds[0].receipt_ids, ids)
        self.assertEqual(result.initial_results, tuple(zip(ids, ("changes_requested", "pass"), strict=True)))
        self.assertEqual(self.observe(preparation_id=prep.preparation_id, collected_initial=physical), result)
        self.assert_incomplete_initial_dispatch(ids, prep.preparation_id, collected_initial=physical)
        contradictory = self.observe(preparation=prep, collected_initial=physical,
                                     preparation_id="tg_review_preparation_0000000000000000")
        self.assertEqual((contradictory.state, contradictory.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(set(contradictory.native_receipt_ids), set(ids))
        self.assertFalse(contradictory.initial_results)
        for field, value in (("artifact_manifest_id", "tg_artifact_manifest_0000000000000000"),
                             ("execution_id", "tg_execution_0000000000000000")):
            with self.subTest(field=field):
                basis = {**prep.basis, field: value}
                wrong = replace(prep, basis=basis, collection_bases=tuple(
                    {**source, "execution_basis": basis} for source in prep.collection_bases))
                contradictory = self.observe(preparation=wrong, collected_initial=physical)
                self.assertEqual((contradictory.state, contradictory.reason), ("unresolved", "registration_mismatch"))
                self.assertEqual(set(contradictory.native_receipt_ids), set(ids))
                self.assertFalse(contradictory.initial_results)
        unobserved = self.observe(preparation=prep)
        self.assertEqual((unobserved.state, unobserved.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(set(unobserved.native_receipt_ids), set(ids))

    def test_orphan_reference_keeps_the_verified_sibling_receipt(self):
        prep, ids, physical = self.register_collected()
        self.assertEqual(self.observe(preparation=prep, collected_initial=physical).rounds[0].receipt_ids, ids)
        healthy, orphaned = ids
        before = self.snapshot()
        for table in ("review_receipts", "review_receipt_sessions"):
            with self.subTest(missing_relation=table), closing(sqlite3.connect(":memory:")) as restored:
                restored.row_factory = sqlite3.Row
                with closing(storage.connect_initialized_readonly(self.fixture.target)) as source:
                    source.backup(restored)
                triggers = restored.execute("SELECT name FROM sqlite_schema WHERE type='trigger' AND tbl_name=?", (table,))
                for row in triggers:
                    identifier = row["name"].replace('"', '""')
                    restored.execute(f'DROP TRIGGER "{identifier}"')
                restored.execute(f"DELETE FROM {table} WHERE review_receipt_id=?", (orphaned,))
                restored.commit()
                restored.execute("PRAGMA query_only=ON")
                changes = restored.total_changes
                project, task, _ = self.key
                self.assertEqual(set(historical_registration_receipts(restored, project, task, (healthy,))), {healthy})
                with self.assertRaises(storage.StorageError):
                    historical_registration_receipts(restored, project, task, ids)
                observed = observe_original_registrations(restored, *self.key, preparation=prep, collected_initial=physical)
                self.assertEqual((observed.state, observed.reason), ("unresolved", "registration_mismatch"))
                self.assertEqual(observed.native_receipt_ids, (healthy,))
                self.assertFalse(observed.initial_results)
                self.assertEqual(restored.total_changes, changes)
        self.assertEqual(self.snapshot(), before)

    def test_failed_dispatch_discovery_preserves_validated_receipts(self):
        prep, ids, physical = self.register_collected()
        with mock.patch("task_governance_tool.review_answer_repository._historical_dispatch_rows",
                        side_effect=sqlite3.OperationalError("read unavailable")):
            observed = self.observe(preparation=prep, collected_initial=physical)
        self.assertEqual((observed.state, observed.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(set(observed.native_receipt_ids), set(ids))
        self.assertFalse(observed.initial_results)

    def test_historical_registration_requires_the_same_native_dispatch_and_receipt(self):
        prep, ids, physical = self.register_collected()
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            inventory = historical_registration_candidates(connection, self.key[1], self.key[2], self.key[2])
            _, selectors = inventory.select(connection, self.key[1], self.key[2])
        (_, digest), = selectors
        first, sibling = physical.originals
        healthy = self.observe(preparation=prep, collected_initial=physical)
        self.assertEqual(healthy.rounds[0].receipt_ids, ids)
        for registration in (("registered", digest, ids[0]), ("dispatched", digest, None), ("unknown", digest, None)):
            with self.subTest(registration=registration):
                observed = replace(physical, originals=(replace(first, historical_registration=registration), sibling))
                self.assertEqual(self.observe(preparation=prep, collected_initial=observed), healthy)
        for registration in (("not_started", None, None), ("registered", digest, ids[1]),
                             ("dispatched", "sha256:" + "0" * 64, None)):
            with self.subTest(registration=registration):
                observed = replace(physical, originals=(replace(first, historical_registration=registration), sibling))
                result = self.observe(preparation=prep, collected_initial=observed)
                self.assertEqual((result.state, result.reason), ("unresolved", "registration_mismatch"))
                self.assertFalse(result.initial_results)
                self.assertEqual(set(result.native_receipt_ids), set(ids))

    def test_continuation_rows_are_scanned_once_with_generation_local_validation(self):
        f = self.fixture
        project, task, first = self.key
        original = f.prepare()
        second = set_target(f.db, f.repo, task, fingerprint="sha256:" + "e" * 64)
        fixture = attach_existing(db=f.db, repo=f.repo, task_id=task, schema_version=40, target=f.target)
        with closing(storage.connect_initialized(f.target)) as writer, writer:
            writer.execute("BEGIN IMMEDIATE")
            subsequent = cr.admit_locked(writer, basis=fixture.basis, preparation_id="tg_review_preparation_0000000000000002",
                route="manual", selected=(cv.SelectedReviewer(B, "supplement", None, "Explicit result continuation"),),
                caller=fixture.caller)
            subsequent = cr.advance_prepared_locked(writer, subsequent, fixture.caller)
        self.assertEqual(second, first + 1)
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            with closing(storage.connect_initialized_readonly(f.target)) as source:
                expected = [observe_original_registrations(source, project, task, gen) for gen in (first, second)]
                source.backup(restored)
            traces = []
            restored.execute("BEGIN")
            restored.set_trace_callback(traces.append)
            inventory = historical_registration_candidates(restored, task, first, second)
            results = [observe_original_registrations(restored, project, task, gen, inventory=inventory)
                       for gen in (first, second)]
            restored.set_trace_callback(None)
            restored.rollback()
            self.assertEqual(results, expected)
            self.assertEqual([row.rounds[-1].continuation_id for row in results],
                             [original.continuation_id, subsequent.continuation_id])
            reads = [sql for sql in traces if sql.lstrip().startswith("SELECT * FROM review_continuations")]
            self.assertEqual(len(reads), 1, reads)
            for row in restored.execute("SELECT name FROM sqlite_schema WHERE type='trigger' AND tbl_name='review_continuations'"):
                identifier = row["name"].replace('"', '""')
                restored.execute(f'DROP TRIGGER "{identifier}"')
            restored.execute("UPDATE review_continuations SET selection_digest=? WHERE continuation_id=?",
                             ("0" * 64, original.continuation_id))
            restored.commit()
            restored.execute("PRAGMA query_only=ON")
            restored.execute("BEGIN")
            changes = restored.total_changes
            inventory = historical_registration_candidates(restored, task, first, second)
            corrupt = observe_original_registrations(restored, project, task, first, inventory=inventory)
            healthy = observe_original_registrations(restored, project, task, second, inventory=inventory)
            self.assertEqual((corrupt.state, corrupt.reason), ("unresolved", "registration_mismatch"))
            self.assertEqual(healthy, expected[1])
            self.assertEqual(restored.total_changes, changes)

    def test_direct_cli_receipts_disprove_nonregistration_but_fill_no_issued_slot(self):
        f = self.fixture
        basis = f.basis
        first = receipt_add(f.db, f.repo, f.task_id, "direct-one", verdict="changes_requested", summary="Review ended")
        self.assertEqual(first.returncode, 0, first.stdout)
        standalone = encode(document(f.task_id, revision=basis["contract_revision"], generation=basis["target_generation"],
            receipts=[receipt("direct-two")]))
        with mock.patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(standalone))):
            second = run_taskgov("review", "result", "add", f.task_id, "--repo", str(f.repo), "--db", str(f.db), "--json")
        self.assertEqual(second.returncode, 0, second.stdout)
        result = self.observe()
        self.assertEqual(result.state, "recorded", result)
        self.assertEqual(len(result.native_receipt_ids), 2)
        self.assertFalse(result.initial_results)
        self.assertEqual(result.rounds[0].state, "not_started")

    def test_legacy_initial_and_continued_judgments_remain_distinct(self):
        f = self.fixture
        initial = f.register([f.original(A, verdict="changes_requested"), f.original(B)])
        first, sibling = (item["receipt"]["review_receipt_id"] for item in initial["receipts"])
        record = f.prepare(prior=first)
        pending = self.observe()
        self.assertEqual(pending.state, "unresolved", pending)
        self.assertNotIn((first, "changes_requested"), pending.effective_results)
        original = f.original(A, continued=record)
        confirmed = f.register([original], continued=record, retained=(sibling,))
        successor = confirmed["receipts"][0]["receipt"]["review_receipt_id"]
        _, binding = original
        context = {key: binding[key] for key in ("version", "project_id", "execution_id", "preparation_id",
                                                 "continuation_id", "continuation_sequence")}
        context["selected_reviewers"] = [{"session_id": A, "action": binding["action"],
                                          "prior_receipt_id": binding["prior_receipt_id"]}]
        packet = {**f.packet, "review_session_context": context}
        proof = IssuedOriginals(record.preparation_id, record.continuation_id, "reviews/next/packet.json",
            sha256(json.dumps(packet).encode()).hexdigest(), ("reviews/next/a.json",),
            (IssuedOriginal("observed", (A, binding["original_result_digest"])),))
        result = self.observe(continued_originals={record.continuation_id: proof})
        self.assertEqual((result.state, result.reason), ("unresolved", "legacy_batch_attribution_unproven"))
        self.assertEqual(set(result.effective_results), {(successor, "pass"), (sibling, "pass")})
        self.assertIn(first, result.native_receipt_ids)
        self.assertNotIn((first, "changes_requested"), result.effective_results)

    def test_worker_receipt_must_match_the_original_issued_slot(self):
        f = self.fixture
        items = []
        for slot in (1, 2):
            metadata, answer = f.metadata(slot)
            metadata["basis"].update(version=2, route="integrated")
            binding = metadata["binding"]
            binding.pop("dispatch_id")
            first_turn = binding.pop("initial_turn_id")
            binding.update(basis_digest=basis_digest(metadata["basis"]), binding_source=worker_source("reviewer_tracking"),
                tracking=dict(kind="initial", boundary="inclusive", boundary_turn_id=first_turn,
                              dispatch_id=f"tg_review_launch_{slot:032x}"))
            metadata.update(answer_source=worker_source("answer_observation"),
                            terminal_source=worker_source("terminal_observation"))
            metadata["original"]["path"] = f"reviews/result-{slot}.json"
            items.append(CollectedItem(slot, answer.raw, metadata, answer))
        prep_id = items[0].metadata["basis"]["preparation_id"]
        submission = decode_collected_submission(frame_collected_submission(prep_id, items))
        with closing(storage.connect_initialized(f.target)) as connection, connection:
            registered = add_collected_review_results(connection, f.target.project, f.task_id, submission,
                caller=f.caller, database_target=f.target)
        ids = tuple(item["receipt"]["review_receipt_id"] for item in registered["receipts"])
        slots = []
        for item, rid in zip(items, ids, strict=True):
            metadata = item.metadata
            assignment = IssuedFirstTurn("tg_verification_runner_attempt_0000000000000001", prep_id,
                metadata["binding"]["tracking"]["dispatch_id"], metadata["basis"]["request_digest"],
                metadata["source_identity"]["reviewer_session_id"], metadata["source_identity"]["turn_id"],
                f.basis["project_path_hash"])
            slots.append(OriginalReviewSlot(item.slot, "bound", assignment, "completed", "saved", "matched", "ok",
                None, "pass", SavedSlotOriginal(item.answer.original_digest, metadata["source_identity"]["message_id"]),
                ("registered", submission.submission_digest, rid)))
        issued = OriginalReviewSlots("observed", tuple(slots))
        verified = self.observe(preparation_id=prep_id, original_slots=issued)
        self.assertEqual(verified.rounds[0].receipt_ids, ids, verified)
        self.assert_worker_observation_failures(lambda observed: self.observe(preparation_id=prep_id, original_slots=observed), ids)
        self.assert_incomplete_initial_dispatch(ids, prep_id, original_slots=issued)
        wrong = replace(slots[0], assignment=slots[1].assignment)
        invalid = self.observe(preparation_id=prep_id, original_slots=OriginalReviewSlots("observed", (wrong, slots[1])))
        self.assertEqual(invalid.state, "unresolved")
        self.assertFalse(invalid.initial_results)

    def test_captured_worker_initial_keeps_native_receipt_without_proving_the_slot(self):
        f = self.fixture
        metadata, answer = f.metadata(1)
        metadata["basis"].update(version=2, route="integrated")
        binding = metadata["binding"]
        binding.pop("dispatch_id")
        turn = binding.pop("initial_turn_id")
        dispatch = "tg_review_launch_" + "a" * 32
        binding.update(basis_digest=basis_digest(metadata["basis"]), binding_source=worker_source("reviewer_tracking"),
                       tracking=dict(kind="initial", boundary="inclusive", boundary_turn_id=turn, dispatch_id=dispatch))
        metadata.update(answer_source=worker_source("answer_observation"), terminal_source=worker_source("terminal_observation"))
        prep_id = metadata["basis"]["preparation_id"]
        actor = binding["reviewer_session_id"]
        selected_meta, selected_answer = f.metadata(2)
        chosen = selected_meta["binding"]["reviewer_session_id"]
        cid = "tg_review_continuation_" + "1" * 16
        capture = dict(kind="collected", consumer_continuation_id=cid, consumer_slot=2, source_preparation_id=prep_id,
            source_continuation_id=None, source_slot=1, session_id=actor, source_basis_digest=binding["basis_digest"],
            original_digest=answer.original_digest, metadata_digest=metadata_digest(metadata))
        with closing(storage.connect_initialized(f.target)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            consumer = cr.admit_locked(connection, basis=f.basis, preparation_id=prep_id, route="integrated",
                selected=(cv.SelectedReviewer(chosen, "supplement", None, "Review the remaining slot"),),
                caller=f.caller, continuation_id=cid, retained_collected=((capture, metadata),))
            consumer = cr.advance_prepared_locked(connection, consumer, f.caller)
            captures = tuple(value for value, _ in read_native_collected_captures(connection, cid))
        context = dict(continuation_id=cid, sequence=consumer.sequence, selection_digest=cv.selection_digest(consumer.selected))
        selected_meta["basis"].update(route="integrated", continuation=context)
        selected_meta["binding"].update(slot=1, basis_digest=basis_digest(selected_meta["basis"]))
        items = (CollectedItem(1, selected_answer.raw, selected_meta, selected_answer), CollectedItem(2, answer.raw, metadata, answer))
        batch = decode_collected_submission(frame_collected_submission(prep_id, items, continuation=context,
                                                                       retained_originals=captures))
        with closing(storage.connect_initialized(f.target)) as connection, connection:
            registered = add_collected_review_results(connection, f.target.project, f.task_id, batch,
                caller=f.caller, database_target=f.target)
        ids = tuple(item["receipt"]["review_receipt_id"] for item in registered["receipts"])
        source = metadata["source_identity"]
        assignment = IssuedFirstTurn("tg_verification_runner_attempt_0000000000000001", prep_id, dispatch,
            metadata["basis"]["request_digest"], actor, turn, f.basis["project_path_hash"])
        slot = OriginalReviewSlot(1, "bound", assignment, "completed", "saved", "matched", "ok", None, "pass",
            SavedSlotOriginal(answer.original_digest, source["message_id"]), ("registered", batch.submission_digest, ids[1]))
        untouched = OriginalReviewSlot(2, "launch_missing", None, "unknown", "none", "absent", None, None)
        continued = observed_collected_originals(selected_meta)

        def observe(observed):
            return self.observe(preparation_id=prep_id, original_slots=observed, continued_originals=continued)

        correct = observe(OriginalReviewSlots("observed", (slot, untouched)))
        self.assertEqual(correct.state, "recorded", correct)
        self.assertEqual([row.state for row in correct.rounds], ["not_started", "recorded"])
        self.assertEqual(correct.rounds[-1].receipt_ids, ids)
        self.assert_worker_observation_failures(observe, ids)
        cases = (
            replace(slot, original="missing", saved_original=None),
            replace(slot, assignment=replace(assignment, dispatch_id="tg_review_launch_" + "b" * 32)),
            replace(slot, assignment=replace(assignment, turn_id="20000000-0000-4000-8000-000000000099")),
        )
        for fault in cases:
            with self.subTest(fault=fault):
                result = observe(OriginalReviewSlots("observed", (fault, untouched)))
                self.assertEqual((result.state, result.reason), ("unresolved", "registration_mismatch"))
                self.assertEqual(set(result.native_receipt_ids), set(ids))
                self.assertEqual([row.state for row in result.rounds], ["unresolved", "unresolved"])

    def test_exact_retained_source_survives_a_superseding_continuation(self):
        consumer, metadata = self.fixture.register_collected_source(expose_registered_originals=True)
        continued = observed_collected_originals(*metadata)
        preparation = PreparationRecord(1, consumer.preparation_id, self.fixture.basis, "manual", "reviews/packet.json",
            sha256(json.dumps(self.fixture.packet).encode()).hexdigest(), ("reviews/initial-1.json", "reviews/initial-2.json"),
            None, "2026-12-06T00:00:00Z")
        result = self.observe(preparation=preparation, continued_originals=continued)
        self.assertEqual(result.state, "recorded", result)
        self.assertEqual([row.state for row in result.rounds], ["not_started", "superseded", "superseded", "recorded"])
        self.assertEqual(result.rounds[-1].continuation_id, consumer.continuation_id)
        self.assertEqual(len(result.effective_results), 2)
        unproven = self.observe(continued_originals=continued)
        self.assertEqual((unproven.state, unproven.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(unproven.native_receipt_ids, result.native_receipt_ids)
        self.assertFalse(unproven.rounds[-1].receipt_ids)
        retained = metadata[0]["basis"]["continuation"]["continuation_id"]
        source = continued[retained]
        missing = self.observe(preparation=preparation,
            continued_originals={**continued, retained: replace(source, originals=(IssuedOriginal("conflict"),))})
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing.native_receipt_ids, result.native_receipt_ids)

    def test_isolated_source_or_receipt_reference_is_not_a_blank_generation(self):
        prep, receipts, _physical = self.register_collected()
        for fault in ("source", "reference"):
            with self.subTest(fault=fault), closing(sqlite3.connect(":memory:")) as isolated:
                isolated.row_factory = sqlite3.Row
                with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
                    connection.backup(isolated)
                tables = ("review_receipts", "evidence_references", "review_collection_sources",
                          "review_collection_dispatches", "review_collection_dispatch_entries")
                for row in isolated.execute("""
                    SELECT name FROM sqlite_schema WHERE type='trigger' AND tbl_name IN (?,?,?,?,?)""", tables).fetchall():
                    identifier = row[0].replace('"', '""')
                    isolated.execute(f'DROP TRIGGER "{identifier}"')
                for table in ("review_collection_dispatches", "review_collection_dispatch_entries", "review_receipts"):
                    isolated.execute(f"DELETE FROM {table}")
                if fault == "reference":
                    isolated.execute("DELETE FROM review_collection_sources")
                else:
                    isolated.execute("DELETE FROM evidence_references WHERE source_kind='review_receipt'")
                isolated.commit()
                isolated.execute("PRAGMA query_only=ON")
                changes = isolated.total_changes
                lookup = historical_registration_candidates(isolated, self.key[1], self.key[2], self.key[2])
                self.assertIn(self.key[2], lookup.generations)
                discovered_ids, selectors = lookup.select(isolated, self.key[1], self.key[2])
                self.assertEqual(discovered_ids, tuple(sorted(receipts)) if fault == "reference" else ())
                self.assertEqual(len(selectors), 1 if fault == "source" else 0)
                observed = observe_original_registrations(isolated, *self.key, inventory=lookup,
                    preparation_id=prep.preparation_id)
                self.assertNotIn(observed.state, {"not_started", "recorded"})
                self.assertEqual(observed.native_receipt_ids, ())
                self.assertEqual(isolated.total_changes, changes)


def observe_installed_registration(case, parent, *, without_fence=False, swap_receipts=False,
                                  without_preparation=False, retained_receipt_id=None,
                                  observe_initial_sources=False, change_initial_digest=False,
                                  location_fault=None, change_fence=None, without_finalization=False,
                                  omit_healthy=False, fence_index=-1, omit_replacement_round=False):
    from task_governance_tool.review_answer_collection_repository import CollectionRepository
    from task_governance_tool.review_finalization_repository import FinalizationRepository
    from task_governance_tool.review_handoff_originals import (
        observe_collected_initial_originals, observe_continued_originals, observe_legacy_initial_originals,
    )
    from task_governance_tool.review_answer_rejection import observe_rejected_replacement
    from task_governance_tool.review_preparation_repository import PreparationRepository
    from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
    from task_governance_tool.state_resolver import resolve_project_state
    from task_governance_tool.state_paths import path_lexically_exists

    scope = resolve_project_state(skill_root=case.install.skill_root, repo=case.root, operation_local=True)
    task = case.cli("task", "show", case.task_id)["task"]
    key = (parent, case.task_id, task["review_target_generation"])

    def snapshot():
        files = {path.relative_to(case.root): path.read_bytes() for directory in (case.root / ".taskgov",
            case.root / "reviews") for path in directory.rglob("*") if path.is_file()}
        return case.git("rev-parse", "HEAD"), files

    before = snapshot()
    preparation = PreparationRepository(scope.paths.review_preparation_store(*key)).read_current(observation=True)
    finalization = scope.paths.review_finalization_store(*key)
    rounds = FinalizationRepository(finalization).read_rounds() if not without_finalization and finalization.exists() else ()
    transition_path = scope.paths.review_continuation_store(*key)
    requests = TransitionRepository(transition_path).read() if path_lexically_exists(transition_path) else ()
    continued = {row.continuation_id: observe_continued_originals(case.root, row, preparation=(scope, preparation))
                 for row in requests if row.phase in {"prepared", "published"}}
    if omit_replacement_round:
        case.assertEqual(rounds[-1].replaced_registration_round, rounds[-2].continuation_sequence)
        case.assertEqual(rounds[-2].registration, "dispatching")
        rounds = (*rounds[:-1], replace(rounds[-1], replaced_registration_round=None))
    if without_fence:
        requests = tuple(replace(row, rejected_answer_replacement=None) for row in requests)
    if change_fence is not None or omit_healthy:
        changed = list(requests)
        row = changed[fence_index]
        audit = row.rejected_answer_replacement
        sources = [dict(item, **(change_fence or {})) if item["rejection"] is not None else item
                   for item in audit["sources"] if item["rejection"] is not None or not omit_healthy]
        changed[fence_index] = replace(row, rejected_answer_replacement={**audit, "sources": sources})
        requests = tuple(changed)
    if swap_receipts:
        rounds = (*rounds[:-1], replace(rounds[-1], receipt_ids=tuple(reversed(rounds[-1].receipt_ids))))
    if location_fault is not None:
        current = rounds[-1]
        locations = current.original_locations
        if location_fault == "swap":
            case.assertEqual(len(set(locations)), 2)
            locations = tuple(reversed(locations))
        else:
            case.assertEqual(location_fault, "initial_slot")
            case.assertEqual(sum(packet == preparation.packet_path for packet, _ in locations), 1)
            locations = tuple((packet, next(path for path in preparation.result_paths if path != result))
                              if packet == preparation.packet_path else (packet, result) for packet, result in locations)
        rounds = (*rounds[:-1], replace(current, original_locations=locations))
    if retained_receipt_id is not None:
        rounds = (*rounds[:-1], replace(rounds[-1], retained_receipt_ids=(retained_receipt_id,)))
    collections = {}
    if observe_initial_sources:
        original = CollectionRepository(scope.paths.review_answer_collection_store(*key,
            preparation.preparation_id)).read_observation()
        if change_initial_digest:
            original = tuple({**item, "registration": {**item["registration"], "submission_digest": "sha256:" + "0" * 64}}
                if item["registration"]["state"] == "registered" else item for item in original)
        collections[None] = original
    legacy_initial = (observe_legacy_initial_originals(case.root, preparation)
                      if preparation.version == 1 and requests else None)
    collected_initial = (observe_collected_initial_originals(case.root, scope, preparation)
                         if preparation.version == 2 and preparation.worker_attempt_id is None else None)
    replacement_sources = {row.continuation_id: observe_rejected_replacement(case.root, scope, preparation, requests, row)
                           for row in requests if row.rejected_answer_replacement is not None}
    with closing(storage.connect_initialized_readonly(scope.target, operation_local=True)) as connection:
        observed = observe_original_registrations(connection, task["project_id"], case.task_id, key[2],
            preparation=None if without_preparation else preparation, preparation_id=preparation.preparation_id,
            finalization_rounds=rounds, request_rounds=requests, collections=collections, legacy_initial=legacy_initial,
            replacement_sources=replacement_sources, continued_originals=continued, collected_initial=collected_initial)
    case.assertEqual(snapshot(), before)
    return observed
