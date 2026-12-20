"""Durable worker assignment and host effect reservations in the operational store."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from uuid import uuid4

from tests.test_review_continuation import basis, ident
from task_governance_tool.delegated_verification_repository import Offer, Progress, WorkerReviewGrant
from task_governance_tool.review_preparation_repository import PreparationRecord
from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
from task_governance_tool.verification_runner_service import DelegatedRunnerBasis
from task_governance_tool.worker_review_repository import WorkerReviewRepository


class WorkerReviewJournalTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "launch.sqlite"
        self.repo = WorkerReviewRepository(self.path)
        fixed = basis()
        generation = fixed["target_generation"]
        digest = "sha256:" + "d" * 64
        runner = DelegatedRunnerBasis(fixed["project_id"], fixed["task_id"], fixed["execution_id"],
            fixed["ownership_generation"], fixed["contract_revision"], generation, fixed["target_value"],
            fixed["target_base_revision"], digest, digest, digest, digest)
        parent = fixed["parent_session_id"]
        offer = Offer(runner, parent, fixed["project_path_hash"], fixed["project_binding_generation"],
            "reviews/one", 2, "refs/heads/main", ident("tg_verification_runner_attempt_"), str(uuid4()), WorkerReviewGrant())
        preparation_id = ident("tg_review_preparation_")
        self.progress = Progress(offer, "ready", str(uuid4()), digest, preparation_id)
        self.request = b"identical mock request body for both issued slots"
        self.digest = "sha256:" + sha256(self.request).hexdigest()
        project_parent = sha256(f"{parent}:{runner.task_id}".encode("ascii")).hexdigest()
        self.digests = (self.digest, self.digest)
        row = dict(version=2, preparation_id=preparation_id, protocol="review-answer-v1",
            attestation="assigned-independent-review-v1", route="integrated", continuation=None,
            execution_basis=fixed, packet_digest=digest, request_digest=self.digest)
        self.prep = PreparationRecord(2, preparation_id, fixed, "integrated", "reviews/one/packet.json",
            digest[7:], ("reviews/one/review-1.json", "reviews/one/review-2.json"),
            f"finalize-{project_parent}-{generation}.sqlite", "2026-11-22T00:00:00Z", (row, row), offer.attempt_id)

    def open(self):
        return self.repo.initialize(self.progress, self.prep, self.digests)

    def test_identical_requests_partial_start_and_reopen_preserve_distinct_intents(self):
        state = self.open()
        self.assertNotEqual(state.slots[0].dispatch_id, state.slots[1].dispatch_id)
        self.assertEqual(state.slots[0].basis_digest, state.slots[1].basis_digest)
        state = self.repo.advance(state, 1, "reserve_thread")
        self.repo = WorkerReviewRepository(self.path)
        self.assertEqual(self.open(), state)
        with self.assertRaises(RepositoryError):
            self.repo.advance(state, 1, "reserve_thread")
        reviewer = str(uuid4())
        state = self.repo.advance(state, 1, "thread_started", reviewer)
        state = self.repo.advance(state, 1, "reserve_turn")
        self.assertEqual(self.repo.read_observation(), state)
        with self.assertRaises(RepositoryError):
            self.repo.advance(state, 1, "reserve_turn")
        turn = str(uuid4())
        state = self.repo.advance(state, 1, "turn_started", turn)
        state = self.repo.advance(state, 2, "reserve_thread")
        with self.assertRaises(RepositoryError):
            self.repo.advance(state, 2, "thread_started", reviewer)
        state = self.repo.advance(state, 2, "thread_started", str(uuid4()))
        state = self.repo.advance(state, 2, "reserve_turn")
        with self.assertRaises(RepositoryError):
            self.repo.advance(state, 2, "turn_started", turn)
        state = self.repo.advance(state, 2, "turn_started", str(uuid4()))
        self.assertEqual(self.open(), state)
        self.assertEqual([s.phase for s in state.slots], ["bound", "bound"])
        self.assertNotIn(self.request, self.path.read_bytes())

    def test_immutable_issuance_and_compare_and_swap(self):
        initial = self.open()
        state = self.repo.advance(initial, 1, "reserve_thread")
        with self.assertRaises(RepositoryError):
            WorkerReviewRepository(self.path).advance(initial, 1, "reserve_thread")
        with self.assertRaises(RepositoryError):
            self.repo.advance(state, 1, "thread_started", self.progress.offer.parent_id)
        with self.assertRaises(RepositoryError):
            self.repo.advance(state, 1, "thread_started", "unconfirmed")
        with self.assertRaises(RepositoryError):
            self.repo.initialize(replace(self.progress, parent_turn=str(uuid4())), self.prep, self.digests)
        with self.assertRaises(RepositoryError):
            changed = replace(self.progress.offer, attempt_id=ident("tg_verification_runner_attempt_", 2))
            self.repo.initialize(replace(self.progress, offer=changed), self.prep, self.digests)
        self.assertEqual(self.open(), state)

    def test_mismatched_source_rejected_before_creating_file(self):
        other = "sha256:" + "b" * 64
        with self.assertRaises(RepositoryError):
            self.repo.initialize(self.progress, replace(self.prep, worker_attempt_id=None), self.digests)
        with self.assertRaises(RepositoryError):
            unselected = replace(self.progress.offer, worker_review=None)
            self.repo.initialize(replace(self.progress, offer=unselected), self.prep, self.digests)
        with self.assertRaises(RepositoryError):
            self.repo.initialize(self.progress, self.prep, (self.digest, other))
        with self.assertRaises(RepositoryError):
            self.repo.initialize(replace(self.progress, phase="publishing"), self.prep, self.digests)
        with self.assertRaises(RepositoryError):
            changed = replace(self.progress.offer, basis=replace(self.progress.offer.basis, target_generation=7))
            self.repo.initialize(replace(self.progress, offer=changed), self.prep, self.digests)
        with self.assertRaises(RepositoryError):
            self.repo.initialize(replace(self.progress, preparation_id=ident("tg_review_preparation_", 2)),
                                 self.prep, self.digests)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.repo.lock_path.exists())

    def test_interrupted_initial_publication_never_exposes_half_a_store(self):
        with mock.patch("task_governance_tool.worker_review_repository.rename_no_replace",
                        side_effect=OSError("simulated interruption")):
            with self.assertRaises(RepositoryError):
                self.open()
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.path.parent.glob(".review-launch-*.tmp")))
        self.assertEqual(self.open().slots[0].phase, "issued")
