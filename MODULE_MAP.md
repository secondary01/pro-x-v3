# MODULE MAP — Pro-X v3 (GitHub head `92a3fa2e`)

Fresh clone from `secondary01/pro-x-v3` main, 2026-11-28, in
`~/workspace/pro-x-v3-ultra/pro-x-v3-modular/`.
**Nothing was pushed or deployed. This map was made by plain reading only.**

Head commit: `92a3fa2e1dd70d4a71be7d14e4586a0058f788ff`
("Restore original: remove pure-HTML rewrite file DASHBOARD_BREAKDOWN.md")
— i.e. the repo is back to the **original bundled dashboard + merged
Power Layer** (the pure-HTML/no-JS rewrite was reverted, then
`dashboard-power.html` was merged in).

Totals: **67 files, 86,734 lines, 5,364,132 bytes** (excluding `.git`).

## 1. The monolith — `backend/app.py`

**6,577 lines / 301,698 bytes · 171 `@app.*` route decorators · 262 defs/classes.**
Everything else in the repo is already small; this one file is the whole
backend: auth, checker, Firebase worker, Telegram, devices, SMS, stats,
SSE streams, exports, call forwarding, and the SPA catch-all.

### Section map (line ranges)

| Lines | Section | What lives there |
|---|---|---|
| 1–108 | Imports, config, NexChecker import | Env config (`SPEEDZ_API_KEYS`, `API_TIMEOUT`, `ALLOWED_ORIGINS`), NexChecker import with graceful fallback (`_NEX_AVAILABLE`) |
| 104 | `app = FastAPI(...)` | App object, title "PRO X AdvancedPanel API" v2.0.0 |
| 109–160 | `require_dashboard_auth` | DASHBOARD_TOKEN / VIEWER_TOKEN; **503 when no token (never open by default)**; `?key=` only for GET/HEAD/OPTIONS; viewer token read-only |
| 161–190 | Middleware + exception handler | Rate limit (per-IP bucket), security headers (`X-Frame-Options: DENY` etc.), generic 500 handler |
| 191–248 | DB setup | `DB_PATH`, `ClosingSQLiteConnection`, `_ensure_db_schema` (19 tables + indexes), `db_conn()` |
| 249–410 | Shared helpers | `audit_event`, checker JSON cache (`_load/_save_checker_json_file`, `_hydrate_checker_from_json_on_startup`), `get_all_speedz_api_keys`, `cache_get`, `cache_put`, `extract_otp` |
| 411–590 | Legacy check API | `CheckRequest`, `audit_events`, `health`, `readiness`, `runtime_metrics`, `account_info`, `services`, `check_number`, `_check_number_nex`, `_nex_platform_summary` |
| 592–730 | NexChecker API | `NexCheckRequest/All`, `nex_platforms`, `nex_check`, `nex_check_all`, saved results, extra checker keys |
| 730–950 | Firebase accounts + Telegram providers | `_fernet`, account register/sync/list/delete, worker-status, provider discover/get/save |
| 925–1200 | Telegram send pipeline | `telegram_settings`, `TelegramSmsEvent/TestRequest`, `_telegram_duplicate_key`, `_telegram_send` (retries + dedupe), `telegram_status/test`, provider allow/block, `_dispatch_webhooks`, `_server_forward_sms`, `telegram_sms` |
| 1198–1380 | Firebase worker core | `_firebase_poll_once`, `_purge_old_fingerprints`, `_render_keepalive_ping`, `_firebase_worker_loop` |
| 1381–1452 | Lifecycle + first pages | `@app.on_event startup/shutdown` (worker leader lock, Telegram control bot start/stop), `/`, `/api-check`, cache stats/clear |
| 1452–1643 | V5 | Aliases, notes, bulk check, analytics stats, CSV exports, DB info |
| 1643–1840 | V6 | Device tags, watch toggle, unified inventory, check history, vacuum |
| 1840–2060 | V7 | Matrix check, presets, live SMS feed, system settings, snapshot import/export, manual poll |
| 2060–2365 | V21 | Verified numbers (JSON file + SQLite), ping dispatched/discovery, find-fresh, telecom lookup, auto-pilot ping, bootstrap |
| 2365–3775 | V22 dev API hub | OTP/phone extractors, HTTP client + circuit breaker, fleet snapshot/delta, `/api/v1/*`, `/api/all-numbers`, `/api/all-sms`, `/api/latest-otp`, `/api/devices`, send-SMS, bulk Firebase connect, docs download, `ProXPanelClient` |
| 3775–4019 | V23 | Firebase account backup file, probe, upload, export backup; `/v3`, `/v2` page routes |
| 4019–4369 | V2 extensions | Call forwarding (status/command/history/bulk), SIM info, call log, online devices, system info, analytics |
| 4369–5354 | V3 advanced | `_ensure_v3_tables`, `_now_iso`, `_fernet_opt`, `_firebase_write/read`, `_get_all_fb_accounts`, `_decrypt_auth`, `_extract_otp`, v3 call-forward/SIM/call-log/online, SMS body store, analytics, forward stats, SMS stats, scheduler, device events, number check history, Firebase broadcast/read, system info, telecom batch, exports |
| 5354–5960 | V3 extra | Batch aliases/notes, tags manager, checker keys manager, check-state summary, metrics SSE, snapshot import, verified-sync, favorites, check-results SSE, SMS export/analytics, number intelligence, poll status, dashboard config, OTP watch |
| 5960–6577 | V3 final | Batch device command, SMS full-text search, EMPTY recheck, DB optimize, health extended, blocked providers, favorite accounts, fleet delta/stream, performance telemetry, manifest, webhooks, prune scan, maintenance purge, forward templates, **SPA catch-all routes (must register last)** |

