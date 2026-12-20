"""Fresh structural watermarks fence resumable classification and publication."""

from contextlib import ExitStack, contextmanager

from .usage_evidence import digest, encode
from .usage_reconciliation_core import cursor, revision, _decode
from .usage_values import UsageError


TABLES = (
    """CREATE TABLE usage_reconcile_identity (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),document TEXT NOT NULL,digest TEXT NOT NULL,
        observed_generation INTEGER NOT NULL CHECK(observed_generation>=0))""",
    """CREATE TABLE usage_reconcile_input_basis (
        singleton INTEGER PRIMARY KEY CHECK(singleton=1),document TEXT NOT NULL,digest TEXT NOT NULL)""",
    "CREATE TABLE usage_reconcile_global_progress (kind TEXT PRIMARY KEY,position TEXT NOT NULL)",
)
INITIAL_QUEUES = (
    "changes", "source_epochs", "source_work", "core_work", "task_work", "participant_work",
    "interval_turn_work", "relation_task_work", "input_turn_work", "turn_queue", "turn_effects", "base_key_work",
)
EFFECT_QUEUES = (
    "event_work", "pending_work", "rule_work", "interval_work", "range_work", "overlay_turn_work",
    "response_work", "diagnostic_work", "execution_work", "global_work",
)


def numerical_identity(repository, connection):
    from .usage_response_attribution import ALGORITHM
    stat = repository.path.stat(follow_symlinks=False)
    if not stat.st_ino:
        raise UsageError("usage_schema_invalid")
    observed = repository.reconciliation_revision(connection)
    return {"basis": list(repository.basis), "epoch": observed.epoch, "schema": repository.migrations[-1][0],
            "algorithm": ALGORITHM, "file": [stat.st_dev, stat.st_ino]}, observed.generation


class _PageCore:
    """A single numerical transaction may release its reader for computation."""

    def __init__(self, repository, connection, reader, stack):
        self.repository = repository
        self.connection = connection
        self.reader = reader
        self.stack = stack
        self.core = None
        self.expected_core = None
        self.expected_numerical = None

    def release(self, core_basis):
        self.expected_core = core_basis
        self.expected_numerical = numerical_identity(self.repository, self.connection)
        self.stack.close()
        self.core = None

    def read(self):
        if self.core is None:
            self.repository.check_budget()
            self.core = self.stack.enter_context(self.reader())
            if self.expected_core is not None:
                current = revision(self.core, self.repository.basis[0])
                if ([current.identity(), current.generation] != self.expected_core
                        or numerical_identity(self.repository, self.connection) != self.expected_numerical):
                    raise UsageError("usage_pending")
        return self.core

    @contextmanager
    def selected_read(self):
        """Borrow the entry basis for a selected native lookup only."""
        if self.expected_core is None:
            raise UsageError("usage_schema_invalid")
        yield self.read()
        self.release(self.expected_core)


@contextmanager
def page_writer(repository, core_reader):
    # Open the writer first. The outer stack holds its final Core read until
    # AFTER the writer context commits or rolls back, including exceptional exit.
    with ExitStack() as readers, repository.connection(write=True) as connection:
        page = _PageCore(repository, connection, core_reader, readers)
        try:
            yield connection, page
            page.read()
        except BaseException:
            # A failed page cannot adopt anything. Release Core before a
            # potentially large numerical rollback.
            readers.close()
            raise


def admit_identity(repository, connection):
    identity, generation = numerical_identity(repository, connection)
    row = connection.execute("SELECT * FROM usage_reconcile_identity WHERE singleton=1").fetchone()
    previous = _decode(row)
    reset = previous != identity or generation < row["observed_generation"]
    if reset:
        # An absent frontier prevents display/adoption and routes both entry
        # points through the same resumable clearing of derived rows.
        connection.execute("DELETE FROM usage_reconcile_core_cursor")
    if reset or row["observed_generation"] != generation:
        connection.execute("INSERT INTO usage_reconcile_identity VALUES (1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET "
            "document=excluded.document,digest=excluded.digest,observed_generation=excluded.observed_generation",
            (encode(identity).decode(), digest(identity), generation))
    return reset


def pending(connection, queues):
    return any(connection.execute("SELECT 1 FROM usage_reconcile_" + table + " LIMIT 1").fetchone() for table in queues)


def current_inputs(repository, core, connection):
    current, consumed = revision(core, repository.basis[0]), cursor(connection)
    identity, generation = numerical_identity(repository, connection)
    admitted = connection.execute("SELECT * FROM usage_reconcile_identity WHERE singleton=1").fetchone()
    baseline = connection.execute("SELECT complete FROM usage_reconcile_baseline WHERE singleton=1").fetchone()
    if (consumed is None or not consumed["complete"] or consumed["identity"] != current.identity()
            or consumed["through"] != current.generation or _decode(admitted) != identity
            or admitted["observed_generation"] != generation or baseline is None or not baseline[0]
            or pending(connection, INITIAL_QUEUES)):
        raise UsageError("usage_pending")
    return {"core": [current.identity(), current.generation], "numerical": [identity, generation]}


def capture_inputs(repository, core, connection):
    value = current_inputs(repository, core, connection)
    connection.execute("INSERT INTO usage_reconcile_input_basis VALUES (1,?,?) ON CONFLICT(singleton) DO UPDATE SET "
        "document=excluded.document,digest=excluded.digest", (encode(value).decode(), digest(value)))
    return value


def require_inputs(repository, core, connection, *, classified=False):
    value = current_inputs(repository, core, connection)
    captured = _decode(connection.execute("SELECT document,digest FROM usage_reconcile_input_basis WHERE singleton=1").fetchone())
    if captured != value or (classified and pending(connection, EFFECT_QUEUES)):
        raise UsageError("usage_pending")
    return value


def global_page(connection, *, limit=128):
    work = connection.execute("SELECT kind FROM usage_reconcile_global_work LIMIT 1").fetchone()
    if work is None:
        return None
    position = connection.execute("SELECT position FROM usage_reconcile_global_progress WHERE kind=?", (work[0],)).fetchone()
    rows = tuple(connection.execute("SELECT component_id FROM usage_reconcile_components WHERE component_id>? ORDER BY component_id LIMIT ?",
                                    (position[0] if position else "", limit)))
    connection.executemany("INSERT OR IGNORE INTO usage_reconcile_component_work VALUES (?)", rows)
    if len(rows) < limit:
        connection.execute("DELETE FROM usage_reconcile_global_work WHERE kind=?", (work[0],))
        if position is not None:
            connection.execute("DELETE FROM usage_reconcile_global_progress WHERE kind=?", (work[0],))
    else:
        connection.execute("INSERT INTO usage_reconcile_global_progress VALUES (?,?) ON CONFLICT(kind) DO UPDATE SET position=excluded.position",
                           (work[0], rows[-1][0]))
    return len(rows)
