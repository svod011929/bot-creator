"""Per-message history of read-only owner screens. Never replay a payment, form or management action."""

import re
from collections import OrderedDict
from contextvars import ContextVar
from time import monotonic

from aiogram.types import InlineKeyboardButton

from creator.handlers.access import own_private_chat

TRAIL = ContextVar("owner_trail", default=None)
SAFE = re.compile(
    r"home:(?:main|info|market|partners|cabinet|create|github)|mybots|hub:(?:more|favs|found:[0-9]{1,3}|pick:[a-z]+:[0-9]{1,8}|rights:[0-9]{1,19})"
    r"|b:[0-9]+:(?:open|set|tips|g:(?:content|manage|hosting|earn)|vip|host|mgram|wh|tg)|bst:[0-9]+"
    r"|setup:[0-9]+:[a-z]+:(?:ready|settings|group:(?:appearance|rules))|olp:[0-9]+|dsg:[0-9]+:open"
    r"|brand:[a-zA-Z0-9]+:home|info:(?:help|docs|admin|doc:[a-z]+)|contest:view|ideas"
    r"|ad:(?:home|place|earn|business|wallet|help|jobs:[0-9]+|mine:[0-9]+|history:[0-9]+|queue:[0-9]+|ledger:[0-9]+)"
    r"|mon:(?:home|bot:[0-9]+|terms:[0-9]+):(?:7|30|all)|mon:list:(?:7|30|all):[0-9]+|net:home|cab:(?:history|h:[a-z_]+:[0-9]+|wdl:[0-9]+|tx:[0-9]+:[a-z_]+:[0-9]+)"
    r"|rs:(?:p:[a-z]+:[0-9]+|mine|view:[0-9]+)"
)


def canonical(raw):
    if re.fullmatch(r"bl:[0-9a-f]{8}:(?:back|reset|[ftp]:[a-z0-9]+)", raw):
        return "mybots"
    if re.fullmatch(r"setup:[0-9]+:[a-z]+:card", raw):
        return "b:" + raw.split(":")[1] + ":open"
    if re.fullmatch(r"setup:[0-9]+:[a-z]+:settings", raw):
        return "b:" + raw.split(":")[1] + ":set"
    if re.fullmatch(r"hub:(?:un)?pin:[0-9]+", raw):
        return "b:" + raw.split(":")[2] + ":open"
    if re.fullmatch(r"hub:(?:add|del):[a-z]+:[0-9]{1,3}", raw):
        return "hub:found:" + raw.split(":")[3]
    if raw == "hub:all":
        return "hub:found:0"
    if re.fullmatch(r"hub:drop:[a-z]+", raw):
        return "hub:favs"
    route = {"home:bots": "mybots", "cab:main": "home:cabinet", "info:back": "home:info", "create": "home:create"}.get(raw, raw)
    return route if len(route) <= 64 and SAFE.fullmatch(route) else None


def family(route):
    return re.sub(r"^(hub:found|hub:pick:[a-z]+|rs:p|cab:h|cab:wdl|mon:home):.*$", r"\1", route)


class OwnerHistory:
    def __init__(self):
        self.paths = OrderedDict()

    async def __call__(self, handler, event, data):
        if not own_private_chat(event):
            return await handler(event, data)
        key = (event.from_user.id, event.message.message_id)
        route = canonical(event.data or "")
        if (event.data or "") in ("home:main", "a:main", "cancel"):
            self.paths.pop(key, None)
        if not route or route == "home:main":
            return await handler(event, data)
        stamp, path = self.paths.get(key, (0, []))
        if monotonic() - stamp > 900:
            path = []
        # A typed query creates a new message. Infer only the result page from
        # our star controls, never a user-provided destination or a form action.
        if not path and event.message.reply_markup:
            for row in event.message.reply_markup.inline_keyboard:
                if len(row) == 2 and (row[1].callback_data or "").startswith(("hub:add:", "hub:del:")):
                    page = canonical(row[1].callback_data)
                    if page and page.startswith("hub:found:"):
                        path = [page]
                        break
        if route in path:
            path = path[: path.index(route) + 1]
        elif path and family(path[-1]) == family(route):
            path = path[:-1] + [route]
        else:
            path = (path + [route])[-14:]
        context = [route, path[-2] if len(path) > 1 else None, False]
        token = TRAIL.set(context)
        try:
            result = await handler(event, data)
            if context[2]:
                self.paths[key] = (monotonic(), path)
                self.paths.move_to_end(key)
                if len(self.paths) > 1500:
                    self.paths.popitem(last=False)
            return result
        finally:
            TRAIL.reset(token)


def decorate(rows):
    context = TRAIL.get()
    if not context or not rows:
        return rows
    route, parent, _ = context
    if any(b.callback_data == "cancel" for r in rows for b in r):
        return rows
    context[2] = True
    links = {canonical(b.callback_data or "") for r in rows for b in r}
    if not parent and route in ("home:partners", "home:market", "home:info", "hub:favs"):
        parent = "hub:more"
    extra = []
    if parent and parent != route and parent not in links:
        label = "← Назад"
        if parent.startswith("hub:found:"):
            label = "← К результатам"
        elif parent.startswith("hub:pick:"):
            label = "← К выбору бота"
        elif parent == "hub:more":
            label = "← Ещё"
        extra.append(InlineKeyboardButton(text=label, callback_data=parent))
    if "home:main" not in links:
        extra.append(InlineKeyboardButton(text="🏠 Главная", callback_data="home:main"))
    if extra:
        if len(rows[-1]) + len(extra) <= 2 and rows[-1][0].text.startswith(("⬅", "←", "🏠", "К ")):
            rows[-1].extend(extra)
        else:
            rows.append(extra)
    return rows
