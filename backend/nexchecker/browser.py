"""Shared browser launcher for the vendored NexChecker engines (PRO X).

Adapted from NexChecker's ``checkers/browser_engine.py``. Differences:

* **Remote browser support** — when the ``NEX_BROWSER_WS_URL`` env var is
  set, engines connect to that remote Chromium instead of launching a local
  one. This is the supported path for the Render free plan: the user runs the
  browser on their own always-free Oracle VM and PRO X connects to it.
  The endpoint is a Playwright browser-server WebSocket URL
  (``ws://host:port``) — start one on the VM with e.g.
  ``npx playwright run-server --port 8080 --host 0.0.0.0`` — or a
  Chrome DevTools (CDP) endpoint (``http://host:port``), which is tried as a
  fallback. No host, IP or credential is hardcoded here; the URL comes only
  from the environment.
* **No auto-download.** NexChecker's launcher downloads Chromium on first
  use. PRO X deliberately does not: the Render free plan is ephemeral and
  512 MB, so a download would fail or be wiped on every restart. If no
  browser is available the engines report ``needs_setup`` honestly.
* No background install/probe threads — readiness is a cheap file/env
  check; a real launch failure is reported by the check itself.

No check here ever sends an SMS or OTP. The browser only opens a site's
public sign-in page and reads the registered/new-user answer the site
itself returns.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:  # shared browser identity (vendored checkers/user_agent.py)
    from .user_agent import ACCEPT_LANGUAGE, DESKTOP_USER_AGENT, SEC_HEADERS
except Exception:  # pragma: no cover - standalone import
    from user_agent import ACCEPT_LANGUAGE, DESKTOP_USER_AGENT, SEC_HEADERS  # type: ignore

_EXTRA_HTTP_HEADERS = {
    **SEC_HEADERS,
    "accept-language": ACCEPT_LANGUAGE,
}

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-notifications",
    "--disable-popup-blocking",
    # Low-memory mode for a local browser on Render free (512 MB): the
    # instance OOM-killed twice on 2026-12-04 with a full Chromium. A
    # single-process renderer plus a capped V8 heap keeps one tab inside
    # the budget; a renderer crash just fails that one check honestly.
    "--single-process",
    "--no-zygote",
    "--disable-extensions",
    "--js-flags=--max-old-space-size=128",
]

_CONTEXT_DEFAULTS: Dict[str, Any] = {
    "user_agent": DESKTOP_USER_AGENT,
    "extra_http_headers": _EXTRA_HTTP_HEADERS,
    "viewport": {"width": 1366, "height": 800},
    "locale": "en-IN",
    "timezone_id": "Asia/Kolkata",
}


# The checker only reads the sign-in form — it never needs pictures, video
# or fonts. Blocking those resources makes heavy pages load far faster on
# a small/slow browser (the self-hosted Browserless on Render free needed
# >90s for AJIO). CSS is deliberately NOT blocked: it decides visibility.
_BLOCKED_RESOURCE_RE = re.compile(
    r"\.(png|jpe?g|gif|webp|svg|ico|mp4|webm|woff2?|ttf|otf)(\?|#|$)",
    re.IGNORECASE,
)


async def _abort_resource(route) -> None:
    await route.abort()

_STEALTH_SCRIPT = (
    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    "Object.defineProperty(navigator, 'languages', {get: () => ['en-IN', 'en-GB', 'en']});"
    "Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});"
    "Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});"
    "Object.defineProperty(navigator, 'deviceMemory', {get: () => 8});"
    "window.chrome = window.chrome || {runtime: {}};"
)

# Remote Playwright/Chromium endpoint. Example values (set in Render
# Environment, never in code):
#   ws://<oracle-vm-host>:8080        (playwright run-server)
#   http://<oracle-vm-host>:9222       (chrome --remote-debugging-port=9222, CDP)
REMOTE_BROWSER_ENV = "NEX_BROWSER_WS_URL"


class BrowserUnavailable(RuntimeError):
    """Raised when no browser could be started for a check."""

    def __init__(self, message: str, hint: str = "", errors: Optional[List[str]] = None):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.errors = errors or []

    def user_error(self) -> str:
        text = self.message
        if self.hint and self.hint not in text:
            text = f"{text} ({self.hint})"
        if self.errors:
            text = f"{text} [tried: {'; '.join(self.errors)}]"
        return text


# ─────────────────────────────────────────────────────────────────────────────
# Detection helpers (cheap file/env checks only — safe on the event loop)
# ─────────────────────────────────────────────────────────────────────────────
def remote_browser_url() -> str:
    """The configured remote browser endpoint, or '' when unset."""
    return (os.getenv(REMOTE_BROWSER_ENV) or "").strip()


def _playwright_package_installed() -> bool:
    try:
        import playwright  # noqa: F401

        return True
    except Exception:
        return False


def _browser_roots() -> List[Path]:
    roots: List[Path] = []
    env = os.getenv("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env:
        roots.append(Path(env))
    roots.append(Path.home() / ".cache" / "ms-playwright")
    roots.append(Path("/ms-playwright"))
    local_app = os.getenv("LOCALAPPDATA", "")
    if local_app:
        roots.append(Path(local_app) / "ms-playwright")
    return [r for r in roots if str(r) not in ("", ".")]


def _bundled_chromium_installed() -> bool:
    """True when Playwright's own Chromium/headless-shell build is on disk."""
    for root in _browser_roots():
        try:
            if not root.is_dir():
                continue
            for child in root.iterdir():
                if child.name.lower().startswith("chromium"):
                    return True
        except Exception:
            continue
    return False


