"""Uber registration check (browser engine — no silent HTTP path exists).

Why there is no direct-HTTP engine: Uber's rider login is served by
auth.uber.com and its phone-submit step (POST /v2/submit-form, screen
``PHONE_NUMBER_INITIAL``) requires a solved Arkose challenge token
(``x-uber-challenge-token``, provider ``ARKOSE_TOKEN``) — the token is
minted by the challenge widget in a real browser. In the Uber-Proo bot
the token comes from the Mini App client after the user solves the
challenge in their own browser. Direct HTTP therefore cannot submit a
phone number at all. There is also no public Uber endpoint that answers
"is this number registered" without logging in: Uber's own help says
creating an account or signing in sends a text SMS verification code
to the number.

How this engine works (browser only): it opens https://auth.uber.com/v2/,
types the 10-digit number, presses Continue, and reads the screen Uber
lands on:

* OTP / verification-code entry screen  -> REGISTERED (an Uber account
  exists for this number)
* "couldn't find an account" / sign-up screen -> NOT_REGISTERED
* security challenge shown -> UNKNOWN (cannot answer without a human
  solving the challenge in a real browser)

OTP safety: the engine NEVER fills in, reads or uses any OTP, never
clicks Resend, and never goes past the code screen. But be honest about
the limit — stronger than the generic-probe caveat: on Uber, pressing
Continue IS the step that makes Uber send its own sign-in SMS to a
registered number (that is the whole login flow, not a maybe). This
engine therefore only runs when a browser is available (otherwise the
platform reports needs_setup and the engine is never attempted), and
only check numbers you own or have permission to check.

This is deliberately NOT a generic-probe service: like Zepto, Uber's
Continue step sends an OTP, so the generic probe must not be used for
it. Uber gets a dedicated engine that reads the post-Continue screen
instead of guessing from a button label.
"""

from __future__ import annotations

from typing import Any, Dict

try:  # package import path (backend/nexchecker/)
    from . import browser as browser_engine
except Exception:  # pragma: no cover - standalone script run
    import browser as browser_engine  # type: ignore

LOGIN_URL = "https://auth.uber.com/v2/"

# Markers in the page text after pressing Continue (all lower-cased).
# Order matters: the OTP screen is checked first because it is the
# unambiguous "an account exists" answer.
_OTP_MARKERS = (
    "verification code",
    "enter the code",
    "4-digit code",
    "we sent a code",
    "we've sent a code",
    "enter the 4-digit",
    "enter verification code",
)
_NOT_FOUND_MARKERS = (
    "couldn't find an account",
    "could not find an account",
    "no account found",
    "we can't find an account",
    "create an account",
    "sign up to ride",
    "let's get started",
)
_CHALLENGE_MARKERS = (
    "verify you are human",
    "are you a robot",
    "security check",
    "unusual traffic",
    "captcha",
    "challenge",
)


def normalize_mobile(mobile: str) -> str:
    digits = "".join(c for c in str(mobile) if c.isdigit())
    if len(digits) >= 10:
        return digits[-10:]
    return digits


def _classify(page_text: str) -> tuple[str, str]:
    """Map the post-Continue screen text to (status, detail)."""
    text = " ".join((page_text or "").lower().split())
    if any(m in text for m in _CHALLENGE_MARKERS):
        return (
            "UNKNOWN",
            "Uber showed a security challenge (Arkose captcha) — the check "
            "cannot proceed without a human solving it in a real browser.",
        )
    if any(m in text for m in _OTP_MARKERS):
        return (
            "REGISTERED",
            "Uber asked for a verification code for this number. No OTP was "
            "read or used; Uber sends its own sign-in SMS when Continue is "
            "pressed, so only check numbers you own.",
        )
    if any(m in text for m in _NOT_FOUND_MARKERS):
        return (
            "NOT_REGISTERED",
            "Uber did not find an account for this number (sign-up screen).",
        )
    return (
        "UNKNOWN",
        "Uber's answer after Continue was not readable — the login page "
        "may have changed. No verdict was guessed.",
    )


