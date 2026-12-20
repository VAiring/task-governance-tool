"""Real Receipt admission and incremental reviewer participation versus full."""

from contextlib import closing
import os
import unittest
from unittest import mock

from tests import test_usage_collected_review as support
from tests.review_answer_fixture_support import review_fixture
from tests.test_usage_attribution import THREAD
from task_governance_tool import review_answer_provenance, storage, tasks, usage_reconciliation_core
from task_governance_tool.usage_reconciliation_runtime import advance_initial
from task_governance_tool.usage_values import UsageError
from task_governance_tool.usage_reconciliation_repository import UsageReconciliationRepository
from task_governance_tool.usage_evidence import snapshot
from task_governance_tool.usage_response_repository import component_identity


class ReviewTests(unittest.TestCase):
    items = support.CollectedReviewUsageTests.items
    register = support.CollectedReviewUsageTests.register
    source = support.CollectedReviewUsageTests.source
    read_display = support.CollectedReviewUsageTests.read_display
    records = support.CollectedReviewUsageTests.records
    write = support.CollectedReviewUsageTests.write
    ingest = support.CollectedReviewUsageTests.ingest

    def setUp(self):
        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": THREAD}):
            self.fixture = self.enterContext(review_fixture(schema_version=35))
        self.root = self.fixture.repo
        self.logs = self.root / "usage-review-logs"
        self.logs.mkdir()
        basis = self.fixture.basis
        self.repository = UsageReconciliationRepository(self.root / "candidate.sqlite", basis["project_id"],
            basis["project_path_hash"], basis["project_binding_generation"])
        self.repository.initialize()

    def reader(self):
        return closing(storage.connect_initialized_readonly(self.fixture.target, operation_local=True))

    def assert_same(self):
        index, _ = self.repository.prepare_publication(self.reader)
        with self.repository.connection() as connection, self.reader() as core:
            projected = self.repository.attribution(core)
            expected = [snapshot(self.repository.basis[0], item) for item in projected["components"]]
            actual = [self.repository._snapshot(connection, connection.execute("SELECT * FROM usage_snapshots WHERE snapshot_id=?", (identity,)).fetchone())
                      for identity in index["current_snapshot_ids"]]
            def comparable(value):
                return {key: item for key, item in value.items() if key not in {"predecessors", "snapshot_id"}}
            self.assertEqual(list(map(comparable, sorted(actual, key=component_identity))),
                             list(map(comparable, sorted(expected, key=component_identity))))
        return index

    def test_reviewer_only_stream_does_not_inherit_nonexistent_owner_stream_gap(self):
        item, = self.items()
        self.register((item,))
        source = self.source(item.session_binding.session_id)
        self.write(source, self.records(source.thread_id))
        self.ingest(source)
        self.assert_same()

    def test_delayed_receipt_reconciles_without_new_numerical_records(self):
        items = self.items((1, 2))
        self.register(items[:1])
        for number, item in enumerate(items):
            source = self.source(item.session_binding.session_id)
            self.write(source, self.records(source.thread_id, prefix=f"review-{number}-"))
            self.ingest(source)
        before = self.assert_same()
        self.register(items[1:])
        after = self.assert_same()
        self.assertNotEqual(before["current_snapshot_ids"], after["current_snapshot_ids"])

    def check_writer_during_collection(self, collect):
        items = self.items((1, 2))
        self.register(items[:1])
        for number, item in enumerate(items):
            source = self.source(item.session_binding.session_id)
            self.write(source, self.records(source.thread_id, prefix=f"slot-{number}-"))
            self.ingest(source)
        validate = review_answer_provenance.validate_provenance_v2
        registered = []

        def validate_during_update(*args, **kwargs):
            # Interleave genuine independent commits at the first answer check.
            # Registration validates its own answer, so remove the probe first.
            with mock.patch.object(review_answer_provenance, "validate_provenance_v2", validate):
                if not registered:
                    registered.append(self.register(items[1:]))
                    with closing(storage.connect_initialized(self.fixture.target)) as core, core:
                        tasks.edit_task(core, self.fixture.target.project, self.fixture.task_id,
                            database_target=self.fixture.target, caller=self.fixture.caller,
                            title="Committed during numerical reconciliation")
            return validate(*args, **kwargs)

        with mock.patch.object(review_answer_provenance, "validate_provenance_v2", validate_during_update):
            with self.assertRaises(UsageError) as failure:
                collect(self.repository, self.reader)
        self.assertEqual(failure.exception.code, "usage_pending")
        self.assertEqual(len(registered), 1)
        self.repository = UsageReconciliationRepository(self.repository.path, *self.repository.basis)
        with self.repository.connection() as numerical, self.reader() as core:
            self.assertIsNone(usage_reconciliation_core.cursor(numerical))
            self.assertIsNone(numerical.execute("SELECT 1 FROM usage_reconcile_core_inputs").fetchone())
            self.assertEqual(core.execute("SELECT COUNT(*) FROM review_receipts WHERE task_id=?",
                (self.fixture.task_id,)).fetchone()[0], 2)
            self.assertEqual(core.execute("SELECT title FROM tasks WHERE task_id=?",
                (self.fixture.task_id,)).fetchone()[0], "Committed during numerical reconciliation")
        self.assert_same()

    def test_review_and_task_writes_during_continuation_discard_stale_page(self):
        self.check_writer_during_collection(advance_initial)

    def test_review_and_task_writes_during_participant_discovery_discard_stale_page(self):
        self.check_writer_during_collection(UsageReconciliationRepository.discover_participants)


if __name__ == "__main__":
    unittest.main()
