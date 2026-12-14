#!/bin/sh
# Start command for the Render web service (D91). Render's free plan has no background
# workers or shell, so this one container:
#   1. derives the two secrets Render cannot generate in their required format,
#   2. applies the migrations (PostGIS is created by the baseline migration),
#   3. starts the API on Render's $PORT (proxy headers trusted: Render and Vercel sit in front),
#   4. seeds the demo data once, in the background, when SEED_DEMO_DATA=true,
#   5. then runs the outbox worker, restarting it if it stops.
# No secret is ever printed: values are only exported, never echoed.
set -eu

PORT="${PORT:-10000}"

# FIELD_ENCRYPTION_KEY must be a Fernet key and QR_SECRETS a JSON object. Render generates
# plain random strings, so the blueprint generates FIELD_ENCRYPTION_SEED and QR_SECRET_K1 and
# the real settings are built from them here (the same every start, so data stays readable).
if [ -z "${FIELD_ENCRYPTION_KEY:-}" ] && [ -n "${FIELD_ENCRYPTION_SEED:-}" ]; then
  FIELD_ENCRYPTION_KEY="$(python -c 'import base64, hashlib, os; print(base64.urlsafe_b64encode(hashlib.sha256(os.environ["FIELD_ENCRYPTION_SEED"].encode()).digest()).decode())')"
  export FIELD_ENCRYPTION_KEY
fi
if [ -z "${QR_SECRETS:-}" ] && [ -n "${QR_SECRET_K1:-}" ]; then
  QR_SECRETS="$(python -c 'import json, os; print(json.dumps({"k1": os.environ["QR_SECRET_K1"]}))')"
  export QR_SECRETS
fi
# The mock gateway posts its signed webhooks to the API inside this container.
export INTERNAL_API_URL="http://127.0.0.1:${PORT}"

alembic upgrade head

worker_forever() {
  while true; do
    python -m app.worker || true
    echo "render_start: worker stopped; restarting in 10 seconds"
    sleep 10
  done
}

background() {
  if [ "${SEED_DEMO_DATA:-false}" = "true" ]; then
    # Seeded already (the demo listings are there): skip, so waking from sleep stays quick.
    if python -m scripts.deploy_seeded; then
      echo "render_start: demo data already seeded"
    else
      echo "render_start: seeding demo data (several minutes)"
      if python -m scripts.seed --hide-scanner-key; then
        if [ -n "${DEMO_PASSWORD:-}" ]; then
          python -m scripts.demo --password-from-env || echo "render_start: demo step failed"
        else
          echo "render_start: DEMO_PASSWORD is not set; demo accounts have no password"
        fi
      else
        echo "render_start: seeding failed; it runs again on the next start"
      fi
    fi
  fi
  worker_forever
}

background &

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" \
  --proxy-headers --forwarded-allow-ips='*'
