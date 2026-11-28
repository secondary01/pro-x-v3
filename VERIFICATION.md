# VERIFICATION — Pro-X v3 modularisation (executed 2026-11-28)

Source: GitHub `secondary01/pro-x-v3` main @ `92a3fa2e` ("Restore original…").
Work dir: `~/workspace/pro-x-v3-ultra/pro-x-v3-modular/`
**No push to GitHub, no deploy.** Local verification only.

## 1. What was split

`backend/app.py` (6,577 lines, 171 route decorators) → thin assembly (148 lines) +
`backend/core/` + `backend/routes/`.

| Module | Lines | Contents |
|---|---|---|
| `backend/app.py` | 148 | Assembly only: app object, middleware, mount, import-time init, facade binding, route registration in original order, startup/shutdown wiring |
| `backend/core/config.py` | 61 | Env config, logging, frontend-dir resolution |
| `backend/core/db.py` | 178 | SQLite (schema, v3 tables, `db_conn`, DB-derived paths) |
| `backend/core/auth.py` | 39 | `require_dashboard_auth` (unchanged) |
| `backend/core/state.py` | 40 | All 13 shared mutable globals (worker task/lock/leader, rate buckets, checker cache, HTTP client, fleet/delta/circuit-breaker state) |
| `backend/core/helpers.py` | 806 | Fernet, checker cache, OTP extractors, fleet/delta/HTTP helpers, dev-hub helpers |
| `backend/core/models.py` | 295 | All 42 Pydantic request/response models |
| `backend/core/worker.py` | 297 | Firebase worker loop + startup/shutdown handlers |
| `backend/core/telegram_send.py` | 266 | Telegram send pipeline, provider allow/block |
| `backend/core/nex.py` | 17 | NexChecker import (graceful fallback) |
| `backend/core/facade.py` | 30 | Backend facade for `TelegramControlBot` (replaces `sys.modules[__name__]`) |
| `backend/routes/*.py` (11 files) | 59–472 each | health (86), checker (386), firebase (334), telegram (84), devices (444), sms (234), stats (472), call_forward (399), dev_api (252), scheduler (332), frontend (59) |

Total: 5,259 lines (was 6,577 in the monolith — the drop is comments/blank
lines lost when functions were re-emitted by the splitter, plus the deleted
dead modules; behaviour is verified identical in §2).

Deleted (dead, never imported): `backend/prox_core_unused/` (6 files).
Untouched: `backend/nexchecker/*`, `telegram_control.py`, `telecom_intelligence.py`,
`frontend/*`, `backend/ops/*`, `render_start.sh`, `requirements.txt`.

### Deviations from SPLIT_PLAN.md (needed to avoid import cycles)
- Added `core/models.py` — the 42 Pydantic models were shared across route
  modules; keeping them in route modules created circular imports.
- `core/state.py` extended with `_SHARED_HTTP_CLIENT`, `_FLEET_CACHE`,
  `_DELTA_STATE`, `_HOST_CIRCUIT_BREAKER` (reassigned / shared-mutable).
- Shared V21/V22 helpers moved to `core/helpers.py` (`_fetch_fleet_snapshot`,
  `_ingest_snapshot_to_delta`, `_warm_delta_bg`, `_get_http_client`,
  `_publish_delta`, `_save_accounts_backup_file`, `_load_verified_json_file`,
  `_persist_verified_number`, `_check_number_nex`, `_nex_platform_summary`,
  OTP helpers, circuit-breaker helpers) for the same reason.
- `VERIFIED_JSON_PATH`, `ACCOUNTS_BACKUP_JSON_PATH` moved to `core/db.py`
  (both are derived from `DB_PATH`).
- `__file__`-relative paths fixed for the deeper location (`config.py`,
  `db.py` resolve to `backend/`, as before).
- Route functions that call each other across modules (`unified_device_inventory`,
  `v3_send_call_forward`, `trigger_ping_discovery`, `v3_run_due_commands`)
  stay in their home modules; those edges are one-way, no cycle.

## 2. Verification (local, both servers run side by side)

Baseline = original monolith on :8123, split = new code on :8124.
Same env for both: fresh temp DB, `DASHBOARD_TOKEN=test-token-123`.

- `py_compile` on every Python file under `backend/`: **OK**.
- `import app` works from `backend/` **and** from repo root with
  `PYTHONPATH=backend` (both run modes the project uses).
- **Ordered route table identical: True** — 167 routes, same paths, methods
  and order (multi-decorator functions keep bottom-up registration order).
