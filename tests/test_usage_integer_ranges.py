"""Integer range storage preserves actual selection and affected attribution."""

from dataclasses import replace
import json
import os
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "task-governance-tool/scripts")]

from tests import test_usage_integer_unknown as unknown_checks
from tests.test_usage_attribution import interval, turn
from task_governance_tool import usage_integer_keys as dictionaries
from task_governance_tool import usage_reconciliation_membership as membership
from task_governance_tool.usage_attribution import _coverage
from task_governance_tool.usage_evidence import encode
from task_governance_tool.usage_integer_repository import UsageIntegerReconciliationRepository as Candidate
from task_governance_tool.usage_reconciliation_repository import UsageReconciliationRepository as Legacy
from task_governance_tool.usage_reconciliation_ranges import (
    MAX_CLOCK, consumers, coverage, enqueue_range, expand_range_page, range_bins, replace_range,
)
from task_governance_tool.usage_values import UsageError
from task_governance_tool.session_identity import CallerIdentity


THREAD = unknown_checks.THREAD
OTHER = "11234567-89ab-7cde-8fab-0123456789ab"
NAMESPACE = encode(["core-boundary", THREAD, "all", ""]).decode()
A, B = unknown_checks.A, unknown_checks.B


def value(thread=THREAD, first=10, last=20, exact=None):
    return {"thread_id": thread, "first": first, "last": last, "exact": exact}


def matches(item, thread, identity, clock):
    if item is None or item["thread_id"] != thread:
        return False
    if item["exact"] is not None:
        return item["exact"] == identity
    return clock is not None and item["first"] is not None and item["first"] <= clock <= item["last"]


