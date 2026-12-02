"""Call-forward, SIM info, call log, online devices, system info (v2/v3).

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from collections import Counter
from core.auth import require_dashboard_auth
from core.config import APP_STARTED_AT
from core.config import log
from core.db import DB_PATH
from core.db import db_conn
from core.helpers import _decrypt_auth
from core.helpers import _firebase_read
from core.helpers import _firebase_write
from core.helpers import _get_all_fb_accounts
from core.helpers import _now_iso
from core.helpers import audit_event
from core.models import BulkForwardRequest
from core.models import BulkForwardV3
from core.models import CallForwardRequest
from core.models import CallForwardV3
from core.models import ForwardTemplateRequest
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, HTTPException, Request, Depends, Header
import asyncio
import httpx
import os
import re
import statistics
import time
from fastapi import APIRouter

router = APIRouter()


@router.get('/api/v2/call-forward/status', dependencies=[Depends(require_dashboard_auth)])
async def get_all_forward_statuses():
    """Return call forwarding status for all devices across all Firebase accounts."""
    statuses = []
    try:
        with db_conn() as conn:
            accounts = conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts').fetchall()
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                    r = await client.get(f'{db_url}/omex/All_User/Forwad_Status.json', params={'auth': auth})
                    if r.status_code == 200:
                        data = r.json() or {}
                        for uid, status in data.items():
                            statuses.append({'device_key': uid, 'host': host, 'status': str(status), 'active': 'active' in str(status).lower() and 'not' not in str(status).lower()})
            except Exception as e:
                log.warning('forward_status_fetch_failed host=%s err=%s', host, type(e).__name__)
    except Exception as e:
        log.error('get_all_forward_statuses error=%s', e)
    return {'statuses': statuses, 'total': len(statuses)}

@router.post('/api/v2/call-forward/command', dependencies=[Depends(require_dashboard_auth)])
async def send_call_forward_command(req: CallForwardRequest, request: Request):
    """Write a call forwarding command to Firebase for a device to execute."""
    if req.action == 'ACTIVATE' and len(re.sub('\\D', '', req.forward_number or '')) < 10:
        raise HTTPException(422, 'Enter a valid number for forwarding')
    cmd = {'forward_number': req.forward_number, 'sim': req.sim, 'action': req.action, 'timestamp': int(datetime.now(timezone.utc).timestamp() * 1000), 'issued_by': 'dashboard'}
    results = []
    try:
        with db_conn() as conn:
            accounts = conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts').fetchall()
        sent = False
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                    r = await client.put(f'{db_url}/omex/All_User/Call_For/{req.device_key}.json', params={'auth': auth}, json=cmd)
                    if r.status_code == 200:
                        sent = True
                        results.append({'host': host, 'sent': True})
                        break
            except Exception as e:
                results.append({'host': host, 'sent': False, 'error': str(e)})
        audit_event(f'call_forward_{req.action.lower()}', f'device={req.device_key} number={req.forward_number} sim={req.sim} sent={sent}', actor='dashboard')
        return {'sent': sent, 'command': cmd, 'results': results}
    except Exception as e:
        raise HTTPException(500, 'Internal server error')

@router.get('/api/v2/call-forward/history', dependencies=[Depends(require_dashboard_auth)])
async def get_call_forward_history(device_key: str='', limit: int=50):
    """Return audit log entries for call forwarding commands."""
    with db_conn() as conn:
        q = "SELECT at, actor, action, detail FROM audit_log WHERE action LIKE 'call_forward_%'"
        args = []
        if device_key:
            q += ' AND detail LIKE ?'
            args.append(f'%device={device_key}%')
        q += ' ORDER BY at DESC LIMIT ?'
        args.append(min(limit, 200))
        rows = conn.execute(q, args).fetchall()
    return {'history': [{'at': r[0], 'actor': r[1], 'action': r[2], 'detail': r[3]} for r in rows]}

@router.get('/api/v2/devices/sim-info', dependencies=[Depends(require_dashboard_auth)])
async def get_device_sim_info(device_key: str):
    """Fetch SIM info for a specific device from Firebase."""
    sim_data = {}
    try:
        with db_conn() as conn:
            accounts = conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts').fetchall()
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                    r = await client.get(f'{db_url}/omex/All_User/SimINFO/{device_key}.json', params={'auth': auth})
                    if r.status_code == 200 and r.json():
                        sim_data = r.json()
                        sim_data['host'] = host
                        break
            except Exception:
                pass
    except Exception as e:
        raise HTTPException(500, 'Internal server error')
    return {'device_key': device_key, 'sim': sim_data}

@router.get('/api/v2/devices/call-log', dependencies=[Depends(require_dashboard_auth)])
async def get_device_call_log(device_key: str, limit: int=30):
    """Fetch call log for a device from Firebase."""
    entries = []
    try:
        with db_conn() as conn:
            accounts = conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts').fetchall()
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                    r = await client.get(f'{db_url}/omex/All_User/Call_Log/{device_key}.json', params={'auth': auth, 'orderBy': '"$key"', 'limitToLast': limit})
                    if r.status_code == 200 and isinstance(r.json(), dict):
                        for k, v in r.json().items():
                            if isinstance(v, dict):
                                v['key'] = k
                                entries.append(v)
                        break
            except Exception:
                pass
    except Exception as e:
        raise HTTPException(500, 'Internal server error')
    entries.sort(key=lambda x: x.get('time', 0), reverse=True)
    return {'device_key': device_key, 'call_log': entries[:limit]}

@router.post('/api/v2/call-forward/bulk', dependencies=[Depends(require_dashboard_auth)])
async def bulk_call_forward(req: BulkForwardRequest, request: Request):
    """Send call forwarding command to multiple devices simultaneously."""
    results = []
    for device_key in req.device_keys[:20]:
        try:
            single = CallForwardRequest(device_key=device_key, forward_number=req.forward_number, sim=req.sim, action=req.action)
            res = await send_call_forward_command(single, request)
            results.append({'device_key': device_key, 'queued': bool(res.get('sent')), 'sent': bool(res.get('sent'))})
        except Exception as e:
            results.append({'device_key': device_key, 'queued': False, 'error': str(e)})
    audit_event('bulk_call_forward', f'devices={len(req.device_keys)} action={req.action}')
    return {'results': results, 'total': len(results)}

@router.get('/api/v2/devices/online', dependencies=[Depends(require_dashboard_auth)])
async def get_online_devices():
    """Return list of currently online devices from all Firebase accounts."""
    online = []
    try:
        with db_conn() as conn:
            accounts = conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts').fetchall()
        for host, db_url, enc_auth in accounts:
            try:
                auth = _decrypt_auth(enc_auth)
                async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
                    r = await client.get(f'{db_url}/omex/All_User/Info.json', params={'auth': auth})
                    if r.status_code == 200 and isinstance(r.json(), dict):
                        for uid, info in r.json().items():
                            if isinstance(info, dict) and info.get('status') is True:
                                online.append({'device_key': uid, 'host': host, 'name': info.get('name', ''), 'phone': info.get('phone', ''), 'model': info.get('model', '')})
            except Exception:
                pass
    except Exception as e:
        raise HTTPException(500, 'Internal server error')
    return {'online': online, 'count': len(online)}

@router.get('/api/v2/system/info', dependencies=[Depends(require_dashboard_auth)])
async def get_system_info():
    """Return system runtime info."""
    import platform
    uptime_s = time.monotonic() - APP_STARTED_AT
    return {'version': '2.0.0', 'python': platform.python_version(), 'platform': platform.system(), 'uptime_seconds': int(uptime_s), 'uptime_human': str(timedelta(seconds=int(uptime_s))), 'db_path': DB_PATH, 'environment': os.getenv('ENVIRONMENT', 'production')}

@router.get('/api/v3/call-forward/status', dependencies=[Depends(require_dashboard_auth)])
async def v3_get_all_forward_statuses():
    """Return call forwarding status for every device across all Firebase accounts — cached + live."""
    statuses = []
    accounts = _get_all_fb_accounts()
    tasks = []

    async def _fetch_one(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        data = await _firebase_read(db_url, auth, 'omex/All_User/Forwad_Status')
        if isinstance(data, dict):
            for uid, status in data.items():
                st = str(status)
                active = 'active' in st.lower() and 'not' not in st.lower()
                try:
                    with db_conn() as conn:
                        conn.execute('INSERT OR REPLACE INTO forward_status_cache VALUES(?,?,?,?,?)', (f'{host}:{uid}', st, int(active), host, _now_iso()))
                except Exception:
                    pass
                statuses.append({'device_key': f'{host}:{uid}', 'raw_id': uid, 'host': host, 'status': st, 'active': active})
    await asyncio.gather(*[_fetch_one(h, u, a) for h, u, a in accounts], return_exceptions=True)
    with db_conn() as conn:
        cached = conn.execute('SELECT device_key, status, active, host, updated_at FROM forward_status_cache').fetchall()
    seen = {s['device_key'] for s in statuses}
    for ck, cst, cact, ch, cu in cached:
        if ck not in seen:
            statuses.append({'device_key': ck, 'host': ch, 'status': cst, 'active': bool(cact), 'cached': True})
    return {'statuses': statuses, 'total': len(statuses), 'accounts_queried': len(accounts)}

@router.post('/api/v3/call-forward/command', dependencies=[Depends(require_dashboard_auth)])
async def v3_send_call_forward(req: CallForwardV3):
    """Write call forwarding command to Firebase and log it."""
    cmd = {'forward_number': req.forward_number, 'sim': req.sim, 'action': req.action, 'timestamp': int(datetime.now(timezone.utc).timestamp() * 1000), 'issued_by': 'dashboard_v3'}
    accounts = _get_all_fb_accounts()
    sent = False
    sent_host = ''
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        uid = req.device_key
        if ':' in req.device_key:
            parts = req.device_key.split(':', 1)
            if parts[0] not in host:
                continue
            uid = parts[1]
        ok = await _firebase_write(db_url, auth, f'omex/All_User/Call_For/{uid}', cmd)
        if ok:
            sent = True
            sent_host = host
            break
    try:
        with db_conn() as conn:
            conn.execute('INSERT INTO call_forward_log(device_key,action,forward_number,sim,issued_at,status) VALUES(?,?,?,?,?,?)', (req.device_key, req.action, req.forward_number, req.sim, _now_iso(), 'sent' if sent else 'failed'))
    except Exception:
        pass
    audit_event(f'v3_call_forward_{req.action.lower()}', f'device={req.device_key} number={req.forward_number} sim={req.sim} sent={sent}')
    return {'sent': sent, 'command': cmd, 'host': sent_host}

@router.post('/api/v3/call-forward/bulk', dependencies=[Depends(require_dashboard_auth)])
async def v3_bulk_call_forward(req: BulkForwardV3):
    """Send call forwarding command to multiple devices in parallel."""
    if len(req.device_keys) > 50:
        raise HTTPException(400, 'Max 50 devices per bulk operation')
    results = []

    async def _send_one(dk: str):
        single = CallForwardV3(device_key=dk, forward_number=req.forward_number, sim=req.sim, action=req.action)
        try:
            r = await v3_send_call_forward(single)
            return {'device_key': dk, 'sent': r.get('sent', False)}
        except Exception as e:
            return {'device_key': dk, 'sent': False, 'error': str(e)}
    results = await asyncio.gather(*[_send_one(dk) for dk in req.device_keys])
    sent_count = sum((1 for r in results if r.get('sent')))
    audit_event('v3_bulk_call_forward', f'devices={len(req.device_keys)} sent={sent_count} action={req.action}')
    return {'results': list(results), 'sent_count': sent_count, 'total': len(req.device_keys)}

@router.get('/api/v3/call-forward/history', dependencies=[Depends(require_dashboard_auth)])
async def v3_call_forward_history(device_key: str='', limit: int=50):
    """Return call forwarding command history with full detail."""
    with db_conn() as conn:
        q = 'SELECT id,device_key,action,forward_number,sim,issued_at,status,result FROM call_forward_log'
        args = []
        if device_key:
            q += ' WHERE device_key LIKE ?'
            args.append(f'%{device_key}%')
        q += ' ORDER BY issued_at DESC LIMIT ?'
        args.append(min(limit, 500))
        rows = conn.execute(q, args).fetchall()
    return {'history': [{'id': r[0], 'device_key': r[1], 'action': r[2], 'number': r[3], 'sim': r[4], 'issued_at': r[5], 'status': r[6], 'result': r[7]} for r in rows], 'total': len(rows)}

@router.get('/api/v3/devices/sim-info', dependencies=[Depends(require_dashboard_auth)])
async def v3_get_sim_info(device_key: str):
    """Fetch SIM info for device — tries Firebase, falls back to cache."""
    accounts = _get_all_fb_accounts()
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        uid = device_key.split(':', 1)[1] if ':' in device_key and device_key.split(':', 1)[0] in host else device_key
        data = await _firebase_read(db_url, auth, f'omex/All_User/SimINFO/{uid}')
        if data and isinstance(data, dict):
            try:
                with db_conn() as conn:
                    conn.execute('INSERT OR REPLACE INTO sim_info_cache VALUES(?,?,?,?,?,?,?)', (device_key, data.get('sim1', ''), data.get('sim2', ''), data.get('sim1_carrier', ''), data.get('sim2_carrier', ''), int(data.get('dual_sim', False)), _now_iso()))
            except Exception:
                pass
            return {'device_key': device_key, 'sim': data, 'source': 'live'}
    with db_conn() as conn:
        row = conn.execute('SELECT sim1,sim2,sim1_carrier,sim2_carrier,dual_sim,cached_at FROM sim_info_cache WHERE device_key=?', (device_key,)).fetchone()
    if row:
        return {'device_key': device_key, 'sim': {'sim1': row[0], 'sim2': row[1], 'sim1_carrier': row[2], 'sim2_carrier': row[3], 'dual_sim': bool(row[4])}, 'source': 'cache', 'cached_at': row[5]}
    return {'device_key': device_key, 'sim': {}, 'source': 'not_found'}

@router.get('/api/v3/devices/call-log', dependencies=[Depends(require_dashboard_auth)])
async def v3_get_call_log(device_key: str, limit: int=50):
    """Fetch call log from Firebase, cache locally, return with stats."""
    entries = []
    accounts = _get_all_fb_accounts()
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        uid = device_key.split(':', 1)[1] if ':' in device_key else device_key
        data = await _firebase_read(db_url, auth, f'omex/All_User/Call_Log/{uid}')
        if data and isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, dict):
                    v['key'] = k
                    entries.append(v)
            break
    entries.sort(key=lambda x: x.get('time', 0), reverse=True)
    entries = entries[:limit]
    now = _now_iso()
    try:
        with db_conn() as conn:
            for e in entries:
                conn.execute('INSERT OR IGNORE INTO call_log_cache(device_key,number,call_type,duration,call_time,contact_name,cached_at) VALUES(?,?,?,?,?,?,?)', (device_key, e.get('number', ''), e.get('type', ''), int(e.get('duration', 0)), int(e.get('time', 0)), e.get('name', ''), now))
    except Exception:
        pass
    types = Counter((e.get('type', '') for e in entries))
    durations = [int(e.get('duration', 0)) for e in entries if int(e.get('duration', 0)) > 0]
    return {'device_key': device_key, 'call_log': entries, 'stats': {'total': len(entries), 'incoming': types.get('INCOMING', 0), 'outgoing': types.get('OUTGOING', 0), 'missed': types.get('MISSED', 0), 'avg_duration': round(statistics.mean(durations), 1) if durations else 0, 'max_duration': max(durations) if durations else 0}}

@router.get('/api/v3/devices/online', dependencies=[Depends(require_dashboard_auth)])
async def v3_get_online_devices():
    """Return all online devices with enriched data: SIM, forward status, alias, tags."""
    online = []
    accounts = _get_all_fb_accounts()

    async def _fetch_account(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        info_data = await _firebase_read(db_url, auth, 'omex/All_User/Info')
        fwd_data = await _firebase_read(db_url, auth, 'omex/All_User/Forwad_Status')
        sim_data = await _firebase_read(db_url, auth, 'omex/All_User/SimINFO')
        if not isinstance(info_data, dict):
            return []
        result = []
        for uid, info in info_data.items():
            if not isinstance(info, dict) or not info.get('status'):
                continue
            device_key = f'{host}:{uid}'
            fwd_status = str(fwd_data.get(uid, 'Unknown')) if isinstance(fwd_data, dict) else 'Unknown'
            sim = sim_data.get(uid, {}) if isinstance(sim_data, dict) else {}
            try:
                with db_conn() as conn:
                    arow = conn.execute('SELECT alias FROM device_aliases WHERE device_key=?', (device_key,)).fetchone()
                    alias = arow[0] if arow else ''
            except Exception:
                alias = ''
            result.append({'device_key': device_key, 'raw_id': uid, 'host': host, 'name': alias or info.get('name', ''), 'phone': info.get('phone', ''), 'brand': info.get('brand', ''), 'model': info.get('model', ''), 'forward_status': fwd_status, 'forward_active': 'active' in fwd_status.lower() and 'not' not in fwd_status.lower(), 'sim1': sim.get('sim1', '') if isinstance(sim, dict) else '', 'sim2': sim.get('sim2', '') if isinstance(sim, dict) else '', 'sim1_carrier': sim.get('sim1_carrier', '') if isinstance(sim, dict) else '', 'sim2_carrier': sim.get('sim2_carrier', '') if isinstance(sim, dict) else ''})
        return result
    all_results = await asyncio.gather(*[_fetch_account(h, u, a) for h, u, a in accounts], return_exceptions=True)
    for res in all_results:
        if isinstance(res, list):
            online.extend(res)
    return {'online': online, 'count': len(online)}

@router.get('/api/v3/system/info', dependencies=[Depends(require_dashboard_auth)])
async def v3_system_info():
    """Extended system information and DB table row counts."""
    import platform
    uptime = int(time.monotonic() - APP_STARTED_AT)
    with db_conn() as conn:
        tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        counts = {}
        for tname, in tables:
            try:
                cnt = conn.execute(f'SELECT COUNT(*) FROM {tname}').fetchone()[0]
                counts[tname] = cnt
            except Exception:
                counts[tname] = -1
    return {'version': '3.0.0', 'python': platform.python_version(), 'platform': platform.system(), 'uptime_seconds': uptime, 'uptime_human': str(timedelta(seconds=uptime)), 'firebase_accounts': len(_get_all_fb_accounts()), 'table_row_counts': counts, 'environment': os.getenv('ENVIRONMENT', 'production'), 'db_path': os.getenv('CHECKER_DB_PATH', 'checker_cache.db')}

@router.get('/api/v3/call-forward/templates', dependencies=[Depends(require_dashboard_auth)])
async def v3_list_forward_templates():
    with db_conn() as conn:
        rows = conn.execute('SELECT name, number, sim, updated_at FROM forward_templates ORDER BY updated_at DESC').fetchall()
    return {'templates': [{'name': r[0], 'number': r[1], 'sim': r[2], 'updated_at': r[3]} for r in rows]}

@router.post('/api/v3/call-forward/templates', dependencies=[Depends(require_dashboard_auth)])
async def v3_save_forward_template(req: ForwardTemplateRequest):
    digits = re.sub('\\D', '', req.number)[-10:]
    if len(digits) < 10:
        raise HTTPException(422, 'Enter a valid 10-digit number')
    now = _now_iso()
    with db_conn() as conn:
        conn.execute('INSERT INTO forward_templates(name, number, sim, updated_at) VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET number=excluded.number, sim=excluded.sim, updated_at=excluded.updated_at', (req.name.strip(), digits, req.sim, now))
    return {'ok': True, 'name': req.name.strip(), 'number': digits, 'sim': req.sim}

@router.delete('/api/v3/call-forward/templates/{name}', dependencies=[Depends(require_dashboard_auth)])
async def v3_delete_forward_template(name: str):
    with db_conn() as conn:
        cur = conn.execute('DELETE FROM forward_templates WHERE name=?', (name.strip(),))
    return {'ok': True, 'deleted': cur.rowcount > 0}
