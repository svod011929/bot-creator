"""Versioned public design only; no credentials, balances, settings or private user data."""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

FILE = "design.json"
MAX_BYTES = 192 * 1024
HISTORY_LIMIT = 8
PAGE_COUNT = 3
BTN_PAGES = "📚 Разделы"
MODES = {"standard": "Стандарт", "compact": "Компактно", "focus": "Акцент на первой кнопке"}
TOKEN_LIKE = re.compile(r"\b[0-9]{5,15}:[A-Za-z0-9_-]{20,}")
REVISION = re.compile(r"[0-9a-f]{16}")
INITIAL = "0000000000000000"


class DesignError(ValueError):
    """Safe design validation error."""


def labels(rows):
    return [label for row in rows for label in row]


def default_design(rows):
    return {"mode": "standard", "order": labels(rows), "enabled": False, "pages": [None] * PAGE_COUNT}


def public_text(value, limit):
    if not isinstance(value, str):
        raise DesignError("Нужен обычный текст.")
    value = value.strip()
    if (not 1 <= len(value) <= limit
            or any((ord(c) < 32 and c != "\n") or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        raise DesignError(f"Введите текст от 1 до {limit} символов без управляющих символов.")
    if TOKEN_LIKE.search(value):
        raise DesignError("Ключи и токены нельзя публиковать в оформлении.")
    return value


def validate_design(value, rows):
    if not isinstance(value, dict) or set(value) != {"mode", "order", "enabled", "pages"}:
        raise DesignError("Неизвестный формат оформления.")
    mode, order, enabled, pages = (value[k] for k in ("mode", "order", "enabled", "pages"))
    original = labels(rows)
    if "🚀 Буст" in original and isinstance(order, list) and all(isinstance(t, str) for t in order):
        mapping = {"🌌 Созвездия": "🎮 Игры", "🧭 Маршруты": "🚀 Буст"}
        order = [mapping.get(t, t) for t in order]
    if (not isinstance(mode, str) or mode not in MODES or not isinstance(order, list)
            or not all(isinstance(item, str) for item in order) or sorted(order) != sorted(original)
            or len(set(original)) != len(original) or type(enabled) is not bool):
        raise DesignError("Набор кнопок не соответствует шаблону.")
    if not isinstance(pages, list) or len(pages) != PAGE_COUNT:
        raise DesignError("Неверное количество разделов.")
    checked = []
    for page in pages:
        if page is None:
            checked.append(None)
        elif isinstance(page, dict) and set(page) == {"title", "text"}:
            title = public_text(page["title"], 48)
            if "\n" in title:
                raise DesignError("Название раздела должно быть одной строкой.")
            checked.append({"title": title, "text": public_text(page["text"], 1000)})
        else:
            raise DesignError("Неверный формат раздела.")
    if enabled and not any(checked):
        raise DesignError("Добавьте хотя бы один раздел перед включением.")
    return {"mode": mode, "order": list(order), "enabled": enabled, "pages": checked}


def initial_document(template, rows):
    return {"schema": 1, "template": template, "revision": INITIAL, "owner": 0, "at": 0,
            "current": default_design(rows), "history": []}


def validate_document(doc, template, rows):
    if (not isinstance(doc, dict) or set(doc) != {"schema", "template", "revision", "owner", "at", "current", "history"}
            or type(doc["schema"]) is not int or doc["schema"] != 1 or doc["template"] != template
            or type(doc["owner"]) is not int or doc["owner"] < 0
            or type(doc["at"]) is not int or not 0 <= doc["at"] <= 253402300799
            or not isinstance(doc["revision"], str) or not REVISION.fullmatch(doc["revision"])):
        raise DesignError("Версия оформления не поддерживается.")
    history = doc["history"]
    if not isinstance(history, list) or len(history) > HISTORY_LIMIT:
        raise DesignError("История оформления повреждена.")
    revisions = {doc["revision"]}
    checked = []
    for item in history:
        if (not isinstance(item, dict) or set(item) != {"revision", "at", "design"}
                or not isinstance(item["revision"], str) or not REVISION.fullmatch(item["revision"])
                or item["revision"] in revisions or type(item["at"]) is not int or not 0 <= item["at"] <= 253402300799):
            raise DesignError("История оформления повреждена.")
        revisions.add(item["revision"])
        checked.append({**item, "design": validate_design(item["design"], rows)})
    return {**doc, "current": validate_design(doc["current"], rows), "history": checked}


def read_document(path: Path, template, rows):
    file = path / FILE
    if file.is_symlink():
        raise DesignError("Файл оформления недоступен.")
    try:
        if file.exists() and not file.is_file():
            raise DesignError("Файл оформления недоступен.")
        with file.open("rb") as source:
            raw = source.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return initial_document(template, rows)
    if len(raw) > MAX_BYTES:
        raise DesignError("Файл оформления слишком велик.")
    return validate_document(json.loads(raw), template, rows)


def runtime_document(path, template, rows):
    """Bad/missing files cannot prevent access to the standard menu."""
    try:
        return read_document(path, template, rows)
    except (OSError, ValueError, TypeError, RecursionError):
        return initial_document(template, rows)


def menu_rows(rows, design):
    order = design["order"]
    if design["mode"] == "standard":
        sizes = [len(row) for row in rows]
    elif design["mode"] == "focus":
        sizes = [1] + [2] * (len(order) // 2)
    else:
        sizes = [2] * ((len(order) + 1) // 2)
    result, start = [], 0
    for size in sizes:
        if order[start:start + size]:
            result.append(order[start:start + size])
        start += size
    if design["enabled"]:
        result.append([BTN_PAGES])
    return result


def change_design(design, rows, action, arg=None):
    """Pure draft mutation. No handler names or arbitrary callback routes are configurable."""
    current = validate_design(design, rows)
    if action == "mode":
        current["mode"] = arg
    elif action == "first" and type(arg) is int and 0 <= arg < len(current["order"]):
        current["order"].insert(0, current["order"].pop(arg))
    elif action == "reset_order":
        current["order"] = labels(rows)
    elif action == "enabled":
        current["enabled"] = not current["enabled"]
    elif action in {"page", "remove"}:
        if action == "page" and isinstance(arg, tuple) and len(arg) == 2:
            idx, value = arg
        elif action == "remove":
            idx, value = arg, None
        else:
            raise DesignError("Неверный раздел.")
        if type(idx) is not int or not 0 <= idx < PAGE_COUNT:
            raise DesignError("Неверный раздел.")
        current["pages"][idx] = value
        if not any(current["pages"]):
            current["enabled"] = False
    else:
        raise DesignError("Неизвестное действие редактора.")
    return validate_design(current, rows)


def page_text(page):
    return f"<b>{html.escape(page['title'])}</b>\n\n{html.escape(page['text'])}"


def parse_page(text):
    if not isinstance(text, str) or "\n" not in text:
        raise DesignError("Первая строка — название, со второй — текст раздела.")
    title, body = text.split("\n", 1)
    return {"title": public_text(title, 48), "text": public_text(body, 1000)}
