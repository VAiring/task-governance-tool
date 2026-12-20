"""Reviewed static inventory, paired with native API differential tests.

This inventories attribute access as well as calls, so bound-method aliases
cannot disappear from the map. It is not a general Python type/dataflow proof.

Connection ownership behind the refreshed application entries:
- evidence_incremental_repository borrows publication's operation-local,
  query-only storage connection; selected closure helpers borrow that same
  observed connection, and publication metadata uses the initialized writer.
- review_continuation_repository borrows the caller's connection; native and
  collected registration reach it through storage.connect_initialized, and
  read-only preparation uses storage.connect_initialized_readonly.
- review_wait_control_observation opens sqlite_connection.connect_readonly.
- task_show_projection borrows CLI read_task_detail's initialized Task read,
  or task-context's retained connection from that same shared read boundary.
Those storage openers delegate to sqlite_connection, then connect_traced and
its default observed cursor. Injected test connections and logging suppression
retain their existing exceptions; an inventory entry does not enable logging.

schema_integrated_subject borrows the same Setup writer. The manifest subject
lookup uses its caller's admitted evidence connection. Delegation and worker
review journals use the traced connection owned by ReviewWaitRepository.
delegated_verification.execute calls the Git finalizer. sqlite_connection's
read probe uses the query-only connection it just opened.

The usage_reconciliation modules borrow the admitted numerical connection from
UsageRepository and the operation-local read-only core connection supplied by
usage_evidence_service/usage_locator_collection. Both retain the observed SQL
cursor. Separate stage transactions persist only numerical work; no direct
native SQL dispatch, connection bypass or core writer is added.

usage_continuation_repository borrows the same admitted observed numerical
connection for bounded traversal. Operational state adds no SQL opener.
usage_recovery_storage's existing query-only rollback admission uses
sqlite_connection.connect_existing, retaining the observed connection for its
PRAGMA and transaction start; no new dispatch was added by absence scheduling.

protection_repository reads isolated copies through sqlite_connection's observed
reader. Source copying borrows the existing backup/Usage repositories; the
destination uses connect_traced. Live core/Usage databases are never written.

schema_evidence_reference_index borrows Setup's observed storage connection.
It owns the migration transaction and restores connection flags on every exit;
the source-query consumers borrow their caller's admitted snapshot as before.

async_backup_repository reads the restoration epoch through the existing
observed control snapshot, or a zero-wait sqlite_connection.connect_readonly
for runtime observation. It adds no native dispatch or unobserved connection.

tasks and contracts borrow the existing writer. Their shared Task savepoint
cleanup replaces duplicated SQL dispatch without bypassing the observed
connection; the outer caller still owns commit/close.

schema_verification_procedures uses Setup's observed migration connection for
the schema-39 delta and preservation audit. verification_procedure_repository
borrows the existing Task writer or delegated Runner's admitted read snapshot;
it owns neither a new connection nor a direct native dispatch.

The isolated automatic completion repository borrows the caller's observed
business connection, as do completion history, prior notices and Runner
records. Worker events use the traced review wait connection. review_resume
calls the same Git finalizer as the original verification entry.
Setup's Usage integer migration opens both its existing and temporary
connections through sqlite_connection. The copy uses the separate backup API.
"""
import ast
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'task-governance-tool/scripts/task_governance_tool'
API = {'execute', 'executemany', 'executescript', 'fetchone', 'fetchmany', 'fetchall'}
# These are fixed-target Git finalizers, not database APIs (all occurrences).
NON_SQL = {'delegated_verification.py', 'review_handoff.py', 'review_resume.py',
           'review_wait_runtime/managed_direct.py', 'verification_entry.py'}
# File lifetime protection delegates native methods without owning SQL. The
# observed subclass still owns enabled execution/fetch instrumentation.
INFRASTRUCTURE = {'sqlite_file_access.py', 'sqlite_sql_trace.py', 'sqlite_transaction_trace.py'}
FIXTURE = ROOT / 'tests/fixtures/sql_api_inventory.json'


def inventory():
    owners = {}
    escapes = []
    for path in sorted(PACKAGE.rglob('*.py')):
        name = path.relative_to(PACKAGE).as_posix()
        tree = ast.parse(path.read_text(encoding='utf-8'))
        counts = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in API:
                counts[node.attr] = counts.get(node.attr, 0) + 1
            if isinstance(node, ast.Call) and name not in INFRASTRUCTURE:
                # Explicit native dispatch and dynamic dispatch need review,
                # unlike bound aliases which retain the observed instance.
                if isinstance(node.func, ast.Attribute) and node.func.attr in API:
                    owner = ast.unparse(node.func.value)
                    if 'sqlite3.Cursor' in owner or 'sqlite3.Connection' in owner:
                        escapes.append([name, node.lineno, 'native_dispatch'])
                if isinstance(node.func, ast.Name) and node.func.id == 'getattr' and len(node.args) > 1:
                    key = node.args[1]
                    if isinstance(key, ast.Constant) and key.value in API:
                        escapes.append([name, node.lineno, 'dynamic_dispatch'])
        if counts and name not in INFRASTRUCTURE:
            owners[name] = {'kind': 'non_sql_finalizer' if name in NON_SQL else 'observed_connection',
                            'attributes': dict(sorted(counts.items()))}
    return {'owners': owners, 'dispatch_requiring_review': escapes}


class SQLInventoryTests(unittest.TestCase):
    def test_application_sql_inventory_has_no_unreviewed_paths(self):
        actual = inventory()
        self.assertEqual(actual, json.loads(FIXTURE.read_text(encoding='utf-8')))
        self.assertEqual(actual['dispatch_requiring_review'], [])
