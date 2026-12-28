"""Allowlisted, read-only projections for the Mini App. All prices are formatted on the server."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from creator import crm, income_center, miniapp_finance, miniapp_security, miniapp_settings, monetization, withdrawals
from creator.admin_overview import mgram_registrations, provider_summaries
from creator.db import now
from creator.finance_center import CASH_CATEGORIES, CASH_IN, cash_report, current_month, month_bounds
from creator.finance_obligations import Obligations, obligations
from creator.money import rub
from creator.platform_config import FEATURES, TEMPLATES, allowed
from creator.workspace import CATALOG_PITCH, owner_summary

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB

STATUSES = {"running": "Запущен", "stopped": "Остановлен", "error": "Ошибка", "restarting": "Перезапуск"}
PERIODS = ("7", "30", "all")
PAGE_SIZE = 12
PRICE_KEYS = {key: f"PRICE_{key.upper()}" for key in TEMPLATES}


class AccessDenied(Exception):
    pass


class InvalidRequest(ValueError):
    pass


def authorize(db: DB, cfg: Config, uid: int) -> bool:
    """Existing account required; no implicit registration or delegated admin escalation."""
    row = db.one("SELECT banned FROM users WHERE id=?", uid)
    admin = uid in cfg.admin_ids
    if row is None or (row["banned"] and not admin):
        raise AccessDenied
    return admin


def _price(db: DB, cfg: Config, key: str) -> int | None:
    raw = db.kv_get(f"price:{key}")
    if raw is not None and raw.lstrip("-").isdigit():
        return int(raw)
    return cfg.prices.get(key)


def _username(value) -> str:
    # No arbitrary titles, names, error messages, provider responses, or secret fields.
    return f"@{value}" if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_]{1,32}", value) else "—"


def _bot(row, *, admin: bool) -> dict:
    result = {"id": str(row["id"]), "username": _username(row["username"]),
              "template": TEMPLATES.get(row["template"], "Другой шаблон"),
              "status": STATUSES.get(row["status"], "Неизвестно"),
              "hosting": rub(row["hosting_balance"]), "vip": bool(row["vip"]),
              "for_sale": row["sale_price"] is not None}
    if admin:
        result["owner_id"] = str(row["owner_id"])
    return result


def _enum(body: dict, key: str, values, default: str) -> str:
    val = body.get(key, default)
    if not isinstance(val, str) or val not in values:
        raise InvalidRequest
    return val


def _page(body: dict) -> int:
    page = body.get("page", 0)
    if type(page) is not int or not 0 <= page <= 1_000_000:
        raise InvalidRequest
    return page


def _id(body: dict, key: str) -> int:
    value = body.get(key)
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", value):
        raise InvalidRequest
    result = int(value)
    if result > 2**63 - 1:
        raise InvalidRequest
    return result


def _paged(db: DB, table: str, fields: str, where: str, args: list, page: int):
    total = int(db.scalar(f"SELECT COUNT(*) FROM {table} WHERE {where}", *args))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages - 1)
    rows = db.all(f"SELECT {fields} FROM {table} WHERE {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                  *args, PAGE_SIZE, page * PAGE_SIZE)
    return rows, {"page": page, "pages": pages, "total": total}


def _bot_list(db: DB, cfg: Config, uid: int, body: dict, *, admin: bool) -> dict:
    status = _enum(body, "status", ("all", *STATUSES), "all")
    template = _enum(body, "template", ("all", *TEMPLATES), "all")
    flag = _enum(body, "flag", ("all", "vip", "sale", "empty"), "all")
    query = body.get("q", "")
    if not isinstance(query, str) or len(query) > 65:
        raise InvalidRequest
    where, args = ["deleted=0"], []
    if not admin:
        where.append("owner_id=?")
        args.append(uid)
    if admin and "owner_id" in body:
        where.append("owner_id=?")
        args.append(_id(body, "owner_id"))
    for key, value in (("status", status), ("template", template)):
        if value != "all":
            where.append(f"{key}=?")
            args.append(value)
    where.append({"all": "1=1", "vip": "vip=1", "sale": "sale_price IS NOT NULL", "empty": "hosting_balance<=0"}[flag])
    if query:
        text = crm.normalize_query(query)
        if text.isascii() and text.isdigit():
            where.append("id=?")
            args.append(int(text))
        else:
            where.append("instr(lower(username),?)>0")
            args.append(text)
    fields = "id,owner_id,username,template,status,vip,sale_price,hosting_balance,desired"
    if admin:
        fields += (", EXISTS(SELECT 1 FROM users u WHERE u.id=bots.owner_id AND u.banned=0) AS owner_active,"
                   " NOT EXISTS(SELECT 1 FROM bot_runtime_jobs j WHERE j.bot_id=bots.id AND j.completed_at IS NULL) AS idle")
    rows, meta = _paged(db, "bots", fields, " AND ".join(where), args, _page(body))
    items = [_bot(row, admin=admin) for row in rows]
    if admin:
        day = _price(db, cfg, "HOSTING_DAY_PRICE")
        for item, row in zip(items, rows, strict=True):
            item["selectable"] = (row["status"] == "running" and bool(row["desired"]) and row["sale_price"] is None
                                  and bool(row["owner_active"]) and bool(row["idle"]) and not db.runtime_uncertain(row["id"])
                                  and day is not None and day >= 0 and (day == 0 or row["hosting_balance"] >= day))
    return {**meta, "items": items}


def _client_list(db: DB, body: dict) -> dict:
    query = body.get("q", "")
    if not isinstance(query, str) or len(query) > 65:
        raise InvalidRequest
    page = crm.clients(db, query=query, page=_page(body),
                       stage=_enum(body, "stage", ("all", *crm.STAGES), "all"),
                       flag=_enum(body, "flag", crm.WEB_CLIENT_FLAGS, "all"), extended=True)
    return {"page": page.page, "pages": page.pages, "total": page.total,
            "items": [{"id": str(r["id"]), "username": _username(r["username"]), "bots": r["bots"],
                       "stage": crm.STAGES.get(r["stage"], "Без отметки"),
                       "paused": bool(r["orders_paused"]), "banned": bool(r["banned"]),
                       "running": r["running"], "errors": r["errors"], "vip": r["vip"],
                       "created_at": r["created_at"]} for r in page.rows]}


def _catalog(db: DB, cfg: Config, uid: int) -> dict:
    entries = []
    for key, title in TEMPLATES.items():
        price = _price(db, cfg, PRICE_KEYS[key])
        sale = price is not None and price >= 0 and allowed(db, "orders", key) and crm.orders_allowed(db, uid)
        entries.append({"title": title, "key": key, "description": CATALOG_PITCH[key],
                        "price": rub(price) if price is not None and price >= 0 else None, "available": sale})
    return {"items": entries, "hosting": rub(_price(db, cfg, "HOSTING_DAY_PRICE") or 0)}


def _earnings(db: DB, uid: int, body: dict) -> dict:
    period = _enum(body, "period", PERIODS, "30")
    bid = _id(body, "bot_id") if "bot_id" in body else None
    if bid is not None and monetization.owned_bot(db, uid, bid) is None:
        raise AccessDenied
    report, center = income_center.snapshot(db, uid, period, bid)
    holds = report.holds
    return {"center": center, "period": period, "net": rub(report.net), "credited": rub(report.credited),
            "penalties": rub(report.penalties),
            "items": [{"name": n.name, "count": n.count, "credited": rub(n.credited),
                       "penalties": rub(n.penalties), "net": rub(n.net)} for n in report.networks
                      if n.name != "Boostly" or n.count or n.penalty_count],
            "holds": {"has_history": bool(holds.awaiting or holds.held or holds.cancelled or holds.review),
                      "awaiting": rub(holds.awaiting_kop), "held": rub(holds.held_kop),
                      "cancelled": holds.cancelled, "review": holds.review}}


def _overview(db: DB, uid: int) -> dict:
    summary = owner_summary(db, uid)
    if summary is None:
        raise AccessDenied
    funds = withdrawals.available(db, uid)
    return {"balance": rub(funds.balance), "available": rub(funds.available), "total": summary.total,
            "running": summary.running, "restarting": summary.restarting, "stopped": summary.stopped,
            "errors": summary.errors, "other": summary.other}


def _obligation_signals(finance: Obligations) -> dict:
    return {"reserve": rub(finance.balance_reserve_indicator),
            "pending_withdrawals": finance.pending_withdrawals,
            "pending_net": rub(finance.pending_net_kop),
            "delayed_withdrawals": finance.delayed_withdrawals,
            "received_payments": finance.received_jobs,
            "delayed_payments": finance.delayed_payments,
            "payment_inconsistencies": finance.payment_inconsistencies,
            "boostly_review": finance.boostly_review_count}


def _admin_overview(db: DB) -> dict:
    """Operational indicators, not a live network probe or a financial balance sheet."""
    row = db.one("""
        SELECT COUNT(*) AS total,
               COUNT(CASE WHEN status='running' THEN 1 END) AS running,
               COUNT(CASE WHEN status='error' THEN 1 END) AS errors,
               COUNT(CASE WHEN status='restarting' THEN 1 END) AS restarting,
               COUNT(CASE WHEN status='stopped' THEN 1 END) AS stopped,
               COUNT(CASE WHEN hosting_balance<=0 THEN 1 END) AS empty_hosting
        FROM bots WHERE deleted=0
    """)
    clients = db.one("""
        SELECT COUNT(*) AS total, COUNT(CASE WHEN c.stage='priority' THEN 1 END) AS priority,
               COUNT(CASE WHEN c.stage='followup' THEN 1 END) AS followup,
               COUNT(CASE WHEN c.orders_paused=1 THEN 1 END) AS paused,
               COUNT(CASE WHEN u.banned=1 THEN 1 END) AS banned
        FROM users u LEFT JOIN crm_clients c ON c.user_id=u.id
    """)
    # The existing finance projection owns the definitions of delays, reserves and unsettled operations.
    finance = obligations(db)
    errors = db.all("SELECT id,owner_id,username,template,status,vip,sale_price,hosting_balance "
                    "FROM bots WHERE deleted=0 AND status='error' ORDER BY id DESC LIMIT 5")
    return {**dict(row), "clients": clients["total"],
            "queue": db.scalar("SELECT COUNT(*) FROM bot_runtime_jobs WHERE completed_at IS NULL"),
            "crm": {key: clients[key] for key in ("priority", "followup", "paused", "banned")},
            "finance": _obligation_signals(finance),
            "error_bots": [_bot(bot, admin=True) for bot in errors]}


def _admin_finance(db: DB, body: dict) -> dict:
    stamp = now()
    current = current_month(stamp)
    month = body.get("month", current)
    if not isinstance(month, str):
        raise InvalidRequest
    month_bounds(month, ts=stamp)
    section = _enum(body, "section", miniapp_finance.SECTIONS, "overview")
    if "status" in body and section not in {"payments", "withdrawals"}:
        raise InvalidRequest
    if "page" in body and section not in {"payments", "withdrawals", "reconcile"}:
        raise InvalidRequest
    common = {"month": month, "current_month": current, "section": section}
    # Short, synchronous consistent read of the creator database; no external I/O or writes.
    with db.read_snapshot():
        if section == "payments":
            status = _enum(body, "status", miniapp_finance.PAYMENT_FILTERS, "ledger")
            return {**common, **miniapp_finance.payments(db, month, status, _page(body), ts=stamp)}
        if section == "withdrawals":
            status = _enum(body, "status", miniapp_finance.WITHDRAWAL_FILTERS, "pending")
            return {**common, **miniapp_finance.withdrawals(db, month, status, _page(body), ts=stamp)}
        if section == "reconcile":
            return {**common, **miniapp_finance.reconciliation(db, month, _page(body), ts=stamp)}
        if section == "activity":
            return {**common, **miniapp_finance.activity(db, month, ts=stamp)}
        cash = cash_report(db, month, ts=stamp)
        commit = obligations(db, ts=stamp)
        return {**common, "incoming": rub(cash.known_in), "outgoing": rub(cash.known_out),
                "net": None if cash.net is None else rub(cash.net), "missing": len(cash.missing),
                "reserve": rub(commit.balance_reserve_indicator), "withdrawals": commit.pending_withdrawals,
                "pending_payments": commit.received_jobs, "signals": _obligation_signals(commit),
                "obligations": miniapp_finance.obligation_details(commit), "trend": miniapp_finance.trend(db, month, ts=stamp),
                "items": [{"name": name, "direction": "Поступление" if key in CASH_IN else "Расход",
                           "amount": None if cash.entries[key].amount is None else rub(cash.entries[key].amount)}
                          for key, name in CASH_CATEGORIES.items()]}


def _admin_networks(db: DB, body: dict) -> dict:
    period = _enum(body, "period", PERIODS, "30")
    rows = provider_summaries(db, 0 if period == "all" else int(period))
    return {"items": [{"name": r.name, "pending": r.pending, "approved": r.approved,
                       "rejected": r.rejected, "disabled": r.disabled, "credited": rub(r.gross_credits),
                       "count": r.count} for r in rows],
            "op_sites": db.scalar("SELECT count(*) FROM op_sites"),
            "network": income_center.platform(db, period), "mgram_registrations": mgram_registrations(db),
            "period": period}


def _admin_settings(db: DB, cfg: Config) -> dict:
    return {**miniapp_settings.projection(db, cfg), "items": [{"title": title, "key": key,
                       "rules": [{"name": label, "key": f"{feature}.{key}", "allowed": allowed(db, feature, key)}
                                 for feature, label in FEATURES.items()],
                       "price": rub(price) if (price := _price(db, cfg, PRICE_KEYS[key])) is not None else None}
                      for key, title in TEMPLATES.items()],
            "global_rules": [{"name": label, "key": f"{feature}.all", "allowed": allowed(db, feature)}
                             for feature, label in {**FEATURES, "ideas": "Новые идеи"}.items()]}


FIELDS = {
    "home": (), "bots": ("page", "status", "template", "flag", "q"), "catalog": (),
    "earnings": ("period", "bot_id"), "admin_home": (), "admin_bots": ("page", "status", "template", "flag", "q", "owner_id"),
    "admin_clients": ("page", "stage", "flag", "q"), "admin_finance": ("month", "section", "status", "page"),
    "admin_networks": ("period",), "admin_settings": (), "admin_security": ("section", "page", "category"),
}


def project(db: DB, cfg: Config, uid: int, body: dict, *, ops=None, supervisor=None) -> dict:
    """Identity comes exclusively from verified initData, never a body/user-supplied ID."""
    with db.read_snapshot():
        return _project(db, cfg, uid, body, ops=ops, supervisor=supervisor)


def _project(db: DB, cfg: Config, uid: int, body: dict, *, ops=None, supervisor=None) -> dict:
    admin = authorize(db, cfg, uid)
    view = body.get("view")
    if not isinstance(view, str) or view not in FIELDS or set(body) - {"view", *FIELDS[view]}:
        raise InvalidRequest
    if view.startswith("admin_") and not admin:
        raise AccessDenied
    if view == "home":
        payload = _overview(db, uid)
    elif view == "catalog":
        payload = _catalog(db, cfg, uid)
    elif view in {"bots", "admin_bots"}:
        payload = _bot_list(db, cfg, uid, body, admin=view == "admin_bots")
    elif view == "earnings":
        payload = _earnings(db, uid, body)
    elif view == "admin_home":
        payload = _admin_overview(db)
    elif view == "admin_clients":
        payload = _client_list(db, body)
    elif view == "admin_finance":
        payload = _admin_finance(db, body)
    elif view == "admin_networks":
        payload = _admin_networks(db, body)
    elif view == "admin_security":
        section = _enum(body, "section", miniapp_security.SECTIONS, "monitor")
        if set(body) - ({"view", "section"} | ({"page"} if section == "team" else
                                                {"page", "category"} if section == "audit" else set())):
            raise InvalidRequest
        with db.read_snapshot():
            if section == "team":
                payload = miniapp_security.team(db, cfg, _page(body))
            elif section == "audit":
                category = _enum(body, "category", ("all", *miniapp_security.AUDIT_GROUPS, "other"), "all")
                payload = miniapp_security.audit(db, _page(body), category)
            else:
                payload = miniapp_security.monitor(db, cfg, ops, supervisor)
        payload["section"] = section
    else:
        payload = _admin_settings(db, cfg)
    return {"view": view, "admin": admin, "data": payload}
