"""One-time migration script: copy legacy SQLite database.db into PostgreSQL.

Usage:
    DATABASE_URL=postgresql://fuelpay:fuelpay@localhost:5432/fuelpay \
        python scripts/migrate_sqlite_to_postgres.py [--sqlite database.db]

Features:
- Initializes PostgreSQL schema if not already present.
- Copies all tables idempotently (skips rows if target already contains data unless --truncate).
- Backfills ``wallet_transactions`` opening_balance entries for legacy vehicles lacking ledger rows
  so wallet reconciliation passes immediately after migration.
- Resets PostgreSQL BIGSERIAL sequences to MAX(id).
- Prints a verification summary comparing SQLite vs PostgreSQL row counts and wallet totals.
"""
from __future__ import annotations

import argparse
from decimal import Decimal
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import close_pool, db_transaction, init_db, is_postgres, reset_db_engine  # noqa: E402
from wallet_service import reconcile_all_wallets, to_decimal  # noqa: E402

TABLES = [
    ("settings", ["id", "key", "value"]),
    ("vehicles", ["id", "vehicle_id", "driver_name", "phone", "password", "pin", "wallet_balance", "created_at"]),
    ("admins", ["id", "username", "password", "full_name", "created_at"]),
    (
        "operators",
        ["id", "username", "password", "full_name", "assigned_pump", "is_online", "session_token", "last_login", "last_logout", "created_at"],
    ),
    ("fuel_prices", ["id", "fuel_key", "label", "price_per_litre", "updated_at"]),
    ("fuel_inventory", ["id", "fuel_type", "current_stock", "max_capacity", "updated_at"]),
    ("fuel_orders", ["id", "fuel_type", "quantity", "order_status", "ordered_at", "delivered_at"]),
    (
        "fuel_requests",
        [
            "id", "vehicle_id", "pump_number", "fuel_type", "fuel_variant", "input_mode",
            "liters", "amount", "status", "payment_source", "operator_name", "created_at", "updated_at",
        ],
    ),
    ("recharges", ["id", "vehicle_id", "driver_name", "amount", "created_at"]),
    ("notifications", ["id", "vehicle_id", "driver_name", "type", "message", "created_at"]),
]


