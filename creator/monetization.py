"""Read-only owner monetization reports. Money is scoped by recorded recipient.

Provider registrations are bot properties, not proof of payments or live health.
No external API calls, child keys, payment mutations or new tables/columns.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from creator.db import DB, now
from creator.money import rub

PERIODS = {"7": "7 дней", "30": "30 дней", "all": "Всё время"}
NETWORKS = (("tgrass", "TGrass", "tgrass_ops"), ("piarflow", "PiarFlow", "pf_ops"),
            ("boostly", "Boostly", "boostly_ops"))
STATUS_LABELS = {
    "pending": "заявка на рассмотрении", "approved": "одобрение записано",
    "rejected": "заявка отклонена", "disabled": "отключено",
}
PAGE_SIZE = 8
MAX_ID = 2**63 - 1
UNAVAILABLE = "Сведения о монетизации временно недоступны."
USERNAME = re.compile(r"[A-Za-z0-9_]{1,32}")


def _id(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_ID:
        raise ValueError("Invalid id")
    return value


def bounds(period: str, ts: int | None = None) -> tuple[int, int]:
    if period not in PERIODS:
        raise ValueError("Invalid period")
    end = now() if ts is None else ts
    if type(end) is not int or not 0 <= end < MAX_ID:
        raise ValueError("Invalid timestamp")
    return (0 if period == "all" else max(0, end - int(period) * 86400), end + 1)


@dataclass(frozen=True)
class NetworkMoney:
    name: str
    count: int
    credited: int
    penalty_count: int
    penalties: int

    @property
    def net(self) -> int:
        return self.credited - self.penalties


@dataclass(frozen=True)
class Holds:
    awaiting: int
    awaiting_kop: int
    held: int
    held_kop: int
    cancelled: int
    review: int


@dataclass(frozen=True)
class Report:
    period: str
    networks: tuple[NetworkMoney, ...]
    holds: Holds

    @property
    def credited(self) -> int:
        return sum(n.credited for n in self.networks)

    @property
    def penalties(self) -> int:
        return sum(n.penalties for n in self.networks)

    @property
    def net(self) -> int:
        return self.credited - self.penalties


@dataclass(frozen=True)
class OwnedBot:
    id: int
    template: str
    username: str | None
    tgrass: str | None
    piarflow: str | None
    boostly: str | None
    broadcasts: bool

    @property
    def label(self) -> str:
        return f"@{self.username}" if self.username and USERNAME.fullmatch(self.username) else f"Бот #{self.id}"


def _bot(row) -> OwnedBot:
    return OwnedBot(row["id"], row["template"], row["username"], row["tgrass"], row["piarflow"],
                    row["boostly"], bool(row["broadcasts"]))


_BOT_QUERY = """
    SELECT b.id,b.template,b.username,t.status AS tgrass,p.status AS piarflow,
           bl.status AS boostly,m.bot_id IS NOT NULL AS broadcasts
    FROM bots b LEFT JOIN tgrass_bots t ON t.bot_id=b.id
    LEFT JOIN pf_bots p ON p.bot_id=b.id LEFT JOIN boostly_bots bl ON bl.bot_id=b.id
    LEFT JOIN mgram_bots m ON m.bot_id=b.id WHERE b.owner_id=? AND b.deleted=0
