"""SMS / numbers / OTP read endpoints.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core.auth import require_dashboard_auth
from core.db import db_conn
from core.helpers import _dev_resolve_base_url
from core.helpers import _extract_otp
from core.helpers import _fetch_fleet_snapshot
from core.helpers import _now_iso
from core.models import SmsBodyStoreRequest
from core.telegram_send import _get_blocked_providers
from core.telegram_send import _is_provider_blocked
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.responses import PlainTextResponse, HTMLResponse
from typing import List, Optional, Dict, Any
import asyncio
import csv
import io
import json
import re
from fastapi import APIRouter

router = APIRouter()


@router.get('/api/sms/feed', dependencies=[Depends(require_dashboard_auth)])
async def get_sms_event_feed(limit: int=50, q: str=''):
    limit = max(1, min(int(limit), 200))
    q_s = q.strip()
    with db_conn() as conn:
        if q_s:
            like = f'%{q_s}%'
            rows = conn.execute('SELECT id, at, device_key, device_id, device_name, database_host, sender, timestamp, forwarded FROM sms_event_feed WHERE (device_id LIKE ? OR device_name LIKE ? OR sender LIKE ? OR database_host LIKE ?) ORDER BY id DESC LIMIT ?', (like, like, like, like, limit)).fetchall()
        else:
            rows = conn.execute('SELECT id, at, device_key, device_id, device_name, database_host, sender, timestamp, forwarded FROM sms_event_feed ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
    return {'ok': True, 'events': [{'id': r[0], 'at': r[1], 'device_key': r[2], 'device_id': r[3], 'device_name': r[4], 'database_host': r[5], 'sender': r[6], 'timestamp': r[7], 'forwarded': bool(r[8])} for r in rows]}

@router.get('/api/all-sms', dependencies=[Depends(require_dashboard_auth)])
@router.get('/api/v1/sms', dependencies=[Depends(require_dashboard_auth)])
async def api_get_all_sms(request: Request, limit: int=50, per_device_limit: int=50, account: str='all', device_id: str='', number: str='', phone: str='', provider: str='', sender: str='', q: str='', key: str='', otp_only: bool=False, online_only: bool=False, hide_ping: bool=True, format: str='json', refresh: bool=False, firebase_url: str='', firebase_key: str='123'):
    base_url = _dev_resolve_base_url(request)
    snap = await _fetch_fleet_snapshot(account_filter=account, per_device_limit=max(20, min(int(per_device_limit), 500)), force_refresh=refresh, adhoc_firebase_url=firebase_url, adhoc_firebase_key=firebase_key)
    raw_msgs = snap['messages']
    dev_filter = (device_id or '').strip().casefold()
    num_filter = re.sub('\\D', '', (number or phone or '').strip())[-10:]
    prov_filter = (provider or sender or '').strip().casefold()
    kw_filter = (q or key or '').strip().casefold()
    blocked_set = _get_blocked_providers()
    filtered = []
    for m in raw_msgs:
        if _is_provider_blocked(m.get('sender', ''), blocked_set):
            continue
        if hide_ping and m['is_ping']:
            continue
        if online_only and (not m['online']):
            continue
        if otp_only and (not m['is_otp']):
            continue
        if dev_filter and dev_filter not in m['device_id'].casefold() and (dev_filter not in m['device_name'].casefold()):
            continue
        if num_filter:
            phones_hay = f'{m['device_phone']} {m['sim0_phone']} {m['sim1_phone']} {m['phone_in_sms']} {m['sender']} {m['body']}'
            if num_filter not in re.sub('\\D', ' ', phones_hay):
                continue
        if prov_filter and prov_filter not in m['sender'].casefold():
            continue
        if kw_filter and kw_filter not in m['body'].casefold() and (kw_filter not in m['sender'].casefold()) and (kw_filter not in m['otp'].casefold()):
            continue
        filtered.append(m)
    max_out = max(1, min(int(limit), 5000))
    sliced = filtered[:max_out]
    fmt = (format or 'json').strip().lower()
    if fmt in ('txt', 'plain', 'text'):
        lines = [f'[{m['timestamp']}] [{m['device_phone'] or m['device_id']}] {m['sender']}: {m['body']}' + (f' (OTP: {m['otp']})' if m['otp'] else '') for m in sliced]
        return PlainTextResponse('\n'.join(lines))
    if fmt == 'csv':
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(['timestamp', 'sender', 'otp', 'device_phone', 'sim0_phone', 'sim1_phone', 'device_id', 'device_name', 'online', 'body', 'host', 'account_slot'])
        for m in sliced:
            writer.writerow([m['timestamp'], m['sender'], m['otp'], m['device_phone'], m['sim0_phone'], m['sim1_phone'], m['device_id'], m['device_name'], m['online'], m['body'], m['host'], m['account_slot']])
        buf.seek(0)
        return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="prox_all_sms.csv"'})
    return {'ok': True, 'base_url': base_url, 'total': len(sliced), 'total_matched': len(filtered), 'total_devices_scanned': len(snap['devices']), 'otp_count': sum((1 for m in sliced if m['is_otp'])), 'messages': sliced}

@router.get('/api/latest-otp', dependencies=[Depends(require_dashboard_auth)])
@router.get('/api/v1/otp/latest', dependencies=[Depends(require_dashboard_auth)])
async def api_get_latest_otp(request: Request, number: str='', phone: str='', provider: str='', sender: str='', device_id: str='', q: str='', key: str='', account: str='all', online_only: bool=False, refresh: bool=True, firebase_url: str='', firebase_key: str='123'):
    res = await api_get_all_sms(request=request, limit=25, per_device_limit=60, account=account, device_id=device_id, number=number, phone=phone, provider=provider, sender=sender, q=q, key=key, otp_only=True, online_only=online_only, hide_ping=True, format='json', refresh=refresh, firebase_url=firebase_url, firebase_key=firebase_key)
    msgs = res.get('messages', [])
    if not msgs:
        return {'ok': True, 'found': False, 'otp': '', 'sender': '', 'body': '', 'device_id': '', 'device_phone': '', 'timestamp': '', 'message': None}
    top = msgs[0]
    return {'ok': True, 'found': True, 'otp': top['otp'], 'sender': top['sender'], 'body': top['body'], 'device_id': top['device_id'], 'device_name': top['device_name'], 'device_phone': top['device_phone'], 'sim0_phone': top['sim0_phone'], 'sim1_phone': top['sim1_phone'], 'online': top['online'], 'timestamp': top['timestamp'], 'account_slot': top['account_slot'], 'message': top}

@router.get('/api/v2/sms/otp-only', dependencies=[Depends(require_dashboard_auth)])
async def get_otp_sms_only(device_key: str=''):
    """Return only OTP SMS messages from the event feed."""
    with db_conn() as conn:
        q = 'SELECT * FROM sms_event_feed WHERE 1=1'
        args = []
        if device_key:
            q += ' AND device_key = ?'
            args.append(device_key)
        q += ' ORDER BY at DESC LIMIT 100'
        rows = conn.execute(q, args).fetchall()
        cols = [d[0] for d in conn.execute('SELECT * FROM sms_event_feed LIMIT 0').description or []]
    return {'messages': [dict(zip(cols, r)) for r in rows]}

@router.post('/api/v3/sms/store', dependencies=[Depends(require_dashboard_auth)])
async def v3_store_sms_body(req: SmsBodyStoreRequest):
    """Store full SMS body with OTP extraction — bypasses the privacy-hidden Telegram path."""
    otp = _extract_otp(req.body)
    has_otp = 1 if otp else 0
    with db_conn() as conn:
        conn.execute('INSERT INTO sms_body_store(device_key,sender,body,otp,has_otp,stored_at) VALUES(?,?,?,?,?,?)', (req.device_key, req.sender, req.body, otp, has_otp, _now_iso()))
    return {'stored': True, 'otp': otp, 'has_otp': bool(has_otp)}

@router.get('/api/v3/sms/bodies', dependencies=[Depends(require_dashboard_auth)])
async def v3_get_sms_bodies(device_key: str='', otp_only: bool=False, q: str='', limit: int=100):
    """Return stored SMS bodies — full text, OTPs highlighted."""
    with db_conn() as conn:
        sql = 'SELECT id,device_key,sender,body,otp,has_otp,stored_at FROM sms_body_store WHERE 1=1'
        args = []
        if device_key:
            sql += ' AND device_key=?'
            args.append(device_key)
        if otp_only:
            sql += ' AND has_otp=1'
        if q:
            sql += ' AND (sender LIKE ? OR body LIKE ?)'
            args += [f'%{q}%', f'%{q}%']
        sql += ' ORDER BY stored_at DESC LIMIT ?'
        args.append(min(limit, 500))
        rows = conn.execute(sql, args).fetchall()
    bset = _get_blocked_providers()
    rows = [r for r in rows if not _is_provider_blocked(r[2], bset)]
    with db_conn() as conn:
        otp_count = conn.execute('SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1').fetchone()[0]
        sender_count = conn.execute('SELECT COUNT(DISTINCT sender) FROM sms_body_store').fetchone()[0]
        total = conn.execute('SELECT COUNT(*) FROM sms_body_store').fetchone()[0]
        today = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        today_otps = conn.execute('SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1 AND stored_at>=?', (today,)).fetchone()[0]
    return {'messages': [{'id': r[0], 'device_key': r[1], 'sender': r[2], 'body': r[3], 'otp': r[4], 'has_otp': bool(r[5]), 'stored_at': r[6]} for r in rows], 'stats': {'total': total, 'otp_count': otp_count, 'sender_count': sender_count, 'today_otps': today_otps}}

@router.delete('/api/v3/sms/bodies/{sms_id}', dependencies=[Depends(require_dashboard_auth)])
async def v3_delete_sms_body(sms_id: int):
    with db_conn() as conn:
        conn.execute('DELETE FROM sms_body_store WHERE id=?', (sms_id,))
    return {'deleted': True}

@router.get('/api/v3/otp/watch', dependencies=[Depends(require_dashboard_auth)])
async def v3_otp_watch(device_key: str='', sender: str='', number: str=''):
    """SSE stream — fires whenever a new OTP SMS arrives in the fleet snapshot."""
    from fastapi.responses import StreamingResponse as SR
    seen_ids: set = set()

    async def gen():
        while True:
            try:
                snap = await _fetch_fleet_snapshot(force_refresh=True)
                blocked_set = _get_blocked_providers()
                for m in snap['messages']:
                    if not m['is_otp'] or m['is_ping'] or (not m['otp']):
                        continue
                    if _is_provider_blocked(m.get('sender', ''), blocked_set):
                        continue
                    mid = m['id']
                    if mid in seen_ids:
                        continue
                    if device_key and f'{m['host']}:{m['device_id']}' != device_key:
                        continue
                    if sender and sender.lower() not in m['sender'].lower():
                        continue
                    num_filter = re.sub('\\D', '', number)
                    if num_filter and num_filter not in re.sub('\\D', '', m['device_phone'] + m['sim0_phone'] + m['sim1_phone']):
                        continue
                    seen_ids.add(mid)
                    if len(seen_ids) > 10000:
                        seen_ids.clear()
                    payload = json.dumps({'otp': m['otp'], 'sender': m['sender'], 'body': m['body'], 'device_name': m['device_name'], 'device_phone': m['device_phone'], 'sim0_phone': m['sim0_phone'], 'sim1_phone': m['sim1_phone'], 'timestamp': m['timestamp'], 'host': m['host'], 'account_slot': m['account_slot'], 'is_bank': m['is_bank'], 'is_card': m['is_card']})
                    yield f'data: {payload}\n\n'
            except asyncio.CancelledError:
                return
            except Exception as e:
                yield f'data: {json.dumps({'error': str(e)})}\n\n'
            await asyncio.sleep(8)
    return SR(gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

@router.get('/api/v3/sms/search', dependencies=[Depends(require_dashboard_auth)])
async def v3_sms_full_text_search(q: str='', sender: str='', otp_only: bool=False, bank_only: bool=False, card_only: bool=False, online_only: bool=False, device_key: str='', min_otp_len: int=4, limit: int=100):
    """
    Full-text search across all SMS bodies from fleet snapshot.
    Combines keyword, sender, type, and device filters.
    """
    if not q and (not sender) and (not otp_only) and (not bank_only) and (not card_only) and (not device_key):
        raise HTTPException(400, 'Provide at least one filter: q, sender, otp_only, bank_only, card_only, or device_key')
    snap = await _fetch_fleet_snapshot()
    msgs = [m for m in snap['messages'] if not m['is_ping']]
    q_low = q.lower().strip()
    sender_low = sender.lower().strip()
    filtered = []
    for m in msgs:
        if q_low and q_low not in m['body'].lower() and (q_low not in m['sender'].lower()):
            continue
        if sender_low and sender_low not in m['sender'].lower():
            continue
        if otp_only and (not m['is_otp']):
            continue
        if bank_only and (not m['is_bank']):
            continue
        if card_only and (not m['is_card']):
            continue
        if online_only and (not m['online']):
            continue
        if device_key:
            dk = f'{m['host']}:{m['device_id']}'
            if dk != device_key and m['device_id'] != device_key:
                continue
        if m['is_otp'] and m['otp'] and (len(m['otp']) < min_otp_len):
            continue
        filtered.append(m)
    total = len(filtered)
    filtered = filtered[:limit]
    sender_counts: Dict[str, int] = {}
    for m in filtered:
        sender_counts[m['sender']] = sender_counts.get(m['sender'], 0) + 1
    top_senders = sorted(sender_counts.items(), key=lambda x: x[1], reverse=True)[:10]
    return {'results': filtered, 'total_matched': total, 'returned': len(filtered), 'top_senders': [{'sender': s, 'count': c} for s, c in top_senders], 'filters': {'q': q, 'sender': sender, 'otp_only': otp_only, 'bank_only': bank_only, 'card_only': card_only, 'online_only': online_only, 'device_key': device_key}}
