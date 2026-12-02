"""Device aliases, notes, tags, watch, inventory, verified numbers, ping, telecom lookup.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from collections import defaultdict, deque
from core.auth import require_dashboard_auth
from core.db import db_conn
from core.helpers import _decrypt_auth
from core.helpers import _fernet
from core.helpers import _fetch_fleet_snapshot
from core.helpers import _get_all_fb_accounts
from core.helpers import _load_verified_json_file
from core.helpers import _now_iso
from core.helpers import _persist_verified_number
from core.helpers import _save_verified_json_file
from core.helpers import audit_event
from core.models import BatchAliasEntry
from core.models import BatchNoteEntry
from core.models import DeviceAliasRequest
from core.models import DeviceNoteRequest
from core.models import DeviceTagRequest
from core.models import DeviceWatchToggleRequest
from core.models import DispatchedPingMarkRequest
from core.models import PingBroadcastRequest
from core.models import VerifiedNumbersSyncRequest
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from typing import List
from typing import List, Optional, Dict, Any
from urllib.parse import quote
import asyncio
import httpx
import re
from fastapi import APIRouter

router = APIRouter()


@router.get('/api/devices/aliases', dependencies=[Depends(require_dashboard_auth)])
async def list_device_aliases():
    with db_conn() as conn:
        rows = conn.execute('SELECT device_key, alias, updated_at FROM device_aliases ORDER BY device_key').fetchall()
    return {'aliases': [{'device_key': r[0], 'alias': r[1], 'updated_at': r[2]} for r in rows]}

@router.put('/api/devices/aliases', dependencies=[Depends(require_dashboard_auth)])
async def set_device_alias(payload: DeviceAliasRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    alias = payload.alias.strip()[:80]
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        conn.execute('INSERT INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET alias=excluded.alias, updated_at=excluded.updated_at', (key, alias, now))
    audit_event('device.alias.set', f'{key} -> {alias}')
    return {'ok': True, 'device_key': key, 'alias': alias}

@router.delete('/api/devices/aliases/{device_key:path}', dependencies=[Depends(require_dashboard_auth)])
async def delete_device_alias(device_key: str):
    with db_conn() as conn:
        cur = conn.execute('DELETE FROM device_aliases WHERE device_key=?', (device_key.strip(),))
    audit_event('device.alias.delete', device_key)
    return {'ok': True, 'deleted': cur.rowcount > 0}

@router.get('/api/devices/notes', dependencies=[Depends(require_dashboard_auth)])
async def list_device_notes():
    with db_conn() as conn:
        rows = conn.execute('SELECT device_key, note, updated_at FROM device_notes ORDER BY updated_at DESC').fetchall()
    return {'notes': [{'device_key': r[0], 'note': r[1], 'updated_at': r[2]} for r in rows]}

@router.put('/api/devices/notes', dependencies=[Depends(require_dashboard_auth)])
async def set_device_note(payload: DeviceNoteRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    note = payload.note.strip()[:500]
    with db_conn() as conn:
        if not note:
            conn.execute('DELETE FROM device_notes WHERE device_key=?', (key,))
        else:
            conn.execute('INSERT INTO device_notes(device_key,note,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET note=excluded.note, updated_at=excluded.updated_at', (key, note, datetime.now(timezone.utc).isoformat()))
    audit_event('device.note.update', key)
    return {'ok': True, 'device_key': key, 'note': note}

@router.get('/api/devices/tags', dependencies=[Depends(require_dashboard_auth)])
async def list_device_tags():
    with db_conn() as conn:
        rows = conn.execute('SELECT device_key, tag, updated_at FROM device_tags ORDER BY tag, device_key').fetchall()
    return {'tags': [{'device_key': r[0], 'tag': r[1], 'updated_at': r[2]} for r in rows]}

@router.put('/api/devices/tags', dependencies=[Depends(require_dashboard_auth)])
async def set_device_tag(payload: DeviceTagRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    tag = payload.tag.strip()[:40]
    with db_conn() as conn:
        if not tag:
            conn.execute('DELETE FROM device_tags WHERE device_key=?', (key,))
        else:
            conn.execute('INSERT INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET tag=excluded.tag, updated_at=excluded.updated_at', (key, tag, datetime.now(timezone.utc).isoformat()))
    audit_event('device.tag.update', f'{key} -> {tag or 'cleared'}')
    return {'ok': True, 'device_key': key, 'tag': tag}

@router.put('/api/devices/watch', dependencies=[Depends(require_dashboard_auth)])
async def toggle_device_watch(payload: DeviceWatchToggleRequest):
    from datetime import datetime, timezone
    key = payload.device_key.strip()[:360]
    now = datetime.now(timezone.utc).isoformat()
    with db_conn() as conn:
        conn.execute('INSERT INTO telegram_device_watches(device_key,enabled,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET enabled=excluded.enabled, updated_at=excluded.updated_at', (key, 1 if payload.enabled else 0, now))
    audit_event('device.watch.api', f'{key} enabled={payload.enabled}')
    return {'ok': True, 'device_key': key, 'enabled': payload.enabled}

@router.get('/api/devices/inventory', dependencies=[Depends(require_dashboard_auth)])
async def unified_device_inventory(online_only: bool=False, tag: str='', q: str=''):
    try:
        from .telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online
    except ImportError:
        from telegram_control import DEVICE_NODES, _device_name, _device_phone, _is_online
    with db_conn() as conn:
        accounts = conn.execute('SELECT host,database_url,encrypted_auth FROM firebase_accounts ORDER BY host').fetchall()
        aliases = {r[0]: r[1] for r in conn.execute('SELECT device_key, alias FROM device_aliases').fetchall()}
        notes = {r[0]: r[1] for r in conn.execute('SELECT device_key, note FROM device_notes').fetchall()}
        tags = {r[0]: r[1] for r in conn.execute('SELECT device_key, tag FROM device_tags').fetchall()}
        watches = {r[0] for r in conn.execute('SELECT device_key FROM telegram_device_watches WHERE enabled=1').fetchall()}
        web_favs = {r[0] for r in conn.execute('SELECT device_id FROM website_device_favorites').fetchall()}
        verified_rows = conn.execute('SELECT device_key, device_id, sim_slot, phone FROM verified_device_numbers ORDER BY sim_slot ASC').fetchall()
        verified_slots_by_key = defaultdict(dict)
        verified_slots_by_id = defaultdict(dict)
        for r_k, r_id, r_sim, r_ph in verified_rows:
            verified_slots_by_key[r_k][int(r_sim)] = r_ph
            verified_slots_by_id[r_id][int(r_sim)] = r_ph
    devices = []
    errors = 0
    async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(12, connect=6)) as client:
        for host, database_url, encrypted_auth in accounts:
            try:
                auth = _fernet().decrypt(bytes(encrypted_auth)).decode()
                records = None
                for node in DEVICE_NODES:
                    resp = await client.get(f'{database_url}/{quote(node, safe='')}.json', params={'auth': auth}, headers={'Accept': 'application/json'})
                    if resp.status_code in (401, 403):
                        errors += 1
                        break
                    if resp.status_code == 404:
                        continue
                    if resp.status_code != 200:
                        errors += 1
                        continue
                    val = resp.json()
                    if isinstance(val, dict) and val:
                        records = val
                        break
                if not isinstance(records, dict):
                    continue
                for device_id, raw in records.items():
                    if not isinstance(raw, dict):
                        continue
                    did = str(device_id)
                    dkey = f'{host}:{did}'
                    slot_map = {**verified_slots_by_id.get(did, {}), **verified_slots_by_key.get(dkey, {})}
                    sim0_p = slot_map.get(0, '')
                    sim1_p = slot_map.get(1, '')
                    raw_sims = raw.get('sims')
                    if isinstance(raw_sims, dict):
                        raw_sims = list(raw_sims.values())
                    if isinstance(raw_sims, list):
                        if len(raw_sims) > 0 and (not sim0_p):
                            s0 = raw_sims[0]
                            sim0_p = _device_phone(s0) if isinstance(s0, dict) else _device_phone({'phone': str(s0)})
                        if len(raw_sims) > 1 and (not sim1_p):
                            s1 = raw_sims[1]
                            sim1_p = _device_phone(s1) if isinstance(s1, dict) else _device_phone({'phone': str(s1)})
                    primary_p = sim0_p or sim1_p or _device_phone(raw)
                    all_p = list(dict.fromkeys([p for p in [sim0_p, sim1_p, _device_phone(raw)] if p]))
                    devices.append({'device_key': dkey, 'id': did, 'host': host, 'name': _device_name(raw, did), 'alias': aliases.get(dkey, ''), 'tag': tags.get(dkey, ''), 'note': notes.get(dkey, ''), 'phone': primary_p, 'sim0_phone': sim0_p, 'sim1_phone': sim1_p, 'all_phones': all_p, 'verified_phone': sim0_p or sim1_p, 'online': _is_online(raw), 'watched': dkey in watches, 'favorite': did in web_favs, 'model': str(raw.get('model') or raw.get('deviceModel') or raw.get('modelName') or ''), 'brand': str(raw.get('brand') or '')})
            except Exception:
                errors += 1
    q_cf = q.strip().casefold()
    tag_cf = tag.strip().casefold()
    filtered = []
    for d in devices:
        if online_only and (not d['online']):
            continue
        if tag_cf and d['tag'].casefold() != tag_cf:
            continue
        if q_cf:
            hay = f'{d['id']} {d['name']} {d['alias']} {d['phone']} {d['model']} {d['tag']} {d['host']}'.casefold()
            if q_cf not in hay:
                continue
        filtered.append(d)
    return {'ok': True, 'total': len(filtered), 'errors': errors, 'devices': filtered}

@router.get('/api/devices/verified-numbers', dependencies=[Depends(require_dashboard_auth)])
async def list_verified_device_numbers():
    jdata = _load_verified_json_file()
    with db_conn() as conn:
        rows = conn.execute('SELECT device_key, device_id, host, phone, sim_slot, verified_by, updated_at FROM verified_device_numbers ORDER BY updated_at DESC').fetchall()
    return {'ok': True, 'verified': [{'device_key': r[0], 'device_id': r[1], 'host': r[2], 'phone': r[3], 'sim_slot': r[4], 'verified_by': r[5], 'updated_at': r[6]} for r in rows], 'file_verified': jdata.get('verified', {}), 'dispatched': jdata.get('dispatched', {})}

@router.post('/api/devices/ping-dispatched', dependencies=[Depends(require_dashboard_auth)])
async def mark_ping_dispatched(payload: DispatchedPingMarkRequest):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    jdata = _load_verified_json_file()
    dmap = jdata.setdefault('dispatched', {})
    with db_conn() as conn:
        for raw_k in payload.keys:
            k = str(raw_k or '').strip()[:360]
            if not k:
                continue
            dmap[k] = now
            dev_k, _, sl = k.rpartition(':')
            if dev_k and sl in ('0', '1'):
                conn.execute('INSERT OR IGNORE INTO verified_ping_dispatched(device_key,sim_slot,dispatched_at) VALUES(?,?,?)', (dev_k, int(sl), now))
    _save_verified_json_file(jdata)
    return {'ok': True}

@router.post('/api/devices/verified-numbers/sync', dependencies=[Depends(require_dashboard_auth)])
async def sync_verified_device_numbers(payload: VerifiedNumbersSyncRequest):
    saved = 0
    for it in payload.items:
        digits = re.sub('\\D', '', it.phone)
        phone = digits[-10:] if len(digits) >= 10 else ''
        if not re.fullmatch('[6-9]\\d{9}', phone):
            continue
        slot_norm = 0 if it.sim_slot == 0 else 1
        _persist_verified_number(it.device_key.strip(), it.device_id.strip(), it.host.strip(), phone, slot_norm, it.verified_by)
        saved += 1
    if saved:
        audit_event('device.verified_numbers.sync', f'saved={saved}')
    return {'ok': True, 'saved': saved}

@router.post('/api/devices/ping-discover', dependencies=[Depends(require_dashboard_auth)])
async def trigger_ping_discovery(payload: PingBroadcastRequest):
    from datetime import datetime, timezone
    inv = await unified_device_inventory(online_only=payload.only_online)
    devices = inv.get('devices', [])
    explicit_keys = {k.strip() for k in payload.device_keys if k.strip()}
    targets = []
    for dev in devices:
        if explicit_keys and dev['device_key'] not in explicit_keys and (dev['id'] not in explicit_keys):
            continue
        if payload.only_unknown_numbers and dev.get('phone'):
            continue
        if re.sub('\\D', '', str(dev.get('phone') or ''))[-10:] == payload.receiver_number:
            continue
        targets.append(dev)
    with db_conn() as conn:
        acc_map = {r[0]: (r[1], _fernet().decrypt(bytes(r[2])).decode()) for r in conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts').fetchall()}
    queued = 0
    failed = 0
    mode = payload.sim_mode.strip().lower()
    sim_indices = [0] if mode == '0' else [1] if mode == '1' else [0, 1]
    async with httpx.AsyncClient(trust_env=False, timeout=12) as client:
        for dev in targets:
            acc = acc_map.get(dev['host'])
            if not acc:
                failed += 1
                continue
            db_url, auth = acc
            jdata = _load_verified_json_file()
            dmap = jdata.get('dispatched', {})
            for sim_idx in sim_indices:
                if payload.only_unknown_numbers:
                    if sim_idx == 0 and dev.get('sim0_phone'):
                        continue
                    if sim_idx == 1 and dev.get('sim1_phone'):
                        continue
                    if f'{dev['id']}:{sim_idx}' in dmap or f'{dev['device_key']}:{sim_idx}' in dmap:
                        continue
                apk_from_slot = sim_idx + 1
                ping_msg = f'PROX-ID:{dev['id']}|SIM:{sim_idx}'
                try:
                    resp = await client.put(f'{db_url}/clients/{quote(dev['id'], safe='')}/webhookEvent/sendSms.json', params={'auth': auth}, json={'from': apk_from_slot, 'to': '+91' + payload.receiver_number, 'message': ping_msg, 'isSended': False})
                    if resp.status_code == 200:
                        queued += 1
                        jdata = _load_verified_json_file()
                        dmap = jdata.setdefault('dispatched', {})
                        dmap[f'{dev['id']}:{sim_idx}'] = datetime.now(timezone.utc).isoformat()
                        dmap[f'{dev['device_key']}:{sim_idx}'] = datetime.now(timezone.utc).isoformat()
                        _save_verified_json_file(jdata)
                    else:
                        failed += 1
                except Exception:
                    failed += 1
                if len(sim_indices) > 1:
                    await asyncio.sleep(1.2)
    audit_event('device.ping_discover', f'receiver={payload.receiver_number} targets={len(targets)} queued={queued} failed={failed}')
    return {'ok': True, 'receiver_number': payload.receiver_number, 'targeted_devices': len(targets), 'sms_queued': queued, 'failed': failed}

@router.get('/api/telecom/lookup')
async def telecom_number_lookup(number: str, sender: str=''):
    try:
        from .telecom_intelligence import lookup_indian_number, classify_sender_id
    except ImportError:
        from telecom_intelligence import lookup_indian_number, classify_sender_id
    info = lookup_indian_number(number)
    sender_info = classify_sender_id(sender) if sender else {}
    return {'ok': True, 'telecom': info, 'sender': sender_info}

@router.post('/api/v3/devices/track-event', dependencies=[Depends(require_dashboard_auth)])
async def v3_track_device_event(device_key: str, event_type: str, detail: str=''):
    """Track an arbitrary event for a device (for custom rate monitoring)."""
    with db_conn() as conn:
        conn.execute('INSERT INTO device_rate_tracking(device_key,event_type,event_at,detail) VALUES(?,?,?,?)', (device_key, event_type, _now_iso(), detail[:500]))
    return {'tracked': True}

@router.get('/api/v3/devices/rate', dependencies=[Depends(require_dashboard_auth)])
async def v3_device_event_rate(device_key: str, event_type: str='', hours: int=24):
    """Return event rate for a device over the past N hours."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with db_conn() as conn:
        q = 'SELECT event_type, COUNT(*) cnt FROM device_rate_tracking WHERE device_key=? AND event_at>=?'
        args = [device_key, cutoff]
        if event_type:
            q += ' AND event_type=?'
            args.append(event_type)
        q += ' GROUP BY event_type'
        rows = conn.execute(q, args).fetchall()
    return {'device_key': device_key, 'hours': hours, 'rates': [{'type': r[0], 'count': r[1]} for r in rows]}