class IntegerRangeTests(unittest.TestCase):
    make = unknown_checks.IntegerUnknownTests.make
    state = unknown_checks.IntegerUnknownTests.state
    drain = unknown_checks.IntegerUnknownTests.drain

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.candidate = self.make(Candidate, "candidate")

    def pair(self):
        return self.make(Legacy, "legacy"), self.candidate

    def change(self, repository, reason, current):
        with repository.connection(write=True) as connection:
            replace_range(connection, *reason, current)

    def bins(self, repository):
        with repository.connection() as connection:
            if isinstance(repository, Candidate):
                sql = ("SELECT t.thread_id,b.level,b.prefix,r.kind,r.origin FROM usage_reconcile_range_bins b "
                       "JOIN usage_thread_keys t USING(thread_key) JOIN usage_reason_keys r USING(reason_id)")
            else:
                sql = "SELECT * FROM usage_reconcile_range_bins"
            return set(map(tuple, connection.execute(sql)))

    def test_extreme_overlapping_ranges_multiple_reasons_threads_and_exact_turn_union(self):
        repositories = self.pair()
        cases = {("review", "whole"): value(first=0, last=MAX_CLOCK),
                 ("review", "one"): value(), ("wait", "two"): value(),
                 ("uncertainty", "edge"): value(first=MAX_CLOCK, last=MAX_CLOCK),
                 ("review", "other"): value(OTHER),
                 ("pending_input", "exact"): value(first=None, last=None, exact=turn(1)),
                 ("dependency", "quoted'\x00origin"): value(NAMESPACE, 0, MAX_CLOCK)}
        for repository in repositories:
            for reason, selected in cases.items():
                self.change(repository, reason, selected)
            with repository.connection() as connection:
                for thread in (THREAD, OTHER, NAMESPACE, "missing"):
                    for identity in (turn(1), turn(2)):
                        for clock in (None, 0, 9, 10, 15, 20, 21, MAX_CLOCK):
                            expected = {reason for reason, selected in cases.items() if matches(selected, thread, identity, clock)}
                            self.assertEqual(consumers(connection, thread, identity, clock), expected)
        self.assertEqual(self.bins(repositories[0]), self.bins(repositories[1]))

    def test_reason_replacement_clears_old_thread_bins_and_preserves_other_reasons(self):
        for repository in self.pair():
            self.change(repository, ("review", "one"), value())
            self.change(repository, ("review", "two"), value())
            self.change(repository, ("review", "one"), value(OTHER, 30, 40))
            with repository.connection() as connection:
                self.assertEqual(consumers(connection, THREAD, turn(1), 15), {("review", "two")})
                self.assertEqual(consumers(connection, OTHER, turn(1), 35), {("review", "one")})
            self.change(repository, ("review", "one"), value(OTHER, None, None, turn(2)))
            with repository.connection() as connection:
                self.assertEqual(consumers(connection, OTHER, turn(1), 35), set())
                self.assertEqual(consumers(connection, OTHER, turn(2), None), {("review", "one")})
            self.change(repository, ("review", "one"), value(first=None, last=None))
            self.change(repository, ("review", "two"), None)
            self.assertEqual(self.bins(repository), set())
            with repository.connection() as connection:
                self.assertEqual(connection.execute("SELECT count(*) FROM usage_reconcile_exact_turns").fetchone()[0], 0)

    def test_shared_reason_dictionary_and_integer_pairs_keep_exact_namespaces(self):
        with self.candidate.connection(write=True) as connection:
            membership.replace_contribution(connection, "uncertainty", "one", unknown=(("provider", "response"),))
            replace_range(connection, "uncertainty", "one", value(NAMESPACE))
            reason = dictionaries.reason_id(connection, "uncertainty", "one")
            self.assertEqual(connection.execute("SELECT count(*) FROM usage_reason_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT DISTINCT reason_id FROM usage_reconcile_unknown").fetchone()[0], reason)
            for thread_key, level, prefix, reason_id in connection.execute("SELECT * FROM usage_reconcile_range_bins"):
                self.assertTrue(all(type(item) is int for item in (thread_key, level, prefix, reason_id)))
                self.assertEqual(dictionaries.thread_for_id(connection, thread_key), NAMESPACE)
                self.assertEqual(reason_id, reason)
            self.assertFalse(list(connection.execute("PRAGMA foreign_key_check")))

    def test_missing_lookups_are_write_free_and_invalid_clock_still_rejects(self):
        self.change(self.candidate, ("review", "one"), value())
        self.change(self.candidate, ("wait", "exact"), value(OTHER, None, None, turn(1)))
        before = self.candidate.path.read_bytes()
        with self.candidate.connection() as connection:
            changes = connection.total_changes
            self.assertEqual(consumers(connection, "missing", turn(1), 10), set())
            self.assertEqual(consumers(connection, OTHER, turn(1), None), {("wait", "exact")})
            self.assertIsNone(dictionaries.thread_key(connection, "missing"))
            for clock in (-1, MAX_CLOCK + 1, True, 1.5, "10"):
                with self.subTest(clock=clock), self.assertRaises(UsageError):
                    consumers(connection, "missing", turn(1), clock)
            self.assertEqual(connection.total_changes, changes)
        self.assertEqual(self.candidate.path.read_bytes(), before)

    def test_coverage_preserves_missing_reversed_open_and_identity_endpoints(self):
        starts = {(THREAD, turn(number)): number * 10 for number in range(1, 6)}
        base = interval("task", "execution", 2, 4)
        cases = (base, replace(base, start_turn=None), replace(base, end_turn=None),
                 replace(base, start_turn=turn(4), end_turn=turn(2)), replace(base, closed=False),
                 replace(base, identity_only=True), replace(base, start_turn=turn(9), identity_only=True))
        for repository in self.pair():
            repository.register_session(CallerIdentity(THREAD))
            with repository.connection(write=True) as connection:
                connection.executemany("INSERT INTO usage_turns VALUES (?,?,?)",
                    [(thread, identity, clock) for (thread, identity), clock in starts.items()])
                for number, item in enumerate(cases):
                    expected, gaps = _coverage(item, starts)
                    selected = coverage(connection, item)
                    self.assertEqual(set(selected["diagnostics"]), gaps)
                    reason = "review", str(number)
                    replace_range(connection, *reason, selected)
                    actual = {key for key in {*starts, (THREAD, turn(9))}
                              if reason in consumers(connection, *key, starts.get(key))}
                    self.assertEqual(actual, expected)

    def test_partition_geometry_and_same_count_different_bins_are_exact(self):
        randomizer = random.Random(341)
        cases = [(0, 0), (0, MAX_CLOCK), (1, MAX_CLOCK - 1), (MAX_CLOCK, MAX_CLOCK)]
        cases.extend(tuple(sorted((randomizer.randrange(MAX_CLOCK), randomizer.randrange(MAX_CLOCK)))) for _ in range(100))
        for first, last in cases:
            expected = first
            bins = list(range_bins(first, last))
            self.assertLessEqual(len(bins), 126)
            for level, prefix in bins:
                self.assertEqual(prefix << level, expected)
                expected += 1 << level
            self.assertEqual(expected, last + 1)
        self.change(self.candidate, ("review", "one"), value(first=0, last=7))
        before = self.bins(self.candidate)
        self.change(self.candidate, ("review", "one"), value(first=8, last=15))
        after = self.bins(self.candidate)
        self.assertEqual(len(before), len(after))
        self.assertNotEqual(before, after)
        with self.candidate.connection() as connection:
            self.assertEqual(consumers(connection, THREAD, turn(1), 4), set())
            self.assertEqual(consumers(connection, THREAD, turn(1), 12), {("review", "one")})

    def test_reapplication_reopen_rollback_and_failed_insert_preserve_the_original(self):
        self.change(self.candidate, ("review", "one"), value())
        before = self.bins(self.candidate)
        self.change(self.candidate, ("review", "one"), value())
        self.assertEqual(self.bins(self.candidate), before)
        reopened = Candidate(self.candidate.path, *self.candidate.basis)
        self.assertEqual(reopened.initialize(), "current")
        self.assertEqual(self.bins(reopened), before)
        for failure in ("rollback", "storage"):
            with self.subTest(failure=failure), self.assertRaises(RuntimeError if failure == "rollback" else UsageError):
                with self.candidate.connection(write=True) as connection:
                    if failure == "storage":
                        connection.execute("CREATE TEMP TRIGGER fail_range BEFORE INSERT ON usage_reconcile_range_bins "
                                           "BEGIN SELECT RAISE(ABORT,'injected range failure'); END")
                    replace_range(connection, "review", "one", value(OTHER, 30, 40))
                    if failure == "rollback":
                        raise RuntimeError("fixture rollback")
            self.assertEqual(self.bins(self.candidate), before)
            with self.candidate.connection() as connection:
                self.assertIsNone(dictionaries.thread_key(connection, OTHER))
        self.change(self.candidate, ("review", "one"), value(OTHER, 30, 40))
        with self.candidate.connection() as connection:
            self.assertEqual(consumers(connection, OTHER, turn(1), 35), {("review", "one")})

    def test_both_lookup_directions_use_indexes_without_visiting_unrelated_history(self):
        for repository in self.pair():
            with repository.connection(write=True) as connection:
                replace_range(connection, "review", "selected", value(first=100000, last=100010))
                def measure():
                    steps = [0]
                    connection.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1) or 0, 1)
                    try:
                        self.assertEqual(consumers(connection, THREAD, turn(1), 100005), {("review", "selected")})
                    finally:
                        connection.set_progress_handler(None, 0)
                    return steps[0]
                small = measure()
                for number in range(300):
                    for label, start in (("past", number * 20), ("future", 200000 + number * 20)):
                        replace_range(connection, "review", f"{label}-{number}", value(first=start, last=start + 10))
                self.assertLessEqual(measure(), small + 100)
                traced = []
                connection.set_trace_callback(traced.append)
                consumers(connection, THREAD, turn(1), 100005)
                connection.set_trace_callback(None)
                [point_sql] = [sql for sql in traced if "json_each(" in sql and "usage_reconcile_range_bins bins" in sql]
                plans = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + point_sql)]
                self.assertTrue(any("SEARCH bins" in plan and "INDEX" in plan for plan in plans), plans)
                self.assertFalse(any("SCAN bins" in plan for plan in plans), plans)
                if isinstance(repository, Candidate):
                    sql, arguments = "DELETE FROM usage_reconcile_range_bins WHERE reason_id=?", (dictionaries.reason_id(connection, "review", "selected"),)
                else:
                    sql, arguments = "DELETE FROM usage_reconcile_range_bins WHERE kind=? AND origin=?", ("review", "selected")
                reverse = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + sql, arguments)]
                self.assertTrue(any("usage_reconcile_range_origins" in plan for plan in reverse), reverse)

    def test_foreign_keys_and_derived_reset_preserve_shared_dictionaries(self):
        self.change(self.candidate, ("review", "one"), value())
        self.candidate.deadline = float("inf")
        with self.candidate.connection(write=True) as connection:
            before = {table: tuple(map(tuple, connection.execute("SELECT * FROM " + table))) for table in (
                "usage_reason_keys", "usage_response_keys", "usage_thread_keys")}
            for sql in ("INSERT INTO usage_reconcile_range_bins VALUES (999999,0,0,999999)",
                        "DELETE FROM usage_reason_keys", "DELETE FROM usage_thread_keys"):
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(sql)
            for _ in range(16):
                if self.candidate._reset_reconciliation(connection):
                    break
            else:
                self.fail("finite fixture reset did not finish")
            self.assertEqual(connection.execute("SELECT count(*) FROM usage_reconcile_range_bins").fetchone()[0], 0)
            for table, rows in before.items():
                self.assertEqual(tuple(map(tuple, connection.execute("SELECT * FROM " + table))), rows)
            self.assertFalse(list(connection.execute("PRAGMA foreign_key_check")))

    def test_range_changes_requeue_old_and_new_turns_and_preserve_attribution(self):
        repositories = self.pair()
        points = ((THREAD, turn(1), 0), (THREAD, turn(2), 10), (THREAD, turn(3), 20),
                  (OTHER, turn(4), 10), (THREAD, turn(5), None))
        keys = {point[:2]: ("provider", "response-" + str(i)) for i, point in enumerate(points)}
        reasons = (("review", "one"), ("wait", "two"), ("uncertainty", "three"))
        configurations = {reason: None for reason in reasons}
        for repository in repositories:
            for thread in (THREAD, OTHER):
                repository.register_session(CallerIdentity(thread))
            with repository.connection(write=True) as connection:
                for i, (thread, identity, clock) in enumerate(points):
                    if clock is not None:
                        connection.execute("INSERT INTO usage_turns VALUES (?,?,?)", (thread, identity, clock))
                    connection.execute("INSERT INTO usage_responses VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (*keys[thread, identity], thread, identity, "model", "low", i + 1, 1, i + 2, 0, 0, 0))
                membership._mark_keys(connection, keys.values())
            self.drain(repository)
        actions = ((reasons[0], value(first=0, last=10)), (reasons[1], value(first=10, last=20)),
                   (reasons[2], value(first=10, last=10)), (reasons[0], value(OTHER, 10, 10)),
                   (reasons[1], value(first=None, last=None, exact=turn(5))), (reasons[2], None),
                   (reasons[0], None), (reasons[1], None), (reasons[0], value(first=0, last=10)),
                   (reasons[0], value(first=0, last=10)))
        for reason, selected in actions:
            previous = configurations[reason]
            configurations[reason] = selected
            affected = {point[:2] for point in points if matches(previous, *point) or matches(selected, *point)}
            for repository in repositories:
                with repository.connection(write=True) as connection:
                    enqueue_range(connection, previous)
                    enqueue_range(connection, selected)
                    replace_range(connection, *reason, selected)
                    for _ in range(32):
                        if expand_range_page(connection, limit=1) is None:
                            break
                    else:
                        self.fail("finite range expansion did not finish")
                    queued = set(map(tuple, connection.execute("SELECT * FROM usage_reconcile_overlay_turn_work")))
                    self.assertTrue(affected.issubset(queued))
                    for thread, identity, clock in points:
                        if (thread, identity) not in queued:
                            continue
                        selected_reasons = consumers(connection, thread, identity, clock)
                        for contribution in reasons:
                            key_set = (keys[thread, identity],) if contribution in selected_reasons else ()
                            origin = encode([contribution[1], thread, identity]).decode()
                            member = A if contribution[0] == "review" else B
                            membership.replace_contribution(connection, contribution[0], origin,
                                owners=((*key, member) for key in key_set) if contribution[0] != "uncertainty" else (),
                                unknown=key_set if contribution[0] == "uncertainty" else ())
                        connection.execute("DELETE FROM usage_reconcile_overlay_turn_work WHERE thread_id=? AND turn_id=?", (thread, identity))
                self.drain(repository)
            self.assertEqual(self.state(repositories[0]), self.state(repositories[1]))
            with self.candidate.connection() as connection:
                for point in points:
                    chosen = {item for item, configured in configurations.items() if matches(configured, *point)}
                    owners = {A if item[0] == "review" else B for item in chosen if item[0] != "uncertainty"}
                    uncertain = any(item[0] == "uncertainty" for item in chosen)
                    row = connection.execute("SELECT c.assignment,c.members,r.unknown FROM usage_reconcile_response_result r "
                        "LEFT JOIN usage_reconcile_components c USING(component_id) WHERE r.provider=? AND r.response_id=?", keys[point[:2]]).fetchone()
                    self.assertEqual(row[2], int(uncertain))
                    self.assertEqual(set(json.loads(row[1])) if row[1] else set(), owners)
                    expected = ("partial" if uncertain else "shared" if len(owners) > 1 else "exclusive") if owners else None
                    self.assertEqual(row[0], expected)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Integer range checks on an explicit scratch root")
    parser.add_argument("--scratch-root", type=Path, required=True)
    arguments = parser.parse_args()
    if not arguments.scratch_root.is_absolute():
        parser.error("scratch root must be absolute")
    scratch = arguments.scratch_root.resolve(strict=True)
    if not scratch.is_dir():
        parser.error("scratch root must be an existing directory")
    for name in ("TEMP", "TMP", "SQLITE_TMPDIR"):
        os.environ[name] = str(scratch)
    tempfile.tempdir = str(scratch)
    unittest.main(module=None, argv=[sys.argv[0], "tests.test_usage_integer_keys",
        "tests.test_usage_integer_unknown", "tests.test_usage_integer_ranges", "-v"])
