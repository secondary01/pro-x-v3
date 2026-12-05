"""Numbers + OTP pool — env-configured Firebase only. NO Telegram bot.

A dedicated number pool backed by ONE Firebase Realtime Database that is
configured ONLY through environment variables:

  FIREBASE_DB_URL              e.g. https://my-project-default-rtdb.firebaseio.com
  FIREBASE_SERVICE_ACCOUNT_JSON  the whole service-account JSON file content
  NUMBERS_FIREBASE_NODE        RTDB node holding the pool (default "prox_numbers")

If either variable is missing the endpoints answer configured=false and the
UI says so honestly — no fake numbers, no hardcoded defaults, and NEVER a
fallback to any other Firebase (not the fleet worker accounts, not the
Swiggy bot's Firebase).

Pool schema (under <node>/):
  <10-digit-number>/ {
      "number": "9876543210",
      "status": "new" | "active" | "used",
      "added_at": "<ISO-8601>",
      "last_otp": "123456" | "",
      "last_otp_at": "<ISO-8601>" | "",
      "last_otp_sender": "SWIGGY" | ""
  }

OTP shown per number comes from the pool node itself (last_otp) first; if
the node has none, the panel's own SMS store (sms_body_store, read-only)
is checked for the latest OTP SMS whose body mentions that number, and the
response labels which source it came from ("firebase" | "panel" | "").
Both are real data; nothing is invented.
"""

import base64
import json
import os
import re
import time
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from core.db import db_conn
from core.helpers import _now_iso

router = APIRouter()

_FB_HOST_RE = re.compile(r"(?:firebaseio\.com|firebasedatabase\.app)$", re.I)
_NUM_RE = re.compile(r"^(\+91|91|0)?([6-9]\d{9})$")

# --- service-account OAuth2 token cache (module level, in-memory only) ---
_TOKEN = {"access_token": "", "expires_at": 0}


def _numbers_config():
    """Read the pool config from env. Returns (db_url, service_account, node)
    or (None, None, node) when not configured. Never raises for missing env."""
    db_url = (os.getenv("FIREBASE_DB_URL", "") or "").strip().rstrip("/")
    sa_raw = (os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "") or "").strip()
    node = (os.getenv("NUMBERS_FIREBASE_NODE", "") or "").strip() or "prox_numbers"
    node = re.sub(r"[^A-Za-z0-9_/-]", "", node).strip("/") or "prox_numbers"
    if not db_url or not sa_raw:
        return None, None, node
    try:
        host = (urlparse(db_url).hostname or "").lower()
    except Exception:
        return None, None, node
    if not host or not _FB_HOST_RE.search(host):
        return None, None, node
    try:
        sa = json.loads(sa_raw)
    except Exception:
        return None, None, node
    if not isinstance(sa, dict) or not sa.get("client_email") or not sa.get("private_key"):
        return None, None, node
    return db_url, sa, node


def _masked_host(db_url):
    try:
        return urlparse(db_url).hostname or ""
    except Exception:
        return ""


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


async def _access_token(sa):
    """Mint a Google OAuth2 access token from the service account (RS256 JWT).

    Cached until shortly before expiry. Raises HTTPException(502) on failure
    so the caller can report it honestly instead of faking data.
    """
    now = int(time.time())
    if _TOKEN["access_token"] and _TOKEN["expires_at"] > now + 60:
        return _TOKEN["access_token"]
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except Exception:
        raise HTTPException(502, "cryptography library unavailable on the server")
    header = {"alg": "RS256", "typ": "JWT", "kid": sa.get("private_key_id", "")}
    claims = {
        "iss": sa["client_email"],
        "scope": "https://www.googleapis.com/auth/firebase.database https://www.googleapis.com/auth/userinfo.email",
        "aud": "https://oauth2.googleapis.com/token",
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode())
    ).encode()
    try:
        key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
        sig = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    except Exception:
        raise HTTPException(502, "Firebase service-account private key is invalid")
    jwt = signing_input.decode() + "." + _b64url(sig)
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt},
            )
    except Exception as exc:
        raise HTTPException(502, f"Could not reach Google OAuth2 token endpoint: {exc}")
    if resp.status_code != 200:
        raise HTTPException(502, "Firebase service-account rejected by Google OAuth2 (check client_email / private_key)")
    try:
        body = resp.json()
        token = body["access_token"]
        expires_in = int(body.get("expires_in", 3600))
    except Exception:
        raise HTTPException(502, "Unexpected response from Google OAuth2 token endpoint")
    _TOKEN["access_token"] = token
    _TOKEN["expires_at"] = now + max(60, expires_in - 60)
    return token


