"""Compare admitted product repositories on disposable fixed-input stores.

All writes belong to the explicitly selected new output directory. Frozen
archives are read-only inputs. This is developer measurement tooling, not a
Taskgov command, migration authority, or a benchmark of live C-drive activity.
"""

import argparse
from contextlib import ExitStack, closing
import csv
import gzip
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "task-governance-tool/scripts")]

from task_governance_tool.sqlite_connection import connect_existing, connect_readonly
from task_governance_tool.usage_integer_repository import UsageIntegerReconciliationRepository as Integer
from task_governance_tool.usage_reconciliation_repository import UsageReconciliationRepository as Legacy
from task_governance_tool import usage_unknown_membership as unknown
from task_governance_tool import usage_reconciliation_membership as membership
from task_governance_tool import usage_range_membership as ranges
from task_governance_tool import usage_integer_keys as keys
from task_governance_tool.usage_reconciliation_ranges import consumers

BASIS = ("integer-layout-measurement", "a" * 64, 1)
TABLES = ("usage_reconcile_unknown", "usage_reconcile_range_bins")
DICTIONARIES = ("usage_reason_keys", "usage_response_keys", "usage_thread_keys")
EXPECTED = {"unknown": 12132697, "bins": 2449747}
FIXED_DIGESTS = {"unknown": "749a7861866122b3dce9bb755a7efe4f8dd955c9390b0936ee43ecf87b0885a5",
                 "bins": "0d25ef14783b087ced29cd4ab3a1290c316512201a0f9e85e5769d28b1792ffa"}
