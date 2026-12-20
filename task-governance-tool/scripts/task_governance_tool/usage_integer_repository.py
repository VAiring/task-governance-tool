"""Numerical schema 11; only explicit Setup initializes or migrates."""

from .usage_integer_keys import TABLES
from .usage_reconciliation_repository import UsageReconciliationRepository
from .usage_unknown_membership import INTEGER_TABLES
from .usage_range_membership import INTEGER_TABLES as RANGE_TABLES


_MIGRATION = """CREATE TABLE usage_migrations (
    version INTEGER PRIMARY KEY CHECK(version IN (1,2,3,4,5,6,7,8,9,10,11)),
    name TEXT NOT NULL CHECK((version=1 AND name='response_collection') OR
      (version=2 AND name='turn_attribution') OR (version=3 AND name='immutable_usage_evidence') OR
      (version=4 AND name='review_wait_attribution') OR (version=5 AND name='incremental_collection') OR
      (version=6 AND name='response_attribution') OR (version=7 AND name='progressive_publication') OR
      (version=8 AND name='source_locators') OR (version=9 AND name='indexed_work_order') OR
      (version=10 AND name='reconciliation_changes') OR
      (version=11 AND name='integer_reconciliation_keys')))"""


class UsageIntegerReconciliationRepository(UsageReconciliationRepository):
    schema_statements = (_MIGRATION, *TABLES, *INTEGER_TABLES, *RANGE_TABLES,
        *(statement for statement in UsageReconciliationRepository.schema_statements[1:]
          if not statement.startswith(("CREATE TABLE usage_reconcile_unknown ",
                                       "CREATE INDEX usage_reconcile_unknown_key ",
                                       "CREATE TABLE usage_reconcile_range_bins ",
                                       "CREATE INDEX usage_reconcile_range_origins "))))
    migrations = (*UsageReconciliationRepository.migrations, (11, "integer_reconciliation_keys"))
    _previous_repositories = (UsageReconciliationRepository, *UsageReconciliationRepository._previous_repositories)

    def initialize(self):
        from .usage_integer_migration import initialize
        return initialize(self)

    def _integer_migration_stage(self, stage, source, destination):
        """Fault/measurement seam, never a persisted approval or progress flag."""

    def _configure_work(self, connection):
        super()._configure_work(connection)
        connection._usage_integer_unknown = True
        connection._usage_integer_ranges = True
