"""Admin-only source setup. Candidate secrets live only in bounded, expiring RAM."""
from __future__ import annotations

import html
import json
import re
import secrets
import time
from dataclasses import dataclass, field

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from creator.integrations import ensure_services
from creator.keyboards import btn, ikb, url_btn
from creator.services import Ctx
from creator.sponsor_sources import MODES, SourceError, SourceStore, account, default_mode, validate_key

router = Router(name='sponsor_sources')
NETWORKS = {'tg': ('tgrass', 'TGrass'), 'pf': ('piarflow', 'PiarFlow')}
TTL, CAP = 600, 128


class SourceEdit(StatesGroup):
    account = State()
    account_confirm = State()
    key = State()
    confirm = State()
    delete = State()


@dataclass
class Pending:
    code: str
    nonce: str
    revision: str
    expires: float
    key: str = field(default='', repr=False)


def private_admin(event, ctx: Ctx) -> bool:
    message = event.message if isinstance(event, CallbackQuery) else event
    return (isinstance(message, Message) and event.from_user is not None
            and message.chat.type == 'private' and message.chat.id == event.from_user.id
            and ctx.is_admin(event.from_user.id))


def cleanup(ctx: Ctx) -> None:
    for uid, pending in list(ctx.source_inputs.items()):
        if not isinstance(pending, Pending) or pending.expires <= time.monotonic():
            ctx.source_inputs.pop(uid, None)
    while len(ctx.source_inputs) >= CAP:
        ctx.source_inputs.pop(next(iter(ctx.source_inputs)))


def screen(ctx: Ctx, code: str):
    from creator.integration_keys import value

    provider, title = NETWORKS[code]
    store = SourceStore(ctx.cfg, provider)
    try:
        origin = store.resolve().origin
    except SourceError:
        origin = 'error'
    labels = {'env': 'задан на сервере', 'manual': 'сохранён в админке',
              'auto': 'сохранён ранее', 'unset': 'не задан', 'error': 'ошибка чтения'}
    key_id = "tgrass_factory" if code == "tg" else "piarflow"
    factory = bool(value(ctx.cfg, key_id))
    mode = default_mode(ctx.db, provider)
    ready = factory
    text = (f"📡 <b>{title} · допзаработок</b>\n\n"
            f"Ключ фабрики — {'сохранён' if factory else 'не задан'}\n"
            f"Ключ трансляции — {labels[origin]}\n")
    rows = []
    if code == "tg":
        uid, name = account(ctx)
        ready = bool(uid and factory)
        text += f"Кабинет TGrass — {uid or 'укажите ID'} {html.escape('@' + name) if name else ''}\n"
        docs, link = "https://tgrass.space/integration", "https://t.me/tgrass_support_bot"
        help_text = ("1. Запросите в поддержке TGrass токен фабрики <code>BOT_MARKET_TOKEN</code>.\n"
                     "2. Нажмите «Ключ фабрики» и сохраните токен.\n"
                     "3. Проверьте ID и логин владельца кабинета. В сеть уйдут эти данные и имя дочернего бота.")
    else:
        docs, link = "https://piarflow.com/api-docs", "https://t.me/PiarFlowBot"
        help_text = ("1. В @PiarFlowBot откройте «Личный кабинет» → «Интеграция API».\n"
                     "2. Скопируйте <b>API token аккаунта</b> и сохраните через «Ключ фабрики».\n"
                     "3. Проверьте доступ. При регистрации PiarFlow получит токен дочернего бота "
                     "и добавит его в кабинет владельца ключа.")
    text += (f"Новые заявки — <b>{MODES[mode]}</b>\n\n<b>Как подключить фабрику</b>\n" + help_text +
             "\n\n<b>Фабрика</b> регистрирует бота отдельно. При ошибке заявка остаётся в очереди.\n"
             "<b>Трансляция</b> показывает задания по ключу бота Креатора. "
             "Для неё сохраните ключ этого бота из раздела продажи трафика сети.\n"
             "<b>Авто</b> пробует фабрику, затем трансляцию. Если ключа трансляции нет, "
             "может зарегистрировать сам Креатор в сети.\n\n"
             "Выберите режим по умолчанию или укажите его в заявке. Действующие подключения сохранятся. "
             "Сохранённый ключ сам по себе не подтверждает доступ.")
    if code == "pf":
        text += " При авторегистрации Креатора PiarFlow получает и его токен."
    elif factory:
        text += " TGrass подтверждает токен только при регистрации."
    rows.append([url_btn("Поддержка TGrass" if code == "tg" else "Открыть PiarFlow", link),
                 url_btn("Документация", docs)])
    rows.append([btn('🏭 Ключ фабрики', f'ik:v:{key_id}'), btn('📡 Ключ трансляции', f'ik:v:{provider}_hub')])
    if code == 'tg':
        rows.append([btn("👤 Кабинет TGrass", "src:tg:owner")])
    elif factory:
        rows.append([btn("Проверить доступ к фабрике", "src:pf:probe")])
    rows.append([btn(("✓ " if k == mode else "") + label, f"src:{code}:mode:{k}") for k, label in MODES.items()])
    if mode == "factory" and not ready:
        text += "\n⚠️ Заполните данные фабрики."
    if mode == "relay" and origin not in ("manual", "auto", "env"):
        text += "\n⚠️ Нужен ключ трансляции."
    if getattr(ctx, provider, None) is not None:
        rows.append([btn("📥 Заявки", f"a:{code}l:pending"), btn("📊 Боты и доход", f"a:{code}")])
    rows.append([btn("Награда", f"a:price:{provider.upper()}_REWARD"),
                 btn("Мин. аудитория", f"a:price:{provider.upper()}_MIN_USERS")])
    rows.append([btn("Приём заявок", f"cf:detail:{provider}.all"), btn('⬅️ К источникам', 'src:home')])
    return text, ikb(*rows)