@router.get('/api/v3/telecom/batch-lookup', dependencies=[Depends(require_dashboard_auth)])
async def v3_telecom_batch_lookup(numbers: str):
    """Batch telecom HLR prefix lookup for comma-separated numbers."""
    try:
        from telecom_intelligence import HLR_PREFIX_DIRECTORY
    except ImportError:
        raise HTTPException(503, 'Telecom intelligence module not available')
    nums = [re.sub('\\D', '', n.strip()) for n in numbers.split(',') if re.sub('\\D', '', n.strip())]
    nums = nums[:50]
    results = []
    for num in nums:
        if len(num) >= 10:
            prefix = num[:4]
            info = HLR_PREFIX_DIRECTORY.get(prefix, ('Unknown', 'Unknown'))
            results.append({'number': num, 'number_e164': f'+91{num[-10:]}', 'prefix': prefix, 'operator': info[0], 'circle': info[1]})
    return {'results': results, 'count': len(results)}

@router.put('/api/devices/aliases/batch', dependencies=[Depends(require_dashboard_auth)])
async def batch_set_device_aliases(entries: List[BatchAliasEntry]):
    """Set aliases for multiple devices in one call."""
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    with db_conn() as conn:
        for e in entries[:100]:
            key = e.device_key.strip()[:360]
            alias = e.alias.strip()[:80]
            if alias:
                conn.execute('INSERT INTO device_aliases(device_key,alias,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET alias=excluded.alias,updated_at=excluded.updated_at', (key, alias, now))
            else:
                conn.execute('DELETE FROM device_aliases WHERE device_key=?', (key,))
            written += 1
    audit_event('device.alias.batch', f'count={written}')
    return {'ok': True, 'written': written}

