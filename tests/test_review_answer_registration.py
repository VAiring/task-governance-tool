"""Atomic collected writer, public selectors and uncertain finalizer outcomes."""

from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
import sqlite3
from types import SimpleNamespace
from unittest import TestCase, mock

from tests.review_answer_fixture_support import review_fixture
from task_governance_tool import storage, review_answer_audit, review_answer_registration
from task_governance_tool.review_answer_transport import CollectedItem, frame_collected_submission, decode_collected_submission
from task_governance_tool.review_collected_results import add_collected_review_results, dispatch_entry
from task_governance_tool.review_answer_finalization import registered_ids
from task_governance_tool.review_handoff_transport import HandoffError
from task_governance_tool.review_results import ReviewResultInputError
from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError


@contextmanager
def failing_unlock():
    """Actually release the test lock but lose confirmation of that release."""
    from task_governance_tool.review_wait_runtime import review_wait_repository as operational
    lock = operational._lock
    released = []

    def unlock(descriptor, *, release=False):
        lock(descriptor, release=release)
        if release:
            released.append(descriptor)
            raise OSError("unconfirmed")

    with mock.patch.object(operational, "_lock", side_effect=unlock):
        yield
    if len(released) != 1:
        raise AssertionError("expected one release")


class RegistrationTests(TestCase):
    def setUp(self):
        self.fixture = self.enterContext(review_fixture(schema_version=30, contract=None))

    def submission(self, verdicts=("pass", "pass")):
        items = []
        for slot, verdict in enumerate(verdicts, 1):
            metadata, answer = self.fixture.metadata(slot, verdict)
            metadata["original"]["path"] = f"reviews/result-{slot}.json"
            items.append(CollectedItem(slot, answer.raw, metadata, answer))
        raw = frame_collected_submission(items[0].metadata["basis"]["preparation_id"], items)
        return decode_collected_submission(raw)

    def register(self, submission):
        with closing(storage.connect_initialized(self.fixture.target)) as connection, connection:
            return add_collected_review_results(connection, self.fixture.target.project,
                self.fixture.basis["task_id"], submission, caller=self.fixture.caller,
                database_target=self.fixture.target)

    def test_two_passes_use_shared_gate_and_exact_inventory(self):
        submitted = self.submission()
        result = self.register(submitted)
        self.assertTrue(result["review_gate"]["satisfied"])
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            observed = review_answer_audit.read(connection, self.fixture.basis["project_id"],
                self.fixture.basis["task_id"], (submitted.preparation_id, submitted.submission_digest))
        self.assertEqual(observed["status"], "recorded")
        self.assertEqual(observed["entries"], [dispatch_entry(item, receipt["receipt"]["review_receipt_id"], submitted.submission_digest)
            for item, receipt in zip(submitted.items, result["receipts"])])

    def test_worker_sources_link_the_same_request_text_to_distinct_negative_and_unable_receipts(self):
        from task_governance_tool.review_answer_collection import worker_source
        from task_governance_tool.review_answer_values import basis_digest
        from task_governance_tool.review_repository import read_review_receipt_with_provenance

        items = []
        for slot, verdict in enumerate(("changes_requested", "unable_to_review"), 1):
            findings = [{"severity": "medium", "summary": "Recheck this route"}] if slot == 1 else []
            metadata, answer = self.fixture.metadata(slot, verdict, findings=findings)
            metadata["basis"].update(version=2, route="integrated")
            binding = metadata["binding"]
            binding.pop("dispatch_id")
            first_turn = binding.pop("initial_turn_id")
            binding.update(basis_digest=basis_digest(metadata["basis"]),
                binding_source=worker_source("reviewer_tracking"),
                tracking=dict(kind="initial", boundary="inclusive", boundary_turn_id=first_turn,
                              dispatch_id=f"tg_review_launch_{slot:032x}"))
            metadata.update(answer_source=worker_source("answer_observation"),
                            terminal_source=worker_source("terminal_observation"))
            metadata["original"]["path"] = f"reviews/result-{slot}.json"
            items.append(CollectedItem(slot, answer.raw, metadata, answer))
        self.assertEqual(items[0].metadata["basis"]["request_digest"], items[1].metadata["basis"]["request_digest"])
        submission = decode_collected_submission(frame_collected_submission(items[0].metadata["basis"]["preparation_id"], items))
        result = self.register(submission)
        self.assertFalse(result["review_gate"]["satisfied"])
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            for item, row in zip(items, result["receipts"], strict=True):
                receipt = row["receipt"]
                self.assertEqual(receipt["verdict"], item.answer.payload["verdict"])
                self.assertEqual([f["finding"]["summary"] for f in row["findings"]],
                                 [f["summary"] for f in item.answer.payload["findings"]])
                saved = read_review_receipt_with_provenance(connection, review_receipt_id=receipt["review_receipt_id"])
                host = saved["provenance"]["host_observation"]
                self.assertEqual(host["slot"], item.slot)
                self.assertEqual({key: host[key] for key in item.metadata["source_identity"]}, item.metadata["source_identity"])
                for name in ("binding_source", "answer_source", "terminal_source"):
                    self.assertEqual(host[name]["adapter"], "codex-app-server-worker-review")

    def test_storage_and_dispatch_share_each_collected_receipt_only_within_one_read(self):
        from task_governance_tool import review_answer_repository as repository
        for count in (1, 2, 8):
            with self.subTest(receipts=count), review_fixture(schema_version=30, contract=None) as fixture:
                self.fixture = fixture
                submitted = self.submission(("pass",) * count)
                saved = self.register(submitted)
                expected = [dispatch_entry(item, row["receipt"]["review_receipt_id"], submitted.submission_digest)
                    for item, row in zip(submitted.items, saved["receipts"])]
                with closing(storage.connect_initialized_readonly(fixture.target)) as connection:
                    admitted_transaction = connection.in_transaction
                    selected = (fixture.basis["project_id"], fixture.task_id)
                    with mock.patch.object(repository, "validate_provenance_relation",
                            wraps=repository.validate_provenance_relation) as provenance, \
                         mock.patch.object(repository, "validate_payload_findings",
                            wraps=repository.validate_payload_findings) as findings:
                        for repetition in (1, 2):
                            repository.validate_storage_rows(connection, review_task=selected)
                            self.assertEqual((provenance.call_count, findings.call_count), (count*repetition,)*2)
                            self.assertEqual(connection.in_transaction, admitted_transaction)
                        observed = repository.read_registration(connection, project_id=selected[0], task_id=selected[1],
                            preparation_id=submitted.preparation_id, submission_digest=submitted.submission_digest)
                        self.assertEqual(observed["entries"], expected)
                        self.assertEqual((provenance.call_count, findings.call_count), (count*3,)*2)

    def test_later_collected_read_rejects_changed_original_findings(self):
        from task_governance_tool import review_answer_repository as repository
        metadata, answer = self.fixture.metadata(1, findings=[dict(severity="low", summary="Original finding")])
        first = CollectedItem(1, answer.raw, metadata, answer)
        submitted = decode_collected_submission(frame_collected_submission(metadata['basis']['preparation_id'], (first,)))
        saved = self.register(submitted)
        finding_id = saved['receipts'][0]['findings'][0]['finding']['review_finding_id']
        with closing(storage.connect_initialized(self.fixture.target)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            repository.validate_storage_rows(connection)
            # Corrupt only a disposable fixture, inside a rolled-back scope.
            triggers = connection.execute("SELECT name FROM sqlite_schema WHERE type='trigger' AND tbl_name='review_findings'").fetchall()
            for trigger in triggers:
                connection.execute('DROP TRIGGER "' + trigger['name'].replace('"', '""') + '"')
            connection.execute("UPDATE review_findings SET summary='changed original' WHERE review_finding_id=?", (finding_id,))
            with self.assertRaises(storage.StorageError):
                repository.validate_storage_rows(connection)
            self.assertTrue(connection.in_transaction)
            connection.rollback()

    def test_required_collected_summaries_normalize_without_changing_original_payload(self):
        import json
        from task_governance_tool.review_answer import decode_answer
        from task_governance_tool.review_repository import read_review_receipt_with_provenance
        from task_governance_tool import schema_review_answers
        items=[]
        for slot,verdict in enumerate(("pass","changes_requested","unable_to_review"),1):
            metadata,answer=self.fixture.metadata(slot,verdict)
            declared=deepcopy(answer.payload)
            declared.update(summary=" \t\u3000Summary "+str(slot)+"\u3000\r\n ",
                findings=[dict(severity="low",summary=" \t\u3000Finding "+str(slot)+"\u3000 ")],
                checks=["  Source inspected  "],limitations=["\tDeclared limitation\u3000"])
            raw=b"```json\r\n"+json.dumps(declared,ensure_ascii=False).encode("utf-8")+b"\r\n```"
            answer=decode_answer(raw)
            metadata["original"].update(byte_length=len(raw),digest=answer.original_digest,
                payload_start=answer.payload_start,payload_length=answer.payload_length,payload_digest=answer.payload_digest)
            items.append(CollectedItem(slot,raw,metadata,answer))
        submitted=decode_collected_submission(frame_collected_submission(items[0].metadata["basis"]["preparation_id"],items))
        result=self.register(submitted)
        self.assertFalse(result["review_gate"]["satisfied"])
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            schema_review_answers.validate_storage(connection)
            for item,saved in zip(items,result["receipts"]):
                declared=item.answer.payload
                self.assertEqual(saved["receipt"]["summary"],declared["summary"].strip())
                self.assertEqual(saved["findings"][0]["finding"]["summary"],declared["findings"][0]["summary"].strip())
                stored=read_review_receipt_with_provenance(connection,review_receipt_id=saved["receipt"]["review_receipt_id"])
                attestation=stored["provenance"]["answer_attestation"]
                self.assertEqual(attestation["payload"],declared)
                self.assertEqual(attestation["original"],{key:value for key,value in item.metadata["original"].items() if key!="path"})
                self.assertEqual(submitted.items[item.slot-1].raw,item.raw)

    def test_second_receipt_storage_fault_rolls_back_entire_batch(self):
        import sqlite3
        from task_governance_tool import review_collected_results
        submitted = self.submission()
        actual = review_collected_results.add_review_receipt
        calls = []
        def write(*args, **kwargs):
            if calls:
                raise sqlite3.OperationalError("injected write failure")
            calls.append(True)
            return actual(*args, **kwargs)
        with mock.patch.object(review_collected_results, "add_review_receipt", side_effect=write):
            with self.assertRaises(sqlite3.OperationalError):
                self.register(submitted)
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM review_receipts").fetchone()[0], 0)

    def test_normal_show_exposes_unable_that_blocks_two_passes(self):
        from task_governance_tool.task_show_projection import show_task, build_task_show_data
        self.register(self.submission(("pass", "pass", "unable_to_review")))
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            result = show_task(connection, self.fixture.target.project,
                self.fixture.basis["task_id"], caller=self.fixture.caller, include_current_context=True)
        data = build_task_show_data(result, audit=False)["review_evidence"]
        self.assertEqual(data["counts"]["unable_current_generation"], 1)
        self.assertEqual(data["gate"]["qualifying_independent_passes"], 2)
        self.assertFalse(data["gate"]["satisfied"])
        self.assertEqual(len(data["current_receipts"]), 3)


class RetainedSourceAdmissionTests(TestCase):
    def setUp(self):
        self.fixture = self.enterContext(review_fixture(schema_version=30, contract=None))
        from task_governance_tool import review_continuation as values
        from task_governance_tool.review_answer_repository import read_native_collected_captures
        from task_governance_tool.review_answer_values import basis_digest
        predecessor, metadata, answer = self.fixture.collected_source_continuation()
        consumer = self.fixture.retain_collected_source(predecessor, metadata)
        current, current_answer = self.fixture.metadata(2)
        context = dict(continuation_id=consumer.continuation_id, sequence=consumer.sequence,
            selection_digest=values.selection_digest(consumer.selected))
        current["basis"]["continuation"] = context
        current["binding"].update(slot=1, basis_digest=basis_digest(current["basis"]))
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            captures = tuple(capture for capture, _ in read_native_collected_captures(connection, consumer.continuation_id))
        self.submitted = decode_collected_submission(frame_collected_submission(metadata["basis"]["preparation_id"],
            (CollectedItem(1, current_answer.raw, current, current_answer), CollectedItem(2, answer.raw, metadata, answer)),
            continuation=context, retained_originals=captures))

    def test_registration_uses_fresh_selected_and_exact_native_retained_sources(self):
        from task_governance_tool import review_answer_handoff as handoff
        resolution = SimpleNamespace(target=self.fixture.target, paths=SimpleNamespace(
            review_continuation_store=lambda *_: self.fixture.repo / "absent-transition.sqlite"))
        root = SimpleNamespace(basis=self.fixture.basis, preparation_id=self.submitted.preparation_id)
        admitted = []
        def service_for(_repo, _resolution, _root, basis, *, retained=False, registration=False):
            self.assertTrue(registration)
            items = tuple(item for item in self.submitted.items if item.metadata["basis"] == basis)
            admitted.append((basis["continuation"], retained))
            service = mock.Mock()
            context = mock.MagicMock()
            context.__enter__.return_value = (mock.Mock(), tuple((item.raw, item.metadata) for item in items))
            service.admission.return_value = context
            return service
        with mock.patch.object(handoff, "root_for", return_value=(resolution, root)), \
             mock.patch.object(handoff, "service_for", side_effect=service_for):
            with handoff.registration_admission(self.fixture.repo, self.submitted, self.fixture.caller):
                pass
        self.assertCountEqual(admitted, [(self.submitted.continuation, False),
            (self.submitted.items[1].metadata["basis"]["continuation"], True)])

    def test_old_context_requires_exact_native_capture_and_explicit_consumer_inventory(self):
        from task_governance_tool import review_answer_handoff as handoff
        from task_governance_tool.review_answer import AnswerError
        resolution = SimpleNamespace(target=self.fixture.target)
        item = self.submitted.items[1]
        handoff._admit_retained_items(resolution, self.submitted, (item,))
        changed = deepcopy(item.metadata)
        changed["binding"]["reviewer_key"] = "another-reviewer"
        bad_items = (replace(item, metadata=changed), replace(item, slot=1))
        for value in bad_items:
            with self.subTest(value=value.slot), self.assertRaises(AnswerError):
                handoff._admit_retained_items(resolution, self.submitted, (value,))
        for submitted in (replace(self.submitted, retained_originals=()), replace(self.submitted, continuation=None),
                replace(self.submitted, continuation={**self.submitted.continuation,
                    "continuation_id": "tg_review_continuation_" + "f" * 16})):
            with self.subTest(context=submitted.continuation), self.assertRaises(AnswerError):
                handoff._admit_retained_items(resolution, submitted, (item,))


class AdmissionSelectionTests(TestCase):
    def test_manual_recovery_request_rejects_partial_mixed_and_integrated_inventory(self):
        from tests.test_review_answer_pure_values import metadata_fixture
        from task_governance_tool.review_answer_transport import ManualRegistrationRecovery, LegacyItem
        meta, answer = metadata_fixture()
        meta["basis"]["route"] = "manual"
        from task_governance_tool.review_answer_values import basis_digest
        meta["binding"]["basis_digest"] = basis_digest(meta["basis"])
        submitted = decode_collected_submission(frame_collected_submission(meta["basis"]["preparation_id"],
            (CollectedItem(1, answer.raw, meta, answer),)))
        request = ManualRegistrationRecovery(submitted.preparation_id, submitted.submission_digest, (None,))
        request.require_submission(submitted, None)
        integrated = deepcopy(meta)
        integrated["basis"]["route"] = "integrated"
        for value, submission, basis in ((replace(request, receipt_ids=()), submitted, None),
                (replace(request, receipt_ids=[None]), submitted, None),
                (replace(request, submission_digest="sha256:" + "f" * 64), submitted, None),
                (replace(request, preparation_id="tg_review_preparation_" + "f" * 16), submitted, None),
                (request, submitted, object()),
                (request, replace(submitted, items=(LegacyItem(1, b"", "", {}, None),)), None),
                (request, replace(submitted, items=(replace(submitted.items[0], metadata=integrated),)), None)):
            with self.subTest(value=value, basis=basis), self.assertRaises(ReviewResultInputError):
                value.require_submission(submission, basis)

    def test_paired_selectors_and_audit_required(self):
        valid = dict(audit=True, collection_preparation="tg_review_preparation_" + "a"*16,
            collection_submission="sha256:" + "b"*64)
        self.assertEqual(review_answer_audit.selection(SimpleNamespace(**valid)), tuple(valid[k] for k in ("collection_preparation", "collection_submission")))
        for override in ({"audit": False}, {"collection_preparation": None}, {"collection_submission": "b"*64}):
            with self.assertRaises(Exception):
                review_answer_audit.selection(SimpleNamespace(**{**valid, **override}))
        self.assertIsNone(review_answer_audit.selection(SimpleNamespace(audit=True)))

    def test_unknown_registration_never_replays_on_absent_snapshot(self):
        from tests.test_review_answer_pure_values import metadata_fixture
        from task_governance_tool.review_answer import decode_answer
        meta, answer = metadata_fixture()
        submission = decode_collected_submission(frame_collected_submission(meta["basis"]["preparation_id"],
            (CollectedItem(1, answer.raw, meta, answer),)))
        core = mock.Mock()
        core.collection_registration.return_value = dict(status="absent", current_basis=None, entries=[])
        with self.assertRaises(HandoffError):
            registered_ids(core, submission.task_id, submission, basis=None, dispatched=True)
        core.register.assert_not_called()


class UndispatchedRecoveryTests(TestCase):
    """An outer reservation is recoverable only with complete source proof."""

    def setUp(self):
        from tests.test_review_answer_pure_values import metadata_fixture
        from task_governance_tool.review_answer_handoff import RegistrationAdmission
        items = []
        for slot in (1, 2):
            meta, answer = metadata_fixture()
            reviewer = f"10000000-0000-4000-8000-{slot:012x}"
            meta["binding"].update(slot=slot, reviewer_key="reviewer-"+str(slot),
                reviewer_session_id=reviewer)
            meta["source_identity"].update(reviewer_session_id=reviewer, message_id="message-"+str(slot))
            meta["original"]["path"] = f"reviews/result-{slot}.json"
            items.append(CollectedItem(slot, answer.raw, meta, answer))
        self.source_items = tuple(items)
        self.submission = decode_collected_submission(frame_collected_submission(
            items[0].metadata["basis"]["preparation_id"], items))
        self.records = [dict(registration=dict(state="not_started", submission_digest=None,
            receipt_id=None)) for _ in items]
        self.service = mock.Mock()
        self.service.repository.read.side_effect = lambda: deepcopy(self.records)
        self.admitted = RegistrationAdmission(self.submission,
            [(self.service, object(), self.submission.items)])
        self.core = mock.Mock()
        self.core.collection_registration.return_value = dict(status="absent", current_basis=None,
            preparation_id=self.submission.preparation_id,
            submission_digest=self.submission.submission_digest, entries=[], reason=None)
        self.active = False

    @contextmanager
    def admission(self, *unused):
        self.assertFalse(self.active, "collection admission was acquired recursively")
        self.active = True
        try:
            yield self.admitted
        finally:
            self.active = False

    def recover(self, *, observe_only=False, before_resume_write=None, basis=None):
        from task_governance_tool import review_answer_handoff
        with (mock.patch.object(review_answer_handoff, "registration_admission", self.admission),
              mock.patch.object(review_answer_handoff, "registration_write_scope", side_effect=_observed_sources)):
            return registered_ids(self.core, self.submission.task_id, self.submission,
                basis=basis or object(), dispatched=True, observe_only=observe_only,
                before_resume_write=before_resume_write)

    def test_continuation_framing_bounds_history_reads_and_checks_each_packet(self):
        from hashlib import sha256
        from pathlib import Path
        from tests.test_review_answer_pure_values import metadata_fixture
        from task_governance_tool import review_handoff_originals as originals, review_answer_handoff as handoff
        from task_governance_tool import review_continuation_handoff_repository as core, review_continuation
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository

        repo = Path.cwd()
        template = metadata_fixture()[0]["basis"]
        basis = template["execution_basis"]
        root = SimpleNamespace(version=2, packet_path="initial.json", result_paths=("missing.json",),
            preparation_id=template["preparation_id"], basis=basis, packet_digest="a"*64,
            route="integrated", collection_bases=(), worker_attempt_id=None)
        paths = mock.Mock()
        paths.review_continuation_store.return_value = repo / "rounds"
        paths.review_answer_collection_store.side_effect = lambda *args: repo / args[-1]
        resolution = SimpleNamespace(paths=paths, target=object())
        packets, inventories, rounds, expected = {}, {}, [], []
        for seq in range(1, 33):
            cid = f"tg_review_continuation_{seq:016x}"
            packet = f"round-{seq}/packet.json"
            digest = sha256(packet.encode()).hexdigest()
            results = tuple(f"round-{seq}/{slot}.json" for slot in range(1 if seq == 1 else 4))
            selection = dict(continuation_id=cid, sequence=seq, selection_digest="e"*64)
            issued = dict(template, version=2, continuation=selection, packet_digest="sha256:" + digest)
            inventories[cid] = tuple(dict(basis=issued, correction=None, tracking_state="current", path=path)
                                     for path in results)
            packets[packet] = dict(review_session_context=dict(version=2, preparation_id=root.preparation_id,
                project_id=basis["project_id"], execution_id=basis["execution_id"], continuation_id=cid,
                continuation_sequence=seq))
            rounds.append(SimpleNamespace(preparation_id=root.preparation_id, continuation_id=cid,
                continuation_sequence=seq, selection_digest=selection["selection_digest"], phase="published",
                packet_path=packet, packet_digest=digest, result_paths=results, rejected_answer_replacement=None,
                basis=basis, basis_digest=review_continuation.basis_digest(basis), answer_protocol="review-answer-v1",
                collection_basis_digests=(handoff.basis_digest(issued),)*len(results)))
            expected.extend((packet, path) for path in results)
        state = SimpleNamespace(basis=basis, records=tuple(rounds))

        def item(row, slot, ordinal, **kwargs):
            return SimpleNamespace(raw=row["path"].encode(), metadata={"original": {"path": row["path"]}})

        with (mock.patch.object(originals, "path_lexically_exists", side_effect=lambda path: path.parent != repo),
              mock.patch.object(originals.files, "checked_path", side_effect=lambda repo, name, **kw: name),
              mock.patch.object(originals.files, "read_bounded", side_effect=lambda path, limit: path.encode()),
              mock.patch.object(originals.files, "decode_packet", side_effect=lambda raw: packets[raw.decode()]),
              mock.patch.object(originals, "_collected_original", side_effect=lambda packet, path, _: (packet, path)),
              mock.patch.object(TransitionRepository, "read", return_value=tuple(rounds)) as history,
              mock.patch.object(core, "read_state", return_value=state) as native,
              mock.patch.object(handoff.CollectionRepository, "read", autospec=True,
                                side_effect=lambda store: inventories[store.path.name]),
              mock.patch.object(handoff.CollectionService, "_readback_item", side_effect=item) as slots,
              mock.patch.object(handoff._CollectionAdmission, "_preparation"),
              mock.patch.object(handoff, "connect_initialized_readonly"),
              mock.patch.object(handoff, "read_review_basis", return_value=basis),
              mock.patch.object(handoff, "_snapshot_basis", return_value=(
                  basis["target_base_revision"], basis["target_value"])) as captures):
            for historical in (False, True):
                result = originals.read_sources(repo, root, rounds, resolution=resolution,
                                                registered_state=state if historical else None)
                self.assertEqual(result, expected)
                self.assertEqual((history.call_count, native.call_count), (2, 0 if historical else 2))
                self.assertEqual((slots.call_count, captures.call_count), (125, 0 if historical else 64))
                for probe in (history, native, slots, captures):
                    probe.reset_mock()
            history.side_effect = [tuple(rounds), tuple(rounds[:-1])]
            with self.assertRaisesRegex(HandoffError, "review_continuation_conflict"):
                originals.read_sources(repo, root, rounds, resolution=resolution)
            history.side_effect = None
            native.side_effect = [state, SimpleNamespace(basis=basis, records=tuple(rounds[:-1]))]
            with self.assertRaisesRegex(HandoffError, "review_continuation_conflict"):
                originals.read_sources(repo, root, rounds, resolution=resolution)

    def test_worker_origin_busy_during_preliminary_and_writer_dedication(self):
        from task_governance_tool import delegated_review_history as history, review_resume, worker_review

        reviewers = [item.session_binding.session_id for item in self.submission.items]
        launch = SimpleNamespace(slots=[SimpleNamespace(reviewer_id=actor, slot=i, phase="bound")
                                        for i, actor in enumerate(reviewers, 1)])
        progress = mock.Mock(preparation_id=self.submission.preparation_id,
                             settled_results=("binding_mismatch", "ok"))
        self.admitted.worker_context = (".", mock.Mock(), mock.Mock())
        with (mock.patch.object(worker_review, "_read_issued_launch", return_value=(progress, launch)),
              mock.patch.object(history, "_issued_preparation", side_effect=RepositoryError("database_busy"))):
            self.assertEqual(history.observe_original_review_slots(".", None, progress).state, "unavailable")
            with review_resume.explicit_writes(mock.Mock(), mock.Mock()):
                with self.assertRaisesRegex(RepositoryError, "database_busy"):
                    self.recover()
                self.assertFalse(self.active)
                with self.assertRaisesRegex(RepositoryError, "database_busy"):
                    with self.admitted.hold_new_worker_sources():
                        self.fail("writer admitted without worker qualification")
            self.assertEqual(history.observe_original_review_slots(".", None, progress).state, "unavailable")
        self.core.register.assert_not_called()

    def test_busy_prior_collected_original_is_unavailable_only_in_history(self):
        from hashlib import sha256
        from task_governance_tool import review_handoff_originals as originals, review_resume

        raw = b"packet"
        root = SimpleNamespace(version=2, packet_path="packet", packet_digest=sha256(raw).hexdigest(),
                               preparation_id="prep", result_paths=("answer",))
        with (mock.patch.object(originals.files, "checked_path"),
              mock.patch.object(originals.files, "read_bounded", return_value=raw),
              mock.patch.object(originals.files, "decode_packet", return_value={"review_session_context": {"version": 1}}),
              mock.patch.object(originals.files, "require_ignored_material"),
              mock.patch.object(originals.files, "original_absent", return_value=False),
              mock.patch.object(originals, "read_original", side_effect=RepositoryError("database_busy"))):
            observe = originals.observe_collected_initial_originals
            self.assertEqual(observe(".", None, root).originals[0].state, "unavailable")
            with review_resume.explicit_writes(mock.Mock(), mock.Mock()), self.assertRaisesRegex(RepositoryError, "database_busy"):
                observe(".", None, root)

    def test_nested_inventory_reads_preserve_only_confirmed_contention_on_resume(self):
        from task_governance_tool import review_answer_repository as repository, review_resume

        connection = mock.Mock()
        error = sqlite3.OperationalError("busy")
        selectors = dict(project_id="p", task_id="t", preparation_id="a", submission_digest="d")
        connection.execute.side_effect = error
        with review_resume.explicit_writes(mock.Mock(), mock.Mock()):
            self.assertEqual(repository.read_registration(connection, **selectors)["status"], "unknown")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            with self.assertRaisesRegex(RepositoryError, "database_busy"):
                repository.read_registration(connection, **selectors)
        self.assertEqual(repository.read_registration(connection, **selectors)["status"], "unknown")

        connection.execute.side_effect = None
        connection.execute.return_value = []
        with (mock.patch.object(repository, "_historical_dispatch_rows", side_effect=error),
              mock.patch("task_governance_tool.review_continuation_repository.historical_continuation_rows", return_value={})):
            self.assertEqual(repository.historical_registration_candidates(connection, "t", 1, 1).problem, "unavailable")
            with review_resume.explicit_writes(mock.Mock(), mock.Mock()), self.assertRaisesRegex(RepositoryError, "database_busy"):
                repository.historical_registration_candidates(connection, "t", 1, 1)

    def test_resume_source_admission_preserves_native_preparation_contention(self):
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from task_governance_tool import review_answer_finalization as answers, review_answer_handoff as handoff
        from task_governance_tool import review_resume as recovery
        from task_governance_tool.review_preparation_repository import PreparationRepository

        repo = Path(self.enterContext(TemporaryDirectory()))
        path = repo / "prep.sqlite"
        journal = PreparationRepository(path)
        journal.lock_path.write_bytes(b"1")
        db = self.enterContext(closing(sqlite3.connect(path)))
        db.execute("CREATE TABLE fixture (id INTEGER)")
        db.execute("BEGIN EXCLUSIVE")
        paths = mock.Mock()
        paths.review_preparation_store.return_value = path
        basis = self.submission.items[0].metadata["basis"]["execution_basis"]
        resolution = SimpleNamespace(paths=paths, target=SimpleNamespace(project=SimpleNamespace(
            project_id=basis["project_id"])))
        self.core.repo = repo
        self.core.caller.require.return_value = basis["parent_session_id"]
        driver = SimpleNamespace(resolution=resolution, caller=self.core.caller, task_id=self.submission.task_id,
                                 generation=basis["target_generation"])
        record = SimpleNamespace(basis=dict(basis, parent_thread_id=basis["parent_session_id"]))
        session = SimpleNamespace(closed=False, _worker_scope=nullcontext)
        worker = recovery.ResumeWorker()
        self.addCleanup(worker.close)

        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from task_governance_tool.review_wait_runtime.review_wait_repository import ObservationBusy
        with self.assertRaises(ObservationBusy):
            journal.read_current(observation=True)
        with recovery.explicit_writes(driver, mock.Mock()), self.assertRaises(RepositoryError) as transition:
            TransitionRepository(path).read()
        self.assertEqual(transition.exception.code, "database_busy")

        def execute():
            with recovery.explicit_writes(driver, mock.Mock()):
                recovery.stage(stage)
                if stage == "originals":
                    answers.original_preparation(driver, record)
                else:
                    registered_ids(self.core, driver.task_id, self.submission, basis=object(), dispatched=True)
                return {"ok": True}

        for stage in ("originals", "registration"):
            with (self.subTest(stage=stage), mock.patch.object(handoff, "resolve", return_value=resolution),
                  mock.patch.object(recovery, "_save") as save):
                self.assertEqual(worker.start(session, driver, "b"*64, "basis", execute), "resume_accepted")
                worker.thread.join(5)
                self.assertFalse(worker.thread.is_alive())
                self.assertTrue(save.call_args.args[2])
                result = save.call_args.args[3]
                self.assertEqual((result["stage"], result["reason"]), (stage, "database_busy"))
                self.core.register.assert_not_called()
        with self.assertRaises(ObservationBusy):
            journal.read_current(observation=True)
        db.rollback()
        with recovery.explicit_writes(driver, mock.Mock()), self.assertRaises(RepositoryError) as invalid:
            answers.original_preparation(driver, record)
        self.assertEqual(invalid.exception.code, "state_unreadable")

    def test_registration_recovery_distinguishes_source_and_native_stops(self):
        from task_governance_tool import review_answer_finalization as answers, review_answer_handoff as handoff
        from task_governance_tool import review_finalization as finalization, review_resume as recovery

        driver = object.__new__(finalization.Finalizer)
        driver.core, driver.repo, driver.task_id, driver.resolution = self.core, "repo", self.submission.task_id, mock.Mock()
        basis = {key: "same" for key in finalization.FinalizationBasis.__dataclass_fields__}
        record = SimpleNamespace(basis=basis, continuation_id=None, registration="dispatching")
        root = SimpleNamespace(version=2, basis=dict(basis, parent_session_id="same"), collection_bases=[{}],
            preparation_id=self.submission.preparation_id, result_paths=("one", "two"))
        state = {"review_evidence": {"counts": {"receipts_current_generation": 1}}}
        driver.observe_completion_basis = mock.Mock(return_value=(None, state))
        offer = dict(task_id=driver.task_id, target_generation=1)
        with (mock.patch.object(answers, "original_preparation", return_value=root),
              mock.patch.object(handoff, "service_for", return_value=self.service)):
            for case in ("source", "native", "absent"):
                with self.subTest(case=case), recovery.observe_intake(offer, "a"*64):
                    recovery.stage("task")
                    self.service.readback_items.side_effect = HandoffError("collection_unavailable") if case == "source" else None
                    self.service.readback_items.return_value = self.source_items
                    if case == "native":
                        self.core.collection_registration.return_value.update(status="conflict", reason="partial_inventory")
                    elif case == "absent":
                        self.core.collection_registration.return_value.update(status="absent", reason=None)
                        self.assertIsNone(driver.observe_registration_recovery(record)[2])
                        self.assertEqual(recovery._active.get().stage, "task")
                        continue
                    with self.assertRaises(HandoffError) as stopped:
                        driver.observe_registration_recovery(record)
                    recovery.failed(stopped.exception.code)
                    trace = recovery._active.get()
                    expected = ("originals", "collection_unavailable") if case == "source" else (
                        "registration", "finalization_registration_incomplete")
                    self.assertEqual((trace.stage, trace.failure), expected)
        self.core.register.assert_not_called()

    def test_resume_reconciles_a_confirmed_batch_without_attempting_a_new_registration(self):
        from task_governance_tool.review_collected_results import dispatch_entry

        with self.assertRaises(HandoffError) as absent:
            self.recover(observe_only=True)
        self.assertEqual(absent.exception.code, "reconciliation_required")
        self.core.register.assert_not_called()
        self.service.repository.read.assert_not_called()
        ids = tuple(f"tg_review_receipt_{slot:016x}" for slot in (1, 2))
        for record in self.records:
            record["registration"].update(state="dispatched", submission_digest=self.submission.submission_digest)
        observed = self.core.collection_registration.return_value
        observed.update(status="recorded", current_basis=True,
            entries=[dispatch_entry(item, receipt_id, self.submission.submission_digest)
                for item, receipt_id in zip(self.submission.items, ids, strict=True)])
        self.assertEqual(self.recover(observe_only=True), ids)
        self.core.register.assert_not_called()
        self.assertEqual(self.service.confirm_registration_locked.call_count, 2)

    def test_unstarted_finalizer_cannot_acknowledge_an_inexact_native_batch(self):
        from task_governance_tool.review_collected_results import dispatch_entry

        entries = [dispatch_entry(item, f"tg_review_receipt_{slot:016x}", self.submission.submission_digest)
                   for slot, item in enumerate(self.submission.items, 1)]
        reserve = mock.Mock()
        for status, current, rows in (
            ("recorded", True, entries[:-1]),
            ("recorded", True, list(reversed(entries))),
            ("recorded", False, entries),
            ("conflict", None, []),
        ):
            with self.subTest(status=status, current=current, rows=rows):
                self.core.collection_registration.return_value.update(status=status, current_basis=current,
                    entries=rows, reason="source_mismatch" if status == "conflict" else None)
                with self.assertRaises(HandoffError) as refusal:
                    registered_ids(self.core, self.submission.task_id, self.submission, basis=object(),
                        dispatched=False, before_registration_write=reserve)
                self.assertEqual(refusal.exception.code, "finalization_registration_unknown")
        reserve.assert_not_called()
        self.core.register.assert_not_called()
        self.service.confirm_registration_locked.assert_not_called()

    def test_resume_keeps_first_source_proof_failure_without_reauthorizing(self):
        from task_governance_tool import review_resume
        from task_governance_tool.review_answer_handoff import RegistrationAdmission
        from task_governance_tool.review_answer import AnswerError

        selectors = {"task_id": self.submission.task_id, "target_generation": 1}
        self.records[0]["registration"].update(state="unknown", submission_digest=self.submission.submission_digest)
        for error, code in ((RepositoryError("database_busy"), "database_busy"),
                            (AnswerError("registration_unknown", reason="effect_unknown"), "registration_unknown"),
                            (OSError("private"), "finalization_registration_unknown")):
            with (mock.patch.object(RegistrationAdmission, "require_settled_recovery", side_effect=error),
                  self.assertRaises(HandoffError) as refusal,
                  review_resume.observe_intake(selectors, "b"*64)):
                trace = review_resume._active.get()
                self.recover()
            self.assertEqual(refusal.exception.code, code if code == "database_busy" else "finalization_registration_unknown")
            self.assertEqual(trace.failure, code)
            self.core.register.assert_not_called()

    def test_either_inventory_read_preserves_busy_after_leases_close_without_a_trace(self):
        from task_governance_tool.review_finalization_basis import FinalizationBasis
        basis = self.submission.items[0].metadata["basis"]["execution_basis"]
        admitted = FinalizationBasis.from_record(SimpleNamespace(basis=dict(basis,
            parent_thread_id=basis["parent_session_id"])))
        for row in self.records:
            row["registration"].update(state="dispatched", submission_digest=self.submission.submission_digest)
        authorize = mock.Mock()
        for read in (1, 2):
            inventory = self.service.repository.read
            inventory.reset_mock()
            inventory.side_effect = [deepcopy(self.records)] * (read-1) + [RepositoryError("database_busy")]
            with self.subTest(read=read), self.assertRaises(RepositoryError if read == 1 else HandoffError) as refusal:
                self.recover(before_resume_write=authorize, basis=admitted)
            self.assertEqual(refusal.exception.code, "database_busy")
            self.assertEqual(inventory.call_count, read)
            self.assertFalse(self.active)
            authorize.assert_not_called()
            self.core.register.assert_not_called()
            self.service.mark_registration_locked.assert_not_called()

    def test_both_inventory_reads_keep_busy_when_source_release_is_unconfirmed(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from task_governance_tool import review_resume
        from task_governance_tool.review_answer_collection_repository import CollectionRepository
        from task_governance_tool.review_finalization_basis import FinalizationBasis
        from task_governance_tool.review_wait_runtime.review_wait_repository import classify_resume_reads

        path = Path(self.enterContext(TemporaryDirectory())) / "source.sqlite"
        path.touch()
        repository = CollectionRepository(path)
        repository.lock_path.write_bytes(b"1")
        basis = self.submission.items[0].metadata["basis"]["execution_basis"]
        admitted = FinalizationBasis.from_record(SimpleNamespace(basis=dict(basis,
            parent_thread_id=basis["parent_session_id"])))
        for row in self.records:
            row["registration"].update(state="dispatched", submission_digest=self.submission.submission_digest)

        @contextmanager
        def serial(*args):
            with repository.serial_snapshot():
                yield self.admitted

        self.admission = serial
        authorize = mock.Mock()
        for read in (1, 2):
            self.service.repository.read.side_effect = [deepcopy(self.records)] * (read-1) + [RepositoryError("database_busy")]
            with (self.subTest(read=read), mock.patch.object(repository, "read", return_value=self.records),
                  review_resume.observe_intake(dict(task_id=self.submission.task_id, target_generation=1), "b"*64),
                  classify_resume_reads(), failing_unlock(), self.assertRaises((RepositoryError, HandoffError)) as refusal):
                self.recover(before_resume_write=authorize, basis=admitted)
            self.assertEqual(refusal.exception.code, "database_busy")
            stopped = refusal.exception if read == 1 else refusal.exception.__cause__
            self.assertEqual(stopped.__cause__.code, "state_unreadable")
            authorize.assert_not_called()
            self.core.register.assert_not_called()
        with (mock.patch.object(repository, "read", return_value=self.records), classify_resume_reads(),
              self.assertRaisesRegex(RepositoryError, "^state_unreadable$"), failing_unlock(), repository.serial_snapshot()):
            pass

    def test_resume_requires_complete_non_dispatch_proof_before_reauthorizing_a_writer(self):
        authorized = mock.Mock(side_effect=lambda: self.assertFalse(self.active))
        ids = tuple(f"tg_review_receipt_{slot:016x}" for slot in (1, 2))
        self.core.register.return_value = dict(receipts=[dict(receipt=dict(review_receipt_id=rid)) for rid in ids])
        before = deepcopy(self.records)
        self.records[0]["registration"].update(state="unknown", submission_digest=self.submission.submission_digest)
        with self.assertRaises(HandoffError):
            self.recover(before_resume_write=authorized)
        authorized.assert_not_called()
        self.core.register.assert_not_called()
        self.records[:] = before
        with self.assertRaises(HandoffError):
            self.recover(observe_only=True, before_resume_write=authorized)
        authorized.assert_not_called()
        self.core.register.assert_not_called()
        self.assertEqual(self.recover(before_resume_write=authorized), ids)
        authorized.assert_called_once_with()
        self.core.register.assert_called_once()

    def test_complete_positive_proof_reenters_only_normal_writer_outside_leases(self):
        def register(*args, **kwargs):
            self.assertFalse(self.active)
            with self.admitted.dispatch():  # The real writer repeats this under new leases.
                return dict(receipts=[dict(receipt=dict(review_receipt_id=value)) for value in ("one", "two")])
        self.core.register.side_effect = register
        before = deepcopy(self.records)
        self.assertEqual(self.recover(), ("one", "two"))
        self.core.register.assert_called_once()
        self.assertEqual(self.records, before)

    def test_any_dispatched_unknown_or_registered_source_blocks_entire_batch(self):
        for slot in (0, 1):
            for state in ("dispatched", "unknown", "registered"):
                self.records[slot]["registration"] = dict(state=state,
                    submission_digest=self.submission.submission_digest,
                    receipt_id="receipt" if state == "registered" else None)
                with self.subTest(slot=slot, state=state), self.assertRaises(HandoffError):
                    self.recover()
                self.core.register.assert_not_called()
                self.service.mark_registration_locked.assert_not_called()
            self.records[slot]["registration"] = dict(state="not_started", submission_digest=None, receipt_id=None)

    def test_empty_partial_duplicate_or_noncollected_proof_never_qualifies(self):
        from task_governance_tool.review_answer_handoff import RegistrationAdmission
        for items in ((), self.submission.items[:1], (self.submission.items[0],)*2):
            self.admitted = RegistrationAdmission(self.submission,
                [(self.service, object(), items)])
            with self.subTest(items=len(items)), self.assertRaises(HandoffError):
                self.recover()
        self.admitted = RegistrationAdmission(replace(self.submission,
            items=(SimpleNamespace(slot=1), self.submission.items[1])),
            [(self.service, object(), self.submission.items)])
        self.assertFalse(self.admitted.prove_not_dispatched())
        self.core.register.assert_not_called()

    def test_uncertain_conflicting_or_different_audit_never_enters_source_proof(self):
        initial = deepcopy(self.core.collection_registration.return_value)
        for changed in (dict(status="unknown"), dict(status="conflict"),
                dict(preparation_id="different"), dict(submission_digest="different"),
                dict(reason="partial_inventory"), dict(reason="source_mismatch"), dict(extra=None)):
            self.core.collection_registration.return_value = {**initial, **changed}
            with self.subTest(changed=changed), self.assertRaises(HandoffError):
                self.recover()
        self.core.collection_registration.return_value = {key: value for key, value in initial.items() if key != "reason"}
        with self.assertRaises(HandoffError):
            self.recover()
        self.service.repository.read.assert_not_called()
        self.core.register.assert_not_called()

    def test_losing_writer_race_is_rejected_before_any_dispatch(self):
        from task_governance_tool.review_answer import AnswerError
        def register(*args, **kwargs):
            self.assertFalse(self.active)
            self.records[1]["registration"].update(state="dispatched",
                submission_digest=self.submission.submission_digest)
            with self.admitted.dispatch():
                self.fail("a raced source was dispatched twice")
        self.core.register.side_effect = register
        with self.assertRaises(AnswerError):
            self.recover()
        self.service.mark_registration_locked.assert_not_called()

    def test_changed_original_metadata_fails_full_admission_before_source_proof(self):
        from task_governance_tool import review_answer_handoff as handoff
        root = SimpleNamespace(version=2, result_paths=("reviews/result-1.json", "reviews/result-2.json"))
        sources = [(item.raw, deepcopy(item.metadata)) for item in self.submission.items]
        sources[1][1]["source_identity"]["message_id"] = "changed-message"
        entered = mock.MagicMock()
        entered.__enter__.return_value = (object(), tuple(sources))
        self.service.admission.return_value = entered
        caller = mock.Mock()
        caller.require.return_value = self.submission.items[0].metadata["basis"]["execution_basis"]["parent_session_id"]
        with mock.patch.object(handoff, "root_for", return_value=(object(), root)), \
             mock.patch.object(handoff, "service_for", return_value=self.service):
            with self.assertRaises(ReviewResultInputError):
                with handoff.registration_admission("unused", self.submission, caller):
                    self.fail("changed source metadata was admitted")
        self.service.repository.read.assert_not_called()


class RegistrationObservationTests(TestCase):
    """The existing check exposes facts without creating a recovery permit."""

    admission = UndispatchedRecoveryTests.admission

    def setUp(self):
        UndispatchedRecoveryTests.setUp(self)
        self.record = SimpleNamespace(continuation_id=None, packet_path="reviews/packet.json",
            receipt_ids=(), retained_receipt_ids=(), original_locations=(),
            result_paths=("reviews/result-1.json", "reviews/result-2.json"),
            originals=tuple((b.binding.session_id, b.binding.original_result_digest)
                for b in self.submission.bindings))
        self.finalizer = mock.Mock(repo="unused", task_id=self.submission.task_id,
            core=self.core)
        self.finalizer.journal.read.return_value = self.record
        self.finalizer.journal.serial.return_value = mock.MagicMock()

    def observe(self):
        from task_governance_tool import review_answer_handoff, review_handoff_originals
        from task_governance_tool.review_answer_finalization import registration_observation
        with mock.patch.object(review_answer_handoff, "registration_admission", self.admission), \
             mock.patch.object(review_handoff_originals, "submission", return_value=(self.submission.task_id, self.submission.raw)):
            return registration_observation(self.finalizer, self.record)

    def assert_readonly(self):
        self.core.register.assert_not_called()
        self.core.complete.assert_not_called()
        self.finalizer.journal.advance.assert_not_called()
        self.finalizer.journal.observe_reviewers.assert_not_called()
        self.finalizer.journal.serial.assert_called_once_with()
        self.service.mark_registration_locked.assert_not_called()
        self.service.confirm_registration_locked.assert_not_called()

    def test_conflicting_dispatch_receipts_prevent_an_absence_observation(self):
        self.record.receipt_ids = ("tg_review_receipt_" + "1"*16,)
        result = self.observe()
        self.assertEqual((result["classification"], result["reason"]), ("unavailable", "basis_changed"))
        self.core.collection_registration.assert_not_called()
        self.assert_readonly()

    def test_complete_sources_and_exact_public_audit_are_observed_without_mutation(self):
        before = deepcopy(self.records)
        def lookup(*unused):
            self.assertTrue(self.active, "native read must remain under every source lease")
            return dict(status="absent", current_basis=None, entries=[], reason=None,
                preparation_id=self.submission.preparation_id, submission_digest=self.submission.submission_digest)
        self.core.collection_registration.side_effect = lookup
        result = self.observe()
        self.assertEqual(set(result), {"version", "preparation_id", "submission_digest", "native", "sources", "classification", "reason"})
        self.assertEqual((result["classification"], result["reason"]), ("not_dispatched", None))
        self.assertEqual(result["sources"], [dict(slot=slot, source_slot=slot, protocol="review-answer-v1",
            state="not_started", receipt_id=None, submission_digest_match="absent") for slot in (1, 2)])
        self.assertEqual((result["preparation_id"], result["submission_digest"]),
            (self.submission.preparation_id, self.submission.submission_digest))
        self.assertEqual(self.records, before)
        self.assertFalse(self.active)
        self.assert_readonly()

    def test_dispatched_unknown_and_recorded_sources_have_distinct_facts(self):
        for row in self.records:
            row["registration"].update(state="dispatched", submission_digest=self.submission.submission_digest)
        self.records[1]["registration"]["state"] = "unknown"
        result = self.observe()
        self.assertEqual(result["classification"], "dispatched")
        self.assertEqual([row["state"] for row in result["sources"]], ["dispatched", "unknown"])
        receipt_ids = ["tg_review_receipt_"+str(slot)*16 for slot in (1, 2)]
        self.core.collection_registration.return_value.update(status="recorded", current_basis=True,
            entries=[dispatch_entry(item, receipt, self.submission.submission_digest)
                for item, receipt in zip(self.submission.items, receipt_ids)])
        self.records[0]["registration"].update(state="registered", receipt_id=receipt_ids[0])
        result = self.observe()
        self.assertEqual(result["classification"], "recorded")
        self.assertEqual(result["sources"][0]["receipt_id"], receipt_ids[0])
        self.core.register.assert_not_called()
        self.service.confirm_registration_locked.assert_not_called()

    def test_mixed_states_changed_digest_and_native_conflicts_never_look_settled(self):
        self.records[0]["registration"].update(state="dispatched", submission_digest="sha256:"+"f"*64)
        result = self.observe()
        self.assertEqual((result["classification"], result["reason"]), ("inconsistent", "source_native_mismatch"))
        self.assertEqual(result["sources"][0]["submission_digest_match"], "different")
        for status, reason, classification in (("conflict", "partial_inventory", "inconsistent"),
                ("unknown", "inventory_unavailable", "unavailable")):
            self.core.collection_registration.return_value.update(status=status, reason=reason)
            result = self.observe()
            self.assertEqual((result["classification"], result["reason"]), (classification, "native_"+status))
            self.assertEqual(len(result["sources"]), 2)

    def test_mixed_legacy_inventory_has_no_invented_source_registration(self):
        from task_governance_tool.review_answer_transport import LegacyItem
        from task_governance_tool.review_answer_handoff import RegistrationAdmission
        from task_governance_tool.review_answer_finalization import _classify_registration
        legacy = LegacyItem(2, b"", "", {}, None)
        submitted = replace(self.submission, items=(self.submission.items[0], legacy))
        admitted = RegistrationAdmission(submitted, [(self.service, object(), submitted.items[:1])])
        sources = admitted.registration_states()
        self.assertEqual(sources[1], dict(slot=2, protocol="legacy-review-result-v1", source_slot=None,
            state=None, submission_digest_match=None, receipt_id=None))
        self.assertEqual(_classify_registration(self.core.collection_registration.return_value, sources),
            ("inconsistent", "mixed_protocol"))

    def test_invalid_or_partial_sources_and_bad_native_shapes_return_no_prefix(self):
        original_groups = self.admitted.groups
        self.admitted.groups = [(self.service, object(), self.submission.items[:1])]
        result = self.observe()
        self.assertEqual((result["classification"], result["reason"], result["sources"]),
            ("unavailable", "source_unavailable", []))
        self.core.collection_registration.assert_not_called()
        self.admitted.groups = original_groups
        self.records[1]["registration"]["receipt_id"] = "SENTINEL-private"
        self.assertEqual(self.observe()["sources"], [])
        self.records[1]["registration"]["receipt_id"] = None
        initial = deepcopy(self.core.collection_registration.return_value)
        for changed in (dict(reason="partial_inventory"), dict(private="SENTINEL-private"),
                dict(submission_digest="different"), dict(entries=[{"private": "SENTINEL-private"}])):
            self.core.collection_registration.return_value = {**initial, **changed}
            result = self.observe()
            self.assertEqual((result["classification"], result["reason"], result["sources"], result["native"]),
                ("unavailable", "native_unavailable", [], None))
            self.assertNotIn("SENTINEL", str(result))

    def test_busy_and_cleanup_failure_are_sanitized_and_never_create_a_lock(self):
        manager = self.finalizer.journal.serial.return_value
        manager.__enter__.side_effect = RepositoryError("writer_busy")
        result = self.observe()
        self.assertEqual((result["classification"], result["reason"]), ("unavailable", "busy"))
        self.core.collection_registration.assert_not_called()
        self.assert_readonly()
        manager.__enter__.side_effect = None
        manager.__exit__.side_effect = OSError("SENTINEL private cleanup")
        result = self.observe()
        self.assertEqual((result["classification"], result["reason"], result["native"], result["sources"]),
            ("unavailable", "finalization_unavailable", None, []))
        self.assertNotIn("SENTINEL", str(result))

    def test_changed_record_and_original_binding_stay_unavailable(self):
        self.finalizer.journal.read.return_value = object()
        self.assertEqual(self.observe()["reason"], "basis_changed")
        self.finalizer.journal.read.return_value = self.record
        self.record.originals = ()
        self.assertEqual(self.observe()["reason"], "submission_unavailable")
        self.core.collection_registration.assert_not_called()

    def test_source_lease_cleanup_failure_discards_the_complete_projection(self):
        normal = self.admission
        @contextmanager
        def cleanup_failure(*args):
            with normal(*args) as admitted:
                yield admitted
            raise OSError("SENTINEL source cleanup detail")
        self.admission = cleanup_failure
        result = self.observe()
        self.assertEqual((result["classification"], result["reason"], result["sources"], result["native"]),
            ("unavailable", "source_unavailable", [], None))
        self.assertNotIn("SENTINEL", str(result))
        self.assert_readonly()

    def test_valid_legacy_submission_keeps_existing_check_shape(self):
        from task_governance_tool import review_session_transport
        with mock.patch.object(review_session_transport, "decode_submission", return_value=object()):
            self.assertIsNone(self.observe())
        self.core.collection_registration.assert_not_called()
        self.service.repository.read.assert_not_called()


@contextmanager
def _observed_sources(_repo, _submission, _caller, write_scope, *, finalization_basis=None):
    with write_scope():
        yield lambda: None


class RegistrationBoundaryTests(TestCase):
    """Keep the real atomic writer while injecting only lifecycle failures."""

    submission = RegistrationTests.submission

    def setUp(self):
        self.fixture = self.enterContext(review_fixture(schema_version=30, contract=None))
        self.context = SimpleNamespace(repo=self.fixture.repo,
            caller=self.fixture.caller,
            args=SimpleNamespace(task_id=self.fixture.basis["task_id"],
                user_approved_reviewers=()))
        self.admitted = mock.Mock()
        self.admitted.manual_recovery.return_value = None
        self.admitted.dispatch.return_value = mock.MagicMock()
        self.admission = mock.MagicMock()
        self.admission.__enter__.return_value = self.admitted
        self.admission.__exit__.return_value = False
        self.enterContext(mock.patch.object(review_answer_registration,
            "registration_admission", return_value=self.admission))
        self.enterContext(mock.patch.object(review_answer_registration,
            "registration_write_scope", side_effect=_observed_sources))
        self.writer = self.enterContext(mock.patch.object(review_answer_registration,
            "add_collected_review_results", wraps=add_collected_review_results))
        self.submitted = self.submission()

    def register(self):
        return review_answer_registration.register(self.context, self.fixture.target,
            self.submitted)

    def assert_inventory(self, count, result=None):
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM review_receipts").fetchone()[0], count)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM review_collection_dispatches").fetchone()[0], int(bool(count)))
            observed = review_answer_audit.read(connection, self.fixture.basis["project_id"],
                self.fixture.basis["task_id"],
                (self.submitted.preparation_id, self.submitted.submission_digest))
        self.assertEqual(observed["status"], "recorded" if count else "absent")
        if result is not None:
            self.assertEqual(observed["entries"], [dispatch_entry(item,
                row["receipt"]["review_receipt_id"], self.submitted.submission_digest)
                for item, row in zip(self.submitted.items, result["receipts"])])

    def assert_saved_warning(self, result, warnings):
        self.assertTrue(result["review_gate"]["satisfied"])
        self.assertEqual(len(result["receipts"]), 2)
        self.assertEqual(warnings, [{
            "code": "collection_registration_acknowledgement_unavailable",
            "message": "Review results were recorded. Collection acknowledgement is unresolved; do not resubmit."}])
        self.writer.assert_called_once()
        self.admitted.dispatch.assert_called_once_with()
        self.assert_inventory(2, result)

    def test_success_confirms_the_real_committed_result_once(self):
        result, warnings = self.register()
        self.assertEqual(warnings, [])
        self.writer.assert_called_once()
        self.admitted.dispatch.assert_called_once_with()
        self.admitted.confirm.assert_called_once_with(result)
        self.assert_inventory(2, result)

    def test_confirmation_failure_keeps_committed_result(self):
        self.admitted.confirm.side_effect = OSError("SENTINEL private confirmation detail")
        result, warnings = self.register()
        self.assert_saved_warning(result, warnings)
        self.admitted.confirm.assert_called_once_with(result)

    def test_admission_exit_failure_keeps_confirmed_committed_result(self):
        self.admission.__exit__.side_effect = RepositoryError("SENTINEL private lease detail")
        result, warnings = self.register()
        self.assert_saved_warning(result, warnings)
        self.admitted.confirm.assert_called_once_with(result)

    def test_confirmation_and_admission_exit_failure_have_one_saved_warning(self):
        self.admitted.confirm.side_effect = OSError("SENTINEL private confirmation detail")
        self.admission.__exit__.side_effect = OSError("SENTINEL private cleanup detail")
        result, warnings = self.register()
        self.assert_saved_warning(result, warnings)
        self.admitted.confirm.assert_called_once_with(result)

    def test_connection_close_failure_keeps_committed_result_without_confirmation(self):
        connection = storage.connect_initialized(self.fixture.target)
        wrapped = _ConnectionCleanupFailure(connection, "close")
        with mock.patch.object(review_answer_registration, "connect_initialized", return_value=wrapped):
            result, warnings = self.register()
        self.assert_saved_warning(result, warnings)
        self.admitted.confirm.assert_not_called()

    def test_admission_entry_failure_opens_no_writer(self):
        self.admission.__enter__.side_effect = RepositoryError("SENTINEL private entry detail")
        with mock.patch.object(review_answer_registration, "connect_initialized") as connect:
            with self.assertRaises(ReviewResultInputError) as caught:
                self.register()
        self.assertEqual(caught.exception.code, "collection_unavailable")
        self.assertEqual(caught.exception.message, "collected review answer: incomplete")
        connect.assert_not_called()
        self.writer.assert_not_called()
        self.admitted.dispatch.assert_not_called()
        self.admitted.confirm.assert_not_called()
        self.assert_inventory(0)

    def test_dispatch_failure_opens_no_writer(self):
        self.admitted.dispatch.side_effect = HandoffError()
        with mock.patch.object(review_answer_registration, "connect_initialized") as connect:
            with self.assertRaises(ReviewResultInputError) as caught:
                self.register()
        self.assertEqual(caught.exception.code, "collection_unavailable")
        connect.assert_not_called()
        self.writer.assert_not_called()
        self.admitted.confirm.assert_not_called()
        self.assert_inventory(0)

    def test_partial_core_write_failure_rolls_back_without_confirmation(self):
        from task_governance_tool import review_collected_results
        actual = review_collected_results.add_review_receipt
        calls = []
        def write(*args, **kwargs):
            if calls:
                raise sqlite3.OperationalError("SENTINEL injected write failure")
            result = actual(*args, **kwargs)
            calls.append(result)
            return result
        with mock.patch.object(review_collected_results, "add_review_receipt", side_effect=write):
            with self.assertRaises(sqlite3.OperationalError):
                self.register()
        self.assertEqual(len(calls), 1)
        self.writer.assert_called_once()
        self.admitted.confirm.assert_not_called()
        self.assert_inventory(0)

    def test_sqlite_commit_failure_rolls_back_without_saved_success(self):
        connection = storage.connect_initialized(self.fixture.target)
        commit_attempts = []
        def authorize(action, operation, *unused):
            if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT":
                commit_attempts.append(operation)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        connection.set_authorizer(authorize)
        with mock.patch.object(review_answer_registration, "connect_initialized", return_value=connection):
            with self.assertRaises(sqlite3.DatabaseError):
                self.register()
        self.assertEqual(commit_attempts, ["COMMIT"])
        self.writer.assert_called_once()
        self.admitted.confirm.assert_not_called()
        self.assert_inventory(0)

    def test_uncertain_transaction_exit_does_not_infer_commit_or_replay(self):
        connection = storage.connect_initialized(self.fixture.target)
        wrapped = _ConnectionCleanupFailure(connection, "transaction_exit")
        with mock.patch.object(review_answer_registration, "connect_initialized", return_value=wrapped):
            with self.assertRaises(OSError):
                self.register()
        self.writer.assert_called_once()
        self.admitted.confirm.assert_not_called()
        # The test can inspect the actual effect; the interrupted caller cannot
        # infer it from an unsuccessful transaction exit or return success.
        self.assert_inventory(2)


