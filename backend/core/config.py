"""Environment config, logging, and frontend-path resolution for PRO X.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from collections import defaultdict, deque
from core.db import DB_PATH
from dotenv import load_dotenv
from pathlib import Path
import logging
import os
import re
import time


load_dotenv()

API_KEYS = [x.strip() for x in os.getenv("SPEEDZ_API_KEYS", "").split(",") if x.strip()]

API_TIMEOUT = float(os.getenv("API_TIMEOUT", "15"))

MIN_SECONDS_BETWEEN_CHECKS = float(os.getenv("MIN_SECONDS_BETWEEN_CHECKS", "5"))

ALLOWED_ORIGINS = [x.strip() for x in os.getenv("ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000").split(",") if x.strip()]

APP_STARTED_AT = time.monotonic()

log = logging.getLogger("prox")

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

_HERE = Path(__file__).resolve().parent.parent  # split: config lives in backend/core/

_FRONTEND_CANDIDATES = [_HERE, _HERE / "frontend", _HERE.parent / "frontend"]

FRONTEND_DIR = str(next((p for p in _FRONTEND_CANDIDATES if (p / "dashboard.html").is_file()), _HERE))

_SAFE_FLAT_ASSETS = {
    "dashboard.html", "dashboard_v2.html", "dashboard_v3.html", "dashboard.modular.html", "api-check.html", "api-docs.html",
    "01-tailwind-core.css", "02-checker-panel.css", "03-modals-and-filters.css",
    "01-react-dashboard-app.js", "02-checker-engine.js", "03-sms-numbers-ping-modal.js",
    "04-firebase-backend-sync.js", "05-hlr-telecom-offline.js",
}

_RATE_LIMIT_PER_MIN = max(60, int(os.getenv("RATE_LIMIT_PER_MIN", "360")))

# --- Bulk / fleet hardening tunables (env-overridable; safe defaults) ------
# Fleet snapshot cache: how long a merged-view snapshot is reused, and how
# long one slow/dead Firebase account may hold up a snapshot fetch.
FLEET_CACHE_TTL_SECONDS = float(os.getenv("FLEET_CACHE_TTL_SECONDS", "15"))
FLEET_ACCOUNT_TIMEOUT_SECONDS = float(os.getenv("FLEET_ACCOUNT_TIMEOUT_SECONDS", "4.5"))
# Bulk checker: max numbers per bulk request, concurrency, per-item timeout.
BULK_CHECK_CONCURRENCY = max(1, int(os.getenv("BULK_CHECK_CONCURRENCY", "8")))
BULK_CHECK_TIMEOUT_SECONDS = float(os.getenv("BULK_CHECK_TIMEOUT_SECONDS", "30"))
BULK_CHECK_MAX_NUMBERS = max(1, int(os.getenv("BULK_CHECK_MAX_NUMBERS", "500")))
# Firebase worker poll: bounded parallelism across accounts and devices.
FIREBASE_POLL_ACCOUNT_CONCURRENCY = max(1, int(os.getenv("FIREBASE_POLL_ACCOUNT_CONCURRENCY", "8")))
FIREBASE_POLL_DEVICE_CONCURRENCY = max(1, int(os.getenv("FIREBASE_POLL_DEVICE_CONCURRENCY", "16")))
FIREBASE_POLL_ACCOUNT_TIMEOUT_SECONDS = float(os.getenv("FIREBASE_POLL_ACCOUNT_TIMEOUT_SECONDS", "60"))

CHECKER_JSON_PATH = Path(DB_PATH).resolve().parent / "checker_results.json"

EXTRA_KEYS_JSON_PATH = Path(DB_PATH).resolve().parent / "checker_api_keys.json"

OTP_PATTERNS = [
    (re.compile(r"\b(?:otp|one[\s-]?time\s+pass(?:word|code))\D{0,20}(\d{4,8})\b", re.I), 1.0),
    (re.compile(r"\b(\d{4,8})\D{0,25}(?:is\s+your|is\s+the)\s+(?:otp|code)\b", re.I), 0.95),
    (re.compile(r"verif(?:y|ication)\s+code\D{0,15}(\d{4,8})", re.I), 0.95),
    (re.compile(r"\buse\s+(\d{4,8})\s+to\s+(?:log\s*in|login|verify|sign\s*in)\b", re.I), 0.90),
]

_tg_seen = deque(maxlen=5000)

_tg_seen_set = set()
