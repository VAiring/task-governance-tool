"""Worker-to-finalizer admission and recovery on the original offer."""

from concurrent.futures import Future
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import replace
import errno
from hashlib import sha256
import json
import sqlite3
import subprocess
from threading import Event, Thread
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4

from tests import test_delegated_verification as fixture
from tests import test_delegated_verification_host as host_fixture
from task_governance_tool import delegated_verification as delegation, review_finalization, worker_review
from task_governance_tool.delegated_verification_repository import (
    DelegationRepository, WorkerReviewGrant, notification_dispatch_value,
)
from task_governance_tool.review_finalization_subject import reserve_offer_subject, subject_reference
from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
from task_governance_tool.review_wait_runtime.managed_host import REPAIR_GUIDANCE
from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn, HostAdapterError
from task_governance_tool.review_wait_runtime.review_wait_repository import ObservationBusy, RepositoryError
from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy


class DelegatedFinalizationTests(TestCase):
    def setUp(self):
        sample = fixture.DelegatedVerificationTests()
        sample.setUp()
        self.addCleanup(sample.doCleanups)
        self.service, self.repo, self.scope, self.host = sample.service, sample.repo, sample.scope, sample.host
        self.scope.target.canonical_fixed = False
        self.journal = DelegationRepository(sample.journal.path.with_name("auto.sqlite"))
        offer = replace(sample.offer, worker_review=WorkerReviewGrant(), auto_finalize=True,
                        commit_message="Complete the reviewed change")
        reserve_offer_subject(self.scope.paths, offer)
        self.journal.create_offer(offer)
        state = self.journal.advance(self.journal.read(), "claim", sample.turn)
        for event, value in (("accepted", sample.binding), ("publish", sample.binding),
                             ("ready", "tg_review_preparation_" + "a" * 16), ("review_results", "ok,ok")):
            state = self.journal.advance(state, event, value)
        self.state = state
        target = {key: value for key, value in offer.handoff_basis().items()
                  if key.startswith("target_") or key == "contract_revision"}
        self.report = dict(ok=True, status="completed", task_id=offer.basis.task_id, target=target,
                           blocking_code=None, stages=dict(registration="succeeded", commit="succeeded", completion="succeeded"))
        self.permission = self.enterContext(mock.patch.object(self.service, "_handoff_enabled", return_value=True))
        self.delivery = self.enterContext(mock.patch.object(self.service, "_delivery_enabled", return_value=True))
        self.notice_policy = self.enterContext(mock.patch.object(self.service, "_notice_policy_enabled", return_value=True))
        self.native_notification_basis = review_finalization.notification_basis_for_dispatch
        self.notification_basis = self.enterContext(mock.patch.object(review_finalization, "notification_basis_for_dispatch",
            side_effect=lambda *_, **__: nullcontext(True)))
        occurrence = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        intent_path = self.scope.paths.review_finalization_store(*occurrence)
        packet = offer.directory + "/packet.json"
        results = tuple(f"{offer.directory}/review-{slot}.json" for slot in (1, 2))
        preparation = SimpleNamespace(preparation_id=state.preparation_id, route="integrated", worker_attempt_id=offer.attempt_id,
            finalization_store=intent_path.name, packet_path=packet, packet_digest="c" * 64, result_paths=results)
        intent = SimpleNamespace(continuation_id=None, basis=offer.handoff_basis(), packet_path=packet,
                                 packet_digest=preparation.packet_digest, result_paths=results,
                                 branch=offer.branch, commit_message=offer.commit_message)
        self.final_preparation = self.enterContext(mock.patch.object(delegation, "PreparationRepository")).return_value.current_snapshot
        self.final_preparation.return_value = preparation
        self.final_preparation.side_effect = lambda **_: nullcontext(self.final_preparation.return_value)
        self.final_intent = self.enterContext(mock.patch.object(delegation, "FinalizationRepository")).return_value.observation_snapshot
        self.final_intent.return_value = intent
        self.final_intent.side_effect = lambda: nullcontext(self.final_intent.return_value)

    def finish(self, state):
        admission = Future()
        self.service._finish_reviews(self.repo, self.scope, self.journal, self.host, state, admission)
        return admission.result()

    def finish_after_acceptance(self, state):
        admission = Future()
        admission.set_result({"ok": True, "parent_may_end": True})
        self.service._finish_reviews(self.repo, self.scope, self.journal, self.host, state, admission)
        return self.journal.read()

    def read_only_finalizer(self, report):
        finalizer = self.enterContext(mock.patch.object(review_finalization, "Finalizer")).return_value
        finalizer.core.observed_maintenance = set()
        finalizer.execute.side_effect = lambda **_: {"unavailable": [], **report}
        def check_calls():
            self.assertTrue(all(call.kwargs.get("check") is True for call in finalizer.execute.call_args_list),
                            finalizer.execute.call_args_list)
        self.addCleanup(check_calls)
        return finalizer

    def test_slot_advice_requires_the_original_current_round_after_native_registration(self):
        report = {**self.report, "task_status": "in_progress",
                  "reviews": {"counts": {"changes_requested_current_generation": 1}},
                  "observed_registered_receipt_ids": ["tg_review_receipt_" + "a" * 16]}
        with (mock.patch.object(self.service, "_finalization_report", return_value=report) as read,
              mock.patch.object(worker_review, "issued_change_reviewers") as originals,
              mock.patch.object(self.service, "_finalization_delivery_current") as current):
            self.permission.return_value = False
            for valid in (True, False):
                current.return_value = nullcontext(valid)
                self.assertIs(self.service._slot_repair_guidance(self.repo, self.scope, self.state), valid)
            self.assertTrue(all(call.kwargs == {"for_delivery": True} for call in read.call_args_list))
            originals.assert_not_called()
            self.host.send_direct_probe.assert_not_called()

    def test_issued_original_ignore_observations_govern_initial_delivery(self):
        report = {"reviews": {}, "observed_registered_receipt_ids": [],
                  "stages": {"registration": "not_started"}}
        from task_governance_tool.delegated_verification import _FinalizationReadPending, ReviewHandoffIgnoreRequired
        with mock.patch.object(worker_review, "issued_change_reviewers") as originals:
            originals.side_effect = ReviewHandoffIgnoreRequired(observed=True)
            self.assertIsNone(self.service._issued_change_reviewers(self.repo, self.scope, self.state, report))
            originals.side_effect = ReviewHandoffIgnoreRequired(observed=False)
            with self.assertRaises(_FinalizationReadPending):
                self.service._issued_change_reviewers(self.repo, self.scope, self.state, report)

    def test_issued_original_sqlite_contention_defers_both_notice_forms(self):
        report = {"reviews": {}, "observed_registered_receipt_ids": [],
                  "stages": {"registration": "not_started"}}
        with (mock.patch.object(worker_review, "issued_change_reviewers") as originals,
              mock.patch.object(self.service, "_finalization_report", return_value=report)):
            for error in (ObservationBusy(), ReadOnlyDatabaseBusy()):
                with self.subTest(error=type(error).__name__):
                    originals.side_effect = error
                    with self.assertRaises(delegation._FinalizationReadPending):
                        self.service._issued_change_reviewers(self.repo, self.scope, self.state, report)
                    with self.assertRaises(delegation._FinalizationReadPending):
                        self.service._slot_repair_guidance(self.repo, self.scope, self.state)
            originals.side_effect = RepositoryError("state_unreadable")
            self.assertEqual(self.service._issued_change_reviewers(self.repo, self.scope, self.state, report), set())
            self.assertFalse(self.service._slot_repair_guidance(self.repo, self.scope, self.state))

    def test_slot_notice_chooses_advice_after_matching_final_parent_read_and_freezes_at_send(self):
        offer = self.state.offer
        for initial_advice in (False, True):
            with self.subTest(initial_advice=initial_advice):
                journal = DelegationRepository(self.journal.path.with_name(f"slot-{initial_advice}.sqlite"))
                journal.create_offer(offer)
                state = journal.read()
                for event, value in (("claim", self.state.parent_turn), ("accepted", self.state.binding),
                                     ("publish", self.state.binding), ("ready", self.state.preparation_id),
                                     ("review_results", "ok,format_invalid")):
                    state = journal.advance(state, event, value)
                host = DelegatedVerificationHost(metadata={"threadId": offer.parent_id, "turnId": state.parent_turn},
                    codex_home=self.repo, confirmed_timezone="UTC",
                    timezone_source="host_os", command=["offline-peer"])
                first = ChildTurn(offer.parent_id, state.parent_turn, "completed", "idle")
                later = replace(first, turn_id=str(uuid4()))
                active = replace(first, status="inProgress", thread_status="active")
                basis = dict(parent_thread_id=offer.parent_id, task_id=offer.basis.task_id,
                    target_generation=offer.basis.target_generation, target_value=offer.basis.target_value,
                    target_base_revision=offer.basis.target_base_revision, reason=state.reason,
                    review_issues=state.review_issues(as_notified=True))
                transport_result = host_fixture.fixture.DirectProbeTests.child({"content": [], "isError": False})

                def start_transport(*_args, **_kwargs):
                    self.assertEqual((journal.read().phase, journal.read().fence), ("dispatching", later.turn_id))
                    with self.assertRaisesRegex(HostAdapterError, "caller_mismatch"):
                        host.prepare_failure(offer.notification_id, **basis, repair_guidance=initial_advice)
                    return transport_result

                with (mock.patch.object(host, "read_parent", side_effect=(active, first, later, later, later)),
                      mock.patch.object(host, "observe_receipt", return_value=str(uuid4())),
                      mock.patch.object(host_fixture.protocol, "_ChildSession", side_effect=start_transport) as launch):
                    host.require_active_parent()
                    advice = mock.Mock(return_value=lambda _retained: not initial_advice)
                    steps = self.service._notification_steps(self.scope.paths, journal, host, state,
                        admitted=lambda: True, repair_guidance=advice)
                    next(steps)
                    self.assertEqual(journal.read(), state)
                    advice.assert_not_called()
                    launch.assert_not_called()
                    with self.assertRaises(StopIteration):
                        next(steps)
                    launch.assert_called_once()
                sent = json.loads(transport_result.send.call_args.args[0])["params"]["arguments"]["prompt"]
                final = json.loads(sent.splitlines()[1])
                self.assertEqual(REPAIR_GUIDANCE in final["next_action"], not initial_advice)
                self.assertEqual(final["review_issues"], basis["review_issues"])
                advice.assert_called_once()
                self.assertEqual((journal.read().phase, journal.read().fence), ("received", later.turn_id))

    def test_collection_revoked_after_answers_returns_single_notice_without_effects(self):
        self.permission.return_value = False
        current = {**self.report, "status": "attention_required", "task_status": "in_progress",
                   "stages": dict.fromkeys(self.report["stages"], "not_started"), "commit_id": None,
                   "next_action": "Inspect the original finalization intent."}
        finalizer = self.read_only_finalizer(current)
        with mock.patch.object(self.service, "_published_preparation", return_value=self.state.preparation_id):
            received = self.finish_after_acceptance(self.state)
            self.assertEqual(received.phase, "received")
            self.finish_after_acceptance(received)
        self.host.send_direct_probe.assert_called_once_with(self.state.offer.notification_id)
        offer, notice = self.host.prepare_finalization.call_args.args
        self.assertEqual(offer, self.state.offer)
        self.assertEqual((notice["ok"], notice["blocking_code"], notice["stages"], notice["task_status"]),
                         (False, "review_answer_collection_unavailable", current["stages"], "in_progress"))
        self.assertTrue(notice["next_action"])
        self.assertTrue(finalizer.execute.called)
        self.host.open_reviewers.assert_not_called()

    def test_collection_revoked_after_result_delivers_saved_commit_and_completion_once(self):
        self.permission.return_value = False
        state = self.journal.advance(self.state, "finalization_result", "completed")
        current = {**self.report, "task_status": "done", "commit_id": "c" * 40}
        self.read_only_finalizer(current)
        with mock.patch.object(self.service, "_published_preparation", return_value=state.preparation_id):
            received = self.finish_after_acceptance(state)
            self.assertEqual((received.phase, received.finalization_outcome), ("received", "completed"))
            self.finish_after_acceptance(received)
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        offer, notice = self.host.prepare_finalization.call_args.args
        self.assertEqual(offer, state.offer)
        self.assertEqual({key: notice[key] for key in current}, current)

    def test_delivery_revoked_before_result_notice_never_consumes_send_intent(self):
        self.permission.return_value = False
        self.delivery.return_value = False
        with mock.patch.object(self.service, "_published_preparation", return_value=self.state.preparation_id):
            self.read_only_finalizer(self.report)
            state = self.journal.advance(self.state, "finalization_result", "completed")
            settled = self.finish_after_acceptance(state)
        self.assertIsNone(settled.fence)
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_send_reservation_reopens_with_legacy_absent_or_exact_registered_proof(self):
        ids = tuple("tg_review_receipt_" + format(index, "016x") for index in range(8))
        self.assertLessEqual(len(notification_dispatch_value(self.state.parent_turn, ids)), 128)
        for index, proof in enumerate((None, (), ids[:2])):
            with self.subTest(proof=proof):
                journal = DelegationRepository(self.journal.path.with_name(f"proof-{index}.sqlite"))
                journal.create_offer(self.state.offer)
                state = journal.read()
                for event, value in (("claim", self.state.parent_turn), ("accepted", self.state.binding),
                                     ("publish", self.state.binding), ("ready", self.state.preparation_id),
                                     ("review_results", "ok,ok"), ("finalization_result", "review_required")):
                    state = journal.advance(state, event, value)
                turn = self.state.parent_turn
                value = turn if proof is None else notification_dispatch_value(turn, proof)
                with self.assertRaises(RepositoryError):
                    journal.advance(state, "dispatch", value + "a")
                journal.advance(state, "dispatch", value)
                saved = DelegationRepository(journal.path).read()
                self.assertEqual((saved.fence, saved.notice_repair_receipt_ids), (turn, proof))
                accepted = journal.advance(saved, "sent", "accepted")
                received = journal.advance(accepted, "received", str(uuid4()))
                self.assertEqual(received.notice_repair_receipt_ids, proof)
                self.assertEqual(DelegationRepository(journal.path).read(), received)

    def test_dispatch_journal_binds_the_registered_facts_of_the_actual_outgoing_body(self):
        state = self.journal.advance(self.state, "finalization_result", "review_required")
        offer = state.offer
        ids = ["tg_review_receipt_" + digit * 16 for digit in "ab"]
        receipts = [dict(review_receipt_id=value, judgment_state="effective", verdict=verdict)
                    for value, verdict in zip(ids, ("changes_requested", "pass"), strict=True)]
        report = {**self.report, "registered_receipt_ids": ids, "observed_registered_receipt_ids": ids,
                  "reviews": {"counts": {"changes_requested_current_generation": 1}, "current_receipts": receipts}}
        self.read_only_finalizer(report)
        host = DelegatedVerificationHost(metadata={"threadId": offer.parent_id, "turnId": state.parent_turn},
            codex_home=self.repo, confirmed_timezone="UTC", timezone_source="host_os", command=["offline-peer"])
        idle = ChildTurn(offer.parent_id, state.parent_turn, "completed", "idle")
        with mock.patch.object(host, "read_parent", return_value=replace(idle, status="inProgress", thread_status="active")):
            host.require_active_parent()
        transport = host_fixture.fixture.DirectProbeTests.child({"content": [], "isError": False})

        def send_once(*_args, **_kwargs):
            saved = self.journal.read()
            self.assertEqual((saved.fence, saved.notice_repair_receipt_ids), (idle.turn_id, tuple(ids)))
            return transport

        self.host = host
        with (mock.patch.object(host, "read_parent", return_value=idle),
              mock.patch.object(host, "observe_receipt", return_value=str(uuid4())),
              mock.patch.object(host_fixture.protocol, "_ChildSession", side_effect=send_once) as sends):
            self.assertEqual(self.finish_with_dispatch_observations(state, lambda: state.preparation_id).phase, "received")
        sends.assert_called_once()
        message = json.loads(transport.send.call_args.args[0])["params"]["arguments"]["prompt"]
        self.assertIn(REPAIR_GUIDANCE, message)
        self.assertEqual(json.loads(message.splitlines()[2])["registered_receipt_ids"], ids)

    def finish_with_dispatch_observations(self, state, observe_in_lease):
        original_serial = delegation.ParentDispatchRepository.serial
        inside_lease = False
        @contextmanager
        def dispatch_lease(lock):
            nonlocal inside_lease
            with original_serial(lock) as lease:
                inside_lease = True
                try:
                    yield lease
                finally:
                    inside_lease = False
        def preparation(*args, **kwargs):
            return observe_in_lease() if inside_lease else state.preparation_id
        with (mock.patch.object(self.service, "_published_preparation", side_effect=preparation),
              mock.patch.object(delegation.ParentDispatchRepository, "serial", dispatch_lease)):
            return self.finish_after_acceptance(state)

    def test_replaced_initial_preparation_at_dispatch_lease_leaves_send_unused(self):
        state = self.journal.advance(self.state, "finalization_result", "completed")
        self.read_only_finalizer(self.report)
        superseded = mock.Mock(return_value=None)
        settled = self.finish_with_dispatch_observations(state, superseded)
        self.assertTrue(superseded.called)
        self.assertEqual((settled.phase, settled.fence), ("report_ready", None))
        self.host.prepare_finalization.assert_not_called()
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_busy_preparation_at_dispatch_lease_recovers_without_repeating_completion(self):
        state = self.journal.advance(self.state, "finalization_result", "completed")
        self.read_only_finalizer(self.report)
        calls = []
        def contention_then_current():
            calls.append(True)
            if len(calls) == 1:
                raise ObservationBusy()
            return state.preparation_id
        settled = self.finish_with_dispatch_observations(state, contention_then_current)
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(settled.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        self.assertEqual(self.host.prepare_finalization.call_args.args[1]["status"], "completed")

    def finish_after_packet_git_timeout(self, *, during_wait=lambda: None, still_initial=lambda: True):
        state = self.journal.advance(self.state, "finalization_result", "completed")
        self.read_only_finalizer(self.report)
        packet = state.offer.directory + "/packet.json"
        reads = mock.Mock(side_effect=(subprocess.TimeoutExpired("git check-ignore", 2),
                                       subprocess.CompletedProcess([], 0)))

        def observe_packet():
            with mock.patch.object(delegation.files.subprocess, "run", reads):
                delegation.files.require_ignored(self.repo, packet, require_observed_git=True)
            return state.preparation_id if still_initial() else None

        def wait_without_lease(_delay):
            lock = delegation.ParentDispatchRepository(self.scope.paths.review_wait_dispatch_store(state.offer.parent_id))
            with lock.serial():
                self.assertEqual((self.journal.read().phase, self.journal.read().fence), ("report_ready", None))
                during_wait()
            return False

        with mock.patch.object(self.service._closed, "wait", side_effect=wait_without_lease) as wait:
            settled = self.finish_with_dispatch_observations(state, observe_packet)
        wait.assert_called_once()
        self.host.open_reviewers.assert_not_called()
        return settled

    def test_packet_git_timeout_at_dispatch_recovers_the_saved_report_once(self):
        state = self.finish_after_packet_git_timeout()
        self.assertEqual(state.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        self.assertEqual(self.host.prepare_finalization.call_args.args[1]["status"], "completed")

    def test_delivery_revoked_during_packet_git_retry_leaves_send_unused(self):
        def revoke():
            self.delivery.return_value = False
        state = self.finish_after_packet_git_timeout(during_wait=revoke)
        self.assertEqual((state.phase, state.fence), ("report_ready", None))
        self.host.send_direct_probe.assert_not_called()

    def test_round_replaced_during_packet_git_retry_leaves_send_unused(self):
        initial = True
        def replace_round():
            nonlocal initial
            initial = False
        state = self.finish_after_packet_git_timeout(during_wait=replace_round, still_initial=lambda: initial)
        self.assertEqual((state.phase, state.fence), ("report_ready", None))
        self.host.prepare_finalization.assert_not_called()
        self.host.send_direct_probe.assert_not_called()

    def deliver_completed_intent(self, *, replace_generation=False, on_dispatch=None, resolve_scope=None,
                                 before_core_read=None, physical_originals=False, present=None, answers_ready=False,
                                 read_publication=None, during_final_parent_read=None, during_final_delivery_check=None,
                                 during_last_policy_read=None):
        from task_governance_tool import storage, task_ownership
        from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository
        from tests.test_review_results import receipt

        state = self.state if answers_ready else self.journal.advance(self.state, "finalization_result", "completed")
        offer = state.offer
        basis = dict(offer.handoff_basis(), version=1, task_status="in_progress",
                     artifact_manifest_id="tg_artifact_manifest_" + "a" * 16)
        paths = tuple(f"{offer.directory}/review-{i}.json" for i in (1, 2))
        ids = tuple("tg_review_receipt_" + digit * 16 for digit in ("1", "2"))
        record = FinalizationRecord(basis, offer.directory + "/packet.json", "c" * 64, paths, offer.branch,
            registration="succeeded", commit="succeeded", completion="succeeded", candidate="c" * 40,
            receipt_ids=ids, originals=tuple((str(uuid4()), "e" * 64) for _ in paths),
            commit_message=offer.commit_message)
        intent = FinalizationRepository(self.scope.paths.review_finalization_store(
            offer.parent_id, offer.basis.task_id, offer.basis.target_generation))
        originals = [{"path": path, "status": "available", "review": receipt(actor)} for path, (actor, _) in
                     zip(paths, record.originals)]
        if physical_originals:
            record, originals = self.save_collected_originals(record, intent.path.name)
        self.final_preparation.return_value.packet_digest = record.packet_digest
        self.final_intent.return_value = record
        with intent.serial(initial=record):
            pass
        task = dict(task_id=offer.basis.task_id, project_id=offer.basis.project_id, title="Original task", status="done",
                    completion_evidence_kind="git_commit", completion_evidence_revision=record.candidate,
                    ownership=dict(state="none", execution_id=offer.basis.execution_id,
                                   generation=offer.basis.execution_generation + 1))
        task.update({"review_" + key: value for key, value in basis.items() if key.startswith("target_")})
        self.notification_basis.side_effect = self.native_notification_basis
        receipts = [dict(review_receipt_id=rid, reviewer_key=row["review"]["reviewer"], receipt_kind="independent",
                         verdict="pass", summary=row["review"]["summary"]) for rid, row in zip(ids, originals)]
        core = dict(task=task, contract={"revision": basis["contract_revision"]}, events=[], latest_checkpoint=None,
                    verification_evidence={}, review_evidence={"current_receipts": receipts})
        # The mocked completed Task and its current native manifest describe the same capture.
        manifest_db = self.repo / "completed-manifest.sqlite"
        with closing(sqlite3.connect(manifest_db)) as connection, connection:
            connection.execute("CREATE TABLE tasks(project_id, task_id, review_target_artifact_manifest_id)")
            connection.execute("CREATE TABLE artifact_manifests(project_id, task_id, artifact_manifest_id, "
                               "target_generation, integrated_subject_reference)")
            connection.execute("CREATE TABLE review_continuations(project_id, task_id, target_generation)")
            manifest = (basis["project_id"], basis["task_id"], basis["artifact_manifest_id"])
            connection.execute("INSERT INTO tasks VALUES (?, ?, ?)", manifest)
            connection.execute("INSERT INTO artifact_manifests VALUES (?, ?, ?, ?, ?)",
                               (*manifest, basis["target_generation"],
                                subject_reference(offer.handoff_basis(), offer.commit_message)))
        native_connect = storage.connect_initialized_readonly
        def open_core(target, **options):
            if target is self.scope.target:
                return sqlite3.connect(manifest_db.as_uri() + "?mode=ro", uri=True)
            return native_connect(target, **options)

        def read_native_task(*_):
            return {**task, "current_contract_revision": basis["contract_revision"],
                    "review_target_artifact_manifest_id": basis["artifact_manifest_id"]}

        def read_task_controls(target):
            connection = open_core(target)
            connection.execute("BEGIN")
            return connection

        def read_native_owner(*_, **__):
            ownership = {"owner_session_id": None, "completion_session_id": None, **task["ownership"]}
            return SimpleNamespace(project_id=task["project_id"], task_id=task["task_id"],
                **ownership, projection=lambda _: task["ownership"])
        def check_candidate(repo, candidate, task_id, message):
            self.assertEqual((repo, candidate, task_id, message),
                             (self.repo, record.candidate, offer.basis.task_id, offer.commit_message))
        self.scope.stored_project = SimpleNamespace(canonical_path_hash=offer.project_path_hash,
                                                    binding_generation=offer.project_binding_generation)
        def prepare_in_lease():
            if on_dispatch is not None:
                on_dispatch()
            if replace_generation:
                task["review_target_generation"] = offer.basis.target_generation + 1
            return state.preparation_id

        if during_final_parent_read is not None:
            parent = self.host.read_parent.return_value

            def read_parent():
                if self.host.read_parent.call_count == 2:
                    during_final_parent_read(task)
                return parent

            self.host.read_parent.side_effect = read_parent

        if during_final_delivery_check is not None:
            def delivery_check(*_):
                if self.host.read_parent.call_count == 2:
                    during_final_delivery_check(task)
                return True

            self.delivery.side_effect = delivery_check

        if during_last_policy_read is not None:
            self.notice_policy.side_effect = lambda: during_last_policy_read(task, manifest_db)

        original_execute = review_finalization.Finalizer.execute
        def check_only(finalizer, *, check=False, **kwargs):
            if not answers_ready:
                self.assertTrue(check, "delivery must only observe the retained intent")
            return original_execute(finalizer, check=check, **kwargs)

        def observe_recorded_publication(*args, **kwargs):
            # This fixture supplies a completed publication, not real Git
            # objects. Keep failure injection at the shared publication reader;
            # a confirmed publication no longer uses the strict-tip predicate.
            observed = read_publication(*args, **kwargs) if read_publication is not None else True
            return record.candidate if observed else None

        with (mock.patch.object(review_finalization, "resolve", return_value=self.scope, side_effect=resolve_scope),
              mock.patch.object(storage, "connect_initialized_readonly", side_effect=open_core),
              mock.patch.object(storage, "connect_initialized_task_readonly", side_effect=read_task_controls),
              mock.patch.object(review_finalization, "read_internal_task", side_effect=read_native_task),
              mock.patch.object(task_ownership, "read_basis", side_effect=read_native_owner),
              mock.patch.object(review_finalization.Core, "read", return_value=core, side_effect=before_core_read),
              mock.patch.object(review_finalization.Finalizer, "execute", check_only),
              (nullcontext() if physical_originals else
               mock.patch.object(review_finalization.Finalizer, "_originals", return_value=originals)),
              mock.patch.object(review_finalization, "registered_originals", return_value=ids),
              mock.patch.object(review_finalization, "reported_review_evidence", return_value=([], [])),
              mock.patch.object(review_finalization.git, "require_candidate_message", side_effect=check_candidate),
              mock.patch.object(review_finalization.git, "observe_publication", side_effect=observe_recorded_publication)):
            if present is not None:
                if replace_generation:
                    task["review_target_generation"] += 1
                with mock.patch.object(self.service, "_published_preparation", return_value=state.preparation_id):
                    return present(state)
            return self.finish_with_dispatch_observations(state, prepare_in_lease)

    def save_collected_originals(self, record, intent_name):
        from tests.test_review_answer_transport import item
        from tests.test_review_continuation import basis as execution_basis
        from tests.test_review_handoff import packet_for
        from tests.test_review_results import encode
        from task_governance_tool.review_answer_collection import CollectionService
        from task_governance_tool.review_answer_collection_repository import CollectionRepository
        from task_governance_tool.review_answer_values import basis_digest
        from task_governance_tool.review_preparation_repository import PreparationRecord, PreparationRepository

        offer = self.state.offer
        fixture.git(self.repo, "init", "--quiet")
        (self.repo / ".gitignore").write_text("/reviews/g1/*.json\n", encoding="utf-8")
        target = {key: record.basis["target_" + key] for key in ("kind", "value", "base_revision", "generation")}
        packet = packet_for(dict(task_id=offer.basis.task_id, contract_revision=offer.basis.contract_revision,
                                 review_target=target))
        packet["review_session_context"] = dict(version=1, project_id=offer.basis.project_id,
                                                execution_id=offer.basis.execution_id)
        raw = encode(packet)
        packet_file = self.repo / record.packet_path
        packet_file.parent.mkdir(parents=True)
        packet_file.write_bytes(raw)
        execution = execution_basis(**{k: v for k, v in offer.handoff_basis().items() if k != "parent_thread_id"},
                                    parent_session_id=offer.parent_id)
        identity = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        answers = [item(slot) for slot in (1, 2)]
        for answer, path in zip(answers, record.result_paths):
            meta = answer.metadata
            meta["basis"].update(execution_basis=execution, preparation_id=self.state.preparation_id,
                                 packet_digest="sha256:" + sha256(raw).hexdigest(),
                                 request_digest="sha256:" + str(answer.slot) * 64)
            meta["binding"].update(parent_session_id=offer.parent_id, basis_digest=basis_digest(meta["basis"]))
            meta["original"]["path"] = path
        bases = tuple(answer.metadata["basis"] for answer in answers)
        preparation = PreparationRecord(2, self.state.preparation_id, execution, "integrated", record.packet_path,
            sha256(raw).hexdigest(), record.result_paths, intent_name, "2026-01-01T00:00:00Z", bases)
        with PreparationRepository(self.scope.paths.review_preparation_store(*identity)).serial(initial=preparation):
            pass
        collection = CollectionRepository(self.scope.paths.review_answer_collection_store(*identity, preparation.preparation_id))
        collection.initialize(bases)
        service = CollectionService(self.repo, collection, original_paths=record.result_paths, admit_basis=lambda *_: None)
        originals = []
        for answer in answers:
            meta = answer.metadata
            service.bind(answer.slot, meta["binding"])
            service.observe(answer.slot, {key: meta[key] for key in
                ("source_identity", "answer_source", "terminal_source", "terminal")} | dict(complete=True, answer_bytes=answer.raw))
            originals.append(dict(path=meta["original"]["path"], status="available", review=dict(
                reviewer=meta["binding"]["reviewer_key"], kind="independent", **answer.answer.payload)))
        bindings = tuple((answer.session_binding.session_id, answer.session_binding.original_result_digest) for answer in answers)
        return replace(record, packet_digest=preparation.packet_digest, originals=bindings), originals

    def check_original_path_at_dispatch(self, filename, failure, *, through_fallback=False):
        packet = self.state.offer.directory + "/packet.json"
        selected = self.state.offer.directory + "/" + filename
        dispatch_reads = 0
        observed = []
        native_run = subprocess.run
        def check_ignore(argv, **kwargs):
            if dispatch_reads == 1 and "check-ignore" in argv and argv[-1] == selected and (through_fallback or not observed):
                if failure == "timeout":
                    observed.append("timeout")
                    raise subprocess.TimeoutExpired(argv, 2)
                if failure == "unignored":
                    ignore = self.repo / ".gitignore"
                    allowed = ignore.read_text(encoding="utf-8")
                    try:
                        ignore.write_text(allowed + "!" + selected + "\n", encoding="utf-8")
                        result = native_run(argv, **kwargs)
                        observed.append(result.returncode)
                        return result
                    finally:
                        # Individual fallback reads can succeed after the batch saw the refusal.
                        ignore.write_text(allowed, encoding="utf-8")
            return native_run(argv, **kwargs)

        def prepare_in_lease():
            nonlocal dispatch_reads
            # Complete the original preparation check before changing the read of the same Packet.
            with mock.patch.object(subprocess, "run", native_run):
                delegation.files.checked_path(self.repo, packet, require_observed_git=True)
            dispatch_reads += 1
            if failure == "damaged":
                (self.repo / selected).write_bytes(b"invalid original")

        def retry_without_lease(_delay):
            self.assertEqual(dispatch_reads, 1)
            lock = delegation.ParentDispatchRepository(self.scope.paths.review_wait_dispatch_store(self.state.offer.parent_id))
            with lock.serial():
                self.assertIsNone(self.journal.read().fence)
                self.host.send_direct_probe.assert_not_called()
            self.delivery.reset_mock()
            return False

        with (mock.patch.object(subprocess, "run", side_effect=check_ignore),
              mock.patch.object(self.service._closed, "wait", side_effect=retry_without_lease) as wait):
            state = self.deliver_completed_intent(physical_originals=True, on_dispatch=prepare_in_lease)
        if failure == "unignored":
            self.assertTrue(observed and all(code == 1 for code in observed))
            self.assertEqual((state.phase, state.fence), ("report_ready", None))
            self.host.prepare_finalization.assert_not_called()
            self.host.send_direct_probe.assert_not_called()
            self.host.observe_receipt.assert_not_called()
            wait.assert_not_called()
            return
        self.finish_after_acceptance(state)
        self.assertEqual(state.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        report = self.host.prepare_finalization.call_args.args[1]
        if failure == "timeout":
            self.assertTrue(observed and all(code == "timeout" for code in observed))
            wait.assert_called_once()
            self.assertEqual(dispatch_reads, 2)
            self.delivery.assert_called_with(self.repo, state.offer)
            self.assertEqual((report["status"], report["task_status"], report["commit_id"]), ("completed", "done", "c" * 40))
            self.assertEqual([row["registered_receipt_id"] for row in report["originals"]], report["registered_receipt_ids"])
            self.assertEqual([row["review"]["verdict"] for row in report["originals"]], ["pass", "pass"])
        else:
            wait.assert_not_called()
            self.assertEqual((report["status"], report["blocking_code"]), ("attention_required", "finalization_originals_unavailable"))
            self.assertEqual([row["status"] for row in report["originals"]], ["unavailable", "available"])

    def test_batch_packet_git_timeout_rebuilds_original_report_after_lease_release(self):
        self.check_original_path_at_dispatch("packet.json", "timeout", through_fallback=True)

    def test_batch_packet_confirmed_unignored_with_successful_fallback_leaves_send_unused(self):
        self.check_original_path_at_dispatch("packet.json", "unignored")

    def test_collected_original_confirmed_unignored_with_available_sibling_leaves_send_unused(self):
        self.check_original_path_at_dispatch("review-1.json", "unignored")

    def test_damaged_original_delivers_business_failure_and_available_sibling(self):
        self.check_original_path_at_dispatch("review-1.json", "damaged")

    def join_saved_worker(self):
        with self.service._lock:
            active = self.service._workers.get(self.journal.path)
        if active is not None:
            active.thread.join(30)
            self.assertFalse(active.thread.is_alive())

    def present_saved_offer(self, offer, *, join=True):
        config = SimpleNamespace(repo=self.repo, server_path=self.repo / "server", codex_home=self.repo, timezone="UTC")
        args = dict(task_id=offer.basis.task_id, target_generation=offer.basis.target_generation, attempt_id=offer.attempt_id)
        metadata = dict(threadId=offer.parent_id, turnId=str(uuid4()))
        with (mock.patch.object(delegation, "resolve", return_value=self.scope),
              mock.patch.object(delegation, "_journal", return_value=self.journal)):
            reply = self.service.handle(config, args, metadata, host_factory=lambda **_: self.host)
            if join:
                self.join_saved_worker()
        return reply

    def test_represent_unignored_original_keeps_parent_and_recovers_same_notification(self):
        def present(state):
            offer = state.offer
            ignore = self.repo / ".gitignore"
            allowed = ignore.read_text(encoding="utf-8")
            path = offer.directory + "/review-1.json"
            ignore.write_text(allowed + "!" + path + "\n", encoding="utf-8")
            with self.assertRaises(subprocess.CalledProcessError) as error:
                fixture.git(self.repo, "check-ignore", "--quiet", "--", path)
            self.assertEqual(error.exception.returncode, 1)
            refused = self.present_saved_offer(offer)
            self.assertEqual(self.journal.read(), state)
            self.host.send_direct_probe.assert_not_called()
            self.assertEqual((refused["ok"], refused["parent_may_end"]), (False, False), refused)
            self.assertEqual((refused["reason"], refused["finalization"]["blocking_code"]),
                             ("handoff_ignore_required", "handoff_ignore_required"))
            self.assertTrue(refused["finalization"]["next_action"])

            ignore.write_text(allowed, encoding="utf-8")
            self.delivery.return_value = False
            refused = self.present_saved_offer(offer)
            self.assertFalse(refused["parent_may_end"])
            self.assertEqual(self.journal.read(), state)
            self.host.send_direct_probe.assert_not_called()

            self.delivery.return_value = True
            self.permission.return_value = False  # The original reviews and all completion effects already finished.
            accepted = self.present_saved_offer(offer)
            self.assertTrue(accepted["parent_may_end"], accepted)
            self.assertEqual(accepted["attempt_id"], offer.attempt_id)
            received = self.journal.read()
            self.assertEqual((received.phase, received.offer), ("received", offer))
            replay = self.present_saved_offer(offer)
            self.assertEqual(replay["acknowledged_turn"], received.receipt)
            self.host.prepare_finalization.assert_called_once()
            self.host.send_direct_probe.assert_called_once_with(offer.notification_id)
            self.host.open_reviewers.assert_not_called()
            notice = self.host.prepare_finalization.call_args.args[1]
            self.assertEqual((notice["status"], notice["task_status"], notice["commit_id"]), ("completed", "done", "c" * 40))
            self.assertEqual([row["registered_receipt_id"] for row in notice["originals"]], notice["registered_receipt_ids"])
            self.assertEqual([row["review"]["verdict"] for row in notice["originals"]], ["pass", "pass"])

        self.deliver_completed_intent(physical_originals=True, present=present)

    def test_live_worker_rechecks_original_before_reusing_end_permission(self):
        def present(state):
            waiting, proceed = Event(), Event()
            def read_parent():
                waiting.set()
                if not proceed.wait(30):
                    raise TimeoutError("parent was not released")
                return self.host.read_parent.return_value
            self.host.read_parent.side_effect = read_parent
            with mock.patch.object(self.service, "_worker", wraps=self.service._worker) as worker:
                try:
                    self.assertTrue(self.present_saved_offer(state.offer, join=False)["parent_may_end"])
                    self.assertTrue(waiting.wait(30))
                    ignore = self.repo / ".gitignore"
                    allowed = ignore.read_text(encoding="utf-8")
                    try:
                        ignore.write_text(allowed + "!" + state.offer.directory + "/review-1.json\n", encoding="utf-8")
                        refused = self.present_saved_offer(state.offer, join=False)
                        self.assertEqual((refused["ok"], refused["parent_may_end"]), (False, False), refused)
                        self.assertEqual(self.journal.read(), state)
                        self.host.send_direct_probe.assert_not_called()
                    finally:
                        ignore.write_text(allowed, encoding="utf-8")
                finally:
                    proceed.set()
                    self.join_saved_worker()
                worker.assert_called_once()
            self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
            self.assertEqual(self.host.prepare_finalization.call_args.args[1]["status"], "completed")
        self.deliver_completed_intent(physical_originals=True, present=present)

    def test_represent_damaged_original_permits_attention_notice(self):
        def present(state):
            (self.repo / state.offer.directory / "review-1.json").write_bytes(b"invalid original")
            reply = self.present_saved_offer(state.offer)
            self.assertTrue(reply["parent_may_end"], reply)
            notice = self.host.prepare_finalization.call_args.args[1]
            self.assertEqual((notice["status"], notice["blocking_code"]), ("attention_required", "finalization_originals_unavailable"))
            self.assertEqual([row["status"] for row in notice["originals"]], ["unavailable", "available"])
            self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)

        self.deliver_completed_intent(physical_originals=True, present=present)

    def test_represent_while_refused_worker_releases_lease_requires_fresh_worker(self):
        def present(state):
            finishing, release = Event(), Event()
            owned = self.service._work_owned
            def delay_release(*args):
                owned(*args)
                finishing.set()
                self.assertTrue(release.wait(30))
            ignore = self.repo / ".gitignore"
            allowed = ignore.read_text(encoding="utf-8")
            ignore.write_text(allowed + "!" + state.offer.directory + "/review-1.json\n", encoding="utf-8")
            with mock.patch.object(self.service, "_work_owned", side_effect=delay_release) as worker:
                try:
                    denied = self.present_saved_offer(state.offer, join=False)
                    self.assertEqual((denied["parent_may_end"], denied["reason"]), (False, "handoff_ignore_required"))
                    self.assertTrue(finishing.wait(30))
                    ignore.write_text(allowed, encoding="utf-8")
                    retry = self.present_saved_offer(state.offer, join=False)
                    self.assertEqual((retry["parent_may_end"], retry["reason"]), (False, "reconciliation_required"))
                    self.assertEqual(self.journal.read(), state)
                    self.host.send_direct_probe.assert_not_called()
                    worker.assert_called_once()
                finally:
                    release.set()
                    self.join_saved_worker()
            self.assertTrue(self.present_saved_offer(state.offer)["parent_may_end"])
            self.assertEqual(self.journal.read().phase, "received")
            self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
            self.assertEqual(self.host.prepare_finalization.call_args.args[1]["status"], "completed")
        self.deliver_completed_intent(physical_originals=True, present=present)

    def test_represent_replaced_task_target_cannot_grant_end_permission(self):
        def present(state):
            reply = self.present_saved_offer(state.offer)
            self.assertEqual((reply["ok"], reply["parent_may_end"], reply["reason"]),
                             (False, False, "review_target_mismatch"))
            self.assertEqual(self.journal.read(), state)
            self.host.send_direct_probe.assert_not_called()
        self.deliver_completed_intent(replace_generation=True, present=present)

    def test_represent_transient_original_git_read_explains_unconfirmed_delivery(self):
        def present(state):
            original = state.offer.directory + "/review-1.json"
            attempts = []
            run = subprocess.run
            def timeout_once(argv, **kwargs):
                if "check-ignore" in argv and argv[-1] == original:
                    attempts.append(original)
                    if len(attempts) == 1:
                        raise subprocess.TimeoutExpired(argv, 2)
                return run(argv, **kwargs)
            with mock.patch.object(subprocess, "run", side_effect=timeout_once):
                reply = self.present_saved_offer(state.offer)
            self.assertEqual((reply["ok"], reply["parent_may_end"], reply["reason"]),
                             (False, False, "reconciliation_required"), reply)
            self.assertTrue(reply["next_action"])
            self.assertTrue(attempts)
            self.assertEqual(self.journal.read(), state)
            self.host.send_direct_probe.assert_not_called()
        self.deliver_completed_intent(physical_originals=True, present=present)

    def test_current_task_generation_replaced_before_dispatch_leaves_send_unused(self):
        state = self.deliver_completed_intent(replace_generation=True)
        self.assertEqual((state.phase, state.fence), ("report_ready", None))
        self.host.prepare_finalization.assert_not_called()
        self.host.send_direct_probe.assert_not_called()

    def test_target_replaced_during_final_parent_read_leaves_send_unused(self):
        def replace_generation(task):
            task["review_target_generation"] += 1

        state = self.deliver_completed_intent(during_final_parent_read=replace_generation)

        self.assertEqual(self.host.read_parent.call_count, 2)
        self.assertEqual((state.phase, state.fence, state.transport, state.receipt),
                         ("report_ready", None, None, None))
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_target_replaced_during_delivery_authority_check_leaves_send_unused(self):
        def replace_generation(task):
            task["review_target_generation"] += 1

        state = self.deliver_completed_intent(during_final_delivery_check=replace_generation)

        self.assertEqual((state.phase, state.fence, state.receipt), ("report_ready", None, None))
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_initial_preparation_replaced_during_final_parent_read_leaves_send_unused(self):
        state = self.journal.advance(self.state, "finalization_result", "completed")
        self.read_only_finalizer(self.report)
        parent = self.host.read_parent.return_value

        def read_parent():
            if self.host.read_parent.call_count == 2:
                self.final_preparation.return_value.preparation_id = "tg_review_preparation_" + "b" * 16
            return parent

        self.host.read_parent.side_effect = read_parent
        self.assertEqual(self.finish_with_dispatch_observations(state, lambda: state.preparation_id), state)
        self.final_preparation.assert_called_once_with(observation=True)
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_parent_turn_changes_at_final_read_leave_report_and_send_unused(self):
        parent = self.host.read_parent.return_value
        active = replace(parent, turn_id=str(uuid4()), thread_status="active")
        self.host.read_parent.side_effect = (parent, active)

        with mock.patch.object(self.service._closed, "wait", return_value=True) as wait:
            state = self.deliver_completed_intent()

        wait.assert_called_once()
        self.assertEqual(self.host.read_parent.call_count, 2)
        self.assertEqual((state.phase, state.fence, state.receipt), ("report_ready", None, None))
        self.host.prepare_finalization.assert_not_called()
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_busy_basis_after_final_parent_read_releases_lease_and_sends_once(self):
        state = self.journal.advance(self.state, "finalization_result", "completed")
        self.read_only_finalizer(self.report)
        self.final_preparation.side_effect = (ObservationBusy(), nullcontext(self.final_preparation.return_value))

        def wait_for_basis(_delay):
            lock_path = self.scope.paths.review_wait_dispatch_store(state.offer.parent_id)
            with delegation.ParentDispatchRepository(lock_path).serial():
                self.assertEqual(self.journal.read(), state)
                self.host.send_direct_probe.assert_not_called()
            return False

        with mock.patch.object(self.service._closed, "wait", side_effect=wait_for_basis) as wait:
            received = self.finish_with_dispatch_observations(state, lambda: state.preparation_id)

        wait.assert_called_once()
        self.assertEqual(self.host.read_parent.call_count, 4)
        self.assertEqual(received.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        self.host.observe_receipt.assert_called_once()

    def test_delivery_revoked_during_last_local_basis_read_leaves_send_unused(self):
        state = self.journal.advance(self.state, "finalization_result", "completed")
        self.read_only_finalizer(self.report)

        def check_basis(*_, **__):
            self.assertEqual(self.host.read_parent.call_count, 2)
            self.notice_policy.return_value = False
            return nullcontext(True)

        self.notification_basis.side_effect = check_basis
        self.assertEqual(self.finish_with_dispatch_observations(state, lambda: state.preparation_id), state)
        self.notice_policy.assert_called_once()
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_report_refreshes_after_same_basis_task_outcome_changes(self):
        offer = self.state.offer

        def restore_active_task(task):
            task.update(status="in_progress", completion_evidence_kind="none", completion_evidence_revision="",
                        ownership={"state": "completion_only", "execution_id": offer.basis.execution_id,
                                   "generation": offer.basis.execution_generation, "completion_session_id": offer.parent_id})

        original_basis = dict(offer.handoff_basis(), version=1, task_status="in_progress",
                              artifact_manifest_id="tg_artifact_manifest_" + "a" * 16)
        with mock.patch.object(review_finalization, "wait_basis", return_value={"ok": True, "basis": original_basis}):
            state = self.deliver_completed_intent(during_final_parent_read=restore_active_task)

        self.assertEqual(self.host.read_parent.call_count, 2)
        self.assertEqual(state.phase, "received")
        self.assertEqual([call.args[1]["task_status"] for call in self.host.prepare_finalization.call_args_list],
                         ["in_progress"])
        self.assertEqual(self.host.prepare_finalization.call_args.args[1]["status"], "attention_required")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        self.host.observe_receipt.assert_called_once()

    def test_busy_restore_guard_defers_delivery_until_admission_is_fresh(self):
        from task_governance_tool.sqlite_connection import StorageError

        state = self.journal.advance(self.state, "finalization_result", "completed")
        self.read_only_finalizer(self.report)
        self.notification_basis.side_effect = (StorageError("database_busy", "restore in progress"), nullcontext(True))

        def wait_for_guard(_delay):
            lock_path = self.scope.paths.review_wait_dispatch_store(state.offer.parent_id)
            with delegation.ParentDispatchRepository(lock_path).serial():
                self.assertEqual(self.journal.read(), state)
                self.host.send_direct_probe.assert_not_called()
            return False

        with mock.patch.object(self.service._closed, "wait", side_effect=wait_for_guard) as wait:
            received = self.finish_with_dispatch_observations(state, lambda: state.preparation_id)

        wait.assert_called_once()
        self.assertEqual(self.host.read_parent.call_count, 4)
        self.assertEqual(received.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)

    def test_posix_restore_directory_open_preserves_observed_read_availability(self):
        from task_governance_tool import sqlite_connection
        from task_governance_tool.review_handoff_scope import (ReviewHandoffFileReadUnavailable,
                                                               require_ignored_report_paths)

        target = SimpleNamespace(canonical_fixed=True, db_path=self.journal.path)
        for error, code in ((PermissionError(errno.EACCES, "fixture access denied"), "project_state_unreadable"),
                            (FileNotFoundError(errno.ENOENT, "fixture missing directory"), "project_state_unreadable"),
                            (BlockingIOError(errno.EAGAIN, "fixture lock busy"), "database_busy")):
            filesystem = SimpleNamespace(name="posix", O_RDONLY=0, O_DIRECTORY=1, O_NOFOLLOW=2,
                                         open=mock.Mock(side_effect=error))
            with (self.subTest(error=type(error).__name__), mock.patch.object(sqlite_connection, "os", filesystem),
                  mock.patch.dict("sys.modules", {"fcntl": mock.Mock()})):
                with self.assertRaises(sqlite_connection.StorageError) as ordinary:
                    with sqlite_connection.canonical_restore_guard(target):
                        self.fail("failed guard admitted access")
                self.assertEqual(ordinary.exception.code, code)
                expected = (ReviewHandoffFileReadUnavailable if isinstance(error, PermissionError)
                            else sqlite_connection.StorageError)
                with self.assertRaises(expected), require_ignored_report_paths(require_file_reads=True):
                    with sqlite_connection.canonical_restore_guard(target):
                        self.fail("failed guard admitted access")

    def simulated_posix_restore_guard(self, close):
        from task_governance_tool import sqlite_connection

        target = SimpleNamespace(canonical_fixed=True, db_path=self.journal.path)
        filesystem = SimpleNamespace(name="posix", O_RDONLY=0, O_DIRECTORY=1, O_NOFOLLOW=2,
            open=mock.Mock(return_value=17), path=SimpleNamespace(samestat=lambda *_: True),
            fstat=mock.Mock(), close=close)
        fcntl = SimpleNamespace(LOCK_SH=1, LOCK_EX=2, LOCK_NB=4, flock=mock.Mock())

        @contextmanager
        def guard(_target):
            with (mock.patch.object(sqlite_connection, "os", filesystem),
                  mock.patch.dict("sys.modules", {"fcntl": fcntl}),
                  sqlite_connection.canonical_restore_guard(target)):
                yield

        return guard

    def test_slot_snapshot_close_after_commit_preserves_the_unsent_reservation(self):
        self.check_slot_advice_reobserves_local_basis("snapshot close")

    def test_slot_basis_preserves_confirmed_ignore_loss_during_snapshot_close_failure(self):
        from task_governance_tool.review_handoff_scope import ReviewHandoffIgnoreRequired

        close = mock.Mock(side_effect=OSError(errno.EIO, "fixture snapshot close failure"))
        guard = self.simulated_posix_restore_guard(close)

        @contextmanager
        def observe_task_basis(target, *_args, **_kwargs):
            with guard(target):
                yield True

        self.notification_basis.side_effect = observe_task_basis
        self.notice_policy.side_effect = ReviewHandoffIgnoreRequired(observed=True)
        with self.service._finalization_delivery_current(self.scope, self.state, "in_progress", hold_snapshots=False) as current:
            self.assertIsNone(current)
        close.assert_called_once()

    def test_whole_notice_keeps_saved_intent_when_task_snapshot_close_fails(self):
        closed = []

        def fail_close(_):
            state = self.journal.read()
            self.assertEqual(state.phase, "dispatching")
            closed.append(state.fence)
            raise OSError(errno.EIO, "fixture snapshot close failure")

        with (mock.patch.object(review_finalization, "canonical_restore_guard", self.simulated_posix_restore_guard(fail_close)),
              mock.patch.object(self.service._closed, "wait", return_value=False) as wait):
            state = self.deliver_completed_intent()
            self.assertEqual(self.finish_after_acceptance(state), state)

        self.assertEqual(state.phase, "dispatching")
        self.assertEqual(closed, [state.parent_turn])
        self.assertEqual(state.fence, state.parent_turn)
        wait.assert_called_once()
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_task_snapshot_fences_a_concurrent_change_until_send_intent_is_saved(self):
        def replace_target(path):
            with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as writer:
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE artifact_manifests SET target_generation=target_generation+1")
                try:
                    writer.commit()
                except sqlite3.OperationalError as exc:
                    self.assertEqual(exc.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                    writer.rollback()
                    return False
                return True

        attempts = []
        paths = []
        def try_replacement_from_policy(task, manifest_db):
            paths.append(manifest_db)
            attempts.append(replace_target(manifest_db))
            if attempts[-1]:
                task["review_target_generation"] += 1
            return True

        send = mock.Mock(return_value="accepted")
        def send_after_snapshot_closed(probe):
            self.assertFalse(attempts[0], "the current Task must remain pinned through the policy read")
            self.assertEqual(self.journal.read().phase, "dispatching")
            self.assertTrue(replace_target(paths[0]), "the host send must run outside the core snapshot")
            return send(probe)

        self.host.send_direct_probe.side_effect = send_after_snapshot_closed
        state = self.deliver_completed_intent(during_last_policy_read=try_replacement_from_policy)

        self.assertEqual(attempts, [False])
        self.assertEqual(state.phase, "received")
        send.assert_called_once_with(state.offer.notification_id)
        self.host.observe_receipt.assert_called_once()

    def test_preparation_snapshot_fences_replacement_until_send_intent_is_saved(self):
        from task_governance_tool.review_answer_preparation import ATTESTATION, PROTOCOL
        from task_governance_tool.review_preparation_repository import PreparationRecord, PreparationRepository
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
        from tests.test_review_continuation import basis as execution_basis

        state = self.journal.advance(self.state, "finalization_result", "completed")
        offer = state.offer
        occurrence = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        repo = PreparationRepository(self.scope.paths.review_preparation_store(*occurrence))
        repo._connection_timeout = 0
        fields = {key: value for key, value in offer.handoff_basis().items() if key != "parent_thread_id"}
        basis = execution_basis(**fields, parent_session_id=offer.parent_id)
        current = self.final_preparation.return_value
        collection = tuple(dict(version=2, preparation_id=current.preparation_id,
            packet_digest="sha256:" + current.packet_digest, request_digest="sha256:" + str(slot) * 64,
            protocol=PROTOCOL, attestation=ATTESTATION, route=current.route, continuation=None,
            execution_basis=basis) for slot in (1, 2))
        initial = PreparationRecord(2, current.preparation_id, basis, current.route, current.packet_path,
            current.packet_digest, current.result_paths, current.finalization_store, "2026-01-01T00:00:00Z",
            collection, worker_attempt_id=offer.attempt_id)
        replacement_id = "tg_review_preparation_" + "e" * 16
        replacement = replace(initial, preparation_id=replacement_id, worker_attempt_id=None,
            collection_bases=tuple(dict(row, preparation_id=replacement_id) for row in collection))
        with repo.serial(initial=initial):
            pass
        self.final_preparation.side_effect = repo.current_snapshot
        self.read_only_finalizer(self.report)

        def try_replacement():
            with self.assertRaises(RepositoryError):
                with repo.serial() as lease:
                    repo.publish(lease, replacement)
            self.assertEqual(repo.read_current(), initial)
            return True

        def send_after_snapshot(probe):
            self.assertEqual(self.journal.read().phase, "dispatching")
            with repo.serial() as lease:
                self.assertEqual(repo.publish(lease, replacement), replacement)
            return "accepted"

        self.notice_policy.side_effect = try_replacement
        self.host.send_direct_probe.side_effect = send_after_snapshot
        received = self.finish_with_dispatch_observations(state, lambda: state.preparation_id)

        self.assertEqual(received.phase, "received")
        self.assertEqual(repo.read_current(), replacement)
        self.notice_policy.assert_called_once()
        self.host.send_direct_probe.assert_called_once_with(offer.notification_id)

    def test_transition_initializer_contention_rechecks_current_preparation(self):
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository

        state = self.journal.advance(self.state, "finalization_result", "completed")
        offer = state.offer
        paths = self.scope.paths
        transition = paths.review_continuation_store(offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        self.read_only_finalizer(self.report)

        with ExitStack() as initializer:
            initializer.enter_context(TransitionRepository(transition).serial(create=True))

            def wait_for_initializer(_delay):
                with delegation.ParentDispatchRepository(paths.review_wait_dispatch_store(offer.parent_id)).serial():
                    self.assertEqual(self.journal.read(), state)
                initializer.close()
                return False

            with mock.patch.object(self.service._closed, "wait", side_effect=wait_for_initializer) as wait:
                received = self.finish_with_dispatch_observations(state, lambda: state.preparation_id)

        wait.assert_called_once()
        self.assertEqual(received.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(offer.notification_id)

    def test_recorded_transition_fence_leaves_original_notice_unused(self):
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from tests.test_review_answer_continuation_preparation import fixture as continuation_fixture

        state = self.journal.advance(self.state, "finalization_result", "completed")
        offer = state.offer
        paths = self.scope.paths
        repository = TransitionRepository(paths.review_continuation_store(
            offer.parent_id, offer.basis.task_id, offer.basis.target_generation))
        _, _, pending = continuation_fixture()
        with repository.serial(create=True) as lease:
            repository.fence(lease, replace(pending, preparation_id=state.preparation_id))
        self.read_only_finalizer(self.report)

        self.assertEqual(self.finish_with_dispatch_observations(state, lambda: state.preparation_id), state)
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_slot_advice_reobserves_access_to_existing_empty_transition_lock(self):
        self.check_slot_advice_reobserves_local_basis("open")

    def test_slot_dispatch_keeps_reservation_after_cleanup_of_existing_empty_transition_lock_fails(self):
        for operation in ("unlock", "close"):
            with self.subTest(operation=operation):
                self.check_slot_advice_reobserves_local_basis(operation)

    def check_slot_advice_reobserves_local_basis(self, operation):
        from task_governance_tool.review_wait_runtime import review_wait_repository
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository

        offer = self.state.offer
        journal = DelegationRepository(self.journal.path.with_name(f"empty-transition-slot-{operation}.sqlite"))
        journal.create_offer(offer)
        state = journal.read()
        for event, value in (("claim", self.state.parent_turn), ("accepted", self.state.binding),
                             ("publish", self.state.binding), ("ready", self.state.preparation_id),
                             ("review_results", "ok,format_invalid")):
            state = journal.advance(state, event, value)
        paths = self.scope.paths
        transition = TransitionRepository(paths.review_continuation_store(
            offer.parent_id, offer.basis.task_id, offer.basis.target_generation))
        with transition.serial(create=True):
            pass
        self.assertEqual(transition.read_observation(), ())
        self.host.reset_mock()
        self.host.observe_receipt.return_value = str(uuid4())
        report = {**self.report, "task_status": "in_progress",
                  "reviews": {"counts": {"changes_requested_current_generation": 1}},
                  "observed_registered_receipt_ids": ["tg_review_receipt_" + "a" * 16]}
        open_descriptor = review_wait_repository.os.open
        lock_descriptor = review_wait_repository._lock
        close_descriptor = review_wait_repository.os.close
        active_descriptor = None
        denied = []

        def deny_once(stage):
            after_reservation = operation == "open" or journal.read().phase == "dispatching"
            if stage == operation and not denied and after_reservation:
                denied.append(stage)
                raise PermissionError(errno.EACCES, "fixture sharing violation")

        def observe_open(path, *args, **kwargs):
            nonlocal active_descriptor
            if path == transition.lock_path:
                deny_once("open")
                active_descriptor = open_descriptor(path, *args, **kwargs)
                return active_descriptor
            return open_descriptor(path, *args, **kwargs)

        def observe_lock(descriptor, *, release=False):
            if release and descriptor == active_descriptor:
                deny_once("unlock")
            return lock_descriptor(descriptor, release=release)

        def observe_close(descriptor):
            nonlocal active_descriptor
            close_descriptor(descriptor)
            if descriptor == active_descriptor:
                active_descriptor = None
                deny_once("close")

        if operation == "snapshot close":
            def close_snapshot(_):
                if journal.read().phase == "dispatching" and not denied:
                    denied.append(operation)
                    raise OSError(errno.EIO, "fixture snapshot close failure")

            guard = self.simulated_posix_restore_guard(close_snapshot)

            @contextmanager
            def observe_task_basis(target, *_args, **_kwargs):
                with guard(target):
                    yield True

            self.notification_basis.side_effect = observe_task_basis

        def wait_without_dispatch_lease(_delay):
            with delegation.ParentDispatchRepository(paths.review_wait_dispatch_store(offer.parent_id)).serial():
                if operation == "open":
                    self.assertEqual(journal.read(), state)
                    self.host.prepare_failure.assert_not_called()
                else:
                    self.assertEqual((journal.read().phase, journal.read().fence),
                                     ("dispatching", self.host.read_parent.return_value.turn_id))
                    self.host.prepare_failure.assert_called_once()
                self.host.send_direct_probe.assert_not_called()
                self.assertIsNone(active_descriptor)
            return False

        with (mock.patch.object(self.service, "_finalization_report", return_value=report),
              mock.patch.object(review_wait_repository.os, "open", side_effect=observe_open),
              mock.patch.object(review_wait_repository, "_lock", side_effect=observe_lock),
              mock.patch.object(review_wait_repository.os, "close", side_effect=observe_close),
              mock.patch.object(self.service._closed, "wait", side_effect=wait_without_dispatch_lease) as wait):
            self.service._notify(paths, journal, self.host, state, admitted=lambda: True,
                repair_guidance=lambda: self.service._observe_slot_repair_guidance(self.repo, self.scope, state))

        self.assertEqual(denied, [operation])
        self.host.prepare_failure.assert_called_once()
        self.assertIs(self.host.prepare_failure.call_args.kwargs.get("repair_guidance", False), True)
        if operation == "open":
            self.host.send_direct_probe.assert_called_once_with(offer.notification_id)
            self.assertEqual(journal.read().phase, "received")
        else:
            self.host.send_direct_probe.assert_not_called()
            self.host.observe_receipt.assert_not_called()
            self.assertEqual(journal.read().phase, "dispatching")
        wait.assert_called_once()

    def test_journal_reader_during_send_commit_requires_fresh_generation(self):
        from task_governance_tool.review_wait_runtime import review_wait_repository

        commit_reached = Event()
        reader_open = Event()
        replaced = Event()
        readers = []
        connect = review_wait_repository.connect_traced

        def watch_commit(database, *args, **kwargs):
            connection = connect(database, *args, **kwargs)
            if database == self.journal.path.as_uri() + "?mode=rw":
                def trace(statement):
                    if reader_open.is_set() and statement == "COMMIT":
                        commit_reached.set()

                connection.set_trace_callback(trace)
            return connection

        def hold_reader(task, _manifest_db):
            self.assertFalse(reader_open.is_set())
            connection = sqlite3.connect(self.journal.path.as_uri() + "?mode=ro", uri=True,
                                         isolation_level=None, check_same_thread=False)
            connection.execute("BEGIN")
            connection.execute("SELECT COUNT(*) FROM events").fetchone()
            reader_open.set()

            def replace_before_release():
                try:
                    if commit_reached.wait(4):
                        # Keep the shared lock through COMMIT admission but release it
                        # well inside the journal's ordinary one-second timeout.
                        Event().wait(0.15)
                        task["review_target_generation"] += 1
                        replaced.set()
                finally:
                    connection.close()

            readers.append(Thread(target=replace_before_release))
            readers[-1].start()
            return True

        try:
            with mock.patch.object(review_wait_repository, "connect_traced", side_effect=watch_commit):
                state = self.deliver_completed_intent(during_last_policy_read=hold_reader)
        finally:
            for reader in readers:
                reader.join(6)

        self.assertTrue(replaced.is_set())
        self.assertEqual((state.phase, state.fence, state.transport, state.receipt),
                         ("report_ready", None, None, None))
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_original_completion_owner_release_delivers_once(self):
        state = self.deliver_completed_intent(replace_generation=False)
        self.assertEqual(state.phase, "received")
        self.assertEqual(self.finish_after_acceptance(state), state)
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        self.host.observe_receipt.assert_called_once()
        report = self.host.prepare_finalization.call_args.args[1]
        self.assertEqual((report["status"], report["task_status"], report["commit_id"]), ("completed", "done", "c" * 40))

    def test_first_core_read_busy_at_dispatch_recovers_complete_report(self):
        self.check_report_read_contention("core")

    def test_first_intent_read_busy_at_dispatch_recovers_complete_report(self):
        self.check_report_read_contention("intent")

    def test_candidate_resolution_process_failure_rebuilds_only_its_report(self):
        self.check_publication_report_read("candidate", OSError("Git did not start"), retry=True)

    def test_head_resolution_timeout_rebuilds_only_its_report(self):
        self.check_publication_report_read("HEAD", subprocess.TimeoutExpired("git", 15), retry=True)

    def test_missing_candidate_is_reported_without_retry(self):
        self.check_publication_report_read("candidate", subprocess.CompletedProcess([], 128, ""), retry=False)

    def test_malformed_head_object_id_is_reported_without_retry(self):
        self.check_publication_report_read("HEAD", subprocess.CompletedProcess([], 0, "bad-id\n"), retry=False)

    def check_publication_report_read(self, revision, git_result, *, retry):
        from task_governance_tool import completion, git_snapshot

        dispatch = mock.Mock()
        queries = []
        def publication(path, *, candidate, base, fingerprint, **_):
            if not dispatch.called or queries and retry:
                return True
            def git(argv, **kwargs):
                queries.append(argv[-1])
                if isinstance(git_result, Exception):
                    raise git_result
                return git_result
            with mock.patch.object(subprocess, "run", side_effect=git):
                if revision == "candidate":
                    git_snapshot.verify_git_snapshot_commit(path, candidate, expected_base_revision=base,
                                                           expected_fingerprint=fingerprint)
                else:
                    completion.resolve_git_commit(path, "HEAD")
            self.fail("the failed git observation unexpectedly returned an object ID")

        def retry_outside_dispatch_lease(_delay):
            self.assertTrue(retry)
            record = self.journal.read()
            with delegation.ParentDispatchRepository(self.scope.paths.review_wait_dispatch_store(record.offer.parent_id)).serial():
                self.assertIsNone(record.fence)
            self.delivery.reset_mock()
            return False

        with (mock.patch.object(self.service._closed, "wait", side_effect=retry_outside_dispatch_lease) as waited,
              mock.patch.object(review_finalization.Core, "register") as register,
              mock.patch.object(review_finalization.git, "publish_candidate") as publish,
              mock.patch.object(review_finalization.Core, "complete") as complete):
            state = self.deliver_completed_intent(on_dispatch=dispatch, read_publication=publication)
        self.assertEqual(state.phase, "received")
        self.assertEqual(queries, [("c" * 40 if revision == "candidate" else "HEAD") + "^{commit}"])
        self.assertEqual(waited.call_count, int(retry))
        self.assertEqual(dispatch.call_count, 2 if retry else 1)
        self.delivery.assert_called_with(self.repo, state.offer)
        register.assert_not_called()
        publish.assert_not_called()
        complete.assert_not_called()
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        report = self.host.prepare_finalization.call_args.args[1]
        self.assertEqual(report["commit_observation"], "published" if retry else "unavailable")
        self.assertEqual("current_git_publication" in report["unavailable"], not retry)
        self.assertEqual([row["registered_receipt_id"] for row in report["originals"]], report["registered_receipt_ids"])

    def test_recovered_done_task_retries_busy_report_journal_without_effects(self):
        self.check_recovered_report_journal(damaged_original=False)

    def test_busy_report_projection_preserves_originals_error_from_native_execution(self):
        self.check_recovered_report_journal(damaged_original=True)

    def check_recovered_report_journal(self, *, damaged_original):
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError

        def present(state):
            self.assertEqual(state.phase, "answers_ready")
            if damaged_original:
                (self.repo / state.offer.directory / "review-1.json").write_bytes(b"invalid original")
            read = FinalizationRepository.read
            finalizer_type = review_finalization.Finalizer
            execute = finalizer_type.execute
            reading_result = Event()
            errors = []
            native_results = []
            def observe_result(finalizer, **options):
                if options.get("check"):
                    return execute(finalizer, **options)
                native_results.append(None)
                report = execute(finalizer, **options)
                native_results[-1] = (report["status"], report["blocking_code"])
                return report

            def observe_finalizer(*args, **options):
                read_result = options.get("read_result")
                if read_result is not None:
                    def during_result(project):
                        def observed_project():
                            reading_result.set()
                            try:
                                return project()
                            finally:
                                reading_result.clear()
                        return read_result(observed_project)
                    options["read_result"] = during_result
                return finalizer_type(*args, **options)

            def read_report(intent):
                if reading_result.is_set() and not errors:
                    with closing(sqlite3.connect(intent.path, timeout=0)) as writer:
                        writer.execute("BEGIN EXCLUSIVE")
                        try:
                            read(intent)
                        except RepositoryError as exc:
                            errors.append(exc.code)
                            raise
                        self.fail("the exclusive intent lock allowed the report read")
                return read(intent)

            with (mock.patch.object(FinalizationRepository, "read", read_report),
                  mock.patch.object(finalizer_type, "execute", observe_result),
                  mock.patch.object(review_finalization, "Finalizer", side_effect=observe_finalizer),
                  mock.patch.object(review_finalization.Core, "register") as register,
                  mock.patch.object(review_finalization.git, "publish_candidate") as publish,
                  mock.patch.object(review_finalization.Core, "complete") as complete):
                reply = self.present_saved_offer(state.offer)
            self.assertTrue(reply["parent_may_end"], reply)
            self.assertEqual(len(errors), 1, errors)
            self.assertEqual((self.journal.read().phase, self.host.send_direct_probe.call_count),
                             ("received", 1), errors)
            register.assert_not_called()
            publish.assert_not_called()
            complete.assert_not_called()
            self.host.open_reviewers.assert_not_called()
            self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
            notice = self.host.prepare_finalization.call_args.args[1]
            expected = ("attention_required", "finalization_originals_unavailable") if damaged_original else ("completed", None)
            self.assertEqual(native_results, [expected])
            self.assertEqual((notice["status"], notice["blocking_code"]), expected)
            self.assertEqual((notice["task_status"], notice["commit_id"]), ("done", "c" * 40))
            if damaged_original:
                self.assertEqual([row["status"] for row in notice["originals"]], ["unavailable", "available"])
            else:
                self.assertEqual([row["review"]["verdict"] for row in notice["originals"]], ["pass", "pass"])
                self.assertEqual([row["registered_receipt_id"] for row in notice["originals"]], notice["registered_receipt_ids"])

        self.deliver_completed_intent(physical_originals=True, answers_ready=True, present=present)

    def check_report_read_contention(self, source):
        from tests.test_selection import initialized_target
        from task_governance_tool import storage
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.sqlite_connection import connect_readonly, StorageError
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError

        dispatch = mock.Mock()
        errors = []
        def read_once_locked(path, read):
            if not dispatch.called or errors:
                return read()
            with closing(sqlite3.connect(path, timeout=0)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
                try:
                    read()
                except (RepositoryError, StorageError) as error:
                    errors.append(error.code)
                    raise
                self.fail("exclusive SQLite lock allowed the read")

        target = initialized_target(self.repo) if source == "core" else None
        def read_core(_task):
            if target is not None:
                def inspect():
                    with closing(storage.connect_initialized_readonly(target, operation_local=True)):
                        pass
                read_once_locked(target.db_path, inspect)
            return mock.DEFAULT

        native_read = FinalizationRepository.read
        def read_intent(intent):
            if source == "intent":
                return read_once_locked(intent.path, lambda: native_read(intent))
            return native_read(intent)

        def wait_after_release(_delay):
            lock = delegation.ParentDispatchRepository(self.scope.paths.review_wait_dispatch_store(self.state.offer.parent_id))
            with lock.serial():
                self.assertIsNone(self.journal.read().fence)
                self.host.send_direct_probe.assert_not_called()
            self.delivery.reset_mock()
            return False

        with (mock.patch.object(storage, "connect_readonly", side_effect=lambda path: connect_readonly(path, timeout=0)),
              mock.patch.object(FinalizationRepository, "read", read_intent),
              mock.patch.object(self.service._closed, "wait", side_effect=wait_after_release) as waited):
            state = self.deliver_completed_intent(on_dispatch=dispatch, before_core_read=read_core)
            self.finish_after_acceptance(state)
        self.assertEqual(state.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        report = self.host.prepare_finalization.call_args.args[1]
        self.assertEqual((report["status"], report["blocking_code"], report["task_status"], report["stages"]),
                         ("completed", None, "done", self.report["stages"]), report)
        self.assertEqual([row["registered_receipt_id"] for row in report["originals"]], report["registered_receipt_ids"])
        self.assertEqual([row["review"]["verdict"] for row in report["originals"]], ["pass", "pass"])
        self.assertEqual(errors, ["database_busy" if source == "core" else "observation_busy"])
        waited.assert_called_once()
        self.assertGreaterEqual(dispatch.call_count, 2)
        self.delivery.assert_called_with(self.repo, state.offer)

    def deliver_with_state_ignore_result(self, *, ignored):
        from task_governance_tool import project_scope, review_handoff_scope

        # Exercise the installed-project resolver's real state-ignore check.
        # Only the subprocess response and the matching DB binding are controlled.
        script = self.repo / ".agents/skills/task-governance-tool/scripts/task_governance_tool/review_handoff_scope.py"
        script.parent.mkdir(parents=True)
        script.touch()
        (self.repo / ".git").mkdir()
        self.scope.binding = "matching"
        self.scope.error_code = None
        self.scope.read_connection = None
        dispatch = mock.Mock()
        reads = []
        def check_ignore(argv, **_):
            self.assertIn("check-ignore", argv)
            if dispatch.called:
                reads.append(argv[-1])
                if not ignored:
                    return subprocess.CompletedProcess(argv, 1)
                if len(reads) == 1:
                    raise subprocess.TimeoutExpired(argv, 2)
            return subprocess.CompletedProcess(argv, 0)
        with (mock.patch.object(review_handoff_scope, "__file__", str(script)),
              mock.patch.object(review_handoff_scope, "resolve_project_state", return_value=self.scope),
              mock.patch.object(project_scope.subprocess, "run", side_effect=check_ignore),
              mock.patch.object(self.service._closed, "wait", side_effect=(False, True)) as wait):
            state = self.deliver_completed_intent(on_dispatch=dispatch, resolve_scope=review_handoff_scope.resolve)
        self.assertEqual(set(reads), {project_scope.STATE_IGNORE_OPERANDS["ordinary"]})
        return state, reads, wait

    def test_finalizer_scope_git_timeout_at_dispatch_delivers_saved_completion_once(self):
        state, reads, wait = self.deliver_with_state_ignore_result(ignored=True)
        self.assertGreaterEqual(len(reads), 2)
        wait.assert_called_once()
        self.assertEqual(state.phase, "received")
        self.host.send_direct_probe.assert_called_once_with(state.offer.notification_id)
        self.assertEqual(self.host.prepare_finalization.call_args.args[1]["status"], "completed")

    def test_state_confirmed_unignored_at_dispatch_leaves_send_unused(self):
        state, reads, wait = self.deliver_with_state_ignore_result(ignored=False)
        self.assertEqual(len(reads), 1)
        wait.assert_not_called()
        self.assertEqual((state.phase, state.fence), ("report_ready", None))
        self.host.send_direct_probe.assert_not_called()

    def test_recorded_business_result_reopens_only_the_read_only_report(self):
        self.report["unavailable"] = []
        real_advance = self.journal.advance
        def commit_and_lose_reply(before, event, value):
            real_advance(before, event, value)
            raise OSError("reply lost after the local result committed")

        with (mock.patch.object(self.service, "_notify_finalization") as notify,
              mock.patch.object(self.journal, "advance", side_effect=commit_and_lose_reply) as save,
              mock.patch.object(self.service, "_finalization_report", return_value=self.report) as report):
            self.assertTrue(self.finish(self.state)["parent_may_end"])
            settled = self.journal.read()
            self.assertEqual((settled.phase, settled.finalization_outcome), ("report_ready", "completed"))
            save.assert_called_once()
            self.assertEqual(report.call_args_list, [mock.call(self.repo, self.scope, self.state, for_delivery=True),
                mock.call(self.repo, self.scope, self.state, host=self.host, waiting=None)])
            self.assertEqual(notify.call_args.args[4:6], (settled, self.report))
            self.assertTrue(self.finish(settled)["parent_may_end"])
            self.assertEqual(report.call_args, mock.call(self.repo, self.scope, settled, for_delivery=True))
            self.assertEqual(save.call_count, 1)

    def test_restart_after_unknown_send_returns_report_and_actual_unconfirmed_transport(self):
        state = self.journal.advance(self.state, "finalization_result", "finalization_findings_require_judgment")
        state = self.journal.advance(state, "dispatch", self.state.parent_turn)
        state = self.journal.advance(state, "sent", "unknown")
        negative = {**self.report, "ok": False, "status": "attention_required"}
        finalizer = mock.Mock()
        finalizer.journal.read_observation.return_value = SimpleNamespace(continuation_id=None)
        finalizer.require_original_report_authority.return_value = state.offer.basis.target_generation
        with (mock.patch.object(self.service, "_notify_finalization") as notify,
              mock.patch.object(review_finalization, "Finalizer", return_value=finalizer),
              mock.patch.object(self.service, "_original_replay_result", return_value=negative) as report):
            reply = self.finish(state)
        report.assert_called_once_with(self.repo, state, finalizer, historical=False, only_if_registered=False)
        self.assertEqual(finalizer.require_original_report_authority.call_count, 2)
        notify.assert_not_called()
        self.assertEqual((reply["finalization"], reply["parent_may_end"], reply["transport"], reply["acknowledged_turn"]),
                         (negative, False, "unknown", None))
        self.host.observe_receipt.assert_not_called()
        self.host.send_direct_probe.assert_not_called()
        self.assertEqual(self.journal.read(), state)

    def check_warning_delivery(self, interrupted):
        cli = review_finalization.cli
        warning = {"code": "viewer_refresh_failed", "message": "Viewer refresh failed."}
        actual = {**self.report, "task_status": "done", "commit_id": "a" * 40, "unavailable": []}
        executions = []

        def new_finalizer(repo, task_id, caller, **_):
            core = review_finalization.Core(repo, self.scope.target, caller)
            def execute(*, check=False, guard=None, observe_report_basis=None):
                if not check:
                    executions.append(task_id)
                    for command in ("review.result.add", "task.complete"):
                        result = cli.CommandResult(ok=True, command=command,
                            mutation_outcome=cli.MutationOutcome(state_changed=True, viewer_relevant=True))
                        core._maintain(core.context(command), result)
                return {**actual, "maintenance_warnings": list(core.maintenance_warnings)}
            return mock.Mock(core=core, execute=execute)

        with (mock.patch.object(review_finalization, "Finalizer", side_effect=new_finalizer),
              mock.patch.object(cli, "run_post_commit_maintenance", side_effect=([warning], [])) as maintain,
              mock.patch.object(self.service, "_published_preparation", return_value=self.state.preparation_id)):
            if interrupted:
                with (mock.patch.object(self.service, "_notify_finalization", side_effect=InterruptedError) as before_send,
                      self.assertRaises(InterruptedError)):
                    self.finish_after_acceptance(self.state)
                self.assertEqual(before_send.call_args.args[5]["maintenance_warnings"], [warning])
                self.assertEqual(self.journal.read().phase, "report_ready")
                self.host.send_direct_probe.assert_not_called()
            settled = self.finish_after_acceptance(self.journal.read())
            self.finish_after_acceptance(settled)
        notice = self.host.prepare_finalization.call_args.args[1]
        self.assertEqual((notice["status"], notice["task_status"], notice["commit_id"]),
                         ("completed", "done", actual["commit_id"]))
        self.assertEqual(executions, [self.state.offer.basis.task_id])
        self.assertEqual(maintain.call_count, 2)
        self.host.send_direct_probe.assert_called_once_with(self.state.offer.notification_id)
        return notice

    def test_delivery_preserves_observed_warnings_across_final_read_only_check(self):
        notice = self.check_warning_delivery(interrupted=False)
        self.assertEqual([item["code"] for item in notice["maintenance_warnings"]], ["viewer_refresh_failed"])
        self.assertEqual(notice["unavailable"], [])

    def test_restart_before_first_delivery_reports_unavailable_prior_warnings(self):
        notice = self.check_warning_delivery(interrupted=True)
        self.assertEqual(notice["unavailable"], ["prior_maintenance_warnings"])

    def run_guard(self, registration, saved, *, parent_reads=None, wait=None, preparation_reads=None, refusal_reads=None,
                  publication=None, commit_phase="not_started"):
        finalizer = mock.Mock()
        finalizer.core.observed_maintenance = {"review.result.add", "task.complete"}
        finalizer.journal.read.return_value = SimpleNamespace(registration=registration, continuation_id=None,
            commit=commit_phase, branch=self.state.offer.branch, basis=self.state.offer.handoff_basis())
        finalizer.saved_results_ready.return_value = saved
        finalizer.observe_registration_recovery.return_value = (
            publication, {"task": {"status": "in_progress"}} if publication else None, None)
        observed = mock.Mock()
        effect = mock.Mock()
        def execute(*, guard):
            try:
                guard(observed)
            except Exception as error:
                return {**self.report, "ok": False, "status": "attention_required", "blocking_code": error.code,
                        "stages": dict(registration=registration, commit="not_started", completion="not_started")}
            effect()
            return self.report
        finalizer.execute.side_effect = execute
        if parent_reads is not None:
            self.host.read_parent.side_effect = parent_reads
        turns = tuple((str(uuid4()), str(uuid4()), "completed") for _ in range(2))
        with (mock.patch.object(review_finalization, "Finalizer", return_value=finalizer),
              mock.patch.object(self.service, "_published_preparation", return_value=self.state.preparation_id,
                                side_effect=preparation_reads),
              mock.patch.object(delegation.runner, "inspect_delegated_verification") as runner,
              mock.patch.object(delegation, "_preparation_refusal", return_value=None, side_effect=refusal_reads),
              mock.patch.object(worker_review, "confirm_answers", return_value=turns) as answers,
              mock.patch.object(self.service._closed, "wait", side_effect=wait) as waited):
            if publication:
                runner.return_value.status = "passed"
            result = self.service._finalization_report(self.repo, self.scope, self.state, host=self.host)
        return SimpleNamespace(result=result, runner=runner, answers=answers, observed=observed, turns=turns,
                               finalizer=finalizer, wait=waited, effect=effect)

    def test_git_read_recovers_before_preparation_and_inside_native_guard(self):
        for point in ("preparation", "guard"):
            with self.subTest(point=point):
                if point == "preparation":
                    options = {"preparation_reads": [delegation.files.HandoffIgnoreUnavailable("handoff_ignore_required"),
                                                     self.state.preparation_id]}
                else:
                    options = {"refusal_reads": [delegation.git.GitSnapshotUnavailable("invalid_review_evidence",
                                                 "Git target unavailable", "review_target_value"), None]}
                run = self.run_guard("not_started", False, **options)
                self.assertEqual(run.result, self.report)
                run.wait.assert_called_once()
                run.effect.assert_called_once()
                run.answers.assert_called_once_with(self.repo, self.scope, self.state)
                self.assertEqual(run.observed.call_args_list, [mock.call(turn) for turn in run.turns])

    def test_original_runner_and_slot_turns_guard_initial_registration(self):
        run = self.run_guard("not_started", False)
        self.assertEqual(run.result, self.report)
        self.assertEqual(run.runner.call_args.kwargs["attempt_id"], self.state.offer.attempt_id)
        self.assertEqual(run.observed.call_args_list, [mock.call(turn) for turn in run.turns])
        run.answers.assert_called_once_with(self.repo, self.scope, self.state)

    def test_preparation_read_contention_recovers_the_same_attempt_before_effect(self):
        from tests.test_review_preparation_repository import record
        from task_governance_tool.review_preparation_repository import PreparationRepository
        preparation = PreparationRepository(self.journal.path.with_name("preparation.sqlite"))
        with preparation.serial(initial=record(preparation_id=self.state.preparation_id)):
            pass
        with closing(sqlite3.connect(preparation.path, timeout=0)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            def read_preparation(repo, offer, caller, *, require_unused):
                self.assertEqual((repo, offer, caller.require(), require_unused),
                                 (self.repo, self.state.offer, self.state.offer.parent_id, False))
                return preparation.read_current(observation=True).preparation_id
            def release(_delay):
                self.assertTrue(writer.in_transaction)
                writer.rollback()
                self.permission.reset_mock()
                return False
            run = self.run_guard("not_started", False, preparation_reads=read_preparation, wait=release)
        self.assertEqual(run.result, self.report)
        self.assertTrue(self.permission.called, "recovery requires current authority")
        run.wait.assert_called_once()
        run.finalizer.execute.assert_called_once()
        self.assertEqual(run.runner.call_args.kwargs["attempt_id"], self.state.offer.attempt_id)
        self.assertEqual(run.observed.call_args_list, [mock.call(turn) for turn in run.turns])

    def test_published_candidate_recovery_uses_registered_originals_without_checking_precommit_head(self):
        run = self.run_guard("succeeded", True)
        self.assertEqual(run.result, self.report)
        run.runner.assert_not_called()
        run.answers.assert_not_called()
        run.finalizer.saved_results_ready.assert_called_once()

    def test_recovery_guard_uses_recorded_history_only_after_confirmed_publication(self):
        revision = "a" * 40
        for phase in ("succeeded", "dispatching"):
            with self.subTest(phase=phase), \
                    mock.patch.object(delegation, "_publication_branch_matches", return_value=True), \
                    mock.patch.object(delegation.git, "require_recorded_publication") as recorded, \
                    mock.patch.object(delegation.git, "require_published_revision") as exact:
                run = self.run_guard("succeeded", False, publication=revision, commit_phase=phase)
                run.effect.assert_called_once()
                run.answers.assert_not_called()
                if phase == "succeeded":
                    recorded.assert_called_once_with(self.repo, revision=revision,
                        base=self.state.offer.basis.target_base_revision,
                        fingerprint=self.state.offer.basis.target_value, expected_branch=self.state.offer.branch)
                    exact.assert_not_called()
                else:
                    exact.assert_called_once_with(self.repo, expected_branch=self.state.offer.branch, revision=revision)
                    recorded.assert_not_called()
        with (mock.patch.object(delegation, "_publication_branch_matches", return_value=True),
              mock.patch.object(delegation.git, "require_recorded_publication",
                                side_effect=delegation.git.FinalizationGitError("review_target_mismatch"))):
            run = self.run_guard("succeeded", False, publication=revision, commit_phase="succeeded")
        run.effect.assert_not_called()
        self.assertEqual(run.result["status"], "attention_required")

    def test_parent_turn_change_defers_before_effect_and_waits_outside_native_execution(self):
        idle = self.host.read_parent.return_value
        busy = ChildTurn(idle.child_id, str(uuid4()), "inProgress", "active")
        run = self.run_guard("succeeded", True, parent_reads=[idle, busy, idle, idle])
        self.assertEqual(run.result, self.report)
        self.assertEqual(run.finalizer.execute.call_count, 2)
        run.wait.assert_called_once()

    def test_temporary_unknown_authority_only_retries_the_guard(self):
        self.permission.side_effect = (True, None, True, True)
        run = self.run_guard("succeeded", True)
        self.assertEqual(run.result, self.report)
        run.wait.assert_called_once()
        self.assertEqual(run.finalizer.execute.call_count, 2)

    def test_no_task_or_git_effect_for_rebound_preparation(self):
        with (mock.patch.object(review_finalization, "Finalizer") as create,
              mock.patch.object(self.service, "_published_preparation", return_value=None)):
            report = self.service._finalization_report(self.repo, self.scope, self.state, host=self.host)
        self.assertEqual((report["blocking_code"], report["stages"]), ("review_packet_stale", None))
        create.assert_not_called()
