"""Reconciled daily provider observations and Creator-only economics in kopecks."""

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from creator.money import parse_rub, rub
from creator.ui import btn, ikb

MSK = timezone(timedelta(hours=3))
NETWORKS = (("tgrass", "TGrass", "tgrass_ops", "TGRASS_REWARD"), ("piarflow", "PiarFlow", "pf_ops", "PIARFLOW_REWARD"))
KEY = "econ:plan712"
DAY = 86400
log = logging.getLogger(__name__)


def parse(text):
    parts = text.replace("%", "").replace("₽", "").replace(";", " ").split()
    if len(parts) != 2:
        raise ValueError
    cost, margin = map(parse_rub, parts)
    if cost is None or margin is None or not 0 <= margin < 10000 or not 0 <= cost <= 99999999999:
        raise ValueError
    return cost, margin


def period(ts, days=7):
    end = datetime.fromtimestamp(ts, MSK).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(end.timestamp()) - days * DAY, int(end.timestamp())


def date_at(ts):
    return datetime.fromtimestamp(ts, MSK).date().isoformat()


def kop(value):
    d = Decimal(str(value))
    if not d.is_finite() or not 0 <= d <= 10**12:
        raise ValueError
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def sources(db, net):
    table, field = ("tgrass_bots", "api_key") if net == "tgrass" else ("pf_bots", "pf_bot_id")
    return db.all(f"""SELECT s.bot_id, s.{field} AS source FROM {table} s JOIN bots b ON b.id=s.bot_id
        WHERE s.status='approved' AND s.mode='factory' AND b.deleted=0 AND s.{field} IS NOT NULL AND s.{field}<>''
        AND NOT EXISTS(SELECT 1 FROM {table} other WHERE other.bot_id!=s.bot_id AND other.status='approved'
          AND other.{field}=s.{field}) ORDER BY s.bot_id""")


def relays(db, net):
    table = "tgrass_bots" if net == "tgrass" else "pf_bots"
    return db.all(f"""SELECT s.bot_id,s.api_key FROM {table} s JOIN bots b ON b.id=s.bot_id
        WHERE s.status='approved' AND s.mode='relay' AND b.deleted=0""")


def store_day(db, net, bid, day, n, amount, ts):
    if type(n) is not int or not 0 <= n <= 10**9:
        raise ValueError
    with db.tx() as c:
        c.execute(
            """INSERT INTO eco_network VALUES(?,?,?,?,?,?)
                  ON CONFLICT(network,bot_id,day) DO UPDATE SET subs=excluded.subs,
                  income=excluded.income,seen=excluded.seen WHERE excluded.seen>=eco_network.seen""",
            (net, bid, day, n, kop(amount), ts),
        )


async def sync(ctx, ts, delay=0.25):
    start, end = period(ts)
    dates = [date_at(t) for t in range(start, end, DAY)]
    for net, *_ in NETWORKS:
        svc = getattr(ctx, net, None)
        if not svc:
            continue
        targets = [tuple(r) for r in sources(ctx.db, net)]
        hub_keys = {r[1] for r in relays(ctx.db, net)}
        if len(hub_keys) == 1 and (hub_key := next(iter(hub_keys))):
            source = hub_key
            if net == "piarflow":
                hub = svc._read_hub_file()
                source = hub.get("bot_id") if hub.get("api_key") == hub_key else None
            if source and str(source) not in {str(v) for _, v in targets}:
                targets.append((0, source))
        for bid, source in targets:
            try:
                if net == "tgrass":
                    await asyncio.sleep(delay)
                    data = await svc.client.statistics_range(source, dates[0], dates[-1])
                    if sorted(r["date"] for r in data) != dates:
                        raise ValueError
                    for r in data:
                        store_day(ctx.db, net, bid, r["date"], r["subs_count"], r["income"], ts)
                else:
                    for date in reversed(dates):
                        if date != dates[-1] and ctx.db.scalar(
                            "SELECT 1 FROM eco_network WHERE network=? AND bot_id=? AND day=? AND seen>?",
                            net,
                            bid,
                            date,
                            ts - DAY,
                        ):
                            continue
                        await asyncio.sleep(delay)
                        st = await svc.client.stats(int(source), date)
                        if st.get("date", date) != date:
                            raise ValueError
                        n = st["sold_subs"]
                        store_day(ctx.db, net, bid, date, int(n) if str(n).isdecimal() else n, st["earned"], ts)
                ctx.db.kv_set(f"econ:fail:{net}:{bid}", "0")
            except Exception:
                ctx.db.kv_set(f"econ:fail:{net}:{bid}", "1")
                log.warning("Economics: incomplete report %s bot=%s", net, bid)
    ctx.db.kv_set("econ:last_sync", str(ts))


