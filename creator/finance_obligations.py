"""Read-only snapshot of creator-side commitments and unsettled operations.

Balances are planning indicators, not a balance sheet or a promise to withdraw.
Child currencies, foreign account balances and external cash are not aggregated.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from creator.db import now

if TYPE_CHECKING:
    from creator.db import DB

PAYMENT_DELAY = 3600
WITHDRAWAL_DELAY = 3 * 86400


@dataclass(frozen=True)
class Obligations:
    positive_users: int
    user_balance_kop: int
    negative_users: int
    user_negative_kop: int
    hosting_bots: int
    hosting_kop: int
    pending_withdrawals: int
    pending_gross_kop: int
    pending_net_kop: int
    delayed_withdrawals: int
    received_jobs: int
    received_known_kop: int
    delayed_payments: int
    payment_inconsistencies: int
    boostly_waiting_kop: int
    boostly_held_kop: int
    boostly_review_count: int
    exchange_reserve_kop: int = 0

    @property
    def balance_reserve_indicator(self) -> int:
        """Positive balances + already-debited pending withdrawal gross (refund exposure)."""
        return self.user_balance_kop + self.pending_gross_kop + self.exchange_reserve_kop


def obligations(db: DB, *, ts: int | None = None) -> Obligations:
    """A single SQLite statement ensures a consistent snapshot while writers are active."""
    stamp = now() if ts is None else ts
    row = db.one("""
        WITH user_totals AS (
            SELECT COALESCE(SUM(balance>0),0) AS positive_users,
                   COALESCE(SUM(CASE WHEN balance>0 THEN balance END),0) AS user_balance_kop,
                   COALESCE(SUM(balance<0),0) AS negative_users,
                   COALESCE(SUM(CASE WHEN balance<0 THEN -balance END),0) AS user_negative_kop
            FROM users
        ), hosting AS (
            SELECT COUNT(*) AS hosting_bots, COALESCE(SUM(hosting_balance),0) AS hosting_kop
            FROM bots WHERE deleted=0 AND hosting_balance>0
        ), withdrawals AS (
            SELECT COUNT(*) AS pending_withdrawals, COALESCE(SUM(amount),0) AS pending_gross_kop,
                   COALESCE(SUM(net),0) AS pending_net_kop,
                   COALESCE(SUM(created_at<=?),0) AS delayed_withdrawals
            FROM withdrawal_requests WHERE status='pending'
        ), jobs AS (
            SELECT COALESCE(SUM(j.status='received'),0) AS received_jobs,
                   COALESCE(SUM(CASE WHEN j.status='received' AND i.status='received' AND i.amount>0
                                     AND i.invoice_id<>'' AND p.charge_id IS NULL THEN i.amount END),0) AS received_known_kop,
                   COALESCE(SUM(j.status='received' AND j.received_at<=?),0) AS delayed_payments,
                   COALESCE(SUM(CASE WHEN i.id IS NULL
                                     OR i.invoice_id IS NULL OR i.invoice_id='' OR i.amount<=0
                                     OR (j.status='received' AND (i.status<>'received' OR p.charge_id IS NOT NULL))
                                     OR (j.status='applied' AND (i.status<>'paid' OR p.charge_id IS NULL
                                         OR p.amount<>i.amount OR p.user_id<>i.user_id OR p.payload<>i.payload))
                                     THEN 1 ELSE 0 END),0)
                   + (SELECT COUNT(*) FROM lave_invoices li WHERE li.status='received' AND NOT EXISTS (
                          SELECT 1 FROM payment_jobs pj WHERE pj.local_id=li.id
                     )) AS payment_inconsistencies
            FROM payment_jobs j LEFT JOIN lave_invoices i ON i.id=j.local_id
            LEFT JOIN payments p ON p.charge_id='lave:' || i.invoice_id
        ), rewards AS (
            SELECT COALESCE(SUM(CASE WHEN status='held' AND paid_at IS NULL THEN reward_kop END),0) AS boostly_waiting_kop,
                   COALESCE(SUM(CASE WHEN status='held' AND paid_at IS NOT NULL THEN reward_kop END),0) AS boostly_held_kop,
                   COALESCE(SUM(status='review'),0) AS boostly_review_count
            FROM boostly_rewards
        )
        SELECT *, (SELECT coalesce(sum((qty-paid-returned)*(reward+fee)),0) FROM ad_campaigns) AS exchange_reserve_kop
        FROM user_totals CROSS JOIN hosting CROSS JOIN withdrawals CROSS JOIN jobs CROSS JOIN rewards
    """, stamp - WITHDRAWAL_DELAY, stamp - PAYMENT_DELAY)
    return Obligations(**dict(row))
