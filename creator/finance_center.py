"""Reconciliation evidence, deliberately independent of spendable balances and payouts.

Cash statement entries are manually attested RUB-equivalent receipts/outflows for
UTC calendar months, not accounting profit. Revisions are append-only and use CAS.
Local operation reports and native provider amounts are never added to cash totals.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from creator.money import parse_rub

if TYPE_CHECKING:
    from creator.db import DB

# Mutually exclusive cash categories. A blank is unknown, not zero.
CASH_IN = {
    "tgrass": "TGrass", "piarflow": "PiarFlow", "mgram": "MGRAM", "boostly": "Boostly",
    "client": "Платежи клиентов", "other_in": "Прочие поступления",
}
CASH_OUT = {
    "payouts": "Выплаты владельцам", "refunds": "Возвраты клиентам",
    "operations": "Серверы, сервисы, налоги", "other_out": "Прочие расходы",
}
CASH_CATEGORIES = CASH_IN | CASH_OUT
MAX_AMOUNT = 99_999_999_999  # same 9-digit rouble limit as parse_rub
MIN_MONTH = "2000-01"
NETWORKS = (("tgrass", "TGrass", "tgrass_ops"), ("piarflow", "PiarFlow", "pf_ops"),
            ("boostly", "Boostly", "boostly_ops"))


class StaleRevision(ValueError):
    """The report has changed since the edit was opened."""


def current_month(ts: int | None = None) -> str:
    moment = datetime.now(timezone.utc) if ts is None else datetime.fromtimestamp(ts, timezone.utc)
    return moment.strftime("%Y-%m")


def shift_month(month: str, offset: int) -> str:
    if not isinstance(month, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
        raise ValueError("Invalid month")
    year, number = map(int, month.split("-"))
    y, m = divmod(year * 12 + number - 1 + offset, 12)
    if not 1 <= y <= 9999:
        raise ValueError("Invalid month")
    return f"{y:04d}-{m + 1:02d}"


def month_bounds(month: str, *, ts: int | None = None) -> tuple[int, int]:
    """Half-open UTC interval; reject future months and invalid callback values."""
    next_month = shift_month(month, 1)
    if not MIN_MONTH <= month <= current_month(ts):
        raise ValueError("Invalid reporting month")
    start = datetime.fromisoformat(month + "-01").replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(next_month + "-01").replace(tzinfo=timezone.utc)
    return int(start.timestamp()), int(end.timestamp())


def parse_amount(raw: str) -> int | None:
    """'-' explicitly marks unknown. Invalid input raises instead of becoming unknown."""
    if raw.strip() == "-":
        return None
    if not re.fullmatch(r"[0-9]{1,9}(?:[.,][0-9]{1,2})?", raw.strip()):
        raise ValueError("Invalid amount")
    value = parse_rub(raw)
    if value is None or value > MAX_AMOUNT:
        raise ValueError("Invalid amount")
    return value


def ensure_schema(db: DB) -> None:
    with db.tx() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS finance_cash_revisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month TEXT NOT NULL,
                category TEXT NOT NULL,
                amount_kop INTEGER CHECK(amount_kop IS NULL OR (typeof(amount_kop)='integer' AND amount_kop>=0)),
                admin_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                previous_id INTEGER REFERENCES finance_cash_revisions(id)
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS ix_finance_cash_latest ON finance_cash_revisions(month,category,id DESC)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_finance_cash_history ON finance_cash_revisions(month,id DESC)")
        for table in ("tgrass_ops", "pf_ops", "boostly_ops", "unsubscribe_penalties"):
            c.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_finance_date ON {table}(created_at)")
            c.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_owner_date ON {table}(owner_id,created_at,bot_id)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_boostly_rewards_paid ON boostly_rewards(paid_at)")


@dataclass(frozen=True)
class CashEntry:
    revision: int
    amount: int | None
    admin_id: int | None = None
    created_at: int | None = None


@dataclass(frozen=True)
class CashReport:
    month: str
    entries: dict[str, CashEntry]

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(key for key in CASH_CATEGORIES if self.entries[key].amount is None)

    @property
    def known_in(self) -> int:
        return sum(self.entries[key].amount or 0 for key in CASH_IN)

    @property
    def known_out(self) -> int:
        return sum(self.entries[key].amount or 0 for key in CASH_OUT)

    @property
    def net(self) -> int | None:
        return None if self.missing else self.known_in - self.known_out


def cash_report(db: DB, month: str, *, ts: int | None = None) -> CashReport:
    month_bounds(month, ts=ts)
    rows = db.all(
        "SELECT r.id,r.category,r.amount_kop,r.admin_id,r.created_at FROM finance_cash_revisions r "
        "JOIN (SELECT MAX(id) AS id FROM finance_cash_revisions WHERE month=? GROUP BY category) x ON r.id=x.id",
        month,
    )
    entries = dict.fromkeys(CASH_CATEGORIES, CashEntry(0, None))
    for r in rows:
        if r["category"] in entries:
            entries[r["category"]] = CashEntry(r["id"], r["amount_kop"], r["admin_id"], r["created_at"])
    return CashReport(month, entries)


def save_cash_entry(db: DB, month: str, category: str, amount: int | None, *, admin_id: int,
                    expected_revision: int, ts: int | None = None) -> int:
    """Append a revision, without touching balances. Authorization is enforced by handlers.

    Reject stale confirmations including repeat delivery after successful commit. A
    correction never overwrites an earlier value, and clearing means unknown, not zero.
    """
    from creator.db import now

    stamp = now() if ts is None else ts
    month_bounds(month, ts=stamp)
    if (category not in CASH_CATEGORIES or type(admin_id) is not int or not 0 < admin_id <= 2**63 - 1
            or type(expected_revision) is not int or not 0 <= expected_revision <= 2**63 - 1
            or (amount is not None and (type(amount) is not int or not 0 <= amount <= MAX_AMOUNT))):
        raise ValueError("Invalid cash revision")
    with db.tx() as c:
        previous = c.execute("SELECT id,amount_kop FROM finance_cash_revisions WHERE month=? AND category=? "
                             "ORDER BY id DESC LIMIT 1", (month, category)).fetchone()
        revision = previous["id"] if previous else 0
        if revision != expected_revision:
            raise StaleRevision("Statement was updated")
        if previous is not None and previous["amount_kop"] == amount:
            return revision  # no-op for identical explicit attestation
        if previous is None and amount is None:
            return 0
        cur = c.execute("INSERT INTO finance_cash_revisions(month,category,amount_kop,admin_id,created_at,previous_id) "
                        "VALUES(?,?,?,?,?,?)", (month, category, amount, admin_id, stamp, revision or None))
        new_revision = int(cur.lastrowid)
        c.execute("INSERT INTO admin_actions(admin_id,action,target,detail,created_at) VALUES(?,?,?,?,?)",
                  (admin_id, "finance_cash", f"{month}:{category}",
                   f"revision={new_revision}; previous={revision}; amount_kop={amount}", stamp))
        return new_revision


def cash_history(db: DB, month: str, page: int = 0, *, ts: int | None = None) -> tuple[list, int, int]:
    month_bounds(month, ts=ts)
    size = 8
    count = db.scalar("SELECT COUNT(*) FROM finance_cash_revisions WHERE month=?", month)
    pages = max(1, (count + size - 1) // size)
    page = max(0, min(page, pages - 1))
    rows = db.all("SELECT r.id,r.category,r.amount_kop,r.admin_id,r.created_at,p.amount_kop AS old_amount "
                  "FROM finance_cash_revisions r LEFT JOIN finance_cash_revisions p ON r.previous_id=p.id "
                  "WHERE r.month=? ORDER BY r.id DESC LIMIT ? OFFSET ?", month, size, page * size)
    return rows, page, pages


@dataclass(frozen=True)
class NetworkActivity:
    name: str
    count: int
    credited: int
    penalty_count: int
    penalties: int

    @property
    def net(self) -> int:
        return self.credited - self.penalties


@dataclass(frozen=True)
class ActivityReport:
    networks: tuple[NetworkActivity, ...]
    boostly_paid_minor: int
    boostly_review_minor: int
    boostly_paid_count: int
    boostly_review_count: int
    mgram_registrations: int


def activity_report(db: DB, month: str, *, bot_id: int | None = None, ts: int | None = None) -> ActivityReport:
    """Recorded operation dates and penalty dates, not payment dates. No provider keys.

    Bot-scoped views include historical recipients and are admin-only. Boostly paid
    amounts are local observations in USD 1/10000, not wallet balance or cash received.
    """
    start, end = month_bounds(month, ts=ts)
    if bot_id is not None and (type(bot_id) is not int or not 0 < bot_id <= 2**63 - 1):
        raise ValueError("Invalid bot")
    scope = " AND bot_id=?" if bot_id is not None else ""
    args = (start, end) if bot_id is None else (start, end, bot_id)
    # Read operation and penalty totals together; other observations are queried separately.
    parts = []
    params = []
    for key, name, table in NETWORKS:
        parts.append(f"SELECT '{name}' AS name,COUNT(*) AS n,COALESCE(SUM(reward_kop),0) AS amount,"
                     "(SELECT COUNT(*) FROM unsubscribe_penalties WHERE provider=? AND created_at>=? AND created_at<?"
                     f"{scope}) AS pn,(SELECT COALESCE(SUM(amount),0) FROM unsubscribe_penalties WHERE provider=? "
                     f"AND created_at>=? AND created_at<?{scope}) AS pa FROM {table} "
                     f"WHERE created_at>=? AND created_at<?{scope}")
        params.extend((key, *args, key, *args, *args))
    rows = db.all(" UNION ALL ".join(parts), *params)
    paid = db.one("SELECT COALESCE(SUM(CASE WHEN status IN ('held','released') THEN publisher_minor END),0) AS good,"
                  "COALESCE(SUM(CASE WHEN status IN ('review','cancelled') THEN publisher_minor END),0) AS disputed,"
                  "COALESCE(SUM(status IN ('held','released')),0) AS n,"
                  "COALESCE(SUM(status IN ('review','cancelled')),0) AS rn FROM boostly_rewards "
                  "WHERE paid_at>=? AND paid_at<? AND publisher_minor>0" + scope, *args)
    if bot_id is None:
        registrations = db.scalar("SELECT COUNT(*) FROM mgram_bots m JOIN bots b ON b.id=m.bot_id WHERE b.deleted=0")
    else:
        registrations = db.scalar("SELECT COUNT(*) FROM mgram_bots WHERE bot_id=?", bot_id)
    return ActivityReport(tuple(NetworkActivity(r["name"], r["n"], r["amount"], r["pn"], r["pa"]) for r in rows),
                          paid["good"], paid["disputed"], paid["n"], paid["rn"], registrations)


def usd_minor(value: int) -> str:
    """Exact Boostly 1/10000 USD presentation; never uses float or implicit RUB conversion."""
    sign = "-" if value < 0 else ""
    whole, frac = divmod(abs(value), 10000)
    return f"{sign}{whole}.{frac:04d} USD"


def mgram_child_count(path: Path, month: str, *, ts: int | None = None) -> int | None:
    """Count local credited MGRAM tasks in one existing child DB, without opening it for writing.

    Missing DB/table or unreadable DB means unknown, not a financial zero. Child rewards
    use configurable units, so they are intentionally not summed in RUB.
    """
    start, end = month_bounds(month, ts=ts)
    try:
        if not path.is_file():
            return None
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM micro_mgram_done WHERE created_at>=? AND created_at<?",
                                    (start, end)).fetchone()[0])
        finally:
            conn.close()
    except (OSError, sqlite3.Error, ValueError):
        return None
