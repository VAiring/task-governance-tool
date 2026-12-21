"""Real SQLite/process contention; POSIX negative control is never emulated."""
from contextlib import closing, ExitStack
import ast
from collections import Counter
import gc
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import weakref
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'task-governance-tool/scripts'
sys.path.insert(0, str(SCRIPTS))
from task_governance_tool import sqlite_connection as connections
from task_governance_tool import sqlite_file_access as files
from task_governance_tool.review_wait_control_observation import ReviewWaitControlObservation
from task_governance_tool.review_wait_runtime.review_wait_repository import ReviewWaitRepository
from task_governance_tool.state_paths import hash_physical_file, StatePathError
from task_governance_tool.usage_repository import UsageRepository


CHILD = r'''
import json, sqlite3, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from task_governance_tool.review_wait_runtime.review_wait_repository import ReviewWaitRepository, RepositoryError
try:
    if sys.argv[3] == 'lease':
        repo = ReviewWaitRepository(Path(sys.argv[1]))
        with repo._lease(), repo._connection(write=True) as c:
            c.execute("UPDATE probe SET child='child'")
    else:
        c = sqlite3.connect(sys.argv[1], timeout=0)
        try:
            c.execute('BEGIN IMMEDIATE')
            c.execute("UPDATE probe SET child='child'")
            c.commit()
        finally:
            c.close()
    result = {'committed': True}
except (sqlite3.Error, RepositoryError) as error:
    cause = error.__context__ if isinstance(error, RepositoryError) else error
    result = {'committed': False, 'code': getattr(cause, 'sqlite_errorcode', None),
              'repository_error': error.code if isinstance(error, RepositoryError) else None}
print(json.dumps(result))
'''


NATIVE_CONNECTION_SITES = {
    ("task_governance_tool/async_backup_repository.py", "copy_snapshot"),
    ("task_governance_tool/backup.py", "restore_managed_backup"),
    ("task_governance_tool/backup.py", "copy_database_snapshot"),
    ("task_governance_tool/backup.py", "_copy"),
    ("task_governance_tool/protection_repository.py", "copy_usage"),
    ("task_governance_tool/sqlite_connection.py", "connect"),
    ("task_governance_tool/sqlite_connection.py", "connect_existing"),
    ("task_governance_tool/sqlite_connection.py", "connect_readonly"),
    ("task_governance_tool/review_wait_runtime/review_wait_repository.py", "ReviewWaitRepository._connection"),
}


def native_connection_calls(sources):
    calls = []
    for path, source in sources.items():
        tree = ast.parse(source)
        aliases = {"connect_traced"}
        private_aliases = {"_connect_traced"}
        private_calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                aliases.update(item.asname or item.name for item in node.names
                               if item.name == "connect_traced")
                private_aliases.update(item.asname or item.name for item in node.names
                                       if item.name == "_connect_traced")
        parents = {child: parent for parent in ast.walk(tree)
                   for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in aliases | private_aliases
                    or isinstance(node, ast.Attribute) and node.attr in ("connect_traced", "_connect_traced")):
                parent = parents.get(node)
                if not isinstance(parent, ast.Call) or parent.func is not node:
                    raise AssertionError((path, "connection factory must be called directly"))
        scope = []

        class Visitor(ast.NodeVisitor):
            def visit_FunctionDef(self, node):
                scope.append(node.name)
                self.generic_visit(node)
                scope.pop()

            visit_AsyncFunctionDef = visit_FunctionDef
            visit_ClassDef = visit_FunctionDef

            def visit_Call(self, node):
                function = node.func
                if (isinstance(function, ast.Name) and function.id in private_aliases
                        or isinstance(function, ast.Attribute) and function.attr == "_connect_traced"):
                    site = (path, ".".join(scope))
                    if site != ("task_governance_tool/sqlite_transaction_trace.py", "connect_traced"):
                        raise AssertionError((site, "private factory outside guarded wrapper"))
                    wrapper = parents.get(node)
                    guarded_call = parents.get(wrapper)
                    guard = next((keyword.value for keyword in node.keywords
                                  if keyword.arg == "guarded"), None)
                    if not (isinstance(wrapper, ast.Lambda)
                            and len(wrapper.args.args) == 1 and wrapper.args.args[0].arg == "guarded"
                            and isinstance(guarded_call, ast.Call)
                            and isinstance(guarded_call.func, ast.Name) and guarded_call.func.id == "connect_guarded"
                            and len(guarded_call.args) == 2 and guarded_call.args[1] is wrapper
                            and isinstance(guarded_call.args[0], ast.Name) and guarded_call.args[0].id == "file_guard_path"
                            and isinstance(guard, ast.Name) and guard.id == "guarded"):
                        raise AssertionError((site, "private factory needs the file guard callback"))
                    private_calls.append(site)
                if (isinstance(function, ast.Name) and function.id in aliases
                        or isinstance(function, ast.Attribute) and function.attr == "connect_traced"):
                    guard = next((keyword.value for keyword in node.keywords
                                  if keyword.arg == "file_guard_path"), None)
                    guarded = guard is not None and not (
                        isinstance(guard, ast.Constant) and guard.value is None)
                    calls.append(((path, ".".join(scope)), guarded))
                self.generic_visit(node)

        Visitor().visit(tree)
        if path == "task_governance_tool/sqlite_transaction_trace.py" and len(private_calls) != 1:
            raise AssertionError((path, "expected one guarded native delegate"))
    return calls


class SQLiteFileAccessTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        # Preserve the explicit temporary-drive spelling for the operational
        # repository's native SQLite URI; its existing UNC-URI limitation is
        # separate from the file/cursor-lifetime behavior tested here. Every
        # product physical-path check still runs against the same fixture.
        temporary = Path(directory.name)
        self.root = temporary.absolute() if os.name == 'nt' else temporary.resolve()
        self.path = self.root / 'state.sqlite'
        with closing(sqlite3.connect(self.path)) as c, c:
            c.executescript("CREATE TABLE probe(parent, child); INSERT INTO probe VALUES('original','original');")
        Path(str(self.path) + '.lock').write_bytes(b'0')

    def contender(self, *, lease=False):
        result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', CHILD,
            str(self.path), str(SCRIPTS), 'lease' if lease else 'plain'],
            text=True, capture_output=True, timeout=15, check=True)
        return json.loads(result.stdout)

    def assert_blocked(self, *, lease=False):
        result = self.contender(lease=lease)
        self.assertFalse(result['committed'], result)
        self.assertEqual(result['code'] & 255, sqlite3.SQLITE_BUSY)

    def values(self):
        with closing(sqlite3.connect(self.path)) as c:
            return c.execute('SELECT * FROM probe').fetchone()

    def assert_exclusive_available(self):
        with closing(sqlite3.connect(self.path, timeout=0)) as writer:
            writer.execute('BEGIN EXCLUSIVE')
            writer.rollback()

    def test_explicit_close_releases_unconsumed_cursors_without_gc(self):
        from task_governance_tool.sqlite_transaction_trace import connect_traced
        openers = {
            'create': lambda: connections.connect(self.path),
            'existing': lambda: connections.connect_existing(self.path),
            'readonly': lambda: connections.connect_readonly(self.path),
            'ordinary': lambda: connect_traced(self.path, file_guard_path=self.path),
        }
        for name, opener in openers.items():
            with self.subTest(opener=name):
                holder = opener()
                self.addCleanup(holder.close)
                cursor = holder.execute('SELECT * FROM probe UNION ALL SELECT * FROM probe')
                cursor.fetchone()
                try:
                    holder.close()
                    # The still-referenced native cursor must no longer hold
                    # the shared lock after its owner explicitly closed.
                    self.assert_exclusive_available()
                    with self.assertRaises(sqlite3.ProgrammingError):
                        cursor.fetchone()
                    holder.close()  # Preserve idempotent native close.
                finally:
                    del cursor
                    gc.collect()

    def test_observed_close_releases_unconsumed_cursor_without_gc(self):
        from task_governance_tool.sqlite_diagnostics import Collector, bind_collector
        collector = Collector(self.root, self.root, 'transactions', operation='task',
                              marker=self.root / 'enabled', directory_identity=(0, 0))
        with bind_collector(collector):
            holder = connections.connect_existing(self.path)
            self.addCleanup(holder.close)
            cursor = holder.cursor()
            cursor.execute('SELECT * FROM probe UNION ALL SELECT * FROM probe')
            cursor.fetchone()
            holder.close()
            self.assert_exclusive_available()
        self.assertEqual(collector._open, {})

    def test_unhashable_custom_cursor_keeps_native_close_ownership(self):
        class Cursor(sqlite3.Cursor):
            __hash__ = None
        holder = connections.connect_existing(self.path)
        self.addCleanup(holder.close)
        cursor = holder.cursor(factory=Cursor)
        self.assertIs(type(cursor), Cursor)
        cursor.execute('SELECT * FROM probe UNION ALL SELECT * FROM probe')
        cursor.fetchone()
        holder.close()
        self.assert_exclusive_available()

    def test_same_thread_collection_releases_native_connection(self):
        holder = connections.connect_existing(self.path)
        reference = weakref.ref(holder)
        try:
            holder.execute('BEGIN')
            holder.execute('SELECT * FROM probe').fetchall()
            del holder
            gc.collect()
            self.assertIsNone(reference())
            self.assert_exclusive_available()
        finally:
            remaining = reference()
            if remaining is not None:
                remaining.close()

    def test_collected_closed_observer_does_not_repeat_close(self):
        from task_governance_tool.sqlite_diagnostics import Collector, bind_collector
        collector = Collector(self.root, self.root, 'transactions', operation='task',
                              marker=self.root / 'enabled', directory_identity=(0, 0))
        with bind_collector(collector):
            holder = connections.connect_existing(self.path)
            reference = weakref.ref(holder)
            try:
                holder.execute('SELECT * FROM probe').fetchall()
                holder.close()
                del holder
                gc.collect()
                self.assertIsNone(reference())
            finally:
                remaining = reference()
                if remaining is not None:
                    remaining.close()
        self.assertEqual(sum(record['phase'] == 'close' for record in collector.records), 1)

    def test_wrong_thread_close_preserves_cursor_and_native_lock(self):
        holder = connections.connect_existing(self.path)
        self.addCleanup(holder.close)
        cursor = holder.execute('SELECT * FROM probe UNION ALL SELECT * FROM probe')
        cursor.fetchone()
        errors = []
        def close():
            try:
                holder.close()
            except BaseException as error:
                errors.append(error)
        thread = threading.Thread(target=close)
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], sqlite3.ProgrammingError)
        with closing(sqlite3.connect(self.path, timeout=0)) as writer:
            with self.assertRaises(sqlite3.OperationalError) as busy:
                writer.execute('BEGIN EXCLUSIVE')
            self.assertEqual(busy.exception.sqlite_errorcode & 255, sqlite3.SQLITE_BUSY)
        self.assertIsNotNone(cursor.fetchone())
        holder.close()
        self.assert_exclusive_available()

    def test_close_finalizes_returning_statement_with_native_transaction_results(self):
        from task_governance_tool.sqlite_transaction_trace import connect_traced
        for isolation in ('', None):
            results = []
            for native in (True, False):
                path = self.root / f'returning-{isolation is None}-{native}.sqlite'
                opener = sqlite3.connect if native else connect_traced
                options = {} if native else {'file_guard_path': path}
                holder = opener(path, isolation_level=isolation, **options)
                holder.execute('CREATE TABLE items(value)')
                cursor = holder.execute('INSERT INTO items VALUES (1),(2) RETURNING value')
                cursor.fetchone()
                holder.close()
                del cursor, holder
                gc.collect()
                with closing(sqlite3.connect(path, timeout=0)) as reader:
                    results.append(reader.execute('SELECT * FROM items ORDER BY value').fetchall())
            self.assertEqual(results[0], results[1], isolation)

    def test_common_header_hint_hash_and_sqlite_reader_preserve_writer(self):
        usage = UsageRepository(self.path, 'p', 'a' * 64, 1)
        operations = {
            'journal': lambda: connections.validate_operational_journal_state(self.path),
            'hint': lambda: ReviewWaitControlObservation(self.path, 'p', 't')._hint(),
            'usage_preflight': usage._physical,
            'hash': lambda: hash_physical_file(self.path, root=self.root),
            'sqlite_reader': lambda: connections.connect_readonly(self.path, timeout=0).close(),
        }
        for name, operation in operations.items():
            with self.subTest(name=name), closing(connections.connect_existing(self.path)) as holder:
                holder.execute('BEGIN IMMEDIATE')
                holder.execute("UPDATE probe SET parent='parent'")
                operation()
                self.assert_blocked()
                holder.commit()
            self.assertTrue(self.contender()['committed'])
            self.assertEqual(self.values(), ('parent', 'child'))

    def test_diagnostic_connection_keeps_same_lock_and_close_ownership(self):
        from task_governance_tool.sqlite_diagnostics import Collector, bind_collector
        # In-memory observation only: sink admission is tested independently.
        collector = Collector(self.root, self.root, 'transactions', operation='task',
                              marker=self.root / 'enabled', directory_identity=(0, 0))
        with bind_collector(collector), closing(connections.connect_existing(self.path)) as holder:
            self.assertEqual(type(holder).__name__, '_ObservedConnection')
            holder.execute('BEGIN IMMEDIATE')
            holder.execute("UPDATE probe SET parent='parent'")
            connections.sqlite_header_uses_wal(self.path)
            self.assert_blocked()
            holder.commit()
        self.assertEqual(collector._open, {})
        self.assertTrue(any(record['phase'] == 'close' for record in collector.records))
        self.assertTrue(self.contender()['committed'])
        self.assertEqual(self.values(), ('parent', 'child'))

    def test_another_thread_inspection_preserves_retained_read_and_lease_writer(self):
        repo = ReviewWaitRepository(self.path)
        for mode in ('read', 'write'):
            with self.subTest(mode=mode), repo._connection(write=mode == 'write') as holder:
                holder.execute('SELECT * FROM probe').fetchall()
                before = tuple(holder.execute('SELECT * FROM probe').fetchone())
                failures = []
                def inspect():
                    try:
                        for _ in range(20):
                            repo._inspect()
                            with repo._connection(observation=True) as other:
                                other.execute('SELECT * FROM probe').fetchall()
                    except BaseException as error:
                        failures.append(error)
                thread = threading.Thread(target=inspect)
                thread.start()
                thread.join(10)
                self.assertFalse(thread.is_alive())
                self.assertEqual(failures, [])
                self.assert_blocked(lease=True)
                self.assertEqual(tuple(holder.execute('SELECT * FROM probe').fetchone()), before)
            self.assertTrue(self.contender(lease=True)['committed'])

    def test_two_connections_and_deferred_hash_close_order(self):
        for reversed_close in (False, True):
            with self.subTest(reversed_close=reversed_close), ExitStack() as stack:
                first = connections.connect_readonly(self.path)
                second = connections.connect_readonly(self.path)
                stack.callback(first.close)
                stack.callback(second.close)
                for c in (first, second):
                    c.execute('SELECT * FROM probe').fetchall()
                deferred = ExitStack()
                hash_physical_file(self.path, root=self.root, descriptor_scope=deferred)
                (second if reversed_close else first).close()
                deferred.close()
                self.assert_blocked()
            self.assertTrue(self.contender()['committed'])

    def test_runtime_writer_lease_remains_independent_of_sqlite_inspection(self):
        repo = ReviewWaitRepository(self.path)
        with repo.writer(), repo._connection(write=True) as holder:
            holder.execute("UPDATE probe SET parent='parent'")
            repo._inspect()
            result = self.contender(lease=True)
            self.assertFalse(result['committed'])
            self.assertEqual(result['repository_error'], 'writer_busy')
        self.assertTrue(self.contender(lease=True)['committed'])
        self.assertEqual(self.values(), ('parent', 'child'))

    def test_exception_hash_cleanup_keeps_other_reader(self):
        with closing(connections.connect_readonly(self.path)) as holder:
            holder.execute('SELECT * FROM probe').fetchall()
            with mock.patch.object(files._Reader, 'read', side_effect=OSError('private')):
                with self.assertRaises(StatePathError):
                    hash_physical_file(self.path, root=self.root)
            self.assert_blocked()
        self.assertTrue(self.contender()['committed'])

    @unittest.skipUnless(os.name == 'posix', 'POSIX descriptor-lifetime mechanism')
    def test_unconsumed_cursors_close_before_raw_descriptor(self):
        c = connections.connect_existing(self.path)
        cursors = [c.execute('SELECT 1 UNION ALL SELECT 2'), c.cursor()]
        cursors[1].execute('SELECT * FROM probe')
        connections.sqlite_header_uses_wal(self.path)
        c.close()
        for cursor in cursors:
            with self.assertRaises(sqlite3.ProgrammingError):
                cursor.fetchone()
        self.assertTrue(self.contender()['committed'])

    def test_private_inode_hash_does_not_change_source_lock(self):
        private = self.root / 'private.bin'
        private.write_bytes(b'private')
        with closing(connections.connect_readonly(self.path)) as holder:
            holder.execute('SELECT * FROM probe').fetchall()
            self.assertEqual(hash_physical_file(private, root=self.root).sha256,
                             hashlib.sha256(b'private').hexdigest())
            self.assert_blocked()

    def test_wal_rejected_before_connection_or_sidecar_creation(self):
        with closing(sqlite3.connect(self.path)) as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.execute('SELECT * FROM probe').fetchall()
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        with self.assertRaises(connections.StorageError) as error:
            connections.connect_readonly(self.path)
        self.assertEqual(error.exception.code, 'unsupported_journal_mode')
        self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, before)

    @unittest.skipUnless(os.name == 'posix', 'requires actual POSIX advisory locks')
    def test_raw_close_negative_control_reproduces_lost_update(self):
        # Deliberately unsafe, disposable data only. Confirms this environment
        # exhibits the defect rather than accepting a vacuous positive control.
        with closing(sqlite3.connect(self.path)) as holder:
            holder.execute('BEGIN IMMEDIATE')
            holder.execute("UPDATE probe SET parent='parent'")
            with self.path.open('rb') as raw:
                raw.read(20)
            self.assertTrue(self.contender()['committed'])
            try:
                holder.commit()
            except sqlite3.OperationalError as error:
                # The contender removed the shared journal. SQLite can report
                # this after writing the parent's stale pages; loss still must
                # be demonstrated below, not inferred from an exception.
                self.assertEqual(error.sqlite_errorcode, sqlite3.SQLITE_IOERR_DELETE_NOENT)
        self.assertEqual(self.values(), ('parent', 'original'))

    @unittest.skipUnless(os.name == 'posix', 'POSIX descriptor-lifetime mechanism')
    def test_descriptor_reused_without_cached_bytes_and_retired_at_close(self):
        with closing(connections.connect_existing(self.path)) as holder:
            with files.file_reader(self.path) as reader:
                fd = reader.descriptor
                before = reader.read(44)
            for _ in range(100):
                with files.file_reader(self.path) as reader:
                    self.assertEqual(reader.descriptor, fd)
            holder.execute("UPDATE probe SET parent='changed'")
            holder.commit()
            with files.file_reader(self.path) as reader:
                self.assertNotEqual(reader.read(44)[24:28], before[24:28])
        with self.assertRaises(OSError):
            os.fstat(fd)

    @unittest.skipUnless(os.name == 'posix', 'POSIX descriptor-lifetime mechanism')
    def test_failed_close_retains_protection_then_owner_close_releases(self):
        holder = connections.connect_existing(self.path)
        holder.execute('BEGIN IMMEDIATE')
        connections.sqlite_header_uses_wal(self.path)
        failures = []
        def close():
            try:
                holder.close()
            except sqlite3.ProgrammingError as error:
                failures.append(type(error))
        thread = threading.Thread(target=close)
        thread.start()
        thread.join(10)
        self.assertEqual(failures, [sqlite3.ProgrammingError])
        self.assert_blocked()
        holder.close()
        self.assertTrue(self.contender()['committed'])

    @unittest.skipUnless(os.name == 'posix', 'POSIX descriptor-lifetime mechanism')
    def test_failed_configuration_and_abandonment_release_registration(self):
        with mock.patch.object(connections, 'configure_connection', side_effect=RuntimeError('fixture')):
            with self.assertRaises(RuntimeError):
                connections.connect_existing(self.path)
        holder = connections.connect_existing(self.path)
        connections.sqlite_header_uses_wal(self.path)
        del holder
        gc.collect()
        self.assertNotIn((self.path.stat().st_dev, self.path.stat().st_ino), files._files)


