"""Number checker endpoints (legacy, NexChecker, bulk, matrix, find-fresh).

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from collections import defaultdict, deque
from core.auth import require_dashboard_auth
from core.config import BULK_CHECK_CONCURRENCY
from core.config import BULK_CHECK_MAX_NUMBERS
from core.config import BULK_CHECK_TIMEOUT_SECONDS
from core.config import EXTRA_KEYS_JSON_PATH
from core.config import log
from core.db import db_conn
from core.helpers import _check_number_nex
from core.helpers import _dev_resolve_base_url
from core.helpers import _fetch_fleet_snapshot
from core.helpers import _load_checker_json_file
from core.helpers import _nex_platform_summary
from core.helpers import audit_event
from core.helpers import cache_get
from core.helpers import get_all_speedz_api_keys
from core.models import BulkCheckRequest
from core.models import CheckRequest
from core.models import ExtraCheckerKeysRequest
from core.models import MatrixCheckRequest
from core.models import NexCheckAllRequest
from core.models import NexCheckRequest
from core.nex import _NEX_AVAILABLE
from core.nex import _nex_check_all
from core.nex import _nex_execute_check
from core.nex import _nex_list_platforms
from core.nex import _nex_resolve_platform
from datetime import datetime, timezone, timedelta
from fastapi import FastAPI, HTTPException, Request, Depends, Header
from fastapi.responses import PlainTextResponse, HTMLResponse
from routes.devices import unified_device_inventory
from typing import List, Optional, Dict, Any
import asyncio
import json
import re
import time
from fastapi import APIRouter

router = APIRouter()


@router.post('/api/check', dependencies=[Depends(require_dashboard_auth)])
async def check_number(payload: CheckRequest, request: Request):
    if not payload.force:
        cached = cache_get(payload.service, payload.number)
        if cached:
            return cached
    if len(state._check_locks) > 5000:
        unlocked = [k for k, lk in state._check_locks.items() if not lk.locked()]
        for k in unlocked[:2500]:
            state._check_locks.pop(k, None)
    lock_key = (payload.service.casefold(), payload.number)
    async with state._check_locks[lock_key]:
        if not payload.force:
            cached = cache_get(payload.service, payload.number)
            if cached:
                return cached
        return await _check_number_nex(payload)

def _nex_clean_phone(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 10 or not digits.startswith(("6", "7", "8", "9")):
        raise HTTPException(400, "Invalid 10-digit Indian mobile number")
    return digits

@router.get('/api/nex/platforms', dependencies=[Depends(require_dashboard_auth)])
async def nex_platforms():
    """List every NexChecker platform with honest active/needs_setup status."""
    if not _NEX_AVAILABLE:
        raise HTTPException(503, 'NexChecker engines failed to import on this server')
    return _nex_list_platforms()

@router.post('/api/nex/check', dependencies=[Depends(require_dashboard_auth)])
async def nex_check(payload: NexCheckRequest):
    """Single NexChecker check: one platform + one mobile number."""
    if not _NEX_AVAILABLE:
        raise HTTPException(503, 'NexChecker engines failed to import on this server')
    key = _nex_resolve_platform(payload.platform or payload.service)
    if key is None:
        supported = ', '.join((p['label'] for p in _nex_list_platforms()['platforms']))
        raise HTTPException(400, f"Unknown platform '{payload.platform or payload.service}'. Supported: {supported}")
    phone = _nex_clean_phone(payload.phone or payload.number)
    result = await _nex_execute_check(key, phone, timeout=payload.timeout)
    status = str(result.get('status', 'UNKNOWN')).upper()
    return {'success': status in ('REGISTERED', 'NOT_REGISTERED'), 'platform': key, 'phone': phone, 'registered': bool(result.get('registered')) or status == 'REGISTERED', 'fresh': bool(result.get('fresh')) or status == 'NOT_REGISTERED', **result}

@router.post('/api/nex/check-all', dependencies=[Depends(require_dashboard_auth)])
async def nex_check_all(payload: NexCheckAllRequest):
    """Check one number against every NexChecker platform in parallel."""
    if not _NEX_AVAILABLE:
        raise HTTPException(503, 'NexChecker engines failed to import on this server')
    phone = _nex_clean_phone(payload.phone or payload.number)
    result = await _nex_check_all(phone, timeout=payload.timeout)
    return {'success': True, 'phone': phone, **result}

@router.get('/api/checker/saved')
async def get_all_saved_checker_results():
    """Returns all permanently saved check results so the Checker UI immediately shows USED / FRESH without re-checking."""
    by_service = defaultdict(dict)
    jdata = _load_checker_json_file()
    for svc_l, nmap in jdata.items():
        if isinstance(nmap, dict):
            for num, rec in nmap.items():
                if isinstance(rec, dict) and rec.get('verdict') in ('ACTIVE', 'EMPTY'):
                    by_service[svc_l][num] = rec
    with db_conn() as conn:
        rows = conn.execute('SELECT service, number, verdict, operator, is_registered, in_database, checked_at FROM check_cache').fetchall()
    for svc, num, verdict, op, reg, indb, at in rows:
        if verdict not in ('ACTIVE', 'EMPTY'):
            continue
        digits = re.sub('\\D', '', str(num or ''))
        n10 = digits[-10:] if len(digits) >= 10 else str(num)
        by_service[str(svc).lower()][n10] = {'service': svc, 'number': n10, 'verdict': verdict, 'state': 'USED' if verdict == 'ACTIVE' else 'FRESH', 'operator': op, 'is_registered': None if reg is None else bool(reg), 'in_database': None if indb is None else bool(indb), 'checked_at': at}
    nex = _nex_platform_summary()
    return {'ok': True, 'api_keys_count': nex['active'], 'min_seconds_per_key': 0, 'effective_interval_ms': 0, 'checker': 'nexchecker', 'nexchecker': {'active_platforms': nex['active'], 'total_platforms': nex['total']}, 'saved_by_service': dict(by_service)}

@router.post('/api/checker/keys', dependencies=[Depends(require_dashboard_auth)])
async def add_extra_checker_api_keys(payload: ExtraCheckerKeysRequest):
    """Retired: Speed Check (SPEEDZ) keys are no longer used — NexChecker
    needs no keys. Kept only so old clients do not crash; stored keys are
    never read by any check. See NEXCHECKER_NOTES.md."""
    from datetime import datetime, timezone
    clean_new = [k.strip() for k in payload.keys if k and k.strip()]
    existing_extra = []
    try:
        if EXTRA_KEYS_JSON_PATH.is_file():
            existing_extra = json.loads(EXTRA_KEYS_JSON_PATH.read_text(encoding='utf-8')).get('keys') or []
    except Exception:
        existing_extra = []
    merged = list(dict.fromkeys([*existing_extra, *clean_new]))
    try:
        EXTRA_KEYS_JSON_PATH.write_text(json.dumps({'keys': merged}, indent=2), encoding='utf-8')
    except Exception:
        pass
    with db_conn() as conn:
        conn.execute("INSERT INTO system_settings(key,value,updated_at) VALUES('extra_speedz_api_keys',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at", (','.join(merged), datetime.now(timezone.utc).isoformat()))
    total_keys = get_all_speedz_api_keys()
    return {'ok': True, 'api_keys_count': len(total_keys), 'effective_interval_ms': int(max(600, 5100 / max(1, len(total_keys))))}

@router.post('/api/check/bulk', dependencies=[Depends(require_dashboard_auth)])
async def bulk_check_numbers(payload: BulkCheckRequest):
    """Bulk check: many numbers, one service.

    Before this change the numbers were checked strictly one after another
    with no per-number timeout — 10 Flipkart numbers took ~14s, and a
    browser platform (45s page timeouts) could stall a batch for minutes
    with no partial results. Now numbers run concurrently (bounded
    semaphore), each with its own timeout, and one failing number can
    never abort the batch: it comes back as an ERROR result instead.
    Result order matches the request order; the response shape is
    unchanged (only an additive elapsed_ms).
    """
    _bulk_started = time.monotonic()
    results = []
    active = empty = unknown = errors = 0
    seen_nums = set()
    clean_nums = []
    for raw in payload.numbers:
        digits = re.sub('\\D', '', str(raw or ''))
        if 10 <= len(digits) <= 15 and digits not in seen_nums:
            seen_nums.add(digits)
            clean_nums.append(digits)
    if len(clean_nums) > BULK_CHECK_MAX_NUMBERS:
        raise HTTPException(400, f'Too many numbers: {len(clean_nums)} (max {BULK_CHECK_MAX_NUMBERS} per bulk request). Split into smaller batches.')
    _sem = asyncio.Semaphore(BULK_CHECK_CONCURRENCY)

    async def _one(num: str):
        cached = cache_get(payload.service, num)
        if cached:
            return cached
        try:
            async with _sem:
                return await asyncio.wait_for(
                    _check_number_nex(CheckRequest(service=payload.service, number=num)),
                    timeout=BULK_CHECK_TIMEOUT_SECONDS,
                )
        except asyncio.TimeoutError:
            return {'service': payload.service, 'number': num, 'verdict': 'ERROR', 'detail': f'Check timed out after {BULK_CHECK_TIMEOUT_SECONDS:g}s'}
        except HTTPException as exc:
            return {'service': payload.service, 'number': num, 'verdict': 'ERROR', 'detail': exc.detail}
        except Exception as exc:
            return {'service': payload.service, 'number': num, 'verdict': 'ERROR', 'detail': f'{type(exc).__name__}: {str(exc)[:200]}'}

    results = await asyncio.gather(*[_one(n) for n in clean_nums])
    for res in results:
        v = res.get('verdict', 'UNKNOWN')
        if v == 'ACTIVE':
            active += 1
        elif v == 'EMPTY':
            empty += 1
        else:
            unknown += 1
            if v == 'ERROR':
                errors += 1
    _elapsed_ms = int((time.monotonic() - _bulk_started) * 1000)
    log.info("check.bulk service=%s total=%d active=%d empty=%d unknown=%d errors=%d elapsed_ms=%d", payload.service, len(clean_nums), active, empty, unknown, errors, _elapsed_ms)
    audit_event('check.bulk', f'service={payload.service} count={len(clean_nums)} active={active} empty={empty}')
    return {'ok': True, 'service': payload.service, 'total': len(clean_nums), 'active': active, 'empty': empty, 'unknown': unknown, 'errors': errors, 'results': results, 'elapsed_ms': _elapsed_ms}

@router.get('/api/checks/history', dependencies=[Depends(require_dashboard_auth)])
async def check_history(verdict: str='', q: str='', limit: int=50):
    limit = max(1, min(int(limit), 200))
    clauses = []
    params = []
    v = verdict.strip().upper()
    if v in ('ACTIVE', 'EMPTY'):
        clauses.append('verdict=?')
        params.append(v)
    q_s = q.strip()
    if q_s:
        clauses.append("(service LIKE ? OR number LIKE ? OR COALESCE(operator,'') LIKE ?)")
        like = f'%{q_s}%'
        params.extend([like, like, like])
    where = 'WHERE ' + ' AND '.join(clauses) if clauses else ''
    sql = f'SELECT service, number, verdict, operator, is_registered, in_database, checked_at FROM check_cache {where} ORDER BY checked_at DESC LIMIT ?'
    params.append(limit)
    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {'ok': True, 'items': [{'service': r[0], 'number': r[1], 'verdict': r[2], 'operator': r[3], 'is_registered': None if r[4] is None else bool(r[4]), 'in_database': None if r[5] is None else bool(r[5]), 'checked_at': r[6]} for r in rows]}

@router.post('/api/check/matrix', dependencies=[Depends(require_dashboard_auth)])
async def matrix_check_numbers(payload: MatrixCheckRequest):
    """Matrix check: many numbers x many services.

    Same fix as bulk check: cells used to run strictly one after another
    (up to 12 services x 15 numbers = 180 sequential checks, no timeout,
    one failure could 500 the whole matrix). Now cells run concurrently
    under a bounded semaphore with a per-cell timeout and per-cell
    isolation. Response shape unchanged (only an additive elapsed_ms).
    """
    _m_started = time.monotonic()
    clean_services = []
    for s in payload.services:
        try:
            clean_services.append(CheckRequest.clean_service(s))
        except Exception:
            continue
    clean_services = list(dict.fromkeys(clean_services))[:12]
    clean_numbers = []
    for n in payload.numbers:
        digits = re.sub('\\D', '', str(n or ''))
        if 10 <= len(digits) <= 15 and digits not in clean_numbers:
            clean_numbers.append(digits)
    clean_numbers = clean_numbers[:15]
    if not clean_services or not clean_numbers:
        raise HTTPException(400, 'Provide valid services and 10-15 digit phone numbers')
    _sem = asyncio.Semaphore(BULK_CHECK_CONCURRENCY)

    async def _cell(num: str, svc: str):
        cached = cache_get(svc, num)
        if cached:
            return cached
        try:
            async with _sem:
                return await asyncio.wait_for(
                    _check_number_nex(CheckRequest(service=svc, number=num)),
                    timeout=BULK_CHECK_TIMEOUT_SECONDS,
                )
        except asyncio.TimeoutError:
            return {'service': svc, 'number': num, 'verdict': 'ERROR', 'detail': f'Check timed out after {BULK_CHECK_TIMEOUT_SECONDS:g}s'}
        except HTTPException as exc:
            return {'service': svc, 'number': num, 'verdict': 'ERROR', 'detail': exc.detail}
        except Exception as exc:
            return {'service': svc, 'number': num, 'verdict': 'ERROR', 'detail': f'{type(exc).__name__}: {str(exc)[:200]}'}

    _cells = [(num, svc) for num in clean_numbers for svc in clean_services]
    _res_list = await asyncio.gather(*[_cell(n, s) for n, s in _cells])
    matrix = {}
    summary = {'total_cells': 0, 'active': 0, 'empty': 0, 'unknown': 0}
    for num in clean_numbers:
        matrix[num] = {}
    for (num, svc), res in zip(_cells, _res_list):
        summary['total_cells'] += 1
        v = res.get('verdict', 'UNKNOWN')
        if v == 'ACTIVE':
            summary['active'] += 1
        elif v == 'EMPTY':
            summary['empty'] += 1
        else:
            summary['unknown'] += 1
        matrix[num][svc] = {'verdict': v, 'operator': res.get('operator'), 'cached': bool(res.get('cached'))}
    _elapsed_ms = int((time.monotonic() - _m_started) * 1000)
    log.info("check.matrix numbers=%d services=%d cells=%d active=%d empty=%d unknown=%d elapsed_ms=%d", len(clean_numbers), len(clean_services), summary['total_cells'], summary['active'], summary['empty'], summary['unknown'], _elapsed_ms)
    audit_event('check.matrix', f'numbers={len(clean_numbers)} services={len(clean_services)} active={summary['active']}')
    return {'ok': True, 'services': clean_services, 'numbers': clean_numbers, 'summary': summary, 'matrix': matrix, 'elapsed_ms': _elapsed_ms}

@router.get('/api/check/find-fresh', dependencies=[Depends(require_dashboard_auth)])
async def find_fresh_device_sim(service: str, online_only: bool=True, max_checks: int=8):
    clean_svc = CheckRequest.clean_service(service)
    inv = await unified_device_inventory(online_only=online_only)
    devices = inv.get('devices', [])
    checked = []
    checks_done = 0
    for dev in devices:
        for sim_idx, ph in [(0, dev.get('sim0_phone') or ''), (1, dev.get('sim1_phone') or ''), (0, dev.get('phone') or '')]:
            if not ph or any((x['phone'] == ph for x in checked)):
                continue
            cached = cache_get(clean_svc, ph)
            if cached:
                res = cached
            else:
                if checks_done >= max(1, min(int(max_checks), 20)):
                    continue
                checks_done += 1
                try:
                    res = await asyncio.wait_for(_check_number_nex(CheckRequest(service=clean_svc, number=ph)), timeout=BULK_CHECK_TIMEOUT_SECONDS)
                except Exception:
                    # One bad check must not 500 the whole find-fresh scan.
                    res = {'service': clean_svc, 'number': ph, 'verdict': 'UNKNOWN'}
            verdict = res.get('verdict', 'UNKNOWN')
            entry = {'service': clean_svc, 'phone': ph, 'sim_slot': sim_idx, 'verdict': verdict, 'operator': res.get('operator'), 'cached': bool(res.get('cached')), 'device_key': dev['device_key'], 'device_id': dev['id'], 'device_name': dev['alias'] or dev['name'], 'online': dev['online']}
            checked.append(entry)
            if verdict == 'EMPTY':
                return {'ok': True, 'found': True, 'fresh_sim': entry, 'checked': checked}
    return {'ok': True, 'found': False, 'fresh_sim': None, 'checked': checked}

@router.get('/api/fresh-numbers', dependencies=[Depends(require_dashboard_auth)])
@router.get('/api/v1/fresh-numbers', dependencies=[Depends(require_dashboard_auth)])
async def api_get_fresh_numbers_for_provider(request: Request, provider: str='', sender: str='', service: str='', online_only: bool=True, verified_only: bool=False, account: str='all', format: str='json', refresh: bool=False):
    """
    Instant 0-Limit Fresh Number Finder:
    Scans all devices + SMS history + saved Checker cache and returns 10-digit SIM numbers
    that have NEVER received an SMS from `provider` (and are not marked USED in Checker cache).
    """
    base_url = _dev_resolve_base_url(request)
    target_prov = (provider or sender or service or '').strip()
    prov_cf = target_prov.casefold()
    snap = await _fetch_fleet_snapshot(account_filter=account, force_refresh=refresh)
    used_device_ids = set()
    used_phones = set()
    if prov_cf:
        for m in snap['messages']:
            if prov_cf in m['sender'].casefold() or prov_cf in m['body'].casefold():
                used_device_ids.add(m['device_id'])
                if m['device_phone']:
                    used_phones.add(m['device_phone'])
                if m['sim0_phone']:
                    used_phones.add(m['sim0_phone'])
                if m['sim1_phone']:
                    used_phones.add(m['sim1_phone'])
                if m['phone_in_sms']:
                    used_phones.add(m['phone_in_sms'])
        with db_conn() as conn:
            used_rows = conn.execute("SELECT number FROM check_cache WHERE service LIKE ? AND verdict='ACTIVE'", (f'%{target_prov}%',)).fetchall()
        for unum, in used_rows:
            digits = re.sub('\\D', '', str(unum or ''))
            if len(digits) >= 10:
                used_phones.add(digits[-10:])
    fresh_items = []
    used_items = []
    for it in snap['numbers_items']:
        if online_only and (not it['online']):
            continue
        if verified_only and (not it['verified']):
            continue
        is_used = it['number'] in used_phones or (prov_cf and it['device_id'] in used_device_ids and it['source'].startswith(('VERIFIED_', 'DEVICE_')))
        if is_used:
            used_items.append(it)
        else:
            fresh_items.append(it)
    fmt = (format or 'json').strip().lower()
    if fmt in ('txt', 'plain', 'text'):
        return PlainTextResponse('\n'.join((x['number'] for x in fresh_items)))
    return {'ok': True, 'base_url': base_url, 'provider': target_prov or 'ALL', 'online_only': online_only, 'verified_only': verified_only, 'fresh_total': len(fresh_items), 'used_total': len(used_items), 'fresh_numbers': [x['number'] for x in fresh_items], 'fresh_numbers_with_91': [x['number_91'] for x in fresh_items], 'used_numbers': [x['number'] for x in used_items], 'items': fresh_items}

@router.get('/api/v3/checker/keys-info', dependencies=[Depends(require_dashboard_auth)])
async def v3_checker_keys_info():
    """Return current checker readiness without exposing key values.

    Speed Check (SPEEDZ) keys are retired — NexChecker needs no per-key
    pacing. Counts now reflect live NexChecker platforms.
    """
    nex = _nex_platform_summary()
    n = nex['active']
    return {'api_keys_count': n, 'effective_interval_ms': 0, 'max_parallel_checks': max(1, n), 'checker': 'nexchecker', 'nexchecker': {'active_platforms': n, 'total_platforms': nex['total']}}

@router.post('/api/v3/checker/keys', dependencies=[Depends(require_dashboard_auth)])
async def v3_add_checker_keys(payload: ExtraCheckerKeysRequest):
    """Retired: Speed Check (SPEEDZ) keys are no longer used — NexChecker
    needs no keys. Kept only so old clients do not crash."""
    clean = [k.strip() for k in payload.keys if k and k.strip()]
    if not clean:
        raise HTTPException(400, 'No valid keys provided')
    existing = []
    try:
        if EXTRA_KEYS_JSON_PATH.is_file():
            existing = json.loads(EXTRA_KEYS_JSON_PATH.read_text()).get('keys') or []
    except Exception:
        pass
    merged = list(dict.fromkeys([*existing, *clean]))
    try:
        EXTRA_KEYS_JSON_PATH.write_text(json.dumps({'keys': merged}, indent=2))
    except Exception:
        pass
    with db_conn() as conn:
        conn.execute("INSERT INTO system_settings(key,value,updated_at) VALUES('extra_speedz_api_keys',?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at", (','.join(merged), datetime.now(timezone.utc).isoformat()))
    total = get_all_speedz_api_keys()
    audit_event('checker.keys.added', f'added={len(clean)} total={len(total)}')
    return {'ok': True, 'api_keys_count': len(total), 'added': len(clean), 'effective_interval_ms': int(max(600, 5100 / max(1, len(total))))}

@router.delete('/api/v3/checker/keys', dependencies=[Depends(require_dashboard_auth)])
async def v3_clear_extra_keys():
    """Remove all extra (non-env) API keys."""
    try:
        if EXTRA_KEYS_JSON_PATH.is_file():
            EXTRA_KEYS_JSON_PATH.write_text(json.dumps({'keys': []}))
    except Exception:
        pass
    with db_conn() as conn:
        conn.execute("INSERT INTO system_settings(key,value,updated_at) VALUES('extra_speedz_api_keys','',?) ON CONFLICT(key) DO UPDATE SET value='',updated_at=excluded.updated_at", (datetime.now(timezone.utc).isoformat(),))
    audit_event('checker.keys.cleared', 'extra keys removed')
    return {'ok': True, 'message': 'Extra keys cleared. Env keys still active.'}

@router.get('/api/v3/checker/state', dependencies=[Depends(require_dashboard_auth)])
async def v3_check_state_summary(service: str=''):
    """Per-service summary: how many ACTIVE/EMPTY per number, with freshness."""
    with db_conn() as conn:
        q = 'SELECT service,verdict,COUNT(*) cnt,MAX(checked_at) latest FROM check_cache'
        args = []
        if service:
            q += ' WHERE service=?'
            args.append(service)
        q += ' GROUP BY service,verdict ORDER BY service,verdict'
        rows = conn.execute(q, args).fetchall()
    summary: Dict[str, Any] = {}
    for svc, verdict, cnt, latest in rows:
        if svc not in summary:
            summary[svc] = {'service': svc, 'active': 0, 'empty': 0, 'unknown': 0, 'latest_check': ''}
        key = verdict.lower() if verdict in ('ACTIVE', 'EMPTY') else 'unknown'
        summary[svc][key] = cnt
        if latest and latest > summary[svc]['latest_check']:
            summary[svc]['latest_check'] = latest
    result = sorted(summary.values(), key=lambda x: x['active'] + x['empty'], reverse=True)
    return {'services': result, 'total_services': len(result)}