@router.message(SourceEdit.account)
async def set_account(message: Message, state: FSMContext, ctx: Ctx):
    if not private_admin(message, ctx):
        return
    raw = (message.text or "").strip()
    match = re.fullmatch(r"([1-9][0-9]{0,15})(?:\s+@?([A-Za-z][A-Za-z0-9_]{3,31}))?", raw)
    if not match or int(match[1]) >= 2**52:
        await message.answer("Введите числовой ID и логин, например 123456789 @username. Для отмены — /cancel.")
        return
    await confirm_account(message, state, int(match[1]), match[2] or "")


async def confirm_account(message, state, uid, name):
    nonce = secrets.token_hex(6)
    await state.set_state(SourceEdit.account_confirm)
    await state.set_data(dict(uid=uid, name=name, token=nonce, expires=time.monotonic()+TTL))
    await message.answer(f"Новые регистрации TGrass будут привязаны к ID {uid} "
                         f"{html.escape('@'+name) if name else '(без логина)'}. Сохранить?",
                         reply_markup=ikb([btn("Сохранить", "src:tg:bind:"+nonce)],
                                          [btn("Отмена", "src:tg:view")]))


async def edit(cb: CallbackQuery, text: str, kb) -> None:
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramAPIError:
        pass  # No exception/provider details or candidate secret in logs/fallback messages.


async def discard(state: FSMContext, ctx: Ctx, uid: int) -> None:
    ctx.source_inputs.pop(uid, None)
    await state.clear()