async def check_uber(mobile: str) -> Dict[str, Any]:
    mobile = normalize_mobile(mobile)

    if len(mobile) != 10 or mobile[0] not in "6789":
        return {
            "status": "ERROR",
            "mobile": mobile,
            "service": "uber",
            "error": "Need a valid 10-digit Indian mobile (starts 6-9)",
        }

    try:
        from playwright.async_api import async_playwright
    except Exception as exc:  # playwright not installed at all
        return {
            "status": "ERROR",
            "mobile": mobile,
            "service": "uber",
            "error": f"Playwright is not installed ({exc}). Run: pip install playwright",
        }

    async with async_playwright() as p:
        try:
            browser, _browser_kind = await browser_engine.launch(p)
        except Exception as exc:
            return browser_engine.error_result(exc, mobile, "uber")
        try:
            context = await browser_engine.new_context(browser)
        except Exception as exc:
            try:
                await browser.close()
            except Exception:
                pass
            return browser_engine.error_result(exc, mobile, "uber")

        page = await context.new_page()

        try:
            await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
            # Local Chromium on Render free renders slowly (AJIO took 76s
            # vs 40s on Browserless), so give the login form more time.
            await page.wait_for_timeout(5000)

            # The phone field on auth.uber.com is a tel input. Try the
            # specific selectors first, then fall back to any visible
            # tel/text input on the page.
            phone_input = None
            for selector in (
                'input[type="tel"]',
                'input[inputmode="tel"]',
                'input[name*="phone" i]',
                'input[placeholder*="phone" i]',
                'input[aria-label*="phone" i]',
            ):
                try:
                    loc = page.locator(selector).first
                    await loc.wait_for(state="visible", timeout=8000)
                    phone_input = loc
                    break
                except Exception:
                    continue
            if phone_input is None:
                # Capture what page actually loaded — on a slow instance
                # the field may render late, or a challenge/block page may
                # have replaced the login form entirely.
                page_state = {}
                try:
                    page_state["page_title"] = await page.title()
                except Exception:
                    pass
                try:
                    page_state["page_url"] = page.url
                except Exception:
                    pass
                try:
                    page_state["page_text"] = await page.evaluate(
                        "() => (document.body ? document.body.innerText : '').slice(0, 300)"
                    )
                except Exception:
                    pass
                # Uber shows a bot-verification page ("Just a moment...",
                # "Performing security verification") on flagged datacenter
                # IPs instead of the login form — name it honestly instead
                # of blaming a changed login page.
                haystack = (
                    str(page_state.get("page_title", ""))
                    + " "
                    + str(page_state.get("page_text", ""))
                ).lower()
                if any(
                    marker in haystack
                    for marker in (
                        "just a moment",
                        "security verification",
                        "verify you are human",
                        "verify you're human",
                        "are you a robot",
                        "captcha",
                        "not a bot",
                        "malicious bots",
                        "security check",
                    )
                ):
                    await browser.close()
                    return {
                        "status": "UNKNOWN",
                        "mobile": mobile,
                        "service": "uber",
                        "via": "bot_challenge",
                        "error": (
                            "Uber showed a bot/human-verification challenge, "
                            "so the sign-in form never appeared. Try again later."
                        ),
                        **page_state,
                    }
                await browser.close()
                return {
                    "status": "UNKNOWN",
                    "mobile": mobile,
                    "service": "uber",
                    "error": "Could not find Uber's phone field — Uber may "
                    "have changed its login page.",
                    **page_state,
                }

            await phone_input.click()
            await phone_input.fill(mobile)

            # Press Continue — the neutral button. Never click anything
            # labelled OTP / Send code / Resend, and never touch a code
            # field. Note the honest limit: on Uber, Continue itself is
            # the step that sends Uber's sign-in SMS to a registered
            # number (see the module docstring).
            clicked = False
            for attempt in (
                lambda: page.get_by_role("button", name="Continue").first.click(timeout=5000),
                lambda: page.locator('button:has-text("Continue")').first.click(timeout=5000),
                lambda: page.locator('button[type="submit"]').first.click(timeout=5000),
            ):
                try:
                    await attempt()
                    clicked = True
                    break
                except Exception:
                    continue
            if not clicked:
                await browser.close()
                return {
                    "status": "UNKNOWN",
                    "mobile": mobile,
                    "service": "uber",
                    "error": "Could not press Continue on Uber's login page.",
                }

            await page.wait_for_timeout(3500)
            try:
                page_text = await page.inner_text("body")
            except Exception:
                page_text = ""
            await browser.close()

            status, detail = _classify(page_text)
            result: Dict[str, Any] = {
                "status": status,
                "mobile": mobile,
                "service": "uber",
                "detail": detail,
            }
            if status == "REGISTERED":
                result["registered"] = True
                result["fresh"] = False
            elif status == "NOT_REGISTERED":
                result["registered"] = False
                result["fresh"] = True
            else:
                result["registered"] = False
                result["fresh"] = False
            return result

        except Exception as exc:
            try:
                await browser.close()
            except Exception:
                pass
            return {
                "status": "ERROR",
                "mobile": mobile,
                "service": "uber",
                "error": f"{type(exc).__name__}: {exc}",
            }
