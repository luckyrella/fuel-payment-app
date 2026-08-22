import sqlite3
import os
from dotenv import load_dotenv

# Load environment variables
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

# ── Fuel prices (₹ per litre) — defaults; overridden by DB ────
FUEL_PRICES = {
    "petrol_normal": 109,
    "petrol_performance": 115,
    "diesel": 96
}

# ── Request behaviour ─────────────────────────────────────────
REQUEST_TIMEOUT_MINUTES = 15          # auto-expire pending requests
MAX_LOGIN_ATTEMPTS = 5                # lock after N failures
LOCKOUT_MINUTES = 1                   # lockout duration (60 seconds)

# ── Database ──────────────────────────────────────────────────
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "database.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # better concurrent reads
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _column_exists(conn, table, column):
    """Check whether *column* already exists in *table*."""
    cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    return column in cols


def get_total_pumps():
    """Retrieve the total number of pumps from settings; defaults to 4."""
    try:
        conn = get_db()
        row = conn.execute("SELECT value FROM settings WHERE key='total_pumps'").fetchone()
        conn.close()
        if row and row["value"].isdigit():
            return int(row["value"])
    except Exception:
        pass
    return 4


def get_show_inventory():
    """Check whether fuel inventory is visible to vehicle users. Returns True/False."""
    try:
        conn = get_db()
        row = conn.execute("SELECT value FROM settings WHERE key='show_inventory_to_users'").fetchone()
        conn.close()
        if row:
            return row["value"] == "1"
    except Exception:
        pass
    return True  # default: visible


def _load_fuel_prices():
    """Load fuel prices from database, fall back to defaults."""
    try:
        conn = get_db()
        rows = conn.execute("SELECT fuel_key, price_per_litre FROM fuel_prices").fetchall()
        conn.close()
        if rows:
            for r in rows:
                FUEL_PRICES[r["fuel_key"]] = r["price_per_litre"]
    except Exception:
        pass  # table may not exist yet


