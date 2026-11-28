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