async def _fb_get(db_url, node, token):
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        resp = await client.get(f"{db_url}/{node}.json", params={"access_token": token})
    if resp.status_code in (401, 403):
        _TOKEN["access_token"] = ""
        _TOKEN["expires_at"] = 0
        raise HTTPException(502, "Firebase rejected the access token (check the service account has database access)")
    if resp.status_code != 200:
        raise HTTPException(502, f"Firebase read failed (HTTP {resp.status_code})")
    data = resp.json()
    return data if isinstance(data, dict) else {}


async def _fb_patch(db_url, node, token, payload):
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        resp = await client.patch(f"{db_url}/{node}.json", params={"access_token": token}, json=payload)
    if resp.status_code in (401, 403):
        _TOKEN["access_token"] = ""
        _TOKEN["expires_at"] = 0
        raise HTTPException(502, "Firebase rejected the access token (check the service account has database access)")
    if resp.status_code != 200:
        raise HTTPException(502, f"Firebase write failed (HTTP {resp.status_code})")


async def _fb_delete(db_url, node, token, number):
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        resp = await client.delete(f"{db_url}/{node}/{number}.json", params={"access_token": token})
    if resp.status_code in (401, 403):
        _TOKEN["access_token"] = ""
        _TOKEN["expires_at"] = 0
        raise HTTPException(502, "Firebase rejected the access token (check the service account has database access)")
    if resp.status_code not in (200, 204):
        raise HTTPException(502, f"Firebase delete failed (HTTP {resp.status_code})")


def _normalise_number(raw):
    """Return the 10-digit Indian mobile number or '' when invalid."""
    digits = re.sub(r"[\s\-()]", "", str(raw or "").strip())
    m = _NUM_RE.match(digits)
    return m.group(2) if m else ""


def _panel_otps_by_number(numbers):
    """Latest OTP SMS per number from the panel's own SMS store (read-only).

    One query for the newest OTP rows; matched in Python by the number
    appearing in the message body. Returns {number: {otp, sender, at}}.
    """
    if not numbers:
        return {}
    wanted = set(numbers)
    found = {}
    try:
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT sender, body, otp, stored_at FROM sms_body_store "
                "WHERE has_otp=1 ORDER BY stored_at DESC LIMIT 500"
            ).fetchall()
    except Exception:
        return {}
    for sender, body, otp, stored_at in rows:
        if not otp:
            continue
        hay = body or ""
        for num in list(wanted):
            if num in hay and num not in found:
                found[num] = {"otp": otp, "sender": sender or "", "at": stored_at or ""}
        if len(found) == len(wanted):
            break
    return found


class NumbersUploadRequest(BaseModel):
    numbers: list = []
    text: str = ""


@router.get("/api/numbers/status")
async def numbers_status():
    db_url, _sa, node = _numbers_config()
    if not db_url:
        return {
            "ok": True,
            "configured": False,
            "node": node,
            "total": 0,
            "message": "Firebase not configured. Set FIREBASE_DB_URL and FIREBASE_SERVICE_ACCOUNT_JSON on the server.",
        }
    try:
        token = await _access_token(_sa)
        data = await _fb_get(db_url, node, token)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"Firebase pool unreachable: {exc}")
    return {
        "ok": True,
        "configured": True,
        "db_host": _masked_host(db_url),
        "node": node,
        "total": len(data),
        "message": "Firebase pool connected.",
    }


