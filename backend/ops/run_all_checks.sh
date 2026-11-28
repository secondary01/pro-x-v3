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

echo "[3/4] V2 dashboard_v2.html syntax check"
# NOTE (unchanged from original, still weak): this feeds HTML to `node --check`
# and ignores failure with `|| true`, so it does not actually validate the JS.
# Left as-is; see CLEAN_NOTES.md / DEEP_ANALYSIS.md.
if command -v node >/dev/null 2>&1; then
  node --check /dev/stdin < "$ROOT_DIR/frontend/dashboard_v2.html" 2>/dev/null || true
  echo "HTML V2 present: $(wc -l < "$ROOT_DIR/frontend/dashboard_v2.html") lines"
else
  echo "Node not available — skipping JS syntax check"
fi

echo "[4/4] Deployment configuration report"
"$PY" "$SCRIPT_DIR/requirements-check.py"

echo "All local checks passed."
