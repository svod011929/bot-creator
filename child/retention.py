"""Opt-in, non-commercial return reminders and aggregate audience segments.

An attempt is committed before sending. Ambiguous delivery is never retried in
that inactivity episode. No balances, rewards, advertisements or message texts.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from child.files import read_config

DAY = 86400
DAYS = (7, 14, 30)
TZ = ZoneInfo("Europe/Moscow")
BATCH = 5
INTERVAL = 300
LOG = logging.getLogger("child.retention")
SCHEMA = """
CREATE TABLE IF NOT EXISTS retention_policy (
    id INTEGER PRIMARY KEY CHECK(id=1),
    scope TEXT NOT NULL,
    revision TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    days INTEGER NOT NULL CHECK(days IN (7,14,30)),
    changed_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS retention_optins (
    user_id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL,
    consent_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    attempt_at INTEGER,
    outcome TEXT CHECK(outcome IN ('unknown','sent','unconfirmed'))
);
CREATE INDEX IF NOT EXISTS ix_retention_due ON retention_optins(scope,last_seen,user_id);
"""


class RetentionError(ValueError):
    """A safe, non-sensitive failure to operate the reminder feature."""


@dataclass(frozen=True)
class Policy:
    scope: str
    revision: str = "0"
    enabled: bool = False
    days: int = 7
    changed_at: int = 0


@dataclass(frozen=True)
class Attempt:
    uid: int
    scope: str
    at: int
    revision: str


def identity(path):
    """Fail closed if the live config cannot identify the current owner."""
    cfg = read_config(path)
    if not isinstance(cfg, dict) or type(cfg.get("owner_id")) is not int or cfg["owner_id"] <= 0:
        raise RetentionError("Owner unavailable")
    owner = cfg["owner_id"]
    epoch = cfg.get("retention_owner_epoch", "legacy")
    if not isinstance(epoch, str) or not epoch or len(epoch) > 64:
        raise RetentionError("Owner unavailable")
    return owner, hashlib.sha256(f"{owner}:{epoch}".encode()).hexdigest()[:32]


def next_epoch(previous, current):
    """Non-secret scope generation; preserve it on ordinary config refresh."""
    if isinstance(previous, dict) and all(previous.get(k) == current.get(k) for k in ("owner_id", "token")):
        old = previous.get("retention_owner_epoch", "legacy")
        if isinstance(old, str) and 0 < len(old) <= 64:
            return old
    return secrets.token_hex(16)


def daytime(at):
    return 10 <= datetime.fromtimestamp(at, TZ).hour < 20


class Retention:
    def __init__(self, db, owner_identity, *, clock=time.time):
        self.db = db
        self.owner_identity = owner_identity
        self.clock = clock
        self.available = False
        self.paused = False
        try:
            with db.lock:
                if not db.conn.in_transaction:
                    db.conn.executescript(SCHEMA)
                    self.available = True
        except sqlite3.Error:
            LOG.warning("Reminder storage unavailable")

    def now(self):
        return int(self.clock())

    def current(self):
        if not self.available:
            raise RetentionError("Reminder storage unavailable")
        owner, scope = self.owner_identity()
        if type(owner) is not int or owner <= 0 or not isinstance(scope, str) or not scope:
            raise RetentionError("Owner unavailable")
        row = self.db.one("SELECT * FROM retention_policy WHERE id=1 AND scope=?", scope)
        policy = Policy(scope, row["revision"], bool(row["enabled"]), row["days"], row["changed_at"]) if row else Policy(scope)
        return owner, policy

    def set_policy(self, actor, revision, *, enabled, days):
        if type(enabled) is not bool or type(days) is not int or days not in DAYS:
            raise RetentionError("Invalid policy")
        with self.db.tx():
            owner, old = self.current()
            if actor != owner or revision != old.revision:
                raise RetentionError("Stale or unauthorized policy")
            if old.enabled == enabled and old.days == days:
                return old
            policy = Policy(old.scope, secrets.token_hex(8), enabled, days, self.now())
            self.db.exec(
                "INSERT INTO retention_policy(id,scope,revision,enabled,days,changed_at) VALUES(1,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET scope=excluded.scope,revision=excluded.revision,"
                "enabled=excluded.enabled,days=excluded.days,changed_at=excluded.changed_at",
                policy.scope, policy.revision, int(policy.enabled), policy.days, policy.changed_at,
            )
            return policy

    def opted(self, uid, scope):
        return bool(self.db.one("SELECT 1 FROM retention_optins WHERE user_id=? AND scope=?", uid, scope))

    def opt_in(self, uid, expected_scope):
        with self.db.tx():
            owner, policy = self.current()
            if (type(uid) is not int or uid <= 0 or uid == owner or policy.scope != expected_scope
                    or not self.db.one("SELECT 1 FROM users WHERE id=? AND banned=0 AND blocked=0", uid)):
                raise RetentionError("Opt-in unavailable")
            now = self.now()
            self.db.exec(
                "INSERT INTO retention_optins(user_id,scope,consent_at,last_seen) VALUES(?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET scope=excluded.scope,consent_at=excluded.consent_at,"
                "last_seen=excluded.last_seen,attempt_at=NULL,outcome=NULL WHERE scope<>excluded.scope",
                uid, policy.scope, now, now,
            )

    def opt_out(self, uid):
        # No owner/config requirement: withdrawal of consent must work even when banned or paused.
        if not self.available or type(uid) is not int or uid <= 0:
            raise RetentionError("Opt-out unavailable")
        self.db.exec("DELETE FROM retention_optins WHERE user_id=?", uid)

    def visit(self, uid):
        """Observe only existing opt-ins; no extra per-user data for everyone else."""
        if not self.available:
            return
        try:
            if not self.db.one("SELECT 1 FROM retention_optins WHERE user_id=?", uid):
                return
            owner, policy = self.current()
            if uid != owner:
                now = self.now()
                self.db.exec("UPDATE retention_optins SET last_seen=? WHERE user_id=? AND scope=? AND last_seen<?",
                             now, uid, policy.scope, now)
        except (sqlite3.Error, OSError, ValueError, TypeError):
            # If visit tracking cannot be trusted, suppress reminders in this process.
            self.paused = True
            LOG.warning("Reminder observations unavailable; automatic reminders paused")

    def claim(self):
        """Serialize concurrent claimers; commit before the external API call."""
        if self.paused:
            return None
        _, before = self.current()
        if not before.enabled:
            return None
        with self.db.tx():
            owner, p = self.current()
            now = self.now()
            if not p.enabled or not daytime(now) or p.changed_at > now - p.days * DAY:
                return None
            row = self.db.one(
                "SELECT r.user_id FROM retention_optins r JOIN users u ON u.id=r.user_id "
                "WHERE r.scope=? AND r.user_id<>? AND r.user_id>0 AND u.banned=0 AND u.blocked=0 "
                "AND r.last_seen<=? AND (r.attempt_at IS NULL OR r.attempt_at<r.last_seen) "
                "ORDER BY r.last_seen,r.user_id LIMIT 1",
                p.scope, owner, now - p.days * DAY,
            )
            if row is None:
                return None
            attempt = Attempt(row[0], p.scope, now, p.revision)
            self.db.exec("UPDATE retention_optins SET attempt_at=?,outcome='unknown' WHERE user_id=? AND scope=?",
                         now, attempt.uid, attempt.scope)
            return attempt

    def ready(self, attempt):
        owner, p = self.current()
        return (not self.paused and p.enabled and p.scope == attempt.scope and p.revision == attempt.revision
                and owner != attempt.uid and daytime(self.now()) and bool(self.db.one(
                    "SELECT 1 FROM retention_optins r JOIN users u ON u.id=r.user_id "
                    "WHERE r.user_id=? AND r.scope=? AND r.attempt_at=? AND r.outcome='unknown' "
                    "AND r.last_seen<=r.attempt_at AND u.banned=0 AND u.blocked=0",
                    attempt.uid, attempt.scope, attempt.at,
                )))

    def finish(self, attempt, sent):
        self.db.exec("UPDATE retention_optins SET outcome=? WHERE user_id=? AND scope=? AND attempt_at=? AND outcome='unknown'",
                     "sent" if sent else "unconfirmed", attempt.uid, attempt.scope, attempt.at)

    def summary(self, actor):
        owner, p = self.current()
        if actor != owner:
            raise RetentionError("Owner required")
        now = self.now()
        row = self.db.one(
            "SELECT COUNT(*) AS opted, COALESCE(SUM(u.banned=0 AND u.blocked=0),0) AS reachable, "
            "COALESCE(SUM(r.attempt_at IS NOT NULL AND r.attempt_at>=r.last_seen),0) AS attempted, "
            "COALESCE(SUM(r.outcome='sent' AND r.attempt_at>=r.last_seen),0) AS sent, "
            "COALESCE(SUM(r.outcome='sent' AND r.attempt_at<r.last_seen),0) AS returned "
            "FROM retention_optins r JOIN users u ON u.id=r.user_id WHERE r.scope=? AND r.user_id<>?",
            p.scope, owner,
        )
        due = self.db.scalar(
            "SELECT COUNT(*) FROM retention_optins r JOIN users u ON u.id=r.user_id "
            "WHERE r.scope=? AND r.user_id<>? AND u.banned=0 AND u.blocked=0 AND r.last_seen<=? "
            "AND (r.attempt_at IS NULL OR r.attempt_at<r.last_seen)", p.scope, owner, now - p.days * DAY,
        ) if p.enabled and not self.paused and p.changed_at <= now - p.days * DAY else 0
        return p, dict(row), due

    async def batch(self, send, *, pause=asyncio.sleep):
        count = 0
        for _ in range(BATCH):
            attempt = self.claim()
            if attempt is None:
                break
            if not self.ready(attempt):
                self.finish(attempt, False)
                break
            try:
                await send(attempt.uid)
            except asyncio.CancelledError:
                raise
            except Exception:  # no raw Telegram errors or credentials in logs
                self.finish(attempt, False)
                # Conservative: stop this batch after a network/rate-limit failure.
                break
            self.finish(attempt, True)
            count += 1
            await pause(1)
        return count

    async def loop(self, send):
        while True:
            # Give polling a chance to process visits/opt-outs accumulated while offline.
            await asyncio.sleep(INTERVAL)
            try:
                await self.batch(send)
            except asyncio.CancelledError:
                raise
            except (sqlite3.Error, OSError, ValueError, TypeError):
                LOG.warning("Reminder cycle unavailable")


def segments(db, owner, at):
    """Mutually exclusive groups; unknown users are never labelled inactive."""
    today = datetime.fromtimestamp(at, TZ).date()
    limits = [(today - timedelta(days=n)).isoformat() for n in (0, 6, 13, 29)]
    exists = db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='engagement_activity'")
    if not exists:
        total = db.scalar("SELECT COUNT(*) FROM users WHERE id>0 AND id<>? AND banned=0 AND blocked=0", owner)
        return dict(total=total, today=0, recent=0, week=0, fortnight=0, older=0, unknown=total)
    row = db.one(
        "WITH last AS (SELECT user_id,MAX(day) AS day FROM engagement_activity WHERE day<=? AND first_at<=? GROUP BY user_id) "
        "SELECT COUNT(*) AS total,COALESCE(SUM(last.day=?),0) AS today,"
        "COALESCE(SUM(last.day<? AND last.day>=?),0) AS recent,"
        "COALESCE(SUM(last.day<? AND last.day>=?),0) AS week,"
        "COALESCE(SUM(last.day<? AND last.day>=?),0) AS fortnight,"
        "COALESCE(SUM(last.day<?),0) AS older,COALESCE(SUM(last.day IS NULL),0) AS unknown "
        "FROM users u LEFT JOIN last ON last.user_id=u.id WHERE u.id>0 AND u.id<>? AND u.banned=0 AND u.blocked=0",
        limits[0], at, limits[0], limits[0], limits[1], limits[1], limits[2], limits[2], limits[3], limits[3], owner,
    )
    return dict(row)


def read_segments(path, owner, at):
    """Owner screen uses a separate read-only connection with a bounded query."""
    from child.db import ChildDB

    db = ChildDB.open_existing(path)
    try:
        db.conn.execute("PRAGMA busy_timeout=1000")
        deadline = time.monotonic() + 1.5
        db.conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        db.conn.execute("BEGIN")
        return segments(db, owner, at)
    finally:
        db.conn.close()
