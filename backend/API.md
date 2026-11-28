# PRO X API — every route the frontend uses

This is the "API management" document for the PRO X panel: the complete list
of backend routes the dashboard calls, in plain language. The only backend is
`backend/app.py` (FastAPI). The frontend is pure HTML rendered server-side
by Python (Jinja2 templates in `backend/templates/`) — there is no
JavaScript anywhere. Pages talk to the API through plain HTML forms
(POST-redirect-GET); the JSON routes below are also used by scripts, the
Telegram bot and API clients.

## How auth works

- The dashboard token lives in a browser cookie named `prox_token` (HttpOnly,
  set by the login form). It is never written into any HTML file.
  always written together: `prox_dashboard_token` and `prox_v3_tok`.
- Calls attach it as `Authorization: Bearer <token>` (a few calls also accept
  the `X-API-Key` header; the UI never uses that).
- If `DASHBOARD_TOKEN` is not set on the server, every protected route answers
  **503** ("Dashboard token is not configured") — the panel is never open by
  default.
- Without a token, a protected route answers **401**. The generic wrapper
  `__proxApi.api()` then prompts once for the token, verifies it immediately
  against `GET /api/stats`, shows a green/red toast, and retries the same call
  — no page reload.
- Base URL: same origin as the page (`/api/...`). `__proxApi.api()` also tries
  page-relative and directory-relative `/api/` URLs as a fallback.

## Routes used by the kept dashboard

Auth column: **token** = dashboard token required; **public** = answers
without a token. Line numbers are `backend/app.py` in this clean copy.

| Method | Path | Auth | Purpose | Used by (JS file / function) |
|---|---|---|---|---|
| GET | `/` | public | Serves the dashboard (`frontend/dashboard.html`). | browser load |
| GET | `/api/health` | public | Server liveness: ok, database_ok, NexChecker counts (active/total), worker, telegram, `registered_accounts`. | 00 `getHealth()` |
| GET | `/api/services` | public | The 25 NexChecker service labels + platform details (fallback service list). | 02 `loadApiServices()` → 00 `getServices()` |
| GET | `/api/nex/platforms` | token | Every NexChecker platform with honest `active` / `needs_setup` status + `setup_hint`. | 02 `loadApiServices()` → 00 `nexPlatforms()` |
| POST | `/api/check` | token | One number check. Body `{service, number, force?}`. Verdict `ACTIVE` = already used, `EMPTY` = new/fresh. | 02 `startServiceLoading()` + auto checker → 00 `checkNumber()` |
| GET | `/api/checker/saved` | public | Permanently saved check results, so the checker shows USED/FRESH without re-checking. | 02 `hydrateSavedCheckerResults()` → 00 `getCheckerSaved()` |
| GET | `/api/stats` | token | Dashboard stats; also the token probe (200 = token works). | 00 `verifyDashboardToken()` / `getStats()` |
| GET | `/api/all-sms` | token | Server SMS feed. The OTP overlay uses `?otp_only=true&limit=50&per_device_limit=50&hide_ping=true`. | 01 OTP overlay → 00 `getAllSmsOtp()` |
| GET | `/api/all-numbers` | token | All numbers known to the server (verified SIMs + device SIMs + SMS numbers). | 00 `getAllNumbers()` (kept for the client surface; the kept UI reads numbers from Firebase directly) |
| GET | `/api/v3/accounts/favorites` | token | Starred accounts saved on the server. | 01 `syncFavoriteAccountsFromServer()` → 00 `listFavorites()` |
| POST | `/api/v3/accounts/favorites/toggle` | token | Star / unstar one account. Body `{url}`. | 01 `toggleFavoriteAccount()` → 00 `toggleFavorite()` |
| GET | `/api/v3/providers/blocked` | token | Globally blocked senders. | 01 fleet refresh → 00 `getBlockedProviders()` |
| POST | `/api/v3/providers/blocked` | token | Block one sender. Body `{sender}`. | 01 SMS card "Block" → 00 `blockProvider()` |
| GET | `/api/v3/fleet/delta` | token | Live device/message delta. `?since=<seq>&limit=50`. | 01 fleet poller → 00 `getFleetDelta()` |
| POST | `/api/telegram/sms` | token | Forward one incoming SMS to Telegram. | 01 live SMS watcher → 00 `sendTelegramSms()` |
| GET | `/api/telegram/status` | token | Telegram bot / config status. | 00 `getTelegramStatus()` |
| GET | `/api/devices/verified-numbers` | token | Server-known verified numbers (hydrates the Ping flow). | 03 `hydrateVerifiedFromServer()` → 00 `getVerifiedNumbers()` |
| POST | `/api/devices/verified-numbers/sync` | token* | Push locally verified numbers to the server. Body `{items}`. | 01 verified-numbers sync → 00 `syncVerifiedNumbers()` |
| POST | `/api/devices/ping-dispatched` | token | Record ping keys already dispatched (server bookkeeping). Body `{keys}`. | 03 `saveDispatchedMap()` → 00 `pingDispatched()` |
| GET | `/api/firebase/bootstrap` | token* | Server-registered Firebase accounts, to hydrate the browser's Saved Accounts. | 01 `s1` effect + route effect → 00 `bootstrapFirebaseAccounts()` |
| GET | `/api/firebase/accounts` | token | Server-registered Firebase accounts. | 00 `listFirebaseAccounts()` |
| POST | `/api/firebase/accounts` | token | Register one Firebase account server-side. Body `{database_url, auth_key}`. | 00 `registerFirebaseAccount()` |
| PUT | `/api/firebase/accounts/sync` | token | Replace the server's account list. Body `{accounts:[{database_url, auth_key}]}`. Falls back to `POST /api/v1/accounts/bulk` when the answer is not OK. | 04 `syncAccounts()` → 00 `syncFirebaseAccounts()` |
| PUT | `/api/firebase/favorites/sync` | token | Push starred device IDs to the server. Body `{device_ids}`. | 04 `syncFavorites()` → 00 `syncFavorites()` |
| GET | `/api/firebase/worker-status` | token | Server Firebase worker state (polling, seen messages). | 00 `workerStatus()` |
| POST | `/api/v1/firebase/probe` | token | "Test & Scan URLs": check a list of Firebase URLs and count devices. Body `{items}`. | 03 Bulk modal scan → 00 `probeFirebase()` |
| POST | `/api/v1/accounts/bulk` | token | Bulk Connect save. Body `{urls, auth_key}`. The modal uses a 6 s abort timeout. | 03 Bulk modal save → 00 `bulkAccounts()`; also the fallback in 00 `syncFirebaseAccounts()` (there with body `{accounts:[{url, key}]}`) |
| POST | `/api/v1/firebase/upload` | token | Cloud JSON upload into Firebase. Body `{database_url, auth_key, node_path, method, data}`. | 03 Cloud upload → 00 `uploadFirebase()` |
| GET | `/api/settings` | token | Server settings. | 00 (client surface; the kept UI reads settings through `api()`) |
| PUT | `/api/settings` | token | Save one server setting. Body `{key, value}` (e.g. `auto_ping_receiver`). | 03 auto-ping receiver save, via 00 `api('settings', …)` |
| GET | `/api/telegram/providers` | token | Telegram provider (sender) list. | 03 via 00 `api('telegram/providers', …)` |
| PUT | `/api/telegram/providers` | token | Set the active Telegram provider. Body `{senders, all_providers}`. | 03 via 00 `api('telegram/providers', …)` |
| POST | `/api/telegram/providers/discover` | token | Discover Telegram providers from recent senders. Body `{senders}`. | 03 via 00 `api('telegram/providers/discover', …)` |

