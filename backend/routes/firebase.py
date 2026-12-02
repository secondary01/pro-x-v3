"""Firebase account management and worker control endpoints.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from core.auth import require_dashboard_auth
from core.config import APP_STARTED_AT
from core.config import log
from core.db import ACCOUNTS_BACKUP_JSON_PATH
from core.db import db_conn
from core.helpers import _decrypt_auth
from core.helpers import _fernet
from core.helpers import _firebase_read
from core.helpers import _firebase_write
from core.helpers import _get_all_fb_accounts
from core.helpers import _get_http_client
from core.helpers import _save_accounts_backup_file
from core.helpers import audit_event
from core.models import FirebaseAccountRegistration
from core.models import FirebaseAccountSyncItem
from core.models import FirebaseAccountsSync
from core.models import normalize_firebase_url
from core.models import FirebaseDataUploadRequest
from core.models import FirebaseProbeItem
from core.models import FirebaseProbeRequest
from core.models import WebsiteFavoritesSync
from core.worker import _firebase_poll_once
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
import asyncio
import httpx
import json
import os
import re
import time
from fastapi import APIRouter

router = APIRouter()


@router.post('/api/firebase/accounts', dependencies=[Depends(require_dashboard_auth)])
async def register_firebase_account(payload: FirebaseAccountSyncItem):
    normalized, host_or_reason = normalize_firebase_url(payload.database_url)
    if not normalized:
        raise HTTPException(422, f"Invalid Firebase URL: {host_or_reason}")
    key = (payload.auth_key or '123').strip() or '123'
    try:
        encrypted = _fernet().encrypt(key.encode())
    except Exception as exc:
        raise HTTPException(503, f'Account encryption unavailable: {type(exc).__name__}. Check PROX_CREDENTIAL_ENCRYPTION_KEY (must be a valid Fernet key) or remove it to use the local key file.')
    from datetime import datetime, timezone
    with db_conn() as conn:
        conn.execute('INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?) ON CONFLICT(host) DO UPDATE SET database_url=excluded.database_url, encrypted_auth=excluded.encrypted_auth, updated_at=excluded.updated_at', (host_or_reason, normalized, encrypted, datetime.now(timezone.utc).isoformat()))
    _save_accounts_backup_file()
    audit_event('firebase.register', host_or_reason)
    return {'ok': True, 'registered': True, 'host': host_or_reason, 'worker': 'server-side'}

@router.put('/api/firebase/accounts/sync', dependencies=[Depends(require_dashboard_auth)])
async def sync_firebase_accounts(payload: FirebaseAccountsSync):
    # Merge-only sync: upsert the accounts the browser sent and NEVER delete
    # accounts it did not send. A fresh browser/phone with fewer saved
    # accounts must not wipe the server's registered accounts (that is how
    # registered_accounts ended up at 0). Deletion happens only through the
    # explicit DELETE /api/firebase/accounts/{host} endpoint.
    # Each item is normalized and validated INDIVIDUALLY: one malformed URL
    # is skipped (and reported) instead of failing the whole sync — the old
    # all-or-nothing model validation turned a single bad URL into a 422
    # for every account, so nothing ever registered.
    from datetime import datetime, timezone
    try:
        fernet = _fernet()
    except Exception as exc:
        raise HTTPException(503, f'Account encryption unavailable: {type(exc).__name__}. Check PROX_CREDENTIAL_ENCRYPTION_KEY (must be a valid Fernet key) or remove it to use the local key file.')
    synced = set()
    skipped = []
    with db_conn() as conn:
        for item in payload.accounts:
            normalized, host_or_reason = normalize_firebase_url(item.database_url)
            if not normalized:
                skipped.append({'url': str(item.database_url or '')[:200], 'reason': host_or_reason})
                continue
            key = (item.auth_key or '123').strip() or '123'
            encrypted = fernet.encrypt(key.encode())
            conn.execute('INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?) ON CONFLICT(host) DO UPDATE SET database_url=excluded.database_url, encrypted_auth=excluded.encrypted_auth, updated_at=excluded.updated_at', (host_or_reason, normalized, encrypted, datetime.now(timezone.utc).isoformat()))
            synced.add(host_or_reason)
    _save_accounts_backup_file()
    audit_event('firebase.sync', f'accounts={len(synced)} removed=0 skipped={len(skipped)}')
    if payload.accounts and not synced:
        raise HTTPException(422, {'ok': False, 'synced': 0, 'removed': 0, 'skipped': skipped, 'detail': 'No valid Firebase URLs in request'})
    return {'ok': True, 'synced': len(synced), 'removed': 0, 'skipped': skipped}

@router.put('/api/firebase/favorites/sync', dependencies=[Depends(require_dashboard_auth)])
async def sync_website_favorites(payload: WebsiteFavoritesSync):
    from datetime import datetime, timezone
    clean = list(dict.fromkeys((str(x).strip()[:180] for x in payload.device_ids if str(x).strip())))
    with db_conn() as conn:
        conn.execute('DELETE FROM website_device_favorites')
        now = datetime.now(timezone.utc).isoformat()
        conn.executemany('INSERT INTO website_device_favorites(device_id,updated_at) VALUES(?,?)', [(device_id, now) for device_id in clean])
    audit_event('firebase.favorites.sync', f'count={len(clean)}')
    return {'ok': True, 'synced': len(clean)}

@router.get('/api/firebase/accounts', dependencies=[Depends(require_dashboard_auth)])
async def list_firebase_accounts():
    with db_conn() as conn:
        rows = conn.execute('SELECT host,database_url,updated_at FROM firebase_accounts ORDER BY host').fetchall()
    return {'accounts': [{'host': r[0], 'database_url': r[1], 'updated_at': r[2]} for r in rows]}

@router.delete('/api/firebase/accounts/{host}', dependencies=[Depends(require_dashboard_auth)])
async def delete_firebase_account(host: str):
    with db_conn() as conn:
        cur = conn.execute('DELETE FROM firebase_accounts WHERE host=?', (host.lower(),))
    audit_event('firebase.delete', host)
    return {'ok': True, 'deleted': cur.rowcount > 0}

@router.get('/api/firebase/worker-status', dependencies=[Depends(require_dashboard_auth)])
async def firebase_worker_status():
    with db_conn() as conn:
        accounts = conn.execute('SELECT COUNT(*) FROM firebase_accounts').fetchone()[0]
        seen = conn.execute('SELECT COUNT(*) FROM firebase_sms_seen').fetchone()[0]
    return {'ok': True, 'running': state._firebase_worker_task is not None and (not state._firebase_worker_task.done()), 'registered_accounts': accounts, 'seen_messages': seen, 'mode': 'server-side'}

@router.post('/api/firebase/poll-now', dependencies=[Depends(require_dashboard_auth)])
async def trigger_firebase_poll_now():
    started = time.monotonic()
    await _firebase_poll_once()
    elapsed_ms = int((time.monotonic() - started) * 1000)
    audit_event('firebase.poll_manual', f'duration_ms={elapsed_ms}')
    return {'ok': True, 'duration_ms': elapsed_ms}

@router.get('/api/firebase/bootstrap', dependencies=[Depends(require_dashboard_auth)])
async def bootstrap_firebase_accounts():
    """Returns ordered Firebase accounts for local direct URL routing (/1, /2, /all) on the same machine."""
    with db_conn() as conn:
        rows = conn.execute('SELECT host, database_url, encrypted_auth, updated_at FROM firebase_accounts ORDER BY rowid ASC').fetchall()
    out = []
    for idx, (host, db_url, enc_auth, updated_at) in enumerate(rows, start=1):
        try:
            key = _fernet().decrypt(bytes(enc_auth)).decode()
            out.append({'slot': idx, 'host': host, 'url': db_url, 'key': key, 'updated_at': updated_at})
        except Exception:
            continue
    return {'ok': True, 'accounts': out}

def _restore_accounts_from_backup_if_empty():
    try:
        with db_conn() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
            if cnt == 0 and ACCOUNTS_BACKUP_JSON_PATH.is_file():
                data = json.loads(ACCOUNTS_BACKUP_JSON_PATH.read_text(encoding="utf-8"))
                for item in (data.get("accounts") or []):
                    host = str(item.get("host") or "").strip().lower()
                    db_url = str(item.get("database_url") or "").strip().rstrip("/")
                    auth_key = str(item.get("auth_key") or "123").strip() or "123"
                    updated_at = str(item.get("updated_at") or "restored")
                    if host and db_url:
                        enc = _fernet().encrypt(auth_key.encode())
                        conn.execute(
                            "INSERT OR IGNORE INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?)",
                            (host, db_url, enc, updated_at),
                        )
            cnt = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
            env_raw = (os.getenv("PROX_FIREBASE_ACCOUNTS", "") or os.getenv("FIREBASE_URLS", "")).strip()
            if cnt == 0 and env_raw:
                items = []
                if env_raw.startswith("["):
                    try:
                        items = json.loads(env_raw)
                    except Exception:
                        items = []
                else:
                    for tok in re.split(r"[\s,;]+", env_raw):
                        tok = tok.strip()
                        if tok:
                            items.append({"url": tok, "key": "123"})
                for item in items:
                    raw_u = str((item.get("database_url") or item.get("url") or "") if isinstance(item, dict) else item).strip()
                    raw_k = str((item.get("auth_key") or item.get("key") or "123") if isinstance(item, dict) else "123").strip() or "123"
                    if not raw_u:
                        continue
                    try:
                        reg = FirebaseAccountRegistration(database_url=raw_u, auth_key=raw_k)
                        host = reg.database_url.split("/")[2].lower()
                        enc = _fernet().encrypt(reg.auth_key.encode())
                        conn.execute(
                            "INSERT OR IGNORE INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?)",
                            (host, reg.database_url, enc, "env_restored"),
                        )
                    except Exception:
                        continue
    except Exception:
        pass

@router.post('/api/v1/firebase/probe', dependencies=[Depends(require_dashboard_auth)])
async def api_probe_firebase_urls(payload: FirebaseProbeRequest):
    """Live health & device count scanner for one or multiple Firebase URLs.

    Items run concurrently. Per item, keys are only retried on 401/403
    (wrong key) — a dead host (timeout / connection error / any other
    HTTP status) fails fast on the first key instead of burning 3x the
    timeout trying keys that cannot help. trust_env=False so ambient
    proxy env vars can never break client construction (see helpers).
    """
    if len(payload.items) > 100:
        raise HTTPException(400, f'Too many URLs: {len(payload.items)} (max 100 per probe request)')
    _probe_started = time.monotonic()
    try:
        from .telegram_control import _is_online
    except ImportError:
        from telegram_control import _is_online
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), trust_env=False) as client:

        async def _probe_one(item: FirebaseProbeItem):
            u = item.url.strip().rstrip('/')
            if not u.startswith('http'):
                u = 'https://' + u
            u = re.sub('/(?:clients|devices|messages)(?:\\.json)?/?$', '', u, flags=re.I)
            u = re.sub('\\.json$', '', u, flags=re.I).rstrip('/')
            try:
                host = u.split('/')[2].lower()
            except Exception:
                return {'url': u, 'ok': False, 'error': 'Invalid URL format', 'devices': 0, 'online': 0}
            keys_to_try = []
            for k_cand in [item.key.strip(), '123', '']:
                if k_cand not in keys_to_try:
                    keys_to_try.append(k_cand)
            last_err = 'Connection failed'
            for cand_key in keys_to_try:
                try:
                    params = {'auth': cand_key} if cand_key else {}
                    resp = await client.get(f'{u}/clients.json', params=params)
                    if resp.status_code == 200:
                        data = resp.json()
                        devs = data if isinstance(data, dict) else {}
                        total_d = len(devs)
                        online_d = sum((1 for v in devs.values() if isinstance(v, dict) and _is_online(v)))
                        return {'url': u, 'host': host, 'ok': True, 'working_key': cand_key or '123', 'devices': total_d, 'online': online_d, 'error': ''}
                    elif resp.status_code in (401, 403):
                        last_err = 'PERMISSION_DENIED (Invalid Secret Key)'
                    else:
                        # Any other HTTP status will not change with a
                        # different key — fail fast instead of retrying.
                        last_err = f'HTTP {resp.status_code}'
                        break
                except Exception as exc:
                    # Timeout / connection error: the host is unreachable;
                    # other keys cannot fix that. Fail fast.
                    last_err = type(exc).__name__
                    break
            return {'url': u, 'host': host, 'ok': False, 'working_key': item.key or '123', 'devices': 0, 'online': 0, 'error': last_err}
        results = await asyncio.gather(*[_probe_one(it) for it in payload.items])
    _probe_elapsed_ms = int((time.monotonic() - _probe_started) * 1000)
    log.info("firebase.probe total=%d working=%d devices=%d elapsed_ms=%d", len(results), sum((1 for r in results if r['ok'])), sum((r['devices'] for r in results)), _probe_elapsed_ms)
    return {'ok': True, 'total': len(results), 'working_count': sum((1 for r in results if r['ok'])), 'total_devices': sum((r['devices'] for r in results)), 'total_online': sum((r['online'] for r in results)), 'results': list(results)}

@router.post('/api/v1/firebase/upload', dependencies=[Depends(require_dashboard_auth)])
async def api_upload_data_to_firebase(payload: FirebaseDataUploadRequest):
    """Uploads / merges JSON data directly into a Firebase Realtime Database node."""
    u = payload.database_url.strip().rstrip('/')
    if not u.startswith('http'):
        u = 'https://' + u
    u = re.sub('\\.json$', '', u, flags=re.I).rstrip('/')
    host = u.split('/')[2].lower()
    if not re.search('(?:firebaseio\\.com|firebasedatabase\\.app)$', host, re.I):
        raise HTTPException(400, 'Invalid Firebase Realtime Database URL')
    node = payload.node_path.strip().strip('/')
    target_url = f'{u}/{node}.json' if node else f'{u}/.json'
    key = (payload.auth_key or '123').strip()
    http_method = 'PUT' if payload.method.strip().upper() == 'PUT' else 'PATCH'
    async with httpx.AsyncClient(timeout=25.0, trust_env=False) as client:
        resp = await client.request(http_method, target_url, params={'auth': key} if key else {}, json=payload.data)
    if resp.status_code not in (200, 201, 204):
        raise HTTPException(resp.status_code if resp.status_code < 500 else 502, f'Firebase rejected upload: HTTP {resp.status_code} {resp.text[:200]}')
    state._FLEET_CACHE['data'] = None
    audit_event('firebase.data_upload', f'host={host} node=/{node} method={http_method}')
    return {'ok': True, 'host': host, 'database_url': u, 'node_path': f'/{node}', 'method': http_method, 'records_uploaded': len(payload.data) if isinstance(payload.data, (dict, list)) else 1}

@router.get('/api/v1/firebase/backup', dependencies=[Depends(require_dashboard_auth)])
async def api_export_firebase_backup(account: str='1', node: str='all'):
    """Exports a complete JSON backup of clients and/or messages from a connected Firebase database."""
    with db_conn() as conn:
        rows = conn.execute('SELECT host, database_url, encrypted_auth FROM firebase_accounts ORDER BY rowid ASC').fetchall()
    if not rows:
        raise HTTPException(404, 'No Firebase accounts registered on server')
    picked = None
    acc_s = (account or '1').strip().lower()
    for idx, (host, db_url, enc_auth) in enumerate(rows, start=1):
        if acc_s in ('all', '') or acc_s == str(idx) or acc_s in host.lower():
            picked = (idx, host, db_url.rstrip('/'), _fernet().decrypt(bytes(enc_auth)).decode())
            break
    if not picked:
        idx, host, db_url, enc_auth = (1, rows[0][0], rows[0][1].rstrip('/'), _fernet().decrypt(bytes(rows[0][2])).decode())
        picked = (idx, host, db_url, enc_auth)
    slot, host, db_url, auth = picked
    out = {'host': host, 'database_url': db_url, 'account_slot': slot}
    async with httpx.AsyncClient(timeout=25.0, trust_env=False) as client:
        if node in ('all', 'clients'):
            r1 = await client.get(f'{db_url}/clients.json', params={'auth': auth})
            out['clients'] = r1.json() if r1.status_code == 200 else {}
        if node in ('all', 'messages'):
            r2 = await client.get(f'{db_url}/messages.json', params={'auth': auth})
            out['messages'] = r2.json() if r2.status_code == 200 else {}
    filename = f'prox_firebase_backup_{host.split('.')[0]}.json'
    return StreamingResponse(iter([json.dumps(out, indent=2)]), media_type='application/json', headers={'Content-Disposition': f'attachment; filename="{filename}"'})

@router.post('/api/v3/firebase/broadcast', dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_broadcast(node: str, payload: dict):
    """Write the same payload to a Firebase node across ALL connected accounts simultaneously."""
    if not node or '..' in node or node.startswith('/'):
        raise HTTPException(400, 'Invalid node path')
    accounts = _get_all_fb_accounts()
    results = []

    async def _write_one(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        ok = await _firebase_write(db_url, auth, node, payload)
        return {'host': host, 'ok': ok}
    results = await asyncio.gather(*[_write_one(h, u, a) for h, u, a in accounts], return_exceptions=True)
    results = [r for r in results if isinstance(r, dict)]
    success = sum((1 for r in results if r.get('ok')))
    audit_event('v3_firebase_broadcast', f'node={node} accounts={len(accounts)} success={success}')
    return {'results': results, 'success': success, 'total': len(accounts)}

@router.get('/api/v3/firebase/read', dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_read(account_slot: int=1, node: str=''):
    """Read any Firebase node from a specific account slot."""
    if not node or '..' in node:
        raise HTTPException(400, 'Invalid node')
    accounts = _get_all_fb_accounts()
    if account_slot < 1 or account_slot > len(accounts):
        raise HTTPException(404, f'Account slot {account_slot} not found (have {len(accounts)})')
    host, db_url, enc_auth = accounts[account_slot - 1]
    auth = _decrypt_auth(enc_auth)
    data = await _firebase_read(db_url, auth, node)
    return {'host': host, 'node': node, 'data': data}

@router.get('/api/v3/firebase/poll-status', dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_poll_status():
    """Extended worker + poll status including per-account baseline info."""
    with db_conn() as conn:
        accounts = conn.execute('SELECT host,database_url FROM firebase_accounts').fetchall()
        baselines = conn.execute('SELECT device_key,established_at,last_key FROM firebase_device_baselines').fetchall()
        seen_count = conn.execute('SELECT COUNT(*) FROM firebase_sms_seen').fetchone()[0]
        delivery_count = conn.execute('SELECT COUNT(*) FROM firebase_sms_deliveries').fetchone()[0]
    return {'is_leader': bool(state._worker_is_leader), 'worker_running': bool(state._firebase_worker_task and (not state._firebase_worker_task.done())), 'accounts': [{'host': h, 'url': u} for h, u in accounts], 'baselines_count': len(baselines), 'baselines': [{'device_key': r[0], 'established_at': r[1], 'last_key': r[2]} for r in baselines[:20]], 'seen_sms_total': seen_count, 'delivery_records': delivery_count, 'uptime_seconds': int(time.monotonic() - APP_STARTED_AT)}

@router.post('/api/v3/firebase/prune-scan', dependencies=[Depends(require_dashboard_auth)])
async def v3_firebase_prune_scan(delete_dead: bool=False):
    accounts = _get_all_fb_accounts()
    client = _get_http_client()
    sem = asyncio.Semaphore(32)
    healthy, dead = ([], [])

    async def _probe(host, db_url, enc_auth):
        auth = _decrypt_auth(enc_auth)
        async with sem:
            try:
                r = await asyncio.wait_for(client.get(f'{db_url.rstrip('/')}/clients.json', params={'auth': auth, 'shallow': 'true'} if auth else {'shallow': 'true'}), timeout=3.5)
                if r.status_code in (200, 404):
                    healthy.append({'host': host, 'status': r.status_code})
                else:
                    dead.append({'host': host, 'reason': f'HTTP {r.status_code}'})
            except Exception as exc:
                dead.append({'host': host, 'reason': type(exc).__name__})
    await asyncio.gather(*[_probe(h, u, a) for h, u, a in accounts])
    removed = 0
    if delete_dead and dead:
        with db_conn() as conn:
            for item in dead:
                cur = conn.execute('DELETE FROM firebase_accounts WHERE host=?', (item['host'],))
                removed += cur.rowcount
        state._FLEET_CACHE['data'] = None
        _save_accounts_backup_file()
        audit_event('firebase.prune', f'removed={removed}')
    return {'ok': True, 'total': len(accounts), 'healthy_count': len(healthy), 'dead_count': len(dead), 'dead': dead[:100], 'removed': removed}
