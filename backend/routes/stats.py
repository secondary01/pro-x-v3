"""Stats, analytics, presets, settings, exports, snapshots, ops endpoints.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from core.auth import require_dashboard_auth
from core.config import APP_STARTED_AT
from core.db import DB_PATH
from core.db import db_conn
from core.helpers import _decrypt_auth
from core.helpers import _fetch_fleet_snapshot
from core.helpers import _get_all_fb_accounts
from core.helpers import _now_iso
from core.helpers import audit_event
from core.models import CheckRequest
from core.models import FavoriteAccountToggleRequest
from core.models import PresetSaveRequest
from core.models import SnapshotImportRequest
from core.models import SystemSettingRequest
from core.telegram_send import _get_blocked_providers
from core.telegram_send import _is_provider_blocked
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from pathlib import Path
from typing import List, Optional, Dict, Any
import csv
import httpx
import io
import json
import os
import re
import statistics
import time
from fastapi import APIRouter

router = APIRouter()


@router.get('/api/stats', dependencies=[Depends(require_dashboard_auth)])
async def analytics_stats():
    with db_conn() as conn:
        total_checks = conn.execute('SELECT COUNT(*) FROM check_cache').fetchone()[0]
        active_checks = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
        empty_checks = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='EMPTY'").fetchone()[0]
        top_services = conn.execute('SELECT service, COUNT(*) as c FROM check_cache GROUP BY service ORDER BY c DESC LIMIT 8').fetchall()
        accounts = conn.execute('SELECT COUNT(*) FROM firebase_accounts').fetchone()[0]
        seen_sms = conn.execute('SELECT COUNT(*) FROM firebase_sms_seen').fetchone()[0]
        deliveries = conn.execute('SELECT COUNT(*) FROM firebase_sms_deliveries').fetchone()[0]
        watches = conn.execute('SELECT COUNT(*) FROM telegram_device_watches WHERE enabled=1').fetchone()[0]
        aliases = conn.execute('SELECT COUNT(*) FROM device_aliases').fetchone()[0]
        notes = conn.execute('SELECT COUNT(*) FROM device_notes').fetchone()[0]
    return {'ok': True, 'uptime_seconds': round(time.monotonic() - APP_STARTED_AT, 2), 'checks': {'total': total_checks, 'active': active_checks, 'empty': empty_checks, 'top_services': [{'service': r[0], 'count': r[1]} for r in top_services]}, 'firebase': {'accounts': accounts, 'seen_sms': seen_sms, 'telegram_deliveries': deliveries, 'watched_devices': watches, 'aliases': aliases, 'notes': notes}}

@router.get('/api/export/checks.csv', dependencies=[Depends(require_dashboard_auth)])
async def export_checks_csv():
    with db_conn() as conn:
        rows = conn.execute('SELECT service, number, verdict, operator, is_registered, in_database, checked_at FROM check_cache ORDER BY checked_at DESC').fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['service', 'number', 'verdict', 'operator', 'is_registered', 'in_database', 'checked_at'])
    writer.writerows(rows)
    buf.seek(0)
    audit_event('export.checks_csv', f'rows={len(rows)}')
    return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="prox_checks_export.csv"'})

@router.get('/api/export/audit.csv', dependencies=[Depends(require_dashboard_auth)])
async def export_audit_csv():
    with db_conn() as conn:
        rows = conn.execute('SELECT id, at, actor, action, detail FROM audit_log ORDER BY id DESC LIMIT 2000').fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(['id', 'at', 'actor', 'action', 'detail'])
    writer.writerows(rows)
    buf.seek(0)
    return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="prox_audit_export.csv"'})

@router.get('/api/ops/db-info', dependencies=[Depends(require_dashboard_auth)])
async def db_info():
    p = Path(DB_PATH)
    size_bytes = p.stat().st_size if p.exists() else 0
    with db_conn() as conn:
        journal = conn.execute('PRAGMA journal_mode').fetchone()[0]
    return {'ok': True, 'db_size_bytes': size_bytes, 'journal_mode': journal}

@router.post('/api/ops/vacuum', dependencies=[Depends(require_dashboard_auth)])
async def ops_vacuum():
    from datetime import datetime, timezone, timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    with db_conn() as conn:
        expired = conn.execute('DELETE FROM check_cache WHERE checked_at < ?', (cutoff,)).rowcount
        conn.execute('PRAGMA optimize')
    p = Path(DB_PATH)
    size_bytes = p.stat().st_size if p.exists() else 0
    audit_event('ops.vacuum', f'expired_cache_removed={expired}')
    return {'ok': True, 'expired_cache_removed': expired, 'db_size_bytes': size_bytes}

@router.get('/api/presets', dependencies=[Depends(require_dashboard_auth)])
async def list_presets():
    with db_conn() as conn:
        rows = conn.execute('SELECT name, services_json, updated_at FROM check_presets ORDER BY name').fetchall()
    presets = []
    for name, sjson, updated_at in rows:
        try:
            svcs = json.loads(sjson)
        except Exception:
            svcs = []
        presets.append({'name': name, 'services': svcs, 'updated_at': updated_at})
    return {'ok': True, 'presets': presets}

@router.put('/api/presets', dependencies=[Depends(require_dashboard_auth)])
async def save_preset(payload: PresetSaveRequest):
    from datetime import datetime, timezone
    name = payload.name.strip()[:50]
    svcs = [CheckRequest.clean_service(s) for s in payload.services if str(s).strip()][:20]
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        conn.execute('INSERT INTO check_presets(name,services_json,updated_at) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET services_json=excluded.services_json, updated_at=excluded.updated_at', (name, json.dumps(svcs), now))
    audit_event('preset.save', f'{name} ({len(svcs)} services)')
    return {'ok': True, 'name': name, 'services': svcs}

@router.delete('/api/presets/{name}', dependencies=[Depends(require_dashboard_auth)])
async def delete_preset(name: str):
    with db_conn() as conn:
        cur = conn.execute('DELETE FROM check_presets WHERE name=?', (name.strip(),))
    return {'ok': True, 'deleted': cur.rowcount > 0}

@router.get('/api/settings', dependencies=[Depends(require_dashboard_auth)])
async def get_system_settings():
    with db_conn() as conn:
        rows = conn.execute('SELECT key, value, updated_at FROM system_settings').fetchall()
    settings = {r[0]: r[1] for r in rows}
    return {'ok': True, 'settings': settings, 'alerts_paused': settings.get('alerts_paused', '0') in ('1', 'true', 'on')}

@router.put('/api/settings', dependencies=[Depends(require_dashboard_auth)])
async def update_system_setting(payload: SystemSettingRequest):
    from datetime import datetime, timezone
    k = payload.key.strip()[:60]
    v = payload.value.strip()[:200]
    with db_conn() as conn:
        conn.execute('INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at', (k, v, datetime.now(timezone.utc).isoformat()))
    audit_event('settings.update', f'{k}={v}')
    return {'ok': True, 'key': k, 'value': v}

@router.get('/api/export/snapshot.json', dependencies=[Depends(require_dashboard_auth)])
async def export_snapshot_json():
    with db_conn() as conn:
        aliases = [{'device_key': r[0], 'alias': r[1]} for r in conn.execute('SELECT device_key, alias FROM device_aliases').fetchall()]
        tags = [{'device_key': r[0], 'tag': r[1]} for r in conn.execute('SELECT device_key, tag FROM device_tags').fetchall()]
        notes = [{'device_key': r[0], 'note': r[1]} for r in conn.execute('SELECT device_key, note FROM device_notes').fetchall()]
        watches = [{'device_key': r[0], 'enabled': bool(r[1])} for r in conn.execute('SELECT device_key, enabled FROM telegram_device_watches').fetchall()]
        presets = [{'name': r[0], 'services': json.loads(r[1] or '[]')} for r in conn.execute('SELECT name, services_json FROM check_presets').fetchall()]
        providers = [{'sender': r[0], 'selected': bool(r[1])} for r in conn.execute('SELECT sender, selected FROM telegram_providers').fetchall()]
        all_row = conn.execute('SELECT all_selected FROM telegram_provider_state WHERE id=1').fetchone()
    return {'version': 'PRO_X_V7_ULTIMATE', 'aliases': aliases, 'tags': tags, 'notes': notes, 'watches': watches, 'presets': presets, 'providers': providers, 'all_providers': bool(all_row and all_row[0])}

@router.post('/api/import/snapshot', dependencies=[Depends(require_dashboard_auth)])
async def import_snapshot_json(payload: SnapshotImportRequest):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        for item in payload.aliases[:500]:
            k, v = (str(item.get('device_key', '')).strip(), str(item.get('alias', '')).strip())
            if k and v:
                conn.execute('INSERT OR REPLACE INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?)', (k, v, now))
        for item in payload.tags[:500]:
            k, v = (str(item.get('device_key', '')).strip(), str(item.get('tag', '')).strip())
            if k and v:
                conn.execute('INSERT OR REPLACE INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?)', (k, v, now))
        for item in payload.notes[:500]:
            k, v = (str(item.get('device_key', '')).strip(), str(item.get('note', '')).strip())
            if k and v:
                conn.execute('INSERT OR REPLACE INTO device_notes(device_key,note,updated_at) VALUES(?,?,?)', (k, v, now))
        for item in payload.watches[:500]:
            k = str(item.get('device_key', '')).strip()
            if k:
                conn.execute('INSERT OR REPLACE INTO telegram_device_watches(device_key,enabled,updated_at) VALUES(?,?,?)', (k, 1 if item.get('enabled') else 0, now))
        for item in payload.presets[:100]:
            n = str(item.get('name', '')).strip()
            svcs = item.get('services') if isinstance(item.get('services'), list) else []
            if n and svcs:
                conn.execute('INSERT OR REPLACE INTO check_presets(name,services_json,updated_at) VALUES(?,?,?)', (n, json.dumps(svcs), now))
        for item in payload.providers[:1000]:
            s = str(item.get('sender', '')).strip()
            if s:
                conn.execute('INSERT OR REPLACE INTO telegram_providers(sender,selected) VALUES(?,?)', (s, 1 if item.get('selected') else 0))
        conn.execute('UPDATE telegram_provider_state SET all_selected=? WHERE id=1', (1 if payload.all_providers else 0,))
    audit_event('snapshot.import', f'aliases={len(payload.aliases)} tags={len(payload.tags)} presets={len(payload.presets)}')
    return {'ok': True}

@router.get('/api/v2/analytics/overview', dependencies=[Depends(require_dashboard_auth)])
async def get_analytics_overview():
    """Return enhanced analytics: check counts, forward stats, SMS feed metrics."""
    now = datetime.now(timezone.utc)
    with db_conn() as conn:
        total_checks = conn.execute('SELECT COUNT(*) FROM check_cache').fetchone()[0]
        active_today = conn.execute('SELECT COUNT(*) FROM check_cache WHERE checked_at >= ?', ((now - timedelta(hours=24)).isoformat(),)).fetchone()[0]
        active_numbers = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
        empty_numbers = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='EMPTY'").fetchone()[0]
        forward_commands = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action LIKE 'call_forward_%'").fetchone()[0]
        sms_events = conn.execute('SELECT COUNT(*) FROM sms_event_feed').fetchone()[0]
        devices_count = conn.execute('SELECT COUNT(*) FROM firebase_accounts').fetchone()[0]
        top_services = conn.execute('SELECT service, COUNT(*) as cnt FROM check_cache GROUP BY service ORDER BY cnt DESC LIMIT 10').fetchall()
    return {'total_checks': total_checks, 'active_last_24h': active_today, 'verdict_active': active_numbers, 'verdict_empty': empty_numbers, 'call_forward_commands': forward_commands, 'sms_events_total': sms_events, 'firebase_accounts': devices_count, 'top_services': [{'service': r[0], 'count': r[1]} for r in top_services], 'generated_at': now.isoformat()}

@router.get('/api/v2/analytics/timeline', dependencies=[Depends(require_dashboard_auth)])
async def get_check_timeline(hours: int=24):
    """Return checks-per-hour timeline for the last N hours."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=min(hours, 168))).isoformat()
    with db_conn() as conn:
        rows = conn.execute('SELECT substr(checked_at,1,13) as hr, COUNT(*) as cnt FROM check_cache WHERE checked_at >= ? GROUP BY hr ORDER BY hr', (cutoff,)).fetchall()
    return {'timeline': [{'hour': r[0], 'count': r[1]} for r in rows]}

