"""Operational intent validates closed bindings and preserves successful stages."""

from dataclasses import asdict, replace
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import tempfile
import unittest

from tests.test_review_wait_service import BINDING, CHILD, TURN, OTHER
from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository, RepositoryError
from task_governance_tool import review_finalization_subject as subjects
from task_governance_tool.review_handoff_transport import HandoffError
from task_governance_tool.state_resolver import canonical_state_paths


class FinalizationRepositoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "intent.sqlite"
        binding = replace(BINDING, task_id="tg_task_" + "1" * 16, execution_id="tg_execution_" + "2" * 16,
                          artifact_manifest_id="tg_artifact_manifest_" + "3" * 16,
                          target_kind="git_snapshot", target_base_revision="a" * 40)
        basis = asdict(binding)
        basis.pop("wait_id")
        basis.update(version=1, task_status="review_pending")
        self.record = FinalizationRecord(basis, "reviews/packet.json", "c" * 64, ("reviews/one.json",), "refs/heads/main")
        self.repo = FinalizationRepository(self.path)

    def test_no_registration_receipts_before_success(self):
        pending = replace(self.record, registration="dispatching", originals=((CHILD, "d"*64),))
        ids = ("tg_review_receipt_" + "a"*16,)
        for record in (self.record, pending):
            with self.subTest(phase=record.registration), self.assertRaises(RepositoryError):
                replace(record, receipt_ids=ids)
        self.assertEqual(replace(pending, registration="succeeded", receipt_ids=ids).receipt_ids, ids)

    def test_pending_read_is_bound_to_one_driver_and_cannot_clear_an_intervening_failure(self):
        with self.repo.serial(initial=self.record) as lease:
            pending, finish = self.repo.reserve_reviewer(lease, CHILD, TURN)
        reopened = FinalizationRepository(self.path)
        with reopened.serial() as lease:
            self.assertEqual(reopened.read(), pending)
            with self.assertRaises(RepositoryError):
                reopened.reserve_reviewer(lease, CHILD, TURN)
            with self.assertRaises(RepositoryError):
                reopened.advance(lease, reviewer_blocker=None)
        with self.repo.serial() as lease:
            with self.assertRaises(RepositoryError):
                finish(lease, (CHILD, OTHER, "completed"))
            self.assertEqual(finish(lease, None), self.record)
            _, second = self.repo.reserve_reviewer(lease, CHILD, TURN)
            with self.assertRaises(RepositoryError):
                finish(lease, (CHILD, TURN, "completed"))
            failed = self.repo.observe_reviewers(lease, ((CHILD, TURN, "interrupted"),))
            with self.assertRaises(RepositoryError):
                second(lease, (CHILD, TURN, "completed"))
            self.assertEqual(self.repo.read(), failed)
            self.assertEqual(failed.reviewer_observations, ((CHILD, TURN, "interrupted"),))
            self.assertTrue(failed.reviewer_blocker)

    def blocker_after_child_success(self, previous, *, other_judgment=False):
        from task_governance_tool.review_finalization_repository import prior_reviewer_blocker

        current = SimpleNamespace(continuation_id="next", preparation_id="prep")
        head = SimpleNamespace(session_id=CHILD, continuation_id="next")
        heads = (head, SimpleNamespace(session_id=OTHER, continuation_id=None)) if other_judgment else (head,)
        successor = SimpleNamespace(continuation_id="next", preparation_id="prep", state="registered",
                                    sequence=1, basis=self.record.basis, selected=(head,))

        return prior_reviewer_blocker((previous, current), current, basis=self.record.basis,
                                      heads=heads, continuations=(successor,))

    def test_mixed_history_requires_both_a_judgment_and_the_selected_successor(self):
        initial = replace(self.record, result_paths=("reviews/one.json", "reviews/two.json"))
        completed = (OTHER, TURN, "completed")
        changed = (OTHER, "another-turn", "completed")
        for status in ("failed", "interrupted", "unknown"):
            failure = (CHILD, TURN, status)
            orders = ((failure, completed, changed), (completed, failure, changed), (completed, changed, failure))
            for index, rows in enumerate(orders):
                with self.subTest(status=status, order=index):
                    path = self.path.with_name(f"mixed-{status}-{index}.sqlite")
                    repo = FinalizationRepository(path)
                    with repo.serial(initial=initial) as lease:
                        for row in rows:
                            repo.observe_reviewers(lease, (row,))
                    saved = FinalizationRepository(path).read()
                    self.assertEqual(set(saved.reviewer_observations), {failure, completed})
                    self.assertIsNotNone(self.blocker_after_child_success(saved))
                    self.assertIsNone(self.blocker_after_child_success(saved, other_judgment=True))

    def test_successor_for_one_reviewer_cannot_settle_another_reserved_read(self):
        from task_governance_tool.review_finalization import Finalizer, FinalizationError

        completed = (OTHER, TURN, "completed")
        initial = replace(self.record, result_paths=("reviews/one.json", "reviews/two.json"),
                          reviewer_observations=(completed,))
        for mode in ("unknown", "failed", "unavailable", "unbound", "named"):
            with self.subTest(mode=mode):
                repo = FinalizationRepository(self.path.with_name(mode + ".sqlite"))
                with repo.serial(initial=initial) as lease:
                    if mode not in ("unbound", "named"):
                        pending, finish = repo.reserve_reviewer(lease, OTHER, TURN)
                        self.assertEqual(self.blocker_after_child_success(pending), "finalization_reviewer_unknown")
                reopened = FinalizationRepository(repo.path)
                with reopened.serial() as lease:
                    if mode in ("unavailable", "unbound"):
                        reopened.reviewer_unavailable(lease)
                    status = "failed" if mode == "failed" else "unknown"
                    reopened.observe_reviewers(lease, ((CHILD, TURN, status),))
                saved = repo.read()
                self.assertIn(completed, saved.reviewer_observations)
                self.assertIn((CHILD, TURN, status), saved.reviewer_observations)
                if mode == "named":
                    self.assertIsNone(self.blocker_after_child_success(saved))
                    continue
                self.assertEqual(self.blocker_after_child_success(saved), "finalization_reviewer_unknown")
                with self.assertRaises(FinalizationError) as refusal:
                    Finalizer._require_current_reviewers(object.__new__(Finalizer), saved)
                self.assertEqual(refusal.exception.code, "finalization_reviewer_unknown")
                if mode != "unbound":
                    with repo.serial() as lease, self.assertRaises(RepositoryError):
                        finish(lease, completed)
                    self.assertEqual(repo.read(), saved)

    def test_unbound_read_survives_a_named_successor_in_either_order(self):
        from task_governance_tool.review_finalization import Finalizer, FinalizationError
        from task_governance_tool.review_finalization_repository import LOST_REVIEWER

        initial = replace(self.record, result_paths=("reviews/one.json", "reviews/two.json"))
        for status in ("failed", "interrupted", "unknown"):
            named = ((CHILD, TURN, status),)
            for order in ("first", "last", "together"):
                with self.subTest(status=status, order=order):
                    repo = FinalizationRepository(self.path.with_name(f"{status}-{order}.sqlite"))
                    with repo.serial(initial=initial):
                        pass
                    driver = object.__new__(Finalizer)
                    driver.journal = repo
                    driver._write_journal = repo.serial
                    if order == "first":
                        driver.observe_reviewers(unavailable=True)
                    driver.observe_reviewers(named, unavailable=order == "together")
                    if order == "last":
                        driver.observe_reviewers(unavailable=True)
                    driver.observe_reviewers(((CHILD, TURN, "completed"),))
                    saved = FinalizationRepository(repo.path).read()
                    self.assertEqual(saved.reviewer_observations, named)
                    self.assertEqual(saved.reviewer_blocker, LOST_REVIEWER)
                    with self.assertRaises(FinalizationError) as refusal:
                        driver._require_current_reviewers(saved)
                    self.assertEqual(refusal.exception.code, "finalization_reviewer_unknown")
                    self.assertEqual(self.blocker_after_child_success(saved), "finalization_reviewer_unknown")

    def test_unbound_failure_survives_rejection_of_accompanying_observation(self):
        from task_governance_tool.review_finalization import Finalizer

        with self.repo.serial(initial=self.record):
            pass
        driver = object.__new__(Finalizer)
        driver.journal, driver._write_journal = self.repo, self.repo.serial
        with self.assertRaisesRegex(RepositoryError, "invalid_snapshot"):
            driver.observe_reviewers(((CHILD, "", "failed"),), unavailable=True)
        saved = FinalizationRepository(self.path).read()
        self.assertEqual(saved.reviewer_observations, ())
        self.assertEqual(self.blocker_after_child_success(saved), "finalization_reviewer_unknown")

    def test_failed_settlement_cannot_reuse_an_older_completion_or_retry_the_write(self):
        from unittest.mock import patch
        from task_governance_tool.review_finalization_repository import PENDING_REVIEWER

        completed = (CHILD, TURN, "completed")
        with self.repo.serial(initial=self.record) as lease:
            self.repo.observe_reviewers(lease, (completed,))
            pending, settle = self.repo.reserve_reviewer(lease, CHILD, TURN)
            with patch.object(self.repo, "_save", side_effect=RepositoryError("database_busy")):
                with self.assertRaisesRegex(RepositoryError, "database_busy"):
                    settle(lease, (CHILD, TURN, "failed"))
            with self.assertRaisesRegex(RepositoryError, "state_transition_invalid"):
                settle(lease, completed)
        saved = FinalizationRepository(self.path).read()
        self.assertEqual(saved, pending)
        self.assertEqual(saved.reviewer_blocker, PENDING_REVIEWER)
        self.assertEqual(self.blocker_after_child_success(saved), "finalization_reviewer_unknown")

    def test_dispatch_capacity_includes_all_new_originals_in_a_single_slot_continuation(self):
        from task_governance_tool.review_finalization_repository import _encode

        initial = replace(self.record, commit_message="Settle captured originals")
        actors = tuple(f"10000000-0000-4000-8000-{i:012x}" for i in range(8))
        current = replace(initial, continuation_sequence=1, continuation_id="tg_review_continuation_" + "1"*16,
            preparation_id="tg_review_preparation_" + "2"*16, active_sessions=actors[:1])
        locations = tuple((current.packet_path, f"reviews/{i}.json") for i in range(8))
        observed = tuple((actor, TURN, "completed") for actor in actors)
        changes = dict(registration="dispatching", originals=tuple((actor, "d"*64) for actor in actors),
                       original_locations=locations)
        ids = tuple(f"tg_review_receipt_{i:016x}" for i in range(8))
        # Pad the original paths to a dispatch that fits, but cannot be acknowledged.
        extra = 32524 - len(_encode(replace(current, reviewer_observations=observed, **changes)))
        prefix, rest = divmod(extra, 8 * 6)
        wide = tuple((packet, "道"*prefix + ("a"*rest if i == 0 else "") + path)
                     for i, (packet, path) in enumerate(locations))
        oversized = dict(changes, original_locations=wide)
        pending = replace(current, reviewer_observations=observed, **oversized)
        self.assertEqual(len(_encode(pending)), 32524)
        with self.assertRaises(RepositoryError):
            _encode(replace(pending, registration="succeeded", receipt_ids=ids))
        with self.repo.serial(initial=initial) as lease:
            self.repo.append_round(lease, current)
            current = self.repo.observe_reviewers(lease, observed)
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, **oversized)
            self.assertEqual(self.repo.read(), current)
            self.repo.advance(lease, **changes)
            settled = self.repo.advance(lease, registration="succeeded", receipt_ids=ids)
            self.assertEqual(self.repo.read(), settled)
            self.assertEqual(len(settled.reviewer_observations), 8)

    def test_long_history_loads_once_before_and_after_each_reviewer_write(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from task_governance_tool import review_finalization_continuation_repository as rounds
        from task_governance_tool.review_finalization import Finalizer

        with self.repo.serial(initial=self.record) as lease:
            for index in range(1, 65):
                current = self.repo.append_round(lease, replace(self.record,
                    result_paths=("reviews/first.json", "reviews/second.json"),
                    continuation_sequence=index, continuation_id=f"tg_review_continuation_{index:016x}",
                    preparation_id="tg_review_preparation_" + "1" * 16, active_sessions=(CHILD, OTHER)))
            with self.assertRaisesRegex(RepositoryError, "review_continuation_conflict"):
                self.repo.reserve_reviewer(lease, CHILD, TURN, expected=self.record)
            self.assertEqual(self.repo.read(), current)

        driver = object.__new__(Finalizer)
        driver.journal, driver._drive = self.repo, nullcontext
        driver.resolution = SimpleNamespace(target=SimpleNamespace(canonical_fixed=False))
        driver.task_id, driver.generation = current.basis["task_id"], current.basis["target_generation"]
        driver._read_inputs = lambda fn, *args: fn(*args)
        counts = []

        class GuardComplete(BaseException):
            pass

        def guard(retain):
            with patch.object(rounds, "_record_decode", wraps=rounds._record_decode) as decode:
                for actor in (CHILD, OTHER):
                    retain.begin(actor, TURN)
                    counts.append(decode.call_count)
                    retain((actor, TURN, "completed"))
                    counts.append(decode.call_count)
            raise GuardComplete

        with self.assertRaises(GuardComplete):
            driver._execute(check=False, guard=guard, git_validation=None)
        self.assertEqual(counts, [130, 260, 390, 520])
        saved = self.repo.read()
        self.assertIsNone(saved.reviewer_blocker)
        self.assertEqual(set(saved.reviewer_observations), {(CHILD, TURN, "completed"), (OTHER, TURN, "completed")})
        with self.repo.serial() as lease, patch.object(rounds, "_record_decode", wraps=rounds._record_decode) as decode:
            failed = self.repo.observe_reviewers(lease, ((CHILD, TURN, "failed"),), expected=saved)
            self.assertEqual(decode.call_count, 130)
            with self.assertRaisesRegex(RepositoryError, "review_continuation_conflict"):
                self.repo.observe_reviewers(lease, ((OTHER, TURN, "failed"),), expected=saved)
            self.assertEqual(decode.call_count, 195)
        self.assertEqual(self.repo.read(), failed)

    def test_unfinished_releases_only_the_fresh_reservation_and_no_effect_can_settle_it(self):
        from task_governance_tool.review_finalization_repository import LOST_REVIEWER

        completed = (CHILD, TURN, "completed")
        with self.repo.serial(initial=self.record) as lease:
            saved = self.repo.observe_reviewers(lease, (completed,))
            pending, finish = self.repo.reserve_reviewer(lease, CHILD, TURN)
            self.assertEqual(self.repo.observe_reviewers(lease, (completed,)), pending)
            self.assertEqual(finish(lease, None), saved)
            _, settle = self.repo.reserve_reviewer(lease, CHILD, TURN)
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, reviewer_blocker=None, reviewer_observations=(completed,))
            lost = self.repo.observe_reviewers(lease, (), mismatch=True)
            with self.assertRaises(RepositoryError):
                settle(lease, None)
        self.assertEqual(lost.reviewer_blocker, LOST_REVIEWER)
        self.assertEqual(FinalizationRepository(self.path).read(), lost)
        self.assertEqual(self.blocker_after_child_success(lost), "finalization_reviewer_unknown")

    def test_closed_intent_read_only_observation_and_monotone_transitions(self):
        with self.repo.serial(initial=self.record):
            pass
        before = self.path.read_bytes()
        self.assertEqual(self.repo.read(), self.record)
        self.assertEqual(self.path.read_bytes(), before)
        with self.repo.serial() as lease:
            first = self.repo.advance(lease, registration="dispatching", originals=((CHILD, "d" * 64),))
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, registration="not_started")
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, originals=((CHILD, "e" * 64),))
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, command="PRIVATE_COMMAND")
            self.assertEqual(self.repo.read(), first)
        self.assertNotIn(b"PRIVATE_COMMAND", self.path.read_bytes())
        with self.assertRaises(RepositoryError):
            with self.repo.serial(initial=self.record):
                pass

    def test_subject_reservation_is_immutable_and_requires_same_complete_binding(self):
        paths = canonical_state_paths(self.path.parent / "skill", repo=self.path.parent)
        paths.fixed_root.mkdir(parents=True)
        binding = {key: self.record.basis[key] for key in subjects._BINDING_KEYS}
        first = "  Keep the staged subject  "
        subjects._retain(paths, binding, first)
        path = subjects._subject_path(paths, binding)
        original = path.read_bytes()
        subjects._retain(paths, binding, first)
        with self.assertRaises(HandoffError) as conflict:
            subjects._retain(paths, binding, "Replace the staged subject")
        self.assertEqual(conflict.exception.code, "review_target_mismatch")
        self.assertEqual(path.read_bytes(), original)
        for key in binding:
            with self.subTest(key=key):
                other = binding.copy()
                other[key] = binding[key] + 1 if type(binding[key]) is int else str(binding[key]) + "x"
                self.assertIsNone(subjects._saved(paths, other))
        newer = {**binding, "target_generation": binding["target_generation"] + 1}
        subjects._retain(paths, newer, "Another generation")
        self.assertEqual(subjects._saved(paths, binding), first)
        self.assertEqual(subjects._saved(paths, newer), "Another generation")

    def test_missing_corrupt_schema_and_invalid_order_never_repair(self):
        with self.assertRaises(RepositoryError):
            with self.repo.serial():
                pass
        self.assertFalse(self.path.exists())
        with self.assertRaises(RepositoryError):
            replace(self.record, commit="dispatching", candidate="a" * 40)
        with self.repo.serial(initial=self.record):
            pass
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("CREATE TABLE unexpected(secret)")
            connection.commit()
        before = self.path.read_bytes()
        with self.assertRaises(RepositoryError):
            self.repo.read()
        self.assertEqual(self.path.read_bytes(), before)

    def test_reviewer_failure_unknown_and_changed_turn_are_durable(self):
        with self.repo.serial(initial=self.record):
            pass
        with self.repo.serial() as lease:
            self.repo.observe_reviewers(lease, ((CHILD, TURN, "completed"),))
            failed = self.repo.observe_reviewers(lease, ((CHILD, TURN, "interrupted"),))
            self.assertEqual(failed.reviewer_blocker, "finalization_reviewer_failed")
            self.assertEqual(self.repo.observe_reviewers(lease, ((CHILD, TURN, "completed"),)), failed)
            self.assertEqual(self.repo.observe_reviewers(lease, ((CHILD, OTHER, "completed"),)), failed)
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, reviewer_blocker=None)
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, reviewer_observations=())
        self.assertEqual(self.repo.read(), failed)

    def test_partial_observations_grow_without_erasing_failure_or_turn(self):
        with self.repo.serial(initial=replace(self.record, result_paths=("reviews/one.json", "reviews/two.json"))):
            pass
        with self.repo.serial() as lease:
            self.repo.observe_reviewers(lease, ((CHILD, TURN, "failed"),))
            observed = self.repo.observe_reviewers(lease, ((OTHER, TURN, "completed"),))
            self.assertEqual(set(observed.reviewer_observations), {(CHILD, TURN, "failed"), (OTHER, TURN, "completed")})
            self.assertEqual(observed.reviewer_blocker, "finalization_reviewer_failed")
            self.assertEqual(self.repo.observe_reviewers(lease, ((CHILD, TURN, "completed"),)), observed)
            with self.assertRaises(RepositoryError):
                self.repo.advance(lease, reviewer_observations=((OTHER, TURN, "completed"),))

    def test_conflicting_turn_failure_requires_its_own_successor_in_any_order(self):
        from task_governance_tool.review_finalization_repository import completed_mismatch_actors

        initial = replace(self.record, result_paths=("reviews/one.json", "reviews/two.json"),
                          reviewer_observations=((OTHER, TURN, "completed"),))
        failure = (CHILD, TURN, "failed")
        for status in ("unknown", "failed", "interrupted"):
            conflict = (OTHER, "new-turn", status)
            for order in ("first", "last", "batch", "reverse"):
                with self.subTest(status=status, order=order):
                    repo = FinalizationRepository(self.path.with_name(f"{status}-{order}.sqlite"))
                    rows = (conflict, failure) if order in ("first", "batch") else (failure, conflict)
                    with repo.serial(initial=initial) as lease:
                        if order in ("first", "last"):
                            for row in rows:
                                repo.observe_reviewers(lease, (row,))
                        else:
                            repo.observe_reviewers(lease, rows)
                        repo.observe_reviewers(lease, initial.reviewer_observations)
                    saved = FinalizationRepository(repo.path).read()
                    self.assertEqual(set(saved.reviewer_observations), {failure, (OTHER, TURN, "unknown")})
                    self.assertFalse(completed_mismatch_actors(saved))
                    self.assertIsNotNone(self.blocker_after_child_success(saved))

    def test_reserved_conflict_invalidates_a_completed_pair_without_rebinding_it(self):
        from task_governance_tool.review_finalization_repository import completed_mismatch_actors

        with self.repo.serial(initial=self.record) as lease:
            self.repo.observe_reviewers(lease, ((CHILD, TURN, "completed"),))
            _, settle = self.repo.reserve_reviewer(lease, CHILD, "different")
            saved = settle(lease, (CHILD, "different", "interrupted"))
        self.assertEqual(saved.reviewer_observations, ((CHILD, TURN, "unknown"),))
        self.assertFalse(completed_mismatch_actors(saved))
        self.assertIsNone(self.blocker_after_child_success(saved))

    def test_nonoriginal_observation_cannot_be_qualified_by_another_original(self):
        from task_governance_tool.review_finalization_repository import completed_mismatch_actors, LOST_REVIEWER

        pending = replace(self.record, registration="dispatching", originals=((CHILD, "d" * 64),))
        registered = replace(pending, registration="succeeded", receipt_ids=("tg_review_receipt_" + "a" * 16,))
        child = (CHILD, TURN, "completed")
        for initial in (pending, registered):
            for status in ("completed", "unknown", "failed", "interrupted"):
                outside = (OTHER, TURN, status)
                for order in ("first", "last", "batch", "reverse"):
                    with self.subTest(phase=initial.registration, status=status, order=order):
                        rows = (outside, child) if order in ("first", "batch") else (child, outside)
                        groups = ((rows[0],), (rows[1],)) if order in ("first", "last") else (rows,)
                        path = self.path.with_name(f"{initial.registration}-{status}-{order}.sqlite")
                        repo = FinalizationRepository(path)
                        with repo.serial(initial=initial) as lease:
                            for group in groups:
                                repo.observe_reviewers(lease, group)
                            repo.observe_reviewers(lease, (child,))
                        saved = FinalizationRepository(path).read()
                        self.assertEqual(saved.reviewer_observations, (child,))
                        self.assertEqual(saved.reviewer_blocker, LOST_REVIEWER)
                        self.assertFalse(completed_mismatch_actors(saved))
                        self.assertEqual(self.blocker_after_child_success(saved), "finalization_reviewer_unknown")

    def test_only_a_changed_turn_of_the_same_actor_can_qualify_as_incidental(self):
        from task_governance_tool.review_finalization_repository import completed_mismatch_actors, LOST_REVIEWER

        with self.repo.serial(initial=self.record):
            pass
        with self.repo.serial() as lease:
            first = self.repo.observe_reviewers(lease, ((CHILD, TURN, "completed"),))
            changed = self.repo.observe_reviewers(lease, ((CHILD, OTHER, "completed"),))
            self.assertEqual(changed.reviewer_observations, first.reviewer_observations)
            self.assertEqual(changed.reviewer_blocker, "finalization_reviewer_mismatch")
            self.assertEqual(completed_mismatch_actors(changed), {CHILD})
            self.repo.advance(lease, registration="dispatching", originals=((CHILD, "d" * 64),))
            wrong = self.repo.observe_reviewers(lease, ((OTHER, TURN, "completed"),))
            self.assertEqual(wrong.reviewer_observations, first.reviewer_observations)
            self.assertEqual(wrong.reviewer_blocker, LOST_REVIEWER)
            unbound = self.repo.reviewer_unavailable(lease)
            self.assertEqual(unbound.reviewer_blocker, LOST_REVIEWER)
            self.assertFalse(completed_mismatch_actors(unbound))
