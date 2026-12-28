from aiogram.fsm.state import State, StatesGroup


class CreateBot(StatesGroup):
    token = State()


class BotEdit(StatesGroup):
    transfer = State()
    setting = State()
    sell_price = State()


class Cabinet(StatesGroup):
    lave_amount = State()


class Info(StatesGroup):
    report = State()


class Admin(StatesGroup):
    desk_search = State()
    price = State()
    broadcast = State()
    broadcast_bots = State()
    news = State()
    user_lookup = State()
    user_balance = State()
    bot_lookup = State()
    settings_input = State()
    contest = State()
    cash_input = State()
    cash_confirm = State()


class BotList(StatesGroup):
    search = State()


class ContentInput(StatesGroup):
    active = State()


class PresentationInput(StatesGroup):
    value = State()


class Withdraw(StatesGroup):
    details = State()
    amount = State()
    confirm = State()
    reason = State()  # approver: optional reject reason


class OwnerPayout(StatesGroup):
    api_key = State()
    coin_rate = State()


class StaffAccess(StatesGroup):
    target = State()
    draft = State()
    lookup = State()


class PlatformConfig(StatesGroup):
    confirm = State()


class CRM(StatesGroup):
    catalog = State()
    search = State()
    confirm = State()


class Economics(StatesGroup):
    scenario = State()


class DesignInput(StatesGroup):
    active = State()