_SYSTEM_BROWSER_PATHS = {
    "chrome": [
        "/opt/google/chrome/chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/snap/bin/chromium",
    ],
    "msedge": [
        "/opt/microsoft/msedge/msedge",
        "/usr/bin/microsoft-edge",
    ],
}


def _system_browser(name: str) -> Optional[str]:
    for candidate in _SYSTEM_BROWSER_PATHS.get(name, []):
        if candidate and Path(candidate).is_file():
            return candidate
    if shutil.which("google-chrome") or shutil.which("chromium"):
        return shutil.which("google-chrome") or shutil.which("chromium")
    return None


def system_chrome_path() -> Optional[str]:
    return _system_browser("chrome")


def system_edge_path() -> Optional[str]:
    return _system_browser("msedge")


def local_browser_present() -> bool:
    """True when a usable browser exists on this machine (bundled/Chrome/Edge)."""
    return bool(_bundled_chromium_installed() or system_chrome_path() or system_edge_path())


def browser_available() -> bool:
    """True when a browser engine can be started: the Playwright package is
    installed AND (a remote endpoint is configured or a local browser is
    present). Every launch path goes through Playwright, so without the
    package no engine can start — reporting available then would be a fake
    verdict. A configured remote endpoint counts as available here — if it
    is actually down, the check itself fails with the real connection error
    instead of a fake verdict."""
    if not _playwright_package_installed():
        return False
    if remote_browser_url():
        return True
    return local_browser_present()


def browser_status() -> Dict[str, Any]:
    """Small JSON-safe snapshot for /api/nex/platforms and readiness."""
    ws_url = remote_browser_url()
    local = local_browser_present()
    return {
        "remote_configured": bool(ws_url),
        # The host part is never echoed back — only that one is configured.
        "remote_endpoint": ("configured" if ws_url else None),
        "local_available": local,
        "playwright_installed": _playwright_package_installed(),
        "available": bool(ws_url or local),
    }


def setup_hint() -> str:
    """One sentence explaining what to do when no browser can start."""
    if remote_browser_url():
        return (
            "A remote browser is configured (NEX_BROWSER_WS_URL) but the "
            "connection failed — check that the browser server is running on "
            "the Oracle VM and reachable from Render."
        )
    if not _playwright_package_installed():
        return (
            "Needs a real browser (Playwright Chromium). Not available on the "
            "Render free plan (no Chromium, 512 MB RAM). Point PRO X at a "
            "remote browser instead: set NEX_BROWSER_WS_URL to your Oracle VM "
            "browser endpoint (ws://host:port) in Render Environment and redeploy."
        )
    return (
        "Needs a real browser (Playwright Chromium). Not available on the "
        "Render free plan (no Chromium, 512 MB RAM). Point PRO X at a remote "
        "browser instead: set NEX_BROWSER_WS_URL to your Oracle VM browser "
        "endpoint (ws://host:port) in Render Environment and redeploy, or run "
        "PRO X on a machine with Chrome installed."
    )


# ─────────────────────────────────────────────────────────────────────────────
# Launch
# ─────────────────────────────────────────────────────────────────────────────
def _looks_like_missing_browser(error: BaseException) -> bool:
    text = f"{type(error).__name__}: {error}".lower()
    return any(
        marker in text
        for marker in (
            "executable doesn't exist",
            "executable doesn\u2019t exist",
            "distribution 'chrome' is not found",
            "distribution 'msedge' is not found",
            "download new browsers",
            "playwright install",
        )
    )


