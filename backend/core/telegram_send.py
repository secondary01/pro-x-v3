"""Telegram send pipeline and provider allow/block logic.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from contextlib import suppress
from core.config import _tg_seen
from core.config import _tg_seen_set
from core.config import log
from core.db import db_conn
from core.helpers import _get_http_client
from core.helpers import _now_iso
from core.helpers import _publish_delta
from core.helpers import extract_otp
from core.models import TelegramSmsEvent
from fastapi import FastAPI, HTTPException, Request, Depends, Header
import asyncio
import hashlib
import httpx
import os
import random
import time


_telegram_settings_cache = None

def telegram_settings():
    global _telegram_settings_cache
    if _telegram_settings_cache is None:
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        raw_chats = (os.getenv("TELEGRAM_CHAT_IDS", "").strip()
                     or os.getenv("TELEGRAM_CONTROL_CHAT_IDS", "").strip())
        chats = [x.strip() for x in raw_chats.split(",") if x.strip()]
        filters_raw = os.getenv("TELEGRAM_SENDER_FILTERS", "").strip()
        filters = [x.strip().lower() for x in filters_raw.split(",") if x.strip()]
        _telegram_settings_cache = (token, chats, filters)
    return _telegram_settings_cache

def _telegram_duplicate_key(payload):
    raw = "|".join([payload.database_host.lower(), payload.device_id, payload.sender, payload.body, payload.timestamp, payload.firebase_key])
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()

async def _telegram_send(text, max_retries=4, dedupe_fingerprint=None):
    token, chats, _ = telegram_settings()
    if not token or not chats:
        raise HTTPException(503, "Telegram is not configured. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_IDS in backend/.env.")
    sent = 0
    async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
        for chat_id in chats:
            if dedupe_fingerprint:
                with db_conn() as conn:
                    delivered = conn.execute(
                        "SELECT 1 FROM firebase_sms_deliveries WHERE fingerprint=? AND chat_id=?",
                        (dedupe_fingerprint, str(chat_id))
                    ).fetchone()
                if delivered:
                    continue
            for attempt in range(max_retries):
                try:
                    response = await client.post(
                        f"https://api.telegram.org/bot{token}/sendMessage",
                        json={"chat_id": chat_id, "text": text[:3900], "disable_web_page_preview": True},
                    )
                except httpx.HTTPError as exc:
                    if attempt + 1 >= max_retries:
                        raise HTTPException(502, f"Telegram connection failed: {type(exc).__name__}")
                    await asyncio.sleep(min(2 ** attempt + random.random(), 12))
                    continue
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                if response.status_code == 429:
                    retry_after = data.get("parameters", {}).get("retry_after", 2)
                    await asyncio.sleep(min(max(float(retry_after), 1), 60) + 0.5)
                    continue
                if response.status_code >= 500:
                    if attempt + 1 >= max_retries:
                        raise HTTPException(502, f"Telegram server error (HTTP {response.status_code})")
                    await asyncio.sleep(min(2 ** attempt + random.random(), 12))
                    continue
                if response.status_code != 200 or not data.get("ok"):
                    raise HTTPException(502, f"Telegram rejected the message (HTTP {response.status_code})")
                sent += 1
                if dedupe_fingerprint:
                    from datetime import datetime, timezone
                    with db_conn() as conn:
                        conn.execute(
                            "INSERT OR IGNORE INTO firebase_sms_deliveries(fingerprint,chat_id,delivered_at) VALUES(?,?,?)",
                            (dedupe_fingerprint, str(chat_id), datetime.now(timezone.utc).isoformat())
                        )
                break
            else:
                raise HTTPException(502, "Telegram retry limit reached")
    if dedupe_fingerprint:
        from datetime import datetime, timezone
        with db_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO firebase_sms_seen(fingerprint,first_seen_at) VALUES(?,?)",
                (dedupe_fingerprint, datetime.now(timezone.utc).isoformat())
            )
    return sent

def _telegram_provider_allowed(sender: str) -> bool:
    # TELEGRAM_SENDER_FILTERS is an explicit environment allow-list when configured.
    _, _, env_filters = telegram_settings()
    normalized = str(sender or "").strip().casefold()
    if env_filters:
        return normalized in {value.casefold() for value in env_filters}
    with db_conn() as conn:
        state = conn.execute("SELECT all_selected FROM telegram_provider_state WHERE id=1").fetchone()
        if state and bool(state[0]):
            return True
        row = conn.execute(
            "SELECT selected FROM telegram_providers WHERE sender=? COLLATE NOCASE LIMIT 1",
            (str(sender or "")[:180],)
        ).fetchone()
    return bool(row and row[0])

def _get_blocked_providers() -> set:
    try:
        with db_conn() as conn:
            rows = conn.execute("SELECT sender_key FROM blocked_providers").fetchall()
        return {str(r[0]).strip().casefold() for r in rows if r and str(r[0]).strip()}
    except Exception:
        return set()

def _is_provider_blocked(sender: str, blocked_set: set | None = None) -> bool:
    bset = blocked_set if blocked_set is not None else _get_blocked_providers()
    if not bset:
        return False
    s = str(sender or "").strip().casefold()
    if not s:
        return False
    return any(b == s or b in s for b in bset)

async def _dispatch_webhooks(sender: str, body: str, otp: str, device_id: str, device_name: str, host: str):
    try:
        with db_conn() as conn:
            hooks = conn.execute("SELECT url, otp_only FROM webhooks WHERE enabled=1").fetchall()
        if not hooks:
            return
        client = _get_http_client()
        payload = {"sender": sender, "body": body, "otp": otp, "is_otp": bool(otp), "device_id": device_id, "device_name": device_name, "host": host, "at": _now_iso()}
        for url, otp_only in hooks:
            if otp_only and not otp:
                continue
            try:
                await client.post(url, json=payload, timeout=4.0)
            except Exception:
                pass
    except Exception:
        pass

async def _server_forward_sms(device_id, payload):
    """Forward newly observed SMS from registered Firebase devices to the configured personal bot."""
    sender = str(payload.get("sender") or payload.get("from") or payload.get("address") or "Unknown")[:180]
    body = str(payload.get("body") or payload.get("message") or payload.get("text") or payload.get("sms") or "")[:5000]
    stamp = str(payload.get("timestamp") or payload.get("timeStamp") or payload.get("createdAt") or payload.get("date") or payload.get("time") or "")[:100]
    if not body.strip():
        return {"ok": False, "skipped": "empty_body"}
    raw_device_ref = str(device_id)
    inferred_host, sep, inferred_dev_id = raw_device_ref.partition(":")
    database_host = str(payload.get("database_host") or payload.get("host") or (inferred_host if sep else "registered-firebase"))[:180]
    clean_device_id = (inferred_dev_id if sep else raw_device_ref)[:180]
    watch_key = raw_device_ref[:360] if sep else f"{database_host}:{clean_device_id}"[:360]
    device_watched = False
    try:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT enabled FROM telegram_device_watches WHERE device_key=?",
                (watch_key,)
            ).fetchone()
            device_watched = bool(row and row[0])
    except Exception:
        device_watched = False
    alerts_paused = False
    try:
        with db_conn() as conn:
            prow = conn.execute("SELECT value FROM system_settings WHERE key='alerts_paused'").fetchone()
            alerts_paused = bool(prow and str(prow[0]).strip().lower() in ("1", "true", "yes", "on"))
    except Exception:
        alerts_paused = False
    if alerts_paused:
        return {"ok": True, "skipped": "alerts_paused"}
    if _is_provider_blocked(sender):
        log.info("telegram.forward_skipped provider_blocked sender=%s", sender)
        return {"ok": True, "skipped": "provider_blocked"}
    try:
        _otp_code, _ = extract_otp(body)
        _publish_delta(new_messages=[{
            "uid": f"{database_host}:{clean_device_id}:{payload.get('firebase_key', '')}:{stamp}:{sender}",
            "device_id": clean_device_id,
            "device_name": str(payload.get("device_name") or clean_device_id),
            "host": database_host,
            "sender": sender,
            "body": body,
            "otp": _otp_code or "",
            "is_otp": bool(_otp_code),
            "timestamp": stamp or int(time.time() * 1000),
            "online": True,
        }])
        asyncio.create_task(_dispatch_webhooks(sender=sender, body=body, otp=_otp_code or "", device_id=clean_device_id, device_name=str(payload.get("device_name") or clean_device_id), host=database_host))
    except Exception:
        pass
    if not _telegram_provider_allowed(sender) and not device_watched:
        log.info("telegram.forward_skipped provider_not_selected device_not_watched=true sender=%s", sender)
        return {"ok": True, "skipped": "provider_not_selected"}
    alias_name = ""
    try:
        with db_conn() as conn:
            arow = conn.execute("SELECT alias FROM device_aliases WHERE device_key=?", (watch_key,)).fetchone()
            if arow and arow[0]:
                alias_name = str(arow[0]).strip()
    except Exception:
        alias_name = ""
    resolved_name = alias_name or str(payload.get("device_name") or payload.get("deviceName") or clean_device_id)
    event = TelegramSmsEvent(
        device_id=clean_device_id,
        device_name=resolved_name[:120],
        database_host=database_host,
        sender=sender,
        body=body,
        timestamp=stamp,
        firebase_key=str(payload.get("__key") or payload.get("firebase_key") or "")[:180],
    )
    fingerprint = _telegram_duplicate_key(event)
    with db_conn() as conn:
        persisted = conn.execute(
            "SELECT 1 FROM firebase_sms_seen WHERE fingerprint=?", (fingerprint,)
        ).fetchone()
    if persisted or fingerprint in _tg_seen_set:
        return {"ok": True, "duplicate": True}
    # Claim before sending to suppress concurrent duplicate events; release on failure for retry.
    if len(_tg_seen) == _tg_seen.maxlen:
        expired = _tg_seen[0]
        _tg_seen_set.discard(expired)
    _tg_seen.append(fingerprint)
    _tg_seen_set.add(fingerprint)
    # Privacy-preserving notification: do not transmit SMS body or authentication codes.
    message = (
        "PRO X | New SMS event\n"
        f"Device: {event.device_name} ({event.device_id})\n"
        f"Sender: {event.sender}\n"
        f"Time: {event.timestamp or 'Not provided'}\n"
        "Message content: hidden in Telegram notification"
    )
    try:
        sent = await _telegram_send(message, dedupe_fingerprint=fingerprint)
    except Exception:
        _tg_seen_set.discard(fingerprint)
        with suppress(ValueError):
            _tg_seen.remove(fingerprint)
        raise
    try:
        from datetime import datetime, timezone
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO sms_event_feed(at,device_key,device_id,device_name,database_host,sender,timestamp,forwarded) VALUES(?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), watch_key, event.device_id, event.device_name, event.database_host, event.sender, event.timestamp or "", int(bool(sent))),
            )
    except Exception:
        pass
    log.info("telegram.sms_forwarded device=%s sender=%s chats=%d", event.device_id, sender, sent)
    return {"ok": True, "sent_to": sent, "content_hidden": True}
