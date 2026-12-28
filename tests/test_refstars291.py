# ruff: noqa: F811
"""Private, local MTProto authorization. No network or live account required."""

import json
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp.test_utils import TestClient, TestServer

from child import rs29 as pay
from creator import rs29_console as cli
from creator import rs29_mt as mt
from creator import rs29_pair as pair
from creator.miniapp import make_app
from creator.secretbox import box_for, decrypt
from deploy import update_release as update
from tests.conftest import cb_update
from tests.test_creator_flow import env  # noqa: F401
from tests.test_miniapp import ORIGIN, TOKEN, signed
from tests.test_refstars29 import (
    OWNER,
    B,
    Personal,
    project,  # noqa: F401
)


def open_local(p):
    p.row()
    return pair.begin(p.ctx.cfg, p.ctx.db, p.bid, OWNER)


async def test_cli_button_without_web(project):
    p = project
    assert not p.ctx.miniapp_ready
    await p.feed(cb_update(B, f"c29:{p.bid}:code"))
    assert not p.ctx.db.scalar("SELECT count(*) FROM rs29_accounts")
    await p.feed(cb_update(OWNER, f"c29:{p.bid}:code"))
    assert p.row()["ticket"].startswith(pair.START)
    assert any(" --connect " + str(p.bid) in text for text in p.session.texts())
    await p.feed(cb_update(OWNER, f"c29:{p.bid}:abort"))
    assert not p.row()["ticket"] and not p.row()["mt_secret"]


async def test_form_only_accepts_app_keys(project):
    p = project
    ctx = p.ctx
    ctx.cfg.miniapp_url = ORIGIN + "/miniapp/"
    ctx.cfg.miniapp_port = 8098
    ctx.cfg.bot_token = TOKEN
    ctx.miniapp_ready = True
    await p.feed(cb_update(OWNER, f"c29:{p.bid}:code"))
    urls = [
        b.web_app.url
        for m in p.session.requests
        if getattr(m, "reply_markup", None)
        for row in m.reply_markup.inline_keyboard
        for b in row
        if b.web_app
    ]
    assert len(urls) == 1
    args = parse_qs(urlsplit(urls[0]).query)
    assert args["mode"] == ["local"] and args["bot"] == [str(p.bid)]
    app = make_app(ctx.db, ctx.cfg, AsyncMock(return_value=True))
    async with TestClient(TestServer(app)) as client:
        body = dict(
            bot_id=p.bid,
            ticket=args["ticket"][0],
            action="local",
            api_id=2345,
            api_hash="b" * 32,
            consent=True,
            init_data=signed(OWNER),
        )

        async def submit(**fields):
            return await client.post("/miniapp/rs29", json={**body, **fields}, headers={"Origin": ORIGIN})

        for field in ("phone", "password", "otp", "code", "session", "other"):
            assert (await submit(**{field: "x"})).status == 400
        assert (await submit(ticket="L" * 32)).status == 400
        assert (await submit(action="qr")).status == 400
        assert (await submit(init_data=signed(B))).status == 403
        assert (await submit(consent=False)).status == 400
        result = await submit()
        assert result.status == 200 and (await result.json())["ok"]
        assert "b" * 32 not in p.row()["ticket"] and "b" * 32 not in await result.text()
        assert (await submit()).status == 400
        row, app = pair.claim(ctx.cfg, ctx.db, p.bid)
        assert app == [2345, "b" * 32] and row["ticket"].startswith(pair.USED)
        assert not row["mt_secret"] and not row["gifts"]
        assert (await submit()).status == 400


@pytest.mark.parametrize("event", ["replace", "expire", "pause", "cancel", "transfer", "ban"])
async def test_grant_invalidated(project, event, monkeypatch):
    p = project
    cfg, db = p.ctx.cfg, p.ctx.db
    open_local(p)
    with cli.existing_db(cfg.db_path) as other:
        row, _ = pair.claim(cfg, other, p.bid)
        with pytest.raises(ValueError):
            pair.claim(cfg, db, p.bid)
        if event == "replace":
            open_local(p)
        if event == "expire":
            monkeypatch.setattr(pay, "now", lambda: row["expires"])
            pair.expire(db)
            assert not p.row()["ticket"]
        if event == "pause":
            p.change(gifts=0)
        if event == "cancel":
            pair.cancel(db, p.bid, OWNER)
        if event == "transfer":
            db.conn.execute("UPDATE bots SET owner_id=? WHERE id=?", (B, p.bid))
        if event == "ban":
            db.conn.execute("UPDATE users SET banned=1 WHERE id=?", (OWNER,))
        with pytest.raises(ValueError):
            pair.verify_grant(other, row)
        pair.release(other, row)
        if event == "replace":
            assert p.row()["ticket"].startswith(pair.START)
        assert not db.scalar("SELECT count(*) FROM rs29_accounts WHERE mt_secret IS NOT NULL")