class FileOwnershipMechanismTests(unittest.TestCase):
    """Descriptor accounting also runs on Windows; not POSIX contention proof."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name).resolve() / 'unit.sqlite'
        with closing(sqlite3.connect(self.path)) as c:
            c.execute('CREATE TABLE item(value)')
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(files, '_POSIX', True))
        if not hasattr(os, 'pread'):
            def positional_read(fd, size, offset):
                os.lseek(fd, offset, os.SEEK_SET)
                return os.read(fd, size)
            stack.enter_context(mock.patch.object(os, 'pread', positional_read, create=True))

    def test_repeated_readers_and_two_connections_retire_only_after_last_close(self):
        one = connections.connect_existing(self.path)
        two = connections.connect_existing(self.path)
        self.addCleanup(one.close)
        self.addCleanup(two.close)
        for _ in range(100):
            with files.file_reader(self.path) as reader:
                fd = reader.descriptor
                self.assertEqual(reader.read(16), b'SQLite format 3\x00')
        one.close()
        os.fstat(fd)
        two.close()
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_unconsumed_cursor_and_garbage_collection_do_not_leave_registry(self):
        holder = connections.connect_existing(self.path)
        cursor = holder.execute('SELECT 1 UNION ALL SELECT 2')
        with files.file_reader(self.path) as reader:
            fd = reader.descriptor
        holder.close()
        with self.assertRaises(sqlite3.ProgrammingError):
            cursor.fetchone()
        with self.assertRaises(OSError):
            os.fstat(fd)
        holder = connections.connect_existing(self.path)
        connections.sqlite_header_uses_wal(self.path)
        del holder
        gc.collect()
        self.assertNotIn((self.path.stat().st_dev, self.path.stat().st_ino), files._files)

    def test_unidentified_descriptor_waits_for_connections_and_releases_on_failure(self):
        holder = connections.connect_existing(self.path)
        self.addCleanup(holder.close)
        opened = []
        original = os.open
        def capture(*args):
            fd = original(*args)
            opened.append(fd)
            return fd
        with mock.patch.object(files.os, 'open', side_effect=capture), \
             mock.patch.object(files.os, 'fstat', side_effect=OSError('fixture')):
            with self.assertRaises(OSError), files.file_reader(self.path):
                pass
        os.fstat(opened[0])
        holder.close()
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_configuration_failure_closes_registration(self):
        with mock.patch.object(connections, 'configure_connection', side_effect=RuntimeError('fixture')):
            with self.assertRaises(RuntimeError):
                connections.connect_existing(self.path)
        self.assertNotIn((self.path.stat().st_dev, self.path.stat().st_ino), files._files)

    def test_replaced_open_descriptor_is_retained_against_actual_inode(self):
        other = self.path.with_name('other.sqlite')
        with closing(connections.connect(other)) as holder:
            holder.execute('CREATE TABLE item(value)')
            holder.commit()
            with files.file_reader(other):
                pass
            opened = []
            original = os.open
            def swapped(path, flags):
                fd = original(other, flags)
                opened.append(fd)
                return fd
            with mock.patch.object(files.os, 'open', side_effect=swapped):
                with self.assertRaises(OSError), files.file_reader(self.path):
                    pass
            os.fstat(opened[0])
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_open_failure_does_not_leave_empty_entry(self):
        with mock.patch.object(files.os, 'open', side_effect=OSError('fixture')):
            with self.assertRaises(OSError), files.file_reader(self.path):
                pass
        self.assertNotIn((self.path.stat().st_dev, self.path.stat().st_ino), files._files)

    def test_every_product_native_connection_supplies_physical_guard_path(self):
        self.assert_native_connection_inventory(self.product_sources())

    def product_sources(self):
        root = SCRIPTS
        return {path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
                for path in root.rglob("*.py")}

    def assert_native_connection_inventory(self, sources, expected=NATIVE_CONNECTION_SITES):
        calls = native_connection_calls(sources)
        self.assertEqual(Counter(site for site, _ in calls),
                         Counter({site: 1 for site in expected}))
        for site, guarded in calls:
            self.assertTrue(guarded, site)

    def test_connection_inventory_rejects_addition_removal_swap_and_missing_guard(self):
        source = "def copy_usage():\n    connect_traced(path, file_guard_path=path)\n"
        sources = {"protection_repository.py": source}
        expected = {("protection_repository.py", "copy_usage")}
        self.assert_native_connection_inventory(sources, expected)
        variants = {
            "extra": source + "def extra():\n    connect_traced(path, file_guard_path=path)\n",
            "removed": "def copy_usage():\n    pass\n",
            "swapped": "def swapped_copy_usage():\n    connect_traced(path, file_guard_path=path)\n",
            "missing_guard": "def copy_usage():\n    connect_traced(path)\n",
            "null_guard": "def copy_usage():\n    connect_traced(path, file_guard_path=None)\n",
            "assignment_alias": "def copy_usage():\n    opener = connect_traced\n    opener(path)\n",
        }
        for name, variant in variants.items():
            with self.subTest(name=name):
                with self.assertRaises(AssertionError):
                    self.assert_native_connection_inventory({"protection_repository.py": variant}, expected)
        sources = self.product_sources()
        for path, extra in (
            ("task_governance_tool/sqlite_transaction_trace.py", "connect_traced(path)"),
            ("task_governance_tool/sqlite_transaction_trace.py", "_connect_traced(path)"),
            ("backup_worker.py", "connect_traced(path)"),
        ):
            with self.subTest(path=path, extra=extra), self.assertRaises(AssertionError):
                self.assert_native_connection_inventory({
                    **sources, path: sources[path] + "\ndef extra():\n    " + extra + "\n",
                })


if __name__ == '__main__':
    unittest.main()
