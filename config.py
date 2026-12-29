"""Centralized configuration and database compatibility exports."""
import logging
import os
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

# ── Logging ────────────────────────────────────────────────────
LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("fuelpay.config")

# ── Environment ────────────────────────────────────────────────
FLASK_ENV = os.environ.get("FLASK_ENV", "development").lower()
IS_PRODUCTION = FLASK_ENV == "production"

# ── Database ───────────────────────────────────────────────────
DEFAULT_SQLITE_PATH = os.path.join(BASE_DIR, "database.db")
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DEFAULT_SQLITE_PATH}")
DB_POOL_MIN = int(os.environ.get("DB_POOL_MIN", "1"))
DB_POOL_MAX = int(os.environ.get("DB_POOL_MAX", "10"))

# ── Secrets & Inter-Service URLs ───────────────────────────────
_DEV_VEHICLE_SECRET = "vehicle_secret_key_2026_!@#"
_DEV_PROVIDER_SECRET = "provider_secret_key_2026_!@#"
_DEV_NOTIFY_SECRET = "notify_shared_secret_2026"

VEHICLE_SECRET_KEY = os.environ.get("VEHICLE_SECRET_KEY", _DEV_VEHICLE_SECRET)
PROVIDER_SECRET_KEY = os.environ.get("PROVIDER_SECRET_KEY", _DEV_PROVIDER_SECRET)
NOTIFY_SECRET = os.environ.get("NOTIFY_SECRET", _DEV_NOTIFY_SECRET)

VEHICLE_APP_URL = os.environ.get("VEHICLE_APP_URL", "http://localhost:5000").rstrip("/")
PROVIDER_APP_URL = os.environ.get("PROVIDER_APP_URL", "http://localhost:5001").rstrip("/")

_default_origins = f"{VEHICLE_APP_URL},{PROVIDER_APP_URL}"
CORS_ALLOWED_ORIGINS = [
    o.strip() for o in os.environ.get("CORS_ALLOWED_ORIGINS", _default_origins).split(",") if o.strip()
]

# ── Security Flags ─────────────────────────────────────────────
FORCE_HTTPS = os.environ.get("FORCE_HTTPS", "true" if IS_PRODUCTION else "false").lower() in ("1", "true", "yes")
SESSION_COOKIE_SECURE = os.environ.get(
    "SESSION_COOKIE_SECURE", "true" if IS_PRODUCTION else "false"
).lower() in ("1", "true", "yes")
TRUST_PROXY = os.environ.get("TRUST_PROXY", "true" if IS_PRODUCTION else "false").lower() in ("1", "true", "yes")

# ── Payment Gateway (Razorpay-compatible HMAC-SHA256 flow) ──────
# "sandbox" uses the local signed checkout simulator with identical order/verify/webhook flow.
# "razorpay" calls the live Razorpay Orders API (https://api.razorpay.com/v1/orders).
PAYMENT_PROVIDER = os.environ.get("PAYMENT_PROVIDER", "sandbox").strip().lower()
RAZORPAY_KEY_ID = os.environ.get("RAZORPAY_KEY_ID", "")
RAZORPAY_KEY_SECRET = os.environ.get("RAZORPAY_KEY_SECRET", "")
RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
SANDBOX_PAYMENT_SECRET = os.environ.get("SANDBOX_PAYMENT_SECRET", NOTIFY_SECRET)

# ── Seed Admin (used only when admins table is empty) ──────────
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin1")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin1" if not IS_PRODUCTION else "")

# ── Fuel prices (₹ per litre) — defaults; overridden by DB ────
FUEL_PRICES = {
    "petrol_normal": 109.0,
    "petrol_performance": 115.0,
    "diesel": 96.0,
}

# ── Request behaviour ──────────────────────────────────────────
REQUEST_TIMEOUT_MINUTES = int(os.environ.get("REQUEST_TIMEOUT_MINUTES", "15"))
MAX_LOGIN_ATTEMPTS = int(os.environ.get("MAX_LOGIN_ATTEMPTS", "5"))
LOCKOUT_MINUTES = int(os.environ.get("LOCKOUT_MINUTES", "1"))
MAX_RECHARGE_AMOUNT = float(os.environ.get("MAX_RECHARGE_AMOUNT", "50000"))