def _with_playwright_path(ws_url: str) -> str:
    """Insert the /chromium/playwright path for Playwright's native protocol.

    Browserless's default endpoint speaks CDP; its native Playwright
    endpoint is the same host with a /chromium/playwright path. A URL that
    already carries a path is left alone.
    """
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(ws_url)
    if parts.path not in ("", "/"):
        return ws_url
    return urlunsplit((parts.scheme, parts.netloc, "/chromium/playwright", parts.query, parts.fragment))


async def _connect_remote(playwright, ws_url: str):
    """Connect to the remote browser.

    A bare WebSocket URL (e.g. Browserless wss://host?token=...) speaks
    CDP by default, so connect_over_cdp() takes that URL directly — never
    convert it to http:// (that breaks the CDP handshake). Playwright's
    own server protocol (connect()) needs a /chromium/playwright path, so
    that variant is tried second. An http(s):// URL is a self-hosted CDP
    endpoint and goes straight to connect_over_cdp().
    """
    errors: List[str] = []
    if ws_url.startswith(("ws://", "wss://")):
        try:
            browser = await playwright.chromium.connect_over_cdp(ws_url)
            return browser, "remote (cdp)"
        except Exception as exc:
            errors.append(f"cdp: {type(exc).__name__}: {str(exc)[:200]}")
        native_url = _with_playwright_path(ws_url)
        if native_url != ws_url:
            try:
                browser = await playwright.chromium.connect(native_url)
                return browser, "remote (playwright ws)"
            except Exception as exc:
                errors.append(f"playwright ws: {type(exc).__name__}: {str(exc)[:200]}")
    else:  # http(s):// — treat as a CDP endpoint
        try:
            browser = await playwright.chromium.connect_over_cdp(ws_url)
            return browser, "remote (cdp)"
        except Exception as exc:
            errors.append(f"cdp: {type(exc).__name__}: {str(exc)[:200]}")
    raise BrowserUnavailable(
        "Could not connect to the remote browser at NEX_BROWSER_WS_URL",
        hint=setup_hint(),
        errors=errors,
    )


async def launch(
    playwright,
    headless: bool = True,
    args: Optional[List[str]] = None,
) -> Tuple[Any, str]:
    """Start the best available browser and return ``(browser, kind)``.

    Order: remote endpoint (``NEX_BROWSER_WS_URL``) first when set, then
    local Playwright Chromium, then system Chrome, then Edge. Raises
    :class:`BrowserUnavailable` when nothing can start. Never downloads a
    browser automatically.
    """
    launch_args = list(args if args is not None else LAUNCH_ARGS)

    ws_url = remote_browser_url()
    if ws_url:
        return await _connect_remote(playwright, ws_url)

    errors: List[str] = []
    attempts: List[Tuple[str, Dict[str, Any]]] = [("chromium", {})]
    if system_chrome_path():
        attempts.append(("Google Chrome", {"channel": "chrome"}))
    if system_edge_path():
        attempts.append(("Microsoft Edge", {"channel": "msedge"}))
    if not system_chrome_path():
        attempts.append(("Google Chrome", {"channel": "chrome"}))
    if not system_edge_path():
        attempts.append(("Microsoft Edge", {"channel": "msedge"}))

    for kind, extra in attempts:
        try:
            browser = await playwright.chromium.launch(
                headless=headless, args=launch_args, **extra
            )
            return browser, kind
        except Exception as exc:  # keep trying the next option
            errors.append(f"{kind}: {type(exc).__name__}: {str(exc)[:220]}")

    raise BrowserUnavailable(
        "No browser could be started for this engine",
        hint=setup_hint(),
        errors=errors,
    )


async def new_context(browser, **overrides: Any):
    """Create a realistic desktop context with light anti-detection patches."""
    options = dict(_CONTEXT_DEFAULTS)
    options.update(overrides)
    context = await browser.new_context(**options)
    try:
        await context.add_init_script(_STEALTH_SCRIPT)
    except Exception:
        pass
    try:
        await context.route(_BLOCKED_RESOURCE_RE, _abort_resource)
    except Exception:
        pass
    return context


def error_result(exc: BaseException, mobile: str, service: str = "") -> Dict[str, Any]:
    """Uniform engine error dict for the API, with an actionable hint."""
    if isinstance(exc, BrowserUnavailable):
        message = exc.user_error()
    else:
        message = f"{type(exc).__name__}: {str(exc)[:300]}"
    result: Dict[str, Any] = {"status": "ERROR", "mobile": mobile, "error": message}
    if service:
        result["service"] = service
    hint = setup_hint()
    if hint:
        result["setup_hint"] = hint
    return result
