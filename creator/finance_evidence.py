"""Independent, versioned cash evidence and read-only coverage reports.

No import creates a payment, changes a spendable balance or makes a payout.
Only normalized real cash movements, in RUB kopecks, belong here.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

from creator.finance_center import CASH_CATEGORIES, MAX_AMOUNT, MIN_MONTH, month_bounds, shift_month

if TYPE_CHECKING:
    from creator.db import DB

MAX_BYTES = 512 * 1024
MAX_ROWS = 1000
MAX_REVISION = 999_999_999
FIELDS = ("entry_id", "revision", "source", "day", "category", "amount_kop")
SOURCES = frozenset({"bank", "wallet", "processor"})
REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}")
HASH = re.compile(r"[0-9a-f]{64}")


class EvidenceError(ValueError):
    """Safe diagnostic: never includes statement references or raw cell values."""


@dataclass(frozen=True)
class Evidence:
    ref_hash: str
    revision: int
    source: str
    day: str
    category: str
    amount_kop: int

    @property
    def values(self) -> tuple:
        return self.source, self.day, self.category, self.amount_kop


@dataclass(frozen=True)
class EvidenceDelta:
    month: str
    category: str
    amount_kop: int


@dataclass(frozen=True)
class ImportResult:
    inserted: int
    repeated: int
    corrected: int
    voided: int
    batch_hash: str
    deltas: tuple[EvidenceDelta, ...]


def _today(ts: int | None = None) -> str:
    moment = datetime.now(timezone.utc) if ts is None else datetime.fromtimestamp(ts, timezone.utc)
    return moment.date().isoformat()


def _validate(row: Evidence, *, ts: int | None = None) -> None:
    if (not isinstance(row.ref_hash, str) or not HASH.fullmatch(row.ref_hash)
            or type(row.revision) is not int or not 1 <= row.revision <= MAX_REVISION
            or not isinstance(row.source, str) or row.source not in SOURCES
            or not isinstance(row.category, str) or row.category not in CASH_CATEGORIES
            or type(row.amount_kop) is not int or not 0 <= row.amount_kop <= MAX_AMOUNT
            or (row.revision == 1 and row.amount_kop == 0)):
        raise EvidenceError("Недопустимые поля операции.")
    if not isinstance(row.day, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row.day):
        raise EvidenceError("Некорректная дата операции.")
    try:
        date.fromisoformat(row.day)
    except ValueError:
        raise EvidenceError("Некорректная дата операции.") from None
    if not MIN_MONTH + "-01" <= row.day <= _today(ts):
        raise EvidenceError("Дата операции вне допустимого периода UTC.")


def parse_csv(raw: bytes, *, ts: int | None = None) -> tuple[Evidence, ...]:
    """Strict bounded CSV. Input IDs are never stored or shown, only SHA-256 digests."""
    if not raw or len(raw) > MAX_BYTES:
        raise EvidenceError("Файл пуст или больше 512 КиБ.")
    try:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(reader, ())) != FIELDS:
            raise EvidenceError("Неверный заголовок CSV.")
        result = []
        seen = set()
        for number, cells in enumerate(reader, 2):
            if number > MAX_ROWS + 1:
                raise EvidenceError("Не больше 1000 операций в файле.")
            if len(cells) != len(FIELDS):
                raise EvidenceError(f"Строка {number}: неверное количество полей.")
            ref, revision, source, day, category, amount = cells
            if (not REF.fullmatch(ref) or not re.fullmatch(r"[1-9][0-9]{0,8}", revision)
                    or not re.fullmatch(r"0|[1-9][0-9]{0,10}", amount)):
                raise EvidenceError(f"Строка {number}: неверный идентификатор, версия или сумма.")
            row = Evidence(hashlib.sha256(ref.encode("ascii")).hexdigest(), int(revision), source, day, category, int(amount))
            try:
                _validate(row, ts=ts)
            except EvidenceError as exc:
                raise EvidenceError(f"Строка {number}: {exc}") from None
            if row.ref_hash in seen:
                raise EvidenceError(f"Строка {number}: повтор идентификатора внутри файла.")
            seen.add(row.ref_hash)
            result.append(row)
    except (UnicodeError, csv.Error):
        raise EvidenceError("Некорректный CSV: требуется UTF-8 и стандартное экранирование.") from None
    if not result:
        raise EvidenceError("В файле нет операций.")
    return tuple(result)


def ensure_schema(db: DB) -> None:
    with db.tx() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS finance_evidence_revisions (
                ref_hash TEXT NOT NULL CHECK(length(ref_hash)=64),
                revision INTEGER NOT NULL CHECK(typeof(revision)='integer' AND revision>0),
                source TEXT NOT NULL CHECK(source IN ('bank','wallet','processor')),
                day TEXT NOT NULL,
                category TEXT NOT NULL,
                amount_kop INTEGER NOT NULL CHECK(typeof(amount_kop)='integer' AND amount_kop>=0),
                actor_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                batch_hash TEXT NOT NULL CHECK(length(batch_hash)=64),
                PRIMARY KEY(ref_hash,revision)
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS ix_finance_evidence_day ON finance_evidence_revisions(day,category)")


def import_entries(c: sqlite3.Connection, rows: tuple[Evidence, ...], *, actor_id: int,
                   apply: bool = False, ts: int | None = None, expected_hash: str | None = None) -> ImportResult:
    """Validate complete batch, compare immutable revisions, then append under caller's transaction.

    Callers MUST hold BEGIN IMMEDIATE (apply) or BEGIN (preview). Never auto-merge conflicts.
    Replaying an identical historical version is harmless even after a later correction.
    """
    if not c.in_transaction:
        raise EvidenceError("Требуется транзакция импорта.")
    if type(actor_id) is not int or not 0 < actor_id <= 2**63 - 1 or not 1 <= len(rows) <= MAX_ROWS:
        raise EvidenceError("Недопустимый оператор или размер пакета.")
    seen = set()
    pending = []
    deltas: dict[tuple[str, str], int] = defaultdict(int)
    repeated = 0
    for index, row in enumerate(rows, 1):
        _validate(row, ts=ts)
        if row.ref_hash in seen:
            raise EvidenceError(f"Операция {index}: повтор идентификатора внутри пакета.")
        seen.add(row.ref_hash)
        exact = c.execute("SELECT source,day,category,amount_kop FROM finance_evidence_revisions "
                          "WHERE ref_hash=? AND revision=?", (row.ref_hash, row.revision)).fetchone()
        if exact is not None:
            if tuple(exact) != row.values:
                raise EvidenceError(f"Операция {index}: эта версия уже имеет другие данные.")
            repeated += 1
            continue
        last = c.execute("SELECT revision,source,day,category,amount_kop FROM finance_evidence_revisions "
                         "WHERE ref_hash=? ORDER BY revision DESC LIMIT 1", (row.ref_hash,)).fetchone()
        expected = 1 if last is None else last[0] + 1
        if row.revision != expected:
            raise EvidenceError(f"Операция {index}: ожидалась версия {expected}.")
        # A void only cancels the last active record, in its original category and date.
        if row.amount_kop == 0 and (last is None or last[4] == 0 or tuple(last[1:4]) != row.values[:3]):
            raise EvidenceError(f"Операция {index}: аннулирование должно совпадать с действующей записью.")
        if last is not None and tuple(last[1:]) == row.values:
            raise EvidenceError(f"Операция {index}: новая версия не содержит изменений.")
        pending.append(row)
        if last is not None:
            deltas[(last[2][:7], last[3])] -= last[4]
        deltas[(row.day[:7], row.category)] += row.amount_kop
    # Stable canonical hash of normalized data, not raw files or references.
    normalized = json.dumps(sorted((r.ref_hash, r.revision, *r.values) for r in rows), separators=(",", ":"))
    digest = hashlib.sha256(normalized.encode("ascii")).hexdigest()
    if expected_hash is not None and digest != expected_hash:
        raise EvidenceError("Пакет отличается от предпросмотра; повторите проверку.")
    changes = tuple(EvidenceDelta(month, category, amount) for (month, category), amount in sorted(deltas.items()) if amount)
    result = ImportResult(len(pending), repeated, sum(row.revision > 1 for row in pending),
                          sum(row.amount_kop == 0 for row in pending), digest, changes)
    if apply and pending:
        stamp = int(datetime.now(timezone.utc).timestamp()) if ts is None else ts
        # All fields are fixed-schema safe values; no original IDs or statement contents in logs.
        c.executemany("INSERT INTO finance_evidence_revisions(ref_hash,revision,source,day,category,amount_kop,"
                      "actor_id,created_at,batch_hash) VALUES(?,?,?,?,?,?,?,?,?)",
                      [(r.ref_hash, r.revision, *r.values, actor_id, stamp, digest) for r in pending])
        c.execute("INSERT INTO admin_actions(admin_id,action,target,detail,created_at) VALUES(?,?,?,?,?)",
                  (actor_id, "finance_import", digest,
                   f"inserted={result.inserted}; repeated={result.repeated}; "
                   f"corrected={result.corrected}; voided={result.voided}",
                   stamp))
    return result


@dataclass(frozen=True)
class Comparison:
    category: str
    manual_kop: int | None
    imported_kop: int
    active_count: int
    voided_count: int

    @property
    def difference(self) -> int | None:
        # Even with records, this is a comparison of recorded evidence, not proof of completeness.
        if self.manual_kop is None or not self.active_count:
            return None
        return self.imported_kop - self.manual_kop


def compare_month(db: DB, month: str, *, ts: int | None = None) -> tuple[Comparison, ...]:
    """Use one SQLite statement for both sources; only the latest revision of each ID counts."""
    month_bounds(month, ts=ts)
    rows = db.all("""
        WITH evidence AS (
            SELECT r.category, SUM(r.amount_kop) AS imported,
                   SUM(r.amount_kop>0) AS active, SUM(r.amount_kop=0) AS voided
            FROM finance_evidence_revisions r
            WHERE r.day>=? AND r.day<? AND NOT EXISTS (
                SELECT 1 FROM finance_evidence_revisions n WHERE n.ref_hash=r.ref_hash AND n.revision>r.revision
            ) GROUP BY r.category
        ), manual AS (
            SELECT r.category,r.amount_kop FROM finance_cash_revisions r
            WHERE r.month=? AND r.id=(SELECT MAX(n.id) FROM finance_cash_revisions n
                                     WHERE n.month=r.month AND n.category=r.category)
        )
        SELECT category,amount_kop,NULL AS imported,0 AS active,0 AS voided FROM manual
        UNION ALL SELECT category,NULL,imported,active,voided FROM evidence
    """, month + "-01", shift_month(month, 1) + "-01", month)
    manual = {r["category"]: r["amount_kop"] for r in rows if r["imported"] is None}
    evidence = {r["category"]: (r["imported"], r["active"], r["voided"]) for r in rows if r["imported"] is not None}
    return tuple(Comparison(key, manual.get(key), *evidence.get(key, (0, 0, 0))) for key in CASH_CATEGORIES)
