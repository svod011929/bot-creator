"""Restricted projections for delegated workspaces: no tokens, balances or raw errors."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from creator.staff_access import BOT_FILTERS, PAGE, USER_FILTERS, Page, parse_uid

if TYPE_CHECKING:
    from creator.db import DB

# Deliberately do not use SELECT * from the legacy admin UI or retrieve last_error.
BOT_FIELDS = "id,username,template,status,desired"
USER_FIELDS = "u.id,u.username,u.banned,(SELECT COUNT(*) FROM bots b WHERE b.owner_id=u.id AND b.deleted=0) AS bots"


def _where(kind: str, flt: str) -> tuple[str, str, str, tuple]:
    if kind == "bots" and flt in BOT_FILTERS:
        suffix = " AND status=?" if flt != "all" else ""
        return BOT_FIELDS, "bots", "deleted=0" + suffix, (flt,) if suffix else ()
    if kind == "users" and flt in USER_FILTERS:
        predicate = {"all": "1=1", "active": "u.banned=0", "banned": "u.banned=1"}[flt]
        return USER_FIELDS, "users u", predicate, ()
    raise ValueError("Invalid catalog or filter")


def catalog(db: DB, kind: str, page: int, flt: str) -> Page:
    fields, table, predicate, args = _where(kind, flt)
    total = db.scalar(f"SELECT COUNT(*) FROM {table} WHERE {predicate}", *args) or 0
    pages = max(1, (total + PAGE - 1) // PAGE)
    page = max(0, min(page, pages - 1))
    rows = db.all(f"SELECT {fields} FROM {table} WHERE {predicate} ORDER BY id DESC LIMIT ? OFFSET ?",
                  *args, PAGE, page * PAGE)
    return Page(rows, page, pages, total)


def record(db: DB, kind: str, uid: int):
    fields, table, predicate, _ = _where(kind, "all")
    return db.one(f"SELECT {fields} FROM {table} WHERE {predicate} AND id=?", uid)


def lookup(db: DB, kind: str, raw: str) -> list:
    fields, table, predicate, _ = _where(kind, "all")
    value = raw.strip()
    uid = parse_uid(value)
    if uid is not None:
        condition, param = "id=?", uid
    elif re.fullmatch(r"@?[A-Za-z0-9_]{3,32}", value) and not value.isdigit():
        condition, param = "username=? COLLATE NOCASE", value.removeprefix("@")
    else:
        raise ValueError("Введите Telegram ID или @username")
    return db.all(f"SELECT {fields} FROM {table} WHERE {predicate} AND {condition} ORDER BY id DESC LIMIT ?", param, PAGE)


def analytics(db: DB) -> tuple[int, int, list]:
    # No per-client or financial information in this view.
    count = db.one("SELECT COUNT(*) AS n,COALESCE(SUM(banned=1),0) AS banned FROM users")
    rows = db.all("SELECT template,status,COUNT(*) AS n FROM bots WHERE deleted=0 GROUP BY template,status")
    return count["n"], count["banned"], rows
