"""Read-only operational and financial summaries. No provider calls or secret fields."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from creator.db import DB

ATTENTION_FILTERS = ("all", "error", "stopped", "hosting")
ATTENTION_PAGE = 10
ATTENTION_REQUEST = re.compile(r"a:attention(?::([0-9]{1,9})(?::(all|error|stopped|hosting))?)?")
PERIODS = (7, 30, 0)  # rolling days; zero means all recorded history


def parse_attention_request(data: str) -> tuple[int, str] | None:
    match = ATTENTION_REQUEST.fullmatch(data)
    if not match:
        return None
    return int(match[1] or 0), match[2] or "all"


@dataclass(frozen=True)
class AttentionPage:
    total: int
    errors: int
    stopped: int
    hosting: int
    page: int
    pages: int
    filtered_total: int
    rows: list


def attention_page(db: DB, hosting_paid: bool, page: int = 0, flt: str = "all") -> AttentionPage:
    """Count across the whole catalog, then fetch only the requested page (no tokens)."""
    if flt not in ATTENTION_FILTERS:
        raise ValueError("Unknown attention filter")
    hosting = "hosting_balance<=0" if hosting_paid else "0"
    errors = "status='error'"
    stopped = "status='stopped'"
    any_reason = f"({errors} OR {stopped} OR ({hosting}))"
    counts = db.one(
        f"SELECT COUNT(*) AS total, COALESCE(SUM({errors}),0) AS errors, "
        f"COALESCE(SUM({stopped}),0) AS stopped, COALESCE(SUM({hosting}),0) AS hosting "
        f"FROM bots WHERE deleted=0 AND {any_reason}"
    )
    key = {"all": "total", "error": "errors", "stopped": "stopped", "hosting": "hosting"}[flt]
    filtered_total = counts[key]
    pages = max(1, (filtered_total + ATTENTION_PAGE - 1) // ATTENTION_PAGE)
    page = max(0, min(page, pages - 1))
    condition = {"all": any_reason, "error": errors, "stopped": stopped, "hosting": hosting}[flt]
    rows = db.all(
        f"SELECT id, username, status, hosting_balance FROM bots WHERE deleted=0 AND ({condition}) "
        "ORDER BY id DESC LIMIT ? OFFSET ?", ATTENTION_PAGE, page * ATTENTION_PAGE,
    )
    return AttentionPage(counts["total"], counts["errors"], counts["stopped"], counts["hosting"],
                         page, pages, filtered_total, rows)


def period_start(days: int, now_ts: int | None = None) -> int:
    if days not in PERIODS:
        raise ValueError("Unknown reporting period")
    now_ts = int(time.time()) if now_ts is None else now_ts
    return max(0, now_ts - days * 86400) if days else 0


@dataclass(frozen=True)
class FinanceSummary:
    payment_count: int
    payment_total: int
    payment_kinds: dict[str, int]
    user_positive_balances: int
    hosting_positive_balances: int
    pending_withdrawals: int
    pending_withdrawal_net: int
    pending_payment_jobs: int


def finance_summary(db: DB, days: int = 7, now_ts: int | None = None) -> FinanceSummary:
    """Report recorded payments once, plus separately labelled current balance snapshots."""
    since = period_start(days, now_ts)
    payments = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(amount),0) AS amount FROM payments WHERE created_at>=?", since)
    # Never select payloads themselves; only the known purpose prefix, or 'other'.
    groups = db.all(
        "SELECT CASE WHEN payload LIKE 'topup:%' THEN 'topup' "
        "WHEN payload LIKE 'create:%' THEN 'create' WHEN payload LIKE 'host:%' THEN 'host' "
        "WHEN payload LIKE 'vip:%' THEN 'vip' ELSE 'other' END AS kind, SUM(amount) AS amount "
        "FROM payments WHERE created_at>=? GROUP BY kind", since,
    )
    withdrawals = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(net),0) AS net "
                         "FROM withdrawal_requests WHERE status='pending'")
    return FinanceSummary(
        payments["n"], payments["amount"], {r["kind"]: r["amount"] for r in groups},
        db.scalar("SELECT COALESCE(SUM(balance),0) FROM users WHERE balance>0"),
        db.scalar("SELECT COALESCE(SUM(hosting_balance),0) FROM bots WHERE deleted=0 AND hosting_balance>0"),
        withdrawals["n"], withdrawals["net"],
        db.scalar("SELECT COUNT(*) FROM payment_jobs WHERE status='received'"),
    )


@dataclass(frozen=True)
class ProviderSummary:
    name: str
    pending: int
    approved: int
    rejected: int
    disabled: int
    count: int
    gross_credits: int


# Internal fixed table names, never provided by callbacks.
PROVIDERS = (("TGrass", "tgrass_bots", "tgrass_ops"), ("PiarFlow", "pf_bots", "pf_ops"),
             ("Boostly", "boostly_bots", "boostly_ops"))


def provider_summaries(db: DB, days: int = 7, now_ts: int | None = None) -> list[ProviderSummary]:
    """Current registration states of non-deleted bots; historical credits include deleted bots."""
    since = period_start(days, now_ts)
    result = []
    for name, registrations, operations in PROVIDERS:
        states = db.all(f"SELECT p.status, COUNT(*) AS n FROM {registrations} p "
                        "JOIN bots b ON b.id=p.bot_id AND b.deleted=0 GROUP BY p.status")
        counts = {r["status"]: r["n"] for r in states}
        ops = db.one(f"SELECT COUNT(*) AS n, COALESCE(SUM(reward_kop),0) AS amount FROM {operations} "
                     "WHERE created_at>=?", since)
        result.append(ProviderSummary(name, counts.get("pending", 0), counts.get("approved", 0),
                                      counts.get("rejected", 0), counts.get("disabled", 0), ops["n"], ops["amount"]))
    return result


def mgram_registrations(db: DB) -> int:
    """A registration record does not mean live/approved advertising or verified revenue."""
    return db.scalar("SELECT COUNT(*) FROM mgram_bots m JOIN bots b ON b.id=m.bot_id WHERE b.deleted=0")