@router.put('/api/devices/notes/batch', dependencies=[Depends(require_dashboard_auth)])
async def batch_set_device_notes(entries: List[BatchNoteEntry]):
    now = datetime.now(timezone.utc).isoformat()
    written = 0
    with db_conn() as conn:
        for e in entries[:100]:
            key = e.device_key.strip()
            note = e.note.strip()[:500]
            if note:
                conn.execute('INSERT INTO device_notes(device_key,note,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET note=excluded.note,updated_at=excluded.updated_at', (key, note, now))
            else:
                conn.execute('DELETE FROM device_notes WHERE device_key=?', (key,))
            written += 1
    audit_event('device.note.batch', f'count={written}')
    return {'ok': True, 'written': written}

@router.get('/api/v3/devices/tags', dependencies=[Depends(require_dashboard_auth)])
async def v3_list_all_tags():
    """Return all device tags with device-key → tag map."""
    with db_conn() as conn:
        rows = conn.execute('SELECT device_key,tag,updated_at FROM device_tags ORDER BY tag,device_key').fetchall()
    tags = {}
    for dk, tag, ua in rows:
        tags.setdefault(tag, []).append({'device_key': dk, 'updated_at': ua})
    all_tags = sorted(tags.keys())
    return {'tags': tags, 'all_tags': all_tags, 'total': len(rows)}

