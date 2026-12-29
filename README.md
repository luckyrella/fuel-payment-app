# FuelPay — Automated Fuel Station Wallet & Payment System

A full-stack, dual-portal fuel payment system built with **Flask**, **Flask-SocketIO**, and **PostgreSQL 16**, engineered with atomic financial transactions, an immutable wallet ledger, automated unit/integration/concurrency tests, Docker Compose, and production deployment manifests.

---

## System Architecture

![FuelPay System Architecture](docs/architecture.svg)

```mermaid
flowchart LR
    D["Drivers / Vehicles"] -->|HTTPS / WS| N["Nginx Reverse Proxy"]
    O["Operators & Admin"] -->|HTTPS / WS| N
    N --> V["Vehicle Portal (:5000)<br/>Gunicorn + Socket.IO"]
    N --> P["Provider Portal (:5001)<br/>Gunicorn + Socket.IO"]
    V <-->|"POST /api/notify<br/>(HMAC Secret)"| P
    V --> W["wallet_service.py & db.py<br/>Decimal Math • FOR UPDATE • Idempotency"]
    P --> W
    W --> DB[("PostgreSQL 16<br/>psycopg3 Pool + Ledger")]
```

---

## Key Engineering Highlights

1. **PostgreSQL-First Database Layer ([db.py](db.py))**
   - Uses **PostgreSQL 16** via `psycopg` v3 (with `ConnectionPool`) configured through `DATABASE_URL` (normalizes `postgres://` automatically).
   - Uses `NUMERIC(12, 2)` for money/fuel quantities, `TIMESTAMPTZ`, foreign keys, and `CHECK` constraints (`wallet_balance >= 0`, `current_stock >= 0`).
   - Explicit `sqlite:///...` URLs remain available strictly for zero-setup local tests; **production startup fails fast if SQLite or default secrets are configured**.
   - Includes [scripts/migrate_sqlite_to_postgres.py](scripts/migrate_sqlite_to_postgres.py) for idempotent migration from legacy `database.db`.

2. **Atomic Transactions & Wallet Consistency ([wallet_service.py](wallet_service.py))**
   - Exact `Decimal` arithmetic (`ROUND_HALF_UP`, 2 dp) eliminates floating-point rounding drift.
   - Immutable **`wallet_transactions`** ledger records every credit/debit (`initial_deposit`, `opening_balance`, `recharge`, `fuel_debit`, `refund`).
   - Row-level locking (`SELECT ... FOR UPDATE` on PostgreSQL, `BEGIN IMMEDIATE` on SQLite) in deterministic lock order (`fuel_requests → vehicles → fuel_inventory`) prevents deadlocks and double-spends.
   - Conditional SQL guards (`WHERE wallet_balance >= ?`, `WHERE id=? AND status='pending'`, `WHERE id=? AND order_status='pending'`) prevent double-dispense and double-delivery races.
   - **Pending holds** ensure concurrent requests cannot exceed `wallet_balance - SUM(pending)`.
   - **Idempotency keys** on wallet recharges prevent duplicate credits from double-clicks or retries.
   - Pump ownership enforced on dispense & reject actions.
   - Built-in wallet audit endpoint: `GET /api/admin/wallet_integrity`.

3. **End-to-End Payment Gateway Integration ([payment_service.py](payment_service.py))**
   - Razorpay-compatible checkout pipeline: `POST /api/payments/create_order` → `GET /payment/checkout/<order_id>` → `POST /api/payments/verify` → `POST /api/payments/webhook`.
   - Verifies **HMAC-SHA256** signatures (`order_id|payment_id` for checkout callbacks and raw body `X-Razorpay-Signature` for webhooks) using constant-time `hmac.compare_digest`.
   - Tracks orders in `payment_orders` with conditional state transitions (`created → paid`) so duplicate verify calls, replayed webhooks, or concurrent verify + webhook races credit the wallet **exactly once**.
   - Runs in `PAYMENT_PROVIDER=sandbox` locally using the exact same verification & webhook pipeline; switch to live/test Razorpay by setting `PAYMENT_PROVIDER=razorpay`, `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` in `.env`.

