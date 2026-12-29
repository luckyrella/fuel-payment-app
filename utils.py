"""Shared utilities for both Vehicle and Provider portals."""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
from decimal import Decimal
import hmac
import io
import logging
import threading
from typing import Any

from markupsafe import escape

from config import FUEL_PRICES, REQUEST_TIMEOUT_MINUTES
from db import DBRow, db_transaction, get_db

logger = logging.getLogger("fuelpay.utils")
_rate_limit_lock = threading.Lock()


def sanitize(val: Any) -> str:
    """Escape HTML from user input."""
    if val is None:
        return ""
    return str(escape(str(val).strip()))


def normalize_json(obj: Any) -> Any:
    """Recursively convert Decimal, DBRow, and datetime objects to JSON-safe values."""
    if isinstance(obj, DBRow):
        return {k: normalize_json(v) for k, v in obj.items()}
    if isinstance(obj, dict):
        return {k: normalize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [normalize_json(v) for v in obj]
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    return obj


def log_notification(vehicle_id, driver_name, msg_type, message, conn=None):
    """Log a notification using the caller's transaction connection when provided."""
    sql = "INSERT INTO notifications (vehicle_id, driver_name, type, message, created_at) VALUES (?,?,?,?,?)"
    params = (vehicle_id, driver_name, msg_type, message, datetime.now().isoformat())
    if conn is not None:
        conn.execute(sql, params)
        return
    try:
        with db_transaction() as tx_conn:
            tx_conn.execute(sql, params)
    except Exception as exc:
        logger.warning("Failed to log notification (%s): %s", msg_type, exc)


def generate_qr_base64(data_str):
    """Generate a QR code as base64 PNG image string."""
    try:
        import qrcode

        qr = qrcode.QRCode(version=1, box_size=6, border=2)
        qr.add_data(data_str)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")
        buffer.seek(0)
        return base64.b64encode(buffer.read()).decode("utf-8")
    except ImportError:
        return None


def expire_old_requests():
    """Mark pending requests older than REQUEST_TIMEOUT_MINUTES as expired."""
    cutoff = (datetime.now() - timedelta(minutes=REQUEST_TIMEOUT_MINUTES)).isoformat()
    now = datetime.now().isoformat()
    try:
        with db_transaction() as conn:
            cur = conn.execute(
                "UPDATE fuel_requests SET status='expired', updated_at=? WHERE status='pending' AND created_at < ?",
                (now, cutoff),
            )
            return cur.rowcount
    except Exception as exc:
        logger.warning("Failed to expire old requests: %s", exc)
        return 0


def get_fuel_prices():
    """Load current fuel prices from DB as float dict (safe for templates/JSON)."""
    try:
        conn = get_db()
        try:
            rows = conn.execute("SELECT fuel_key, price_per_litre FROM fuel_prices").fetchall()
        finally:
            conn.close()
        prices = {r["fuel_key"]: float(r["price_per_litre"]) for r in rows}
        return prices if prices else dict(FUEL_PRICES)
    except Exception as exc:
        logger.debug("Falling back to default FUEL_PRICES: %s", exc)
        return dict(FUEL_PRICES)


def check_rate_limit(attempts_store, ip, max_attempts=5, window_seconds=60):
    """Thread-safe sliding-window rate limiter. Returns True if allowed."""
    now = datetime.now()
    with _rate_limit_lock:
        attempts = [
            t for t in attempts_store.get(ip, [])
            if (now - t).total_seconds() < window_seconds
        ]
        if len(attempts) >= max_attempts:
            attempts_store[ip] = attempts
            return False
        attempts.append(now)
        attempts_store[ip] = attempts
        return True


def clear_rate_limit(attempts_store, ip):
    """Clear rate limit history for a successful action from an IP."""
    with _rate_limit_lock:
        attempts_store.pop(ip, None)


def verify_notify_secret(request_obj, expected_secret):
    """Constant-time verification of X-Notify-Secret header."""
    token = request_obj.headers.get("X-Notify-Secret", "")
    if not token or not expected_secret:
        return False
    return hmac.compare_digest(token, expected_secret)
