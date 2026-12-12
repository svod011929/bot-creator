"""Financial evidence is independent from user balances, with atomic revision imports."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import pytest

from creator.config import Config
from creator.db import DB
from creator.finance_center import cash_report, save_cash_entry
from creator.finance_evidence import MAX_BYTES, MAX_ROWS, EvidenceError, compare_month, import_entries, parse_csv
from creator.finance_import import import_file, main

NOW = int(datetime(2026, 12, 12, tzinfo=timezone.utc).timestamp())
MONTH = "2026-11"
DAY = MONTH + "-15"
HEADER = "entry_id,revision,source,day,category,amount_kop\n"


@pytest.fixture
def db(tmp_path):
    obj = DB(tmp_path / "creator.db")
    try:
        yield obj
    finally:
        obj.close()


def line(ref="demo-a", revision=1, source="bank", day=DAY, category="tgrass", amount=1000):
    return f"{ref},{revision},{source},{day},{category},{amount}\n"


def data(*lines):
    return (HEADER + "".join(lines)).encode()


def run(db, *lines, apply=True, actor=99):
    rows = parse_csv(data(*lines), ts=NOW)
    with db.tx() as c:
        return import_entries(c, rows, actor_id=actor, apply=apply, ts=NOW)


def item(db, category="tgrass", month=MONTH):
    return next(row for row in compare_month(db, month, ts=NOW) if row.category == category)


def test_parse_bom_crlf_and_preserve_cents():
    raw = b"\xef\xbb\xbf" + data(line(amount=1)).replace(b"\n", b"\r\n")
    row, = parse_csv(raw, ts=NOW)
    assert row.values == ("bank", DAY, "tgrass", 1)
    assert row.revision == 1 and len(row.ref_hash) == 64 and "demo-a" not in repr(row)


@pytest.mark.parametrize("raw", [
    b"", b"\xff", b"wrong,header\n", data(), b"x" * (MAX_BYTES + 1), data(line(ref="=formula")),
    data(line(ref="with space")), data(line(revision=0)), data(line(revision="01")), data(line(revision=1_000_000_000)),
    data(line(source="provider_balance")), data(line(category="unknown")), data(line(day="2026-02-30")),
    data(line(day="1999-12-31")), data(line(day="2026-12-13")), data(line(day="2026-2-01")),
    data(line(amount="1.23")), data(line(amount="-1")), data(line(amount=0)), data(line(amount="010")),
    data(line(amount=100_000_000_000)), data(line(), line(category="boostly")), data(line()[:-1] + ",extra\n"),
    data(line()[:-1] + ',"unclosed\n'),
])
def test_bad_csv_rejected_without_data_echo(raw):
    with pytest.raises(EvidenceError) as err:
        parse_csv(raw, ts=NOW)
    assert "demo-a" not in str(err.value)


def test_row_limit():
    with pytest.raises(EvidenceError, match="1000"):
        parse_csv(data(*(line(ref=f"ref-{i}") for i in range(MAX_ROWS + 1))), ts=NOW)


def test_preview_and_repeat_are_noop_and_no_secrets(db):
    db.upsert_user(10, None, "Owner")
    db.change_balance(10, 5000, "topup")
    before = db.conn.total_changes
    rows = [line(ref="sensitive-test-reference"), line(ref="demo-b", category="payouts", amount=250)]
    result = run(db, *rows, apply=False)
    assert (result.inserted, result.repeated) == (2, 0) and db.conn.total_changes == before
    result = run(db, *rows)
    assert (result.inserted, result.repeated, result.corrected, result.voided) == (2, 0, 0, 0)
    before = db.conn.total_changes
    assert run(db, *reversed(rows)).repeated == 2
    assert db.conn.total_changes == before
    assert db.user(10)["balance"] == 5000 and db.scalar("SELECT COUNT(*) FROM transactions") == 1
    assert db.scalar("SELECT COUNT(*) FROM payments") == 0
    assert db.scalar("SELECT COUNT(*) FROM withdrawal_requests") == 0
    assert db.scalar("SELECT COUNT(*) FROM finance_cash_revisions") == 0
    assert db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='finance_import'") == 1
    text = " ".join(db.conn.iterdump())
    assert "sensitive-test-reference" not in text


def test_compare_manual_unknown_and_matching_and_discrepancy(db):
    save_cash_entry(db, MONTH, "tgrass", 1000, admin_id=99, expected_revision=0, ts=NOW)
    save_cash_entry(db, MONTH, "mgram", 0, admin_id=99, expected_revision=0, ts=NOW)
    assert item(db).difference is None and item(db, "mgram").difference is None
    run(db, line(), line(ref="b", category="boostly", amount=400), line(ref="c", day=MONTH + "-30", amount=1),
        line(ref="d", day="2026-12-01", amount=800), line(ref="e", day="2026-10-31", amount=900))
    assert (item(db).manual_kop, item(db).imported_kop, item(db).active_count, item(db).difference) == (1000, 1001, 2, 1)
    assert item(db, "boostly").manual_kop is None and item(db, "boostly").difference is None
    assert item(db, month="2026-12").imported_kop == 800
    rev = cash_report(db, MONTH, ts=NOW).entries["tgrass"].revision
    save_cash_entry(db, MONTH, "tgrass", 1001, admin_id=99, expected_revision=rev, ts=NOW)
    assert item(db).difference == 0
    before = db.conn.total_changes
    compare_month(db, MONTH, ts=NOW)
    assert db.conn.total_changes == before


def test_correction_reclassifies_month_and_category_and_void(db):
    run(db, line())
    corrected = line(revision=2, source="wallet", day="2026-12-01", category="boostly", amount=750)
    assert run(db, corrected, actor=100).corrected == 1
    assert item(db).active_count == 0
    assert item(db, "boostly", "2026-12").imported_kop == 750
    assert run(db, line()).repeated == 1  # historical replay cannot restore old data
    voided = line(revision=3, source="wallet", day="2026-12-01", category="boostly", amount=0)
    assert run(db, voided).voided == 1
    row = item(db, "boostly", "2026-12")
    assert (row.imported_kop, row.active_count, row.voided_count, row.difference) == (0, 0, 1, None)
    assert run(db, corrected).repeated == 1
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 3
    assert db.scalar("SELECT actor_id FROM finance_evidence_revisions WHERE revision=2") == 100


@pytest.mark.parametrize("bad", [line(amount=1), line(category="boostly"), line(revision=3), line(revision=2),
                                  line(revision=2, category="boostly", amount=0), line(revision=2, day="2026-12-01", amount=0)])
def test_conflicts_abort_whole_batch(db, bad):
    run(db, line())
    before = db.conn.total_changes
    with pytest.raises(EvidenceError):
        run(db, line(ref="new-1"), bad)
    assert db.conn.total_changes == before
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 1


def test_first_revision_must_be_one_and_repeat_void_is_noop(db):
    with pytest.raises(EvidenceError):
        run(db, line(revision=2))
    run(db, line())
    void = line(revision=2, amount=0)
    run(db, void)
    assert run(db, void).repeated == 1
    with pytest.raises(EvidenceError):
        run(db, line(revision=3, amount=0))


def test_import_log_failure_rolls_back(db):
    db.conn.execute("CREATE TRIGGER fail_log BEFORE INSERT ON admin_actions BEGIN SELECT RAISE(ABORT,'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        run(db, line(), line(ref="new-2"))
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 0
    assert db.scalar("SELECT COUNT(*) FROM admin_actions") == 0


def test_transaction_and_actor_validation(db):
    rows = parse_csv(data(line()), ts=NOW)
    with pytest.raises(EvidenceError, match="транзакция"):
        import_entries(db.conn, rows, actor_id=99, apply=True, ts=NOW)
    with db.tx() as c, pytest.raises(EvidenceError):
        import_entries(c, rows, actor_id=True, apply=True, ts=NOW)
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 0


def test_cli_preview_apply_and_no_db_creation(db, tmp_path):
    path = tmp_path / "test # file.csv"
    path.write_bytes(data(line(day="2020-01-01")))
    db_path = Path(db.path)
    assert import_file(db_path, path, actor_id=99).inserted == 1
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 0
    assert import_file(db_path, path, actor_id=99, apply=True).inserted == 1
    assert import_file(db_path, path, actor_id=99, apply=True).repeated == 1
    absent = tmp_path / "absent.db"
    with pytest.raises(sqlite3.Error):
        import_file(absent, path, actor_id=99, apply=True)
    assert not absent.exists()
    db.kv_set("currency", "stars")
    with pytest.raises(EvidenceError, match="мигрированную"):
        import_file(db_path, path, actor_id=99, apply=True)


def test_cli_authorized_attribution(db, tmp_path, monkeypatch, capsys):
    cfg = Config(data_dir=tmp_path, admin_ids={99, 100})
    monkeypatch.setattr("creator.finance_import.load_config", lambda: cfg)
    path = tmp_path / "sample.csv"
    path.write_bytes(data(line(day="2020-01-01")))
    digest = import_file(Path(db.path), path, actor_id=99).batch_hash
    assert main([str(path), "--actor-id", "99", "--apply", "--expect-hash", digest]) == 1
    cfg.withdraw_approver_id = 99
    assert main([str(path), "--actor-id", "100", "--apply", "--expect-hash", digest]) == 1
    assert main([str(path), "--actor-id", "99", "--apply"]) == 1
    assert main([str(path), "--actor-id", "99", "--apply", "--expect-hash", "0" * 64]) == 1
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 0
    assert main([str(path), "--actor-id", "99"]) == 0
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 0
    assert main([str(path), "--actor-id", "99", "--apply", "--expect-hash", digest]) == 0
    assert db.scalar("SELECT actor_id FROM finance_evidence_revisions") == 99
    assert "demo-a" not in capsys.readouterr().out


def test_competing_imports_replay_or_conflict(db, tmp_path):
    path = Path(db.path)
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_bytes(data(line(day="2020-01-01")))
    b.write_bytes(data(line(day="2020-01-01", amount=99)))

    def attempt(csv_path):
        try:
            return import_file(path, csv_path, actor_id=99, apply=True)
        except EvidenceError:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, (a, b)))
    assert sum(result is not None for result in results) == 1
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 1
    assert db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='finance_import'") == 1
    winning_file = a if results[0] is not None else b
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, (winning_file, winning_file)))
    assert all(result.repeated == 1 and result.inserted == 0 for result in results)
    assert db.scalar("SELECT COUNT(*) FROM admin_actions WHERE action='finance_import'") == 1


def test_additive_migration_preserves_existing_data(db):
    db.upsert_user(10, None, "Owner")
    db.change_balance(10, 5000, "topup")
    save_cash_entry(db, MONTH, "client", 5000, admin_id=99, expected_revision=0, ts=NOW)
    db.conn.execute("DROP TABLE finance_evidence_revisions")
    with closing(DB(db.path)) as reopened:
        assert reopened.user(10)["balance"] == 5000
        assert cash_report(reopened, MONTH, ts=NOW).entries["client"].amount == 5000
        assert reopened.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 0
        run(reopened, line())
    with closing(DB(db.path)) as reopened:
        assert item(reopened).imported_kop == 1000


def test_preview_deltas_hash_and_changed_file(db, tmp_path):
    path = tmp_path / "sample.csv"
    path.write_bytes(data(line(day="2020-01-15"), line(ref="b", day="2020-01-31", category="payouts", amount=12)))
    preview = import_file(Path(db.path), path, actor_id=99)
    assert [(r.month, r.category, r.amount_kop) for r in preview.deltas] == [
        ("2020-01", "payouts", 12), ("2020-01", "tgrass", 1000),
    ]
    path.write_bytes(data(line(ref="b", day="2020-01-31", category="payouts", amount=12), line(day="2020-01-15")))
    assert import_file(Path(db.path), path, actor_id=99).batch_hash == preview.batch_hash
    path.write_bytes(data(line(day="2020-01-15", amount=2000)))
    with pytest.raises(EvidenceError, match="предпросмотра"):
        import_file(Path(db.path), path, actor_id=99, apply=True, expected_hash=preview.batch_hash)
    assert db.scalar("SELECT COUNT(*) FROM finance_evidence_revisions") == 0
    path.write_bytes(data(line(day="2020-01-15"), line(ref="b", day="2020-01-31", category="payouts", amount=12)))
    assert import_file(Path(db.path), path, actor_id=99, apply=True, expected_hash=preview.batch_hash).deltas == preview.deltas
    assert import_file(Path(db.path), path, actor_id=99).deltas == ()
    corrected = run(db, line(revision=2, source="wallet", day=DAY, category="boostly", amount=200), apply=False)
    assert [(r.month, r.category, r.amount_kop) for r in corrected.deltas] == [
        ("2020-01", "tgrass", -1000), (MONTH, "boostly", 200),
    ]