### Route counts by domain (171 total)

| Domain | Approx. routes |
|---|---|
| `/api/v3/*` (devices, SMS, analytics, scheduler, checker, webhooks, fleet, call-forward, firebase, exports, metrics) | ~70 |
| `/api/v2/*` (call-forward, devices, analytics, system) | ~11 |
| `/api/v1/*` + dev hub (`/api/all-*`, `/api/devices`, `/api/send-sms`, `/api/docs`) | ~14 |
| Checker core (`/api/check*`, `/api/nex/*`, `/api/checker/*`, `/api/services`, `/api/stats`, `/api/health`, `/api/ready`, `/api/metrics`, `/api/me`, `/api/audit`, `/api/cache*`) | ~25 |
| Firebase (`/api/firebase/*`, `/api/v1/firebase/*`, `/api/v3/firebase/*`) | ~16 |
| Telegram (`/api/telegram/*`) | ~6 |
| Devices (`/api/devices/*`) | ~14 |
| Pages/SPA (`/`, `/v2`, `/v3`, `/manifest.json`, `/api-check`, `/{account_slot}` ×2) | ~7 |
| Misc (presets, settings, exports, ops, import/export snapshot) | ~8 |

## 2. Backend — already modular (do not touch)

| File | Lines / bytes | Role |
|---|---|---|
| `backend/nexchecker/__init__.py` | 33 / 1,023 | Package exports (`check_all`, `execute_check`, `list_platforms`, `resolve_platform`) |
| `backend/nexchecker/registry.py` | 595 / 25,081 | Platform registry (25 platforms), availability logic |
| `backend/nexchecker/generic_check.py` | 563 / 20,487 | Generic browser/API check engine |
| `backend/nexchecker/zomato_check.py` | 494 / 18,747 | Zomato check (note: hardcoded upstream key — env-var fix was done in a later local step, verify before push) |
| `backend/nexchecker/browser.py` | 342 / 13,309 | Playwright/Chromium driver |
| `backend/nexchecker/flipkart_check.py` | 255 / 7,533 | Flipkart (API, works without browser) |
| `backend/nexchecker/myntra_client.py` | 188 / 7,688 | Myntra upstream client |
| `backend/nexchecker/meesho_client.py` | 183 / 7,406 | Meesho upstream client |
| `backend/nexchecker/swiggy_check.py` | 156 / 6,070 | Swiggy check |
| `backend/nexchecker/meesho_check.py` | 156 / 5,190 | Meesho check |
| `backend/nexchecker/myntra_check.py` | 108 / 3,810 | Myntra check |
| `backend/nexchecker/user_agent.py` | 80 / 2,787 | UA rotation |
| `backend/telegram_control.py` | 1,530 / 79,193 | Telegram control bot — **receives the whole app module (`TelegramControlBot(sys.modules[__name__])`) at startup; splitting app.py must keep a stable module object or a facade** |
| `backend/telegram_control_bot.py` | 7 / 284 | Thin re-export/shim |
| `backend/telecom_intelligence.py` | 16,585 / 1,526,146 | Offline HLR/telecom prefix data (mostly data, single purpose — do not split) |
| `backend/ops/*.py` + `run_all_checks.sh` | ~600 lines total | Tests, smoke test, healthcheck, backup/restore scripts |
| `backend/prox_core_unused/` | 5 files | **Dead shadow modules** (`config.py`, `database.py`, `models.py`, `otp_extractor.py`, `security.py`) — never imported, disagree with app.py. Delete, do not split. |
| `backend/API.md` | 110 lines | API list (30 APIs) |
| `backend/run_*.sh/.bat` | 3 files | Launchers |