"""


def owned_bot(db: DB, uid: int, bot_id: int) -> OwnedBot | None:
    row = db.one(_BOT_QUERY + " AND b.id=?", _id(uid), _id(bot_id))
    return _bot(row) if row is not None else None


def bot_page(db: DB, uid: int, page: int = 0) -> tuple[list[OwnedBot], int, int, int]:
    _id(uid)
    if type(page) is not int or not 0 <= page <= MAX_ID:
        raise ValueError("Invalid page")
    total = int(db.scalar("SELECT COUNT(*) FROM bots WHERE owner_id=? AND deleted=0", uid))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages - 1)
    rows = db.all(_BOT_QUERY + " ORDER BY b.id DESC LIMIT ? OFFSET ?", uid, PAGE_SIZE, page * PAGE_SIZE)
    return [_bot(row) for row in rows], page, pages, total


def report(db: DB, uid: int, period: str, *, bot_id: int | None = None, ts: int | None = None) -> Report:
    """All-time holds, period credits/penalties. Sold/deleted bots remain in personal history.

    A bot-specific view requires current ownership as well as recipient scope. Historical
    financial rows from the previous owner are never included in the new owner's view.
    """
    _id(uid)
    if bot_id is not None and owned_bot(db, uid, bot_id) is None:
        raise LookupError("Bot not found")
    start, end = bounds(period, ts)
    scope = "owner_id=?" if bot_id is None else "owner_id=? AND bot_id=?"
    args = (uid,) if bot_id is None else (uid, bot_id)
    parts, params = [], []
    for key, name, table in NETWORKS:
        parts.append(f"SELECT '{name}' AS name,COUNT(*) AS n,COALESCE(SUM(reward_kop),0) AS amount,"
                     f"(SELECT COUNT(*) FROM unsubscribe_penalties WHERE provider=? AND {scope} "
                     "AND created_at>=? AND created_at<?) AS pn,"
                     f"(SELECT COALESCE(SUM(amount),0) FROM unsubscribe_penalties WHERE provider=? AND {scope} "
                     "AND created_at>=? AND created_at<?) AS pa "
                     f"FROM {table} WHERE {scope} AND created_at>=? AND created_at<?")
        params.extend((key, *args, start, end, key, *args, start, end, *args, start, end))
    net_scope = "owner=?" if bot_id is None else "owner=? AND bot=?"
    parts.append(f"SELECT 'Сеть Креатора',COUNT(*),COALESCE(SUM(publisher),0),0,0 FROM net_sources "
                 f"WHERE {net_scope} AND paid>=? AND paid<? HAVING COUNT(*)>0")
    params.extend((*args, start, end))
    # Single SQLite statement: a concurrent Boostly release cannot appear in both
    # the credited total and the held amount of this snapshot.
    rows = db.all("WITH earnings AS (" + " UNION ALL ".join(parts) + ") "
                  "SELECT * FROM earnings CROSS JOIN (SELECT "
                  "COALESCE(SUM(status='held' AND paid_at IS NULL),0) AS awaiting,"
                  "COALESCE(SUM(CASE WHEN status='held' AND paid_at IS NULL THEN reward_kop END),0) AS awaiting_kop,"
                  "COALESCE(SUM(status='held' AND paid_at IS NOT NULL),0) AS held,"
                  "COALESCE(SUM(CASE WHEN status='held' AND paid_at IS NOT NULL THEN reward_kop END),0) AS held_kop,"
                  "COALESCE(SUM(status='cancelled'),0) AS cancelled,COALESCE(SUM(status='review'),0) AS review "
                  f"FROM boostly_rewards WHERE {scope})", *params, *args)
    if bot_id is not None and owned_bot(db, uid, bot_id) is None:
        raise LookupError("Bot not found")
    first = rows[0]
    holds = Holds(*(int(first[key]) for key in ("awaiting", "awaiting_kop", "held", "held_kop", "cancelled", "review")))
    return Report(period, tuple(NetworkMoney(r["name"], r["n"], r["amount"], r["pn"], r["pa"]) for r in rows), holds)


def read_child_activity(path: Path, period: str, *, microtasks: bool = False,
                        ts: int | None = None) -> tuple[int | None, int | None]:
    """Read one child DB once; missing/corrupt data stays unknown, not zero."""
    start, end = bounds(period, ts)
    try:
        if not path.is_file():
            return None, None
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            users = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            done = None
            if microtasks:
                try:
                    done = int(conn.execute("SELECT COUNT(*) FROM micro_mgram_done WHERE created_at>=? AND created_at<?",
                                            (start, end)).fetchone()[0])
                except sqlite3.Error:
                    pass
            return users, done
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None, None


def recorded_status(status: str | None) -> str:
    if status is None:
        return "нет записи о заявке"
    return STATUS_LABELS.get(status, "статус неизвестен")


def admission_hint(status: str | None, configured: bool, accepting: bool, users: int | None, minimum: int) -> str:
    if status in {"approved", "pending"}:
        return "новая заявка не нужна"
    if not configured:
        return "подключение сети не настроено"
    if not accepting:
        return "новые заявки приостановлены"
    if users is None:
        return "аудитория не проверена"
    if users < minimum:
        return f"не хватает {minimum - users} пользователей"
    return "порог выполнен; можно открыть условия заявки"


def report_lines(item: Report) -> list[str]:
    lines = [f"Начислено: {rub(item.credited)} · корректировки за отписки: {rub(item.penalties)}",
             f"<b>Нетто начислений: {rub(item.net)}</b>"]
    for net in item.networks:
        if net.name == "Boostly" and not (net.count or net.penalty_count):
            continue
        lines.append(f"{net.name}: {rub(net.credited)} ({net.count} зачтено)"
                     + (f" − {rub(net.penalties)} ({net.penalty_count} коррект.)" if net.penalty_count else ""))
    return lines


def hold_lines(holds: Holds) -> list[str]:
    if not (holds.awaiting or holds.held or holds.cancelled or holds.review):
        return []
    return ["Boostly · архивные удержания (автоматическая обработка отключена):",
            f"Ожидают оплаты сетью: {rub(holds.awaiting_kop)} ({holds.awaiting})",
            f"На гарантийном удержании: {rub(holds.held_kop)} ({holds.held})",
            f"Отменено: {holds.cancelled} · на сверке: {holds.review}"]