class _ConnectionCleanupFailure:
    def __init__(self, connection, phase):
        self.connection, self.phase = connection, phase

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def __enter__(self):
        self.connection.__enter__()
        return self

    def __exit__(self, *error):
        result = self.connection.__exit__(*error)
        if self.phase == "transaction_exit" and error[0] is None:
            raise OSError("SENTINEL lost transaction acknowledgement")
        return result

    def close(self):
        self.connection.close()
        if self.phase == "close":
            raise OSError("SENTINEL private connection cleanup detail")


class ManualRegistrationRecoveryTests(TestCase):
    """Real saved originals, source leases and native registration transactions."""

    def setUp(self):
        from task_governance_tool import review_answer_handoff as handoff
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool.review_answer import decode_answer
        from task_governance_tool.review_answer_collection import CollectionService, source
        from task_governance_tool.review_answer_collection_repository import CollectionRepository

        self.fixture = self.enterContext(review_fixture(schema_version=30, contract=None))
        originals = [self.fixture.metadata(1, "changes_requested", [
            dict(severity="medium", summary="Preserve the blocking finding"),
            dict(severity="low", summary="Preserve the advisory finding")]),
            self.fixture.metadata(2, "unable_to_review", [
                dict(severity="low", summary="Preserve the partial review finding")])]
        paths = ("reviews/result-1.json", "reviews/result-2.json")
        (self.fixture.repo / "reviews").mkdir()
        self.store = CollectionRepository(self.fixture.repo / "collection.sqlite3")
        self.store.initialize(tuple(metadata["basis"] for metadata, _ in originals))
        self.service = CollectionService(self.fixture.repo, self.store,
            original_paths=paths, admit_basis=mock.Mock())
        # Only fixed-path location/current-admission and ignore policy are fixture
        # seams. Publication, exact byte readback, leases and native checks run.
        self.enterContext(mock.patch.object(files, "require_ignored"))
        items = []
        for slot, (metadata, answer) in enumerate(originals, 1):
            self.service.bind(slot, metadata["binding"])
            self.service.observe(slot, dict(source_identity=metadata["source_identity"],
                answer_bytes=answer.raw, complete=True, terminal="completed",
                answer_source=source("answer_observation"),
                terminal_source=source("terminal_observation")))
            raw, saved = self.service.readback(slot)
            items.append(CollectedItem(slot, raw, saved, decode_answer(raw)))
        self.submitted = decode_collected_submission(frame_collected_submission(
            items[0].metadata["basis"]["preparation_id"], items))
        root = SimpleNamespace(version=2, result_paths=paths,
            basis=self.fixture.basis, preparation_id=self.submitted.preparation_id)
        resolution = SimpleNamespace(target=self.fixture.target, paths=SimpleNamespace(
            review_continuation_store=lambda *_: self.fixture.repo / "absent-transition.sqlite"))
        self.enterContext(mock.patch.object(handoff, "root_for", return_value=(resolution, root)))
        self.enterContext(mock.patch.object(handoff, "service_for", return_value=self.service))
        self.enterContext(mock.patch.object(review_answer_registration,
            "registration_write_scope", side_effect=_observed_sources))
        self.context = SimpleNamespace(repo=self.fixture.repo, caller=self.fixture.caller,
            args=SimpleNamespace(task_id=self.fixture.task_id, user_approved_reviewers=()))
        self.writer = self.enterContext(mock.patch.object(review_answer_registration,
            "add_collected_review_results", wraps=add_collected_review_results))
        self.dispatch = self.enterContext(mock.patch.object(self.service,
            "mark_registration_locked", wraps=self.service.mark_registration_locked))
        self.originals = tuple((self.fixture.repo / path).read_bytes() for path in paths)
        self.metadata = tuple(deepcopy(item.metadata) for item in self.submitted.items)

    def register(self):
        return review_answer_registration.register(self.context, self.fixture.target, self.submitted)

    def registrations(self):
        return [record["registration"] for record in self.store.read()]

    def reserve(self):
        self.service.mark_registration((1, 2), self.submitted.submission_digest)

    def snapshot(self):
        tables = ("review_receipts", "review_findings", "review_collection_sources",
            "review_collection_dispatches", "review_collection_dispatch_entries",
            "review_receipt_provenance_v2", "review_receipt_sessions",
            "review_receipt_judgments", "task_events", "evidence_references")
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            return {table: [tuple(row) for row in connection.execute("SELECT * FROM " + table)]
                for table in tables}

    def assert_originals_unchanged(self):
        for item, raw, metadata in zip(self.submitted.items, self.originals, self.metadata):
            self.assertEqual((self.fixture.repo / metadata["original"]["path"]).read_bytes(), raw)
            self.assertEqual(item.raw, raw)
            self.assertEqual(item.metadata, metadata)
        self.assertTrue(all(not row.get("retired_registrations") for row in self.store.read()))

    def test_database_busy_after_dispatch_recovers_originals_once_and_preserves_all_findings(self):
        before = self.snapshot()
        with mock.patch.object(review_answer_registration, "connect_initialized",
                side_effect=storage.StorageError("database_busy", "task database is busy")):
            with self.assertRaises(storage.StorageError) as caught:
                self.register()
        self.assertEqual(caught.exception.code, "database_busy")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([row["state"] for row in self.registrations()], ["dispatched"] * 2)
        self.writer.assert_not_called()
        result, warnings = self.register()
        self.assertEqual(warnings, [])
        self.assertEqual(self.dispatch.call_count, 1)
        self.assertEqual([row["receipt"]["verdict"] for row in result["receipts"]],
            ["changes_requested", "unable_to_review"])
        self.assertEqual([finding["finding"]["summary"] for row in result["receipts"]
            for finding in row["findings"]], ["Preserve the blocking finding",
                "Preserve the advisory finding", "Preserve the partial review finding"])
        self.assertFalse(result["review_gate"]["satisfied"])
        self.assertEqual([row["receipt_id"] for row in self.registrations()],
            [row["receipt"]["review_receipt_id"] for row in result["receipts"]])
        after = self.snapshot()
        repeated, warnings = self.register()
        self.assertEqual((repeated, warnings), (result, []))
        self.assertEqual(self.snapshot(), after)
        self.assertEqual(len(after["review_receipts"]), 2)
        self.assertEqual(len(after["review_findings"]), 3)
        self.assert_originals_unchanged()

    def test_lost_confirmation_recovers_exact_committed_ids_without_new_native_rows(self):
        with mock.patch.object(self.service, "confirm_registration_locked",
                side_effect=OSError("SENTINEL lost collection acknowledgement")):
            result, warnings = self.register()
        self.assertEqual([warning["code"] for warning in warnings],
            ["collection_registration_acknowledgement_unavailable"])
        self.assertNotIn("SENTINEL", str(warnings))
        before = self.snapshot()
        repeated, warnings = self.register()
        self.assertEqual((repeated, warnings), (result, []))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.dispatch.call_count, 1)
        self.assert_originals_unchanged()

    def test_unknown_source_and_partially_confirmed_exact_batch_can_acknowledge(self):
        self.reserve()
        with self.store.serial() as lease:
            self.service.unknown_registration_locked(lease, (2,), self.submitted.submission_digest)
        actual = self.service.confirm_registration_locked
        def fail_second(lease, slot, digest, receipt_id):
            if slot == 2:
                raise OSError("lost second acknowledgement")
            return actual(lease, slot, digest, receipt_id)
        with mock.patch.object(self.service, "confirm_registration_locked", side_effect=fail_second):
            result, warnings = self.register()
        self.assertEqual(len(warnings), 1)
        self.assertEqual([row["state"] for row in self.registrations()], ["registered", "unknown"])
        before = self.snapshot()
        self.assertEqual(self.register(), (result, []))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.dispatch.call_count, 1)

    def test_recovery_holds_source_lease_through_native_commit_close_and_confirmation(self):
        self.reserve()
        actual_connect = review_answer_registration.connect_initialized
        owner = self
        def assert_locked():
            with owner.assertRaises(RepositoryError):
                with owner.store.serial():
                    owner.fail("source lease was released before registration settled")
        class ObservedConnection(_ConnectionCleanupFailure):
            def __exit__(self, *error):
                assert_locked()
                return super().__exit__(*error)
            def close(self):
                assert_locked()
                return super().close()
        def connect(target, **options):
            assert_locked()
            self.assertTrue(options["operation_local"])
            self.assertEqual(options["review_task_id"], self.fixture.task_id)
            return ObservedConnection(actual_connect(target, **options), "observe")
        actual_confirm = self.service.confirm_registration_locked
        def confirm(*args):
            assert_locked()
            return actual_confirm(*args)
        with mock.patch.object(review_answer_registration, "connect_initialized", side_effect=connect), \
                mock.patch.object(self.service, "confirm_registration_locked", side_effect=confirm):
            self.assertEqual(self.register()[1], [])

    def test_busy_source_or_changed_saved_original_rejects_before_native_connection(self):
        self.reserve()
        before = self.snapshot()
        with mock.patch.object(review_answer_registration, "connect_initialized") as connect:
            with self.store.serial(), self.assertRaises(ReviewResultInputError):
                self.register()
            path = self.fixture.repo / self.metadata[1]["original"]["path"]
            path.write_bytes(self.originals[1] + b" ")
            with self.assertRaises(ReviewResultInputError):
                self.register()
            connect.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_partial_dispatch_and_conflicting_submission_digest_reject_before_writer(self):
        before = self.snapshot()
        self.service.mark_registration((1,), self.submitted.submission_digest)
        with self.assertRaises(ReviewResultInputError):
            self.register()
        self.service.mark_registration((2,), "sha256:" + "f" * 64)
        with self.assertRaises(ReviewResultInputError):
            self.register()
        self.writer.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_unsettled_publication_rejects_saved_file_without_native_or_source_writes(self):
        from task_governance_tool.review_answer_collection_repository import _encode
        record = self.store.read()[0]
        record["attempts"][0]["publication"]["state"] = "unknown"
        # Model a lost original-publication acknowledgement in the disposable
        # operational store; a physical file alone cannot settle that effect.
        with closing(sqlite3.connect(self.store.path)) as connection, connection:
            connection.execute("UPDATE slots SET record_json=? WHERE slot=1", (_encode(record),))
        before, sources = self.snapshot(), self.store.read()
        with mock.patch.object(review_answer_registration, "connect_initialized") as connect:
            with self.assertRaises(ReviewResultInputError) as caught:
                self.register()
            self.assertEqual(caught.exception.code, "save_unknown")
            connect.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.store.read(), sources)
        self.assert_originals_unchanged()

    def test_registered_source_without_native_effect_is_not_absence_permission(self):
        self.reserve()
        self.service.confirm_registration(1, self.submitted.submission_digest,
            "tg_review_receipt_" + "f" * 16)
        before = self.snapshot()
        with self.assertRaises(ReviewResultInputError):
            self.register()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.registrations()[0]["receipt_id"], "tg_review_receipt_" + "f" * 16)

    def test_conflicting_confirmed_receipt_is_not_repaired_from_native_inventory(self):
        with mock.patch.object(self.service, "confirm_registration_locked", side_effect=OSError):
            self.register()
        self.service.confirm_registration(1, self.submitted.submission_digest,
            "tg_review_receipt_" + "f" * 16)
        before = self.snapshot()
        with self.assertRaises(ReviewResultInputError):
            self.register()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.registrations()[0]["receipt_id"], "tg_review_receipt_" + "f" * 16)

    def assert_native_residue_rejected(self, tables):
        with mock.patch.object(self.service, "confirm_registration_locked", side_effect=OSError):
            self.register()
        # Deliberate malformed native state is confined to this disposable DB.
        with closing(storage.connect(self.fixture.db)) as connection, connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            guards = SettledRecoveryTests.remove_guards(connection)
            for table in tables:
                connection.execute("DELETE FROM " + table)
            for guard in guards:
                connection.execute(guard)
        def raw_state():
            with closing(storage.connect(self.fixture.db)) as connection:
                return tuple(connection.iterdump())
        before, states = raw_state(), self.registrations()
        with self.assertRaises((storage.StorageError, ReviewResultInputError)):
            self.register()
        self.assertEqual(raw_state(), before)
        self.assertEqual(self.registrations(), states)
        self.assert_originals_unchanged()

    def test_partial_native_dispatch_inventory_never_becomes_recovery_permission(self):
        self.assert_native_residue_rejected(("review_collection_dispatches",))

    def test_native_source_residue_without_dispatch_never_becomes_recovery_permission(self):
        self.assert_native_residue_rejected(("review_collection_dispatches", "review_collection_dispatch_entries"))

    def test_target_mutation_after_source_admission_rejects_without_registering(self):
        from tests.verification_receipt_test_support import set_target, FINGERPRINT_B
        from task_governance_tool.reviews import ReviewEvidenceError
        self.reserve()
        actual_connect = review_answer_registration.connect_initialized
        def connect(target, **options):
            set_target(self.fixture.db, self.fixture.repo, self.fixture.task_id, fingerprint=FINGERPRINT_B)
            return actual_connect(target, **options)
        with mock.patch.object(review_answer_registration, "connect_initialized", side_effect=connect), \
                self.assertRaises(ReviewEvidenceError) as caught:
            self.register()
        self.assertEqual(caught.exception.code, "review_target_mismatch")
        self.assertEqual(len(self.snapshot()["review_receipts"]), 0)
        self.assertEqual([row["state"] for row in self.registrations()], ["dispatched"] * 2)

    def test_block_and_resume_same_owner_same_execution_rejects_old_answers_inside_writer(self):
        from task_governance_tool.tasks import edit_task
        from task_governance_tool.task_ownership import read_basis
        from task_governance_tool.task_values import TaskValidationError
        self.reserve()
        actual_connect = review_answer_registration.connect_initialized
        def connect(target, **options):
            for change in (dict(status="blocked", blocked_reason="Temporary review registration block"),
                    dict(status="in_progress")):
                with closing(storage.connect_initialized(target)) as changed, changed:
                    edit_task(changed, target.project, self.fixture.task_id,
                        database_target=target, caller=self.fixture.caller, **change)
            with closing(storage.connect_initialized_readonly(target)) as observed:
                owner = read_basis(observed, project_id=target.project.project_id, task_id=self.fixture.task_id)
            self.assertEqual(owner.execution_id, self.fixture.basis["execution_id"])
            self.assertEqual(owner.owner_session_id, self.fixture.basis["parent_session_id"])
            self.assertGreater(owner.generation, self.fixture.basis["ownership_generation"])
            return actual_connect(target, **options)
        with mock.patch.object(review_answer_registration, "connect_initialized", side_effect=connect), \
                self.assertRaises(TaskValidationError) as caught:
            self.register()
        self.assertEqual(caught.exception.code, "task_ownership_changed")
        self.assertEqual(len(self.snapshot()["review_receipts"]), 0)
        self.assertEqual([row["state"] for row in self.registrations()], ["dispatched"] * 2)
        self.assert_originals_unchanged()


