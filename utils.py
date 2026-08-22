"""Shared utilities for both Vehicle and Provider portals."""
from markupsafe import escape
from datetime import datetime, timedelta
from config import get_db, FUEL_PRICES, REQUEST_TIMEOUT_MINUTES
import base64
import io


def sanitize(val):
    """Escape HTML from user input."""
    if val is None:
        return ""
    return str(escape(val.strip()))


def log_notification(vehicle_id, driver_name, msg_type, message):
    """Log a notification to the database."""
    try:
        conn = get_db()
        conn.execute(
            "INSERT INTO notifications (vehicle_id, driver_name, type, message, created_at) VALUES (?,?,?,?,?)",
            (vehicle_id, driver_name, msg_type, message, datetime.now().isoformat())
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def generate_qr_base64(data_str):
    """Generate a QR code as base64 image string."""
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
    conn = get_db()
    conn.execute(
        "UPDATE fuel_requests SET status='expired', updated_at=? WHERE status='pending' AND created_at < ?",
        (datetime.now().isoformat(), cutoff)
    )
    conn.commit()
    conn.close()


def get_fuel_prices():
    """Load current fuel prices from DB."""
    try:
        conn = get_db()
        rows = conn.execute("SELECT fuel_key, price_per_litre FROM fuel_prices").fetchall()
        conn.close()
        prices = {}
        for r in rows:
            prices[r["fuel_key"]] = r["price_per_litre"]
        return prices if prices else FUEL_PRICES
    except Exception:
        return FUEL_PRICES


def check_rate_limit(attempts_store, ip, max_attempts=5, window_seconds=60):
    """Return True if request is within limits, else False."""
    now = datetime.now()
    attempts = attempts_store.get(ip, [])
    attempts = [t for t in attempts if (now - t).total_seconds() < window_seconds]
    attempts_store[ip] = attempts
    if len(attempts) >= max_attempts:
        return False
    attempts.append(now)
    attempts_store[ip] = attempts
    return True


def clear_rate_limit(attempts_store, ip):
    """Clear rate limit history for a successful action from an IP."""
    if ip in attempts_store:
        del attempts_store[ip]


def verify_notify_secret(request_obj, expected_secret):
    """Verify the shared secret in /api/notify requests. Returns True if valid."""
    token = request_obj.headers.get("X-Notify-Secret", "")
    return token == expected_secret
