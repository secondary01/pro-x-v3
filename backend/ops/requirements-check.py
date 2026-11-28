#!/usr/bin/env python3
"""Validate deployment configuration without printing secret values."""
import os, sys
required=("DASHBOARD_TOKEN",)
optional=("SPEEDZ_API_KEYS","ALLOWED_ORIGINS","TELEGRAM_BOT_TOKEN","TELEGRAM_CHAT_IDS","TELEGRAM_CONTROL_CHAT_IDS","PROX_CREDENTIAL_ENCRYPTION_KEY","CHECKER_DB_PATH")
missing=[k for k in required if not os.getenv(k,"").strip()]
for key in required:
    print(("OK" if os.getenv(key,"").strip() else "MISSING"),key)
for key in optional:
    print(("SET" if os.getenv(key,"").strip() else "NOT SET"),key)
if missing:
    print("Configure required variables in Render Environment.")
    raise SystemExit(1)