RETAINED_CASE_DIGESTS = {
    "bench_commit_originals.json": "048f47c3f06eb8d8a09569f42591f6c9474fa67f067e6b6cb93b6db439e02693",
    "bench_matched_originals.json": "84d8dff7013bb65a12eebcc6dee3c1c6a60915480859f246cfcbe8388a06f573"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def emit(stage, **facts):
    print(json.dumps({"stage": stage, **facts}), flush=True)


def provenance():
    paths = [Path(__file__), ROOT / "tools/sqlite_object_sizes.py",
             ROOT / "tools/measure_usage_integer_calls.py", ROOT / "task-governance-tool/release-manifest.json"]
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def repositories(output):
    return {"legacy": Legacy(output / "legacy.sqlite", *BASIS),
            "integer": Integer(output / "integer.sqlite", *BASIS)}


def verify_archive(source, expected=None):
    manifest = json.loads((source / "source-manifest.json").read_text(encoding="utf-8-sig"))
    result = {}
    for label in ("unknown", "bins"):
        entry = manifest[label]
        if expected is not None:
            require(entry["rows"] == expected[label], "unexpected fixed-input row count")
            if expected == EXPECTED:
                require(entry["uncompressed_sha256"] == FIXED_DIGESTS[label], "unexpected fixed-input digest")
        path = source / (label + ".tsv.gz")
        require(path.stat().st_size == entry["gzip_bytes"], "compressed input length changed")
        digest = hashlib.sha256()
        with gzip.open(path, "rb") as stream:
            while block := stream.read(1024 * 1024):
                digest.update(block)
        require(digest.hexdigest() == entry["uncompressed_sha256"], "fixed-input digest changed")
        result[label] = {"rows": entry["rows"], "sha256": digest.hexdigest()}
        emit("input_authenticated", label=label, rows=entry["rows"])
    return result


def prepare(source, output, expected=EXPECTED, *, source_uri=None):
    require(not output.exists(), "output directory must be new")
    output.mkdir(parents=True)
    scratch = output / "scratch"
    scratch.mkdir()
    tempfile.tempdir = str(scratch)
    for name in ("TEMP", "TMP", "SQLITE_TMPDIR"):
        os.environ[name] = str(scratch)
    inputs = verify_archive(source, expected)
    # Re-materialize exact product DDL, metadata, indexes and triggers. The old
    # two-table experiment is only a frozen data source, never an admitted store.
    for label, repository in repositories(output).items():
        require(repository.initialize() == "initialized", "fixture already initialized")
        source_file = source / ("baseline.sqlite" if label == "legacy" else "compact.sqlite")
        started = time.monotonic()
        with closing(connect_existing(repository.path)) as db:
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA cache_size=-65536")
            uri = source_uri(source_file) if source_uri else source_file.absolute().as_uri() + "?mode=ro"
            db.execute("ATTACH DATABASE ? AS frozen", (uri,))
            db.execute("BEGIN IMMEDIATE")
            deferred = [sql for sql in repository.schema_statements if sql.startswith("CREATE TRIGGER ")
                        or (sql.startswith("CREATE INDEX ") and sql.split()[4].split("(", 1)[0] in TABLES)]
            for sql in deferred:
                db.execute("DROP " + sql.split()[1] + " " + sql.split()[2])
            work = []
            if label == "integer":
                work.extend(zip(DICTIONARIES, ("reason", "response", "thread")))
            work.extend((table, table) for table in TABLES)
            last = [time.monotonic()]
            def progress():
                now = time.monotonic()
                if now - last[0] >= 30:
                    emit("fixture_loading", layout=label, seconds=round(now - started, 1))
                    last[0] = now
                return 0
            db.set_progress_handler(progress, 100000)
            try:
                for destination, origin in work:
                    db.execute("INSERT INTO main." + destination + " SELECT * FROM frozen." + origin)
                    emit("relation_loaded", layout=label, table=destination)
                for sql in deferred:
                    db.execute(sql)
                db.commit()
            finally:
                db.set_progress_handler(None, 0)
            db.execute("DETACH DATABASE frozen")
        require(repository.inspect() == "current", "constructed product store not admitted")
        emit("fixture_admitted", layout=label, seconds=round(time.monotonic() - started, 1))
    save(output / "prepared.json", {"inputs": inputs, "provenance": provenance(),
         "construction": "exact product repository initialization and fixed relation loading; not a timed migration"})


def csv_rows(source, label):
    with gzip.open(source / (label + ".tsv.gz"), "rt", encoding="utf-8", newline="") as stream:
        yield from csv.reader(stream, delimiter="\t")


def equal_members(expected, actual):
    wanted = set(map(tuple, expected))
    require(len(wanted) == len(expected), "duplicate input association")
    require(wanted == set(map(tuple, actual)), "different natural-key association")
    return len(wanted)


def bins_for_reason(db, reason):
    if getattr(db, "_usage_integer_ranges", False):
        identity = keys.reason_id(db, *reason)
        sql = ("SELECT t.thread_id,b.level,b.prefix FROM usage_reconcile_range_bins b "
               "JOIN usage_thread_keys t USING(thread_key) WHERE b.reason_id=? LIMIT 1025")
        arguments = (identity,)
    else:
        sql = "SELECT thread_id,level,prefix FROM usage_reconcile_range_bins WHERE kind=? AND origin=? LIMIT 1025"
        arguments = reason
    return list(map(tuple, db.execute(sql, arguments)))


def select_retained_cases(source, output, expected_hashes=RETAINED_CASE_DIGESTS):
    retained = {}
    for name, digest in expected_hashes.items():
        raw = (source / "scratch" / name).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == digest, "retained case digest changed")
        value = json.loads(raw)
        require(value["version"] == 1, "invalid retained cases")
        retained[name] = value
    matched = retained["bench_matched_originals.json"]
    cases = json.loads((output / "cases.json").read_bytes())
    cases["single_members"] = [{"reason": reason, "members": rows}
        for reason, rows in retained["bench_commit_originals.json"]["cases"]]
    cases["members"] = [{"reason": reason, "members": rows} for reason, rows in matched["members"]]
    cases["ranges"] = [{"reason": reason, "rows": rows} for reason, rows in matched["ranges"]]
    require(len(cases["single_members"]) == 3 and len(cases["members"]) == len(cases["ranges"]) == 8,
            "incomplete retained measurement cases")
    for repo in repositories(output).values():
        with repo.connection() as db:
            for item in cases["single_members"] + cases["members"]:
                require(item["reason"][0] in membership.KINDS, "invalid reason kind")
                equal_members(item["members"], unknown.responses_for_reason(db, *item["reason"]))
            for item in cases["ranges"]:
                equal_members(item["rows"], bins_for_reason(db, item["reason"]))
    cases["retained_sources"] = expected_hashes
    save(output / "cases-retained.json", cases)
    return cases


