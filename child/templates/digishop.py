"""Шаблон «Цифровой магазин»: продажа текстовых цифровых товаров с оплатой через LavePay.

Товар здесь это текст, который покупатель получает после оплаты: ключ, ссылка,
код доступа или инструкция. Загрузка файлов не поддерживается.

Дочерний процесс не получает ключ LavePay. Счёт создаёт конструктор ключом
магазина владельца (зашифрован в конструкторе), см. creator/digishop_invoices.py.
Здесь только заказы в своей базе и атомарная выдача после статуса paid.
"""
from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from child import digishop_store as store
from child.files import read_config
from child.inline_nav import entry as inline_entry
from child.lavepay_signup import lavepay_signup_link
from child.templates import Setting, TemplateInfo
from child.ui import btn, grid, ikb, screen, show, url_btn
from child.withdrawals import is_owner
from child.workspace import private_chat

log = logging.getLogger("digishop")

INFO = TemplateInfo(
    key="digishop",
    title="Цифровой магазин",
    emoji="🛍",
    price_key="PRICE_DIGISHOP",
    description="Магазин цифровых товаров с оплатой через LavePay. "
                "Товар это текст, который покупатель получает сразу после подтверждённой оплаты: "
                "ключ, ссылка, код доступа или инструкция. "
                "Оплата идёт в магазин LavePay владельца, подключённый в конструкторе.",
    settings=[
        Setting("tgrass_task_reward", "TGrass · награда (0 отключает)", 0, "float"),
        Setting("tgrass_task_budget", "TGrass · общий бюджет", 0, "float"),
        Setting("welcome", "Приветствие", "🛍 Добро пожаловать в магазин! Откройте «Каталог», выберите товар "
                "и оплатите через LavePay. После подтверждения оплаты товар придёт в этот чат."),
        Setting("currency", "Валюта", "₽"),
        Setting("min_withdraw", "Мин. вывод", 100, "float"),
        Setting("required_channel", "Обязательный канал", "", "channel"),
        Setting("channel_url", "Ссылка на канал (для приватных)", "-"),
    ],
    version=1,
    capabilities=("digital_goods", "owner_lavepay_invoices", "atomic_delivery"),
)

BTN_CATALOG = "🛒 Каталог"
BTN_MY_ORDERS = "📦 Мои покупки"
STATE_ESCAPE_TEXTS = (BTN_CATALOG, BTN_MY_ORDERS, "👤 Профиль", "💸 Вывод", "⚙️ Админка")
ADMIN_BUTTONS = [("📋 Задания", "adm:tasks"), ("🛍 Товары", "ds:a:0")]
PER_PAGE = 5
MAX_OPEN_ORDERS = 3

NOT_READY_USER = "Оплата в этом магазине пока не настроена. Загляните позже."
ORDER_GONE = "Заказ не найден."
ALREADY_DELIVERED = "Товар по этому заказу уже выдан. Он сохранён в «Мои покупки»."

STATUS_LABEL = {
    store.ST_NEW: "готовится счёт",
    store.ST_PENDING: "ждёт оплаты",
    store.ST_PAID: "оплачен",
    store.ST_DELIVERED: "выдан",
    store.ST_FAILED: "счёт не создан",
    store.ST_EXPIRED: "истёк",
    store.ST_CANCELLED: "отменён",
    store.ST_REFUNDED: "возврат",
    store.ST_MISMATCH: "на проверке",
}


class AddProduct(StatesGroup):
    title = State()
    description = State()
    price = State()
    content = State()


def prepare_db(db) -> None:
    """Called by ChildApp only for this template: digishop tables do not appear in other bots."""
    store.ensure_schema(db)


def pay_ready(app) -> bool:
    """Non-secret flag written by the constructor when the owner's LavePay shop can accept invoices."""
    try:
        cfg = read_config(app.dir)
    except (OSError, ValueError, TypeError):
        return False
    return isinstance(cfg, dict) and cfg.get("digishop_pay_ready") is True


def connect_hint() -> str:
    """Owner instruction. The referral URL is hidden behind the word, never shown as a bare link."""
    return (
        f"Чтобы принимать оплату, подключите магазин {lavepay_signup_link('LavePay')} в конструкторе: "
        "«🤖 Мои боты» → этот бот → «💰 Заработок» → «💳 LavePay оплата». "
        f"Ключ выпускается в мини-приложении {lavepay_signup_link('Laveshka')}: "
        "Сервисы → Для бизнеса → Lave Pay."
    )


