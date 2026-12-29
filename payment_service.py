"""End-to-end payment gateway service (Razorpay-compatible HMAC-SHA256 + idempotent webhooks).

Supports two providers controlled by ``PAYMENT_PROVIDER``:
- ``razorpay``: creates real orders via https://api.razorpay.com/v1/orders and verifies
  checkout & webhook HMAC-SHA256 signatures using RAZORPAY_KEY_SECRET / RAZORPAY_WEBHOOK_SECRET.
- ``sandbox``: executes the exact same DB order -> HMAC-SHA256 signed callback / webhook ->
  atomic wallet credit ledger flow locally without requiring live merchant credentials.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import hashlib
import hmac
import logging
from typing import Any, Optional
import uuid

import requests

from config import (
    MAX_RECHARGE_AMOUNT,
    PAYMENT_PROVIDER,
    RAZORPAY_KEY_ID,
    RAZORPAY_KEY_SECRET,
    RAZORPAY_WEBHOOK_SECRET,
    SANDBOX_PAYMENT_SECRET,
)
from db import db_transaction
from utils import log_notification
from wallet_service import (
    FuelPayError,
    InvalidStateError,
    ResourceNotFoundError,
    ValidationError,
    _record_ledger_entry,
    to_decimal,
)

logger = logging.getLogger("fuelpay.payments")


class SignatureVerificationError(FuelPayError):
    """Raised when a checkout or webhook HMAC-SHA256 signature fails verification."""


class PaymentGatewayError(FuelPayError):
    """Raised when an upstream payment gateway call fails."""


def _active_signing_secret(provider: str) -> str:
    if provider == "razorpay":
        return RAZORPAY_KEY_SECRET
    return SANDBOX_PAYMENT_SECRET


def _active_webhook_secret(provider: str) -> str:
    if provider == "razorpay":
        return RAZORPAY_WEBHOOK_SECRET
    return SANDBOX_PAYMENT_SECRET


def compute_checkout_signature(order_id: str, payment_id: str, secret: str) -> str:
    """Compute Razorpay-compatible HMAC-SHA256 checkout signature over ``order_id|payment_id``."""
    payload = f"{order_id}|{payment_id}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def verify_checkout_signature(order_id: str, payment_id: str, signature: str, provider: str) -> bool:
    """Constant-time verification of checkout payment signature."""
    secret = _active_signing_secret(provider)
    if not order_id or not payment_id or not signature or not secret:
        return False
    expected = compute_checkout_signature(order_id, payment_id, secret)
    return hmac.compare_digest(expected, signature.strip())


def compute_webhook_signature(raw_body: bytes, secret: str) -> str:
    """Compute Razorpay-compatible HMAC-SHA256 webhook signature over raw request body."""
    return hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()


def verify_webhook_signature(raw_body: bytes, signature: str, provider: Optional[str] = None) -> bool:
    """Constant-time verification of webhook signature."""
    secret = _active_webhook_secret(provider or PAYMENT_PROVIDER)
    if not raw_body or not signature or not secret:
        return False
    expected = compute_webhook_signature(raw_body, secret)
    return hmac.compare_digest(expected, signature.strip())


def _create_razorpay_order(amount: Decimal, currency: str, receipt: str) -> str:
    """Call Razorpay REST API to create an order and return its order_id."""
    if not RAZORPAY_KEY_ID or not RAZORPAY_KEY_SECRET:
        raise PaymentGatewayError("Razorpay credentials are not configured.")
    amount_paise = int(amount * 100)
    try:
        resp = requests.post(
            "https://api.razorpay.com/v1/orders",
            auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET),
            json={"amount": amount_paise, "currency": currency, "receipt": receipt},
            timeout=10,
        )
        resp.raise_for_status()
        data = resp.json()
        return str(data["id"])
    except Exception as exc:
        logger.error("Razorpay order creation failed: %s", exc)
        raise PaymentGatewayError("Failed to create payment order with gateway.") from exc


def create_payment_order(
    *,
    vehicle_id: str,
    amount: Any,
    currency: str = "INR",
    idempotency_key: Optional[str] = None,
    provider: Optional[str] = None,
) -> dict[str, Any]:
    """Create a pending payment order in DB (and upstream gateway if Razorpay)."""
    dec_amount = to_decimal(amount, "recharge amount")
    cap = to_decimal(MAX_RECHARGE_AMOUNT, "maximum recharge amount")
    if dec_amount <= Decimal("0.00"):
        raise ValidationError("Recharge amount must be greater than zero.")
    if dec_amount > cap:
        raise ValidationError(f"Maximum recharge is ₹{cap:.2f} at a time.")

    active_provider = (provider or PAYMENT_PROVIDER).strip().lower()
    if active_provider not in ("sandbox", "razorpay"):
        raise ValidationError(f"Unsupported payment provider: {active_provider}")

    clean_key = (idempotency_key or "").strip() or None
    now = datetime.now().isoformat()

    with db_transaction() as conn:
        vehicle = conn.execute(
            "SELECT vehicle_id, driver_name FROM vehicles WHERE vehicle_id=?",
            (vehicle_id,),
        ).fetchone()
        if not vehicle:
            raise ResourceNotFoundError("Vehicle not found.")

        if clean_key:
            existing = conn.execute(
                "SELECT * FROM payment_orders WHERE idempotency_key=? AND vehicle_id=?",
                (clean_key, vehicle_id),
            ).fetchone()
            if existing:
                return existing.to_dict()

        if active_provider == "razorpay":
            order_id = _create_razorpay_order(dec_amount, currency, clean_key or f"rcpt_{uuid.uuid4().hex[:12]}")
        else:
            order_id = f"order_sbx_{uuid.uuid4().hex[:16]}"

        conn.execute(
            """
            INSERT INTO payment_orders
                (order_id, provider, vehicle_id, amount, currency, status, idempotency_key, created_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (order_id, active_provider, vehicle_id, dec_amount, currency, "created", clean_key, now),
        )

    return {
        "order_id": order_id,
        "provider": active_provider,
        "vehicle_id": vehicle_id,
        "amount": float(dec_amount),
        "currency": currency,
        "status": "created",
        "key_id": RAZORPAY_KEY_ID if active_provider == "razorpay" else "sandbox_key",
        "created_at": now,
    }


