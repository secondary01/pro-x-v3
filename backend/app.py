"""PRO X AdvancedPanel API — thin assembly (split from the app.py monolith).

Creates the FastAPI app, adds middleware, mounts the frontend, registers the
routers in the ORIGINAL registration order (see _ROUTE_ORDER), wires the
startup/shutdown handlers, and runs the import-time initialisation that the
monolith ran (checker cache hydration, Firebase account restore, v3 tables,
performance indexes). All behaviour lives in backend/core/* and
backend/routes/*; this file only assembles them.
"""

import os
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from core import facade as _facade
from core import state
from core.config import ALLOWED_ORIGINS, FRONTEND_DIR, _HERE, _RATE_LIMIT_PER_MIN, log
from core.db import _ensure_v3_tables, db_conn
from core.helpers import _hydrate_checker_from_json_on_startup
from core.worker import _start_firebase_worker, _stop_firebase_worker
from routes.firebase import _restore_accounts_from_backup_if_empty
from core import config as _config_mod
from core import db as _db_mod
from core import helpers as _helpers_mod
from core import telegram_send as _telegram_send_mod
from core import worker as _worker_mod
from core import models as _models_mod
from core import state as _state_mod
from routes import health as _health_mod
from routes import checker as _checker_mod
from routes import firebase as _firebase_mod
from routes import telegram as _telegram_mod
from routes import devices as _devices_mod
from routes import sms as _sms_mod
from routes import numbers as _numbers_mod
from routes import stats as _stats_mod
from routes import call_forward as _call_forward_mod
from routes import dev_api as _dev_api_mod
from routes import scheduler as _scheduler_mod
from routes import frontend as _frontend_mod

app = FastAPI(title="PRO X AdvancedPanel API", version="2.0.0", root_path=os.getenv("APP_ROOT_PATH", "").rstrip("/"))

if Path(FRONTEND_DIR).resolve() != _HERE.resolve():
    app.mount("/frontend", StaticFiles(directory=FRONTEND_DIR), name="frontend")

app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

@app.middleware('http')
async def _security_and_rate_limit_middleware(request: Request, call_next):
    path = request.url.path or ''
    if path.startswith('/api/') and path not in ('/api/health', '/api/ready', '/api/v3/fleet/stream', '/api/v3/otp/watch', '/api/v3/metrics/stream'):
        client_ip = request.headers.get('x-forwarded-for', '').split(',')[0].strip() or (request.client.host if request.client else 'unknown')
        now_m = time.monotonic()
        bucket = state._RATE_BUCKETS[client_ip]
        while bucket and now_m - bucket[0] > 60.0:
            bucket.popleft()
        if len(bucket) >= _RATE_LIMIT_PER_MIN:
            from fastapi.responses import JSONResponse
            return JSONResponse({'ok': False, 'detail': 'Rate limit exceeded. Slow down and retry shortly.'}, status_code=429, headers={'Retry-After': '10'})
        bucket.append(now_m)
    response = await call_next(request)
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'no-referrer')
    response.headers.setdefault('Permissions-Policy', 'geolocation=(), microphone=(), camera=()')
    return response

@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    log.exception('unhandled_exception path=%s error=%s', request.url.path, type(exc).__name__)
    from fastapi.responses import JSONResponse
    return JSONResponse({'ok': False, 'detail': 'Internal server error'}, status_code=500)

# --- import-time initialisation (same order as the monolith) --------------
_hydrate_checker_from_json_on_startup()
_restore_accounts_from_backup_if_empty()
_original_startup = None
try:
    _ensure_v3_tables()
except Exception as _e:
    log.warning("v3_tables_init_deferred err=%s", _e)

try:
    _ensure_v3_tables()
    log.info("v3_extra.tables_verified ok")
except Exception as _ve:
    log.warning("v3_extra.tables_deferred err=%s", _ve)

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

# --- backend facade for the Telegram control bot ------------------------
_facade.backend.bind([
    _config_mod, _db_mod, _helpers_mod, _telegram_send_mod, _worker_mod,
    _models_mod, _state_mod,
    _health_mod, _checker_mod, _firebase_mod, _telegram_mod, _devices_mod,
    _sms_mod, _numbers_mod, _stats_mod, _call_forward_mod, _dev_api_mod, _scheduler_mod, _frontend_mod,
])