def staged_material(repo):
    from tests.test_m242_runner_git import git, commit
    from task_governance_tool import git_snapshot
    git(repo, "init", "--quiet")
    (repo / ".gitignore").write_bytes(b"/reviews/\n/.taskgov/\n")
    git(repo, "add", "--", ".gitignore")
    commit(repo, "Initial review material")
    (repo / "material.txt").write_bytes(b"reviewed\n")
    git(repo, "add", "--", "material.txt")
    return git_snapshot.capture_git_snapshot(repo)


class RegistrationCheckoutTests(TestCase):
    def test_final_dispatch_requires_original_checkout_even_at_identical_base(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tests.test_m242_runner_git import git
        from task_governance_tool import review_finalization as final

        repo = Path(self.enterContext(TemporaryDirectory())).resolve()
        snapshot = staged_material(repo)
        (repo / "reviews").mkdir(exist_ok=True)
        driver = object.__new__(final.Finalizer)
        driver.repo = repo
        driver._matched_state = mock.Mock()
        record = SimpleNamespace(branch=final.git.branch(repo), packet_path="reviews/packet.json",
            result_paths=("reviews/a.json",), original_locations=(),
            basis={"target_base_revision": snapshot.base_revision, "target_value": snapshot.fingerprint})

        def observe(collected):
            return driver._observe_dispatch_inputs(record, registration_locations=(), collected=collected)

        checks = [observe(collected)[0] for collected in (False, True)]
        for check in checks:
            check()
        for switch in (("-c", "same-base"), ("--detach",)):
            git(repo, "switch", "-q", *switch)
            for check in checks:
                with self.assertRaises(final.files.HandoffIgnoreUnavailable):
                    check()
            for collected in (False, True):
                with self.subTest(switch=switch, collected=collected), self.assertRaises(
                        final.git.FinalizationGitError) as stop:
                    observe(collected)
                self.assertEqual(stop.exception.code, "review_target_mismatch")


class SettledRecoveryTests(TestCase):
    """Actual storage, with only physical source admission replaced by a fixture."""

    def test_split_index_refresh_preserves_only_identical_backing_material(self):
        import os
        from tests.test_m242_runner_git import git
        from task_governance_tool import review_answer_handoff as handoff, review_finalization_git
        from task_governance_tool.review_handoff_git_inputs import GitInputsChanged

        repo = self.fixture.repo
        snapshot = staged_material(repo)
        git(repo, "update-index", "--split-index")
        shared = review_finalization_git._shared_index_path(repo)
        self.assertIsNotNone(shared)
        basis = replace(self.basis, target_kind="git_snapshot", target_value=snapshot.fingerprint,
                        target_base_revision=snapshot.base_revision)
        paths = ("reviews/packet.json", "reviews/a.json", "reviews/b.json")
        authority = mock.Mock(packet_path=paths[0], result_paths=paths[1:])
        authority.root.basis = {"target_kind": "git_snapshot"}
        observations = []

        @contextmanager
        def dispatch():
            git(repo, "ls-files", "--stage")
            os.utime(shared, (1234567890, 1234567890))
            latest = handoff.files.observe_ignored_paths(repo, paths)
            observations.append(latest.inputs)
            yield latest

        with (mock.patch.object(handoff, "_registration_groups", return_value=[(self.submitted.items, (None, None))]),
              mock.patch.object(handoff, "service_for", return_value=SimpleNamespace(admit_basis=authority)),
              handoff.registration_write_scope(repo, self.submitted, self.context.caller, dispatch,
                                               finalization_basis=basis) as confirm):
            confirm()
            sealed = observations[0]
            with self.assertRaises(GitInputsChanged):
                sealed.after_dispatch_reads(replace(sealed, shared_digest=b"changed"))
            os.utime(shared, (1234567891, 1234567891))
            with self.assertRaises(handoff.files.HandoffIgnoreUnavailable):
                confirm()
        shared.rename(shared.with_suffix(".preserved"))
        shared.write_bytes(shared.with_suffix(".preserved").read_bytes())
        replaced = handoff.files.observe_ignored_paths(repo, paths)
        self.assertEqual(sealed.shared_digest, replaced.inputs.shared_digest)
        with self.assertRaises(GitInputsChanged):
            sealed.after_dispatch_reads(replaced.inputs)

    def test_eight_current_slots_capture_git_once_per_distinct_admission(self):
        from uuid import uuid4
        from task_governance_tool import review_continuation as continuation
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import (
            RequestRound, TransitionRepository)
        from tests.test_m242_runner_git import git
        from task_governance_tool import git_snapshot, review_answer_handoff as handoff
        from task_governance_tool.review_answer_collection import CollectionService, CollectionInvalidated, worker_source

        repo = self.fixture.repo
        snapshot = staged_material(repo)
        execution = dict(self.fixture.basis, target_kind="git_snapshot", target_value=snapshot.fingerprint,
                         target_base_revision=snapshot.base_revision)
        paths = tuple(f"reviews/{slot}.json" for slot in range(8))
        root = SimpleNamespace(basis=execution, preparation_id="tg_review_preparation_" + "c"*16)
        repository = handoff.CollectionRepository(repo / "inventory.sqlite3")
        basis = dict(self.fixture.metadata()[0]["basis"], version=2, route="integrated", execution_basis=execution)
        repository.initialize((basis,) * len(paths))
        setup = CollectionService(repo, repository, original_paths=paths, admit_basis=mock.Mock(),
                                  check_worker_binding=mock.Mock())
        reviewers = []
        for slot in range(1, 9):
            binding = self.fixture.metadata(slot)[0]["binding"]
            reviewers.append(binding["reviewer_session_id"])
            binding.pop("dispatch_id")
            binding.update(basis_digest=handoff.basis_digest(basis), binding_source=worker_source("reviewer_tracking"),
                tracking=dict(kind="initial", boundary="inclusive", boundary_turn_id=binding.pop("initial_turn_id"),
                              dispatch_id=f"tg_review_launch_{slot:032x}"))
            setup.bind(slot, binding)
        records = repository.read()
        stores = mock.Mock()
        transitions = TransitionRepository(repo / "transitions.sqlite3")
        stores.review_continuation_store.return_value = transitions.path
        # A fenced selection of another reviewer still permits these eight initial answers.
        selected = (continuation.SelectedReviewer(str(uuid4()), "supplement", None, "Follow up"),)
        row = RequestRound(root.preparation_id, "tg_review_continuation_" + "c"*16, 1,
            continuation.basis_digest(execution), "e"*64, continuation.selection_digest(selected),
            0, None, None, None, packet_path="round/packet.json", result_paths=("round/answer.json",))
        with transitions.serial(create=True) as lease:
            transitions.fence(lease, row)
        history = (SimpleNamespace(preparation_id=row.preparation_id, continuation_id=row.continuation_id,
                                   basis=execution, selected=selected),)
        admission = handoff._CollectionAdmission(repo, SimpleNamespace(target=self.fixture.target, paths=stores),
            root, repository, (), "reviews/packet.json", "digest", paths, True, False, None)
        service = CollectionService(repo, repository, original_paths=paths, admit_basis=admission)
        with (mock.patch.object(repository, "read", wraps=repository.read) as reads,
              mock.patch.object(handoff._CollectionAdmission, "_issued") as issued,
              mock.patch.object(handoff._CollectionAdmission, "_preparation"),
              mock.patch.object(handoff, "_admit_fresh_source", wraps=handoff._admit_fresh_source) as reviewer,
              mock.patch.object(handoff._CollectionAdmission, "_packet"),
              mock.patch.object(handoff, "read_review_basis", return_value=execution),
              mock.patch("task_governance_tool.review_continuation_repository.read_continuations", return_value=history),
              mock.patch.object(TransitionRepository, "read", autospec=True,
                                side_effect=TransitionRepository.read) as rounds,
              mock.patch.object(service, "_readback_item") as readback,
              mock.patch.object(git_snapshot, "capture_git_snapshot", wraps=git_snapshot.capture_git_snapshot) as capture):
            with service.admission_items() as (_, items):
                self.assertEqual(len(items), 8)
            self.assertEqual((capture.call_count, reads.call_count, rounds.call_count), (1, 2, 1))
            self.assertEqual([call.args[4]["reviewer_session_id"] for call in reviewer.call_args_list], reviewers)
            with service.admission(tuple(range(1, 9))) as (_, items):
                self.assertEqual(len(items), 8)
            self.assertEqual((capture.call_count, reads.call_count, rounds.call_count), (2, 4, 2))
            self.assertEqual((issued.call_count, reviewer.call_count, readback.call_count), (16, 16, 16))
            changed = deepcopy(records)
            changed[-1]["binding"] = None
            with (mock.patch.object(repository, "read", side_effect=[records, changed]),
                  self.assertRaises(handoff.AnswerError), service.admission((1,))):
                self.fail("change outside the selected slots went undetected")
            (repo / "material.txt").write_bytes(b"changed\n")
            git(repo, "add", "--", "material.txt")
            with self.assertRaises(CollectionInvalidated), service.admission():
                self.fail("stale Git material admitted")
            self.assertEqual((capture.call_count, reads.call_count, rounds.call_count), (4, 5, 4))

    def test_collected_writer_rechecks_git_after_connect_for_both_versions(self):
        from tests.test_m242_runner_git import git, commit
        from task_governance_tool import git_snapshot, review_answer_handoff as handoff

        repo = self.fixture.repo
        git(repo, "init", "--quiet")
        (repo / ".gitignore").write_bytes(b"/reviews/\n/.taskgov/\n")
        git(repo, "add", "--", ".gitignore")
        commit(repo, "Initial review material")
        authority = mock.Mock(packet_path="reviews/packet.json", result_paths=("reviews/a.json", "reviews/b.json"))
        authority.root.basis = {"target_kind": "git_snapshot"}
        actual = review_answer_registration.connect_initialized

        for version in (1, 2):
            items = deepcopy(self.submitted.items)
            for item in items:
                item.metadata["basis"]["version"] = version
            for drift in ("index", "head"):
                path = repo / "material.txt"
                path.write_text(f"reviewed {version} {drift}\n", encoding="utf-8")
                git(repo, "add", "--", path.name)
                snapshot = git_snapshot.capture_git_snapshot(repo)
                basis = replace(self.basis, target_kind="git_snapshot", target_value=snapshot.fingerprint,
                                target_base_revision=snapshot.base_revision)

                def delayed(*args, **kwargs):
                    self.assertTrue(self.active)
                    if drift == "index":
                        path.write_bytes(b"changed during connection\n")
                        git(repo, "add", "--", path.name)
                    else:
                        git(repo, "switch", "-q", "-c", f"other-{version}")
                    return actual(*args, **kwargs)

                with (self.subTest(version=version, drift=drift),
                      mock.patch.object(review_answer_registration, "registration_write_scope",
                                        handoff.registration_write_scope),
                      mock.patch.object(handoff, "_registration_groups", return_value=[(items, (None, None))]),
                      mock.patch.object(handoff, "service_for", return_value=SimpleNamespace(admit_basis=authority)),
                      mock.patch.object(review_answer_registration, "connect_initialized", side_effect=delayed) as opened,
                      self.assertRaises(ReviewResultInputError) as stopped):
                    self.register(basis=basis)
                opened.assert_called_once()
                self.assertEqual(stopped.exception.code, "collection_unavailable")
                self.writer.assert_not_called()
                self.assertEqual(self.count(), 0)
                self.service.confirm_registration_locked.assert_not_called()

    def test_resume_retains_authority_reason_before_public_collection_translation(self):
        from task_governance_tool import review_resume
        selectors = {"task_id": self.context.args.task_id, "target_generation": 1}
        for site in (1, 2):
            for code in ("service_closed", "finalization_unavailable"):
                confirm = mock.Mock(side_effect=[None] * site + [HandoffError(code)])
                with (self.subTest(site=site, code=code), self.assertRaises(ReviewResultInputError) as stopped,
                      review_resume.observe_intake(selectors, "a"*64),
                      review_resume.registration_permission(confirm)):
                    trace = review_resume._active.get()
                    review_resume.stage("registration")
                    self.register()
                self.assertEqual(stopped.exception.code, "collection_unavailable")
                self.assertEqual((trace.stage, trace.failure), ("registration", code))
                self.assertEqual(confirm.call_count, site + 1)
        self.writer.assert_not_called()
        self.assertEqual(self.count(), 0)

    def test_resume_preserves_distinct_collection_stops(self):
        from task_governance_tool import review_resume
        from task_governance_tool.review_answer import AnswerError
        selectors = {"task_id": self.context.args.task_id, "target_generation": 1}
        for code, reason in (("binding_mismatch", "identity"), ("registration_unknown", "effect_unknown"),
                             ("collection_unavailable", "transport_unavailable")):
            with (mock.patch.object(review_answer_registration, "registration_admission",
                                    side_effect=AnswerError(code, reason=reason)),
                  self.assertRaises(ReviewResultInputError) as stopped,
                  review_resume.observe_intake(selectors, "b"*64)):
                trace = review_resume._active.get()
                self.register()
            self.assertEqual((stopped.exception.code, trace.failure), (code, code))
        self.writer.assert_not_called()

    def test_integrated_writer_keeps_source_admission_contention_distinct(self):
        from task_governance_tool.review_handoff_scope import ReviewHandoffScopeError
        for code, failure in (("database_busy", ReviewHandoffScopeError),
                              ("finalization_project_unavailable", ReviewResultInputError)):
            with mock.patch.object(review_answer_registration, "registration_admission",
                                   side_effect=ReviewHandoffScopeError(code)), self.assertRaises(failure) as stopped:
                self.register()
            if code == "database_busy":
                self.assertEqual(stopped.exception.code, code)
        self.writer.assert_not_called()
        self.assertEqual(self.count(), 0)

    def test_v1_integrated_writer_checks_staged_basis_before_entering_effect_scope(self):
        from task_governance_tool import review_answer_handoff as handoff
        from contextlib import nullcontext
        from pathlib import Path

        items = deepcopy(self.submitted.items)
        for item in items:
            item.metadata["basis"]["version"] = 1
        basis = replace(self.basis, target_kind="git_snapshot", target_value="sha256:" + "1"*64,
                        target_base_revision="2"*40)
        authority = mock.Mock(packet_path="packet", result_paths=("a", "b"))
        service = SimpleNamespace(admit_basis=authority)
        observed = mock.Mock()
        scope = mock.Mock(side_effect=nullcontext)
        with (mock.patch.object(handoff, "_registration_groups", return_value=[(items, (None, None))]),
              mock.patch.object(handoff, "service_for", return_value=service),
              mock.patch.object(handoff, "observe_collection_git", return_value=observed) as capture,
              mock.patch.object(handoff, "use_collection_git", side_effect=lambda value: nullcontext()),
              mock.patch.object(handoff.files, "require_current_ignore")):
            for snapshot in (None, (basis.target_base_revision, "sha256:" + "3"*64),
                             ("4"*40, basis.target_value)):
                observed.snapshot = snapshot
                with self.assertRaises(ReviewResultInputError) as stopped:
                    with handoff.registration_write_scope(Path("."), self.submitted, None, scope,
                                                          finalization_basis=basis):
                        self.fail("unproven snapshot admitted")
                self.assertEqual(stopped.exception.code,
                                 "collection_unavailable" if snapshot is None else "binding_mismatch")
                self.assertTrue(capture.call_args.kwargs["snapshot_needed"])
                scope.assert_not_called()
            observed.snapshot = (basis.target_base_revision, basis.target_value)
            with handoff.registration_write_scope(Path("."), self.submitted, None, scope,
                                                  finalization_basis=basis):
                scope.assert_called_once()
            observed.snapshot = None
            with handoff.registration_write_scope(Path("."), self.submitted, None, scope):
                self.assertFalse(capture.call_args.kwargs["snapshot_needed"])

    def setUp(self):
        self.fixture = self.enterContext(review_fixture(schema_version=30, contract=None))
        from task_governance_tool.review_answer_handoff import RegistrationAdmission
        from task_governance_tool.review_answer_transport import SettledRegistrationRecovery
        from task_governance_tool.review_answer_values import basis_digest
        from task_governance_tool.review_finalization_basis import FinalizationBasis
        items = []
        for item in RegistrationTests.submission(self).items:
            meta = deepcopy(item.metadata)
            meta["basis"]["route"] = "integrated"
            meta["binding"]["basis_digest"] = basis_digest(meta["basis"])
            items.append(replace(item, metadata=meta))
        self.submitted = decode_collected_submission(frame_collected_submission(items[0].metadata["basis"]["preparation_id"], items))
        values = {**self.fixture.basis, "parent_thread_id": self.fixture.basis["parent_session_id"]}
        self.basis = FinalizationBasis(**{key: values[key] for key in FinalizationBasis.__dataclass_fields__})
        self.request = SettledRegistrationRecovery(self.submitted.preparation_id, self.submitted.submission_digest)
        self.context = SimpleNamespace(repo=self.fixture.repo, caller=self.fixture.caller,
            args=SimpleNamespace(task_id=self.fixture.basis["task_id"], user_approved_reviewers=()))
        self.records = [dict(registration=dict(state="dispatched", submission_digest=self.submitted.submission_digest,
            receipt_id=None)) for _ in self.submitted.items]
        self.service = mock.Mock()
        self.service.repository.read.side_effect = lambda: deepcopy(self.records)
        self.service.confirm_registration_locked.side_effect = self.confirm
        self.admitted = RegistrationAdmission(self.submitted, [(self.service, object(), self.submitted.items)])
        self.active = False
        self.enterContext(mock.patch.object(review_answer_registration, "registration_admission", self.admission))
        self.enterContext(mock.patch.object(review_answer_registration,
            "registration_write_scope", side_effect=_observed_sources))
        self.writer = self.enterContext(mock.patch.object(review_answer_registration,
            "add_collected_review_results", wraps=add_collected_review_results))

    @contextmanager
    def admission(self, *unused):
        if self.active:
            raise RepositoryError("writer_busy")
        self.active = True
        try:
            yield self.admitted
        finally:
            self.active = False

    def confirm(self, lease, slot, digest, receipt):
        self.assertTrue(self.active)
        self.assertEqual(digest, self.submitted.submission_digest)
        self.records[slot-1]["registration"].update(state="registered", receipt_id=receipt)

    def register(self, *, request=True, basis=True):
        return review_answer_registration.register(self.context, self.fixture.target, self.submitted,
            finalization_basis=self.basis if basis is True else basis,
            registration_recovery=self.request if request is True else request)

    def count(self):
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            return connection.execute("SELECT COUNT(*) FROM review_receipts").fetchone()[0]

    def test_recovery_keeps_leases_through_transaction_close_and_confirm_then_blocks_delayed_writer(self):
        actual_connect = review_answer_registration.connect_initialized
        owner = self
        class ObservedConnection(_ConnectionCleanupFailure):
            def __exit__(self, *error):
                owner.assertTrue(owner.active)
                return super().__exit__(*error)
            def close(self):
                owner.assertTrue(owner.active)
                return super().close()
        def connect(target, **options):
            self.assertTrue(self.active)
            self.assertTrue(options["operation_local"])
            self.assertEqual(options["review_task_id"], self.fixture.basis["task_id"])
            return ObservedConnection(actual_connect(target, **options), "observe")
        with mock.patch.object(review_answer_registration, "connect_initialized", side_effect=connect):
            result, warnings = self.register()
        self.assertEqual(warnings, [])
        self.assertEqual(self.count(), 2)
        self.assertEqual([row["registration"]["state"] for row in self.records], ["registered"]*2)
        self.service.mark_registration_locked.assert_not_called()
        for request in (True, None):
            with self.subTest(request=request), self.assertRaises(ReviewResultInputError):
                self.register(request=request)
        self.writer.assert_called_once()
        self.assertEqual(self.count(), 2)

    def test_busy_and_rolled_back_writer_can_each_be_recovered_once_without_reset(self):
        with mock.patch.object(review_answer_registration, "connect_initialized",
                side_effect=storage.StorageError("database_busy", "task database is busy")):
            with self.assertRaises(storage.StorageError):
                self.register()
        self.assertEqual(self.count(), 0)
        from task_governance_tool import review_collected_results
        actual = review_collected_results.add_review_receipt
        calls = []
        def fail_second(*args, **kwargs):
            if calls:
                raise sqlite3.OperationalError("isolated rollback")
            calls.append(True)
            return actual(*args, **kwargs)
        with mock.patch.object(review_collected_results, "add_review_receipt", side_effect=fail_second):
            with self.assertRaises(sqlite3.OperationalError):
                self.register()
        self.assertEqual(self.count(), 0)
        self.assertEqual([row["registration"]["state"] for row in self.records], ["dispatched"]*2)
        self.records[1]["registration"]["state"] = "unknown"
        result, warnings = self.register()
        self.assertEqual(warnings, [])
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.writer.call_count, 2)
        self.service.mark_registration_locked.assert_not_called()

    def test_existing_or_competing_lease_and_partial_or_mismatched_source_refuse_before_writer(self):
        with self.admission():
            with self.assertRaises(ReviewResultInputError):
                self.register()
        original = deepcopy(self.records)
        for change in (dict(state="not_started", submission_digest=None),
                dict(state="registered", receipt_id="tg_review_receipt_"+"a"*16),
                dict(submission_digest="sha256:"+"f"*64)):
            self.records = deepcopy(original)
            self.records[1]["registration"].update(change)
            with self.subTest(change=change), self.assertRaises(ReviewResultInputError):
                self.register()
        self.records = original
        self.admitted.groups = [(self.service, object(), self.submitted.items[:1])]
        with self.assertRaises(ReviewResultInputError):
            self.register()
        self.writer.assert_not_called()
        self.assertEqual(self.count(), 0)

    def test_request_requires_exact_typed_finalization_basis_selectors_and_collected_protocol(self):
        from task_governance_tool.review_answer_transport import LegacyItem
        for request, basis in ((False, True), (self.request, None),
                (replace(self.request, submission_digest="sha256:"+"f"*64), True),
                (replace(self.request, preparation_id="tg_review_preparation_"+"f"*16), True)):
            with self.subTest(request=request, basis=basis), self.assertRaises(ReviewResultInputError):
                self.register(request=request, basis=basis)
        self.submitted = replace(self.submitted, items=(LegacyItem(1, b"", "", {}, None),))
        with self.assertRaises(ReviewResultInputError):
            self.register()
        self.writer.assert_not_called()

    def test_stale_retained_basis_refuses_without_changing_source_intent(self):
        for basis in (replace(self.basis, contract_revision=self.basis.contract_revision+1),
                replace(self.basis, ownership_generation=self.basis.ownership_generation+1),
                replace(self.basis, project_binding_generation=self.basis.project_binding_generation+1)):
            with self.subTest(basis=basis), self.assertRaises(Exception):
                self.register(basis=basis)
        self.assertEqual(self.count(), 0)
        self.assertEqual([row["registration"]["state"] for row in self.records], ["dispatched"]*2)

    def test_confirmation_failure_keeps_committed_success_and_prevents_another_core_write(self):
        self.service.confirm_registration_locked.side_effect = OSError("SENTINEL lost confirmation")
        result, warnings = self.register()
        self.assertEqual(len(result["receipts"]), 2)
        self.assertEqual([row["code"] for row in warnings], ["collection_registration_acknowledgement_unavailable"])
        self.assertNotIn("SENTINEL", str(warnings))
        self.assertEqual(self.count(), 2)
        with self.assertRaises(ReviewResultInputError):
            self.register()
        self.assertEqual(self.count(), 2)
        self.assertEqual([row["registration"]["state"] for row in self.records], ["dispatched"]*2)

    @staticmethod
    def remove_guards(connection):
        rows = connection.execute("SELECT name,sql FROM sqlite_schema WHERE type='trigger' AND tbl_name IN ('review_collection_dispatches','review_collection_dispatch_entries','review_collection_sources')").fetchall()
        for row in rows:
            connection.execute('DROP TRIGGER "'+row["name"].replace('"','""')+'"')
        return [row["sql"] for row in rows]

    def test_exact_and_source_only_residue_never_becomes_existing_receipt_adoption(self):
        self.register()
        from task_governance_tool.review_answer_repository import require_absent_registration_locked
        changes = ((), ("DELETE FROM review_collection_dispatches",),
            ("DELETE FROM review_collection_dispatches", "DELETE FROM review_collection_dispatch_entries"),
            ("DELETE FROM review_collection_dispatches", "DELETE FROM review_collection_dispatch_entries",
             "UPDATE review_collection_sources SET submission_digest='sha256:"+"f"*64+"'"))
        with closing(storage.connect(self.fixture.db)) as connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            for statements in changes:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    self.remove_guards(connection)
                    for statement in statements:
                        connection.execute(statement)
                    with self.subTest(statements=statements), self.assertRaises(ReviewResultInputError):
                        require_absent_registration_locked(connection, self.submitted)
                finally:
                    connection.rollback()
        self.assertEqual(self.count(), 2)

    def test_receipt_without_source_is_rejected_by_fresh_inside_writer_native_admission(self):
        self.register()
        with closing(storage.connect_initialized(self.fixture.target)) as prepared:
            with closing(storage.connect(self.fixture.db)) as corrupt:
                corrupt.execute("PRAGMA foreign_keys=OFF")
                with corrupt:
                    statements = self.remove_guards(corrupt)
                    for table in ("review_collection_dispatch_entries", "review_collection_sources", "review_collection_dispatches"):
                        corrupt.execute("DELETE FROM "+table)
                    for statement in statements:
                        corrupt.execute(statement)
            with self.assertRaises(storage.StorageError):
                storage.begin_initialized_write(prepared, self.fixture.target)
            self.assertFalse(prepared.in_transaction)

    def test_native_absence_does_not_reject_same_reviewer_and_answer_from_another_turn(self):
        self.register()
        from task_governance_tool.review_answer_repository import require_absent_registration_locked
        items = []
        for item in self.submitted.items:
            metadata = deepcopy(item.metadata)
            turn = "20000000-0000-4000-8000-000000000002"
            metadata["binding"]["initial_turn_id"] = turn
            metadata["source_identity"].update(turn_id=turn, message_id="later-"+str(item.slot))
            items.append(replace(item, metadata=metadata))
        later = decode_collected_submission(frame_collected_submission(self.submitted.preparation_id, items))
        with closing(storage.connect_initialized(self.fixture.target)) as connection:
            storage.begin_initialized_write(connection, self.fixture.target)
            require_absent_registration_locked(connection, later)
            connection.rollback()
        self.assertEqual(self.count(), 2)

    def test_registered_consumer_and_published_selected_or_captured_links_are_residue(self):
        from task_governance_tool.review_answer_repository import require_absent_registration_locked, read_native_collected_captures
        from task_governance_tool import review_continuation as values
        from task_governance_tool.review_answer_values import basis_digest
        source, metadata, answer = self.fixture.collected_source_continuation()
        consumer = self.fixture.retain_collected_source(source, metadata)
        current, current_answer = self.fixture.metadata(2)
        context = dict(continuation_id=consumer.continuation_id, sequence=consumer.sequence,
            selection_digest=values.selection_digest(consumer.selected))
        current["basis"]["continuation"] = context
        current["binding"].update(slot=1, basis_digest=basis_digest(current["basis"]))
        with closing(storage.connect_initialized_readonly(self.fixture.target)) as connection:
            captures = tuple(capture for capture, _ in read_native_collected_captures(connection, consumer.continuation_id))
        submitted = decode_collected_submission(frame_collected_submission(metadata["basis"]["preparation_id"],
            (CollectedItem(1, current_answer.raw, current, current_answer), CollectedItem(2, answer.raw, metadata, answer)),
            continuation=context, retained_originals=captures))
        changes = (("UPDATE review_continuations SET state='registered',registered_at='2026-10-16T00:00:00Z' WHERE continuation_id=?", (consumer.continuation_id,)),
            ("UPDATE review_collected_captures SET result_receipt_id=? WHERE continuation_id=?", ("tg_review_receipt_"+"a"*16, consumer.continuation_id)),
            ("UPDATE review_continuation_reviewers SET result_receipt_id=?,original_result_digest=? WHERE continuation_id=?",
             ("tg_review_receipt_"+"a"*16, "b"*64, consumer.continuation_id)))
        with closing(storage.connect(self.fixture.db)) as connection:
            connection.execute("PRAGMA foreign_keys=OFF")
            for statement, arguments in changes:
                connection.execute("BEGIN IMMEDIATE")
                try:
                    require_absent_registration_locked(connection, submitted)
                    guards = connection.execute("SELECT name FROM sqlite_schema WHERE type='trigger' AND tbl_name IN ('review_continuations','review_collected_captures','review_continuation_reviewers')").fetchall()
                    for row in guards:
                        connection.execute('DROP TRIGGER "'+row["name"].replace('"','""')+'"')
                    connection.execute(statement, arguments)
                    with self.subTest(statement=statement), self.assertRaises(ReviewResultInputError):
                        require_absent_registration_locked(connection, submitted)
                finally:
                    connection.rollback()
