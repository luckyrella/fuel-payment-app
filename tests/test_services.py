"""Direct unit/integration tests for decoupled services (auth_service & admin_service)."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

import db  # noqa: E402
from services.admin_service import (  # noqa: E402
    build_export_csv,
    create_fuel_order,
    delete_operator,
    get_admin_dashboard_context,
    get_admin_stats,
    register_operator,
    toggle_inventory_visibility,
    update_fuel_prices,
    update_total_pumps,
)
from services.auth_service import (  # noqa: E402
    AuthenticationError,
    authenticate_admin,
    authenticate_operator,
    authenticate_vehicle,
    get_operator_by_token,
    logout_operator_by_token,
    reset_vehicle_password,
    validate_and_register_vehicle,
)
from wallet_service import DuplicateResourceError, ValidationError  # noqa: E402


class TestServiceLayer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="fuelpay_svc_")
        pg_url = os.environ.get("TEST_DATABASE_URL", "").strip()
        url = pg_url if pg_url else f"sqlite:///{os.path.join(cls.tmpdir, 'svc.db')}"
        os.environ["DATABASE_URL"] = url
        os.environ["FLASK_ENV"] = "testing"
        db.reset_db_engine(url)
        db.init_db(admin_username="admin1", admin_password="admin1_test_pass")

    @classmethod
    def tearDownClass(cls):
        db.close_pool()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def setUp(self):
        with db.db_transaction() as conn:
            for t in ("payment_orders", "wallet_transactions", "notifications", "recharges", "fuel_requests", "fuel_orders", "operators", "vehicles"):
                conn.execute(f"DELETE FROM {t}")
            conn.execute("UPDATE settings SET value='4' WHERE key='total_pumps'")
            conn.execute("UPDATE settings SET value='1' WHERE key='show_inventory_to_users'")

    def test_auth_service_vehicle_registration_login_and_reset(self):
        with self.assertRaises(ValidationError):
            validate_and_register_vehicle(
                vehicle_id="INVALID",
                driver_name="Bad",
                phone="9999999999",
                password="password123",
                confirm_password="password123",
            )
        validate_and_register_vehicle(
            vehicle_id="KA05AB1234",
            driver_name="Anil",
            phone="9876543210",
            password="password123",
            confirm_password="password123",
            pin="1234",
            wallet_str="250",
        )
        v = authenticate_vehicle("ka05ab1234", "password123")
        self.assertEqual(v["vehicle_id"], "KA05AB1234")
        with self.assertRaises(AuthenticationError):
            authenticate_vehicle("KA05AB1234", "wrong")

        reset_vehicle_password("KA05AB1234", "newpass123")
        self.assertEqual(authenticate_vehicle("KA05AB1234", "newpass123")["vehicle_id"], "KA05AB1234")

    def test_admin_and_operator_service_lifecycle(self):
        # Admin auth
        adm = authenticate_admin("admin1", "admin1_test_pass")
        self.assertEqual(adm["username"], "admin1")
        with self.assertRaises(AuthenticationError):
            authenticate_admin("admin1", "wrong")

        # Operator register -> login -> token lookup -> logout -> delete
        op = register_operator(full_name="Surya", username="surya1", password="password123", assigned_pump_raw=1)
        self.assertEqual(op["assigned_pump"], 1)
        with self.assertRaises(DuplicateResourceError):
            register_operator(full_name="Dup", username="surya2", password="password123", assigned_pump_raw=1)

        logged = authenticate_operator("surya1", "password123")
        token = logged["session_token"]
        self.assertIsNotNone(get_operator_by_token(token))
        self.assertTrue(logout_operator_by_token(token))
        self.assertIsNone(get_operator_by_token(token))

        # Settings, prices, orders, exports, stats, dashboard context
        self.assertEqual(update_total_pumps("6"), 6)
        self.assertFalse(toggle_inventory_visibility())
        update_fuel_prices({"petrol_normal": "111.50"})
        create_fuel_order(fuel_type="petrol", quantity_raw="200")
        fname, csv_data = build_export_csv("fuel")
        self.assertEqual(fname, "fuel_transactions_export.csv")
        self.assertIn("Vehicle ID", csv_data)
        self.assertIn("fuel", get_admin_stats())
        ctx = get_admin_dashboard_context()
        self.assertEqual(ctx["total_pumps"], 6)
        delete_operator(logged["id"])


if __name__ == "__main__":
    unittest.main()