@router.put('/api/v3/devices/tags', dependencies=[Depends(require_dashboard_auth)])
async def v3_set_device_tag(device_key: str, tag: str):
    now = datetime.now(timezone.utc).isoformat()
    key = device_key.strip()[:360]
    t = tag.strip()[:40]
    with db_conn() as conn:
        if t:
            conn.execute('INSERT INTO device_tags(device_key,tag,updated_at) VALUES(?,?,?) ON CONFLICT(device_key) DO UPDATE SET tag=excluded.tag,updated_at=excluded.updated_at', (key, t, now))
        else:
            conn.execute('DELETE FROM device_tags WHERE device_key=?', (key,))
    audit_event('device.tag.set', f'{key} -> {t}')
    return {'ok': True, 'device_key': key, 'tag': t}

@router.post('/api/v3/devices/verified-sync', dependencies=[Depends(require_dashboard_auth)])
async def v3_verified_sync():
    """Force re-fetch of all verified numbers from every Firebase account."""
    accounts = _get_all_fb_accounts()
    synced = 0
    for host, db_url, enc_auth in accounts:
        auth = _decrypt_auth(enc_auth)
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=15) as client:
                r = await client.get(f'{db_url.rstrip('/')}/omex/All_User.json', params={'auth': auth, 'shallow': 'true'})
                if r.status_code != 200:
                    continue
                index = r.json()
                if not isinstance(index, dict):
                    continue
                await _fetch_fleet_snapshot(force_refresh=True)
                synced += len(index)
        except Exception:
            pass
    return {'ok': True, 'accounts_synced': len(accounts), 'devices_seen': synced}

