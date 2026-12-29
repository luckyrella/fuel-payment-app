#!/bin/sh
set -e

echo "Waiting for database readiness..."
python - <<'PY'
import os, sys, time
from db import check_db_health

max_attempts = int(os.environ.get("DB_WAIT_ATTEMPTS", "30"))
for attempt in range(1, max_attempts + 1):
    ok, info = check_db_health()
    if ok:
        print(f"Database ready ({info}) on attempt {attempt}.")
        sys.exit(0)
    print(f"Database not ready ({attempt}/{max_attempts}): {info}")
    time.sleep(1)

print("ERROR: Timed out waiting for database.", file=sys.stderr)
sys.exit(1)
PY

echo "Initializing schema and defaults..."
python -c "from config import init_db; init_db()"

echo "Starting Gunicorn for ${APP_MODULE} on 0.0.0.0:${PORT}..."
exec gunicorn \
    --worker-class gthread \
    --workers "${GUNICORN_WORKERS:-1}" \
    --threads "${GUNICORN_THREADS:-8}" \
    --timeout 120 \
    --access-logfile - \
    --error-logfile - \
    --bind "0.0.0.0:${PORT}" \
    "${APP_MODULE}"
