"""Integration & concurrency tests covering Vehicle Portal, Provider Portal, and Wallet Ledger.

Runs against an isolated temporary SQLite database by default, or against a live
PostgreSQL instance when ``TEST_DATABASE_URL`` is set to a ``postgresql://...`` URL.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from werkzeug.security import generate_password_hash  # noqa: E402

import db  # noqa: E402
from wallet_service import (  # noqa: E402
    InsufficientBalanceError,
    InvalidStateError,
    PumpOwnershipError,
    create_fuel_request,
    deliver_fuel_order,
    dispense_fuel_request,
    recharge_wallet,
    reconcile_all_wallets,
    reconcile_wallet,
    register_vehicle,
)


def _setup_test_env(tmpdir: str) -> str:
    pg_url = os.environ.get("TEST_DATABASE_URL", "").strip()
    url = pg_url if pg_url else f"sqlite:///{os.path.join(tmpdir, 'test_fuelpay.db')}"
    os.environ["DATABASE_URL"] = url
    os.environ["FLASK_ENV"] = "testing"
    os.environ["ADMIN_USERNAME"] = "admin1"
    os.environ["ADMIN_PASSWORD"] = "admin1_test_pass"
    os.environ["NOTIFY_SECRET"] = "test_notify_secret_xyz"
    db.reset_db_engine(url)
    db.init_db(admin_username="admin1", admin_password="admin1_test_pass")
    return url


def _reset_tables() -> None:
    tables = [
        "payment_orders",
        "wallet_transactions",
        "notifications",
        "recharges",
        "fuel_requests",
        "fuel_orders",
        "operators",
        "vehicles",
    ]
    with db.db_transaction() as conn:
        for t in tables:
            conn.execute(f"DELETE FROM {t}")
        conn.execute("UPDATE fuel_inventory SET current_stock=5000, max_capacity=10000")
        conn.execute("UPDATE settings SET value='4' WHERE key='total_pumps'")
        conn.execute("UPDATE settings SET value='1' WHERE key='show_inventory_to_users'")


class TestWalletTransactionsAndConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="fuelpay_test_")
        cls.url = _setup_test_env(cls.tmpdir)

    @classmethod
    def tearDownClass(cls):
        db.close_pool()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def setUp(self):
        _reset_tables()
        register_vehicle(
            vehicle_id="MH12AB1234",
            driver_name="Test Driver",
            phone="9876543210",
            hashed_password=generate_password_hash("password123"),
            hashed_pin=generate_password_hash("1234"),
            initial_wallet=Decimal("1000.00"),
        )

    def test_idempotent_recharge_prevents_double_credit(self):
        r1 = recharge_wallet(
            vehicle_id="MH12AB1234",
            amount=Decimal("250.00"),
            idempotency_key="idem-key-001",
        )
        r2 = recharge_wallet(
            vehicle_id="MH12AB1234",
            amount=Decimal("250.00"),
            idempotency_key="idem-key-001",
        )
        self.assertFalse(r1.duplicate)
        self.assertTrue(r2.duplicate)
        self.assertEqual(r1.new_balance, Decimal("1250.00"))
        self.assertEqual(r2.new_balance, Decimal("1250.00"))

        audit = reconcile_wallet("MH12AB1234")
        self.assertTrue(audit["consistent"])
        self.assertEqual(audit["stored_balance"], 1250.00)
        self.assertEqual(audit["tx_count"], 2)  # opening + 1 recharge

    def test_pending_hold_prevents_over_requesting_balance(self):
        # First pending request holds ₹700 of ₹1000
        create_fuel_request(
            vehicle_id="MH12AB1234",
            pump_number=1,
            fuel_type="petrol",
            fuel_variant="normal",
            mode="amount",
            value=700,
            price_per_litre=100,
        )
        # Second request for ₹400 must fail (only ₹300 unheld)
        with self.assertRaises(InsufficientBalanceError):
            create_fuel_request(
                vehicle_id="MH12AB1234",
                pump_number=1,
                fuel_type="petrol",
                fuel_variant="normal",
                mode="amount",
                value=400,
                price_per_litre=100,
            )
        # Request for ₹300 fits exactly
        create_fuel_request(
            vehicle_id="MH12AB1234",
            pump_number=1,
            fuel_type="petrol",
            fuel_variant="normal",
            mode="amount",
            value=300,
            price_per_litre=100,
        )

    def test_pump_ownership_and_double_dispense_blocked(self):
        req = create_fuel_request(
            vehicle_id="MH12AB1234",
            pump_number=2,
            fuel_type="petrol",
            fuel_variant="normal",
            mode="liters",
            value=2,
            price_per_litre=100,
        )
        with self.assertRaises(PumpOwnershipError):
            dispense_fuel_request(request_id=req["id"], operator_name="Op1", assigned_pump=1)

        res = dispense_fuel_request(request_id=req["id"], operator_name="Op2", assigned_pump=2)
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.new_balance, Decimal("800.00"))

        with self.assertRaises(InvalidStateError):
            dispense_fuel_request(request_id=req["id"], operator_name="Op2", assigned_pump=2)

        with db.db_transaction() as conn:
            inv = conn.execute("SELECT current_stock FROM fuel_inventory WHERE fuel_type='petrol'").fetchone()
            self.assertEqual(Decimal(str(inv["current_stock"])), Decimal("4998.00"))

        audit = reconcile_wallet("MH12AB1234")
        self.assertTrue(audit["consistent"])
        self.assertEqual(audit["stored_balance"], 800.00)

    def test_concurrent_recharges_zero_lost_updates(self):
        workers = 10
        amount = Decimal("50.00")

        def do_recharge(i):
            return recharge_wallet(
                vehicle_id="MH12AB1234",
                amount=amount,
                idempotency_key=f"conc-recharge-{i}",
            )

        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(do_recharge, range(workers)))

        self.assertEqual(len(results), workers)
        audit = reconcile_wallet("MH12AB1234")
        self.assertTrue(audit["consistent"])
        self.assertEqual(audit["stored_balance"], 1500.00)
        self.assertEqual(audit["tx_count"], 1 + workers)

    def test_concurrent_dispenses_only_one_succeeds(self):
        req = create_fuel_request(
            vehicle_id="MH12AB1234",
            pump_number=1,
            fuel_type="diesel",
            fuel_variant="normal",
            mode="amount",
            value=600,
            price_per_litre=100,
        )

        def try_dispense(_):
            try:
                return dispense_fuel_request(request_id=req["id"], operator_name="Op1", assigned_pump=1).status
            except InvalidStateError:
                return "already_processed"

        with ThreadPoolExecutor(max_workers=6) as ex:
            outcomes = list(ex.map(try_dispense, range(6)))

        self.assertEqual(outcomes.count("completed"), 1)
        self.assertEqual(outcomes.count("already_processed"), 5)

        audit = reconcile_wallet("MH12AB1234")
        self.assertTrue(audit["consistent"])
        self.assertEqual(audit["stored_balance"], 400.00)

    def test_concurrent_fuel_order_delivery_restocks_once(self):
        with db.db_transaction() as conn:
            if conn.is_postgres:
                order_id = conn.execute(
                    "INSERT INTO fuel_orders (fuel_type, quantity, order_status, ordered_at) VALUES (?,?,?,?) RETURNING id",
                    ("petrol", Decimal("500.00"), "pending", "2026-01-01T00:00:00"),
                ).fetchone()["id"]
            else:
                order_id = conn.execute(
                    "INSERT INTO fuel_orders (fuel_type, quantity, order_status, ordered_at) VALUES (?,?,?,?)",
                    ("petrol", Decimal("500.00"), "pending", "2026-01-01T00:00:00"),
                ).lastrowid

        def try_deliver(_):
            try:
                deliver_fuel_order(order_id)
                return "delivered"
            except InvalidStateError:
                return "already_delivered"

        with ThreadPoolExecutor(max_workers=5) as ex:
            outcomes = list(ex.map(try_deliver, range(5)))

        self.assertEqual(outcomes.count("delivered"), 1)
        self.assertEqual(outcomes.count("already_delivered"), 4)

        with db.db_transaction() as conn:
            stock = conn.execute("SELECT current_stock FROM fuel_inventory WHERE fuel_type='petrol'").fetchone()["current_stock"]
            self.assertEqual(Decimal(str(stock)), Decimal("5500.00"))


class TestFlaskPortalsEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="fuelpay_web_")
        _setup_test_env(cls.tmpdir)
        import vehicle_app
        import provider_app

        vehicle_app.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        provider_app.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.vehicle_app = vehicle_app
        cls.provider_app = provider_app
        cls.v_client = vehicle_app.app.test_client()
        cls.p_client = provider_app.app.test_client()

    @classmethod
    def tearDownClass(cls):
        db.close_pool()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def setUp(self):
        _reset_tables()
        self.v_client.post("/logout")
        self.p_client.post("/logout")

    def test_health_and_readiness_endpoints(self):
        for client, svc in ((self.v_client, "vehicle"), (self.p_client, "provider")):
            h = client.get("/healthz")
            self.assertEqual(h.status_code, 200)
            self.assertEqual(h.get_json()["service"], svc)
            r = client.get("/readyz")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.get_json()["status"], "ready")

    def test_notify_endpoint_requires_valid_secret(self):
        bad = self.p_client.post("/api/notify", json={"event": "new_request"}, headers={"X-Notify-Secret": "wrong"})
        self.assertEqual(bad.status_code, 403)
        ok = self.p_client.post(
            "/api/notify",
            json={"event": "new_request", "vehicle_id": "MH12AB1234"},
            headers={"X-Notify-Secret": self.provider_app.NOTIFY_SECRET},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.get_json()["ok"])

    @patch("vehicle_app._notify_provider")
    @patch("provider_app._notify_vehicle")
    def test_full_fuel_payment_lifecycle_and_integrity_api(self, _mv, _mp):
        # 1. Admin logs in and registers operator on Pump 1
        resp = self.p_client.post(
            "/admin_login",
            data={"username": "admin1", "password": "admin1_test_pass"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        resp = self.p_client.post(
            "/admin/register_operator",
            data={"full_name": "Ramesh Kumar", "username": "ramesh", "password": "password123", "assigned_pump": "1"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)

        # 2. Operator logs in -> gets session token in redirect URL
        resp = self.p_client.post(
            "/operator_login",
            data={"username": "ramesh", "password": "password123"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        token = resp.headers["Location"].rstrip("/").split("/")[-1]

        # 3. Vehicle registers with ₹500 opening balance
        resp = self.v_client.post(
            "/register",
            data={
                "vehicle_id": "KA01MG1234",
                "driver_name": "Suresh",
                "phone": "9876543210",
                "password": "password123",
                "confirm_password": "password123",
                "pin": "4321",
                "wallet": "500",
            },
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)

        # 4. Vehicle logs in and recharges ₹200 (twice with same idempotency key)
        self.v_client.post("/login", data={"vehicle_id": "KA01MG1234", "password": "password123"})
        self.v_client.post("/recharge", data={"amount": "200", "idempotency_key": "ui-dup-1"})
        self.v_client.post("/recharge", data={"amount": "200", "idempotency_key": "ui-dup-1"})
        status = self.v_client.get("/api/status").get_json()
        self.assertEqual(status["wallet_balance"], 700.0)

        # 5. Vehicle submits fuel request for 2L petrol normal (₹218.00)
        self.v_client.post(
            "/dashboard",
            data={
                "pump": "1",
                "fuel_type": "petrol",
                "variant": "normal",
                "mode": "liters",
                "value": "2",
                "pin": "4321",
            },
        )
        latest = self.v_client.get("/api/status").get_json()["latest_request"]
        self.assertIsNotNone(latest)
        self.assertEqual(latest["status"], "pending")

        # 6. Operator views via token-authenticated API and dispenses
        op_api = self.p_client.get("/api/station", headers={"X-Operator-Token": token})
        self.assertEqual(op_api.status_code, 200)
        self.assertEqual(len(op_api.get_json()), 1)

        self.p_client.post(f"/start/{token}/{latest['id']}")

        # 7. Vehicle balance is 700 - 218 = 482, receipt works
        after = self.v_client.get("/api/status").get_json()
        self.assertEqual(after["wallet_balance"], 482.0)
        self.assertEqual(after["latest_request"]["status"], "completed")
        self.assertEqual(self.v_client.get(f"/receipt/{latest['id']}").status_code, 200)

        # 8. Admin wallet integrity endpoint verifies 100% consistency
        integrity = self.p_client.get("/api/admin/wallet_integrity")
        self.assertEqual(integrity.status_code, 200)
        data = integrity.get_json()
        self.assertTrue(data["all_consistent"])
        self.assertEqual(data["mismatch_count"], 0)

        # 9. Admin stats and CSV exports work
        stats = self.p_client.get("/api/admin/stats")
        self.assertEqual(stats.status_code, 200)
        self.assertEqual(stats.get_json()["fuel"]["total_fuel_revenue"], 218.0)
        csv_resp = self.p_client.get("/admin/export/csv?type=fuel")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn(b"KA01MG1234", csv_resp.data)

        # Sanity: full reconcile helper agrees
        self.assertTrue(reconcile_all_wallets()["all_consistent"])


if __name__ == "__main__":
    unittest.main()
