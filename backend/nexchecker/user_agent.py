#!/usr/bin/env python3
"""One realistic browser identity shared by every NexChecker engine.

Platforms (and their WAFs) reject or challenge requests whose ``User-Agent``
looks like a script, an outdated build, or a phone that does not match the
``Sec-CH-UA`` hints sent along with it. Keeping one modern, consistent desktop
Chrome identity in a single place means:

* browser engines all show up as the same normal desktop Chrome,
* plain HTTP checkers send the same identity,
* the client hints match the User-Agent (a mismatch is a strong bot signal),
* the version never drifts between files again.

Override the identity with the ``NEX_USER_AGENT`` environment variable if a
platform ever starts blocking it.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

# Chrome 141 on Windows 11 — a normal, current desktop browser.
DEFAULT_DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)

DESKTOP_USER_AGENT = os.getenv("NEX_USER_AGENT", "").strip() or DEFAULT_DESKTOP_USER_AGENT

CHROME_MAJOR = "141"
SEC_CH_UA = f'"Chromium";v="{CHROME_MAJOR}", "Not?A_Brand";v="24", "Google Chrome";v="{CHROME_MAJOR}"'
SEC_CH_UA_MOBILE = "?0"
SEC_CH_UA_PLATFORM = '"Windows"'

ACCEPT_LANGUAGE = "en-IN,en-GB;q=0.9,en;q=0.8"
ACCEPT_HTML = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,"
    "image/avif,image/webp,image/apng,*/*;q=0.8"
)

# Client hints that must match DESKTOP_USER_AGENT.
SEC_HEADERS: Dict[str, str] = {
    "sec-ch-ua": SEC_CH_UA,
    "sec-ch-ua-mobile": SEC_CH_UA_MOBILE,
    "sec-ch-ua-platform": SEC_CH_UA_PLATFORM,
}


def browser_headers(origin: str = "", extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """A full, self-consistent desktop-Chrome header set.

    ``origin`` (e.g. ``"https://www.flipkart.com"``) adds ``Origin``/``Referer``.
    ``extra`` is merged last so a caller can override anything.
    """
    headers: Dict[str, str] = {
        "User-Agent": DESKTOP_USER_AGENT,
        "Accept": ACCEPT_HTML,
        "Accept-Language": ACCEPT_LANGUAGE,
        "Upgrade-Insecure-Requests": "1",
    }
    headers.update(SEC_HEADERS)
    if origin:
        clean = origin.rstrip("/")
        headers["Origin"] = clean
        headers["Referer"] = f"{clean}/"
    if extra:
        headers.update(extra)
    return headers


def apply(headers: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return ``headers`` with a browser User-Agent (replacing any bot one)."""
    merged: Dict[str, Any] = {}
    for key, value in (headers or {}).items():
        if key.lower() == "user-agent":
            continue
        merged[key] = value
    merged["User-Agent"] = DESKTOP_USER_AGENT
    return merged
