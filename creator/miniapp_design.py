"""Owner-scoped web design drafts, using the existing Telegram publication store."""
from __future__ import annotations

import hmac
import json
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass
from types import SimpleNamespace

from child import design, templates
from creator import design as store
from creator import miniapp_views as views

TTL = 600
MAX_PENDING = 256


@dataclass(frozen=True)
class Draft:
    bid: int
    session: str
    nonce: str
    binding: str
    revision: str
    expires: float
    value: dict | None = None


def rows_for(template):
    return templates.load(template).menu_rows(None)


class Manager:
    def __init__(self, supervisor):
        self.supervisor = supervisor
        self.pending: OrderedDict[int, Draft] = OrderedDict()

    def _load(self, db, cfg, uid, bid):
        views.authorize(db, cfg, uid)
        row = db.bot(bid)
        if not row or row['owner_id'] != uid:
            raise views.AccessDenied
        if self.supervisor is None:
            raise design.DesignError('Редактор временно недоступен.')
        ctx = SimpleNamespace(db=db, cfg=cfg, sup=self.supervisor)
        rows = rows_for(row['template'])
        template, binding, doc = store.document(ctx, uid, bid, rows)
        # Do not expose a credential even if a legacy design file contains one.
        if row['token'] and row['token'] in json.dumps(doc, ensure_ascii=False):
            raise design.DesignError('Оформление требует проверки в чате с креатором.')
        return ctx, rows, template, binding, doc

    def _remember(self, uid, bid, session, binding, revision, value=None):
        draft = Draft(bid, session, secrets.token_urlsafe(24), binding, revision, time.monotonic() + TTL, value)
        self.pending[uid] = draft
        self.pending.move_to_end(uid)
        if len(self.pending) > MAX_PENDING:
            self.pending.popitem(last=False)
        return draft.nonce

    def handle(self, db, cfg, uid, body, session):
        views.authorize(db, cfg, uid)
        fields = {'inspect': {'bot_id'}, 'preview': {'nonce', 'value'}, 'confirm': {'nonce'}, 'cancel': {'nonce'}}
        op = body.get('op')
        if not isinstance(op, str) or op not in fields or set(body) != {'op', *fields[op]}:
            raise views.InvalidRequest
        clock = time.monotonic()
        for actor, item in list(self.pending.items()):
            if item.expires <= clock:
                del self.pending[actor]
        if op == 'inspect':
            bid = views._id(body, 'bot_id')
            _, rows, template, binding, doc = self._load(db, cfg, uid, bid)
            nonce = self._remember(uid, bid, session, binding, doc['revision'])
            return {'nonce': nonce, 'template': template, 'revision': doc['revision'], 'rows': rows,
                    'modes': design.MODES, 'current': doc['current'], 'history': doc['history'], 'ttl': TTL}
        draft = self.pending.get(uid)
        nonce = body['nonce']
        if (not draft or not isinstance(nonce, str) or not nonce.isascii() or len(nonce) > 64
                or not hmac.compare_digest(draft.nonce, nonce) or draft.session != session):
            raise design.DesignError('Черновик устарел. Откройте редактор заново.')
        if op == 'cancel':
            del self.pending[uid]
            return {'cancelled': True}
        ctx, rows, _, binding, doc = self._load(db, cfg, uid, draft.bid)
        if binding != draft.binding or doc['revision'] != draft.revision:
            del self.pending[uid]
            raise design.DesignError('Оформление или владелец изменились. Откройте редактор заново.')
        if op == 'preview':
            value = design.validate_design(body['value'], rows)
            token = db.bot(draft.bid)['token']
            if token and token in json.dumps(value, ensure_ascii=False):
                raise design.DesignError('Ключи и токены нельзя публиковать в оформлении.')
            nonce = self._remember(uid, draft.bid, session, binding, draft.revision, value)
            return {'nonce': nonce, 'value': value, 'menu': design.menu_rows(rows, value), 'ttl': TTL}
        if draft.value is None:
            raise design.DesignError('Сначала проверьте предпросмотр.')
        del self.pending[uid]
        revision = store.publish(ctx, uid, draft.bid, rows, expected=draft.revision, binding=binding, value=draft.value)
        return {'published': True, 'revision': revision}
