"""Pages and the SPA catch-all (registered LAST).

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core.config import FRONTEND_DIR
from core.config import _SAFE_FLAT_ASSETS
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pathlib import Path
import os
from fastapi import APIRouter

router = APIRouter()


@router.get('/')
async def dashboard():
    return FileResponse(os.path.join(FRONTEND_DIR, 'dashboard.html'))

@router.get('/api-check')
async def api_check_page():
    return FileResponse(os.path.join(FRONTEND_DIR, 'api-check.html'))

@router.get('/v3')
async def serve_dashboard_v3():
    return RedirectResponse(url='/', status_code=302)

@router.get('/v2')
async def serve_dashboard_v2():
    """Serve the new V2 dark glassmorphism dashboard."""
    p = Path(FRONTEND_DIR) / 'dashboard_v2.html'
    if p.is_file():
        return FileResponse(str(p))
    return FileResponse(os.path.join(FRONTEND_DIR, 'dashboard.html'))

@router.get('/manifest.json')
async def pwa_manifest():
    p = Path(FRONTEND_DIR) / 'manifest.json'
    if p.is_file():
        return FileResponse(str(p), media_type='application/manifest+json')
    return {'name': 'PRO X AdvancedPanel', 'short_name': 'PRO X', 'start_url': '/', 'display': 'standalone'}

@router.get('/{account_slot}')
async def spa_account_root(account_slot: str):
    if account_slot in ('api', 'frontend', 'api-check', 'docs', 'openapi.json', 'redoc'):
        raise HTTPException(404)
    if account_slot in _SAFE_FLAT_ASSETS:
        for _candidate in (Path(FRONTEND_DIR) / account_slot, Path(FRONTEND_DIR) / 'assets' / 'css' / account_slot, Path(FRONTEND_DIR) / 'assets' / 'js' / account_slot):
            if _candidate.is_file():
                return FileResponse(str(_candidate))
    return FileResponse(os.path.join(FRONTEND_DIR, 'dashboard.html'))

@router.get('/{account_slot}/{sub_route:path}')
async def spa_account_subroute(account_slot: str, sub_route: str):
    if account_slot in ('api', 'frontend'):
        raise HTTPException(404)
    return FileResponse(os.path.join(FRONTEND_DIR, 'dashboard.html'))
