#!/usr/bin/env sh
set -eu
: "${PORT:=8000}"
: "${HOST:=0.0.0.0}"
# CLEAN COPY: app.py lives in backend/
cd "$(dirname "$0")/backend"
exec uvicorn app:app --host "$HOST" --port "$PORT" --workers 1 --proxy-headers
