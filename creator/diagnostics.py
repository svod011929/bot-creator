"""Read-only local diagnostics and opt-in, rate-limited admin incident notifications."""
from __future__ import annotations

import asyncio
import logging
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from creator.boostly_rewards import poll_health
from creator.integration_keys import KeyErrorSafe, resolve
from creator.ops_monitor import JOBS, JobView, OpsMonitor, ProviderView

log = logging.getLogger("creator.diagnostics")
ALERT_KEY = "ops_alerts_enabled"
ALERT_PERIOD = 60
ALERT_REPEAT = 6 * 3600
ALERT_RETRY = 300
QUEUE_LIMIT = 300
SOCKETS = {"sponsor": "sponsor_tasks.sock", "mgram": "mgram_tasks.sock", "boostly": "boostly_tasks.sock"}
KEY_GROUPS = {
    "tgrass": ("tgrass_hub", "tgrass_factory"),
    "piarflow": ("piarflow_hub", "piarflow"),
    "mgram": ("mgram_hub", "mgram_partner"),
    "boostly": ("boostly_hub",),
}
PROVIDER_LABELS = {"tgrass": "TGrass", "piarflow": "PiarFlow", "mgram": "MGRAM", "boostly": "Boostly"}
KEY_LABELS = {
    "tgrass_hub": "хаб", "tgrass_factory": "фабрика", "piarflow_hub": "хаб", "piarflow": "аккаунт",
    "mgram_hub": "хаб заданий", "mgram_partner": "Partner API", "boostly_hub": "хаб",
    "lavepay": "API", "lavepay_wh": "секрет вебхука",
}


@dataclass(frozen=True)
class Fleet:
    users: int
    banned: int
    total: int
    errors: int
    stopped: int
    restarting: int
    recorded_running: int
    deleted: int
    desired: int
    live: int
    missing: tuple[int, ...]
    unexpected: tuple[int, ...]
    recorded_missing: tuple[int, ...]
    shops: int


def fleet(db, sup) -> Fleet:
    """Never select bot tokens, last_error, owner IDs or child DBs. Shared mode counts tasks, not processes."""
    # Supervisor APIs are in-process, with no RPC and no spawning.
    live = sup.live_bot_ids()
    rows = db.all("SELECT id,desired,status FROM bots WHERE deleted=0 ORDER BY id")
    existing = {r["id"] for r in rows}
    wanted = {r["id"] for r in rows if r["desired"]}
    running = {r["id"] for r in rows if r["status"] == "running"}
    user_totals = db.one("SELECT COUNT(*) AS n,COALESCE(SUM(banned=1),0) AS banned FROM users")
    return Fleet(
        users=user_totals["n"], banned=user_totals["banned"], total=len(rows),
        errors=sum(r["status"] == "error" for r in rows), stopped=sum(r["status"] == "stopped" for r in rows),
        restarting=sum(r["status"] == "restarting" for r in rows), recorded_running=len(running),
        deleted=db.scalar("SELECT COUNT(*) FROM bots WHERE deleted=1"), desired=len(wanted), live=len(live & existing),
        missing=tuple(sorted(wanted - live)), unexpected=tuple(sorted(live - wanted)),
        recorded_missing=tuple(sorted(running - live)), shops=db.scalar("SELECT COUNT(*) FROM owner_lavepay_shops"),
    )


@dataclass(frozen=True)
class Queue:
    pending: int
    start: int
    sync: int
    oldest_age: int | None


def runtime_queue(db, stamp: int | None = None) -> Queue:
    row = db.one("""SELECT COUNT(*) AS n, COALESCE(SUM(action='start'),0) AS starts,
                   COALESCE(SUM(action='sync'),0) AS syncs, MIN(created_at) AS oldest
                   FROM bot_runtime_jobs WHERE completed_at IS NULL""")
    now = int(time.time()) if stamp is None else stamp
    age = None if row["oldest"] is None else max(0, now - row["oldest"])
    return Queue(row["n"], row["starts"], row["syncs"], age)