def menu_rows(app) -> list[list[str]]:
    return [[BTN_CATALOG, BTN_MY_ORDERS]]


def profile_extra(app, uid: int) -> str:
    cnt = app.db.scalar(
        "SELECT COUNT(*) FROM shop_orders WHERE user_id=? AND status=?", uid, store.ST_DELIVERED,
    ) or 0
    return f"\n\n🛍 Покупок: {cnt}"


def admin_stats_extra(app) -> str:
    active = app.db.scalar("SELECT COUNT(*) FROM shop_products WHERE is_active=1") or 0
    sold = app.db.scalar("SELECT COUNT(*) FROM shop_orders WHERE status=?", store.ST_DELIVERED) or 0
    waiting = app.db.scalar(
        "SELECT COUNT(*) FROM shop_orders WHERE status IN ('new','pending')",
    ) or 0
    ready = "подключена" if pay_ready(app) else "не подключена"
    return (
        f"\n\n🛍 <b>Магазин</b>\nТоваров в продаже: {active} · выдано заказов: {sold} · "
        f"ждут оплаты: {waiting}\nОплата LavePay: {ready}"
    )


# ---------- screens (pure, testable) ----------

def catalog_view(app, page: int):
    rows, page, pages = store.products_page(app.db, page, PER_PAGE)
    if not rows:
        return screen("🛒 Каталог", "Товаров пока нет. Загляните позже."), None
    lines = [f"• {html.escape(p['title'])} · {store.show_usd(p['price_cents'])}" for p in rows]
    buttons = [btn(f"{p['title'][:28]} · {store.show_usd(p['price_cents'])}", f"ds:p:{p['id']}:{page}")
               for p in rows]
    kb_rows = grid(buttons, 1)
    nav = _nav("ds:c", page, pages)
    if nav:
        kb_rows.append(nav)
    text = screen("🛒 Каталог", f"Страница {page + 1} из {pages} · Выберите товар", *lines,
                  details_lines=["Цена указана в карточке. После подтверждения оплаты товар выдаётся в личном чате."],
                  expandable=True)
    return text, ikb(*kb_rows)


def product_view(app, pid: int, page: int = 0):
    p = store.product(app.db, pid)
    if not p:
        return None, None
    main = [f"Цена: <b>{store.show_usd(p['price_cents'])}</b>"]
    if p["description"]:
        main.insert(0, html.escape(p["description"]))
    details = ["После подтверждения оплаты бот пришлёт товар текстом в этот чат."]
    text = screen(html.escape(p["title"]), *main, details_lines=details)
    kb = ikb([btn("💳 Купить", f"ds:buy:{p['id']}", ButtonStyle.PRIMARY)], [btn("⬅️ Каталог", f"ds:c:{page}")])
    return text, kb


def order_view(app, order):
    """Text and keyboard for an order of the current user. Never builds a URL button from a bad pay_url."""
    oid = order["id"]
    st = order["status"]
    price = store.show_usd(order["price_cents"])
    check = btn("🔄 Проверить оплату", f"ds:o:{oid}")
    back = btn("📦 Мои покупки", "ds:my:0")
    if st == store.ST_NEW:
        return (screen(f"Заказ №{oid}", f"Сумма: {price}", "Счёт готовится, обычно до минуты.",
                       "Нажмите «Проверить оплату» чуть позже."), ikb([check], [back]))
    if st == store.ST_PENDING:
        url = store.safe_pay_url(order["pay_url"])
        lines = [f"К оплате: <b>{price}</b>"]
        rows = []
        if url:
            lines.append("Оплатите по кнопке ниже, затем нажмите «Проверить оплату».")
            rows.append([url_btn("💳 Оплатить", url)])
        else:
            lines.append("Ссылка на оплату пока недоступна. Попробуйте проверить позже.")
        rows += [[check], [back]]
        return screen(f"Заказ №{oid}", *lines), ikb(*rows)
    if st == store.ST_DELIVERED:
        return (screen(f"Заказ №{oid}", ALREADY_DELIVERED),
                ikb([btn("📄 Показать товар", f"ds:v:{oid}")], [back]))
    if st == store.ST_FAILED:
        text = "Не удалось создать счёт. Попробуйте купить ещё раз позже."
    elif st in (store.ST_EXPIRED, store.ST_CANCELLED):
        text = "Счёт истёк или отменён. Оформите покупку заново в каталоге."
    elif st == store.ST_REFUNDED:
        text = "Оплата по этому заказу возвращена."
    elif st == store.ST_MISMATCH:
        text = "Оплату не удалось сверить автоматически. Напишите владельцу бота."
    else:
        text = f"Статус: {STATUS_LABEL.get(st, st)}."
    return screen(f"Заказ №{oid}", text), ikb([back])