def get_payment_order(order_id: str, vehicle_id: Optional[str] = None) -> dict[str, Any]:
    with db_transaction() as conn:
        if vehicle_id:
            row = conn.execute(
                "SELECT * FROM payment_orders WHERE order_id=? AND vehicle_id=?",
                (order_id, vehicle_id),
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM payment_orders WHERE order_id=?", (order_id,)).fetchone()
        if not row:
            raise ResourceNotFoundError("Payment order not found.")
        return row.to_dict()


@dataclass
class PaymentSettlement:
    order_id: str
    payment_id: str
    vehicle_id: str
    amount: Decimal
    new_balance: Decimal
    already_paid: bool = False


def complete_payment_order(
    *,
    order_id: str,
    payment_id: str,
    signature: str,
    verify_sig: bool = True,
    source: str = "checkout",
) -> PaymentSettlement:
    """Verify signature and atomically settle a payment order into the vehicle wallet.

    Idempotent: repeated verify callbacks and webhooks for the same order credit exactly once.
    """
    if not order_id or not payment_id:
        raise ValidationError("order_id and payment_id are required.")

    now = datetime.now().isoformat()
    with db_transaction() as conn:
        lock = conn.lock_clause()
        order = conn.execute(
            f"SELECT * FROM payment_orders WHERE order_id=? {lock}",
            (order_id,),
        ).fetchone()
        if not order:
            raise ResourceNotFoundError("Payment order not found.")

        if verify_sig and not verify_checkout_signature(order_id, payment_id, signature, order["provider"]):
            raise SignatureVerificationError("Invalid payment signature.")

        vehicle = conn.execute(
            f"SELECT vehicle_id, driver_name, wallet_balance FROM vehicles WHERE vehicle_id=? {lock}",
            (order["vehicle_id"],),
        ).fetchone()
        if not vehicle:
            raise ResourceNotFoundError("Vehicle not found.")

        current_balance = to_decimal(vehicle["wallet_balance"])
        amount = to_decimal(order["amount"])

        # Idempotency: if already settled, return cleanly with zero double-credit
        if order["status"] == "paid":
            return PaymentSettlement(
                order_id=order_id,
                payment_id=order["provider_payment_id"] or payment_id,
                vehicle_id=order["vehicle_id"],
                amount=amount,
                new_balance=current_balance,
                already_paid=True,
            )

        if order["status"] == "failed":
            raise InvalidStateError("Payment order has already failed.")

        # Conditional state transition prevents concurrent verify + webhook double-credit
        cur = conn.execute(
            """
            UPDATE payment_orders
            SET status='paid', provider_payment_id=?, signature_verified=1, paid_at=?
            WHERE order_id=? AND status='created'
            """,
            (payment_id, now, order_id),
        )
        if cur.rowcount != 1:
            return PaymentSettlement(
                order_id=order_id,
                payment_id=payment_id,
                vehicle_id=order["vehicle_id"],
                amount=amount,
                new_balance=current_balance,
                already_paid=True,
            )

        # Atomic wallet credit
        conn.execute(
            "UPDATE vehicles SET wallet_balance = wallet_balance + ? WHERE vehicle_id=?",
            (amount, order["vehicle_id"]),
        )
        updated = conn.execute(
            "SELECT wallet_balance FROM vehicles WHERE vehicle_id=?",
            (order["vehicle_id"],),
        ).fetchone()
        new_balance = to_decimal(updated["wallet_balance"])

        if conn.is_postgres:
            recharge_id = conn.execute(
                """
                INSERT INTO recharges (vehicle_id, driver_name, amount, idempotency_key, created_at)
                VALUES (?,?,?,?,?) RETURNING id
                """,
                (order["vehicle_id"], vehicle["driver_name"], amount, f"pay:{order_id}", now),
            ).fetchone()["id"]
        else:
            recharge_id = conn.execute(
                """
                INSERT INTO recharges (vehicle_id, driver_name, amount, idempotency_key, created_at)
                VALUES (?,?,?,?,?)
                """,
                (order["vehicle_id"], vehicle["driver_name"], amount, f"pay:{order_id}", now),
            ).lastrowid

        _record_ledger_entry(
            conn,
            vehicle_id=order["vehicle_id"],
            tx_type="recharge",
            direction="credit",
            amount=amount,
            balance_before=current_balance,
            balance_after=new_balance,
            reference_type=f"payment_{source}",
            reference_id=recharge_id,
            idempotency_key=f"payment:{order_id}",
            description=f"Verified {order['provider']} payment {payment_id} ({order_id})",
            created_at=now,
        )

        log_notification(
            order["vehicle_id"],
            vehicle["driver_name"],
            "recharge",
            f"Payment verified (₹{amount:.2f}, ref: {payment_id}). New balance: ₹{new_balance:.2f}",
            conn=conn,
        )

        return PaymentSettlement(
            order_id=order_id,
            payment_id=payment_id,
            vehicle_id=order["vehicle_id"],
            amount=amount,
            new_balance=new_balance,
            already_paid=False,
        )


def fail_payment_order(*, order_id: str, reason: str = "Payment cancelled by user") -> dict[str, Any]:
    """Mark a created payment order as failed without touching the wallet."""
    with db_transaction() as conn:
        lock = conn.lock_clause()
        order = conn.execute(
            f"SELECT * FROM payment_orders WHERE order_id=? {lock}",
            (order_id,),
        ).fetchone()
        if not order:
            raise ResourceNotFoundError("Payment order not found.")
        if order["status"] == "paid":
            raise InvalidStateError("Cannot fail an already paid order.")
        conn.execute(
            "UPDATE payment_orders SET status='failed', failure_reason=? WHERE order_id=? AND status='created'",
            (reason[:250], order_id),
        )
        return {"order_id": order_id, "status": "failed", "reason": reason}
