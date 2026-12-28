"""Bounded, server-confirmed web edits using the existing CRM and policy services."""
from __future__ import annotations

import hmac
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from creator import crm, miniapp_security, miniapp_settings, miniapp_views
from creator import platform_config as policy
from creator.money import rub
from creator.staff_access import parse_uid, reserved

if TYPE_CHECKING:
    from creator.config import Config
    from creator.db import DB

MAX_PENDING = 256
TTL = 300
VALUES = {None: "По умолчанию", 0: "Приостановлено", 1: "Разрешено"}
ACTIONS = {"on": "Разрешить", "off": "Приостановить", "default": "По умолчанию", "undo": "Восстановить предыдущее"}


class Conflict(ValueError):
    pass


@dataclass(frozen=True)
class Pending:
    kind: str
    target: str
    draft: crm.Draft | policy.Draft | miniapp_settings.Draft | miniapp_security.StaffDraft | miniapp_security.AlertDraft
    session: str
    expires: float


def policy_title(key: str) -> str:
    feature, scope = key.split(".")
    name = "Новые идеи" if feature == "ideas" else policy.FEATURES[feature]
    return f"{name} · {('Все шаблоны' if scope == 'all' else policy.TEMPLATES[scope])}"


def _crm_value(action: str, value: str | None) -> str:
    if action == "stage":
        return crm.STAGES.get(value, "—")
    if action == "orders":
        return {"0": "Разрешены", "1": "Приостановлены"}.get(value, "—")
    return crm.NOTES.get(value, "—")


def _target(body: dict) -> tuple[str, str]:
    kind, target = body.get("kind"), body.get("target")
    if not isinstance(target, str) or not isinstance(kind, str):
        raise miniapp_views.InvalidRequest
    if kind == "staff" and parse_uid(target) is not None:
        return kind, target
    if kind == "alerts" and target == "diagnostics":
        return kind, target
    if kind == "tariff" and target in miniapp_settings.PRICE_KEYS:
        return kind, target
    if kind == "policy" and target in policy.KEYS:
        return kind, target
    if kind == "crm" and re.fullmatch(r"[1-9][0-9]{0,15}", target) and int(target) <= crm.MAX_ID:
        return kind, target
    raise miniapp_views.InvalidRequest


def _inspect(db: DB, kind: str, target: str) -> dict:
    if kind == "policy":
        setting = policy.get(db, target)
        feature, scope = target.split(".")
        rows, _, _ = policy.history(db, target)
        return {"title": policy_title(target), "revision": setting.revision, "current": VALUES[setting.value],
                "effective": "Разрешено" if policy.allowed(db, feature, None if scope == "all" else scope) else "Пауза",
                "options": [{"action": a, "value": "", "label": label} for a, label in ACTIONS.items()
                            if a != "undo" or setting.revision],
                "history": [{"at": r["created_at"], "actor": str(r["actor"]), "action": "Настройка",
                             "old": VALUES[r["old_value"]], "new": VALUES[r["new_value"]]} for r in rows]}
    uid = int(target)
    if db.one("SELECT id FROM users WHERE id=?", uid) is None:
        raise miniapp_views.AccessDenied
    profile = crm.profile(db, uid)
    summary = crm.client_summary(db, uid)
    rows = crm.history(db, uid).rows
    return {"title": f"CRM · клиент #{uid}", "revision": profile.revision,
            "current": crm.STAGES[profile.stage], "effective": _crm_value("orders", str(profile.orders_paused)),
            "bots": summary["total"], "running": summary["running"],
            "options": ([{"action": "stage", "value": key, "label": f"Статус: {label}"} for key, label in crm.STAGES.items()]
                        + [{"action": "orders", "value": "1", "label": "Пауза новых заказов"},
                           {"action": "orders", "value": "0", "label": "Разрешить новые заказы"}]
                        + [{"action": "note", "value": key, "label": f"Отметка: {label}"} for key, label in crm.NOTES.items()]),
            "history": _history_rows(rows)}


