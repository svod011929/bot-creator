"""Conservative NewsEmoji rendering. No Telegram requests and no markup rewrites outside text nodes."""

from __future__ import annotations

import json
import re
from pathlib import Path

from child.emoji_packs import BASE, CACHE, merge, read

CATALOG = json.loads(Path(__file__).with_name("news_emoji.json").read_text(encoding="utf-8"))
# Several entries share a fallback. Select only unambiguous or equivalent meanings.
PREFERRED = {"warning", "question", "sale", "play"}
EXCLUDED = {"warning_red", "help", "discount_percent", "record", "euro", "ruble", "yen", "pound", "bitcoin", "copyright"}


def _base(value: str) -> str:
    return value.replace("\ufe0f", "")


_ICONS = {_base(item["fallback"]): item["custom_emoji_id"] for key, item in CATALOG.items() if key not in EXCLUDED}
_ICONS.update({_base(CATALOG[key]["fallback"]): CATALOG[key]["custom_emoji_id"] for key in PREFERRED})
for symbol, key in {"✅": "success", "📢": "announcement", "🌟": "star", "🔎": "search"}.items():
    _ICONS[symbol] = CATALOG[key]["custom_emoji_id"]
_ICONS.update({k: v["id"] for k, v in BASE.items() if v["id"]})
_BUILTIN = _ICONS.copy()
_stamp = None


def reload_icons(root):
    global _stamp
    path = Path(root) / CACHE
    try:
        stat = path.stat()
        stamp = (path, stat.st_ino, stat.st_mtime_ns)
    except OSError:
        stamp = (path, None, None)
    if stamp != _stamp:
        _ICONS.clear()
        _ICONS.update(_BUILTIN)
        if stamp[1] is not None:
            doc = read(path)
            if isinstance(doc.get("verified"), dict):
                _ICONS.clear()
                _ICONS.update(merge(doc))
        _stamp = stamp


_PATTERN = re.compile(
    r"(?<!\u200d)(?:"
    + "|".join(map(re.escape, sorted(set(BASE) | set(_ICONS), key=len, reverse=True)))
    + r")\ufe0f?(?![\u200d\ufe0e\ufe0f\u20e3\U0001f3fb-\U0001f3ff])"
)
_TOKEN = re.compile(r"""(<(?:[^>"']|"[^"]*"|'[^']*')*>|&(?:#[xX][0-9a-fA-F]+|#\d+|[A-Za-z][A-Za-z0-9]*);)""")
_TAG = re.compile(r"<\s*(/?)\s*([\w-]+)", re.ASCII)
_PROTECTED = {"a", "pre", "code", "tg-emoji"}


def render_html(text: str) -> str:
    """Preserve existing entities, links, literal code and pre-existing custom emoji."""
    protected: list[str] = []
    result = []
    for i, part in enumerate(_TOKEN.split(text)):
        if i % 2:
            tag = _TAG.match(part)
            if tag and tag[2].lower() in _PROTECTED:
                name = tag[2].lower()
                if tag[1]:
                    if protected and protected[-1] == name:
                        protected.pop()
                elif not part.endswith("/>"):
                    protected.append(name)
            result.append(part)
        elif protected:
            result.append(part)
        else:
            result.append(
                _PATTERN.sub(
                    lambda m: f'<tg-emoji emoji-id="{_ICONS[_base(m[0])]}">{m[0]}</tg-emoji>' if _base(m[0]) in _ICONS else m[0],
                    part,
                )
            )
    return "".join(result)


def button_icon(text: str) -> tuple[str, str] | None:
    """Replace a leading UI emoji only, retaining the original button action and other text."""
    match = _PATTERN.match(text)
    if match is None or _base(match[0]) not in _ICONS:
        return None
    remaining = text[match.end() :].lstrip()
    if not remaining:
        return None
    return remaining, _ICONS[_base(match[0])]
