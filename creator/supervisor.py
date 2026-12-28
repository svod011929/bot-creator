"""Супервизор дочерних ботов: каждый бот — отдельный процесс `python -m child --dir data/bots/<id>`.

* запускает/останавливает процессы;
* перезапускает упавшие с нарастающей паузой;
* при неверном токене (код выхода 3) или частых падениях помечает бота как «ошибка» и уведомляет владельца;
* при старте конструктора поднимает всех ботов с desired=1 (переживает перезагрузку сервера).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable
from weakref import WeakValueDictionary

from child.files import read_config, write_config
from child.retention import next_epoch
from creator.config import PROJECT_ROOT, Config
from creator.db import DB, RuntimeBusy

log = logging.getLogger("supervisor")

EXIT_BAD_TOKEN = 3
MAX_CRASHES = 5          # столько падений подряд…
CRASH_WINDOW = 300       # …за столько секунд — и бот помечается как ошибка
LOG_MAX_BYTES = 5 * 1024 * 1024
WORKER_REPLY_LIMIT = 4 * 1024 * 1024
CHILD_ENV_KEYS = frozenset({
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "TMP", "TEMP", "VIRTUAL_ENV",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "PYTHONIOENCODING", "PYTHONUTF8",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
    "http_proxy", "https_proxy", "no_proxy", "all_proxy",
})

Notifier = Callable[[int, str], Awaitable[None]]


@dataclass
class Child:
    bot_id: int
    proc: asyncio.subprocess.Process
    started: float = field(default_factory=time.monotonic)
    task: asyncio.Task | None = None


class Supervisor:
    def __init__(self, db: DB, cfg: Config, notifier: Notifier | None = None,
                 cmd: list[str] | None = None, creator_username: str = ""):
        self.db = db
        self.cfg = cfg
        self.notifier = notifier
        self.cmd = cmd or [sys.executable, "-m", "child"]
        self.creator_username = creator_username
        self.children: dict[int, Child] = {}
        self.crashes: dict[int, list[float]] = {}
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._stopping = False
        self.shared = (getattr(cfg, "child_runtime", "process") or "process") == "shared"
        self._worker: asyncio.subprocess.Process | None = None
        self._worker_task: asyncio.Task | None = None
        self._shared_running: set[int] = set()
        self._shared_status_at: float | None = None
        self._worker_sock = self.cfg.data_dir / "worker.sock"
        self._sync_task: asyncio.Task | None = None
        self._worker_lock = asyncio.Lock()
        self._shared_recovery: dict[int, asyncio.Task] = {}
        self._worker_rpc_lock = asyncio.Lock()

    def _bot_lock(self, bot_id: int) -> asyncio.Lock:
        return self._locks.setdefault(bot_id, asyncio.Lock())

    def bot_dir(self, bot_id: int) -> Path:
        return self.cfg.bots_dir / str(bot_id)

    def write_files(self, bot_id: int) -> Path:
        b = self.db.bot(bot_id)
        if b is None:
            raise LookupError(bot_id)
        d = self.bot_dir(bot_id)
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        from creator.owner_payouts import child_flags
        from creator.sponsor_tasks import sock_path as sponsor_sock
        from creator.sponsor_tasks import task_center_allowed
        payload = {
            "bot_id": b["id"],
            "tgrass_base_url": self.cfg.tgrass_base_url,
            "piarflow_base_url": self.cfg.piarflow_base_url,
            "token": b["token"],
            "template": b["template"],
            "owner_id": b["owner_id"],
            "username": b["username"],
            "vip": bool(b["vip"]),
            "creator_username": self.creator_username,
        }
        if b["template"] == "starbot":
            payload["refstars2_default"] = self.db.kv_get(f"refstars:default:{bot_id}") == "2"
        # Provider keys stay in the constructor; the child gets only the proxy socket, a per-bot token
        # and the list of providers that are actually enabled for this bot.
        providers = [name for name, key in (("tgrass", self.db.tgrass_key_for(bot_id)),
                                            ("piarflow", self.db.pf_key_for(bot_id))) if key]
        if providers:
            payload["sponsor_proxy"] = str(sponsor_sock(self.cfg))
            payload["sponsor_proxy_token"] = self.db.sponsor_proxy_token(bot_id)
            payload["sponsor_providers"] = providers
            if "tgrass" in providers and task_center_allowed(self.db, bot_id):
                payload["tgrass_tasks_available"] = True
        if not payload.get("tgrass_tasks_available"):
            tg = self.db.tgrass(bot_id)
            if not tg or tg["status"] != "approved":
                reason = "approval"
            elif tg["mode"] != "factory":
                reason = "factory"
            elif not tg["api_key"] or "tgrass" not in providers:
                reason = "key"
            else:
                reason = "shared"
            payload["task_center_reason"] = reason
        network=self.db.one("SELECT secret FROM net_sites WHERE bot=? AND owner=?",bot_id,b["owner_id"])
        if network:
            payload["paid_op"]=bool(self.db.scalar("SELECT 1 FROM op_sites WHERE bot=?",bot_id))
            payload.update(network_socket=str(sponsor_sock(self.cfg)),network_key=network["secret"])
        payload.update(child_flags(self.cfg, self.db, bot_id))
        from creator.digishop_invoices import child_flags as shop_flags
        # Boolean only: the owner's LavePay key stays encrypted in the constructor.
        payload.update(shop_flags(self.db, bot_id))
        try:
            previous = read_config(d)
        except OSError:
            previous = {}
        payload["retention_owner_epoch"] = next_epoch(previous, payload)
        write_config(d, payload)
        return d

    def is_running(self, bot_id: int) -> bool:
        if self.shared:
            alive = self._worker is not None and self._worker.returncode is None
            return alive and bot_id in self._shared_running
        c = self.children.get(bot_id)
        return c is not None and c.proc.returncode is None

    def live_bot_ids(self) -> set[int]:
        """Local supervisor observation; in shared mode this is a cached task inventory."""
        candidates = set(self.children) | self._shared_running
        return {bot_id for bot_id in candidates if self.is_running(bot_id)}

    def shared_status_age(self) -> int | None:
        """Age of the last successful worker status reply, not of individual start commands."""
        if not self.shared or self._worker is None or self._worker.returncode is not None:
            return None
        if self._shared_status_at is None:
            return None
        return max(0, int(time.monotonic() - self._shared_status_at))

    async def _notify(self, bot_id: int, text: str) -> None:
        b = self.db.one("SELECT owner_id FROM bots WHERE id=?", bot_id)
        if b and self.notifier:
            try:
                await self.notifier(b["owner_id"], text)
            except Exception:  # noqa: BLE001
                log.exception("notify failed")

    async def _spawn(self, bot_id: int) -> None:
        d = self.write_files(bot_id)
        logfile = d / "bot.log"
        if logfile.exists() and logfile.stat().st_size > LOG_MAX_BYTES:
            shutil.move(logfile, d / "bot.log.1")
        env = {k: v for k, v in os.environ.items() if k in CHILD_ENV_KEYS}
        env["PYTHONUNBUFFERED"] = "1"
        with open(logfile, "ab") as out:
            proc = await asyncio.create_subprocess_exec(
                *self.cmd, "--dir", str(d), cwd=str(PROJECT_ROOT), env=env,
                stdout=out, stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL,
            )
        child = Child(bot_id, proc)
        self.children[bot_id] = child
        child.task = asyncio.create_task(self._watch(child))
        self.db.update_bot(bot_id, status="running", last_error=None)
        log.info("bot %s started pid=%s", bot_id, proc.pid)

    async def start(self, bot_id: int, *, require_desired: bool = False) -> None:
        if self.shared:
            await self._shared_start(bot_id, require_desired=require_desired)
            return
        async with self._bot_lock(bot_id):
            await self._start(bot_id, require_desired=require_desired)

    async def _start(self, bot_id: int, *, require_desired: bool = False) -> None:
        b = self.db.bot(bot_id)
        if self._stopping or not b or (require_desired and not b["desired"]):
            return
        self.db.update_bot(bot_id, desired=1)
        if self.is_running(bot_id):
            return
        self.crashes.pop(bot_id, None)
        await self._spawn(bot_id)

    async def _terminate(self, bot_id: int) -> None:
        child = self.children.pop(bot_id, None)
        if not child or child.proc.returncode is not None:
            return
        try:
            child.proc.terminate()
            await asyncio.wait_for(child.proc.wait(), timeout=10)
        except asyncio.TimeoutError:
            child.proc.kill()
            await child.proc.wait()
        except ProcessLookupError:
            pass

    async def stop(self, bot_id: int, status: str = "stopped") -> None:
        if self.shared:
            await self._shared_stop(bot_id, status=status)
            return
        async with self._bot_lock(bot_id):
            await self._stop_locked(bot_id, status)

    async def _stop_locked(self, bot_id: int, status: str = "stopped") -> None:
        self.db.update_bot(bot_id, desired=0, status=status)
        await self._terminate(bot_id)

    async def restart(self, bot_id: int, *, require_desired: bool = False) -> None:
        if self.shared:
            await self._shared_restart(bot_id, require_desired=require_desired)
            return
        async with self._bot_lock(bot_id):
            await self._restart_locked(bot_id, require_desired=require_desired)

    async def _restart_locked(self, bot_id: int, *, require_desired: bool = False) -> None:
        b = self.db.bot(bot_id)
        if self._stopping or not b or (require_desired and not b["desired"]):
            return
        await self._terminate(bot_id)
        await self._start(bot_id, require_desired=require_desired)

    async def web_action(self, bot_id: int, action: str, guard: Callable[[], AbstractContextManager]) -> bool:
        """Use the same runtime lock as billing, Telegram and recovery. No queued stale authorization."""
        if action not in {"start", "stop", "restart"}:
            raise ValueError("Invalid runtime action")
        lock = self._bot_lock(bot_id)
        if self._stopping or lock.locked():
            raise RuntimeBusy
        async with lock:
            with guard():
                if self.shared:
                    try:
                        if action == "start":
                            return await self._shared_start_locked(bot_id, strict_ack=True)
                        if action == "stop":
                            return await self._shared_stop_locked(bot_id, strict_ack=True)
                        return await self._shared_restart_locked(bot_id, require_desired=True, strict_ack=True)
                    except BaseException:
                        # The worker may still be executing after a broken connection or timeout.
                        self.db.mark_runtime_uncertain(bot_id)
                        raise
                if action == "start":
                    await self._start(bot_id)
                elif action == "stop":
                    await self._stop_locked(bot_id)
                else:
                    await self._restart_locked(bot_id, require_desired=True)
                return self.is_running(bot_id) == (action != "stop")

    async def restart_all(self) -> int:
        """Restart every bot that should be running (desired=1, not deleted)."""
        n = 0
        for b in self.db.bots_to_run():
            try:
                await self.restart(b["id"], require_desired=True)
                n += int(self.is_running(b["id"]))
            except Exception:  # noqa: BLE001
                log.exception("cannot restart bot %s", b["id"])
        return n

    async def start_all(self) -> int:
        if self.shared:
            n = 0
            for b in self.db.bots_to_run():
                try:
                    await self.start(b["id"], require_desired=True)
                    n += int(self.is_running(b["id"]))
                except Exception:  # noqa: BLE001
                    log.exception("cannot start bot %s", b["id"])
            return n
        n = 0
        for b in self.db.bots_to_run():
            try:
                await self.start(b["id"], require_desired=True)
                n += int(self.is_running(b["id"]))
            except Exception:  # noqa: BLE001
                log.exception("cannot start bot %s", b["id"])
        return n

    async def shutdown(self) -> None:
        """Остановка конструктора: гасим процессы, но desired не трогаем — после рестарта поднимутся."""
        self._stopping = True
        if self.shared:
            await self._shared_shutdown()
            return
        async def terminate_locked(bot_id):
            async with self._bot_lock(bot_id):
                await self._terminate(bot_id)
        await asyncio.gather(*(terminate_locked(i) for i in set(self.children) | set(self._locks)), return_exceptions=True)

    async def _watch(self, child: Child) -> None:
        code = await child.proc.wait()
        bot_id = child.bot_id
        notice = None
        delay = None
        async with self._bot_lock(bot_id):
            if self._stopping or self.children.get(bot_id) is not child:
                return
            self.children.pop(bot_id, None)
            b = self.db.bot(bot_id)
            if not b or not b["desired"]:
                return
            if code == EXIT_BAD_TOKEN:
                self.db.update_bot(bot_id, desired=0, status="error", last_error="Неверный токен")
                notice = (f"⚠️ Бот ID {bot_id} остановлен: токен недействителен. "
                          "Возможно, его перевыпустили в @BotFather.")
            else:
                now = time.monotonic()
                hist = [t for t in self.crashes.get(bot_id, []) if now - t < CRASH_WINDOW] + [now]
                self.crashes[bot_id] = hist
                if len(hist) >= MAX_CRASHES:
                    self.db.update_bot(bot_id, desired=0, status="error", last_error=f"Частые падения (код {code})")
                    notice = (f"⚠️ Бот ID {bot_id} несколько раз упал и остановлен. "
                              "Нажмите «Запустить» в карточке бота или напишите администратору.")
                else:
                    delay = min(60, 2 ** len(hist))
                    log.warning("bot %s exited with %s, restart in %ss", bot_id, code, delay)
                    self.db.update_bot(bot_id, status="restarting", last_error=f"Перезапуск после падения (код {code})")
        if notice:
            await self._notify(bot_id, notice)
        if delay is not None:
            await asyncio.sleep(delay)
            async with self._bot_lock(bot_id):
                b = self.db.bot(bot_id)
                if b and b["desired"] and not self._stopping and not self.is_running(bot_id):
                    await self._spawn(bot_id)

    def child_env(self) -> dict[str, str]:
        """Whitelist only. Creator secrets never go to a child or the worker."""
        env = {k: v for k, v in os.environ.items() if k in CHILD_ENV_KEYS}
        env["PYTHONUNBUFFERED"] = "1"
        return env

    async def _wait_worker_socket(self, timeout: float = 60) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._worker is not None and self._worker.returncode is not None:
                raise RuntimeError("worker exited before socket")
            if self._worker_sock.exists():
                return
            await asyncio.sleep(0.05)
        raise RuntimeError("worker socket did not appear")

    async def _ensure_worker(self) -> None:
        async with self._worker_lock:
            if self._stopping:
                raise RuntimeError("supervisor stopping")
            if self._worker is not None and self._worker.returncode is None and self._worker_sock.exists():
                return
            if self._worker is not None and self._worker.returncode is None:
                await self._wait_worker_socket()
                return
            self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
            if self._worker_sock.exists():
                self._worker_sock.unlink()
            self._shared_status_at = None
            self._shared_running.clear()
            logf = self.cfg.data_dir / "worker.log"
            env = self.child_env()
            with open(logf, "ab") as out:
                self._worker = await asyncio.create_subprocess_exec(
                    sys.executable, "-m", "child.worker", "--socket", str(self._worker_sock),
                    cwd=str(PROJECT_ROOT), env=env,
                    stdout=out, stderr=asyncio.subprocess.STDOUT, stdin=asyncio.subprocess.DEVNULL,
                )
            self._worker_task = asyncio.create_task(self._watch_worker(self._worker))
            await self._wait_worker_socket()
            if self._sync_task is None or self._sync_task.done():
                self._sync_task = asyncio.create_task(self._sync_shared_loop())

    async def _worker_cmd(self, payload: dict) -> dict:
        # The worker status call drains its exit queue. Keep it ordered with commands.
        async with self._worker_rpc_lock:
            return await self._worker_cmd_locked(payload)

    async def _worker_cmd_locked(self, payload: dict) -> dict:
        if payload.get("cmd") in {"status", "stop", "shutdown"}:
            if self._worker is None or self._worker.returncode is not None:
                raise RuntimeError("worker is not running")
        else:
            await self._ensure_worker()
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(self._worker_sock), limit=WORKER_REPLY_LIMIT), timeout=10)
        try:
            writer.write((json.dumps(payload) + "\n").encode())
            await asyncio.wait_for(writer.drain(), timeout=10)
            line = await asyncio.wait_for(reader.readline(), timeout=30)
            reply = json.loads(line.decode() or "{}")
            if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
                raise RuntimeError("Invalid worker acknowledgement")
            return reply
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass

    async def _shared_start(self, bot_id: int, *, require_desired: bool = False) -> None:
        async with self._bot_lock(bot_id):
            await self._shared_start_locked(bot_id, require_desired=require_desired)

    async def _shared_start_locked(self, bot_id: int, *, require_desired: bool = False, strict_ack: bool = False) -> bool:
        b = self.db.bot(bot_id)
        if self._stopping or not b or (require_desired and not b["desired"]):
            return False
        self.db.update_bot(bot_id, desired=1)
        if self.is_running(bot_id):
            return True
        if not require_desired:
            self.crashes.pop(bot_id, None)
        d = self.write_files(bot_id)
        reply = await self._worker_cmd({"cmd": "start", "id": bot_id, "dir": str(d)})
        if strict_ack and (not isinstance(reply, dict) or type(reply.get("ok")) is not bool):
            raise RuntimeError("Invalid worker acknowledgement")
        if reply.get("ok"):
            self._shared_running.add(bot_id)
            self.db.update_bot(bot_id, status="running", last_error=None)
            return True
        self.db.update_bot(bot_id, status="error", last_error=str(reply.get("error") or "worker")[:200])
        return False

    async def _shared_stop(self, bot_id: int, status: str = "stopped") -> None:
        async with self._bot_lock(bot_id):
            await self._shared_stop_locked(bot_id, status=status)

    async def _shared_stop_locked(self, bot_id: int, status: str = "stopped", *, strict_ack: bool = False) -> bool:
        self.db.update_bot(bot_id, desired=0, status=status)
        if self._worker is not None and self._worker.returncode is None:
            reply = await self._worker_cmd({"cmd": "stop", "id": bot_id})
            if strict_ack and (not isinstance(reply, dict) or type(reply.get("ok")) is not bool):
                raise RuntimeError("Invalid worker acknowledgement")
            if not reply.get("ok"):
                self.db.update_bot(bot_id, status="error", last_error="Worker did not confirm stop")
                return False
        self._shared_running.discard(bot_id)
        return True

    async def _shared_restart(self, bot_id: int, *, require_desired: bool = False) -> None:
        async with self._bot_lock(bot_id):
            await self._shared_restart_locked(bot_id, require_desired=require_desired)

    async def _shared_restart_locked(self, bot_id: int, *, require_desired: bool = False, strict_ack: bool = False) -> bool:
        b = self.db.bot(bot_id)
        if self._stopping or not b or (require_desired and not b["desired"]):
            return False
        self.db.update_bot(bot_id, desired=1)
        d = self.write_files(bot_id)
        reply = await self._worker_cmd({"cmd": "restart", "id": bot_id, "dir": str(d)})
        if strict_ack and (not isinstance(reply, dict) or type(reply.get("ok")) is not bool):
            raise RuntimeError("Invalid worker acknowledgement")
        if reply.get("ok"):
            self._shared_running.add(bot_id)
            self.db.update_bot(bot_id, status="running", last_error=None)
            return True
        return False

    async def _shared_reload(self, bot_id: int) -> None:
        """Перезагрузить настройки одного бота (перечитать config.json), остальных не трогать."""
        await self._shared_restart(bot_id, require_desired=True)

    async def _shared_shutdown(self) -> None:
        recovery = list(self._shared_recovery.values())
        for task in recovery:
            task.cancel()
        if recovery:
            await asyncio.gather(*recovery, return_exceptions=True)
        self._shared_recovery.clear()
        if self._sync_task is not None:
            self._sync_task.cancel()
            try:
                await self._sync_task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._sync_task = None

        async def wait_command(lock):
            async with lock:
                pass
        await asyncio.gather(*(wait_command(lock) for lock in list(self._locks.values())))
        if self._worker is not None and self._worker.returncode is None:
            try:
                await self._worker_cmd({"cmd": "shutdown"})
            except Exception:  # noqa: BLE001
                pass
            try:
                self._worker.terminate()
                await asyncio.wait_for(self._worker.wait(), timeout=10)
            except Exception:  # noqa: BLE001
                try:
                    self._worker.kill()
                    await self._worker.wait()
                except ProcessLookupError:
                    pass
        self._shared_running.clear()
        self._shared_status_at = None

    async def _watch_worker(self, worker: asyncio.subprocess.Process) -> None:
        code = await worker.wait()
        if self._stopping:
            return
        log.error("worker exited %s, restarting desired bots", code)
        if self._worker is worker:
            self._shared_running.clear()
            self._shared_status_at = None
        await asyncio.sleep(2)
        if self._stopping:
            return
        try:
            # Even if another command has already spawned a new worker, recover
            # the other desired bots. start_all rechecks desire under each lock.
            await self.start_all()
        except Exception:  # noqa: BLE001
            log.exception("worker restart failed")

    async def _sync_shared_loop(self) -> None:
        while not self._stopping:
            try:
                await self._sync_shared()
            except Exception:  # noqa: BLE001
                log.exception("shared status sync failed")
            await asyncio.sleep(1)

    async def _sync_shared(self) -> None:
        if self._stopping or self._worker is None or self._worker.returncode is not None:
            return
        worker = self._worker
        reply = await self._worker_cmd({"cmd": "status"})
        if not reply.get("ok") or self._worker is not worker or self._stopping:
            return
        running = {i for i in reply.get("running") or [] if type(i) is int and i > 0}
        self._shared_running = running
        self._shared_status_at = time.monotonic()
        for item in reply.get("exits") or []:
            if not isinstance(item, dict):
                continue
            bot_id, code = item.get("id"), item.get("code")
            if type(bot_id) is not int or bot_id <= 0 or type(code) is not int or bot_id in running:
                continue
            pending = self._shared_recovery.get(bot_id)
            if pending is None or pending.done():
                self._shared_recovery[bot_id] = asyncio.create_task(self._recover_shared_exit(bot_id, code))

    async def _recover_shared_exit(self, bot_id: int, code: int) -> None:
        try:
            await self._handle_shared_exit(bot_id, code)
        except Exception:  # noqa: BLE001
            log.exception("shared recovery failed for bot %s", bot_id)
        finally:
            if self._shared_recovery.get(bot_id) is asyncio.current_task():
                self._shared_recovery.pop(bot_id, None)

    async def _handle_shared_exit(self, bot_id: int, code: int) -> None:
        """Same policy as a child process exit: bad token, crash window, notify, restart."""
        notice = None
        delay = None
        async with self._bot_lock(bot_id):
            if self._stopping or self.is_running(bot_id):
                return
            self._shared_running.discard(bot_id)
            b = self.db.bot(bot_id)
            if not b or not b["desired"]:
                return  # preserve intentional stop/billing status
            if code == EXIT_BAD_TOKEN:
                self.db.update_bot(bot_id, desired=0, status="error", last_error="Неверный токен")
                notice = f"⚠️ Бот ID {bot_id} остановлен: токен недействителен. Проверьте @BotFather."
            else:
                now = time.monotonic()
                hist = [t for t in self.crashes.get(bot_id, []) if now - t < CRASH_WINDOW] + [now]
                self.crashes[bot_id] = hist
                if len(hist) >= MAX_CRASHES:
                    self.db.update_bot(bot_id, desired=0, status="error", last_error=f"Частые падения (код {code})")
                    notice = f"⚠️ Бот ID {bot_id} несколько раз упал и остановлен. Проверьте карточку бота."
                else:
                    delay = min(60, 2 ** len(hist))
                    self.db.update_bot(bot_id, status="restarting", last_error=f"Перезапуск после падения (код {code})")
        if notice:
            await self._notify(bot_id, notice)
        if delay is not None:
            await asyncio.sleep(delay)
            if not self._stopping:
                await self._shared_start(bot_id, require_desired=True)

    def remove_files(self, bot_id: int) -> None:
        d = self.bot_dir(bot_id)
        if d.exists():
            trash = self.cfg.data_dir / "deleted"
            trash.mkdir(parents=True, exist_ok=True)
            target = trash / f"{bot_id}-{int(time.time())}"
            shutil.move(str(d), target)
            cfg = target / "config.json"
            if cfg.exists():
                cfg.unlink()  # токен не храним
