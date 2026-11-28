"""Pydantic Schemas & Input Validators for PRO X API."""
from __future__ import annotations
import re
from pydantic import BaseModel, Field
try:
    from pydantic import field_validator
except ImportError:
    from pydantic import validator as _pyd_validator
    def field_validator(*fields, **kwargs):
        return _pyd_validator(*fields, allow_reuse=True)


class CheckRequest(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    number: str = Field(min_length=10, max_length=20)

    @field_validator("service")
    @classmethod
    def clean_service(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9_. -]+", value):
            raise ValueError("Service contains unsupported characters")
        return value

    @field_validator("number")
    @classmethod
    def clean_number(cls, value: str) -> str:
        digits = re.sub(r"\D", "", value)
        if len(digits) < 10 or len(digits) > 15:
            raise ValueError("Enter a valid phone number (10–15 digits)")
        return digits


class FirebaseAccountRegistration(BaseModel):
    database_url: str = Field(min_length=8, max_length=220)
    auth_key: str = Field(min_length=1, max_length=4096)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith("https://") or not re.search(r"(?:firebaseio\.com|firebasedatabase\.app)$", value.split("/")[2], re.I):
            raise ValueError("Enter a valid HTTPS Firebase Realtime Database URL")
        return value


class FirebaseAccountsSync(BaseModel):
    accounts: list[FirebaseAccountRegistration] = Field(default_factory=list)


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


class DeviceTagRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    tag: str = Field(default="", max_length=40)


class DeviceWatchToggleRequest(BaseModel):
    device_key: str = Field(min_length=1, max_length=360)
    enabled: bool = True


class BulkCheckRequest(BaseModel):
    service: str = Field(min_length=1, max_length=80)
    numbers: list[str] = Field()

    @field_validator("service")
    @classmethod
    def clean_service(cls, value: str) -> str:
        return CheckRequest.clean_service(value)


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
    sim_slot: int = Field(default=0, ge=0, le=2)
    verified_by: str = Field(default="PING_SMS", max_length=120)


class VerifiedNumbersSyncRequest(BaseModel):
    items: list[VerifiedNumberItem] = Field(default_factory=list)


class PingBroadcastRequest(BaseModel):
    receiver_number: str = Field(min_length=10, max_length=20)
    sim_mode: str = Field(default="both", max_length=20)
    only_unknown_numbers: bool = True
    only_online: bool = True
    device_keys: list[str] = Field(default_factory=list)

    @field_validator("receiver_number")
    @classmethod
    def clean_receiver(cls, value: str) -> str:
        digits = re.sub(r"\D", "", str(value or ""))
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        elif len(digits) == 11 and digits.startswith("0"):
            digits = digits[1:]
        if not re.fullmatch(r"[6-9]\d{9}", digits):
            raise ValueError("Enter a valid 10-digit Indian receiver mobile number")
        return digits