4. **Security & Production Readiness**
   - Password & PIN hashing via Werkzeug, CSRF protection (`Flask-WTF`), security headers (`Flask-Talisman`), `ProxyFix` for reverse proxies, thread-safe login rate limiting, and constant-time HMAC verification (`hmac.compare_digest`) on `/api/notify`.
   - Admin authentication uses hashed passwords in the `admins` table instead of hardcoded route credentials.
   - Liveness (`/healthz`) and DB-checked readiness (`/readyz`) endpoints on both portals.

5. **Automated Tests, Concurrency Proof & CI**
   - 25 unit, integration, payment gateway, and multi-threaded concurrency tests in [tests/](tests/) (zero lost updates, double-dispense blocked, double-delivery blocked, forged signatures rejected, idempotent recharge & webhook deduplication, full Flask lifecycle, wallet integrity reconciliation).
   - Runnable live PostgreSQL proof script: `python scripts/concurrency_demo.py` (20 concurrent recharges, 10 concurrent dispenses on the same request, 8 concurrent verify + webhook settlements — 0 lost updates, 0 double-spends, 0 double-credits).
   - GitHub Actions workflow ([.github/workflows/ci.yml](.github/workflows/ci.yml)) tests against **both SQLite and PostgreSQL 16** and validates the Docker build.

---

## Screenshots

| Provider Portal | Registration |
| :---: | :---: |
| ![Provider Portal](docs/screenshots/screenshot_provider.png) | ![Vehicle Registration](docs/screenshots/screenshot_registration.png) |

| Operator Login | Admin Login |
| :---: | :---: |
| ![Operator Login](docs/screenshots/screenshot_operator_login.png) | ![Admin Login](docs/screenshots/screenshot_admin_login.png) |

---

## Quick Start (Docker Compose)

```bash
cp .env.example .env
# Edit .env with strong unique secrets

docker compose up --build
```

- **Vehicle Portal:** http://localhost:5000
- **Provider Portal:** http://localhost:5001
- **PostgreSQL 16:** `localhost:5432`

For production deployment (Nginx TLS, Render Blueprint, Railway/VPS, SQLite migration), see [DEPLOY.md](DEPLOY.md).

---

## Running Automated Tests

```bash
# Using stdlib unittest (SQLite isolated temp DB)
python -m unittest discover -s tests -v

# Or using pytest
pip install -r requirements-dev.txt
pytest -v

# Run against a real PostgreSQL 16 database
TEST_DATABASE_URL="postgresql://fuelpay:password@localhost:5432/fuelpay_test" pytest -v
```

---

## Migrating Legacy SQLite Data

```bash
DATABASE_URL="postgresql://fuelpay:password@localhost:5432/fuelpay" \
  python scripts/migrate_sqlite_to_postgres.py --sqlite database.db
```

---

## Project Structure

```text
├── config.py                     # Centralized env config & production fail-fast checks
├── db.py                         # PostgreSQL pool + SQLite dev/test adapter & schema
├── wallet_service.py             # Atomic transactions, Decimal math, ledger & reconciliation
├── payment_service.py            # Razorpay-compatible HMAC-SHA256 orders, verify & webhooks
├── services/
│   ├── auth_service.py           # Vehicle, operator & admin auth/validation logic
│   └── admin_service.py          # Admin analytics, settings, operators, orders & CSV exports
├── utils.py                      # Sanitization, notifications, rate limiting, HMAC check
├── vehicle_app.py                # Thin Flask + Socket.IO controller (:5000)
├── provider_app.py               # Thin Flask + Socket.IO controller (:5001)
├── scripts/
│   └── migrate_sqlite_to_postgres.py
├── tests/
│   ├── test_unit.py
│   └── test_integration.py       # Includes multi-threaded concurrency tests
├── docker/entrypoint.sh          # DB readiness wait, schema init, Gunicorn launch
├── nginx/nginx.conf              # Reverse proxy + WebSocket upgrade config
├── Dockerfile                    # Multi-stage slim Python 3.12 non-root image
├── docker-compose.yml            # Local full stack (Postgres 16 + both portals)
├── docker-compose.prod.yml       # Production overrides (+ Nginx, resource limits, logs)
├── render.yaml                   # Render cloud Blueprint (managed Postgres + 2 web services)
├── Procfile                      # Gunicorn process definitions
├── DEPLOY.md                     # Deployment & migration guide
└── docs/
    ├── architecture.svg          # Vector system architecture diagram
    └── screenshots/              # Portal UI screenshots
```
