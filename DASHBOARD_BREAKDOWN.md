# PRO X v3 — Main Dashboard Code Breakdown

Scope: the clean copy at `pro-x-v3-clean/`. Every claim below was read from
the sources listed. No credentials, tokens, phone numbers, SMS text or OTPs
appear here. **Post-split edition:** the frontend/backend split described in
§8 was implemented in this copy (no behaviour changed). Line numbers in §2–§7
refer to the post-split sources; where a function moved to `00-api-client.js`,
that is noted.

## The one-sentence answer

**`frontend/dashboard.html` contains zero backend/Python code — it is already
100% frontend.** What lives inside the single built file is UI markup + CSS +
JavaScript, including JavaScript that *calls* backend APIs over HTTP. The
backend lives only in `backend/app.py`. The "split" the user asked for is
therefore not about extracting Python from the HTML (there is none), but about
making the frontend/backend boundary explicit: one API-client module that owns
every server call, and UI files that never touch the network directly.
(See §8 for the post-split layout.)

---

## 1. Overall structure

### 1.1 What the page is

A single-page app (SPA) titled **"PRO X PANEL"**. It has two layers:

| Layer | What it is |
|---|---|
| React app | Mounts into `<div id="root">` and renders everything: the home account picker, the device grid, SMS feed, OTP view, Firebase views. This is the main UI. |
| Checker overlay | Plain (non-React) HTML in the template + `02-checker-engine.js`. A floating "⌕ Checker" button opens a modal with Manual / Auto / Service check tabs. |
| Helper scripts | `03` (SMS filters, numbers, Ping modal, token handling, Bulk Connect modal), `04` (Firebase sync bridge), `05` (offline telecom lookup). |

Routing is by URL path, parsed in `parseProxUrlRoute()`
(`01-react-dashboard-app.js:17580`). `/` = home (Saved Accounts).
`/all`, `/online`, `/offline`, `/starred`, `/bank`, `/card`, `/upi`,
`/sms`, `/all-numbers`, `/checker`, `/ping`, `/upload`, `/bulk`, etc. are
sub-views of the same page (see the `viewAliases` map at `01:17595`).
`/upload`, `/bulk`, `/firebase-upload` open the add-account modals instead of
a view. A raw Firebase host in the path, or `?url=<firebase-url>`, opens that
database directly (`01:17583-17594`).

### 1.2 How the build assembles it

`scripts/build_frontend.py` is a dumb inliner — no bundler, no minifier:

1. Reads the template `frontend/src/dashboard.modular.html` (80 lines).
2. Replaces each `<link rel="stylesheet" href="...">` with an inline
   `<style>` block containing the CSS file.
3. Replaces each external JS reference with an inline JS block
   containing the JS file.
4. Writes `frontend/dashboard.html` (1,418,116 bytes).

Source files and sizes (post-split):

| File | Lines | Bytes | Role |
|---|---|---|---|
| `frontend/src/dashboard.modular.html` | 81 | 5,344 | HTML shell: `<div id="root">`, checker overlay markup, script tags |
| `frontend/assets/css/01-tailwind-core.css` | 4,058 | — | Main styles (Tailwind-like core) |
| `frontend/assets/css/02-checker-panel.css` | 135 | — | Checker overlay styles |
| `frontend/assets/css/03-modals-and-filters.css` | 271 | — | Modal + SMS filter styles |
| `frontend/assets/js/00-api-client.js` | 639 | 25,036 | **The single API client** — every server/Firebase call lives here (§8) |
| `frontend/assets/js/01-react-dashboard-app.js` | 17,680 | ~954,000 | **The app itself** (see §1.3) |
| `frontend/assets/js/02-checker-engine.js` | 704 | ~40,500 | Checker overlay logic |
| `frontend/assets/js/03-sms-numbers-ping-modal.js` | 1,472 | ~71,700 | SMS filters, number tools, Ping, token auth, Bulk Connect |
| `frontend/assets/js/04-firebase-backend-sync.js` | 67 | 2,313 | Syncs browser accounts to the server worker |
| `frontend/assets/js/05-hlr-telecom-offline.js` | 10 | ~114,000 | Offline operator/circle lookup table |
| `frontend/dashboard.html` (built) | 25,126 | 1,431,376 | Concatenation of all the above |