@router.callback_query(F.data.startswith('src:'))
async def callbacks(cb: CallbackQuery, state: FSMContext, ctx: Ctx) -> None:
    if not private_admin(cb, ctx):
        await cb.answer('Недоступно', show_alert=True)
        return
    current = await state.get_state()
    ours = {item.state for item in SourceEdit.__all_states__}
    if current is not None and current not in ours:
        await cb.answer('Завершите текущий ввод или используйте /cancel', show_alert=True)
        return
    uid = cb.from_user.id
    data = (cb.data or '').split(':')
    if cb.data == "src:setup":
        await discard(state, ctx, uid)
        contact = ctx.db.kv_get("support_admin") or ctx.cfg.admin_url
        gate = ctx.db.kv_get("gate_enabled") == "1"
        text = ("🧭 <b>Первый запуск Креатора</b>\n\n"
                "1. Укажите, куда пользователям писать за помощью. "
                f"Контакт поддержки {'указан' if contact else 'пока пуст'}.\n"
                "2. Выберите доступные шаблоны, проверьте цены и бесплатные дни хостинга.\n"
                "3. Для приёма платежей добавьте ключ LavePay. "
                f"Ключ {'сохранён' if ctx.cfg.lavepay_enabled else 'пока не задан'}.\n"
                f"4. Подписка для входа в Креатор {'включена' if gate else 'выключена'}. "
                "Каждый дочерний бот настраивается отдельно через его /admin.\n"
                "5. Для допзаработка выберите сеть, укажите ключ и ставку.\n")
        for provider, title in NETWORKS.values():
            present = getattr(ctx.cfg, provider + "_enabled")
            label = MODES[default_mode(ctx.db, provider)] if present else "нет ключа"
            text += f"• {title} — {label}\n"
        text += ("\nНаличие ключей не гарантирует выдачу заданий. Проверьте диагностику и пройдите "
                 "путь обычного пользователя с другого аккаунта. Владельцу проверка подписки не показывается.")
        await edit(cb, text, ikb([btn("1. Контакты", "a:set:contacts")],
                                 [btn("2. Шаблоны", "cf:home"), btn("Тарифы", "a:prices")],
                                 [btn("3. Платежи", "ik:v:lavepay"), btn("4. Подписка", "a:set:gate")],
                                 [btn("5. Фабрики и трансляция", "src:home")],
                                 [btn("Диагностика", "a:diag:providers"), btn("⬅️ Настройки", "a:g:settings")]))
        await cb.answer()
        return
    if cb.data == 'src:home':
        await discard(state, ctx, uid)
        await edit(cb, '🏭 <b>Фабрики и трансляция</b>\n\nВыберите сеть, настройте ключи и способ подключения. '
                   'Владелец дочернего бота подаёт заявку в «Доп заработок». Вы решаете, как её подключить. '
                   'Ставки и минимальная аудитория настраиваются отдельно для каждой сети.',
                   ikb([btn('TGrass', 'src:tg:view'), btn('PiarFlow', 'src:pf:view')],
                       [btn('Условия для шаблонов', 'cf:home'), btn('Диагностика', 'a:diag:providers')],
                       [btn('⬅️ Настройки', 'a:g:settings')]))
        await cb.answer()
        return
    if len(data) not in (3, 4) or data[1] not in NETWORKS:
        await cb.answer('Кнопка устарела', show_alert=True)
        return
    code, action = data[1:3]
    provider, title = NETWORKS[code]
    store = SourceStore(ctx.cfg, provider)
    if current and action not in ("view", "back", "save", "drop", "bind", "mine", "edit", "remove"):
        await cb.answer("Завершите ввод или нажмите /cancel", show_alert=True)
        return
    if code == "tg" and action == "owner":
        await state.set_state(SourceEdit.account)
        await edit(cb, "Укажите владельца кабинета TGrass. Для своего аккаунта нажмите кнопку ниже. "
                   "Для другого пришлите ID и логин одним сообщением, например <code>123456789 @username</code>. "
                   "Настройка в админке заменит исходный ID для новых регистраций.",
                   ikb([btn("Мой Telegram", "src:tg:mine")], [btn("Отмена", "src:tg:view")]))
    elif code == "tg" and action == "mine" and current == SourceEdit.account.state:
        await confirm_account(cb.message, state, uid, cb.from_user.username or "")
    elif code == "tg" and action == "bind" and len(data) == 4:
        info = await state.get_data()
        if (current != SourceEdit.account_confirm.state or info.get("token") != data[3]
                or info.get("expires", 0) <= time.monotonic()):
            await cb.answer("Подтверждение устарело", show_alert=True)
            return
        ctx.db.kv_set("sponsors:account:tgrass", json.dumps([info["uid"], info["name"]]))
        ctx.db.log_admin(uid, "factory_account", target=provider)
        await discard(state, ctx, uid)
        await edit(cb, *screen(ctx, code))
    elif action == "mode" and len(data) == 4 and data[3] in MODES:
        ctx.db.kv_set(f"sponsors:mode:{provider}", data[3])
        ctx.db.log_admin(uid, "sponsors_mode", target=f"{provider}:{data[3]}")
        await edit(cb, *screen(ctx, code))
        await cb.answer("Режим для новых заявок — " + MODES[data[3]])
        return
    elif code == "pf" and action == "probe":
        from creator.integration_keys import value
        from creator.piarflow import PiarFlowClient
        token = value(ctx.cfg, "piarflow")
        if not token:
            await cb.answer("Сначала сохраните ключ фабрики", show_alert=True)
            return
        await cb.answer("Проверяю доступ…")
        client = PiarFlowClient(token, ctx.cfg.piarflow_base_url, timeout=8)
        try:
            result = await client.bots(limit=1)
            ok = isinstance(result, dict) and isinstance(result.get("bots"), list)
        except Exception:
            ok = False
        finally:
            await client.close()
        await cb.message.answer("✅ Доступ к списку ботов PiarFlow подтверждён." if ok else
                                "Доступ не подтверждён. Проверьте токен аккаунта и повторите позже.")
        return
    elif len(data) == 3 and action in ('view', 'back'):
        await discard(state, ctx, uid)
        text, kb = screen(ctx, code)
        await edit(cb, text, kb)
    elif len(data) == 3 and action in ('edit', 'remove'):
        if store.env_key:
            await cb.answer('Ключ задан на сервере; изменение через бот недоступно', show_alert=True)
            return
        try:
            revision = store.revision()
        except SourceError:
            await cb.answer('Настройка недоступна; проверьте права файла', show_alert=True)
            return
        cleanup(ctx)
        nonce = secrets.token_hex(8)
        ctx.source_inputs[uid] = Pending(code, nonce, revision, time.monotonic() + TTL)
        await state.set_state(SourceEdit.key if action == 'edit' else SourceEdit.delete)
        await state.set_data({'source_nonce': nonce, 'source_code': code})
        if action == 'edit':
            text = (f'🔑 <b>{title}: ключ источника</b>\n\n'
                    'Telegram-чат не является хранилищем секретов и не имеет сквозного шифрования. '
                    'Сообщение попробуем удалить, но гарантировать удаление нельзя. '
                    'Введите API key источника, не токен Telegram-бота. '
                    'Ключ не проверяется у провайдера. Затем потребуется подтверждение сохранения.')
            kb = ikb([btn('⬅️ Отмена', f'src:{code}:back')])
        else:
            text = ('Удалить только ручной ключ этого источника? Вернётся прежний автокэш хаба '
                    'или авторегистрация при наличии данных фабрики. Уже подключённые боты '
                    'сохранят свои ключи. Это не отключение сети и не отзыв ключа у провайдера.')
            kb = ikb([btn('🗑 Подтвердить удаление', f'src:{code}:drop:{nonce}')],
                     [btn('⬅️ Отмена', f'src:{code}:back')])
        await edit(cb, text, kb)
    elif len(data) == 4 and action in ('save', 'drop'):
        cleanup(ctx)
        pending = ctx.source_inputs.get(uid)
        values = await state.get_data()
        expected = SourceEdit.confirm.state if action == 'save' else SourceEdit.delete.state
        # Last awaited state read immediately precedes synchronous CAS/write.
        current = await state.get_state()
        if (current != expected or not isinstance(pending, Pending) or pending.code != code
                or pending.nonce != data[3] or values.get('source_nonce') != data[3]
                or values.get('source_code') != code or not ctx.is_admin(uid)):
            await cb.answer('Подтверждение устарело; откройте источник заново', show_alert=True)
            return
        try:
            if action == 'save':
                store.save(pending.key, pending.revision)
            else:
                store.remove(pending.revision)
        except SourceError:
            await discard(state, ctx, uid)
            await edit(cb, 'Изменение не выполнено: настройка изменилась или недоступна. '
                       'Откройте источник заново. Ключ в ответе не показывается.',
                       ikb([btn('⬅️ К источнику', f'src:{code}:view')]))
            await cb.answer()
            return
        ensure_services(ctx)  # No network, sync, child writes or provider registration.
        await discard(state, ctx, uid)
        text, kb = screen(ctx, code)
        await edit(cb, '✅ Настройка сохранена. Это не проверка провайдера.\n\n' + text, kb)
    else:
        await cb.answer('Кнопка устарела', show_alert=True)
        return
    await cb.answer()


