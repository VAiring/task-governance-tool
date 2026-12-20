"""Worker launch, collection and restart using real journals and a local App Server stand-in."""

from concurrent.futures import Future
from contextlib import closing, contextmanager, ExitStack, nullcontext
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Timer
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless
from uuid import uuid4

from tests.test_review_continuation import A, B, basis, ident
from tests.test_review_answer_pure_values import TURN1, TURN2
from tests.test_review_handoff import packet_for
from tests.test_m242_runner_git import git
from tests.test_selection import initialized_target
from task_governance_tool.delegated_review_history import observe_issued_first_turn, observe_original_review_slots
from task_governance_tool import delegated_review_history as review_history
from task_governance_tool.delegated_verification_repository import DelegationRepository, Offer, Progress, WorkerReviewGrant
from task_governance_tool import (delegated_verification as delegation, git_snapshot, review_answer_registration,
                                  review_finalization, review_handoff_originals, setup_feature_config, sqlite_connection,
                                  storage, worker_review)
from task_governance_tool import review_handoff_transport as files
from task_governance_tool.completion import record_unavailable_git_read
from task_governance_tool.review_answer import AnswerError, INPUT_LIMIT
from task_governance_tool.review_answer_collection import CollectionService, source, worker_source
from task_governance_tool.review_answer_collection_repository import CollectionRepository
from task_governance_tool.review_answer_handoff import _CollectionAdmission, service_for
from task_governance_tool.review_answer_runtime import bind_initial
from task_governance_tool.review_answer_transport import decode_collected_submission, frame_collected_submission
from task_governance_tool.review_answer_values import basis_digest
from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository
from task_governance_tool.review_handoff_preparation import _requests
from task_governance_tool.review_handoff_scope import (ReviewHandoffFileReadUnavailable, ReviewHandoffIgnoreRequired,
                                                     require_ignored_report_paths)
from task_governance_tool.review_preparation_repository import PreparationRecord, PreparationRepository
from task_governance_tool.review_results import ReviewResultInputError
from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
from task_governance_tool.review_wait_runtime.managed_host import REPAIR_GUIDANCE
from task_governance_tool.review_wait_runtime.worker_reviewer_host import WorkerReviewerHost
from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
from task_governance_tool.review_wait_runtime import review_wait_repository
from task_governance_tool.review_wait_runtime.review_wait_repository import ObservationBusy, RepositoryError, is_repository_contention
from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool.sqlite_connection import StorageError, connect_readonly, nonblocking_read_observation
from task_governance_tool.state_resolver import canonical_state_paths, observe_current_root
from task_governance_tool.verification_runner_service import DelegatedRunnerBasis
from task_governance_tool.worker_review import confirm_answers, issued_change_reviewers, run_reviews
from task_governance_tool.worker_review_repository import WorkerReviewRepository


NEGATIVE = json.dumps(dict(verdict="changes_requested", summary="Fix the reported issue",
    findings=[dict(severity="medium", summary="Missing result")], checks=["Read the candidate"],
    limitations=["No external host"])).encode()
UNABLE = json.dumps(dict(verdict="unable_to_review", summary="Could not inspect one entry",
    findings=[], checks=[], limitations=["One entry unavailable"])).encode()


class ReviewerPeer:
    def __init__(self, root, answers):
        self.root = root
        self.answers = answers
        self.created = []
        self.sent = []
        self.finished = []
        self.reads = []
        self.lose_reply = None
        self.delay_first = False
        self.offline = False
        self.swap_second_turn = False

    @contextmanager
    def open_reviewers(self, repo, *, stopped, authorize_read, authorize_effect):
        # A restart constructs a fresh adapter with no remembered created threads.
        yield WorkerReviewerHost(repo, self.exchange, authorize_read=authorize_read, authorize_effect=authorize_effect)

    def exchange(self, method, params):
        if self.offline:
            raise TimeoutError("peer disconnected")
        if method == "thread/start":
            reviewer = (A, B)[len(self.created)]
            self.created.append((reviewer, params))
            if reviewer == B and self.lose_reply == method:
                raise TimeoutError("created thread, lost reply")
            return dict(cwd=str(self.root), approvalPolicy="never", sandbox={"type": "readOnly"},
                model=params["model"], reasoningEffort=params["config"]["model_reasoning_effort"],
                thread=dict(id=reviewer, cwd=str(self.root), ephemeral=False, historyMode=params["historyMode"], turns=[]))
        reviewer = params["threadId"]
        turn = {A: TURN1, B: TURN2}[reviewer]
        if method == "turn/start":
            self.sent.append((reviewer, params))
            if reviewer == B and self.lose_reply == method:
                raise TimeoutError("started turn, lost reply")
            return {"turn": dict(id=turn, status="inProgress", error=None)}
        if method == "thread/read":
            self.reads.append(reviewer)
            return {"thread": dict(id=reviewer, cwd=str(self.root), ephemeral=False, status={"type": "idle"},
                                   historyMode=dict(self.created)[reviewer]["historyMode"])}
        if method == "thread/turns/list":
            if reviewer not in dict(self.sent):
                return dict(data=[], nextCursor=None)
            running = self.delay_first and reviewer == A and self.reads.count(A) == 2
            items = []
            if params["itemsView"] == "full":
                self.finished.append(reviewer)
                items = [dict(type="userMessage", id="input", content=dict(self.sent)[reviewer]["input"]),
                         dict(type="agentMessage", id="answer", phase="final_answer", text=self.answers[reviewer].decode())]
                if self.swap_second_turn and reviewer == B:
                    turn = TURN1
            return dict(data=[dict(id=turn, status="inProgress" if running else "completed",
                error=None, items=items, itemsView=params["itemsView"])], nextCursor=None)
        raise AssertionError(method)


