"""Owner-only required channel wizard. No sponsor/payment actions."""
from __future__ import annotations

import asyncio
import hashlib
import html
import re
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.exceptions import TelegramRetryAfter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    KeyboardButton,
    KeyboardButtonRequestChat,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from child.files import invalidate_subscription, settings_pair, strict_settings, write_settings_pair
from child.subscription import INVITE_URL, join_url, parse_channel, temporary_error, validate_channel
from creator.handlers.access import own_private_chat
from creator.keyboards import btn, ikb
from creator.services import Ctx

router = Router(name='subscription-wizard')


class Wizard(StatesGroup):
    active = State()


@dataclass
class Checks:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    retry_at: float = 0


@asynccontextmanager
async def child_client(ctx: Ctx, row):
    child = Bot(row['token'], session=AiohttpSession(timeout=10))
    try:
        yield child
    finally:
        await child.session.close()


def fingerprint(row) -> str:
    return hashlib.sha256(str(row['token']).encode()).hexdigest()


def owned(ctx, bot_id, uid):
    row = ctx.db.bot(bot_id)
    if not row or row['owner_id'] != uid:
        raise ValueError('Not owner')
    return row


def data_valid(data, bot_id, uid, nonce=None):
    return (data.get('bot_id') == bot_id and data.get('user_id') == uid
            and data.get('expires', 0) > time.monotonic()
            and (nonce is None or secrets.compare_digest(str(data.get('nonce', '')), nonce)))


def kb(data, *actions):
    rows = [[btn(label, f"sub:{data['bot_id']}:{action}:{data['nonce']}")] for label, action in actions]
    if data['stage'] == 'status':
        rows.append([btn('⬅️ К настройкам бота', f"b:{data['bot_id']}:set")])
    else:
        rows.append([btn('❌ Отмена', f"sub:{data['bot_id']}:open")])
    return ikb(*rows)


async def reply(target, text, markup=None):
    message = target.message if isinstance(target, CallbackQuery) else target
    await message.answer(text, reply_markup=markup, disable_web_page_preview=True)


async def screen(target, state: FSMContext, ctx: Ctx, bot_id: int, notice: str = ''):
    if not own_private_chat(target):
        return
    uid = target.from_user.id
    try:
        row = owned(ctx, bot_id, uid)
        pair = settings_pair(strict_settings(ctx.sup.bot_dir(bot_id)))
    except (ValueError, OSError):
        await state.clear()
        await reply(target, 'Бот не найден или настройки недоступны.')
        return
    await state.clear()
    data = dict(bot_id=bot_id, user_id=uid, nonce=secrets.token_hex(6), expires=time.monotonic() + 900,
                stage='status', expected=pair, identity=fingerprint(row))
    await state.set_state(Wizard.active)
    await state.set_data(data)
    text = '🔒 <b>Обязательная подписка</b>\n'
    status = 'не перепроверена'
    if notice.startswith('✅'):
        status = 'права проверены'
    elif notice.startswith('❌'):
        status = 'ошибка доступа'
    elif notice.startswith('⏳'):
        status = 'проверка временно недоступна'
    text += (f'Настроена ({status}).\nКанал или группа: <code>' + html.escape(pair[0])
             + '</code>\nСсылка: ' + html.escape(pair[1])) if pair[0] else 'Выключена. Выберите канал или группу.'
    if notice:
        text += '\n\n' + notice
    actions = [('Изменить' if pair[0] else 'Добавить канал или группу', 'begin')]
    if pair[0]:
        actions += [('Проверить права', 'recheck'), ('Отключить', 'disable')]
    await reply(target, text, kb(data, *actions))


async def current(state, ctx, bot_id, uid, nonce=None):
    data = await state.get_data()
    row = owned(ctx, bot_id, uid)
    if not data_valid(data, bot_id, uid, nonce) or fingerprint(row) != data.get('identity'):
        raise ValueError('Stale wizard')
    return data, row


async def checked(ctx, row, target):
    checks = ctx.subscription_checks.setdefault(row['id'], Checks())
    if checks.lock.locked() or checks.retry_at > time.monotonic():
        raise RuntimeError('Check not available')
    async with checks.lock:
        try:
            async with child_client(ctx, row) as child:
                return await validate_channel(child, target)
        except Exception as exc:
            if isinstance(exc, TelegramRetryAfter):
                checks.retry_at = time.monotonic() + exc.retry_after
            elif temporary_error(exc):
                checks.retry_at = time.monotonic() + 2
            raise


