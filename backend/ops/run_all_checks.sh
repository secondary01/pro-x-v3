#!/usr/bin/env sh
# CLEAN COPY: this script lives in backend/ops/. Backend is ../, project root is ../../.
set -eu

if [ -n "${PYTHON:-}" ]; then
  PY="$PYTHON"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
elif command -v python >/dev/null 2>&1; then
  PY="python"
else
  echo "Python 3 is required (python3 or python)." >&2
  exit 127
fi

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
BACKEND_DIR=$(dirname "$SCRIPT_DIR")
ROOT_DIR=$(dirname "$BACKEND_DIR")
cd "$SCRIPT_DIR"

echo "[1/4] Python syntax compilation"
"$PY" -m py_compile "$BACKEND_DIR/app.py" "$BACKEND_DIR/telegram_control.py" "$BACKEND_DIR/telegram_control_bot.py" "$BACKEND_DIR/telecom_intelligence.py" "$SCRIPT_DIR"/test_*.py

echo "[2/4] PRO X unit tests"
PYTHONPATH="$BACKEND_DIR${PYTHONPATH:+:$PYTHONPATH}" "$PY" -m unittest discover -s "$SCRIPT_DIR" -p 'test_*.py' -v

echo "[3/4] Pure-HTML templates — zero JavaScript check"
# Pure-HTML rewrite: no JS anywhere. The old V2 dashboard file was deleted,
# so this step now verifies every served template has no script tags,
# inline event handlers, fetch/XHR calls or javascript: URLs.
if grep -rn "<script\|onclick\|onsubmit\|onload\|onerror\|javascript:\|XMLHttpRequest\|fetch(" "$BACKEND_DIR/templates/" >/dev/null 2>&1; then
  echo "FAIL: JavaScript pattern found in backend/templates/" >&2
  grep -rn "<script\|onclick\|onsubmit\|onload\|onerror\|javascript:\|XMLHttpRequest\|fetch(" "$BACKEND_DIR/templates/" >&2
  exit 1
fi
echo "Templates clean: $(find "$BACKEND_DIR/templates" -name '*.html' | wc -l) templates, 0 forbidden patterns"

echo "[4/4] Deployment configuration report"
"$PY" "$SCRIPT_DIR/requirements-check.py"

echo "All local checks passed."