Load order in the template (`dashboard.modular.html:19-20`): the `00`
classic script tag first (it defines `window.__proxApi`), then the `01`
module script, then `02`, `03`, `04`, `05` as classic scripts. Classic
scripts run during parsing in order; the `01` module script is deferred and
runs after parsing — so `00` and `02`–`05` execute *before* the React app
mounts. `01` renders with `createRoot(document.getElementById("root")).render(...)`
at `01:17764` (line shifted slightly by the split edits).

### 1.3 Why `01` is 17,764 lines

`01-react-dashboard-app.js` is a **Vite-bundled, minified React app** — React
itself is inlined inside it (the file opens with Vite's module-preload
runtime). The app's own code is the tail end; variable names are minified
(`y1`, `Yp`, `yn`, …), so this document refers to functions by their
minified names and line numbers. After the split (§8) the file contains **no
direct `fetch('/api…')` calls at all** — the only `fetch(` left in it is the
module-preload one at `01:23`; every server call goes through
`window.__proxApi` (00).

---

## 2. Section by section

> Note on line numbers: after the split (§8), `03` shrank by ~84 lines
> (the token/`api()` block moved to `00`), so its function line numbers
> below are the pre-split ones, shifted down by roughly 60–80 lines in the
> current file — e.g. `sendSimPingWithAck` is now at `03:781` (was `03:839`),
> `proxOpenBulkConnectModal` at `03:1076` (was `03:1144`), `processBulk` at
> `03:1278` (was `03:1350`). Function names and behaviour are unchanged.

### 2.1 Home — Saved Accounts (`/`)

- **What it does:** lists saved Firebase databases ("Saved Accounts"),
  with search, tabs, "⚡ Bulk", "☁️ Cloud" and "+ New Account" buttons, and
  a "Connect All" action that opens `/all`.
- **Code:** React component `s1` (`01:14062`). Accounts are read/written
  with `Yp()` / `nh()` (`01:13242` / `01:13251`), which use
  `localStorage["flixy_accounts"]`.
- **Add-account flow:** `window.proxOpenBulkConnectModal`
  (`03:1144`, `processBulk` at `03:1350`) — paste Firebase URLs + a key,
  "Test & Scan URLs" (server probe), then "Save & Connect All" saves to
  `localStorage` and navigates to `/all`.
- **Backend calls from this view:**
  - `GET /api/firebase/bootstrap` (`01:14073`, `01:17697`) — hydrate saved
    accounts from the server (see the no-auth quirk in §5.3).
  - `GET /api/v3/accounts/favorites` (`01:13983`) and
    `POST /api/v3/accounts/favorites/toggle` (`01:13972`) — starred accounts.
  - Server sync of the saved list is done by `04` (see §2.6).

### 2.2 Devices — `/all` and sub-views

- **What it does:** device grid (all / online / offline / starred), Bank
  SMS, Cards, UPI, SMS feed, Providers, All Numbers, Ping. Cards show
  device name, SIM slots, online state, latest SMS.
- **Code:** the same React app; the data loader reads Firebase **directly
  from the browser** with `yn()` (`01:13257`) — see §2.6. Live updates also
  try `GET /api/v3/fleet/delta?since=…&limit=50` (`01:16604`) and fall back
  to re-reading Firebase.
- **Backend calls:** `GET /api/v3/fleet/delta`, `GET /api/v3/providers/blocked`
  (`01:16480`), `POST /api/v3/providers/blocked` (`01:15910`, block a sender),
  `POST /api/telegram/sms` (`01:16429`, forward a matching SMS to Telegram).

### 2.3 SMS feed, filters, OTP extractor

- **What it does:** SMS list per device, filterable by provider (sender) or
  by keyword; an OTP view listing only OTP messages with copy buttons.
- **Code:** `03` — `mountFilter()` / `applyFilter()` (`03:154` / `03:185`)
  filter the already-rendered DOM cards client-side; `window.__proxGetDeviceNumbers`
  / `__proxGetVerifiedNumbers` (`03:491-492`) expose extracted numbers to
  the checker.
- **Data:** SMS bodies come from direct Firebase reads
  (`yn(url, key, "messages/<device-id>", …)` at `01:15349-15403`,
  `01:16386`). The OTP overlay additionally calls
  `GET /api/all-sms?otp_only=true&limit=50&per_device_limit=50&hide_ping=true`
  (`01:14038`).
- **Backend calls:** `GET /api/all-sms`, `GET /api/all-numbers`
  (server-side equivalents of the same data).

### 2.4 Number Checker (overlay — the "⌕ Checker" button)

