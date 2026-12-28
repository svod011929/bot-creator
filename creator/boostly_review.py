"""Server-only operator workflow for malformed Boostly event reconciliation."""
from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from creator.boostly_rewards import MALFORMED_KEY, REVIEWED_KEY, acknowledge_malformed
from creator.db import DB


def status(path: Path) -> tuple[int, int]:
    """Read counts without initializing or migrating a live database."""
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri() + '?mode=ro', uri=True)) as conn:
        marks = dict(conn.execute('SELECT key,value FROM boostly_meta WHERE key IN (?,?)', (MALFORMED_KEY, REVIEWED_KEY)))
    total = int(marks.get(MALFORMED_KEY, '0'))
    reviewed = int(marks.get(REVIEWED_KEY, '0'))
    if total < 0 or reviewed < 0 or reviewed > total:
        raise ValueError('Invalid review counters')
    return total, total - reviewed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--ack-reviewed', type=int, metavar='TOTAL')
    parser.add_argument('--confirm-reconciled', action='store_true', help='Attest that all affected events were reconciled')
    args = parser.parse_args(argv)
    if not args.db.is_file():
        parser.error('Existing creator database required')
    if (args.ack_reviewed is not None) != args.confirm_reconciled:
        parser.error('Acknowledgement requires --ack-reviewed TOTAL and --confirm-reconciled together')
    try:
        total, pending = status(args.db)
        print(f'Malformed events: {total}; awaiting reconciliation: {pending}')
        if args.ack_reviewed is None:
            return 0
        if not pending or args.ack_reviewed != total:
            print('Review count changed or there are no unresolved events. Nothing acknowledged.')
            return 1
        db = DB(args.db)
        try:
            if not acknowledge_malformed(db, args.ack_reviewed):
                print('Review count changed. Nothing acknowledged.')
                return 1
        finally:
            db.close()
        print('Operator attestation recorded. No funds released by this command.')
        return 0
    except (OSError, sqlite3.Error, ValueError):
        print('Unable to verify review counters; no acknowledgement performed.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
