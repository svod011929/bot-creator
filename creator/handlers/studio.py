"""Private Telegram menu editor."""

import json
import secrets
from html import escape
from pathlib import Path

from aiogram import F, Router
from aiogram.fsm.state import State, StatesGroup

from child.files import _atomic_write
from child.interface import EMOJI, FILE, button_label, effective, formatted, load, rich_input
from creator.handlers.access import private_admin
from creator.ui import btn, ikb, show

router = Router(name="studio")
CAT = json.loads((Path(__file__).parents[1] / "ui_catalog.json").read_text())
NAMES = {
    "all": "Везде",
    "creator": "Креатор",
    "bots": "Все боты",
    "starbot": "RefStars",
    "gram": "GRAM",
    "clicker": "Кликер",
    "refbot": "Рефералы",
    "digishop": "Магазин",
    "microtasks": "Задания",
}
TITLES = {"b": "Эмодзи кнопок", "i": "Замена значка во всех кнопках", "t": "Тексты интерфейса"}


class Form(StatesGroup):
    input = State()


def b(label, action):
    return btn(label, "ux:" + action)


def example(k, rules):
    s = CAT[k]["source"]
    value = rules.get(k)
    if isinstance(value, dict):
        return formatted(value) + (" " + escape(EMOJI.sub("", s, count=1).strip()) if k.startswith("b") else "")
    if k.startswith("b"):
        return escape(button_label(s, rules))
    return escape(rules.get(k, s) or "Без значка")


def normalized(value):
    return " ".join(value.casefold().replace("ё", "е").replace("\ufe0f", "").split())


async def draw(event, state, ctx, d, action):
    try:
        await draw_page(event, state, ctx, dict(d), action)
    except (OSError, ValueError, KeyError, TypeError):
        await state.clear()
        target = event.message if hasattr(event, "message") else event
        await target.answer(
            "Не удалось открыть настройки. Проверьте раздел повторно.", reply_markup=ikb([btn("‹ Контент", "a:g:bc")])
        )