def check_error(exc):
    if temporary_error(exc) or isinstance(exc, RuntimeError):
        return '⏳ Проверка временно недоступна. Повторите позже; настройки не изменены.'
    return ('❌ Не удалось проверить чат. Назначьте именно дочернего бота администратором '
            'канала или группы и проверьте ID. Прежние настройки сохранены.')


async def channel_step(target, state, data, row):
    data.pop('invite', None)
    data.update(stage='channel', nonce=secrets.token_hex(6))
    await state.set_data(data)
    username = html.escape(row["username"] or "дочернего бота")
    await reply(target, f'Шаг 1/3 · <b>Выберите канал или группу</b>\n\n'
                f'Добавьте @{username} в администраторы. Затем выберите чат кнопкой ниже '
                'или отправьте @username, ссылку t.me, ID или пересланный пост канала.\n\n'
                'Для закрытой группы без username нажмите «Выбрать в Telegram». '
                'Можно также прислать ссылку на сообщение вида t.me/c/… или ID и ссылку-приглашение.',
                kb(data, ('📲 Выбрать в Telegram', 'pick')))


def picker(data):
    data['pick'] = secrets.randbelow(2**30)
    buttons = [KeyboardButton(text=name, request_chat=KeyboardButtonRequestChat(
        request_id=data["pick"] + i, chat_is_channel=(i == 0)))
        for i, name in enumerate(("📢 Канал", "💬 Группа"))]
    return ReplyKeyboardMarkup(keyboard=[buttons, [KeyboardButton(text="/cancel")]],
                               resize_keyboard=True, one_time_keyboard=True)


def link_kb(data):
    return kb(data, ('🔗 Создать приглашение', 'generate'), ('Выбрать другой чат', 'begin'))


async def generate(cb, state, ctx, data, row):
    # Explicit action only. Never replace the primary invite or grant outsiders invite access.
    data.update(stage="creating", nonce=secrets.token_hex(6))
    await state.set_data(data)
    try:
        async with child_client(ctx, row) as child:
            chat = await validate_channel(child, int(data["channel"]))
            member = await child.get_chat_member(chat.id, cb.from_user.id)
            if member.status != "creator" and not (
                member.status == "administrator" and getattr(member, "can_invite_users", False)
            ):
                raise ValueError("Missing permission")
            await current(state, ctx, row["id"], cb.from_user.id, data["nonce"])
            invite = await child.create_chat_invite_link(chat.id, name="Обязательная подписка")
            data["url"] = join_url(invite.invite_link, None)
    except Exception:
        try:
            await current(state, ctx, row["id"], cb.from_user.id, data["nonce"])
        except ValueError:
            return
        data.update(stage="link")
        await state.set_data(data)
        await reply(cb, "Не удалось создать приглашение. Проверьте право приглашать участников у себя и бота "
                    "или пришлите готовую ссылку.", link_kb(data))
        return
    try:
        await current(state, ctx, row["id"], cb.from_user.id, data["nonce"])
    except ValueError:
        return
    data.update(stage="confirm")
    await state.set_data(data)
    await summary(cb, data)


async def summary(target, data):
    text = ('Шаг 3/3. <b>Проверьте настройки</b>\n'
            f"{data['kind']}: {html.escape(data['title'])} (<code>{data['channel']}</code>)\n"
            f"Ссылка: {html.escape(data['url'])}\n")
    if not data['username']:
        text += ('⚠️ Подтверждая сохранение, вы подтверждаете, что invite-ссылка ведёт именно '
                 'в выбранный чат. Проверьте ссылку перед сохранением. '
                 'Заявка на вступление не равна подписке до одобрения.\n')
    await reply(target, text, kb(data, ('✅ Сохранить', 'save'), ('Другая ссылка', 'url'),
                                ('Другой чат', 'begin')))


