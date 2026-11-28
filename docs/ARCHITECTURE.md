# PRO X PANEL — V12 Modular Developer Architecture

## 1. Directory Structure

```text
PRO_X_BERLIN_ARCHITECT_V12/
├── ARCHITECTURE.md                         # Developer architecture & maintenance guide
├── README.md                               # Quickstart & deployment guide
├── scripts/
│   └── build_frontend.py                   # Compiles modular frontend/assets/* -> frontend/dashboard.html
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
    ├── src/
    │   └── dashboard.modular.html          # Clean HTML template referencing external CSS/JS modules
    └── assets/
        ├── css/
        │   ├── 01-tailwind-core.css        # Base Tailwind & layout styles
        │   ├── 02-checker-panel.css        # Service Checker drawer & tile styles
        │   └── 03-modals-and-filters.css   # All SMS filter bar, All Numbers & Provider modals
        └── js/
            ├── 01-react-dashboard-app.js   # Core React Virtual Device Fleet & Dual-SIM Drawer UI
            ├── 02-checker-engine.js        # Manual, Service & Auto-Check client logic
            ├── 03-sms-numbers-ping-modal.js# All SMS filters, Extracted Numbers & Dual-SIM Ping UI
            ├── 04-firebase-backend-sync.js # Encrypted Firebase account & starred device sync
            └── 05-hlr-telecom-offline.js   # Client-side offline HLR operator & circle lookup
```

## 2. How to Edit & Maintain Frontend Modules

1. Edit any individual CSS or JS module inside `frontend/assets/css/` or `frontend/assets/js/`.
2. Run `python3 scripts/build_frontend.py` to re-bundle `frontend/dashboard.html` (or open `frontend/src/dashboard.modular.html` directly during development).
3. Run `sh backend/ops/run_all_checks.sh` to validate all backend and frontend integration tests.