async def monitor(ctx):
    while True:
        try:
            now = int(time.time())
            if now - int(ctx.db.kv_get("econ:last_sync") or 0) >= 3600:
                await sync(ctx, now)
        except Exception:
            log.warning("Economic sync unavailable")
        await asyncio.sleep(120)


def rate(income, count, margin):
    return income * (10000 - margin) // (10000 * count) if count else None


def hosting(cost, margin, bot_days):
    denominator = 30 * bot_days * (10000 - margin)
    return (cost * 7 * 10000 + denominator - 1) // denominator if denominator else None


def network(db, net, table, start, end, ts, margin):
    ops = db.all(
        f"SELECT bot_id,COUNT(*),SUM(reward_kop) FROM {table} WHERE created_at>=? AND created_at<? GROUP BY bot_id", start, end
    )
    count = sum(r[1] for r in ops)
    gross = sum(r[2] for r in ops)
    penalty = db.scalar(
        "SELECT COALESCE(SUM(amount),0) FROM unsubscribe_penalties WHERE provider=? AND created_at>=? AND created_at<?",
        net,
        start,
        end,
    )
    shared = {r[0] for r in relays(db, net)}
    expected = {r[0] for r in sources(db, net)} | {r[0] for r in ops if r[0] not in shared}
    if shared:
        expected.add(0)
    rows = db.all(
        "SELECT bot_id,COUNT(*),SUM(income),SUM(subs),MIN(seen) FROM eco_network "
        "WHERE network=? AND day>=? AND day<? GROUP BY bot_id",
        net,
        date_at(start),
        date_at(end),
    )
    complete = {r[0] for r in rows if r[1] == 7 and r[4] >= ts - 2 * DAY}
    # Hub reports are aggregate. Reject overlap or unexplained hub traffic.
    complete = {bid for bid in complete if db.kv_get(f"econ:fail:{net}:{bid}") != "1"}
    overlap = any(r[0] in shared for r in rows)
    hub_count = sum(r[1] for r in ops if r[0] in shared)
    hub_subs = sum(r[3] for r in rows if r[0] == 0)
    expected.update(r[0] for r in rows)
    income = sum(r[2] for r in rows)
    subs = sum(r[3] for r in rows)
    valid = (
        bool(expected) and complete == expected and not overlap and hub_subs == hub_count and (0 not in expected or bool(shared))
    )
    limit = rate(income, count, margin) if valid else None
    return dict(
        income=income,
        count=count,
        gross=gross,
        penalty=penalty,
        net=gross - penalty,
        subs=subs,
        valid=valid,
        shared=bool(shared),
        coverage=f"{len(complete)}/{len(expected)}",
        limit=limit,
    )


