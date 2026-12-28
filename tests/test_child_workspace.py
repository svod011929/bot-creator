"""Child UX projections on real SQLite without aiogram or external services."""
from __future__ import annotations

import html
import re

import pytest

from child import workspace
from child.db import ChildDB
from child.money import to_minor


@pytest.fixture
def db(tmp_path):
    db = ChildDB(tmp_path / "bot.db")
    db.upsert_user(10, "first", "First", None)
    db.upsert_user(20, "second", "Second", 10)
    yield db
    db.conn.close()


def test_profile_missing(db):
    assert workspace.profile_snapshot(db, 1000) is None


def test_profile_matches_legacy_balance_and_referrals(db):
    db.add_balance(10, 12345)
    db.add_balance(20, 900000)
    profile = workspace.profile_snapshot(db, 10)
    assert profile == workspace.Profile(10, 12345, db.referrals(10), 0)
    text = "\n".join(workspace.profile_lines(profile, "<b>₽</b>"))
    assert "123.45 &lt;b&gt;₽&lt;/b&gt;" in text
    assert "9000" not in text
    assert "Приглашено: 1" in text


def test_pending_requests_count_without_recounting_money(db):
    db.add_balance(10, 10000)
    db.add_balance(20, 20000)
    a = db.create_withdrawal(10, 2000, "private-address-a", currency="₽")
    b = db.create_withdrawal(10, 1000, "private-address-b", currency="USD")
    db.create_withdrawal(20, 5000, "private-address-other", currency="₽")
    db.resolve_withdrawal(b, True)
    before = db.conn.total_changes
    profile = workspace.profile_snapshot(db, 10)
    assert (profile.balance, profile.pending) == (7000, 1)
    assert db.one("SELECT status FROM withdrawals WHERE id=?", a)["status"] == "pending"
    text = "\n".join(workspace.profile_lines(profile, "₽"))
    assert "70 ₽" in text and "private-address" not in text and "USD" not in text
    assert db.conn.total_changes == before


@pytest.mark.parametrize("template,heading,first_action", [
    ("clicker", "Игра", "Кликать"),
    ("refbot", "Клуб", "Клуб — кампании"),
    ("starbot", "RefStars", "Ежедневный бонус"),
    ("microtasks", "Задания", "Мои задания"),
    ("digishop", "Магазин", "Мои покупки"),
])
def test_template_home(template, heading, first_action):
    text = workspace.home_text(template, "Привет <b>&", 12345, "₽")
    assert heading in text and first_action in text
    assert "Привет &lt;b&gt;&amp;" in text
    assert ("<blockquote expandable>" in text and "</blockquote>" in text) == (template != "starbot")
    assert ("123.45 ₽" in text) == (template != "digishop")
    assert ("Начисления учитываются ботом" in text) == (template == "starbot")
    assert "не Telegram Stars" not in text


@pytest.mark.parametrize("template", workspace.GUIDES)
def test_long_home_message_keeps_valid_telegram_html(template):
    text = workspace.home_text(template, "🌟<&" * 4000, 2**63 - 1, "🚀" * 100, footer="\n\n<i>Footer</i>")
    visible = html.unescape(re.sub(r"<[^>]+>", "", text))
    assert len(visible.encode("utf-16-le")) // 2 <= 4096
    assert "…" in text and text.endswith("</i>")
    assert text.count("<blockquote expandable>") == text.count("</blockquote>") == int(template != "starbot")
    assert "</blockquote expandable>" not in text


@pytest.mark.parametrize("value,limit,expected", [
    ("abc", 3, "abc"), ("abcd", 3, "ab…"), ("🌟🌟", 3, "🌟…"),
    ("🌟abc", 2, "…"), ("x🌟", 2, "x…"), ("<b>", 3, "<b>"),
])
def test_utf16_boundaries(value, limit, expected):
    assert workspace.bounded(value, limit) == expected


@pytest.mark.parametrize("chat_type,chat_id,uid,expected", [
    ("private", 10, 10, True), ("private", 20, 10, False),
    ("group", -100, 10, False), ("supergroup", -100, 10, False), ("channel", 10, 10, False),
])
def test_private_scope(chat_type, chat_id, uid, expected):
    assert workspace.private_chat(chat_type, chat_id, uid) is expected