def compare_all(source, output, expected=EXPECTED, *, record=True):
    prepared = json.loads((output / "prepared.json").read_text(encoding="utf-8"))
    inputs = verify_archive(source, expected)
    require(inputs == prepared["inputs"], "archive changed after fixture construction")
    counts = {"unknown": 0, "bins": 0}
    samples, points, range_candidates = [], [], {}
    started = last = time.monotonic()
    with ExitStack() as stack:
        dbs = {label: stack.enter_context(repo.connection()) for label, repo in repositories(output).items()}
        previous = None
        for reason, group in itertools.groupby(csv_rows(source, "unknown"), lambda row: tuple(row[:2])):
            require(previous is None or previous < reason, "input reason groups are not strictly ordered")
            previous = reason
            wanted = [tuple(row[2:]) for row in group]
            for db in dbs.values():
                equal_members(wanted, unknown.responses_for_reason(db, *reason))
            counts["unknown"] += len(wanted)
            if len(samples) < 8 and reason[0] in membership.KINDS and 2 <= len(wanted) <= 1024:
                samples.append({"reason": reason, "members": sorted(wanted)})
            if time.monotonic() - last >= 30:
                emit("exact_unknown_comparison", rows=counts["unknown"])
                last = time.monotonic()
        # Prefix groups are compared as sets of decoded reasons. No insertion
        # rowid or compact dictionary allocation order participates in equality.
        previous = None
        for axis, group in itertools.groupby(csv_rows(source, "bins"), lambda row: (row[0], int(row[1]))):
            require(previous is None or previous < axis, "input bin axes are not strictly ordered")
            previous = axis
            streams = []
            for label, db in dbs.items():
                if label == "integer":
                    thread = keys.thread_key(db, axis[0])
                    cursor = db.execute("SELECT b.prefix,r.kind,r.origin FROM usage_reconcile_range_bins b "
                        "JOIN usage_reason_keys r USING(reason_id) WHERE b.thread_key=? AND b.level=? "
                        "ORDER BY b.prefix,b.reason_id", (thread, axis[1]))
                else:
                    cursor = db.execute("SELECT prefix,kind,origin FROM usage_reconcile_range_bins "
                        "WHERE thread_id=? AND level=? ORDER BY prefix,kind,origin", axis)
                streams.append(itertools.groupby(cursor, lambda row: row[0]))
            expected_groups = itertools.groupby(group, lambda row: int(row[2]))
            previous_prefix = None
            for source_group, legacy_group, integer_group in itertools.zip_longest(expected_groups, *streams):
                require(source_group is not None and legacy_group is not None and integer_group is not None,
                        "different stored bin prefix")
                prefix, source_rows = source_group
                require(previous_prefix is None or previous_prefix < prefix, "input bin prefixes are not strictly ordered")
                previous_prefix = prefix
                require(prefix == legacy_group[0] == integer_group[0], "different stored bin prefix")
                wanted = [tuple(row[3:]) for row in source_rows]
                for reason in wanted:
                    if len(range_candidates) < 256:
                        range_candidates.setdefault(reason, None)
                for observed in (legacy_group[1], integer_group[1]):
                    equal_members(wanted, (tuple(row[1:]) for row in observed))
                counts["bins"] += len(wanted)
                point = (axis[0], prefix << axis[1])
                if len(points) < 8 and point not in points:
                    points.append(point)
                if time.monotonic() - last >= 30:
                    emit("exact_bin_comparison", rows=counts["bins"])
                    last = time.monotonic()
        for db in dbs.values():
            for label, table in zip(("unknown", "bins"), TABLES):
                require(db.execute("SELECT count(*) FROM " + table).fetchone()[0] == counts[label], "extra stored association")
        range_cases = []
        for reason in range_candidates:
            rows = bins_for_reason(dbs["legacy"], reason)
            if not 1 <= len(rows) <= 1024:
                continue
            equal_members(rows, bins_for_reason(dbs["integer"], reason))
            range_cases.append({"reason": reason, "rows": sorted(rows)})
            if len(range_cases) == 8:
                break
    require(counts == expected, "incomplete fixed-input comparison")
    require(len(samples) == len(points) == len(range_cases) == 8, "insufficient measurement cases")
    result = {"status": "pass", "counts": counts, "inputs": inputs,
        "seconds": round(time.monotonic() - started, 3), "provenance": provenance(),
        "method": "all fixed-input natural-key groups compared exactly through admitted product stores; both table cardinalities checked"}
    if record:
        save(output / "cases.json", {"members": samples, "points": points, "ranges": range_cases})
        save(output / "equivalence.json", result)
    else:
        emit("read_only_full_comparison", **result)
    return result


def allocation(path):
    if os.name != "nt":
        return path.stat().st_blocks * 512
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = kernel.GetCompressedFileSizeW
    function.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
    function.restype = wintypes.DWORD
    high = wintypes.DWORD()
    ctypes.set_last_error(0)
    low = function(str(path), ctypes.byref(high))
    if low == 0xffffffff and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    return (high.value << 32) | low