- **What it does:** three tabs — **Manual Check** (type a number, tap a
  service tile), **Auto Check** (check one service on every connected
  device's SIMs), **Service Check** (pick number + service, run once).
  Verdicts: `ACTIVE` = already used / registered, `EMPTY` = fresh.
  Results are saved locally and on the server so repeat checks are instant.
- **Code:** entirely `02-checker-engine.js`. See §4 for the full trace.
- **Backend calls:** `GET /api/nex/platforms`, `GET /api/services`,
  `POST /api/check`, `GET /api/checker/saved`.

### 2.5 Ping / Verify (SIM check)

- **What it does:** sends a verification SMS from a device's SIM 1 and SIM 2
  (via the phone's `webhookEvent/sendSms` node) and waits for the phone to
  mark it sent, to learn which number lives on which SIM.
- **Code:** `03` — `sendSimPingWithAck()` (`03:839`) and
  `window.proxOpenPingDiscovery` (`03:873`).
- **Backend calls:** direct Firebase `PUT`/`GET` to
  `{firebase-url}/clients/<device>/webhookEvent/sendSms.json?auth=<key>`
  (`03:839`, `03:855`, `03:1089`, `03:1121`); server bookkeeping via
  `POST /api/devices/ping-dispatched` (`03:963`),
  `GET /api/devices/verified-numbers` (`03:974`) and
  `POST /api/devices/verified-numbers/sync` (`01:16792`).

### 2.6 Firebase — the two halves (see §5 for the full story)

- **Browser half:** the dashboard reads/writes Firebase **directly** with
  `yn()` / `Zp()` / `Gp()` (`01:13257-13330`): plain REST calls to
  `{url}/{node}.json?auth={key}` for nodes `clients`, `users`, `devices`,
  `All_User`, `messages/<device-id>`. 7.5 s timeout; on 401/403 it retries
  once without the key (for public databases).
- **Server half:** `04-firebase-backend-sync.js` listens for the
  `prox:firebase-accounts-updated` event and `PUT`s the list to
  `/api/firebase/accounts/sync` (falling back to
  `POST /api/v1/accounts/bulk`); favourites go to
  `PUT /api/firebase/favorites/sync`. The server worker then polls those
  databases itself.
- **Other Firebase endpoints used:** `POST /api/v1/firebase/probe`
  (`03:1306`, "Test & Scan"), `POST /api/v1/firebase/upload` (`03:1506`,
  Cloud JSON upload), `POST /api/firebase/accounts` (server-side register),
  `GET /api/firebase/worker-status`, `POST /api/firebase/poll-now`.

### 2.7 Telegram

- **What it does:** forwards matching SMS to Telegram and manages the
  provider list the bot watches.
- **Code:** `01:16429` (`POST /api/telegram/sms` on a matching incoming SMS);
  `03:256`, `03:259`, `03:330` via the `api()` wrapper —
  `PUT telegram/providers`, `POST telegram/sms`, `POST telegram/providers/discover`.
- **Backend calls:** `POST /api/telegram/sms`, `GET/PUT /api/telegram/providers`,
  `POST /api/telegram/providers/discover`, `GET /api/telegram/status`,
  `POST /api/telegram/test`.

### 2.8 Settings / Analytics / charts

- **Not in the kept UI.** Settings, Analytics, charts, donuts and the
  "Command Center" sidebar belong to `frontend/dashboard_v3.html` (the
  retired `/v3` UI). The kept `dashboard.html` has no Settings or Analytics
  pages; its only settings-like bits are local toggles (theme, OTP sound,
  auto-copy OTP) stored in `localStorage` (`prox_theme_mode`,
  `prox_otp_sound`, `prox_auto_copy_otp`).

### 2.9 Modals

- `modal(title)` (`03:118`) builds generic dialogs. The Bulk Connect modal
  (`03:1144`), the Ping modal (`03:873`), the OTP overlay (`01:14030`) and
  the checker overlay (`dashboard.modular.html:19-21`, `02`) are all plain
  DOM, not React.

---

## 3. Standalone in Chrome — what works with NO backend

The user opened `dashboard.html` directly in Chrome with no server running.
Precise answer per section. (File is fully self-contained: all CSS/JS are
inlined by the build, so the page renders. Only Google Fonts needs the
internet, and it degrades to a system font.)

| Section | No backend | Why |
|---|---|---|
| Page renders, layout, buttons | ✅ works | All markup/CSS/JS inline; React mounts from the inline module script. |
| Home / Saved Accounts list | ✅ works | Read from `localStorage["flixy_accounts"]`. Empty state + "Add a Firebase account" button also work. |
| Add Firebase account (save) | ✅ works | Saves to `localStorage`, dispatches the sync event. |
| "Test & Scan URLs" | ❌ fails | Needs `POST /api/v1/firebase/probe` → fetch fails → "Scan error". |
| Devices / SMS / OTP from Firebase | ✅ works **if** the Firebase DB is publicly readable (or the saved key is valid) | Browser reads Firebase **directly** via `yn()` — absolute `https://…firebaseio.com` REST calls, which do not touch the local server. Firebase sends `Access-Control-Allow-Origin: *`, so this works even from a `file://` page. |
| Devices / SMS if Firebase is locked | ❌ fails | `yn()` throws `PERMISSION_DENIED` (or 401/403); the panel shows an error. Its own error text says: "Make sure the app is hosted on a server (not opened as a local file)" (`01:13297`). |
| Number Checker — service tiles | ✅ render | Tiles are rendered synchronously from a built-in 25-service list (`02:13`); no server needed to *see* them. |
| Number Checker — run a check | ❌ fails | Every check is `POST /api/check` → fetch fails → "Check failed / API error: Failed to fetch". Auto Check can still *scan* devices from Firebase, but every per-SIM check fails the same way. |
| Number Checker — saved results | ✅ works | Previously saved verdicts come from `localStorage["prox_checker_saved_v2"]`. |
| Offline telecom (operator/circle) | ✅ works | `05` embeds the whole HLR prefix map (`window.proxLookupOperatorCircle`, `05:4`); pure local lookup, no network at all. |
| OTP copy / SMS filters | ✅ works | Pure DOM + `localStorage` work. |
| Token prompt | ⚠️ never appears | The prompt only triggers on an HTTP **401** (in `00-api-client.js` `api()`). With no server, `fetch` throws a network error instead of returning 401, so no prompt is shown. |
| Live stats, server SMS, fleet delta | ❌ fail | `/api/stats`, `/api/all-sms`, `/api/v3/fleet/delta` need the server. Calls fail silently (`catch {}`) or show an error line. |
| Telegram | ❌ dead | All Telegram actions are server endpoints. |
| Ping / Verify | ⚠️ half | The Firebase `sendSms` write/read works standalone (direct Firebase REST); the server bookkeeping (`/api/devices/ping-dispatched`, `/api/devices/verified-numbers`) fails silently. |

**Bottom line for the user's question:** opening the file in Chrome shows
the whole UI and even live Firebase data (because the browser talks to
Firebase directly), but the checker cannot check anything and nothing
server-side works — the checker, the stats, the server SMS feed and Telegram
all need the backend running.

---

## 4. The checker, end to end — and the "Loading…" dropdown

### 4.1 The kept UI (`dashboard.html`) has no dropdowns

The checker overlay uses **tile grids**, not `<select>` dropdowns
(`dashboard.modular.html:40,49`). Tiles are rendered synchronously at
script load from a built-in list of 25 labels (`02:13`, `02:167-169`), so
they appear even with no backend and no token.

### 4.2 `loadApiServices()` — the service-list refresh (`02:204-258`)

1. `GET /api/nex/platforms` with the dashboard token
   (`_proxAuthHdr`, `02:2`). Returns 25 platforms with `status`
   (`active` / `needs_setup`) and `setup_hint`. Tiles get tooltips
   ("live now" / "needs setup").
2. If that fails (no token → 401, no server → network error), fall back to
   public `GET /api/services` (no auth needed, `backend/app.py:515`).
3. If **both** fail: a note is shown in `#ck-manual-msg` ("Service list
   could not be loaded … Showing the built-in list") and the Auto tab gets
   a **retry button** instead of staying on "Loading services…"
   (`02:224-241`). The built-in tiles are never removed.
4. On success the grids are rebuilt from the server labels and
   `renderAutoServicePicker()` repopulates the Auto tab.

**Consequence:** in the kept UI the service list can never get stuck on
"Loading…". Worst case it shows the built-in 25 tiles plus a note.

### 4.3 Running a check

- Manual / Service tab: `startServiceLoading()` (`02:93`) validates a
  10-digit number, shows the loading card, then
  `POST /api/check {service, number}` (`backend/app.py:524`). Verdict
  `ACTIVE` → "ALREADY USED", `EMPTY` → "NEW FRESH" (`02:183-196`).
  Results are saved to `localStorage["prox_checker_saved_v2"]` and the
  server (`GET /api/checker/saved` hydrates them on open, `02:61-92`).
- Auto tab: `scanFirebaseDevices()` (`02:394`) reads the saved Firebase
  accounts **directly from the browser** (nodes `clients` / `users` /
  `devices` / `All_User`, `02:394-470`), builds a dual-SIM target list
  (SIM 0 + SIM 1 per device), then `runAutoChecks()` posts
  `POST /api/check` per SIM with concurrency
  `min(live NexChecker platforms, 8)` (`02:472-560`). Already-saved SIMs
  are skipped; an SMS-inbox pre-check marks a SIM USED instantly if the
  device already has an SMS from that service (`02:330-352`).

### 4.4 Where the stuck "Loading…" dropdown actually comes from

The browser inspection saw stuck SERVICE dropdowns — but those are the
**retired `/v3` UI** (`frontend/dashboard_v3.html`), not this file:

- `dashboard_v3.html:705,711` — the dropdowns are hardcoded as
  `<select …><option>Loading…</option></select>`.
- `loadServices()` (`dashboard_v3.html:1931-1940`) fills them from
  `api('/api/services')` — and its `catch {}` is **empty**. Any failure
  (network error, 401, anything) is swallowed, the options are never
  replaced, and the dropdown stays on "Loading…" forever with no error
  message in the dropdown itself.
- The v3 `api()` helper (`dashboard_v3.html:1020-1045`) throws on any
  non-OK response; on 401 it shows a transient toast (throttled to one
  per 6 s) and highlights the token field — but `loadServices()` still
  swallows the error, and it only runs once at startup
  (`dashboard_v3.html:1006`), so there is no retry.

So: **kept UI = tiles that always render; v3 = dropdowns that stick on
"Loading…" whenever the one service-list call fails.** The two must not be
confused when debugging the checker.

---

## 5. Firebase account flow — browser vs server

There are **two separate places** an account can live, and they do not
automatically agree.

### 5.1 Browser-side (what the user sees)

1. "Add a Firebase account" → Bulk Connect modal (`03:1076`).
2. `processBulk()` (`03:1278`) merges the URLs into
   `localStorage["flixy_accounts"]` and dispatches
   `prox:firebase-accounts-updated`.
3. The React app reads Firebase **directly** (`yn()`, `01:13257`):
   `GET {url}/{node}.json?auth={key}` — no backend involved. That is why
   the home page can show "1 account" and `/all` can show live devices
   while the server knows nothing.

### 5.2 Server-side (what `/api/health` counts)

The server worker only knows accounts stored in its SQLite
`firebase_accounts` table. Three ways they get there:

- `PUT /api/firebase/accounts/sync` (`backend/app.py:783`) — called by
  `04` whenever the browser list changes.
- `POST /api/v1/accounts/bulk` (`backend/app.py:3449`) — called
  fire-and-forget by the Bulk modal (`03:1308`, wrapped in `catch {}`),
  and as 04's fallback.
- `POST /api/firebase/accounts` (`backend/app.py:764`) — the v3 form's
  route; also the single-account register.

`/api/health`'s `registered_accounts` counts **only that server table**.

### 5.3 Why health can show 0 while the browser shows the account

- The browser list and the server table are synced **best-effort**: 04's
  sync is a fire-and-forget `fetch` with `catch {}` — if the server is
  down, unreachable, or returns an error, the browser never notices and
  keeps showing the account.
- The Bulk modal's direct `POST /api/v1/accounts/bulk` is likewise
  fire-and-forget (`03:1308`, `catch {}`).
- The reverse direction is also broken by design: on load, the app calls
  `GET /api/firebase/bootstrap` (`01:14073`, `01:17697`) to hydrate
  `localStorage` from the server — **but it sends no Authorization
  header**, while the endpoint requires the dashboard token
  (`backend/app.py:2351`). It therefore always gets 401, `r.ok` is false,
  and the code silently does nothing. Server → browser hydration never
  happens in the current code.
- **Live failure seen:** the v3 form's server-side add failed twice with
  "Internal server error". The endpoint itself is fine — a local test of
  `POST /api/firebase/accounts` with a test token returned 200
  `{"ok":true,"registered":true,…}`. The prime suspect on Render is the
  encryption key: `_fernet()` (`backend/app.py:730-745`) raises
  `RuntimeError` (→ HTTP 500) when the `PROX_CREDENTIAL_ENCRYPTION_KEY`
  env var is set but is **not a valid Fernet key**; when it is unset it
  generates/loads a local `.prox_credential.key` file instead. Render's
  generated value is the thing to check/replace with a real
  `Fernet.generate_key()` value.

### 5.4 What the user must do for the account to be "really" connected

The account has to exist in **both** places: in the browser (so the UI
shows data) **and** in the server table (so the worker polls it, Telegram
forwarding works, and `registered_accounts` becomes 1). If the server
register keeps 500-ing, fix the Fernet key first, then re-save the account.

---

## 6. Auth / token handling

- **Where the token lives:** `localStorage`, under **two** keys that are
  always written together: `prox_dashboard_token` and `prox_v3_tok`.
- **Who writes it:** `promptDashboardToken()` — `window.prompt`, then
  immediate verification, then save. `dashboardToken(forcePrompt)` reads it,
  prompting only when forced. Both now live in `00-api-client.js`
  (moved verbatim from `03:61-94`); `03` keeps 1-line delegates (`03:4-10`).
- **Verification:** `verifyDashboardToken()` (also in 00) — `GET /api/stats`
  with `Authorization: Bearer <token>`; 200 = good, anything else = bad.
  A bad token is **deleted again** so a stale token never lingers, and a
  toast says so ("Dashboard token accepted ✓" green /
  "Token not accepted…" red, `proxToast`, also in 00). No page reload.
- **How calls attach it:** `authHeaders(extra)` in 00 (the old
  `_proxAuthHdr`, previously at `02:2`, `03:2`, `04:2`) — returns the extra
  headers plus `Authorization: Bearer <token>` when a token exists. The
  `api()` wrapper (also in 00, moved from `03:95-117`) tries three URL shapes
  for each call (`/api/<path>`, `<page>/api/<path>`,
  `<directory>api/<path>`), and on **401** prompts once, verifies, and
  retries the same call.
- **Without a token:** protected endpoints return 401 (`/api/stats`,
  `/api/check`, `/api/nex/platforms`, …). Public endpoints still answer:
  `/api/health`, `/api/services`, `/api/checker/saved`, `/api/me`.
  Firebase direct reads do not use the dashboard token at all — they use
  the Firebase auth key saved per account.
- **On the live site** the token is required because the server was started
  with `DASHBOARD_TOKEN` set (`dashboard_auth_configured: true` in
  `/api/health`); with no token configured the server would answer 503 on
  protected routes instead.

---

## 7. Entry points — what to read to change the dashboard

| To change… | Read this first |
|---|---|
| Page layout / checker overlay markup | `frontend/src/dashboard.modular.html` |
| Any server call the UI makes | `frontend/assets/js/00-api-client.js` — `window.__proxApi` (§8); one named function per endpoint |
| What each backend route does / needs | `backend/API.md` (method, path, auth, purpose per route) |
| Any UI behaviour (devices, SMS, accounts) | `frontend/assets/js/01-react-dashboard-app.js` — `s1` (`01:14062`), `parseProxUrlRoute` (`01:17580`), `yn`/`Zp`/`Gp` (`01:13257-13265`, now thin delegates to 00) |
| Checker (tiles, check flow, auto check) | `frontend/assets/js/02-checker-engine.js` — `loadApiServices` (`02:204`), `startServiceLoading` (`02:93`), `scanFirebaseDevices` / `runAutoChecks` |
| SMS filters, Ping, token prompt, Bulk Connect | `frontend/assets/js/03-sms-numbers-ping-modal.js` — `api` / `dashboardToken` / `proxToast` (now thin delegates to 00, `03:4-10`), `proxOpenBulkConnectModal` (`03:1144`) |
| Server sync of accounts | `frontend/assets/js/04-firebase-backend-sync.js` (whole file, 67 lines) |
| Offline operator/circle lookup | `frontend/assets/js/05-hlr-telecom-offline.js` (`window.proxLookupOperatorCircle`, `05:4`) |
| How the built file is made | `scripts/build_frontend.py` (whole file, 54 lines) |
| Any backend endpoint the UI calls | `backend/app.py` route table (§2) — `/api/services` (`:515`), `/api/check` (`:524`), `/api/nex/*` (`:616-644`), `/api/firebase/*` (`:764-836`, `:2351`), `/api/stats` (`:1566`), `/api/all-sms` (`:3131`), `/api/all-numbers` (`:2956`), `/api/v1/*` (`:2919-3963`) |
| Styles | `frontend/assets/css/01-tailwind-core.css`, `02-checker-panel.css`, `03-modals-and-filters.css` |

**Rule of the build:** never edit `frontend/dashboard.html` by hand — it is
regenerated. Edit a source file, run `scripts/build_frontend.py`, and the
built file follows.

---

## 8. The frontend/backend split (implemented 2026-11-28)

The user asked to "break the code" like a developer would organise it: pure
frontend on one side, backend on the other, with one API-client module
between them. Nothing was rewritten — every call was moved, not remade.

### 8.1 New file layout

```
frontend/
  src/dashboard.modular.html        HTML shell only (+ script tags, 00 first)
  assets/css/01-03.css              unchanged
  assets/js/
    00-api-client.js                NEW — the single place for ALL server comms
    01-react-dashboard-app.js       UI logic only (was: UI + 11 direct fetches)
    02-checker-engine.js            UI logic only (was: UI + 7 direct fetches)
    03-sms-numbers-ping-modal.js    UI logic only (was: UI + token/api + 9 fetches)
    04-firebase-backend-sync.js     UI/event logic only (was: + 3 direct fetches)
    05-hlr-telecom-offline.js       unchanged (never had a fetch)
  dashboard.html                    rebuilt by scripts/build_frontend.py
backend/
  app.py                            the only backend — unchanged by the split
  API.md                            NEW — every route the frontend uses
  nexchecker/                       unchanged
scripts/build_frontend.py           includes 00-api-client.js FIRST
```

### 8.2 What `00-api-client.js` owns (`window.__proxApi`)

- **Token:** `getToken` / `setToken` / `clearToken` / `dashboardToken` /
  `verifyDashboardToken` / `promptDashboardToken` / `proxToast` — moved
  verbatim from `03` (`dashboardToken` `03:61`, `proxToast` `03:68`,
  `verifyDashboardToken` `03:76`, `promptDashboardToken` `03:85`).
- **Auth header:** `authHeaders()` — the old `_proxAuthHdr` from 02/03/04,
  in one place. The stored token always wins over a passed Authorization.
- **Generic wrapper:** `api(path, init, _retried)` — moved verbatim from 03
  (`03:95`): tries `/api/`, page-relative and directory-relative URLs;
  on 401 prompts once, verifies, retries.
- **Low level:** `raw()` (fetch + token merged under caller headers) and
  `rawNoAuth()` (plain fetch, exactly as given).
- **One named function per endpoint** (all return the raw Response, exactly
  like `fetch`): `getHealth`, `getServices`, `nexPlatforms`, `checkNumber`,
  `bulkCheck`, `nexCheck`, `nexCheckAll`, `getCheckerSaved`, `getStats`,
  `getAllSmsOtp`, `getAllSms`, `getAllNumbers`, `listFavorites`,
  `toggleFavorite`, `getBlockedProviders`, `blockProvider`, `getFleetDelta`,
  `sendTelegramSms`, `getTelegramStatus`, `getVerifiedNumbers`,
  `syncVerifiedNumbers`, `pingDispatched`, `bootstrapFirebaseAccounts`,
  `listFirebaseAccounts`, `registerFirebaseAccount`, `syncFirebaseAccounts`,
  `syncFavorites`, `workerStatus`, `probeFirebase`, `bulkAccounts`,
  `uploadFirebase`.
- **Firebase REST** (browser talks to Firebase directly): `firebaseGet` /
  `firebasePut` / `firebaseDelete` — moved verbatim from 01's `yn` / `Zp` /
  `Gp` (`01:13257-13330`); `firebaseFetch` — moved verbatim from 02's
  `scanFirebaseDevices` 401/403 retry; `firebaseGetUrl` / `firebasePutUrl`
  — the plain Ping/sendSms fetches from 03.

### 8.3 What moved where (per file)

| File | Before | After |
|---|---|---|
| 01 | 11 direct `fetch('/api…')` + `yn`/`Zp`/`Gp` bodies | Named client calls (`toggleFavorite`, `listFavorites`, `getAllSmsOtp`, `getBlockedProviders`, `blockProvider`, `getFleetDelta`, `sendTelegramSms`, `syncVerifiedNumbers`, `bootstrapFirebaseAccounts` x2); `yn`/`Zp`/`Gp` are 3-line delegates to 00 |
| 02 | `_proxAuthHdr` def + 7 direct fetches | `_proxAuthHdr` deleted; named calls (`getCheckerSaved`, `checkNumber` x2, `nexPlatforms`, `getServices`, `firebaseFetch`) |
| 03 | `_proxAuthHdr`, `apiCandidates`, `dashboardToken`, `proxToast`, `verifyDashboardToken`, `promptDashboardToken`, `api` bodies + 9 direct fetches | All seven are 1-line delegates to `__proxApi` (`03:4-10`); fetches replaced by named calls (`firebasePutUrl`, `firebaseGetUrl`, `pingDispatched`, `getVerifiedNumbers`, `probeFirebase`, `bulkAccounts`, `uploadFirebase`); the 4 remaining `_proxAuthHdr(…)` expressions only build header objects passed into `api()` — they are the delegate, not a fetch |
| 04 | `getAuthToken`, `_proxAuthHdr`, 3 direct fetches | Both helpers deleted; `syncAccounts`/`syncFavorites` keep their normalize/event logic and delegate the network to 00 |
| 05 | — | unchanged |

### 8.4 Behaviour preserved — including the quirks

The split is a move, not a rewrite. Three no-auth quirks were preserved
exactly (documented in `00-api-client.js` and `backend/API.md`, marked
QUIRK — do not "fix" them silently, they are behaviour changes):
1. `GET /api/firebase/bootstrap` is sent with **no auth header** although the
   endpoint requires the token — it always 401s and hydration silently does
   nothing.
2. `POST /api/devices/verified-numbers/sync` is sent with **no auth headers**.
3. `POST /api/telegram/sms` reads **only** `prox_dashboard_token`, not
   `prox_v3_tok`.
Also preserved: `checkNumber()` only includes `force` when the caller passes
it (manual tab sends no `force`; auto checker sends `force:true/false`);
`bulkAccounts()` accepts the modal's 6 s AbortSignal; `firebaseGet()` keeps
yn's 7.5 s timeout, no-key retry and PERMISSION_DENIED wording; the 02
`firebaseFetch()` retry keeps the same headers on the retried request (only
the `?auth=` query param is stripped), while 01's `firebaseGet()` retry
strips both.

### 8.5 Verification (local only, 2026-11-28)

- Baseline first: `scripts/build_frontend.py` on unchanged sources rebuilt
  `dashboard.html` **byte-identical** (md5 `67a13a13586c8cd0d42a3f6a784180b0`).
- After the split: `node --check` passes on all six JS files (00–05);
  `python3 -m py_compile backend/app.py` passes.
- Grep proof: **zero** `fetch('/api` in 01–05 (the only `fetch(` left in 01
  is the Vite module-preload one at `01:23`). The built `dashboard.html`
  contains exactly 5 `fetch('/api…` lines, all inside the bundled 00 section
  (lines 4079–4700); the built file contains no Python code.
- Local server (test copy in `/tmp`, test token, test DB, stopped after):
  `PYTHONPATH=backend DASHBOARD_TOKEN=test-token-123 uvicorn backend.app:app
  --port 8767` → `/` 200 (1,431,376 bytes, 42 `__proxApi` occurrences),
  `/api/health` ok with `nexchecker: {active_platforms: 1, total_platforms: 25}`,
  `/api/services` 25 services, `/api/nex/platforms` 200 with token / 401
  without, `/api/stats` 401 without token, `/v3` 302 → `/`. No live check
  with a real number was run.
- **Launch note:** `app.py` does a plain `from nexchecker import …` with no
  `sys.path` handling, so the server must be started with
  `PYTHONPATH=backend` (or from inside `backend/`). Without it the NexChecker
  engines fail to import, the checker degrades to 0/25 platforms and
  `/api/services` returns empty — the app itself still starts. This is
  pre-existing, not caused by the split.
- **Pre-existing finding (not caused by the split):** the clean copy contains
  a runtime `backend/checker_cache.db` (created by an earlier local test run)
  holding 1 registered Firebase account; the local test worker tried to poll
  it and logged `firebase.poll_error … InvalidURL` (malformed stored URL,
  port `':1]'`). That DB file was excluded from the GitHub push (`.gitignore`
  `*.db`) but still sits in the working copy; it should be deleted or
  regenerated, and the stored account re-registered cleanly.

### 8.6 Standalone in Chrome — unchanged by the split

§3's answer still holds exactly: opening the built `dashboard.html` in
Chrome with no backend shows the whole UI and even live Firebase data
(browser → Firebase direct REST, now via `00.firebaseGet` etc.), but the
checker cannot check anything and nothing server-side works. The split
changes *where* the calls live, not what happens without a server.
