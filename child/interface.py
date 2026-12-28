"""Presentation overrides. Never change callback payloads, payments or reply-keyboard commands."""

import hashlib
import html
import json
import re
from pathlib import Path

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, MessageEntity
from aiogram.utils.text_decorations import html_decoration

from child.emoji_render import reload_icons

FILE = "interface712.json"
BASE = r"[\U0001F000-\U0001FAFF\u2190-\u21ff\u2300-\u23ff\u2500-\u27ff\u2900-\u2bff\u3030\u3297\u3299]"
EMOJI = re.compile(BASE + r"[\ufe0e\ufe0f]?[\U0001f3fb-\U0001f3ff]?(?:\u200d" + BASE + r"\ufe0f?)*")


def key(kind, source):
    return kind + hashlib.sha256(source.encode()).hexdigest()[:14]


def load(path):
    if not path.exists():
        return {"rev": 0, "rules": {}, "history": []}
    if path.is_symlink() or path.stat().st_size > 4_000_000:
        raise ValueError
    doc = json.loads(path.read_text())
    if not isinstance(doc["rules"], dict) or not isinstance(doc["history"], list) or not isinstance(doc["rev"], int):
        raise ValueError
    return doc


def effective(doc, scope, template=None):
    out = {}
    for layer in dict.fromkeys(["all", "bots" if scope != "creator" else None, template, scope]):
        if layer:
            out.update(doc["rules"].get(layer, {}))
    return out


def rich_input(message, kind):
    text = message.text
    entities = message.entities or []
    custom = [e for e in entities if e.type == "custom_emoji"]
    if any(not re.fullmatch(r"[0-9]{1,20}", e.custom_emoji_id or "") for e in custom):
        raise ValueError
    if kind != "t":
        if not custom:
            return text.strip()
        if len(custom) != 1 or custom[0].extract_from(text) != text.strip():
            raise ValueError
        return {"text": text.strip(), "icon": custom[0].custom_emoji_id}
    if not text.strip() or len(text) > 240:
        raise ValueError
    if not entities:
        return text
    data = {"text": text, "entities": [e.model_dump(mode="json", exclude_none=True, exclude={"user"}) for e in entities]}
    for ent, item in zip(entities, data["entities"], strict=True):
        if ent.type == "text_mention":
            item.update(type="text_link", url=f"tg://user?id={ent.user.id}")
    output = formatted(data)
    if len(output) > 3800 or output.count("{значение}") != text.count("{значение}"):
        raise ValueError
    return data


def formatted(value, premium=True):
    if isinstance(value, str):
        return html.escape(value)
    if "icon" in value:
        return html_decoration.custom_emoji(html.escape(value["text"]), value["icon"]) if premium else html.escape(value["text"])
    entities = [MessageEntity.model_validate(e) for e in value["entities"] if premium or e["type"] != "custom_emoji"]
    return html_decoration.unparse(value["text"], entities)


def button_data(label, rules, premium=True):
    match = EMOJI.match(label)
    icon = match[0] if match else ""
    rest = label[len(icon) :].strip()
    exact = rules.get(key("b", label))
    replacement = exact if exact is not None else rules.get(key("i", icon)) if icon else None
    if replacement is None:
        return label, None
    if isinstance(replacement, dict):
        if premium and rest:
            return rest, replacement["icon"]
        replacement = replacement["text"]
    return ((replacement + " " + rest).strip() or label)[:64], None


def button_label(label, rules):
    return button_data(label, rules, False)[0]


def render(text, rules, premium=True):
    # Only whole UI lines or headings; leave HTML, nested code, user fields and amounts intact.
    out = []
    protected = False
    for line in text.split("\n"):
        raw = line
        if not protected and "<code" not in line and "<pre" not in line:
            bold = re.fullmatch(r"([^<>]{0,8})<b>([^<>]+)</b>(.*)", line)
            candidate = bold[2] if bold else line
            repl = rules.get(key("t", candidate))
            if repl is not None:
                rich = isinstance(repl, dict)
                repl = formatted(repl, premium)
                if bold and rich:
                    line = bold[1] + repl + bold[3]
                    out.append(line)
                    continue
                line = bold[1] + "<b>" + repl + "</b>" + bold[3] if bold else repl
            else:
                dynamic = re.fullmatch(r"([^<>]+)<b>([^<>]{1,160})</b>", line)
                if dynamic:
                    repl = rules.get(key("t", dynamic[1] + "{значение}"))
                    if repl:
                        rich = isinstance(repl, dict)
                        repl = formatted(repl, premium)
                    if repl and repl.count("{значение}") == 1:
                        line = repl.replace("{значение}", dynamic[2] if rich else "<b>" + dynamic[2] + "</b>")
        if "<code" in raw or "<pre" in raw:
            protected = True
        if "</code>" in raw or "</pre>" in raw:
            protected = False
        out.append(line)
    return "\n".join(out)


