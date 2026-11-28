"""Silent Swiggy / Toing registration check (no OTP / no SMS).

Vendored from NexChecker's ``checkers/swiggy_check.py``; the browser comes
from :mod:`browser` in this package (remote ``NEX_BROWSER_WS_URL`` when
configured, local Chromium otherwise).

How it works: the engine opens swiggy.com in the browser and calls the same
pre-OTP existence check the site itself uses —
``POST https://www.swiggy.com/dapi/auth/signin-with-check`` with
``{mobile, password: '', _csrf}`` — and reads ``data.registered`` from the
answer. That call only asks whether the number is registered; it does not
send an OTP or SMS. This is the safe read-only probe the Toing platform
needed: Toing accounts are Swiggy profile accounts (Toing auth is
``profile.swiggy.com`` sms_otp + login/verify), so the verdict reflects the
underlying Swiggy profile registration, not a Toing-specific flag.

The Toing ``otp_send`` endpoint (``GET {TOING_BASE}/sms_otp?mobile=...``)
sends a REAL OTP and is deliberately NOT used here — it must never be used
as a registration probe.
"""

from __future__ import annotations

from typing import Any, Dict

try:  # package import path (backend/nexchecker/)
    from . import browser as browser_engine
except Exception:  # pragma: no cover - standalone script run
    import browser as browser_engine  # type: ignore


def normalize_mobile(mobile: str) -> str:
    digits = "".join(c for c in str(mobile) if c.isdigit())
    if len(digits) >= 10:
        return digits[-10:]
    return digits


async def check_swiggy(mobile: str, service: str = "swiggy") -> Dict[str, Any]:
    mobile = normalize_mobile(mobile)

    if len(mobile) != 10:
        return {"status": "ERROR", "mobile": mobile, "error": "Need exactly 10 digits"}

    try:
        from playwright.async_api import async_playwright
    except Exception as exc:  # playwright not installed at all
        return {
            "status": "ERROR",
            "mobile": mobile,
            "service": service,
            "error": f"Playwright is not installed ({exc}). Run: pip install playwright",
        }

    async with async_playwright() as p:
        try:
            browser, _browser_kind = await browser_engine.launch(p)
        except Exception as exc:
            return browser_engine.error_result(exc, mobile, service)
        try:
            context = await browser_engine.new_context(browser)
        except Exception as exc:
            try:
                await browser.close()
            except Exception:
                pass
            return browser_engine.error_result(exc, mobile, service)

        page = await context.new_page()

        try:
            await page.goto("https://www.swiggy.com/", wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2500)

            result = await page.evaluate(
                """
                async () => {
                    try {
                        const res = await fetch('https://www.swiggy.com/dapi/auth/signin-with-check', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                '__fetch_req__': 'true',
                                'Platform': 'dweb'
                            },
                            body: JSON.stringify({
                                mobile: '%s',
                                password: '',
                                _csrf: window._csrfToken || ''
                            })
                        });
                        return await res.json();
                    } catch (e) {
                        return { error: e.toString() };
                    }
                }
                """
                % mobile
            )

            await browser.close()

            if isinstance(result, dict):
                data = result.get("data") or {}
                registered = data.get("registered")

                if registered is True:
                    return {
                        "status": "REGISTERED",
                        "mobile": mobile,
                        "service": service,
                        "verified": data.get("verified"),
                        "active": data.get("active"),
                    }
                if registered is False:
                    return {
                        "status": "NOT_REGISTERED",
                        "mobile": mobile,
                        "service": service,
                    }

                # fallback on statusMessage
                msg = str(result.get("statusMessage", "")).lower()
                if "already exists" in msg:
                    return {"status": "REGISTERED", "mobile": mobile, "service": service}
                if "invalid mobile" in msg:
                    return {"status": "ERROR", "mobile": mobile, "service": service,
                            "error": "Invalid mobile number"}

                return {"status": "UNKNOWN", "mobile": mobile, "service": service}

            return {"status": "ERROR", "mobile": mobile, "service": service}

        except Exception as exc:
            try:
                await browser.close()
            except Exception:
                pass
            return {"status": "ERROR", "mobile": mobile, "service": service,
                    "error": f"{type(exc).__name__}: {exc}"}


async def check_toing(mobile: str) -> Dict[str, Any]:
    """Toing (via Swiggy) — same pre-OTP existence check as Swiggy.

    Toing accounts are Swiggy profile accounts, so this answers whether the
    number has a Swiggy profile (which is what a Toing login uses). It never
    calls Toing's otp_send endpoint — that sends a real OTP.
    """
    result = await check_swiggy(mobile, service="toing")
    result["via"] = "toing-via-swiggy"
    result["detail"] = (
        "Verdict reflects the underlying Swiggy profile registration "
        "(Toing accounts are Swiggy profile accounts); no OTP was sent."
    )
    return result
