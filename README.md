# PRO X AdvancedPanel — V4 hardening build

This build is based on the uploaded `PRO_X_REBUILD_V3.zip`. It preserves the existing dashboard rather than replacing it with the separate React sample supplied in chat, because that sample references missing APIs and expects Firebase credentials in browser localStorage.

## Included changes

- SQLite connections use WAL, `busy_timeout`, foreign keys, and explicit connection cleanup.
- Existing file-lock leader election ensures only one poller runs when multiple Uvicorn workers share the same host and lock-file path. It is not a distributed lock across separate hosts or containers.
- Firebase worker uses shallow device discovery and per-device key cursors (`last_key`) to avoid repeatedly downloading the full `messages` root.
- Poller catches iteration errors and continues rather than silently dying.
- Telegram API retry honors 429 `retry_after` and retries transient network/5xx failures. Telegram connection test remains available.
- Dashboard token protects Firebase account management, Telegram settings, and cache administration.
- Added authenticated Firebase account list/delete endpoints, cache administration protection, and audit history for account/provider/cache changes.
- Added a direct `/api-check` route for the existing API checker page.
- Added check-request coalescing so concurrent requests for the same service/number share a single upstream call after cache re-check.
- Telegram settings are loaded once per process; restart the backend after changing Telegram environment variables. SMS forwarding runs server-side and continues while the backend process is running.
- Health endpoint reports database/auth/worker/configuration status.
- Added Dockerfile and Docker Compose deployment files.

## Safety behavior

New SMS messages from registered Firebase devices are forwarded by the server-side worker to the Telegram bot configured in `backend/.env`. Full SMS bodies are included; detected OTPs are also labeled separately. Forwarding is controlled by the saved provider selection (`All Providers` or individually selected senders). The authenticated `/api/telegram/sms` endpoint uses the same provider selection. Duplicate suppression is applied within the running process. Keep the bot token and chat IDs only in `.env`; never commit real credentials.

## Setup (local)

1. Extract the ZIP.
2. Open `backend/`.
3. Copy `.env.example` to `.env`.
4. Generate a token:
   `python -c "import secrets; print(secrets.token_hex(32))"`
5. Set the generated value as `DASHBOARD_TOKEN`.
6. Install dependencies: `pip install -r requirements.txt`.
7. Run `run_windows.bat` on Windows, or `bash run_linux_mac.sh` on Linux/macOS.
8. Open `http://127.0.0.1:8000/`.

Keep `.env`, the SQLite database, and `.prox_credential.key` private. Back up the encryption key: losing it makes previously encrypted Firebase credentials unreadable.

## Docker

From the project root:

```bash
cp backend/.env.example backend/.env
# edit backend/.env and set DASHBOARD_TOKEN
docker compose -f backend/docker-compose.yml up --build -d
```

The compose file uses one Uvicorn worker and persists database/lock files under `backend/data/`.

## API notes

- `GET /api/health` — public, non-secret health summary.
- `GET /api/firebase/accounts` — authenticated account list (never returns auth keys).
- `POST /api/firebase/accounts` — authenticated account registration.
- `DELETE /api/firebase/accounts/{host}` — authenticated account removal.
- `GET /api/firebase/worker-status` — authenticated worker state.
- `GET /api/audit?limit=100` — authenticated audit history.
- `GET /api/cache/stats`, `DELETE /api/cache` — authenticated cache administration.
- `GET /api-check` — existing API checker page.

Send `Authorization: Bearer <DASHBOARD_TOKEN>` for protected APIs.

## Important limitations

- The lock file only coordinates processes on the same host with a shared filesystem. For multi-host deployments, use a dedicated worker service with a distributed lock/queue.
- The Firebase cursor assumes child keys are lexicographically chronological (as Firebase push IDs are). Custom keys may require schema-specific ordering.
- The existing dashboard continues to read device metadata and SMS views using its existing Firebase integration. Verify Firebase security rules and connectivity in your own environment.
- SSE, Redis-backed rate limiting/pub-sub, Prometheus metrics, React/Vite rebuild, and a dedicated worker container are not included in this build.
- Live Firebase and Telegram integration tests require your own credentials and have not been claimed as passed.

## Verification

Run the checks listed in the release notes after extracting the archive. Static checks do not establish live Firebase/Telegram availability or production load capacity.


## Merged dashboard
The frontend dashboard is based on the separately supplied `dashboard.html`, with the PRO X provider-selection and number-list tools integrated. The Provider modal's Apply action saves the selected sender IDs through the backend provider API; the BigCity shortcut filters the SMS list to sender `VM-BGCITY-T`. The dashboard retains its OTP/message/number copy controls.

## Dashboard auto-resume

The dashboard stores a small local resume snapshot in the browser (`prox_dashboard_resume_v1`): the last dashboard view, sort order, search text, selected device key, and SMS sender filter. When Firebase devices load again, it reopens the previously selected device when that device is still available. This is browser-local state; it does not store Firebase credentials or SMS message contents. It resumes in the same browser profile on the same site origin. Clearing site data, using a different browser/device, or a device no longer being present can prevent restoring the exact previous view.



## Telegram Control Bot

The Telegram bot is integrated into the same FastAPI process and SQLite database.
It is a single bot (no VIP, referral, coin system, clone bots or admin-panel product).

Set these environment variables in Render:
- `TELEGRAM_BOT_TOKEN`: BotFather token
- `TELEGRAM_CONTROL_CHAT_IDS`: comma-separated Telegram chat IDs permitted to use bot commands
- `TELEGRAM_CHAT_IDS`: existing Telegram notification destination chat IDs
- `TELEGRAM_CONTROL_LOCK_PATH`: optional lock file path

The website stores Firebase connection records in browser localStorage. This build syncs those saved accounts to the encrypted server-side Firebase account table whenever they are saved/deleted. The website asks for the existing `DASHBOARD_TOKEN` once if it is not already stored in the browser. This enables the server worker and Telegram bot to see the same registered accounts.

Bot commands:
- `/menu`, `/help`
- `/services`, `/check SERVICE NAME NUMBER`
- `/autocheck SERVICE NAME`
- `/devices`, `/search WORD`, `/favorites`
- `/watch DEVICE_ID`, `/unwatch DEVICE_ID`
- `/firebase`, `/firebase_add URL AUTH_KEY`, `/firebase_remove HOST`
- `/worker`, `/providers`, `/provider SENDER on|off`, `/provider_all on|off`
- `/recent`, `/cache`, `/cache_clear`, `/audit`, `/health`, `/metrics`

The device inventory uses the same Firebase node search order and metadata fields as the website Auto Check view. It supports search by device ID, phone number, name/model, brand, provider metadata and Firebase host. Favourite devices and live-alert subscriptions persist in SQLite. The website's existing starred-device list is also synced to the same server database. Auto Check runs sequentially against online devices with valid phone numbers and the existing checker API/rate limits.

Privacy boundary: Telegram new-message notifications and the device's last-three event list include sender/time metadata only. SMS body text and raw verification codes are not sent to Telegram.


## Local validation

Run `sh ops/run_all_checks.sh` from the backend directory (or execute it by path).
The script prefers `python3`, falls back to `python`, compiles all backend/ops Python files,
runs the unit suite, and reports required/optional deployment environment variables.
Set `DASHBOARD_TOKEN` in the environment before running the configuration report.