def sizes(output):
    from tools.sqlite_object_sizes import measure
    result = {}
    for label, repo in repositories(output).items():
        require(repo.inspect() == "current", "size input is not an admitted product store")
        measured = measure(repo.path)
        objects = measured["objects"]
        result[label] = {**measured, "file_bytes": repo.path.stat().st_size,
            "allocated_bytes": allocation(repo.path),
            "selected_relation_bytes": sum(row["bytes"] for row in objects if row["table"] in TABLES),
            "dictionary_bytes": sum(row["bytes"] for row in objects if row["table"] in DICTIONARIES)}
    save(output / "sizes.json", result)


def statistics(values):
    ordered = sorted(values)
    return {"median_ms": median(ordered), "p90_ms": ordered[math.ceil(len(ordered) * .9) - 1], "samples_ms": values}


def timed_change(repository, selected, *, restore, fresh=None, remove_all=False):
    start = time.perf_counter_ns()
    with repository.connection(write=True) as db:
        admitted = time.perf_counter_ns()
        for case in selected:
            members = case["members"] if restore else ([] if remove_all else case["members"][1:])
            membership.replace_contribution(db, *case["reason"], unknown=members)
        if fresh is not None:
            membership.replace_contribution(db, "order", fresh, unknown=[("integer-benchmark", fresh)])
            ranges.insert_bins(db, fresh, "order", fresh, [(0, 19)])
        sql_end = time.perf_counter_ns()
        db.commit()
        committed = time.perf_counter_ns()
    finished = time.perf_counter_ns()
    return {"admission_ms": (admitted - start) / 1e6, "sql_ms": (sql_end - admitted) / 1e6,
            "commit_ms": (committed - sql_end) / 1e6, "close_ms": (finished - committed) / 1e6,
            "total_ms": (finished - start) / 1e6}


def timed_range_change(repository, selected, *, restore):
    start = time.perf_counter_ns()
    with repository.connection(write=True) as db:
        admitted = time.perf_counter_ns()
        for case in selected:
            rows = list(map(tuple, case["rows"]))
            if not restore:
                suffix = hashlib.sha256(json.dumps(case["reason"]).encode()).hexdigest()[:12]
                rows[0] = ("00000000-0000-4000-8000-" + suffix, *rows[0][1:])
            ranges.delete_reason(db, *case["reason"])
            for thread, group in itertools.groupby(sorted(rows), lambda row: row[0]):
                ranges.insert_bins(db, thread, *case["reason"], [row[1:] for row in group])
        sql_end = time.perf_counter_ns()
        db.commit()
        committed = time.perf_counter_ns()
    return {"admission_ms": (admitted - start) / 1e6, "sql_ms": (sql_end - admitted) / 1e6,
            "commit_ms": (committed - sql_end) / 1e6,
            "close_ms": (time.perf_counter_ns() - committed) / 1e6,
            "total_ms": (time.perf_counter_ns() - start) / 1e6}


