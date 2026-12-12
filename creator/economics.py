"""Read-only financial planning. Scenarios never change rates, balances or payouts.

All money inputs and results use integer RUB kopecks, except Boostly's native
USD 1/10000. No inferred FX rates or cross-period cash/accrual profit estimates.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from creator.finance_center import MAX_AMOUNT, activity_report, month_bounds, parse_amount
from creator.finance_evidence import compare_month
from creator.withdrawals import fee_split

if TYPE_CHECKING:
    from creator.db import DB

NETWORK_NAMES = {"tgrass": "TGrass", "piarflow": "PiarFlow", "boostly": "Boostly", "mgram": "MGRAM"}
RATE_KEYS = {"tgrass": "TGRASS_REWARD", "piarflow": "PIARFLOW_REWARD", "boostly": "BOOSTLY_REWARD"}
MAX_BOTS = 1_000_000
MAX_TASKS = 100_000_000


def _int(value: int, maximum: int, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Invalid scenario input")
    return value


def _count(raw: str, maximum: int, minimum: int = 0) -> int:
    if not re.fullmatch(r"[0-9]{1,9}", raw):
        raise ValueError("Invalid count")
    return _int(int(raw), maximum, minimum)


def _money(raw: str) -> int:
    amount = parse_amount(raw)
    if amount is None:
        raise ValueError("Unknown scenario amount")
    return amount


def _fields(raw: str, number: int) -> list[str]:
    if not isinstance(raw, str) or len(raw) > 160:
        raise ValueError("Invalid scenario input")
    fields = [part.strip() for part in raw.split(";")]
    if len(fields) != number:
        raise ValueError("Invalid scenario fields")
    return fields


def _ceil_div(amount: int, positive: int) -> int:
    return -(-amount // positive)


@dataclass(frozen=True)
class HostingScenario:
    bots: int
    days: int
    price: int
    variable_per_day: int
    fixed: int

    def __post_init__(self) -> None:
        _int(self.bots, MAX_BOTS)
        _int(self.days, 366, 1)
        for value in (self.price, self.variable_per_day, self.fixed):
            _int(value, MAX_AMOUNT)

    @property
    def revenue(self) -> int:
        return self.bots * self.days * self.price

    @property
    def costs(self) -> int:
        return self.fixed + self.bots * self.days * self.variable_per_day

    @property
    def net(self) -> int:
        return self.revenue - self.costs

    @property
    def break_even_bots(self) -> int | None:
        contribution = self.days * (self.price - self.variable_per_day)
        if contribution <= 0:
            return 0 if self.fixed == 0 and contribution == 0 else None
        return _ceil_div(self.fixed, contribution)

    @property
    def break_even_price(self) -> int | None:
        if self.bots == 0:
            return None
        return self.variable_per_day + _ceil_div(self.fixed, self.bots * self.days)

    def at_price(self, price: int) -> HostingScenario:
        return HostingScenario(self.bots, self.days, price, self.variable_per_day, self.fixed)


def parse_hosting(raw: str) -> HostingScenario:
    bots, days, price, variable, fixed = _fields(raw, 5)
    return HostingScenario(_count(bots, MAX_BOTS), _count(days, 366, 1), _money(price), _money(variable), _money(fixed))


@dataclass(frozen=True)
class NetworkScenario:
    tasks: int
    receipt_per_task: int
    reward_per_task: int
    cost_per_task: int
    reserve_percent: int

    def __post_init__(self) -> None:
        _int(self.tasks, MAX_TASKS)
        for value in (self.receipt_per_task, self.reward_per_task, self.cost_per_task):
            _int(value, MAX_AMOUNT)
        _int(self.reserve_percent, 100)

    @property
    def risk_per_task(self) -> int:
        # Conservative per-task rounding: fractional kopecks reserved upward.
        return _ceil_div(self.receipt_per_task * self.reserve_percent, 100)

    @property
    def adjusted_receipt(self) -> int:
        return self.receipt_per_task - self.risk_per_task

    @property
    def contribution(self) -> int:
        return self.adjusted_receipt - self.reward_per_task - self.cost_per_task

    @property
    def result(self) -> int:
        return self.tasks * self.contribution

    @property
    def max_reward(self) -> int | None:
        remaining = self.adjusted_receipt - self.cost_per_task
        return remaining if remaining >= 0 else None

    @property
    def min_receipt(self) -> int | None:
        # adjusted receipt == floor(receipt * (100 - reserve) / 100).
        required = self.reward_per_task + self.cost_per_task
        if required == 0:
            return 0
        if self.reserve_percent == 100:
            return None
        return _ceil_div(required * 100, 100 - self.reserve_percent)

    def at_reward(self, reward: int) -> NetworkScenario:
        return NetworkScenario(self.tasks, self.receipt_per_task, reward, self.cost_per_task, self.reserve_percent)


def parse_network(raw: str) -> NetworkScenario:
    tasks, receipt, reward, cost, reserve = _fields(raw, 5)
    return NetworkScenario(_count(tasks, MAX_TASKS), _money(receipt), _money(reward), _money(cost), _count(reserve, 100))


@dataclass(frozen=True)
class WithdrawalScenario:
    amount: int
    percent: int
    external_cost: int

    def __post_init__(self) -> None:
        _int(self.amount, MAX_AMOUNT, 1)
        _int(self.percent, 100)
        _int(self.external_cost, MAX_AMOUNT)

    @property
    def fee(self) -> int:
        return fee_split(self.amount, self.percent)[0]

    @property
    def net(self) -> int:
        return fee_split(self.amount, self.percent)[1]

    @property
    def contribution(self) -> int:
        return self.fee - self.external_cost

    @property
    def minimum_percent(self) -> int | None:
        # Match the existing upward rounding and require a positive client payout.
        for percent in range(100):
            fee, net = fee_split(self.amount, percent)
            if net > 0 and fee >= self.external_cost:
                return percent
        return None

    def at_percent(self, percent: int) -> WithdrawalScenario:
        return WithdrawalScenario(self.amount, percent, self.external_cost)


def parse_withdrawal(raw: str) -> WithdrawalScenario:
    amount, percent, cost = _fields(raw, 3)
    return WithdrawalScenario(_money(amount), _count(percent, 100), _money(cost))


@dataclass(frozen=True)
class BoostlyCohort:
    total: int
    matched: int
    publisher_minor: int
    owner_kop: int

    @property
    def excluded(self) -> int:
        return self.total - self.matched

    @property
    def minimum_fx_kop(self) -> int | None:
        """Kopecks per USD needed to cover only matched owner credits, no other cost."""
        return _ceil_div(self.owner_kop * 10_000, self.publisher_minor) if self.publisher_minor else None


def boostly_cohort(db: DB, month: str, *, ts: int | None = None) -> BoostlyCohort:
    """Match one release operation to one valid paid/released hub record.

    Select by local credit month, not provider payment month. Historical rows,
    duplicate hub credits (even outside this month), current disputes, incomplete
    or inconsistent matches are excluded, not silently valued at zero.
    """
    start, end = month_bounds(month, ts=ts)
    row = db.one("""
        WITH candidates AS (
            SELECT o.id, o.reward_kop, r.publisher_minor,
                   CASE WHEN r.status='released' AND typeof(r.publisher_minor)='integer' AND r.publisher_minor>0
                     AND r.paid_at IS NOT NULL AND r.paid_at<=o.created_at
                     AND r.eligible_at<=o.created_at AND r.bot_id=o.bot_id AND r.owner_id=o.owner_id
                     AND r.reward_kop=o.reward_kop AND typeof(o.reward_kop)='integer' AND o.reward_kop>=0
                     AND NOT EXISTS (SELECT 1 FROM boostly_ops other
                         WHERE other.tg_user_id=o.tg_user_id AND other.task_id=o.task_id AND other.id<>o.id)
                   THEN 1 ELSE 0 END AS matched
            FROM boostly_ops o LEFT JOIN boostly_rewards r
            ON r.tg_user_id=o.tg_user_id AND r.task_id=o.task_id
            WHERE o.created_at>=? AND o.created_at<?
        )
        SELECT COUNT(*) AS total, COALESCE(SUM(matched),0) AS matched,
               COALESCE(SUM(CASE WHEN matched=1 THEN publisher_minor END),0) AS publisher_minor,
               COALESCE(SUM(CASE WHEN matched=1 THEN reward_kop END),0) AS owner_kop
        FROM candidates
    """, start, end)
    return BoostlyCohort(**dict(row))


def network_month(db: DB, month: str, *, ts: int | None = None) -> tuple:
    """Cash evidence and accruals are distinct observations, never subtracted as profit."""
    return compare_month(db, month, ts=ts), activity_report(db, month, ts=ts)
