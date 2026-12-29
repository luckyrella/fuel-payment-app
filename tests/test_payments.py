"""End-to-end payment gateway tests: order creation, HMAC verification, webhooks, and races."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

from werkzeug.security import generate_password_hash  # noqa: E402

import db  # noqa: E402
from payment_service import (  # noqa: E402
    SignatureVerificationError,
    complete_payment_order,
    compute_checkout_signature,
    compute_webhook_signature,
    create_payment_order,
)
from wallet_service import reconcile_wallet, register_vehicle  # noqa: E402


class TestPaymentGatewayFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.mkdtemp(prefix="fuelpay_pay_")
        pg_url = os.environ.get("TEST_DATABASE_URL", "").strip()
        url = pg_url if pg_url else f"sqlite:///{os.path.join(cls.tmpdir, 'pay.db')}"
        os.environ["DATABASE_URL"] = url
        os.environ["FLASK_ENV"] = "testing"
        os.environ["PAYMENT_PROVIDER"] = "sandbox"
        db.reset_db_engine(url)
        db.init_db(admin_username="admin1", admin_password="admin1_test_pass")

        import vehicle_app
        vehicle_app.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        cls.vehicle_app = vehicle_app
        cls.client = vehicle_app.app.test_client()

    @classmethod
    def tearDownClass(cls):
        db.close_pool()
        shutil.rmtree(cls.tmpdir, ignore_errors=True)

    def setUp(self):
        with db.db_transaction() as conn:
            for t in ("payment_orders", "wallet_transactions", "notifications", "recharges", "fuel_requests", "vehicles"):
                conn.execute(f"DELETE FROM {t}")
        register_vehicle(
            vehicle_id="DL01AB1234",
            driver_name="Priya Sharma",
            phone="9999988888",
            hashed_password=generate_password_hash("password123"),
            hashed_pin=generate_password_hash("1234"),
            initial_wallet=Decimal("100.00"),
        )
        self.client.post("/login", data={"vehicle_id": "DL01AB1234", "password": "password123"})

    def test_end_to_end_order_verify_and_idempotency(self):
        # 1. Create order via API
        r = self.client.post(
            "/api/payments/create_order",
            json={"amount": 500, "idempotency_key": "ord-idem-1"},
        )
        self.assertEqual(r.status_code, 201)
        order = r.get_json()
        self.assertEqual(order["provider"], "sandbox")
        self.assertEqual(order["status"], "created")

        # Repeated create with same idempotency key returns same order
        r_dup = self.client.post(
            "/api/payments/create_order",
            json={"amount": 500, "idempotency_key": "ord-idem-1"},
        )
        self.assertEqual(r_dup.get_json()["order_id"], order["order_id"])

        # 2. Forged signature must be rejected (403) and wallet unchanged
        bad = self.client.post(
            "/api/payments/verify",
            json={"order_id": order["order_id"], "payment_id": "pay_fake_1", "signature": "deadbeef"},
        )
        self.assertEqual(bad.status_code, 403)
        self.assertEqual(reconcile_wallet("DL01AB1234")["stored_balance"], 100.00)

        # 3. Valid HMAC-SHA256 signature settles order atomically
        payment_id = "pay_sbx_valid001"
        sig = compute_checkout_signature(order["order_id"], payment_id, self.vehicle_app.SANDBOX_PAYMENT_SECRET)
        ok = self.client.post(
            "/api/payments/verify",
            json={"order_id": order["order_id"], "payment_id": payment_id, "signature": sig},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.get_json()["wallet_balance"], 600.00)
        self.assertFalse(ok.get_json()["already_paid"])

        # 4. Replay verify call must be idempotent (credited once)
        replay = self.client.post(
            "/api/payments/verify",
            json={"order_id": order["order_id"], "payment_id": payment_id, "signature": sig},
        )
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(replay.get_json()["already_paid"])
        self.assertEqual(replay.get_json()["wallet_balance"], 600.00)

        audit = reconcile_wallet("DL01AB1234")
        self.assertTrue(audit["consistent"])
        self.assertEqual(audit["tx_count"], 2)

    def test_webhook_signature_check_and_idempotency(self):
        order = create_payment_order(vehicle_id="DL01AB1234", amount=Decimal("300.00"))
        body = json.dumps({
            "event": "payment.captured",
            "payload": {"payment": {"entity": {"id": "pay_wh_001", "order_id": order["order_id"]}}},
        }).encode("utf-8")

        # Invalid webhook signature -> 403
        bad = self.client.post(
            "/api/payments/webhook",
            data=body,
            content_type="application/json",
            headers={"X-Razorpay-Signature": "bad_sig"},
        )
        self.assertEqual(bad.status_code, 403)
        self.assertEqual(reconcile_wallet("DL01AB1234")["stored_balance"], 100.00)

        # Valid webhook signature -> credits once
        sig = compute_webhook_signature(body, self.vehicle_app.SANDBOX_PAYMENT_SECRET)
        ok1 = self.client.post(
            "/api/payments/webhook",
            data=body,
            content_type="application/json",
            headers={"X-Razorpay-Signature": sig},
        )
        self.assertEqual(ok1.status_code, 200)
        self.assertFalse(ok1.get_json()["already_paid"])
        self.assertEqual(ok1.get_json()["wallet_balance"], 400.00)

        # Duplicate webhook -> idempotent no-op
        ok2 = self.client.post(
            "/api/payments/webhook",
            data=body,
            content_type="application/json",
            headers={"X-Razorpay-Signature": sig},
        )
        self.assertEqual(ok2.status_code, 200)
        self.assertTrue(ok2.get_json()["already_paid"])
        self.assertEqual(ok2.get_json()["wallet_balance"], 400.00)

    def test_concurrent_verify_and_webhook_settle_exactly_once(self):
        order = create_payment_order(vehicle_id="DL01AB1234", amount=Decimal("450.00"))
        payment_id = "pay_race_001"
        sig = compute_checkout_signature(order["order_id"], payment_id, self.vehicle_app.SANDBOX_PAYMENT_SECRET)

        def settle_task(i):
            return complete_payment_order(
                order_id=order["order_id"],
                payment_id=payment_id,
                signature=sig,
                verify_sig=(i % 2 == 0),
                source="checkout" if i % 2 == 0 else "webhook",
            ).already_paid

        with ThreadPoolExecutor(max_workers=8) as ex:
            flags = list(ex.map(settle_task, range(8)))

        self.assertEqual(flags.count(False), 1)
        self.assertEqual(flags.count(True), 7)

        audit = reconcile_wallet("DL01AB1234")
        self.assertTrue(audit["consistent"])
        self.assertEqual(audit["stored_balance"], 550.00)
        self.assertEqual(audit["tx_count"], 2)


if __name__ == "__main__":
    unittest.main()
