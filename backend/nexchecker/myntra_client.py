"""Myntra registration-check client (trimmed from NexChecker).

Check-only subset of NexChecker's ``NexBot/core/myntra_api.py``: it talks to
the ProMyntra upstream service over plain HTTP — no SMS or OTP is ever sent
to the number being checked.

Security note: the upstream API token is deliberately NOT shipped here.
NexChecker's own zip carries a default token in that file; this vendored copy
reads it only from the ``MYNTRA_API_TOKEN`` environment variable. Without it
the Myntra engine reports ``needs_setup`` instead of checking. Account,
cart, checkout, order and search methods from the original client were
dropped — PRO X only needs the registration check.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

try:  # one shared desktop-Chrome identity for the whole project
    from .user_agent import DESKTOP_USER_AGENT as _SHARED_UA
except Exception:  # pragma: no cover - standalone use
    _SHARED_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
    )

DEFAULT_BASE_URL = os.getenv("MYNTRA_BASE_URL", "https://promyntra.eu.cc")
DEFAULT_UA = os.getenv("MYNTRA_USER_AGENT", "").strip() or _SHARED_UA


def clean_phone(raw: str) -> str:
    """Normalize phone number to 10 digits."""
    digits = re.sub(r"\D", "", str(raw))
    return digits[-10:] if len(digits) >= 10 else digits


@dataclass
class CheckResult:
    number: str
    registered: bool
    fresh: bool
    error: Optional[str] = None
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> "CheckResult":
        err = data.get("error")
        is_ok = data.get("ok")
        if err or is_ok is False:
            return cls(
                number=str(data.get("number", "")),
                registered=False,
                fresh=False,
                error=str(err) if err else "Upstream check failed",
                raw=data,
            )
        is_registered = bool(data.get("registered", False))
        is_fresh = bool(data.get("fresh", False))
        # The upstream checker reports a fresh number as {"registered": false}
        # without a separate "fresh" flag. Treat that as a conclusive result
        # instead of falling through to a browser engine.
        if not is_registered and not is_fresh and data.get("registered") is False:
            is_fresh = True
        if not is_registered and not is_fresh:
            return cls(
                number=str(data.get("number", "")),
                registered=False,
                fresh=False,
                error="Myntra engine returned inconclusive response (upstream session issue)",
                raw=data,
            )
        return cls(
            number=str(data.get("number", "")),
            registered=is_registered,
            fresh=is_fresh,
            error=None,
            raw=data,
        )


class MyntraClient:
    """Minimal client for the ProMyntra registration-check endpoint."""

    def __init__(
        self,
        token: str = "",
        base_url: str = DEFAULT_BASE_URL,
        user_agent: str = DEFAULT_UA,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        # Token comes only from the MYNTRA_API_TOKEN env var. No default is
        # shipped (see module docstring) — without it, checks fail honestly.
        self.token = (token or os.getenv("MYNTRA_API_TOKEN", "")).strip()
        self.user_agent = user_agent
        self.timeout = timeout
        self._async_client: Optional[httpx.AsyncClient] = None
        self._sync_client: Optional[httpx.Client] = None

    def _headers(self) -> Dict[str, str]:
        return {
            "accept": "application/json, text/plain, */*",
            "accept-language": "en-IN,en-GB;q=0.9,en;q=0.8",
            "content-type": "application/json",
            "origin": self.base_url,
            "referer": f"{self.base_url}/",
            "user-agent": self.user_agent,
            "x-token": self.token,
        }

    def _get_sync_client(self) -> httpx.Client:
        if self._sync_client is None or self._sync_client.is_closed:
            self._sync_client = httpx.Client(trust_env=False,
                base_url=self.base_url,
                headers=self._headers(),
                timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0),
                http2=False,
            )
        return self._sync_client

    def _get_async_client(self) -> httpx.AsyncClient:
        if self._async_client is None or self._async_client.is_closed:
            self._async_client = httpx.AsyncClient(trust_env=False,
                base_url=self.base_url,
                headers=self._headers(),
                timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0),
                http2=False,
            )
        return self._async_client

    def _sync_request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        client = self._get_sync_client()
        params = {"_": int(time.time() * 1000)}
        resp = client.request(method=method, url=path, params=params, json=body)
        resp.raise_for_status()
        return resp.json() or {}

    async def _async_request(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        client = self._get_async_client()
        params = {"_": int(time.time() * 1000)}
        resp = await client.request(method=method, url=path, params=params, json=body)
        resp.raise_for_status()
        return resp.json() or {}

    def _parse(self, data: Any, mobile: str) -> CheckResult:
        if not isinstance(data, dict):
            return CheckResult(number=mobile, registered=False, fresh=False,
                               error="Invalid response from Myntra service")
        if data.get("ok") is False or "error" in data:
            return CheckResult(number=mobile, registered=False, fresh=False,
                               error=data.get("error", "Upstream check failed"), raw=data)
        results = data.get("results") or []
        if results and isinstance(results[0], dict):
            return CheckResult.from_dict(results[0])
        return CheckResult(number=mobile, registered=False, fresh=False,
                           error="No verification results returned", raw=data)

    def check_number(self, phone: str) -> CheckResult:
        mobile = clean_phone(phone)
        try:
            data = self._sync_request("POST", "/api/check", body={"number": mobile})
        except Exception as exc:
            return CheckResult(number=mobile, registered=False, fresh=False, error=str(exc))
        return self._parse(data, mobile)

    async def check_number_async(self, phone: str) -> CheckResult:
        mobile = clean_phone(phone)
        try:
            data = await self._async_request("POST", "/api/check", body={"number": mobile})
        except Exception as exc:
            return CheckResult(number=mobile, registered=False, fresh=False, error=str(exc))
        return self._parse(data, mobile)

    def check_numbers(self, phones: List[str]) -> List[CheckResult]:
        cleaned = [clean_phone(p) for p in phones]
        try:
            data = self._sync_request("POST", "/api/check", body={"numbers": cleaned})
        except Exception as exc:
            return [CheckResult(number=p, registered=False, fresh=False, error=str(exc))
                    for p in cleaned]
        results = data.get("results") or []
        return [CheckResult.from_dict(r) for r in results if isinstance(r, dict)]