@pytest.mark.parametrize("username,uid", [
    ("", 10), (None, 10), ("@kid_bot", 10), ("bad/path", 10), ("<script>", 10),
    ("bad\nname", 10), ("a" * 33, 10), ("kid_bot", 0), ("kid_bot", -1), ("kid_bot", True), ("kid_bot", "10"),
])
def test_invalid_referral_links(username, uid):
    assert workspace.referral_link(username, uid) is None


def test_referral_payload_and_legacy_reward_once(db):
    link = workspace.referral_link("kid_bot", 10)
    assert link == "https://t.me/kid_bot?start=r10"
    payload = link.split("?start=")[1]
    referrer = int(payload[1:])
    assert db.upsert_user(30, "new", "New", referrer)
    reward = to_minor(5)
    assert db.reward_referrer_once(30, reward) == 10
    assert db.reward_referrer_once(30, reward) is None
    assert db.user(10)["balance"] == reward


@pytest.mark.parametrize("club", [True, False])
def test_invite_text_escapes_units_and_does_not_promise_reward(club):
    text = workspace.invite_text(123, "<b>&", 5, workspace.referral_link("kid_bot", 10), club=club)
    assert "1.23 &lt;b&gt;&amp;" in text and "Приглашено: 5" in text
    assert "start=r10" in text and "не гарантирует начисление" in text
    assert ("ссылку кампании" in text) == club
    assert "Ссылка пока недоступна" in workspace.invite_text(0, "₽", 0, None)


def test_microtask_counts_are_user_scoped_and_read_only(db):
    for user, state in ((10, "pending"), (10, "approved"), (10, "approved"), (10, "rejected"),
                        (10, "unknown"), (20, "approved")):
        db.exec("INSERT INTO micro_submissions(user_id,task_id,proof,status,created_at) VALUES(?,1,'SECRET',?,1)",
                user, state)
    before = db.conn.total_changes
    assert workspace.local_submission_counts(db, 10) == {"pending": 1, "approved": 2, "rejected": 1}
    assert workspace.local_submission_counts(db, 99) == {"pending": 0, "approved": 0, "rejected": 0}
    assert db.conn.total_changes == before


@pytest.mark.parametrize("template", workspace.GUIDES)
def test_owner_screen_counts_not_amounts(template):
    text = workspace.owner_text(template, 123, 8)
    assert "Панель владельца" in text
    assert "Пользователей: <b>123</b>" in text and "ожидании: <b>8</b>" in text
    assert "₽" not in text and "Инструменты" in text



def test_starbot_legacy_welcome_is_updated_only_at_display():
    old = workspace.LEGACY_STAR_WELCOME
    assert workspace.display_welcome("starbot", old) == workspace.STAR_WELCOME
    assert workspace.display_welcome("refbot", old) == old
    text = workspace.home_text("starbot", old, 150, "⭐")
    assert workspace.STAR_WELCOME in text and old not in text
    assert "Баланс наград: 1.5 ⭐" in text
    assert "Выплаты — вручную владельцем на его условиях." in text
    assert "<blockquote" not in text


def test_starbot_custom_welcome_and_currency_remain_escaped():
    custom = workspace.LEGACY_STAR_WELCOME + " <custom>&"
    assert workspace.display_welcome("starbot", custom) == custom
    text = workspace.home_text("starbot", custom, 12345, "<b>⭐</b>", footer="\n\n<i>Footer</i>")
    assert html.escape(custom) in text
    assert "123.45 &lt;b&gt;⭐&lt;/b&gt;" in text
    assert text.endswith("<i>Footer</i>")


def test_period_boundary_and_bonus(db):
    now = 200000
    db.conn.execute("UPDATE users SET created_at=?, last_daily=?", (now - 86400, now - 86399))
    before = db.conn.total_changes
    assert "Новые пользователи: <b>0</b>" in workspace.period_summary(db, 1, now)
    assert "Новые пользователи: <b>2</b>" in workspace.period_summary(db, 7, now)
    assert "01 мин" in workspace.personal_status(db, "starbot", db.user(10), now)
    assert "доступен" in workspace.personal_status(db, "starbot", db.user(10), now + 1)
    assert db.conn.total_changes == before