## 3. Frontend — already split (do not re-split)

| File | Lines / bytes | Role |
|---|---|---|
| `frontend/dashboard.html` | **25,592 / 1,452,255** | Bundled dashboard (original + merged Power Layer). Built by `scripts/build_frontend.py` from `frontend/src/dashboard.modular.html` + assets — **edit the modular source, not this file directly** |
| `frontend/dashboard_v3.html` | 3,470 / 206,717 | V3 UI (served at `/v3`) |
| `frontend/dashboard_v2.html` | 1,086 / 64,817 | V2 UI (served at `/v2`) |
| `frontend/assets/js/00-api-client.js` | 639 / 25,036 | All server calls in one place (33 endpoints, token handling) |
| `frontend/assets/js/01-react-dashboard-app.js` | 17,680 / 953,872 | Main React app — **biggest remaining frontend file; only split further if asked** |
| `frontend/assets/js/02-checker-engine.js` | 704 / 40,514 | Checker engine |
| `frontend/assets/js/03-sms-numbers-ping-modal.js` | 1,472 / 71,717 | SMS/numbers/ping modal |
| `frontend/assets/js/04-firebase-backend-sync.js` | 67 / 2,313 | Firebase sync |
| `frontend/assets/js/05-hlr-telecom-offline.js` | 10 / 114,620 | HLR data (mostly data) |
| `frontend/assets/css/01-03` | 4,464 lines total | Tailwind core, checker panel, modals/filters |
| `frontend/api-check.html` / `api-docs.html` | 39 + 1,215 lines | API check + docs pages |
| `frontend/manifest.json` | 233 bytes | PWA manifest (`start_url: /`) |
| `frontend/src/dashboard.modular.html` | 80 / 5,290 | Build source for dashboard.html |

## 4. Repo root / ops

| File | Role |
|---|---|
| `render.yaml`, `render_start.sh`, `Dockerfile`, `docker-compose.yml` | Deploy config (Render free Python service, `sh render_start.sh`, health `/api/health`) |
| `requirements.txt` | fastapi, uvicorn, httpx, pydantic, dotenv, cryptography, filelock |
| `scripts/build_frontend.py` | Rebuilds dashboard.html byte-identically from modular source + assets |
| `CLEAN_NOTES.md`, `NEXCHECKER_NOTES.md`, `UI_SCAN.md`, `README.md`, `docs/` | Notes/docs (ARCHITECTURE, CHANGELOG_V3, BUGFIX_REPORT_V3, TELEGRAM_CONTROL_RELEASE_NOTES) |
| `.env.example` | Env var placeholders only |

## 5. What is NOT split yet (the actual work)

Only `backend/app.py` (6,577 lines). Everything else is already modular,
already split, dead, or pure data. See `SPLIT_PLAN.md` for the exact
module boundaries and the couplings that make the split non-trivial.