def delivery_text(order, product) -> str:
    return screen(
        "✅ Оплата подтверждена",
        f"Заказ №{order['id']}: {html.escape(product['title'])}",
        details_lines=[html.escape(product["content"])],
    )


def my_orders_view(app, uid: int, page: int):
    rows, page, pages = store.user_orders(app.db, uid, page, PER_PAGE)
    if not rows:
        return screen("📦 Мои покупки", "Покупок пока нет."), ikb([btn("🛒 Каталог", "ds:c:0")])
    lines = [f"№{o['id']} · {html.escape(o['title'])} · {STATUS_LABEL.get(o['status'], o['status'])}"
             for o in rows]
    buttons = [btn(f"№{o['id']} · {o['title'][:24]}", f"ds:o:{o['id']}") for o in rows]
    kb_rows = grid(buttons, 1)
    nav = _nav("ds:my", page, pages)
    if nav:
        kb_rows.append(nav)
    kb_rows.append([btn("🛒 Каталог", "ds:c:0")])
    return screen("📦 Мои покупки", f"Страница {page + 1} из {pages}", *lines), ikb(*kb_rows)


async def check_order(app, uid: int, oid: int) -> tuple[str, object, str | None]:
    """Return (text, kb, delivered_content_text). Delivery happens at most once per order."""
    order = store.order_for(app.db, oid, uid)
    if not order:
        return ORDER_GONE, None, None
    if order["status"] == store.ST_PAID:
        product = store.claim_delivery(app.db, oid, uid)
        if product is None:
            fresh = store.order_for(app.db, oid, uid)
            text, kb = order_view(app, fresh)
            return text, kb, None
        log.info("shop delivery order=%s", oid)
        return "", None, delivery_text(order, product)
    text, kb = order_view(app, order)
    return text, kb, None


def start_purchase(app, uid: int, pid: int) -> tuple[str | None, object | None]:
    """Return (error_alert, order). Never creates an order when payment is not configured."""
    if not store.product(app.db, pid):
        return "Товар больше не продаётся.", None
    if not pay_ready(app):
        return NOT_READY_USER, None
    existing = store.open_order(app.db, uid, pid)
    if existing:
        return None, existing
    open_total = app.db.scalar(
        "SELECT COUNT(*) FROM shop_orders WHERE user_id=? AND status IN ('new','pending')", uid,
    ) or 0
    if open_total >= MAX_OPEN_ORDERS:
        return "У вас уже есть неоплаченные заказы. Оплатите или дождитесь их истечения.", None
    order, _ = store.create_order(app.db, uid, pid)
    if order is None:
        return "Товар больше не продаётся.", None
    return None, order


def admin_list_view(app, page: int):
    rows, page, pages = store.products_page(app.db, page, PER_PAGE, active_only=False)
    lines = []
    if not pay_ready(app):
        lines.append("⚠️ Оплата не подключена. " + connect_hint())
    if not rows:
        lines.append("Товаров пока нет. Нажмите «➕ Добавить».")
    buttons = [btn(f"{'✅' if p['is_active'] else '⏸'} {p['title'][:24]} · {store.show_usd(p['price_cents'])}",
                   f"ds:ap:{p['id']}:{page}") for p in rows]
    kb_rows = grid(buttons, 1)
    nav = _nav("ds:a", page, pages)
    if nav:
        kb_rows.append(nav)
    kb_rows.append([btn("➕ Добавить", "ds:add"), btn("⬅️ Назад", "adm:g:tools")])
    return screen("🛍 Товары", *lines), ikb(*kb_rows)


def admin_product_view(app, pid: int, page: int):
    p = store.product(app.db, pid, active_only=False)
    if not p:
        return None, None
    sold = app.db.scalar(
        "SELECT COUNT(*) FROM shop_orders WHERE product_id=? AND status=?", pid, store.ST_DELIVERED,
    ) or 0
    text = screen(
        html.escape(p["title"]),
        f"Цена: {store.show_usd(p['price_cents'])}",
        f"Статус: {'в продаже' if p['is_active'] else 'скрыт'}",
        f"Выдано: {sold}",
        details_lines=[html.escape(p["description"] or "Без описания"),
                       "Товар: " + html.escape(p["content"][:300])],
        expandable=True,
    )
    toggle = btn("⏸ Скрыть" if p["is_active"] else "▶️ В продажу", f"ds:at:{pid}:{page}")
    return text, ikb([toggle, btn("⬅️ К товарам", f"ds:a:{page}")])