@router.get('/api/v3/analytics/overview', dependencies=[Depends(require_dashboard_auth)])
async def v3_analytics_overview():
    """Extended analytics: check rates, forward stats, SMS metrics, device counts."""
    now = datetime.now(timezone.utc)
    with db_conn() as conn:
        total_checks = conn.execute('SELECT COUNT(*) FROM check_cache').fetchone()[0]
        active_numbers = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
        empty_numbers = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='EMPTY'").fetchone()[0]
        checks_24h = conn.execute('SELECT COUNT(*) FROM check_cache WHERE checked_at>=?', ((now - timedelta(hours=24)).isoformat(),)).fetchone()[0]
        fwd_commands = conn.execute('SELECT COUNT(*) FROM call_forward_log').fetchone()[0]
        fwd_active = conn.execute('SELECT COUNT(*) FROM forward_status_cache WHERE active=1').fetchone()[0]
        sms_feed = conn.execute('SELECT COUNT(*) FROM sms_event_feed').fetchone()[0]
        sms_stored = conn.execute('SELECT COUNT(*) FROM sms_body_store').fetchone()[0]
        otp_captured = conn.execute('SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1').fetchone()[0]
        fb_accounts = conn.execute('SELECT COUNT(*) FROM firebase_accounts').fetchone()[0]
        top_services = conn.execute('SELECT service, COUNT(*) cnt FROM check_cache GROUP BY service ORDER BY cnt DESC LIMIT 12').fetchall()
        recent_resp = conn.execute('SELECT response_ms FROM number_check_rate WHERE response_ms>0 ORDER BY checked_at DESC LIMIT 50').fetchall()
        avg_ms = round(statistics.mean([r[0] for r in recent_resp]), 1) if recent_resp else 0
    return {'total_checks': total_checks, 'verdict_active': active_numbers, 'verdict_empty': empty_numbers, 'active_last_24h': checks_24h, 'call_forward_commands': fwd_commands, 'forward_active_devices': fwd_active, 'sms_events_total': sms_feed, 'sms_stored_total': sms_stored, 'otp_captured': otp_captured, 'firebase_accounts': fb_accounts, 'avg_check_response_ms': avg_ms, 'top_services': [{'service': r[0], 'count': r[1]} for r in top_services], 'generated_at': now.isoformat()}

