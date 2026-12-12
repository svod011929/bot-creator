"""UX 3A projections: real SQLite, no Telegram or external APIs."""
from __future__ import annotations

import html
import sqlite3
from dataclasses import replace

import pytest

from creator import withdrawals, workspace
from creator.db import DB
from creator.money import rub

TOKEN = "123456789:AAEexampleexampleexampleexample12345"


@pytest.fixture
def db(tmp_path):
    db = DB(tmp_path / "creator.db")
    db.upsert_user(100, "owner", "Owner")
    db.upsert_user(200, "other", "Other")
    yield db
    db.close()


def add_bot(db, uid, status="running", *, deleted=0):
    draft = db.create_draft(uid, "clicker", TOKEN, "fixture_bot", "<secret>Fixture</secret>")
    bot_id = db.materialize_draft(draft, 100)
    db.update_bot(bot_id, status=status, deleted=deleted)
    return bot_id


def test_owner_summary_missing_and_empty(db):
    assert workspace.owner_summary(db, 999) is None
    summary = workspace.owner_summary(db, 100)
    assert summary.balance == summary.total == summary.running == summary.other == 0
    assert "Добро пожаловать!" in workspace.home_text(summary, new=True)
    assert "Главная" in workspace.home_text(summary)
    assert "Три шага до запуска" in workspace.home_text(summary)


def test_owner_summary_scope_and_deleted_and_unknown(db):
    for status in ("running", "restarting", "stopped", "error", "<private-status>"):
        add_bot(db, 100, status)
    add_bot(db, 100, deleted=1)
    add_bot(db, 200)
    db.change_balance(100, 12345, "topup")
    db.change_balance(200, 99999, "topup")
    s = workspace.owner_summary(db, 100)
    assert (s.total, s.running, s.restarting, s.stopped, s.errors, s.other) == (5, 1, 1, 1, 1, 1)
    assert s.balance == 12345
    text = workspace.home_text(s)
    assert "123,45 ₽" in text and "999,99 ₽" not in text
    assert "Неизвестный статус: 1" in text and "не проверка доступности" in text
    assert "Три шага" not in text
    for secret in (TOKEN, "<private-status>", "<secret>", "fixture_bot"):
        assert secret not in text


def test_summary_tracks_current_owner_and_does_not_change_storage(db):
    bot_id = add_bot(db, 100)
    before = db.conn.total_changes
    for _ in range(3):
        workspace.home_text(workspace.owner_summary(db, 100))
    assert db.conn.total_changes == before
    db.update_bot(bot_id, owner_id=200)
    assert workspace.owner_summary(db, 100).total == 0
    assert workspace.owner_summary(db, 200).total == 1


def test_summary_read_failure_is_unknown_not_zero(db, monkeypatch):
    def fail(*args):
        raise sqlite3.OperationalError("secret error")
    monkeypatch.setattr(db, "one", fail)
    assert workspace.owner_summary(db, 100) is None


@pytest.mark.parametrize("kind,amount,expected", [
    ("topup", 12345, 0), ("ref", 12345, 12345), ("tgrass", 12345, 12345),
    ("piarflow", 12345, 12345), ("refund", 12345, 0), ("admin", 12345, 0),
])
def test_cabinet_display_matches_existing_withdrawal_rules(db, kind, amount, expected):
    db.change_balance(100, amount, kind)
    db.change_balance(200, 90000, "ref")
    a = withdrawals.available(db, 100)
    assert a.available == expected
    text = "\n".join(workspace.cabinet_funds(a))
    assert f"Баланс: <b>{rub(amount)}</b>" in text
    assert f"Доступно к выводу: <b>{rub(expected)}</b>" in text
    assert "900 ₽" not in text


def test_cabinet_penalties_and_spending_not_double_counted(db):
    db.change_balance(100, 10000, "topup")
    db.change_balance(100, 20000, "tgrass")
    db.change_balance(100, -5000, "tgrass_penalty")
    db.change_balance(100, -2000, "hosting")
    a = withdrawals.available(db, 100)
    assert (a.balance, a.available) == (23000, 13000)
    assert "230 ₽" in workspace.cabinet_funds(a)[0]
    assert "130 ₽" in workspace.cabinet_funds(a)[1]


@pytest.mark.parametrize("balance,daily,notice", [
    (0, 0, None), (0, 450, "Хостинг закончился"), (-1, 450, "Хостинг закончился"),
    (1, 450, "меньше чем на сутки"), (449, 450, "меньше чем на сутки"),
    (450, 450, None), (451, 450, None), (0, -1, None),
])
def test_hosting_notice_uses_daily_charge(balance, daily, notice):
    result = workspace.hosting_notice(balance, daily)
    assert result is None if notice is None else notice in result


@pytest.mark.parametrize("key", list(workspace.CATALOG_PITCH))
def test_catalog_only_passed_offers_and_escapes_title(key):
    text = workspace.catalog_copy([(key, '<b>Title & "quote"</b>', 12345)], "Хостинг: 4,50 ₽/сутки")
    assert workspace.CATALOG_PITCH[key] in text
    assert "&lt;b&gt;Title &amp; &quot;quote&quot;&lt;/b&gt;" in text
    assert "Создание: 123,45 ₽" in text and "Гарантированного дохода нет" in text
    assert all(pitch not in text for name, pitch in workspace.CATALOG_PITCH.items() if name != key)


def test_catalog_free_empty_and_invalid_price():
    assert workspace.catalog_copy([], "SECRET") == workspace.CATALOG_EMPTY
    assert "Создание: бесплатно" in workspace.catalog_copy([("clicker", "Кликер", 0)], "Условия")
    with pytest.raises(ValueError):
        workspace.catalog_copy([("clicker", "Кликер", -1)], "Условия")


@pytest.mark.parametrize("price,balance", [(0, 0), (1, 0), (12345, 12345), (100, 10000), (100, -10)])
def test_checkout_exact_money_and_shortfall(price, balance):
    text = workspace.checkout_text("fixture_bot", "Fixture", "Кликер", price, balance)
    assert "шаг 3/3" in text and f"К оплате: <b>{rub(price)}</b>" in text
    assert f"Баланс конструктора: {rub(balance)}" in text
    if balance < price:
        assert f"не хватает {rub(price - balance)}" in text
    else:
        assert "не хватает" not in text
    assert "Условия уже выставленного счёта сохраняются" in text


def test_checkout_redacts_and_bounds_dynamic_metadata():
    secret = "arbitrary-key-not-a-bot-token"
    text = workspace.checkout_text(TOKEN, f"<tag>\n{secret} " + "🚀" * 5000, "<template>", 100, 10, token=secret)
    assert TOKEN not in text and secret not in text
    assert "&lt;tag&gt;" in text and "&lt;template&gt;" in text
    assert "<tag>" not in text and "…" in text
    assert len(html.unescape(text).encode("utf-16-le")) // 2 < 4096


def test_home_does_not_claim_unobserved_status(db):
    s = workspace.owner_summary(db, 100)
    s = replace(s, total=1, stopped=1)
    assert "Запущено: 0" in workspace.home_text(s)
    assert "Остановлено: 1" in workspace.home_text(s)
