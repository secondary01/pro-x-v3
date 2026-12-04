"""NexChecker platform registry for PRO X (adapted from NexChecker api/main.py).

Dispatches number checks to the vendored NexChecker engines and reports an
honest per-platform status:

* ``active`` — the engine can answer on this machine right now.
* ``needs_setup`` — the engine needs something this deployment does not have
  (an upstream token, a saved session, or a real browser). The ``setup_hint``
  says exactly what, so the UI never shows a fake verdict.

26 platforms: the original 13 NexChecker platforms, the 11 old Speed Check
services NexChecker had no engine for (Gosats, Plutos, Starexch, Shein, Oyo,
Mantrimall, Brevistay, CrownIt, HabitYoga, Lenskart, Operator), Toing
(via the Swiggy pre-OTP existence check), and Uber (dedicated browser
engine on auth.uber.com — no silent HTTP path exists: Uber's phone-submit
needs a solved Arkose challenge token, and its Continue step sends Uber's
own sign-in SMS to a registered number, so the engine reads the
post-Continue screen and never touches any OTP). MyJio maps to JioMart.

Browser engines (Amazon, Swiggy, Toing, Uber, Zepto, AJIO, Nykaa, Blinkit,
JioMart, Domino's, BigBasket, and the 10 generic-probe services) run when a
browser is available: a remote Chromium via ``NEX_BROWSER_WS_URL`` (the
supported path on the Render free plan — the user runs the browser on their
own Oracle VM) or a local Chromium/Chrome. With no browser they are
``needs_setup``. Flipkart works out of the box over plain HTTP. Meesho /
Myntra work over plain HTTP once their upstream tokens are set
(``MEESHO_API_TOKEN`` / ``MYNTRA_API_TOKEN`` env vars — the tokens are NOT
shipped in this repo). Zomato works once ``ZOMATO_CHECKER_URL`` points at
the separate NexZomato service or a signed-in account exists in
``zomato_accounts/``.

Operator is ``needs_setup`` on purpose: the offline HLR table shipped with
the panel is a placeholder — all 4,000 prefixes map to one operator — so it
cannot identify a real operator. Amazon / Zepto are ``needs_setup`` because
their dedicated engines were not vendored (see their setup hints); the
generic probe does not cover their flows (Zepto's Continue step sends an
OTP, so it must not use the generic probe).

No check here ever sends an SMS or OTP to the number being checked, except
for the documented caveat on generic-probe services: pressing Continue on a
site's own sign-in page may trigger that site's normal sign-in SMS. The
probe itself never reads or uses any OTP. Uber is a stronger case of the
same caveat and has its own dedicated engine for it: on Uber, Continue
certainly sends Uber's sign-in SMS to a registered number, so Uber is
never checked with the generic probe (same rule as Zepto). See
generic_check.py and uber_check.py.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import os
import time
from typing import Any, Dict, List, Optional

try:
    from .flipkart_check import check_flipkart
except Exception:  # pragma: no cover - engine disabled, never fatal
    check_flipkart = None

try:
    from .meesho_check import check_meesho
except Exception:  # pragma: no cover
    check_meesho = None

try:
    from .myntra_check import check_myntra
except Exception:  # pragma: no cover
    check_myntra = None

try:
    from .zomato_check import check_zomato, get_accounts_dir
except Exception:  # pragma: no cover
    check_zomato = None
    get_accounts_dir = None

try:
    from . import browser as _browser
except Exception:  # pragma: no cover
    _browser = None

try:
    from . import generic_check as _generic_check
except Exception:  # pragma: no cover
    _generic_check = None

try:
    from .swiggy_check import check_swiggy, check_toing
except Exception:  # pragma: no cover
    check_swiggy = None
    check_toing = None

try:
    from .uber_check import check_uber
except Exception:  # pragma: no cover
    check_uber = None


def _generic_fn(key: str):
    """Engine function for a generic-probe service, or None if unavailable."""
    if _generic_check is None:
        return None
    return functools.partial(_generic_check.check_service, key)


_BROWSER_HINT = (
    "Needs a real browser (Playwright Chromium). Not available on the Render "
    "free plan (no Chromium, 512 MB RAM). To enable it, set NEX_BROWSER_WS_URL "
    "to your Oracle VM browser endpoint (ws://host:port) in Render Environment "
    "and redeploy — or run PRO X on a machine with Chrome installed: "
    "pip install playwright && playwright install chromium."
)

_PLATFORM_REGISTRY: List[Dict[str, Any]] = [
    {
        "key": "flipkart", "label": "Flipkart", "category": "ecommerce",
        "engine_kind": "http",
        "engine_fn": check_flipkart,
        "mechanism": "Direct HTTP POST to rome.api.flipkart.com/api/6/user/signup/status (GUEST / VERIFIED). No setup needed.",
    },
    {
        "key": "meesho", "label": "Meesho", "category": "marketplace",
        "engine_kind": "http",
        "engine_fn": check_meesho,
        "mechanism": "PriceTrackerPro / Meesho upstream HTTP API. Needs MEESHO_API_TOKEN.",
    },
    {
        "key": "myntra", "label": "Myntra", "category": "fashion",
        "engine_kind": "http",
        "engine_fn": check_myntra,
        "mechanism": "ProMyntra upstream HTTP API. Needs MYNTRA_API_TOKEN.",
    },
    {
        "key": "zomato", "label": "Zomato", "category": "food",
        "engine_kind": "http",
        "engine_fn": check_zomato,
        "mechanism": "NexZomato HTTP microservice (ZOMATO_CHECKER_URL) or a signed-in account in zomato_accounts/.",
    },
    {
        "key": "bigbasket", "label": "BigBasket", "category": "grocery",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("bigbasket"),
        "mechanism": "Generic browser probe: types the number on the BigBasket sign-in page and reads the JSON the site returns. A saved session (sessions/bb_state.json) is the alternative when no browser is available.",
    },
    {
        "key": "amazon", "label": "Amazon", "category": "ecommerce",
        "engine_kind": "browser",
        "engine_fn": None,
        "mechanism": "Dedicated Amazon engine (amazon_check.py) NOT vendored yet — its sign-in/forgot-password flow is not covered by the generic probe.",
    },
    {
        "key": "swiggy", "label": "Swiggy", "category": "food",
        "engine_kind": "browser",
        "engine_fn": check_swiggy,
        "mechanism": "Browser engine: calls Swiggy's pre-OTP existence check (POST /dapi/auth/signin-with-check) inside the page and reads data.registered. No OTP is sent by this call.",
    },
    {
        "key": "toing", "label": "Toing (via Swiggy)", "category": "food",
        "engine_kind": "browser",
        "engine_fn": check_toing,
        "mechanism": "Toing (via Swiggy): same pre-OTP existence check as Swiggy — Toing accounts are Swiggy profile accounts. Never calls Toing's otp_send endpoint (that sends a real OTP). Verdict reflects the underlying Swiggy profile registration.",
    },
    {
        "key": "uber", "label": "Uber", "category": "rides",
        "engine_kind": "browser",
        "engine_fn": check_uber,
        "mechanism": "Dedicated browser engine: opens auth.uber.com/v2/, types the number and presses Continue, then reads the screen Uber lands on — OTP/code screen means registered, 'couldn't find an account'/sign-up screen means not registered. No silent HTTP path exists: Uber's phone-submit (POST /v2/submit-form) requires a solved Arkose challenge token, and pressing Continue is itself the step that sends Uber's sign-in SMS to a registered number, so the engine never reads or uses any OTP and only check numbers you own.",
    },
    {
        "key": "zepto", "label": "Zepto", "category": "qcommerce",
        "engine_kind": "browser",
        "engine_fn": None,
        "mechanism": "Dedicated Zepto engine (zepto_check.py) NOT vendored yet — it needs WAF handling plus a saved Chrome profile. The generic probe must NOT be used for Zepto: its Continue step sends an OTP.",
    },
    {
        "key": "ajio", "label": "AJIO", "category": "fashion",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("ajio"),
        "mechanism": "Shared browser engine: types the number on the AJIO sign-in page and reads the JSON the site returns.",
    },
    {
        "key": "nykaa", "label": "Nykaa", "category": "beauty",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("nykaa"),
        "mechanism": "Shared browser engine: types the number on the Nykaa sign-in page and reads the JSON the site returns.",
    },
    {
        "key": "blinkit", "label": "Blinkit", "category": "qcommerce",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("blinkit"),
        "mechanism": "Shared browser engine: types the number on the Blinkit login sheet and reads the JSON the site returns.",
    },
    {
        "key": "jiomart", "label": "JioMart", "category": "grocery",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("jiomart"),
        "mechanism": "Shared browser engine: types the number on the JioMart sign-in page and reads the JSON the site returns.",
    },
    {
        "key": "dominos", "label": "Domino's", "category": "food",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("dominos"),
        "mechanism": "Shared browser engine: types the number on the Domino's sign-in page and reads the JSON the site returns.",
    },
    # Old Speed Check services with no NexChecker engine — generic probe.
    # Gosats has no web sign-in at all (verified 2026-12-04): login is
    # app-only, the site only points to downloading the app. It stays in
    # the registry so the panel can explain that, but it is never probed.
    {
        "key": "gosats", "label": "Gosats", "category": "travel",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("gosats"),
        "mechanism": "No web check: GoSats login is app-only (gosats.io has no web sign-in or mobile field).",
    },
    {
        "key": "plutos", "label": "Plutos", "category": "finance",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("plutos"),
        "mechanism": "Generic browser probe on plutos.app sign-in. No dedicated engine existed; the probe reads the site's own registered/new-user answer.",
    },
    {
        "key": "starexch", "label": "Starexch", "category": "gaming",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("starexch"),
        "mechanism": "Generic browser probe on starexch.com sign-in. Note: the site returns 403 to automated requests, so the probe may stay inconclusive even with a browser.",
    },
    {
        "key": "shein", "label": "Shein", "category": "fashion",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("shein"),
        "mechanism": "Generic browser probe on sheinindia.in sign-in. Note: the site returns 403 to automated requests, so the probe may stay inconclusive even with a browser.",
    },
    {
        "key": "oyo", "label": "Oyo", "category": "travel",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("oyo"),
        "mechanism": "Generic browser probe on oyorooms.com/login. No dedicated engine existed; the probe reads the site's own registered/new-user answer.",
    },
    {
        "key": "mantrimall", "label": "Mantrimall", "category": "gaming",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("mantrimall"),
        "mechanism": "Generic browser probe on mantrimall.com sign-in. Note: the site returns 403 to automated requests, so the probe may stay inconclusive even with a browser.",
    },
    {
        "key": "brevistay", "label": "Brevistay", "category": "travel",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("brevistay"),
        "mechanism": "Generic browser probe on brevistay.com sign-in. No dedicated engine existed; the probe reads the site's own registered/new-user answer.",
    },
    {
        "key": "crownit", "label": "CrownIt", "category": "rewards",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("crownit"),
        "mechanism": "Generic browser probe on crownit.in sign-in. No dedicated engine existed; the probe reads the site's own registered/new-user answer.",
    },
    {
        "key": "habityoga", "label": "HabitYoga", "category": "fitness",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("habityoga"),
        "mechanism": "Generic browser probe on habityoga.com sign-in. Note: no reachable web domain was found for HabitYoga (likely app-only), so the probe may stay inconclusive even with a browser.",
    },
    {
        "key": "lenskart", "label": "Lenskart", "category": "eyewear",
        "engine_kind": "browser",
        "engine_fn": _generic_fn("lenskart"),
        "mechanism": "Generic browser probe on lenskart.com/login. No dedicated engine existed; the probe reads the site's own registered/new-user answer.",
    },
    {
        "key": "operator", "label": "Operator", "category": "telecom",
        "engine_kind": "hlr",
        "engine_fn": None,
        "mechanism": "Telecom operator lookup (HLR). No live HLR source is configured — the offline table shipped with the panel is a placeholder (all 4,000 prefixes map to one operator) and cannot identify a real operator.",
    },
]

_PLATFORM_LABELS: Dict[str, str] = {p["key"]: p["label"] for p in _PLATFORM_REGISTRY}

_BROWSER_PLATFORMS = frozenset(
    {"bigbasket", "amazon", "swiggy", "toing", "uber", "zepto", "ajio", "nykaa",
     "blinkit", "jiomart", "dominos", "gosats", "plutos", "starexch",
     "shein", "oyo", "mantrimall", "brevistay", "crownit", "habityoga",
     "lenskart"}
)

# Old Speed Check service names -> NexChecker platform keys (the checker UI
# used to list SPEEDZ service names; these aliases keep old saved results and
# presets working). Every name the old UI listed resolves now — /api/check
# no longer 400s on Gosats/Plutos/etc.
SERVICE_ALIASES: Dict[str, str] = {
    "flipkart": "flipkart",
    "meesho": "meesho",
    "myntra": "myntra",
    "zomato": "zomato",
    "bigbasket": "bigbasket",
    "big basket": "bigbasket",
    "amazon": "amazon",
    "swiggy": "swiggy",
    "toing": "toing",
    "toing (via swiggy)": "toing",
    "uber": "uber",
    "zepto": "zepto",
    "ajio": "ajio",
    "nykaa": "nykaa",
    "blinkit": "blinkit",
    "jiomart": "jiomart",
    "jio mart": "jiomart",
    "myjio": "jiomart",
    "dominos": "dominos",
    "domino's": "dominos",
    "gosats": "gosats",
    "plutos": "plutos",
    "starexch": "starexch",
    "shein": "shein",
    "oyo": "oyo",
    "mantrimall": "mantrimall",
    "brevistay": "brevistay",
    "crownit": "crownit",
    "habityoga": "habityoga",
    "habit yoga": "habityoga",
    "lenskart": "lenskart",
    "operator": "operator",
}


def normalize_mobile(mobile: str) -> str:
    digits = "".join(c for c in str(mobile) if c.isdigit())
    if len(digits) >= 10:
        return digits[-10:]
    return digits


def resolve_platform(service: str) -> Optional[str]:
    """Map a checker service name (any case) to a NexChecker platform key."""
    return SERVICE_ALIASES.get(str(service or "").strip().lower())


def _zomato_backend_configured() -> bool:
    url = (os.getenv("ZOMATO_CHECKER_URL") or "").strip()
    if url and "127.0.0.1" not in url and "localhost" not in url:
        return True
    try:
        return get_accounts_dir() is not None if get_accounts_dir else False
    except Exception:
        return False


def _browser_ready() -> bool:
    """True when a browser engine can start (remote endpoint or local)."""
    if _browser is None:
        return False
    try:
        return bool(_browser.browser_available())
    except Exception:
        return False


def _browser_hint_for(key: str) -> str:
    """Per-platform browser setup hint (login page + OTP caveat)."""
    entry = next((p for p in _PLATFORM_REGISTRY if p["key"] == key), None)
    label = entry["label"] if entry else key
    if key == "amazon":
        return (
            "Amazon needs setup: its dedicated engine (amazon_check.py) was "
            "not vendored into PRO X yet, so Amazon cannot answer even with a "
            "browser. The generic probe does not cover Amazon's sign-in flow."
        )
    if key == "zepto":
        return (
            "Zepto needs setup: its dedicated engine (zepto_check.py) was not "
            "vendored into PRO X yet — it needs WAF handling plus a saved "
            "Chrome profile. The generic probe must NOT be used for Zepto: "
            "its Continue step sends an OTP."
        )
    if key == "uber":
        return (
            "Uber needs setup: " + _BROWSER_HINT + " Uber has no silent "
            "HTTP check — its phone-submit (auth.uber.com/v2/submit-form) "
            "requires a solved Arkose challenge token, so the dedicated "
            "engine opens https://auth.uber.com/v2/ in the browser, types "
            "the number, presses Continue and reads the screen Uber lands "
            "on (OTP screen = registered, 'couldn't find an account' = not "
            "registered). The engine never reads or uses any OTP, but "
            "pressing Continue is itself the step that sends Uber's own "
            "sign-in SMS to a registered number, so only check numbers you "
            "own or have permission to check. If Uber shows a security "
            "challenge, the check reports UNKNOWN instead of guessing."
        )
    if key == "bigbasket":
        return (
            "BigBasket needs setup: " + _BROWSER_HINT + " The probe opens "
            "https://www.bigbasket.com/auth/login/, types the number and "
            "reads the site's own registered/new-user answer. (A saved "
            "session in sessions/bb_state.json is an alternative, but the "
            "dedicated session engine was not vendored, so a browser is "
            "required for now.)"
        )
    hint = f"{label} needs setup: " + _BROWSER_HINT
    if _generic_check is not None and key in _generic_check.SERVICES:
        login = _generic_check.SERVICES[key]["login"]
        hint += (
            f" The probe opens {login}, types the number and reads the "
            "site's own registered/new-user answer. It never clicks an "
            "OTP button and never reads an OTP — but the site itself may "
            "send its own sign-in SMS when Continue is pressed, so only "
            "check numbers you own or have permission to check."
        )
        if key in ("starexch", "shein", "mantrimall"):
            hint += (
                " Note: this site returns 403 to automated requests, so the "
                "probe may stay inconclusive even with a browser."
            )
        if key == "habityoga":
            hint += (
                " Note: no reachable web domain was found for HabitYoga "
                "(likely app-only), so the probe may stay inconclusive even "
                "with a browser."
            )
    return hint


def platform_readiness(key: str) -> tuple[str, str]:
    """Return (status, setup_hint). status: 'active' or 'needs_setup'."""
    entry = next((p for p in _PLATFORM_REGISTRY if p["key"] == key), None)
    if entry is None:
        return "needs_setup", f"Unknown platform: '{key}'."
    kind = entry.get("engine_kind", "http")
    if kind == "hlr":
        # Operator: the offline HLR table is a placeholder (all 4,000
        # prefixes map to one operator), so it cannot identify a real
        # operator. Never report a verdict from it.
        return (
            "needs_setup",
            "Operator needs setup: the offline HLR table shipped with the "
            "panel is a placeholder — all 4,000 prefixes map to one "
            "operator, so it cannot identify a real operator. Needs a real "
            "HLR lookup API or a corrected prefix table.",
        )
    if kind == "browser":
        if entry.get("engine_fn") is None:
            return "needs_setup", _browser_hint_for(key)
        if _browser_ready():
            return "active", ""
        return "needs_setup", _browser_hint_for(key)
    if entry.get("engine_fn") is None:
        return "needs_setup", _BROWSER_HINT
    if key == "meesho":
        if os.getenv("MEESHO_API_TOKEN", "").strip():
            return "active", ""
        return (
            "needs_setup",
            "Meesho needs setup: set MEESHO_API_TOKEN (from your NexChecker setup) "
            "in Render Environment and redeploy.",
        )
    if key == "myntra":
        if os.getenv("MYNTRA_API_TOKEN", "").strip():
            return "active", ""
        return (
            "needs_setup",
            "Myntra needs setup: set MYNTRA_API_TOKEN (from your NexChecker setup) "
            "in Render Environment and redeploy.",
        )
    if key == "gosats":
        return (
            "needs_setup",
            "Gosats needs setup: GoSats login is app-only — the website has "
            "no web sign-in or mobile-number field (it only points to "
            "downloading the app), so no web check can answer it.",
        )
    if key == "zomato":
        if _zomato_backend_configured():
            return "active", ""
        return (
            "needs_setup",
            "Zomato needs setup: set ZOMATO_CHECKER_URL to your separate NexZomato "
            "service, or add a signed-in account token in zomato_accounts/.",
        )
    return "active", ""


def list_platforms() -> Dict[str, Any]:
    platforms = []
    for p in _PLATFORM_REGISTRY:
        status, hint = platform_readiness(p["key"])
        platforms.append(
            {
                "key": p["key"],
                "label": p["label"],
                "category": p["category"],
                "status": status,
                "setup_hint": hint,
                "mechanism": p["mechanism"],
            }
        )
    browser_info: Dict[str, Any] = {}
    if _browser is not None:
        try:
            browser_info = _browser.browser_status()
        except Exception:
            browser_info = {"available": False}
    return {
        "platforms": platforms,
        "active_count": sum(1 for p in platforms if p["status"] == "active"),
        "total_count": len(platforms),
        "browser": browser_info,
    }


def active_platform_keys() -> List[str]:
    return [p["key"] for p in list_platforms()["platforms"] if p["status"] == "active"]


async def _run_checker(fn, mobile: str) -> Dict[str, Any]:
    """Safely execute a sync or async checker function."""
    try:
        if inspect.iscoroutinefunction(fn):
            res = await fn(mobile)
        else:
            res = await asyncio.to_thread(fn, mobile)
            if asyncio.iscoroutine(res):
                res = await res
        if isinstance(res, dict):
            if "registered" not in res and res.get("status") in ("REGISTERED", "NOT_REGISTERED"):
                res["registered"] = res.get("status") == "REGISTERED"
                res["fresh"] = res.get("status") == "NOT_REGISTERED"
            return res
        return {
            "status": "REGISTERED" if res else "NOT_REGISTERED",
            "registered": bool(res),
            "fresh": not bool(res),
            "mobile": mobile,
        }
    except Exception as exc:
        return {"status": "ERROR", "error": f"{type(exc).__name__}: {exc}", "mobile": mobile}


def _needs_setup_result(key: str, mobile: str) -> Dict[str, Any]:
    _, hint = platform_readiness(key)
    label = _PLATFORM_LABELS.get(key, key)
    # Hints already read as full sentences ("Meesho needs setup: ...") —
    # do not prefix them a second time.
    error = hint if hint.startswith(f"{label} needs setup:") else f"{label} needs setup: {hint}"
    return {
        "status": "NEEDS_SETUP",
        "platform": key,
        "mobile": mobile,
        "registered": False,
        "fresh": False,
        "error": error,
        "setup_hint": hint,
    }


# Browser engines are heavy (one Chromium tab per check) and a remote
# browser has limited slots — never run more than 2 at once. check_all
# still answers needs_setup platforms instantly; only live browser engines
# queue here. On a local browser (Render free, 512 MB) only 1 at a time:
# two local Chromiums together OOM the instance (confirmed 2026-12-04).
_BROWSER_SEMAPHORE = asyncio.Semaphore(1 if not _browser.remote_browser_url() else 2)


async def _run_with_timeout(fn, mobile: str, timeout: Optional[float]) -> Dict[str, Any]:
    """Run one engine with a per-engine timeout.

    The timeout covers only the engine run itself — never the wait for a
    browser slot (see execute_check). A timeout answers TIMEOUT with a
    clear message instead of raising, so one hung platform can never kill
    a bulk scan.
    """
    if timeout is None:
        return await _run_checker(fn, mobile)
    try:
        return await asyncio.wait_for(_run_checker(fn, mobile), timeout=timeout)
    except asyncio.TimeoutError:
        return {"status": "TIMEOUT", "mobile": mobile,
                "error": f"Engine did not answer in {timeout:.0f}s"}


async def execute_check(platform: str, mobile: str, timeout: Optional[float] = None) -> Dict[str, Any]:
    """Check one number on one platform. Never raises for engine failure.

    `timeout` (seconds) bounds a single engine run. Browser engines take
    the browser slot FIRST and the timeout starts only then — before this
    fix the timeout wrapped the semaphore wait, so queued browser checks
    burned their whole timeout waiting for a slot and reported TIMEOUT
    without ever running.
    """
    key = str(platform or "").strip().lower()
    clean = normalize_mobile(mobile)
    t_start = time.perf_counter()
    entry = next((p for p in _PLATFORM_REGISTRY if p["key"] == key), None)
    if entry is None:
        return {
            "status": "ERROR",
            "platform": key,
            "mobile": clean,
            "error": f"Unknown platform: '{platform}'. Supported: {', '.join(_PLATFORM_LABELS)}",
        }
    status, _hint = platform_readiness(key)
    if status != "active":
        result = _needs_setup_result(key, clean)
    elif entry.get("engine_fn") is None:
        result = _needs_setup_result(key, clean)
    elif entry.get("engine_kind") == "browser":
        async with _BROWSER_SEMAPHORE:
            result = await _run_with_timeout(entry["engine_fn"], clean, timeout)
        if result.get("status") not in ("REGISTERED", "NOT_REGISTERED", "SUCCESS"):
            result.setdefault("setup_hint", _hint)
    else:
        result = await _run_with_timeout(entry["engine_fn"], clean, timeout)
        if result.get("status") not in ("REGISTERED", "NOT_REGISTERED", "SUCCESS"):
            result.setdefault("setup_hint", _hint)
    result["platform"] = key
    result["mobile"] = clean
    result["latency_ms"] = round((time.perf_counter() - t_start) * 1000)
    return result


async def check_all(mobile: str, timeout: float = 25.0) -> Dict[str, Any]:
    """Check one number against every platform in parallel.

    Platforms that need setup answer immediately without being attempted
    (execute_check handles that); live engines run concurrently with a
    per-platform timeout so one slow engine can never hold up the rest.
    There is also an overall scan deadline: if browser engines queue up
    behind the 2-slot browser semaphore, the scan still returns on time
    with TIMEOUT for the platforms that did not finish, instead of
    running for minutes. The response shape is unchanged; unfinished
    platforms are reported, never dropped.
    """
    clean = normalize_mobile(mobile)
    keys = [p["key"] for p in _PLATFORM_REGISTRY]
    overall = min(120.0, max(30.0, float(timeout) * 2.0 + 10.0))

    async def _one(key: str) -> tuple[str, Dict[str, Any]]:
        started = time.perf_counter()
        try:
            res = await execute_check(key, clean, timeout=timeout)
        except Exception as exc:  # never let one engine break the whole scan
            res = {"status": "ERROR", "platform": key, "mobile": clean,
                   "error": f"{type(exc).__name__}: {exc}"}
        res["latency_ms"] = round((time.perf_counter() - started) * 1000)
        return key, res

    tasks = {k: asyncio.ensure_future(_one(k)) for k in keys}
    _done, pending = await asyncio.wait(tasks.values(), timeout=overall)
    for t in pending:
        t.cancel()
    platforms: Dict[str, Dict[str, Any]] = {}
    for k, t in tasks.items():
        if t in _done and not t.cancelled():
            try:
                _k, res = t.result()
                platforms[k] = res
            except Exception as exc:
                platforms[k] = {"status": "ERROR", "platform": k, "mobile": clean,
                                "error": f"{type(exc).__name__}: {exc}", "latency_ms": 0}
        else:
            platforms[k] = {"status": "TIMEOUT", "platform": k, "mobile": clean,
                            "error": f"{_PLATFORM_LABELS.get(k, k)} did not finish within the {overall:.0f}s scan deadline",
                            "latency_ms": round(overall * 1000)}
    summary = {"checked": len(platforms), "registered": 0, "fresh": 0, "errors": 0, "needs_setup": 0}
    for res in platforms.values():
        st = str(res.get("status", "UNKNOWN")).upper()
        if st == "NEEDS_SETUP":
            summary["needs_setup"] += 1
        elif res.get("registered") is True or st == "REGISTERED":
            summary["registered"] += 1
        elif res.get("fresh") is True or st == "NOT_REGISTERED":
            summary["fresh"] += 1
        else:
            summary["errors"] += 1
    return {"phone": clean, "summary": summary, "platforms": platforms,
            "overall_timeout_s": overall}
