# PRO X PANEL — V3 Technical Bug-Fix Report

| Reported issue | V3 result |
|---|---|
| Website Firebase accounts only in localStorage | Kept localStorage as the browser source of truth and wired every `nh()` save event plus initial load to the protected `/api/firebase/accounts/sync` endpoint. The server stores auth credentials encrypted. |
| Hardcoded third-party Telegram chat ID / IP / Firebase credential notification | Removed `_tgAdmins`, the hardcoded chat ID, Telegram Bot API calls from the browser, IP lookup calls, and credential-bearing login/APK notifications. Legacy hooks are inert. Backend is the only Telegram configuration point. |
| `firebase_sms_seen` never populated | Inserts a persistent event fingerprint after all configured recipients have confirmed delivery. Worker status can now report durable seen events. |
| Duplicate send to earlier owners when a later owner fails | Added `firebase_sms_deliveries` keyed by fingerprint + chat ID. On retry, recipients already confirmed are skipped and only failed recipients are retried. |
| Provider toggle resets All Providers | Bot preserves the current `all_providers` state when saving an individual provider selection. |
| Provider toggle returns to first page | Added provider pagination and re-renders the same page after toggling. |
| Device search case / stale numeric callback | Search is case-insensitive and normalizes phone digits. Detail/favourite/watch/auto-device callbacks use stable tokens derived from Firebase host + device ID and re-resolve against current inventory. |
| SQLite schema DDL on every query | Schema/migration setup is guarded by a process-level lock and one-time initialization. Poller batches provider inserts per device rather than opening a schema-initializing connection for every SMS sender. |
| `TELEGRAM_SENDER_FILTERS` ignored | Implemented as a strict sender allow-list when configured. |
| Double-escaped timestamp/phone regex | Fixed timestamp digit regex and phone digit normalization regex in dashboard JavaScript. |
| Failed first SMS fetch marked as complete | Removed the erroneous `ht.current.add(devId)` from catch; failed device reads remain eligible for the next refresh. |
| All Numbers device tap does nothing | SMS cards now carry `data-prox-device-key`; device cards carry matching stable keys; modal helpers are defined to find and click the correct device card. |
| Service Check tab only says Selected | Added its own mobile-number input, selected-service state, and Run Service Check button that calls the real checker endpoint. |
| API Check displays `[object Object]` | Dropdown now extracts `name`, `service`, or `id` from object service entries. |
| `run_all_checks.sh` assumes `python` | Added script with `python3` first, `python` fallback, and `PYTHON` override. Updated config check to use `PROX_CREDENTIAL_ENCRYPTION_KEY`, matching backend and `.env.example`. |

## File layout

- `backend/app.py` — API, database, Firebase worker and persistent Telegram delivery tracking.
- `backend/telegram_control.py` — Telegram control implementation.
- `backend/telegram_control_bot.py` — backward-compatible import shim.
- `frontend/dashboard.html` — Firebase sync, checker and SMS modal fixes.
- `frontend/api-check.html` — service object rendering fix.
- `backend/ops/run_all_checks.sh` — portable local validation runner.
- `backend/ops/test_telegram_control_bot.py` — backend regression tests.
- `backend/ops/test_frontend_integrations.py` — frontend integration regression tests.

## Verification performed

- `sh ops/run_all_checks.sh`: passed; 13 tests.
- Python syntax compilation for backend and ops scripts: passed.
- Direct and package import checks for `app` and `telegram_control`: passed.
- Node syntax checks for all 5 inline JavaScript blocks: passed.
- FastAPI TestClient smoke: health, protected Firebase account sync, account listing, favourites sync and dashboard response passed.
- Live external Firebase and Telegram delivery was not tested because production credentials are not available in this build environment.
