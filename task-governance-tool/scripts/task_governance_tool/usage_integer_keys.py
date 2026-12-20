"""Natural-key dictionaries for the isolated integer reconciliation layout.

Callers own admitted connections, transactions and domain validation. IDs are
private to one database and valid only for committed rows or their live writer.
No mapping is cached beyond a query, especially across rollback or restoration.
"""

from .usage_values import UsageError


TABLES = (
    """CREATE TABLE usage_reason_keys (
        reason_id INTEGER PRIMARY KEY CHECK(reason_id>0),
        kind TEXT NOT NULL,origin TEXT NOT NULL,UNIQUE(kind,origin))""",
    """CREATE TABLE usage_response_keys (
        response_key INTEGER PRIMARY KEY CHECK(response_key>0),
        provider TEXT NOT NULL,response_id TEXT NOT NULL,UNIQUE(provider,response_id))""",
    """CREATE TABLE usage_thread_keys (
        thread_key INTEGER PRIMARY KEY CHECK(thread_key>0),
        thread_id TEXT NOT NULL UNIQUE)""",
)
_REASON = ("usage_reason_keys", "reason_id", ("kind", "origin"))
_RESPONSE = ("usage_response_keys", "response_key", ("provider", "response_id"))
_THREAD = ("usage_thread_keys", "thread_key", ("thread_id",))


def _identifier(value):
    if type(value) is not int or not 1 <= value < 2**63:
        raise UsageError("usage_schema_invalid")
    return value


def _texts(values):
    for value in values:
        if not isinstance(value, str):
            raise UsageError("usage_schema_invalid")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise UsageError("usage_schema_invalid") from None
    return values


def _id(connection, dictionary, values, *, create):
    values = _texts(values)
    if type(create) is not bool:
        raise UsageError("usage_schema_invalid")
    table, identity, columns = dictionary
    predicate = " AND ".join(column + "=?" for column in columns)
    select = f"SELECT {identity} FROM {table} WHERE {predicate}"
    found = connection.execute(select, values).fetchone()
    if found is not None:
        return _identifier(found[0])
    if not create:
        return None
    if not connection.in_transaction:
        raise UsageError("usage_schema_invalid")
    # The closed conflict target suppresses only a race for this natural key;
    # other constraints and write failures propagate to the caller's writer.
    names = ",".join(columns)
    connection.execute(f"INSERT INTO {table} ({names}) VALUES ({','.join('?' for _ in columns)}) "
                       f"ON CONFLICT({names}) DO NOTHING", values)
    found = connection.execute(select, values).fetchone()
    if found is None:
        raise UsageError("usage_schema_invalid")
    return _identifier(found[0])


def _natural(connection, dictionary, identity):
    identity = _identifier(identity)
    table, key, columns = dictionary
    row = connection.execute(f"SELECT {','.join(columns)} FROM {table} WHERE {key}=?", (identity,)).fetchone()
    return _texts(tuple(row)) if row is not None else None


def reason_id(connection, kind, origin, *, create=False):
    return _id(connection, _REASON, (kind, origin), create=create)


def response_key(connection, provider, response_id, *, create=False):
    return _id(connection, _RESPONSE, (provider, response_id), create=create)


def thread_key(connection, thread_id, *, create=False):
    # Range dependencies also use this column for exact internal namespaces.
    # Preserve their text; UUID/domain checks belong to the admitting caller.
    return _id(connection, _THREAD, (thread_id,), create=create)


def reason_for_id(connection, identity):
    return _natural(connection, _REASON, identity)


def response_for_id(connection, identity):
    return _natural(connection, _RESPONSE, identity)


def thread_for_id(connection, identity):
    value = _natural(connection, _THREAD, identity)
    return value[0] if value is not None else None
