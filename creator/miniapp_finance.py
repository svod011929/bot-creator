"""Read-only creator finance reports. No payout details, external calls or balance writes."""
from __future__ import annotations

from typing import TYPE_CHECKING

from creator.finance_center import (
    CASH_CATEGORIES,
    CASH_IN,
    CASH_OUT,
    MIN_MONTH,
    activity_report,
    cash_history,
    cash_report,
    month_bounds,
    shift_month,
    usd_minor,
)
from creator.finance_evidence import compare_month
from creator.finance_obligations import PAYMENT_DELAY, WITHDRAWAL_DELAY
from creator.money import rub

if TYPE_CHECKING:
    from creator.db import DB
    from creator.finance_obligations import Obligations

SECTIONS = ("overview", "payments", "withdrawals", "reconcile", "activity")
PAYMENT_FILTERS = ("ledger", "received", "applied", "issues")
WITHDRAWAL_FILTERS = ("all", "pending", "paid", "rejected")
PAGE_SIZE = 12


def _money(amount: int | None) -> str | None:
    return None if amount is None else rub(amount)


def _direction(report, keys: dict) -> dict:
    values = [report.entries[key].amount for key in keys]
    known = sum(value is not None for value in values)
    amount = sum(value for value in values if value is not None) if known else None
    return {"amount": _money(amount), "known": known, "total": len(values), "kop": amount}


def trend(db: DB, month: str, *, ts: int) -> list[dict]:
    """Six UTC months through the selection. Partial totals remain explicitly partial."""
    result = []
    for offset in range(-5, 1):
        key = shift_month(month, offset)
        if key < MIN_MONTH:
            continue
        report = cash_report(db, key, ts=ts)
        result.append({"month": key, "incoming": _direction(report, CASH_IN), "outgoing": _direction(report, CASH_OUT),
                       "net": _money(report.net)})
    # Send bounded chart coordinates, not large integers for JS monetary arithmetic.
    maximum = max((row[key]["kop"] or 0 for row in result for key in ("incoming", "outgoing")), default=0)
    for row in result:
        for key in ("incoming", "outgoing"):
            item = row[key]
            amount = item.pop("kop")
            item["bar"] = None if amount is None else (round(amount * 1000 / maximum) if maximum else 0)
    return result


def obligation_details(commit: Obligations) -> dict:
    return {"positive_users": commit.positive_users, "user_balances": rub(commit.user_balance_kop),
            "negative_users": commit.negative_users, "negative_balances": rub(commit.user_negative_kop),
            "hosting_bots": commit.hosting_bots, "hosting": rub(commit.hosting_kop),
            "pending_gross": rub(commit.pending_gross_kop), "received_known": rub(commit.received_known_kop),
            "boostly_waiting": rub(commit.boostly_waiting_kop), "boostly_held": rub(commit.boostly_held_kop)}


