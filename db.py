"""PostgreSQL-first database abstraction with SQLite dev/test fallback.

Features:
- Supports PostgreSQL via psycopg v3 (with optional psycopg_pool ConnectionPool).
- Supports explicit ``sqlite:///path/to/db.sqlite`` URLs for local dev and isolated unit tests.
- Unified DBRow wrapper supporting mapping (row['col']), attribute (row.col), and index (row[0]) access.
- Translates ISO-formatted timestamps consistently so Jinja templates can safely slice strings.
- Context-managed ``db_transaction()`` ensuring atomic commit/rollback and proper connection cleanup.
- Row-locking helpers (``SELECT ... FOR UPDATE`` on PostgreSQL, ``BEGIN IMMEDIATE`` on SQLite).
- Immutable ``wallet_transactions`` ledger table and CHECK constraints for wallet consistency.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
import logging
import os
import sqlite3
import threading
from typing import Any, Iterable, Optional

from werkzeug.security import generate_password_hash

logger = logging.getLogger("fuelpay.db")

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - optional when running SQLite-only tests
    psycopg = None
    dict_row = None

try:
    from psycopg_pool import ConnectionPool
except ImportError:  # pragma: no cover - pool is optional fallback to direct connect
    ConnectionPool = None


_engine_lock = threading.Lock()
_active_url: Optional[str] = None
_pg_pool: Any = None


def _get_configured_url() -> str:
    return os.environ.get(
        "DATABASE_URL",
        f"sqlite:///{os.path.join(os.path.dirname(os.path.abspath(__file__)), 'database.db')}",
    )


def _normalize_pg_url(url: str) -> str:
    # Render / Heroku / Railway sometimes supply postgres:// instead of postgresql://
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def is_postgres(url: Optional[str] = None) -> bool:
    target = (url or _active_url or _get_configured_url()).strip().lower()
    return target.startswith("postgresql://") or target.startswith("postgres://")


def _sqlite_path(url: str) -> str:
    raw = url[len("sqlite:///"):]
    if raw == ":memory:":
        return raw
    return os.path.abspath(raw)


def _normalize_value(value: Any) -> Any:
    """Format DB timestamps to ISO strings so templates can slice them consistently."""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


class DBRow:
    """Row object compatible with sqlite3.Row, dicts, and Jinja attribute access."""

    __slots__ = ("_keys", "_values", "_map")

    def __init__(self, columns: list[str], values: Iterable[Any]):
        normalized = tuple(_normalize_value(v) for v in values)
        self._keys = tuple(columns)
        self._values = normalized
        self._map = dict(zip(self._keys, self._values))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DBRow":
        return cls(list(data.keys()), list(data.values()))

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return self._map[key]

    def __getattr__(self, name: str) -> Any:
        try:
            return self._map[name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def __contains__(self, key: object) -> bool:
        return key in self._map

    def __iter__(self):
        return iter(self._keys)

    def __len__(self) -> int:
        return len(self._keys)

    def keys(self):
        return self._keys

    def values(self):
        return self._values

    def items(self):
        return self._map.items()

    def get(self, key: str, default: Any = None) -> Any:
        return self._map.get(key, default)

    def to_dict(self) -> dict[str, Any]:
        return dict(self._map)

    def __repr__(self) -> str:
        return f"DBRow({self._map!r})"


def _translate_placeholders(sql: str, target_dialect: str) -> str:
    """Convert ``?`` placeholders to ``%s`` for PostgreSQL outside single-quoted literals."""
    if target_dialect != "postgres" or "?" not in sql:
        return sql

    out = []
    in_single = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < n and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _DBCursor:
    def __init__(self, raw_cursor: Any, dialect: str):
        self._cursor = raw_cursor
        self._dialect = dialect

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    @property
    def lastrowid(self) -> Optional[int]:
        return getattr(self._cursor, "lastrowid", None)

    def _wrap(self, row: Any) -> Optional[DBRow]:
        if row is None:
            return None
        if isinstance(row, DBRow):
            return row
        if isinstance(row, dict):
            return DBRow.from_dict(row)
        if isinstance(row, sqlite3.Row):
            return DBRow(list(row.keys()), list(row))
        cols = [d[0] for d in self._cursor.description] if self._cursor.description else []
        return DBRow(cols, row)

    def fetchone(self) -> Optional[DBRow]:
        return self._wrap(self._cursor.fetchone())

    def fetchall(self) -> list[DBRow]:
        return [self._wrap(r) for r in self._cursor.fetchall() if r is not None]


class DBConnection:
    """Uniform connection wrapper over PostgreSQL (psycopg3) and SQLite."""

    def __init__(self, raw_conn: Any, dialect: str, pool: Any = None):
        self._conn = raw_conn
        self.dialect = dialect
        self._pool = pool
        self._closed = False

    @property
    def is_postgres(self) -> bool:
        return self.dialect == "postgres"

    def lock_clause(self) -> str:
        """Row-level lock clause for PostgreSQL; SQLite uses BEGIN IMMEDIATE."""
        return "FOR UPDATE" if self.is_postgres else ""

    def greatest_zero(self, expr: str) -> str:
        return f"GREATEST(0, {expr})" if self.is_postgres else f"MAX(0, {expr})"

    def date_expr(self, col: str) -> str:
        return f"CAST({col} AS DATE)" if self.is_postgres else f"DATE({col})"

    def execute(self, sql: str, params: Iterable[Any] = ()) -> _DBCursor:
        translated = _translate_placeholders(sql, self.dialect)
        # Convert Decimal parameters to float for sqlite3 (which does not bind Decimal natively)
        if not self.is_postgres:
            bound = tuple(float(p) if isinstance(p, Decimal) else p for p in params)
        else:
            bound = tuple(params)
        cur = self._conn.execute(translated, bound)
        return _DBCursor(cur, self.dialect)

    def begin_immediate(self) -> None:
        if not self.is_postgres:
            self._conn.execute("BEGIN IMMEDIATE")

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._pool is not None:
            try:
                if not self._conn.closed:
                    self._conn.rollback()
            except Exception:
                pass
            self._pool.putconn(self._conn)
        else:
            self._conn.close()

    def __enter__(self) -> "DBConnection":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is not None:
            try:
                self.rollback()
            except Exception:
                pass
        self.close()


def _ensure_engine(url: Optional[str] = None) -> tuple[str, str, Any]:
    global _active_url, _pg_pool

    target_url = (url or _get_configured_url()).strip()
    if is_postgres(target_url):
        if psycopg is None:
            raise RuntimeError(
                "psycopg is required for PostgreSQL URLs. Install psycopg[binary,pool]."
            )
        norm_url = _normalize_pg_url(target_url)
        with _engine_lock:
            if _active_url != norm_url:
                _close_pool_unlocked()
                _active_url = norm_url
                if ConnectionPool is not None:
                    min_size = int(os.environ.get("DB_POOL_MIN", "1"))
                    max_size = int(os.environ.get("DB_POOL_MAX", "10"))
                    _pg_pool = ConnectionPool(
                        conninfo=norm_url,
                        min_size=min_size,
                        max_size=max_size,
                        kwargs={"row_factory": dict_row, "autocommit": False},
                        open=True,
                    )
                    logger.info("Initialized PostgreSQL connection pool (min=%s, max=%s)", min_size, max_size)
                else:
                    _pg_pool = None
            return "postgres", _active_url, _pg_pool

    with _engine_lock:
        if _active_url != target_url:
            _close_pool_unlocked()
            _active_url = target_url
        return "sqlite", target_url, None


def _close_pool_unlocked() -> None:
    global _pg_pool
    if _pg_pool is not None:
        try:
            _pg_pool.close()
        except Exception:
            pass
        _pg_pool = None


def close_pool() -> None:
    with _engine_lock:
        _close_pool_unlocked()


def reset_db_engine(url: Optional[str] = None) -> None:
    """Reset cached pool/URL (useful in tests switching databases)."""
    global _active_url
    with _engine_lock:
        _close_pool_unlocked()
        _active_url = None
    if url is not None:
        os.environ["DATABASE_URL"] = url


def get_db() -> DBConnection:
    """Open or borrow a database connection from the active backend."""
    dialect, target_url, pool = _ensure_engine()
    if dialect == "postgres":
        if pool is not None:
            raw = pool.getconn()
            return DBConnection(raw, "postgres", pool=pool)
        raw = psycopg.connect(target_url, row_factory=dict_row, autocommit=False)
        return DBConnection(raw, "postgres", pool=None)

    path = _sqlite_path(target_url)
    parent = os.path.dirname(path)
    if parent and path != ":memory:":
        os.makedirs(parent, exist_ok=True)
    raw = sqlite3.connect(path, timeout=30.0, isolation_level=None)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA journal_mode=WAL")
    raw.execute("PRAGMA busy_timeout=30000")
    raw.execute("PRAGMA foreign_keys=ON")
    return DBConnection(raw, "sqlite", pool=None)


@contextmanager
def db_transaction():
    """Atomic write transaction context manager.

    - PostgreSQL: explicit transaction (autocommit=False); commit on exit, rollback on error.
    - SQLite: ``BEGIN IMMEDIATE`` to prevent SQLITE_BUSY upgrade deadlocks under concurrency.
    """
    conn = get_db()
    try:
        conn.begin_immediate()
        yield conn
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def check_db_health() -> tuple[bool, str]:
    """Verify database connectivity for readiness probes."""
    try:
        conn = get_db()
        try:
            row = conn.execute("SELECT 1 AS ok").fetchone()
            ok = bool(row and row["ok"] == 1)
            return ok, conn.dialect
        finally:
            conn.close()
    except Exception as exc:
        logger.error("Database health check failed: %s", exc)
        return False, str(exc)


def _sqlite_column_exists(conn: DBConnection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(r["name"] == column for r in rows)


def _init_postgres_schema(conn: DBConnection) -> None:
    statements = [
        """
        CREATE TABLE IF NOT EXISTS settings (
            id BIGSERIAL PRIMARY KEY,
            key TEXT UNIQUE NOT NULL,
            value TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS vehicles (
            id BIGSERIAL PRIMARY KEY,
            vehicle_id TEXT UNIQUE NOT NULL,
            driver_name TEXT NOT NULL,
            phone TEXT NOT NULL DEFAULT '',
            password TEXT NOT NULL DEFAULT '',
            pin TEXT NOT NULL DEFAULT '',
            wallet_balance NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (wallet_balance >= 0),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fuel_requests (
            id BIGSERIAL PRIMARY KEY,
            vehicle_id TEXT NOT NULL REFERENCES vehicles(vehicle_id) ON DELETE RESTRICT,
            pump_number INTEGER NOT NULL,
            fuel_type TEXT NOT NULL CHECK (fuel_type IN ('petrol', 'diesel')),
            fuel_variant TEXT NOT NULL CHECK (fuel_variant IN ('normal', 'performance')),
            input_mode TEXT NOT NULL,
            liters NUMERIC(10, 2) NOT NULL CHECK (liters > 0),
            amount NUMERIC(12, 2) NOT NULL CHECK (amount >= 0),
            status TEXT NOT NULL CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'cancelled', 'rejected', 'expired')),
            payment_source TEXT,
            operator_name TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS operators (
            id BIGSERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            full_name TEXT NOT NULL,
            assigned_pump INTEGER UNIQUE,
            is_online INTEGER NOT NULL DEFAULT 0,
            session_token TEXT,
            last_login TIMESTAMPTZ,
            last_logout TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS admins (
            id BIGSERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            full_name TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS recharges (
            id BIGSERIAL PRIMARY KEY,
            vehicle_id TEXT NOT NULL REFERENCES vehicles(vehicle_id) ON DELETE RESTRICT,
            driver_name TEXT NOT NULL,
            amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
            idempotency_key TEXT UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wallet_transactions (
            id BIGSERIAL PRIMARY KEY,
            vehicle_id TEXT NOT NULL REFERENCES vehicles(vehicle_id) ON DELETE RESTRICT,
            tx_type TEXT NOT NULL CHECK (tx_type IN ('initial_deposit', 'recharge', 'fuel_debit', 'refund', 'opening_balance')),
            direction TEXT NOT NULL CHECK (direction IN ('credit', 'debit')),
            amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
            balance_before NUMERIC(12, 2) NOT NULL CHECK (balance_before >= 0),
            balance_after NUMERIC(12, 2) NOT NULL CHECK (balance_after >= 0),
            reference_type TEXT NOT NULL DEFAULT '',
            reference_id TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fuel_prices (
            id BIGSERIAL PRIMARY KEY,
            fuel_key TEXT UNIQUE NOT NULL,
            label TEXT NOT NULL,
            price_per_litre NUMERIC(10, 2) NOT NULL CHECK (price_per_litre > 0),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id BIGSERIAL PRIMARY KEY,
            vehicle_id TEXT,
            driver_name TEXT,
            type TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fuel_inventory (
            id BIGSERIAL PRIMARY KEY,
            fuel_type TEXT UNIQUE NOT NULL CHECK (fuel_type IN ('petrol', 'diesel')),
            current_stock NUMERIC(12, 2) NOT NULL DEFAULT 0.00 CHECK (current_stock >= 0),
            max_capacity NUMERIC(12, 2) NOT NULL DEFAULT 10000.00 CHECK (max_capacity > 0),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fuel_orders (
            id BIGSERIAL PRIMARY KEY,
            fuel_type TEXT NOT NULL CHECK (fuel_type IN ('petrol', 'diesel')),
            quantity NUMERIC(12, 2) NOT NULL CHECK (quantity > 0),
            order_status TEXT NOT NULL DEFAULT 'pending' CHECK (order_status IN ('pending', 'delivered', 'cancelled')),
            ordered_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            delivered_at TIMESTAMPTZ
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS payment_orders (
            id BIGSERIAL PRIMARY KEY,
            order_id TEXT UNIQUE NOT NULL,
            provider TEXT NOT NULL CHECK (provider IN ('sandbox', 'razorpay')),
            vehicle_id TEXT NOT NULL REFERENCES vehicles(vehicle_id) ON DELETE RESTRICT,
            amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
            currency TEXT NOT NULL DEFAULT 'INR',
            status TEXT NOT NULL DEFAULT 'created' CHECK (status IN ('created', 'paid', 'failed')),
            provider_payment_id TEXT UNIQUE,
            idempotency_key TEXT UNIQUE,
            signature_verified INTEGER NOT NULL DEFAULT 0,
            failure_reason TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            paid_at TIMESTAMPTZ
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_vehicle_id ON fuel_requests(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_status ON fuel_requests(status)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_created_at ON fuel_requests(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_operator ON fuel_requests(operator_name)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_pump_status ON fuel_requests(pump_number, status)",
        "CREATE INDEX IF NOT EXISTS idx_recharges_vehicle_id ON recharges(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_wallet_tx_vehicle_id ON wallet_transactions(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_operators_session_token ON operators(session_token)",
        "CREATE INDEX IF NOT EXISTS idx_payment_orders_vehicle_id ON payment_orders(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_payment_orders_status ON payment_orders(status)",
    ]
    for stmt in statements:
        conn.execute(stmt)


def _init_sqlite_schema(conn: DBConnection) -> None:
    statements = [
        """
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE,
            value TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS vehicles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_id TEXT UNIQUE,
            driver_name TEXT,
            phone TEXT DEFAULT '',
            password TEXT DEFAULT '',
            pin TEXT DEFAULT '',
            wallet_balance REAL DEFAULT 0 CHECK (wallet_balance >= 0),
            created_at TEXT
        )
        """,
        """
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
            updated_at TEXT,
            FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
        )
        """,
        """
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
        """,
        """
        CREATE TABLE IF NOT EXISTS admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT,
            full_name TEXT,
            created_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS recharges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_id TEXT,
            driver_name TEXT,
            amount REAL,
            idempotency_key TEXT UNIQUE,
            created_at TEXT,
            FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS wallet_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_id TEXT NOT NULL,
            tx_type TEXT NOT NULL CHECK (tx_type IN ('initial_deposit', 'recharge', 'fuel_debit', 'refund', 'opening_balance')),
            direction TEXT NOT NULL CHECK (direction IN ('credit', 'debit')),
            amount REAL NOT NULL CHECK (amount > 0),
            balance_before REAL NOT NULL CHECK (balance_before >= 0),
            balance_after REAL NOT NULL CHECK (balance_after >= 0),
            reference_type TEXT NOT NULL DEFAULT '',
            reference_id TEXT NOT NULL DEFAULT '',
            idempotency_key TEXT UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fuel_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fuel_key TEXT UNIQUE,
            label TEXT,
            price_per_litre REAL,
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vehicle_id TEXT,
            driver_name TEXT,
            type TEXT,
            message TEXT,
            created_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fuel_inventory (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fuel_type TEXT UNIQUE,
            current_stock REAL DEFAULT 0 CHECK (current_stock >= 0),
            max_capacity REAL DEFAULT 10000,
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS fuel_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fuel_type TEXT,
            quantity REAL,
            order_status TEXT DEFAULT 'pending',
            ordered_at TEXT,
            delivered_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS payment_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT UNIQUE NOT NULL,
            provider TEXT NOT NULL CHECK (provider IN ('sandbox', 'razorpay')),
            vehicle_id TEXT NOT NULL,
            amount REAL NOT NULL CHECK (amount > 0),
            currency TEXT NOT NULL DEFAULT 'INR',
            status TEXT NOT NULL DEFAULT 'created' CHECK (status IN ('created', 'paid', 'failed')),
            provider_payment_id TEXT UNIQUE,
            idempotency_key TEXT UNIQUE,
            signature_verified INTEGER NOT NULL DEFAULT 0,
            failure_reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            paid_at TEXT,
            FOREIGN KEY (vehicle_id) REFERENCES vehicles(vehicle_id)
        )
        """,
    ]
    for stmt in statements:
        conn.execute(stmt)

    # Safe migrations for legacy SQLite databases
    for col, dtype in [
        ("phone", "TEXT DEFAULT ''"),
        ("password", "TEXT DEFAULT ''"),
        ("pin", "TEXT DEFAULT ''"),
    ]:
        if not _sqlite_column_exists(conn, "vehicles", col):
            conn.execute(f"ALTER TABLE vehicles ADD COLUMN {col} {dtype}")

    for col, dtype in [
        ("assigned_pump", "INTEGER"),
        ("is_online", "INTEGER DEFAULT 0"),
        ("last_login", "TEXT"),
        ("last_logout", "TEXT"),
        ("session_token", "TEXT"),
    ]:
        if not _sqlite_column_exists(conn, "operators", col):
            conn.execute(f"ALTER TABLE operators ADD COLUMN {col} {dtype}")

    if not _sqlite_column_exists(conn, "fuel_requests", "operator_name"):
        conn.execute("ALTER TABLE fuel_requests ADD COLUMN operator_name TEXT DEFAULT ''")

    if not _sqlite_column_exists(conn, "recharges", "idempotency_key"):
        conn.execute("ALTER TABLE recharges ADD COLUMN idempotency_key TEXT")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_recharges_idempotency_key ON recharges(idempotency_key)"
        )

    for idx_sql in [
        """
        CREATE TABLE IF NOT EXISTS payment_orders (
            id BIGSERIAL PRIMARY KEY,
            order_id TEXT UNIQUE NOT NULL,
            provider TEXT NOT NULL CHECK (provider IN ('sandbox', 'razorpay')),
            vehicle_id TEXT NOT NULL REFERENCES vehicles(vehicle_id) ON DELETE RESTRICT,
            amount NUMERIC(12, 2) NOT NULL CHECK (amount > 0),
            currency TEXT NOT NULL DEFAULT 'INR',
            status TEXT NOT NULL DEFAULT 'created' CHECK (status IN ('created', 'paid', 'failed')),
            provider_payment_id TEXT UNIQUE,
            idempotency_key TEXT UNIQUE,
            signature_verified INTEGER NOT NULL DEFAULT 0,
            failure_reason TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            paid_at TIMESTAMPTZ
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_vehicle_id ON fuel_requests(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_status ON fuel_requests(status)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_created_at ON fuel_requests(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_operator ON fuel_requests(operator_name)",
        "CREATE INDEX IF NOT EXISTS idx_fuel_requests_pump_status ON fuel_requests(pump_number, status)",
        "CREATE INDEX IF NOT EXISTS idx_recharges_vehicle_id ON recharges(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_wallet_tx_vehicle_id ON wallet_transactions(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_operators_session_token ON operators(session_token)",
        "CREATE INDEX IF NOT EXISTS idx_payment_orders_vehicle_id ON payment_orders(vehicle_id)",
        "CREATE INDEX IF NOT EXISTS idx_payment_orders_status ON payment_orders(status)",
    ]:
        conn.execute(idx_sql)


def init_db(admin_username: str = "admin1", admin_password: str = "") -> None:
    """Create tables/indexes and seed default settings, prices, inventory, and admin."""
    now = datetime.now().isoformat()
    with db_transaction() as conn:
        if conn.is_postgres:
            _init_postgres_schema(conn)
            upsert_ignore = "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT (key) DO NOTHING"
        else:
            _init_sqlite_schema(conn)
            upsert_ignore = "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)"

        conn.execute(upsert_ignore, ("total_pumps", "4"))
        conn.execute(upsert_ignore, ("show_inventory_to_users", "1"))

        if conn.execute("SELECT COUNT(*) AS cnt FROM fuel_prices").fetchone()["cnt"] == 0:
            for key, label, price in [
                ("petrol_normal", "Petrol Normal", Decimal("109.00")),
                ("petrol_performance", "Petrol Performance", Decimal("115.00")),
                ("diesel", "Diesel", Decimal("96.00")),
            ]:
                conn.execute(
                    "INSERT INTO fuel_prices (fuel_key, label, price_per_litre, updated_at) VALUES (?,?,?,?)",
                    (key, label, price, now),
                )

        if conn.execute("SELECT COUNT(*) AS cnt FROM fuel_inventory").fetchone()["cnt"] == 0:
            for ftype, stock, cap in [
                ("petrol", Decimal("5000.00"), Decimal("10000.00")),
                ("diesel", Decimal("5000.00"), Decimal("10000.00")),
            ]:
                conn.execute(
                    "INSERT INTO fuel_inventory (fuel_type, current_stock, max_capacity, updated_at) VALUES (?,?,?,?)",
                    (ftype, stock, cap, now),
                )

        # Ensure admin exists using hashed password from environment/config
        if admin_username and admin_password:
            existing_admin = conn.execute(
                "SELECT id FROM admins WHERE username=?", (admin_username,)
            ).fetchone()
            if not existing_admin:
                conn.execute(
                    "INSERT INTO admins (username, password, full_name, created_at) VALUES (?,?,?,?)",
                    (admin_username, generate_password_hash(admin_password), "Administrator", now),
                )
