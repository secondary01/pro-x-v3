#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
[ -f .env ] || cp .env.example .env
echo 'Set DASHBOARD_TOKEN in .env (project root) before using protected dashboard features.'
echo 'Restart the backend after changing Telegram environment settings.'
exec uvicorn app:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}" --workers 1
