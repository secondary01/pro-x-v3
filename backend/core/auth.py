"""Dashboard auth dependency (DASHBOARD_TOKEN / VIEWER_TOKEN).

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from fastapi import FastAPI, HTTPException, Request, Depends, Header
import os
import secrets


async def require_dashboard_auth(request: Request, authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None)):
    expected = os.getenv("DASHBOARD_TOKEN", "").strip()
    viewer = os.getenv("VIEWER_TOKEN", "").strip()
    if not expected:
        # Never open by default: without a token the protected routes are
        # unavailable until DASHBOARD_TOKEN is set on the server.
        raise HTTPException(503, "Dashboard token is not configured on the server. Set DASHBOARD_TOKEN and redeploy.")
    supplied = ""
    supplied_via_query = False
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    elif x_api_key:
        supplied = x_api_key.strip()
    elif request.query_params.get("key"):
        # ?key= is kept only for GET requests (exports, SSE/EventSource
        # cannot send headers). Writes must use a Bearer / X-Api-Key header,
        # so the token never travels in a URL for state-changing calls.
        if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            raise HTTPException(401, "Unauthorized: use a Bearer or X-Api-Key header for this request")
        supplied = str(request.query_params.get("key") or "").strip()
        supplied_via_query = True
    if supplied and secrets.compare_digest(supplied, expected):
        return True
    if viewer and supplied and secrets.compare_digest(supplied, viewer):
        if request.method.upper() in ("GET", "HEAD", "OPTIONS"):
            return True
        raise HTTPException(403, "Viewer token is read-only; admin DASHBOARD_TOKEN required")
    raise HTTPException(401, "Unauthorized: enter a valid access token")


FRONTEND_AUTH_COOKIE = "prox_auth"


def _frontend_token_role(supplied: str):
    """'admin' / 'viewer' / None for a supplied dashboard token.

    Fail closed: with no DASHBOARD_TOKEN configured on the server, no
    supplied value is ever accepted.
    """
    expected = os.getenv("DASHBOARD_TOKEN", "").strip()
    viewer = os.getenv("VIEWER_TOKEN", "").strip()
    if not expected or not supplied:
        return None
    if secrets.compare_digest(supplied, expected):
        return "admin"
    if viewer and secrets.compare_digest(supplied, viewer):
        return "viewer"
    return None


def frontend_auth(request: Request) -> bool:
    """Token check for SERVING frontend files (GET pages/assets only).

    Accepts the same channels as the API (Bearer, X-Api-Key, ?key=) plus
    the `prox_auth` cookie, which the public login page sets only after
    it has verified the token against /api/stats. The cookie is never
    accepted by require_dashboard_auth, so it cannot authorise API
    writes — the app keeps using its localStorage token + Bearer header
    for all /api calls, exactly as before.
    """
    supplied = ""
    authorization = request.headers.get("authorization")
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
    elif request.headers.get("x-api-key"):
        supplied = str(request.headers.get("x-api-key") or "").strip()
    elif request.query_params.get("key"):
        supplied = str(request.query_params.get("key") or "").strip()
    elif request.cookies.get(FRONTEND_AUTH_COOKIE):
        supplied = str(request.cookies.get(FRONTEND_AUTH_COOKIE) or "").strip()
    return _frontend_token_role(supplied) is not None
