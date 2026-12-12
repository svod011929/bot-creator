"""Financial invariants on real SQLite and the HTTP event parser; no Telegram dependency."""
from __future__ import annotations

import concurrent.futures
import threading
from types import SimpleNamespace

import pytest

from creator.boostly_rewards import GUARANTEE_SECONDS, malformed_count, observe, review_page, settle_due, summary
from creator.boostly_tasks import BoostlyTasksClient, completion_of, poll_events_once, process_events, reward_kop
from creator.db import DB
from creator.withdrawals import available

T = 1_800_000_000
USER = 777
TASK = 'task-1'
CFG = SimpleNamespace(prices={'BOOSTLY_REWARD': 50})


@pytest.fixture
def db(tmp_path):
    instance = DB(tmp_path / 'creator.db')
    try:
        yield instance
    finally:
        instance.close()


def bot(db, owner=10, *, shown=True, approved=True, task=TASK):
    db.upsert_user(owner, None, 'fake')
    with db.tx() as c:
        bid = c.execute("INSERT INTO bots(owner_id,template,token,created_at) VALUES(?,'clicker','FAKE',?)", (owner, T)).lastrowid
    db.boostly_apply(bid, owner, 0)
    if approved:
        db.boostly_set(bid, status='approved')
    if shown:
        db.boostly_remember_shown(bid, USER, [task])
    return bid


def event(kind='confirmed', seq=1, task=TASK, uid=USER, **kwargs):
    return {'sequence': seq, 'id': f'ev-{seq}', 'payload': {
        'event': f'task.{kind}', 'task_id': task, 'telegram_user': uid, **kwargs,
    }}


def paid(seq=2, **kwargs):
    return event('paid', seq, **{'publisher_minor': 105, **kwargs})


def balance(db, owner=10):
    return db.user(owner)['balance']


def test_confirm_payment_hold_release_idempotence(db):
    bid = bot(db)
    assert process_events(db, CFG, [event()], ts=T, settle=True)['credited'] == 0
    assert balance(db) == 0 and summary(db).awaiting_payment_kop == 50
    assert available(db, 10).available == 0
    assert process_events(db, CFG, [paid()], ts=T + 1, settle=True)['credited'] == 0
    assert summary(db).paid_held_kop == 50 and db.boostly_stats(bid) == (0, 0)
    assert process_events(db, CFG, [], ts=T + GUARANTEE_SECONDS - 1, settle=True)['credited'] == 0
    assert process_events(db, CFG, [], ts=T + GUARANTEE_SECONDS, settle=True)['credited'] == 1
    assert balance(db) == 50 and db.boostly_stats(bid) == (1, 50)
    # Withdrawal eligibility is intentionally unchanged (including legacy Boostly).
    assert available(db, 10).available == 0
    assert process_events(db, CFG, [event(), paid()], ts=T + GUARANTEE_SECONDS + 1, settle=True)['credited'] == 0
    assert db.boostly_event_cursor() == 2 and balance(db) == 50
    assert summary(db).released == 1
    assert db.scalar("SELECT COUNT(*) FROM transactions WHERE kind='boostly'") == 1


def test_long_provider_hold_and_price_snapshot(db):
    bid = bot(db)
    assert observe(db, USER, TASK, 50, checked_bot=bid, ts=T, release_at=T + 9 * 86400) == 'held'
    db.kv_set('price:BOOSTLY_REWARD', '99')
    process_events(db, CFG, [event(), paid()], ts=T + 100, settle=True)
    assert settle_due(db, ts=T + 8 * 86400) == 0
    assert settle_due(db, ts=T + 9 * 86400) == 1
    assert balance(db) == 50


def test_unpaid_never_released(db):
    bot(db)
    process_events(db, CFG, [event()], ts=T)
    assert settle_due(db, ts=T + 99 * 86400) == 0
    assert balance(db) == 0


@pytest.mark.parametrize('kind', ['reverted', 'not_counted', 'rejected'])
@pytest.mark.parametrize('before_confirmation', [True, False])
def test_cancellation_terminal(db, kind, before_confirmation):
    bot(db)
    if before_confirmation:
        rows = [event(kind, 1), event('confirmed', 2), paid(3)]
    else:
        rows = [event(), paid(), event(kind, 3)]
    process_events(db, CFG, rows, ts=T, settle=True)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 0
    assert summary(db).cancelled == 1 and balance(db) == 0


