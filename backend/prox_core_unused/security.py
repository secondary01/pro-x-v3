"""Fernet Credential Encryption & Security Helpers."""
from __future__ import annotations
import os
from pathlib import Path
from cryptography.fernet import Fernet
from config import DB_PATH


def get_fernet(db_path: str | None = None) -> Fernet:
    key = os.getenv("PROX_CREDENTIAL_ENCRYPTION_KEY", "").strip()
    target_db = db_path or DB_PATH
    key_path = Path(target_db).resolve().parent / ".prox_credential.key"
    if key:
        try:
            return Fernet(key.encode())
        except Exception as exc:
            raise RuntimeError("PROX_CREDENTIAL_ENCRYPTION_KEY must be a valid Fernet key") from exc
    if not key_path.exists():
        key_path.write_bytes(Fernet.generate_key())
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
    return Fernet(key_path.read_bytes().strip())
