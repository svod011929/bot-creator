"""TGrass wire validation. Provider prices are observations, never owner rewards."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation


def offer_id(value: object) -> int | None:
    if type(value) is int and 0 < value <= 2**63 - 1:
        return value
    return None


def observed_price(value: object) -> str | None:
    if type(value) not in (int, float, str) or len(str(value)) > 64:
        return None
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 <= amount <= Decimal('1000000000000'):
            return None
        if amount.as_tuple().exponent < -12:
            return None
        return format(amount, 'f')
    except (InvalidOperation, ValueError):
        return None


def confirmed_fake(data: object) -> bool | None:
    """None: unconfirmed/malformed; bool: explicitly confirmed, with fraud flag."""
    if not isinstance(data, dict) or data.get('status') != 'subscribed':
        return None
    fake = data.get('is_fake')
    return fake if type(fake) is bool else None


def valid_offers(data: object) -> list[dict] | None:
    if not isinstance(data, dict) or data.get('status') not in ('ok', 'not_ok', 'no_offers'):
        return None
    rows = data.get('offers')
    if not isinstance(rows, list) or len(rows) > 500:
        return None
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or offer_id(row.get('offer_id')) is None or type(row.get('subscribed')) is not bool:
            return None
        oid = row['offer_id']
        if oid in seen:
            return None
        seen.add(oid)
    if data['status'] == 'no_offers' and rows:
        return None
    if data['status'] == 'ok' and any(not row['subscribed'] for row in rows):
        return None
    if data['status'] == 'not_ok' and not any(not row['subscribed'] for row in rows):
        return None
    return rows


def date_bounds(start: str, end: str) -> list[str]:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.isoformat() != start or last.isoformat() != end:
        raise ValueError('Invalid date format')
    length = (last - first).days + 1
    if not 1 <= length <= 30:
        raise ValueError('Invalid date range')
    return [(first + timedelta(days=i)).isoformat() for i in range(length)]


def statistics_rows(data: object, start: str, end: str) -> list[dict]:
    expected = date_bounds(start, end)
    # The old endpoint returned one object; never interpret that as a multi-day total.
    if isinstance(data, dict) and start == end:
        data = [data]
    if not isinstance(data, list) or len(data) != len(expected):
        raise ValueError('Invalid statistics response')
    by_date = {}
    for row in data:
        if not isinstance(row, dict):
            raise ValueError('Invalid statistics row')
        day = row.get('date')
        subs, unsubs = row.get('subs_count'), row.get('unsubs_count')
        income = observed_price(row.get('income'))
        if (not isinstance(day, str) or day not in expected or day in by_date
                or type(subs) is not int or type(unsubs) is not int
                or not 0 <= unsubs <= subs <= 2**63 - 1 or income is None):
            raise ValueError('Invalid statistics row')
        by_date[day] = {'date': day, 'subs_count': subs, 'unsubs_count': unsubs, 'income': Decimal(income)}
    return [by_date[day] for day in expected]