def _nav(prefix: str, page: int, pages: int) -> list:
    nav = []
    if page > 0:
        nav.append(btn("⬅️", f"{prefix}:{page - 1}"))
    if page < pages - 1:
        nav.append(btn("➡️", f"{prefix}:{page + 1}"))
    return nav


def _int_parts(data: str, count: int) -> list[int] | None:
    parts = (data or "").split(":")[2:]
    if len(parts) < count:
        return None
    try:
        return [int(x) for x in parts[:count]]
    except ValueError:
        return None


# ---------- routers ----------

async def private_action(event: Message | CallbackQuery) -> bool:
    """Purchases, paid content and owner forms must stay in the actor's private chat."""
    message = event.message if isinstance(event, CallbackQuery) else event
    actor = event.from_user
    if actor is not None and isinstance(message, Message) and private_chat(message.chat.type, message.chat.id, actor.id):
        return True
    if isinstance(event, CallbackQuery):
        await event.answer("Откройте личный чат с ботом.", show_alert=True)
    else:
        await event.answer("Откройте личный чат с ботом.")
    return False


def build_router(app):
    r = Router(name="digishop")

    @inline_entry(r, BTN_CATALOG)
    @r.message(F.text == BTN_CATALOG)
    async def catalog(message: Message, state: FSMContext):
        await state.clear()
        text, kb = catalog_view(app, 0)
        await show(message, text, kb)

    @r.callback_query(F.data.startswith("ds:c:"))
    async def catalog_page(cb: CallbackQuery):
        nums = _int_parts(cb.data, 1)
        text, kb = catalog_view(app, nums[0] if nums else 0)
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("ds:p:"))
    async def product_card(cb: CallbackQuery):
        nums = _int_parts(cb.data, 2)
        text, kb = product_view(app, *nums) if nums else (None, None)
        if not text:
            await cb.answer("Товар больше не продаётся.", show_alert=True)
            return
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("ds:buy:"))
    async def buy(cb: CallbackQuery):
        if not await private_action(cb):
            return
        nums = _int_parts(cb.data, 1)
        if not nums:
            await cb.answer("Кнопка устарела.", show_alert=True)
            return
        error, order = start_purchase(app, cb.from_user.id, nums[0])
        if error:
            await cb.answer(error, show_alert=True)
            return
        text, kb = order_view(app, order)
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("ds:o:"))
    async def check(cb: CallbackQuery):
        if not await private_action(cb):
            return
        nums = _int_parts(cb.data, 1)
        if not nums:
            await cb.answer("Кнопка устарела.", show_alert=True)
            return
        text, kb, delivered = await check_order(app, cb.from_user.id, nums[0])
        if delivered:
            await show(cb.message, delivered)
            await cb.answer("Товар выдан")
            return
        if text == ORDER_GONE:
            await cb.answer(ORDER_GONE, show_alert=True)
            return
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("ds:v:"))
    async def view_content(cb: CallbackQuery):
        if not await private_action(cb):
            return
        nums = _int_parts(cb.data, 1)
        content = store.delivered_content(app.db, nums[0], cb.from_user.id) if nums else None
        if content is None:
            await cb.answer(ORDER_GONE, show_alert=True)
            return
        await show(cb.message, screen(f"Заказ №{nums[0]}", details_lines=[html.escape(content)]))
        await cb.answer()

    @inline_entry(r, BTN_MY_ORDERS)
    @r.message(F.text == BTN_MY_ORDERS)
    async def my_orders(message: Message, state: FSMContext):
        if not await private_action(message):
            return
        await state.clear()
        text, kb = my_orders_view(app, message.from_user.id, 0)
        await show(message, text, kb)

    @r.callback_query(F.data.startswith("ds:my:"))
    async def my_orders_page(cb: CallbackQuery):
        if not await private_action(cb):
            return
        nums = _int_parts(cb.data, 1)
        text, kb = my_orders_view(app, cb.from_user.id, nums[0] if nums else 0)
        await show(cb, text, kb)
        await cb.answer()

    return r


