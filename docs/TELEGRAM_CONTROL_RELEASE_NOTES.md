# PRO X PANEL — Telegram Control Integration

## Website features now exposed in Telegram
- Manual number check using the same `/api/check` backend and cache.
- Service catalogue and Auto Check across online Firebase devices with valid phone numbers.
- Firebase account list/add/remove; website browser-saved accounts are synchronized to the encrypted server account table.
- Device discovery using the same node search order as the website Auto Check view.
- Device search by ID, phone, device name/model, brand/provider metadata, and Firebase host.
- Device details: phone, model, brand, online/offline state, Firebase host, and last three message events (sender/time metadata).
- Persistent Telegram favourites plus sync of the website's existing starred-device list.
- Per-device live new-message alerts.
- Provider discovery/filter management, recent checks, cache stats/clear, audit, health, metrics, and worker status.
- Interactive Telegram menu, inline buttons, pagination, and command list.

## Explicitly excluded
- No VIP, referral, coins, clone bots, or separate admin panel.
- Telegram message alerts do not contain SMS bodies or raw verification codes. The device history view is limited to sender/time metadata.

## Render configuration
Set:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CONTROL_CHAT_IDS` (comma-separated allowed Telegram chat IDs)
- `TELEGRAM_CHAT_IDS` (notification recipients; falls back to the control allowlist when blank)
- `DASHBOARD_TOKEN` (required by the website-to-server account/favourite sync)
- `PROX_CREDENTIAL_ENCRYPTION_KEY` (recommended stable Fernet key for encrypted Firebase auth credentials)

Use one Render instance and one Uvicorn worker for this polling bot. The Dockerfile uses one worker.

## Checks performed on this build
- Python syntax compilation.
- Unit tests for device parsing, Firebase account encryption/sync, starred-device sync, and mocked Firebase device discovery.
- FastAPI TestClient smoke tests for health, protected account sync, account listing, favourites sync, and dashboard delivery.
- Inline JavaScript syntax checks.
- Direct-module and package-style backend import checks.
- ZIP integrity check.


## V3 bug-fix audit

- Firebase browser account persistence now emits a server-sync event on add, update, and removal; the protected sync endpoint stores credentials encrypted server-side.
- Removed the hardcoded Telegram chat ID, browser-side Telegram API calls, public-IP lookups, and login/APK credential-notification hooks. Browser legacy hooks are inert; Telegram configuration stays on the backend.
- `firebase_sms_seen` is now populated after successful delivery to all configured recipients. Added a per-recipient delivery ledger so a failed later chat does not cause duplicate sends to earlier chats after retry/restart.
- Firebase polling batches provider inserts per device and performs schema setup/migration once per process instead of on every SQLite query.
- Individual provider toggles preserve global All Providers mode; provider pagination keeps the current page after a toggle.
- Device action callbacks use stable Firebase host/device keys and re-resolve against current inventory, avoiding stale numeric indexes. Search remains case-insensitive and now normalizes phone digits.
- `TELEGRAM_SENDER_FILTERS` is now an effective strict allow-list when configured.
- Fixed double-escaped timestamp/phone regexes and removed the erroneous failed-fetch completion marker so failed SMS reads retry.
- All Numbers modal cards now carry device keys and can open the corresponding device card.
- Service Check tab now accepts a number and performs a real `/api/check` request.
- API Check service dropdown now extracts `name`, `service`, or `id` from object-shaped service entries.
- Added portable `ops/run_all_checks.sh` with python3-first / python fallback selection; corrected deployment config validation to use the actual `PROX_CREDENTIAL_ENCRYPTION_KEY` variable.

### V3 validation
- `sh ops/run_all_checks.sh`: passed (13 tests).
- FastAPI TestClient account sync, account list, favourites sync, health, and dashboard delivery smoke: passed.
- Node.js syntax check: passed for all 5 inline scripts across dashboard and API Check.
- Python compile/import checks: passed.
- Live Firebase/Telegram credential delivery was not exercised in this local environment.

- The Telegram control implementation is also exposed at `backend/telegram_control.py`; `telegram_control_bot.py` remains a backwards-compatible import shim.
