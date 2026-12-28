"""Synthetic SQLite benchmark; no production DB, network, tokens, or service restarts.

Run from the application directory: python -m scripts.benchmark_6h3 --rows 200000.
"""
from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from contextlib import closing
from pathlib import Path

from creator.db import DB


def run(rows, work_dir):
    with tempfile.TemporaryDirectory(prefix='bc6h3-bench-', dir=work_dir) as work:
        with closing(DB(Path(work) / 'fixture.db')) as db:
            # Same production schema and query shape. All records and IDs are synthetic.
            with db.tx() as c:
                c.executemany('INSERT INTO bot_runtime_jobs(source_key,bot_id,action,created_at,completed_at) '
                              'VALUES(?,?,?,?,?)',
                              ((f'fixture-{i}', i % 2000 + 1, 'sync', i, None if i % 5 else i)
                               for i in range(1, rows + 1)))
                c.executemany('INSERT INTO bots(owner_id,template,token,username,created_at,desired,deleted) '
                              'VALUES(?,?,?,?,?,?,?)',
                              ((1, 'clicker', f'fixture-{i}', f'bot{i}', i, int(i % 20 == 0), int(i % 3 == 0))
                               for i in range(1, 20001)))
            target = 1999
            before = ('SELECT * FROM bot_runtime_jobs INDEXED BY ix_runtime_jobs_pending '
                      'WHERE completed_at IS NULL AND bot_id=? ORDER BY id LIMIT 100')
            after = 'SELECT * FROM bot_runtime_jobs WHERE completed_at IS NULL AND bot_id=? ORDER BY id LIMIT 100'
            assert [tuple(r) for r in db.all(before, target)] == [tuple(r) for r in db.all(after, target)]
            assert any('ix_runtime_jobs_bot_pending' in r['detail'] for r in db.all('EXPLAIN QUERY PLAN ' + after, target))
            samples = {'old': [], 'new': []}
            # Warm cache, alternate order; report medians, not a production SLA.
            for i in range(41):
                sequence = [('old', before), ('new', after)]
                if i % 2:
                    sequence.reverse()
                for name, sql in sequence:
                    start = time.perf_counter()
                    db.all(sql, target)
                    elapsed = (time.perf_counter() - start) * 1000
                    if i:
                        samples[name].append(elapsed)
            fleet_old = db.all('SELECT * FROM bots WHERE desired=1 AND deleted=0')
            fleet_new = db.bots_to_run()
            assert sorted(r['id'] for r in fleet_old) == [r['id'] for r in fleet_new]
            return {'synthetic': True, 'runtime_jobs': rows, 'bots': 20000, 'iterations': 40,
                    'pending_lookup_old_median_ms': round(statistics.median(samples['old']), 4),
                    'pending_lookup_new_median_ms': round(statistics.median(samples['new']), 4),
                    'fleet_rows': len(fleet_new), 'old_columns': len(fleet_old[0]), 'new_columns': len(fleet_new[0]),
                    'same_results': True, 'quick_check': db.scalar('PRAGMA quick_check')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rows', type=int, default=200000)
    parser.add_argument('--work-dir', type=Path, default=Path('/var/tmp'))
    args = parser.parse_args()
    if not 10000 <= args.rows <= 1000000:
        parser.error('--rows must be 10000..1000000')
    print(json.dumps(run(args.rows, args.work_dir), indent=2))


if __name__ == '__main__':
    main()