def init_db():
    conn = get_db()

    # ── Core tables ───────────────────────────────────────────
    conn.execute("""
    CREATE TABLE IF NOT EXISTS settings (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE,
        value TEXT
    )
    """)
    conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('total_pumps', '4')")
    conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('show_inventory_to_users', '1')")

    conn.execute("""
    CREATE TABLE IF NOT EXISTS vehicles (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        vehicle_id TEXT UNIQUE,
        driver_name TEXT,
        phone TEXT DEFAULT '',
        password TEXT DEFAULT '',
        pin TEXT DEFAULT '',
        wallet_balance REAL DEFAULT 0,
        created_at TEXT
    )
    """)

    conn.execute("""
    CREATE TABLE IF NOT EXISTS fuel_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        vehicle_id TEXT,
        pump_number INTEGER,
        fuel_type TEXT,
        fuel_variant TEXT,
        input_mode TEXT,
        liters REAL,
        amount REAL,
        status TEXT,
        payment_source TEXT,
        operator_name TEXT DEFAULT '',
        created_at TEXT,
        updated_at TEXT
    )
    """)

    conn.execute("""
    CREATE TABLE IF NOT EXISTS operators (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        password TEXT,
        full_name TEXT,
        assigned_pump INTEGER,
        is_online INTEGER DEFAULT 0,
        session_token TEXT,
        last_login TEXT,
        last_logout TEXT,
        created_at TEXT
    )
    """)

    conn.execute("""
    CREATE TABLE IF NOT EXISTS admins (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        password TEXT,
        full_name TEXT,
        created_at TEXT
    )
    """)

    conn.execute("""
    CREATE TABLE IF NOT EXISTS recharges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        vehicle_id TEXT,
        driver_name TEXT,
        amount REAL,
        created_at TEXT
    )
    """)

    # ── Fuel prices table (editable by admin) ─────────────────
    conn.execute("""
    CREATE TABLE IF NOT EXISTS fuel_prices (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fuel_key TEXT UNIQUE,
        label TEXT,
        price_per_litre REAL,
        updated_at TEXT
    )
    """)

    # Seed default prices if empty
    existing = conn.execute("SELECT COUNT(*) FROM fuel_prices").fetchone()[0]
    if existing == 0:
        from datetime import datetime
        now = datetime.now().isoformat()
        conn.execute("INSERT INTO fuel_prices (fuel_key, label, price_per_litre, updated_at) VALUES (?,?,?,?)",
                     ("petrol_normal", "Petrol Normal", 109, now))
        conn.execute("INSERT INTO fuel_prices (fuel_key, label, price_per_litre, updated_at) VALUES (?,?,?,?)",
                     ("petrol_performance", "Petrol Performance", 115, now))
        conn.execute("INSERT INTO fuel_prices (fuel_key, label, price_per_litre, updated_at) VALUES (?,?,?,?)",
                     ("diesel", "Diesel", 96, now))

    # ── Notifications log table ───────────────────────────────
    conn.execute("""
    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        vehicle_id TEXT,
        driver_name TEXT,
        type TEXT,
        message TEXT,
        created_at TEXT
    )
    """)

    # ── Fuel inventory table ───────────────────────────────────
    conn.execute("""
    CREATE TABLE IF NOT EXISTS fuel_inventory (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fuel_type TEXT UNIQUE,
        current_stock REAL DEFAULT 0,
        max_capacity REAL DEFAULT 10000,
        updated_at TEXT
    )
    """)

    # Seed default inventory if empty
    inv_count = conn.execute("SELECT COUNT(*) FROM fuel_inventory").fetchone()[0]
    if inv_count == 0:
        from datetime import datetime as _dt
        _now = _dt.now().isoformat()
        conn.execute("INSERT INTO fuel_inventory (fuel_type, current_stock, max_capacity, updated_at) VALUES (?,?,?,?)",
                     ("petrol", 5000, 10000, _now))
        conn.execute("INSERT INTO fuel_inventory (fuel_type, current_stock, max_capacity, updated_at) VALUES (?,?,?,?)",
                     ("diesel", 5000, 10000, _now))

    # ── Fuel orders table ──────────────────────────────────────
    conn.execute("""
    CREATE TABLE IF NOT EXISTS fuel_orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        fuel_type TEXT,
        quantity REAL,
        order_status TEXT DEFAULT 'pending',
        ordered_at TEXT,
        delivered_at TEXT
    )
    """)

    # ── Safe migrations for existing databases ────────────────
    for col, dtype in [("phone", "TEXT DEFAULT ''"),
                       ("password", "TEXT DEFAULT ''"),
                       ("pin", "TEXT DEFAULT ''")]:
        if not _column_exists(conn, "vehicles", col):
            conn.execute(f"ALTER TABLE vehicles ADD COLUMN {col} {dtype}")

    # Operator pump assignment migration
    if not _column_exists(conn, "operators", "assigned_pump"):
        conn.execute("ALTER TABLE operators ADD COLUMN assigned_pump INTEGER")

    # Operator online tracking migration
    if not _column_exists(conn, "operators", "is_online"):
        conn.execute("ALTER TABLE operators ADD COLUMN is_online INTEGER DEFAULT 0")
    if not _column_exists(conn, "operators", "last_login"):
        conn.execute("ALTER TABLE operators ADD COLUMN last_login TEXT")
    if not _column_exists(conn, "operators", "last_logout"):
        conn.execute("ALTER TABLE operators ADD COLUMN last_logout TEXT")
    if not _column_exists(conn, "operators", "session_token"):
        conn.execute("ALTER TABLE operators ADD COLUMN session_token TEXT")

    # Operator name on fuel requests migration
    if not _column_exists(conn, "fuel_requests", "operator_name"):
        conn.execute("ALTER TABLE fuel_requests ADD COLUMN operator_name TEXT DEFAULT ''")

    # ── Performance indexes ───────────────────────────────────
    conn.execute("CREATE INDEX IF NOT EXISTS idx_fuel_requests_vehicle_id ON fuel_requests(vehicle_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_fuel_requests_status ON fuel_requests(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_fuel_requests_created_at ON fuel_requests(created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_fuel_requests_operator ON fuel_requests(operator_name)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_recharges_vehicle_id ON recharges(vehicle_id)")

    conn.commit()
    conn.close()

    # Load prices from DB into memory
    _load_fuel_prices()