@pytest.mark.parametrize("two_factor", [True, False])
@pytest.mark.parametrize("prefill", [True, False])
async def test_telethon_interactive_local_flow(project, monkeypatch, capsys, prefill, two_factor):
    p = project
    cfg, db = p.ctx.cfg, p.ctx.db
    nonce = open_local(p)
    aid, ah = 1234, "f" * 32
    tg = mt.libraries()[0]
    client = mt.make_client(aid, ah)
    me = tg.types.User(id=OWNER, first_name="Fixture")
    monkeypatch.setattr(client, "is_connected", lambda: True)
    monkeypatch.setattr(client, "get_me", AsyncMock(side_effect=[None, me]))
    monkeypatch.setattr(client, "send_code_request", AsyncMock())
    auth = AsyncMock(side_effect=[tg.errors.SessionPasswordNeededError(request=None), me] if two_factor else [me])
    monkeypatch.setattr(client, "sign_in", auth)
    monkeypatch.setattr(client.session, "save", lambda: "local-fixture-never-display")
    monkeypatch.setattr(client, "disconnect", AsyncMock())
    monkeypatch.setattr(mt, "make_client", Mock(return_value=client))
    if prefill:
        pair.configure(
            cfg,
            db,
            p.bid,
            OWNER,
            dict(consent=True, api_id=aid, api_hash=ah, bot_id=p.bid, action="local", ticket=nonce),
            lambda: OWNER,
        )
    inputs = iter(
        ([] if prefill else ["1234", ah]) + ["+15550100101", "12367"] + (["example-only-2fa"] if two_factor else []) + ["yes"]
    )
    with cli.existing_db(cfg.db_path) as other:
        row, app = pair.claim(cfg, other, p.bid)
        await cli.link(cfg, other, row, app, reader=lambda _: next(inputs))
        pair.release(other, row)
    assert auth.await_count == 1 + int(two_factor)
    assert auth.await_args_list[0].kwargs["code"] == "12367"
    if two_factor:
        assert auth.await_args_list[1].kwargs["password"] == "example-only-2fa"
    record = p.row()
    assert record["mt_secret"] and not record["gifts"] and not record["ticket"]
    data = json.loads(decrypt(box_for(cfg.data_dir, cfg.owner_payout_key), record["mt_secret"]))
    assert data == [p.bid, OWNER, row["epoch"], aid, ah, "local-fixture-never-display"]
    output = capsys.readouterr()
    public = output.out + output.err + str(p.session.texts()) + str([tuple(r) for r in p.d.all("SELECT * FROM rs29_events")])
    assert not any(v in public for v in ("12367", "+15550100101", "example-only-2fa", ah, "local-fixture-never-display"))
    with pytest.raises(ValueError):
        pair.claim(cfg, db, p.bid)


@pytest.mark.parametrize("case", ["wrong", "cancel", "changed", "interrupt"])
async def test_never_keep_unapproved_account(project, monkeypatch, case):
    p = project
    cfg, db = p.ctx.cfg, p.ctx.db
    open_local(p)
    row, _ = pair.claim(cfg, db, p.bid)
    c = Personal()
    c.start = AsyncMock()
    if case == "wrong":
        c.owner = B
    monkeypatch.setattr(mt, "make_client", lambda *a: c)

    def answer(title):
        if "номер" in title:
            return "+15550100101"
        if case == "changed":
            pair.cancel(db, p.bid, OWNER)
            return "yes"
        if case == "interrupt":
            raise EOFError
        return "no"

    with pytest.raises((cli.Stopped, ValueError, EOFError)):
        await cli.link(cfg, db, row, [1234, "f" * 32], reader=answer)
    assert c.revoked and not p.row()["mt_secret"]


def test_block_pipes_and_non_tty(monkeypatch):
    monkeypatch.setattr(cli, "terminal", lambda: False)
    with pytest.raises(cli.Stopped):
        cli.hidden("fixture")
    monkeypatch.setattr(update.os, "geteuid", lambda: 0)
    monkeypatch.setattr(update.os, "isatty", lambda fd: False)
    with pytest.raises(update.UpdateError):
        update.console_link(7, {})


def test_no_database_creation(tmp_path):
    with pytest.raises(ValueError), cli.existing_db(tmp_path / "missing.db"):
        pass
    assert not (tmp_path / "missing.db").exists()
