"""Recipient-scoped analytics for Telegram and Mini App."""

from datetime import datetime, timedelta, timezone

from creator import monetization as m
from creator.ad_network import TEMPLATES
from creator.money import rub

MSK = timezone(timedelta(hours=3))


def day(ts):
    return datetime.fromtimestamp(ts, MSK).date()


def snapshot(db, uid, period, bid=None, ts=None):
    start, end = m.bounds(period, ts)
    with db.read_snapshot():
        current = m.report(db, uid, period, bot_id=bid, ts=end - 1)
        trend = None
        if start:
            previous = m.report(db, uid, period, bot_id=bid, ts=start - 1).net
            change = current.net - previous
            delta = ("+" if change > 0 else "") + rub(change)
            if previous > 0:
                delta += f" ({change * 100 / previous:+.1f}%)"
            trend = f"Предыдущие {m.PERIODS[period]}: {rub(previous)} · изменение {delta}"
        args = (uid,) if bid is None else (uid, bid)
        scope = "n.owner=?" + (" AND n.bot=?" if bid else "")
        pending, amount, late = db.one(
            f"""SELECT COUNT(*),coalesce(sum(n.publisher),0),
          coalesce(sum(r.created<=?),0) FROM net_sources n JOIN ad_reports r ON n.report=r.id
          WHERE {scope} AND n.paid IS NULL AND r.status='pending' AND r.created<?""",
            end - 1 - 172800,
            *args,
            end,
        )
        where = "b.owner_id=? AND b.deleted=0" + (" AND b.id=?" if bid else "")
        total, connected, ready, op_count = db.one(
            f"""SELECT COUNT(*),count(s.bot),
          count(CASE WHEN b.desired=1 AND b.status='running' AND s.bot IS NOT NULL THEN 1 END),
          count(o.bot)
          FROM bots b LEFT JOIN net_sites s ON b.id=s.bot AND s.owner=b.owner_id
          LEFT JOIN op_sites o ON o.bot=s.bot
          WHERE {where} AND b.template IN (?,?,?,?)""",
            *args,
            *TEMPLATES,
        )
        enabled = all(db.kv_get("exchange:" + k) == "1" for k in ("ads:open", "net:active"))
        tips = []
        if current.penalties:
            worst = max(current.networks, key=lambda x: x.penalties)
            tips.append(f"{worst.name}: списано {rub(worst.penalties)} за отписки. Проверьте сроки подписки в заданиях.")
        if late:
            tips.append(f"На проверке от двух суток: {late}. Если проверка затянулась, обратитесь в поддержку.")
        if total and not enabled:
            tips.append("Приём заданий сети приостановлен. Настройки площадок сохранены.")
        elif total > connected:
            tips.append(f"Можно подключить к Сети Креатора ещё ботов: {total - connected}.")
        if connected > ready:
            tips.append(f"Проверьте запуск подключённых ботов: {connected - ready} сейчас не в работе.")
        if ready and enabled and not pending and not any(n.name == "Сеть Креатора" for n in current.networks):
            tips.append("Нет начислений сети. Проверьте минимальную ставку и фильтр автопроверки в настройках площадки.")
        if not tips:
            tips.append(
                "Сравните нетто по ботам перед размещением новых заданий."
                if not bid and current.net > 0
                else "Проверьте условия подключения рекламных сетей в карточке бота."
            )
        top, points = breakdown(db, uid, bid, start, end)
        return current, dict(
            trend=trend,
            pending=pending,
            amount=rub(amount),
            connected=connected,
            ready=ready,
            eligible=total,
            op_count=op_count,
            enabled=enabled,
            tips=tips,
            top=top,
            points=points,
        )


def breakdown(db, uid, bid, start, end):
    if bid and not start:
        return [], []
    queries = []
    params = []
    for table, bot, owner, stamp, value in [
        *((table, "bot_id", "owner_id", "created_at", "reward_kop") for _, _, table in m.NETWORKS),
        ("unsubscribe_penalties", "bot_id", "owner_id", "created_at", "-amount"),
        ("net_sources", "bot", "owner", "paid", "publisher"),
    ]:
        sql = f"SELECT {bot} bid,{stamp} ts,{value} amount FROM {table} WHERE {owner}=? AND {stamp}>=? AND {stamp}<?"
        params.extend((uid, start, end))
        if table == "unsubscribe_penalties":
            sql += " AND provider IN ('tgrass','piarflow','boostly')"
        if bid:
            sql += f" AND {bot}=?"
            params.append(bid)
        queries.append(sql)
    flow = "WITH flow AS (" + " UNION ALL ".join(queries) + ") "
    top = []
    if not bid:
        for bot, name, net in db.all(
            flow
            + """SELECT bid,b.username,sum(amount) FROM flow JOIN bots b ON b.id=bid
             WHERE b.owner_id=? AND b.deleted=0 GROUP BY bid HAVING sum(amount)>0 ORDER BY 3 DESC,1 LIMIT 5""",
            *params,
            uid,
        ):
            label = "@" + name if name and m.USERNAME.fullmatch(name) else f"Бот #{bot}"
            top.append(dict(id=str(bot), label=label, net=rub(net)))
    points = []
    if start:
        daily = dict(db.all(flow + "SELECT date(ts,'unixepoch','+3 hours'),sum(amount) FROM flow GROUP BY 1", *params))
        first, last = day(start), day(end - 1)
        for i in range((last - first).days + 1):
            date = first + timedelta(days=i)
            value = daily.get(str(date), 0)
            points.append(dict(day=str(date), net_kop=value, net=rub(value), partial=date in (first, last)))
    return top, points


def lines(data):
    result = [data["trend"]] if data["trend"] else []
    if data["eligible"]:
        result.append(f"Сеть Креатора · подключено {data['connected']} из {data['eligible']}"
                      f" · запущено {data['ready']} · ОП {data['op_count']}")
    if data["pending"]:
        result.append(f"Сейчас на проверке: {data['pending']} · {data['amount']} (в доход не включено)")
    return result + ["💡 " + t for t in data["tips"]]


def platform(db, period):
    start, end = m.bounds(period)
    count, workers, publishers, fees = db.one(
        """SELECT count(*),
        coalesce(sum(CASE WHEN EXISTS(SELECT 1 FROM op_orders WHERE campaign=c.id) THEN 0 ELSE c.reward END),0),
      coalesce(sum(n.publisher),0),coalesce(sum(f.amount),0) FROM net_sources n
      JOIN exchange_fees f ON n.report=f.report JOIN ad_campaigns c ON n.campaign=c.id
      WHERE n.paid>=? AND n.paid<?""",
        start,
        end,
    )
    return dict(
        count=count,
        workers=rub(workers),
        publishers=rub(publishers),
        fees=rub(fees),
        total=rub(workers + publishers + fees),
        sites=db.scalar("SELECT count(*) FROM net_sites"),
    )
