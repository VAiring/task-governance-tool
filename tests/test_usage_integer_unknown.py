"""Compare actual membership writers and classification across both layouts."""

import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "task-governance-tool/scripts")]

from task_governance_tool import usage_integer_keys as dictionaries
from task_governance_tool import usage_unknown_membership as unknown
from task_governance_tool import usage_reconciliation_membership as membership
from task_governance_tool.usage_integer_repository import UsageIntegerReconciliationRepository as Candidate
from task_governance_tool.usage_reconciliation_repository import UsageReconciliationRepository as Legacy
from task_governance_tool.usage_reconciliation_totals import totals
from task_governance_tool.usage_values import UsageError


A, B = ("tg_execution_" + value * 16 for value in "ab")
THREAD = "01234567-89ab-7cde-8fab-0123456789ab"
TURN = "21234567-89ab-7cde-8fab-0123456789ab"
KEYS = (("provider-a", "same"), ("provider-b", "same"), ("provider-a", "other"))


class IntegerUnknownTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.candidate = self.make(Candidate, "candidate")

    def make(self, repository, name):
        value = repository(self.root / (name + ".sqlite"), "unknown-fixture", "a" * 64, 1)
        self.assertEqual(value.initialize(), "initialized")
        return value

    def seed(self, repository):
        with repository.connection(write=True) as connection:
            for ordinal, (provider, response) in enumerate(KEYS, 1):
                connection.execute("INSERT INTO usage_responses VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (provider, response, THREAD, TURN, "model", "low", ordinal * 10, ordinal + 1,
                     ordinal * 11 + 1, None if ordinal == 3 else 0, 0, 0))
            membership.replace_contribution(connection, "base", "owners",
                owners=((*key, A) for key in KEYS))
            membership.replace_contribution(connection, "review", "second-owner", owners=((*KEYS[2], B),))
        self.drain(repository)

    def replace(self, repository, kind, origin, values=()):
        with repository.connection(write=True) as connection:
            return membership.replace_contribution(connection, kind, origin, unknown=values)

    def drain(self, repository):
        with repository.connection(write=True) as connection:
            for key in tuple(connection.execute("SELECT * FROM usage_reconcile_response_work ORDER BY provider,response_id")):
                membership.reconcile_response(connection, *key)

    def state(self, repository):
        with repository.connection() as connection:
            if isinstance(repository, Candidate):
                sql = ("SELECT r.kind,r.origin,p.provider,p.response_id FROM usage_reconcile_unknown u "
                       "JOIN usage_reason_keys r USING(reason_id) JOIN usage_response_keys p USING(response_key)")
            else:
                sql = "SELECT * FROM usage_reconcile_unknown"
            result = {"unknown": sorted(map(tuple, connection.execute(sql))), "totals": totals(connection)}
            for table in ("usage_responses", "usage_reconcile_membership", "usage_reconcile_gaps",
                          "usage_reconcile_response_result", "usage_reconcile_components",
                          "usage_reconcile_component_executions", "usage_reconcile_source_admissions"):
                result[table] = sorted(map(tuple, connection.execute("SELECT * FROM " + table)))
            return result

    def queues(self, repository):
        with repository.connection() as connection:
            return {table: sorted(map(tuple, connection.execute("SELECT * FROM " + table))) for table in (
                "usage_reconcile_response_work", "usage_reconcile_execution_work",
                "usage_reconcile_component_work", "usage_reconcile_overlay_turn_work")}

    def test_integer_pairs_round_trip_both_directions_and_keep_provider_identity(self):
        reasons = (("base", "同じ'\x00理由"), ("review", "同じ'\x00理由"))
        for kind, origin in reasons:
            self.replace(self.candidate, kind, origin, (*KEYS, KEYS[0]))
        with self.candidate.connection() as connection:
            self.assertEqual([row[1] for row in connection.execute("PRAGMA table_info(usage_reconcile_unknown)")],
                             ["reason_id", "response_key"])
            for reason in reasons:
                self.assertEqual(unknown.responses_for_reason(connection, *reason), set(KEYS))
            for key in KEYS:
                self.assertEqual(unknown.reasons_for_response(connection, *key), set(reasons))
                self.assertTrue(unknown.has_response(connection, *key))
            decoded = set()
            for reason, response in connection.execute("SELECT * FROM usage_reconcile_unknown"):
                self.assertIs(type(reason), int)
                self.assertIs(type(response), int)
                decoded.add((*dictionaries.reason_for_id(connection, reason),
                             *dictionaries.response_for_id(connection, response)))
            self.assertEqual(decoded, {(*reason, *key) for reason in reasons for key in KEYS})
            self.assertFalse(list(connection.execute("PRAGMA foreign_key_check")))

    def test_incremental_classification_queues_and_full_rebuild_match_legacy(self):
        legacy = self.make(Legacy, "legacy")
        for repository in (legacy, self.candidate):
            self.seed(repository)
        actions = (("uncertainty", "one", (KEYS[0], KEYS[0])),
                   ("review", "two", (KEYS[0], KEYS[1])),
                   ("uncertainty", "one", ()),
                   ("review", "two", (KEYS[0], KEYS[1])),
                   ("review", "two", ()),
                   ("order", "one", (KEYS[2],)),
                   ("order", "one", ()))
        current = {}
        expected_counts = (1, 2, 2, 2, 0, 1, 0)
        for ordinal, (kind, origin, values) in enumerate(actions):
            with self.subTest(action=ordinal):
                self.assertEqual(self.replace(legacy, kind, origin, values),
                                 self.replace(self.candidate, kind, origin, values))
                self.assertEqual(self.queues(legacy), self.queues(self.candidate))
                for repository in (legacy, self.candidate):
                    self.drain(repository)
                self.assertEqual(self.state(legacy), self.state(self.candidate))
                self.assertEqual(self.queues(legacy), self.queues(self.candidate))
                self.assertEqual(self.state(self.candidate)["totals"]["unknown"]["response_count"], expected_counts[ordinal])
                current[kind, origin] = values
                if ordinal in (2, 5):
                    rebuilt = self.make(Candidate, "rebuilt-" + str(ordinal))
                    self.seed(rebuilt)
                    for reason, members in current.items():
                        self.replace(rebuilt, *reason, members)
                    self.drain(rebuilt)
                    self.assertEqual(self.state(rebuilt), self.state(self.candidate))

    def test_two_reasons_require_last_removal_before_reclassification(self):
        self.seed(self.candidate)
        for reason in ("one", "two"):
            self.replace(self.candidate, "uncertainty", reason, (KEYS[0],))
        self.drain(self.candidate)
        self.replace(self.candidate, "uncertainty", "one")
        self.drain(self.candidate)
        with self.candidate.connection() as connection:
            self.assertEqual(unknown.reasons_for_response(connection, *KEYS[0]), {("uncertainty", "two")})
        self.assertEqual(self.state(self.candidate)["totals"]["unknown"]["response_count"], 1)
        self.replace(self.candidate, "uncertainty", "two")
        self.drain(self.candidate)
        self.assertEqual(self.state(self.candidate)["totals"]["unknown"]["response_count"], 0)

    def test_same_row_counts_with_different_pairs_are_not_treated_as_equal(self):
        self.seed(self.candidate)
        self.replace(self.candidate, "order", "one", (KEYS[0],))
        self.drain(self.candidate)
        before = self.state(self.candidate)
        self.replace(self.candidate, "order", "one", (KEYS[1],))
        self.drain(self.candidate)
        after = self.state(self.candidate)
        self.assertEqual(len(before["unknown"]), len(after["unknown"]))
        self.assertEqual(before["totals"]["unknown"]["response_count"], after["totals"]["unknown"]["response_count"])
        self.assertNotEqual(before["unknown"], after["unknown"])
        self.assertNotEqual(before["usage_reconcile_response_result"], after["usage_reconcile_response_result"])
        self.assertNotEqual(before["totals"]["unknown"]["models"], after["totals"]["unknown"]["models"])

    def test_all_lookups_are_read_only_and_do_not_allocate_missing_keys(self):
        self.replace(self.candidate, "base", "one", (KEYS[0],))
        before = self.candidate.path.read_bytes()
        with self.candidate.connection() as connection:
            changes = connection.total_changes
            self.assertEqual(unknown.responses_for_reason(connection, "base", "one"), {KEYS[0]})
            self.assertEqual(unknown.responses_for_reason(connection, "base", "missing"), set())
            self.assertEqual(unknown.reasons_for_response(connection, *KEYS[0]), {("base", "one")})
            self.assertEqual(unknown.reasons_for_response(connection, "missing", "same"), set())
            self.assertFalse(unknown.has_response(connection, "missing", "same"))
            self.assertEqual(unknown.base_responses(connection, (KEYS[0], ("missing", "same"))), {KEYS[0]})
            self.assertEqual(connection.total_changes, changes)
        self.assertEqual(self.candidate.path.read_bytes(), before)

    def test_overlay_union_keeps_its_kind_filter_and_requested_key_boundary(self):
        legacy = self.make(Legacy, "legacy")
        for repository in (legacy, self.candidate):
            for kind, origin, members in (("base", "one", (KEYS[0],)),
                ("uncertainty", "two", (KEYS[0],)), ("review", "three", (KEYS[1],)),
                ("wait", "four", (KEYS[2],)), ("order", "five", (KEYS[1],))):
                self.replace(repository, kind, origin, members)
            with repository.connection() as connection:
                self.assertEqual(unknown.base_responses(connection, KEYS), {KEYS[0], KEYS[1]})
                self.assertEqual(unknown.base_responses(connection, (KEYS[2],)), set())
            self.replace(repository, "order", "five")
            with repository.connection() as connection:
                self.assertEqual(unknown.base_responses(connection, KEYS), {KEYS[0]})
                self.assertTrue(unknown.has_response(connection, *KEYS[1]))

    def test_rollback_and_failed_write_leave_no_dictionary_or_membership_rows(self):
        self.seed(self.candidate)
        before = self.state(self.candidate)
        for failure in ("rollback", "storage"):
            with self.subTest(failure=failure), self.assertRaises(RuntimeError if failure == "rollback" else UsageError):
                with self.candidate.connection(write=True) as connection:
                    if failure == "storage":
                        connection.execute("CREATE TEMP TRIGGER fail_unknown BEFORE INSERT ON usage_reconcile_unknown "
                                           "BEGIN SELECT RAISE(ABORT,'injected fixture failure'); END")
                    membership.replace_contribution(connection, "order", "transient", unknown=(KEYS[0],))
                    if failure == "rollback":
                        self.drain_in_connection(connection)
                        raise RuntimeError("fixture rollback")
            self.assertEqual(self.state(self.candidate), before)
            with self.candidate.connection() as connection:
                self.assertIsNone(dictionaries.reason_id(connection, "order", "transient"))
                self.assertEqual(connection.execute("SELECT count(*) FROM usage_response_keys").fetchone()[0], 0)
        self.assertTrue(self.replace(self.candidate, "order", "transient", (KEYS[0],)))
        self.drain(self.candidate)
        self.assertEqual(self.state(self.candidate)["totals"]["unknown"]["response_count"], 1)

    def drain_in_connection(self, connection):
        for key in tuple(connection.execute("SELECT * FROM usage_reconcile_response_work")):
            membership.reconcile_response(connection, *key)

    def test_reapplication_is_write_free_and_reopen_preserves_exact_pairs(self):
        for repository in (self.make(Legacy, "legacy"), self.candidate):
            self.replace(repository, "base", "one", (*KEYS, KEYS[0]))
            with repository.connection(write=True) as connection:
                before = connection.total_changes
                self.assertFalse(membership.replace_contribution(connection, "base", "one", unknown=KEYS))
                self.assertEqual(connection.total_changes, before)
            reopened = type(repository)(repository.path, *repository.basis)
            self.assertEqual(reopened.initialize(), "current")
            with reopened.connection() as connection:
                self.assertEqual(unknown.responses_for_reason(connection, "base", "one"), set(KEYS))

    def test_foreign_keys_reject_invalid_pairs_and_deletion_of_used_dictionary(self):
        self.replace(self.candidate, "base", "one", (KEYS[0],))
        before = self.state(self.candidate)
        with self.candidate.connection(write=True) as connection:
            for sql in ("INSERT INTO usage_reconcile_unknown VALUES (999999,999999)",
                        "DELETE FROM usage_reason_keys", "DELETE FROM usage_response_keys"):
                with self.assertRaises(sqlite3.IntegrityError):
                    connection.execute(sql)
            self.assertFalse(list(connection.execute("PRAGMA foreign_key_check")))
        self.assertEqual(self.state(self.candidate), before)

    def test_reset_clears_derived_membership_but_keeps_shared_keys_and_originals(self):
        self.seed(self.candidate)
        self.replace(self.candidate, "base", "one", KEYS)
        self.drain(self.candidate)
        self.candidate.deadline = float("inf")
        with self.candidate.connection(write=True) as connection:
            before = {table: tuple(map(tuple, connection.execute("SELECT * FROM " + table))) for table in (
                "usage_reason_keys", "usage_response_keys", "usage_thread_keys", "usage_responses")}
            for _ in range(16):
                if self.candidate._reset_reconciliation(connection):
                    break
            else:
                self.fail("finite fixture reset did not finish")
            self.assertEqual(connection.execute("SELECT count(*) FROM usage_reconcile_unknown").fetchone()[0], 0)
            for table, rows in before.items():
                self.assertEqual(tuple(map(tuple, connection.execute("SELECT * FROM " + table))), rows)
            self.assertFalse(list(connection.execute("PRAGMA foreign_key_check")))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Integer unknown-membership checks on an explicit scratch root")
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
                                   "tests.test_usage_integer_unknown", "-v"])
