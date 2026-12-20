"""Observe helper calls and actual numeric writer boundaries in controlled tests.

This run is separate from timing. It does not represent live lifecycle-event
frequency, and retains no SQL bodies, natural keys, or execution identities.
"""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "task-governance-tool/scripts")]


def observe(scratch):
    tempfile.tempdir = str(scratch)
    for name in ("TEMP", "TMP", "SQLITE_TMPDIR"):
        os.environ[name] = str(scratch)
    from task_governance_tool import usage_repository as repository
    from task_governance_tool import usage_unknown_membership as unknown
    from task_governance_tool import usage_range_membership as ranges
    from tools.test_lanes import isolated_cli_caller
    opened, transactions, calls = {}, [], []
    native_open = repository.connect_existing

    def opener(*args, **kwargs):
        db = native_open(*args, **kwargs)
        state = {"connection": len(opened) + 1, "transaction": None}
        opened[id(db)] = state
        def trace(statement):
            command = statement.lstrip().split(None, 1)[0].upper()
            if command == "BEGIN":
                state["transaction"] = len(transactions)
                transactions.append({"layout": "integer" if getattr(db, "_usage_integer_unknown", False) else "legacy",
                                     "calls": 0, "committed": False})
            elif command == "COMMIT" and state["transaction"] is not None:
                pass  # Trace runs before success and other observers can replace it.
            elif command == "ROLLBACK":
                state["transaction"] = None
        db.set_trace_callback(trace)
        native_commit = db.commit
        def commit():
            selected, active = state["transaction"], db.in_transaction
            result = native_commit()
            if active and selected is not None:
                transactions[selected]["committed"] = True
                state["transaction"] = None
            return result
        db.commit = commit
        return db

    def observed(function, name):
        def call(db, *args, **kwargs):
            frame = sys._getframe(2)
            caller = frame.f_globals.get("__name__", "unknown") + "." + frame.f_code.co_name
            state = opened.get(id(db), {})
            transaction = state.get("transaction")
            if transaction is not None:
                transactions[transaction]["calls"] += 1
            item = {"helper": name, "caller": caller, "in_transaction": db.in_transaction,
                    "layout": "integer" if getattr(db, "_usage_integer_unknown", False) else "legacy"}
            if name == "unknown.replace":
                item.update(previous_rows=len(args[2]), current_rows=len(args[3]))
            calls.append(item)
            return function(db, *args, **kwargs)
        return call

    suite = unittest.defaultTestLoader.loadTestsFromNames([
        "tests.test_usage_integer_unknown", "tests.test_usage_integer_ranges"])
    with isolated_cli_caller(), mock.patch.object(repository, "connect_existing", side_effect=opener), \
            mock.patch.object(unknown, "replace", observed(unknown.replace, "unknown.replace")), \
            mock.patch.object(ranges, "insert_bins", observed(ranges.insert_bins, "range.insert_bins")), \
            mock.patch.object(ranges, "delete_reason", observed(ranges.delete_reason, "range.delete_reason")):
        result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        raise ValueError("controlled product scenario failed")
    return {"tests_run": result.testsRun, "calls": len(calls),
            "caller_counts": dict(Counter(item["caller"] for item in calls)),
            "helper_counts": dict(Counter(item["helper"] for item in calls)),
            "all_inside_writer": all(item["in_transaction"] for item in calls),
            "committed_writers": sum(item["committed"] for item in transactions),
            "helper_calls_per_committed_writer": dict(Counter(str(item["calls"]) for item in transactions if item["committed"])),
            "membership_previous_rows": dict(Counter(str(item["previous_rows"]) for item in calls if "previous_rows" in item)),
            "scope": "controlled integer unknown/range product scenarios only; observation run, not timing",
            "writer_observation": "successful explicit repository commit calls; SQL-only commits are not inferred from trace",
            "live_event_frequency": None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.scratch_root.is_absolute() or not args.scratch_root.is_dir():
        parser.error("existing absolute scratch required")
    if args.output.exists():
        parser.error("output must be new")
    facts = observe(args.scratch_root)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(facts, stream, indent=2)
        stream.write("\n")
    print(json.dumps({"tests_run": facts["tests_run"], "calls": facts["calls"],
                      "committed_writers": facts["committed_writers"]}))