# Backwards compatibility for anything importing DB_PATH directly
DB_PATH = DEFAULT_SQLITE_PATH


def validate_production_config(service_name="app"):
    """Fail fast if insecure default settings are used in production."""
    if not IS_PRODUCTION:
        return

    errors = []
    if service_name in ("vehicle", "app") and (
        not VEHICLE_SECRET_KEY or VEHICLE_SECRET_KEY == _DEV_VEHICLE_SECRET
    ):
        errors.append("VEHICLE_SECRET_KEY must be set to a strong unique secret in production.")
    if service_name in ("provider", "app") and (
        not PROVIDER_SECRET_KEY or PROVIDER_SECRET_KEY == _DEV_PROVIDER_SECRET
    ):
        errors.append("PROVIDER_SECRET_KEY must be set to a strong unique secret in production.")
    if not NOTIFY_SECRET or NOTIFY_SECRET == _DEV_NOTIFY_SECRET:
        errors.append("NOTIFY_SECRET must be set to a strong unique secret in production.")
    if DATABASE_URL.startswith("sqlite:"):
        errors.append("DATABASE_URL must point to PostgreSQL in production (SQLite is dev/test only).")
    if service_name in ("provider", "app") and ADMIN_PASSWORD in ("", "admin1"):
        logger.warning(
            "ADMIN_PASSWORD is empty or default in production; ensure an admin exists in the admins table."
        )

    if service_name in ("vehicle", "app") and PAYMENT_PROVIDER == "razorpay":
        if not RAZORPAY_KEY_ID or not RAZORPAY_KEY_SECRET:
            errors.append("RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are required when PAYMENT_PROVIDER=razorpay.")
        if not RAZORPAY_WEBHOOK_SECRET:
            errors.append("RAZORPAY_WEBHOOK_SECRET is required when PAYMENT_PROVIDER=razorpay.")

    if errors:
        raise RuntimeError("Invalid production configuration:\n- " + "\n- ".join(errors))


# ── Database exports (implemented in db.py) ────────────────────
from db import (  # noqa: E402,F401
    check_db_health,
    close_pool,
    db_transaction,
    get_db,
    init_db as _db_init,
    is_postgres,
    reset_db_engine,
)


def _load_fuel_prices():
    """Load fuel prices from database into in-memory defaults."""
    try:
        conn = get_db()
        try:
            rows = conn.execute("SELECT fuel_key, price_per_litre FROM fuel_prices").fetchall()
        finally:
            conn.close()
        if rows:
            for r in rows:
                FUEL_PRICES[r["fuel_key"]] = float(r["price_per_litre"])
    except Exception as exc:
        logger.debug("Could not load fuel prices yet: %s", exc)


def get_total_pumps():
    """Retrieve the total number of pumps from settings; defaults to 4."""
    try:
        conn = get_db()
        try:
            row = conn.execute("SELECT value FROM settings WHERE key=?", ("total_pumps",)).fetchone()
        finally:
            conn.close()
        if row and str(row["value"]).isdigit():
            return int(row["value"])
    except Exception as exc:
        logger.debug("Falling back to default total_pumps=4: %s", exc)
    return 4


def get_show_inventory():
    """Check whether fuel inventory is visible to vehicle users."""
    try:
        conn = get_db()
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key=?", ("show_inventory_to_users",)
            ).fetchone()
        finally:
            conn.close()
        if row is not None:
            return str(row["value"]) == "1"
    except Exception as exc:
        logger.debug("Falling back to default show_inventory=True: %s", exc)
    return True


def init_db():
    """Initialize schema, seed defaults/admin, and load fuel prices."""
    _db_init(admin_username=ADMIN_USERNAME, admin_password=ADMIN_PASSWORD)
    _load_fuel_prices()