class WorkerReviewFlowTests(TestCase):
    def setUp(self):
        self.original_collection_observation = _CollectionAdmission._observe
        self.prepare_worker_fixture(self.enterContext)

    def prepare_worker_fixture(self, enter_context, *, native=None, staged=False):
        self.root = native.repo if native is not None else Path(enter_context(
            TemporaryDirectory(prefix="taskgov-worker-review-"))).resolve()
        git(self.root, "init", "--quiet")
        (self.root / ".gitignore").write_text("/reviews/\n/.taskgov/\n", encoding="utf-8")
        directory = "reviews"
        (self.root / directory).mkdir()
        paths = canonical_state_paths(self.root / "skill", repo=self.root)
        paths.review_wait_root.mkdir(parents=True)
        if native is not None or staged:
            from tests.test_m242_runner_git import commit

            git(self.root, "add", "--", ".gitignore")
            commit(self.root, "Base for exact worker registration")
            (self.root / "material.txt").write_text("Reviewed change\n", encoding="utf-8")
            git(self.root, "add", "--", "material.txt")
        if native is None:
            self.scope = SimpleNamespace(paths=paths, target=SimpleNamespace(canonical_fixed=False))
            fixed = basis(project_path_hash=observe_current_root(self.root).canonical_path_hash)
            if staged:
                snapshot = git_snapshot.capture_git_snapshot(self.root)
                fixed.update(target_base_revision=snapshot.base_revision, target_value=snapshot.fingerprint)
        else:
            from tests.review_answer_fixture_support import attach_existing
            from task_governance_tool.reviews import set_git_snapshot_target

            with closing(storage.connect_initialized(native.target)) as connection, connection:
                set_git_snapshot_target(connection, native.target.project, native.task_id,
                                        database_target=native.target, caller=native.caller)
            native = attach_existing(db=native.db, repo=self.root, task_id=native.task_id,
                                     schema_version=native.schema_version, target=native.target)
            self.scope = SimpleNamespace(paths=paths, target=native.target)
            fixed = native.basis
        parent, task, generation = fixed["parent_session_id"], fixed["task_id"], fixed["target_generation"]
        key = (parent, task, generation)
        identifier = ident("tg_review_preparation_")
        packet = "reviews/packet.json"
        target = {key: fixed["target_" + key] for key in ("kind", "value", "base_revision", "generation")}
        document = packet_for(dict(task_id=task, contract_revision=fixed["contract_revision"], review_target=target))
        document["review_session_context"] = dict(version=1, project_id=fixed["project_id"], execution_id=fixed["execution_id"])
        packet_bytes = json.dumps(document).encode()
        (self.root / packet).write_bytes(packet_bytes)
        packet_hash = sha256(packet_bytes).hexdigest()
        request_args = SimpleNamespace(directory=directory, reviewers=2, task_id=task)
        issued = _requests(self.root, request_args, packet, collected=True,
                           export_packet_digest=packet_hash)["review_requests"]
        self.requests = [item["request"] for item in issued]
        self.assertEqual(self.requests[0], self.requests[1])
        self.originals = tuple(item["result_path"] for item in issued)
        rows = tuple(dict(version=2, execution_basis=fixed, route="integrated", continuation=None,
            packet_digest="sha256:" + packet_hash, preparation_id=identifier, protocol="review-answer-v1",
            attestation="assigned-independent-review-v1", request_digest="sha256:" + sha256(r.encode()).hexdigest())
            for r in self.requests)
        attempt = ident("tg_verification_runner_attempt_")
        prepared = PreparationRecord(2, identifier, fixed, "integrated", packet, packet_hash, self.originals,
            paths.review_finalization_store(*key).name, "2026-11-23T00:00:00Z", rows, attempt)
        self.prep = prepared
        with PreparationRepository(paths.review_preparation_store(*key)).serial(initial=prepared):
            pass
        self.collection = CollectionRepository(paths.review_answer_collection_store(*key, identifier))
        self.collection.initialize(rows)
        self.launch = WorkerReviewRepository(paths.worker_review_launch_store(*key, identifier))
        digest = "sha256:" + "d" * 64
        runner = DelegatedRunnerBasis(fixed["project_id"], task, fixed["execution_id"], fixed["ownership_generation"],
            fixed["contract_revision"], generation, fixed["target_value"], fixed["target_base_revision"],
            digest, digest, digest, digest)
        offer = Offer(runner, parent, fixed["project_path_hash"], fixed["project_binding_generation"], directory,
            2, "refs/heads/main", attempt, str(uuid4()), WorkerReviewGrant("test-model", "high"))
        self.progress = Progress(offer, "ready", str(uuid4()), digest, identifier)
        # Native Task/Git authority is kept current. Issuance, Packet and result files,
        # Git ignore, all three operational stores and the public host reply parser are real.
        if native is None:
            enter_context(mock.patch.object(_CollectionAdmission, "_observe",
                new=lambda admission, entries: admission._packet()))
        self.stop = mock.Mock()
        self.stop.is_set.return_value = False
        return native

    def run_worker(self, host, *, read_permitted=None):
        return run_reviews(self.root, self.scope, self.progress, host, permitted=lambda: True, stop=self.stop,
                           read_permitted=read_permitted, require_preparation=lambda: None)

    def test_parent_cannot_bind_worker_slots_before_launch_or_while_first_turn_is_pending(self):
        original = self.collection.read()
        parent_host = mock.Mock()
        service = service_for(self.root, self.scope, self.prep, self.prep.collection_bases[0])

        def parent_attempt():
            with self.assertRaises(AnswerError) as error:
                bind_initial(service, parent_host, (A, B), creation_context=True)
            self.assertEqual(error.exception.failure["class"], "binding_mismatch")
            self.assertEqual(self.collection.read(), original)
            parent_host.bind_reviewers.assert_not_called()

        self.assertFalse(self.launch.path.exists())
        parent_attempt()
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        exchange = peer.exchange
        pending = []

        def race(method, params):
            if method == "turn/start" and params["threadId"] == A:
                pending.append(self.launch.read_observation().slots[0].phase)
                parent_attempt()
            return exchange(method, params)

        with mock.patch.object(peer, "exchange", side_effect=race):
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual(pending, ["turn_pending"])
        self.assertEqual([row["binding"]["reviewer_session_id"] for row in self.collection.read()], [A, B])

    def test_registration_rejects_parent_originals_in_a_worker_issued_preparation(self):
        self.assert_registration_rejected(self.saved_originals(("parent-1", "parent-2")))
        self.assertFalse(self.launch.path.exists())

    def test_continuation_assignment_needs_a_recorded_first_turn_on_the_original_generation(self):
        original = self.collection.read()
        digests = tuple(row["request_digest"] for row in self.prep.collection_bases)
        launch = self.launch.initialize(self.progress, self.prep, digests)

        def assignments():
            return worker_review.read_launched_reviewers(self.scope.paths, self.prep)

        with mock.patch.object(DelegationRepository, "read_observation", return_value=self.progress) as offer:
            self.assertEqual(assignments(), {})
            for event, value in (("reserve_thread", None), ("thread_started", A), ("reserve_turn", None)):
                launch = self.launch.advance(launch, 1, event, value)
                self.assertEqual(assignments(), {})
            self.launch.advance(launch, 1, "turn_started", TURN1)
            binding = assignments()
            self.assertEqual(set(binding), {A})
            self.assertEqual(binding[A]["tracking"]["boundary_turn_id"], TURN1)
            changed = replace(self.progress.offer.basis,
                target_generation=self.progress.offer.basis.target_generation + 1)
            offer.return_value = replace(self.progress, offer=replace(self.progress.offer, basis=changed))
            with self.assertRaises(RepositoryError) as rejected:
                assignments()
            self.assertEqual(rejected.exception.code, "binding_mismatch")
        self.assertEqual(self.collection.read(), original)

    def worker_journals(self, *, recovering):
        paths = self.scope.paths
        expected = self.progress
        offer = replace(expected.offer, auto_finalize=True)
        key = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        original = DelegationRepository(paths.delegated_verification_store(*key))
        recovery = DelegationRepository(paths.delegated_review_recovery_store(*key))
        original.create_offer(offer)
        outcome = ("failed", "handoff_unavailable") if recovering else ("ready", expected.preparation_id)
        progress = original.read()
        for event, value in (("claim", expected.parent_turn), ("accepted", expected.binding),
                             ("publish", expected.binding), outcome):
            progress = original.advance(progress, event, value)
        return original, recovery, progress

    def test_continuation_resolves_normal_and_recovered_launches_through_worker_collection(self):
        healthy = json.dumps(dict(json.loads(NEGATIVE), verdict="pass", findings=[])).encode()
        malformed = NEGATIVE.replace(b"changes_requested", b"unrecognized")
        for recovering in (False, True):
            for interrupted in (False, True):
                with self.subTest(recovering=recovering, interrupted=interrupted), ExitStack() as scope:
                    self.prepare_worker_fixture(scope.enter_context)
                    original, recovery, initial = self.worker_journals(recovering=recovering)
                    active = original
                    if recovering:
                        self.assertIsNone(initial.preparation_id)
                        recovery.create_recovered_review(initial, self.prep.preparation_id)
                        active = recovery
                    self.progress = active.read()
                    host = ReviewerPeer(self.root, {A: malformed, B: healthy})
                    exchange = host.exchange

                    def observe_first_turn(method, params):
                        value = exchange(method, params)
                        if (interrupted and method == "thread/turns/list"
                                and params["threadId"] == A and value["data"]):
                            value["data"][0]["status"] = "interrupted"
                        return value

                    with mock.patch.object(host, "exchange", side_effect=observe_first_turn):
                        outcomes = self.run_worker(host)
                    self.assertEqual(outcomes, ("collection_unavailable" if interrupted else "format_invalid", "ok"))
                    recorded = active.advance(self.progress, "review_results", Progress.encode_results(outcomes))
                    records = self.collection.read()
                    if interrupted:
                        self.assertIsNone(records[0]["binding"])
                    else:
                        self.assertEqual(records[0]["binding"]["reviewer_session_id"], A)
                    self.assertFalse((self.root / self.originals[0]).exists())
                    assignments = worker_review.read_launched_reviewers(self.scope.paths, self.prep)
                    worker_review.require_worker_continuation(self.root, self.scope, self.prep, (A,))
                    with worker_review.worker_continuation_effect(self.root, self.scope, self.prep, (A,)):
                        for journal in (original, recovery) if recovering else (original,):
                            def write():
                                with journal.writer():
                                    self.fail("the original attempt writer lease was not retained")
                            self.assert_worker_save_waits(write)
                    self.assertEqual(set(assignments), {A, B})
                    self.assertEqual(assignments[A]["tracking"]["boundary_turn_id"], TURN1)
                    self.assertEqual(assignments[B], records[1]["binding"])
                    self.assertEqual((self.root / self.originals[1]).read_bytes(), healthy)
                    self.assertEqual(self.collection.read(), records)
                    self.assertEqual(active.read(), recorded)
                    self.assertEqual(original.read(), initial if recovering else recorded)

    def test_live_continuation_refuses_the_worker_recorded_first_request_mismatch(self):
        from tests.test_review_answer_tracking_collection import tracking_fixture
        from task_governance_tool import review_answer_handoff, review_answer_runtime, review_handoff_continuation

        for recovering in (False, True):
            for previously_armed in (False, True):
                with self.subTest(recovering=recovering, previously_armed=previously_armed), ExitStack() as scope:
                    self.prepare_worker_fixture(scope.enter_context, staged=True)
                    original, recovery, initial = self.worker_journals(recovering=recovering)
                    active = original
                    if recovering:
                        recovery.create_recovered_review(initial, self.prep.preparation_id)
                        active = recovery
                    self.progress = active.read()
                    peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
                    exchange = peer.exchange

                    def other_request(method, params):
                        observed = exchange(method, params)
                        if method == "thread/turns/list" and params["threadId"] == A and params["itemsView"] == "full":
                            observed["data"][0]["items"][0]["content"] = [{"type": "text", "text": "Different issued request"}]
                        return observed

                    with mock.patch.object(peer, "exchange", side_effect=other_request):
                        outcomes = self.run_worker(peer)
                    self.assertEqual(outcomes, ("binding_mismatch", "ok"))
                    originals = self.collection.read()
                    sibling = self.root / self.originals[1]
                    self.assertIsNone(originals[0]["binding"])
                    sibling_bytes = sibling.read_bytes()

                    # Exercise the real arm and collection effect gates against
                    # an already prepared continuation. Only the native
                    # selection/Packet linkage is supplied by the fixture.
                    continued, _ = tracking_fixture(continuation=True)
                    basis = dict(continued["basis"], execution_basis=self.prep.basis,
                        preparation_id=self.prep.preparation_id, route=self.prep.route)
                    continued_repo = CollectionRepository(self.root / "continued.sqlite")
                    continued_repo.initialize((basis,))
                    admission = _CollectionAdmission(self.root, self.scope, self.prep, continued_repo,
                        (basis_digest(basis),), "", "", ("reviews/supplement.json",), True, False, None)
                    scope.enter_context(mock.patch.object(review_answer_handoff, "_admit_fresh_source", return_value=A))
                    service = CollectionService(self.root, continued_repo, original_paths=admission.result_paths,
                        admit_basis=lambda value, number: admission._source(self.scope.paths, value, number, ()))
                    initial_service = service_for(self.root, self.scope, self.prep, self.prep.collection_bases[0])
                    context = (self.scope, self.prep, None)
                    scope.enter_context(mock.patch.object(review_answer_runtime, "_source_context", return_value=context))
                    scope.enter_context(mock.patch.object(review_answer_runtime, "_source_service", return_value=initial_service))
                    parent = SimpleNamespace(parent_thread_id=self.prep.basis["parent_session_id"])
                    group = review_answer_runtime.SourceGroup(service, (A,), (1,), (1,))

                    def public_page(_, params):
                        return dict(schemaVersion=1, thread=dict(id=params["threadId"], kind="codex", hostId="local"),
                            page=dict(order="newest_first", limit=2, hasMore=False, nextCursor=None),
                            turns=[dict(id=TURN1, status="completed", error=None, items=[], startedAt=1,
                                        completedAt=2, durationMs=1)])

                    desktop = mock.Mock()
                    desktop._json_call.side_effect = public_page
                    host = review_answer_runtime.PublicAnswerHost(desktop, parent.parent_thread_id)

                    def arm():
                        return review_answer_runtime.arm_sources(group, host, repo=self.root, skill=None, binding=parent)

                    if previously_armed:
                        self.assertEqual(arm()[0]["binding"]["tracking"]["boundary_turn_id"], TURN1)
                        desktop._json_call.assert_called_once()
                        desktop.reset_mock()
                    before = continued_repo.read()
                    pending = ("collection_pending", "ok") if previously_armed else ("binding_mismatch", "collection_pending")
                    interim = active.advance(self.progress, "review_results", Progress.encode_results(pending))
                    if not previously_armed:
                        with self.assertRaises(RepositoryError):
                            active.advance(interim, "review_settled", Progress.encode_results(("ok", "ok")))
                    recorded = active.advance(interim, "review_settled", Progress.encode_results(outcomes))

                    # Integrated continuation validates the original intent before checking the issued request.
                    offer = recorded.offer
                    intent_path = self.scope.paths.review_finalization_store(
                        offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
                    intent = FinalizationRecord(dict(offer.handoff_basis(), version=1, task_status="in_progress",
                        artifact_manifest_id=self.prep.basis["artifact_manifest_id"]), self.prep.packet_path,
                        self.prep.packet_digest, self.originals, offer.branch, commit_message=offer.commit_message)
                    with FinalizationRepository(intent_path).serial(initial=intent):
                        pass
                    args = SimpleNamespace(task_id=recorded.offer.basis.task_id,
                        target_generation=recorded.offer.basis.target_generation, directory="reviews/explicit-supplement")
                    selection = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="supplement",
                        prior_receipt_id=None, reason="Complete the interrupted assignment")])).encode()
                    with (mock.patch.object(review_handoff_continuation, "resolve", return_value=self.scope),
                          mock.patch("task_governance_tool.review_answer_continuation_preparation.choose_protocol",
                                     return_value="review-answer-v1"),
                          mock.patch.object(review_handoff_continuation.core, "read_state",
                                            return_value=SimpleNamespace(basis=self.prep.basis, heads=(), records=()))):
                        rejected = review_handoff_continuation.continue_reviews(self.root, args, selection,
                            caller=CallerIdentity(parent.parent_thread_id))
                    self.assertEqual(rejected["errors"][0]["code"], "review_continuation_conflict", rejected)
                    self.assertIsNone(rejected["handoff"]["continuation_id"])
                    self.assertFalse(self.scope.paths.review_continuation_store(parent.parent_thread_id,
                        args.task_id, args.target_generation).exists())
                    self.assertFalse((self.root / args.directory).exists())

                    with self.assertRaises(AnswerError) as refused:
                        arm()
                    self.assertEqual(refused.exception.failure["class"], "binding_mismatch")
                    if previously_armed:
                        result = review_answer_runtime.collect_bound(service, host, (A,))
                        self.assertEqual(result["collected"], [])
                        self.assertEqual(result["unavailable"][0]["failure"]["class"], "binding_mismatch")
                    desktop._json_call.assert_not_called()
                    self.assertEqual(continued_repo.read(), before)
                    self.assertFalse((self.root / admission.result_paths[0]).exists())
                    self.assertEqual(self.collection.read(), originals)
                    self.assertEqual(sibling.read_bytes(), sibling_bytes)
                    self.assertFalse((self.root / self.originals[0]).exists())
                    self.assertEqual(original.read(), initial if recovering else recorded)
                    self.assertEqual(active.read(), recorded)

    def test_continuation_rejects_missing_or_mismatched_recovered_progress(self):
        for conflict in ("missing recovery", "other attempt", "other parent", "other turn", "other binding",
                         "other preparation", "other generation"):
            with self.subTest(conflict=conflict), ExitStack() as scope:
                self.prepare_worker_fixture(scope.enter_context)
                original, recovery, initial = self.worker_journals(recovering=True)
                prep = self.prep
                exact = DelegationRepository.recovered_offer(initial)
                ready = replace(self.progress, offer=exact)
                digests = tuple(row["request_digest"] for row in prep.collection_bases)
                launch = self.launch.initialize(ready, prep, digests)
                for event, value in (("reserve_thread", None), ("thread_started", A),
                                     ("reserve_turn", None), ("turn_started", TURN1)):
                    launch = self.launch.advance(launch, 1, event, value)

                source, supplied_preparation = initial, prep.preparation_id
                offer = source.offer
                if conflict == "other attempt":
                    source = replace(source, offer=replace(offer, attempt_id=ident("tg_verification_runner_attempt_", 9)))
                elif conflict == "other parent":
                    source = replace(source, offer=replace(offer, parent_id=str(uuid4())))
                elif conflict == "other turn":
                    source = replace(source, parent_turn=str(uuid4()))
                elif conflict == "other binding":
                    source = replace(source, binding="sha256:" + "e" * 64)
                elif conflict == "other preparation":
                    supplied_preparation = ident("tg_review_preparation_", 9)
                elif conflict == "other generation":
                    source = replace(source, offer=replace(offer,
                        basis=replace(offer.basis, target_generation=offer.basis.target_generation + 1)))
                if conflict != "missing recovery":
                    recovery.create_recovered_review(source, supplied_preparation)
                records = self.collection.read()

                with self.assertRaises(RepositoryError) as rejected:
                    worker_review.read_launched_reviewers(self.scope.paths, prep)
                if conflict != "missing recovery":
                    self.assertEqual(rejected.exception.code, "binding_mismatch")
                self.assertEqual(self.launch.read_observation(), launch)
                self.assertEqual(self.collection.read(), records)
                self.assertEqual(original.read(), initial)

    def save_worker_supplement(self, sequence, actor, first_turn, *, prepare_native=None):
        from task_governance_tool import review_continuation as native, review_handoff_continuation
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from task_governance_tool.review_wait_runtime.request_continuation import RequestRound

        preparation = self.prep
        key = (self.progress.offer.parent_id, self.progress.offer.basis.task_id,
               self.progress.offer.basis.target_generation)
        transitions = TransitionRepository(self.scope.paths.review_continuation_store(*key))
        choices = (native.SelectedReviewer(actor, "supplement", None, "Complete the allocated review"),)
        intention = dict(continuation_id=ident("tg_review_continuation_", sequence), sequence=sequence,
                         selection_digest=native.selection_digest(choices))
        packet = f"reviews/round-{sequence}.json"
        results = (f"reviews/answer-{sequence}.json",)
        document = json.loads((self.root / preparation.packet_path).read_bytes())
        document["review_session_context"].update(version=2, preparation_id=preparation.preparation_id,
            continuation_id=intention["continuation_id"], continuation_sequence=sequence,
            selected_reviewers=[dict(session_id=actor, action="supplement", prior_receipt_id=None)])
        raw = json.dumps(document).encode()
        packet_digest = sha256(raw).hexdigest()
        (self.root / packet).write_bytes(raw)
        value = dict(preparation.collection_bases[0], continuation=intention,
                     packet_digest="sha256:" + packet_digest)
        round_ = RequestRound(preparation.preparation_id, intention["continuation_id"], sequence,
            native.basis_digest(preparation.basis), review_handoff_continuation._digest(preparation.basis),
            intention["selection_digest"], 0, None, None, None,
            packet_path=packet, result_paths=results, answer_protocol="review-answer-v1")
        with transitions.serial(create=sequence == 1) as lease:
            round_ = transitions.fence(lease, round_)
            round_ = transitions.advance(lease, round_, phase="settled")
            round_ = transitions.bind_packet(lease, round_, packet_digest)
            round_ = transitions.bind_collection_bases(lease, round_, (basis_digest(value),))
            round_ = transitions.advance(lease, round_, phase="prepared", packet_path=packet,
                                         packet_digest=packet_digest, result_paths=results)
            transitions.advance(lease, round_, phase="published")
        if prepare_native is not None:
            prepare_native(choices, intention["continuation_id"])
        service = service_for(self.root, self.scope, preparation, value)
        service.repository.initialize((value,))
        binding = dict(basis_digest=basis_digest(value), slot=1, reviewer_key=actor,
            reviewer_session_id=actor, parent_session_id=key[0],
            tracking=dict(kind="continuation", boundary="exclusive", boundary_turn_id=first_turn,
                          dispatch_id=None), binding_source=source("reviewer_tracking", 2),
            assignment=self.progress.offer.worker_review.assignment())
        service.bind(1, binding)
        service.observe(1, dict(source_identity=dict(reviewer_session_id=actor, turn_id=str(uuid4()),
            message_id="saved-answer"), answer_bytes=UNABLE, complete=True, terminal="completed",
            answer_source=source("answer_observation", 2), terminal_source=source("terminal_observation", 2)))
        return intention, service, service.readback_item(1)

    def pending_worker_request_mismatch(self, *, recovering=False):
        original, recovery, self.progress = self.worker_journals(recovering=recovering)
        active = original
        if recovering:
            recovery.create_recovered_review(self.progress, self.prep.preparation_id)
            active = recovery
            self.progress = active.read()
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: b"malformed answer"})
        exchange = peer.exchange

        def wrong_first_request(method, params):
            observed = exchange(method, params)
            if (method == "thread/turns/list" and params["threadId"] == A
                    and params["itemsView"] == "full"):
                observed["data"][0]["items"][0]["content"] = [{"type": "text", "text": "Other request"}]
            return observed

        with mock.patch.object(peer, "exchange", side_effect=wrong_first_request):
            outcomes = self.run_worker(peer)
        self.assertEqual(outcomes, ("binding_mismatch", "format_invalid"))
        pending = active.advance(self.progress, "review_results", "collection_pending,format_invalid")
        return active, pending, outcomes

    def test_legacy_worker_continuation_refuses_new_receipts_after_first_request_mismatch(self):
        self.check_legacy_worker_registration(recorded=False)

    def test_exact_legacy_worker_receipts_can_acknowledge_after_later_mismatch(self):
        self.check_legacy_worker_registration(recorded=True)

    def assert_worker_save_waits(self, settle):
        with self.assertRaises(RepositoryError) as error:
            settle()
        self.assertEqual(error.exception.code, "writer_busy")

    def legacy_worker_fixture(self, stack, *, collection_enabled=False, recovering=False):
        from tests.review_answer_fixture_support import review_fixture
        from tests.test_review_session_migration import candidate_runtime
        from task_governance_tool import review_handoff_continuation, review_preparation, schema_integrated_subject
        from task_governance_tool.review_wait_basis_repository import read_wait_basis

        stack.enter_context(mock.patch.object(_CollectionAdmission, "_observe", self.original_collection_observation))
        fixture = self.prepare_worker_fixture(stack.enter_context,
            native=stack.enter_context(review_fixture(schema_version=37, contract=None)))
        # Keep the original captured target and migrate its subjectless intent
        # exactly as the existing integrated-finalization continuation fixture.
        stack.enter_context(candidate_runtime(schema_integrated_subject.VERSION))
        with closing(storage.connect(fixture.db)) as connection:
            self.assertTrue(schema_integrated_subject.migrate(connection))
        original, pending, outcomes = self.pending_worker_request_mismatch(recovering=recovering)
        root = self.prep
        key = fixture.caller.require(), fixture.task_id, fixture.basis["target_generation"]

        def current_wait(*_, **__):
            with closing(storage.connect_initialized_readonly(fixture.target)) as connection:
                return {"ok": True, "basis": read_wait_basis(connection, project_id=fixture.target.project.project_id,
                                                          task_id=fixture.task_id)}

        branch = git(self.root, "symbolic-ref", "HEAD").stdout.decode("ascii").strip()
        journal = FinalizationRepository(self.scope.paths.review_finalization_store(*key))
        with journal.serial(initial=FinalizationRecord(current_wait()["basis"], root.packet_path, root.packet_digest,
                root.result_paths, branch)):
            pass
        for module in (review_handoff_continuation, review_preparation, review_finalization):
            stack.enter_context(mock.patch.object(module, "resolve", return_value=self.scope))
        stack.enter_context(mock.patch.object(review_finalization, "wait_basis", side_effect=current_wait))
        stack.enter_context(mock.patch.object(setup_feature_config, "answer_collection_allowed", return_value=collection_enabled))

        def settle():
            return original.advance(pending, "review_settled", Progress.encode_results(outcomes))

        args = SimpleNamespace(task_id=fixture.task_id, target_generation=key[-1], directory="reviews/legacy")
        return SimpleNamespace(fixture=fixture, journal=journal, key=key, original=original, pending=pending,
            settle=settle, args=args)

    @staticmethod
    def supplement_selection(*actors):
        return json.dumps(dict(version=1, reviewers=[dict(session_id=actor, action="supplement",
            prior_receipt_id=None, reason="Complete the original assignment") for actor in actors])).encode()

    def test_legacy_continue_rechecks_after_protocol_selection_before_issuing_requests(self):
        from task_governance_tool import prior_notice_admission, review_answer_continuation_preparation
        from task_governance_tool import review_handoff_continuation as continuation

        with ExitStack() as stack:
            case = self.legacy_worker_fixture(stack)
            choose = review_answer_continuation_preparation.choose_protocol
            transition = self.scope.paths.review_continuation_store(*case.key)
            request = self.scope.paths.review_wait_request_store(*case.key[:2])
            dispatch = self.scope.paths.review_wait_dispatch_store(case.key[0])
            finalization = case.journal.read_rounds()

            def assert_no_issuance():
                for path in transition, request, dispatch:
                    for suffix in "", ".lock", "-journal", "-wal", "-shm":
                        self.assertFalse(path.with_name(path.name + suffix).exists())
                state = continuation.core.read_state(case.fixture.target, case.fixture.task_id, case.fixture.caller)
                self.assertEqual(state.records, ())
                self.assertEqual(case.journal.read_rounds(), finalization)
                self.assertEqual(prior_notice_admission._settled_continuations(
                    self.root, self.scope, transition, self.prep, finalization, state.records, ((), ())), ())
                self.assertFalse((self.root / case.args.directory).exists())

            def settle_during_selection(*args, **kwargs):
                assert_no_issuance()
                self.assertEqual(case.settle().settled_results[0], "binding_mismatch")
                return choose(*args, **kwargs)

            def issue(*actors):
                return continuation.continue_reviews(self.root, case.args, self.supplement_selection(*actors),
                                                     caller=case.fixture.caller)

            assert_no_issuance()
            with mock.patch.object(review_answer_continuation_preparation, "choose_protocol",
                                   side_effect=settle_during_selection):
                rejected = issue(A, B)
            for refusal in rejected, issue(A, B):
                self.assertEqual(refusal["errors"][0]["code"], "review_continuation_conflict", refusal)
                self.assertIsNone(refusal["handoff"]["continuation_id"])
                self.assertFalse(refusal["handoff"].get("review_requests"))
                assert_no_issuance()
            healthy = issue(B)
            self.assertTrue(healthy["ok"], healthy)
            self.assertEqual([row["session_id"] for row in healthy["handoff"]["review_requests"]], [B])

    def test_first_continuation_does_not_borrow_a_request_created_after_selection(self):
        from task_governance_tool import review_answer_continuation_preparation as protocols
        from task_governance_tool import review_handoff_continuation as continuation
        from task_governance_tool.review_wait_runtime.request_repository import RequestRecord, RequestRepository

        with ExitStack() as stack:
            case = self.legacy_worker_fixture(stack)
            request = RequestRepository(self.scope.paths.review_wait_request_store(*case.key[:2]))
            transition_path = self.scope.paths.review_continuation_store(*case.key)
            record = RequestRecord(continuation._digest(self.prep.basis), str(uuid4()),
                                   ((B, str(uuid4())),))
            choose = protocols.choose_protocol

            def create_request(*args, **kwargs):
                self.assertFalse(request.path.exists())
                with request.serial(create=True) as lease:
                    request.append(lease, record)
                return choose(*args, **kwargs)

            with mock.patch.object(protocols, "choose_protocol", side_effect=create_request):
                refusal = continuation.continue_reviews(self.root, case.args, self.supplement_selection(B),
                                                         caller=case.fixture.caller)
            self.assertEqual(refusal["errors"][0]["code"], "state_unreadable", refusal)
            self.assertIsNone(refusal["handoff"]["continuation_id"])
            self.assertEqual(request.read_admission(), (1, record, ()))
            self.assertFalse(transition_path.exists())
            self.assertFalse((self.root / case.args.directory).exists())
            self.assertEqual(continuation.core.read_state(case.fixture.target, case.fixture.task_id,
                                                         case.fixture.caller).records, ())
            self.assertEqual(len(case.journal.read_rounds()), 1)

    def test_ready_worker_continuation_replays_after_late_mismatch_without_publication(self):
        from task_governance_tool import review_handoff_continuation as continuation
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository

        for collected in (False, True):
            with self.subTest(collected=collected), ExitStack() as stack:
                case = self.legacy_worker_fixture(stack, collection_enabled=collected)
                selection = self.supplement_selection(A, B)

                def issue():
                    return continuation.continue_reviews(self.root, case.args, selection, caller=case.fixture.caller)

                original_serial = RequestRepository.serial

                def contend_with_initialization(repository, **options):
                    self.assertEqual(options, dict(create=True, new_only=True))
                    self.assertFalse(repository.path.exists())
                    self.assert_worker_save_waits(case.settle)
                    return original_serial(repository, **options)

                with mock.patch.object(RequestRepository, "serial", autospec=True,
                                       side_effect=contend_with_initialization) as serial:
                    first = issue()
                self.assertEqual(serial.call_count, 1)
                self.assertTrue(first["ok"], first)
                self.assertEqual(len(first["handoff"]["review_requests"]), 2)
                transition = TransitionRepository(self.scope.paths.review_continuation_store(*case.key))
                request = RequestRepository(self.scope.paths.review_wait_request_store(*case.key[:2]))
                packet = self.root / first["handoff"]["packet_path"]

                def material():
                    return (transition.read(), request.read_admission(), case.journal.read_rounds(),
                            self.collection.read(), packet.read_bytes(),
                            continuation.core.read_state(case.fixture.target, case.fixture.task_id, case.fixture.caller))

                preserved = material()
                settled = case.settle()
                with (mock.patch.object(worker_review, "worker_continuation_effect") as qualify,
                      mock.patch.object(continuation, "_complete_preparation") as prepare,
                      mock.patch.object(continuation, "_settle_cleanup") as cleanup):
                    replay = issue()
                qualify.assert_not_called()
                prepare.assert_not_called()
                cleanup.assert_not_called()
                self.assertTrue(replay["ok"], replay)
                self.assertTrue(replay["handoff"]["replayed"])
                self.assertEqual(replay["handoff"]["continuation_id"], first["handoff"]["continuation_id"])
                self.assertEqual(replay["handoff"]["review_requests"], [])
                self.assertEqual(replay["handoff"].get("answer_collection_arm"), first["handoff"].get("answer_collection_arm"))
                self.assertEqual(material(), preserved)
                self.assertEqual(case.original.read(), settled)
                packet.write_bytes(preserved[4] + b"\n")
                conflict = issue()
                self.assertFalse(conflict["ok"], conflict)
                self.assertEqual(conflict["errors"][0]["code"], "handoff_file_changed")

    def test_first_worker_continuation_refusal_keeps_history_without_a_transition_journal(self):
        from task_governance_tool import prior_notice_admission, review_handoff_continuation as continuation

        for recovering in (False, True):
            with self.subTest(recovering=recovering), ExitStack() as stack:
                case = self.legacy_worker_fixture(stack, recovering=recovering)
                transition_path = self.scope.paths.review_continuation_store(*case.key)
                request_path = self.scope.paths.review_wait_request_store(*case.key[:2])
                settled_rounds = case.journal.read_rounds()

                def issued_rounds():
                    state = continuation.core.read_state(case.fixture.target, case.fixture.task_id, case.fixture.caller)
                    return prior_notice_admission._settled_continuations(self.root, self.scope, transition_path,
                        self.prep, case.journal.read_rounds(), state.records, ((), ()))

                def issue(actor):
                    return continuation.continue_reviews(self.root, case.args, self.supplement_selection(actor),
                                                         caller=case.fixture.caller)

                self.assertEqual(issued_rounds(), ())
                refused = issue(str(uuid4()))
                self.assertFalse(refused["ok"], refused)
                self.assertEqual(refused["errors"][0]["code"], "review_continuation_unavailable")
                self.assertFalse(transition_path.exists())
                self.assertFalse(request_path.exists())
                self.assertEqual(issued_rounds(), ())
                settled = case.settle()
                refused = issue(A)
                self.assertFalse(refused["ok"], refused)
                self.assertEqual(refused["errors"][0]["code"], "review_continuation_conflict")
                self.assertFalse(transition_path.exists())
                self.assertFalse(request_path.exists())
                self.assertEqual(issued_rounds(), ())
                self.assertEqual(case.journal.read_rounds(), settled_rounds)
                self.assertEqual(case.original.read(), settled)

                allowed = issue(B)
                self.assertTrue(allowed["ok"], allowed)
                self.assertEqual([row["session_id"] for row in allowed["handoff"]["review_requests"]], [B])

    def test_incomplete_worker_continuation_needs_current_dedication_after_packet_intent(self):
        from task_governance_tool import review_handoff_continuation as continuation
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository

        with ExitStack() as stack:
            case = self.legacy_worker_fixture(stack)
            selection = self.supplement_selection(A)

            def issue():
                return continuation.continue_reviews(self.root, case.args, selection, caller=case.fixture.caller)

            with mock.patch.object(RequestRepository, "install_round", side_effect=OSError("interrupted local save")):
                partial = issue()
            self.assertFalse(partial["ok"], partial)
            transition = TransitionRepository(self.scope.paths.review_continuation_store(*case.key))
            request = RequestRepository(self.scope.paths.review_wait_request_store(*case.key[:2]))
            before = transition.read()
            self.assertEqual(before[-1].phase, "prepared")
            self.assertIsNotNone(before[-1].packet_digest)
            packet = self.root / before[-1].packet_path
            packet_bytes = packet.read_bytes()
            finalization = case.journal.read_rounds()
            self.assertEqual(request.read_rounds(), ())
            settled = case.settle()
            retry = issue()
            self.assertFalse(retry["ok"], retry)
            self.assertEqual(retry["errors"][0]["code"], "review_continuation_conflict")
            self.assertFalse(retry["handoff"].get("review_requests"))
            self.assertEqual(request.read_rounds(), ())
            self.assertEqual(transition.read(), before)
            self.assertEqual(packet.read_bytes(), packet_bytes)
            self.assertEqual(case.journal.read_rounds(), finalization)
            self.assertEqual(case.original.read(), settled)

    def worker_collected_followup(self, stack):
        from task_governance_tool import review_answer_runtime as runtime, review_handoff_continuation as continuation
        from task_governance_tool.review_wait_runtime.review_wait_controller import WaitBinding

        case = self.legacy_worker_fixture(stack, collection_enabled=True)
        stack.enter_context(mock.patch("task_governance_tool.review_handoff_scope.resolve", return_value=self.scope))
        first = continuation.continue_reviews(self.root, case.args, self.supplement_selection(A), caller=case.fixture.caller)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["handoff"]["answer_collection_arm"]["arguments"]["reviewer_ids"], [A])
        wait_basis = case.journal.read().basis
        binding = WaitBinding(wait_id="continuation",
            **{name: wait_basis[name] for name in WaitBinding.__dataclass_fields__ if name != "wait_id"})
        group, = runtime.sources_for_reviewers(self.root, None, binding, (A,))
        original = self.collection.read()
        stack.callback(lambda: self.assertEqual(self.collection.read(), original))

        def baseline(_, params):
            with case.original.writer():
                self.assertEqual(case.original.read(), case.pending)
            self.assertEqual(params["threadId"], A)
            return dict(schemaVersion=1, thread=dict(id=A, kind="codex", hostId="local"),
                page=dict(order="newest_first", limit=2, hasMore=False, nextCursor=None),
                turns=[dict(id=TURN1, status="completed", error=None, items=[], startedAt=1,
                    completedAt=2, durationMs=1)])

        desktop = mock.Mock()
        desktop._json_call.side_effect = baseline
        host = runtime.PublicAnswerHost(desktop, binding.parent_thread_id)

        def arm():
            return runtime.arm_sources(group, host, repo=self.root, skill=None, binding=binding)

        observation = dict(source_identity=dict(reviewer_session_id=A, turn_id=str(uuid4()), message_id="followup"),
            answer_bytes=UNABLE, complete=True, terminal="completed", answer_source=source("answer_observation", 2),
            terminal_source=source("terminal_observation", 2))
        return case, group.service, arm, observation

    def collected_finalizer_batch(self, stack, *, recovering=False):
        from task_governance_tool import review_answer_runtime as runtime, review_handoff_continuation as continuation
        from task_governance_tool.review_wait_runtime.review_wait_controller import WaitBinding

        case = self.legacy_worker_fixture(stack, collection_enabled=True, recovering=recovering)
        for module in ("review_handoff_scope", "review_answer_handoff"):
            stack.enter_context(mock.patch(f"task_governance_tool.{module}.resolve", return_value=self.scope))

        def issue(*actors, args=case.args):
            return continuation.continue_reviews(self.root, args, self.supplement_selection(*actors), caller=case.fixture.caller)

        first = issue(A, B)
        self.assertTrue(first["ok"], first)
        self.assertEqual(first["handoff"]["answer_collection_arm"]["arguments"]["reviewer_ids"], [A, B])
        wait_basis = case.journal.read().basis
        binding = WaitBinding(wait_id="continuation", **{
            name: wait_basis[name] for name in WaitBinding.__dataclass_fields__ if name != "wait_id"})
        group, = runtime.sources_for_reviewers(self.root, None, binding, (A, B))
        desktop = mock.Mock()

        def baseline(_method, params):
            actor = params["threadId"]
            with case.original.writer():
                self.assertEqual(case.original.read(), case.pending)
            return dict(schemaVersion=1, thread=dict(id=actor, kind="codex", hostId="local"),
                page=dict(order="newest_first", limit=2, hasMore=False, nextCursor=None),
                turns=[dict(id={A: TURN1, B: TURN2}[actor], status="completed", error=None,
                            items=[], startedAt=1, completedAt=2, durationMs=1)])

        desktop._json_call.side_effect = baseline
        host = runtime.PublicAnswerHost(desktop, binding.parent_thread_id)
        self.assertEqual(len(runtime.arm_sources(group, host, repo=self.root, skill=None, binding=binding)), 2)
        turns = {A: str(uuid4()), B: str(uuid4())}
        for slot, actor in enumerate((A, B), 1):
            group.service.observe(slot, dict(
                source_identity=dict(reviewer_session_id=actor, turn_id=turns[actor], message_id="supplement"),
                answer_bytes=UNABLE, complete=True, terminal="completed",
                answer_source=source("answer_observation", 2), terminal_source=source("terminal_observation", 2)))

        def guard(retain):
            for actor, turn in turns.items():
                retain((actor, turn, "completed"))

        fixture = case.fixture
        finalizer = review_finalization.Finalizer(self.root, fixture.task_id, fixture.caller, generation=case.key[-1])
        submission, _, _ = finalizer._continuation_submission(case.journal.read())
        self.assertEqual(finalizer.core.collection_registration(fixture.task_id, submission)["status"], "absent")
        return SimpleNamespace(case=case, finalizer=finalizer, service=group.service, submission=submission,
                               issue=issue, guard=guard, continuation_id=first["handoff"]["continuation_id"])

    def test_collected_finalizer_refusal_keeps_undispatched_round_ready_for_replay(self):
        from task_governance_tool import review_answer_handoff
        from task_governance_tool.review_continuation_handoff_repository import read_state

        with ExitStack() as stack:
            batch = self.collected_finalizer_batch(stack, recovering=True)
            case, finalizer = batch.case, batch.finalizer
            fixture = case.fixture
            self.assertEqual(case.settle().settled_results[0], "binding_mismatch")
            before = read_state(fixture.target, fixture.task_id, fixture.caller)
            self.assertEqual(before.heads, ())
            collection = batch.service.repository.read()
            initial = self.collection.read()
            originals = tuple((self.root / path).read_bytes() for path in batch.service.original_paths)

            def require_replay():
                replay = batch.issue(A, B)
                self.assertTrue(replay["ok"], replay)
                self.assertTrue(replay["handoff"]["replayed"])
                self.assertEqual(replay["handoff"]["continuation_id"], batch.continuation_id)
                self.assertEqual(replay["handoff"]["review_requests"], [])

            require_replay()
            authorize = mock.Mock()
            with (mock.patch.object(review_answer_registration, "connect_initialized") as native_writer,
                  mock.patch.object(CollectionService, "mark_registration_locked") as source_writer):
                refused = finalizer.execute(resume_registered=True, guard=batch.guard,
                    authorize_unstarted_registration=authorize)
            authorize.assert_called_once()
            native_writer.assert_not_called()
            source_writer.assert_not_called()
            self.assertEqual(refused["blocking_code"], "binding_mismatch")
            record = case.journal.read()
            self.assertEqual(record.registration, "not_started")
            self.assertEqual(record.originals, ())
            self.assertEqual(finalizer.execute(check=True)["stages"]["registration"], "not_started")
            self.assertEqual(finalizer.core.collection_registration(fixture.task_id, batch.submission)["status"], "absent")
            with review_answer_handoff.registration_admission(self.root, batch.submission, fixture.caller) as admitted:
                self.assertTrue(admitted.prove_not_dispatched())
            self.assertEqual(read_state(fixture.target, fixture.task_id, fixture.caller), before)
            self.assertEqual(batch.service.repository.read(), collection)
            self.assertEqual(self.collection.read(), initial)
            self.assertEqual(tuple((self.root / path).read_bytes() for path in batch.service.original_paths), originals)
            require_replay()

            # B already has a saved original. Its normal original-registration
            # requirement must still be visible after A's known refusal.
            sibling_args = SimpleNamespace(**{**vars(case.args), "directory": "reviews/healthy-sibling"})
            sibling = batch.issue(B, args=sibling_args)
            self.assertEqual(sibling["errors"][0]["code"], "review_continuation_original_registration_required")
            self.assertFalse((self.root / sibling_args.directory).exists())

    def test_collected_finalizer_reserves_with_qualification_held_and_recovers_lost_ack(self):
        with ExitStack() as stack:
            batch = self.collected_finalizer_batch(stack)
            case, finalizer = batch.case, batch.finalizer
            mark = CollectionService.mark_registration_locked
            register = finalizer.core.register
            saved = []

            def mark_after_reservation(service, *args, **kwargs):
                self.assert_worker_save_waits(case.settle)
                self.assertEqual(case.journal.read().registration, "dispatching")
                self.assertTrue(all(row["registration"]["state"] == "not_started" for row in service.repository.read()))
                return mark(service, *args, **kwargs)

            def lose_response(*args, **kwargs):
                saved.append(register(*args, **kwargs))
                raise OSError("lost response after native registration")

            with (mock.patch.object(CollectionService, "mark_registration_locked", autospec=True,
                                    side_effect=mark_after_reservation) as source_writer,
                  mock.patch.object(finalizer.core, "register", side_effect=lose_response)):
                finalizer.execute(resume_registered=True, guard=batch.guard,
                                  authorize_unstarted_registration=lambda *_: None)
            source_writer.assert_called_once()
            result, = saved
            ids = tuple(row["receipt"]["review_receipt_id"] for row in result["receipts"])
            self.assertEqual(len(set(ids)), 2)
            self.assertEqual(case.journal.read().registration, "dispatching")
            self.assertEqual(finalizer.execute(check=True)["registration_observation"]["classification"], "recorded")
            self.assertEqual(case.settle().settled_results[0], "binding_mismatch")
            with (mock.patch.object(finalizer.core, "register") as writer,
                  mock.patch.object(worker_review, "worker_continuation_effect") as worker):
                finalizer.execute(resume_registered=True, guard=batch.guard)
            writer.assert_not_called()
            worker.assert_not_called()
            self.assertEqual((case.journal.read().registration, case.journal.read().receipt_ids), ("succeeded", ids))

    def test_collected_finalizer_acknowledges_direct_cli_registration_without_reserving_new_effects(self):
        from task_governance_tool import cli

        with ExitStack() as stack:
            batch = self.collected_finalizer_batch(stack)
            case, finalizer = batch.case, batch.finalizer
            context = finalizer.core.context("review.result.add", task_id=case.fixture.task_id, user_approved_reviewers=[])
            recorded = cli.handle_review_command(context, submission=batch.submission)
            self.assertTrue(recorded.ok, recorded.errors)
            ids = tuple(row["receipt"]["review_receipt_id"] for row in recorded.data["receipts"])
            self.assertEqual(len(set(ids)), 2)
            self.assertEqual(case.journal.read().registration, "not_started")
            self.assertEqual(case.settle().settled_results[0], "binding_mismatch")
            before = batch.service.repository.read()
            authorize_new = mock.Mock(side_effect=AssertionError("existing registration needs no new reviewer activity"))
            with (mock.patch.object(finalizer.core, "register") as writer,
                  mock.patch.object(worker_review, "worker_continuation_effect") as worker):
                finalizer.execute(resume_registered=True, guard=batch.guard,
                                  authorize_unstarted_registration=authorize_new)
            writer.assert_not_called()
            worker.assert_not_called()
            authorize_new.assert_not_called()
            self.assertEqual((case.journal.read().registration, case.journal.read().receipt_ids), ("succeeded", ids))
            self.assertEqual(batch.service.repository.read(), before)

    def test_worker_arm_and_collection_serialize_the_original_attempt_through_local_effects(self):
        for phase in ("arm", "publication"):
            for settlement_first in (True, False):
                with self.subTest(phase=phase, settlement_first=settlement_first), ExitStack() as stack:
                    case, service, arm, observation = self.worker_collected_followup(stack)
                    destination = self.root / service.original_paths[0]
                    if phase == "publication":
                        self.assertEqual(arm()[0]["binding"]["tracking"]["boundary_turn_id"], TURN1)

                    def host_observation(**_):
                        with case.original.writer():
                            self.assertEqual(case.original.read(), case.pending)
                        return observation

                    observer = mock.Mock()
                    observer.observe_latest_answer.side_effect = host_observation
                    action = arm if phase == "arm" else lambda: service.recover(1, observer)
                    before = service.repository.read()
                    if settlement_first:
                        acquire = service.hold_worker_effect

                        def settle_before_qualification(reviewers):
                            self.assertEqual(case.settle().settled_results[0], "binding_mismatch")
                            return acquire(reviewers)

                        with (mock.patch.object(service, "hold_worker_effect", side_effect=settle_before_qualification),
                              self.assertRaises(AnswerError) as refused):
                            action()
                        self.assertEqual(refused.exception.failure["class"], "binding_mismatch")
                        self.assertEqual(service.repository.read(), before)
                        self.assertFalse(destination.exists())
                        continue

                    publisher = service.repository if phase == "arm" else files
                    method = "update" if phase == "arm" else "write_exclusive"
                    write_local = getattr(publisher, method)

                    def save_before_settlement(*args, **kwargs):
                        self.assert_worker_save_waits(case.settle)
                        return write_local(*args, **kwargs)

                    with mock.patch.object(publisher, method, side_effect=save_before_settlement) as expected:
                        result = action()
                    expected.assert_called_once()
                    self.assertEqual(case.original.read(), case.pending)
                    self.assertEqual(case.settle().settled_results[0], "binding_mismatch")
                    if phase == "arm":
                        self.assertEqual(result[0]["binding"]["tracking"]["boundary_turn_id"], TURN1)
                        self.assertFalse(destination.exists())
                    else:
                        self.assertEqual(result[0], UNABLE)
                        self.assertEqual(destination.read_bytes(), UNABLE)
                        self.assertEqual(service.repository.read()[0]["attempts"][0]["publication"]["state"], "saved")

    def test_worker_publication_adoption_serializes_the_same_saved_original(self):
        for settlement_first in (True, False):
            with self.subTest(settlement_first=settlement_first), ExitStack() as stack:
                case, service, arm, observation = self.worker_collected_followup(stack)
                arm()
                destination = self.root / service.original_paths[0]
                create = files.write_exclusive

                def lose_save_ack(path, raw):
                    create(path, raw)
                    raise OSError("lost original publication acknowledgement")

                with mock.patch.object(files, "write_exclusive", side_effect=lose_save_ack), self.assertRaises(AnswerError) as unknown:
                    service.observe(1, observation)
                self.assertEqual(unknown.exception.failure["class"], "save_unknown")
                before = service.repository.read()
                self.assertEqual(before[0]["attempts"][0]["publication"]["state"], "unknown")
                self.assertEqual(destination.read_bytes(), UNABLE)
                if settlement_first:
                    acquire = service.hold_worker_effect

                    def settle_before_qualification(reviewers):
                        case.settle()
                        return acquire(reviewers)

                    with (mock.patch.object(service, "hold_worker_effect", side_effect=settle_before_qualification),
                          self.assertRaises(AnswerError) as refused):
                        service.reconcile_publication(1)
                    self.assertEqual(refused.exception.failure["class"], "binding_mismatch")
                    self.assertEqual(service.repository.read(), before)
                else:
                    update = service.repository.update

                    def save_before_settlement(*args):
                        self.assert_worker_save_waits(case.settle)
                        return update(*args)

                    with mock.patch.object(service.repository, "update", side_effect=save_before_settlement) as writer:
                        saved = service.reconcile_publication(1)
                    writer.assert_called_once()
                    self.assertEqual(saved["attempts"][0]["publication"]["state"], "saved")
                    self.assertEqual(case.settle().settled_results[0], "binding_mismatch")
                self.assertEqual(destination.read_bytes(), UNABLE)

    def check_legacy_worker_registration(self, *, recorded):
        from tests.test_review_results import encode, receipt
        from task_governance_tool import cli, review_handoff, review_handoff_continuation
        from task_governance_tool.review_continuation_handoff_repository import read_state
        from task_governance_tool.review_finalization_repository import registered_originals
        from task_governance_tool.review_session_transport import decode_submission
        from task_governance_tool.reviews import ReviewEvidenceError
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository

        with ExitStack() as stack:
            case = self.legacy_worker_fixture(stack)
            fixture, journal, key = case.fixture, case.journal, case.key
            root = self.prep
            fence = TransitionRepository.fence

            def fence_after_competing_save(repository, lease, record):
                self.assert_worker_save_waits(case.settle)
                return fence(repository, lease, record)

            with mock.patch.object(TransitionRepository, "fence", autospec=True,
                                   side_effect=fence_after_competing_save):
                continued = review_handoff_continuation.continue_reviews(self.root, case.args,
                    self.supplement_selection(A, B), caller=fixture.caller)
            self.assertTrue(continued["ok"], continued)
            handoff = continued["handoff"]
            packet_path = handoff["packet_path"]
            self.assertNotIn("answer_collection_arm", handoff)
            transition = TransitionRepository(self.scope.paths.review_continuation_store(*key)).read()[-1]
            self.assertEqual(transition.answer_protocol, "legacy")
            self.assertEqual([row["session_id"] for row in handoff["review_requests"]], [A, B])
            paths = tuple(row["result_path"] for row in handoff["review_requests"])

            if not recorded:
                settled = case.settle()
            packet = json.loads((self.root / packet_path).read_bytes())
            initial = self.collection.read()
            saved = []
            for actor, result_path, label in zip((A, B), paths, ("legacy-a", "legacy-b"), strict=True):
                payload = dict(packet["result_template"], receipts=[receipt(label)])
                with mock.patch("task_governance_tool.session_identity.capture_caller_identity",
                                return_value=CallerIdentity(actor)), mock.patch("task_governance_tool.usage_lifecycle.register_reviewer"):
                    self.assertEqual(review_handoff.save(self.root, packet_path, result_path, encode(payload))["status"], "saved")
                saved.extend(((self.root / result_path).read_bytes(),
                              (self.root / (result_path + ".session.json")).read_bytes()))
            task_id, framed = review_handoff_continuation.assemble_submission(self.root, packet_path, paths,
                                                                             caller=fixture.caller)
            submission = decode_submission(framed)
            core = review_finalization.Core(self.root, fixture.target, fixture.caller)
            context = core.context("review.result.add", task_id=task_id, user_approved_reviewers=[])

            def register(candidate=submission):
                return cli.handle_review_command(context, submission=candidate)

            before = read_state(fixture.target, task_id, fixture.caller)
            self.assertEqual(before.heads, ())
            finalizer = review_finalization.Finalizer(self.root, task_id, fixture.caller, generation=key[-1])
            if recorded:
                left, right = submission.bindings
                wrong_root = replace(submission.continuation, preparation_id=ident("tg_review_preparation_", 2))
                wrong_actor = replace(left, binding=replace(left.binding, session_id=str(uuid4())))
                wrong_generation = replace(left, target=replace(left.target, target_generation=key[-1] + 1))
                for altered, code in (
                    (replace(submission, continuation=wrong_root), "review_continuation_conflict"),
                    (replace(submission, bindings=(wrong_actor, right)), "binding_mismatch"),
                    (replace(submission, bindings=(wrong_generation, right)), "review_target_mismatch"),
                ):
                    invalid = register(altered)
                    self.assertFalse(invalid.ok, code)
                    self.assertEqual(invalid.errors[0]["code"], code)
                with (mock.patch.object(PreparationRepository, "read_current", return_value=None),
                      mock.patch.object(cli, "connect_initialized") as writer):
                    self.assertEqual(register().errors[0]["code"], "binding_mismatch")
                    writer.assert_not_called()
                self.assertEqual(read_state(fixture.target, task_id, fixture.caller), before)
                connect = cli.connect_initialized
                actual_register = finalizer.core.register
                native_responses = []

                def open_after_competing_save(*args, **kwargs):
                    self.assert_worker_save_waits(case.settle)
                    self.assertEqual(journal.read().registration, "dispatching")
                    return connect(*args, **kwargs)

                def lose_response(*args, **kwargs):
                    native_responses.append(actual_register(*args, **kwargs))
                    raise OSError("response lost after the native commit")

                with (mock.patch.object(cli, "connect_initialized", side_effect=open_after_competing_save),
                      mock.patch.object(finalizer.core, "register", side_effect=lose_response) as submit):
                    finalizer.execute()
                    submit.assert_called_once()
                first, = native_responses
                dispatched = journal.read()
                self.assertEqual(dispatched.registration, "dispatching")
                recorded_ids = tuple(row["receipt"]["review_receipt_id"] for row in first["receipts"])
                self.assertEqual(len(set(recorded_ids)), 2)
                settled = case.settle()
                with mock.patch.object(worker_review, "worker_continuation_effect",
                                       side_effect=AssertionError("exact confirmation has no new worker authority")):
                    finalizer.execute(resume_registered=True)
                self.assertEqual((journal.read().registration, journal.read().receipt_ids), ("succeeded", recorded_ids))
                with (mock.patch.object(worker_review, "worker_continuation_effect",
                                        side_effect=AssertionError("exact confirmation has no new worker authority")),
                      mock.patch.object(review_handoff_continuation, "resolve",
                                        side_effect=AssertionError("native confirmation needs no operational locator"))):
                    retry = register()
                    self.assertEqual(registered_originals(fixture.target, dispatched, recorded_ids), recorded_ids)
                self.assertTrue(retry.ok, retry.errors)
                self.assertEqual(tuple(row["receipt"]["review_receipt_id"] for row in retry.data["receipts"]), recorded_ids)
                original_path = self.root / paths[0]
                saved_path = original_path.with_suffix(".saved")
                original_path.rename(saved_path)
                try:
                    with self.assertRaises(files.HandoffError) as missing_original:
                        review_handoff_continuation.assemble_submission(self.root, packet_path, paths, caller=fixture.caller)
                    self.assertEqual(missing_original.exception.code, "handoff_file_changed")
                    original_path.write_bytes(saved[0] + b" ")
                    with self.assertRaises(ReviewEvidenceError) as changed_file:
                        review_handoff_continuation.assemble_submission(self.root, packet_path, paths, caller=fixture.caller)
                    self.assertEqual(changed_file.exception.code, "invalid_review_evidence")
                finally:
                    saved_path.replace(original_path)
                changed = replace(submission.bindings[0], binding=replace(submission.bindings[0].binding,
                                  original_result_digest="2" * 64))
                rejected = register(replace(submission, bindings=(changed, submission.bindings[1])))
                self.assertEqual(rejected.errors[0]["code"], "review_continuation_conflict")
                after = read_state(fixture.target, task_id, fixture.caller)
                self.assertEqual({row.receipt_id for row in after.heads}, set(recorded_ids))
            else:
                with mock.patch.object(cli, "connect_initialized") as writer:
                    blocked = finalizer.execute()
                    self.assertEqual(blocked["blocking_code"], "binding_mismatch", blocked)
                    writer.assert_not_called()
                self.assertEqual(journal.read().registration, "not_started")
                self.assertEqual(journal.read().originals, ())
                self.assertEqual(read_state(fixture.target, task_id, fixture.caller), before)

                followups = ((A, str(uuid4()), "completed"), (B, str(uuid4()), "completed"))

                def completed_supplements(observe):
                    for observation in followups:
                        observe(observation)

                permitted = mock.Mock()
                resumed = finalizer.execute(resume_registered=True, guard=completed_supplements,
                    authorize_unstarted_registration=permitted)
                permitted.assert_called_once()
                self.assertEqual(resumed["blocking_code"], "binding_mismatch", resumed)
                self.assertEqual(journal.read().registration, "not_started")
                sibling = review_handoff_continuation.continue_reviews(self.root,
                    SimpleNamespace(**{**vars(case.args), "directory": "reviews/healthy-sibling"}),
                    self.supplement_selection(B), caller=fixture.caller)
                self.assertEqual(sibling["errors"][0]["code"], "review_continuation_original_registration_required", sibling)
                rejected = register()
                self.assertFalse(rejected.ok, "a mismatched first assignment must create no native Receipt")
                self.assertEqual(rejected.errors[0]["code"], "binding_mismatch")
                self.assertEqual(read_state(fixture.target, task_id, fixture.caller), before)
                with journal.serial() as lease:
                    unknown = journal.advance(lease, registration="dispatching",
                        originals=tuple((row.binding.session_id, row.binding.original_result_digest)
                            for row in submission.bindings),
                        original_locations=tuple((packet_path, path) for path in paths))
                with mock.patch.object(finalizer.core, "register") as writer:
                    for resume in (False, True):
                        withheld = finalizer.execute(resume_registered=resume)
                        self.assertEqual(withheld["blocking_code"], "reconciliation_required", withheld)
                    writer.assert_not_called()
                self.assertEqual(journal.read(), unknown)
                self.assertEqual(read_state(fixture.target, task_id, fixture.caller), before)
            self.assertEqual(self.collection.read(), initial)
            self.assertTrue(all(not (self.root / path).exists() for path in root.result_paths))
            self.assertEqual([(self.root / path).read_bytes() for result in paths
                for path in (result, result + ".session.json")], saved)
            self.assertEqual(case.original.read(), settled)

    def test_new_receipts_recheck_dedication_of_captured_worker_answers(self):
        from task_governance_tool import review_answer_handoff as handoff
        from task_governance_tool.review_answer_continuation_preparation import retained_admission
        from task_governance_tool.review_answer_finalization import registered_ids
        from task_governance_tool.review_answer_transport import SettledRegistrationRecovery
        from task_governance_tool.review_finalization_basis import FinalizationBasis

        for recovering_registration in (False, True):
            with self.subTest(recovering_registration=recovering_registration), ExitStack() as stack:
                # Reach worker dedication with a positively matched Git basis.
                self.prepare_worker_fixture(stack.enter_context, staged=True)
                original, pending, outcomes = self.pending_worker_request_mismatch()
                preparation = self.prep
                scope = SimpleNamespace(repo=self.root, root=preparation, **vars(self.scope))
                _, old, retained = self.save_worker_supplement(1, A, TURN1)
                current, selected, item = self.save_worker_supplement(2, B, TURN2)
                with retained_admission(scope, current["continuation_id"], ((2, retained.metadata),)) as captured:
                    self.assertEqual(captured[0][1], retained.metadata)
                submission = decode_collected_submission(frame_collected_submission(preparation.preparation_id,
                    (item, replace(retained, slot=2)), continuation=current, retained_originals=(captured[0][0],)))
                caller = CallerIdentity(self.progress.offer.parent_id)
                context = SimpleNamespace(repo=self.root, caller=caller,
                    args=SimpleNamespace(task_id=submission.task_id, user_approved_reviewers=()))
                stack.enter_context(mock.patch.object(handoff, "root_for", return_value=(self.scope, preparation)))
                # Native capture equality has dedicated real-core tests. Supply its
                # output here while exercising actual launch, capture and source stores.
                stack.enter_context(mock.patch.object(handoff, "connect_initialized_readonly", return_value=mock.Mock()))
                stack.enter_context(mock.patch("task_governance_tool.review_answer_repository.read_native_collected_captures",
                                               return_value=captured))
                recovery = finalization_basis = None
                with handoff.registration_admission(self.root, submission, caller) as admitted:
                    admitted.require_new_worker_sources()
                    if recovering_registration:
                        with admitted.dispatch():
                            pass
                        recovery = SettledRegistrationRecovery(submission.preparation_id, submission.submission_digest)
                        finalization_basis = FinalizationBasis(**{name: caller.require() if name == "parent_thread_id"
                            else preparation.basis[name] for name in FinalizationBasis.__dataclass_fields__})
                settled = original.advance(pending, "review_settled", Progress.encode_results(outcomes))
                sources = old.repository.read(), selected.repository.read()
                saved = tuple((self.root / s.original_paths[0]).read_bytes() for s in (old, selected))
                self.assertFalse((self.root / self.originals[0]).exists())
                core = SimpleNamespace(repo=self.root, caller=caller, register=mock.Mock(),
                    collection_registration=lambda *_: dict(status="absent", reason=None,
                        preparation_id=submission.preparation_id, submission_digest=submission.submission_digest,
                        current_basis=None, entries=[]))
                authorize_resume = mock.Mock()
                with self.assertRaises(ReviewResultInputError) as refused:
                    registered_ids(core, submission.task_id, submission, basis=finalization_basis, dispatched=True,
                        before_resume_write=authorize_resume)
                self.assertEqual(refused.exception.code, "binding_mismatch")
                authorize_resume.assert_not_called()
                core.register.assert_not_called()
                with mock.patch.object(review_answer_registration, "connect_initialized") as writer:
                    with self.assertRaises(ReviewResultInputError) as refused:
                        review_answer_registration.register(context, self.scope.target, submission, finalization_basis=finalization_basis,
                                                            registration_recovery=recovery)
                    writer.assert_not_called()
                self.assertEqual(refused.exception.code, "binding_mismatch")
                with handoff.registration_admission(self.root, submission, caller) as observed:
                    self.assertEqual([row["state"] for row in observed.registration_states()],
                                     ["dispatched" if recovering_registration else "not_started"] * 2)
                self.assertEqual((old.repository.read(), selected.repository.read()), sources)
                self.assertEqual(tuple((self.root / s.original_paths[0]).read_bytes() for s in (old, selected)), saved)
                self.assertEqual(original.read(), settled)

    def test_exact_committed_worker_batch_can_acknowledge_after_later_mismatch(self):
        from tests.review_answer_fixture_support import review_fixture
        from task_governance_tool import review_answer_handoff as handoff, review_continuation as values
        from task_governance_tool import review_continuation_handoff_repository as continuations, review_handoff_continuation
        from task_governance_tool.review_answer_continuation_preparation import retained_admission
        from task_governance_tool.review_answer_finalization import registered_ids, registration_observation
        from task_governance_tool.review_finalization_basis import FinalizationBasis

        self.enterContext(mock.patch.object(_CollectionAdmission, "_observe", self.original_collection_observation))
        fixture = self.prepare_worker_fixture(self.enterContext,
            native=self.enterContext(review_fixture(schema_version=40, contract=None)))
        self.enterContext(mock.patch.object(handoff, "resolve", return_value=self.scope))
        self.enterContext(mock.patch.object(review_handoff_continuation, "resolve", return_value=self.scope))
        original, pending, outcomes = self.pending_worker_request_mismatch()
        preparation = self.prep
        scope = SimpleNamespace(repo=self.root, root=preparation, **vars(self.scope))

        def prepare(choices, continuation_id, *, retirement=None, retained=()):
            record = continuations.admit(fixture.target, fixture.basis, preparation.preparation_id,
                preparation.route, choices, fixture.caller, continuation_id=continuation_id,
                retirement=retirement, retained_collected=retained)
            return continuations.prepared(fixture.target, record, fixture.caller)

        prior, captured_service, captured = self.save_worker_supplement(1, B, TURN2, prepare_native=prepare)

        def prepare_with_capture(choices, continuation_id):
            retirement = values.RetirementProof(prior["continuation_id"], values.basis_digest(fixture.basis), None, None)
            with retained_admission(scope, continuation_id, ((2, captured.metadata),)) as retained:
                return prepare(choices, continuation_id, retirement=retirement, retained=retained)

        current, selected_service, _ = self.save_worker_supplement(2, A, TURN1, prepare_native=prepare_with_capture)
        packet = "reviews/round-2.json"
        task_id, framed = review_handoff_continuation.assemble_submission(self.root, packet,
            selected_service.original_paths, caller=fixture.caller)
        submission = decode_collected_submission(framed)
        core = review_finalization.Core(self.root, fixture.target, fixture.caller)
        finalization_basis = FinalizationBasis(**{name: fixture.caller.require() if name == "parent_thread_id"
            else fixture.basis[name] for name in FinalizationBasis.__dataclass_fields__})
        self.assertEqual(core.collection_registration(task_id, submission)["status"], "absent")
        connect = review_answer_registration.connect_initialized

        def settle():
            return original.advance(pending, "review_settled", Progress.encode_results(outcomes))

        def open_after_competing_save(*args, **kwargs):
            self.assert_worker_save_waits(settle)
            return connect(*args, **kwargs)

        with (mock.patch.object(CollectionService, "confirm_registration_locked", side_effect=OSError("Lost acknowledgement")),
              mock.patch.object(review_answer_registration, "connect_initialized", side_effect=open_after_competing_save)):
            registered = core.register(task_id, submission, basis=finalization_basis)
        receipt_ids = tuple(row["receipt"]["review_receipt_id"] for row in registered["receipts"])
        self.assertEqual(len(set(receipt_ids)), 2)
        self.assertIn("collection_registration_acknowledgement_unavailable",
                      [warning["code"] for warning in registered["maintenance_warnings"]])
        native = core.collection_registration(task_id, submission)
        self.assertEqual((native["status"], native["current_basis"]), ("recorded", True))
        self.assertEqual(tuple(entry["receipt_id"] for entry in native["entries"]), receipt_ids)
        self.assertEqual([entry["reviewer_session_id"] for entry in native["entries"]], [A, B])

        # One batch registers both the selected and the captured supplement.
        # Its source receipts are authoritative even before acknowledgement.
        from task_governance_tool import prior_notice_admission, prior_notice_answers
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        state = continuations.read_state(fixture.target, task_id, fixture.caller)
        self.assertEqual([row.state for row in state.records], ["superseded", "registered"])
        key = (fixture.caller.require(), task_id, fixture.basis["target_generation"])
        path = scope.paths.review_continuation_store(*key)
        transitions = TransitionRepository(path).read()
        rounds = (SimpleNamespace(), *(SimpleNamespace(**vars(row), active_sessions=(actor,),
            replaced_registration_round=None) for row, actor in zip(transitions, (B, A), strict=True)))

        def settled_rounds():
            return prior_notice_admission._settled_continuations(
                self.root, scope, path, preparation, rounds, state.records, ((), ()))

        # The superseded source still owns B's assignment after A's round consumes it.
        with mock.patch.object(prior_notice_admission, "_retained_request_settled", return_value=True):
            self.assertEqual(settled_rounds(), transitions)
            with mock.patch.object(rounds[1], "active_sessions", (A,)):
                self.assertIsNone(settled_rounds())
        proof = prior_notice_answers.observe(self.root, scope, key, preparation, transitions, state.records, rounds)
        self.assertEqual(proof.supplements, {(A, TURN1, native["entries"][0]["turn_id"]),
                                             (B, TURN2, native["entries"][1]["turn_id"])})
        self.assertEqual({d.entry["receipt_id"] for d in proof.dispatches}, set(receipt_ids))
        # The source's dispatch does not encode its exclusive boundary.
        # Even a valid alternative boundary cannot replace the sealed one.
        from copy import deepcopy
        from task_governance_tool.review_handoff_originals import read_original
        originals = tuple(read_original(self.root, source, service.original_paths[0],
            preparation=(self.scope, preparation), current=False, historical=True)
            for source, service in ((packet, selected_service), (transitions[0].packet_path, captured_service)))
        consumer = current["continuation_id"]
        record = SimpleNamespace(continuation_id=consumer, packet_path=packet, retained_receipt_ids=())
        direct = deepcopy(originals)
        direct[0].collected_metadata["binding"]["tracking"]["boundary_turn_id"] = str(uuid4())
        capture = prior_notice_answers.captured_sources(consumer, originals, receipt_ids)
        changed = deepcopy(originals)
        changed[1].collected_metadata["binding"]["tracking"]["boundary_turn_id"] = str(uuid4())
        contrary = prior_notice_answers.captured_sources(consumer, changed, receipt_ids)
        for locked in (False, True):
            connect_history = storage.connect_initialized if locked else storage.connect_initialized_readonly
            with closing(connect_history(fixture.target)) as connection:
                if locked:
                    storage.begin_initialized_write(connection, fixture.target)
                def recompose(sources):
                    return prior_notice_answers.recorded_dispatch(
                        self.root, connection, preparation, record, sources, state.records, proof)

                batch = recompose(originals)
                self.assertEqual(tuple(batch.read(connection)), batch.entries)
                with self.assertRaisesRegex(files.HandoffError, "review_continuation_conflict"):
                    recompose(direct)
                # Both sources were issued in slot 1. Only the captured answer
                # occupies slot 2 in the consuming submission.
                self.assertEqual([entry["slot"] for entry in batch.entries], [1, 2])
                for index in (0, 1):
                    wrong = deepcopy(native)
                    wrong["entries"][index]["slot"] = 3
                    with mock.patch.object(prior_notice_answers, "read_continuation_dispatch", return_value=wrong):
                        with self.assertRaisesRegex(files.HandoffError, "review_target_mismatch"):
                            recompose(originals)
                    with mock.patch.object(prior_notice_answers, "read_registration", return_value=wrong):
                        with self.assertRaisesRegex(files.HandoffError, "review_target_mismatch"):
                            batch.read(connection)
                observed, = capture.core_facts(connection)
                self.assertEqual(observed["result_receipt_id"], receipt_ids[1])
                with self.assertRaisesRegex(files.HandoffError, "review_target_mismatch"):
                    contrary.core_facts(connection)

        settled = settle()
        self.assertFalse((self.root / self.originals[0]).exists())
        with self.assertRaises(RepositoryError) as refused:
            worker_review.require_worker_continuation(self.root, self.scope, preparation, (A,))
        self.assertEqual(refused.exception.code, "binding_mismatch")
        with self.assertRaises(AnswerError) as refusal_to_collect:
            selected_service.check_basis(submission.items[0].metadata["basis"], 1)
        self.assertEqual(refusal_to_collect.exception.failure["class"], "binding_mismatch")
        record = SimpleNamespace(continuation_id=current["continuation_id"],
            receipt_ids=(), retained_receipt_ids=(), original_locations=(), originals=tuple(
            (item.session_binding.session_id, item.session_binding.original_result_digest) for item in submission.items))
        finalizer = SimpleNamespace(repo=self.root, caller=fixture.caller, task_id=task_id, core=core,
            journal=SimpleNamespace(serial=nullcontext, read=lambda: record), _match=mock.Mock(),
            _continuation_submission=lambda _record: (submission, (), ()))
        services = (selected_service, captured_service)
        before = tuple(service.repository.read() for service in services)
        original_path = self.root / selected_service.original_paths[0]
        raw = original_path.read_bytes()

        with mock.patch.object(core, "register") as writer:
            def acknowledge():
                return registered_ids(core, task_id, submission, basis=finalization_basis, dispatched=True, observe_only=True)

            observed = registration_observation(finalizer, record)
            self.assertEqual(observed["classification"], "recorded", observed)
            self.assertEqual(observed["native"], native)
            self.assertEqual([row["state"] for row in observed["sources"]], ["dispatched"] * 2)
            self.assertEqual(tuple(service.repository.read() for service in services), before)

            for replacement, error_type, code in ((None, RepositoryError, "state_unreadable"),
                    (raw + b" ", ReviewResultInputError, "binding_mismatch")):
                original_path.rename(original_path.with_suffix(".saved"))
                try:
                    if replacement is not None:
                        original_path.write_bytes(replacement)
                    with self.assertRaises(error_type) as refused:
                        acknowledge()
                    self.assertEqual(refused.exception.code, code)
                    unavailable = registration_observation(finalizer, record)
                    self.assertEqual((unavailable["classification"], unavailable["reason"],
                        unavailable["sources"], unavailable["native"]), ("unavailable", "source_unavailable", [], None))
                finally:
                    original_path.with_suffix(".saved").replace(original_path)
            unrelated = [{**native["entries"][0], "reviewer_session_id": B}, native["entries"][1]]
            for change in (dict(current_basis=False), dict(entries=unrelated)):
                with mock.patch.object(core, "collection_registration", return_value={**native, **change}):
                    with self.assertRaises(files.HandoffError) as mismatched:
                        acknowledge()
                    self.assertEqual(mismatched.exception.code, "finalization_registration_unknown")
            self.assertEqual(tuple(service.repository.read() for service in services), before)
            self.assertEqual(acknowledge(), receipt_ids)
            self.assertEqual(acknowledge(), receipt_ids)
            writer.assert_not_called()
        self.assertEqual([service.repository.read()[0]["registration"]["receipt_id"] for service in services], list(receipt_ids))
        self.assertEqual(core.collection_registration(task_id, submission), native)
        self.assertEqual(original_path.read_bytes(), raw)
        self.assertEqual((self.root / captured_service.original_paths[0]).read_bytes(), captured.raw)
        self.assertEqual(original.read(), settled)

    def test_registration_rejects_exchanged_worker_dispatch_ids_for_identical_issued_requests(self):
        digests = tuple(b["request_digest"] for b in self.prep.collection_bases)
        launch = self.launch.initialize(self.progress, self.prep, digests)
        for number, (reviewer, turn) in enumerate(((A, TURN1), (B, TURN2)), 1):
            launch = self.launch.advance(launch, number, "reserve_thread")
            launch = self.launch.advance(launch, number, "thread_started", reviewer)
            launch = self.launch.advance(launch, number, "reserve_turn")
            launch = self.launch.advance(launch, number, "turn_started", turn)
        reversed_ids = tuple(slot.dispatch_id for slot in reversed(launch.slots))
        self.assert_registration_rejected(self.saved_originals(reversed_ids, worker=True))
        self.assertEqual(self.launch.read_observation(), launch)

    def saved_originals(self, dispatch_ids, *, worker=False):
        # Model previously captured originals. Registration must prove the
        # preparation owner's source even if every slot contains internally valid data.
        old = CollectionService(self.root, self.collection, original_paths=self.originals,
            admit_basis=lambda *_: None, check_worker_binding=(lambda *_: None) if worker else None)
        origin = worker_source if worker else lambda operation: source(operation, 2)
        for number, (reviewer, turn, raw) in enumerate(((A, TURN1, NEGATIVE), (B, TURN2, UNABLE)), 1):
            old.bind(number, dict(basis_digest=basis_digest(self.prep.collection_bases[number - 1]), slot=number,
                reviewer_key=reviewer, reviewer_session_id=reviewer, parent_session_id=self.progress.offer.parent_id,
                tracking=dict(kind="initial", boundary="inclusive", boundary_turn_id=turn, dispatch_id=dispatch_ids[number - 1]),
                binding_source=origin("reviewer_tracking"), assignment=self.progress.offer.worker_review.assignment()))
            old.observe(number, dict(source_identity=dict(reviewer_session_id=reviewer, turn_id=turn, message_id="answer"),
                answer_bytes=raw, complete=True, terminal="completed", answer_source=origin("answer_observation"),
                terminal_source=origin("terminal_observation")))
        items = old.readback_items((1, 2))
        return decode_collected_submission(frame_collected_submission(self.prep.preparation_id, items))

    def assert_registration_rejected(self, submission):
        saved = self.collection.read()
        context = SimpleNamespace(repo=self.root, caller=CallerIdentity(self.progress.offer.parent_id))
        with mock.patch("task_governance_tool.review_answer_handoff.root_for", return_value=(self.scope, self.prep)), \
             mock.patch.object(review_answer_registration, "connect_initialized") as writer:
            with self.assertRaises(ReviewResultInputError) as failure:
                review_answer_registration.register(context, None, submission)
        self.assertEqual(failure.exception.code, "binding_mismatch")
        writer.assert_not_called()
        self.assertEqual(self.collection.read(), saved)

    def original_slot_snapshot(self, peer):
        paths = {path.relative_to(self.root): path.read_bytes()
                 for path in self.root.joinpath(".taskgov").rglob("*") if path.is_file()}
        paths.update({Path(path): self.root.joinpath(path).read_bytes() for path in self.originals
                      if self.root.joinpath(path).is_file()})
        return paths, list(peer.created), list(peer.sent), list(peer.finished)

    def test_historical_slot_readback_checks_every_saved_sibling_in_an_incomplete_batch(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        readback = CollectionService.readback_item

        def fail_final_readback(service, slot):
            if slot == 1:
                raise AnswerError("collection_unavailable", reason="missing")
            return readback(service, slot)

        with mock.patch.object(CollectionService, "readback_item", fail_final_readback):
            result = self.run_worker(peer)
        self.assertEqual(result, ("collection_unavailable", "ok"))
        self.assertEqual([record["attempts"][0]["publication"]["state"] for record in self.collection.read()],
                         ["saved", "saved"])
        progress = self.progress.advance("review_results", ",".join(result))
        progress = progress.advance("dispatch", str(uuid4())).advance("sent", "accepted")
        progress = progress.advance("received", str(uuid4()))

        def observe():
            before = self.original_slot_snapshot(peer)
            observed = observe_original_review_slots(self.root, self.scope, progress)
            self.assertEqual(self.original_slot_snapshot(peer), before)
            self.assertEqual(observed.state, "observed")
            return observed.slots

        # Target repair invalidates current tracking while the original
        # assignment and its saved material remain historical facts.
        service = service_for(self.root, self.scope, self.prep, self.prep.collection_bases[0])
        service.invalidate(2)
        for slot in observe():
            self.assertTrue(slot.settled_answer)
        sibling_path = self.root / self.originals[1]
        sibling_path.unlink()
        self.assertEqual(observe()[1].original, "missing")
        self.assertFalse(observe()[1].settled_answer)
        sibling_path.write_bytes(UNABLE)
        self.assertEqual(observe()[1].original, "conflict")
        self.assertIsNone(observe()[1].verdict)
        sibling_path.write_bytes(NEGATIVE)

        read = review_history._MaterialWindow.read
        for error, state in ((PermissionError(), "permission_denied"), (TimeoutError(), "unavailable")):
            with self.subTest(error=type(error).__name__):
                def failing_read(material, path, limit):
                    if path == sibling_path:
                        raise error
                    return read(material, path, limit)
                with mock.patch.object(review_history._MaterialWindow, "read", failing_read):
                    first, sibling = observe()
                    self.assertTrue(first.settled_answer)
                    self.assertEqual(sibling.original, state)
                    self.assertFalse(sibling.settled_answer)
        self.assertEqual(observe()[1].verdict, "changes_requested")
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))
        self.assertEqual([row["registration"]["state"] for row in self.collection.read()], ["not_started"] * 2)

    def test_historical_slot_distinguishes_unacknowledged_publication_from_absence(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        first = self.root / self.originals[0]
        read = files.read_bounded

        def fail_publication_readback(path, limit):
            if path == first:
                raise OSError("fixture publication readback failure")
            return read(path, limit)

        with mock.patch.object(files, "read_bounded", fail_publication_readback):
            result = self.run_worker(peer)
        self.assertEqual(result, ("save_unknown", "ok"))
        progress = self.progress.advance("review_results", ",".join(result))
        before = self.original_slot_snapshot(peer)
        failed, sibling = observe_original_review_slots(self.root, self.scope, progress).slots
        self.assertEqual((failed.first_turn, failed.publication, failed.original), ("completed", "unknown", "matched"))
        self.assertFalse(failed.settled_answer)
        self.assertTrue(sibling.settled_answer)
        self.assertEqual(self.original_slot_snapshot(peer), before)
        first.unlink()
        failed = observe_original_review_slots(self.root, self.scope, progress).slots[0]
        self.assertEqual((failed.publication, failed.original), ("unknown", "missing"))

    def test_historical_unanswered_slots_can_use_saved_or_later_terminal_observations(self):
        from contextlib import nullcontext
        from task_governance_tool.delegated_review_history import read_issued_first_turns
        from task_governance_tool.delegated_verification import _read_first_turns

        peer = ReviewerPeer(self.root, {A: b"malformed answer", B: NEGATIVE})
        exchange = peer.exchange

        def absent_answer(method, params):
            result = exchange(method, params)
            if method == "thread/turns/list" and params["threadId"] == B and params["itemsView"] == "full":
                result["data"][0]["items"].pop()
            return result

        with mock.patch.object(peer, "exchange", side_effect=absent_answer):
            outcomes = self.run_worker(peer)
        self.assertEqual(outcomes, ("format_invalid", "collection_unavailable"))
        progress = self.progress.advance("review_results", ",".join(outcomes))
        before = self.original_slot_snapshot(peer)
        saved, unanswered = observe_original_review_slots(self.root, self.scope, progress).slots
        self.assertEqual((saved.first_turn, saved.publication, saved.original), ("completed", "none", "absent"))
        self.assertTrue(saved.settled_answer)
        self.assertEqual((unanswered.first_turn, unanswered.publication, unanswered.original),
                         ("unknown", "none", "absent"))
        self.assertFalse(unanswered.settled_answer)
        assignments = read_issued_first_turns(self.scope, progress)
        self.assertEqual(assignments, (saved.assignment, unanswered.assignment))

        methods = []
        def historical_read(method, params, *, wrong_turn=False, unavailable=False):
            methods.append(method)
            if unavailable:
                raise TimeoutError("fixture host timeout")
            result = exchange(method, params)
            if method == "thread/turns/list" and wrong_turn:
                result["data"][0]["id"] = TURN1
            return result

        host = WorkerReviewerHost(self.root, historical_read, authorize_read=lambda: None)
        foreign = replace(unanswered.assignment, project_path_hash="0" * 64)
        self.assertEqual(observe_issued_first_turn(host, foreign).status, "conflict")
        observed_turn = observe_issued_first_turn(host, unanswered.assignment)
        wrong_assignment = replace(observed_turn, assignment=replace(unanswered.assignment, turn_id=TURN1))
        self.assertFalse(observe_original_review_slots(self.root, self.scope, progress,
            first_turns=(wrong_assignment,)).slots[1].settled_answer)
        for label, expected in (("matching", "completed"), ("wrong_turn", "conflict"),
                                ("unavailable", "unavailable")):
            with self.subTest(label=label):
                host = WorkerReviewerHost(self.root,
                    lambda method, params: historical_read(method, params, wrong_turn=label == "wrong_turn",
                                                           unavailable=label == "unavailable"),
                    authorize_read=lambda: None)
                terminal, = _read_first_turns((unanswered.assignment,), lambda: nullcontext(host))
                self.assertEqual(terminal.status, expected)
                after = observe_original_review_slots(self.root, self.scope, progress,
                                                       first_turns=(terminal,)).slots[1]
                self.assertEqual(after.first_turn, expected)
                self.assertEqual(after.settled_answer, label == "matching")
        self.assertEqual(set(methods), {"thread/read", "thread/turns/list"})
        self.assertEqual(self.original_slot_snapshot(peer), before)

        residue = self.root / (self.originals[1] + ".session.json")
        residue.write_text("{}", encoding="utf-8")
        after = observe_original_review_slots(self.root, self.scope, progress,
                                               first_turns=(observed_turn,)).slots[1]
        self.assertEqual(after.original, "conflict")
        self.assertFalse(after.settled_answer)

    def test_historical_git_ignore_applies_to_issued_paths_and_sidecar_requires_absence(self):
        peer = ReviewerPeer(self.root, {A: b"malformed answer", B: NEGATIVE})
        outcomes = self.run_worker(peer)
        self.assertEqual(outcomes, ("format_invalid", "ok"))
        progress = self.progress.advance("review_results", ",".join(outcomes))
        before = self.original_slot_snapshot(peer)
        original = self.originals[0]
        sidecar = original + ".session.json"
        ignore = self.root / ".gitignore"
        issued_rules = "".join(f"/{path}\n" for path in (self.prep.packet_path, *self.originals))
        ignore.write_text("/.taskgov/\n" + issued_rules + f"!/{sidecar}\n", encoding="utf-8")
        with self.assertRaises(files.HandoffError) as refused:
            files._require_recovery_ignored(self.root, (sidecar,))
        self.assertEqual(refused.exception.code, "handoff_ignore_required")
        self.assertNotIsInstance(refused.exception, files.HandoffIgnoreUnavailable)

        def observe():
            return observe_original_review_slots(self.root, self.scope, progress)

        absent = observe()
        self.assertEqual(absent.state, "observed")
        self.assertFalse(absent.git_ignore_denied)
        self.assertEqual([slot.original for slot in absent.slots], ["absent", "matched"])
        self.assertTrue(all(slot.settled_answer for slot in absent.slots))

        with mock.patch.object(review_history, "_material_window", side_effect=PermissionError):
            physical_denial = observe()
        self.assertEqual((physical_denial.state, physical_denial.slots), ("permission_denied", ()))
        self.assertFalse(physical_denial.git_ignore_denied)

        residue = self.root / sidecar
        residue.write_bytes(b"unexpected sidecar")
        read = review_history._MaterialWindow.read
        with mock.patch.object(review_history._MaterialWindow, "read", autospec=True, side_effect=read) as reads:
            present = observe()
        self.assertEqual(present.state, "observed")
        self.assertEqual([slot.original for slot in present.slots], ["conflict", "matched"])
        self.assertFalse(present.slots[0].settled_answer)
        self.assertNotIn(residue, [call.args[1] for call in reads.call_args_list])
        residue.unlink()

        with ignore.open("a", encoding="utf-8") as rules:
            rules.write(f"!/{original}\n")
        denied = observe()
        self.assertEqual((denied.state, denied.slots), ("permission_denied", ()))
        self.assertTrue(denied.git_ignore_denied)
        ignore.write_text("/.taskgov/\n", encoding="utf-8")
        self.assertEqual(observe(), denied)
        self.assertEqual(self.original_slot_snapshot(peer), before)

    def test_historical_unpublished_absence_rechecks_original_and_sidecar_after_a_move(self):
        peer = ReviewerPeer(self.root, {A: b"malformed answer", B: NEGATIVE})
        outcomes = self.run_worker(peer)
        self.assertEqual(outcomes, ("format_invalid", "ok"))
        progress = self.progress.advance("review_results", ",".join(outcomes))
        original = self.root / self.originals[0]
        sidecar = original.with_name(original.name + ".session.json")
        def exercise():
            return observe_original_review_slots(self.root, self.scope, progress).slots[0]

        self.assertTrue(exercise().settled_answer)
        sidecar.write_bytes(b"{}")
        self.assertEqual(exercise().original, "conflict")
        self.assertFalse(exercise().settled_answer)
        sidecar.unlink()

        original.write_bytes(NEGATIVE)
        old_entry = review_history._MaterialWindow.entry
        probes = []

        def move_then_stat(material, path):
            if path in (original, sidecar):
                probes.append(path)
                if probes == [sidecar, original]:
                    self.assertFalse(sidecar.exists())
                    original.rename(sidecar)
            return old_entry(material, path)

        with mock.patch.object(review_history._MaterialWindow, "entry", move_then_stat):
            raced = observe_original_review_slots(self.root, self.scope, progress)
        self.assertEqual(probes[:2], [sidecar, original])
        self.assertEqual(sidecar.read_bytes(), NEGATIVE)
        self.assertFalse(original.exists())
        self.assertEqual((raced.state, raced.slots), ("unavailable", ()))
        sidecar.unlink()

        def lose_read_permission(material, path):
            if path == original:
                raise PermissionError("fixture original read denial")
            return old_entry(material, path)

        with mock.patch.object(review_history._MaterialWindow, "entry", lose_read_permission):
            denied = exercise()
        self.assertEqual(denied.original, "permission_denied")
        self.assertFalse(denied.settled_answer)
        self.assertTrue(exercise().settled_answer)
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))

    def test_historical_namespace_reports_unavailable_after_three_alternating_moves(self):
        peer = ReviewerPeer(self.root, {A: b"malformed answer", B: NEGATIVE})
        results = self.run_worker(peer)
        self.assertEqual(results, ("format_invalid", "ok"))
        progress = self.progress.advance("review_results", ",".join(results))
        original = self.root / self.originals[0]
        sidecar = original.with_name(original.name + ".session.json")
        original.write_bytes(UNABLE)
        entry = review_history._MaterialWindow.entry
        moves = []

        def alternate(material, path):
            if path == original and not moves:
                # All three original-name moves occur after the sidecar was
                # sampled absent and before the original is sampled absent.
                for source, destination in ((original, sidecar), (sidecar, original), (original, sidecar)):
                    source.rename(destination)
                    moves.append((source, destination))
            return entry(material, path)

        with mock.patch.object(review_history._MaterialWindow, "entry", alternate):
            observed = observe_original_review_slots(self.root, self.scope, progress)
        self.assertEqual(len(moves), 3)
        self.assertEqual((observed.state, observed.slots), ("unavailable", ()))
        self.assertEqual(sidecar.read_bytes(), UNABLE)
        self.assertFalse(original.exists())
        sidecar.unlink()
        stable = observe_original_review_slots(self.root, self.scope, progress)
        self.assertTrue(all(slot.settled_answer for slot in stable.slots))

    def test_historical_material_cannot_use_one_physical_original_for_two_slots(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: NEGATIVE})
        readback = CollectionService.readback_item

        def fail_final_readback(service, slot):
            if slot == 1:
                raise AnswerError("collection_unavailable", reason="missing")
            return readback(service, slot)

        with mock.patch.object(CollectionService, "readback_item", fail_final_readback):
            results = self.run_worker(peer)
        self.assertEqual(results, ("collection_unavailable", "ok"))
        progress = self.progress.advance("review_results", ",".join(results))
        self.assertTrue(all(slot.settled_answer for slot in
            observe_original_review_slots(self.root, self.scope, progress).slots))
        first, second = (self.root / path for path in self.originals)
        second.unlink()
        stable = observe_original_review_slots(self.root, self.scope, progress)
        self.assertEqual([slot.original for slot in stable.slots], ["matched", "missing"])
        read = review_history._MaterialWindow.read
        moves = []

        def move_into_second_slot(material, path, limit):
            raw = read(material, path, limit)
            if path == first:
                first.rename(second)
                moves.append(path)
            return raw

        with mock.patch.object(review_history._MaterialWindow, "read", move_into_second_slot):
            observed = observe_original_review_slots(self.root, self.scope, progress)
        self.assertEqual((observed.state, observed.slots), ("unavailable", ()))
        self.assertEqual(moves, [first])
        self.assertEqual(second.read_bytes(), NEGATIVE)
        self.assertFalse(first.exists())

    @skipUnless(os.name == "nt", "Windows shared-file protection")
    def test_historical_windows_writer_contention_keeps_the_batch_unavailable(self):
        from task_governance_tool.physical_read_guards import _open_windows

        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        progress = self.progress.advance("review_results", "ok,ok")
        # An existing writable handle prevents acquisition of shared-read
        # protection. Its sharing violation does not revoke file access.
        handle, close = _open_windows(self.root / self.originals[0], 0x40000000, 7, 0x00200000)
        try:
            observed = observe_original_review_slots(self.root, self.scope, progress)
            self.assertEqual((observed.state, observed.slots), ("unavailable", ()))
        finally:
            close(handle)
        stable = observe_original_review_slots(self.root, self.scope, progress)
        self.assertTrue(all(slot.settled_answer for slot in stable.slots))

    def test_historical_batch_rechecks_retained_files_after_the_final_journal_read(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        progress = self.progress.advance("review_results", "ok,ok")
        file_stat = (self.root / self.originals[0]).lstat()
        before = self.original_slot_snapshot(peer)
        old_read = CollectionRepository.read_observation
        old_fstat = os.fstat
        journal_reads = 0
        late_condition_checks = 0

        def review_records(repository):
            nonlocal journal_reads
            records = old_read(repository)
            journal_reads += 1
            return records

        def physical_conditions(descriptor):
            nonlocal late_condition_checks
            details = old_fstat(descriptor)
            if journal_reads == 2 and os.path.samestat(details, file_stat):
                late_condition_checks += 1
                values = list(details)
                values[3] = 2  # ST_NLINK
                return os.stat_result(values, {
                    "st_file_attributes": getattr(details, "st_file_attributes", 0),
                    "st_mtime_ns": details.st_mtime_ns,
                    "st_ctime_ns": details.st_ctime_ns,
                })
            return details

        with (mock.patch.object(CollectionRepository, "read_observation", review_records),
              mock.patch.object(os, "fstat", physical_conditions)):
            observed = observe_original_review_slots(self.root, self.scope, progress)
        self.assertEqual(journal_reads, 2)
        self.assertGreater(late_condition_checks, 0)
        self.assertEqual((observed.state, observed.slots), ("unavailable", ()))
        stable = observe_original_review_slots(self.root, self.scope, progress)
        self.assertTrue(all(slot.settled_answer for slot in stable.slots))
        self.assertEqual(self.original_slot_snapshot(peer), before)

    def test_historical_batch_rechecks_all_git_permissions_at_close(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        progress = self.progress.advance("review_results", "ok,ok")
        before = self.original_slot_snapshot(peer)
        old_read = CollectionRepository.read_observation
        old_ignore = files._require_recovery_ignored
        issued = (self.prep.packet_path, *self.originals)

        for failure, expected in ((None, "observed"),
            (files.HandoffError("handoff_ignore_required"), "permission_denied"),
            (files.HandoffIgnoreUnavailable("handoff_ignore_required"), "unavailable"),
        ):
            with self.subTest(expected=expected):
                journal_reads = 0
                checks = []

                def review_records(repository):
                    nonlocal journal_reads
                    records = old_read(repository)
                    journal_reads += 1
                    return records

                def ignore(repo, paths):
                    checks.append((journal_reads, paths))
                    if journal_reads == 2 and failure is not None:
                        raise failure
                    old_ignore(repo, paths)

                with (mock.patch.object(CollectionRepository, "read_observation", review_records),
                      mock.patch.object(files, "_require_recovery_ignored", ignore)):
                    observed = observe_original_review_slots(self.root, self.scope, progress)
                self.assertEqual(checks, [(1, issued), (2, issued)])
                self.assertEqual(observed.state, expected)
                self.assertEqual(observed.git_ignore_denied, expected == "permission_denied")
                if failure is None:
                    self.assertTrue(all(slot.settled_answer for slot in observed.slots))
                else:
                    self.assertEqual(observed.slots, ())
        self.assertEqual(self.original_slot_snapshot(peer), before)

    def test_historical_saved_terminal_retains_conflicting_host_observations(self):
        peer = ReviewerPeer(self.root, {A: b"malformed answer", B: NEGATIVE})
        outcomes = self.run_worker(peer)
        self.assertEqual(outcomes, ("format_invalid", "ok"))
        progress = self.progress.advance("review_results", ",".join(outcomes))
        before = self.original_slot_snapshot(peer)
        slot = observe_original_review_slots(self.root, self.scope, progress).slots[0]
        self.assertEqual((slot.first_turn, slot.original), ("completed", "absent"))
        self.assertTrue(slot.settled_answer)

        later = str(uuid4())
        valid = review_history.FirstTurnObservation(slot.assignment, "completed", later)
        sole = replace(valid, later_turn_id=None)
        for history, allowed in (((), True), ((replace(sole, status="unavailable"),), True),
                                 ((replace(sole, status="permission_denied"),), True), ((valid,), True),
                                 ((sole,), False), ((valid, sole), False), ((sole, valid), False)):
            for boundary in (slot.assignment.turn_id, str(uuid4())):
                with self.subTest(history=history, boundary=boundary):
                    read = observe_original_review_slots(self.root, self.scope, progress, first_turns=history,
                                                         supplements=((A, boundary, later),))
                    if boundary != slot.assignment.turn_id:
                        self.assertEqual(read.state, "conflict")
                    else:
                        self.assertEqual(read.slots[0].settled_answer, allowed)

        for observed, read_status, settled in (
            ("completed", "completed", True), ("unavailable", "unavailable", True),
            ("wrong_turn", "conflict", False), ("inProgress", "in_progress", False),
            ("failed", "failed", False),
        ):
            with self.subTest(observed=observed):
                def read(method, params):
                    if observed == "unavailable":
                        raise TimeoutError("fixture history unavailable")
                    response = peer.exchange(method, params)
                    if method == "thread/turns/list":
                        turn, = response["data"]
                        if observed == "wrong_turn":
                            turn["id"] = TURN2
                        else:
                            turn["status"] = observed
                    return response

                host = WorkerReviewerHost(self.root, read, authorize_read=lambda: None)
                terminal = observe_issued_first_turn(host, slot.assignment)
                self.assertEqual(terminal.status, read_status)
                first, sibling = observe_original_review_slots(self.root, self.scope, progress,
                                                               first_turns=(terminal,)).slots
                self.assertEqual(first.first_turn, "completed" if settled else "conflict")
                self.assertEqual(first.settled_answer, settled)
                self.assertTrue(sibling.settled_answer)
        self.assertEqual(self.original_slot_snapshot(peer), before)

    def test_historical_turns_keep_verified_slots_when_the_reader_fails(self):
        from task_governance_tool.review_wait_runtime import item_reader, worker_reviewer_host
        from task_governance_tool.review_wait_runtime.review_wait_mcp_relay import RelayError

        peer = ReviewerPeer(self.root, {A: b"malformed answer", B: b"malformed answer"})
        outcomes = self.run_worker(peer)
        progress = self.progress.advance("review_results", ",".join(outcomes))
        saved = observe_original_review_slots(self.root, self.scope, progress).slots
        self.assertEqual([slot.first_turn for slot in saved], ["completed", "completed"])
        assignments = tuple(slot.assignment for slot in saved)
        home = self.root

        class HistorySession:
            def __init__(self, *args, **kwargs):
                self.frame = None

            def send(self, raw):
                self.frame = json.loads(raw)

            def _message(self, *args):
                frame = self.frame
                method, params = frame["method"], frame["params"]
                if method == "initialize":
                    result = {"codexHome": str(home), "userAgent": "fixture"}
                else:
                    reviewer = params["threadId"]
                    if scenario == "second_timeout" and method == "thread/read" and reviewer == B:
                        raise RelayError(response_reason="response_timeout")
                    result = peer.exchange(method, params)
                    if method == "thread/read" and reviewer == A:
                        if scenario == "active_timeout":
                            result["thread"]["status"] = {"type": "active"}
                        if scenario == "truncated":
                            result["thread"]["truncated"] = True
                    if method == "thread/turns/list" and reviewer == A:
                        if scenario in ("active_timeout", "idle_timeout"):
                            raise RelayError(response_reason="response_timeout")
                        if scenario == "no_message":
                            return dict(id=frame["id"], error=dict(code=-32600, message=(
                                f"thread {reviewer} is not materialized yet; thread/turns/list "
                                "is unavailable before first user message")))
                        if scenario == "truncated":
                            raise AssertionError("The first response already contradicts the assignment")
                        result["data"][0]["status"] = "inProgress"
                return {"id": frame["id"], "result": result}

            def close(self):
                return scenario != "close_failure"

        def authorize_read():
            pass

        readers = {
            "reservation": lambda: delegation._reservation_turn_reader(self.root, authorize_read),
            "worker": lambda: worker_reviewer_host.open_worker_review_host(
                self.root, home, stopped=lambda: False, authorize_read=authorize_read),
        }
        before = self.original_slot_snapshot(peer)
        # Supply the local reader's home without changing the process environment.
        reader_settings = SimpleNamespace(environ={"CODEX_HOME": str(home)})
        with (mock.patch.object(delegation, "os", reader_settings),
              mock.patch.object(item_reader, "installed_runtime", return_value=Path("fixture")),
              mock.patch.object(item_reader, "_ItemSession", HistorySession),
              mock.patch.object(worker_reviewer_host, "_WorkerSession", HistorySession)):
            for reader, scenario in (("reservation", "complete"), ("worker", "complete"),
                                     ("reservation", "second_timeout"), ("worker", "close_failure")):
                with self.subTest(reader=reader, scenario=scenario):
                    observed = delegation._read_first_turns(assignments, readers[reader])
                    expected = ["in_progress"] if scenario == "second_timeout" else ["in_progress", "completed"]
                    self.assertEqual([item.status for item in observed], expected)
                    self.assertEqual(tuple(item.assignment for item in observed), assignments[:len(observed)])
                    first, second = observe_original_review_slots(
                        self.root, self.scope, progress, first_turns=observed).slots
                    self.assertEqual((first.first_turn, first.settled_answer), ("conflict", False))
                    self.assertEqual((second.first_turn, second.settled_answer), ("completed", True))
            for reader in readers:
                for scenario in ("no_message", "active_timeout", "truncated", "idle_timeout"):
                    with self.subTest(reader=reader, scenario=scenario):
                        observed = delegation._read_first_turns(assignments, readers[reader])
                        if scenario != "idle_timeout":
                            self.assertEqual(observed[0].status, "conflict")
                        for supplements in ((), ((A, TURN1, str(uuid4())),)):
                            first, sibling = observe_original_review_slots(self.root, self.scope, progress,
                                first_turns=observed, supplements=supplements).slots
                            self.assertEqual(first.settled_answer, scenario == "idle_timeout")
                            self.assertTrue(sibling.settled_answer)
        self.assertEqual(self.original_slot_snapshot(peer), before)

    def test_historical_binding_mismatch_survives_later_completed_metadata(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        exchange = peer.exchange

        def mismatched_or_unanswered(method, params):
            response = exchange(method, params)
            if method == "thread/turns/list" and params["itemsView"] == "full":
                items = response["data"][0]["items"]
                if params["threadId"] == A:
                    items[0]["content"] = [{"type": "text", "text": "Different issued request"}]
                else:
                    items.pop()
            return response

        with mock.patch.object(peer, "exchange", side_effect=mismatched_or_unanswered):
            outcomes = self.run_worker(peer)
        self.assertEqual(outcomes, ("binding_mismatch", "collection_unavailable"))
        offer = self.progress.offer
        journal = delegation._journal(self.scope.paths, offer.parent_id, offer.basis.task_id,
                                      offer.basis.target_generation)
        journal.create_offer(offer)
        retained = journal.read()
        for event, value in (("claim", self.progress.parent_turn), ("accepted", self.progress.binding),
                             ("publish", self.progress.binding), ("ready", self.progress.preparation_id),
                             ("review_results", ",".join(outcomes))):
            retained = journal.advance(retained, event, value)
        retained = journal.read()
        before = self.original_slot_snapshot(peer)
        slots = observe_original_review_slots(self.root, self.scope, retained).slots
        host = WorkerReviewerHost(self.root, exchange, authorize_read=lambda: None)
        terminals = tuple(observe_issued_first_turn(host, slot.assignment) for slot in slots)
        self.assertEqual([observation.status for observation in terminals], ["completed"] * 2)
        first, sibling = observe_original_review_slots(self.root, self.scope, retained, first_turns=terminals).slots
        self.assertEqual((first.first_turn, first.original, first.worker_result),
                         ("completed", "absent", "binding_mismatch"))
        self.assertFalse(first.settled_answer)
        with self.assertRaises(RepositoryError) as refused:
            worker_review.require_worker_continuation(self.root, self.scope, self.prep, (A,))
        self.assertEqual(refused.exception.code, "binding_mismatch")
        self.assertEqual((sibling.first_turn, sibling.original), ("completed", "absent"))
        self.assertTrue(sibling.settled_answer)
        self.assertEqual(self.original_slot_snapshot(peer), before)

        (self.root / "reviews/supplement.json").write_bytes(UNABLE)
        with self.assertRaises(RepositoryError) as refused:
            worker_review.require_worker_continuation(self.root, self.scope, self.prep, (A,))
        self.assertEqual(refused.exception.code, "binding_mismatch")

        service = service_for(self.root, self.scope, self.prep, self.prep.collection_bases[0])
        launch = self.launch.read_observation()
        worker_review._collect(service, host, retained, launch.slots[0], authorize_read=lambda: None)
        after_recovery = self.original_slot_snapshot(peer)
        recovered = observe_original_review_slots(self.root, self.scope, journal.read()).slots[0]
        self.assertEqual((recovered.first_turn, recovered.publication, recovered.original, recovered.worker_result),
                         ("completed", "saved", "matched", "binding_mismatch"))
        self.assertTrue(recovered.settled_answer)
        worker_review.require_worker_continuation(self.root, self.scope, self.prep, (A,))
        self.assertEqual(self.original_slot_snapshot(peer), after_recovery)

        issued = self.root / self.originals[0]
        saved = issued.read_bytes()
        issued.write_bytes(saved + b" ")
        with self.assertRaises(RepositoryError):
            worker_review.require_worker_continuation(self.root, self.scope, self.prep, (A,))
        issued.write_bytes(saved)
        issued.with_name(issued.name + ".session.json").write_bytes(b"{}")
        with self.assertRaises(RepositoryError):
            worker_review.require_worker_continuation(self.root, self.scope, self.prep, (A,))

    def test_malformed_first_and_valid_second_in_reverse_completion_order(self):
        invalid = b"incomplete review answer"
        peer = ReviewerPeer(self.root, {A: invalid, B: NEGATIVE})
        peer.delay_first = True
        result = self.run_worker(peer)
        self.assertEqual(result, ("format_invalid", "ok"))
        self.assertEqual(peer.finished, [B, A])
        self.assertEqual([r for r, _ in peer.created], [A, B])
        self.assertEqual([p["input"][0]["text"] for _, p in peer.sent], self.requests)
        slots = self.launch.read_observation().slots
        self.assertNotEqual(slots[0].dispatch_id, slots[1].dispatch_id)
        for slot, original in zip(slots, self.collection.read(), strict=True):
            binding = original["binding"]
            self.assertEqual((binding["reviewer_session_id"], binding["tracking"]["boundary_turn_id"],
                              binding["tracking"]["dispatch_id"]), (slot.reviewer_id, slot.turn_id, slot.dispatch_id))
            self.assertEqual(binding["assignment"]["requested_model"], "test-model")
            self.assertEqual(binding["assignment"]["requested_effort"], "high")
            self.assertEqual(original["registration"]["state"], "not_started")
        failed, kept = self.collection.read()
        self.assertEqual(failed["attempts"][0]["failure"]["class"], "format_invalid")
        self.assertIsNone(failed["correction"])
        self.assertNotIn(invalid, self.collection.path.read_bytes())
        self.assertFalse((self.root / self.originals[0]).exists())
        self.assertEqual(kept["tracking_state"], "frozen")
        self.assertEqual((self.root / self.originals[1]).read_bytes(), NEGATIVE)
        attention = self.progress.advance("review_results", ",".join(result))
        self.assertEqual(attention.review_issues(), [{"slot": 1, "reason": "format_invalid"}])
        peer.offline = True
        self.assertEqual(self.run_worker(peer), result)
        self.assertEqual(self.collection.read(), (failed, kept))

    def check_revoked_collection(self, *, after_body):
        original = self.collection.read()
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        exchange = peer.exchange
        allowed = True
        requests_after_revocation = []
        def revoke_on_header_return(method, params):
            nonlocal allowed
            if not allowed:
                requests_after_revocation.append(method)
            result = exchange(method, params)
            if (len(peer.sent) == 2 and method == "thread/turns/list" and params["threadId"] == A
                    and params["itemsView"] == "notLoaded" and bool(peer.finished) == after_body):
                allowed = False
            return result
        with mock.patch.object(peer, "exchange", side_effect=revoke_on_header_return), \
             mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive) as publish:
            self.assertEqual(self.run_worker(peer, read_permitted=lambda: allowed),
                             ("collection_unavailable", "collection_unavailable"))
        self.assertFalse(allowed)
        self.assertEqual(requests_after_revocation, [])
        self.assertEqual(peer.finished, [A] if after_body else [])
        self.assertEqual(self.collection.read(), original)
        publish.assert_not_called()
        self.assertTrue(all(not (self.root / original).exists() for original in self.originals))

    def test_revocation_before_legacy_full_history_prevents_body_read_and_save(self):
        self.check_revoked_collection(after_body=False)

    def test_revocation_during_final_terminal_read_prevents_collection_save(self):
        self.check_revoked_collection(after_body=True)

    def test_oversized_final_records_only_source_and_refusal_and_exact_boundary_sibling_is_saved(self):
        marker = b"private oversized answer fixture"
        oversized = marker.ljust(INPUT_LIMIT + 1, b"x")
        boundary = UNABLE.ljust(INPUT_LIMIT, b" ")
        peer = ReviewerPeer(self.root, {A: oversized, B: boundary})
        result = self.run_worker(peer)
        self.assertEqual(result, ("capacity_exceeded", "ok"))
        failed, saved = self.collection.read()
        slot = self.launch.read_observation().slots[0]
        self.assertEqual((slot.reviewer_id, slot.turn_id), (A, TURN1))
        identity = dict(reviewer_session_id=slot.reviewer_id, turn_id=slot.turn_id, message_id="answer")
        self.assertEqual(failed["attempts"], [dict(ordinal=0, turn_id=TURN1, source_identity=identity,
            observation="complete", observed_digest=None, terminal="completed",
            terminal_source=worker_source("terminal_observation"), publication=None,
            failure={"class": "capacity_exceeded", "field": None, "reason": "bound"})])
        self.assertIsNone(failed["correction"])
        self.assertEqual(failed["registration"]["state"], "not_started")
        for journal in (self.collection.path, self.launch.path):
            persisted = journal.read_bytes()
            self.assertNotIn(marker, persisted)
            self.assertNotIn(sha256(oversized).hexdigest().encode(), persisted)
        self.assertFalse((self.root / self.originals[0]).exists())
        self.assertEqual(saved["tracking_state"], "frozen")
        self.assertEqual((self.root / self.originals[1]).read_bytes(), boundary)
        peer.offline = True
        self.assertEqual(self.run_worker(peer), result)
        self.assertEqual(self.collection.read(), (failed, saved))

    def test_same_request_and_two_valid_negative_originals_reach_answers_ready_in_slot_order(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        peer.delay_first = True
        result = self.run_worker(peer)
        self.assertEqual(result, ("ok", "ok"))
        self.assertEqual(peer.finished, [B, A])
        completed = self.progress.advance("review_results", ",".join(result))
        self.assertEqual(completed.phase, "answers_ready")
        self.assertEqual(completed.review_issues(), [])
        confirm_answers(self.root, self.scope, completed)
        for path, answer, record in zip(self.originals, (NEGATIVE, UNABLE), self.collection.read(), strict=True):
            self.assertEqual((self.root / path).read_bytes(), answer)
            self.assertEqual(record["registration"]["state"], "not_started")
        (self.root / self.originals[1]).write_bytes(NEGATIVE)
        from task_governance_tool.review_answer import AnswerError
        with self.assertRaises(AnswerError):
            confirm_answers(self.root, self.scope, completed)

    def test_notice_reads_only_the_surviving_issued_change_requests(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: NEGATIVE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        peer.offline = True
        journal = self.collection.read()
        issued = self.launch.read_observation()
        observed = lambda: issued_change_reviewers(self.root, self.scope, self.progress)
        observed_groups = []

        def read_group(admission, entries):
            observed_groups.append(tuple(slot for _admission, _basis, slot in entries))
            admission._packet()

        with mock.patch.object(_CollectionAdmission, "_observe", new=read_group):
            self.assertEqual(observed(), {A, B})
        self.assertEqual(observed_groups, [(1, 2), (1, 2)])
        first, second = (self.root / path for path in self.originals)
        first.unlink()
        self.assertEqual(observed(), {B})
        second.write_bytes(NEGATIVE + b" ")
        self.assertEqual(observed(), set())
        self.assertEqual(self.collection.read(), journal)
        self.assertEqual(self.launch.read_observation(), issued)

    def test_notice_distinguishes_busy_issued_original_read_from_missing_original(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: NEGATIVE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        (self.root / self.originals[1]).unlink()
        readback = CollectionService.readback_items

        def observe(service, slots):
            if slots == (1,):
                raise ObservationBusy()
            return readback(service, slots)

        with mock.patch.object(CollectionService, "readback_items", observe):
            with self.assertRaises(ObservationBusy):
                issued_change_reviewers(self.root, self.scope, self.progress)
        self.assertEqual(issued_change_reviewers(self.root, self.scope, self.progress), {A})

    def test_initial_notices_reobserve_temporary_packet_and_original_reads(self):
        for whole in (True, False):
            for fault in ("initial Packet", "group Packet", "group original", "individual original", "issued original"):
                with self.subTest(whole=whole, fault=fault), ExitStack() as scope:
                    self.check_initial_notice_file_observation(scope.enter_context, whole=whole, fault=fault)

    def test_initial_notices_reobserve_collection_database_read(self):
        for whole in (True, False):
            with self.subTest(whole=whole), ExitStack() as scope:
                self.check_initial_notice_file_observation(scope.enter_context, whole=whole, fault="issued collection")

    def test_initial_notices_reobserve_delivery_basis_databases(self):
        for whole in (True, False):
            for fault in ("basis preparation", "basis intent"):
                with self.subTest(whole=whole, fault=fault), ExitStack() as scope:
                    self.check_initial_notice_file_observation(scope.enter_context, whole=whole, fault=fault)

    def test_initial_notices_keep_confirmed_delivery_basis_rejection(self):
        for whole in (True, False):
            for fault in ("missing preparation", "invalid intent"):
                with self.subTest(whole=whole, fault=fault), ExitStack() as scope:
                    self.check_initial_notice_file_observation(scope.enter_context, whole=whole, fault=fault)

    def test_issued_notice_read_availability_preserves_shared_store_diagnostics(self):
        self.assertEqual(self.run_worker(ReviewerPeer(self.root, {A: NEGATIVE, B: NEGATIVE})), ("ok", "ok"))
        (self.root / self.originals[1]).unlink()
        offer = self.progress.offer
        prep = self.scope.paths.review_preparation_store(offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        inspect = Path.lstat

        def read_issued():
            return issued_change_reviewers(self.root, self.scope, self.progress)

        for path in (prep, self.launch.path, self.collection.path, self.collection.lock_path,
                     self.collection.path.with_name(self.collection.path.name + "-journal")):
            def inspect_unavailable(candidate, *args, **kwargs):
                if candidate == path:
                    raise PermissionError(13, "fixture inaccessible", str(path), 32)
                return inspect(candidate, *args, **kwargs)

            with self.subTest(path=path.name), mock.patch.object(Path, "lstat", inspect_unavailable):
                with self.assertRaises(ReviewHandoffFileReadUnavailable):
                    read_issued()
                if path == self.collection.path:
                    with self.assertRaises(RepositoryError) as normal:
                        self.collection.read()
                    self.assertEqual(normal.exception.code, "state_unreadable")
            self.assertEqual(read_issued(), {A})

        # Optional journal absence is accepted; required store absence and a
        # physically invalid or corrupt replacement provide no repair evidence.
        path = self.collection.path
        original = path.read_bytes()
        path.unlink()
        try:
            self.assertEqual(read_issued(), set())
            path.mkdir()
            try:
                self.assertEqual(read_issued(), set())
            finally:
                path.rmdir()
            path.write_bytes(b"not a SQLite database" * 64)
            self.assertEqual(read_issued(), set())
        finally:
            path.write_bytes(original)
        self.assertEqual(read_issued(), {A})

        # The group read fails before it reaches Git, then the per-slot read
        # observes that the path is no longer ignored in the same observation.
        unavailable = True
        def inspect_then_revoke_ignore(candidate, *args, **kwargs):
            nonlocal unavailable
            if candidate == path and unavailable:
                unavailable = False
                (self.root / ".gitignore").write_text(
                    f"/.taskgov/\n/reviews/*\n!/{self.originals[0]}\n", encoding="utf-8")
                raise PermissionError(13, "fixture inaccessible", str(path), 32)
            return inspect(candidate, *args, **kwargs)

        with mock.patch.object(Path, "lstat", inspect_then_revoke_ignore):
            with self.assertRaises(ReviewHandoffIgnoreRequired) as failure:
                read_issued()
            self.assertTrue(failure.exception.observed)

    def test_native_read_errors_survive_operational_and_core_sqlite_openers(self):
        self.assertEqual(self.run_worker(ReviewerPeer(self.root, {A: NEGATIVE, B: NEGATIVE})), ("ok", "ok"))
        (self.root / self.originals[1]).unlink()
        core = self.root / "core.sqlite"
        with closing(sqlite3.connect(core)) as connection:
            connection.execute("CREATE TABLE sample (value INTEGER)")

        def observe_core():
            with require_ignored_report_paths(require_file_reads=True), closing(connect_readonly(core)):
                pass

        def read_issued():
            return issued_change_reviewers(self.root, self.scope, self.progress)

        for method, path in (("stat", core), ("lstat", core.with_name(core.name + "-wal"))):
            inspect = getattr(Path, method)

            def inspect_unavailable(candidate, *args, **kwargs):
                if candidate == path:
                    raise PermissionError(13, "fixture inaccessible", str(path), 32)
                return inspect(candidate, *args, **kwargs)

            with self.subTest(method=method), mock.patch.object(Path, method, inspect_unavailable):
                with self.assertRaises(ReviewHandoffFileReadUnavailable):
                    observe_core()

        for module, path, observe in ((sqlite_connection, core, observe_core),
                                      (review_wait_repository, self.collection.path, read_issued)):
            connect = module.connect_traced
            for code in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_IOERR_READ, sqlite3.SQLITE_NOTADB):
                def read_native(database, *args, **kwargs):
                    if kwargs["file_guard_path"] == path and kwargs["access"] == "readonly":
                        error = sqlite3.OperationalError("fixture native failure")
                        error.sqlite_errorcode = code
                        raise error
                    return connect(database, *args, **kwargs)

                with self.subTest(path=path.name, code=code), mock.patch.object(module, "connect_traced", read_native):
                    if code != sqlite3.SQLITE_NOTADB:
                        with self.assertRaises(ReviewHandoffFileReadUnavailable):
                            observe()
                    elif path == core:
                        with self.assertRaises(StorageError) as failure:
                            observe()
                        self.assertEqual(failure.exception.code, "internal_error")
                    else:
                        self.assertEqual(observe(), set())
        observe_core()
        self.assertEqual(read_issued(), {A})

    def test_initial_notices_distinguish_ignore_denial_and_original_loss(self):
        for whole in (True, False):
            for fault in ("ignore denial", "missing sibling", "all originals lost"):
                with self.subTest(whole=whole, fault=fault), ExitStack() as scope:
                    self.check_initial_notice_file_observation(scope.enter_context, whole=whole, fault=fault)

    def test_final_parent_read_rechecks_issued_ignore_and_originals_for_both_notice_forms(self):
        for whole in (True, False):
            for fault in ("unchanged", "ignore loss at final parent read", "original loss at final parent read"):
                with self.subTest(whole=whole, fault=fault), ExitStack() as scope:
                    self.check_initial_notice_file_observation(scope.enter_context, whole=whole, fault=fault)

    def test_delivery_authority_is_rechecked_after_material_reads_for_both_notice_forms(self):
        for whole in (True, False):
            for fault in ("delivery enabled", "delivery withdrawn", "automatic finalization withdrawn",
                          "delivery unavailable", "later choice read unavailable"):
                with self.subTest(whole=whole, fault=fault), ExitStack() as scope:
                    self.check_initial_notice_file_observation(scope.enter_context, whole=whole, fault=fault)

    def test_slot_notice_checks_issued_paths_after_preparation_record_loss(self):
        for fault in ("missing preparation with ignored paths", "missing preparation with ignore loss",
                      "missing preparation with unavailable Git"):
            with self.subTest(fault=fault), ExitStack() as scope:
                self.check_initial_notice_file_observation(scope.enter_context, whole=False, fault=fault)

    def check_initial_notice_file_observation(self, enter_context, *, whole, fault):
        self.prepare_worker_fixture(enter_context)
        progress = self.progress
        offer = replace(progress.offer, auto_finalize=True, commit_message="Finish the reviewed fixture")
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: NEGATIVE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        journal = delegation._journal(self.scope.paths, offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        journal.create_offer(offer)
        state = journal.read()
        for event, value in (("claim", progress.parent_turn), ("accepted", progress.binding),
                             ("publish", progress.binding), ("ready", progress.preparation_id),
                             ("review_results", "ok,ok" if whole else "collection_pending,ok")):
            state = journal.advance(state, event, value)
        if whole:
            state = journal.advance(state, "finalization_result", "finalization_unavailable")
        occurrence = (offer.parent_id, offer.basis.task_id, offer.basis.target_generation)
        prep_path = self.scope.paths.review_preparation_store(*occurrence)
        intent_path = self.scope.paths.review_finalization_store(*occurrence)
        intent = FinalizationRecord(dict(offer.handoff_basis(), version=1, task_status="in_progress",
            artifact_manifest_id=self.prep.basis["artifact_manifest_id"]), self.prep.packet_path, self.prep.packet_digest,
            self.originals, offer.branch, commit_message=offer.commit_message)
        with FinalizationRepository(intent_path).serial(initial=intent):
            pass
        packet = self.root / self.prep.packet_path
        first, second = (self.root / path for path in self.originals)
        if fault in ("individual original", "missing sibling", "all originals lost"):
            first.unlink()
        if fault == "issued collection":
            second.unlink()
        if fault == "all originals lost":
            second.write_bytes(NEGATIVE + b" ")

        worker = enter_context(closing(delegation.DelegatedVerification(
            compatible=lambda: True, launch_matches=lambda *_: True)))
        metadata = {"threadId": offer.parent_id, "turnId": progress.parent_turn}
        host = DelegatedVerificationHost(metadata=metadata, codex_home=self.root, confirmed_timezone="UTC",
                                         timezone_source="host_os", command=["offline-peer"])
        with mock.patch.object(host, "read_parent", return_value=ChildTurn(
                offer.parent_id, progress.parent_turn, "inProgress", "active")):
            host.require_active_parent()
        parent = ChildTurn(offer.parent_id, progress.parent_turn, "completed", "idle")
        task = dict(task={"status": "in_progress", "title": "Original notice Task"}, events=[], latest_checkpoint=None,
                    verification_evidence={}, review_evidence={"current_receipts": [], "current_findings": []})
        notice_scope = SimpleNamespace(paths=self.scope.paths, target=SimpleNamespace(canonical_fixed=False))
        observed = []
        backoffs = []
        sent = []
        boundary = "initial"
        open_file = os.open
        inspect_file = Path.lstat
        read_bounded = files.read_bounded
        run_git = subprocess.run
        ignore_file = self.root / ".gitignore"
        parent_reads = 0
        policy_fault = fault in {"delivery enabled", "delivery withdrawn", "automatic finalization withdrawn",
                                 "delivery unavailable", "later choice read unavailable"}
        material_parent_reads = []
        late_choice_reads = {}
        late_choice_parent = None
        issued_paths_without_preparation = fault in {"missing preparation with ignored paths",
                                                     "missing preparation with ignore loss",
                                                     "missing preparation with unavailable Git"}
        issued_path_checks = []
        choice_root = self.root / "notice-skill"
        choices_file = choice_root / setup_feature_config.CHOICES_PATH
        choices_file.parent.mkdir(parents=True)
        read_choice_file = setup_feature_config.read

        def save_choices(**choices):
            choices_file.write_bytes(setup_feature_config.encode({"schema_version": 1, "choices": choices}))

        save_choices(review_wait=True)

        def read_notice_choices(_path, _root):
            if late_choice_parent == parent_reads:
                count = late_choice_reads.get(parent_reads, 0) + 1
                late_choice_reads[parent_reads] = count
                unavailable_at = {"delivery unavailable": 1, "later choice read unavailable": 2}.get(fault)
                if parent_reads == 2 and count == unavailable_at:
                    raise OSError("fixture notice settings temporarily unavailable")
            return read_choice_file(choices_file, choice_root)

        binding_scope = SimpleNamespace(target=SimpleNamespace(
            project=SimpleNamespace(project_id=offer.basis.project_id), binding_path_hash=offer.project_path_hash,
            binding_generation=offer.project_binding_generation))

        def observe_scope(_repo, *, writing):
            return binding_scope if writing else self.scope

        def admitted():
            return worker._delivery_enabled(self.root, offer) if policy_fault else True

        def observe_parent():
            nonlocal parent_reads
            parent_reads += 1
            if parent_reads == 2:
                if fault in {"ignore loss at final parent read", "missing preparation with ignore loss"}:
                    ignore_file.write_text(f"/.taskgov/\n/reviews/*\n!/{self.originals[1]}\n", encoding="utf-8")
                elif fault == "original loss at final parent read":
                    first.unlink()
                    second.unlink()
            return parent

        selected = {"initial Packet": (packet, "initial"), "group Packet": (packet, "group"),
                    "group original": (first, "group"), "individual original": (second, "single"),
                    "issued original": (first, "issued"), "ignore denial": (first, "group")}.get(fault)
        pending_basis = {"basis preparation": prep_path, "basis intent": intent_path}.get(fault)
        rejected_basis = (prep_path if issued_paths_without_preparation else
                          {"missing preparation": prep_path, "invalid intent": intent_path}.get(fault))
        confirm_basis = worker._finalization_delivery_current

        def observe_git(argv, *args, **kwargs):
            if (issued_paths_without_preparation and "check-ignore" in argv and "--stdin" in argv
                    and kwargs.get("input", b"").startswith(self.prep.packet_path.encode("utf-8") + b"\0")):
                expected_paths = (self.prep.packet_path, *self.originals)
                self.assertEqual(kwargs["input"], b"\0".join(item.encode("utf-8") for item in expected_paths) + b"\0")
                self.assertFalse(prep_path.exists())
                issued_path_checks.append(parent_reads)
                if fault == "missing preparation with unavailable Git" and len(issued_path_checks) == 1:
                    raise subprocess.TimeoutExpired("git check-ignore", 2)
            return run_git(argv, *args, **kwargs)

        def read_observed(path, *args, **kwargs):
            nonlocal late_choice_parent
            if (policy_fault and path == (packet if whole else first)
                    and (not material_parent_reads or material_parent_reads[-1] != parent_reads)):
                material_parent_reads.append(parent_reads)
                late_choice_parent = parent_reads
                if len(material_parent_reads) == 1:
                    if fault == "delivery withdrawn":
                        save_choices(review_wait=False, automatic_finalization=True)
                    elif fault == "automatic finalization withdrawn":
                        save_choices(review_wait=True, automatic_finalization=False)
            return read_bounded(path, *args, **kwargs)

        def open_observed(path, *args, **kwargs):
            if (path, boundary) == selected and not observed:
                observed.append(boundary)
                if fault == "ignore denial":
                    ignore_file.write_text(f"/.taskgov/\n/reviews/*\n!/{self.originals[1]}\n", encoding="utf-8")
                raise PermissionError(13, "fixture sharing violation", str(path), 32)
            return open_file(path, *args, **kwargs)

        def inspect_observed(path, *args, **kwargs):
            if fault == "issued collection" and boundary == "issued" and path == self.collection.path and len(observed) < 3:
                observed.append(boundary)
                raise PermissionError(13, "fixture sharing violation", str(path), 32)
            if path == pending_basis and boundary == "basis" and not observed:
                observed.append(boundary)
                raise PermissionError(13, "fixture sharing violation", str(path), 32)
            return inspect_file(path, *args, **kwargs)

        def at_boundary(kind, read):
            def observe(*args, **kwargs):
                nonlocal boundary
                previous, boundary = boundary, kind
                try:
                    return read(*args, **kwargs)
                finally:
                    boundary = previous
            return observe

        @contextmanager
        def observe_delivery_basis(*args, **kwargs):
            nonlocal boundary
            previous, boundary = boundary, "basis"
            if rejected_basis is not None:
                observed.append(boundary)
                retained = rejected_basis.rename(rejected_basis.with_suffix(".retained"))
                if fault == "invalid intent":
                    rejected_basis.write_bytes(b"invalid SQLite database")
            try:
                with confirm_basis(*args, **kwargs) as current:
                    yield current
            finally:
                boundary = previous
                if rejected_basis is not None:
                    retained.replace(rejected_basis)

        def wait_without_lease(_):
            nonlocal late_choice_parent
            self.assertEqual(backoffs, [])
            backoffs.append(True)
            lock = delegation.ParentDispatchRepository(self.scope.paths.review_wait_dispatch_store(offer.parent_id))
            with lock.serial():
                self.assertEqual(journal.read(), state)
                self.assertEqual(sent, [])
                if policy_fault:
                    self.assertIn(fault, ("delivery unavailable", "later choice read unavailable"))
                    self.assertFalse(host.has_attempted_notice(offer.notification_id))
                    with closing(sqlite3.connect(self.collection.path, timeout=0, isolation_level=None)) as writer:
                        writer.execute("BEGIN EXCLUSIVE")
                        writer.rollback()
                    late_choice_parent = None
                else:
                    self.assertIsNone(host._notice_id)
            return False

        def send(probe):
            self.assertEqual(journal.read().phase, "dispatching")
            sent.append(host._direct_prompt(probe))
            return "accepted"

        with (mock.patch.object(delegation, "resolve", side_effect=observe_scope),
              mock.patch.object(setup_feature_config, "read", side_effect=read_notice_choices),
              mock.patch.object(review_finalization, "resolve", return_value=self.scope),
              mock.patch.object(review_finalization.Core, "read", return_value=task),
              mock.patch.object(review_finalization.Finalizer, "_match"),
              mock.patch.object(review_finalization, "require_intent_subject"),
              mock.patch.object(review_finalization, "reported_review_evidence", return_value=([], [])),
              mock.patch.object(review_finalization, "notification_basis_for_dispatch", return_value=nullcontext(True)),
              mock.patch.object(host, "read_parent", side_effect=observe_parent),
              mock.patch.object(host, "send_direct_probe", side_effect=send),
              mock.patch.object(host, "observe_receipt", return_value=str(uuid4())),
              mock.patch.object(worker._closed, "wait", side_effect=wait_without_lease) as wait):
            seed = worker._finalization_report(self.root, self.scope, state, for_delivery=True)
            self.assertEqual(seed["observed_registered_receipt_ids"], [])
            with (mock.patch.object(files, "read_bounded", side_effect=read_observed),
                  mock.patch.object(files.os, "open", side_effect=open_observed),
                  mock.patch.object(files.subprocess, "run", side_effect=observe_git),
                  mock.patch.object(Path, "lstat", inspect_observed),
                  mock.patch.object(review_handoff_originals, "read_original_batch", at_boundary(
                      "group", review_handoff_originals.read_original_batch)),
                  mock.patch.object(review_handoff_originals, "read_original", at_boundary(
                      "single", review_handoff_originals.read_original)),
                  mock.patch.object(worker_review, "issued_change_reviewers", at_boundary(
                      "issued", worker_review.issued_change_reviewers)),
                  mock.patch.object(worker, "_finalization_delivery_current", observe_delivery_basis)):
                if whole:
                    worker._notify_finalization(self.root, notice_scope, journal, host, state, seed, admitted=admitted,
                        refresh=lambda: worker._finalization_report(self.root, self.scope, state, for_delivery=True),
                        confirm_basis=lambda status: worker._finalization_delivery_current(self.scope, state, status),
                        on_receipt=lambda _: None,
                        issued_reviewers=lambda report: worker._issued_change_reviewers(self.root, self.scope, state, report))
                else:
                    worker._notify(self.scope.paths, journal, host, state, admitted=admitted,
                        repair_guidance=lambda: worker._observe_slot_repair_guidance(self.root, notice_scope, state))
        if issued_paths_without_preparation:
            expected = [2, 4] if fault == "missing preparation with unavailable Git" else [2]
            outcome = f"phase={journal.read().phase}, sends={len(sent)}, backoffs={wait.call_count}"
            self.assertEqual(issued_path_checks, expected, outcome)
            self.assertEqual(wait.call_count, int(fault == "missing preparation with unavailable Git"))
            if fault == "missing preparation with ignore loss":
                self.assertEqual(len(sent), 0)
                self.assertEqual(journal.read(), state)
            else:
                body, = sent
                self.assertNotIn(REPAIR_GUIDANCE, body)
                self.assertEqual(journal.read().phase, "received")
            return
        if policy_fault:
            transient = fault in {"delivery unavailable", "later choice read unavailable"}
            expected_reads = [2, 4] if transient else [2]
            self.assertEqual(material_parent_reads, expected_reads)
            outcome = f"phase={journal.read().phase}, sends={len(sent)}, backoffs={wait.call_count}"
            # Permission is qualified after reading material and again at the
            # final dispatch boundary. The slot form also checks repair policy.
            final_reads = 2 if whole else 3
            expected_counts = {2: 1} if fault == "delivery withdrawn" else {2: final_reads}
            if transient:
                expected_counts = {2: 1 if fault == "delivery unavailable" else 2, 4: final_reads}
            self.assertEqual(late_choice_reads, expected_counts, outcome)
            self.assertEqual(wait.call_count, int(transient))
            if fault in {"delivery withdrawn", "automatic finalization withdrawn"}:
                self.assertEqual(sent, [])
                self.assertEqual(journal.read(), state)
            else:
                self.assertEqual(len(sent), 1)
                self.assertEqual(journal.read().phase, "received")
            return
        if fault in {"ignore denial", "ignore loss at final parent read"} or whole and rejected_basis is not None:
            self.assertEqual(observed, ["group"] if fault == "ignore denial" else ["basis"] if rejected_basis else [])
            self.assertEqual(sent, [])
            self.assertEqual(journal.read(), state)
            wait.assert_not_called()
            return
        if fault in ("missing sibling", "all originals lost", "unchanged", "original loss at final parent read") or rejected_basis is not None:
            self.assertEqual(observed, ["basis"] if rejected_basis is not None else [])
            wait.assert_not_called()
        else:
            self.assertEqual(len(observed), 3 if fault == "issued collection" else 1)
            wait.assert_called_once()
        body, = sent
        self.assertEqual(REPAIR_GUIDANCE in body,
                         fault not in ("all originals lost", "original loss at final parent read") and rejected_basis is None)
        self.assertEqual(journal.read().phase, "received")

    def test_initial_notice_distinguishes_unavailable_issued_material_from_missing_original(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: NEGATIVE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        first, second = (self.root / path for path in self.originals)
        second.unlink()
        report = dict(reviews={"current_receipts": []}, observed_registered_receipt_ids=[],
            stages={"registration": "not_started"}, task_status="in_progress", originals=[
                dict(status="available", review=dict(reviewer=reviewer, kind="independent", verdict="changes_requested"))
                for reviewer in (A, B)])
        worker = delegation.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(worker.close)
        self.enterContext(mock.patch.object(worker, "_finalization_report", return_value=report))
        self.enterContext(mock.patch.object(worker, "_finalization_delivery_current", side_effect=lambda *_, **__: nullcontext(True)))

        def observe():
            return worker._slot_repair_guidance(self.root, self.scope, self.progress)

        read = files.read_bounded
        sharing_errors = []

        def read_after_sharing_violation(path, limit):
            if path == first and not sharing_errors:
                error = PermissionError(13, "fixture sharing violation", str(path), 32)
                sharing_errors.append(error)
                raise error
            return read(path, limit)

        with mock.patch.object(files, "read_bounded", side_effect=read_after_sharing_violation):
            with self.subTest(boundary="physical original"):
                with self.assertRaises(delegation._FinalizationReadPending):
                    observe()
                self.assertIs(observe(), True)
        self.assertEqual(len(sharing_errors), 1)
        self.assertEqual(first.read_bytes(), NEGATIVE)

        def observe_git_material(admission, entries):
            admission._packet()
            admission._material(entries[0][1])

        execution = self.prep.basis
        snapshot = SimpleNamespace(base_revision=execution["target_base_revision"], fingerprint=execution["target_value"])
        git_errors = []

        def capture_after_unavailable(_repo):
            if not git_errors:
                error = git_snapshot.GitSnapshotUnavailable("invalid_review_evidence", "fixture Git read unavailable",
                                                            "review_target_value")
                git_errors.append(error)
                raise record_unavailable_git_read(error)
            return snapshot

        with (mock.patch.object(_CollectionAdmission, "_observe", new=observe_git_material),
              mock.patch.object(git_snapshot, "capture_git_snapshot", side_effect=capture_after_unavailable)):
            with self.subTest(boundary="Git target"):
                with self.assertRaises(delegation._FinalizationReadPending):
                    observe()
                self.assertIs(observe(), True)
        self.assertEqual(len(git_errors), 1)
        self.assertEqual(first.read_bytes(), NEGATIVE)
        first.unlink()
        self.assertIs(observe(), False)

        first.write_bytes(NEGATIVE)
        second.write_bytes(NEGATIVE)
        (self.root / ".gitignore").write_text(f"/.taskgov/\n/reviews/*\n!/{self.originals[1]}\n", encoding="utf-8")
        git_errors.clear()
        with (mock.patch.object(_CollectionAdmission, "_observe", new=observe_git_material),
              mock.patch.object(git_snapshot, "capture_git_snapshot", side_effect=capture_after_unavailable)):
            self.assertIsNone(observe())  # The fallback proved ignore refusal despite the earlier unanswered Git read.
        self.assertEqual(len(git_errors), 1)

    def test_contention_loading_slots_before_dispatch_resumes_the_unused_assignments(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        with closing(sqlite3.connect(self.collection.path, timeout=0)) as reader:
            reader.execute("BEGIN EXCLUSIVE")
            delays = []
            def release(delay):
                delays.append(delay)
                self.assertEqual((peer.created, peer.sent), ([], []))
                if len(delays) == 4:
                    reader.rollback()
            self.stop.wait.side_effect = release
            with mock.patch.object(CollectionRepository, "_connection_timeout", 0):
                self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual(len(delays), 4)
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))
        self.assertEqual([slot.turn_id for slot in self.launch.read_observation().slots], [TURN1, TURN2])

    def test_busy_before_save_rechecks_original_slots_after_the_writer_releases(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        with ExitStack() as holding:
            holding.enter_context(self.collection.serial())
            def release(_):
                self.assertTrue(all(row["binding"] is None for row in self.collection.read()))
                self.assertTrue(all(not (self.root / path).exists() for path in self.originals))
                holding.close()
            self.stop.wait.side_effect = release
            with mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive) as publish:
                self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.stop.wait.assert_called_once()
        self.assertEqual([call.args[0] for call in publish.call_args_list],
                         [self.root / path for path in self.originals])
        self.assertEqual([record["attempts"][0]["source_identity"]["turn_id"] for record in self.collection.read()],
                         [TURN1, TURN2])
        self.assertEqual([reviewer for reviewer, _ in peer.created], [A, B])
        self.assertEqual([reviewer for reviewer, _ in peer.sent], [A, B])

    def test_sqlite_reader_blocks_binding_commit_then_same_turn_publishes_once(self):
        self.check_binding_contention("BEGIN", "writer_busy")

    def test_core_read_busy_after_answer_observation_recovers_the_same_two_originals(self):
        self.check_core_read_contention(at_readback=False)

    def test_core_read_busy_confirming_saved_original_does_not_reobserve_its_host_or_rewrite_it(self):
        self.check_core_read_contention(at_readback=True)

    def check_core_read_contention(self, *, at_readback):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        target = initialized_target(self.root)
        seen = []

        def observe(admission, entries):
            if peer.finished == [A] and not seen:
                attempts = self.collection.read()[0]["attempts"]
                saved = any((attempt["publication"] or {}).get("state") == "saved" for attempt in attempts)
                if saved != at_readback:
                    return admission._packet()
                with closing(sqlite3.connect(target.db_path)) as writer:
                    writer.execute("BEGIN EXCLUSIVE")
                    with self.assertRaises(StorageError) as failure:
                        storage.connect_initialized_readonly(target, operation_local=True)
                exc = failure.exception
                self.assertEqual((exc.code, exc.__cause__.sqlite_errorcode), ("database_busy", sqlite3.SQLITE_BUSY))
                self.assertTrue(is_repository_contention(exc))
                self.assertFalse(is_repository_contention(storage.operational_sqlite_error(
                    exc.__cause__, fallback_message="write unavailable")))
                self.assertFalse(is_repository_contention(storage.operational_sqlite_error(
                    sqlite3.OperationalError("database is locked"), fallback_message="read unavailable",
                    readonly=True)))
                seen.append(peer.finished[:])
                raise exc
            if seen:
                with closing(storage.connect_initialized_readonly(target, operation_local=True)):
                    pass
            return admission._packet()

        with (mock.patch.object(_CollectionAdmission, "_observe", observe),
              mock.patch.object(storage, "connect_readonly", side_effect=lambda path: connect_readonly(path, timeout=0)),
              mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive) as publish):
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
            before = list(peer.finished)
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
            self.assertEqual(peer.finished, before)
            self.assertEqual(before, [A, B] if at_readback else [A, B, A])
            paths = self.originals if at_readback else reversed(self.originals)
            self.assertEqual([call.args[0] for call in publish.call_args_list],
                             [self.root / path for path in paths])
        self.assertEqual(seen, [[A]])
        self.assertEqual([(self.root / path).read_bytes() for path in self.originals], [NEGATIVE, UNABLE])
        self.assertEqual([row["attempts"][0]["source_identity"]["turn_id"] for row in self.collection.read()],
                         [TURN1, TURN2])
        self.assertEqual([thread for thread, _ in peer.created], [A, B])
        self.assertEqual([thread for thread, _ in peer.sent], [A, B])

    def test_sqlite_exclusive_lock_defers_the_binding_observation_until_release(self):
        self.check_binding_contention("BEGIN EXCLUSIVE", "observation_busy")

    def permission_with_one_core_lock(self, when=lambda: True):
        target = initialized_target(self.root)
        observations = []

        def permitted():
            if not when():
                return True
            with ExitStack() as stack:
                if not observations:
                    writer = stack.enter_context(closing(sqlite3.connect(target.db_path)))
                    writer.execute("BEGIN EXCLUSIVE")
                try:
                    reader = stack.enter_context(closing(storage.connect_initialized_readonly(target, operation_local=True)))
                    reader.execute("SELECT 1").fetchone()
                except StorageError as exc:
                    observations.append((exc.code, exc.__cause__.sqlite_errorcode))
                    # The project permission adapter turns the unreadable binding into a denial.
                    return False
                observations.append("allowed")
                return True

        return permitted, observations

    def test_notified_frozen_original_survives_core_lock_during_readback_permission(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        advance = journal.advance
        def interrupted(before, event, value):
            if event == "review_settled":
                raise RepositoryError("state_unreadable")
            return advance(before, event, value)
        with mock.patch.object(journal, "advance", side_effect=interrupted):
            self.work_on_notification(worker, journal, parent)
        notified = journal.read()
        self.assertEqual((notified.phase, notified.review_results, notified.settled_results),
                         ("received", ("in_progress", "launch_unknown"), ()))
        self.assertEqual((self.root / self.originals[0]).read_bytes(), NEGATIVE)
        original_record = self.collection.read()[0]
        self.assertEqual(original_record["tracking_state"], "frozen")
        readback = CollectionService.readback_item
        reading_original = Event()
        def at_readback(service, slot):
            reading_original.set()
            try:
                return readback(service, slot)
            finally:
                reading_original.clear()
        permitted, observations = self.permission_with_one_core_lock(when=reading_original.is_set)
        worker._handoff_enabled.side_effect = lambda *_: permitted()
        old_reads = peer.reads[:]
        with mock.patch.object(CollectionService, "readback_item", at_readback):
            self.work_on_notification(worker, journal, parent)
            self.assertEqual(journal.read(), notified)
            self.work_on_notification(worker, journal, parent)
        self.assertEqual(journal.read().settled_results, ("ok", "launch_unknown"))
        self.assertEqual(observations[0], ("database_busy", sqlite3.SQLITE_BUSY))
        self.assertIn("allowed", observations[1:])
        self.assertEqual(self.collection.read()[0], original_record)
        self.assertEqual((peer.reads, peer.finished, publish.call_count), (old_reads, [A], 1))
        self.assertEqual(([who for who, _ in peer.created], [who for who, _ in peer.sent]), ([A, B], [A, B]))
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def stop_after_bound_slot(self, peer, number):
        stopped = Event()
        advance = WorkerReviewRepository.advance
        def record(repository, before, slot, event, value=None):
            saved = advance(repository, before, slot, event, value)
            if slot == number and event == "turn_started":
                stopped.set()
            return saved
        with mock.patch.object(WorkerReviewRepository, "advance", record):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True, stop=stopped,
                                 require_preparation=lambda: None, on_attention=self.fail)
        self.assertIsNone(result)
        self.assertTrue(stopped.is_set())
        self.assertEqual(tuple(slot.phase for slot in self.launch.read_observation().slots),
                         ("bound",) * number + ("issued",) * (2 - number))

    def test_ready_restart_recovers_both_sent_turns_after_core_lock_before_host_open(self):
        self.check_ready_restart_after_core_lock(sent=2)

    def test_ready_restart_with_unused_slot_only_issues_that_slot_after_core_lock(self):
        self.check_ready_restart_after_core_lock(sent=1)

    def check_ready_restart_after_core_lock(self, *, sent):
        worker, journal, parent, peer, publish = self.pending_notification()
        peer.delay_first = False
        peer.lose_reply = None
        self.stop_after_bound_slot(peer, sent)
        self.assertEqual(journal.read(), self.progress)
        launch = self.launch.read_observation()
        before = peer.reads[:]
        permitted, observations = self.permission_with_one_core_lock()
        def review(*args, **kwargs):
            kwargs["permitted"] = permitted
            return run_reviews(*args, **kwargs)
        with mock.patch("task_governance_tool.worker_review.run_reviews", side_effect=review):
            self.work_on_notification(worker, journal, parent)
            if sent == 2:
                self.assertEqual(journal.read().review_results, ("collection_pending", "collection_pending"))
                self.assertEqual((peer.reads, publish.call_count), (before, 0))
                self.work_on_notification(worker, journal, parent)
        self.assertEqual(journal.read().status, "answers_ready")
        self.assertEqual(observations[0], ("database_busy", sqlite3.SQLITE_BUSY))
        self.assertIn("allowed", observations[1:])
        self.assertEqual(([who for who, _ in peer.created], [who for who, _ in peer.sent]), ([A, B], [A, B]))
        self.assertEqual(self.launch.read_observation().slots[:sent], launch.slots[:sent])
        self.assertEqual([r["attempts"][0]["source_identity"]["turn_id"] for r in self.collection.read()],
                         [TURN1, TURN2])
        self.assertEqual([call.args[0] for call in publish.call_args_list], [self.root / p for p in self.originals])
        self.assertEqual([(self.root / p).read_bytes() for p in self.originals], [NEGATIVE, UNABLE])

    def test_ready_restart_after_confirmed_opt_out_does_not_open_host_for_bound_turns(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        self.stop_after_bound_slot(peer, 2)
        before = self.launch.read_observation()
        with (mock.patch.object(peer, "open_reviewers") as opened,
              mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive) as published):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: False, stop=self.stop,
                                 read_permitted=lambda: True, require_preparation=self.fail)
        self.assertEqual(result, ("unavailable", "unavailable"))
        self.assertEqual(self.launch.read_observation(), before)
        opened.assert_not_called()
        published.assert_not_called()

    def test_core_lock_during_collection_permission_recheck_keeps_turn_for_reentry(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        target = initialized_target(self.root)
        exchange = peer.exchange
        missed = []
        permission_busy = []
        retrying = Event()
        initial_timeouts = []

        def unavailable_once(method, params):
            if (not missed and method == "thread/turns/list" and params["threadId"] == A
                    and params["itemsView"] == "full"):
                missed.append(A)
                raise TimeoutError()
            return exchange(method, params)

        def permitted():
            # The project-permission boundary sanitizes a missing observation.
            if not initial_timeouts:
                with closing(connect_readonly(target.db_path)) as reader:
                    initial_timeouts.append(reader.execute("PRAGMA busy_timeout").fetchone()[0])
            if retrying.is_set() and not permission_busy:
                with closing(sqlite3.connect(target.db_path)) as writer:
                    writer.execute("BEGIN EXCLUSIVE")
                    try:
                        with closing(storage.connect_initialized_readonly(target, operation_local=True)):
                            pass
                    except StorageError as exc:
                        permission_busy.append(exc.code)
                        return False
            return True

        # B can finish its original admission before the next full permission check for A.
        with (mock.patch.object(peer, "exchange", side_effect=unavailable_once),
              mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive) as publish):
            self.stop.wait.side_effect = lambda _: retrying.set()
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=permitted,
                                 read_permitted=lambda: True, stop=self.stop, require_preparation=lambda: None)
            self.assertEqual(result, ("collection_pending", "ok"))
            notified = self.progress.advance("review_results", ",".join(result))
            self.assertTrue(notified.has_running_reviews())
            self.assertEqual(run_reviews(self.root, self.scope, notified, peer, permitted=permitted,
                                         read_permitted=lambda: True, stop=self.stop,
                                         require_preparation=lambda: None), ("ok", "ok"))
            self.assertEqual([call.args[0] for call in publish.call_args_list],
                             [self.root / self.originals[1], self.root / self.originals[0]])
        self.assertGreater(initial_timeouts[0], 0)
        self.assertEqual(permission_busy, ["database_busy"])
        self.assertEqual([thread for thread, _ in peer.created], [A, B])
        self.assertEqual([thread for thread, _ in peer.sent], [A, B])

    def check_binding_contention(self, begin, expected):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        blocked = []
        bind = CollectionService.bind
        def first_binding(service, number, binding):
            if number != 1 or blocked:
                return bind(service, number, binding)
            with closing(sqlite3.connect(self.collection.path, timeout=0)) as reader:
                reader.execute(begin)
                reader.execute("SELECT record_json FROM slots").fetchall()
                try:
                    return bind(service, number, binding)
                except RepositoryError as exc:
                    blocked.append(exc.code)
                    record = json.loads(reader.execute("SELECT record_json FROM slots WHERE slot=1").fetchone()[0])
                    self.assertIsNone(record["binding"])
                    self.assertFalse((self.root / self.originals[0]).exists())
                    raise
        with (mock.patch.object(CollectionRepository, "_connection_timeout", 0),
              mock.patch.object(CollectionService, "bind", first_binding),
              mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive) as publish):
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual(blocked, [expected])
        self.assertEqual([call.args[0] for call in publish.call_args_list],
                         [self.root / self.originals[1], self.root / self.originals[0]])
        self.assertEqual([row["attempts"][0]["source_identity"]["turn_id"] for row in self.collection.read()],
                         [TURN1, TURN2])
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))

    def test_sqlite_reader_after_file_creation_never_replays_the_publication(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        create = files.write_exclusive
        with closing(sqlite3.connect(self.collection.path, timeout=0)) as reader:
            def create_then_block(path, raw):
                create(path, raw)
                if path == self.root / self.originals[0]:
                    reader.execute("BEGIN")
                    reader.execute("SELECT record_json FROM slots").fetchall()
            self.stop.wait.side_effect = lambda _: reader.rollback()
            with (mock.patch.object(CollectionRepository, "_connection_timeout", 0),
                  mock.patch.object(files, "write_exclusive", side_effect=create_then_block) as publish):
                self.assertEqual(self.run_worker(peer), ("save_unknown", "ok"))
                before = self.collection.read()
                peer.offline = True
                self.assertEqual(self.run_worker(peer), ("save_unknown", "ok"))
                self.assertEqual([call.args[0] for call in publish.call_args_list],
                                 [self.root / path for path in self.originals])
        self.assertEqual(self.collection.read(), before)
        self.assertEqual(before[0]["attempts"][0]["publication"]["state"], "intent")
        self.assertEqual((self.root / self.originals[0]).read_bytes(), NEGATIVE)
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))

    def test_temporary_history_read_failure_recovers_one_turn_and_keeps_completed_sibling(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        exchange = peer.exchange
        unavailable = []
        def first_full_read(method, params):
            if (method == "thread/turns/list" and params["threadId"] == A
                    and params["itemsView"] == "full" and not unavailable):
                unavailable.append(A)
                raise TimeoutError("history read timed out")
            return exchange(method, params)
        with mock.patch.object(peer, "exchange", side_effect=first_full_read):
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual(unavailable, [A])
        self.assertEqual(peer.finished, [B, A])
        self.assertEqual([reviewer for reviewer, _ in peer.sent], [A, B])
        self.assertEqual([(self.root / path).read_bytes() for path in self.originals], [NEGATIVE, UNABLE])

    def test_received_collection_notice_resumes_the_bound_turn_on_parent_replay(self):
        self.assert_collection_resumes("accepted", str(uuid4()))

    def test_unknown_notice_allows_finalizer_input_and_late_receipt_without_resend(self):
        self.assert_collection_resumes("unknown", None)

    def test_sibling_is_collected_before_the_late_parent_receipt_without_replay(self):
        self.check_sibling_while_receipt_unavailable(receipt_recovers=True)

    def test_sibling_is_collected_while_the_notification_and_receipt_remain_uncertain(self):
        self.check_sibling_while_receipt_unavailable(receipt_recovers=False)

    def test_guided_slot_receipt_reuses_the_actual_attempted_body_in_the_sending_host(self):
        from tests.test_review_wait_host import dispatch_result
        from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
        from task_governance_tool.review_wait_runtime.review_wait_host import PublicMcpHost

        offer = self.progress.offer
        parent, fence, probe = offer.parent_id, self.progress.parent_turn, offer.notification_id
        journal = self.ready_journal()
        state = journal.advance(journal.read(), "review_results", "ok,format_invalid")
        worker = delegation.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(worker.close)
        host = DelegatedVerificationHost(metadata={"threadId": parent, "turnId": fence}, codex_home=self.root,
            confirmed_timezone="UTC", timezone_source="host_os", command=["offline-peer"])
        with mock.patch.object(host, "read_parent", return_value=ChildTurn(parent, fence, "inProgress", "active")):
            host.require_active_parent()
        receipt = str(uuid4())
        scans = []

        def observe_history(name, arguments, *, timeout):
            self.assertEqual(name, "read_thread")
            if "cursor" in arguments:
                turn = dispatch_result(turn_id=fence)
            else:
                scans.append(journal.read().phase)
                if len(scans) == 1:
                    raise OSError("fixture receipt read unavailable")
                prompt = send.call_args.args[1]["prompt"]
                turn = dispatch_result(turn_id=receipt, cursor="earlier")
                turn["turns"][0]["items"] = [{"type": "functionCallOutput", "namespace": "codex_app",
                    "name": "send_message_to_thread", "output": {"truncated": False, "text": (
                        f"<codex_delegation>\n  <source_thread_id>{parent}</source_thread_id>\n"
                        f"  <input>{prompt}</input>\n</codex_delegation>")}}]
            turn["thread"].update(id=parent, status={"type": "idle"})
            return turn

        guidance = mock.Mock(return_value=lambda _retained: True)
        with (mock.patch.object(host, "read_parent", return_value=ChildTurn(parent, fence, "completed", "idle")),
              mock.patch.object(PublicMcpHost, "_request", return_value={"content": [], "isError": False}) as send,
              mock.patch.object(host, "_json_call", side_effect=observe_history)):
            worker._notify(self.scope.paths, journal, host, state, admitted=lambda: True, repair_guidance=guidance)
            sent = journal.read()
            self.assertEqual((sent.phase, sent.fence, sent.transport, sent.receipt), ("sent", fence, "accepted", None))
            self.assertIn("修正結果を確かめてから再レビュー", send.call_args.args[1]["prompt"])
            restarted = DelegatedVerificationHost(metadata={"threadId": parent, "turnId": fence}, codex_home=self.root,
                confirmed_timezone="UTC", timezone_source="host_os", command=["offline-peer"])
            with (mock.patch.object(restarted, "read_parent", return_value=ChildTurn(parent, fence, "inProgress", "active")),
                  mock.patch.object(restarted, "observe_receipt") as history):
                restarted.require_active_parent()
                worker._notify(self.scope.paths, journal, restarted, sent, admitted=lambda: True, repair_guidance=guidance)
                history.assert_not_called()
                self.assertEqual(journal.read(), sent)
            worker._notify(self.scope.paths, journal, host, sent, admitted=lambda: True, repair_guidance=guidance)
        self.assertEqual(scans, ["sent", "sent"])
        self.assertEqual((journal.read().phase, journal.read().receipt), ("received", receipt))
        guidance.assert_called_once()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], "send_message_to_thread")

    def pending_notification(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        peer.delay_first = True
        peer.lose_reply = "turn/start"
        offer = self.progress.offer
        journal = self.ready_journal()
        worker = delegation.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(worker.close)
        parent = mock.Mock(parent_thread_id=offer.parent_id)
        parent.open_reviewers.side_effect = peer.open_reviewers
        parent.read_parent.return_value = ChildTurn(offer.parent_id, self.progress.parent_turn, "completed", "idle")
        parent.send_direct_probe.return_value = "accepted"
        parent.observe_receipt.return_value = str(uuid4())
        self.enterContext(mock.patch.object(worker, "_delivery_enabled", return_value=True))
        self.enterContext(mock.patch.object(worker, "_handoff_enabled", return_value=True))
        self.enterContext(mock.patch.object(worker, "_ready_reply", return_value=delegation._reply(self.progress)))
        self.enterContext(mock.patch.object(delegation, "read_choices",
            return_value=(None, {"review_wait": True, "review_answer_collection": True})))
        publish = self.enterContext(mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive))
        return worker, journal, parent, peer, publish

    def work_on_notification(self, worker, journal, parent):
        admission = Future()
        worker._work_owned(self.root, self.scope, journal, parent, self.progress.parent_turn, admission)
        return admission.result(timeout=0)

    def test_slot_ignore_refusal_keeps_send_unused_and_collects_sibling(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        report = {"blocking_code": "handoff_ignore_required", "unavailable": ["bound_finalization_report"]}
        with mock.patch.object(worker, "_finalization_report", return_value=report):
            self.work_on_notification(worker, journal, parent)
        self.assertEqual((journal.read().fence, journal.read().settled_results), (None, ("ok", "launch_unknown")))
        self.assertEqual((peer.finished, publish.call_count), ([A], 1))
        parent.send_direct_probe.assert_not_called()

    def test_slot_report_read_retries_before_send_and_collects_sibling(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        with mock.patch.object(worker, "_finalization_report", side_effect=[
                delegation._FinalizationReadPending(), {"reviews": None}]) as report:
            self.work_on_notification(worker, journal, parent)
        self.assertEqual(report.call_count, 2)
        self.assertEqual((journal.read().phase, journal.read().settled_results), ("received", ("ok", "launch_unknown")))
        self.assertEqual((peer.finished, publish.call_count), ([A], 1))
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def check_sibling_while_receipt_unavailable(self, *, receipt_recovers):
        worker, journal, parent, peer, publish = self.pending_notification()
        offer = self.progress.offer
        transport = "accepted" if receipt_recovers else "unknown"
        if receipt_recovers:
            parent.send_direct_probe.return_value = transport
        else:
            parent.send_direct_probe.side_effect = ConnectionError("send reply lost")
        original = self.root / self.originals[0]
        receipt = str(uuid4())
        snapshots = []
        def observe_receipt(probe, fence, *, deadline):
            saved = journal.read()
            snapshots.append((probe, fence, saved.phase, saved.transport, saved.receipt, saved.review_results,
                              saved.settled_results, original.exists()))
            if receipt_recovers:
                if len(snapshots) == 1:
                    raise delegation.HostAdapterError("host_call_failed", operation="read_thread",
                        boundary_reason="host_response_timeout", termination="confirmed")
                return receipt
            raise TimeoutError("parent receipt read unavailable")
        parent.observe_receipt.side_effect = observe_receipt
        self.assertTrue(self.work_on_notification(worker, journal, parent)["ok"])
        notified = ("in_progress", "launch_unknown")
        settled = ("ok", "launch_unknown")
        prefix = (offer.notification_id, self.progress.parent_turn, "sent", transport, None, notified)
        self.assertEqual(snapshots, [(*prefix, (), False), (*prefix, settled, True)])
        final = journal.read()
        self.assertEqual((final.phase, final.receipt, final.fence, final.transport),
            ("received" if receipt_recovers else "sent", receipt if receipt_recovers else None,
             self.progress.parent_turn, transport))
        self.assertEqual((final.review_results, final.settled_results), (notified, settled))
        self.assertEqual(final.review_issues(), [{"slot": 2, "reason": "launch_unknown"}])
        self.assertEqual(self.collection.read()[0]["attempts"][0]["source_identity"]["turn_id"], TURN1)
        self.assertEqual([call.args[0] for call in publish.call_args_list], [original])
        self.assertEqual(original.read_bytes(), NEGATIVE)
        self.assertFalse((self.root / self.originals[1]).exists())
        self.assertEqual(([who for who, _ in peer.created], [who for who, _ in peer.sent], peer.finished),
                         ([A, B], [A, B], [A]))
        parent.open_reviewers.assert_called_once()
        parent.send_direct_probe.assert_called_once_with(offer.notification_id)

    def test_failed_parent_read_leaves_the_original_collectible_before_one_fresh_dispatch(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        old = parent.read_parent.return_value
        observed = []
        def parent_state():
            saved = journal.read()
            observed.append((saved.phase, saved.settled_results))
            if len(observed) == 1:
                raise delegation.HostAdapterError("host_call_failed", operation="read_thread",
                    boundary_reason="host_response_envelope_invalid", termination="confirmed")
            return old
        parent.read_parent.side_effect = parent_state
        self.work_on_notification(worker, journal, parent)
        settled = ("ok", "launch_unknown")
        self.assertEqual(observed, [("failed", ()), ("failed", settled), ("failed", settled)])
        self.assertEqual(journal.read().phase, "received")
        self.assertEqual(journal.read().review_results, ("in_progress", "launch_unknown"))
        self.assertEqual((self.root / self.originals[0]).read_bytes(), NEGATIVE)
        self.assertEqual((publish.call_count, peer.finished, len(peer.created), len(peer.sent)), (1, [A], 2, 2))
        parent.open_reviewers.assert_called_once()
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def test_unresolved_parent_read_requires_explicit_notification_recovery_after_collection(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        parent.read_parent.side_effect = delegation.HostAdapterError("host_call_failed", operation="read_thread",
            boundary_reason="host_cleanup_unknown", termination="unresolved")
        self.work_on_notification(worker, journal, parent)
        saved = journal.read()
        self.assertEqual((saved.phase, saved.settled_results, saved.fence, saved.transport),
                         ("failed", ("ok", "launch_unknown"), None, None))
        parent.read_parent.assert_called_once()
        parent.send_direct_probe.assert_not_called()
        fresh = mock.Mock(parent_thread_id=self.progress.offer.parent_id)
        fresh.read_parent.return_value = parent.read_parent.return_value
        fresh.send_direct_probe.return_value = "rejected"
        self.work_on_notification(worker, journal, fresh)
        self.assertEqual((journal.read().phase, journal.read().transport, journal.read().settled_results),
                         ("sent", "rejected", saved.settled_results))
        fresh.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)
        fresh.open_reviewers.assert_not_called()
        fresh.observe_receipt.assert_not_called()
        self.assertEqual((publish.call_count, peer.finished, len(peer.sent)), (1, [A], 2))

    def test_parent_read_backoff_allows_sibling_collection_and_bounds_deployment_checks(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        elapsed = 0
        reads, checks = [], []
        def wait(seconds):
            nonlocal elapsed
            elapsed += seconds
        def permitted(*args):
            if journal.read().has_running_reviews():
                checks.append(elapsed)
            return True
        def parent_state():
            reads.append(elapsed)
            if elapsed < 12:
                raise delegation.HostAdapterError("host_call_failed", operation="read_thread",
                    boundary_reason="host_response_timeout", termination="confirmed")
            return parent.read_parent.return_value
        exchange = peer.exchange
        def review(method, params):
            if (method == "thread/turns/list" and params["threadId"] == A and A in dict(peer.sent)
                    and elapsed < 12):
                return dict(data=[dict(id=TURN1, status="inProgress", error=None, items=[],
                                       itemsView=params["itemsView"])], nextCursor=None)
            return exchange(method, params)
        worker._delivery_enabled.side_effect = permitted
        parent.read_parent.side_effect = parent_state
        with (mock.patch.object(delegation, "monotonic", side_effect=lambda: elapsed),
              mock.patch.object(worker._closed, "wait", side_effect=wait),
              mock.patch.object(peer, "exchange", side_effect=review)):
            self.work_on_notification(worker, journal, parent)
        self.assertEqual(checks, [0])
        self.assertEqual(reads, [0, 2, 4, 8, 16, 16])
        self.assertEqual((journal.read().phase, journal.read().settled_results), ("received", ("ok", "launch_unknown")))
        self.assertEqual((publish.call_count, peer.finished), (1, [A]))
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def test_initial_collection_pending_finishes_the_already_started_notification(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        idle = parent.read_parent.return_value
        parent.read_parent.side_effect = [ChildTurn(idle.child_id, idle.turn_id, "inProgress", "active"), idle, idle]
        exchange = peer.exchange
        def unavailable(method, params):
            if method == "thread/turns/list" and params["threadId"] == A and params["itemsView"] == "full":
                raise TimeoutError("answer unavailable")
            return exchange(method, params)
        with mock.patch.object(peer, "exchange", side_effect=unavailable):
            self.work_on_notification(worker, journal, parent)
        saved = journal.read()
        self.assertEqual((saved.phase, saved.review_results, saved.settled_results),
                         ("received", ("in_progress", "launch_unknown"), ()))
        publish.assert_not_called()
        self.work_on_notification(worker, journal, parent)
        self.assertEqual(journal.read().settled_results, ("ok", "launch_unknown"))
        self.assertEqual((publish.call_count, peer.finished, len(peer.sent)), (1, [A], 2))
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def test_recovery_of_unsent_notice_continues_while_assigned_reviewer_is_running(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        stop = Event()
        def interrupt(outcomes):
            journal.advance(self.progress, "review_results", self.progress.encode_results(outcomes))
            stop.set()
        run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True, stop=stop,
                    require_preparation=lambda: None, on_attention=interrupt)
        self.assertEqual(journal.read().phase, "failed")
        self.assertFalse((self.root / self.originals[0]).exists())
        exchange = peer.exchange
        turns = []
        def still_running(method, params):
            if method == "thread/turns/list" and params["threadId"] == A and params["itemsView"] == "notLoaded":
                turns.append(parent.send_direct_probe.called)
                if len(turns) <= 2 and not turns[-1]:
                    return dict(data=[dict(id=TURN1, status="inProgress", error=None, items=[],
                                           itemsView="notLoaded")], nextCursor=None)
            return exchange(method, params)
        with mock.patch.object(peer, "exchange", side_effect=still_running):
            self.work_on_notification(worker, journal, parent)
        self.assertEqual(turns[:2], [False, True])
        self.assertEqual((journal.read().phase, journal.read().settled_results),
                         ("received", ("ok", "launch_unknown")))
        self.assertEqual((publish.call_count, peer.finished, len(peer.created), len(peer.sent)), (1, [A], 2, 2))
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def test_finished_sibling_keeps_the_original_receipt_deadline_and_send_fence(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        elapsed = 0
        def wait(seconds):
            nonlocal elapsed
            elapsed += seconds
            self.assertLessEqual(elapsed, 120)
        seen = []
        def receipt(probe, fence, *, deadline):
            seen.append((probe, fence, deadline))
        parent.observe_receipt.side_effect = receipt
        with (mock.patch.object(delegation, "monotonic", side_effect=lambda: elapsed),
              mock.patch.object(worker._closed, "wait", side_effect=wait)):
            self.work_on_notification(worker, journal, parent)
        prefix = (self.progress.offer.notification_id, self.progress.parent_turn)
        self.assertEqual(set(seen), {(*prefix, 120)})
        self.assertEqual(elapsed, 120)
        saved = journal.read()
        self.assertEqual((saved.phase, saved.transport, saved.receipt, saved.settled_results),
                         ("sent", "accepted", None, ("ok", "launch_unknown")))
        self.assertEqual((publish.call_count, peer.finished, len(peer.sent)), (1, [A], 2))
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def test_mismatched_notice_journal_does_not_settle_a_running_review(self):
        worker, journal, parent, peer, publish = self.pending_notification()
        read = journal.read_observation
        def mismatch():
            saved = read()
            if saved.phase == "received":
                return replace(saved, preparation_id=ident("tg_review_preparation_", 2))
            return saved
        with mock.patch.object(journal, "read_observation", side_effect=mismatch):
            self.work_on_notification(worker, journal, parent)
        saved = journal.read()
        self.assertEqual((saved.phase, saved.review_results, saved.settled_results),
                         ("received", ("in_progress", "launch_unknown"), ()))
        publish.assert_not_called()
        self.work_on_notification(worker, journal, parent)
        self.assertEqual(journal.read().settled_results, ("ok", "launch_unknown"))
        self.assertEqual((publish.call_count, peer.finished, len(peer.sent)), (1, [A], 2))
        parent.send_direct_probe.assert_called_once_with(self.progress.offer.notification_id)

    def ready_journal(self):
        offer = self.progress.offer
        journal = delegation._journal(self.scope.paths, offer.parent_id, offer.basis.task_id,
                                      offer.basis.target_generation)
        journal.create_offer(offer)
        state = journal.advance(journal.read(), "claim", self.progress.parent_turn)
        state = journal.advance(state, "accepted", self.progress.binding)
        state = journal.advance(state, "publish", self.progress.binding)
        self.assertEqual(journal.advance(state, "ready", self.progress.preparation_id), self.progress)
        return journal

    def test_running_slot_retains_its_saved_original_across_reentry_contention(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        peer.delay_first = True
        peer.lose_reply = "turn/start"
        notices = []
        settled = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True, stop=self.stop,
                              require_preparation=lambda: None, on_attention=notices.append)
        self.assertEqual(notices, [("in_progress", "launch_unknown")])
        self.assertEqual(settled, ("ok", "launch_unknown"))
        self.assertEqual((self.root / self.originals[0]).read_bytes(), NEGATIVE)
        self.check_reentry_contention(peer, notices[0], settled, saved_first=True)

    def test_collection_pending_slot_and_saved_sibling_survive_reentry_contention(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        exchange = peer.exchange
        def unavailable(method, params):
            if method == "thread/turns/list" and params["threadId"] == A and params["itemsView"] == "full":
                raise AnswerError("collection_unavailable", reason="transport_unavailable")
            return exchange(method, params)
        with mock.patch.object(peer, "exchange", side_effect=unavailable):
            pending = self.run_worker(peer)
        self.assertEqual(pending, ("collection_pending", "ok"))
        self.assertFalse((self.root / self.originals[0]).exists())
        self.assertEqual((self.root / self.originals[1]).read_bytes(), UNABLE)
        self.check_reentry_contention(peer, pending, ("ok", "ok"), saved_first=False)

    def check_reentry_contention(self, peer, pending, settled, *, saved_first):
        offer = self.progress.offer
        journal = self.ready_journal()
        state = journal.advance(self.progress, "review_results", Progress.encode_results(pending))
        state = journal.advance(state, "dispatch", self.progress.parent_turn)
        state = journal.advance(state, "sent", "accepted")
        notified = journal.advance(state, "received", str(uuid4()))
        parent = mock.Mock(parent_thread_id=offer.parent_id)
        parent.open_reviewers.side_effect = peer.open_reviewers
        worker = delegation.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(worker.close)
        launch = self.launch.read_observation()
        launched = list(peer.created), list(peer.sent)
        reads = list(peer.reads)
        prep_path = self.scope.paths.review_preparation_store(offer.parent_id, offer.basis.task_id,
                                                             offer.basis.target_generation)
        results = []
        def observe_reviews(*args, **kwargs):
            result = run_reviews(*args, **kwargs)
            results.append(result)
            return result
        def replay():
            admission = Future()
            worker._work_owned(self.root, self.scope, journal, parent, notified.receipt, admission)
            self.assertTrue(admission.done())
            return results.pop()
        with (mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(worker, "_handoff_enabled", return_value=True),
              mock.patch.object(delegation, "read_choices",
                                return_value=(None, {"review_wait": True, "review_answer_collection": True})),
              mock.patch("task_governance_tool.worker_review.run_reviews", side_effect=observe_reviews),
              mock.patch.object(Progress, "encode_results", wraps=Progress.encode_results) as encode,
              mock.patch.object(CollectionRepository, "_connection_timeout", 0),
              mock.patch.object(files, "write_exclusive", wraps=files.write_exclusive) as publish):
            for path in (prep_path, self.launch.path, self.collection.path):
                with self.subTest(path=path.name), closing(sqlite3.connect(path)) as locked:
                    locked.execute("BEGIN EXCLUSIVE")
                    for _ in range(2):
                        self.assertEqual(replay(), pending)
                        self.assertEqual(journal.read(), notified)
            if saved_first:
                # The initial preparation read succeeded. Contend only when the
                # saved original is being admitted against the current preparation.
                readbacks = []
                def lock_readback(admission, entries):
                    readbacks.append(admission.root.preparation_id)
                    with closing(sqlite3.connect(prep_path)) as locked:
                        locked.execute("BEGIN EXCLUSIVE")
                        admission._preparation(admission.resolution.paths)
                with mock.patch.object(_CollectionAdmission, "_observe", lock_readback):
                    self.assertEqual(replay(), pending)
                self.assertEqual(readbacks, [self.prep.preparation_id])
            self.assertEqual(peer.reads, reads)
            self.assertEqual(journal.read(), notified)
            encode.assert_not_called()
            publish.assert_not_called()
            self.assertEqual(replay(), settled)
            encode.assert_called_once_with(settled)
            self.assertEqual([call.args[0] for call in publish.call_args_list],
                             [] if saved_first else [self.root / self.originals[0]])
        final = journal.read()
        self.assertEqual(final.settled_results, settled)
        self.assertEqual((final.review_results, final.receipt, final.fence),
                         (pending, notified.receipt, notified.fence))
        self.assertEqual((peer.created, peer.sent), launched)
        self.assertEqual(self.launch.read_observation(), launch)
        self.assertEqual(self.collection.read()[0]["attempts"][0]["source_identity"]["turn_id"], TURN1)
        parent.prepare_failure.assert_not_called()
        parent.send_direct_probe.assert_not_called()
        parent.observe_receipt.assert_not_called()

    def test_corrupt_launch_schema_is_not_recoverable_read_contention(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        pending = self.progress.advance("review_results", "collection_pending,ok")
        with closing(sqlite3.connect(self.launch.path)) as damaged:
            damaged.execute("PRAGMA user_version = 99")
        with mock.patch.object(peer, "open_reviewers") as host:
            result = run_reviews(self.root, self.scope, pending, peer, permitted=lambda: True, stop=self.stop,
                                 require_preparation=self.fail)
        self.assertEqual(result, ("collection_unavailable", "ok"))
        host.assert_not_called()

    def assert_collection_resumes(self, transport, receipt):
        from task_governance_tool.review_answer_handoff import initial_submission
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        offer = self.progress.offer
        journal = self.ready_journal()
        worker = delegation.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(worker.close)
        config = SimpleNamespace(repo=self.root, server_path=self.root / "server", codex_home=self.root, timezone="UTC")
        self.scope.target = SimpleNamespace(project=SimpleNamespace(project_id=offer.basis.project_id),
            binding_path_hash=offer.project_path_hash, binding_generation=offer.project_binding_generation)
        args = dict(task_id=offer.basis.task_id, target_generation=offer.basis.target_generation, attempt_id=offer.attempt_id)
        parent_turn = receipt or str(uuid4())
        parent = mock.Mock(parent_thread_id=offer.parent_id)
        parent.open_reviewers.side_effect = peer.open_reviewers
        parent.read_parent.return_value = ChildTurn(offer.parent_id, self.progress.parent_turn, "completed", "idle")
        parent.send_direct_probe.return_value = transport
        parent.observe_receipt.return_value = receipt
        if receipt is None:
            parent.observe_receipt.side_effect = TimeoutError("receipt observation unavailable")
        exchange = peer.exchange
        outage = True
        def interrupted(method, params):
            if (outage and method == "thread/turns/list" and params["threadId"] == A
                    and params["itemsView"] == "full"):
                raise AnswerError("collection_unavailable", reason="transport_unavailable")
            return exchange(method, params)

        finished = Event()
        run_worker = worker._worker
        notify = worker._notify
        def bounded_notification(*args, **kwargs):
            return notify(*args, **kwargs, timeout=0.2, interval=0.01)

        def counted(*args):
            try:
                return run_worker(*args)
            finally:
                finished.set()

        with (mock.patch.object(delegation, "resolve", return_value=self.scope),
              mock.patch.object(worker, "_handoff_enabled", return_value=True),
              mock.patch.object(worker, "_delivery_enabled", return_value=True),
              mock.patch.object(worker, "_notify", side_effect=bounded_notification),
              mock.patch.object(worker, "_published_preparation", return_value=self.prep.preparation_id),
              mock.patch.object(delegation.runner, "inspect_delegated_verification",
                                return_value=SimpleNamespace(status="passed", preparation_binding=self.progress.binding)),
              mock.patch.object(delegation, "_publication_branch_matches", return_value=True),
              mock.patch.object(delegation, "read_choices",
                  return_value=(None, {"review_wait": True, "review_answer_collection": True})),
              mock.patch.object(peer, "exchange", side_effect=interrupted),
              mock.patch.object(worker, "_worker", side_effect=counted) as replays):
            worker._work_owned(self.root, self.scope, journal, parent, self.progress.parent_turn, Future())
            notified = journal.read()
            self.assertEqual((notified.phase, notified.receipt, notified.review_results),
                             ("received" if receipt else "sent", receipt, ("collection_pending", "ok")))
            expected = [{"slot": 1, "reason": "collection_pending"}]
            self.assertEqual(parent.prepare_failure.call_args.kwargs["review_issues"], expected)
            before = self.launch.read_observation()
            for outage in (True, False):
                finished.clear()
                reply = worker.handle(config, args, {"threadId": offer.parent_id, "turnId": parent_turn},
                                      host_factory=lambda **_: parent)
                self.assertEqual(reply["review_issues"], expected)
                self.assertIn("同じ受付を再提示", reply["next_action"])
                self.assertTrue(finished.wait(45))
                if outage:
                    self.assertEqual(journal.read(), notified)
            finished.clear()
            diagnostic = SimpleNamespace()
            ready = worker.handle(config, args, {"threadId": offer.parent_id, "turnId": parent_turn},
                                  host_factory=lambda **_: parent, diagnostic=diagnostic)
            self.assertEqual((ready["status"], ready["parent_may_end"]), ("answers_ready", True))
            self.assertEqual((ready["transport"], ready["acknowledged_turn"], ready["reason"], ready["review_issues"]),
                             (transport, receipt, None, []))
            self.assertEqual(diagnostic.retained_effects, "settled" if receipt else "present_unresolved")
            self.assertEqual(replays.call_count, 2 if receipt else 3)
            task, batch = initial_submission(self.root, self.prep, self.scope, self.originals)
            submission = decode_collected_submission(batch)
            self.assertEqual((task, submission.preparation_id), (offer.basis.task_id, self.prep.preparation_id))
            self.assertEqual([item.raw for item in submission.items], [NEGATIVE, UNABLE])
            if receipt:
                parent.prepare_failure.assert_called_once()
                parent.observe_receipt.assert_called_once()
            else:
                self.assertTrue(finished.wait(45))
                saved = journal.read()
                self.assertEqual((saved.phase, saved.transport, saved.receipt), ("sent", "unknown", None))
                receipt = str(uuid4())
                parent.observe_receipt.side_effect = None
                parent.observe_receipt.return_value = receipt
                finished.clear()
                reply = worker.handle(config, args, {"threadId": offer.parent_id, "turnId": parent_turn},
                                      host_factory=lambda **_: parent)
                self.assertEqual(reply["status"], "answers_ready")
                self.assertTrue(finished.wait(45))
            parent.send_direct_probe.assert_called_once_with(offer.notification_id)
        final = journal.read()
        self.assertEqual((final.phase, final.status, final.review_issues(), final.review_issues(as_notified=True),
                          final.transport, final.receipt), ("received", "answers_ready", [], expected, transport, receipt))
        self.assertEqual(self.launch.read_observation(), before)
        self.assertEqual((len(peer.created), len(peer.sent), peer.finished), (2, 2, [B, A]))
        confirm_answers(self.root, self.scope, final)

    def test_ambiguous_save_keeps_its_original_path_and_never_writes_again(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        publish = files.write_exclusive
        def lose_reply(path, raw):
            publish(path, raw)
            if path == self.root / self.originals[0]:
                raise OSError("lost result after original creation")
        with mock.patch.object(files, "write_exclusive", side_effect=lose_reply) as writes:
            self.assertEqual(self.run_worker(peer), ("save_unknown", "ok"))
            saved = self.collection.read()
            self.assertEqual(saved[0]["attempts"][0]["publication"]["state"], "unknown")
            peer.offline = True
            self.assertEqual(self.run_worker(peer), ("save_unknown", "ok"))
            self.assertEqual(writes.call_count, 2)
        self.assertEqual(self.collection.read(), saved)
        self.assertEqual((len(peer.sent), peer.finished), (2, [A, B]))

    def test_worker_stop_during_retry_keeps_the_same_turns_for_reentry(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        with self.collection.serial():
            self.stop.wait.side_effect = lambda _: setattr(self.stop.is_set, "return_value", True)
            self.assertIsNone(self.run_worker(peer))
            self.assertTrue(all(row["binding"] is None for row in self.collection.read()))
        before = self.launch.read_observation()
        self.stop.is_set.return_value = False
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual(self.launch.read_observation(), before)
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))

    def test_collection_authority_withdrawn_before_retry_prevents_another_read_or_save(self):
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        allowed = True
        def withdraw(_):
            nonlocal allowed
            allowed = False
        with self.collection.serial():
            self.stop.wait.side_effect = withdraw
            outcomes = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: allowed,
                                   stop=self.stop, require_preparation=lambda: None)
        self.assertEqual(outcomes, ("collection_unavailable", "collection_unavailable"))
        self.assertEqual(peer.finished, [A, B])
        self.assertTrue(all(row["binding"] is None for row in self.collection.read()))
        self.assertTrue(all(not (self.root / path).exists() for path in self.originals))

    def test_source_from_another_bound_turn_cannot_fill_a_slot_with_identical_request(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        peer.swap_second_turn = True
        self.assertEqual(self.run_worker(peer), ("ok", "binding_mismatch"))
        kept, rejected = self.collection.read()
        self.assertEqual(kept["tracking_state"], "frozen")
        self.assertEqual((self.root / self.originals[0]).read_bytes(), UNABLE)
        self.assertIsNone(rejected["binding"])
        self.assertFalse((self.root / self.originals[1]).exists())

    def check_lost_reply(self, method, expected_phase):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        peer.lose_reply = method
        expected = ("ok", "launch_unknown")
        self.assertEqual(self.run_worker(peer), expected)
        created, sent = list(peer.created), list(peer.sent)
        self.assertEqual([r for r, _ in created], [A, B])
        self.assertEqual([r for r, _ in sent], [A] if method == "thread/start" else [A, B])
        recorded = self.launch.read_observation()
        self.assertEqual([s.phase for s in recorded.slots], ["bound", expected_phase])
        self.assertEqual(recorded.slots[1].reviewer_id, None if method == "thread/start" else B)
        self.assertIsNone(recorded.slots[1].turn_id)
        self.assertEqual((self.root / self.originals[0]).read_bytes(), UNABLE)
        self.assertFalse((self.root / self.originals[1]).exists())
        saved = self.collection.read()
        self.assertIsNone(saved[1]["binding"])
        peer.lose_reply = None
        self.assertEqual(self.run_worker(peer), expected)
        self.assertEqual((peer.created, peer.sent), (created, sent))
        self.assertEqual(peer.finished, [A])
        self.assertEqual(self.launch.read_observation(), recorded)
        self.assertEqual(self.collection.read(), saved)

    def test_lost_thread_reply_never_starts_a_replacement_reviewer(self):
        self.check_lost_reply("thread/start", "thread_pending")

    def test_lost_turn_reply_never_resends_the_issued_request(self):
        self.check_lost_reply("turn/start", "turn_pending")

    @contextmanager
    def locked_launch_events(self, events, after_rollback=None):
        """Each requested write meets a live reader at COMMIT, then the reader releases."""
        original = WorkerReviewRepository.advance
        blocked = []

        def advance(repository, before, number, event, value=None):
            if number == 1 and len(blocked) < len(events) and events[len(blocked)] == event:
                try:
                    with closing(sqlite3.connect(repository.path)) as reader:
                        reader.execute("BEGIN")
                        reader.execute("SELECT seq FROM events").fetchall()
                        original(repository, before, number, event, value)
                        self.fail("a shared reader must block this journal commit")
                except RepositoryError as error:
                    self.assertEqual(error.code, "writer_busy")
                    self.assertEqual(repository.read_observation(), before)
                    blocked.append(event)
                    if after_rollback:
                        after_rollback(original, repository, before, number, event, value)
                    raise
            return original(repository, before, number, event, value)

        with mock.patch.object(WorkerReviewRepository, "_connection_timeout", 0), \
             mock.patch.object(WorkerReviewRepository, "advance", new=advance):
            yield
        self.assertEqual(blocked, events)

    def test_sqlite_launch_reservations_and_returned_ids_recover_without_repeating_host_calls(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        events = ["reserve_thread"] * 4 + ["thread_started"] * 7 + ["reserve_turn"] * 4 + ["turn_started"] * 7
        with self.locked_launch_events(events):
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        waits = [call.args[0] for call in self.stop.wait.call_args_list]
        self.assertEqual(waits, [1, 2, 4, 8] + [1, 2, 4, 8, 16, 30, 30]
                         + [1, 2, 4, 8] + [1, 2, 4, 8, 16, 30, 30])
        self.assertEqual([(s.reviewer_id, s.turn_id) for s in self.launch.read_observation().slots],
                         [(A, TURN1), (B, TURN2)])
        self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual([r for r, _ in peer.created], [A, B])
        self.assertEqual([r for r, _ in peer.sent], [A, B])
        with closing(sqlite3.connect(self.launch.path)) as reader:
            self.assertEqual(reader.execute("SELECT event, count(*) FROM events GROUP BY event").fetchall(),
                             [(event, 2) for event in sorted(set(events))])

    def test_sqlite_launch_refusal_is_recorded_once_after_rollback(self):
        from task_governance_tool.worker_review import ReviewPreparationRefused
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        def refuse():
            raise ReviewPreparationRefused("target_changed")
        with self.locked_launch_events(["dispatch_refused"] * 4):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                                 stop=self.stop, require_preparation=refuse)
        self.assertEqual(result, ("target_changed", "target_changed"))
        self.assertEqual(self.run_worker(peer), result)
        self.assertTrue(all((s.phase, s.refusal) == ("refused", "target_changed")
                            for s in self.launch.read_observation().slots))
        self.assertEqual((peer.created, peer.sent), ([], []))

    def test_sqlite_contention_in_slot_authorization_precedes_the_single_reservation(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        original = CollectionService.check_basis
        blocked = []
        def check(service, basis, number, **kwargs):
            if number == 1 and not blocked and not peer.created:
                with closing(sqlite3.connect(self.collection.path)) as locker:
                    locker.execute("BEGIN EXCLUSIVE")
                    try:
                        original(service, basis, number, **kwargs)
                        self.fail("the exclusive transaction must block slot observation")
                    except RepositoryError as error:
                        self.assertEqual(error.code, "observation_busy")
                        blocked.append(number)
                        raise
            return original(service, basis, number, **kwargs)
        with mock.patch.object(CollectionService, "check_basis", new=check):
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual(blocked, [1])
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))

    def lock_effect_check(self, phase, *, launch_store=False, on_wait=None):
        """Hold a real exclusive lock through the first effect-authorization read."""
        target = self.launch if launch_store else self.collection
        locker = None
        waited = []
        def preparation():
            nonlocal locker
            if locker is None and self.launch.read_observation().slots[0].phase == phase:
                locker = self.enterContext(closing(sqlite3.connect(target.path)))
                locker.execute("BEGIN EXCLUSIVE")
        def release(_):
            if locker is not None and locker.in_transaction:
                locker.rollback()
                waited.append(phase)
                if on_wait:
                    on_wait()
        self.stop.wait.side_effect = release
        self.addCleanup(self.assertEqual, waited, [phase])
        return preparation

    def test_sqlite_effect_read_after_create_reservation_recovers_and_creates_once(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        def still_unused():
            self.assertEqual((peer.created, peer.sent), ([], []))
        check = self.lock_effect_check("thread_pending", on_wait=still_unused)
        result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                             stop=self.stop, require_preparation=check)
        self.assertEqual(result, ("ok", "ok"))
        self.assertEqual(self.run_worker(peer), result)
        self.assertEqual(([r for r, _ in peer.created], [r for r, _ in peer.sent]), ([A, B], [A, B]))

    def test_sqlite_launch_read_after_turn_reservation_recovers_and_sends_once(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        check = self.lock_effect_check("turn_pending", launch_store=True,
                                       on_wait=lambda: self.assertEqual(peer.sent, []))
        result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                             stop=self.stop, require_preparation=check)
        self.assertEqual(result, ("ok", "ok"))
        self.assertEqual([r for r, _ in peer.sent], [A, B])
        self.assertEqual([(s.reviewer_id, s.turn_id) for s in self.launch.read_observation().slots],
                         [(A, TURN1), (B, TURN2)])

    def test_chat_filled_during_final_sqlite_check_refuses_the_owned_send(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        occupied = Event()
        check = self.lock_effect_check("turn_pending", on_wait=occupied.set)
        exchange = peer.exchange
        def rpc(method, params):
            if occupied.is_set() and method == "thread/turns/list" and params["threadId"] == A:
                return dict(data=[dict(id=str(uuid4()), status="completed")], nextCursor=None)
            return exchange(method, params)
        with mock.patch.object(peer, "exchange", side_effect=rpc):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                                 stop=self.stop, require_preparation=check)
        self.assertEqual(result, ("binding_mismatch", "ok"))
        self.assertEqual([r for r, _ in peer.sent], [B])
        self.assertEqual(self.launch.read_observation().slots[0].refusal, "binding_mismatch")

    def test_short_collection_lock_cannot_conceal_an_intervening_chat_turn(self):
        self.assert_short_dispatch_lock(core=False)

    def test_short_core_lock_through_wrapped_preparation_check_refreshes_empty_history(self):
        self.assert_short_dispatch_lock(core=True)

    def assert_short_dispatch_lock(self, *, core):
        from task_governance_tool.worker_review import ReviewPreparationRefused
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        path = self.root / "core.sqlite" if core else self.collection.path
        writer = self.enterContext(closing(sqlite3.connect(path, check_same_thread=False)))
        if core:
            writer.execute("CREATE TABLE marker(value INTEGER)")
        occupied = Event()
        released = Event()
        armed = False
        def intervene_and_release():
            occupied.set()
            writer.rollback()
            released.set()
        def preparation():
            nonlocal armed
            if not armed and self.launch.read_observation().slots[0].phase == "turn_pending":
                armed = True
                writer.execute("BEGIN EXCLUSIVE")
                # Release sooner than either store's ordinary busy timeout, independently of worker retries.
                timer = Timer(0.2, intervene_and_release)
                timer.start()
                self.addCleanup(timer.join)
            if core:
                try:
                    with closing(connect_readonly(path)) as reader:
                        reader.execute("SELECT * FROM marker").fetchall()
                except StorageError as exc:
                    self.assertEqual(exc.code, "database_busy")
                    # A resolver can wrap the failed native observation in a domain result.
                    raise ReviewPreparationRefused("reconciliation_required") from None
        exchange = peer.exchange
        def rpc(method, params):
            if occupied.is_set() and method == "thread/turns/list" and params["threadId"] == A:
                return dict(data=[dict(id=TURN1, status="completed")], nextCursor=None)
            return exchange(method, params)
        self.stop.wait.side_effect = lambda _: self.assertTrue(released.wait(5))
        with mock.patch.object(peer, "exchange", side_effect=rpc):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                                 stop=self.stop, require_preparation=preparation)
        self.assertTrue(released.is_set())
        self.assertEqual(result, ("binding_mismatch", "ok"))
        self.assertEqual([r for r, _ in peer.sent], [B])
        self.assertEqual(self.launch.read_observation().slots[0].refusal, "binding_mismatch")
        self.assertEqual(self.run_worker(peer), result)
        self.assertEqual([r for r, _ in peer.created], [A, B])

    def test_normal_read_timeouts_are_restored_after_scoped_observation(self):
        def timeouts():
            with closing(connect_readonly(self.collection.path)) as core, self.collection._connection() as operational:
                return tuple(conn.execute("PRAGMA busy_timeout").fetchone()[0] for conn in (core, operational))
        ordinary = timeouts()
        self.assertTrue(all(timeout > 200 for timeout in ordinary))
        with nonblocking_read_observation():
            self.assertEqual(timeouts(), (0, 0))
        self.assertEqual(timeouts(), ordinary)
        # An ordinary post-scope collection read can wait inside SQLite and finish.
        with closing(sqlite3.connect(self.collection.path, check_same_thread=False)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            release = Timer(0.1, writer.rollback)
            release.start()
            try:
                self.assertEqual(len(self.collection.read()), 2)
            finally:
                release.join()

    def test_failed_local_preparation_observation_before_host_has_a_known_unsent_outcome(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        def missing_local_observation():
            if self.launch.read_observation().slots[0].phase == "thread_pending":
                raise RepositoryError("state_unreadable")
        result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                             stop=self.stop, require_preparation=missing_local_observation)
        self.assertEqual(result, ("collection_unavailable", "ok"))
        self.assertEqual(self.run_worker(peer), result)
        self.assertEqual((len(peer.created), len(peer.sent)), (1, 1))

    def test_slot_advanced_during_pre_send_sqlite_wait_cannot_authorize_the_old_invocation(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        def refuse_in_journal():
            current = self.launch.read_observation()
            self.launch.advance(current, 1, "dispatch_refused", "binding_mismatch")
        check = self.lock_effect_check("turn_pending", on_wait=refuse_in_journal)
        result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                             stop=self.stop, require_preparation=check)
        self.assertEqual(result, ("binding_mismatch", "ok"))
        self.assertEqual(self.run_worker(peer), result)
        self.assertEqual([r for r, _ in peer.sent], [B])
        self.assertEqual(self.launch.read_observation().slots[0].refusal, "binding_mismatch")

    def test_stop_during_postreservation_read_records_known_no_create(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        check = self.lock_effect_check("thread_pending",
            on_wait=lambda: setattr(self.stop.is_set, "return_value", True))
        self.assertIsNone(run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                                     stop=self.stop, require_preparation=check))
        slot = self.launch.read_observation().slots[0]
        self.assertEqual((slot.phase, slot.refusal), ("refused", "collection_unavailable"))
        self.assertEqual((peer.created, peer.sent), ([], []))

    def test_opt_out_during_postreservation_read_records_known_no_send_on_replay(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        enabled = mock.Mock(return_value=True)
        check = self.lock_effect_check("turn_pending", on_wait=lambda: setattr(enabled, "return_value", False))
        result = run_reviews(self.root, self.scope, self.progress, peer, permitted=enabled,
                             stop=self.stop, require_preparation=check)
        self.assertEqual(result, ("collection_unavailable", "collection_unavailable"))
        slot = self.launch.read_observation().slots[0]
        self.assertEqual((slot.phase, slot.refusal), ("refused", "collection_unavailable"))
        self.assertEqual(([r for r, _ in peer.created], peer.sent), ([A], []))
        self.assertEqual(self.run_worker(peer), ("collection_unavailable", "ok"))
        self.assertEqual([r for r, _ in peer.sent], [B])

    def test_sqlite_contention_before_resume_uses_the_returned_chat_and_sends_once(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        digests = tuple(row["request_digest"] for row in self.prep.collection_bases)
        state = self.launch.initialize(self.progress, self.prep, digests)
        state = self.launch.advance(state, 1, "reserve_thread")
        self.launch.advance(state, 1, "thread_started", A)
        peer.created.append((A, {"historyMode": "legacy"}))
        resumed = []
        exchange = peer.exchange
        def rpc(method, params):
            if method == "thread/resume":
                resumed.append(params["threadId"])
                return dict(cwd=str(self.root), approvalPolicy="never", sandbox={"type": "readOnly"},
                    model=params["model"], reasoningEffort=params["config"]["model_reasoning_effort"],
                    thread=dict(id=A, cwd=str(self.root), ephemeral=False, turns=[]))
            return exchange(method, params)
        check = self.lock_effect_check("turn_pending", on_wait=lambda: self.assertEqual(resumed, []))
        with mock.patch.object(peer, "exchange", side_effect=rpc):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                                 stop=self.stop, require_preparation=check)
        self.assertEqual(result, ("ok", "ok"))
        self.assertEqual(resumed, [A])
        self.assertEqual([r for r, _ in peer.sent], [A, B])

    def test_rolled_back_reservation_claimed_by_competitor_grants_no_host_send(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        def claim(original, repository, before, number, event, value):
            original(repository, before, number, event, value)
        with self.locked_launch_events(["reserve_turn"], claim):
            self.assertEqual(self.run_worker(peer), ("launch_unknown", "ok"))
        self.assertEqual([r for r, _ in peer.created], [A, B])
        self.assertEqual([r for r, _ in peer.sent], [B])
        self.assertEqual(self.launch.read_observation().slots[0].phase, "turn_pending")

    def test_conflicting_record_after_sqlite_rollback_is_never_adopted_for_collection(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        other_turn = str(uuid4())
        def competing_result(original, repository, before, number, event, value):
            original(repository, before, number, event, other_turn)
        with self.locked_launch_events(["turn_started"], competing_result):
            self.assertEqual(self.run_worker(peer), ("binding_mismatch", "ok"))
        self.assertEqual(self.launch.read_observation().slots[0].turn_id, other_turn)
        self.assertIsNone(self.collection.read()[0]["binding"])
        self.assertEqual(peer.finished, [B])
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))

    def test_stop_while_reserving_turn_keeps_only_the_returned_chat(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        self.stop.wait.side_effect = lambda _: setattr(self.stop.is_set, "return_value", True)
        with self.locked_launch_events(["reserve_turn"]):
            self.assertIsNone(self.run_worker(peer))
        slot = self.launch.read_observation().slots[0]
        self.assertEqual((slot.phase, slot.reviewer_id, slot.turn_id), ("thread_started", A, None))
        self.assertEqual(([r for r, _ in peer.created], peer.sent), ([A], []))

    def test_stop_while_returned_turn_remains_unwritable_never_resends_it(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        def eventually_stop(_):
            if self.stop.wait.call_count == 5:
                self.stop.is_set.return_value = True
        self.stop.wait.side_effect = eventually_stop
        with self.locked_launch_events(["turn_started"] * 5):
            self.assertIsNone(self.run_worker(peer))
        slot = self.launch.read_observation().slots[0]
        self.assertEqual((slot.phase, slot.reviewer_id, slot.turn_id), ("turn_pending", A, None))
        self.stop.is_set.return_value = False
        self.assertEqual(self.run_worker(peer), ("launch_unknown", "ok"))
        self.assertEqual([r for r, _ in peer.created], [A, B])
        self.assertEqual([r for r, _ in peer.sent], [A, B])

    def test_opt_out_during_returned_chat_save_keeps_id_and_prevents_its_first_turn(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        enabled = mock.Mock(return_value=True)
        self.stop.wait.side_effect = lambda _: setattr(enabled, "return_value", False)
        with self.locked_launch_events(["thread_started"]):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=enabled,
                                 stop=self.stop, require_preparation=lambda: None)
        self.assertEqual(result, ("collection_unavailable", "collection_unavailable"))
        slot = self.launch.read_observation().slots[0]
        self.assertEqual((slot.phase, slot.reviewer_id, slot.turn_id), ("thread_started", A, None))
        self.assertEqual(([r for r, _ in peer.created], peer.sent), ([A], []))

    def test_only_confirmed_local_results_recover_after_ambiguous_write(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        original = WorkerReviewRepository.advance
        unknown = []
        def lose_ack(repository, before, number, event, value=None):
            if number == 1 and event in ("thread_started", "turn_started"):
                unknown.append(event)
                if event == "thread_started":
                    original(repository, before, number, event, value)
                raise RepositoryError("state_unreadable")
            return original(repository, before, number, event, value)
        with mock.patch.object(WorkerReviewRepository, "advance", new=lose_ack):
            self.assertEqual(self.run_worker(peer), ("launch_unknown", "ok"))
        self.assertEqual(unknown, ["thread_started", "turn_started"])
        slot = self.launch.read_observation().slots[0]
        self.assertEqual((slot.phase, slot.reviewer_id, slot.turn_id), ("turn_pending", A, None))
        self.assertEqual(self.run_worker(peer), ("launch_unknown", "ok"))
        self.assertEqual((len(peer.created), len(peer.sent), peer.finished), (2, 2, [B]))

    def test_exclusive_sqlite_lock_on_readback_after_lost_result_reply_never_rewrites_id(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        original = WorkerReviewRepository.advance
        held = []
        writes = []
        def lose_ack(repository, before, number, event, value=None):
            result = original(repository, before, number, event, value)
            if number == 1 and event == "turn_started":
                writes.append(value)
                locker = self.enterContext(closing(sqlite3.connect(repository.path)))
                locker.execute("BEGIN EXCLUSIVE")
                held.append(locker)
                raise RepositoryError("state_unreadable")
            return result
        def release(_):
            if held:
                held.pop().rollback()
        self.stop.wait.side_effect = release
        with mock.patch.object(WorkerReviewRepository, "advance", new=lose_ack):
            self.assertEqual(self.run_worker(peer), ("ok", "ok"))
        self.assertEqual((writes, held), ([TURN1], []))
        self.assertEqual((len(peer.created), len(peer.sent)), (2, 2))

    def test_ambiguous_committed_reservation_grants_no_create_on_reread(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        original = WorkerReviewRepository.advance
        def lose_ack(repository, before, number, event, value=None):
            current = original(repository, before, number, event, value)
            if number == 1 and event == "reserve_thread":
                raise RepositoryError("state_unreadable")
            return current
        with mock.patch.object(WorkerReviewRepository, "advance", new=lose_ack):
            self.assertEqual(self.run_worker(peer), ("launch_unknown", "ok"))
        self.assertEqual(self.launch.read_observation().slots[0].phase, "thread_pending")
        self.assertEqual(self.run_worker(peer), ("launch_unknown", "ok"))
        self.assertEqual((len(peer.created), len(peer.sent)), (1, 1))

    def test_withdrawal_during_pre_dispatch_history_records_a_refusal_without_sending(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        exchange = peer.exchange
        allowed = True
        requests_after_withdrawal = []
        def revoke_after_metadata(method, params):
            nonlocal allowed
            if not allowed:
                requests_after_withdrawal.append(method)
            result = exchange(method, params)
            if method == "thread/read" and params["threadId"] == B:
                allowed = False
            return result
        with mock.patch.object(peer, "exchange", side_effect=revoke_after_metadata):
            outcomes = self.run_worker(peer, read_permitted=lambda: allowed)
        self.assertEqual(outcomes, ("collection_unavailable", "collection_unavailable"))
        self.assertFalse(allowed)
        self.assertEqual(requests_after_withdrawal, [])
        slot = self.launch.read_observation().slots[1]
        self.assertEqual((slot.phase, slot.refusal, slot.reviewer_id, slot.turn_id),
                         ("refused", "collection_unavailable", B, None))
        self.assertEqual([reviewer for reviewer, _ in peer.sent], [A])
        self.assertTrue(all(not (self.root / path).exists() for path in self.originals))
        self.assertEqual(self.run_worker(peer), ("ok", "collection_unavailable"))
        self.assertEqual([reviewer for reviewer, _ in peer.created], [A, B])
        self.assertEqual([reviewer for reviewer, _ in peer.sent], [A])
        self.assertEqual(self.launch.read_observation().slots[1], slot)

    def test_launch_unknown_and_unreadable_sibling_do_not_report_an_unobserved_running_turn(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        peer.lose_reply = "turn/start"
        exchange = peer.exchange
        def no_history(method, params):
            if method == "thread/turns/list" and params["threadId"] == A and params["itemsView"] == "full":
                raise TimeoutError("history unavailable")
            return exchange(method, params)
        with mock.patch.object(peer, "exchange", side_effect=no_history):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                stop=self.stop, require_preparation=lambda: None, on_attention=self.fail)
        self.assertEqual(result, ("collection_pending", "launch_unknown"))
        pending = self.progress.advance("review_results", self.progress.encode_results(result))
        self.assertTrue(pending.has_running_reviews())
        recovered = run_reviews(self.root, self.scope, pending, peer, permitted=lambda: True,
                                stop=self.stop, require_preparation=self.fail, on_attention=self.fail)
        self.assertEqual(recovered, ("ok", "launch_unknown"))
        self.assertEqual((len(peer.created), len(peer.sent), peer.finished), (2, 2, [A]))

    def test_existing_turn_preserves_known_refusal_on_replay_without_a_second_send(self):
        peer = ReviewerPeer(self.root, {A: UNABLE, B: NEGATIVE})
        exchange = peer.exchange

        def occupied(method, params):
            if method == "thread/turns/list" and params["threadId"] == B:
                return dict(data=[dict(id=TURN2)], nextCursor=None)
            return exchange(method, params)

        with mock.patch.object(peer, "exchange", side_effect=occupied):
            self.assertEqual(self.run_worker(peer), ("ok", "binding_mismatch"))
        saved = self.launch.read_observation()
        self.assertEqual((saved.slots[1].phase, saved.slots[1].refusal), ("refused", "binding_mismatch"))
        self.assertIsNone(saved.slots[1].turn_id)
        self.assertEqual((self.root / self.originals[0]).read_bytes(), UNABLE)
        self.assertFalse((self.root / self.originals[1]).exists())
        peer.offline = True
        self.assertEqual(self.run_worker(peer), ("ok", "binding_mismatch"))
        self.assertEqual(self.launch.read_observation(), saved)
        self.assertEqual([r for r, _ in peer.sent], [A])
        self.assertEqual([r for r, _ in peer.created], [A, B])

    def test_ambiguous_launch_notifies_while_sibling_is_running_and_resumes_only_known_turn(self):
        from threading import Event
        stopped = Event()
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        peer.lose_reply = "turn/start"
        reported = []
        exchange = peer.exchange

        def while_running(method, params):
            if method == "thread/turns/list" and params["threadId"] == A and A in dict(peer.sent):
                return dict(data=[dict(id=TURN1, status="inProgress", error=None, items=[],
                                       itemsView=params["itemsView"])], nextCursor=None)
            return exchange(method, params)

        def notify(outcomes):
            reported.append(outcomes)
            stopped.set()  # End this worker after handoff to exercise restart on the original IDs.

        with mock.patch.object(peer, "exchange", side_effect=while_running):
            self.assertIsNone(run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                stop=stopped, require_preparation=lambda: None, on_attention=notify))
        self.assertEqual(reported, [("in_progress", "launch_unknown")])
        state = self.progress.advance("review_results", self.progress.encode_results(reported[0]))
        state = state.advance("dispatch", str(uuid4())).advance("sent", "accepted").advance("received", str(uuid4()))
        before = self.launch.read_observation()
        result = run_reviews(self.root, self.scope, state, peer, permitted=lambda: True, stop=self.stop,
            require_preparation=self.fail, on_attention=self.fail)
        self.assertEqual(result, ("ok", "launch_unknown"))
        settled = state.advance("review_settled", state.encode_results(result))
        self.assertEqual(settled.review_issues(), [{"slot": 2, "reason": "launch_unknown"}])
        self.assertEqual(settled.review_issues(as_notified=True), state.review_issues())
        self.assertEqual(self.launch.read_observation(), before)
        self.assertEqual(len(peer.created), 2)
        self.assertEqual(len(peer.sent), 2)
        self.assertEqual((self.root / self.originals[0]).read_bytes(), NEGATIVE)

    def test_second_reviewer_creation_checks_original_preparation_after_first_dispatch(self):
        from task_governance_tool.worker_review import ReviewPreparationRefused
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        def current():
            if peer.sent:
                raise ReviewPreparationRefused("target_changed")
        result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True, stop=self.stop,
                             require_preparation=current)
        self.assertEqual(result, ("ok", "target_changed"))
        self.assertEqual([r for r, _ in peer.created], [A])
        self.assertEqual([r for r, _ in peer.sent], [A])
        self.assertEqual((self.root / self.originals[0]).read_bytes(), NEGATIVE)

    def test_slot_notification_retains_closed_failure_classes_and_specific_actions(self):
        from dataclasses import replace
        from task_governance_tool.worker_review import _report_failure
        from task_governance_tool.review_wait_runtime.delegated_verification_host import failure_action
        classes = ("privacy_rejected", "save_unknown", "registration_unknown", "capacity_exceeded",
                   "binding_mismatch", "collection_unavailable", "format_invalid", "save_unknown")
        codes = tuple(_report_failure(AnswerError(code)) for code in classes)
        ready = replace(self.progress, offer=replace(self.progress.offer, reviewers=8))
        state = ready.advance("review_results", ready.encode_results(codes))
        self.assertEqual(tuple(row["reason"] for row in state.review_issues()), classes)
        action = failure_action(state.reason, state.review_issues())
        for text in ("枠1", "プライバシー", "保存意図", "登録意図", "収集上限", "追補"):
            self.assertIn(text, action)

    def test_generation_change_during_host_resume_blocks_the_old_first_turn(self):
        from task_governance_tool.worker_review import ReviewPreparationRefused
        peer = ReviewerPeer(self.root, {A: NEGATIVE, B: UNABLE})
        digests = tuple(row["request_digest"] for row in self.prep.collection_bases)
        state = self.launch.initialize(self.progress, self.prep, digests)
        state = self.launch.advance(state, 1, "reserve_thread")
        self.launch.advance(state, 1, "thread_started", A)
        peer.created.append((A, {"historyMode": "legacy"}))
        exchange = peer.exchange
        resumed = []

        def switch_generation(method, args):
            if method == "thread/resume":
                resumed.append(args["threadId"])
                return dict(cwd=str(self.root), approvalPolicy="never", sandbox={"type":"readOnly"},
                    model=args["model"], reasoningEffort=args["config"]["model_reasoning_effort"],
                    thread=dict(id=A, cwd=str(self.root), ephemeral=False, turns=[]))
            return exchange(method, args)

        def current():
            if resumed:
                raise ReviewPreparationRefused("target_changed")

        with mock.patch.object(peer, "exchange", side_effect=switch_generation):
            result = run_reviews(self.root, self.scope, self.progress, peer, permitted=lambda: True,
                                 stop=self.stop, require_preparation=current)
        self.assertEqual(resumed, [A])
        self.assertEqual(result, ("target_changed", "target_changed"))
        self.assertFalse(peer.sent)
