"""Pages and the SPA catch-all (registered LAST).

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.

ANTI-EXTRACTION (2026-11-28): every frontend file is served ONLY to a
request that proves the dashboard token (Bearer / X-Api-Key / ?key= /
`prox_auth` cookie). Anonymous requests get the public login page at `/`
and 401 on every other frontend path, so `wget` can no longer download
the app. Only the login page and /api/health stay public. The login page
contains no secrets and no app code; the dashboard token itself is never
written into any served file.
"""

from pathlib import Path
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from core.auth import frontend_auth
from core.config import FRONTEND_DIR

router = APIRouter()

_LOGIN_FILE = os.path.join(FRONTEND_DIR, 'login.html')
_DASHBOARD_FILE = os.path.join(FRONTEND_DIR, 'dashboard.html')
_UNAUTHORIZED = "Unauthorized: enter a valid access token"


def _login_page():
    return FileResponse(_LOGIN_FILE, media_type='text/html')


def _dashboard_shell():
    return FileResponse(_DASHBOARD_FILE, media_type='text/html')


def _serve_frontend_file(name: str):
    """Serve one file from FRONTEND_DIR, or 404.

    No directory listing, no traversal outside the frontend directory.
    """
    base = Path(FRONTEND_DIR).resolve()
    target = (base / name).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise HTTPException(404)
    return FileResponse(str(target))


@router.get('/login')
async def login_page(request: Request):
    if frontend_auth(request):
        return RedirectResponse(url='/', status_code=302)
    return _login_page()


@router.get('/')
async def dashboard(request: Request):
    if not frontend_auth(request):
        return _login_page()
    return _dashboard_shell()


@router.get('/frontend/{path:path}')
async def frontend_asset(request: Request, path: str):
    if not frontend_auth(request):
        raise HTTPException(401, _UNAUTHORIZED)
    return _serve_frontend_file(path)


@router.get('/api-check')
async def api_check_page(request: Request):
    if not frontend_auth(request):
        raise HTTPException(401, _UNAUTHORIZED)
    return _serve_frontend_file('api-check.html')


@router.get('/v3')
async def serve_dashboard_v3(request: Request):
    if not frontend_auth(request):
        raise HTTPException(401, _UNAUTHORIZED)
    return RedirectResponse(url='/', status_code=302)


@router.get('/v2')
async def serve_dashboard_v2(request: Request):
    if not frontend_auth(request):
        raise HTTPException(401, _UNAUTHORIZED)
    p = Path(FRONTEND_DIR) / 'dashboard_v2.html'
    if p.is_file():
        return FileResponse(str(p), media_type='text/html')
    return _dashboard_shell()


@router.get('/manifest.json')
async def pwa_manifest(request: Request):
    if not frontend_auth(request):
        raise HTTPException(401, _UNAUTHORIZED)
    p = Path(FRONTEND_DIR) / 'manifest.json'
    if p.is_file():
        return FileResponse(str(p), media_type='application/manifest+json')
    return {'name': 'PRO X AdvancedPanel', 'short_name': 'PRO X', 'start_url': '/', 'display': 'standalone'}


@router.get('/{account_slot}')
async def spa_account_root(request: Request, account_slot: str):
    if account_slot in ('api', 'frontend', 'api-check', 'docs', 'openapi.json', 'redoc'):
        raise HTTPException(404)
    if not frontend_auth(request):
        raise HTTPException(401, _UNAUTHORIZED)
    return _dashboard_shell()


@router.get('/{account_slot}/{sub_route:path}')
async def spa_account_subroute(request: Request, account_slot: str, sub_route: str):
    if account_slot in ('api', 'frontend'):
        raise HTTPException(404)
    if not frontend_auth(request):
        raise HTTPException(401, _UNAUTHORIZED)
    return _dashboard_shell()