# --- register routes in the original registration order ------------------
_ROUTE_ORDER = [('GET', '/api/audit'), ('GET', '/api/health'), ('GET', '/api/ready'), ('GET', '/api/metrics'), ('GET', '/api/me'), ('GET', '/api/services'), ('POST', '/api/check'), ('GET', '/api/nex/platforms'), ('POST', '/api/nex/check'), ('POST', '/api/nex/check-all'), ('GET', '/api/checker/saved'), ('POST', '/api/checker/keys'), ('POST', '/api/firebase/accounts'), ('PUT', '/api/firebase/accounts/sync'), ('PUT', '/api/firebase/favorites/sync'), ('GET', '/api/firebase/accounts'), ('GET', '/api/firebase/accounts/count'), ('DELETE', '/api/firebase/accounts/{host}'), ('GET', '/api/firebase/worker-status'), ('POST', '/api/telegram/providers/discover'), ('GET', '/api/telegram/providers'), ('PUT', '/api/telegram/providers'), ('GET', '/api/telegram/status'), ('POST', '/api/telegram/test'), ('POST', '/api/telegram/sms'), ('GET', '/'), ('GET', '/api-check'), ('GET', '/api/cache/stats'), ('DELETE', '/api/cache'), ('GET', '/api/devices/aliases'), ('PUT', '/api/devices/aliases'), ('DELETE', '/api/devices/aliases/{device_key:path}'), ('GET', '/api/devices/notes'), ('PUT', '/api/devices/notes'), ('POST', '/api/check/bulk'), ('GET', '/api/stats'), ('GET', '/api/export/checks.csv'), ('GET', '/api/export/audit.csv'), ('GET', '/api/ops/db-info'), ('GET', '/api/devices/tags'), ('PUT', '/api/devices/tags'), ('PUT', '/api/devices/watch'), ('GET', '/api/devices/inventory'), ('GET', '/api/checks/history'), ('POST', '/api/ops/vacuum'), ('POST', '/api/check/matrix'), ('GET', '/api/presets'), ('PUT', '/api/presets'), ('DELETE', '/api/presets/{name}'), ('GET', '/api/sms/feed'), ('GET', '/api/settings'), ('PUT', '/api/settings'), ('POST', '/api/firebase/poll-now'), ('GET', '/api/export/snapshot.json'), ('POST', '/api/import/snapshot'), ('GET', '/api/devices/verified-numbers'), ('POST', '/api/devices/ping-dispatched'), ('POST', '/api/devices/verified-numbers/sync'), ('POST', '/api/devices/ping-discover'), ('GET', '/api/check/find-fresh'), ('GET', '/api/telecom/lookup'), ('GET', '/api/firebase/bootstrap'), ('GET', '/api/docs'), ('GET', '/api/'), ('GET', '/api'), ('GET', '/api/v1/overview'), ('GET', '/api/v1/endpoints'), ('GET', '/api/v1/numbers'), ('GET', '/api/all-numbers'), ('GET', '/api/v1/fresh-numbers'), ('GET', '/api/fresh-numbers'), ('GET', '/api/v1/sms'), ('GET', '/api/all-sms'), ('GET', '/api/v1/otp/latest'), ('GET', '/api/latest-otp'), ('GET', '/api/v1/devices'), ('GET', '/api/devices'), ('POST', '/api/v1/sms/send'), ('POST', '/api/send-sms'), ('GET', '/api/send-sms'), ('POST', '/api/v1/accounts/bulk'), ('GET', '/api/docs/download'), ('POST', '/api/v1/firebase/probe'), ('POST', '/api/v1/firebase/upload'), ('GET', '/api/v1/firebase/backup'), ('GET', '/v3'), ('GET', '/v2'), ('GET', '/api/v2/call-forward/status'), ('POST', '/api/v2/call-forward/command'), ('GET', '/api/v2/call-forward/history'), ('GET', '/api/v2/devices/sim-info'), ('GET', '/api/v2/devices/call-log'), ('POST', '/api/v2/call-forward/bulk'), ('GET', '/api/v2/analytics/overview'), ('GET', '/api/v2/analytics/timeline'), ('GET', '/api/v2/sms/otp-only'), ('GET', '/api/v2/devices/online'), ('GET', '/api/v2/system/info'), ('GET', '/api/v3/call-forward/status'), ('POST', '/api/v3/call-forward/command'), ('POST', '/api/v3/call-forward/bulk'), ('GET', '/api/v3/call-forward/history'), ('GET', '/api/v3/devices/sim-info'), ('GET', '/api/v3/devices/call-log'), ('GET', '/api/v3/devices/online'), ('POST', '/api/v3/sms/store'), ('GET', '/api/v3/sms/bodies'), ('DELETE', '/api/v3/sms/bodies/{sms_id}'), ('GET', '/api/v3/analytics/overview'), ('GET', '/api/v3/analytics/timeline'), ('GET', '/api/v3/analytics/forward-stats'), ('GET', '/api/v3/analytics/sms-stats'), ('GET', '/api/v3/scheduler/list'), ('POST', '/api/v3/scheduler/add'), ('DELETE', '/api/v3/scheduler/{cmd_id}'), ('POST', '/api/v3/scheduler/run-due'), ('POST', '/api/v3/devices/track-event'), ('GET', '/api/v3/devices/rate'), ('GET', '/api/v3/numbers/check-history'), ('POST', '/api/v3/firebase/broadcast'), ('GET', '/api/v3/firebase/read'), ('GET', '/api/v3/system/info'), ('GET', '/api/v3/telecom/batch-lookup'), ('GET', '/api/v3/export/call-forward-log.csv'), ('GET', '/api/v3/export/sms-bodies.csv'), ('PUT', '/api/devices/aliases/batch'), ('PUT', '/api/devices/notes/batch'), ('GET', '/api/v3/devices/tags'), ('PUT', '/api/v3/devices/tags'), ('GET', '/api/v3/checker/keys-info'), ('POST', '/api/v3/checker/keys'), ('DELETE', '/api/v3/checker/keys'), ('GET', '/api/v3/checker/state'), ('GET', '/api/v3/metrics/stream'), ('POST', '/api/v3/import/snapshot'), ('POST', '/api/v3/devices/verified-sync'), ('GET', '/api/v3/favorites'), ('GET', '/api/v3/checker/results/stream'), ('GET', '/api/v3/export/sms-full.csv'), ('GET', '/api/v3/devices/sms-analytics'), ('GET', '/api/v3/numbers/intelligence'), ('GET', '/api/v3/firebase/poll-status'), ('GET', '/api/v3/dashboard/config'), ('PUT', '/api/v3/dashboard/config'), ('GET', '/api/v3/otp/watch'), ('POST', '/api/v3/devices/batch-command'), ('GET', '/api/v3/sms/search'), ('POST', '/api/v3/checker/recheck-empty'), ('POST', '/api/v3/db/optimize'), ('GET', '/api/v3/health/extended'), ('GET', '/api/v3/providers/blocked'), ('POST', '/api/v3/providers/blocked'), ('DELETE', '/api/v3/providers/blocked/{sender}'), ('GET', '/api/v3/accounts/favorites'), ('POST', '/api/v3/accounts/favorites/toggle'), ('GET', '/api/v3/fleet/delta'), ('GET', '/api/v3/fleet/stream'), ('GET', '/api/v3/performance'), ('GET', '/manifest.json'), ('GET', '/api/v3/webhooks'), ('POST', '/api/v3/webhooks'), ('DELETE', '/api/v3/webhooks/{wh_id}'), ('POST', '/api/v3/firebase/prune-scan'), ('POST', '/api/v3/maintenance/purge'), ('GET', '/api/v3/call-forward/templates'), ('POST', '/api/v3/call-forward/templates'), ('DELETE', '/api/v3/call-forward/templates/{name}'), ('GET', '/api/numbers/status'), ('GET', '/api/numbers'), ('POST', '/api/numbers/upload'), ('DELETE', '/api/numbers/{number}'), ('GET', '/api/numbers/export'), ('GET', '/{account_slot}'), ('GET', '/{account_slot}/{sub_route:path}')]

_ROUTE_MODULES = (
    _health_mod, _checker_mod, _firebase_mod, _telegram_mod, _devices_mod,
    _sms_mod, _numbers_mod, _stats_mod, _call_forward_mod, _dev_api_mod, _scheduler_mod, _frontend_mod,
)
_all_routes = []
for _mod in _ROUTE_MODULES:
    _all_routes.extend(_mod.router.routes)
_by_key = {(frozenset(r.methods), r.path): r for r in _all_routes}
assert len(_all_routes) == len(_ROUTE_ORDER) == 174, (
    f"route count mismatch: routers={len(_all_routes)} order={len(_ROUTE_ORDER)}"
)
for _method, _path in _ROUTE_ORDER:
    _key = (frozenset({_method}), _path)
    if _key not in _by_key:
        raise RuntimeError(f"route missing after split: {_method} {_path}")
    app.router.routes.append(_by_key[_key])

app.router.add_event_handler("startup", _start_firebase_worker)
app.router.add_event_handler("shutdown", _stop_firebase_worker)