def _history_rows(rows: list) -> list[dict]:
    return [{"at": r["created_at"], "actor": str(r["actor"]), "revision": r["revision"],
             "action": {"stage": "Статус", "orders": "Заказы", "note": "Обращение"}.get(r["action"], "—"),
             "old": _crm_value(r["action"], r["old_value"]), "new": _crm_value(r["action"], r["new_value"])}
            for r in rows]


def _client_profile(db: DB, cfg: Config, uid: int, page: int) -> dict:
    """Current portfolio and structured CRM history, not account secrets or financial ledgers."""
    user = db.one("SELECT id,username,banned,created_at FROM users WHERE id=?", uid)
    if user is None:
        raise miniapp_views.AccessDenied
    profile = crm.profile(db, uid)
    summary = crm.client_summary(db, uid)
    history = crm.history(db, uid, page)
    latest = db.one("SELECT created_at FROM crm_history WHERE user_id=? ORDER BY id DESC LIMIT 1", uid)
    recent_bots = db.all("SELECT id,owner_id,username,template,status,vip,sale_price,hosting_balance "
                         "FROM bots WHERE owner_id=? AND deleted=0 ORDER BY id DESC LIMIT 5", uid)
    protected = reserved(cfg, uid)
    options = [{"action": "stage", "value": key, "label": label} for key, label in crm.STAGES.items()
               if key != profile.stage]
    if profile.orders_paused or not protected:
        options.append({"action": "orders", "value": "0" if profile.orders_paused else "1",
                        "label": "Снять персональную паузу" if profile.orders_paused else "Приостановить новые заказы"})
    options.extend({"action": "note", "value": key, "label": label} for key, label in crm.NOTES.items())
    return {"id": str(uid), "username": miniapp_views._username(user["username"]), "created_at": user["created_at"],
            "banned": bool(user["banned"]), "protected": protected, "revision": profile.revision,
            "stage": crm.STAGES[profile.stage], "paused": bool(profile.orders_paused),
            "global_orders": policy.allowed(db, "orders"),
            "templates": [{"title": title, "allowed": not user["banned"] and not profile.orders_paused
                           and policy.allowed(db, "orders", key)
                           and miniapp_settings.effective(db, cfg, "PRICE_" + key.upper()) is not None}
                          for key, title in policy.TEMPLATES.items()],
            "bots": {"total": summary["total"], "running": summary["running"], "errors": summary["errors"],
                     "vip": summary["vip"], "hosting": rub(summary["hosting"]),
                     "recent": [miniapp_views._bot(row, admin=True) for row in recent_bots]},
            "history": {"page": history.page, "pages": history.pages, "total": history.total,
                        "items": _history_rows(history.rows)},
            "last_change": latest["created_at"] if latest else None, "options": options}