@router.get('/api/v3/devices/sms-analytics', dependencies=[Depends(require_dashboard_auth)])
async def v3_device_sms_analytics(device_key: str=''):
    """SMS breakdown per device: total, OTP count, bank count, top senders."""
    snap = await _fetch_fleet_snapshot()
    msgs = [m for m in snap['messages'] if not m['is_ping']]
    by_device: Dict[str, Any] = {}
    for m in msgs:
        dk = f'{m['host']}:{m['device_id']}'
        if device_key and dk != device_key:
            continue
        if dk not in by_device:
            by_device[dk] = {'device_key': dk, 'device_name': m['device_name'], 'device_phone': m['device_phone'], 'online': m['online'], 'total': 0, 'otp': 0, 'bank': 0, 'card': 0, 'senders': {}, 'latest': ''}
        d = by_device[dk]
        d['total'] += 1
        if m['is_otp']:
            d['otp'] += 1
        if m['is_bank']:
            d['bank'] += 1
        if m['is_card']:
            d['card'] += 1
        d['senders'][m['sender']] = d['senders'].get(m['sender'], 0) + 1
        if m['timestamp'] > d['latest']:
            d['latest'] = m['timestamp']
    for d in by_device.values():
        d['top_senders'] = sorted(d['senders'].items(), key=lambda x: x[1], reverse=True)[:5]
        del d['senders']
    result = sorted(by_device.values(), key=lambda x: x['otp'], reverse=True)
    return {'devices': result, 'total_devices': len(result)}
