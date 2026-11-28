"""Myntra registration checker — HTTP engine only (adapted from NexChecker).

NexChecker's original ``checkers/myntra_check.py`` is a dual engine: the
ProMyntra HTTP API first, with a Playwright persistent-Chrome fallback.
PRO X runs on Render's free plan, which has no browser, so this vendored copy
keeps only the HTTP engine. If the upstream API fails, the check returns an
honest ``ERROR`` (with a setup hint) instead of pretending a browser exists.

No SMS/OTP is sent to the number being checked.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

try:  # vendored into PRO X as backend.nexchecker (see NEXCHECKER_NOTES.md)
    from .myntra_client import MyntraClient
except ImportError:  # standalone script run
    from myntra_client import MyntraClient  # type: ignore


def normalize_mobile(mobile: str) -> str:
    """Normalize phone number to last 10 digits."""
    digits = "".join(c for c in str(mobile) if c.isdigit())
    return digits[-10:] if len(digits) >= 10 else digits


clean_phone = normalize_mobile


def _result_from_client(res: Any, norm: str) -> dict:
    if res.error:
        return {
            "status": "ERROR",
            "mobile": norm,
            "error": res.error,
            "registered": False,
            "fresh": False,
            "raw": res.raw,
            "via": "api",
        }
    if res.registered:
        status = "REGISTERED"
    elif res.fresh:
        status = "NOT_REGISTERED"
    else:
        return {
            "status": "UNKNOWN",
            "mobile": norm,
            "error": "Indeterminate registration status",
            "registered": False,
            "fresh": False,
            "raw": res.raw,
            "via": "api",
        }
    return {
        "status": status,
        "registered": res.registered,
        "fresh": res.fresh,
        "mobile": norm,
        "http": 200,
        "raw": res.raw,
        "via": "api",
    }


def check_myntra(mobile: str) -> dict:
    """Synchronous Myntra check via the ProMyntra HTTP API."""
    norm = normalize_mobile(mobile)
    if len(norm) != 10 or norm[0] not in "6789":
        return {"status": "ERROR", "mobile": norm, "error": "invalid 10-digit Indian mobile"}
    if not os.getenv("MYNTRA_API_TOKEN", "").strip():
        return {
            "status": "ERROR",
            "mobile": norm,
            "error": "Myntra needs setup: set MYNTRA_API_TOKEN (from your NexChecker setup) in Render Environment and redeploy.",
        }
    try:
        client = MyntraClient()
        return _result_from_client(client.check_number(norm), norm)
    except Exception as exc:
        return {"status": "ERROR", "mobile": norm, "error": f"{type(exc).__name__}: {exc}", "via": "api"}


async def check_myntra_async(mobile: str) -> dict:
    """Async Myntra check via the ProMyntra HTTP API."""
    norm = normalize_mobile(mobile)
    if len(norm) != 10 or norm[0] not in "6789":
        return {"status": "ERROR", "mobile": norm, "error": "invalid 10-digit Indian mobile"}
    if not os.getenv("MYNTRA_API_TOKEN", "").strip():
        return {
            "status": "ERROR",
            "mobile": norm,
            "error": "Myntra needs setup: set MYNTRA_API_TOKEN (from your NexChecker setup) in Render Environment and redeploy.",
        }
    try:
        client = MyntraClient()
        res = await client.check_number_async(norm)
        return _result_from_client(res, norm)
    except Exception as exc:
        return {"status": "ERROR", "mobile": norm, "error": f"{type(exc).__name__}: {exc}", "via": "api"}


# The registry runs sync checkers in a thread; keep the sync entrypoint as the
# canonical one and expose the async variant for completeness.
__all__ = ["check_myntra", "check_myntra_async", "normalize_mobile", "clean_phone"]