@router.callback_query(F.data.startswith('sub:'))
async def action(cb: CallbackQuery, state: FSMContext, ctx: Ctx):
    if not own_private_chat(cb):
        await cb.answer("Откройте личный чат с Креатором", show_alert=True)
        return
    try:
        parts = cb.data.split(':')
        bot_id = int(parts[1])
        command = parts[2]
        owned(ctx, bot_id, cb.from_user.id)
        if command == 'open':
            if (await state.get_data()).get("pick") is not None:
                await reply(cb, "Выбор чата закрыт.", ReplyKeyboardRemove())
            await screen(cb, state, ctx, bot_id)
            await cb.answer()
            return
        if len(parts) != 4:
            raise ValueError('Missing nonce')
        data, row = await current(state, ctx, bot_id, cb.from_user.id, parts[3])
    except (ValueError, IndexError):
        await cb.answer('Действие устарело или бот не найден. Откройте настройки заново.', show_alert=True)
        return

    # Acknowledge before child API work: callbacks may expire during network timeouts.
    await cb.answer()
    if command == 'begin' and data['stage'] in {'status', 'confirm', 'channel', 'link', 'check'}:
        await channel_step(cb, state, data, row)
    elif command == "pick" and data["stage"] == "channel":
        markup = picker(data)
        await state.set_data(data)
        await reply(cb, "Выберите канал или группу на клавиатуре Telegram. Для отмены — /cancel.", markup)
    elif command == "generate" and data["stage"] == "link" and not data["username"]:
        await generate(cb, state, ctx, data, row)
    elif command == 'url' and data['stage'] == 'confirm':
        data.update(stage='link', nonce=secrets.token_hex(6))
        await state.set_data(data)
        await reply(cb, 'Пришлите публичную ссылку выбранного чата.' if data['username'] else
                    'Отправьте приглашение https://t.me/+… или https://t.me/joinchat/…',
                    kb(data) if data['username'] else link_kb(data))
    elif command == 'retry' and data['stage'] == 'check':
        await accept_channel(cb, state, ctx, data, row, data['target'])
    elif command == 'disable' and data['stage'] == 'status':
        data['stage'] = 'disable'
        await state.set_data(data)
        await reply(cb, 'Отключить обязательную подписку?', kb(data, ('Да, отключить', 'disable_ok')))
    elif command == 'disable_ok' and data['stage'] == 'disable':
        try:
            commit_pair(ctx, row, data, '', '')
        except (ValueError, OSError):
            await reply(cb, 'Не сохранено: настройки или владелец изменились либо файл недоступен.')
        else:
            await screen(cb, state, ctx, bot_id, '✅ Обязательная подписка отключена.')
    elif command == 'recheck' and data['stage'] == 'status':
        if not data['expected'][0]:
            await reply(cb, 'Подписка выключена')
            return
        try:
            # Invalidate before API. A failed check must not retain known positive caches.
            with ctx.db.owned_bot(bot_id, cb.from_user.id):
                invalidate_subscription(ctx.sup.bot_dir(bot_id))
            chat = await checked(ctx, row, parse_channel(data['expected'][0]))
            await current(state, ctx, bot_id, cb.from_user.id, data['nonce'])
            now_pair = settings_pair(strict_settings(ctx.sup.bot_dir(bot_id)))
            if tuple(data['expected']) != now_pair:
                raise ValueError('Settings changed')
            try:
                join_url(data['expected'][1], chat.username)
            except ValueError:
                notice = '⚠️ Права доступны, но ссылка/публичность изменились. Откройте мастер.'
            else:
                notice = '✅ Чат доступен, дочерний бот — администратор. Назначение приватной ссылки не проверяется.'
        except Exception as exc:
            notice = check_error(exc)
        # screen rechecks ownership, never restores another session's draft after await.
        try:
            await current(state, ctx, bot_id, cb.from_user.id, data['nonce'])
        except ValueError:
            await reply(cb, 'Действие устарело')
            return
        await screen(cb, state, ctx, bot_id, notice)
    elif command == 'save' and data['stage'] == 'confirm':
        try:
            chat = await checked(ctx, row, int(data['channel']))
            await current(state, ctx, bot_id, cb.from_user.id, data['nonce'])
            if str(chat.id) != data['channel'] or (chat.username or '') != data['username']:
                await reply(cb, 'Адрес чата изменился. Выберите его заново.',
                            kb(data, ('Другой чат', 'begin')))
            else:
                url = join_url(data['url'], chat.username)
                commit_pair(ctx, row, data, str(chat.id), url)
                notice = '✅ Подписка включена. ' + html.escape(chat.title or 'Канал') + '.'
                await screen(cb, state, ctx, bot_id, notice)
        except (ValueError, OSError):
            await reply(cb, 'Не сохранено: проверьте права, настройки и владение; при конфликте откройте мастер заново.')
        except Exception as exc:
            await reply(cb, check_error(exc), kb(data, ('Повторить сохранение', 'save')))
    else:
        await reply(cb, 'Действие устарело')
        return


def commit_pair(ctx, row, data, channel, url):
    # No await inside the DB ownership lock; transfer/delete use this same RLock.
    with ctx.db.owned_bot(row['id'], data['user_id']) as latest:
        if fingerprint(latest) != data['identity']:
            raise ValueError('Child identity changed')
        write_settings_pair(ctx.sup.bot_dir(row['id']), expected=tuple(data['expected']), channel=channel, url=url)


