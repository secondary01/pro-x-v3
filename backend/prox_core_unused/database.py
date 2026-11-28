"""SQLite WAL Connection Factory, Schema Migrations & Audit Logger."""
from __future__ import annotations
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from config import DB_PATH

log = logging.getLogger("prox.database")

_DB_SCHEMA_READY = False
_DB_SCHEMA_LOCK = threading.Lock()


class ClosingSQLiteConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def ensure_db_schema(conn: sqlite3.Connection) -> None:
    global _DB_SCHEMA_READY
    if _DB_SCHEMA_READY:
        return
    with _DB_SCHEMA_LOCK:
        if _DB_SCHEMA_READY:
            return
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE IF NOT EXISTS check_cache (service TEXT NOT NULL, number TEXT NOT NULL, verdict TEXT NOT NULL, operator TEXT, is_registered INTEGER, in_database INTEGER, checked_at TEXT NOT NULL, PRIMARY KEY(service, number))")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_accounts (host TEXT PRIMARY KEY, database_url TEXT NOT NULL, encrypted_auth BLOB NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_sms_seen (fingerprint TEXT PRIMARY KEY, first_seen_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_sms_deliveries (fingerprint TEXT NOT NULL, chat_id TEXT NOT NULL, delivered_at TEXT NOT NULL, PRIMARY KEY(fingerprint,chat_id))")
        conn.execute("CREATE TABLE IF NOT EXISTS firebase_device_baselines (device_key TEXT PRIMARY KEY, established_at TEXT NOT NULL, last_key TEXT)")
        conn.execute("CREATE TABLE IF NOT EXISTS audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '')")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at)")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_providers (sender TEXT PRIMARY KEY, selected INTEGER NOT NULL DEFAULT 0)")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_provider_state (id INTEGER PRIMARY KEY CHECK(id=1), all_selected INTEGER NOT NULL DEFAULT 0)")
        conn.execute("INSERT OR IGNORE INTO telegram_provider_state(id,all_selected) VALUES(1,0)")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_device_favorites (chat_id TEXT NOT NULL, device_key TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(chat_id,device_key))")
        conn.execute("CREATE TABLE IF NOT EXISTS telegram_device_watches (device_key TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS website_device_favorites (device_id TEXT PRIMARY KEY, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS device_aliases (device_key TEXT PRIMARY KEY, alias TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS device_notes (device_key TEXT PRIMARY KEY, note TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS device_tags (device_key TEXT PRIMARY KEY, tag TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS sms_event_feed (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, device_key TEXT NOT NULL, device_id TEXT NOT NULL, device_name TEXT NOT NULL, database_host TEXT NOT NULL, sender TEXT NOT NULL, timestamp TEXT NOT NULL, forwarded INTEGER NOT NULL DEFAULT 0)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sms_feed_at ON sms_event_feed(at)")
        conn.execute("CREATE TABLE IF NOT EXISTS check_presets (name TEXT PRIMARY KEY, services_json TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS system_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS verified_device_numbers (device_key TEXT NOT NULL, device_id TEXT NOT NULL, host TEXT NOT NULL, phone TEXT NOT NULL, sim_slot INTEGER NOT NULL DEFAULT 0, verified_by TEXT NOT NULL DEFAULT 'PING_SMS', updated_at TEXT NOT NULL, PRIMARY KEY(device_key, sim_slot))")
        conn.execute("CREATE TABLE IF NOT EXISTS verified_ping_dispatched (device_key TEXT NOT NULL, sim_slot INTEGER NOT NULL, dispatched_at TEXT NOT NULL, PRIMARY KEY(device_key, sim_slot))")
        _DB_SCHEMA_READY = True


def get_db_connection(custom_db_path: str | None = None) -> sqlite3.Connection:
    target = custom_db_path or DB_PATH
    Path(target).resolve().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=15, factory=ClosingSQLiteConnection)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    ensure_db_schema(conn)
    return conn


def write_audit_event(action: str, detail: str = "", actor: str = "dashboard", custom_db_path: str | None = None) -> None:
    try:
        with get_db_connection(custom_db_path) as conn:
            conn.execute(
                "INSERT INTO audit_log(at,actor,action,detail) VALUES(?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), actor[:80], action[:100], detail[:1000]),
            )
    except Exception as exc:
        log.warning("audit_write_failed action=%s error=%s", action, type(exc).__name__)
