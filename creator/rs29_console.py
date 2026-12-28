"""Personal Telethon client for a server the owner controls. Requires a private terminal, never an HTTP handler."""

import asyncio
import getpass
import json
import logging
import os
import re
import resource
import signal
import sqlite3
import sys
import threading
import warnings
from contextlib import closing, contextmanager
from pathlib import Path

from child import rs29 as pay
from child.rs27 import check
from creator import rs29 as service
from creator import rs29_mt as mt
from creator import rs29_pair as pair
from creator.config import load_config
from creator.db import DB
from creator.secretbox import box_for, encrypt


class Stopped(Exception):
    pass


@contextmanager
def existing_db(path):
    # Don't create or migrate a database from the account client.
    check(path.is_file() and not path.is_symlink())
    db = DB.__new__(DB)
    db.path = str(path)
    db._lock = threading.RLock()
    db._savepoint_counter = 0
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=3)) as c:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        db.conn = c
        yield db


def terminal():
    return sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()


def hidden(label):
    if not terminal():
        raise Stopped("Нужен личный интерактивный терминал без перенаправления ввода и вывода.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass(label + " › ")
    if not value:
        raise Stopped("Ввод отменён.")
    return value


async def link(cfg, db, row, app, reader=hidden):
    uid, bid = row["owner"], row["bot_id"]
    pair.verify_grant(db, row)
    print(f"RefStars · бот №{bid} · Telegram ID владельца {uid}")
    print("Только для вашего аккаунта на вашем сервере. Сеанс даст серверу полный доступ к Telegram.")
    print("Не вводите данные по просьбе третьих лиц. Ввод скрыт. Для отмены нажмите Ctrl+C.")
    if not app:
        aid = reader("API ID").strip()
        if not re.fullmatch("[0-9]{1,10}", aid):
            raise Stopped("Некорректный API ID.")
        aid = int(aid)
        ah = reader("API Hash").strip()
    else:
        aid, ah = app
        print("Параметры приложения получены из админки.")
    if not (0 < aid < 2**31 and re.fullmatch(r"[0-9A-Fa-f]{32}", ah)):
        raise Stopped("Проверьте API ID и API Hash.")
    phone = re.sub(r"[ ()-]", "", reader("Ваш номер телефона с + и кодом страны"))
    if not re.fullmatch(r"\+[1-9][0-9]{5,14}", phone):
        raise Stopped("Укажите телефон в международном формате.")
    pair.verify_grant(db, row)
    c = mt.make_client(aid, ah)
    stored = False

    def prompt(title):
        pair.verify_grant(db, row)
        value = reader(title)
        pair.verify_grant(db, row)
        return value

    try:
        # Standard Telethon sign-in, on this host only. No stdin arguments, files, web routes or chat callbacks.
        await c.start(
            phone=phone,
            code_callback=lambda: prompt("Код входа из Telegram").strip(),
            password=lambda: prompt("Ваш облачный пароль Telegram (2FA)"),
            max_attempts=2,
        )
        me = await asyncio.wait_for(c.get_me(), timeout=15)
        if not me or me.bot or me.id != uid:
            raise Stopped("ID аккаунта не совпадает с владельцем бота. Подключение отклонено.")
        pair.verify_grant(db, row)
        if prompt("Сохранить зашифрованную сессию для выплат? Введите ДА или YES").strip().casefold() not in ("да", "yes"):
            raise Stopped("Подключение отменено.")
        session = c.session.save()
        check(session)
        secret = encrypt(box_for(cfg.data_dir, cfg.owner_payout_key), json.dumps([bid, uid, row["epoch"], aid, ah, session]))
        with db.tx():
            pair.verify_grant(db, row)
            service.change(cfg, db, bid, uid, row["revision"], mt_secret=secret)
        stored = True
    finally:
        closed = await mt.close(c, revoke=not stored)
        if not stored and not closed:
            print("На всякий случай проверьте список «Устройства» в Telegram и завершите лишний сеанс RefStars.")
    print("Готово. В админке выберите «Обновить» → «Баланс и каталог» → «Включить подарки».")
    print("До подтверждения в админке отправка подарков выключена.")


def expired(*_):
    raise Stopped("Срок подключения истёк. Запустите подключение заново из админки.")


def main(bid):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    logging.disable(logging.CRITICAL)
    if not terminal():
        print("Подключение возможно только в личном терминале.")
        return 2
    try:
        cfg = load_config()
        check(cfg.data_dir.resolve() == Path.cwd() / "data")
        with existing_db(cfg.db_path) as db:
            row, app = pair.claim(cfg, db, bid)
            try:
                signal.signal(signal.SIGALRM, expired)
                signal.alarm(max(1, row["expires"] - pay.now()))
                asyncio.run(link(cfg, db, row, app))
            finally:
                signal.alarm(0)
                pair.release(db, row)
        return 0
    except (KeyboardInterrupt, EOFError):
        print("\nПодключение отменено.")
    except Stopped as exc:
        print(str(exc))
    except Exception as exc:
        # Never echo exception payloads, user identifiers, tokens or local paths.
        messages = {
            "ApiIdInvalidError": "Проверьте API ID и API Hash.",
            "PhoneNumberInvalidError": "Telegram отклонил формат телефона.",
            "PhoneNumberBannedError": "Telegram отклонил этот номер.",
            "FloodWaitError": "Telegram ограничил частоту попыток. Попробуйте позже.",
            "PasswordHashInvalidError": "Telegram отклонил пароль 2FA.",
            "RuntimeError": "Вход не выполнен. Проверьте код и срок его действия.",
            "ValueError": "Подключение устарело или недоступно. Выберите «Войти по коду» заново в админке.",
            "SecretBoxError": "Проверьте единый ключ шифрования службы и её локального клиента.",
        }
        print(messages.get(type(exc).__name__, "Сбой подключения. Проверьте доступ сервера к Telegram и повторите из админки."))
    return 1
