"""Host-only, explicit CSV preview/import; never accepts Telegram uploads or creates a database."""
from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path

from creator.config import load_config
from creator.finance_center import CASH_CATEGORIES
from creator.finance_evidence import HASH, MAX_BYTES, EvidenceError, ImportResult, import_entries, parse_csv
from creator.money import rub


def import_file(db_path: Path, file_path: Path, *, actor_id: int, apply: bool = False,
                expected_hash: str | None = None) -> ImportResult:
    with file_path.open("rb") as file:
        rows = parse_csv(file.read(MAX_BYTES + 1))
    # mode=rw refuses a missing DB; preview cannot mutate it or run migrations.
    uri = db_path.resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)) as c:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
        try:
            currency = c.execute("SELECT value FROM kv WHERE key='currency'").fetchone()
            if currency != ("rub",):
                raise EvidenceError("Импорт возможен только в мигрированную БД креатора с валютой rub.")
            result = import_entries(c, rows, actor_id=actor_id, apply=apply, expected_hash=expected_hash)
            c.execute("COMMIT" if apply else "ROLLBACK")
            return result
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Сверка выписок креатора (по умолчанию только предпросмотр)")
    parser.add_argument("file", type=Path, help="Нормализованный CSV, не исходная выписка")
    parser.add_argument("--actor-id", type=int, required=True, help="ID назначенного согласующего (атрибуция, не авторизация ОС)")
    parser.add_argument("--apply", action="store_true", help="Записать новые версии в журнал сверки")
    parser.add_argument("--expect-hash", help="Контрольный хеш нормализованного пакета из предпросмотра")
    args = parser.parse_args(argv)
    try:
        if args.apply and (args.expect_hash is None or not HASH.fullmatch(args.expect_hash)):
            raise EvidenceError("Для записи нужен --expect-hash из предпросмотра.")
        cfg = load_config()
        actor_id = cfg.approver
        if (actor_id is None or actor_id != args.actor_id or actor_id not in cfg.admin_ids
                or not 0 < actor_id <= 2**63 - 1):
            raise EvidenceError("Назначьте финансового согласующего в ADMIN_IDS / WITHDRAW_APPROVER_ID.")
        result = import_file(cfg.db_path, args.file, actor_id=actor_id, apply=args.apply, expected_hash=args.expect_hash)
    except EvidenceError as exc:
        print(f"Отказ: {exc} Изменений нет.")
        return 1
    except (OSError, sqlite3.Error, ValueError):
        # Avoid dumping paths, raw CSV or other sensitive exception messages.
        print("Не удалось прочитать файл или БД. Проверьте конфигурацию, миграцию и доступ. Изменений нет.")
        return 1
    mode = "Записано" if args.apply else "Предпросмотр, запись не выполнялась"
    print(f"{mode}: новых версий {result.inserted}, повторов {result.repeated}, "
          f"исправлений {result.corrected}, аннулирований {result.voided}.")
    print(f"Хеш пакета: {result.batch_hash}")
    for change in result.deltas:
        amount = rub(change.amount_kop)
        print(f"{change.month} · {CASH_CATEGORIES[change.category]}: {'+' if change.amount_kop > 0 else ''}{amount}")
    if not result.deltas:
        print("Итоги импортированных статей не меняются.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