async def accept_channel(target, state, ctx, data, row, channel):
    data.update(stage='check', target=channel)
    await state.set_data(data)
    await reply(target, 'Шаг 2/3 · Проверяю права дочернего бота…')
    try:
        chat = await checked(ctx, row, channel)
        await current(state, ctx, row['id'], data['user_id'], data['nonce'])
    except Exception as exc:
        # Never overwrite FSM or publish a stale result after cancel/transfer.
        try:
            await current(state, ctx, row['id'], data['user_id'], data['nonce'])
        except ValueError:
            return
        await reply(target, check_error(exc), kb(data, ('Повторить', 'retry'), ('Другой чат', 'begin')))
        return
    kind = 'Канал' if chat.type == 'channel' else 'Группа'
    data.update(channel=str(chat.id), username=chat.username or '', title=chat.title or kind, kind=kind)
    if chat.username:
        data.update(url=join_url('@' + chat.username, chat.username), stage='confirm')
        await state.set_data(data)
        await summary(target, data)
    elif data.get("invite"):
        data.update(url=data.pop("invite"), stage="confirm", nonce=secrets.token_hex(6))
        await state.set_data(data)
        await summary(target, data)
    else:
        data.update(stage='link', nonce=secrets.token_hex(6))
        await state.set_data(data)
        await reply(target, f'🔒 {html.escape(data["title"])} · закрытый чат.\n'
                    'Пришлите приглашение https://t.me/+… или https://t.me/joinchat/…\n'
                    'Можно создать отдельную ссылку. Для этого вам и боту нужно право приглашать участников. '
                    'Ссылка создаётся сразу и останется активной даже при отмене.', link_kb(data))


def identify(message, data):
    shared = message.chat_shared
    if shared:
        if 'pick' not in data or shared.request_id not in {data['pick'], data['pick'] + 1}:
            raise ValueError("Expired picker")
        return shared.chat_id
    origin = message.forward_origin
    if origin and origin.type == 'channel':
        return origin.chat.id
    if origin and origin.type == 'chat':
        return origin.sender_chat.id
    raw = (message.text or '').strip()
    if raw.startswith("t.me/"):
        raw = "https://" + raw
    match = re.fullmatch(r"https://t[.]me/c/([1-9][0-9]{0,12})/[0-9]+(?:/[0-9]+)?", raw)
    if match:
        return -1000000000000 - int(match[1])
    parts = raw.split()
    if len(parts) == 2 and re.fullmatch(r"-[1-9][0-9]{0,15}", parts[0]):
        data["invite"] = join_url(parts[1], None)
        return int(parts[0])
    if INVITE_URL.fullmatch(raw):
        data["invite"] = raw
        return None
    return parse_channel(raw)


@router.message(Wizard.active)
async def value(message: Message, state: FSMContext, ctx: Ctx):
    if not own_private_chat(message):
        return
    data = await state.get_data()
    try:
        data, row = await current(state, ctx, data.get('bot_id'), message.from_user.id)
    except (ValueError, TypeError):
        await state.clear()
        await message.answer('Мастер устарел или бот не найден. Откройте настройки заново.')
        return
    if data['stage'] == 'channel':
        try:
            channel = identify(message, data)
        except ValueError:
            await reply(message, 'Не удалось определить чат. Выберите его в Telegram или пришлите '
                        '@username либо числовой ID.', kb(data, ('📲 Выбрать в Telegram', 'pick')))
            return
        if channel is None:
            await state.set_data(data)
            await reply(message, 'Приглашение принято. Telegram не сообщает ID по ссылке. Выберите этот же чат '
                        'или пришлите его числовой ID для проверки участия.', kb(data, ('📲 Выбрать в Telegram', 'pick')))
            return
        if data.pop("pick", None) is not None:
            await reply(message, 'Чат выбран.', ReplyKeyboardRemove())
        await accept_channel(message, state, ctx, data, row, channel)
    elif data['stage'] == 'link':
        try:
            raw = (message.text or '').strip()
            data['url'] = join_url('https://' + raw if raw.startswith('t.me/') else raw, data['username'] or None)
        except ValueError:
            await message.answer('Некорректная ссылка: нужен URL выбранного публичного канала '
                                 'или приватный https://t.me/+token / https://t.me/joinchat/token.')
            return
        data['stage'] = 'confirm'
        await state.set_data(data)
        await summary(message, data)