@router.get('/api/v3/analytics/timeline', dependencies=[Depends(require_dashboard_auth)])
async def v3_analytics_timeline(hours: int=24):
    """Hourly check counts for the last N hours."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=min(hours, 168))).isoformat()
    with db_conn() as conn:
        rows = conn.execute('SELECT substr(checked_at,1,13) hr, COUNT(*) cnt FROM check_cache WHERE checked_at>=? GROUP BY hr ORDER BY hr', (cutoff,)).fetchall()
    return {'timeline': [{'hour': r[0], 'count': r[1]} for r in rows], 'hours': hours}

@router.get('/api/v3/analytics/forward-stats', dependencies=[Depends(require_dashboard_auth)])
async def v3_forward_stats():
    """Call forwarding command analytics by action and status."""
    with db_conn() as conn:
        by_action = conn.execute("SELECT action, COUNT(*) cnt, SUM(CASE WHEN status='sent' THEN 1 ELSE 0 END) sent FROM call_forward_log GROUP BY action").fetchall()
        by_device = conn.execute('SELECT device_key, COUNT(*) cnt FROM call_forward_log GROUP BY device_key ORDER BY cnt DESC LIMIT 10').fetchall()
        recent = conn.execute('SELECT device_key, action, forward_number, sim, issued_at, status FROM call_forward_log ORDER BY issued_at DESC LIMIT 20').fetchall()
    return {'by_action': [{'action': r[0], 'total': r[1], 'sent': r[2]} for r in by_action], 'top_devices': [{'device_key': r[0], 'commands': r[1]} for r in by_device], 'recent': [{'device_key': r[0], 'action': r[1], 'number': r[2], 'sim': r[3], 'issued_at': r[4], 'status': r[5]} for r in recent]}

@router.get('/api/v3/analytics/sms-stats', dependencies=[Depends(require_dashboard_auth)])
async def v3_sms_stats():
    """SMS analytics: volume by device, top senders, OTP rate."""
    with db_conn() as conn:
        by_device = conn.execute('SELECT device_key, COUNT(*) cnt FROM sms_body_store GROUP BY device_key ORDER BY cnt DESC LIMIT 10').fetchall()
        top_senders = conn.execute('SELECT sender, COUNT(*) cnt FROM sms_body_store GROUP BY sender ORDER BY cnt DESC LIMIT 15').fetchall()
        hourly = conn.execute("SELECT substr(stored_at,1,13) hr, COUNT(*) cnt, SUM(has_otp) otps FROM sms_body_store WHERE stored_at>=datetime('now','-24 hours') GROUP BY hr ORDER BY hr").fetchall()
        total = conn.execute('SELECT COUNT(*) FROM sms_body_store').fetchone()[0]
        with_otp = conn.execute('SELECT COUNT(*) FROM sms_body_store WHERE has_otp=1').fetchone()[0]
    return {'total': total, 'with_otp': with_otp, 'otp_rate': round(with_otp / total * 100, 1) if total else 0, 'by_device': [{'device_key': r[0], 'count': r[1]} for r in by_device], 'top_senders': [{'sender': r[0], 'count': r[1]} for r in top_senders], 'hourly_24h': [{'hour': r[0], 'count': r[1], 'otps': r[2]} for r in hourly]}

@router.get('/api/v3/numbers/check-history', dependencies=[Depends(require_dashboard_auth)])
async def v3_number_check_history(number: str, limit: int=50):
    """Full check history for a specific number including response times."""
    with db_conn() as conn:
        rows = conn.execute('SELECT number,service,checked_at,verdict,response_ms FROM number_check_rate WHERE number=? ORDER BY checked_at DESC LIMIT ?', (re.sub('\\D', '', number), min(limit, 200))).fetchall()
        cached = conn.execute('SELECT service,verdict,operator,checked_at FROM check_cache WHERE number=?', (re.sub('\\D', '', number),)).fetchall()
    return {'number': number, 'rate_history': [{'number': r[0], 'service': r[1], 'at': r[2], 'verdict': r[3], 'ms': r[4]} for r in rows], 'cache_entries': [{'service': r[0], 'verdict': r[1], 'operator': r[2], 'at': r[3]} for r in cached]}

@router.get('/api/v3/export/call-forward-log.csv', dependencies=[Depends(require_dashboard_auth)])
async def v3_export_cf_log():
    """Export call forwarding log as CSV."""
    with db_conn() as conn:
        rows = conn.execute('SELECT id,device_key,action,forward_number,sim,issued_at,status,result FROM call_forward_log ORDER BY issued_at DESC').fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['id', 'device_key', 'action', 'forward_number', 'sim', 'issued_at', 'status', 'result'])
    w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment;filename=call_forward_log.csv'})

@router.get('/api/v3/export/sms-bodies.csv', dependencies=[Depends(require_dashboard_auth)])
async def v3_export_sms_bodies():
    """Export stored SMS bodies as CSV."""
    with db_conn() as conn:
        rows = conn.execute('SELECT id,device_key,sender,body,otp,has_otp,stored_at FROM sms_body_store ORDER BY stored_at DESC').fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['id', 'device_key', 'sender', 'body', 'otp', 'has_otp', 'stored_at'])
    w.writerows(rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment;filename=sms_bodies.csv'})

@router.post('/api/v3/import/snapshot', dependencies=[Depends(require_dashboard_auth)])
async def v3_import_snapshot(request: Request):
    """Import a previously exported snapshot JSON — restores aliases, notes, tags."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, 'Invalid JSON body')
    imported = {'aliases': 0, 'notes': 0, 'tags': 0, 'check_cache': 0}
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        for item in body.get('aliases', []):
            dk, alias = (item.get('device_key', ''), item.get('alias', ''))
            if dk and alias:
                conn.execute('INSERT INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET alias=excluded.alias,updated_at=excluded.updated_at', (dk[:360], alias[:80], now))
                imported['aliases'] += 1
        for item in body.get('notes', []):
            dk, note = (item.get('device_key', ''), item.get('note', ''))
            if dk:
                conn.execute('INSERT INTO device_notes(device_key,note,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET note=excluded.note,updated_at=excluded.updated_at', (dk[:360], note[:500], now))
                imported['notes'] += 1
        for item in body.get('tags', []):
            dk, tag = (item.get('device_key', ''), item.get('tag', ''))
            if dk:
                conn.execute('INSERT INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET tag=excluded.tag,updated_at=excluded.updated_at', (dk[:360], tag[:40], now))
                imported['tags'] += 1
    audit_event('snapshot.import', f'aliases={imported['aliases']} notes={imported['notes']} tags={imported['tags']}')
    return {'ok': True, 'imported': imported}

