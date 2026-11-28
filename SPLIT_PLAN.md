# SPLIT PLAN — backend/app.py (6,577 lines) → focused modules

**Status: EXECUTED 2026-11-28 (user approved "kar de bhai tum use sab kuch").**
See [VERIFICATION.md](sandbox://workspace/pro-x-v3-ultra/pro-x-v3-modular/VERIFICATION.md)
for the split result and all verification evidence. **Not pushed, not deployed.**
The original plan below was followed with the deviations documented in
VERIFICATION.md §1 (a `core/models.py` was added; `core/state.py` was extended;
shared V21/V22 helpers moved to `core/helpers.py`).

## Design rules

1. Behaviour identical: same routes, paths, methods, response shapes,
   status codes, auth behaviour, and registration order. No redesign,
   no new features, no removed features.
2. No secret handling changes: `DASHBOARD_TOKEN` / `VIEWER_TOKEN`
   logic stays byte-for-byte; no token or key is added to code.
3. `backend/app.py` becomes a thin assembly file only: creates the
   FastAPI app, adds middleware, mounts routers **in the current
   registration order**, wires startup/shutdown, and registers the SPA
   catch-all routes **last**.
4. Mid-file `import` statements (V2/V3 sections re-import `uuid`,
   `datetime`, `statistics`, `Counter`, `asyncio/io/csv`, etc.) are
   hoisted to the top of their new module.
5. Verify by diffing the route table: `GET /openapi.json` route list
   before vs after must be identical (same paths, same methods, same
   order), plus the smoke tests in §4.

## Proposed package layout (all under `backend/`)

```
backend/
  app.py                  # thin assembly only (~150 lines)
  __init__.py             # new, empty
  core/
    __init__.py
    config.py             # env config: API_KEYS, API_TIMEOUT, MIN_SECONDS_BETWEEN_CHECKS,
                          #   ALLOWED_ORIGINS, DB_PATH, FRONTEND_DIR, _SAFE_FLAT_ASSETS,
                          #   _RATE_LIMIT_PER_MIN, APP_STARTED_AT, log
    db.py                 # ClosingSQLiteConnection, _ensure_db_schema (19 tables),
                          #   db_conn(), audit_event()
    auth.py               # require_dashboard_auth (unchanged)
    state.py              # shared mutable globals: _RATE_BUCKETS, _last_check,
                          #   _check_locks, _CHECKER_MEM_CACHE, _CHECKER_FILE_LOCK,
                          #   _firebase_worker_task/_worker_lock/_worker_is_leader,
                          #   _telegram_control_bot
    helpers.py            # _now_iso, _fernet/_fernet_opt, _decrypt_auth,
                          #   checker JSON cache (_load/_save/_hydrate),
                          #   get_all_speedz_api_keys, cache_get, cache_put,
                          #   extract_otp (see §3, item 3)
    worker.py             # _firebase_poll_once, _purge_old_fingerprints,
                          #   _render_keepalive_ping, _firebase_worker_loop,
                          #   startup/shutdown handlers (worker leader lock,
                          #   Telegram control bot start/stop)
    telegram_send.py      # _telegram_send, _telegram_duplicate_key,
                          #   _telegram_provider_allowed, _get_blocked_providers,
                          #   _is_provider_blocked, _dispatch_webhooks,
                          #   _server_forward_sms
  routes/
    __init__.py
    health.py             # /api/health, /api/ready, /api/metrics, /api/me,
                          #   /api/services, /api/audit, /api/cache (+stats/clear)
    checker.py            # /api/check, /api/check/bulk, /api/check/matrix,
                          #   /api/check/find-fresh, /api/nex/*, /api/checker/*,
                          #   /api/checks/history, /api/v3/checker/*, /api/v3/checker/keys*
    firebase.py           # /api/firebase/*, /api/v1/firebase/*,
                          #   /api/v3/firebase/*, bootstrap, poll-now,
                          #   worker-status, V23 probe/upload/backup
    telegram.py           # /api/telegram/* (providers, status, test, sms)
    devices.py            # /api/devices/* (aliases, notes, tags, watch,
                          #   inventory, verified-numbers, ping, telecom lookup),
                          #   /api/v2/devices/*, /api/v3/devices/*
    sms.py                # /api/all-sms, /api/all-numbers, /api/latest-otp,
                          #   /api/sms/feed, /api/v3/sms/*, /api/v3/otp/watch,
                          #   /api/v2/sms/otp-only
    stats.py              # /api/stats, /api/v3/analytics/*, /api/v2/analytics/*,
                          #   presets, system settings, snapshot import/export,
                          #   CSV exports, /api/ops/*, maintenance purge,
                          #   /api/v3/health/extended, /api/v3/performance
    call_forward.py       # /api/v2 + /api/v3 call-forward, templates,
                          #   sim-info, call-log, online devices, system info
    dev_api.py            # V22 dev hub: /api/v1/*, /api/all-*, /api/devices,
                          #   /api/send-sms, bulk connect, /api/docs*,
                          #   ProXPanelClient, HTTP client + circuit breaker
    scheduler.py          # /api/v3/scheduler/*, /api/v3/webhooks*,
                          #   /api/v3/favorites, blocked providers,
                          #   fleet delta/stream, metrics stream,
                          #   batch device command, recheck-empty, db optimize
    frontend.py           # /, /v2, /v3, /manifest.json, /api-check,
                          #   SPA catch-all /{account_slot} (registered LAST)
```

Each route module exposes one `APIRouter` (e.g. `router = APIRouter()`)
and imports only from `..core.*` and sibling route modules where a
shared helper is genuinely needed. `app.py` does
`app.include_router(...)` in the exact order the routes appear in the
current file, so FastAPI's route-matching order (especially the SPA
catch-all) is preserved.