async def draw_page(event, state, ctx, d, action):
    if not action.startswith("save:"):
        d.pop("nonce", None)
    if action not in ("preview", "reset") and not action.startswith(("pick:", "save:")):
        d.pop("key", None)
    if (action == "reset" or action.startswith("pick:")) and "key" not in d:
        action = "list"
    path = ctx.cfg.data_dir / FILE
    doc = load(path)
    scope = d["scope"]
    title = NAMES.get(scope, "Бот №" + scope[2:])
    kind = d["kind"]
    rules = effective(doc, scope, d.get("template"))
    local = doc["rules"].get(scope, {})
    head = f"<b>{TITLES[kind]}</b> · {title}\n"
    rows = []
    back = [b("‹ К списку", "list")]
    await state.set_state(None)

    async def output(text, rows):
        await state.set_data({"studio": d})
        await show(event, text, ikb(*rows))

    if action == "scope":
        items = [b(v, "s:" + k) for k, v in NAMES.items()]
        return await output(
            head + "Выберите область изменений. Приоритет у настроек конкретного бота, затем шаблона.",
            [items[x : x + 2] for x in range(0, len(items), 2)] + [[b("🔎 Бот по ID", "id")], back],
        )
    if action == "jump":
        d["mode"] = "jump"
        await state.set_state(Form.input)
        return await output(head + f"Введите номер страницы от 1 до {d.get('pages', 1)}.", [back])
    if action in ("id", "search"):
        d["mode"] = action
        await state.set_state(Form.input)
        return await output(
            head + ("Пришлите номер бота из креатора." if action == "id" else "Введите часть названия или значок."), [back]
        )
    if action.startswith("s:") and action[2:] in NAMES:
        d.update(scope=action[2:], template=None, page=0, q="")
        return await draw(event, state, ctx, d, "list")
    if action.startswith("save:"):
        if (
            not d.get("nonce")
            or action[5:] != d.get("nonce")
            or doc["rev"] != d.get("rev")
            or d.get("key") not in CAT
            or "value" not in d
        ):
            return await output(head + "Настройки изменились или подтверждение устарело. Откройте пункт заново.", [back])
        k = d["key"]
        value = d.pop("value")
        d.pop("nonce")
        local = doc["rules"].setdefault(scope, {})
        old = local.get(k)
        if value is None:
            local.pop(k, None)
        else:
            local[k] = value
        if old != value:
            doc["rev"] += 1
            doc["history"] = (doc["history"] + [[scope, k, old, event.from_user.id]])[-40:]
            if len(json.dumps(doc, ensure_ascii=False).encode()) > 3800000:
                return await output(head + "Достигнут лимит настроек.", [back])
            _atomic_write(path, doc)
        return await output(
            head + "✅ Сохранено. Изменения появятся при следующем открытии меню.", [back, [b("↶ История", "history")]]
        )
    if action == "history":
        for i, (area, k, _old, uid) in reversed(list(enumerate(doc["history"]))):
            if area == scope and k in CAT and k[0] == kind:
                rows.append([b(f"↶ {CAT[k]['source'][:30]} · {uid}", f"undo:{doc['rev']}:{i}")])
                if len(rows) >= 8:
                    break
        return await output(
            head + ("Выберите изменение для возврата к предыдущему варианту." if rows else "Нет недавних изменений."),
            rows + [back],
        )
    if action.startswith("undo:"):
        _, rev, i = action.split(":")
        if rev != str(doc["rev"]) or not i.isdigit() or int(i) >= len(doc["history"]):
            return await output(head + "История обновилась.", [back])
        area, k, value, _ = doc["history"][int(i)]
        if scope != area or k[0] != kind:
            return await output(head + "Откройте историю повторно.", [back])
        d.update(key=k, value=value, rev=doc["rev"])
        action = "preview"
    if action.startswith("e:"):
        k = action[2:]
        if k not in CAT or k[0] != kind:
            return await output(head + "Откройте пункт заново.", [back])
        d.update(key=k, rev=doc["rev"], mode="edit", nonce=None)
        hint = (
            "Пришлите до 240 символов с оформлением Telegram, ссылками и премиум-эмодзи. Сохраните {значение} целиком."
            if kind == "t"
            else "Пришлите один обычный или премиум-эмодзи или выберите ниже."
        )
        if kind != "t":
            rows += [[b(x, "pick:" + x) for x in "⭐💎🚀🎁🔥⚡"], [b("Без значка", "pick:-")]]
        if k in local:
            rows.append([b("Восстановить по умолчанию", "reset")])
        await state.set_state(Form.input)
        return await output(
            head + f"Исходный вариант\n{escape(CAT[k]['source'])}\n\nСейчас\n{example(k, rules)}\n\n{hint}", rows + [back]
        )
    if action.startswith("pick:") or action == "reset":
        d["value"] = None if action == "reset" else action[5:].replace("-", "")
        action = "preview"
    if action == "preview" and d.get("key") in CAT:
        k = d["key"]
        val = d["value"]
        if k[0] != kind or d["rev"] != doc["rev"]:
            return await output(head + "Откройте пункт заново.", [back])
        if val is not None:
            plain = val["text"] if isinstance(val, dict) else val
            if kind == "t":
                if (
                    not 1 <= len(plain) <= 240
                    or plain.count("{значение}") != CAT[k]["source"].count("{значение}")
                    or set("{}") & set(plain.replace("{значение}", ""))
                ):
                    return await output(head + "Проверьте длину и переменные.", [[b("Повторить", "e:" + k)], back])
            elif isinstance(val, str) and val and not EMOJI.fullmatch(val):
                return await output(head + "Нужен один эмодзи.", [[b("Повторить", "e:" + k)], back])
        copy = doc["rules"].setdefault(scope, {})
        if val is None:
            copy.pop(k, None)
        else:
            copy[k] = val
        future = example(k, effective(doc, scope, d.get("template")))
        d["nonce"] = secrets.token_hex(5)
        return await output(
            head + f"Было\n{example(k, rules)}\n\nСтанет\n{future}",
            [[b("✅ Применить", "save:" + d["nonce"]), b("Изменить", "e:" + k)], back],
        )
    if action in ("bulk", "single"):
        d.update(kind="i" if action == "bulk" else "b", page=0, q="")
    if action == "clear":
        d.update(q="", page=0)
    if action == "changed":
        d.update(changed=not d.get("changed"), page=0)
    if action.startswith("p:") and action[2:].isdigit():
        d["page"] = int(action[2:])
    kind = d["kind"]
    area = d.get("template") or scope

    def allowed(x):
        if area == "all":
            return True
        if area == "creator":
            return area in x
        if area == "bots":
            return bool(set(x) - {"creator"})
        return "child" in x or area in x

    keys = sorted(
        (
            k
            for k, v in CAT.items()
            if k[0] == kind
            and allowed(v["areas"])
            and (not d.get("changed") or k in local)
            and all(part in normalized(v["source"] + " " + example(k, rules)) for part in normalized(d["q"]).split())
        ),
        key=lambda k: normalized(EMOJI.sub("", CAT[k]["source"]).strip()) or CAT[k]["source"],
    )
    last = max(0, (len(keys) - 1) // 8)
    d["pages"] = last + 1
    p = d["page"] = min(last, d["page"])
    rows = [[b("📍 " + title, "scope"), b("🔍 Поиск", "search")]]
    if d["q"]:
        rows.append([b("✕ " + d["q"][:30], "clear")])
    if kind != "t":
        rows.append(
            [b("По значку сразу во всех меню" if kind == "b" else "Отдельные кнопки", "bulk" if kind == "b" else "single")]
        )
    for k in keys[p * 8 : p * 8 + 8]:
        rows.append([b(("✓ " if k in local else "") + CAT[k]["source"][:49], "e:" + k)])
    if last:
        rows.append(
            ([b("«", "p:0")] if p > 1 else [])
            + ([b("‹", f"p:{p - 1}")] if p else [])
            + [b(f"{p + 1} / {last + 1}", "jump")]
            + ([b("›", f"p:{p + 1}")] if p < last else [])
            + ([b("»", f"p:{last}")] if p + 1 < last else [])
        )
    rows += [
        [b("Показать все" if d.get("changed") else "Изменённые", "changed"), b("↶ История", "history")],
        [btn("‹ Контент", "a:g:bc")],
    ]
    hint = "Нажмите на номер страницы для быстрого перехода." if last else "Выберите пункт для предпросмотра."
    if not keys:
        hint = "Совпадений нет. Измените запрос или область поиска."
    detail = "Одинаковые строки меняются вместе." if kind == "t" else "У отдельной кнопки приоритет над заменой значка."
    await output(
        f"<b>{TITLES[kind]}</b> · {title}\nНайдено {len(keys)} · {hint}\n{detail}",
        rows,
    )


@router.callback_query(F.data.startswith("ux:"))
async def click(cb, state, ctx):
    if not private_admin(cb, ctx):
        return await cb.answer("Нет доступа")
    action = cb.data[3:]
    d = (await state.get_data()).get("studio")
    if action in ("b", "t"):
        d = dict(scope="all", kind=action, page=0, q="")
        action = "list"
    if not d:
        return await cb.answer("Откройте раздел заново")
    await cb.answer()
    await draw(cb, state, ctx, d, action)


@router.message(Form.input, F.text)
async def typed(message, state, ctx):
    if not private_admin(message, ctx):
        return
    d = (await state.get_data())["studio"]
    val = message.text.strip()
    if d["mode"] == "jump":
        if not (val.isdecimal() and len(val) < 6 and 1 <= int(val) <= d["pages"]):
            return await message.answer(f"Введите число от 1 до {d['pages']}.")
        d["page"] = int(val) - 1
    elif d["mode"] == "id":
        row = ctx.db.bot(int(val)) if val.isdecimal() and len(val) < 19 else None
        if not row or row["deleted"]:
            return await message.answer("Бот не найден. Проверьте номер.")
        d.update(scope="id" + str(row["id"]), template=row["template"], q="", page=0)
    elif d["mode"] == "search":
        d.update(q=val[:70], page=0)
    else:
        try:
            d.update(value=rich_input(message, d["kind"]))
        except ValueError:
            return await message.answer(
                "Проверьте длину текста и оформление переменной." if d["kind"] == "t" else "Пришлите один эмодзи без подписи."
            )
        return await draw(message, state, ctx, d, "preview")
    await draw(message, state, ctx, d, "list")