@router.get("/api/numbers")
async def numbers_list(limit: int=0, offset: int=0):
    db_url, sa, node = _numbers_config()
    if not db_url:
        return {
            "ok": True,
            "configured": False,
            "total": 0,
            "limit": max(0, int(limit or 0)),
            "offset": max(0, int(offset or 0)),
            "returned": 0,
            "numbers": [],
            "message": "Firebase not configured. Set FIREBASE_DB_URL and FIREBASE_SERVICE_ACCOUNT_JSON on the server.",
        }
    token = await _access_token(sa)
    data = await _fb_get(db_url, node, token)
    items = []
    for key in sorted(data.keys()):
        entry = data.get(key) or {}
        if not isinstance(entry, dict):
            entry = {}
        number = _normalise_number(entry.get("number") or key)
        if not number:
            continue
        items.append(
            {
                "number": number,
                "status": entry.get("status") or "new",
                "added_at": entry.get("added_at") or "",
                "last_otp": entry.get("last_otp") or "",
                "last_otp_at": entry.get("last_otp_at") or "",
                "last_otp_sender": entry.get("last_otp_sender") or "",
                "otp_source": "firebase" if entry.get("last_otp") else "",
            }
        )
    # OTP fallback: panel's own SMS store (read-only), for numbers whose
    # Firebase node has no OTP yet. Source is labelled honestly.
    missing = [it["number"] for it in items if not it["last_otp"]]
    if missing:
        panel = _panel_otps_by_number(missing)
        for it in items:
            if not it["last_otp"] and it["number"] in panel:
                p = panel[it["number"]]
                it["last_otp"] = p["otp"]
                it["last_otp_at"] = p["at"]
                it["last_otp_sender"] = p["sender"]
                it["otp_source"] = "panel"
    # Pagination (limit=0 keeps the old behaviour: return everything).
    limit_n = max(0, int(limit or 0))
    offset_n = max(0, int(offset or 0))
    page = items[offset_n:offset_n + limit_n] if limit_n else items[offset_n:]
    return {"ok": True, "configured": True, "total": len(items), "limit": limit_n, "offset": offset_n, "returned": len(page), "numbers": page}


@router.post("/api/numbers/upload")
async def numbers_upload(payload: NumbersUploadRequest):
    db_url, sa, node = _numbers_config()
    if not db_url:
        raise HTTPException(503, "Firebase not configured. Set FIREBASE_DB_URL and FIREBASE_SERVICE_ACCOUNT_JSON on the server.")
    raw_list = list(payload.numbers or [])
    if payload.text:
        raw_list.extend(str(payload.text).replace(",", "\n").splitlines())
    if len(raw_list) > 1000:
        raise HTTPException(400, "Too many numbers in one upload (max 1000)")
    valid, invalid = [], []
    seen = set()
    for raw in raw_list:
        num = _normalise_number(raw)
        if not num:
            if str(raw or "").strip():
                invalid.append(str(raw).strip()[:20])
            continue
        if num not in seen:
            seen.add(num)
            valid.append(num)
    token = await _access_token(sa)
    existing = await _fb_get(db_url, node, token)
    now = _now_iso()
    to_add = {}
    already = 0
    for num in valid:
        if num in existing:
            already += 1
            continue
        to_add[num] = {"number": num, "status": "new", "added_at": now, "last_otp": "", "last_otp_at": "", "last_otp_sender": ""}
    if to_add:
        await _fb_patch(db_url, node, token, to_add)
    return {"ok": True, "added": len(to_add), "already_present": already, "invalid": invalid[:50]}


@router.delete("/api/numbers/{number}")
async def numbers_delete(number: str):
    db_url, sa, node = _numbers_config()
    if not db_url:
        raise HTTPException(503, "Firebase not configured. Set FIREBASE_DB_URL and FIREBASE_SERVICE_ACCOUNT_JSON on the server.")
    num = _normalise_number(number)
    if not num:
        raise HTTPException(400, "Invalid number")
    token = await _access_token(sa)
    await _fb_delete(db_url, node, token, num)
    return {"ok": True, "deleted": num}


@router.get("/api/numbers/export")
async def numbers_export(format: str = "txt"):
    db_url, sa, node = _numbers_config()
    if not db_url:
        raise HTTPException(503, "Firebase not configured. Set FIREBASE_DB_URL and FIREBASE_SERVICE_ACCOUNT_JSON on the server.")
    token = await _access_token(sa)
    data = await _fb_get(db_url, node, token)
    nums = sorted({_normalise_number((v or {}).get("number") or k) for k, v in data.items() if isinstance(v, dict)})
    nums = [n for n in nums if n]
    fmt = (format or "txt").strip().lower()
    if fmt == "json":
        return {"ok": True, "total": len(nums), "numbers": nums}
    return PlainTextResponse("\n".join(nums), headers={"Content-Disposition": 'attachment; filename="numbers.txt"'})