## 3. Couplings that make this split non-trivial — handle explicitly

1. **Telegram control bot gets the whole app module.**
   Startup does `TelegramControlBot(sys.modules[__name__])` (line ~1407,
   `import sys` is local to that block). `telegram_control.py` reads
   attributes off that module object. After the split, `__name__` will
   be `app` (the assembly module) and its attributes will be the
   routers, not the helpers. Fix: keep a stable facade — either pass
   a small object exposing exactly the attributes the bot uses
   (audit them in `telegram_control.py` first), or keep the bot
   wiring in the assembly `app.py` with the core modules imported
   there. Do **not** guess; grep `telegram_control.py` for which
   `app_module.<name>` attributes it touches before choosing.
2. **Shared mutable globals.** `_firebase_worker_task`,
   `_worker_lock`, `_worker_is_leader`, `_telegram_control_bot`,
   `_RATE_BUCKETS`, `_last_check`, `_check_locks`,
   `_CHECKER_MEM_CACHE` are read/written across sections. They must
   live in exactly one place (`core/state.py`) and be imported, never
   re-created per module, or the worker and the routes will see
   different objects.
3. **Duplicate helpers — do not merge blindly.**
   `_fernet()` (line 730) vs `_fernet_opt()` (4543);
   `extract_otp()` (404) vs `_extract_otp()` (4592) vs
   `_dev_extract_otp()` (2379). They may differ subtly (error
   handling, return on failure). Diff each pair line-by-line during
   the split; merge only if identical, otherwise keep separate names
   in `core/helpers.py` with a comment.
4. **Cross-section dependencies.** `_decrypt_auth` (4583) is used by
   `bootstrap_firebase_accounts` (2352, earlier in the file);
   `_firebase_write/read` (4549+) are used by v3 routes and by the
   worker. Moving a helper before its users is fine in Python as long
   as imports are correct, but every such edge must be found by
   grep, not by memory.
5. **`_ensure_v3_tables()` (4383).** Find where it is called (import
   time vs startup) and keep that call site; v3 routes depend on
   those tables existing.
6. **Route order matters.** The SPA catch-all (`/{account_slot}`,
   `/{account_slot}/{sub_route:path}`) must be registered after every
   `/api/*` route, and the file's current order (V2 → V3 → V3 extra
   → V3 final → SPA) must be reproduced by the `include_router`
   order in `app.py`.
7. **Startup side effects at import time.**
   `_hydrate_checker_from_json_on_startup()` runs at module import
   (line ~281). After the split it must still run exactly once, at
   app startup — move the call into the assembly `app.py` import
   sequence or into the worker startup handler, and verify the
   `check_cache` hydration still happens.
8. **Frontend build trap.** `frontend/dashboard.html` is generated by
   `scripts/build_frontend.py` from `frontend/src/dashboard.modular.html`
   + `frontend/assets/*`. Do not hand-edit the generated file; the
   frontend is already split (6 JS files, 3 CSS) and needs no work
   in this task.

## 4. Verification plan (to run only after user approval)

1. `python3 -m py_compile` every Python file under `backend/`.
2. Fresh venv, `pip install -r requirements.txt`, run with
   `PYTHONPATH=backend uvicorn app:app` (render_start.sh runs from
   `backend/`, so keep both working: `app:app` importable from
   `backend/` and from repo root with `PYTHONPATH=backend`).
3. Route-table diff: capture `GET /openapi.json` paths+methods
   before (from the pre-split copy) and after; must be identical.
4. Smoke tests, no real phone number:
   - `GET /` → 200, dashboard.html bytes
   - `GET /api/health` → `ok:true`
   - `GET /api/services` → 200
   - `GET /api/nex/platforms` → 200, 25 platforms
   - `GET /api/stats` without token → 401; with
     `Authorization: Bearer <test-token>` (set `DASHBOARD_TOKEN`
     for the local run only) → 200
   - `GET /api/nex/platforms` with `?key=` (GET) → 200
5. Confirm no token/key was added to any file (grep for
   `DASHBOARD_TOKEN` assignments and for the known hardcoded
   upstream keys — they must only appear in env-var reads).

## 5. Deliberately NOT split

- `backend/nexchecker/*` — already 11 focused files.
- `backend/telegram_control.py` / `telegram_control_bot.py` — already separate.
- `backend/telecom_intelligence.py` — 16,585 lines but ~all HLR data; single purpose.
- `frontend/assets/js/*` — already split into 6 files once.
- `frontend/assets/css/*` — already 3 files.
- `backend/ops/*` — small scripts/tests; leave as-is.
- `backend/prox_core_unused/*` — dead; **delete**, don't split.
- `frontend/dashboard.html` — generated file; split source is
  `frontend/src/dashboard.modular.html` + assets, already done.
- `01-react-dashboard-app.js` (17,680 lines) — the only remaining
  oversized frontend file; splitting it was out of scope for this
  backend task and would need its own pass (React component
  boundaries are not marked in the file).
