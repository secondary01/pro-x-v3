# PRO X v3 — Clean Copy Notes

This is a **cleaned, rearranged copy** of the original zip. The raw original is
kept untouched at `../pro-x-v3/` — do not edit that folder; it is the reference.

**What this copy is:** same app, same behaviour, files put where they belong.
**What it is not:** it has NOT been run, tested, deployed, or verified live.
Every path fix below is a reasoned edit, not a tested one. Run
`backend/ops/run_all_checks.sh` and `scripts/build_frontend.py` yourself
before trusting it, and re-check the items flagged "UNTESTED" in
`../DEEP_ANALYSIS.md`.

## Layout

```
pro-x-v3-clean/
  README.md, .env.example, requirements.txt, render.yaml, docker-compose.yml
  Dockerfile, render_start.sh, .gitignore, .dockerignore
  CLEAN_NOTES.md                  (this file)
  backend/
    app.py                        (entry point; run `uvicorn app:app` from here)
    telegram_control.py, telegram_control_bot.py
    telecom_intelligence.py       (only copy — see below)
    run_linux_mac.sh, run_windows.bat, run_background_24x7.sh
    prox_core_unused/             (dead modular files, kept for reference)
      config.py, database.py, models.py, security.py, otp_extractor.py
    ops/                          (tests + tools)
      test_*.py, backup_sqlite.py, restore_sqlite.py,
      smoke_test.py, healthcheck.py, requirements-check.py,
      run_all_checks.sh
  frontend/
    dashboard.html                (built bundle — default for /{account})
    dashboard_v3.html             (served at / and /v3 — the default UI)
    dashboard_v2.html             (served at /v2)
    api-check.html, api-docs.html
    src/dashboard.modular.html    (template for dashboard.html)
    assets/css/01-tailwind-core.css, 02-checker-panel.css, 03-modals-and-filters.css
    assets/js/01-react-dashboard-app.js, 02-checker-engine.js,
              03-sms-numbers-ping-modal.js, 04-firebase-backend-sync.js,
              05-hlr-telecom-offline.js
  scripts/build_frontend.py       (rebuilds frontend/dashboard.html)
  docs/                           (original docs, unchanged)
    ARCHITECTURE.md, CHANGELOG_V3.md, BUGFIX_REPORT_V3.md,
    TELEGRAM_CONTROL_RELEASE_NOTES.md
```

## Removed / excluded (with reason)

- `telecom_engine.py` — **removed**. Byte-identical to `telecom_intelligence.py`
  (same MD5 `ed5131db913dfd4f26004ac0c140a546`, 16,585 lines, 1,526,146 bytes).
  Nothing in the code imports `telecom_engine`; only `telecom_intelligence`
  is imported (in `app.py`, lazily). Kept the `telecom_intelligence.py` name
  because that is the one the code actually uses.
- `.prox_credential.key` — **NOT copied, deliberately**. It is a Fernet
  encryption key for stored Firebase credentials. Never copy a key file into
  a new tree by hand. On first run the app generates one at
  `backend/.prox_credential.key` if `PROX_CREDENTIAL_ENCRYPTION_KEY` is not
  set — but a newly generated key cannot decrypt credentials encrypted with
  the old key. If you move an existing deployment, copy the key yourself,
  securely, or set `PROX_CREDENTIAL_ENCRYPTION_KEY` to the original key
  value in the environment instead.
- `firebase_accounts_backup.json` — **not copied**. It only contained
  `{"accounts": []}` (20 bytes) and is listed in `.gitignore`. The app
  regenerates it from the SQLite `firebase_accounts` table.

## Moved (behaviour unchanged)

- All Python backend files → `backend/`; `app.py` is still run as
  `uvicorn app:app` with the working directory `backend/`.
- All HTML/CSS/JS → `frontend/`; the built bundle `dashboard.html` and the
  two older dashboards stay at `frontend/` root because `app.py` serves
  them from `FRONTEND_DIR` by filename.
- The 01–05 CSS/JS modules → `frontend/assets/css|js/`; they are the
  source modules for `dashboard.html` (see `scripts/build_frontend.py`).