def report(ctx, ts=None):
    ts = int(time.time()) if ts is None else ts
    db = ctx.db
    start, end = period(ts)
    plan = db.kv_get(KEY)
    cost, margin = json.loads(plan) if plan else (0, 0)
    with db.read_snapshot():
        active = db.scalar("SELECT COUNT(*) FROM bots WHERE deleted=0 AND desired=1 AND status='running'")
        hist = db.one("SELECT COALESCE(SUM(days),0),COALESCE(SUM(amount),0) FROM eco_host WHERE ts>=? AND ts<?", start, end)
        since = int(db.kv_get("econ:since") or ts)
        estimate = since > start
        days = active * 7 if estimate else hist[0]
        price = hosting(cost, margin, days)
        title = f"📊 <b>Экономика · {date_at(start)} — {date_at(end - 1)} МСК</b>"
        lines = [title]
        if plan:
            lines.append(f"Сервер · {rub(cost)} / 30 дней   |   Маржа · {margin / 100:g}%")
        else:
            lines.append("Укажите стоимость сервера за месяц и целевую маржу, чтобы рассчитать ставки.")
        lines += [
            "",
            "🏠 <b>Хостинг</b>",
            f"Запущено · {active}   |   Списано за {hist[0]} ботодней · {rub(hist[1])}",
            "Пока нет полной недели списаний. Прогноз по работающим ботам."
            if estimate
            else "Расчёт по фактически обслуженным ботодням за неделю.",
            f"Сейчас {rub(ctx.price('HOSTING_DAY_PRICE'))} в сутки",
        ]
        if plan:
            lines.append(
                f"Минимум для цели · <b>{rub(price)}</b> за бота в сутки"
                if price is not None
                else "Недостаточно данных о ботах для расчёта."
            )
        total = 0
        covered = True
        for net, name, table, key in NETWORKS:
            item = network(db, net, table, start, end, ts, margin)
            total += item["income"] - item["net"]
            covered &= item["valid"] or item["coverage"] == "0/0"
            lines += [
                "",
                f"<b>{name}</b> · отчёты источников {item['coverage']}",
                f"Сеть · {rub(item['income']) if item['valid'] else 'неполные данные'} · подписок {item['subs']}",
                f"Владельцам · {item['count']} начислений на {rub(item['gross'])}, возврат за отписки {rub(item['penalty'])}",
                f"После корректировок · {rub(item['net'])}",
            ]
            if item["shared"]:
                lines.append(
                    "Общий ключ учтён один раз."
                    if item["valid"]
                    else "Проверьте общий ключ и совпадение подписок хаба с начислениями."
                )
            if item["count"]:
                lines.append(
                    f"Среднее начисление · {rub((item['gross'] + item['count'] // 2) // item['count'])} "
                    f"· тариф {rub(ctx.price(key))}"
                )
            if plan and item["limit"] is not None:
                lines.append(f"Для цели платить до <b>{rub(item['limit'])}</b> за ОП")
                if ctx.price(key) > item["limit"]:
                    lines.append("⚠️ Действующая ставка выше расчётной.")
            elif plan:
                lines.append("Нужны отчёты за 7 дней без пропусков и хотя бы одно начисление.")
        tx = dict(
            db.all("SELECT kind,SUM(amount) FROM transactions WHERE created_at>=? AND created_at<? GROUP BY kind", start, end)
        )
        collected = db.scalar("SELECT COALESCE(SUM(amount),0) FROM payments WHERE created_at>=? AND created_at<?", start, end)
        direct = db.scalar(
            """SELECT COALESCE(SUM(i.amount),0) FROM lave_invoices i JOIN payment_jobs j ON j.local_id=i.id
                 WHERE j.status='applied' AND j.applied_at>=? AND j.applied_at<? AND
                 (i.payload LIKE 'vip:%' OR i.payload LIKE 'create:%')
                 AND (j.result_text LIKE '✅%' OR j.result_text LIKE '👑%')""",
            start,
            end,
        )
        paid, fees = db.one(
            "SELECT COALESCE(SUM(net),0),COALESCE(SUM(fee),0) FROM withdrawal_requests "
            "WHERE status='paid' AND resolved_at>=? AND resolved_at<?",
            start,
            end,
        )
        sales = direct - tx.get("create", 0) - tx.get("vip", 0)
        resale = -tx.get("resale_buy", 0) - tx.get("resale_sell", 0)
        expenses = sum(tx.get(k, 0) for k in ("ref", "idea_reward", "boostly"))
        lines += [
            "",
            "🧾 <b>Операции Creator</b>",
            f"Получено платежей · {rub(collected)}    |    Выплачено · {rub(paid)}",
            f"Создание и VIP · {rub(sales)}    |    Комиссии · {rub(fees + resale)}",
            f"Партнёрские, идеи, Boostly · {rub(expenses)}",
            f"Возвраты на баланс · {rub(tx.get('refund', 0))}   |   Ручные правки · {rub(tx.get('admin', 0))}",
        ]
        if plan:
            portion = (cost * 7 + 15) // 30
            lines.append(f"Расход сервера за 7 дней · {rub(portion)}")
            if covered and not estimate:
                lines.append(
                    f"Результат по учтённым операциям · {rub(total + hist[1] + sales + fees + resale - expenses - portion)}"
                )
        last = db.kv_get("econ:last_sync")
        lines += [
            "",
            "Последний опрос · " + (datetime.fromtimestamp(int(last), MSK).strftime("%d.%m %H:%M МСК") if last else "ожидается"),
            "Маржа — доля выручки. Хостинг покрывает сервер отдельно. Ставка ОП учитывает доход сети на одно "
            "локальное начисление без расчёта на будущие штрафы.",
            "Платежи и выплаты показаны отдельно от выручки. Доход сетей — по их отчётам. Внешние комиссии, "
            "налоги и прямые доходы MGRAM сюда не входят.",
        ]
    return "\n".join(lines), ikb(
        [btn("⚙️ Сервер и маржа", "eco:setup"), btn("🔄 Обновить", "eco:auto")],
        [btn("🧾 Все операции", "eco:ledger"), btn("💰 Тарифы", "a:prices")],
        [btn("← Экономика", "eco:home")],
    )


def ledger(ctx):
    start, end = period(int(time.time()))
    rows = ctx.db.all(
        "SELECT kind,COUNT(*),SUM(amount) FROM transactions WHERE created_at>=? AND created_at<? GROUP BY kind", start, end
    )
    import html

    from creator.handlers.cabinet import KIND_TEXT

    lines = ["🧾 <b>Движение внутренних балансов за 7 дней</b>", "Количество операций и изменение балансов пользователей"]
    for k, n, amount in rows:
        lines.append(f"{html.escape(KIND_TEXT.get(k, k))} · {n} · {rub(amount)}")
    if not rows:
        lines.append("Нет операций.")
    return "\n".join(lines), ikb([btn("← Авторасчёт", "eco:auto")])
