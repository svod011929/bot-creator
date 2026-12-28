"""One-use authorization of a local account link, independent of the Bot API and login credentials."""

import json
import re
import secrets

from child import rs29 as pay
from child.rs27 import check
from creator import rs29 as service
from creator.secretbox import box_for, decrypt, encrypt

TTL = 600
START = "local1."
USED = "busy1."


def _locked(cfg, row, nonce, app):
    payload = ["local1", row["bot_id"], row["owner"], row["epoch"], row["revision"], nonce, app]
    box = box_for(cfg.data_dir, cfg.owner_payout_key)
    return START + encrypt(box, json.dumps(payload)).decode("ascii")


def _authorized(db, bid, uid):
    row = service.account(db, bid, uid)
    check(not row["mt_secret"], "Сначала выйдите из подключённого аккаунта.")
    user = db.one("SELECT banned FROM users WHERE id=?", uid)
    check(user and not user[0])
    return row


def begin(cfg, db, bid, uid):
    nonce = "L" + secrets.token_urlsafe(24)[1:]
    with service.child(cfg, db, bid, uid), db.tx() as c:
        row = _authorized(db, bid, uid)
        value = _locked(cfg, row, nonce, None)
        c.execute("UPDATE rs29_accounts SET ticket=?,expires=? WHERE bot_id=?", (value, pay.now() + TTL, bid))
    return nonce


def _unpack(cfg, row):
    ticket = row["ticket"] or ""
    check(ticket.startswith(START) and row["expires"] > pay.now())
    data = json.loads(decrypt(box_for(cfg.data_dir, cfg.owner_payout_key), ticket[len(START) :].encode("ascii")))
    check(data[:5] == ["local1", row["bot_id"], row["owner"], row["epoch"], row["revision"]])
    return data[5:]


def configure(cfg, db, bid, uid, body, verify):
    # Web UI is only for application metadata. Reject all other fields.
    check(set(body) == {"bot_id", "ticket", "action", "consent", "api_id", "api_hash"} and body["consent"] is True)
    aid, ah = body["api_id"], body["api_hash"]
    check(type(aid) is int and 0 < aid < 2**31 and isinstance(ah, str) and re.fullmatch(r"[a-fA-F0-9]{32}", ah))
    with db.tx() as c:
        row = _authorized(db, bid, uid)
        nonce, app = _unpack(cfg, row)
        check(verify() == uid and nonce == body["ticket"] and app is None)
        value = _locked(cfg, row, nonce, [aid, ah])
        c.execute("UPDATE rs29_accounts SET ticket=? WHERE bot_id=?", (value, bid))
    return {"ok": True, "message": "Параметры приложения приняты. Вернитесь к инструкции и запустите команду на своём сервере."}


def cancel(db, bid, uid):
    with db.tx() as c:
        service.account(db, bid, uid)
        c.execute(
            """UPDATE rs29_accounts SET ticket=NULL,expires=0 WHERE bot_id=? AND owner=?
                   AND (ticket LIKE 'local1.%' OR ticket LIKE 'busy1.%')""",
            (bid, uid),
        )


def expire(db):
    with db.tx() as c:
        c.execute(
            """UPDATE rs29_accounts SET ticket=NULL,expires=0
                 WHERE ticket IS NOT NULL AND expires<=?""",
            (pay.now(),),
        )


def claim(cfg, db, bid):
    with db.tx() as c:
        bot = db.bot(bid)
        check(bot)
        uid = bot["owner_id"]
        row = _authorized(db, bid, uid)
        _, app = _unpack(cfg, row)
        with service.child(cfg, db, bid, uid):
            pass
        tag = USED + secrets.token_urlsafe(18)
        c.execute("UPDATE rs29_accounts SET ticket=? WHERE bot_id=?", (tag, bid))
        return service.account(db, bid, uid), app


def verify_grant(db, row):
    current = _authorized(db, row["bot_id"], row["owner"])
    check(
        (row["ticket"] or "").startswith(USED)
        and current["ticket"] == row["ticket"]
        and current["expires"] > pay.now()
        and current["revision"] == row["revision"]
        and current["epoch"] == row["epoch"]
    )


def release(db, row):
    with db.tx() as c:
        c.execute(
            """UPDATE rs29_accounts SET ticket=NULL,expires=0 WHERE bot_id=? AND owner=? AND ticket=?""",
            (row["bot_id"], row["owner"], row["ticket"]),
        )
