"""TGrass (tgrass.space) — доп. заработок (фабрика с авто-fallback на трансляцию).

* Владелец подаёт заявку; админ одобряет → сначала `POST /new_bot`, при любой ошибке — ключ хаб-бота.
  Если хаб тоже недоступен — заявка остаётся неподтверждённой.
* Хаб-ключ: `TGRASS_HUB_API_KEY` или `data/tgrass_hub.json`.
* Дочерний бот: `POST /offers` (см. child/tgrass.py). Награда — фикс TGRASS_REWARD.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import aiohttp

from child.tgrass_contract import date_bounds, observed_price, statistics_rows
from creator.db import now
from creator.sponsor_sources import SourceError, SourceStore, account, atomic_object, default_mode, relay_key, still_pending

if TYPE_CHECKING:  # pragma: no cover
    from creator.services import Ctx

log = logging.getLogger("tgrass")

SYNC_EVERY = 30
Notify = Callable[[int, str], Awaitable[None]]


class TGrassError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.message, self.status = message, status


class TGrassClient:
    def __init__(self, factory_token: str, base_url: str = "https://tgrass.space", timeout: float = 20):
        self.factory_token = factory_token
        self.base_url = base_url.rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    async def _sess(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def request(self, method: str, path: str, auth: str, body: dict | None = None,
                      params: dict | None = None) -> Any:
        s = await self._sess()
        headers = {"Auth": auth, "accept": "application/json"}
        try:
            async with s.request(method, self.base_url + path, json=body, params=params, headers=headers) as r:
                try:
                    data = await r.json(content_type=None)
                except Exception:  # noqa: BLE001
                    data = None
                if r.status >= 400:
                    detail = data.get("detail") if isinstance(data, dict) else None
                    raise TGrassError(str(detail or f"HTTP {r.status}"), r.status)
                return data
        except aiohttp.ClientError as e:
            raise TGrassError(f"сеть: {e}") from None
        except asyncio.TimeoutError:
            raise TGrassError("таймаут") from None

    async def new_bot(self, username: str, user_id: int, bot_name: str) -> str:
        data = await self.request("POST", "/new_bot", self.factory_token,
                                  {"username": username, "user_id": user_id, "bot_name": bot_name})
        token = data.get("auth_token") if isinstance(data, dict) else None
        if not token:
            raise TGrassError("Нет ключа бота в ответе TGrass")
        return str(token)

    async def balance(self, bot_key: str) -> float:
        data = await self.request("GET", "/balance", bot_key)
        amount = observed_price(data.get("balance")) if isinstance(data, dict) else None
        if amount is None:
            raise TGrassError("некорректный формат баланса")
        return float(amount)

    async def statistics(self, bot_key: str, date: str | None = None) -> dict:
        date = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        try:
            date_bounds(date, date)
            data = await self.request("GET", "/statistics", bot_key, params={"date": date})
            return statistics_rows(data, date, date)[0]
        except (ValueError, TypeError, OverflowError):
            raise TGrassError("некорректный формат статистики") from None

    async def statistics_range(self, bot_key: str, date_from: str, date_to: str) -> list[dict]:
        try:
            date_bounds(date_from, date_to)
            data = await self.request("GET", "/statistics", bot_key,
                                      params={"date_from": date_from, "date_to": date_to})
            return statistics_rows(data, date_from, date_to)
        except (ValueError, TypeError, OverflowError):
            raise TGrassError("некорректный формат или период статистики") from None


def child_users_for_card(bot_dir: Path, *, timeout: float = 5) -> int | None:
    """COUNT users для карточки владельца: 0 если бота ещё нет, None если bot.db битый/нечитаем."""
    path = bot_dir / "bot.db"
    if not path.exists():
        return 0
    try:
        conn = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=timeout)
        try:
            if timeout < 5:
                deadline = time.monotonic() + timeout
                conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        finally:
            conn.close()
    except sqlite3.Error:
        return None


def child_users_count(bot_dir: Path) -> int:
    """Число пользователей дочернего бота (чтение bot.db только на чтение).
    При ошибке чтения — 0 (для порогов min_users / гейтов, семантика не меняется)."""
    n = child_users_for_card(bot_dir)
    return 0 if n is None else n


def _child_ro(bot_dir: Path) -> sqlite3.Connection | None:
    """Read-only connection to a child bot.db; None if the file does not exist. Never creates or migrates."""
    path = bot_dir / "bot.db"
    if not path.exists():
        return None
    return sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=5)


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}


def child_last_activity(bot_dir: Path) -> int | None:
    """Latest known child activity (unix ts) without creating or migrating its DB.

    Looks at users.created_at, users.last_daily, engagement_activity.first_at, engagement_events.first_at.
    None if bot.db is missing/unreadable or has no activity data.
    """
    try:
        conn = _child_ro(bot_dir)
        if conn is None:
            return None
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            values = []
            if "users" in tables:
                cols = _table_columns(conn, "users")
                if "created_at" in cols:
                    values.append(conn.execute("SELECT MAX(created_at) FROM users").fetchone()[0])
                if "last_daily" in cols:
                    values.append(conn.execute("SELECT MAX(last_daily) FROM users").fetchone()[0])
            if "engagement_activity" in tables:
                values.append(conn.execute("SELECT MAX(first_at) FROM engagement_activity").fetchone()[0])
            if "engagement_events" in tables:
                values.append(conn.execute("SELECT MAX(first_at) FROM engagement_events").fetchone()[0])
            values = [int(v) for v in values if v is not None and int(v) > 0]
            return max(values) if values else None
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError, TypeError):
        return None


def child_has_pending_withdrawals(bot_dir: Path) -> bool | None:
    """True if a child has pending withdrawals; False if none (or no bot.db / table yet); None if unreadable."""
    try:
        conn = _child_ro(bot_dir)
        if conn is None:
            return False
        try:
            if "status" not in _table_columns(conn, "withdrawals"):
                return False
            return bool(conn.execute("SELECT 1 FROM withdrawals WHERE status='pending' LIMIT 1").fetchone())
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None


def child_has_unfinished_payouts(bot_dir: Path) -> bool | None:
    """True if payout_jobs has queued/submitted/failed jobs; False if none or no table; None if unreadable."""
    try:
        conn = _child_ro(bot_dir)
        if conn is None:
            return False
        try:
            if "status" not in _table_columns(conn, "payout_jobs"):
                return False
            return bool(conn.execute(
                "SELECT 1 FROM payout_jobs WHERE status IN ('queued','submitted','failed') LIMIT 1"
            ).fetchone())
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None


def child_has_reserves(bot_dir: Path) -> bool | None:
    """An empty wallet can still fund a gift, an ad, or an unfinished draw."""
    try:
        if bot_dir.is_symlink() or (bot_dir / "bot.db").is_symlink():
            return None
        conn = _child_ro(bot_dir)
        if conn is None:
            return False
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table, condition in (
                ("gift_checks", "cancelled IS NULL AND remaining>0"),
                ("ad_campaigns", "paid+returned!=qty OR held!=0"),
                ("ad_reports", "status='pending'"),
                ("rp_tickets", "qty>0 AND NOT EXISTS(SELECT 1 FROM rp_draw WHERE id=draw AND winner IS NOT NULL)"),
                ("rp_orders", "refunded=0 AND (expires>strftime('%s','now') OR "
                              "(checkout IS NOT NULL AND paid IS NULL AND created>strftime('%s','now')-86400))"),
            ):
                if table in tables and conn.execute(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1").fetchone():
                    return True
            return False
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None


def child_has_user_balances(bot_dir: Path) -> bool | None:
    """True if any child user has balance > 0; False if none (or no bot.db / users table yet); None if unreadable
    or the balance column is missing."""
    try:
        conn = _child_ro(bot_dir)
        if conn is None:
            return False
        try:
            cols = _table_columns(conn, "users")
            if not cols:
                return False
            if "balance" not in cols:
                return None
            return bool(conn.execute("SELECT 1 FROM users WHERE balance>0 LIMIT 1").fetchone())
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return None


def read_child_done(bot_dir: Path, after_id: int, limit: int = 500) -> list[tuple[int, int, int, int, int]]:
    """Новые засчитанные ОП из bot.db: (id, user_id, offer_id, fake, created_at)."""
    path = bot_dir / "bot.db"
    if not path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(tgrass_done)")}
            if "offer_link" in cols:
                rows = conn.execute(
                    "SELECT id, user_id, offer_id, fake, created_at, offer_link FROM tgrass_done "
                    "WHERE id>? ORDER BY id LIMIT ?", (after_id, limit))
                return [tuple(r) for r in rows]
            rows = conn.execute(
                "SELECT id, user_id, offer_id, fake, created_at FROM tgrass_done WHERE id>? ORDER BY id LIMIT ?",
                (after_id, limit))
            return [tuple(r) + (None,) for r in rows]
        finally:
            conn.close()
    except sqlite3.Error:  # таблицы ещё нет (бот не перезапускался с новой версией)
        return []



def _factory_token(cfg) -> str:
    from creator.integration_keys import value
    return value(cfg, "tgrass_factory")

class TGrassService:
    def __init__(self, ctx: "Ctx", client: TGrassClient, notify: Notify | None = None):
        self.ctx = ctx
        self.client = client
        self.notify = notify
        self._hub_key: str | None = None
        self._hub_lock = asyncio.Lock()
        self._approving = set()

    @property
    def db(self):
        return self.ctx.db

    def reward(self) -> int:
        """Награда владельцу за 1 ОП, копейки."""
        return self.ctx.price("TGRASS_REWARD")

    def min_users(self) -> int:
        return self.ctx.price("TGRASS_MIN_USERS")

    def users(self, bot_id: int) -> int:
        return child_users_count(self.ctx.sup.bot_dir(bot_id))

    def owner_login(self) -> str:
        return account(self.ctx)[1]

    def hub_path(self) -> Path:
        return self.ctx.cfg.data_dir / "tgrass_hub.json"

    def _read_hub_file(self) -> dict:
        path = self.hub_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_hub_file(self, api_key: str) -> None:
        path = self.hub_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_object(path, {"api_key": api_key})

    async def ensure_hub_key(self) -> str:
        """Resolve current precedence, without trusting a stale in-memory key."""
        async with self._hub_lock:
            store = SourceStore(self.ctx.cfg, "tgrass")
            try:
                source = store.resolve()
                if source.key:
                    return source.key
                if not _factory_token(self.ctx.cfg) or not account(self.ctx)[0]:
                    raise TGrassError("Нет ключа источника или данных для регистрации хаба")
                name = (self.ctx.bot_username or "creator_hub").lstrip("@")
                key = await self.client.new_bot(self.owner_login(), account(self.ctx)[0], name)
                # Settings may have changed while registration was awaiting a response.
                source = store.resolve()
                if source.key:
                    return source.key
                self._write_hub_file(key)
                return key
            except SourceError:
                raise TGrassError("Источник недоступен; проверьте настройки источника") from None

    async def approve(self, bot_id: int, admin_id: int, choice: str | None = None) -> None:
        if bot_id in self._approving:
            raise LookupError("Заявка уже обрабатывается")
        self._approving.add(bot_id)
        try:
            await self._approve(bot_id, admin_id, choice or default_mode(self.db, "tgrass"))
        finally:
            self._approving.discard(bot_id)

    async def _approve(self, bot_id: int, admin_id: int, choice: str) -> None:
        t = self.db.tgrass(bot_id)
        b = self.db.bot(bot_id)
        if not t or not b:
            raise LookupError("заявка не найдена")
        if t["status"] == "approved":
            return
        if t["status"] not in ("pending", "disabled") or choice not in ("auto", "factory", "relay"):
            raise LookupError("Нет активной заявки")
        prev_mode = (t["mode"] if "mode" in t.keys() else None) or "factory"
        key = t["api_key"]
        mode, fell_back, factory_err = "factory", False, None

        # Повторное включение: ключ уже есть — не зовём /new_bot.
        if t["status"] == "disabled" and key:
            mode = "relay" if prev_mode == "relay" else "factory"
            if mode == "relay":
                try:
                    key = await self.ensure_hub_key()
                except TGrassError:
                    self.db.tgrass_set(bot_id, error="Источник TGrass временно недоступен")
                    raise
            self.db.tgrass_set(bot_id, status="approved", mode=mode, api_key=key, error=None,
                               decided_at=now(), decided_by=admin_id)
            await self.ctx.apply_changes(bot_id)
            await self._notice_webhook_urls(bot_id)
            log.info("bot %s снова включён в TGrass mode=%s (админ %s)", bot_id, mode, admin_id)
            return

        if choice == "relay":
            # Never auto-register either bot when a manual relay was requested.
            key = relay_key(self.ctx, "tgrass")
            if not key:
                raise TGrassError("Нет ключа трансляции")
            mode = "relay"
        else:
            try:
                uid, login = account(self.ctx)
                if not _factory_token(self.ctx.cfg) or not uid:
                    raise TGrassError("Не настроена фабрика")
                key = await self.client.new_bot(login, uid, (b["username"] or f"bot{bot_id}").lstrip("@"))
            except (TGrassError, ValueError, TypeError) as exc:
                still_pending(self.ctx, "tgrass", t, b)
                if choice == "factory":
                    self.db.tgrass_set(bot_id, error="factory: регистрация не подтверждена")
                    raise TGrassError("Регистрация не подтверждена") from None
                factory_err = exc
                try:
                    mode, key, fell_back = "relay", await self.ensure_hub_key(), True
                except TGrassError:
                    still_pending(self.ctx, "tgrass", t, b)
                    self.db.tgrass_set(bot_id, error="factory: ошибка сети/API; hub: источник недоступен")
                    raise

        still_pending(self.ctx, "tgrass", t, b)
        fields = dict(status="approved", mode=mode, api_key=key, error=None,
                      decided_at=now(), decided_by=admin_id)
        if fell_back and factory_err is not None:
            fields["error"] = "factory→relay: ошибка регистрации"
        self.db.tgrass_set(bot_id, **fields)
        await self.ctx.apply_changes(bot_id)
        await self._notice_webhook_urls(bot_id)
        log.info("bot %s подключён к TGrass mode=%s%s (админ %s)",
                 bot_id, mode, " (fallback)" if fell_back else "", admin_id)

    async def _notice_webhook_urls(self, bot_id: int) -> None:
        from creator.unsubscribe_webhooks import hook_after_approve
        await hook_after_approve(self.ctx, bot_id, "tgrass")

    async def reject(self, bot_id: int, admin_id: int) -> bool:
        if bot_id in self._approving:
            return False
        t = self.db.tgrass(bot_id)
        if not t or t["status"] != "pending":
            return False
        self.db.tgrass_set(bot_id, status="rejected", decided_at=now(), decided_by=admin_id)
        return True

    async def disable(self, bot_id: int, admin_id: int) -> bool:
        t = self.db.tgrass(bot_id)
        if not t or t["status"] != "approved":
            return False
        self.sync_bot(bot_id)
        self.db.tgrass_set(bot_id, status="disabled", decided_at=now(), decided_by=admin_id)
        await self.ctx.apply_changes(bot_id)
        return True

    def sync_bot(self, bot_id: int) -> int:
        """Забирает новые ОП из bot.db дочернего бота и начисляет награды. Возвращает число начислений."""
        t = self.db.tgrass(bot_id)
        if not t:
            return 0
        rows = read_child_done(self.ctx.sup.bot_dir(bot_id), t["cursor"])
        if not rows:
            return 0
        reward = self.reward()
        credited = 0
        for _rid, uid, offer_id, fake, ts, *rest in rows:
            link = rest[0] if rest else None
            if not fake and self.db.tgrass_credit(bot_id, uid, offer_id, reward, ts, offer_link=link):
                credited += 1
        self.db.tgrass_set(bot_id, cursor=rows[-1][0])
        return credited

    def sync_all(self) -> int:
        n = 0
        for t in self.db.all("SELECT bot_id FROM tgrass_bots WHERE status IN ('approved','disabled')"):
            try:
                n += self.sync_bot(t["bot_id"])
            except Exception:  # noqa: BLE001
                self.ctx.ops.item_failed("tgrass")
                log.exception("tgrass sync failed for bot %s", t["bot_id"])
        return n

    async def sync_loop(self) -> None:
        while True:
            with self.ctx.ops.cycle("tgrass"):
                try:
                    n = self.sync_all()
                    if n:
                        log.info("TGrass: начислено ОП: %s", n)
                except Exception:  # noqa: BLE001
                    self.ctx.ops.item_failed("tgrass")
                    log.exception("tgrass sync loop")
            await asyncio.sleep(SYNC_EVERY)
