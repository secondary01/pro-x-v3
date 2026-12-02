"""NexChecker engines vendored into PRO X (see NEXCHECKER_NOTES.md).

26 platforms: 4 plain-HTTP engines (Flipkart, Meesho, Myntra, Zomato),
browser engines (Swiggy, Toing via Swiggy, Uber, AJIO, Nykaa, Blinkit,
JioMart, Domino's, BigBasket and the 10 generic-probe services) that run
when a browser is available — remote via NEX_BROWSER_WS_URL or local
Chromium — and report needs_setup otherwise, plus Amazon / Zepto /
Operator which are needs_setup until their dedicated engine / a real HLR
source exists. Nothing in this package sends an SMS or OTP (see
generic_check.py for the one documented caveat on generic probes, and
uber_check.py — on Uber, Continue certainly sends Uber's sign-in SMS to
a registered number, so Uber has its own dedicated engine and is never
checked with the generic probe).
"""

from .registry import (
    SERVICE_ALIASES,
    active_platform_keys,
    check_all,
    execute_check,
    list_platforms,
    normalize_mobile,
    platform_readiness,
    resolve_platform,
)

__all__ = [
    "SERVICE_ALIASES",
    "active_platform_keys",
    "check_all",
    "execute_check",
    "list_platforms",
    "normalize_mobile",
    "platform_readiness",
    "resolve_platform",
]
