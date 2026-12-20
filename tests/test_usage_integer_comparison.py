"""Check the fixed-input comparison against actual admitted product stores."""

import csv
from contextlib import closing
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "task-governance-tool/scripts")]
from tools import benchmark_usage_integer_layout as measurement


class IntegerComparisonTests(unittest.TestCase):
    def setUp(self):
        self.saved_temp = tempfile.tempdir
        self.saved_environment = {name: os.environ.get(name) for name in ("TEMP", "TMP", "SQLITE_TMPDIR")}
        directory = tempfile.TemporaryDirectory()
        self.root = Path(directory.name)
        self.addCleanup(directory.cleanup)
        self.addCleanup(self.restore_environment)
        self.source = self.root / "frozen"
        self.source.mkdir()
        self.output = self.root / "measurement"
        self.unknown = [("order", f"reason-{i}", "provider", f"response-{i}-{j}")
                        for i in range(8) for j in range(4)]
        self.bins = [("thread", 0, i, "order", f"reason-{i}") for i in range(8)]
        manifest = {}
        for label, rows in (("unknown", self.unknown), ("bins", self.bins)):
            text = io.StringIO(newline="")
            csv.writer(text, delimiter="\t", lineterminator="\n").writerows(rows)
            data = text.getvalue().encode("utf-8")
            compressed = gzip.compress(data, mtime=0)
            (self.source / (label + ".tsv.gz")).write_bytes(compressed)
            manifest[label] = {"rows": len(rows), "gzip_bytes": len(compressed),
                               "uncompressed_sha256": hashlib.sha256(data).hexdigest()}
        (self.source / "source-manifest.json").write_text(json.dumps(manifest))
        self.counts = {"unknown": len(self.unknown), "bins": len(self.bins)}
        with closing(sqlite3.connect(self.source / "baseline.sqlite")) as db, db:
            db.execute("CREATE TABLE usage_reconcile_unknown(kind,origin,provider,response_id)")
            db.execute("CREATE TABLE usage_reconcile_range_bins(thread_id,level,prefix,kind,origin)")
            db.executemany("INSERT INTO usage_reconcile_unknown VALUES (?,?,?,?)", self.unknown)
            db.executemany("INSERT INTO usage_reconcile_range_bins VALUES (?,?,?,?,?)", self.bins)
        with closing(sqlite3.connect(self.source / "compact.sqlite")) as db, db:
            db.executescript("CREATE TABLE reason(reason_id,kind,origin);"
                "CREATE TABLE response(response_key,provider,response_id);"
                "CREATE TABLE thread(thread_key,thread_id);"
                "CREATE TABLE usage_reconcile_unknown(reason_id,response_key);"
                "CREATE TABLE usage_reconcile_range_bins(thread_key,level,prefix,reason_id);")
            db.executemany("INSERT INTO reason VALUES (?,?,?)", [(i + 1, "order", f"reason-{i}") for i in range(8)])
            db.executemany("INSERT INTO response VALUES (?,?,?)", [(i + 1, *row[2:]) for i, row in enumerate(self.unknown)])
            db.execute("INSERT INTO thread VALUES (1,'thread')")
            db.executemany("INSERT INTO usage_reconcile_unknown VALUES (?,?)", [(i // 4 + 1, i + 1) for i in range(32)])
            db.executemany("INSERT INTO usage_reconcile_range_bins VALUES (1,0,?,?)", [(i, i + 1) for i in range(8)])

    def restore_environment(self):
        tempfile.tempdir = self.saved_temp
        for name, value in self.saved_environment.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def prepare(self, source_uri=None):
        measurement.prepare(self.source, self.output, self.counts, source_uri=source_uri)

    def compare(self):
        measurement.compare_all(self.source, self.output, self.counts)

    def retained_cases(self):
        folder = self.source / "scratch"
        folder.mkdir(exist_ok=True)
        members = [[("order", f"reason-{i}"), [row[2:] for row in self.unknown[i * 4:(i + 1) * 4]]]
                   for i in range(8)]
        ranges = [[("order", f"reason-{i}"), [("thread", 0, i)]] for i in range(8)]
        expected = {}
        for name, value in (("bench_commit_originals.json", {"version": 1, "cases": members[:3]}),
                            ("bench_matched_originals.json", {"version": 1, "members": members, "ranges": ranges})):
            raw = json.dumps(value).encode()
            (folder / name).write_bytes(raw)
            expected[name] = hashlib.sha256(raw).hexdigest()
        return expected

    def test_exact_product_admission_and_order_independent_full_comparison(self):
        inputs = []
        def source_uri(path):
            inputs.append(path)
            return path.absolute().as_uri() + "?mode=ro"
        self.prepare(source_uri)
        self.assertEqual({path.name for path in inputs}, {"baseline.sqlite", "compact.sqlite"})
        for repository in measurement.repositories(self.output).values():
            self.assertEqual(repository.inspect(), "current")
            with repository.connection(write=True) as db:
                db.execute("UPDATE usage_reconcile_unknown SET rowid=rowid+100")
                db.execute("UPDATE usage_reconcile_range_bins SET rowid=rowid+100")
        self.compare()
        self.assertEqual(json.loads((self.output / "equivalence.json").read_text())["counts"], self.counts)

    def test_equal_cardinality_wrong_membership_is_rejected(self):
        self.prepare()
        repository = measurement.repositories(self.output)["integer"]
        with repository.connection(write=True) as db:
            db.execute("UPDATE usage_reconcile_unknown SET response_key=5 WHERE reason_id=1 AND response_key=1")
        with self.assertRaisesRegex(ValueError, "different natural-key association"):
            self.compare()
        self.assertFalse((self.output / "equivalence.json").exists())

    def test_step_bounded_reader_checks_each_relation_and_detects_same_count_damage(self):
        from tools.verify_usage_integer_relations import verify_relation
        self.prepare()
        originals = {path: path.read_bytes() for path in self.output.glob('*.sqlite')}
        for relation in ('unknown', 'bins'):
            self.assertEqual(verify_relation(self.source, self.output, relation, self.counts)['rows'], self.counts[relation])
        self.assertTrue(all(path.read_bytes() == raw for path, raw in originals.items()))
        repo = measurement.repositories(self.output)['integer']
        with repo.connection(write=True) as db:
            db.execute('UPDATE usage_reconcile_unknown SET response_key=5 WHERE reason_id=1 AND response_key=1')
            db.execute('UPDATE usage_reconcile_range_bins SET prefix=99 WHERE prefix=0')
        with self.assertRaisesRegex(ValueError, 'different natural-key association'):
            verify_relation(self.source, self.output, 'unknown', self.counts)
        with self.assertRaisesRegex(ValueError, 'different stored bin prefix'):
            verify_relation(self.source, self.output, 'bins', self.counts)

    def test_modified_archive_cannot_authorize_comparison(self):
        self.prepare()
        path = self.source / "unknown.tsv.gz"
        path.write_bytes(gzip.compress(b"different input\n", mtime=0))
        with self.assertRaisesRegex(ValueError, "input length changed|input digest changed"):
            self.compare()

    def test_original_counts_with_different_fixed_digests_are_rejected(self):
        path = self.source / "source-manifest.json"
        manifest = json.loads(path.read_text())
        for label, count in measurement.EXPECTED.items():
            manifest[label]["rows"] = count
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "unexpected fixed-input digest"):
            measurement.verify_archive(self.source, measurement.EXPECTED)

    def test_equal_cardinality_wrong_bin_prefix_is_rejected(self):
        self.prepare()
        repo = measurement.repositories(self.output)["integer"]
        with repo.connection(write=True) as db:
            db.execute("UPDATE usage_reconcile_range_bins SET prefix=99 WHERE prefix=0")
        with self.assertRaisesRegex(ValueError, "different stored bin prefix"):
            self.compare()

    def test_retained_controls_reject_different_actual_membership(self):
        self.prepare()
        self.compare()
        expected = self.retained_cases()
        selected = measurement.select_retained_cases(self.source, self.output, expected)
        self.assertEqual([len(case["members"]) for case in selected["single_members"]], [4, 4, 4])
        repo = measurement.repositories(self.output)["integer"]
        with repo.connection(write=True) as db:
            db.execute("UPDATE usage_reconcile_unknown SET response_key=5 WHERE reason_id=1 AND response_key=1")
        with self.assertRaisesRegex(ValueError, "different natural-key association"):
            measurement.select_retained_cases(self.source, self.output, expected)

    def test_benchmark_records_commit_intervals_and_restores_membership(self):
        self.prepare()
        self.compare()
        measurement.select_retained_cases(self.source, self.output, self.retained_cases())
        case_file = self.output / "cases-retained.json"
        measurement.benchmark(self.output, 3, case_file=case_file)
        result = json.loads((self.output / "benchmark.json").read_text())
        self.assertEqual(result["frequency"]["measured_transactions_per_layout"], 39)
        for operation in ("single_remove", "single_restore", "batch8_remove", "batch8_restore", "new_dictionary"):
            for layout in ("legacy", "integer"):
                self.assertEqual(len(result["operations"][operation][layout]["commit_ms"]["samples_ms"]),
                    9 if operation in {"single_remove", "single_restore"} else 3)
        for repo in measurement.repositories(self.output).values():
            with repo.connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM usage_reconcile_unknown").fetchone()[0], 32)
                self.assertEqual(db.execute("SELECT count(*) FROM usage_reconcile_range_bins").fetchone()[0], 8)
        sizes = json.loads((self.output / "sizes.json").read_text())
        self.assertGreater(sizes["integer"]["dictionary_bytes"], 0)
        self.assertGreater(sizes["legacy"]["allocated_bytes"], 0)
        before = (self.output / "equivalence.json").read_bytes()
        self.assertEqual(measurement.compare_all(self.source, self.output, self.counts, record=False)["counts"], self.counts)
        self.assertEqual((self.output / "equivalence.json").read_bytes(), before)
        self.assertEqual(measurement.verify_record(self.output, case_file=case_file)["measured_operations"], 11)
        case_path = case_file
        case_bytes = case_path.read_bytes()
        case_path.write_bytes(case_bytes + b"\n")
        with self.assertRaisesRegex(ValueError, "measurement cases changed"):
            measurement.verify_record(self.output, case_file=case_file)
        case_path.write_bytes(case_bytes)
        sample = result["per_single_case"][0]["remove"]["integer"]["total_ms"]["samples_ms"]
        original = sample[0]
        sample[0] = -1
        (self.output / "benchmark.json").write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "invalid single-case timing"):
            measurement.verify_record(self.output, case_file=case_file)
        sample[0] = original
        result["operations"]["single_remove"]["integer"]["sql_ms"]["samples_ms"][0] = -1
        (self.output / "benchmark.json").write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "invalid timing sample"):
            measurement.verify_record(self.output, case_file=case_file)

    def test_size_inventory_covers_unique_indexes_overflow_and_free_pages(self):
        from tools.sqlite_object_sizes import measure
        path = self.root / "sizes.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA page_size=512")
            db.execute("CREATE TABLE payloads(id INTEGER PRIMARY KEY,label TEXT UNIQUE,value BLOB)")
            db.execute("CREATE INDEX by_value ON payloads(value)")
            db.executemany("INSERT INTO payloads VALUES (?,?,?)",
                [(i, str(i) + "x" * 900, bytes([i]) * 2100) for i in range(32)])
            db.commit()
            db.execute("DELETE FROM payloads WHERE id%3=1")
        before = path.read_bytes()
        result = measure(path)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual({row["name"] for row in result["objects"]},
            {"sqlite_schema", "payloads", "by_value", "sqlite_autoindex_payloads_1"})
        self.assertGreater(result["freelist_bytes"], 0)
        self.assertEqual(sum(row["bytes"] for row in result["objects"])
            + result["freelist_bytes"] + result["other_bytes"], len(before))

    def test_size_inventory_refuses_unsettled_journal(self):
        from tools.sqlite_object_sizes import measure
        path = self.root / "unsettled.sqlite"
        Path(str(path) + "-journal").write_bytes(b"unsettled")
        with self.assertRaisesRegex(ValueError, "closed rollback-mode fixture"):
            measure(path)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--scratch-root", type=Path, required=True)
    args = parser.parse_args()
    if not args.scratch_root.is_absolute() or not args.scratch_root.is_dir():
        parser.error("scratch root must be an existing absolute directory")
    tempfile.tempdir = str(args.scratch_root)
    for name in ("TEMP", "TMP", "SQLITE_TMPDIR"):
        os.environ[name] = str(args.scratch_root)
    from tools.test_lanes import isolated_cli_caller
    with isolated_cli_caller():
        unittest.main(module=None, argv=[sys.argv[0], "tests.test_usage_integer_comparison",
            "tests.test_usage_integer_unknown", "tests.test_usage_integer_ranges", "-v"])