def benchmark(output, repeat, *, case_file=None):
    require(3 <= repeat <= 32, "repeat must be 3..32")
    case_file = case_file or output / "cases.json"
    case_bytes = case_file.read_bytes()
    cases = json.loads(case_bytes)
    singles = cases.get("single_members", cases["members"][:3])
    require(json.loads((output / "equivalence.json").read_text())["status"] == "pass", "full comparison required")
    sizes(output)  # Capture complete-file and selected-object costs before writes.
    repos = repositories(output)
    operations = ("single_remove", "single_restore", "batch8_remove", "batch8_restore", "new_dictionary",
                  "single_range_change", "single_range_restore", "batch8_range_change", "batch8_range_restore",
                  "has_response", "point_reasons")
    values = {name: {label: [] for label in repos} for name in operations}
    per_single = [{name: {label: [] for label in repos} for name in ("remove", "restore")} for _ in singles]
    settings = {}
    for label, repo in repos.items():
        with repo.connection() as db:
            settings[label] = {name: db.execute("PRAGMA " + name).fetchone()[0]
                               for name in ("journal_mode", "synchronous", "foreign_keys", "page_size")}
    for iteration in range(repeat + 1):
        labels = tuple(repos) if iteration % 2 else tuple(reversed(repos))
        read_results = {}
        for label in labels:
            repo = repos[label]
            for width, prefix in ((1, "single"), (8, "batch8")):
                batches = ([(index, [singles[index]]) for index in
                    ((off + iteration) % len(singles) for off in range(len(singles)))]
                    if width == 1 else [(None, cases["members"])])
                for index, selected in batches:
                    try:
                        removed = timed_change(repo, selected, restore=False, remove_all=width == 1)
                        with repo.connection() as db:
                            for case in selected:
                                wanted = [] if width == 1 else case["members"][1:]
                                equal_members(wanted, unknown.responses_for_reason(db, *case["reason"]))
                        restored = timed_change(repo, selected, restore=True)
                    finally:
                        timed_change(repo, selected, restore=True)
                    with repo.connection() as db:
                        for case in selected:
                            equal_members(case["members"], unknown.responses_for_reason(db, *case["reason"]))
                    if iteration:
                        values[prefix + "_remove"][label].append(removed)
                        values[prefix + "_restore"][label].append(restored)
                        if index is not None:
                            per_single[index]["remove"][label].append(removed)
                            per_single[index]["restore"][label].append(restored)
                selected_ranges = cases["ranges"][:width]
                try:
                    replaced = timed_range_change(repo, selected_ranges, restore=False)
                    restored_range = timed_range_change(repo, selected_ranges, restore=True)
                finally:
                    timed_range_change(repo, selected_ranges, restore=True)
                with repo.connection() as db:
                    for case in selected_ranges:
                        equal_members(case["rows"], bins_for_reason(db, case["reason"]))
                if iteration:
                    values[prefix + "_range_change"][label].append(replaced)
                    values[prefix + "_range_restore"][label].append(restored_range)
            fresh = "integer-benchmark-new-" + str(iteration)
            added = timed_change(repo, [], restore=True, fresh=fresh)
            with repo.connection(write=True) as db:
                membership.replace_contribution(db, "order", fresh)
                ranges.delete_reason(db, "order", fresh)
            if iteration:
                values["new_dictionary"][label].append(added)
            with repo.connection() as db:
                for operation in ("has_response", "point_reasons"):
                    start = time.perf_counter_ns()
                    if operation == "has_response":
                        observed = [unknown.has_response(db, *case["members"][0]) for case in cases["members"]]
                        require(all(observed), "expected response missing")
                    else:
                        observed = [sorted(consumers(db, thread, "missing-turn", clock)) for thread, clock in cases["points"]]
                        read_results[label] = observed
                    elapsed = (time.perf_counter_ns() - start) / 1e6
                    if iteration:
                        values[operation][label].append({"total_ms": elapsed})
            emit("benchmark_round", iteration=iteration, layout=label)
        require(read_results["legacy"] == read_results["integer"], "point lookup results differ")
    result = {name: {label: {metric: statistics([v[metric] for v in rows]) for metric in rows[0]}
                    for label, rows in layouts.items()} for name, layouts in values.items()}
    save(output / "benchmark.json", {"repeat": repeat, "warmup": 1, "settings": settings, "operations": result,
        "cases_sha256": hashlib.sha256(case_bytes).hexdigest(),
        "case_file": case_file.name,
        "single_case_rows": [len(case["members"]) for case in singles],
        "per_single_case": [{name: {label: {metric: statistics([v[metric] for v in rows]) for metric in rows[0]}
                             for label, rows in layouts.items()} for name, layouts in case.items()} for case in per_single],
        "operation_difference": "single removes each whole reason in its own transaction; batch8 removes one response per reason in one transaction",
        "provenance": provenance(), "python": platform.python_version(), "sqlite": __import__("sqlite3").sqlite_version,
        "medium": "explicit output filesystem; no inference about C-drive production latency",
        "transaction_boundary": "one fresh admitted product writer per operation; one actual COMMIT, then normal context close",
        "scope": "membership replacement and affected work enqueue; complete later attribution/collection not timed",
        "frequency": {"single_reasons_per_transaction": 1, "batch_reasons_per_transaction": 8,
                      "measured_transactions_per_layout": repeat * (7 + 2 * len(singles)), "live_event_frequency": None},
        "restoration": "selected natural-key memberships restored; new shared dictionary IDs intentionally retained; pending work is not drained"})


