"""Shared helpers: Fernet, checker JSON cache, OTP extractors,
Speedz key listing, Firebase auth helpers.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from collections import defaultdict, deque
from core.config import API_KEYS
from core.config import BULK_CHECK_CONCURRENCY
from core.config import BULK_CHECK_MAX_NUMBERS
from core.config import BULK_CHECK_TIMEOUT_SECONDS
from core.config import CHECKER_JSON_PATH
from core.config import EXTRA_KEYS_JSON_PATH
from core.config import FLEET_ACCOUNT_TIMEOUT_SECONDS
from core.config import FLEET_CACHE_TTL_SECONDS
from core.config import FLEET_NUMBERS_CACHE_TTL_SECONDS
from core.config import FLEET_NUMBERS_TIMEOUT_SECONDS
from core.config import OTP_PATTERNS
from core.config import log
from core.db import ACCOUNTS_BACKUP_JSON_PATH
from core.db import DB_PATH
from core.db import VERIFIED_JSON_PATH
from core.db import db_conn
from core.nex import _NEX_AVAILABLE
from core.nex import _nex_execute_check
from core.nex import _nex_list_platforms
from core.nex import _nex_resolve_platform
from cryptography.fernet import Fernet
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, HTTPException, Request, Header
from pathlib import Path
from typing import List, Optional, Dict, Any
from urllib.parse import quote
import asyncio
import httpx
import json
import os
import re
import time


def audit_event(action: str, detail: str = "", actor: str = "dashboard"):
    from datetime import datetime, timezone
    try:
        with db_conn() as conn:
            conn.execute("INSERT INTO audit_log(at,actor,action,detail) VALUES(?,?,?,?)",
                         (datetime.now(timezone.utc).isoformat(), actor[:80], action[:100], detail[:1000]))
    except Exception as exc:
        log.warning("audit_write_failed action=%s error=%s", action, type(exc).__name__)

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
        with state._CHECKER_FILE_LOCK:
            CHECKER_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
            CHECKER_JSON_PATH.write_text(json.dumps(data, indent=2, sort_keys=True), encoding='utf-8')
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

def extract_otp(message: str):
    for pattern, confidence in OTP_PATTERNS:
        match = pattern.search(message or "")
        if match:
            return match.group(1), confidence
    return None, 0.0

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

async def _check_number_nex(payload, timeout: float = 30.0):
    """Single check via the vendored NexChecker engines.

    Same request/response shape as the old Speed Check handler
    ({service, number, verdict ACTIVE/EMPTY/UNKNOWN, operator,
    is_registered, in_database, cached}) so the checker UI, bulk check,
    matrix and find-fresh keep working unchanged. Every service the old
    UI listed now resolves to a NexChecker platform (see registry
    SERVICE_ALIASES) — a 400 only happens for a genuinely unknown name.
    Platforms that need setup answer UNKNOWN with a setup_hint instead of
    a fake verdict. `timeout` bounds one engine run so a hung browser
    platform can never stall a bulk scan (the engine answers TIMEOUT).
    """
    if not _NEX_AVAILABLE:
        raise HTTPException(503, "NexChecker engines failed to import on this server")
    platform = _nex_resolve_platform(payload.service)
    if platform is None:
        supported = ", ".join(p["label"] for p in _nex_list_platforms()["platforms"])
        raise HTTPException(400, f"Unknown checker platform '{payload.service}'. Supported: {supported}")
    result = await _nex_execute_check(platform, payload.number, timeout=timeout)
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

def _fernet():
    key = os.getenv("PROX_CREDENTIAL_ENCRYPTION_KEY", "").strip()
    key_path = Path(DB_PATH).resolve().parent / ".prox_credential.key"
    if key:
        try:
            return Fernet(key.encode())
        except Exception:
            # A set-but-invalid env key must NEVER brick account registration:
            # Render's "Generate" button produces a random string, not a
            # Fernet key (44-char urlsafe base64 from Fernet.generate_key()).
            # Fall back to the local key file and say so loudly in the log
            # (and in /api/health) instead of raising on every encrypt.
            log.warning("PROX_CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key (expected a 44-char urlsafe-base64 key from Fernet.generate_key()); falling back to local key file")
    if not key_path.exists():
        key_path.write_bytes(Fernet.generate_key())
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
    return Fernet(key_path.read_bytes().strip())


def encryption_status():
    """Report whether account encryption works, without raising.

    Returns {"ok", "source", "warning"} where source is "env" (a valid
    PROX_CREDENTIAL_ENCRYPTION_KEY), "file" (local key file) or "error".
    The warning names the misconfigured env var so the cause stays visible
    in /api/health even though sync keeps working via the fallback.
    """
    key = os.getenv("PROX_CREDENTIAL_ENCRYPTION_KEY", "").strip()
    warning = None
    source = "file"
    if key:
        try:
            Fernet(key.encode())
            source = "env"
        except Exception:
            warning = "PROX_CREDENTIAL_ENCRYPTION_KEY is not a valid Fernet key (expected a 44-char urlsafe-base64 key, e.g. from Fernet.generate_key()); using local key file instead"
    try:
        _fernet()
        return {"ok": True, "source": source, "warning": warning}
    except Exception as exc:
        return {"ok": False, "source": "error", "warning": f"Account encryption unavailable: {type(exc).__name__}: {exc}"}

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

def _get_http_client() -> httpx.AsyncClient:
    if state._SHARED_HTTP_CLIENT is None or state._SHARED_HTTP_CLIENT.is_closed:
        # trust_env=False: httpx reads HTTP(S)_PROXY / NO_PROXY from the
        # environment when building a client, and a NO_PROXY entry such as
        # "[::1]" makes construction raise httpx.InvalidURL — which 500d
        # every fleet/Telegram endpoint and killed the worker poll. PRO X
        # needs no egress proxy (Render has direct internet), so never let
        # ambient proxy env vars break client construction or route calls.
        state._SHARED_HTTP_CLIENT = httpx.AsyncClient(timeout=httpx.Timeout(4.0, connect=2.0), limits=httpx.Limits(max_connections=160, max_keepalive_connections=64, keepalive_expiry=30.0), trust_env=False)
    return state._SHARED_HTTP_CLIENT

def _cb_is_open(host: str) -> bool:
    st = state._HOST_CIRCUIT_BREAKER.get(host)
    if not st:
        return False
    until = st.get('until', 0.0)
    if until and time.monotonic() < until:
        return True
    if until:
        # Cooldown expired: drop the entry so the host gets a fresh chance.
        state._HOST_CIRCUIT_BREAKER.pop(host, None)
    # NOTE: when no cooldown is set yet (until == 0, still counting
    # failures) the entry MUST be kept — the old code popped it here,
    # which reset the fail count on every check and meant the breaker
    # could never trip.
    return False

def _cb_record_fail(host: str):
    st = state._HOST_CIRCUIT_BREAKER.get(host) or {'fails': 0, 'until': 0.0}
    st['fails'] += 1
    if st['fails'] >= 3:
        st['until'] = time.monotonic() + 60.0
    state._HOST_CIRCUIT_BREAKER[host] = st

def _cb_record_ok(host: str):
    state._HOST_CIRCUIT_BREAKER.pop(host, None)

def _publish_delta(changed_devices: list=None, new_messages: list=None):
    changed_devices = changed_devices or []
    new_messages = new_messages or []
    if not changed_devices and (not new_messages):
        return state._DELTA_STATE['seq']
    state._DELTA_STATE['seq'] += 1
    seq = state._DELTA_STATE['seq']
    for d in changed_devices:
        dk = d.get('device_key') or f'{d.get('host', '')}::{d.get('id', '')}'
        if dk:
            state._DELTA_STATE['devices'][dk] = (seq, d)
    for m in new_messages:
        mk = m.get('uid') or f'{m.get('host', '')}:{m.get('device_id', '')}:{m.get('firebase_key', '')}:{m.get('timestamp', '')}:{m.get('sender', '')}'
        if mk:
            state._DELTA_STATE['messages'][mk] = (seq, m)
    if len(state._DELTA_STATE['messages']) > 500:
        sorted_keys = sorted(state._DELTA_STATE['messages'].keys(), key=lambda k: state._DELTA_STATE['messages'][k][0])
        for old_k in sorted_keys[:-500]:
            state._DELTA_STATE['messages'].pop(old_k, None)
    payload = {'seq': seq, 'devices': changed_devices, 'messages': new_messages[:50]}
    dead = []
    for q in list(state._DELTA_STATE['subscribers']):
        try:
            q.put_nowait(payload)
        except Exception:
            dead.append(q)
    for q in dead:
        state._DELTA_STATE['subscribers'].discard(q)
    return seq

def _ingest_snapshot_to_delta(snapshot: dict):
    if not isinstance(snapshot, dict):
        return
    state._DELTA_STATE['last_poll_ts'] = time.monotonic()
    changed_devs = []
    for d in snapshot.get('devices', []):
        dk = f'{d.get('host', '')}::{d.get('id', '')}'
        prev = state._DELTA_STATE['devices'].get(dk)
        if not prev or prev[1].get('online') != d.get('online') or prev[1].get('last_seen') != d.get('last_seen') or (prev[1].get('sms_count') != d.get('sms_count')):
            d_copy = dict(d)
            d_copy['device_key'] = dk
            changed_devs.append(d_copy)
    new_msgs = []
    for m in snapshot.get('messages', [])[:100]:
        mk = f'{m.get('host', '')}:{m.get('device_id', '')}:{m.get('firebase_key', '')}:{m.get('timestamp', '')}:{m.get('sender', '')}'
        if mk not in state._DELTA_STATE['messages']:
            m_copy = dict(m)
            m_copy['uid'] = mk
            new_msgs.append(m_copy)
    if changed_devs or new_msgs:
        _publish_delta(changed_devs, new_msgs)

async def _warm_delta_bg():
    if state._DELTA_STATE['warming']:
        return
    state._DELTA_STATE['warming'] = True
    try:
        snap = await _fetch_fleet_snapshot(per_device_limit=50, force_refresh=True)
        _ingest_snapshot_to_delta(snap)
    except Exception:
        pass
    finally:
        state._DELTA_STATE['warming'] = False

_FLEET_CACHE_LOCK = asyncio.Lock()

async def _fetch_fleet_snapshot(account_filter: str='all', per_device_limit: int=100, force_refresh: bool=False, adhoc_firebase_url: str='', adhoc_firebase_key: str='123', numbers_only: bool=False, lite: bool=False) -> dict:
    """Fleet snapshot with a single-flight cache.

    The dashboard fires many snapshot endpoints at once (all-numbers,
    all-sms, devices, latest-otp, ...). Before this change each of them
    triggered its own full multi-account Firebase fetch — the 3.5s cache
    did not help because the lock only guarded the cache *check*, not the
    fetch itself. Now one in-flight fetch is shared by all concurrent
    callers (single-flight) and the result is cached for
    FLEET_CACHE_TTL_SECONDS (15s). Filtered / adhoc fetches bypass the
    cache entirely, exactly as before.

    Modes (full mode and numbers_only mode each have their own cache slot
    — a numbers_only snapshot has messages=[] and must never be served to
    all-sms / latest-otp):
    - numbers_only=True: skip the messages fetch entirely; devices +
      numbers are still built from device records and verified slots,
      messages comes back as [].
    - lite=True: counts only (see _fetch_fleet_snapshot_lite); no full
      device/message bodies are fetched at all.
    """
    cacheable = (not adhoc_firebase_url) and (account_filter in ('all', '', '*')) and (per_device_limit <= 100) and (not lite)
    if not cacheable:
        return await _fetch_fleet_snapshot_uncached(account_filter, per_device_limit, force_refresh, adhoc_firebase_url, adhoc_firebase_key, numbers_only=numbers_only, lite=lite)
    # Numbers-only and full snapshots are cached separately (see state.py):
    # refresh=false must serve the cheap numbers cache for the numbers path
    # instead of triggering a full fleet fetch.
    cache = state._FLEET_NUMBERS_CACHE if numbers_only else state._FLEET_CACHE
    _ttl = FLEET_NUMBERS_CACHE_TTL_SECONDS if numbers_only else FLEET_CACHE_TTL_SECONDS
    async with _FLEET_CACHE_LOCK:
        if (not force_refresh) and cache['data'] is not None and (time.monotonic() - cache['ts'] < _ttl):
            return cache['data']
        snap = await _fetch_fleet_snapshot_uncached(account_filter, per_device_limit, force_refresh, adhoc_firebase_url, adhoc_firebase_key, numbers_only=numbers_only, lite=lite)
        cache['ts'] = time.monotonic()
        cache['data'] = snap
        if not numbers_only:
            _ingest_snapshot_to_delta(snap)
        return snap


_SEED_RESTORE_STATE = {'running': False, 'last_attempt': None, 'done': False}
_SEED_HOST_RE = re.compile(r"""["']([a-z0-9][a-z0-9\-\.]*\.(?:firebaseio\.com|firebasedatabase\.app))["']""")


async def _fetch_seed_hosts() -> list:
    """Fetch the durable seed list (the owner's own repo) and return the
    ordered, de-duplicated Firebase hostnames. Raises on fetch/parse
    failure so the caller can retry later."""
    from core.config import FLEET_SEED_URLS
    client = _get_http_client()
    last_exc = None
    for _attempt, _sleep in enumerate((2.0, 5.0, 10.0)):
        try:
            r = await client.get(FLEET_SEED_URLS, timeout=30.0)
            if r.status_code == 200 and isinstance(r.text, str):
                hosts = []
                seen = set()
                for h in _SEED_HOST_RE.findall(r.text):
                    h = h.strip().lower()
                    if h and h not in seen:
                        seen.add(h)
                        hosts.append(h)
                if hosts:
                    return hosts
                raise ValueError('seed list parsed to 0 hosts')
            raise ValueError(f'seed list HTTP {r.status_code}')
        except Exception as exc:
            last_exc = exc
            if _attempt < 2:
                await asyncio.sleep(_sleep)
    raise last_exc or RuntimeError('seed list fetch failed')


async def _probe_seed_host(client, host: str, auth: str) -> str:
    """Cheap liveness probe for one seed host: 'live', 'dead' (Firebase 423
    = database deactivated) or 'unknown' (anything else — transient errors
    and auth problems must never prune an account)."""
    url = f'https://{host}/.json'
    for params in ({'auth': auth, 'shallow': 'true'} if auth else {'shallow': 'true'}, {'shallow': 'true'}):
        try:
            r = await client.get(url, params=params, timeout=10.0)
        except Exception:
            return 'unknown'
        if r.status_code == 200:
            return 'live'
        if r.status_code == 423:
            return 'dead'
        if r.status_code in (401, 403) and auth and params.get('auth'):
            continue  # wrong key: retry without auth (public DB)
        return 'unknown'
    return 'unknown'


async def _seed_restore_run():
    """Background restore: refill an empty accounts table from the seed
    list, probing each host first so deactivated (423) databases never
    enter the pool. Chunked, so the first accounts are usable within
    seconds; the whole restore takes about a minute for 965 hosts."""
    from core.config import FLEET_SEED_AUTH_KEY, FLEET_SEED_RESTORE_CHUNK
    try:
        hosts = await _fetch_seed_hosts()
    except Exception as exc:
        log.warning("fleet.seed_restore_failed stage=fetch error=%s", str(exc)[:160])
        _SEED_RESTORE_STATE['running'] = False
        return
    client = _get_http_client()
    auth = (FLEET_SEED_AUTH_KEY or '123').strip() or '123'
    sem = asyncio.Semaphore(48)
    registered = 0
    skipped_dead = 0
    total = len(hosts)
    try:
        for start in range(0, total, FLEET_SEED_RESTORE_CHUNK):
            chunk = hosts[start:start + FLEET_SEED_RESTORE_CHUNK]

            async def _probe_one(h):
                async with sem:
                    return h, await _probe_seed_host(client, h, auth)

            results = await asyncio.gather(*[_probe_one(h) for h in chunk], return_exceptions=True)
            try:
                with db_conn() as conn:
                    for res in results:
                        if isinstance(res, Exception) or not isinstance(res, tuple):
                            continue
                        h, verdict = res
                        if verdict == 'dead':
                            skipped_dead += 1
                            continue
                        enc = _fernet().encrypt(auth.encode())
                        cur = conn.execute(
                            "INSERT OR IGNORE INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?)",
                            (h, f"https://{h}", bytes(enc), "seed_restored"),
                        )
                        registered += cur.rowcount
            except Exception:
                pass
            log.info("fleet.seed_restore_progress registered=%d skipped_dead=%d total=%d", registered, skipped_dead, total)
        log.info("fleet.seed_restore_done registered=%d skipped_dead=%d total=%d", registered, skipped_dead, total)
        _SEED_RESTORE_STATE['done'] = True
    finally:
        _SEED_RESTORE_STATE['running'] = False


async def _ensure_seed_accounts():
    """Called from the worker loop each cycle (one cheap COUNT query). If
    the accounts table is empty, spawn the background seed restore — at
    most once an hour per process if the fetch keeps failing. This is what
    makes registration survive Render redeploys: the table is refilled
    automatically, with no manual re-registration step, ever."""
    from core.config import FLEET_SEED_RESTORE_ENABLED
    if not FLEET_SEED_RESTORE_ENABLED or _SEED_RESTORE_STATE['running'] or _SEED_RESTORE_STATE['done']:
        return
    try:
        with db_conn() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
    except Exception:
        return
    if cnt > 0:
        # Pool present — nothing to do this cycle. (Deliberately NOT marked
        # done: if pruning later empties the table, the next cycle retries.)
        return
    _last = _SEED_RESTORE_STATE['last_attempt']
    if _last is not None and time.monotonic() - _last < 3600:
        return
    _SEED_RESTORE_STATE['last_attempt'] = time.monotonic()
    _SEED_RESTORE_STATE['running'] = True
    asyncio.create_task(_seed_restore_run())


async def _fetch_fleet_snapshot_lite(accounts_to_query: list, verified_rows: list) -> list:
    """Counts-only fleet probe (lite mode).

    Cheap per-account shallow probes only: the clients node shallow
    (device keys) + the messages node shallow (message keys per device).
    No full device/message bodies are ever fetched. `numbers` is the
    count of distinct verified numbers recorded locally for the
    account's host — a shallow probe cannot see SIM numbers, so the
    full snapshot stays the source of truth for the number list itself.
    Same semaphore (48), per-account timeout and circuit breaker as the
    full mode.
    """
    try:
        from .telegram_control import DEVICE_NODES
    except ImportError:
        from telegram_control import DEVICE_NODES
    verified_by_host = defaultdict(set)
    for r_k, _r_id, _r_sim, r_ph in verified_rows or []:
        ph = _dev_clean_10_digit_phone(r_ph)
        if ph and ':' in str(r_k):
            verified_by_host[str(r_k).split(':', 1)[0].lower()].add(ph)
    client = _get_http_client()
    sem = asyncio.Semaphore(48)

    async def _shallow(db_url: str, auth: str, node_path: str):
        try:
            url = f'{db_url}/{node_path}.json'
            r = await client.get(url, params={'auth': auth, 'shallow': 'true'} if auth else {'shallow': 'true'})
            if r.status_code in (401, 403) and auth:
                r = await client.get(url, params={'shallow': 'true'})
            if r.status_code == 200 and isinstance(r.json(), dict):
                return r.json()
        except Exception:
            pass
        return None

    async def _probe_lite_account(acc: dict):
        slot, host, db_url, auth = acc['slot'], acc['host'], acc['url'], acc['auth']
        t0 = time.monotonic()
        if _cb_is_open(host):
            return {'slot': slot, 'host': host, 'url': db_url, 'status': 'error', 'error': 'circuit-breaker open (recent failures)', 'latency_ms': 0, 'devices': 0, 'messages': 0, 'numbers': 0}
        async with sem:
            try:
                async def _probe():
                    dev_keys = None
                    for node in DEVICE_NODES[:5]:
                        dev_keys = await _shallow(db_url, auth, node)
                        if dev_keys:
                            break
                    dev_count = len(dev_keys or {})
                    msg_count = 0
                    msg_keys = await _shallow(db_url, auth, 'messages')
                    if msg_keys:
                        dids = list(msg_keys.keys())[:200]
                        counts = await asyncio.gather(*[_shallow(db_url, auth, f'messages/{quote(str(d), safe="")}') for d in dids], return_exceptions=True)
                        msg_count = sum(len(c) for c in counts if isinstance(c, dict))
                    return dev_count, msg_count
                dev_count, msg_count = await asyncio.wait_for(_probe(), timeout=FLEET_ACCOUNT_TIMEOUT_SECONDS)
                _cb_record_ok(host)
                return {'slot': slot, 'host': host, 'url': db_url, 'status': 'ok', 'error': '', 'latency_ms': int((time.monotonic() - t0) * 1000), 'devices': dev_count, 'messages': msg_count, 'numbers': len(verified_by_host.get(host.lower(), set()))}
            except asyncio.TimeoutError:
                _cb_record_fail(host)
                return {'slot': slot, 'host': host, 'url': db_url, 'status': 'error', 'error': f'timeout after {FLEET_ACCOUNT_TIMEOUT_SECONDS:g}s', 'latency_ms': int((time.monotonic() - t0) * 1000), 'devices': 0, 'messages': 0, 'numbers': 0}
            except Exception as exc:
                _cb_record_fail(host)
                return {'slot': slot, 'host': host, 'url': db_url, 'status': 'error', 'error': f'{type(exc).__name__}: {str(exc)[:120]}', 'latency_ms': int((time.monotonic() - t0) * 1000), 'devices': 0, 'messages': 0, 'numbers': 0}

    results = await asyncio.gather(*[_probe_lite_account(a) for a in accounts_to_query], return_exceptions=True)
    out = []
    for acc, res in zip(accounts_to_query, results):
        if isinstance(res, dict):
            out.append(res)
        else:
            out.append({'slot': acc['slot'], 'host': acc['host'], 'url': acc['url'], 'status': 'error', 'error': 'fetch failed', 'latency_ms': 0, 'devices': 0, 'messages': 0, 'numbers': 0})
    return out


async def _fetch_fleet_snapshot_uncached(account_filter: str='all', per_device_limit: int=100, force_refresh: bool=False, adhoc_firebase_url: str='', adhoc_firebase_key: str='123', numbers_only: bool=False, lite: bool=False) -> dict:
    try:
        from .telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online
    except ImportError:
        from telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online
    _snapshot_started = time.monotonic()
    with db_conn() as conn:
        rows = conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts ORDER BY rowid ASC').fetchall()
        aliases = {r[0]: r[1] for r in conn.execute('SELECT device_key, alias FROM device_aliases').fetchall()}
        verified_rows = conn.execute('SELECT device_key, device_id, sim_slot, phone FROM verified_device_numbers ORDER BY sim_slot ASC').fetchall()
    jdata = _load_verified_json_file()
    file_verified = jdata.get('verified', {}) if isinstance(jdata, dict) else {}
    verified_slots_by_id = defaultdict(dict)
    verified_slots_by_key = defaultdict(dict)
    for r_k, r_id, r_sim, r_ph in verified_rows:
        ph = _dev_clean_10_digit_phone(r_ph)
        if ph:
            verified_slots_by_key[r_k][int(r_sim)] = ph
            verified_slots_by_id[r_id][int(r_sim)] = ph
    for k, v in file_verified.items():
        if isinstance(v, dict):
            s0 = _dev_clean_10_digit_phone(v.get('sim0', ''))
            s1 = _dev_clean_10_digit_phone(v.get('sim1', ''))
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
            accounts_to_query.append({'slot': idx, 'host': host, 'url': db_url.rstrip('/'), 'auth': auth})
        except Exception:
            continue
    if adhoc_firebase_url:
        clean_url = adhoc_firebase_url.strip().rstrip('/')
        if clean_url.startswith('https://'):
            adhoc_host = clean_url.split('/')[2].lower()
            accounts_to_query = [{'slot': 1, 'host': adhoc_host, 'url': clean_url, 'auth': (adhoc_firebase_key or '123').strip()}]
    acc_filter_norm = (account_filter or 'all').strip().lower()
    if acc_filter_norm not in ('all', '', '*'):
        filtered_accs = []
        for acc in accounts_to_query:
            if acc_filter_norm == str(acc['slot']) or acc_filter_norm in acc['host'].lower() or acc_filter_norm in acc['url'].lower():
                filtered_accs.append(acc)
        accounts_to_query = filtered_accs
    if lite:
        # Counts-only probe: shallow keys only, no full bodies.
        lite_status = await _fetch_fleet_snapshot_lite(accounts_to_query, verified_rows)
        counts = {'accounts': len(accounts_to_query), 'devices': sum((s['devices'] for s in lite_status)), 'messages': sum((s['messages'] for s in lite_status)), 'numbers': sum((s['numbers'] for s in lite_status))}
        return {'accounts': [{k: s[k] for k in ('slot', 'host', 'url', 'status', 'error', 'latency_ms', 'devices', 'messages')} for s in lite_status], 'devices': [], 'messages': [], 'numbers_items': [], 'counts': counts}
    all_devices = []
    all_messages = []
    numbers_map = {}

    def _register_number(num: str, source: str, sim_slot: int | None, verified: bool, dev_obj: dict):
        if not num:
            return
        existing = numbers_map.get(num)
        if existing:
            if verified and (not existing['verified']):
                existing['verified'] = True
                existing['source'] = source
                existing['sim_slot'] = sim_slot
            if dev_obj.get('online') and (not existing['online']):
                existing['online'] = True
            return
        numbers_map[num] = {'number': num, 'number_91': f'+91{num}', 'source': source, 'sim_slot': sim_slot, 'verified': bool(verified), 'device_id': dev_obj.get('id', ''), 'device_name': dev_obj.get('name', ''), 'online': bool(dev_obj.get('online', False)), 'network': dev_obj.get('network', ''), 'host': dev_obj.get('host', ''), 'account_slot': dev_obj.get('account_slot', 1)}
    msg_limit = max(1, min(int(per_device_limit or 50), 50))
    client = _get_http_client()
    if True:

        async def _probe_node(db_url: str, auth: str, node: str):
            # Returns (data_or_None, http_status_or_None). The status lets
            # callers tell a deactivated database (Firebase 423) apart from
            # an empty one: 423 is a permanent admin state, so the account
            # must be pruned from the pool, not retried.
            try:
                node_url = f'{db_url}/{quote(node, safe='')}.json'
                r = await client.get(node_url, params={'auth': auth} if auth else None)
                if r.status_code in (401, 403) and auth:
                    r = await client.get(node_url)
                if r.status_code == 200:
                    val = r.json()
                    if isinstance(val, dict) and val:
                        return val, 200
                return None, r.status_code
            except Exception:
                pass
            return None, None

        async def _fetch_single_account(acc: dict, numbers_only: bool=False):
            slot = acc['slot']
            host = acc['host']
            db_url = acc['url']
            auth = acc['auth']
            dev_records, _probe_status = await _probe_node(db_url, auth, DEVICE_NODES[0])
            dev_records = dev_records or {}
            _probe_statuses = [_probe_status]
            if not dev_records and len(DEVICE_NODES) > 1:
                alt_results = await asyncio.gather(*[_probe_node(db_url, auth, n) for n in DEVICE_NODES[1:5]], return_exceptions=True)
                for ar in alt_results:
                    if isinstance(ar, tuple) and isinstance(ar[0], dict) and ar[0]:
                        dev_records = ar[0]
                        break
                    if isinstance(ar, tuple):
                        _probe_statuses.append(ar[1])
            # Firebase 423 = the database is deactivated (dead for good).
            # Only when nothing was found AND a probe said 423: a live
            # account with genuinely empty nodes must never be pruned.
            dead = (not dev_records) and (423 in _probe_statuses)
            msg_records = {}
            if numbers_only:
                # numbers_only mode: skip the messages fetch entirely (no
                # /messages.json reads, no message parsing) — devices +
                # verified numbers are still built from device records.
                return (slot, host, db_url, dev_records, msg_records, dead)
            try:
                shallow_url = f'{db_url}/messages.json'
                sr = await client.get(shallow_url, params={'auth': auth, 'shallow': 'true'} if auth else {'shallow': 'true'})
                if sr.status_code in (401, 403) and auth:
                    sr = await client.get(shallow_url, params={'shallow': 'true'})
                if sr.status_code == 200 and isinstance(sr.json(), dict):
                    dev_ids = list(sr.json().keys())

                    async def _fetch_dev_msgs(did: str):
                        try:
                            durl = f'{db_url}/messages/{quote(str(did), safe='')}.json'
                            p = {'orderBy': '"$key"', 'limitToLast': str(msg_limit)}
                            if auth:
                                p['auth'] = auth
                            mr = await client.get(durl, params=p)
                            if mr.status_code in (401, 403) and auth:
                                mr = await client.get(durl, params={'orderBy': '"$key"', 'limitToLast': str(msg_limit)})
                            if mr.status_code == 200 and isinstance(mr.json(), (dict, list)):
                                return (str(did), mr.json())
                        except Exception:
                            pass
                        return (str(did), None)
                    d_res = await asyncio.gather(*[_fetch_dev_msgs(d) for d in dev_ids[:60]], return_exceptions=True)
                    for item in d_res:
                        if isinstance(item, tuple) and item[1] is not None:
                            msg_records[item[0]] = item[1]
            except Exception:
                msg_records = {}
            return (slot, host, db_url, dev_records, msg_records, dead)
        _fleet_sem = asyncio.Semaphore(48)

        async def _fetch_single_account_bounded(acc: dict):
            host = acc['host']
            _t0 = time.monotonic()
            # The numbers_only probe is a single cheap device-node GET, so it
            # is the probe that HEALS a tripped breaker — it must not be
            # short-circuited by a breaker the expensive full fetch armed
            # (full mode fires up to ~61 requests per account and is exactly
            # what the breaker protects against). A failed probe still
            # records a failure, so dead accounts keep tripping the breaker
            # for the expensive paths; a successful probe clears it.
            if (not numbers_only) and _cb_is_open(host):
                return (acc['slot'], host, acc['url'], {}, {}, 'circuit-breaker open (recent failures)', 0)
            _timeout = FLEET_NUMBERS_TIMEOUT_SECONDS if numbers_only else FLEET_ACCOUNT_TIMEOUT_SECONDS
            async with _fleet_sem:
                try:
                    slot, host, db_url, dev_records, msg_records, dead = await asyncio.wait_for(_fetch_single_account(acc, numbers_only), timeout=_timeout)
                    if dead:
                        # Deactivated Firebase database: report it honestly
                        # and do NOT trip the circuit breaker — this is a
                        # permanent admin state, not a transient failure.
                        # The account is pruned from the pool after the
                        # sweep (see _fetch_fleet_snapshot_uncached).
                        return (slot, host, db_url, {}, {}, 'firebase 423 (database deactivated)', int((time.monotonic() - _t0) * 1000))
                    _cb_record_ok(host)
                    return (slot, host, db_url, dev_records, msg_records, '', int((time.monotonic() - _t0) * 1000))
                except asyncio.TimeoutError:
                    _cb_record_fail(host)
                    return (acc['slot'], host, acc['url'], {}, {}, f'timeout after {_timeout:g}s', int((time.monotonic() - _t0) * 1000))
                except Exception as exc:
                    _cb_record_fail(host)
                    return (acc['slot'], host, acc['url'], {}, {}, f'{type(exc).__name__}: {str(exc)[:120]}', int((time.monotonic() - _t0) * 1000))
        acc_results = await asyncio.gather(*[_fetch_single_account_bounded(a) for a in accounts_to_query], return_exceptions=True)
    # Per-account status: a dead/slow Firebase account used to vanish
    # silently (empty devices, no error anywhere). Now every account in the
    # snapshot carries ok/error + latency so the UI and the logs can show
    # exactly which account is down instead of an empty fleet.
    _account_status = []
    _seen_hosts = set()
    for res in acc_results:
        if isinstance(res, Exception) or not isinstance(res, tuple) or len(res) != 7:
            continue
        slot, host, db_url, dev_records, msg_records, acc_error, acc_latency_ms = res
        _seen_hosts.add(host)
        _account_status.append({'slot': slot, 'host': host, 'url': db_url, 'status': 'error' if acc_error else 'ok', 'error': acc_error, 'latency_ms': acc_latency_ms, 'devices': len(dev_records or {}), 'messages': sum(len(v) if isinstance(v, (dict, list)) else 0 for v in (msg_records or {}).values())})
        if acc_error:
            log.warning("fleet.account_failed host=%s error=%s latency_ms=%d", host, acc_error, acc_latency_ms)
        elif acc_latency_ms > 2000:
            log.info("fleet.account_slow host=%s latency_ms=%d", host, acc_latency_ms)
    for a in accounts_to_query:
        if a['host'] not in _seen_hosts:
            _account_status.append({'slot': a['slot'], 'host': a['host'], 'url': a['url'], 'status': 'error', 'error': 'fetch failed', 'latency_ms': 0, 'devices': 0, 'messages': 0})
    for res in acc_results:
        if isinstance(res, Exception) or not isinstance(res, tuple) or len(res) != 7:
            continue
        slot, host, db_url, dev_records, msg_records, _acc_error, _acc_latency_ms = res
        dev_lookup = {}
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
                body = str(m_obj.get('body') or m_obj.get('message') or m_obj.get('text') or m_obj.get('sms') or '').strip()
                sdr = str(m_obj.get('sender') or m_obj.get('from') or m_obj.get('address') or '').strip()
                pm = re.search('PROX-ID:([^|\\s]+)(?:\\|SIM:([012]))?(?:\\|HOST:([^|\\s]+))?', body, re.I)
                if pm:
                    src_id = pm.group(1).strip()
                    raw_sim = int(pm.group(2)) if pm.group(2) is not None else 0
                    src_sim = 0 if raw_sim == 0 else 1
                    sdr_ph = _dev_clean_10_digit_phone(sdr)
                    if sdr_ph:
                        src_key = f'{host}:{src_id}'
                        if verified_slots_by_id[src_id].get(src_sim) != sdr_ph:
                            verified_slots_by_id[src_id][src_sim] = sdr_ph
                            verified_slots_by_key[src_key][src_sim] = sdr_ph
                            try:
                                _persist_verified_number(src_key, src_id, host, sdr_ph, src_sim, f'PING_TO:{m_dev_id}')
                            except Exception:
                                pass
        for raw_dev_id, raw in (dev_records or {}).items():
            if not isinstance(raw, dict):
                continue
            did = str(raw_dev_id)
            dkey = f'{host}:{did}'
            fb_v0 = _dev_clean_10_digit_phone(raw.get('verifiedSim0') or '')
            fb_v1 = _dev_clean_10_digit_phone(raw.get('verifiedSim1') or '')
            v_s0 = fb_v0 or verified_slots_by_id.get(did, {}).get(0) or verified_slots_by_key.get(dkey, {}).get(0) or ''
            v_s1 = fb_v1 or verified_slots_by_id.get(did, {}).get(1) or verified_slots_by_key.get(dkey, {}).get(1) or ''
            raw_s0 = ''
            raw_s1 = ''
            raw_sims = raw.get('sims')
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
            bat_raw = raw.get('battery') or raw.get('batteryLevel') or raw.get('batteryPercent') or ''
            bat_digits = re.sub('\\D', '', str(bat_raw))
            bat_pct = int(bat_digits) if bat_digits.isdigit() and 0 <= int(bat_digits) <= 100 else None
            dev_entry = {'id': did, 'device_key': dkey, 'name': aliases.get(dkey) or _device_name(raw, did), 'online': bool(_is_online(raw)), 'battery': f'{bat_pct}%' if bat_pct is not None else str(bat_raw or '—'), 'battery_percent': bat_pct, 'phone': primary_ph, 'sim0_phone': sim0_final, 'sim1_phone': sim1_final, 'verified_sim0': v_s0, 'verified_sim1': v_s1, 'verified': bool(v_s0 or v_s1), 'all_phones': all_dev_phones, 'network': str(raw.get('provider') or raw.get('network') or raw.get('operator') or raw.get('carrier') or ''), 'android': str(raw.get('android') or raw.get('androidVersion') or raw.get('osVersion') or ''), 'model': str(raw.get('model') or raw.get('deviceModel') or raw.get('modelName') or ''), 'brand': str(raw.get('brand') or raw.get('manufacturer') or ''), 'host': host, 'account_slot': slot}
            all_devices.append(dev_entry)
            dev_lookup[did] = dev_entry
            if v_s0:
                _register_number(v_s0, 'VERIFIED_SIM_0', 0, True, dev_entry)
            if v_s1:
                _register_number(v_s1, 'VERIFIED_SIM_1', 1, True, dev_entry)
            if raw_s0 and raw_s0 != v_s0:
                _register_number(raw_s0, 'DEVICE_SIM_0', 0, False, dev_entry)
            if raw_s1 and raw_s1 != v_s1:
                _register_number(raw_s1, 'DEVICE_SIM_1', 1, False, dev_entry)
            if fallback_ph and fallback_ph not in (v_s0, v_s1, raw_s0, raw_s1):
                _register_number(fallback_ph, 'DEVICE_PHONE', 0, False, dev_entry)
        for m_dev_id, raw_msgs in (msg_records or {}).items():
            did = str(m_dev_id)
            dev_info = dev_lookup.get(did) or {'id': did, 'device_key': f'{host}:{did}', 'name': did, 'online': False, 'phone': verified_slots_by_id.get(did, {}).get(0) or verified_slots_by_id.get(did, {}).get(1) or '', 'sim0_phone': verified_slots_by_id.get(did, {}).get(0) or '', 'sim1_phone': verified_slots_by_id.get(did, {}).get(1) or '', 'network': '', 'host': host, 'account_slot': slot}
            if isinstance(raw_msgs, dict):
                m_list = [{**v, '__key': str(k), '__order': idx} for idx, (k, v) in enumerate(raw_msgs.items()) if isinstance(v, dict)]
            elif isinstance(raw_msgs, list):
                m_list = [{**v, '__key': str(i), '__order': i} for i, v in enumerate(raw_msgs) if isinstance(v, dict)]
            else:
                continue
            m_list.sort(key=lambda x: (_dev_parse_timestamp_ms(x) + min(59999, int(x.get('__order', 0)) + 1), int(x.get('__order', 0)), str(x.get('__key', ''))), reverse=True)
            for m_obj in m_list[:max(1, min(per_device_limit, 500))]:
                body = str(m_obj.get('body') or m_obj.get('message') or m_obj.get('text') or m_obj.get('sms') or '').strip()
                if not body:
                    continue
                sender = str(m_obj.get('sender') or m_obj.get('from') or m_obj.get('address') or 'Unknown').strip()
                stamp = str(m_obj.get('timestamp') or m_obj.get('timeStamp') or m_obj.get('time') or m_obj.get('date') or '').strip()
                ts_ms = _dev_parse_timestamp_ms(m_obj) + min(59999, int(m_obj.get('__order', 0)) + 1)
                fb_key = str(m_obj.get('__key') or '')
                is_ping = bool(re.search('PROX-ID:[^|\\s]+', body, re.I))
                otp_code = '' if is_ping else _dev_extract_otp(body)
                body_phones = _dev_extract_phones_from_text(body)
                sender_ph = _dev_clean_10_digit_phone(sender)
                if sender_ph and (not is_ping):
                    _register_number(sender_ph, 'SMS_SENDER', None, False, dev_info)
                _is_op_sms = bool(re.search('\\b(?:jio|airtel|vi|vodafone|idea|bsnl|mtnl|recharge|validity|unlimited|prepaid|postpaid|myjio|trai|pack|plan)\\b', f'{sender} {body}', re.I))
                for bph in body_phones:
                    if not is_ping:
                        _register_number(bph, 'OPERATOR_SMS' if _is_op_sms else 'SMS_BODY', None, False, dev_info)
                is_bank = bool(re.search('\\b(?:AVL|AVAL|AVBL|BAL\\.|CREDITED|DEBITED|INR|A/C|ACCT)\\b', body, re.I))
                is_card = bool(re.search('\\b(?:CARD|CVV|CREDIT CARD|DEBIT CARD)\\b', body, re.I))
                all_messages.append({'id': f'{host}:{did}:{fb_key}', 'firebase_key': fb_key, 'device_id': did, 'device_name': dev_info['name'], 'online': dev_info['online'], 'device_phone': dev_info['phone'], 'sim0_phone': dev_info['sim0_phone'], 'sim1_phone': dev_info['sim1_phone'], 'network': dev_info['network'], 'sender': sender, 'body': body, 'otp': otp_code, 'phone_in_sms': body_phones[0] if body_phones else sender_ph or '', 'is_otp': bool(otp_code), 'is_bank': is_bank, 'is_card': is_card, 'is_ping': is_ping, 'timestamp': stamp, 'timestamp_ms': ts_ms, 'host': host, 'account_slot': slot})
    all_messages.sort(key=lambda x: (x['timestamp_ms'], x['firebase_key']), reverse=True)
    # Prune deactivated databases from the registered pool: a Firebase 423
    # means the database is dead for good. Counts must reflect live sources
    # only — dead accounts are dropped from the pool, not hidden in the UI.
    # Adhoc (one-off URL) fetches never prune. Best-effort: a failure here
    # must never break the snapshot response.
    _dead_hosts = [s['host'] for s in _account_status if (s.get('error') or '').startswith('firebase 423')]
    if _dead_hosts and not adhoc_firebase_url:
        try:
            with db_conn() as _conn:
                _conn.executemany("DELETE FROM firebase_accounts WHERE host=?", [(h,) for h in _dead_hosts])
            log.info("fleet.pruned_dead_accounts count=%d hosts=%s", len(_dead_hosts), ",".join(_dead_hosts[:5]))
        except Exception:
            pass
    snapshot = {'accounts': _account_status, 'devices': all_devices, 'messages': all_messages, 'numbers_items': list(numbers_map.values())}
    _err_count = sum(1 for s in _account_status if s.get('status') == 'error')
    log.info("fleet.snapshot accounts=%d devices=%d messages=%d errors=%d duration_ms=%d", len(accounts_to_query), len(all_devices), len(all_messages), _err_count, int((time.monotonic() - _snapshot_started) * 1000))
    return snapshot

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

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def _fernet_opt():
    try:
        return _fernet()
    except Exception:
        return None

async def _firebase_write(database_url: str, auth: str, path: str, payload: dict) -> bool:
    # Shared client (connection reuse; trust_env=False so ambient proxy env
    # can never break construction). One retry on transient failures only
    # (timeout / 5xx) — PUT is idempotent, so a retry cannot double-write.
    # 4xx is returned as failure immediately: another key will not help.
    client = _get_http_client()
    url = f"{database_url.rstrip('/')}/{path}.json"
    params = {"auth": auth} if auth else {}
    for attempt in (0, 1):
        try:
            r = await client.put(url, params=params, json=payload, timeout=10.0)
            if r.status_code == 200:
                return True
            if r.status_code < 500:
                return False
        except httpx.HTTPError:
            pass
        if attempt == 0:
            await asyncio.sleep(0.3)
    return False

async def _firebase_read(database_url: str, auth: str, path: str) -> Any:
    # Same as _firebase_write: shared client + one transient-only retry.
    client = _get_http_client()
    url = f"{database_url.rstrip('/')}/{path}.json"
    params = {"auth": auth} if auth else {}
    for attempt in (0, 1):
        try:
            r = await client.get(url, params=params, timeout=10.0)
            if r.status_code == 200:
                return r.json()
            if r.status_code < 500:
                return None
        except httpx.HTTPError:
            pass
        if attempt == 0:
            await asyncio.sleep(0.3)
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
