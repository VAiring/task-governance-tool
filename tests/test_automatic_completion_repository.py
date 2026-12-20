"""Transactions on a private copy of a real current Task database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from tests.test_automatic_completion_destination import short_name
from tests.verification_receipt_test_support import add_task, initialize_current
from task_governance_tool import automatic_completion_repository as progress
from task_governance_tool import review_handoff_transport as files
from task_governance_tool.review_handoff_transport import HandoffError
from task_governance_tool import schema_automatic_completion as schema
from task_governance_tool.delegated_verification_repository import Offer, WorkerReviewGrant
from task_governance_tool.sqlite_connection import connect_existing
from task_governance_tool.verification_runner_service import (
    DelegatedRunnerBasis, new_delegated_runner_attempt_id,
)


SOURCE = "sha256:" + "a" * 64
RESULT = "sha256:" + "b" * 64
OTHER = "sha256:" + "c" * 64


def offer(task, directory="reviews/Next", **changes):
    owner = task["ownership"]
    basis = DelegatedRunnerBasis(task["project_id"], task["task_id"], owner["execution_id"],
        owner["generation"], 1, 1, SOURCE, "a" * 40, SOURCE, SOURCE, SOURCE, SOURCE)
    return replace(Offer(basis, owner["owner_session_id"], "d" * 64, 1, directory, 2,
        "refs/heads/work", new_delegated_runner_attempt_id(), str(uuid4()), WorkerReviewGrant(),
        True, "Check the candidate"), **changes)


@contextmanager
def writer(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def install(db):
    for sql in schema.statements():
        db.execute(sql)


class AutomaticStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        repo, cls.template = initialize_current(Path(tmp.name))
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())):
            cls.first = add_task(cls.template, repo, title="first", review_tier=2)
        with patch.dict(os.environ, CODEX_THREAD_ID=str(uuid4())):
            cls.second = add_task(cls.template, repo, title="second", review_tier=2)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "candidate.sqlite"
        shutil.copyfile(self.template, self.path)
        self.db = connect_existing(self.path)
        self.addCleanup(self.db.close)
        with writer(self.db):
            install(self.db)
        self.request = self.prepare(offer(self.first))
        self.key = (self.request.project_id, self.request.task_id)
        self.launch = progress.Operation(progress.new_operation_id(), "runner", SOURCE)

    def prepare(self, value):
        return progress.Attempt.prepare(self.root, value)

    def test_isolated_delta_is_transactional_and_does_not_activate_a_version(self):
        with closing(connect_existing(self.template)) as template:
            def objects(c):
                return set(c.execute("SELECT type,name,sql FROM sqlite_schema"))
            original = objects(template)
            self.assertFalse(any(row[1].startswith("automatic_") for row in original))
            self.assertEqual(template.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], 40)
            self.assertEqual({row[1] for row in objects(self.db) - original if row[0] == "table"},
                             {"automatic_attempts", "automatic_operations"})
            self.assertEqual(list(template.execute("SELECT * FROM schema_migrations")),
                             list(self.db.execute("SELECT * FROM schema_migrations")))
            with self.assertRaisesRegex(RuntimeError, "interrupted"), writer(template):
                install(template)
                raise RuntimeError("interrupted")
            self.assertEqual(objects(template), original)
        self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(self.db.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_replay_requires_exact_fixed_request_and_original_spelling(self):
        same = self.prepare(offer(self.first))
        different = [self.prepare(offer(self.first, **fields)) for fields in (
            {"commit_message": "Other subject"}, {"parent_id": str(uuid4())},
            {"project_binding_generation": 2}, {"reviewers": 1}, {"worker_review": WorkerReviewGrant(effort="high")},
            {"basis": replace(offer(self.first).basis, plan_digest=OTHER)},
        )]
        with writer(self.db):
            self.assertEqual(progress.reserve(self.db, self.request), (self.request, True))
            self.assertEqual(progress.reserve(self.db, same), (self.request, False))
            for variant in different:
                with self.subTest(variant=variant.request_digest), self.assertRaises(progress.Conflict):
                    progress.reserve(self.db, variant)
        row = tuple(self.db.execute("SELECT * FROM automatic_attempts").fetchone())
        self.assertNotIn("Check the candidate", row)
        self.assertNotIn(SOURCE, row)

    def race(self, rival):
        barrier = Barrier(2)

        def reserve(request):
            with closing(connect_existing(self.path)) as db:
                barrier.wait(timeout=10)
                try:
                    with writer(db):
                        return progress.reserve(db, request)[1]
                except progress.Conflict:
                    return False

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(workers.map(reserve, (self.request, rival)), [True, False])
        self.assertEqual(self.db.execute("SELECT count(*) FROM automatic_attempts").fetchone()[0], 1)

    def test_distinct_parents_cannot_own_one_task(self):
        self.race(self.prepare(offer(self.first, "another/place", parent_id=str(uuid4()))))

    def test_distinct_tasks_cannot_reserve_one_destination(self):
        self.race(self.prepare(offer(self.second)))

    def test_created_after_reservation_keeps_key_and_rejects_alias(self):
        with writer(self.db):
            progress.reserve(self.db, self.request)
            stopped = progress.advance(self.db, self.request, state="stopped", stage="reservation",
                                       stop_reason="refusal")
        (self.root / "reviews").mkdir()
        self.assertEqual(self.prepare(offer(self.first)).directory_key, self.request.directory_key)
        (self.root / self.request.directory).mkdir()
        self.assertEqual(progress.reservation(self.db, self.prepare(offer(self.first))), stopped)
        alternate = "REVIEWS/next" if os.name == "nt" else self.request.directory
        rival = self.prepare(offer(self.second, alternate))
        self.assertEqual(rival.directory_key, self.request.directory_key)
        with self.assertRaises(progress.Conflict), writer(self.db):
            progress.reserve(self.db, rival)
        self.assertIsNone(progress.active(self.db, *self.key))

    @unittest.skipUnless(os.name == "nt", "Windows short names")
    def test_short_spelling_before_creation_cannot_split_a_reservation(self):
        # Observe the volume's alias in a separate, initially empty parent.
        probe = self.root / "probe" / "Review Reservation Directory"
        probe.mkdir(parents=True)
        alias = short_name(probe)
        short = f"new/{alias}/Slot"
        with self.assertRaisesRegex(HandoffError, "handoff_path_unsafe"):
            self.prepare(offer(self.first, short))

        parent = self.root / "new" / probe.name
        parent.mkdir(parents=True)
        self.assertEqual(short_name(parent), alias)
        long = f"new/{probe.name}/Slot"
        request = self.prepare(offer(self.second, long))
        replay = self.prepare(offer(self.second, long))
        with self.assertRaisesRegex(HandoffError, "handoff_path_unsafe"):
            self.prepare(offer(self.first, short))
        conflicting = self.prepare(offer(self.first, long.lower()))
        with writer(self.db):
            self.assertEqual(progress.reserve(self.db, request), (request, True))
            with self.assertRaises(progress.Conflict):
                progress.reserve(self.db, conflicting)
            self.assertEqual(progress.reserve(self.db, replay), (request, False))
        self.assertEqual(self.db.execute("SELECT count(*) FROM automatic_attempts").fetchone()[0], 1)

    @unittest.skipUnless(os.name == "nt", "Windows case rules")
    def test_case_rule_changes_cannot_create_a_second_reservation(self):
        # A change can affect an existing parent or an inherited rule
        # once a previously missing parent is created.
        for index, (before, first, second) in enumerate((
            (True, "ReviewSlot", "REVIEWslot"),
            (False, "reviews/NewSlot", "REVIEWS/NewSlot"),
        )):
            root = self.root / str(index)
            root.mkdir()
            parent = root if before else root / "reviews"
            original = offer(self.first, f"{index}/{first}")
            with patch.object(files, "_windows_case_sensitive", return_value=before):
                prior = self.prepare(original)
            with writer(self.db):
                progress.reserve(self.db, prior)
                progress.advance(self.db, prior, state="stopped", stage="reservation", stop_reason="refusal")
            parent.mkdir(exist_ok=True)
            with patch.object(files, "_windows_case_sensitive",
                              side_effect=lambda path: not before if path == parent else before):
                other = self.prepare(offer(self.second, f"{index}/{second}"))
                replay = self.prepare(original)
                self.assertTrue(files.same_handoff_directory(self.root, prior.directory, other.directory))
            with writer(self.db):
                for request in (other, replay):
                    with self.subTest(setting=before, directory=request.directory), self.assertRaises(progress.Conflict):
                        progress.reserve(self.db, request)
            self.assertEqual(self.db.execute("SELECT count(*) FROM automatic_attempts").fetchone()[0], index + 1)

    @unittest.skipUnless(os.name == "nt", "Windows short names")
    def test_reassigned_alias_cannot_reserve_either_destination(self):
        # Use the same physical parent, so the second directory can get
        # the first one's short name without changing volume settings.
        with TemporaryDirectory(prefix="Review Alpha ", dir=self.root) as first:
            alias = short_name(Path(first))
            with self.assertRaisesRegex(HandoffError, "handoff_path_unsafe"):
                self.prepare(offer(self.first, alias + "/Slot"))
        with TemporaryDirectory(prefix="Review Beta ", dir=self.root) as second:
            parent = Path(second)
            if short_name(parent) != alias:
                self.skipTest("Volume did not reassign the deleted directory's short name")
            literal = parent.name + "/Slot"
            for spelling in (alias + "/Slot", alias.lower() + "/slot"):
                self.assertTrue(files.same_handoff_directory(self.root, spelling, literal))
                with self.assertRaisesRegex(HandoffError, "handoff_path_unsafe"):
                    self.prepare(offer(self.first, spelling))
            request = self.prepare(offer(self.second, literal))
            with writer(self.db):
                self.assertEqual(progress.reserve(self.db, request), (request, True))
                self.assertEqual(progress.reserve(self.db, request), (request, False))

    @unittest.skipUnless(os.name == "nt", "Windows case rules")
    def test_distinct_sensitive_branches_keep_their_own_child_rules(self):
        with patch.object(files, "_windows_case_sensitive", return_value=True):
            lower = self.prepare(offer(self.first, "branch/Slot"))
        (self.root / "Branch").mkdir()
        with patch.object(files, "_windows_case_sensitive", side_effect=lambda path: path == self.root):
            upper = self.prepare(offer(self.second, "Branch/Slot"))
        self.assertEqual(lower.directory_key, upper.directory_key)
        self.assertEqual((lower.case_path, upper.case_path), ("branch/Slot", "Branch/"))
        # Each changed rule must find the neighbour within its own branch.
        with writer(self.db):
            for item in (upper, lower):
                self.assertEqual(progress.reserve(self.db, item), (item, True))
                self.assertEqual(progress.reservation(self.db, item), item)
            for item, changed in ((lower, "branch/"), (upper, "Branch/Slot")):
                with self.subTest(changed=changed), self.assertRaises(progress.Conflict):
                    progress.reservation(self.db, replace(item, case_path=changed))

    def test_expected_version_no_double_issue_and_atomic_transfer(self):
        with self.assertRaises(progress.Conflict):
            progress.reserve(self.db, self.request)
        with writer(self.db):
            progress.reserve(self.db, self.request)
            with self.assertRaises(progress.Conflict):
                progress.advance(self.db, self.request, state="admitted", stage="runner",
                                 issue=self.launch, resolved=(self.launch, RESULT))
            claimed = progress.advance(self.db, self.request, state="admitted", stage="runner", issue=self.launch)
        with writer(self.db):
            live = progress.advance(self.db, claimed, state="running", stage="runner")
            for stale in (self.request, claimed, replace(live, revision=0), replace(live, state="reserved")):
                with self.assertRaises(progress.Conflict):
                    progress.advance(self.db, stale, state="running", stage="runner")
            with self.assertRaises(progress.Conflict):
                progress.advance(self.db, live, state="running", stage="runner",
                                 resolved=(self.launch, RESULT), issue=replace(self.launch, operation_id=progress.new_operation_id()))
            self.assertEqual(progress.active(self.db, *self.key), live)
            self.assertEqual(progress.pending(self.db, *self.key)[0].operation, self.launch)
            review = progress.Operation(progress.new_operation_id(), "review", OTHER, slot=1)
            reviewing = progress.advance(self.db, live, state="running", stage="review",
                                          resolved=(self.launch, RESULT), issue=review)
            with self.assertRaises(progress.Conflict):
                progress.advance(self.db, reviewing, state="running", stage="review", resolved=(self.launch, RESULT))
        self.assertEqual([row.operation for row in progress.pending(self.db, *self.key)], [review])

    def test_interrupted_writer_rolls_back_the_business_change_and_both_control_rows(self):
        with writer(self.db):
            progress.reserve(self.db, self.request)
        with self.assertRaisesRegex(RuntimeError, "interrupt"), writer(self.db):
            self.db.execute("UPDATE tasks SET priority='urgent' WHERE task_id=?", (self.request.task_id,))
            progress.advance(self.db, self.request, state="admitted", stage="runner", issue=self.launch)
            self.assertTrue(self.db.in_transaction)
            with closing(connect_existing(self.path)) as peer:
                self.assertEqual(progress.active(peer, *self.key), self.request)
                self.assertFalse(progress.pending(peer, *self.key))
            raise RuntimeError("interrupt")
        self.assertEqual(self.db.execute("SELECT priority FROM tasks WHERE task_id=?",
                                       (self.request.task_id,)).fetchone()[0], self.first["priority"])
        self.assertEqual(progress.active(self.db, *self.key), self.request)
        self.assertFalse(progress.pending(self.db, *self.key))

    def test_pending_survives_handoff_late_result_never_dispatches_and_notice_does_not_block(self):
        successor = self.prepare(offer(self.first, "new/unused"))
        notice = progress.Operation(self.request.notification_id, "notice", OTHER)
        with writer(self.db):
            progress.reserve(self.db, self.request)
            live = progress.advance(self.db, self.request, state="admitted", stage="runner", issue=self.launch)
            ended = progress.advance(self.db, live, state="handed_off", stage="runner",
                                     stop_reason="unknown", issue=notice)
        with closing(connect_existing(self.path)) as other, writer(other):
            self.assertIsNone(progress.active(other, *self.key))
            outstanding = {row.operation.stage: row for row in progress.pending(other, *self.key)}
            self.assertEqual(set(outstanding), {"runner", "notice"})
            for stale in (live, ended):
                with self.assertRaises(progress.Conflict):
                    progress.advance(other, stale, state="running", stage="runner")
            with self.assertRaises(progress.Conflict):
                progress.reserve(other, successor)
            original = outstanding["runner"]
            self.assertTrue(progress.reconcile(other, original, RESULT))
            self.assertFalse(progress.reconcile(other, original, RESULT))
            with self.assertRaises(progress.Conflict):
                progress.reconcile(other, original, OTHER)
            with self.assertRaises(progress.Conflict):
                progress.reconcile(other, replace(original, attempt_id=successor.attempt_id), RESULT)
            self.assertEqual(progress.reserve(other, successor), (successor, True))
            self.assertEqual(progress.reservation(other, self.request), ended)
            self.assertTrue(progress.reconcile(other, outstanding["notice"], OTHER))
            self.assertEqual(progress.active(other, *self.key), successor)
            self.assertFalse(progress.pending(other, *self.key))

    def test_shared_operation_uses_one_origin_and_cannot_impersonate_an_attempt(self):
        op = progress.Operation(progress.new_operation_id(), "publication", SOURCE)
        with writer(self.db):
            item = progress.issue_shared(self.db, *self.key, OTHER, op)
            self.assertEqual(progress.pending(self.db, *self.key), (item,))
            with self.assertRaises(progress.Conflict):
                progress.issue_shared(self.db, *self.key, OTHER, replace(op, operation_id=progress.new_operation_id()))
            with self.assertRaises(progress.Conflict):
                progress.reserve(self.db, self.request)
            with self.assertRaises(progress.Conflict):
                progress.issue_shared(self.db, *self.key, self.request.attempt_id, op)
            self.assertTrue(progress.reconcile(self.db, item, RESULT))
            self.assertEqual(progress.reserve(self.db, self.request), (self.request, True))

    def test_notice_id_is_exclusive_before_handoff_for_automatic_and_shared_work(self):
        other = self.prepare(offer(self.second, "other/slot"))
        notice = progress.Operation(self.request.notification_id, "notice", SOURCE)
        with writer(self.db):
            progress.reserve(self.db, self.request)
            progress.reserve(self.db, other)
            with self.assertRaises(progress.Conflict):
                progress.advance(self.db, other, state="running", stage="runner",
                                 issue=replace(self.launch, operation_id=notice.operation_id))
            with self.assertRaises(progress.Conflict):
                progress.issue_shared(self.db, other.project_id, other.task_id, OTHER,
                                      replace(self.launch, operation_id=notice.operation_id))
            with self.assertRaises(progress.Conflict):
                progress.advance(self.db, other, state="handed_off", stage="reservation",
                                 stop_reason="interruption", issue=notice)
            progress.advance(self.db, self.request, state="handed_off", stage="reservation",
                             stop_reason="interruption", issue=notice)
        self.assertIsNone(progress.active(self.db, *self.key))
        self.assertEqual([item.operation for item in progress.pending(self.db, *self.key)], [notice])
        self.assertEqual(progress.active(self.db, other.project_id, other.task_id), other)

    def test_issued_ids_cannot_become_notification_ids_even_after_resolution(self):
        other = self.prepare(offer(self.second, "other/slot"))
        shared = replace(self.launch, operation_id=progress.new_operation_id(), stage="publication")
        with writer(self.db):
            progress.reserve(self.db, other)
            live = progress.advance(self.db, other, state="running", stage="runner", issue=self.launch)
            progress.advance(self.db, live, state="finished", stage="completion", resolved=(self.launch, RESULT))
            item = progress.issue_shared(self.db, other.project_id, other.task_id, OTHER, shared)
            progress.reconcile(self.db, item, RESULT)
            for op in (self.launch, shared):
                with self.subTest(op=op.stage), self.assertRaises(progress.Conflict):
                    progress.reserve(self.db, replace(self.request, notification_id=op.operation_id))
            self.assertEqual(progress.reserve(self.db, self.request), (self.request, True))

    def test_schema_keeps_notification_and_business_ids_disjoint(self):
        with writer(self.db):
            progress.reserve(self.db, self.request)
            progress.advance(self.db, self.request, state="running", stage="runner", issue=self.launch)
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE automatic_operations SET operation_id=?", (self.request.notification_id,))
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE automatic_attempts SET notification_id=?", (self.launch.operation_id,))

    def test_slot_and_round_are_part_of_issue_identity_and_not_nullable(self):
        review = progress.Operation(progress.new_operation_id(), "review", SOURCE, slot=1)
        with writer(self.db):
            progress.reserve(self.db, self.request)
            current = progress.advance(self.db, self.request, state="running", stage="review", issue=review)
            for invalid in (replace(review, operation_id=progress.new_operation_id()),
                            replace(review, slot=0, operation_id=progress.new_operation_id())):
                with self.assertRaises(progress.Conflict):
                    progress.advance(self.db, current, state="running", stage="review", issue=invalid)
            for fields in ({"slot": 2}, {"round_number": 1}):
                current = progress.advance(self.db, current, state="running", stage="review",
                    issue=replace(review, operation_id=progress.new_operation_id(), **fields))
            self.assertEqual(len(progress.pending(self.db, *self.key)), 3)
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE automatic_operations SET slot=NULL")

    def test_operation_cannot_cross_task_or_use_another_notification(self):
        with writer(self.db):
            progress.reserve(self.db, self.request)
            live = progress.advance(self.db, self.request, state="admitted", stage="runner", issue=self.launch)
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute("UPDATE automatic_operations SET task_id=?", (self.second["task_id"],))
            with self.assertRaises(progress.Conflict):
                progress.advance(self.db, live, state="stopped", stage="runner", stop_reason="failure",
                                 issue=progress.Operation(str(uuid4()), "notice", RESULT),
                                 resolved=(self.launch, RESULT))
            self.assertEqual(progress.pending(self.db, *self.key)[0].operation, self.launch)
            self.assertEqual(progress.active(self.db, *self.key), live)

    def test_lookup_plans_only_search_indexed_keys(self):
        with writer(self.db):
            count = 0
            for size in (0, 10, 1000):
                while count < size:
                    # Already observed independent names. Keep filesystem I/O outside the writer.
                    request = replace(self.request, directory=f"done/{count}", planned_generation=count + 1,
                                      directory_key=f"sha256:{count:064x}", notification_id=str(uuid4()),
                                      attempt_id=new_delegated_runner_attempt_id())
                    progress.reserve(self.db, request)
                    live = progress.advance(self.db, request, state="running", stage="runner", issue=self.launch)
                    progress.advance(self.db, live, state="finished", stage="completion",
                                     resolved=(self.launch, RESULT))
                    self.launch = replace(self.launch, operation_id=progress.new_operation_id())
                    count += 1
                with self.subTest(history=size):
                    self.assertIsNone(progress.active(self.db, *self.key))
                    self.assertFalse(progress.pending(self.db, *self.key))
                    self.assert_indexed_lookups()

    def assert_indexed_lookups(self):
        queries = [(progress._BY_ACTIVE, self.key), (progress._BY_PENDING, self.key),
                   (progress._BLOCKING, self.key)]
        directory = (self.key[0], self.request.directory_key, self.request.case_path)
        queries.extend((q, directory) for q in progress._BY_DIRECTORY)
        for sql, params in queries:
            plan = [row[3] for row in self.db.execute("EXPLAIN QUERY PLAN " + sql, params)]
            with self.subTest(plan=plan):
                self.assertTrue(all("SEARCH" in detail and "INDEX" in detail for detail in plan))