def apply(method, rules, premium=True):
    changes = {}
    markup = getattr(method, "reply_markup", None)
    if isinstance(markup, InlineKeyboardMarkup):
        rows = []
        for row in markup.inline_keyboard:
            buttons = []
            for b in row:
                if (b.callback_data or "").startswith("ux:"):
                    return method
                label, icon = button_data(b.text, rules, premium)
                buttons.append(
                    b if label == b.text and not icon else b.model_copy(update={"text": label, "icon_custom_emoji_id": icon})
                )
            rows.append(buttons)
        changes["reply_markup"] = markup.model_copy(update={"inline_keyboard": rows})
    if not isinstance(markup, InlineKeyboardMarkup):
        # Plain prompts may have no keyboard. Only accept exact catalogued messages.
        prompt = getattr(method, "text", None)
        if not isinstance(prompt, str) or key("t", prompt) not in rules or "\n" in prompt:
            return method
    for field in ("text", "caption"):
        value = getattr(method, field, None)
        if isinstance(value, str) and not getattr(method, "entities" if field == "text" else "caption_entities", None):
            result = render(value, rules, premium)
            if result != value and len(result.encode("utf-16-le")) // 2 <= (4096 if field == "text" else 1024):
                changes[field] = result
    return method.model_copy(update=changes) if changes else method


class Interface:
    def __init__(self, path, scope, template=None):
        self.path = Path(path) / FILE
        self.scope, self.template = scope, template
        self.stamp = None
        self.rules = {}

    async def __call__(self, make_request, bot, method):
        original = method
        if getattr(method, "__api_method__", "") in {
            "sendMessage",
            "editMessageText",
            "editMessageCaption",
            "editMessageReplyMarkup",
            "sendPhoto",
            "sendVideo",
            "sendAnimation",
            "sendDocument",
            "sendAudio",
            "sendVoice",
        }:
            try:
                reload_icons(self.path.parent)
                if "<tg-emoji" in (getattr(method, "text", None) or "") and any(
                    (b.callback_data or "").startswith("ux:")
                    for row in getattr(getattr(method, "reply_markup", None), "inline_keyboard", [])
                    for b in row
                ):
                    state = getattr(bot, "_creator_premium_emoji", None)
                    if state is None or not await state.enabled(bot):
                        method = method.model_copy(
                            update={"text": re.sub(r'<tg-emoji emoji-id="[0-9]+">([^<]+)</tg-emoji>', r"\1", method.text)}
                        )
                meta = self.path.stat()
                stamp = (meta.st_ino, meta.st_mtime_ns)
                if self.stamp != stamp:
                    self.rules = effective(load(self.path), self.scope, self.template)
                    self.stamp = stamp
                if self.rules:
                    state = getattr(bot, "_creator_premium_emoji", None)
                    rich = any(isinstance(v, dict) for v in self.rules.values())
                    allowed = not rich or bot is None
                    if rich and state is not None and type(getattr(method, "chat_id", None)) is int and method.chat_id > 0:
                        allowed = await state.enabled(bot)
                    method = apply(method, self.rules, allowed)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                if self.path.exists():
                    method = original
        try:
            return await make_request(bot, method)
        except TelegramBadRequest as exc:
            reason = str(exc).lower()
            if any(
                x in reason
                for x in (
                    "custom emoji",
                    "custom_emoji",
                    "emoji_id",
                    "emoji id",
                    "parse entities",
                    "document_invalid",
                    "premium_required",
                )
            ):
                if method is not original:
                    fallback = apply(original, self.rules, False)
                    if fallback != method:
                        try:
                            return await make_request(bot, fallback)
                        except TelegramBadRequest as retry:
                            if "parse entities" not in str(retry).lower():
                                raise
                elif "<tg-emoji" in (getattr(method, "text", None) or "") and any(
                    (b.callback_data or "").startswith("ux:")
                    for row in getattr(getattr(method, "reply_markup", None), "inline_keyboard", [])
                    for b in row
                ):
                    plain = re.sub(r'<tg-emoji emoji-id="[0-9]+">([^<]+)</tg-emoji>', r"\1", method.text)
                    return await make_request(bot, method.model_copy(update={"text": plain}))
            if method is original or not any(x in reason for x in ("parse entities", "too long")):
                raise
            return await make_request(bot, original)