@router.message(SourceEdit.key)
async def key_input(message: Message, state: FSMContext, ctx: Ctx) -> None:
    # Delete before validation; do not echo even invalid, expired or revoked-admin input.
    if message.from_user is not None and message.chat.type == 'private' and message.chat.id == message.from_user.id:
        try:
            await message.delete()
        except TelegramAPIError:
            pass
    if not private_admin(message, ctx):
        return
    cleanup(ctx)
    pending = ctx.source_inputs.get(message.from_user.id)
    values = await state.get_data()
    if (await state.get_state() != SourceEdit.key.state or not isinstance(pending, Pending)
            or values.get('source_nonce') != pending.nonce or not ctx.is_admin(message.from_user.id)):
        return
    try:
        key = validate_key(message.text)
    except SourceError:
        await message.answer('Неверный формат ключа источника. Введите API key без пробелов '
                             'или отмените ввод командой /cancel.')
        return
    pending.key = key
    await state.set_state(SourceEdit.confirm)
    await message.answer('Сохранить ключ источника? Он применяется при следующих одобрениях '
                         'и повторном включении отключённых relay-ботов. Уже подключённые '
                         'боты не изменятся. Проверка провайдера не выполняется.',
                         reply_markup=ikb([btn('💾 Сохранить', f'src:{pending.code}:save:{pending.nonce}')],
                                          [btn('⬅️ Отмена', f'src:{pending.code}:back')]))


@router.message(SourceEdit.confirm)
@router.message(SourceEdit.delete)
async def extra_input(message: Message, ctx: Ctx) -> None:
    if message.from_user is None or message.chat.type != 'private' or message.chat.id != message.from_user.id:
        return
    try:
        await message.delete()
    except TelegramAPIError:
        pass
    if private_admin(message, ctx):
        await message.answer('Используйте кнопку подтверждения или /cancel. Новое значение не сохранено.')