@dataclass(frozen=True)
class Page:
    page: int
    pages: int
    total: int
    ids: tuple[int, ...]


def id_page(ids: tuple[int, ...], page: int, size: int = 8) -> Page:
    pages = max(1, (len(ids) + size - 1) // size)
    page = max(0, min(page, pages - 1))
    return Page(page, pages, len(ids), ids[page * size:(page + 1) * size])


def socket_state(path: Path, registered: bool) -> str:
    """No symlink following or network calls; a socket file alone is not proof of a listener."""
    try:
        info = path.lstat()
        mode = info.st_mode
    except FileNotFoundError:
        return "missing" if registered else "unknown"
    except OSError:
        return "unreadable"
    if not stat.S_ISSOCK(mode) or stat.S_IMODE(mode) != 0o600 or info.st_uid != os.geteuid():
        return "unsafe"
    return "started" if registered else "unverified"


def sockets(cfg, monitor: OpsMonitor) -> dict[str, str]:
    return {key: socket_state(Path(cfg.data_dir) / filename, key in monitor.listeners) for key, filename in SOCKETS.items()}


def key_state(cfg, key: str) -> str:
    """Return status only. In particular do not expose even a masked suffix."""
    try:
        value = resolve(cfg, key)
        return "error" if value.origin == "error" else "set" if value.present else "unset"
    except (KeyErrorSafe, OSError, ValueError, KeyError):
        return "error"


@dataclass(frozen=True)
class Provider:
    key: str
    keys: tuple[tuple[str, str], ...]
    approved: int | None
    observation: ProviderView | None


def providers(db, cfg, monitor: OpsMonitor) -> tuple[Provider, ...]:
    counts = {
        "tgrass": db.scalar("SELECT COUNT(*) FROM tgrass_bots WHERE status='approved'"),
        "piarflow": db.scalar("SELECT COUNT(*) FROM pf_bots WHERE status='approved'"),
        "boostly": db.scalar("SELECT COUNT(*) FROM boostly_bots WHERE status='approved'"),
    }
    return tuple(Provider(name, tuple((KEY_LABELS[key], key_state(cfg, key)) for key in keys),
                          counts.get(name), monitor.provider(name)) for name, keys in KEY_GROUPS.items())


def alert_enabled(db) -> bool:
    return db.kv_get(ALERT_KEY) == "1"


def set_alerts(db, cfg, actor: int, enabled: bool) -> bool:
    """Idempotent explicit state, audited atomically. No role escalation or client notifications."""
    if type(actor) is not int or actor <= 0 or actor not in cfg.admin_ids or type(enabled) is not bool:
        raise PermissionError("Нет доступа")
    with db.tx():
        if alert_enabled(db) == enabled:
            return False
        db.kv_set(ALERT_KEY, "1" if enabled else "0")
        db.log_admin(actor, "ops_alerts", "diagnostics", "enabled" if enabled else "disabled")
    return True


def issues(jobs: tuple[JobView, ...], socket_states: dict[str, str], queue: Queue) -> dict[str, str]:
    """Fixed code universe; only locally observable issues, never raw provider/exception strings."""
    result = {}
    job_reasons = {"stale": "задержка цикла", "stopped": "задача завершилась", "error": "ошибки цикла"}
    for job in jobs:
        reason = job_reasons.get(job.state)
        if job.state == "busy" and job.failures:
            reason = "предыдущий цикл с ошибками"
        if reason:
            result[f"job:{job.key}"] = f"{JOBS[job.key][0]} — {reason}"
    socket_reasons = {"missing": "файл отсутствует", "unsafe": "неверный тип, владелец или права",
                      "unreadable": "не удалось проверить"}
    for key in SOCKETS:
        reason = socket_reasons.get(socket_states[key])
        if reason:
            result[f"socket:{key}"] = f"Локальный прокси {key} — {reason}"
    if queue.oldest_age is not None and queue.oldest_age >= QUEUE_LIMIT:
        result["queue"] = "Очередь запуска/настроек: есть записи старше 5 минут"
    return result


def current_issues(ctx) -> dict[str, str]:
    return issues(ctx.ops.snapshot(), sockets(ctx.cfg, ctx.ops), runtime_queue(ctx.db))


class AlertTracker:
    """Require two consecutive samples per incident, bounded reminders per current admin.

    State resets on restart/disable. No persistent recipient list or incident details.
    """
    def __init__(self):
        self.previous: set[str] = set()
        self.sent: dict[tuple[int, str], float] = {}
        self.attempted: dict[int, float] = {}

    def candidates(self, current: dict[str, str], admins: set[int], stamp: float) -> dict[int, tuple[str, ...]]:
        stable = self.previous & set(current)
        self.previous = set(current)
        self.sent = {(uid, code): ts for (uid, code), ts in self.sent.items() if uid in admins and code in current}
        self.attempted = {uid: ts for uid, ts in self.attempted.items() if uid in admins}
        due = {}
        for uid in sorted(admins):
            if uid in self.attempted and stamp - self.attempted[uid] < ALERT_RETRY:
                continue
            codes = tuple(sorted(code for code in stable
                                 if (uid, code) not in self.sent or stamp - self.sent[uid, code] >= ALERT_REPEAT))
            if codes:
                due[uid] = codes
        return due

    def attempted_send(self, uid: int, codes: tuple[str, ...], stamp: float, success: bool) -> None:
        self.attempted[uid] = stamp
        if success:
            self.sent.update({(uid, code): stamp for code in codes})


async def alert_once(ctx, notify, tracker: AlertTracker, stamp: float) -> AlertTracker:
    if not alert_enabled(ctx.db):
        return AlertTracker()
    current = current_issues(ctx)
    admins = {uid for uid in ctx.cfg.admin_ids if type(uid) is int and uid > 0}
    for uid, codes in tracker.candidates(current, admins, stamp).items():
        # Recheck after each awaited send. Only explicit full admins may receive this message.
        if uid not in ctx.cfg.admin_ids or not alert_enabled(ctx.db):
            continue
        message = "⚠️ <b>Диагностика креатора</b>\n" + "\n".join("• " + current[code] for code in codes)
        message += "\n\nПодробности: /admin → Диагностика. Это локальные признаки, не подтверждение аварии провайдера."
        ok = False
        try:
            await asyncio.wait_for(notify(uid, message), timeout=15)
            ok = True
        except Exception:  # noqa: BLE001
            # No exception body or recipient data in diagnostics logs.
            log.warning("Operational alert delivery failed")
        tracker.attempted_send(uid, codes, stamp, ok)
    return tracker


async def alert_loop(ctx, notify) -> None:
    tracker = AlertTracker()
    while True:
        try:
            tracker = await alert_once(ctx, notify, tracker, time.monotonic())
        except Exception:  # noqa: BLE001
            # A failed sample must not count as a consecutive observation.
            tracker.previous.clear()
            log.warning("Operational alert sample failed")
        await asyncio.sleep(ALERT_PERIOD)


def boostly_watermarks(db) -> tuple[int, int, int]:
    return poll_health(db)


def pending_page(db, page: int, size: int = 8):
    """Only safe columns; the queue's source key can contain payment references."""
    total = db.scalar("SELECT COUNT(*) FROM bot_runtime_jobs WHERE completed_at IS NULL")
    pages = max(1, (total + size - 1) // size)
    page = max(0, min(page, pages - 1))
    rows = db.all("SELECT id,bot_id,action,created_at FROM bot_runtime_jobs WHERE completed_at IS NULL "
                  "ORDER BY created_at,id LIMIT ? OFFSET ?", size, page * size)
    return rows, page, pages, total
