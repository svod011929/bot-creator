"""Delegated read-only permissions. Never promote staff into ADMIN_IDS.

Only configuration admins may mutate grants. A revision survives revocation, so
an old confirmation cannot resurrect an earlier grant (including ABA changes).
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from creator.db import now

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB

SUPPORT = 1
OPERATIONS = 2
FINANCE = 4
ANALYTICS = 8
ALL = SUPPORT | OPERATIONS | FINANCE | ANALYTICS
PERMISSIONS = {
    SUPPORT: "Поддержка · каталог клиентов",
    OPERATIONS: "Техподдержка · каталог ботов",
    FINANCE: "Финансы · агрегированные отчёты",
    ANALYTICS: "Аналитика · общая статистика",
}
PRESETS = {"support": SUPPORT, "ops": OPERATIONS, "finance": FINANCE, "analyst": ANALYTICS}
DURATIONS = {"1d": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "forever": None}
MAX_ID = 2**52 - 1
PAGE = 8
DRAFT_TTL = 900


class GrantError(ValueError):
    """Invalid or unauthorized grant operation (no database mutation)."""


class StaleGrant(GrantError):
    """Another administrator has changed the grant."""


def parse_uid(raw: str) -> int | None:
    if not isinstance(raw, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", raw):
        return None
    uid = int(raw)
    return uid if uid <= MAX_ID else None


def valid_mask(mask: int) -> bool:
    return type(mask) is int and 0 <= mask <= ALL


def ensure_schema(db: DB) -> None:
    with db.tx() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS staff_grants (
                user_id INTEGER PRIMARY KEY CHECK(user_id>0),
                mask INTEGER NOT NULL CHECK(typeof(mask)='integer' AND mask BETWEEN 0 AND 15),
                revision INTEGER NOT NULL CHECK(revision>0),
                expires_at INTEGER CHECK(expires_at IS NULL OR expires_at>0),
                updated_by INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS ix_staff_grants_updated ON staff_grants(updated_at DESC,user_id DESC)")


@dataclass(frozen=True)
class Grant:
    user_id: int
    mask: int = 0
    revision: int = 0
    expires_at: int | None = None
    updated_by: int | None = None
    updated_at: int | None = None

    def active(self, ts: int) -> bool:
        return valid_mask(self.mask) and self.mask != 0 and (self.expires_at is None or self.expires_at > ts)


def get_grant(db: DB, uid: int) -> Grant:
    row = db.one("SELECT * FROM staff_grants WHERE user_id=?", uid)
    return Grant(**dict(row)) if row else Grant(uid)


def reserved(cfg: Config, uid: int) -> bool:
    # The separately configured withdrawal approver remains outside this model.
    return uid in cfg.admin_ids or uid == cfg.approver


def effective_mask(db: DB, cfg: Config, uid: int, *, ts: int | None = None) -> int:
    """Fail closed for expired, banned, missing, revoked or reserved accounts."""
    if type(uid) is not int or not 1 <= uid <= MAX_ID or reserved(cfg, uid):
        return 0
    stamp = now() if ts is None else ts
    row = db.one(
        "SELECT g.mask FROM staff_grants g JOIN users u ON u.id=g.user_id "
        "WHERE g.user_id=? AND u.banned=0 AND (g.expires_at IS NULL OR g.expires_at>?)", uid, stamp,
    )
    return row["mask"] if row and valid_mask(row["mask"]) else 0


def expiry_for(duration: str, ts: int) -> int | None:
    if duration not in DURATIONS:
        raise GrantError("Неизвестный срок доступа")
    seconds = DURATIONS[duration]
    return ts + seconds if seconds is not None else None


def save_grant(db: DB, cfg: Config, actor: int, uid: int, mask: int, expected_revision: int,
               expires_at: int | None, *, ts: int | None = None) -> Grant:
    """CAS + audit in one transaction. No balance, key or config writes."""
    stamp = now() if ts is None else ts
    if type(actor) is not int or actor not in cfg.admin_ids:
        raise GrantError("Нет права управлять доступом")
    if type(uid) is not int or not 1 <= uid <= MAX_ID or reserved(cfg, uid):
        raise GrantError("Доступ этого аккаунта управляется конфигурацией сервера")
    if not valid_mask(mask) or type(expected_revision) is not int or expected_revision < 0:
        raise GrantError("Некорректные права или версия")
    if mask == 0:
        expires_at = None
    elif expires_at is not None and (type(expires_at) is not int or not stamp < expires_at <= stamp + 30 * 86400):
        raise GrantError("Некорректный или истёкший срок доступа")
    with db.tx() as c:
        if actor not in cfg.admin_ids or reserved(cfg, uid):
            raise GrantError("Полномочия администратора изменились")
        user = c.execute("SELECT banned FROM users WHERE id=?", (uid,)).fetchone()
        if mask and (user is None or user["banned"] != 0):
            raise GrantError("Сотрудник должен запустить бота и не быть заблокирован")
        row = c.execute("SELECT * FROM staff_grants WHERE user_id=?", (uid,)).fetchone()
        old = Grant(**dict(row)) if row else Grant(uid)
        if old.revision != expected_revision:
            raise StaleGrant("Права уже изменены. Откройте карточку заново")
        if (old.mask, old.expires_at) == (mask, expires_at):
            return old
        grant = Grant(uid, mask, old.revision + 1, expires_at, actor, stamp)
        c.execute("""
            INSERT INTO staff_grants(user_id,mask,revision,expires_at,updated_by,updated_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET mask=excluded.mask, revision=excluded.revision,
                expires_at=excluded.expires_at, updated_by=excluded.updated_by, updated_at=excluded.updated_at
        """, (uid, mask, grant.revision, expires_at, actor, stamp))
        detail = f"mask={old.mask}->{mask};rev={grant.revision};until={expires_at or 0};prev={old.expires_at or 0}"
        c.execute("INSERT INTO admin_actions(admin_id,action,target,detail,created_at) VALUES(?,?,?,?,?)",
                  (actor, "staff_access", str(uid), detail, stamp))
        return grant


@dataclass(frozen=True)
class Page:
    rows: list
    page: int
    pages: int
    total: int


def grant_page(db: DB, page: int = 0) -> Page:
    total = db.scalar("SELECT COUNT(*) FROM staff_grants") or 0
    pages = max(1, (total + PAGE - 1) // PAGE)
    page = max(0, min(page, pages - 1))
    rows = db.all("SELECT g.*,u.banned,u.username FROM staff_grants g LEFT JOIN users u ON u.id=g.user_id "
                  "ORDER BY g.updated_at DESC,g.user_id DESC LIMIT ? OFFSET ?", PAGE, page * PAGE)
    return Page(rows, page, pages, total)


# Strict, explicit workspace allowlist. No delegated request is translated to a:*.
BOT_FILTERS = {"all": "Все", "running": "Запущены", "error": "Ошибки", "stopped": "Остановлены"}
USER_FILTERS = {"all": "Все", "active": "Не заблокированы", "banned": "Заблокированы"}


@dataclass(frozen=True)
class Route:
    kind: str
    permission: int
    number: int = 0
    filter: str = "all"


def parse_route(raw: str | None) -> Route | None:
    if not isinstance(raw, str):
        return None
    if raw == "staff:home":
        return Route("home", 0)
    if raw == "staff:analytics":
        return Route("analytics", ANALYTICS)
    if raw in ("staff:finance:7", "staff:finance:30", "staff:finance:0"):
        return Route("finance", FINANCE, int(raw.rsplit(":", 1)[1]))
    match = re.fullmatch(r"staff:(bots|users):([0-9]{1,6}):([a-z]+)", raw)
    if match:
        kind, page, flt = match.groups()
        filters, bit = (BOT_FILTERS, OPERATIONS) if kind == "bots" else (USER_FILTERS, SUPPORT)
        return Route(kind, bit, int(page), flt) if flt in filters else None
    match = re.fullmatch(r"staff:(bot|user):([1-9][0-9]{0,15})", raw)
    if match:
        kind, value = match.groups()
        uid = parse_uid(value)
        if uid is not None:
            return Route(kind, OPERATIONS if kind == "bot" else SUPPORT, uid)
    if raw in ("staff:find:bots", "staff:find:users"):
        kind = raw.rsplit(":", 1)[1]
        return Route("find", OPERATIONS if kind == "bots" else SUPPORT, filter=kind)
    return None


def allowed(mask: int, route: Route | None) -> bool:
    return bool(valid_mask(mask) and mask and route is not None and mask & route.permission == route.permission)


@dataclass(frozen=True)
class Draft:
    uid: int
    revision: int
    mask: int
    expires_at: int | None
    nonce: str
    deadline: int

    def accepts(self, nonce: str, ts: int) -> bool:
        return self.nonce == nonce and ts < self.deadline


def new_draft(grant: Grant, ts: int) -> Draft:
    active = grant.active(ts)
    return Draft(grant.user_id, grant.revision, grant.mask if active else 0,
                 grant.expires_at if active else expiry_for("7d", ts), secrets.token_hex(8), ts + DRAFT_TTL)


def edit_draft(draft: Draft, nonce: str, action: str, ts: int) -> Draft:
    """Rotate nonce for every edit so confirmation always refers to the displayed version."""
    if not draft.accepts(nonce, ts):
        raise StaleGrant("Черновик устарел. Откройте карточку заново")
    mask, expires = draft.mask, draft.expires_at
    if action.startswith("preset_") and action[7:] in PRESETS:
        mask = PRESETS[action[7:]]
    elif action.startswith("toggle_") and action[7:] in {str(k) for k in PERMISSIONS}:
        mask ^= int(action[7:])
    elif action.startswith("duration_") and action[9:] in DURATIONS:
        expires = expiry_for(action[9:], ts)
    elif action == "revoke":
        mask = 0
    else:
        raise GrantError("Неизвестное изменение прав")
    return replace(draft, mask=mask, expires_at=expires, nonce=secrets.token_hex(8))


def confirm_draft(db: DB, cfg: Config, actor: int, draft: Draft, nonce: str, *, ts: int | None = None) -> Grant:
    stamp = now() if ts is None else ts
    if not draft.accepts(nonce, stamp):
        raise StaleGrant("Черновик устарел. Откройте карточку заново")
    return save_grant(db, cfg, actor, draft.uid, draft.mask, draft.revision, draft.expires_at, ts=stamp)