def _page(total: int, page: int, size: int = PAGE_SIZE) -> dict:
    pages = max(1, (total + size - 1) // size)
    return {"total": total, "page": min(page, pages - 1), "pages": pages}


def payments(db: DB, month: str, status: str, page: int, *, ts: int) -> dict:
    start, end = month_bounds(month, ts=ts)
    if status == "ledger":
        summary = db.one("SELECT COUNT(*) AS n,COALESCE(SUM(amount),0) AS amount FROM payments "
                         "WHERE created_at>=? AND created_at<?", start, end)
        meta = _page(summary["n"], page)
        rows = db.all("SELECT user_id,amount,created_at,CASE WHEN substr(charge_id,1,5)='lave:' "
                      "THEN 'LavePay' ELSE 'Telegram / другое' END AS source FROM payments "
                      "WHERE created_at>=? AND created_at<? ORDER BY created_at DESC,charge_id DESC LIMIT ? OFFSET ?",
                      start, end, PAGE_SIZE, meta["page"] * PAGE_SIZE)
        return {**meta, "status": status, "amount": rub(summary["amount"]), "scope": "month",
                "items": [{"user_id": str(r["user_id"]), "amount": rub(r["amount"]), "at": r["created_at"],
                           "source": r["source"]} for r in rows]}
    if status == "issues":
        # Same definitions as the obligation signal; also show received invoices without a job.
        sql = """
            WITH issues AS (
                SELECT j.local_id AS id,i.user_id,j.received_at AS at,'job' AS kind
                FROM payment_jobs j LEFT JOIN lave_invoices i ON i.id=j.local_id
                LEFT JOIN payments p ON p.charge_id='lave:' || i.invoice_id
                WHERE i.id IS NULL OR i.invoice_id IS NULL OR i.invoice_id='' OR i.amount<=0
                   OR (j.status='received' AND (i.status<>'received' OR p.charge_id IS NOT NULL))
                   OR (j.status='applied' AND (i.status<>'paid' OR p.charge_id IS NULL OR p.amount<>i.amount
                                             OR p.user_id<>i.user_id OR p.payload<>i.payload))
                UNION ALL
                SELECT i.id,i.user_id,i.created_at,'invoice' FROM lave_invoices i
                WHERE i.status='received' AND NOT EXISTS (SELECT 1 FROM payment_jobs j WHERE j.local_id=i.id)
            )
        """
        meta = _page(db.scalar(sql + " SELECT COUNT(*) FROM issues"), page)
        rows = db.all(sql + " SELECT * FROM issues ORDER BY at DESC,id DESC,kind LIMIT ? OFFSET ?",
                      PAGE_SIZE, meta["page"] * PAGE_SIZE)
        return {**meta, "status": status, "scope": "current", "amount": None,
                "items": [{"id": str(r["id"]), "user_id": None if r["user_id"] is None else str(r["user_id"]),
                           "at": r["at"], "kind": r["kind"]} for r in rows]}
    # Received jobs form a current backlog across all months. Applied jobs are dated by application, not receipt.
    where, args = ("j.status='received'", []) if status == "received" else (
        "j.status='applied' AND j.applied_at>=? AND j.applied_at<?", [start, end])
    relation = "payment_jobs j LEFT JOIN lave_invoices i ON i.id=j.local_id"
    meta = _page(db.scalar(f"SELECT COUNT(*) FROM {relation} WHERE {where}", *args), page)
    date = "j.received_at" if status == "received" else "j.applied_at"
    rows = db.all(f"SELECT j.local_id,j.received_at,j.applied_at,i.user_id,i.amount,"
                  "CASE WHEN i.id IS NULL OR i.invoice_id IS NULL OR i.invoice_id='' OR i.amount<=0 "
                  "OR (j.status='received' AND (i.status<>'received' OR p.charge_id IS NOT NULL)) "
                  "OR (j.status='applied' AND (i.status<>'paid' OR p.charge_id IS NULL OR p.amount<>i.amount "
                  "OR p.user_id<>i.user_id OR p.payload<>i.payload)) THEN 1 ELSE 0 END AS mismatch "
                  f"FROM {relation} LEFT JOIN payments p ON p.charge_id='lave:' || i.invoice_id WHERE {where} "
                  f"ORDER BY {date} DESC,j.local_id DESC LIMIT ? OFFSET ?", *args, PAGE_SIZE, meta["page"] * PAGE_SIZE)
    return {**meta, "status": status, "scope": "current" if status == "received" else "month", "amount": None,
            "items": [{"id": str(r["local_id"]), "user_id": None if r["user_id"] is None else str(r["user_id"]),
                       "amount": rub(r["amount"]) if not r["mismatch"] and r["amount"] is not None else None,
                       "at": r["received_at"] if status == "received" else r["applied_at"],
                       "delayed": status == "received" and r["received_at"] <= ts - PAYMENT_DELAY,
                       "mismatch": bool(r["mismatch"])} for r in rows]}


def withdrawals(db: DB, month: str, status: str, page: int, *, ts: int) -> dict:
    start, end = month_bounds(month, ts=ts)
    where, args = ["status IN ('pending','paid','rejected')"], []
    if status != "pending":
        where.append("created_at>=? AND created_at<?")
        args.extend((start, end))
    if status != "all":
        where.append("status=?")
        args.append(status)
    condition = " AND ".join(where)
    summary = db.one("SELECT COUNT(*) AS n,COALESCE(SUM(amount),0) AS gross,COALESCE(SUM(net),0) AS net "
                     f"FROM withdrawal_requests WHERE {condition}", *args)
    meta = _page(summary["n"], page)
    rows = db.all("SELECT id,user_id,amount,net,fee,status,created_at,resolved_at "
                  f"FROM withdrawal_requests WHERE {condition} ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?",
                  *args, PAGE_SIZE, meta["page"] * PAGE_SIZE)
    return {**meta, "status": status, "scope": "current" if status == "pending" else "month",
            "gross": rub(summary["gross"]), "net": rub(summary["net"]),
            "items": [{"id": str(r["id"]), "user_id": str(r["user_id"]), "gross": rub(r["amount"]),
                       "net": rub(r["net"]), "fee": rub(r["fee"]), "status": r["status"], "at": r["created_at"],
                       "resolved_at": r["resolved_at"],
                       "delayed": r["status"] == "pending" and r["created_at"] <= ts - WITHDRAWAL_DELAY} for r in rows]}


def reconciliation(db: DB, month: str, page: int, *, ts: int) -> dict:
    comparisons = compare_month(db, month, ts=ts)
    rows, actual, pages = cash_history(db, month, page, ts=ts)
    total = db.scalar("SELECT COUNT(*) FROM finance_cash_revisions WHERE month=?", month)
    return {"items": [{"name": CASH_CATEGORIES[r.category], "direction": "in" if r.category in CASH_IN else "out",
                       "manual": _money(r.manual_kop), "imported": rub(r.imported_kop) if r.active_count else None,
                       "active": r.active_count, "voided": r.voided_count, "difference": _money(r.difference)}
                      for r in comparisons],
            "history": {"page": actual, "pages": pages, "total": total,
                        "items": [{"name": CASH_CATEGORIES.get(r["category"], "Другая статья"),
                                   "amount": _money(r["amount_kop"]), "previous": _money(r["old_amount"]),
                                   "at": r["created_at"], "admin_id": str(r["admin_id"])} for r in rows]}}


def activity(db: DB, month: str, *, ts: int) -> dict:
    report = activity_report(db, month, ts=ts)
    return {"credited": rub(sum(r.credited for r in report.networks)),
            "penalties": rub(sum(r.penalties for r in report.networks)), "net": rub(sum(r.net for r in report.networks)),
            "items": [{"name": r.name, "count": r.count, "credited": rub(r.credited), "penalties": rub(r.penalties),
                       "penalty_count": r.penalty_count, "net": rub(r.net)} for r in report.networks],
            "boostly": {"paid": usd_minor(report.boostly_paid_minor), "review": usd_minor(report.boostly_review_minor),
                        "paid_count": report.boostly_paid_count, "review_count": report.boostly_review_count},
            "mgram_registrations": report.mgram_registrations}