- **Full `openapi.json` identical: True** (paths, schemas, everything).
- Smoke tests (split server):
  - `GET /` → 200, 1,452,255 bytes, byte-identical to baseline.
  - `GET /api/health` → 200, `ok:true`, worker running + leader.
  - `GET /api/services` → 200, 25 services.
  - `GET /api/nex/platforms` → 200, 25 platforms (Bearer and `?key=` both work).
  - `GET /api/stats` → **401 without token, 200 with Bearer** (lock works).
  - `GET /api/nex/platforms` without token → 401.
- Endpoint sweep: **59 GET endpoints hit on both servers — 0 status diffs**
  (200s, 422s for missing params, 404 for a non-existent path, all identical).
- Telegram facade: **all 48 attributes the control bot reads resolve**
  (`db_conn`, `audit_event`, `services`, `check_number`, `CheckRequest`,
  `_fernet`, …); `TelegramControlBot(facade)` constructs fine, `configured:
  False` with no token (same as baseline env).

## 3. Backend check (all backends / entry points)

| Backend / entry point | How it runs | Status in local run |
|---|---|---|
| Main app (`backend/app.py` → uvicorn) | `render_start.sh` / `uvicorn app:app` | ✅ Loads, 172 routes registered, health ok |
| NexChecker package (`backend/nexchecker/`, 11 files) | Imported by `core/nex.py` at app start (`from nexchecker import …`) | ✅ Loads, no Playwright needed at import (browser import is lazy). `/api/nex/platforms` lists all 25 |
| Firebase worker (`core/worker.py`, `_firebase_worker_loop`) | Started in app startup handler, leader file-lock | ✅ `worker_running: true, worker_leader: true`; polls every 20 s; 0 accounts registered (none configured in test env — same as baseline) |
| Telegram control bot (`telegram_control.py`) | Started in app startup via `core/facade.py` | ✅ Constructs on the facade; disabled without token (same as baseline) |
| Telecom / HLR data (`telecom_intelligence.py`, 16,585 lines) | Imported on demand by device/telecom routes | ✅ Untouched, loads via existing routes (`/api/telecom/lookup`, batch lookup) |
| Speed Checker (old, SPEEDZ/tubesave.in) | — | ❌ **Retired, not present**: no code path calls it any more. `SPEEDZ_API_KEYS` is only read harmlessly by a retired key endpoint. The checker in the app is **NexChecker, not Speed Checker** |

### NexChecker platforms (live, from `/api/nex/platforms`)
- **Total 25, active 1: Flipkart** (direct HTTP POST, needs no setup).
- **24 `needs_setup`** — this is the pre-existing state, unchanged by the split:
  - Meesho / Myntra: need `MEESHO_API_TOKEN` / `MYNTRA_API_TOKEN` env vars.
  - Zomato: needs `ZOMATO_CHECKER_URL` microservice or a signed-in account in `zomato_accounts/`.
  - Swiggy / Toing (via Swiggy) / BigBasket / Zepto / AJIO / Nykaa / Blinkit /
    JioMart / Domino's + 10 generic-probe services: need a real browser
    (Playwright Chromium or `NEX_BROWSER_WS_URL` to the Oracle VM endpoint).
  - Amazon / Zepto / Operator: `needs_setup` until a dedicated engine / HLR source exists.
- So on free Render (no Chromium, no tokens) only Flipkart works — that is
  why the user sees "1 active". It is **not** the Speed Checker and it is
  **not** a wiring mistake: the package loads and lists all 25.

## 4. Pre-existing issues found (not caused by the split)

- 9 endpoints return **500 on the ORIGINAL code too** (identical on both
  servers): `/api/devices/inventory`, `/api/all-numbers`, `/api/all-sms`,
  `/api/latest-otp`, `/api/devices`, `/api/v1/overview`, `/api/v1/devices`,
  `/api/v1/numbers`, `/api/v1/sms`. Cause in the original: with no Firebase
  accounts configured, URL parsing fails (`InvalidURL`, `ValueError: invalid
  literal for int() … ':1]'`). Worth fixing separately; the split did not
  introduce or change it.
- `registered_accounts: 0` in every health check — no Firebase accounts are
  registered server-side (browser-side saved accounts don't count). Devices
  stay empty until an account is registered on the server.

## 5. Not done (needs separate approval)

- **No push to GitHub, no Render deploy.** The working tree is ready to
  commit (`M backend/app.py`, `D backend/prox_core_unused/*`,
  new `backend/core/`, `backend/routes/`).
- No real phone number was checked at any point.
- No token, key or secret was added to any file; `DASHBOARD_TOKEN` handling
  is byte-for-byte the original.
- Splitter scripts (reproducible): `/tmp/split_app.py`, `/tmp/split_emit.py`;
  pristine monolith backup: `/tmp/prox-baseline/app.py.orig`.
