# Production Deployment Guide

FuelPay ships with two Flask + Socket.IO web services (**Vehicle Portal** on `:5000` and **Provider Portal** on `:5001`) backed by **PostgreSQL 16**.

> **Note:** In `FLASK_ENV=production`, both apps fail fast at startup if `DATABASE_URL` points to SQLite or if `VEHICLE_SECRET_KEY`, `PROVIDER_SECRET_KEY`, or `NOTIFY_SECRET` are left at development defaults.

---

## Option 1: Docker Compose on a VPS (recommended self-hosted)

1. Copy `.env.example` to `.env` and fill in strong random values:
   ```bash
   cp .env.example .env
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
2. Place your TLS certificates in `nginx/certs/` and configure hostnames in `nginx/nginx.conf`.
3. Start the full production stack (PostgreSQL + Vehicle + Provider + Nginx):
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
   ```
4. Verify health & wallet ledger integrity:
   ```bash
   curl -fsS http://localhost/healthz
   curl -fsS http://localhost/readyz
   ```

---

## Option 2: Render Blueprint (managed cloud PaaS)

1. Push the repository to GitHub/GitLab.
2. In Render, choose **New → Blueprint** and select this repository (`render.yaml`).
3. Supply the prompted secrets:
   - `NOTIFY_SECRET` (must match on both `fuelpay-vehicle` and `fuelpay-provider`)
   - `ADMIN_PASSWORD`
   - `VEHICLE_APP_URL` and `PROVIDER_APP_URL` (the public URLs Render assigns)
4. Render provisions PostgreSQL 16, builds both Docker images, waits for `/healthz`, and enforces HTTPS cookies automatically.

---

## Option 3: Railway / Fly.io / Heroku

- Use the included `Dockerfile` or `Procfile`.
- Attach a managed PostgreSQL 16 database (`postgres://` URLs are normalized to `postgresql://` automatically).
- Deploy two services from the same repo (`APP_MODULE=vehicle_app:app` and `APP_MODULE=provider_app:app`).
- Set the environment variables listed in `.env.example`.

---

## Migrating Existing Data from SQLite

If you have legacy data in `database.db`, run:

```bash
DATABASE_URL="postgresql://fuelpay:PASSWORD@HOST:5432/fuelpay" \
  python scripts/migrate_sqlite_to_postgres.py --sqlite database.db
```

The script copies all tables idempotently, backfills `opening_balance` entries in `wallet_transactions`, resets PostgreSQL sequences, and prints a reconciliation report verifying `stored_balance == ledger credits - debits`.

---

## Production Checklist

- [ ] Strong unique values for `VEHICLE_SECRET_KEY`, `PROVIDER_SECRET_KEY`, `NOTIFY_SECRET`, and `ADMIN_PASSWORD`
- [ ] `DATABASE_URL` points to PostgreSQL 16 with automated backups enabled
- [ ] `FORCE_HTTPS=true`, `SESSION_COOKIE_SECURE=true`, `TRUST_PROXY=true`
- [ ] `CORS_ALLOWED_ORIGINS` restricted to exact frontend domains
- [ ] Monitor `/healthz`, `/readyz`, and `/api/admin/wallet_integrity`
- [ ] Keep Gunicorn `--workers 1 --threads 8` per service unless you add a Redis message queue for Socket.IO cross-worker broadcasts
