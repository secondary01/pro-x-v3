"""Firebase fleet worker loop and app startup/shutdown handlers.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from core import state
from contextlib import suppress
from core.config import FIREBASE_POLL_ACCOUNT_CONCURRENCY
from core.config import FIREBASE_POLL_ACCOUNT_TIMEOUT_SECONDS
from core.config import FIREBASE_POLL_DEVICE_CONCURRENCY
from core.config import log
from core.db import DB_PATH
from core.db import db_conn
from core.facade import backend as _backend_facade
from core.helpers import _cb_is_open
from core.helpers import _cb_record_fail
from core.helpers import _cb_record_ok
from core.helpers import _ensure_seed_accounts
from core.helpers import _fernet
from core.helpers import _get_http_client
from core.helpers import _persist_verified_number
from core.models import PingBroadcastRequest
from core.telegram_send import _server_forward_sms
from datetime import datetime, timezone, timedelta
from pathlib import Path
from routes.devices import trigger_ping_discovery
from routes.scheduler import v3_run_due_commands
from urllib.parse import quote
import asyncio
import httpx
import json
import os
import re
import time
try:
    from filelock import FileLock, Timeout as FileLockTimeout
except ImportError:
    class FileLockTimeout(TimeoutError):
        pass
    class FileLock:
        def __init__(self, lock_file, timeout=-1):
            self.lock_file = str(lock_file)
            self.timeout = timeout
            self.is_locked = False
            self._fd = None
        def acquire(self, timeout=-1):
            try:
                import fcntl
                self._fd = open(self.lock_file, "a+")
                fcntl.flock(self._fd.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.is_locked = True
            except BlockingIOError:
                if self._fd:
                    self._fd.close()
                    self._fd = None
                raise FileLockTimeout("Lock already held")
            except Exception:
                self.is_locked = True
            return self
        def release(self):
            try:
                if self._fd:
                    import fcntl
                    fcntl.flock(self._fd.fileno(), fcntl.LOCK_UN)
                    self._fd.close()
                    self._fd = None
            except Exception:
                pass
            self.is_locked = False
        def __enter__(self):
            return self.acquire(self.timeout)
        def __exit__(self, exc_type, exc_val, exc_tb):
            self.release()
            return False



async def _firebase_poll_once():
    """Poll every registered Firebase account for new SMS.

    Before this change the poll was fully sequential: accounts one by one,
    and inside each account devices one by one, each with its own fresh
    HTTP client (new TLS handshake per account) — 22.9s for just 3 tiny
    test accounts (2 devices each), so with a real fleet the 20s worker
    loop could never keep up and manual poll-now blocked for a minute.
    Now accounts run concurrently (bounded semaphore) and devices inside
    an account run concurrently too; one slow/dead account or device is
    isolated by its own timeout and can never stall the rest. The per
    device message stream is still processed strictly in key order, and
    the baseline / provider writes are unchanged (one short transaction
    per device).
    """
    from datetime import datetime, timezone
    started = time.monotonic()
    with db_conn() as conn:
        accounts = conn.execute("SELECT host,database_url,encrypted_auth FROM firebase_accounts").fetchall()
        # All device baselines in one query (was: one DB connection per
        # device inside the poll loop).
        _baseline_rows = conn.execute("SELECT device_key, last_key FROM firebase_device_baselines").fetchall()
    _baselines = {str(k): v for k, v in _baseline_rows}
    client = _get_http_client()
    _sem_accounts = asyncio.Semaphore(FIREBASE_POLL_ACCOUNT_CONCURRENCY)
    _sem_devices = asyncio.Semaphore(FIREBASE_POLL_DEVICE_CONCURRENCY)

    def _key_order(k):
        s = str(k or "")
        return (0, int(s), s) if s.isdigit() else (1, 0, s)

    async def _poll_device(host, database_url, auth, device_id):
        device_id = str(device_id)
        device_key = f"{host}:{device_id}"
        last_key = _baselines.get(device_key)
        baseline = last_key is not None
        try:
            params = {"auth": auth, "orderBy": '"$key"'}
            if last_key:
                params["startAt"] = json.dumps(str(last_key))
            else:
                params["limitToLast"] = "200"
            async with _sem_devices:
                response = await client.get(
                    f"{database_url}/messages/{quote(device_id, safe='')}.json",
                    params=params, headers={"Accept": "application/json"}, timeout=15.0,
                )
            if response.status_code != 200:
                log.warning("firebase.device_failed host=%s device=%s status=%s", host, device_id, response.status_code)
                return
            messages = response.json()
            if isinstance(messages, dict):
                items = [{**v, "__key": str(k)} if isinstance(v, dict) else {"body": str(v), "__key": str(k)} for k, v in messages.items()]
            elif isinstance(messages, list):
                items = [{**v, "__key": str(i)} if isinstance(v, dict) else {"body": str(v), "__key": str(i)} for i, v in enumerate(messages)]
            else:
                items = []
            items.sort(key=lambda x: _key_order(x.get("__key", "")))
            latest_key = str(items[-1].get("__key", "")) if items else (last_key or "")
            # Collect provider discoveries in memory; write them in one batch per device.
            provider_senders = {
                str(item.get("sender") or item.get("from") or item.get("address") or "Unknown").strip()[:180]
                for item in items
            }
            provider_senders.discard("")
            if not baseline:
                # Establish a bounded baseline without forwarding historical messages.
                processed_key = latest_key or ""
            else:
                processed_key = str(last_key or "")
                last_order = _key_order(last_key) if last_key else None
                for item in items:
                    key = str(item.get("__key", ""))
                    try:
                        _msg_body = str(item.get("body") or item.get("message") or item.get("text") or item.get("sms") or "")
                        _msg_sender = str(item.get("sender") or item.get("from") or item.get("address") or "")
                        _ping_match = re.search(r"PROX-ID:([^|\s]+)(?:\|SIM:([012]))?(?:\|HOST:([^|\s]+))?", _msg_body, re.I)
                        _compact_match = None if _ping_match else re.fullmatch(r"\s*([A-Za-z0-9_.\-]{3,64})\s+([01])\s*", _msg_body)
                        if _ping_match or _compact_match:
                            if _ping_match:
                                _src_id = _ping_match.group(1).strip()
                                _raw_sim = int(_ping_match.group(2)) if _ping_match.group(2) is not None else 0
                                _src_sim = 0 if _raw_sim == 0 else (1 if _raw_sim in (1, 2) else 0)
                                _src_host = (_ping_match.group(3) or host).strip().lower()
                            else:
                                _src_id = _compact_match.group(1).strip()
                                _src_sim = int(_compact_match.group(2))
                                _src_host = host.strip().lower()
                            _s_digits = re.sub(r"\D", "", _msg_sender)
                            _s_phone = _s_digits[-10:] if len(_s_digits) >= 10 else ""
                            if re.fullmatch(r"[6-9]\d{9}", _s_phone):
                                _src_key = f"{_src_host}:{_src_id}"
                                _persist_verified_number(_src_key, _src_id, _src_host, _s_phone, _src_sim, f"PING_TO:{device_id}")
                    except Exception:
                        pass
                    if last_order is not None and _key_order(key) <= last_order:
                        continue
                    try:
                        item_payload = {**item, "database_host": item.get("database_host") or host}
                        await _server_forward_sms(device_key, item_payload)
                        processed_key = key
                    except Exception as exc:
                        log.warning("telegram.forward_failed device=%s error=%s", device_id, type(exc).__name__)
                        # Stop only this device's ordered message stream. Other devices continue.
                        break
            # One short write transaction per device, not one schema-checking connection per SMS.
            with db_conn() as conn:
                if provider_senders:
                    conn.executemany(
                        "INSERT OR IGNORE INTO telegram_providers(sender,selected) VALUES(?,0)",
                        [(sender,) for sender in provider_senders]
                    )
                if not baseline:
                    conn.execute(
                        "INSERT OR IGNORE INTO firebase_device_baselines(device_key,established_at,last_key) VALUES(?,?,?)",
                        (device_key, datetime.now(timezone.utc).isoformat(), processed_key)
                    )
                elif processed_key:
                    conn.execute(
                        "UPDATE firebase_device_baselines SET last_key=? WHERE device_key=?",
                        (processed_key, device_key)
                    )
        except Exception as exc:
            # One device failing (timeout, bad payload) must never kill the
            # account's other devices or the whole poll cycle.
            log.warning("firebase.device_failed host=%s device=%s error=%s", host, device_id, type(exc).__name__)

    async def _poll_account(host, database_url, encrypted_auth):
        # Circuit breaker (shared with the fleet snapshot): an account
        # that failed 3 times recently is skipped for 60s instead of
        # burning a 15s index timeout on every poll cycle. A dead account
        # must not tax every Connect All / poll.
        if _cb_is_open(host):
            log.info("firebase.poll_skipped_circuit_open host=%s", host)
            return
        try:
            auth = _fernet().decrypt(bytes(encrypted_auth)).decode()
        except Exception as exc:
            log.warning("firebase.poll_error host=%s error=%s", host, type(exc).__name__)
            return
        try:
            async with _sem_accounts:
                try:
                    # shallow=true discovers device IDs without downloading all SMS bodies.
                    index_response = await asyncio.wait_for(
                        client.get(
                            f"{database_url}/messages.json",
                            params={"auth": auth, "shallow": "true"},
                            headers={"Accept": "application/json"}, timeout=15.0,
                        ),
                        timeout=FIREBASE_POLL_ACCOUNT_TIMEOUT_SECONDS,
                    )
                except (asyncio.TimeoutError, httpx.TimeoutException):
                    # asyncio.TimeoutError: the whole account fetch passed
                    # FIREBASE_POLL_ACCOUNT_TIMEOUT_SECONDS. httpx timeouts:
                    # the per-request timeout=15.0 fired (ReadTimeout on a
                    # dead host). Both mean the account is not answering.
                    _cb_record_fail(host)
                    log.warning("firebase.index_timeout host=%s timeout_s=%s", host, FIREBASE_POLL_ACCOUNT_TIMEOUT_SECONDS)
                    return
                if index_response.status_code == 423:
                    # Deactivated Firebase database: dead for good. Drop it
                    # from the registered pool so counts stay real — do not
                    # burn a breaker slot on a permanent state.
                    try:
                        with db_conn() as _conn:
                            _conn.execute("DELETE FROM firebase_accounts WHERE host=?", (host,))
                        log.info("firebase.account_pruned_dead host=%s status=423", host)
                    except Exception:
                        pass
                    return
                if index_response.status_code != 200:
                    _cb_record_fail(host)
                    log.warning("firebase.index_failed host=%s status=%s", host, index_response.status_code)
                    return
                index = index_response.json()
                if not isinstance(index, dict):
                    return
                await asyncio.gather(
                    *[_poll_device(host, database_url, auth, did) for did in index],
                    return_exceptions=True,
                )
                _cb_record_ok(host)
        except Exception as exc:
            _cb_record_fail(host)
            log.exception("firebase.poll_error host=%s error=%s", host, type(exc).__name__)

    await asyncio.gather(
        *[_poll_account(host, database_url, encrypted_auth) for host, database_url, encrypted_auth in accounts],
        return_exceptions=True,
    )
    log.info("firebase.poll_complete accounts=%d duration_ms=%d", len(accounts), int((time.monotonic()-started)*1000))

async def _purge_old_fingerprints(days=30):
    from datetime import datetime, timezone, timedelta
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db_conn() as conn:
        old_fingerprints = [r[0] for r in conn.execute(
            "SELECT fingerprint FROM firebase_sms_seen WHERE first_seen_at < ?", (cutoff,)
        ).fetchall()]
        if old_fingerprints:
            conn.executemany(
                "DELETE FROM firebase_sms_deliveries WHERE fingerprint=?",
                [(fingerprint,) for fingerprint in old_fingerprints]
            )
        deleted = conn.execute("DELETE FROM firebase_sms_seen WHERE first_seen_at < ?", (cutoff,)).rowcount
    if deleted:
        log.info("firebase.seen_purged deleted=%d", deleted)

async def _render_keepalive_ping():
    ext_url = (os.getenv("RENDER_EXTERNAL_URL", "") or os.getenv("PUBLIC_BASE_URL", "")).strip().rstrip("/")
    if not ext_url:
        return
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            await client.get(f"{ext_url}/api/health")
    except Exception:
        pass

async def _firebase_worker_loop():
    last_purge = 0.0
    interval = max(10, int(os.getenv("FIREBASE_POLL_SECONDS", "20")))
    log.info("firebase.worker_loop_started interval=%s", interval)
    while True:
        try:
            # Refill an empty accounts table from the seed list (automatic
            # after a redeploy wipes SQLite) — cheap no-op once accounts exist.
            await _ensure_seed_accounts()
            await _firebase_poll_once()
            try:
                await v3_run_due_commands()
            except Exception:
                pass
            await _auto_pilot_ping_unverified()
            await _render_keepalive_ping()
            if time.monotonic() - last_purge >= 86400:
                await _purge_old_fingerprints(30)
                try:
                    _ret_days = max(1, int(os.getenv("SMS_RETENTION_DAYS", "30")))
                    _cutoff = (datetime.now(timezone.utc) - timedelta(days=_ret_days)).isoformat()
                    with db_conn() as _conn:
                        _conn.execute("DELETE FROM sms_body_store WHERE stored_at < ?", (_cutoff,))
                        _conn.execute("DELETE FROM sms_event_feed WHERE at < ?", (_cutoff,))
                        _conn.execute("DELETE FROM audit_log WHERE at < ?", (_cutoff,))
                except Exception:
                    pass
                last_purge = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("firebase.worker_iteration_failed error=%s", type(exc).__name__)
        await asyncio.sleep(interval)

async def _start_firebase_worker():
    # Dashboard auth was removed (panel is public by the owner's choice),
    # so there is no token to warn about here any more.
    if not os.getenv('PROX_CREDENTIAL_ENCRYPTION_KEY', '').strip():
        log.warning('security.encryption_key_generated_or_loaded_from_local_file=true')
    lock_path = os.getenv('WORKER_LOCK_PATH', '').strip() or str(Path(DB_PATH).with_suffix('.worker.lock'))
    Path(lock_path).resolve().parent.mkdir(parents=True, exist_ok=True)
    state._worker_lock = FileLock(lock_path)
    try:
        state._worker_lock.acquire(timeout=0)
        state._worker_is_leader = True
        state._firebase_worker_task = asyncio.create_task(_firebase_worker_loop())
        log.info('firebase.worker_started leader=true')
    except FileLockTimeout:
        state._worker_is_leader = False
        log.info('firebase.worker_skipped leader=false')
    try:
        try:
            from .telegram_control import TelegramControlBot
        except ImportError:
            from telegram_control import TelegramControlBot
        import sys
        state._telegram_control_bot = TelegramControlBot(_backend_facade)
        await state._telegram_control_bot.start()
    except Exception as exc:
        log.exception('telegram.control_start_failed error=%s', type(exc).__name__)

async def _stop_firebase_worker():
    if state._firebase_worker_task and (not state._firebase_worker_task.done()):
        state._firebase_worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await state._firebase_worker_task
    if state._worker_lock and state._worker_lock.is_locked:
        state._worker_lock.release()
    state._worker_is_leader = False
    if state._telegram_control_bot:
        await state._telegram_control_bot.stop()

async def _auto_pilot_ping_unverified():
    """If auto_ping_receiver is configured in system_settings, automatically queue SIM 0 & SIM 1 pings for online unverified devices."""
    with db_conn() as conn:
        row = conn.execute("SELECT value FROM system_settings WHERE key='auto_ping_receiver'").fetchone()
    rx = re.sub(r"\D", "", str(row[0] if row else ""))[-10:] if row else ""
    if not re.fullmatch(r"[6-9]\d{9}", rx):
        return
    try:
        await trigger_ping_discovery(PingBroadcastRequest(receiver_number=rx, sim_mode="both", only_unknown_numbers=True, only_online=True))
    except Exception:
        pass
