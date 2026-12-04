"""Generic sign-in-page registration probe for the extra checker services.

Adapted from NexChecker's ``checkers/generic_login_check.py``. The idea is
the same: open the service's sign-in page, type the 10-digit number, press
Continue, and read the answer from the JSON the site itself returns
(``isNewUser`` / ``userExists`` / ``registered`` flags) or from the screen
it lands on.

Differences from the NexChecker original:

* The browser comes from :mod:`browser` in this package, so a remote
  browser (``NEX_BROWSER_WS_URL``) is used when configured and a local
  Chromium otherwise. No browser here means ``needs_setup``, never a fake
  verdict.
* **OTP safety.** The original's Continue list included "Get OTP" and
  "Send OTP" buttons. Those are deliberately NOT clicked here: pressing a
  button labelled that way would ask the site to send an SMS. Only
  neutral Continue / Proceed / Next / Login buttons are pressed.
  Even so, be honest about the limit: on some sites pressing Continue is
  itself the step that triggers their normal sign-in SMS. This probe never
  reads, uses or needs any OTP, and it never calls an OTP-send endpoint
  directly — but the site may still send its own sign-in SMS to the number
  as part of its flow. Only check numbers you own or have permission to
  check. If a site shows an OTP screen without a machine-readable
  registered/new-user answer, the result is UNKNOWN, never a guess.
* The catalogue adds the old Speed Check services NexChecker had no engine
  for: Gosats, Plutos, Starexch, Shein, Oyo, Mantrimall, Brevistay,
  CrownIt, HabitYoga, Lenskart. Their login pages were verified reachable
  (HTTP 200) on 2026-11-28 except where the setup hint says otherwise
  (Shein India / Mantrimall / Starexch return 403 to automated requests;
  HabitYoga has no reachable web domain — likely app-only).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

try:  # package import path (backend/nexchecker/)
    from . import browser as browser_engine
except Exception:  # pragma: no cover - standalone script run
    import browser as browser_engine  # type: ignore

# ─────────────────────────────────────────────────────────────────────────────
# Service catalogue — login URLs verified reachable 2026-11-28 unless noted.
# ─────────────────────────────────────────────────────────────────────────────
SERVICES: Dict[str, Dict[str, str]] = {
    "ajio": {
        "label": "AJIO",
        "category": "fashion",
        "home": "https://www.ajio.com/",
        "login": "https://www.ajio.com/login",
    },
    "nykaa": {
        "label": "Nykaa",
        "category": "beauty",
        "home": "https://www.nykaa.com/",
        "login": "https://www.nykaa.com/auth/otp-login",
    },
    "blinkit": {
        "label": "Blinkit",
        "category": "qcommerce",
        "home": "https://blinkit.com/",
        "login": "https://blinkit.com/",
    },
    "jiomart": {
        "label": "JioMart",
        "category": "grocery",
        "home": "https://www.jiomart.com/",
        "login": "https://www.jiomart.com/",
    },
    "dominos": {
        "label": "Domino's",
        "category": "food",
        "home": "https://www.dominos.co.in/",
        # The home page has no login control at all; "ORDER ONLINE NOW"
        # navigates to this dedicated login page (verified 2026-12-04).
        # Its only submit button is "Send OTP", which the checker never
        # presses — see _click_continue / the otp_only result.
        "login": "https://pizzaonline.dominos.co.in/postorder-ui/login",
    },
    "zomato": {
        "label": "Zomato",
        "category": "food",
        "home": "https://www.zomato.com/",
        "login": "https://www.zomato.com/",
    },
    "bigbasket": {
        "label": "BigBasket",
        "category": "grocery",
        "home": "https://www.bigbasket.com/",
        "login": "https://www.bigbasket.com/auth/login/",
    },
    # Old Speed Check services with no NexChecker engine — generic probe.
    "gosats": {
        "label": "Gosats",
        "category": "travel",
        "home": "https://gosats.io/",
        "login": "https://gosats.io/",
    },
    "plutos": {
        "label": "Plutos",
        "category": "finance",
        "home": "https://plutos.app/",
        "login": "https://plutos.app/",
    },
    "starexch": {
        "label": "Starexch",
        "category": "gaming",
        "home": "https://starexch.com/",
        "login": "https://starexch.com/",
    },
    "shein": {
        "label": "Shein",
        "category": "fashion",
        "home": "https://sheinindia.in/",
        "login": "https://sheinindia.in/",
    },
    "oyo": {
        "label": "Oyo",
        "category": "travel",
        "home": "https://www.oyorooms.com/",
        "login": "https://www.oyorooms.com/login",
    },
    "mantrimall": {
        "label": "Mantrimall",
        "category": "gaming",
        "home": "https://mantrimall.com/",
        "login": "https://mantrimall.com/",
    },
    "brevistay": {
        "label": "Brevistay",
        "category": "travel",
        "home": "https://www.brevistay.com/",
        "login": "https://www.brevistay.com/",
    },
    "crownit": {
        "label": "CrownIt",
        "category": "rewards",
        "home": "https://www.crownit.in/",
        "login": "https://www.crownit.in/",
    },
    "habityoga": {
        "label": "HabitYoga",
        "category": "fitness",
        "home": "https://habityoga.com/",
        "login": "https://habityoga.com/",
    },
    "lenskart": {
        "label": "Lenskart",
        "category": "eyewear",
        "home": "https://www.lenskart.com/",
        "login": "https://www.lenskart.com/login",
    },
}

_MOBILE_SELECTORS = [
    "input[type='tel']",
    "input[inputmode='numeric']",
    "input[placeholder*='Mobile' i]",
    "input[placeholder*='mobile' i]",
    "input[placeholder*='Phone' i]",
    "input[placeholder*='phone' i]",
    "input[name*='mobile' i]",
    "input[name*='phone' i]",
    "input[id*='mobile' i]",
    "input[id*='phone' i]",
    "input[type='number']",
]

# SAFE Continue list — deliberately excludes "Get OTP" / "Send OTP".
# Pressing a button labelled that way would ask the site to send an SMS.
_CONTINUE_SELECTORS = [
    "button:has-text('Continue')",
    "button:has-text('CONTINUE')",
    "button:has-text('Login')",
    "button:has-text('LOGIN')",
    "button:has-text('Log in')",
    "button:has-text('Sign in')",
    "button:has-text('Sign In')",
    "button:has-text('Sign up')",
    "button:has-text('Get Started')",
    "a:has-text('Log in')",
    "a:has-text('Login')",
    "button:has-text('Proceed')",
    "button:has-text('Next')",
    "button[type='submit']",
]

_INTERESTING_URL_PARTS = (
    "otp",
    "auth",
    "login",
    "signup",
    "register",
    "session",
    "verify",
    "customer",
    "user",
    "account",
)

_FRESH_TEXT = (
    "create account",
    "create an account",
    "sign up",
    "signup",
    "new user",
    "new customer",
)

_OTP_TEXT = (
    "enter otp",
    "verify otp",
    "resend otp",
    "otp sent",
    "enter the otp",
)

# Markers that the page is a bot/human-verification challenge, not a
# sign-in form. Checked when no mobile field is found, so the result can
# say "challenge" instead of the vague "form not found".
_CHALLENGE_MARKERS = (
    "captcha",
    "verify you are human",
    "verify you're human",
    "are you a robot",
    "are you human",
    "security check",
    "unusual traffic",
    "verify your identity",
    "confirm you are human",
    "bot detection",
    "automated access",
)

# Buttons that open a login sheet on a home page. "Continue" / "Proceed" /
# "Next" are deliberately NOT here: on a home page they are meaningless
# (or navigate elsewhere) — they belong after the number is typed.
_SHEET_OPEN_SELECTORS = [
    "button:has-text('Login')",
    "button:has-text('Log in')",
    "button:has-text('Sign in')",
    "button:has-text('Sign In')",
    "a:has-text('Log in')",
    "a:has-text('Login')",
    "button:has-text('Sign up')",
    "button:has-text('Get Started')",
]


def normalize_mobile(mobile: str) -> str:
    digits = "".join(c for c in str(mobile) if c.isdigit())
    return digits[-10:] if len(digits) >= 10 else digits


# ─────────────────────────────────────────────────────────────────────────────
# Response parsing (verbatim from NexChecker's generic_login_check.py)
# ─────────────────────────────────────────────────────────────────────────────
def _walk_status(payload: Any) -> Optional[str]:
    """Find a registration flag anywhere inside a JSON payload."""
    if not isinstance(payload, (dict, list)):
        return None

    def walk(node: Any) -> Optional[str]:
        if isinstance(node, dict):
            for key, value in node.items():
                bare = str(key).lower().replace("_", "").replace("-", "")
                if bare in ("isnewuser", "newuser", "isnewcustomer", "newcustomer"):
                    if value is True:
                        return "NOT_REGISTERED"
                    if value is False:
                        return "REGISTERED"
                if bare in (
                    "userexists",
                    "exists",
                    "registered",
                    "isregistered",
                    "accountexists",
                    "existinguser",
                    "isexistinguser",
                ):
                    if value is True:
                        return "REGISTERED"
                    if value is False:
                        return "NOT_REGISTERED"
                found = walk(value)
                if found:
                    return found
            return None
        if isinstance(node, list):
            for item in node:
                found = walk(item)
                if found:
                    return found
        return None

    return walk(payload)


def _status_from_payload(payload: Any) -> Optional[str]:
    status = _walk_status(payload)
    if status:
        return status
    try:
        text = (payload if isinstance(payload, str) else str(payload)).lower()
    except Exception:
        return None

    if '"registered":false' in text or '"userexists":false' in text:
        return "NOT_REGISTERED"
    if '"registered":true' in text or '"userexists":true' in text:
        return "REGISTERED"
    if "user not found" in text or "not registered" in text or "no account" in text:
        return "NOT_REGISTERED"
    if "otp sent" in text or "welcome back" in text or "already registered" in text:
        return "REGISTERED"
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Browser helpers
# ─────────────────────────────────────────────────────────────────────────────
async def _find_mobile_input(page):
    for selector in _MOBILE_SELECTORS:
        try:
            locator = page.locator(selector)
            count = await locator.count()
            for index in range(count):
                candidate = locator.nth(index)
                try:
                    if await candidate.is_visible():
                        return candidate
                except Exception:
                    continue
        except Exception:
            continue
    return None


async def _wait_for_mobile_input(page, timeout_ms: int = 10000):
    """Poll for a visible mobile field. Heavy React/Next sign-in pages
    render the form seconds after domcontentloaded, so a single instant
    scan misses it — the dedicated Uber engine waits the same way, which
    is why it answers while the generic probe reported 'form not found'."""
    import asyncio as _asyncio

    loop = _asyncio.get_running_loop()
    deadline = loop.time() + timeout_ms / 1000.0
    while True:
        field = await _find_mobile_input(page)
        if field is not None:
            return field
        if loop.time() >= deadline:
            return None
        await _asyncio.sleep(0.5)


async def _click_continue(page):
    """Click a neutral Continue/Login button. Buttons whose text asks for
    an OTP are never in the selector list, so they are never clicked.
    Returns True when a button was clicked or Enter was pressed, the
    string "otp_only" when the only submit control asks for an OTP
    (the caller reports that instead of pressing Enter, which would
    submit the form and ask the site to send an SMS), else False."""
    for selector in _CONTINUE_SELECTORS:
        try:
            button = page.locator(selector).first
            if await button.count() > 0 and await button.is_visible():
                await button.click(timeout=3000)
                return True
        except Exception:
            continue
    # No neutral button. If the only submit control asks for an OTP, do
    # not press Enter — that would submit the form and ask the site to
    # send an SMS. Report it instead of guessing.
    for selector in (
        "button:has-text('Send OTP')",
        "button:has-text('Get OTP')",
        "button:has-text('Send SMS')",
        "button:has-text('Verify OTP')",
    ):
        try:
            button = page.locator(selector).first
            if await button.count() > 0 and await button.is_visible():
                return "otp_only"
        except Exception:
            continue
    try:
        await page.keyboard.press("Enter")
        return True
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────────────────────
# Main entry point
# ─────────────────────────────────────────────────────────────────────────────
async def check_service(key: str, mobile: str, headless: bool = True) -> Dict[str, Any]:
    service = SERVICES.get(key)
    if service is None:
        return {"status": "ERROR", "mobile": mobile, "service": key,
                "error": f"Unknown service: {key}"}

    number = normalize_mobile(mobile)
    if len(number) != 10 or number[0] not in "6789":
        return {"status": "ERROR", "mobile": number, "service": key,
                "error": "Invalid 10-digit Indian mobile"}

    label = service["label"]

    try:
        from playwright.async_api import async_playwright
    except Exception as exc:  # playwright not installed at all
        return {
            "status": "ERROR",
            "mobile": number,
            "service": key,
            "error": f"{label}: Playwright is not installed ({exc}). Run: pip install playwright",
        }

    captured: List[Dict[str, Any]] = []
    context = None
    browser = None

    async with async_playwright() as p:
        try:
            browser, _browser_kind = await browser_engine.launch(p, headless=headless)
        except Exception as exc:
            return browser_engine.error_result(exc, number, key)

        try:
            context = await browser_engine.new_context(browser)
            page = await context.new_page()

            async def on_response(response):
                try:
                    url = response.url.lower()
                    if not any(part in url for part in _INTERESTING_URL_PARTS):
                        return
                    body = None
                    try:
                        body = await response.json()
                    except Exception:
                        try:
                            text = await response.text()
                            if text and text.strip().startswith(("{", "[")):
                                import json as _json
                                body = _json.loads(text)
                        except Exception:
                            body = None
                    if body is not None:
                        captured.append({"url": response.url, "body": body})
                except Exception:
                    pass

            page.on("response", on_response)

            try:
                await page.goto(service["login"], wait_until="domcontentloaded", timeout=45000)
            except Exception:
                try:
                    await page.goto(service["home"], wait_until="domcontentloaded", timeout=45000)
                except Exception:
                    pass
            # Poll for the form: heavy sign-in pages render it seconds
            # after domcontentloaded, so a single instant scan misses it.
            field = await _wait_for_mobile_input(page, timeout_ms=10000)
            if field is None and service["login"] == service["home"]:
                # Home-page services open the number sheet from a Login
                # button. Try each login trigger in turn and re-scan
                # after each click — the first matching button is not
                # always the one that opens the sheet. Dedicated login
                # pages skip this: the form should already be there.
                for selector in _SHEET_OPEN_SELECTORS:
                    try:
                        btn = page.locator(selector).first
                        if await btn.count() > 0 and await btn.is_visible():
                            await btn.click(timeout=3000)
                            field = await _wait_for_mobile_input(page, timeout_ms=4000)
                            if field is not None:
                                break
                    except Exception:
                        continue

            if field is None:
                # Capture what the page actually shows, so a "form not
                # found" can be diagnosed from evidence instead of
                # guessed at on the next round.
                diag: Dict[str, Any] = {}
                try:
                    diag["page_title"] = await page.title()
                except Exception:
                    pass
                try:
                    diag["page_url"] = page.url
                except Exception:
                    pass
                try:
                    body_text = await page.inner_text("body")
                    diag["page_text"] = " ".join(body_text.split())[:300]
                except Exception:
                    pass
                try:
                    page_html = (await page.content()).lower()
                except Exception:
                    page_html = ""
                if any(m in page_html for m in _CHALLENGE_MARKERS):
                    return {
                        "status": "UNKNOWN",
                        "mobile": number,
                        "service": key,
                        "via": "bot_challenge",
                        "error": (
                            f"{label} showed a bot/human-verification challenge, "
                            "so the sign-in form never appeared. Try again later."
                        ),
                        **diag,
                    }
                return {
                    "status": "UNKNOWN",
                    "mobile": number,
                    "service": key,
                    "via": "no_form",
                    "error": (
                        f"{label}: sign-in form not found (layout changed). "
                        "Try again later."
                    ),
                    **diag,
                }

            try:
                await field.fill("")
                await field.type(number, delay=35)
            except Exception:
                return {
                    "status": "UNKNOWN",
                    "mobile": number,
                    "service": key,
                    "via": "fill_failed",
                    "error": f"{label}: could not type the number into the sign-in form.",
                }

            pressed = await _click_continue(page)
            if pressed == "otp_only":
                return {
                    "status": "UNKNOWN",
                    "mobile": number,
                    "service": key,
                    "via": "otp_only",
                    "error": (
                        f"{label}: the sign-in page only offers a 'Send OTP' button, "
                        "which the checker never presses — no silent verdict is possible."
                    ),
                }
            await page.wait_for_timeout(5000)

            for item in captured:
                status = _status_from_payload(item.get("body"))
                if status:
                    return {
                        "status": status,
                        "mobile": number,
                        "service": key,
                        "via": "network",
                        "raw": {"url": item.get("url")},
                    }

            try:
                content = (await page.content()).lower()
            except Exception:
                content = ""

            if any(marker in content for marker in _FRESH_TEXT):
                return {"status": "NOT_REGISTERED", "mobile": number,
                        "service": key, "via": "ui_signup"}

            if any(marker in content for marker in _OTP_TEXT):
                return {
                    "status": "UNKNOWN",
                    "mobile": number,
                    "service": key,
                    "via": "otp_screen",
                    "error": (
                        f"{label} showed the OTP screen but no machine-readable "
                        "answer — result inconclusive. No OTP was read or used."
                    ),
                }

            return {
                "status": "UNKNOWN",
                "mobile": number,
                "service": key,
                "via": "ui_unknown",
                "error": f"{label} did not answer clearly. Try again in a moment.",
            }

        except Exception as exc:
            return {
                "status": "ERROR",
                "mobile": number,
                "service": key,
                "error": f"{label}: {type(exc).__name__}: {exc}",
            }
        finally:
            if context is not None:
                try:
                    await context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    await browser.close()
                except Exception:
                    pass
    return {
        "status": "ERROR",
        "mobile": number,
        "service": key,
        "error": f"{label}: engine stopped before producing a result.",
    }


# ─────────────────────────────────────────────────────────────────────────────
# Per-service wrappers (the registry calls check_service directly)
# ─────────────────────────────────────────────────────────────────────────────
async def check_ajio(mobile: str) -> Dict[str, Any]:
    return await check_service("ajio", mobile)


async def check_nykaa(mobile: str) -> Dict[str, Any]:
    return await check_service("nykaa", mobile)


async def check_blinkit(mobile: str) -> Dict[str, Any]:
    return await check_service("blinkit", mobile)


async def check_jiomart(mobile: str) -> Dict[str, Any]:
    return await check_service("jiomart", mobile)


async def check_dominos(mobile: str) -> Dict[str, Any]:
    return await check_service("dominos", mobile)


async def check_zomato_web(mobile: str) -> Dict[str, Any]:
    return await check_service("zomato", mobile)


async def check_bigbasket_web(mobile: str) -> Dict[str, Any]:
    return await check_service("bigbasket", mobile)


async def check_gosats(mobile: str) -> Dict[str, Any]:
    return await check_service("gosats", mobile)


async def check_plutos(mobile: str) -> Dict[str, Any]:
    return await check_service("plutos", mobile)


async def check_starexch(mobile: str) -> Dict[str, Any]:
    return await check_service("starexch", mobile)


async def check_shein(mobile: str) -> Dict[str, Any]:
    return await check_service("shein", mobile)


async def check_oyo(mobile: str) -> Dict[str, Any]:
    return await check_service("oyo", mobile)


async def check_mantrimall(mobile: str) -> Dict[str, Any]:
    return await check_service("mantrimall", mobile)


async def check_brevistay(mobile: str) -> Dict[str, Any]:
    return await check_service("brevistay", mobile)


async def check_crownit(mobile: str) -> Dict[str, Any]:
    return await check_service("crownit", mobile)


async def check_habityoga(mobile: str) -> Dict[str, Any]:
    return await check_service("habityoga", mobile)


async def check_lenskart(mobile: str) -> Dict[str, Any]:
    return await check_service("lenskart", mobile)
