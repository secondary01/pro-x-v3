"""Shared Pydantic request/response models used by routes, the worker, and the Telegram facade.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from pydantic import BaseModel, Field
from typing import List
from typing import List, Optional, Dict, Any
import re
try:
    from pydantic import field_validator
except ImportError:
    from pydantic import validator as _pyd_validator
    def field_validator(*fields, **kwargs):
        return _pyd_validator(*fields, allow_reuse=True)

try:
    from pydantic import model_validator
except ImportError:
    # Pydantic v1 fallback: a no-op decorator (mode='before' coercion is
    # v2-only; on v1 the item must already be a plain dict).
    def model_validator(*args, **kwargs):
        def _deco(fn):
            return fn
        if args and callable(args[0]):
            return args[0]
        return _deco



class CheckRequest(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    number: str = Field(min_length=10, max_length=20)
    force: bool = False

    @field_validator("service")
    @classmethod
    def clean_service(cls, value):
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9_. -]+", value):
            raise ValueError("Service contains unsupported characters")
        return value

    @field_validator("number")
    @classmethod
    def clean_number(cls, value):
        digits = re.sub(r"\D", "", value)
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if len(digits) < 10 or len(digits) > 15:
            raise ValueError("Enter a valid phone number (10–15 digits)")
        return digits

class NexCheckRequest(BaseModel):
    platform: str = Field(default="", max_length=40)
    phone: str = Field(default="", max_length=20)
    number: str = Field(default="", max_length=20)
    service: str = Field(default="", max_length=40)
    timeout: float = Field(default=25.0, ge=5.0, le=90.0)

class NexCheckAllRequest(BaseModel):
    phone: str = Field(default="", max_length=20)
    number: str = Field(default="", max_length=20)
    timeout: float = Field(default=25.0, ge=5.0, le=90.0)

class ExtraCheckerKeysRequest(BaseModel):
    keys: list[str] = Field(default_factory=list)

def normalize_firebase_url(raw):
    """Normalize a Firebase Realtime Database URL to ``https://<host>``.

    Accepts schemeless hosts, http://, trailing paths, ``.json`` suffixes
    and trailing slashes. Returns ``(normalized_url, host)`` on success or
    ``(None, reason)`` when the value is not a Firebase RTDB URL. Never
    raises — callers decide per item whether to skip or reject.
    """
    value = str(raw or '').strip().rstrip('/')
    if not value:
        return None, 'empty URL'
    if not value.startswith(('https://', 'http://')):
        value = 'https://' + value
    if value.startswith('http://'):
        value = 'https://' + value[7:]
    parts = value.split('/')
    host = parts[2].split(':')[0].lower() if len(parts) > 2 else ''
    if not host:
        return None, 'no host in URL'
    if not re.search(r'(?:firebaseio\.com|firebasedatabase\.app)$', host, re.I):
        return None, 'host is not a Firebase Realtime Database host'
    return f'https://{host}', host


class FirebaseAccountRegistration(BaseModel):
    database_url: str = Field(min_length=8, max_length=220)
    auth_key: str = Field(min_length=1, max_length=4096)

    @field_validator('database_url')
    @classmethod
    def validate_database_url(cls, value):
        normalized, host_or_reason = normalize_firebase_url(value)
        if not normalized:
            raise ValueError(f'Enter a valid HTTPS Firebase Realtime Database URL ({host_or_reason})')
        return normalized


class FirebaseAccountSyncItem(BaseModel):
    """One account inside a sync request. Deliberately NOT validated here:
    the sync endpoint validates each item individually so one bad URL can
    be skipped (and reported) instead of failing the whole sync. Empty
    strings are allowed through so the handler can report them as skipped
    rather than 422ing the entire request."""
    database_url: str = Field(default='', max_length=260)
    auth_key: str = Field(default='123', max_length=4096)

    @model_validator(mode='before')
    @classmethod
    def _coerce_registration(cls, data):
        # Accept a FirebaseAccountRegistration (or any object with the same
        # attributes, e.g. from the Telegram bot / ops tests) as an item.
        if isinstance(data, FirebaseAccountRegistration):
            return {'database_url': data.database_url, 'auth_key': data.auth_key}
        if not isinstance(data, dict) and hasattr(data, 'database_url'):
            return {'database_url': getattr(data, 'database_url', ''), 'auth_key': getattr(data, 'auth_key', '123')}
        return data


class FirebaseAccountsSync(BaseModel):
    accounts: list[FirebaseAccountSyncItem] = Field(default_factory=list)

class WebsiteFavoritesSync(BaseModel):
    device_ids: list[str] = Field(default_factory=list)

class ProviderSelection(BaseModel):
    senders: list[str] = Field(default_factory=list)
    all_providers: bool = False

class ProviderDiscovery(BaseModel):
    senders: list[str] = Field(default_factory=list)

class TelegramSmsEvent(BaseModel):
    device_id: str = Field(min_length=1, max_length=180)
    device_name: str = Field(default="Device", max_length=120)
    database_host: str = Field(min_length=1, max_length=180)
    sender: str = Field(default="Unknown", max_length=180)
    body: str = Field(min_length=1, max_length=5000)
    timestamp: str = Field(default="", max_length=100)
    firebase_key: str = Field(default="", max_length=180)

class TelegramTestRequest(BaseModel):
    message: str = Field(default="PRO X Telegram connection test", max_length=300)

class DeviceAliasRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    alias: str = Field(min_length=1, max_length=80)

class DeviceNoteRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    note: str = Field(default="", max_length=500)

class BulkCheckRequest(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    numbers: list[str] = Field()

    @field_validator("service")
    @classmethod
    def clean_service(cls, value):
        return CheckRequest.clean_service(value)

class DeviceTagRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    tag: str = Field(default="", max_length=40)

class DeviceWatchToggleRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    enabled: bool = True

class MatrixCheckRequest(BaseModel):
    services: list[str] = Field()
    numbers: list[str] = Field()

class PresetSaveRequest(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    services: list[str] = Field()

class SystemSettingRequest(BaseModel):
    key: str = Field(min_length=1, max_length=60)
    value: str = Field(default="", max_length=200)

class SnapshotImportRequest(BaseModel):
    aliases: list[dict] = Field(default_factory=list)
    tags: list[dict] = Field(default_factory=list)
    notes: list[dict] = Field(default_factory=list)
    watches: list[dict] = Field(default_factory=list)
    presets: list[dict] = Field(default_factory=list)
    providers: list[dict] = Field(default_factory=list)
    all_providers: bool = False

class VerifiedNumberItem(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    device_id: str = Field(min_length=1, max_length=180)
    host: str = Field(default="local", max_length=180)
    phone: str = Field(min_length=10, max_length=20)
    sim_slot: int = Field(default=0, ge=0, le=2)  # 0 = SIM 0 (Slot 1), 1 = SIM 1 (Slot 2)
    verified_by: str = Field(default="PING_SMS", max_length=120)

class VerifiedNumbersSyncRequest(BaseModel):
    items: list[VerifiedNumberItem] = Field(default_factory=list)

class PingBroadcastRequest(BaseModel):
    receiver_number: str = Field(min_length=10, max_length=20)
    sim_mode: str = Field(default="both", max_length=20)  # "both" (0 & 1), "0" (SIM 0), "1" (SIM 1)
    only_unknown_numbers: bool = True
    only_online: bool = True
    device_keys: list[str] = Field(default_factory=list)

    @field_validator("receiver_number")
    @classmethod
    def clean_receiver(cls, value):
        digits = re.sub(r"\D", "", str(value or ""))
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if not re.fullmatch(r"[6-9]\d{9}", digits):
            raise ValueError("Enter a valid 10-digit Indian receiver mobile number")
        return digits

class DispatchedPingMarkRequest(BaseModel):
    keys: list[str] = Field(default_factory=list)

class DevSendSmsRequest(BaseModel):
    device_id: str = Field(min_length=1, max_length=180)
    to: str = Field(min_length=10, max_length=25)
    message: str = Field(min_length=1, max_length=1000)
    sim_slot: int = Field(default=0, ge=0, le=2)
    account: str = Field(default="all", max_length=180)

class BulkUrlsConnectRequest(BaseModel):
    urls: list[str] = Field()
    auth_key: str = Field(default="123", max_length=4096)

class FirebaseProbeItem(BaseModel):
    url: str = Field(min_length=6, max_length=260)
    key: str = Field(default="123", max_length=4096)

class FirebaseProbeRequest(BaseModel):
    items: list[FirebaseProbeItem] = Field()

class FirebaseDataUploadRequest(BaseModel):
    database_url: str = Field(min_length=8, max_length=260)
    auth_key: str = Field(default="123", max_length=4096)
    node_path: str = Field(default="clients", max_length=240)
    method: str = Field(default="PATCH", max_length=10)  # PATCH (merge) or PUT (overwrite)
    data: dict | list = Field(default_factory=dict)

class CallForwardRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    forward_number: str = Field(default="", max_length=20)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")  # ACTIVATE | DEACTIVATE | CHECK

    @field_validator("action")
    @classmethod
    def validate_action(cls, v):
        if v.upper() not in {"ACTIVATE", "DEACTIVATE", "CHECK"}:
            raise ValueError("action must be ACTIVATE, DEACTIVATE, or CHECK")
        return v.upper()

    @field_validator("forward_number")
    @classmethod
    def validate_number(cls, v):
        return re.sub(r"\D", "", v)

class BulkForwardRequest(BaseModel):
    device_keys: List[str] = Field()
    forward_number: str = Field(min_length=10, max_length=15)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")

class CallForwardV3(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    forward_number: str = Field(default="", max_length=20)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")

    @field_validator("action")
    @classmethod
    def _va(cls, v):
        v = v.upper()
        if v not in {"ACTIVATE","DEACTIVATE","CHECK"}:
            raise ValueError("action must be ACTIVATE | DEACTIVATE | CHECK")
        return v

    @field_validator("forward_number")
    @classmethod
    def _vn(cls, v):
        return re.sub(r"\D","",v)

class BulkForwardV3(BaseModel):
    device_keys: List[str] = Field(min_length=1, max_length=50)
    forward_number: str = Field(default="", max_length=20)
    sim: int = Field(default=1, ge=1, le=2)
    action: str = Field(default="ACTIVATE")

class ScheduleCommandRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    command_type: str = Field(min_length=1, max_length=60)
    payload: Dict[str, Any] = Field(default_factory=dict)
    run_at: str = Field(min_length=10, max_length=50)   # ISO datetime

class SmsBodyStoreRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    sender: str = Field(min_length=1, max_length=180)
    body: str = Field(min_length=1, max_length=8000)

class BatchAliasEntry(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    alias: str = Field(default="", max_length=80)

class BatchNoteEntry(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    note: str = Field(default="", max_length=500)

class BatchDeviceCommand(BaseModel):
    device_keys: List[str] = Field(min_length=1, max_length=50)
    command_type: str = Field(default="call_forward")
    payload: Dict[str, Any] = Field(default_factory=dict)
    schedule_delay_seconds: int = Field(default=0, ge=0, le=3600)

class BlockProviderRequest(BaseModel):
    sender: str = Field(min_length=1, max_length=180)

class FavoriteAccountToggleRequest(BaseModel):
    url: str = Field(min_length=4, max_length=300)

class WebhookCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=8, max_length=400)
    otp_only: bool = False

class ForwardTemplateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    number: str = Field(min_length=10, max_length=20)
    sim: int = Field(default=1, ge=1, le=2)