def build_admin_router(app):
    r = Router(name="digishop-admin")

    def owner(uid: int) -> bool:
        return is_owner(app, uid)

    @r.callback_query(F.data.startswith("ds:a:"))
    async def admin_list(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer()
            return
        if not await private_action(cb):
            return
        await state.clear()
        nums = _int_parts(cb.data, 1)
        text, kb = admin_list_view(app, nums[0] if nums else 0)
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("ds:ap:"))
    async def admin_product(cb: CallbackQuery):
        if not owner(cb.from_user.id):
            await cb.answer()
            return
        if not await private_action(cb):
            return
        nums = _int_parts(cb.data, 2)
        text, kb = admin_product_view(app, *nums) if nums else (None, None)
        if not text:
            await cb.answer("Товар не найден.", show_alert=True)
            return
        await show(cb, text, kb)
        await cb.answer()

    @r.callback_query(F.data.startswith("ds:at:"))
    async def admin_toggle(cb: CallbackQuery):
        if not owner(cb.from_user.id):
            await cb.answer()
            return
        if not await private_action(cb):
            return
        nums = _int_parts(cb.data, 2)
        p = store.product(app.db, nums[0], active_only=False) if nums else None
        if not p:
            await cb.answer("Товар не найден.", show_alert=True)
            return
        store.set_active(app.db, p["id"], not p["is_active"])
        app.db.log_owner(cb.from_user.id, "shop_product", target=str(p["id"]),
                         detail="hide" if p["is_active"] else "show")
        text, kb = admin_product_view(app, p["id"], nums[1])
        await show(cb, text, kb)
        await cb.answer("Сохранено")

    @r.callback_query(F.data == "ds:add")
    async def add_start(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer()
            return
        if not await private_action(cb):
            return
        await state.set_state(AddProduct.title)
        await cb.message.answer(f"Название товара, до {store.TITLE_MAX} символов. /cancel для отмены.")
        await cb.answer()

    form_text = F.text & ~F.text.startswith("/") & ~F.text.in_(STATE_ESCAPE_TEXTS)

    @r.message(AddProduct.title, form_text)
    async def add_title(message: Message, state: FSMContext):
        if not owner(message.from_user.id) or not await private_action(message):
            return
        title = message.text.strip()
        if not title or len(title) > store.TITLE_MAX:
            await message.answer(f"Нужно от 1 до {store.TITLE_MAX} символов.")
            return
        await state.update_data(title=title)
        await state.set_state(AddProduct.description)
        await message.answer("Короткое описание для покупателя. Отправьте «-», чтобы пропустить.")

    @r.message(AddProduct.description, form_text)
    async def add_description(message: Message, state: FSMContext):
        if not owner(message.from_user.id) or not await private_action(message):
            return
        raw = message.text.strip()
        desc = "" if raw == "-" else raw[:store.DESCRIPTION_MAX]
        await state.update_data(description=desc)
        await state.set_state(AddProduct.price)
        await message.answer("Цена в долларах США, например 4,99. Минимум 0,10, максимум 10000.")

    @r.message(AddProduct.price, form_text)
    async def add_price(message: Message, state: FSMContext):
        if not owner(message.from_user.id) or not await private_action(message):
            return
        try:
            cents = store.parse_price(message.text)
        except ValueError:
            await message.answer("Не получилось прочитать цену. Пример: 4,99. Допустимо от 0,10 до 10000.")
            return
        await state.update_data(price_cents=cents)
        await state.set_state(AddProduct.content)
        await message.answer(
            "Текст товара, который покупатель получит после оплаты: ключ, ссылка, код или инструкция. "
            f"До {store.CONTENT_MAX} символов. Файлы не поддерживаются."
        )

    @r.message(AddProduct.content, form_text)
    async def add_content(message: Message, state: FSMContext):
        if not owner(message.from_user.id) or not await private_action(message):
            return
        content = message.text.strip()
        if not content or len(content) > store.CONTENT_MAX:
            await message.answer(f"Нужно от 1 до {store.CONTENT_MAX} символов.")
            return
        data = await state.get_data()
        await state.clear()
        if "title" not in data or "price_cents" not in data:
            await message.answer("Форма устарела. Откройте «🛍 Товары» и начните заново.")
            return
        pid = store.add_product(app.db, data["title"], data.get("description", ""), data["price_cents"], content)
        app.db.log_owner(message.from_user.id, "shop_product", target=str(pid), detail="add")
        text, kb = admin_product_view(app, pid, 0)
        await message.answer("✅ Товар добавлен.")
        await show(message, text, kb)

    return r
