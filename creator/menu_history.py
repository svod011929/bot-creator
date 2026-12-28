"""Private, per-message return links. Only read-only screens may be stored."""

import re
from collections import OrderedDict
from contextvars import ContextVar

from aiogram.types import InlineKeyboardButton

from creator.handlers.access import private_admin

_PARENT = ContextVar("admin_parent", default=None)
SAFE = re.compile(
    r"a:(?:main|g:[a-z]+|users|ulist:[0-9]+:[a-z]+|bots(?::[0-9]+(?::[a-z]+)?)?|bot:[0-9]+|user:[0-9]+|"
    r"uc:[0-9]+:[0-9]+|attention(?::[0-9]+(?::[a-z_]+)?)?|problems(?::[0-9]+)?|mg(?::p:[0-9]+|:b:[0-9]+)?|"
    r"diag|prices|staff:[0-9]+|alog:[0-9]+(?::[a-z]+)?|monetization:[0-9]+|economy:[0-9]+|cash|evidence|obligations)"
    r"|(?:ik|cf|src|eco):home|crm:client:[0-9]+"
    r"|a:(?:desk:(?:queue|favs|page:[0-9]{1,3})|tariff:[0-9]|manage:(?:bot|user):[0-9]+|stats|ideas|mon:terms|netfin"
    r"|diag:(?:jobs|alerts|providers|queue:[0-9]+|fleet(?::(?:missing|unexpected|recorded_missing):[0-9]+)?)"
    r"|(?:lave|blreview|wd):[0-9]+|set:(?:gate|reward|contacts|cleanup)|uhist:[0-9]+:[0-9]+|tg|pf|whhub|tgl:pending|pfl:pending)"
    r"|ad:(?:settings|mod:[0-9]+|cases:[0-9]+)|net:admin"
)


def family(route):
    return re.sub(
        r"^(a:(?:bots|attention|problems|staff|alog|economy|monetization|ulist|mg:p|desk:page|diag:queue)"
        r"|ad:mod|ad:cases)(?::.*)?$", r"\1", route
    )


class MenuHistory:
    def __init__(self):
        self.paths = OrderedDict()

    async def __call__(self, handler, event, data):
        if not private_admin(event, data["ctx"]):
            return await handler(event, data)
        route = event.data or ""
        key = (event.from_user.id, event.message.message_id)
        path = self.paths.get(key, [])
        if route in ("a:main", "home:main", "a:desk:find"):
            self.paths.pop(key, None)
            return await handler(event, data)
        if route == "a:sections":
            route = "a:desk:page:0"
        elif match := re.fullmatch(r"a:desk:(?:add|del):([0-9]{1,3}):[a-z0-9:_]+", route):
            route = "a:desk:page:" + match[1]
        elif route.startswith("a:desk:drop:"):
            route = "a:desk:favs"
        if not path and event.message.reply_markup:
            for row in event.message.reply_markup.inline_keyboard:
                if len(row) == 2 and (
                    m := re.fullmatch(r"a:desk:(?:add|del):([0-9]{1,3}):[a-z0-9:_]+", row[1].callback_data or "")
                ):
                    path = ["a:desk:page:" + m[1]]
                    break
        if route in ("a:desk:queue", "a:desk:favs", "a:g:more"):
            path = [route]
        elif SAFE.fullmatch(route):
            if route in path:
                path = path[: path.index(route) + 1]
            elif (
                route.startswith("a:g:")
                and route not in ("a:g:providers", "a:g:maintenance", "a:g:reports")
                and not (path and path[-1].startswith("a:desk:"))
            ):
                path = [route]
            elif path and family(path[-1]) == family(route):
                path = path[:-1] + [route]
            else:
                path = (path + [route])[-12:]
        parent = path[-2] if len(path) > 1 else None
        token = _PARENT.set((route, parent, path[-1] if path else None))
        try:
            result = await handler(event, data)
            self.paths[key] = path
            self.paths.move_to_end(key)
            if len(self.paths) > 1500:
                self.paths.popitem(last=False)
            return result
        finally:
            _PARENT.reset(token)


def contextual(rows):
    from creator.owner_nav import decorate

    rows = decorate(rows)
    context = _PARENT.get()
    if not context or not rows:
        return rows
    route, parent, current = context
    if route.startswith(("a:mg:go:", "a:mg:allgo:")) and current and current.startswith("a:mg:p:"):
        parent = current
    elif route.startswith("a:mg:min"):
        parent = current
    elif not SAFE.fullmatch(route) and not route.startswith(("a:bot:", "a:uban:", "a:mg:go:", "a:mg:allgo:")):
        return rows
    if route == "a:mg:min" and parent and parent.startswith("a:mg:b:"):
        parent = "a:mg"
    if parent and parent.startswith("a:desk:") and route != parent and SAFE.fullmatch(route):
        if not any(b.callback_data == parent for row in rows for b in row):
            label = (
                "← К результатам"
                if parent.startswith("a:desk:page:")
                else "← К заявкам"
                if parent == "a:desk:queue"
                else "← В избранное"
            )
            link = InlineKeyboardButton(text=label, callback_data=parent)
            if len(rows[-1]) == 1 and rows[-1][0].callback_data == "a:main":
                rows[-1].insert(0, link)
            else:
                rows.append([link])
        return rows
    if parent=="a:g:reports" and route.startswith(("a:evidence","a:lave","a:netfin","a:blreview")):
        for row in rows:
            for i,b in enumerate(row):
                if b.callback_data in ("a:g:fin","a:g:integ"):
                    row[i]=InlineKeyboardButton(text="← К сверке",callback_data=parent)
                    return rows
    if route == "a:g:reports" and parent == "a:g:integ":
        rows[-1][0] = InlineKeyboardButton(text="← Реклама", callback_data=parent)
        return rows
    if not parent or route.startswith("a:g:") or parent == route:
        return rows
    if any(b.callback_data == parent for row in rows for b in row):
        return rows
    for row in reversed(rows):
        for i, button in enumerate(row):
            if button.callback_data and button.text.startswith(("⬅", "←", "📢 К списку", "Отмена")):
                if button.callback_data == parent or button.text == "⬅️":
                    return rows
                if button.callback_data.startswith(("a:g:", "a:ulist:", "a:bots", "a:mg", "crm:open:")):
                    label = "← К списку" if parent.startswith(("a:ulist", "a:bots", "a:mg:p", "a:users")) else "← Назад"
                    row[i] = InlineKeyboardButton(text=label, callback_data=parent)
                    return rows
    return rows