@router.get('/api/v3/export/sms-full.csv', dependencies=[Depends(require_dashboard_auth)])
async def v3_export_sms_full(otp_only: bool=False, online_only: bool=False, limit: int=2000):
    """Export SMS with full bodies, OTP, bank/card flags, device phone."""
    from fastapi.responses import StreamingResponse as SR
    snap = await _fetch_fleet_snapshot()
    blocked_set = _get_blocked_providers()
    msgs = [m for m in snap['messages'] if not m['is_ping'] and (not _is_provider_blocked(m.get('sender', ''), blocked_set))]
    if otp_only:
        msgs = [m for m in msgs if m['is_otp']]
    if online_only:
        msgs = [m for m in msgs if m['online']]
    msgs = msgs[:limit]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['timestamp', 'sender', 'otp', 'is_otp', 'is_bank', 'is_card', 'device_phone', 'sim0_phone', 'sim1_phone', 'device_name', 'device_id', 'online', 'network', 'host', 'account_slot', 'body'])
    for m in msgs:
        w.writerow([m['timestamp'], m['sender'], m['otp'], m['is_otp'], m['is_bank'], m['is_card'], m['device_phone'], m['sim0_phone'], m['sim1_phone'], m['device_name'], m['device_id'], m['online'], m['network'], m['host'], m['account_slot'], m['body']])
    buf.seek(0)
    audit_event('export.sms_full_csv', f'rows={len(msgs)} otp_only={otp_only}')
    return SR(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="sms_full.csv"'})

@router.get('/api/v3/numbers/intelligence', dependencies=[Depends(require_dashboard_auth)])
async def v3_number_intelligence(number: str):
    """Full intelligence report for a number: all check history, SMS mentions, devices."""
    num = re.sub('\\D', '', number)
    if len(num) < 10:
        raise HTTPException(400, 'Number must be at least 10 digits')
    num10 = num[-10:]
    with db_conn() as conn:
        checks = conn.execute('SELECT service,verdict,operator,is_registered,in_database,checked_at FROM check_cache WHERE number=? OR number LIKE ? ORDER BY checked_at DESC', (num10, f'%{num10}')).fetchall()
        rate_hist = conn.execute('SELECT service,checked_at,verdict,response_ms FROM number_check_rate WHERE number=? OR number LIKE ? ORDER BY checked_at DESC LIMIT 20', (num10, f'%{num10}')).fetchall()
    snap = await _fetch_fleet_snapshot()
    mentions = [{k: m[k] for k in ['sender', 'body', 'otp', 'is_otp', 'device_name', 'device_phone', 'timestamp', 'host']} for m in snap['messages'] if num10 in re.sub('\\D', '', m['device_phone'] + m['sim0_phone'] + m['sim1_phone'] + m['phone_in_sms'] + m['sender'] + m['body']) and (not m['is_ping'])][:20]
    owners = [{'device_key': f'{d['host']}:{d['id']}', 'name': d['name'], 'host': d['host']} for d in snap['devices'] if num10 in re.sub('\\D', '', d['phone'] + d['sim0_phone'] + d['sim1_phone'])]
    telecom = {}
    try:
        from telecom_intelligence import HLR_PREFIX_DIRECTORY
        prefix = num10[:4]
        info = HLR_PREFIX_DIRECTORY.get(prefix, ('Unknown', 'Unknown'))
        telecom = {'operator': info[0], 'circle': info[1], 'prefix': prefix}
    except Exception:
        pass
    return {'number': num10, 'number_e164': f'+91{num10}', 'telecom': telecom, 'check_history': [{'service': r[0], 'verdict': r[1], 'operator': r[2], 'is_registered': r[3], 'in_database': r[4], 'at': r[5]} for r in checks], 'rate_history': [{'service': r[0], 'at': r[1], 'verdict': r[2], 'ms': r[3]} for r in rate_hist], 'sms_mentions': mentions, 'device_owners': owners, 'summary': {'total_checks': len(checks), 'last_verdict': checks[0][1] if checks else None, 'last_operator': checks[0][2] if checks else None, 'sms_mentions': len(mentions), 'device_owners': len(owners)}}

@router.get('/api/v3/dashboard/config', dependencies=[Depends(require_dashboard_auth)])
async def v3_get_dashboard_config():
    """Return dashboard preferences stored in system_settings."""
    with db_conn() as conn:
        rows = conn.execute("SELECT key,value FROM system_settings WHERE key LIKE 'dashboard.%'").fetchall()
    return {'config': {r[0].replace('dashboard.', ''): r[1] for r in rows}}

@router.put('/api/v3/dashboard/config', dependencies=[Depends(require_dashboard_auth)])
async def v3_set_dashboard_config(request: Request):
    """Persist arbitrary dashboard config key-value pairs."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(400, 'Body must be a JSON object')
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        for k, v in list(body.items())[:50]:
            safe_key = f'dashboard.{re.sub('[^a-zA-Z0-9_]', '_', str(k)[:60])}'
            conn.execute('INSERT INTO system_settings(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at', (safe_key, str(v)[:500], now))
    return {'ok': True, 'saved': len(body)}

@router.get('/api/v3/health/extended', dependencies=[Depends(require_dashboard_auth)])
async def v3_health_extended():
    """Extended health check with component status and latency probes."""
    import sqlite3 as _sq3
    report: Dict[str, Any] = {'status': 'ok', 'version': '3.0.0', 'timestamp': _now_iso(), 'uptime_seconds': int(time.monotonic() - APP_STARTED_AT), 'components': {}}
    t0 = time.monotonic()
    try:
        with db_conn() as conn:
            conn.execute('SELECT 1').fetchone()
        report['components']['db'] = {'ok': True, 'latency_ms': round((time.monotonic() - t0) * 1000, 1)}
    except Exception as e:
        report['components']['db'] = {'ok': False, 'error': str(e)}
        report['status'] = 'degraded'
    accounts = _get_all_fb_accounts()
    fb_results = []
    for host, db_url, enc_auth in accounts[:3]:
        auth = _decrypt_auth(enc_auth)
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=5) as c:
                r = await c.get(f'{db_url.rstrip('/')}/.json', params={'auth': auth, 'shallow': 'true', 'limitToFirst': '1'})
            fb_results.append({'host': host, 'ok': r.status_code == 200, 'status_code': r.status_code, 'latency_ms': round((time.monotonic() - t0) * 1000, 1)})
        except Exception as e:
            fb_results.append({'host': host, 'ok': False, 'error': type(e).__name__})
            report['status'] = 'degraded'
    report['components']['firebase'] = {'accounts': len(accounts), 'probes': fb_results}
    tg_token = os.getenv('TELEGRAM_BOT_TOKEN', '')
    if tg_token:
        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=5) as c:
                r = await c.get(f'https://api.telegram.org/bot{tg_token}/getMe')
            report['components']['telegram'] = {'ok': r.status_code == 200, 'latency_ms': round((time.monotonic() - t0) * 1000, 1)}
        except Exception as e:
            report['components']['telegram'] = {'ok': False, 'error': type(e).__name__}
    else:
        report['components']['telegram'] = {'ok': False, 'error': 'no token configured'}
    report['components']['firebase_worker'] = {'ok': bool(state._worker_is_leader), 'is_leader': bool(state._worker_is_leader), 'task_alive': bool(state._firebase_worker_task and (not state._firebase_worker_task.done()))}
    return report

@router.get('/api/v3/accounts/favorites', dependencies=[Depends(require_dashboard_auth)])
async def v3_list_favorite_accounts():
    with db_conn() as conn:
        rows = conn.execute('SELECT url_key, url, updated_at FROM favorite_accounts ORDER BY updated_at DESC').fetchall()
    return {'favorites': [{'url_key': r[0], 'url': r[1], 'updated_at': r[2]} for r in rows]}

@router.post('/api/v3/accounts/favorites/toggle', dependencies=[Depends(require_dashboard_auth)])
async def v3_toggle_favorite_account(req: FavoriteAccountToggleRequest):
    clean = req.url.strip().rstrip('/')
    key = clean.lower()
    now = _now_iso()
    with db_conn() as conn:
        existing = conn.execute('SELECT 1 FROM favorite_accounts WHERE url_key=?', (key,)).fetchone()
        if existing:
            conn.execute('DELETE FROM favorite_accounts WHERE url_key=?', (key,))
            fav = False
        else:
            conn.execute('INSERT INTO favorite_accounts(url_key, url, updated_at) VALUES(?,?,?)', (key, clean, now))
            fav = True
    return {'ok': True, 'url': clean, 'url_key': key, 'favorite': fav}

@router.get('/api/v3/performance', dependencies=[Depends(require_dashboard_auth)])
async def v3_performance_telemetry():
    now_mono = time.monotonic()
    open_cb = [h for h, st in state._HOST_CIRCUIT_BREAKER.items() if now_mono < st.get('until', 0.0)]
    fav_cnt = 0
    blk_cnt = 0
    try:
        with db_conn() as conn:
            fav_cnt = conn.execute('SELECT COUNT(*) FROM favorite_accounts').fetchone()[0]
            blk_cnt = conn.execute('SELECT COUNT(*) FROM blocked_providers').fetchone()[0]
    except Exception:
        pass
    return {'ok': True, 'delta_seq': state._DELTA_STATE['seq'], 'cached_devices': len(state._DELTA_STATE['devices']), 'cached_messages': len(state._DELTA_STATE['messages']), 'active_sse_clients': len(state._DELTA_STATE['subscribers']), 'circuit_breaker_open_hosts': open_cb, 'blocked_providers_count': blk_cnt, 'favorite_accounts_count': fav_cnt, 'http_pool_active': state._SHARED_HTTP_CLIENT is not None and (not state._SHARED_HTTP_CLIENT.is_closed), 'uptime_seconds': round(now_mono - APP_STARTED_AT, 1)}

@router.post('/api/v3/maintenance/purge', dependencies=[Depends(require_dashboard_auth)])
async def v3_maintenance_purge(days: int=30):
    days = max(1, min(int(days or 30), 365))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db_conn() as conn:
        c1 = conn.execute('DELETE FROM sms_body_store WHERE stored_at < ?', (cutoff,)).rowcount
        c2 = conn.execute('DELETE FROM sms_event_feed WHERE at < ?', (cutoff,)).rowcount
        c3 = conn.execute('DELETE FROM audit_log WHERE at < ?', (cutoff,)).rowcount
    audit_event('maintenance.purge', f'days={days} sms={c1} feed={c2} audit={c3}')
    return {'ok': True, 'days': days, 'purged': {'sms_body_store': c1, 'sms_event_feed': c2, 'audit_log': c3}}
