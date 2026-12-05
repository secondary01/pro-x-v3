"""V22 developer API hub (/api/v1/*, /api/all-*, /api/devices, /api/send-sms, docs).

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from core.config import FRONTEND_DIR
from core.db import db_conn
from core.helpers import _dev_resolve_base_url
from core.helpers import _fernet
from core.helpers import _fetch_fleet_snapshot
from core.helpers import _save_accounts_backup_file
from core.helpers import audit_event
from core.models import BulkUrlsConnectRequest
from core.models import DevSendSmsRequest
from fastapi import FastAPI, HTTPException, Request, Header
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.responses import PlainTextResponse, HTMLResponse
from pathlib import Path
from urllib.parse import quote
import csv
import httpx
import inspect
import io
import json
import os
import re
import typing
from fastapi import APIRouter
from fastapi.params import Depends as _DependsClass  # fastapi.Depends is a factory fn; the class lives here

router = APIRouter()


@router.get('/api')
@router.get('/api/')
@router.get('/api/docs')
async def api_developer_portal(request: Request, format: str=''):
    accept = (request.headers.get('accept') or '').lower()
    if format.strip().lower() == 'json' or ('application/json' in accept and 'text/html' not in accept):
        return await api_v1_overview(request)
    docs_file = Path(FRONTEND_DIR) / 'api-docs.html'
    if docs_file.is_file():
        return FileResponse(str(docs_file))
    return FileResponse(os.path.join(FRONTEND_DIR, 'api-check.html'))

@router.get('/api/v1/overview')
async def api_v1_overview(request: Request):
    base_url = _dev_resolve_base_url(request)
    snap = await _fetch_fleet_snapshot()
    devs = snap['devices']
    nums = snap['numbers_items']
    msgs = [m for m in snap['messages'] if not m['is_ping']]
    return {'ok': True, 'service': 'PRO X PANEL Developer API', 'version': '2.0.0', 'base_url': base_url, 'accounts_count': len(snap['accounts']), 'devices_total': len(devs), 'devices_online': sum((1 for d in devs if d['online'])), 'numbers_total': len(nums), 'verified_numbers_total': sum((1 for n in nums if n['verified'])), 'sms_total': len(msgs), 'otp_sms_total': sum((1 for m in msgs if m['is_otp'])), 'accounts': snap['accounts'], 'endpoints': {'portal_ui': f'{base_url}/api', 'all_numbers_json': f'{base_url}/api/all-numbers', 'all_numbers_txt': f'{base_url}/api/all-numbers?format=txt', 'verified_numbers': f'{base_url}/api/all-numbers?type=verified', 'all_sms': f'{base_url}/api/all-sms', 'otp_only_sms': f'{base_url}/api/all-sms?otp_only=true', 'latest_otp': f'{base_url}/api/latest-otp', 'all_devices': f'{base_url}/api/devices', 'send_sms': f'{base_url}/api/send-sms', 'download_docs_md': f'{base_url}/api/docs/download?format=md', 'download_docs_html': f'{base_url}/api/docs/download?format=html', 'download_python_sdk': f'{base_url}/api/docs/download?format=py'}}

@router.get('/api/v1/endpoints')
async def api_v1_endpoints(request: Request):
    """Live inventory of every route on this app (method, path, auth, params).

    Built from request.app.router.routes, so it can never drift from the
    code the way a hand-written list does. The panel has no dashboard
    auth, so every route reports auth="public".
    """
    endpoints = []
    for route in request.app.router.routes:
        methods = getattr(route, 'methods', None)
        path = getattr(route, 'path', None)
        if not methods or not path:
            continue
        endpoint_fn = getattr(route, 'endpoint', None)
        doc = (getattr(endpoint_fn, '__doc__', '') or '').strip() if endpoint_fn else ''
        summary = doc.splitlines()[0].strip() if doc else (getattr(route, 'name', '') or path)
        auth = 'public'  # dashboard auth removed: every route is public
        params = _route_params(route)
        for method in sorted(methods):
            endpoints.append({'method': method, 'path': path, 'auth': auth, 'summary': summary, 'params': params})
    endpoints.sort(key=lambda e: (e['path'], e['method']))
    return {'ok': True, 'count': len(endpoints), 'endpoints': endpoints}



def _scalar_param_type(ann):
    """Type name for a scalar query/path param, or None for body/other params."""
    if ann is inspect.Parameter.empty:
        return 'string'
    origin = typing.get_origin(ann)
    if origin is not None:
        for arg in typing.get_args(ann):
            if arg is not type(None):
                return _scalar_param_type(arg)
        return 'string'
    if isinstance(ann, type) and ann in (str, int, float, bool):
        return ann.__name__
    return None


def _route_params(route) -> list:
    """Query/path params of a route: [{name, required, type}]."""
    path = getattr(route, 'path', '') or ''
    params = []
    seen = set()
    for name in re.findall(r'\{(\w+)(?::[^}]+)?\}', path):
        params.append({'name': name, 'required': True, 'type': 'string'})
        seen.add(name)
    try:
        for pname, p in inspect.signature(route.endpoint).parameters.items():
            if pname in seen or pname in ('request', 'self'):
                continue
            if isinstance(p.default, _DependsClass):
                continue
            ptype = _scalar_param_type(p.annotation)
            if ptype is None:
                continue  # body model, Request, Header, ... — not a query param
            params.append({'name': pname, 'required': p.default is inspect.Parameter.empty, 'type': ptype})
            seen.add(pname)
    except Exception:
        pass
    return params

@router.get('/api/all-numbers')
@router.get('/api/v1/numbers')
async def api_get_all_numbers(request: Request, type: str='all', online_only: bool=False, account: str='all', q: str='', format: str='json', refresh: bool=False, firebase_url: str='', firebase_key: str='123', limit: int=0, offset: int=0):
    base_url = _dev_resolve_base_url(request)
    tp = (type or 'all').strip().lower()
    # Numbers do not need message bodies: device/verified numbers come from
    # device records, so use the numbers_only fast path (1 GET per account
    # instead of up to ~61). Only type=sms genuinely needs message bodies.
    # The full fleet fetch cannot fit 965 accounts into the 4.5s per-account
    # budget through a shared 160-connection pool, so every account timed
    # out, the circuit breakers opened, and /api/all-numbers returned 0.
    snap = await _fetch_fleet_snapshot(account_filter=account, force_refresh=refresh, adhoc_firebase_url=firebase_url, adhoc_firebase_key=firebase_key, numbers_only=(tp != 'sms'))
    items = snap['numbers_items']
    q_cf = (q or '').strip().casefold()
    all_unique_count = len(items)
    verified_count = sum((1 for x in items if x['verified']))
    device_count = sum((1 for x in items if x['source'].startswith(('VERIFIED_', 'DEVICE_'))))
    sms_count = sum((1 for x in items if x['source'].startswith('SMS_')))
    filtered = []
    for it in items:
        if online_only and (not it['online']):
            continue
        if tp == 'verified' and (not it['verified']):
            continue
        elif tp == 'device' and (not it['source'].startswith(('VERIFIED_', 'DEVICE_'))):
            continue
        elif tp == 'sms' and (not it['source'].startswith('SMS_')):
            continue
        if q_cf:
            hay = f'{it['number']} {it['device_id']} {it['device_name']} {it['source']} {it['host']}'.casefold()
            if q_cf not in hay:
                continue
        filtered.append(it)
    # Pagination (limit=0 keeps the old behaviour: return everything).
    # The same page slice feeds json, txt and csv so all formats agree.
    limit_n = max(0, int(limit or 0))
    offset_n = max(0, int(offset or 0))
    total_filtered = len(filtered)
    page = filtered[offset_n:offset_n + limit_n] if limit_n else filtered[offset_n:]
    fmt = (format or 'json').strip().lower()
    if fmt in ('txt', 'plain', 'text'):
        body_txt = '\n'.join((x['number'] for x in page))
        return PlainTextResponse(body_txt)
    if fmt == 'csv':
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(['number', 'number_91', 'source', 'sim_slot', 'verified', 'device_id', 'device_name', 'online', 'network', 'host', 'account_slot'])
        for x in page:
            writer.writerow([x['number'], x['number_91'], x['source'], x['sim_slot'], x['verified'], x['device_id'], x['device_name'], x['online'], x['network'], x['host'], x['account_slot']])
        buf.seek(0)
        return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="prox_all_numbers.csv"'})
    return {'ok': True, 'base_url': base_url, 'filter_type': tp, 'online_only': online_only, 'account': account, 'total': total_filtered, 'limit': limit_n, 'offset': offset_n, 'returned': len(page), 'counts': {'all_unique': all_unique_count, 'verified_sims': verified_count, 'device_sims': device_count, 'sms_extracted': sms_count}, 'accounts': snap['accounts'], 'numbers': [x['number'] for x in page], 'numbers_with_91': [x['number_91'] for x in page], 'verified_numbers': [{'number': x['number'], 'sim_slot': x['sim_slot'], 'device_id': x['device_id'], 'device_name': x['device_name'], 'online': x['online'], 'host': x['host'], 'account_slot': x['account_slot']} for x in page if x['verified']], 'items': page}

@router.get('/api/devices')
@router.get('/api/v1/devices')
async def api_get_all_devices(request: Request, online_only: bool=False, verified_only: bool=False, account: str='all', q: str='', format: str='json', refresh: bool=False, firebase_url: str='', firebase_key: str='123', limit: int=0, offset: int=0):
    base_url = _dev_resolve_base_url(request)
    snap = await _fetch_fleet_snapshot(account_filter=account, force_refresh=refresh, adhoc_firebase_url=firebase_url, adhoc_firebase_key=firebase_key)
    q_cf = (q or '').strip().casefold()
    filtered = []
    for d in snap['devices']:
        if online_only and (not d['online']):
            continue
        if verified_only and (not d['verified']):
            continue
        if q_cf:
            hay = f'{d['id']} {d['name']} {d['phone']} {d['sim0_phone']} {d['sim1_phone']} {d['model']} {d['network']} {d['host']}'.casefold()
            if q_cf not in hay:
                continue
        filtered.append(d)
    # Pagination (limit=0 keeps the old behaviour: return everything).
    limit_n = max(0, int(limit or 0))
    offset_n = max(0, int(offset or 0))
    total_filtered = len(filtered)
    page = filtered[offset_n:offset_n + limit_n] if limit_n else filtered[offset_n:]
    fmt = (format or 'json').strip().lower()
    if fmt == 'csv':
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(['id', 'name', 'online', 'battery', 'phone', 'sim0_phone', 'sim1_phone', 'verified_sim0', 'verified_sim1', 'network', 'android', 'model', 'host', 'account_slot'])
        for d in page:
            writer.writerow([d['id'], d['name'], d['online'], d['battery'], d['phone'], d['sim0_phone'], d['sim1_phone'], d['verified_sim0'], d['verified_sim1'], d['network'], d['android'], d['model'], d['host'], d['account_slot']])
        buf.seek(0)
        return StreamingResponse(iter([buf.getvalue()]), media_type='text/csv', headers={'Content-Disposition': 'attachment; filename="prox_devices.csv"'})
    return {'ok': True, 'base_url': base_url, 'total': total_filtered, 'limit': limit_n, 'offset': offset_n, 'returned': len(page), 'online_count': sum((1 for d in page if d['online'])), 'verified_count': sum((1 for d in page if d['verified'])), 'accounts': snap['accounts'], 'devices': page}

@router.post('/api/send-sms')
@router.post('/api/v1/sms/send')
async def api_post_send_sms(payload: DevSendSmsRequest):
    return await _execute_dev_send_sms(payload.device_id, payload.to, payload.message, payload.sim_slot, payload.account)

@router.get('/api/send-sms')
async def api_get_send_sms(device_id: str, to: str, message: str, sim_slot: int=0, account: str='all'):
    return await _execute_dev_send_sms(device_id, to, message, sim_slot, account)

async def _execute_dev_send_sms(device_id: str, to: str, message: str, sim_slot: int = 0, account: str = "all"):
    clean_id = device_id.strip()
    digits = re.sub(r"\D", "", to or "")
    if len(digits) == 10 and digits[0] in "6789":
        to_formatted = f"+91{digits}"
    elif to.strip().startswith("+"):
        to_formatted = to.strip()
    else:
        to_formatted = f"+{digits}" if digits else to.strip()

    apk_from_slot = 1 if int(sim_slot) == 0 else 2
    snap = await _fetch_fleet_snapshot(account_filter=account, force_refresh=False)
    target_dev = next((d for d in snap["devices"] if d["id"] == clean_id or d["device_key"] == clean_id), None)

    with db_conn() as conn:
        rows = conn.execute("SELECT host, database_url, encrypted_auth FROM firebase_accounts ORDER BY rowid ASC").fetchall()

    target_raw_id = target_dev["id"] if target_dev else (clean_id.split(":", 1)[1] if ":" in clean_id else clean_id)
    target_node = (target_dev.get("node") if target_dev else "") or "clients"
    probe_nodes = list(dict.fromkeys([target_node, "clients", "users", "All_User", "devices"]))

    candidates = []
    for host, db_url, enc_auth in rows:
        if target_dev and host != target_dev["host"]:
            continue
        if ":" in clean_id and not target_dev:
            hint_host = clean_id.split(":", 1)[0].lower()
            if host.lower() != hint_host:
                continue
        try:
            auth = _fernet().decrypt(bytes(enc_auth)).decode()
            candidates.append((host, db_url.rstrip("/"), auth))
        except Exception:
            continue

    if not candidates:
        raise HTTPException(404, "No matching Firebase account found for this device_id")

    async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
        for host, db_url, auth in candidates:
            for node_name in probe_nodes:
                if node_name != target_node:
                    chk = await client.get(
                        f"{db_url}/{quote(node_name, safe='')}/{quote(target_raw_id, safe='')}.json",
                        params={"auth": auth, "shallow": "true"},
                    )
                    if chk.status_code != 200 or chk.json() is None:
                        continue
                resp = await client.put(
                    f"{db_url}/{quote(node_name, safe='')}/{quote(target_raw_id, safe='')}/webhookEvent/sendSms.json",
                    params={"auth": auth},
                    json={
                        "from": apk_from_slot,
                        "to": to_formatted,
                        "message": message,
                        "isSended": False,
                    },
                )
                if resp.status_code == 200:
                    audit_event("api.send_sms", f"device={target_raw_id} host={host} node={node_name} to={to_formatted} sim={sim_slot}")
                    return {
                        "ok": True,
                        "queued": True,
                        "device_id": target_raw_id,
                        "device_key": f"{host}:{target_raw_id}",
                        "node": node_name,
                        "to": to_formatted,
                        "sim_slot": 0 if apk_from_slot == 1 else 1,
                        "apk_from_slot": apk_from_slot,
                        "message": message,
                        "host": host,
                    }
    raise HTTPException(502, "Failed to queue SMS on Firebase webhookEvent/sendSms")

@router.post('/api/v1/accounts/bulk')
async def api_bulk_connect_firebase_urls(payload: BulkUrlsConnectRequest):
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    key_str = (payload.auth_key or '123').strip() or '123'
    if len(payload.urls) > 200:
        raise HTTPException(400, f'Too many URLs: {len(payload.urls)} (max 200 per bulk connect request)')
    saved_hosts = []
    with db_conn() as conn:
        for raw_u in payload.urls:
            u = str(raw_u or '').strip().rstrip('/')
            if not u:
                continue
            if not u.startswith('http'):
                u = 'https://' + u
            u = re.sub('/(?:clients|devices|messages)(?:\\.json)?/?$', '', u, flags=re.I)
            u = re.sub('\\.json$', '', u, flags=re.I).rstrip('/')
            try:
                host = u.split('/')[2].lower()
            except Exception:
                continue
            if not re.search('(?:firebaseio\\.com|firebasedatabase\\.app)$', host, re.I):
                continue
            encrypted = _fernet().encrypt(key_str.encode())
            conn.execute('INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?) ON CONFLICT(host) DO UPDATE SET database_url=excluded.database_url, encrypted_auth=excluded.encrypted_auth, updated_at=excluded.updated_at', (host, u, encrypted, now))
            saved_hosts.append({'host': host, 'database_url': u})
    state._FLEET_CACHE['data'] = None
    _save_accounts_backup_file()
    audit_event('firebase.bulk_api', f'saved={len(saved_hosts)}')
    return {'ok': True, 'saved_count': len(saved_hosts), 'default_key_used': key_str == '123', 'accounts': saved_hosts}

@router.get('/api/docs/download')
async def download_api_documentation(request: Request, format: str='md'):
    base_url = _dev_resolve_base_url(request)
    fmt = (format or 'md').strip().lower()
    if fmt == 'py':
        py_code = f'''#!/usr/bin/env python3\n"""\nPRO X PANEL — Official Python Developer SDK & CLI Client\nBase URL: {base_url}\n\nAuthentication: none \u2014 the panel API is public. There is no dashboard\ntoken and no API key; just point the client at the panel URL and call it.\n"""\nimport time\nimport requests\n\nclass ProXPanelClient:\n    def __init__(self, base_url: str = "{base_url}"):\n        self.base_url = base_url.rstrip("/")\n        self.session = requests.Session()\n        self.session.headers.update({{\n            "User-Agent": "PROX-VirtualDevice-SDK/2.0 (Android 14; VirtualFleet)",\n            "Accept": "application/json",\n        }})\n\n    def get_all_numbers(self, number_type: str = "all", online_only: bool = False, account: str = "all", limit: int = 0, offset: int = 0) -> dict:\n        """\n        Fetch all 10-digit numbers across connected Firebase accounts.\n        number_type: 'all' | 'verified' | 'device' | 'sms'\n        """\n        resp = self.session.get(\n            f"{{self.base_url}}/api/all-numbers",\n            params={{"type": number_type, "online_only": str(online_only).lower(), "account": account, "limit": limit, "offset": offset}},\n            timeout=20,\n        )\n        resp.raise_for_status()\n        return resp.json()\n\n    def get_numbers_list(self, verified_only: bool = False, online_only: bool = False) -> list[str]:\n        """Returns a clean Python list of 10-digit mobile numbers."""\n        data = self.get_all_numbers(\n            number_type="verified" if verified_only else "all",\n            online_only=online_only,\n        )\n        return data.get("numbers", [])\n\n    def get_all_sms(\n        self,\n        otp_only: bool = False,\n        provider: str = "",\n        number: str = "",\n        keyword: str = "",\n        device_id: str = "",\n        account: str = "all",\n        limit: int = 200,\n        offset: int = 0,\n    ) -> dict:\n        """Fetch latest SMS messages with auto-extracted OTP codes."""\n        resp = self.session.get(\n            f"{{self.base_url}}/api/all-sms",\n            params={{\n                "otp_only": str(otp_only).lower(),\n                "provider": provider,\n                "number": number,\n                "q": keyword,\n                "device_id": device_id,\n                "account": account,\n                "limit": limit,\n                "offset": offset,\n            }},\n            timeout=20,\n        )\n        resp.raise_for_status()\n        return resp.json()\n\n    def get_latest_otp(self, number: str = "", provider: str = "", device_id: str = "", keyword: str = "") -> dict:\n        """Instantly fetch the newest OTP matching number or provider."""\n        resp = self.session.get(\n            f"{{self.base_url}}/api/latest-otp",\n            params={{"number": number, "provider": provider, "device_id": device_id, "q": keyword}},\n            timeout=15,\n        )\n        resp.raise_for_status()\n        return resp.json()\n\n    def wait_for_otp(self, number: str = "", provider: str = "", timeout_sec: int = 60, poll_sec: float = 2.5) -> str:\n        """Polls /api/latest-otp until a valid OTP arrives or timeout_sec expires."""\n        deadline = time.time() + timeout_sec\n        while time.time() < deadline:\n            data = self.get_latest_otp(number=number, provider=provider)\n            if data.get("found") and data.get("otp"):\n                return str(data["otp"])\n            time.sleep(poll_sec)\n        return ""\n\n    def get_devices(self, online_only: bool = False, account: str = "all", limit: int = 0, offset: int = 0) -> list[dict]:\n        """Fetch all virtual devices and their SIM 0 / SIM 1 status."""\n        resp = self.session.get(\n            f"{{self.base_url}}/api/devices",\n            params={{"online_only": str(online_only).lower(), "account": account, "limit": limit, "offset": offset}},\n            timeout=20,\n        )\n        resp.raise_for_status()\n        return resp.json().get("devices", [])\n\n    def send_sms(self, device_id: str, to_number: str, message: str, sim_slot: int = 0) -> dict:\n        """Send an SMS from SIM 0 (sim_slot=0) or SIM 1 (sim_slot=1) of a connected device."""\n        resp = self.session.post(\n            f"{{self.base_url}}/api/send-sms",\n            json={{"device_id": device_id, "to": to_number, "message": message, "sim_slot": sim_slot}},\n            timeout=15,\n        )\n        resp.raise_for_status()\n        return resp.json()\n\n\nif __name__ == "__main__":\n    client = ProXPanelClient()\n    print("=== PRO X PANEL API LIVE TEST ===")\n    nums = client.get_all_numbers()\n    print(f"Total Unique Numbers: {{nums.get('total', 0)}}")\n    print("Sample Numbers:", nums.get("numbers", [])[:10])\n\n    sms = client.get_all_sms(otp_only=True, limit=10)\n    print(f"Latest OTP Messages Found: {{sms.get('total', 0)}}")\n    for m in sms.get("messages", [])[:5]:\n        print(f" - [{{m['device_phone']}}] {{m['sender']}} -> OTP: {{m['otp']}} ({{m['timestamp']}})")\n'''
        return StreamingResponse(iter([py_code]), media_type='text/x-python', headers={'Content-Disposition': 'attachment; filename="prox_api_client.py"'})
    if fmt == 'json':
        # Real schema straight from FastAPI — always matches the live routes.
        openapi_spec = request.app.openapi()
        return StreamingResponse(iter([json.dumps(openapi_spec, indent=2)]), media_type='application/json', headers={'Content-Disposition': 'attachment; filename="PRO_X_PANEL_OPENAPI.json"'})
    if fmt == 'html':
        docs_path = Path(FRONTEND_DIR) / 'api-docs.html'
        html_raw = docs_path.read_text(encoding='utf-8') if docs_path.is_file() else '<h1>PRO X API Docs</h1>'
        html_filled = html_raw.replace("window.location.origin && window.location.origin !== 'null'", 'false').replace('https://pro-x-panel.onrender.com', base_url)
        return StreamingResponse(iter([html_filled]), media_type='text/html', headers={'Content-Disposition': 'attachment; filename="PRO_X_PANEL_API_DOCUMENTATION.html"'})
    md_doc = f'''# ⚡ PRO X PANEL — Official Developer API Documentation\n\n- **Live Base URL**: `{base_url}`\n- **Interactive API Console**: `{base_url}/api`\n- **Default Firebase Secret Key**: `123`\n\n---\n\n## 1. 📱 Get All Numbers (`/api/all-numbers`)\n\nSare connected Firebase accounts ke **Verified SIM 0 & SIM 1 numbers**, **Device SIM numbers**, aur **SMS ke andar aaye 10-digit numbers** ek sath fetch karne ke liye.\n\n### Endpoint URL\n- **GET** `{base_url}/api/all-numbers`\n- **Alias**: `{base_url}/api/v1/numbers`\n\n### Query Parameters\n| Parameter | Default | Allowed Values | Description (Kaam) |\n| :--- | :--- | :--- | :--- |\n| `type` | `all` | `all`, `verified`, `device`, `sms` | `verified` = sirf SMS-verified SIM 0 & 1 numbers; `device` = device SIMs; `sms` = SMS extracted numbers |\n| `online_only` | `false` | `true`, `false` | `true` karne par sirf **Online** devices ke numbers aayenge |\n| `account` | `all` | `all`, `1`, `2`, `3`... | Specific Firebase account slot (`/1`, `/2`) ke numbers lene ke liye |\n| `format` | `json` | `json`, `txt`, `csv` | `txt` dene par har line me 1 number plain text me milega |\n| `firebase_url` | `""` | Any `https://...firebaseio.com` | Bina dashboard me add kiye direct kisi Firebase URL se numbers nikalne ke liye |\n| `firebase_key` | `123` | Secret Key | `firebase_url` ke sath key (default `123`) |\n\n### Direct URLs (Copy & Use)\n- **All Numbers (JSON)**: `{base_url}/api/all-numbers`\n- **All Numbers (Plain Text 1-per-line)**: `{base_url}/api/all-numbers?format=txt`\n- **Only Verified Online SIM Numbers**: `{base_url}/api/all-numbers?type=verified&online_only=true`\n- **Account #1 Numbers Only**: `{base_url}/api/all-numbers?account=1`\n\n### Python Code Example\n```python\nimport requests\n\nBASE_URL = "{base_url}"\n\n# JSON me sare numbers lo:\nr = requests.get(f"{{BASE_URL}}/api/all-numbers").json()\nprint("Total Numbers:", r["total"])\nfor number in r["numbers"]:\n    print(number)\n\n# Plain text list me lo:\nnumbers = requests.get(f"{{BASE_URL}}/api/all-numbers?format=txt").text.splitlines()\n```\n\n---\n\n## 2. 💬 Get All SMS + Auto-OTP (`/api/all-sms`)\n\nSare connected devices ke latest SMS messages unke **auto-extracted 4–8 digit OTP (`otp`)**, `sender`, `device_phone`, `sim0_phone`, `sim1_phone`, aur `timestamp` ke sath deta hai.\n\n### Endpoint URL\n- **GET** `{base_url}/api/all-sms`\n- **Alias**: `{base_url}/api/v1/sms`\n\n### Query Parameters\n| Parameter | Default | Description (Kaam) |\n| :--- | :--- | :--- |\n| `otp_only` | `false` | `true` karne par sirf wo SMS aayenge jinme valid OTP code hai |\n| `provider` / `sender` | `""` | Sender ID se filter karo (e.g. `BGCITY`, `PVRCIN`, `AIRTEL`, `JIO`, `KOTAK`) |\n| `number` / `phone` | `""` | Specific 10-digit mobile number ke SMS filter karo |\n| `q` / `key` | `""` | SMS text ke andar koi keyword search karo (e.g. `OTP`, `register`) |\n| `device_id` | `""` | Specific device ID ke SMS filter karo |\n| `account` | `all` | Specific Firebase account slot (`1`, `2`, `all`) |\n| `online_only` | `false` | Sirf Online devices ke SMS |\n| `limit` | `200` | Kitne latest SMS chahiye (max `5000`) |\n| `format` | `json` | `json`, `txt`, ya `csv` |\n\n### Python Code Example\n```python\nimport requests\n\nBASE_URL = "{base_url}"\n\ndata = requests.get(f"{{BASE_URL}}/api/all-sms", params={{\n    "otp_only": "true",\n    "provider": "BGCITY",\n    "limit": 50\n}}).json()\n\nfor msg in data["messages"]:\n    print(f"Phone: {{msg['device_phone']}} | Sender: {{msg['sender']}} | OTP: {{msg['otp']}}")\n```\n\n---\n\n## 3. 🔑 Instant Latest OTP Grabber (`/api/latest-otp`)\n\nPython OTP scripts ke liye sabse fast endpoint — kisi bhi `number` ya `provider` ka sabse latest OTP seedha top-level `"otp"` field me deta hai.\n\n### Endpoint URL\n- **GET** `{base_url}/api/latest-otp?number=9905874062&provider=BGCITY`\n- **Alias**: `{base_url}/api/v1/otp/latest`\n\n### Python Code Example\n```python\nimport requests\n\nBASE_URL = "{base_url}"\nres = requests.get(f"{{BASE_URL}}/api/latest-otp", params={{\n    "number": "9905874062",\n    "provider": "BGCITY"\n}}).json()\n\nif res["found"]:\n    print("Latest OTP:", res["otp"])\n```\n\n---\n\n## 4. 📲 Get All Devices (`/api/devices`) & Send SMS (`/api/send-sms`)\n\n- **All Devices**: `GET {base_url}/api/devices?online_only=true`\n- **Send SMS (POST or GET)**:\n  - `POST {base_url}/api/send-sms` with JSON `{{"device_id": "a7f95d3513369081", "to": "+919876543210", "message": "Hello", "sim_slot": 0}}`\n  - `GET {base_url}/api/send-sms?device_id=a7f95d3513369081&to=9876543210&message=Hello&sim_slot=0`\n'''
    return StreamingResponse(iter([md_doc]), media_type='text/markdown; charset=utf-8', headers={'Content-Disposition': 'attachment; filename="PRO_X_PANEL_API_DOCUMENTATION.md"'})