\* **Quirks — preserved on purpose, do not "fix" silently:**
- `GET /api/firebase/bootstrap` is called with **no auth header** although the
  endpoint requires the token, so it always answers 401 and the hydration
  silently does nothing. Server → browser hydration never happens; the browser
  only ever learns accounts from its own localStorage (or from a manual add).
- `POST /api/devices/verified-numbers/sync` is called with **no auth headers**
  at all. The endpoint requires the token, so this call fails with 401 and is
  swallowed (`.catch(() => {})`); local verified numbers are never pushed.
- `POST /api/telegram/sms` reads **only** `prox_dashboard_token` (not
  `prox_v3_tok`) — preserved exactly in 00 `sendTelegramSms()`.

## Routes in the client but not used by the kept UI

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/api/check/bulk` | token | Queue a bulk check. Body `{service, numbers}`. Used by the retired v3 UI; the kept UI checks per-device instead. |
| POST | `/api/nex/check` | token | One NexChecker check. Body `{platform\|service, phone\|number}`. |
| POST | `/api/nex/check-all` | token | One number against every NexChecker platform. Body `{phone\|number, timeout?}`. |

## Not backend routes: Firebase direct REST

The browser also talks to Firebase **directly** (not through this server):
`GET/PUT/DELETE https://<host>/<node>.json?auth=<key>`. Those calls live in
00 as `firebaseGet()` / `firebasePut()` / `firebaseDelete()` /
`firebaseFetch()` / `firebaseGetUrl()` / `firebasePutUrl()` (moved verbatim
from 01's `yn()` / `Zp()` / `Gp()` and the inline fetches in 02/03). That is
why the dashboard still shows devices/SMS/OTP when opened in Chrome with no
backend — but only if the Firebase database answers reads without a key or
with the saved key. The checker, live stats, server SMS and Telegram all need
this server.

## Running the backend locally (test only)

```bash
PYTHONPATH=backend DASHBOARD_TOKEN=test-token-123 \
  /tmp/prox_venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8767
```

`PYTHONPATH=backend` matters: `app.py` does a plain `from nexchecker import …`,
so without it the NexChecker engines fail to import and the checker degrades
to 0/25 platforms (the app stays up). Verified locally 2026-11-28:
`/` 200 (1,431,376 bytes), `/api/services` 25 services,
`/api/health` ok with `nexchecker: {active_platforms: 1, total_platforms: 25}`,
`/api/nex/platforms` 200 with a token / 401 without, `/v3` 302 → `/`.