def verify_record(output, *, case_file=None):
    """Check measured evidence separately from the complete read-only row proof."""
    result = json.loads((output / "benchmark.json").read_text(encoding="utf-8"))
    require(result["provenance"] == provenance(), "measurement code changed")
    case_file = case_file or output / "cases.json"
    require(result["case_file"] == case_file.name, "different measurement case file")
    case_bytes = case_file.read_bytes()
    cases = json.loads(case_bytes)
    singles = cases.get("single_members", cases["members"][:3])
    require(result["cases_sha256"] == hashlib.sha256(case_bytes).hexdigest(),
            "measurement cases changed")
    count = result["repeat"]
    require(type(count) is int and 3 <= count <= 32 and result["warmup"] == 1, "invalid measurement repetition")
    require(result["single_case_rows"] == [len(case["members"]) for case in singles], "single-case rows changed")
    require(len(result["per_single_case"]) == len(singles), "incomplete per-case timing")
    for case in result["per_single_case"]:
        require(set(case) == {"remove", "restore"}, "incomplete single-case operations")
        for layouts in case.values():
            require(set(layouts) == {"legacy", "integer"}, "incomplete single-case layouts")
            for metrics in layouts.values():
                require(set(metrics) == {"admission_ms", "sql_ms", "commit_ms", "close_ms", "total_ms"},
                        "incomplete single-case intervals")
                for values in metrics.values():
                    samples = values["samples_ms"]
                    require(len(samples) == count and all(type(value) in (int, float) and math.isfinite(value)
                        and value >= 0 for value in samples), "invalid single-case timing")
                    require(values == statistics(samples), "single-case summary differs from samples")
    required = {"single_remove", "single_restore", "batch8_remove", "batch8_restore", "new_dictionary",
                "single_range_change", "single_range_restore", "batch8_range_change", "batch8_range_restore",
                "has_response", "point_reasons"}
    require(set(result["operations"]) == required, "incomplete measured operations")
    for operation, layouts in result["operations"].items():
        require(set(layouts) == {"legacy", "integer"}, "incomplete measured layouts")
        for metrics in layouts.values():
            required_metrics = {"total_ms"} if operation in {"has_response", "point_reasons"} else {
                "admission_ms", "sql_ms", "commit_ms", "close_ms", "total_ms"}
            require(set(metrics) == required_metrics, "incomplete timing intervals")
            for values in metrics.values():
                samples = values["samples_ms"]
                expected_count = count * len(singles) if operation in {"single_remove", "single_restore"} else count
                require(len(samples) == expected_count and all(type(value) in (int, float)
                    and math.isfinite(value) and value >= 0 for value in samples), "invalid timing sample")
                wanted = statistics(samples)
                require(values == wanted, "timing summary differs from raw samples")
    sizes_report = json.loads((output / "sizes.json").read_text(encoding="utf-8"))
    for layout, details in sizes_report.items():
        require(layout in {"legacy", "integer"}, "unexpected size layout")
        total = sum(item["bytes"] for item in details["objects"]) + details["freelist_bytes"] + details["other_bytes"]
        require(total == details["db_bytes"] == details["file_bytes"], "size pages do not reconcile")
        require(details["allocated_bytes"] > 0, "physical allocation unmeasured")
    require(set(sizes_report) == {"legacy", "integer"}, "incomplete size layouts")
    return {"measured_operations": len(required), "repeat": count,
            "benchmark_sha256": hashlib.sha256((output / "benchmark.json").read_bytes()).hexdigest(),
            "sizes_sha256": hashlib.sha256((output / "sizes.json").read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("prepare", "verify", "select-cases", "benchmark"), required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=8)
    parser.add_argument("--case-file", type=Path)
    parser.add_argument("--check", action="store_true", help="verify all rows without writing report files")
    args = parser.parse_args()
    source, output = args.source.absolute(), args.output.absolute()
    require(not args.check or args.phase == "verify", "check requires verify phase")
    require(output != source and source not in output.parents, "output must be outside frozen archive")
    if args.phase != "prepare":
        tempfile.tempdir = str(output / "scratch")
        for name in ("TEMP", "TMP", "SQLITE_TMPDIR"):
            os.environ[name] = tempfile.tempdir
    if args.phase == "prepare":
        prepare(source, output)
    elif args.phase == "verify":
        compare_all(source, output, record=not args.check)
        if args.check:
            emit("measured_evidence_verified", **verify_record(output, case_file=args.case_file))
    elif args.phase == "select-cases":
        selected = select_retained_cases(source, output)
        emit("retained_cases_selected", single_rows=[len(case["members"]) for case in selected["single_members"]])
    else:
        benchmark(output, args.repeat, case_file=args.case_file)


if __name__ == "__main__":
    main()
