"""Owner-checked atomic publication of public design, isolated from other bot configuration."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager

from child import design
from child.files import _atomic_write, settings_lock


@contextmanager
def owned_design(ctx, uid, bid):
    """Keep the owner check and file operation in a synchronous SQLite transaction."""
    try:
        with ctx.db.tx():
            row = ctx.db.bot(bid)
            if not row or row["owner_id"] != uid:
                raise design.DesignError("Бот недоступен. Проверьте владение ботом.")
            path = ctx.sup.bot_dir(bid)
            if (path.is_symlink() or not path.is_dir() or path.resolve() != ctx.cfg.bots_dir.resolve() / str(bid)
                    or any((path / name).is_symlink() for name in ("config.json", design.FILE, ".settings.lock"))):
                raise design.DesignError("Файлы бота недоступны.")
            if not (path / "config.json").is_file():
                raise design.DesignError("Конфигурация бота требует сверки.")
            with (path / "config.json").open("rb") as source:
                raw = source.read(256 * 1024 + 1)
            if len(raw) > 256 * 1024:
                raise design.DesignError("Конфигурация бота требует сверки.")
            cfg = json.loads(raw)
            if (not isinstance(cfg, dict) or type(cfg.get("owner_id")) is not int
                    or any(cfg.get(k) != row[k] for k in ("owner_id", "template", "token", "username"))
                    or ("bot_id" in cfg and (type(cfg["bot_id"]) is not int or cfg["bot_id"] != bid))):
                raise design.DesignError("Конфигурация бота требует сверки.")
            yield dict(row), path
    except design.DesignError:
        raise
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, RecursionError):
        raise design.DesignError("Оформление временно недоступно. Проверьте конфигурацию бота.") from None


def identity(row):
    """Bind a draft to the current bot identity, never store the token itself in the FSM."""
    fields = [row[k] for k in ("id", "owner_id", "template", "token", "username")]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


def document(ctx, uid, bid, rows):
    with owned_design(ctx, uid, bid) as (row, path):
        doc = design.read_document(path, row["template"], rows)
        if doc["owner"] != uid:
            doc["history"] = []
        return row["template"], identity(row), doc


def publish(ctx, uid, bid, rows, *, expected, binding, value):
    """One atomic file replacement commits current design and its bounded history together."""
    with owned_design(ctx, uid, bid) as (row, path), settings_lock(path):
        if identity(row) != binding:
            raise design.DesignError("Владение или конфигурация бота изменились. Откройте редактор заново.")
        old = design.read_document(path, row["template"], rows)
        if old["revision"] != expected:
            raise design.DesignError("Оформление изменилось. Откройте свежий черновик.")
        value = design.validate_design(value, rows)
        if row["token"] and row["token"] in json.dumps(value, ensure_ascii=False):
            raise design.DesignError("Ключи и токены нельзя публиковать в оформлении.")
        if old["current"] == value:
            return old["revision"]
        history = []
        if old["owner"] in (0, uid):
            history = [{"revision": old["revision"], "at": old["at"], "design": old["current"]}, *old["history"]]
        revision = secrets.token_hex(8)
        doc = {"schema": 1, "template": row["template"], "revision": revision, "owner": uid, "at": int(time.time()),
               "current": value, "history": history[:design.HISTORY_LIMIT]}
        design.validate_document(doc, row["template"], rows)
        if len(json.dumps(doc, ensure_ascii=False, indent=2).encode()) > design.MAX_BYTES:
            raise design.DesignError("История оформления слишком велика.")
        _atomic_write(path / design.FILE, doc, 0o600)
        return revision


def copy_design(ctx, uid, destination, source, rows, *, binding):
    """Only current public fields of another owned bot of the same template, never its history."""
    if source == destination:
        raise design.DesignError("Выберите другой бот.")
    with owned_design(ctx, uid, destination) as (dest, _path):
        if identity(dest) != binding:
            raise design.DesignError("Откройте редактор заново.")
        with owned_design(ctx, uid, source) as (src, source_path):
            if src["template"] != dest["template"]:
                raise design.DesignError("Копирование доступно между одинаковыми шаблонами.")
            value = design.read_document(source_path, src["template"], rows)["current"]
            text = json.dumps(value, ensure_ascii=False)
            if any(row["token"] and row["token"] in text for row in (src, dest)):
                raise design.DesignError("В оформлении найден ключ доступа. Копирование отменено.")
            return value