def _read_sqlite_rows(sqlite_conn: sqlite3.Connection, table: str, cols: list[str]) -> list[tuple]:
    existing_cols = {
        r[1] for r in sqlite_conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if not existing_cols:
        return []
    rows = []
    for r in sqlite_conn.execute(f"SELECT * FROM {table}").fetchall():
        row_dict = dict(r)
        rows.append(tuple(row_dict.get(c) for c in cols))
    return rows


def migrate(sqlite_path: str, pg_url: str, truncate: bool = False) -> int:
    if not os.path.exists(sqlite_path):
        print(f"ERROR: SQLite file not found: {sqlite_path}")
        return 1
    if not is_postgres(pg_url):
        print("ERROR: DATABASE_URL must be a PostgreSQL URL (postgresql://...).")
        return 1

    reset_db_engine(pg_url)
    init_db(
        admin_username=os.environ.get("ADMIN_USERNAME", "admin1"),
        admin_password=os.environ.get("ADMIN_PASSWORD", ""),
    )

    sq = sqlite3.connect(sqlite_path)
    sq.row_factory = sqlite3.Row

    with db_transaction() as pg:
        if truncate:
            for table, _ in reversed(TABLES):
                pg.execute(f"TRUNCATE TABLE {table} CASCADE")
            pg.execute("TRUNCATE TABLE wallet_transactions CASCADE")

        print("Migrating tables...")
        for table, cols in TABLES:
            rows = _read_sqlite_rows(sq, table, cols)
            if not rows:
                print(f"  {table}: 0 rows in SQLite (skipped)")
                continue

            placeholders = ", ".join(["?"] * len(cols))
            col_list = ", ".join(cols)
            insert_sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"

            inserted = 0
            for row in rows:
                # Normalize empty timestamp strings to NULL for TIMESTAMPTZ columns
                clean_row = []
                for col, val in zip(cols, row):
                    if col in ("last_login", "last_logout", "delivered_at") and val == "":
                        clean_row.append(None)
                    elif col in ("operator_name", "phone", "password", "pin") and val is None:
                        clean_row.append("")
                    elif col in ("wallet_balance", "amount", "liters", "price_per_litre", "current_stock", "max_capacity", "quantity"):
                        clean_row.append(to_decimal(val if val is not None else 0))
                    else:
                        clean_row.append(val)
                cur = pg.execute(insert_sql, clean_row)
                inserted += max(cur.rowcount, 0)

            # Sync sequence to MAX(id)
            pg.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), COALESCE((SELECT MAX(id) FROM {table}), 1), (SELECT COUNT(*) > 0 FROM {table}))"
            )
            pg_count = pg.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()["cnt"]
            print(f"  {table}: sqlite={len(rows)}, inserted={inserted}, postgres_total={pg_count}")

        # Backfill opening_balance ledger rows for migrated vehicles with no ledger history
        vehicles = pg.execute("SELECT vehicle_id, wallet_balance, created_at FROM vehicles").fetchall()
        backfilled = 0
        for v in vehicles:
            bal = to_decimal(v["wallet_balance"])
            if bal <= Decimal("0.00"):
                continue
            tx_cnt = pg.execute(
                "SELECT COUNT(*) AS cnt FROM wallet_transactions WHERE vehicle_id=?",
                (v["vehicle_id"],),
            ).fetchone()["cnt"]
            if tx_cnt == 0:
                pg.execute(
                    """
                    INSERT INTO wallet_transactions
                        (vehicle_id, tx_type, direction, amount, balance_before, balance_after,
                         reference_type, reference_id, idempotency_key, description, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    """,
                    (
                        v["vehicle_id"],
                        "opening_balance",
                        "credit",
                        bal,
                        Decimal("0.00"),
                        bal,
                        "sqlite_migration",
                        v["vehicle_id"],
                        f"migration:{v['vehicle_id']}",
                        "Migrated opening wallet balance from SQLite",
                        v["created_at"],
                    ),
                )
                backfilled += 1
        print(f"Backfilled {backfilled} opening_balance ledger entries.")

        sq_total = to_decimal(sq.execute("SELECT COALESCE(SUM(wallet_balance), 0) FROM vehicles").fetchone()[0])
        pg_total = to_decimal(
            pg.execute("SELECT COALESCE(SUM(wallet_balance), 0) AS s FROM vehicles").fetchone()["s"]
        )

    sq.close()
    audit = reconcile_all_wallets()
    close_pool()
    print("\nVerification:")
    print(f"  Total wallet balance: sqlite=INR {sq_total:.2f}, postgres=INR {pg_total:.2f}")
    print(f"  Ledger reconciliation: {audit['consistent_count']}/{audit['total_wallets']} consistent")
    if sq_total != pg_total or not audit["all_consistent"]:
        print("WARNING: Reconciliation discrepancy detected! Review before cutover.")
        return 2
    print("Migration completed and verified cleanly.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate FuelPay SQLite database to PostgreSQL.")
    parser.add_argument("--sqlite", default="database.db", help="Path to SQLite database file.")
    parser.add_argument("--pg-url", default=os.environ.get("DATABASE_URL", ""), help="PostgreSQL DATABASE_URL.")
    parser.add_argument("--truncate", action="store_true", help="Truncate target PostgreSQL tables before import.")
    args = parser.parse_args()
    if not args.pg_url:
        parser.error("Provide --pg-url or set DATABASE_URL.")
    raise SystemExit(migrate(args.sqlite, args.pg_url, truncate=args.truncate))


if __name__ == "__main__":
    main()
