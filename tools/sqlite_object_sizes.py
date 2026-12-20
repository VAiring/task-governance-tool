"""Read closed SQLite B-tree sizes, including automatic unique indexes.

Windows uses its existing system SQLite when Python lacks dbstat. This neither
loads extensions nor writes to the inspected database. Performance measurements
continue to use the product's Python SQLite, not this reporting connection.
"""

from contextlib import closing
import os
from pathlib import Path
import sqlite3


def _windows_rows(path):
    import ctypes as c
    library = c.CDLL(str(Path(os.environ["SystemRoot"]) / "System32/winsqlite3.dll"))
    library.sqlite3_open_v2.argtypes = [c.c_char_p, c.POINTER(c.c_void_p), c.c_int, c.c_char_p]
    library.sqlite3_close.argtypes = [c.c_void_p]
    library.sqlite3_exec.argtypes = [c.c_void_p, c.c_char_p, c.c_void_p, c.c_void_p, c.c_void_p]
    library.sqlite3_libversion.restype = c.c_char_p
    callback_type = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_int, c.POINTER(c.c_char_p), c.POINTER(c.c_char_p))
    database = c.c_void_p()
    try:
        if library.sqlite3_open_v2(str(path).encode("utf-8"), c.byref(database), 1, None):
            raise ValueError("read-only size connection unavailable")
        def read(sql):
            rows, errors = [], []
            @callback_type
            def callback(_, count, values, names):
                try:
                    rows.append(tuple(None if values[i] is None else values[i].decode("utf-8") for i in range(count)))
                    return 0
                except BaseException as error:
                    errors.append(error)
                    return 1
            status = library.sqlite3_exec(database, sql.encode(), c.cast(callback, c.c_void_p), None, None)
            if status or errors:
                raise ValueError("read-only size query unavailable")
            return rows
        return _measure(read, library.sqlite3_libversion().decode())
    finally:
        if database:
            if library.sqlite3_close(database):
                raise ValueError("size connection did not close")


def _measure(read, version):
    read("PRAGMA query_only=ON")
    read("PRAGMA temp_store=MEMORY")
    read("BEGIN")
    page_size, pages, free = (int(read("PRAGMA " + name)[0][0]) for name in ("page_size", "page_count", "freelist_count"))
    catalog = {row[0]: (row[1], row[2]) for row in read(
        "SELECT name,type,tbl_name FROM sqlite_schema WHERE rootpage>0")}
    catalog["sqlite_schema"] = ("system", "sqlite_schema")
    objects = []
    for name, count, size in read("SELECT name,pageno,pgsize FROM dbstat('main') WHERE aggregate=1"):
        if name not in catalog or int(size) != int(count) * page_size:
            raise ValueError("inconsistent B-tree size")
        kind, table = catalog[name]
        objects.append({"name": name, "type": kind, "table": table, "pages": int(count), "bytes": int(size)})
    if len(objects) != len(catalog) or {row["name"] for row in objects} != set(catalog):
        raise ValueError("incomplete B-tree inventory")
    used = sum(row["bytes"] for row in objects)
    other = pages * page_size - free * page_size - used
    if other < 0:
        raise ValueError("inconsistent file page accounting")
    return {"sqlite_version": version, "objects": objects, "freelist_bytes": free * page_size,
            "db_bytes": pages * page_size, "other_bytes": other}


def measure(path):
    path = Path(path).absolute()
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("measure only a closed rollback-mode fixture")
    before = path.stat()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
        enabled = any(row[0] == "ENABLE_DBSTAT_VTAB" for row in database.execute("PRAGMA compile_options"))
        result = (_measure(lambda sql: database.execute(sql).fetchall(), sqlite3.sqlite_version)
                  if enabled else None)
    if result is None:
        if os.name != "nt":
            raise ValueError("dbstat unavailable")
        result = _windows_rows(path)
    after = path.stat()
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
            or result["db_bytes"] != after.st_size):
        raise ValueError("closed fixture changed during size measurement")
    return result
