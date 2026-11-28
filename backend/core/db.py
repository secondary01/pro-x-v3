"""SQLite setup: connection factory, schema, v3 tables, and helpers.

Split from backend/app.py (see SPLIT_PLAN.md). Behaviour identical to the
monolith: same routes, same order, same responses.
"""

from pathlib import Path
import os
import sqlite3
import threading


DB_PATH = os.getenv("CHECKER_DB_PATH", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "checker_cache.db"))

class ClosingSQLiteConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()

_DB_SCHEMA_READY = False

_DB_SCHEMA_LOCK = threading.Lock()

def _ensure_db_schema(conn):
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
        baseline_cols = {r[1] for r in conn.execute("PRAGMA table_info(firebase_device_baselines)")}
        if "last_key" not in baseline_cols:
            conn.execute("ALTER TABLE firebase_device_baselines ADD COLUMN last_key TEXT")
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

def db_conn():
    Path(DB_PATH).resolve().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15, factory=ClosingSQLiteConnection)
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-32000")
    _ensure_db_schema(conn)
    return conn

VERIFIED_JSON_PATH = Path(DB_PATH).resolve().parent / "verified_numbers.json"

ACCOUNTS_BACKUP_JSON_PATH = Path(DB_PATH).resolve().parent / "firebase_accounts_backup.json"

def _ensure_v3_tables():
    """Create V3-specific tables if they don't exist yet."""
    with db_conn() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS call_forward_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_key TEXT NOT NULL,
            action TEXT NOT NULL,
            forward_number TEXT NOT NULL DEFAULT '',
            sim INTEGER NOT NULL DEFAULT 1,
            issued_at TEXT NOT NULL,
            executed_at TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            result TEXT DEFAULT ''
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS call_log_cache (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_key TEXT NOT NULL,
            number TEXT NOT NULL,
            call_type TEXT NOT NULL,
            duration INTEGER NOT NULL DEFAULT 0,
            call_time INTEGER NOT NULL DEFAULT 0,
            contact_name TEXT DEFAULT '',
            cached_at TEXT NOT NULL,
            UNIQUE(device_key, number, call_time)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sim_info_cache (
            device_key TEXT PRIMARY KEY,
            sim1 TEXT DEFAULT '',
            sim2 TEXT DEFAULT '',
            sim1_carrier TEXT DEFAULT '',
            sim2_carrier TEXT DEFAULT '',
            dual_sim INTEGER DEFAULT 0,
            cached_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS forward_status_cache (
            device_key TEXT PRIMARY KEY,
            status TEXT NOT NULL DEFAULT 'Unknown',
            active INTEGER NOT NULL DEFAULT 0,
            host TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS device_rate_tracking (
            device_key TEXT NOT NULL,
            event_type TEXT NOT NULL,
            event_at TEXT NOT NULL,
            detail TEXT DEFAULT ''
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS scheduled_commands (
            id TEXT PRIMARY KEY,
            device_key TEXT NOT NULL,
            command_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            run_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            result TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS number_check_rate (
            number TEXT NOT NULL,
            service TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            verdict TEXT NOT NULL,
            response_ms INTEGER DEFAULT 0
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS favorite_accounts (
            url_key TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS webhooks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT NOT NULL UNIQUE,
            otp_only INTEGER DEFAULT 0,
            enabled INTEGER DEFAULT 1,
            created_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS forward_templates (
            name TEXT PRIMARY KEY,
            number TEXT NOT NULL,
            sim INTEGER DEFAULT 1,
            updated_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS blocked_providers (
            sender_key TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            blocked_at TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sms_body_store (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            feed_id INTEGER,
            device_key TEXT NOT NULL,
            sender TEXT NOT NULL,
            body TEXT NOT NULL,
            otp TEXT DEFAULT '',
            has_otp INTEGER DEFAULT 0,
            stored_at TEXT NOT NULL
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sms_body_stored ON sms_body_store(stored_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sms_body_otp ON sms_body_store(has_otp)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rate_device ON device_rate_tracking(device_key, event_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sched_status ON scheduled_commands(status, run_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_num_rate ON number_check_rate(number, checked_at DESC)")
