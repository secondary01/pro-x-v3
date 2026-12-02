"""Scheduler, webhooks, favorites, fleet streams, blocked providers, batch commands.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from core.auth import require_dashboard_auth
from core.config import APP_STARTED_AT
from core.db import db_conn
from core.helpers import _fetch_fleet_snapshot
from core.helpers import _get_all_fb_accounts
from core.helpers import _ingest_snapshot_to_delta
from core.helpers import _now_iso
from core.helpers import _warm_delta_bg
from core.helpers import audit_event
from core.models import BatchDeviceCommand
from core.models import BlockProviderRequest
from core.models import CallForwardV3
from core.models import ScheduleCommandRequest
from core.models import WebhookCreateRequest
from core.telegram_send import _get_blocked_providers
from core.telegram_send import _is_provider_blocked
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from routes.call_forward import v3_send_call_forward
import asyncio
import httpx
import json
import os
import time
import uuid
from fastapi import APIRouter

router = APIRouter()


@router.get('/api/v3/scheduler/list', dependencies=[Depends(require_dashboard_auth)])
async def v3_list_scheduled():
    """List all scheduled commands."""
    with db_conn() as conn:
        rows = conn.execute('SELECT id,device_key,command_type,payload_json,run_at,status,result,created_at FROM scheduled_commands ORDER BY run_at ASC LIMIT 200').fetchall()
    return {'commands': [{'id': r[0], 'device_key': r[1], 'type': r[2], 'payload': json.loads(r[3]), 'run_at': r[4], 'status': r[5], 'result': r[6], 'created_at': r[7]} for r in rows]}

@router.post('/api/v3/scheduler/add', dependencies=[Depends(require_dashboard_auth)])
async def v3_schedule_command(req: ScheduleCommandRequest):
    """Schedule a command to run at a specific time."""
    cmd_id = str(uuid.uuid4())
    try:
        run_dt = datetime.fromisoformat(req.run_at.replace('Z', '+00:00'))
        if run_dt <= datetime.now(timezone.utc):
            raise HTTPException(400, 'run_at must be in the future')
    except ValueError:
        raise HTTPException(400, 'Invalid ISO datetime for run_at')
    with db_conn() as conn:
        conn.execute('INSERT INTO scheduled_commands(id,device_key,command_type,payload_json,run_at,status,created_at) VALUES(?,?,?,?,?,?,?)', (cmd_id, req.device_key, req.command_type, json.dumps(req.payload), req.run_at, 'pending', _now_iso()))
    audit_event('v3_command_scheduled', f'id={cmd_id} device={req.device_key} type={req.command_type} at={req.run_at}')
    return {'id': cmd_id, 'status': 'scheduled'}

@router.delete('/api/v3/scheduler/{cmd_id}', dependencies=[Depends(require_dashboard_auth)])
async def v3_cancel_scheduled(cmd_id: str):
    """Cancel a pending scheduled command."""
    with db_conn() as conn:
        rows = conn.execute("UPDATE scheduled_commands SET status='cancelled' WHERE id=? AND status='pending'", (cmd_id,)).rowcount
    if not rows:
        raise HTTPException(404, 'Command not found or already executed')
    return {'cancelled': True}

@router.post('/api/v3/scheduler/run-due', dependencies=[Depends(require_dashboard_auth)])
async def v3_run_due_commands():
    """Execute any scheduled commands that are now due — call this from a cron or manually."""
    now_iso = _now_iso()
    with db_conn() as conn:
        due = conn.execute("SELECT id,device_key,command_type,payload_json FROM scheduled_commands WHERE status='pending' AND run_at<=? LIMIT 20", (now_iso,)).fetchall()
    executed = []
    for cmd_id, device_key, cmd_type, payload_json in due:
        try:
            payload = json.loads(payload_json)
            result = 'unknown_type'
            if cmd_type == 'call_forward':
                req = CallForwardV3(device_key=device_key, forward_number=payload.get('forward_number', ''), sim=payload.get('sim', 1), action=payload.get('action', 'ACTIVATE'))
                r = await v3_send_call_forward(req)
                result = 'sent' if r.get('sent') else 'failed'
            with db_conn() as conn:
                conn.execute("UPDATE scheduled_commands SET status='executed',result=?,executed_at=? WHERE id=?", (result, now_iso, cmd_id))
            executed.append({'id': cmd_id, 'result': result})
        except Exception as e:
            with db_conn() as conn:
                conn.execute("UPDATE scheduled_commands SET status='error',result=? WHERE id=?", (str(e)[:200], cmd_id))
            executed.append({'id': cmd_id, 'result': 'error', 'error': str(e)})
    return {'executed': executed, 'count': len(executed)}

@router.get('/api/v3/metrics/stream', dependencies=[Depends(require_dashboard_auth)])
async def v3_metrics_stream():
    """Server-Sent Events stream of live metrics — fires every 5 seconds."""
    from fastapi.responses import StreamingResponse as SR

    async def gen():
        while True:
            try:
                with db_conn() as conn:
                    chk = conn.execute('SELECT COUNT(*) FROM check_cache').fetchone()[0]
                    act = conn.execute("SELECT COUNT(*) FROM check_cache WHERE verdict='ACTIVE'").fetchone()[0]
                    sms = conn.execute('SELECT COUNT(*) FROM sms_event_feed').fetchone()[0]
                    fwd = conn.execute('SELECT COUNT(*) FROM call_forward_log').fetchone()[0]
                    fwd_active = conn.execute('SELECT COUNT(*) FROM forward_status_cache WHERE active=1').fetchone()[0]
                payload = json.dumps({'ts': datetime.now(timezone.utc).isoformat(), 'total_checks': chk, 'active': act, 'sms': sms, 'fwd_commands': fwd, 'fwd_active_devices': fwd_active, 'uptime': int(time.monotonic() - APP_STARTED_AT), 'worker_live': bool(state._worker_is_leader)})
                yield f'data: {payload}\n\n'
            except Exception as e:
                yield f'data: {json.dumps({'error': str(e)})}\n\n'
            await asyncio.sleep(5)
    return SR(gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

@router.get('/api/v3/favorites', dependencies=[Depends(require_dashboard_auth)])
async def v3_list_favorites():
    """List favorited check results (high-value ACTIVE numbers)."""
    with db_conn() as conn:
        try:
            rows = conn.execute("SELECT service,number,verdict,operator,is_registered,in_database,checked_at FROM check_cache WHERE verdict='ACTIVE' ORDER BY checked_at DESC LIMIT 500").fetchall()
        except Exception:
            rows = []
    return {'favorites': [{'service': r[0], 'number': r[1], 'verdict': r[2], 'operator': r[3], 'is_registered': r[4], 'in_database': r[5], 'checked_at': r[6]} for r in rows], 'total': len(rows)}

@router.get('/api/v3/checker/results/stream', dependencies=[Depends(require_dashboard_auth)])
async def v3_check_results_stream(service: str='', verdict: str='', limit: int=200):
    """Stream check results as NDJSON for large exports."""
    from fastapi.responses import StreamingResponse as SR

    async def gen():
        with db_conn() as conn:
            q = 'SELECT service,number,verdict,operator,is_registered,in_database,checked_at FROM check_cache WHERE 1=1'
            args = []
            if service:
                q += ' AND service=?'
                args.append(service)
            if verdict:
                q += ' AND verdict=?'
                args.append(verdict.upper())
            q += ' ORDER BY checked_at DESC LIMIT ?'
            args.append(min(limit, 5000))
            rows = conn.execute(q, args).fetchall()
        for row in rows:
            yield (json.dumps({'service': row[0], 'number': row[1], 'verdict': row[2], 'operator': row[3], 'is_registered': row[4], 'in_database': row[5], 'checked_at': row[6]}) + '\n')
    return SR(gen(), media_type='application/x-ndjson', headers={'Content-Disposition': 'attachment; filename=check_results.ndjson'})

@router.post('/api/v3/devices/batch-command', dependencies=[Depends(require_dashboard_auth)])
async def v3_batch_device_command(req: BatchDeviceCommand):
    """
    Dispatch any supported command to multiple devices.
    schedule_delay_seconds > 0 → queues as scheduled commands staggered 1s apart.
    = 0 → immediate parallel dispatch (call_forward only right now).
    """
    keys = [k.strip() for k in req.device_keys if k.strip()][:50]
    results = []
    if req.schedule_delay_seconds > 0:
        base = datetime.now(timezone.utc) + timedelta(seconds=req.schedule_delay_seconds)
        with db_conn() as conn:
            for i, dk in enumerate(keys):
                cmd_id = str(uuid.uuid4())
                run_at = (base + timedelta(seconds=i)).isoformat()
                conn.execute('INSERT INTO scheduled_commands(id,device_key,command_type,payload_json,run_at,status,created_at) VALUES(?,?,?,?,?,?,?)', (cmd_id, dk, req.command_type, json.dumps(req.payload), run_at, 'pending', _now_iso()))
                results.append({'device_key': dk, 'scheduled': True, 'run_at': run_at, 'id': cmd_id})
        audit_event('v3_batch_command.scheduled', f'type={req.command_type} count={len(keys)} delay={req.schedule_delay_seconds}s')
        return {'mode': 'scheduled', 'results': results, 'total': len(results)}
    if req.command_type == 'call_forward':

        async def _one(dk: str):
            try:
                single = CallForwardV3(device_key=dk, forward_number=req.payload.get('forward_number', ''), sim=int(req.payload.get('sim', 1)), action=str(req.payload.get('action', 'ACTIVATE')).upper())
                r = await v3_send_call_forward(single)
                return {'device_key': dk, 'sent': r.get('sent', False), 'host': r.get('host', '')}
            except Exception as e:
                return {'device_key': dk, 'sent': False, 'error': str(e)}
        results = list(await asyncio.gather(*[_one(dk) for dk in keys]))
    else:
        results = [{'device_key': dk, 'error': f'unsupported command_type: {req.command_type}'} for dk in keys]
    sent = sum((1 for r in results if r.get('sent')))
    audit_event('v3_batch_command.immediate', f'type={req.command_type} count={len(keys)} sent={sent}')
    return {'mode': 'immediate', 'results': results, 'sent': sent, 'total': len(results)}

@router.post('/api/v3/checker/recheck-empty', dependencies=[Depends(require_dashboard_auth)])
async def v3_recheck_empty_numbers(service: str, limit: int=50):
    """
    Queue a bulk recheck of all numbers that last returned EMPTY for a service.
    Returns the numbers queued — actual re-checking happens via /api/check/bulk.
    """
    if not service:
        raise HTTPException(400, 'service is required')
    with db_conn() as conn:
        rows = conn.execute("SELECT number FROM check_cache WHERE service=? AND verdict='EMPTY' ORDER BY checked_at ASC LIMIT ?", (service, min(limit, 500))).fetchall()
    numbers = [r[0] for r in rows]
    if not numbers:
        return {'queued': 0, 'message': f'No EMPTY numbers found for service: {service}'}
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
            h = {}
            if os.getenv('DASHBOARD_TOKEN'):
                h['Authorization'] = f'Bearer {os.getenv('DASHBOARD_TOKEN', '')}'
            base = os.getenv('APP_ROOT_PATH', '')
            r = await client.post(f'http://127.0.0.1:{os.getenv('PORT', '8000')}{base}/api/check/bulk', json={'service': service, 'numbers': numbers}, headers=h)
            queued = r.status_code in (200, 202)
    except Exception:
        queued = False
    audit_event('v3_recheck_empty', f'service={service} numbers={len(numbers)} queued={queued}')
    return {'queued': len(numbers) if queued else 0, 'numbers': numbers[:20], 'total': len(numbers), 'service': service, 'dispatched': queued}

@router.post('/api/v3/db/optimize', dependencies=[Depends(require_dashboard_auth)])
async def v3_db_optimize():
    """
    Create missing performance indexes + run ANALYZE + VACUUM.
    Safe to run repeatedly — all CREATE INDEX statements use IF NOT EXISTS.
    """
    indexes = [('idx_cc_svc_num', 'check_cache', 'service, number'), ('idx_cc_verdict', 'check_cache', 'verdict, service'), ('idx_cc_checked', 'check_cache', 'checked_at DESC'), ('idx_sef_at', 'sms_event_feed', 'at DESC'), ('idx_sef_sender', 'sms_event_feed', 'sender'), ('idx_cfl_device', 'call_forward_log', 'device_key, issued_at DESC'), ('idx_cfl_action', 'call_forward_log', 'action, status'), ('idx_sched_run', 'scheduled_commands', 'run_at, status'), ('idx_sbs_otp', 'sms_body_store', 'has_otp, stored_at DESC'), ('idx_sbs_device', 'sms_body_store', 'device_key, stored_at DESC'), ('idx_audit_at', 'audit_log', 'at DESC'), ('idx_nrate_num', 'number_check_rate', 'number, checked_at DESC'), ('idx_devrate_dk', 'device_rate_tracking', 'device_key, event_at DESC'), ('idx_fsc_active', 'forward_status_cache', 'active, updated_at DESC')]
    created = []
    errors = []
    with db_conn() as conn:
        for idx_name, table, cols in indexes:
            try:
                conn.execute(f'CREATE INDEX IF NOT EXISTS {idx_name} ON {table}({cols})')
                created.append(idx_name)
            except Exception as e:
                errors.append({'index': idx_name, 'error': str(e)})
        try:
            conn.execute('ANALYZE')
        except Exception:
            pass
    try:
        import sqlite3 as _sq3
        db_path = os.getenv('CHECKER_DB_PATH', 'checker_cache.db')
        con = _sq3.connect(db_path)
        con.execute('VACUUM')
        con.close()
    except Exception as e:
        errors.append({'index': 'VACUUM', 'error': str(e)})
    audit_event('v3_db_optimize', f'indexes={len(created)} errors={len(errors)}')
    return {'indexes_created_or_verified': created, 'errors': errors, 'ok': not errors}

@router.get('/api/v3/providers/blocked', dependencies=[Depends(require_dashboard_auth)])
async def v3_list_blocked_providers():
    with db_conn() as conn:
        rows = conn.execute('SELECT sender_key, display_name, blocked_at FROM blocked_providers ORDER BY blocked_at DESC').fetchall()
    return {'blocked': [{'sender_key': r[0], 'sender': r[1], 'blocked_at': r[2]} for r in rows], 'total': len(rows)}

@router.post('/api/v3/providers/blocked', dependencies=[Depends(require_dashboard_auth)])
async def v3_block_provider(req: BlockProviderRequest):
    display = req.sender.strip()
    key = display.casefold()
    if not key:
        raise HTTPException(400, 'Provider name required')
    now = _now_iso()
    with db_conn() as conn:
        conn.execute('INSERT INTO blocked_providers(sender_key, display_name, blocked_at) VALUES(?,?,?) ON CONFLICT(sender_key) DO UPDATE SET display_name=excluded.display_name, blocked_at=excluded.blocked_at', (key, display, now))
    state._FLEET_CACHE['data'] = None
    audit_event('provider.block', f'sender={display}')
    return {'ok': True, 'sender': display, 'sender_key': key, 'blocked_at': now}

@router.delete('/api/v3/providers/blocked/{sender}', dependencies=[Depends(require_dashboard_auth)])
async def v3_unblock_provider(sender: str):
    key = sender.strip().casefold()
    with db_conn() as conn:
        cur = conn.execute('DELETE FROM blocked_providers WHERE sender_key=?', (key,))
    state._FLEET_CACHE['data'] = None
    audit_event('provider.unblock', f'sender={sender}')
    return {'ok': True, 'removed': cur.rowcount > 0, 'sender_key': key}

@router.get('/api/v3/fleet/delta', dependencies=[Depends(require_dashboard_auth)])
async def v3_fleet_delta(since: int=0, limit: int=50, refresh: bool=False):
    t0 = time.monotonic()
    if refresh or time.monotonic() - state._DELTA_STATE['last_poll_ts'] > 3.0:
        try:
            asyncio.create_task(_warm_delta_bg())
        except Exception:
            pass
    if state._DELTA_STATE['seq'] == 0 and since == 0 and _get_all_fb_accounts():
        try:
            snap = await _fetch_fleet_snapshot(per_device_limit=50)
            _ingest_snapshot_to_delta(snap)
        except Exception:
            pass
    blocked_set = _get_blocked_providers()
    max_msg = max(1, min(int(limit or 50), 50))
    devs = [d for s, d in state._DELTA_STATE['devices'].values() if s > since]
    msgs = [m for s, m in sorted(state._DELTA_STATE['messages'].values(), key=lambda x: x[0], reverse=True) if s > since and (not _is_provider_blocked(m.get('sender', ''), blocked_set))][:max_msg]
    return {'ok': True, 'seq': state._DELTA_STATE['seq'], 'full': since == 0, 'devices': devs, 'messages': msgs, 'server_ms': round((time.monotonic() - t0) * 1000, 2)}

@router.get('/api/v3/fleet/stream', dependencies=[Depends(require_dashboard_auth)])
async def v3_fleet_stream():
    if len(state._DELTA_STATE['subscribers']) >= 500:
        raise HTTPException(503, 'Too many concurrent live stream subscribers')
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    state._DELTA_STATE['subscribers'].add(q)

    async def _gen():
        try:
            yield f'event: connected\ndata: {json.dumps({'seq': state._DELTA_STATE['seq']})}\n\n'
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=15.0)
                    blocked_set = _get_blocked_providers()
                    msgs = [m for m in item.get('messages', []) if not _is_provider_blocked(m.get('sender', ''), blocked_set)]
                    out = {'seq': item['seq'], 'devices': item.get('devices', []), 'messages': msgs}
                    if out['devices'] or out['messages']:
                        yield f'event: delta\ndata: {json.dumps(out)}\n\n'
                except asyncio.TimeoutError:
                    yield f': keepalive {state._DELTA_STATE['seq']}\n\n'
        finally:
            state._DELTA_STATE['subscribers'].discard(q)
    return StreamingResponse(_gen(), media_type='text/event-stream', headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

@router.get('/api/v3/webhooks', dependencies=[Depends(require_dashboard_auth)])
async def v3_list_webhooks():
    with db_conn() as conn:
        rows = conn.execute('SELECT id, name, url, otp_only, enabled, created_at FROM webhooks ORDER BY id DESC').fetchall()
    return {'webhooks': [{'id': r[0], 'name': r[1], 'url': r[2], 'otp_only': bool(r[3]), 'enabled': bool(r[4]), 'created_at': r[5]} for r in rows]}

@router.post('/api/v3/webhooks', dependencies=[Depends(require_dashboard_auth)])
async def v3_add_webhook(req: WebhookCreateRequest):
    u = req.url.strip()
    if not u.startswith(('https://', 'http://')):
        raise HTTPException(400, 'Webhook URL must start with http:// or https://')
    now = _now_iso()
    with db_conn() as conn:
        conn.execute('INSERT INTO webhooks(name, url, otp_only, enabled, created_at) VALUES(?,?,?,1,?) ON CONFLICT(url) DO UPDATE SET name=excluded.name, otp_only=excluded.otp_only, enabled=1', (req.name.strip(), u, int(req.otp_only), now))
    audit_event('webhook.add', f'name={req.name}')
    return {'ok': True, 'name': req.name.strip(), 'url': u}

@router.delete('/api/v3/webhooks/{wh_id}', dependencies=[Depends(require_dashboard_auth)])
async def v3_delete_webhook(wh_id: int):
    with db_conn() as conn:
        cur = conn.execute('DELETE FROM webhooks WHERE id=?', (wh_id,))
    return {'ok': True, 'deleted': cur.rowcount > 0}
