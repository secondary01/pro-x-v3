# PRO X PANEL — V12 Modular Developer Architecture

## 1. Directory Structure

```text
PRO_X_BERLIN_ARCHITECT_V12/
├── ARCHITECTURE.md                         # Developer architecture & maintenance guide
├── README.md                               # Quickstart & deployment guide
├── scripts/                               # (retired) build_frontend.py was deleted in the pure-HTML rewrite
├── backend/
│   ├── app.py                              # FastAPI application entrypoint & router mount
│   ├── telegram_control.py                 # Telegram Long-Polling Control Bot & Dual-SIM commands
│   ├── telegram_control_bot.py             # Compatibility shim
│   ├── telecom_intelligence.py             # Indian HLR Prefix, Operator, Circle & DLT Sender Engine
│   ├── prox_core/                          # Modular Python Backend Package
│   │   ├── __init__.py
│   │   ├── config.py                       # Env vars, paths, CORS & Bearer Token Auth dependency
│   │   ├── security.py                     # Fernet encryption key management
│   │   ├── database.py                     # SQLite WAL connection factory & schema migrations
│   │   ├── models.py                       # Pydantic v2 request/response schemas & validators
│   │   └── services/
│   │       ├── __init__.py
│   │       ├── otp_extractor.py            # Regex & confidence-scored OTP parser
│   │       └── telecom_engine.py           # HLR prefix & DLT sender classifier
│   └── ops/                                # Regression tests, smoke checks & SQLite backup tools
└── frontend/
    ├── dashboard.html                      # Production bundle (served at `/` and `/frontend/*`)
    ├── api-check.html                      # Standalone manual number checker page
    ├── src/                        # (retired) old modular HTML source — removed in the pure-HTML rewrite
    └── assets/
        └── css/
            ├── 01-tailwind-core.css        # Base Tailwind & layout styles (kept, unused by templates)
            ├── 02-checker-panel.css        # Service Checker drawer & tile styles (kept, unused by templates)
            └── 03-modals-and-filters.css   # All SMS filter bar, All Numbers & Provider modals (kept, unused by templates)
```
> PURE-HTML REWRITE (2026-11-28): there is no JavaScript anywhere any more.
> All pages are rendered server-side by Python (Jinja2 templates in
> `backend/templates/`), styled by inline CSS in `base.html`. The old
> `frontend/assets/js/` modules (00–05) and the old `dashboard*.html` files
> were deleted; a backup lives outside the repo at
> `~/workspace/pro-x-v3-ultra/pro-x-v3-js-backup/`.

## 2. How to Edit & Maintain Frontend Modules

1. Edit a template in `backend/templates/` (pure HTML + CSS only — no
   JavaScript, no inline event handlers, no fetch calls; forms POST and the
   server re-renders the page).
2. Edit the matching route/form handler in `backend/app.py` (pure-HTML
   section, after the old `/` route).
3. Run `sh backend/ops/run_all_checks.sh` to validate all backend and frontend integration tests.
