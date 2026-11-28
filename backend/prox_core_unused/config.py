"""Centralized Environment & Runtime Configuration for PRO X."""
from __future__ import annotations
import os
import secrets
from pathlib import Path
from dotenv import load_dotenv
from fastapi import Header, HTTPException

load_dotenv()

BASE_URL = os.getenv("SPEEDZ_BASE_URL", "https://tubesave.in").rstrip("/")
API_KEYS = [x.strip() for x in os.getenv("SPEEDZ_API_KEYS", "").split(",") if x.strip()]
API_TIMEOUT = float(os.getenv("API_TIMEOUT", "15"))
MIN_SECONDS_BETWEEN_CHECKS = float(os.getenv("MIN_SECONDS_BETWEEN_CHECKS", "5"))
ALLOWED_ORIGINS = [
    x.strip()
    for x in os.getenv("ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000").split(",")
    if x.strip()
]

_BACKEND_DIR = Path(__file__).resolve().parent
_FRONTEND_CANDIDATES = [_BACKEND_DIR / "frontend", _BACKEND_DIR.parent / "frontend"]
FRONTEND_DIR = str(next((p for p in _FRONTEND_CANDIDATES if p.is_dir()), _FRONTEND_CANDIDATES[-1]))
DB_PATH = os.getenv("CHECKER_DB_PATH", str(_BACKEND_DIR / "checker_cache.db"))


async def require_dashboard_auth(authorization: str | None = Header(default=None)) -> bool:
    expected = os.getenv("DASHBOARD_TOKEN", "").strip()
    if not expected:
        raise HTTPException(503, "Dashboard authentication is not configured. Set DASHBOARD_TOKEN in backend/.env")
    supplied = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""
    if not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized: enter the dashboard access token")
    return True
