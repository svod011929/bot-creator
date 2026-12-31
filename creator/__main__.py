"""Точка входа: python -m creator [--dry-run]."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramUnauthorizedError
from aiogram.types import BotCommand

from child import templates
from child.files import write_config
from child.premium_emoji import install as install_premium_emoji
from creator.app import build_dispatcher
from creator.billing import billing_loop
from creator.child_payouts import ChildPayoutService
from creator.config import load_config
from creator.db import DB
from creator.diagnostics import alert_loop
from creator.lavepay import LavePayClient, LavePayService
from creator.services import Ctx
from creator.supervisor import Supervisor

log = logging.getLogger("creator")


def dry_run() -> int:
    """Проверка без Telegram: БД, роутеры, сборка всех шаблонов дочерних ботов."""
    from creator.rs29_mt import libraries
    libraries()
    print("[ok] автономные модули MTProto и QR")
    cfg = load_config()
    with tempfile.TemporaryDirectory() as tmp:
        cfg.data_dir = Path(tmp)
        db = DB(cfg.db_path)
        ctx = Ctx(db=db, cfg=cfg, sup=Supervisor(db, cfg))
        dp = build_dispatcher(ctx)
        print(f"[ok] конструктор: роутеров {len(dp.sub_routers)}, апдейты {dp.resolve_used_update_types()}")
        print(f"[ok] цены: { {k: ctx.price(k) for k in cfg.prices} }")
        from child.__main__ import build_dispatcher as child_dispatcher
        from child.core import ChildApp

        try:
            for t in templates.all_infos():
                d = Path(tmp) / "bots" / t.key
                write_config(d, {"token": "0:dry", "template": t.key, "owner_id": 1, "username": "dry_bot"})
                app = ChildApp(d)
                try:
                    dispatcher = child_dispatcher(app)
                    for uid in (1, 2):
                        menu = app.menu(uid).inline_keyboard
                        actions = [item.callback_data for row in menu for item in row if item.callback_data]
                        if actions.count("tc:open") != 1 or any(len(value.encode()) > 64 for value in actions):
                            raise ValueError(f"Недопустимая клавиатура {t.key}")
                    print(f"[ok] шаблон {t.button} · {len(dispatcher.sub_routers)} роутеров")
                finally:
                    app.db.conn.close()
        finally:
            db.close()
    print("[ok] токен BOT_TOKEN " + ("задан" if cfg.bot_token else "НЕ задан — для запуска заполните .env"))
    print(f"[ok] админы: {len(cfg.admin_ids)}")
    print("[ok] TGrass: " + ("настроен источник или фабрика" if cfg.tgrass_enabled else "нет настроенного источника/фабрики"))
    print("[ok] PiarFlow: " + ("настроен источник или фабрика" if cfg.piarflow_enabled else "нет настроенного источника/фабрики"))
    return 0


async def register_commands(bot, commands):
    try:
        await asyncio.wait_for(bot.set_my_commands(commands),timeout=5)
    except (TelegramAPIError,TimeoutError,asyncio.TimeoutError):
        log.warning("Telegram command registration unavailable. Continuing with existing commands.")

async def run() -> None:
    cfg = load_config()
    if not cfg.bot_token:
        raise SystemExit("BOT_TOKEN не задан. Заполните .env (см. .env.example) или запустите с --dry-run")
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    db = DB(cfg.db_path)
    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    from child.interface import Interface
    bot.session.middleware(Interface(cfg.data_dir, "creator"))
    owner = os.environ.get("CREATOR_BOT_OWNER_ID", "").strip()
    if owner.isascii() and owner.isdigit() and 0 < len(owner) <= 19:
        install_premium_emoji(bot, lambda: int(owner))
    try:
        me = await bot.get_me()
    except TelegramUnauthorizedError:
        await bot.session.close()
        raise SystemExit("BOT_TOKEN недействителен — проверьте токен в @BotFather и настройках запуска") from None

    async def notify(uid: int, text: str) -> None:
        try:
            await bot.send_message(uid, text)
        except Exception as e:  # noqa: BLE001
            log.info("notify %s failed: %s", uid, e)

    sup = Supervisor(db, cfg, notifier=notify, creator_username=me.username or "")
    ctx = Ctx(db=db, cfg=cfg, sup=sup, bot_username=me.username or "")
    lave_client = None
    tasks: list[asyncio.Task] = []
    webhook_runner = None
    unsub_runner = None
    sponsor_proxy_runner = None
    from creator.integration_keys import value
    lave_key = value(cfg, "lavepay")
    if lave_key:
        lave_client = LavePayClient(lave_key, cfg.lavepay_base_url)
        ctx.lave = LavePayService(ctx, lave_client, notify=notify, webhook_secret=cfg.lavepay_webhook_secret)
        try:
            m = await lave_client.me()
            log.info("LavePay: мерчант #%s «%s», статус %s", m.get("id"), m.get("name"), m.get("status"))
        except Exception as e:  # noqa: BLE001
            log.warning("LavePay: проверка ключа не удалась: %s", e)
        payouts = ChildPayoutService(ctx, lave_client, notify=notify)
        ctx.lave.payouts = payouts
        ctx.payouts = payouts
        tasks.append(ctx.ops.launch("lavepay", ctx.lave.poll_loop()))
        tasks.append(ctx.ops.launch("payouts", payouts.poll_loop()))
        if cfg.lavepay_webhook_port and cfg.lavepay_webhook_secret:
            webhook_runner = await ctx.lave.start_webhook(cfg.lavepay_webhook_host, cfg.lavepay_webhook_port)
            ctx.ops.listener_started("lavepay_webhook")
    if getattr(ctx, "payouts", None) is None and cfg.child_lavepay_payouts:
        payouts = ChildPayoutService(ctx, None, notify=notify)
        ctx.payouts = payouts
        tasks.append(ctx.ops.launch("payouts", payouts.poll_loop()))
    from creator.digishop_invoices import DigishopInvoiceService
    shop_invoices = DigishopInvoiceService(ctx)
    tasks.append(ctx.ops.launch("digishop", shop_invoices.poll_loop()))
    from creator.unsubscribe_webhooks import attach, send_as_child

    async def notify_strict(uid: int, text: str) -> None:
        await bot.send_message(uid, text)

    attach(ctx, notify_owner=notify, notify_child=lambda bot_id, uid, text: send_as_child(ctx, bot_id, uid, text),
           notify_owner_strict=notify_strict)
    if cfg.webhook_listen_port:
        unsub_runner = await ctx.unsub.start(cfg.webhook_listen_host, cfg.webhook_listen_port)
        ctx.ops.listener_started("unsubscribe_webhook")
    from creator.sponsor_tasks import start_proxy as start_sponsor_proxy
    from creator.sponsor_tasks import stop_proxy as stop_sponsor_proxy
    sponsor_proxy_runner = await start_sponsor_proxy(cfg, db, ctx.ops)
    ctx.ops.listener_started("sponsor")
    from creator.integrations import ensure_services, wait_and_sync
    ensure_services(ctx)
    from child.emoji_packs import monitor as emoji_monitor
    tasks.append(asyncio.create_task(emoji_monitor(bot,cfg.data_dir),name="creator:emoji-packs"))
    from creator.autoplan import monitor
    tasks.append(asyncio.create_task(monitor(ctx)))
    from creator.rs29_worker import run as refstars_payments
    tasks.append(asyncio.create_task(refstars_payments(ctx), name="creator:refstars-payments"))
    for network in ("tgrass", "piarflow"):
        tasks.append(ctx.ops.launch(network, wait_and_sync(ctx, network)))
    dp = build_dispatcher(ctx)
    commands = [BotCommand(command="start", description="Главное меню"),
                BotCommand(command="bots", description="Мои боты"),
                BotCommand(command="search", description="Найти функцию"),
                BotCommand(command="help", description="Помощь"),
                BotCommand(command="cancel", description="Отменить ввод")]
    started = await sup.start_all()
    tasks.append(ctx.ops.launch("runtime", ctx.runtime_loop()))
    log.info("Конструктор @%s запущен, поднято дочерних ботов: %s", me.username, started)
    billing = ctx.ops.launch("billing", billing_loop(ctx, notify))
    tasks.append(asyncio.create_task(alert_loop(ctx, notify_strict), name="creator:ops-alerts"))
    from creator import support_hub, support_link
    support_runner = None
    if support_hub.enabled(ctx, bot.id):
        support_hub.init(db)
        tasks.append(asyncio.create_task(support_hub.watch(ctx, bot)))
        try:
            support_runner = await support_hub.listen(db)
        except OSError:
            log.warning("Приём отчётов недоступен. Проверьте порт 18751")
    elif bot.id != support_link.HUB:
        support_link.bootstrap(ctx, bot.id)
        tasks.append(asyncio.create_task(support_link.reporter(ctx, bot)))
    miniapp_runner = None
    try:
        if cfg.miniapp_url or cfg.miniapp_port:
            from creator.handlers.gate import _is_member, _targets
            from creator.miniapp import start as start_miniapp

            async def web_gate(uid: int) -> bool:
                for target in _targets(ctx):
                    if not await _is_member(bot, target["check"], uid):
                        return False
                return True

            try:
                miniapp_runner = await start_miniapp(
                    db, cfg, web_gate, supervisor=sup, ops=ctx.ops,
                    profile=me, refresh_profile=bot.get_me,
                )
                ctx.miniapp_ready = True
                log.info("Mini App: listener started")
            except Exception:  # noqa: BLE001 - optional feature; never log URL/credentials/exception contents
                log.warning("Mini App: listener unavailable; Telegram menu remains available")
        await register_commands(bot, commands)
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types(), close_bot_session=False)
    finally:
        ctx.miniapp_ready = False
        if support_runner is not None:
            await support_runner.cleanup()
        if miniapp_runner is not None:
            await miniapp_runner.cleanup()
        billing.cancel()
        for t in tasks:
            t.cancel()
        await asyncio.gather(billing, *tasks, return_exceptions=True)
        if webhook_runner:
            await webhook_runner.cleanup()
        if unsub_runner:
            await unsub_runner.cleanup()
        await stop_sponsor_proxy(sponsor_proxy_runner, cfg)
        shop_invoices.close()
        payouts = getattr(ctx, "payouts", None) or getattr(getattr(ctx, "lave", None), "payouts", None)
        if payouts is not None:
            payouts.close()
        if lave_client:
            await lave_client.close()
        for network in ("tgrass", "piarflow"):
            service = getattr(ctx, network)
            if service is not None:
                await service.client.close()
        await sup.shutdown()
        await bot.session.close()
        db.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Конструктор Telegram-ботов")
    p.add_argument("--dry-run", action="store_true", help="самопроверка без подключения к Telegram")
    args = p.parse_args()
    cfg = load_config()
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.dry_run:
        sys.exit(dry_run())
    asyncio.run(run())


if __name__ == "__main__":
    main()
