"""Unit tests for utilities, Decimal math, SQL dialect translation, and config guards."""
from datetime import datetime, timedelta
from decimal import Decimal
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db import DBRow, _normalize_pg_url, _translate_placeholders, is_postgres
from utils import (
    check_rate_limit,
    clear_rate_limit,
    normalize_json,
    sanitize,
    verify_notify_secret,
)
from wallet_service import ValidationError, calculate_fuel_order, to_decimal


class FakeRequest:
    def __init__(self, headers):
        self.headers = headers


class TestUtils(unittest.TestCase):
    def test_sanitize_escapes_html_and_trims(self):
        self.assertEqual(sanitize("  <b>John</b>  "), "&lt;b&gt;John&lt;/b&gt;")
        self.assertEqual(sanitize(None), "")
        self.assertEqual(sanitize("Alice"), "Alice")

    def test_rate_limit_blocks_after_max_and_clears(self):
        store = {}
        self.assertTrue(check_rate_limit(store, "1.2.3.4", max_attempts=2, window_seconds=60))
        self.assertTrue(check_rate_limit(store, "1.2.3.4", max_attempts=2, window_seconds=60))
        self.assertFalse(check_rate_limit(store, "1.2.3.4", max_attempts=2, window_seconds=60))
        clear_rate_limit(store, "1.2.3.4")
        self.assertTrue(check_rate_limit(store, "1.2.3.4", max_attempts=2, window_seconds=60))

    def test_rate_limit_expires_old_entries(self):
        store = {"9.9.9.9": [datetime.now() - timedelta(seconds=120)]}
        self.assertTrue(check_rate_limit(store, "9.9.9.9", max_attempts=1, window_seconds=60))

    def test_verify_notify_secret_constant_time(self):
        self.assertTrue(verify_notify_secret(FakeRequest({"X-Notify-Secret": "s3cr3t"}), "s3cr3t"))
        self.assertFalse(verify_notify_secret(FakeRequest({"X-Notify-Secret": "wrong"}), "s3cr3t"))
        self.assertFalse(verify_notify_secret(FakeRequest({}), "s3cr3t"))
        self.assertFalse(verify_notify_secret(FakeRequest({"X-Notify-Secret": ""}), ""))

    def test_normalize_json_handles_decimal_and_dbrow(self):
        row = DBRow(["amount", "ts", "label"], [Decimal("123.45"), datetime(2026, 5, 1, 10, 30), "ok"])
        out = normalize_json({"row": row, "list": [Decimal("1.50")]})
        self.assertEqual(out["row"]["amount"], 123.45)
        self.assertIsInstance(out["row"]["amount"], float)
        self.assertEqual(out["row"]["ts"], "2026-05-01T10:30:00")
        self.assertEqual(out["list"], [1.5])


class TestMoneyAndFuelMath(unittest.TestCase):
    def test_to_decimal_rounds_half_up(self):
        self.assertEqual(to_decimal("10.005"), Decimal("10.01"))
        self.assertEqual(to_decimal(500), Decimal("500.00"))
        self.assertEqual(to_decimal("0.1") + to_decimal("0.2"), Decimal("0.30"))

    def test_to_decimal_rejects_invalid_and_non_finite(self):
        for bad in ("abc", "NaN", "Infinity", None):
            with self.assertRaises(ValidationError):
                to_decimal(bad)

    def test_calculate_fuel_order_by_liters_and_amount(self):
        liters, amount = calculate_fuel_order("liters", 5.5, 109)
        self.assertEqual(liters, Decimal("5.50"))
        self.assertEqual(amount, Decimal("599.50"))

        liters2, amount2 = calculate_fuel_order("amount", 500, 100)
        self.assertEqual(liters2, Decimal("5.00"))
        self.assertEqual(amount2, Decimal("500.00"))

    def test_calculate_fuel_order_rejects_bad_inputs(self):
        with self.assertRaises(ValidationError):
            calculate_fuel_order("liters", 0, 109)
        with self.assertRaises(ValidationError):
            calculate_fuel_order("liters", -5, 109)
        with self.assertRaises(ValidationError):
            calculate_fuel_order("gallons", 5, 109)


class TestDatabaseDialectHelpers(unittest.TestCase):
    def test_translate_placeholders_skips_quoted_question_marks(self):
        sql = "SELECT * FROM items WHERE label = 'why?' AND id = ? AND note = 'a''?b' AND qty > ?"
        self.assertEqual(
            _translate_placeholders(sql, "postgres"),
            "SELECT * FROM items WHERE label = 'why?' AND id = %s AND note = 'a''?b' AND qty > %s",
        )
        self.assertEqual(_translate_placeholders(sql, "sqlite"), sql)

    def test_is_postgres_and_url_normalization(self):
        self.assertTrue(is_postgres("postgresql://u:p@host:5432/db"))
        self.assertTrue(is_postgres("postgres://u:p@host:5432/db"))
        self.assertFalse(is_postgres("sqlite:///tmp/test.db"))
        self.assertEqual(
            _normalize_pg_url("postgres://u:p@host:5432/db"),
            "postgresql://u:p@host:5432/db",
        )

    def test_dbrow_access_styles(self):
        row = DBRow(["id", "name", "ts"], [7, "Pump 1", datetime(2026, 1, 2, 3, 4, 5)])
        self.assertEqual(row["id"], 7)
        self.assertEqual(row[1], "Pump 1")
        self.assertEqual(row.name, "Pump 1")
        self.assertEqual(row["ts"][:16], "2026-01-02T03:04")
        self.assertEqual(dict(row), {"id": 7, "name": "Pump 1", "ts": "2026-01-02T03:04:05"})

    def test_production_config_rejects_sqlite_and_default_secrets(self):
        import config

        with patch.object(config, "IS_PRODUCTION", True), \
             patch.object(config, "DATABASE_URL", "sqlite:///local.db"), \
             patch.object(config, "VEHICLE_SECRET_KEY", "vehicle_secret_key_2026_!@#"), \
             patch.object(config, "PROVIDER_SECRET_KEY", "provider_secret_key_2026_!@#"), \
             patch.object(config, "NOTIFY_SECRET", "notify_shared_secret_2026"):
            with self.assertRaises(RuntimeError) as ctx:
                config.validate_production_config("app")
            msg = str(ctx.exception)
            self.assertIn("VEHICLE_SECRET_KEY", msg)
            self.assertIn("PROVIDER_SECRET_KEY", msg)
            self.assertIn("NOTIFY_SECRET", msg)
            self.assertIn("PostgreSQL", msg)


if __name__ == "__main__":
    unittest.main()