@pytest.mark.parametrize('flags', [{'op': True}, {'op': 'yes'}, {'paid': 'maybe'}])
def test_explicit_nonpayable_is_never_released(db, flags):
    bot(db)
    process_events(db, CFG, [event(**flags), paid()], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 0
    assert balance(db) == 0


@pytest.mark.parametrize('amount', [0, None, -1, True, 1.5, 'invalid'])
def test_invalid_paid_amount_goes_to_review(db, amount):
    bot(db)
    process_events(db, CFG, [event(), paid(publisher_minor=amount)], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 0
    assert summary(db).review == 1
    assert review_page(db)[0][0]['reason'] == 'missing_paid_amount'


def test_ambiguous_hub_attribution_no_double_credit(db):
    first = bot(db, 10)
    second = bot(db, 20)
    assert observe(db, USER, TASK, 50, checked_bot=first, ts=T) == 'review'
    process_events(db, CFG, [event(), paid()], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 0
    assert balance(db) == balance(db, 20) == 0
    assert review_page(db)[0][0]['reason'] == 'ambiguous_attribution'
    assert summary(db, owner_id=20, bot_id=second).review == 0


def test_unshown_check_cannot_create_or_steal_reward(db):
    first = bot(db, 10)
    second = bot(db, 20, shown=False)
    assert observe(db, USER, TASK, 50, checked_bot=second, ts=T) == 'unattributed'
    assert db.scalar('SELECT COUNT(*) FROM boostly_rewards') == 0
    assert observe(db, USER, TASK, 50, checked_bot=first, ts=T) == 'held'
    process_events(db, CFG, [paid()], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 1
    assert balance(db) == 50 and balance(db, 20) == 0


@pytest.mark.parametrize('shown,approved,deleted,reason', [
    (False, True, False, 'missing_attribution'), (True, False, False, 'inactive_attribution'),
    (True, True, True, 'inactive_attribution'),
])
def test_bad_attribution_review(db, shown, approved, deleted, reason):
    bid = bot(db, shown=shown, approved=approved)
    if deleted:
        with db.tx() as c:
            c.execute('UPDATE bots SET deleted=1 WHERE id=?', (bid,))
    process_events(db, CFG, [event(), paid()], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 0
    assert review_page(db)[0][0]['reason'] == reason


def test_owner_snapshot_after_transfer_and_private_summary(db):
    bid = bot(db)
    process_events(db, CFG, [event()], ts=T)
    db.upsert_user(20, None, 'new owner')
    with db.tx() as c:
        c.execute('UPDATE bots SET owner_id=20 WHERE id=?', (bid,))
    process_events(db, CFG, [paid()], ts=T + 1)
    assert summary(db, owner_id=10, bot_id=bid).paid_held == 1
    assert summary(db, owner_id=20, bot_id=bid).paid_held == 0
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 1
    assert balance(db) == 50 and balance(db, 20) == 0


def test_legacy_and_late_cancellation_review_without_debit(db):
    first = bot(db)
    # Simulate the old version's already-settled row (not a production credit API).
    with db.tx() as c:
        c.execute('INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) VALUES(?,?,?,?,?,?)',
                  (first, USER, TASK, 10, 50, T - 10))
        db._change_balance(c, 10, 50, 'boostly', 'legacy credit')
    bot(db, 20)
    process_events(db, CFG, [event(), paid(), event('reverted', 3)], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 0
    assert balance(db) == 50 and balance(db, 20) == 0
    assert review_page(db)[0][0]['reason'] == 'legacy_cancelled'
    db.boostly_remember_shown(first, USER, ['other'])
    process_events(db, CFG, [event(seq=4, task='other'), paid(5, task='other')], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 1
    process_events(db, CFG, [event('reverted', 6, task='other')], ts=T + GUARANTEE_SECONDS + 1)
    assert balance(db) == 100
    assert {r['reason'] for r in review_page(db)[0]} == {'legacy_cancelled', 'cancelled_after_release'}


def test_crash_after_event_receipt_rolls_back_batch_and_cursor(db, monkeypatch):
    bot(db)
    import creator.boostly_tasks as tasks
    original = tasks.observe

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('simulated crash')

    monkeypatch.setattr(tasks, 'observe', fail)
    with pytest.raises(RuntimeError):
        process_events(db, CFG, [event()], ts=T)
    assert db.boostly_event_cursor() == 0
    assert db.scalar('SELECT COUNT(*) FROM boostly_events') == db.scalar('SELECT COUNT(*) FROM boostly_rewards') == 0
    monkeypatch.setattr(tasks, 'observe', original)
    process_events(db, CFG, [event(), paid()], ts=T)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 1
    assert balance(db) == 50


def test_crash_during_credit_rolls_back_ledger_and_balance(db, monkeypatch):
    bot(db)
    process_events(db, CFG, [event(), paid()], ts=T)
    original = db._change_balance

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('simulated crash')

    monkeypatch.setattr(db, '_change_balance', fail)
    with pytest.raises(RuntimeError):
        settle_due(db, ts=T + GUARANTEE_SECONDS)
    assert balance(db) == 0 and summary(db).paid_held == 1
    assert db.scalar('SELECT COUNT(*) FROM boostly_ops') == 0
    monkeypatch.setattr(db, '_change_balance', original)
    assert settle_due(db, ts=T + GUARANTEE_SECONDS) == 1
    assert balance(db) == 50


def test_concurrent_settlement_and_reopen(db):
    bot(db)
    process_events(db, CFG, [event(), paid()], ts=T)
    other = DB(db.path)
    barrier = threading.Barrier(2)

    def run(conn):
        barrier.wait(timeout=5)
        return settle_due(conn, ts=T + GUARANTEE_SECONDS)

    try:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(run, [db, other])) == [0, 1]
        assert balance(db) == 50 and summary(other).released == 1
    finally:
        other.close()


def test_full_event_page_defers_release_and_invalid_batch_rolls_back(db):
    bot(db)
    process_events(db, CFG, [event(), paid()], ts=T)
    full = [event('other', seq, task='unused') for seq in range(3, 103)]
    assert process_events(db, CFG, full, ts=T + GUARANTEE_SECONDS, settle=True)['credited'] == 0
    assert balance(db) == 0 and db.boostly_event_cursor() == 102
    # A malformed financial event no longer rolls the batch back: the valid reversal applies,
    # the bad row is journalled for review and the cursor moves past both.
    result = process_events(db, CFG, [event('reverted', 103), event('paid', 104, uid=None)],
                            ts=T + GUARANTEE_SECONDS, settle=True)
    assert result['malformed'] == 1 and result['credited'] == 0
    assert summary(db).cancelled == 1 and db.boostly_event_cursor() == 104
    assert malformed_count(db) == 1
    process_events(db, CFG, [event('reverted', 103)], ts=T + GUARANTEE_SECONDS, settle=True)
    assert balance(db) == 0 and summary(db).cancelled == 1
    db.boostly_set_event_cursor(10)
    assert db.boostly_event_cursor() == 104


@pytest.mark.parametrize('data', [{'id': 'wrong', 'status': 'confirmed'}, {'id': 'x' * 129, 'status': 'confirmed'}])
def test_check_identity_mismatch(data):
    assert not completion_of(data, TASK).confirmed


def test_free_onboarding_and_zero_config_reward(db):
    bot(db, task='join-x')
    process_events(db, CFG, [event(task='join-x'), paid(task='join-x')], ts=T)
    assert db.scalar('SELECT COUNT(*) FROM boostly_rewards') == 0
    assert not completion_of({'status': 'confirmed'}, 'join-x').rewardable
    assert reward_kop(db, SimpleNamespace(prices={'BOOSTLY_REWARD': 0})) == 0
    db.kv_set('price:BOOSTLY_REWARD', '0')
    assert reward_kop(db, CFG) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_feed', [{}, {'ok': False, 'events': []}])
async def test_invalid_feed_cannot_trigger_release(db, monkeypatch, bad_feed):
    bot(db)
    process_events(db, CFG, [event(), paid()], ts=1)
    monkeypatch.setattr('creator.boostly_tasks.load_hub_key', lambda cfg: 'fake-key')

    async def request(self, method, path, *, params=None, body=None):
        return bad_feed, 'ok'

    monkeypatch.setattr(BoostlyTasksClient, '_request', request)
    result = await poll_events_once(CFG, db)
    assert result == {'ok': False, 'reason': 'invalid_events'}
    assert balance(db) == 0


def test_stale_poll_does_not_release_and_health_tracks_full_drain(db):
    from creator.boostly_rewards import poll_health

    bot(db)
    process_events(db, CFG, [event(), paid()], ts=T, settle=True)
    assert poll_health(db) == (T, T, 0)
    at = T + GUARANTEE_SECONDS
    result = process_events(db, CFG, [], ts=at, settle=True, expected_cursor=1)
    assert result['credited'] == 0 and balance(db) == 0
    assert poll_health(db) == (at, T, 0)
    result = process_events(db, CFG, [], ts=at + 1, settle=True, expected_cursor=2)
    assert result['credited'] == 1 and balance(db) == 50
    assert poll_health(db) == (at + 1, at + 1, 0)


def test_legacy_schema_reopen_preserves_duplicate_credit_history(db):
    from creator.boostly_rewards import poll_health

    first, second = bot(db, 10), bot(db, 20)
    with db.tx() as c:
        c.execute('DROP TABLE boostly_rewards')  # simulate a pre-stage-1 schema
        for bid, owner in ((first, 10), (second, 20)):
            c.execute('INSERT INTO boostly_ops(bot_id,tg_user_id,task_id,owner_id,reward_kop,created_at) VALUES(?,?,?,?,?,?)',
                      (bid, USER, TASK, owner, 50, T))
            db._change_balance(c, owner, 50, 'boostly', 'legacy')
    reopened = DB(db.path)
    try:
        assert poll_health(reopened)[2] == 1
        assert summary(reopened).review == 0
        process_events(reopened, CFG, [event(), paid()], ts=T)
        assert settle_due(reopened, ts=T + GUARANTEE_SECONDS) == 0
        assert balance(reopened) == balance(reopened, 20) == 50
    finally:
        reopened.close()


@pytest.mark.parametrize('data', [
    {'status': 'confirmed', 'id': ''}, {'status': 'confirmed', 'id': None},
    {'status': 'confirmed', 'id': TASK, 'task_id': 'another'},
])
def test_explicit_invalid_check_id_is_not_bare_confirmation(data):
    assert not completion_of(data, TASK).confirmed


def test_nested_response_exclusion_and_unknown_flags():
    assert completion_of({'data': {'id': TASK, 'status': 'confirmed'}, 'paid': False}, TASK).rewardable
    assert not completion_of({'data': {'id': TASK, 'status': 'confirmed'}, 'paid': 'maybe'}, TASK).rewardable
    assert not completion_of({'data': {'id': TASK, 'status': 'confirmed'}, 'op': True}, TASK).rewardable
    assert not completion_of({'id': TASK, 'status': 'confirmed', 'paid': 'maybe'}, TASK).rewardable


@pytest.mark.asyncio
async def test_real_unix_proxy_creates_hold_only_after_issuance(tmp_path, db, monkeypatch):
    import aiohttp

    from creator.boostly_tasks import sock_path, start_proxy, stop_proxy

    bid = bot(db, shown=False)
    cfg = SimpleNamespace(data_dir=tmp_path, prices=CFG.prices)
    token = db.boostly_proxy_token(bid)
    monkeypatch.setattr('creator.boostly_tasks.load_hub_key', lambda cfg: 'fake-hub')

    async def request(self, method, path, *, params=None, body=None):
        if path == '/v1/tasks':
            return {'tasks': [{'id': TASK, 'url': 'https://t.me/fake', 'status': 'issued'}]}, 'ok'
        return {'id': TASK, 'status': 'confirmed'}, 'ok'

    monkeypatch.setattr(BoostlyTasksClient, '_request', request)
    runner = await start_proxy(cfg, db)
    try:
        async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(sock_path(cfg)))) as client:
            headers = {'Authorization': f'Bearer {token}'}
            async with client.post('http://localhost/check', headers=headers, json={'user_id': USER, 'task_id': TASK}) as resp:
                assert (await resp.json())['confirmed'] is True
            assert summary(db).awaiting_payment == 0
            async with client.post('http://localhost/tasks', headers=headers, json={'user_id': USER}) as resp:
                payload = await resp.json()
                assert payload['tasks'][0]['id'] == TASK and 'fake-hub' not in str(payload)
            async with client.post('http://localhost/check', headers=headers, json={'user_id': USER, 'task_id': TASK}) as resp:
                payload = await resp.json()
                assert payload['confirmed'] is True and payload['credited'] is False
            assert summary(db).awaiting_payment == 1 and balance(db) == 0
            async with client.post('http://localhost/check', headers={'Authorization': 'Bearer wrong'}, json={}) as resp:
                assert resp.status == 404
    finally:
        await stop_proxy(runner, cfg)


def test_paid_false_confirmation_awaits_payment_then_credits_after_hold(db):
    bid = bot(db)
    process_events(db, CFG, [event(paid=False)], ts=T, settle=True)
    assert summary(db).awaiting_payment == 1 and summary(db).cancelled == 0
    process_events(db, CFG, [paid()], ts=T + 10, settle=True)
    assert summary(db).paid_held == 1 and balance(db) == 0
    assert process_events(db, CFG, [], ts=T + GUARANTEE_SECONDS - 1, settle=True)['credited'] == 0
    assert process_events(db, CFG, [], ts=T + GUARANTEE_SECONDS, settle=True)['credited'] == 1
    assert balance(db) == 50 and db.boostly_stats(bid) == (1, 50)
    assert process_events(db, CFG, [], ts=T + GUARANTEE_SECONDS + 5, settle=True)['credited'] == 0
    assert balance(db) == 50


def test_paid_false_without_payment_is_never_released(db):
    bot(db)
    process_events(db, CFG, [event(paid=False)], ts=T, settle=True)
    assert process_events(db, CFG, [], ts=T + 99 * 86400, settle=True)['credited'] == 0
    assert balance(db) == 0 and summary(db).awaiting_payment == 1


def test_malformed_non_financial_event_is_skipped_and_cursor_advances(db):
    bot(db)
    rows = [
        {'sequence': 1, 'payload': {'event': 'task.created'}},  # no id/task -> unparseable
        {'id': 'n-2', 'payload': {'event': 'task.created', 'task_id': 'x'}},  # no sequence
        42,
        event('confirmed', 3),
        paid(4),
    ]
    result = process_events(db, CFG, rows, ts=T, settle=True)
    assert result['malformed'] == 3 and db.boostly_event_cursor() == 4
    # Non-financial rows are only logged; the unidentifiable row (42) goes to review.
    assert malformed_count(db) == 1
    assert summary(db).paid_held == 1
    # The next clean poll releases after the hold: the feed never stalls.
    assert process_events(db, CFG, [], ts=T + GUARANTEE_SECONDS, settle=True,
                          expected_cursor=4)['credited'] == 1
    assert balance(db) == 50


def test_malformed_financial_event_recorded_once_for_review_and_never_paid(db):
    bot(db)
    process_events(db, CFG, [event(), paid()], ts=T, settle=True)
    bad = [event('reverted', 3, uid=None), event('paid', 4, task=None)]
    for _ in range(3):  # the same rows re-fetched do not inflate the review counter
        result = process_events(db, CFG, bad, ts=T + 1, settle=True)
        assert result['malformed'] == 2 and result['credited'] == 0
    assert malformed_count(db) == 2 and db.boostly_event_cursor() == 4
    assert db.scalar("SELECT COUNT(*) FROM boostly_events WHERE event_type LIKE 'invalid:missing_identity:%'") == 2
    assert summary(db).paid_held == 1 and balance(db) == 0


@pytest.mark.asyncio
async def test_poison_event_in_feed_does_not_stall_polling(db, monkeypatch):
    bot(db)
    process_events(db, CFG, [event(), paid()], ts=1)
    monkeypatch.setattr('creator.boostly_tasks.load_hub_key', lambda cfg: 'fake-key')
    feeds = [{'events': [42, event('paid', 5, uid=None)]}, {'events': []}]

    async def request(self, method, path, *, params=None, body=None):
        return feeds.pop(0), 'ok'

    monkeypatch.setattr(BoostlyTasksClient, '_request', request)
    first = await poll_events_once(CFG, db)
    assert first['ok'] is True and first['malformed'] == 2 and first['credited'] == 0
    assert balance(db) == 0 and db.boostly_event_cursor() == 5
    second = await poll_events_once(CFG, db)
    assert second['ok'] is True and second['credited'] == 1
    assert balance(db) == 50