class Manager:
    def __init__(self) -> None:
        self.pending: OrderedDict[int, Pending] = OrderedDict()

    def handle(self, db: DB, cfg: Config, uid: int, body: dict, session: str) -> dict:
        if not miniapp_views.authorize(db, cfg, uid):
            raise miniapp_views.AccessDenied
        op = body.get("op")
        fields = {"inspect": {"kind", "target"}, "crm_profile": {"target", "page"},
                  "preview": {"kind", "target", "revision", "action", "value"},
                  "confirm": {"nonce"}, "cancel": {"nonce"}}
        if not isinstance(op, str) or op not in fields or set(body) != {"op", *fields[op]}:
            raise miniapp_views.InvalidRequest
        clock = time.monotonic()
        for actor, item in list(self.pending.items()):
            if item.expires <= clock:
                del self.pending[actor]
        if op in ("confirm", "cancel"):
            item = self.pending.get(uid)
            nonce = body["nonce"]
            if (not item or not isinstance(nonce, str) or not nonce.isascii() or len(nonce) > 64
                    or not hmac.compare_digest(item.draft.nonce, nonce) or item.session != session):
                raise Conflict("Подтверждение устарело. Откройте настройку заново.")
            del self.pending[uid]
            if op == "cancel":
                return {"cancelled": True}
            # No await between fresh role check, nonce consumption and transactional CAS.
            if isinstance(item.draft, policy.Draft):
                policy.confirm(db, cfg, uid, nonce, item.draft)
            elif isinstance(item.draft, miniapp_settings.Draft):
                miniapp_settings.confirm(db, cfg, uid, item.draft)
            elif isinstance(item.draft, miniapp_security.StaffDraft):
                miniapp_security.confirm_staff(db, cfg, uid, item.draft)
            elif isinstance(item.draft, miniapp_security.AlertDraft):
                miniapp_security.confirm_alerts(db, cfg, uid, item.draft)
            else:
                crm.confirm(db, cfg, uid, nonce, item.draft)
            return {"saved": True}
        if op == "crm_profile":
            _, target = _target({"kind": "crm", "target": body["target"]})
            with db.tx():
                return _client_profile(db, cfg, int(target), miniapp_views._page(body))
        kind, target = _target(body)
        with db.tx():
            if kind == "staff":
                current = miniapp_security.inspect_staff(db, cfg, target)
            elif kind == "alerts":
                current = miniapp_security.inspect_alerts(db)
            elif kind == "tariff":
                current = miniapp_settings.inspect(db, cfg, target)
            else:
                current = _inspect(db, kind, target)
            if op == "inspect":
                return current
            revision, action, value = body["revision"], body["action"], body["value"]
            if type(revision) is not int or not isinstance(action, str) or not isinstance(value, str):
                raise miniapp_views.InvalidRequest
            if revision != current["revision"]:
                raise Conflict("Данные изменились. Откройте настройку заново.")
            if kind == "staff":
                draft = miniapp_security.preview_staff(db, cfg, uid, target, action, value, revision)
                old, new = draft.old, draft.new
                effect = "Меняются только делегированные права чтения в Telegram. Главные администраторы и согласующий защищены."
            elif kind == "alerts":
                draft = miniapp_security.preview_alerts(db, cfg, uid, action, value, revision)
                old, new = current["current"], "Включены" if draft.enabled else "Выключены"
                effect = "Меняется существующая доставка локальных сигналов главным администраторам в Telegram."
            elif kind == "tariff":
                draft = miniapp_settings.preview(db, cfg, uid, target, action, value, revision)
                old = miniapp_settings.display(target, draft.old_effective)
                new = miniapp_settings.display(target, draft.new_effective)
                effect = ("Меняется действующий тариф в общей базе. Новые расчёты используют это значение; "
                          "включая будущие списания хостинга и начисления. Проверьте условия перед подтверждением.")
                if draft.new_effective is None:
                    effect = "Цена будет снята. Новые заказы этого шаблона станут недоступны. Созданные боты продолжат работать."
            elif kind == "policy":
                if value != "":
                    raise miniapp_views.InvalidRequest
                draft = policy.preview(db, cfg, uid, target, action)
                old, new = VALUES[draft.old_value], VALUES[draft.value]
                effect = "Меняется допуск новых заявок; действующие боты и ранее выставленные счета не затрагиваются."
            else:
                draft = crm.preview(db, cfg, uid, int(target), action, value)
                old, new = _crm_value(action, draft.old), _crm_value(action, draft.value)
                effect = "Меняется CRM или допуск новых заказов; балансы, действующие боты и выставленные счета не затрагиваются."
        self.pending[uid] = Pending(kind, target, draft, session, clock + TTL)
        self.pending.move_to_end(uid)
        if len(self.pending) > MAX_PENDING:
            self.pending.popitem(last=False)
        return {"nonce": draft.nonce, "title": current["title"], "old": old, "new": new, "effect": effect,
                "ttl": TTL}
