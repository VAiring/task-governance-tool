"""Storage boundary for existing dyadic bins and the isolated integer layout."""

from . import usage_integer_keys as keys
from .usage_evidence import encode
from .usage_values import UsageError


INTEGER_TABLES = (
    """CREATE TABLE usage_reconcile_range_bins (
        thread_key INTEGER NOT NULL REFERENCES usage_thread_keys(thread_key),
        level INTEGER NOT NULL CHECK(level BETWEEN 0 AND 63),prefix INTEGER NOT NULL,
        reason_id INTEGER NOT NULL REFERENCES usage_reason_keys(reason_id),
        PRIMARY KEY(thread_key,level,prefix,reason_id))""",
    "CREATE INDEX usage_reconcile_range_origins ON usage_reconcile_range_bins(reason_id)",
)


def _integer(connection):
    return getattr(connection, "_usage_integer_ranges", False) is True


def delete_reason(connection, kind, origin):
    if not connection.in_transaction:
        raise UsageError("usage_schema_invalid")
    if _integer(connection):
        reason = keys.reason_id(connection, kind, origin)
        if reason is not None:
            connection.execute("DELETE FROM usage_reconcile_range_bins WHERE reason_id=?", (reason,))
    else:
        connection.execute("DELETE FROM usage_reconcile_range_bins WHERE kind=? AND origin=?", (kind, origin))


def insert_bins(connection, thread, kind, origin, bins):
    if not connection.in_transaction:
        raise UsageError("usage_schema_invalid")
    bins = tuple(bins)
    if not bins:
        return
    if _integer(connection):
        thread_key = keys.thread_key(connection, thread, create=True)
        reason = keys.reason_id(connection, kind, origin, create=True)
        connection.executemany("INSERT INTO usage_reconcile_range_bins VALUES (?,?,?,?)",
                               [(thread_key, level, prefix, reason) for level, prefix in bins])
    else:
        connection.executemany("INSERT INTO usage_reconcile_range_bins VALUES (?,?,?,?,?)",
                               [(thread, level, prefix, kind, origin) for level, prefix in bins])


def point_reasons(connection, thread, ancestors):
    if _integer(connection):
        thread_key = keys.thread_key(connection, thread)
        if thread_key is None:
            return set()
        # Preserve the finite ancestor-first probe and indexed reason decode.
        sql = ("SELECT r.kind,r.origin FROM json_each(?) ancestor "
               "CROSS JOIN usage_reconcile_range_bins bins ON bins.thread_key=? "
               "AND bins.level=json_extract(ancestor.value,'$[0]') "
               "AND bins.prefix=json_extract(ancestor.value,'$[1]') "
               "CROSS JOIN usage_reason_keys r ON r.reason_id=bins.reason_id")
        identity = thread_key
    else:
        sql = ("SELECT bins.kind,bins.origin FROM json_each(?) ancestor "
               "CROSS JOIN usage_reconcile_range_bins bins ON bins.thread_id=? "
               "AND bins.level=json_extract(ancestor.value,'$[0]') "
               "AND bins.prefix=json_extract(ancestor.value,'$[1]')")
        identity = thread
    return set(map(tuple, connection.execute(sql, (encode(ancestors).decode(), identity))))
