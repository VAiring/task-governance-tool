"""Read-only per-relation checks that fit the existing Runner step bounds.

The two required invocations cover the same fixed natural-key relations as the
combined developer comparison. Neither invocation rewrites measurement evidence.
"""

import argparse
from contextlib import ExitStack
import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'task-governance-tool/scripts')]
from tools import benchmark_usage_integer_layout as comparison


def verify_relation(source, output, relation, expected=comparison.EXPECTED):
    comparison.require(relation in {'unknown', 'bins'}, 'invalid relation')
    prepared = json.loads((output / 'prepared.json').read_text(encoding='utf-8'))
    inputs = comparison.verify_archive(source, expected)
    comparison.require(inputs == prepared['inputs'], 'archive changed after fixture construction')
    started = last = time.monotonic()
    count = 0
    with ExitStack() as stack:
        databases = {name: stack.enter_context(repo.connection())
                     for name, repo in comparison.repositories(output).items()}
        previous = None
        if relation == 'unknown':
            for reason, group in itertools.groupby(comparison.csv_rows(source, relation), lambda row: tuple(row[:2])):
                comparison.require(previous is None or previous < reason, 'input reason groups are not strictly ordered')
                previous = reason
                wanted = [tuple(row[2:]) for row in group]
                for database in databases.values():
                    comparison.equal_members(wanted, comparison.unknown.responses_for_reason(database, *reason))
                count += len(wanted)
                if time.monotonic() - last >= 30:
                    comparison.emit('relation_progress', relation=relation, rows=count)
                    last = time.monotonic()
        else:
            for axis, group in itertools.groupby(comparison.csv_rows(source, relation), lambda row: (row[0], int(row[1]))):
                comparison.require(previous is None or previous < axis, 'input bin axes are not strictly ordered')
                previous = axis
                streams = []
                for name, database in databases.items():
                    if name == 'integer':
                        identity = comparison.keys.thread_key(database, axis[0])
                        cursor = database.execute('SELECT b.prefix,r.kind,r.origin FROM usage_reconcile_range_bins b '
                            'JOIN usage_reason_keys r USING(reason_id) WHERE b.thread_key=? AND b.level=? '
                            'ORDER BY b.prefix,b.reason_id', (identity, axis[1]))
                    else:
                        cursor = database.execute('SELECT prefix,kind,origin FROM usage_reconcile_range_bins '
                            'WHERE thread_id=? AND level=? ORDER BY prefix,kind,origin', axis)
                    streams.append(itertools.groupby(cursor, lambda row: row[0]))
                source_groups = itertools.groupby(group, lambda row: int(row[2]))
                previous_prefix = None
                for wanted_group, old_group, new_group in itertools.zip_longest(source_groups, *streams):
                    comparison.require(all(value is not None for value in (wanted_group, old_group, new_group)),
                                       'different stored bin prefix')
                    prefix, rows = wanted_group
                    comparison.require(previous_prefix is None or previous_prefix < prefix,
                                       'input bin prefixes are not strictly ordered')
                    previous_prefix = prefix
                    comparison.require(prefix == old_group[0] == new_group[0], 'different stored bin prefix')
                    wanted = [tuple(row[3:]) for row in rows]
                    for actual in (old_group[1], new_group[1]):
                        comparison.equal_members(wanted, (tuple(row[1:]) for row in actual))
                    count += len(wanted)
                    if time.monotonic() - last >= 30:
                        comparison.emit('relation_progress', relation=relation, rows=count)
                        last = time.monotonic()
        comparison.require(count == expected[relation], 'incomplete fixed-input comparison')
        table = comparison.TABLES[0 if relation == 'unknown' else 1]
        for database in databases.values():
            comparison.require(database.execute('SELECT count(*) FROM ' + table).fetchone()[0] == count,
                               'extra stored association')
    evidence = comparison.verify_record(output, case_file=output / 'cases-retained.json') if expected == comparison.EXPECTED else None
    return {'status': 'pass', 'relation': relation, 'rows': count,
            'seconds': round(time.monotonic() - started, 3), 'measurement': evidence}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--relation', choices=('unknown', 'bins'), required=True)
    args = parser.parse_args()
    source, output = args.source.absolute(), args.output.absolute()
    comparison.require(source != output and source not in output.parents, 'output must be outside frozen archive')
    tempfile.tempdir = str(output / 'scratch')
    for name in ('TEMP', 'TMP', 'SQLITE_TMPDIR'):
        os.environ[name] = tempfile.tempdir
    comparison.emit('relation_verified', **verify_relation(source, output, args.relation))


if __name__ == '__main__':
    main()