- Tests and tools → `backend/ops/`; the unused modular Python files →
  `backend/prox_core_unused/` (see that folder's README).
- Docs → `docs/`; their contents are unchanged, including stale paths
  (they still describe `backend/`, `frontend/`, `scripts/`, `ops/` layouts
  that never existed in the zip — see `../DEEP_ANALYSIS.md`).

## Path fixes applied (clean copy only)

1. `backend/app.py` — `_SAFE_FLAT_ASSETS` serving in `spa_account_root`
   now also checks `frontend/assets/css/<name>` and
   `frontend/assets/js/<name>`, not only `frontend/<name>`. Everything
   else in `app.py` is byte-identical to the original: its
   `_FRONTEND_CANDIDATES` (`_HERE`, `_HERE/frontend`, `_HERE.parent/frontend`)
   already resolves to `../frontend` when run from `backend/`, and its
   default DB path is now `backend/checker_cache.db` (was the flat dir).
   UNTESTED — not run.
2. `frontend/src/dashboard.modular.html` — asset references changed from
   `./01-…` to `../assets/css/…` / `../assets/js/…`.
3. `scripts/build_frontend.py` — template/output/assets paths rewritten
   for the new layout (`frontend/src/…`, `frontend/assets/…`,
   `frontend/dashboard.html`). Logic unchanged. UNTESTED — not run; do not
   trust `frontend/dashboard.html` until you rebuild it and diff it
   against the original bundle.
4. `Dockerfile` — copies `backend/` and `frontend/` separately and runs
   from `/app/backend`, so `uvicorn app:app` still works. `COPY . .`
   removed (it would have copied the whole tree, including any key/DB).
5. `render_start.sh` (project root) — now `cd backend` before
   `exec uvicorn app:app …`. `render.yaml` itself is unchanged.
6. `backend/ops/run_all_checks.sh` — paths rewritten for
   `backend/` / project root / `frontend/`; the weak Node check is left
   exactly as weak as it was (see report).
7. `backend/ops/test_*.py` — `sys.path` / `ROOT` fixes so the tests find
   `backend/app.py` and `frontend/dashboard.html` from `backend/ops/`:
   `test_otp.py` and `test_v3_production.py` insert `backend/` on
   `sys.path` before importing `app`; `test_telegram_control_bot.py`
   uses `parents[1]` (`backend/`) as ROOT;
   `test_frontend_integrations.py` uses `parents[2]/frontend` as ROOT.
   UNTESTED — tests were not run.
8. `backend/run_linux_mac.sh`, `backend/run_windows.bat` — the
   "Set DASHBOARD_TOKEN in backend/.env" message now says ".env
   (project root)", because `.env.example` lives at the project root.

## Deliberately NOT changed (left as-is, flagged in the report)

- `app.py` was **not** refactored to use `config.py` / `database.py` /
  `models.py` / `security.py` / `otp_extractor.py`. Those files duplicate
  code that `app.py` already inlines, but rewiring a 6,518-line monolith
  onto them is a large, risky refactor that cannot be verified without
  running the app. They are parked in `backend/prox_core_unused/`.
- No route, table, model, OTP pattern, checker, Firebase, Telegram or
  HLR logic was changed. No feature was added or removed.
- The docs in `docs/` were not rewritten; they still contain stale
  line/route counts and paths that do not match the code.
- The security issues found in the analysis were **not** fixed here
  (open-by-default auth when `DASHBOARD_TOKEN` is unset, token in
  `?key=`, unauthenticated `/api/me`, `/api/services`,
  `/api/checker/saved`, `/api/telecom/lookup`, plaintext Firebase keys
  from `/api/firebase/bootstrap`, full SMS export, webhooks posting
  full SMS bodies). Fixing those changes behaviour and needs your
  decision — see `../DEEP_ANALYSIS.md`.

## What you still need to run it

Set these in `.env` (copy `.env.example` → `.env`) or in Render
environment variables — none of them are in this copy:

- **Required:** `DASHBOARD_TOKEN` (generate with
  `python -c "import secrets; print(secrets.token_hex(32))"`).
  Without it, protected routes are open — see the report.
- **Required for the checker:** `SPEEDZ_API_KEYS` (upstream checker API,
  base URL default `https://tubesave.in`).
- **Recommended:** `PROX_CREDENTIAL_ENCRYPTION_KEY` (a Fernet key;
  generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).
  Without it the app auto-generates and stores a key file — see above.
- **For Telegram:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS`,
  `TELEGRAM_CONTROL_CHAT_IDS`; optional `TELEGRAM_SENDER_FILTERS`.
- **For Firebase:** accounts are added from the dashboard (they are
  stored encrypted in SQLite) — no Firebase URL/key belongs in `.env`.
- **Optional:** `FIREBASE_POLL_SECONDS` (default 20),
  `SMS_RETENTION_DAYS` (default 30), `RATE_LIMIT_PER_MIN` (default 360),
  `CHECKER_DB_PATH`, `WORKER_LOCK_PATH`, `ALLOWED_ORIGINS`, `HOST`,
  `PORT`, `LOG_LEVEL`, `ENVIRONMENT`, `APP_ROOT_PATH`,
  `RENDER_EXTERNAL_URL` / `PUBLIC_BASE_URL`, `MIN_SECONDS_BETWEEN_CHECKS`,
  `API_TIMEOUT`.

Then: `pip install -r requirements.txt`, then either
`sh render_start.sh` (Render) or `cd backend && uvicorn app:app --host 127.0.0.1 --port 8000 --workers 1`.
First run `sh backend/ops/run_all_checks.sh` — and read the report
before deploying, especially the security notes.
