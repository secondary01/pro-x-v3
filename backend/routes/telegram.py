"""Telegram provider and send endpoints.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core.auth import require_dashboard_auth
from core.db import db_conn
from core.helpers import audit_event
from core.models import ProviderDiscovery
from core.models import ProviderSelection
from core.models import TelegramSmsEvent
from core.models import TelegramTestRequest
from core.telegram_send import _server_forward_sms
from core.telegram_send import _telegram_send
from core.telegram_send import telegram_settings
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi import APIRouter

router = APIRouter()


@router.post('/api/telegram/providers/discover', dependencies=[Depends(require_dashboard_auth)])
async def discover_telegram_providers(payload: ProviderDiscovery):
    clean, seen = ([], set())
    for raw in payload.senders:
        sender = str(raw).strip()[:180]
        key = sender.casefold()
        if sender and key not in seen:
            seen.add(key)
            clean.append(sender)
    with db_conn() as conn:
        for sender in clean:
            exists = conn.execute('SELECT 1 FROM telegram_providers WHERE sender=? COLLATE NOCASE LIMIT 1', (sender,)).fetchone()
            if not exists:
                conn.execute('INSERT INTO telegram_providers(sender,selected) VALUES(?,0)', (sender,))
        rows = conn.execute('SELECT sender,selected FROM telegram_providers ORDER BY sender COLLATE NOCASE').fetchall()
    return {'ok': True, 'discovered': len(clean), 'providers': [{'sender': r[0], 'selected': bool(r[1])} for r in rows]}

@router.get('/api/telegram/providers', dependencies=[Depends(require_dashboard_auth)])
async def get_telegram_providers():
    with db_conn() as conn:
        rows = conn.execute('SELECT sender,selected FROM telegram_providers ORDER BY sender COLLATE NOCASE').fetchall()
        all_row = conn.execute('SELECT all_selected FROM telegram_provider_state WHERE id=1').fetchone()
    return {'providers': [{'sender': r[0], 'selected': bool(r[1])} for r in rows], 'all_providers': bool(all_row[0]) if all_row else False}

@router.put('/api/telegram/providers', dependencies=[Depends(require_dashboard_auth)])
async def save_telegram_providers(payload: ProviderSelection):
    clean, seen = ([], set())
    for raw in payload.senders:
        sender = str(raw).strip()[:180]
        key = sender.casefold()
        if sender and key not in seen:
            seen.add(key)
            clean.append(sender)
    with db_conn() as conn:
        canonical = []
        for sender in clean:
            existing = conn.execute('SELECT sender FROM telegram_providers WHERE sender=? COLLATE NOCASE LIMIT 1', (sender,)).fetchone()
            value = existing[0] if existing else sender
            if not existing:
                conn.execute('INSERT INTO telegram_providers(sender,selected) VALUES(?,0)', (value,))
            canonical.append(value)
        conn.execute('UPDATE telegram_providers SET selected=0')
        for sender in canonical:
            conn.execute('UPDATE telegram_providers SET selected=1 WHERE sender=? COLLATE NOCASE', (sender,))
        conn.execute('UPDATE telegram_provider_state SET all_selected=? WHERE id=1', (1 if payload.all_providers else 0,))
    audit_event('telegram.providers.update', f'count={len(canonical)} all={payload.all_providers}')
    return {'ok': True, 'selected': canonical, 'all_providers': payload.all_providers}

@router.get('/api/telegram/status', dependencies=[Depends(require_dashboard_auth)])
async def telegram_status():
    token, chats, filters = telegram_settings()
    return {'configured': bool(token and chats), 'chat_count': len(chats), 'sender_filters': filters, 'message': 'Configured' if token and chats else 'Add bot token and chat IDs to backend/.env'}

@router.post('/api/telegram/test', dependencies=[Depends(require_dashboard_auth)])
async def telegram_test(payload: TelegramTestRequest):
    sent = await _telegram_send(payload.message.strip() or 'PRO X Telegram connection test')
    return {'ok': True, 'sent_to': sent}

@router.post('/api/telegram/sms', dependencies=[Depends(require_dashboard_auth)])
async def telegram_sms(payload: TelegramSmsEvent):
    result = await _server_forward_sms(payload.device_id, payload.model_dump() if hasattr(payload, 'model_dump') else payload.dict())
    return result
