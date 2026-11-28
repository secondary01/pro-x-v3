"""Health, readiness, metrics, services, audit, cache endpoints.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from core.auth import require_dashboard_auth
from core.config import APP_STARTED_AT
from core.config import MIN_SECONDS_BETWEEN_CHECKS
from core.config import log
from core.db import db_conn
from core.helpers import _nex_platform_summary
from core.helpers import audit_event
from core.helpers import encryption_status
from core.telegram_send import telegram_settings
from fastapi import FastAPI, HTTPException, Request, Depends, Header
import os
import time
from fastapi import APIRouter

router = APIRouter()


@router.get('/api/audit', dependencies=[Depends(require_dashboard_auth)])
async def audit_events(limit: int=100):
    limit = max(1, min(int(limit), 500))
    with db_conn() as conn:
        rows = conn.execute('SELECT at,actor,action,detail FROM audit_log ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
    return {'events': [{'at': r[0], 'actor': r[1], 'action': r[2], 'detail': r[3]} for r in rows]}

@router.get('/api/health')
async def health():
    with db_conn() as conn:
        accounts = conn.execute('SELECT COUNT(*) FROM firebase_accounts').fetchone()[0]
    token, chats, _ = telegram_settings()
    worker_ok = state._worker_is_leader and state._firebase_worker_task is not None and (not state._firebase_worker_task.done())
    db_ok = True
    try:
        with db_conn() as conn:
            conn.execute('SELECT 1').fetchone()
    except Exception:
        db_ok = False
    nex = _nex_platform_summary()
    enc = encryption_status()
    return {'ok': bool(db_ok), 'database_ok': db_ok, 'api_key_configured': bool(nex['active']), 'api_keys_count': nex['active'], 'nexchecker': {'active_platforms': nex['active'], 'total_platforms': nex['total']}, 'min_seconds_between_checks': MIN_SECONDS_BETWEEN_CHECKS, 'dashboard_auth_configured': bool(os.getenv('DASHBOARD_TOKEN', '').strip()), 'worker_running': worker_ok, 'worker_leader': bool(state._worker_is_leader), 'registered_accounts': accounts, 'telegram_configured': bool(token and chats), 'encryption_ok': enc['ok'], 'encryption_source': enc['source'], 'encryption_warning': enc['warning']}

@router.get('/api/ready')
async def readiness():
    """Readiness probe: confirms the API can reach its configured local database."""
    try:
        with db_conn() as conn:
            conn.execute('SELECT 1').fetchone()
        return {'ready': True, 'database_ok': True}
    except Exception as exc:
        log.error('readiness_failed error=%s', type(exc).__name__)
        return {'ready': False, 'database_ok': False}

@router.get('/api/metrics')
async def runtime_metrics():
    """Small, non-sensitive process metrics for deployment monitoring."""
    with db_conn() as conn:
        account_count = conn.execute('SELECT COUNT(*) FROM firebase_accounts').fetchone()[0]
    return {'uptime_seconds': round(time.monotonic() - APP_STARTED_AT, 2), 'worker_running': bool(state._worker_is_leader and state._firebase_worker_task is not None and (not state._firebase_worker_task.done())), 'registered_accounts': account_count}

@router.get('/api/me')
async def account_info():
    nex = _nex_platform_summary()
    return {'ok': True, 'service': 'prox-nexchecker', 'checker': 'nexchecker', 'active_platforms': nex['active'], 'total_platforms': nex['total']}

@router.get('/api/services')
async def services():
    nex = _nex_platform_summary()
    labels = [p['label'] for p in nex['platforms']]
    return {'services': labels, 'platforms': nex['platforms'], 'active_count': nex['active'], 'total_count': nex['total']}

@router.get('/api/cache/stats', dependencies=[Depends(require_dashboard_auth)])
async def cache_stats():
    with db_conn() as conn:
        total = conn.execute('SELECT COUNT(*) FROM check_cache').fetchone()[0]
    return {'entries': total, 'ttl_days': 7}

@router.delete('/api/cache', dependencies=[Depends(require_dashboard_auth)])
async def clear_cache():
    with db_conn() as conn:
        conn.execute('DELETE FROM check_cache')
    audit_event('cache.clear')
    return {'ok': True}
