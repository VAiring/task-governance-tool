"""Natural-key boundary for legacy and isolated integer unknown membership.

The candidate repository selects its layout on each connection before normal
schema/binding admission. The flag is not an admission fact or a mapping cache.
All dictionary allocations and membership changes share the caller's writer.
"""

from . import usage_integer_keys as keys
from .usage_evidence import encode
from .usage_values import UsageError


INTEGER_TABLES = (
    """CREATE TABLE usage_reconcile_unknown (
        reason_id INTEGER NOT NULL REFERENCES usage_reason_keys(reason_id),
        response_key INTEGER NOT NULL REFERENCES usage_response_keys(response_key),
        PRIMARY KEY(reason_id,response_key))""",
    "CREATE INDEX usage_reconcile_unknown_key ON usage_reconcile_unknown(response_key,reason_id)",
)


def _integer(connection):
    return getattr(connection, "_usage_integer_unknown", False) is True


def responses_for_reason(connection, kind, origin):
    if _integer(connection):
        sql = ("SELECT p.provider,p.response_id FROM usage_reason_keys r "
               "JOIN usage_reconcile_unknown u USING(reason_id) "
               "JOIN usage_response_keys p USING(response_key) WHERE r.kind=? AND r.origin=?")
    else:
        sql = "SELECT provider,response_id FROM usage_reconcile_unknown WHERE kind=? AND origin=?"
    return set(map(tuple, connection.execute(sql, (kind, origin))))


def reasons_for_response(connection, provider, response):
    if _integer(connection):
        sql = ("SELECT r.kind,r.origin FROM usage_response_keys p "
               "JOIN usage_reconcile_unknown u USING(response_key) "
               "JOIN usage_reason_keys r USING(reason_id) WHERE p.provider=? AND p.response_id=?")
    else:
        sql = "SELECT kind,origin FROM usage_reconcile_unknown WHERE provider=? AND response_id=?"
    return set(map(tuple, connection.execute(sql, (provider, response))))


def has_response(connection, provider, response):
    if _integer(connection):
        sql = ("SELECT 1 FROM usage_response_keys p JOIN usage_reconcile_unknown u USING(response_key) "
               "WHERE p.provider=? AND p.response_id=? LIMIT 1")
    else:
        sql = "SELECT 1 FROM usage_reconcile_unknown WHERE provider=? AND response_id=? LIMIT 1"
    return connection.execute(sql, (provider, response)).fetchone() is not None


def base_responses(connection, response_keys):
    """Keep the existing pre-overlay union, restricted to the requested keys."""
    if _integer(connection):
        sql = ("SELECT DISTINCT p.provider,p.response_id FROM json_each(?) wanted "
               "CROSS JOIN usage_response_keys p ON p.provider=json_extract(wanted.value,'$[0]') "
               "AND p.response_id=json_extract(wanted.value,'$[1]') "
               "CROSS JOIN usage_reconcile_unknown u USING(response_key) "
               "JOIN usage_reason_keys r USING(reason_id) WHERE r.kind IN ('base','order','uncertainty')")
    else:
        sql = ("SELECT DISTINCT u.provider,u.response_id FROM json_each(?) wanted "
               "CROSS JOIN usage_reconcile_unknown u ON u.provider=json_extract(wanted.value,'$[0]') "
               "AND u.response_id=json_extract(wanted.value,'$[1]') "
               "WHERE u.kind IN ('base','order','uncertainty')")
    return set(map(tuple, connection.execute(sql, (encode(sorted(response_keys)).decode(),))))


def replace(connection, kind, origin, previous, current):
    """Retain whole-origin replacement; equal-contribution detection is upstream."""
    if not connection.in_transaction:
        raise UsageError("usage_schema_invalid")
    if not previous and not current:
        return
    if _integer(connection):
        reason = keys.reason_id(connection, kind, origin, create=bool(current))
        if reason is None:
            raise UsageError("usage_schema_invalid")
        if previous:
            connection.execute("DELETE FROM usage_reconcile_unknown WHERE reason_id=?", (reason,))
        rows = [(reason, keys.response_key(connection, *value, create=True)) for value in sorted(current)]
        connection.executemany("INSERT INTO usage_reconcile_unknown VALUES (?,?)", rows)
    else:
        if previous:
            connection.execute("DELETE FROM usage_reconcile_unknown WHERE kind=? AND origin=?", (kind, origin))
        connection.executemany("INSERT INTO usage_reconcile_unknown VALUES (?,?,?,?)",
                               [(kind, origin, *value) for value in sorted(current)])
