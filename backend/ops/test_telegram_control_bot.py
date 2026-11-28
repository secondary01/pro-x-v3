import ast
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]  # CLEAN COPY: backend/ (was flat dir)
BOT_SOURCE = ROOT / "telegram_control.py"

class TelegramBotSourceTests(unittest.TestCase):
    def test_command_surface_and_safety(self):
        source = BOT_SOURCE.read_text(encoding="utf-8")
        ast.parse(source)
        for token in ["/services", "/check", "/autocheck", "/devices", "/search",
                      "/favorites", "/watch", "/unwatch", "/firebase_add",
                      "/firebase_remove", "/providers", "/cache_clear", "/audit"]:
            self.assertIn(token, source)
        self.assertIn("sender/time only", source)
        backend_source = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("Message content: hidden in Telegram notification", backend_source)
        self.assertNotIn('f"Message: {event.body}"', backend_source)

    def test_device_parsers(self):
        import sys
        sys.path.insert(0, str(ROOT))
        import telegram_control_bot as bot
        self.assertEqual(bot._phone("+91 98765 43210"), "9876543210")
        self.assertEqual(bot._device_phone({"mobNo": "9876543210"}), "9876543210")
        self.assertEqual(bot._device_name({"model": "Pixel"}, "id1"), "Pixel")
        self.assertTrue(bot._is_online({"status": "online"}))
        self.assertFalse(bot._is_online({"status": "offline"}))

    def test_database_tables_and_encrypted_account_sync(self):
        import sys
        sys.path.insert(0, str(ROOT))
        import app as backend
        with backend.db_conn() as conn:
            conn.execute("SELECT 1")
        with backend.db_conn() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("telegram_device_favorites", tables)
        self.assertIn("telegram_device_watches", tables)
        self.assertIn("website_device_favorites", tables)

        favorites = backend.WebsiteFavoritesSync(device_ids=["device-1", "device-2", "device-1"])
        favorite_result = asyncio.run(backend.sync_website_favorites(favorites))
        self.assertEqual(favorite_result["synced"], 2)
        with backend.db_conn() as conn:
            favorite_count = conn.execute("SELECT COUNT(*) FROM website_device_favorites").fetchone()[0]
        self.assertEqual(favorite_count, 2)

        payload = backend.FirebaseAccountsSync(accounts=[
            backend.FirebaseAccountRegistration(
                database_url="https://example-checker.firebaseio.com",
                auth_key="test-auth-secret"
            )
        ])
        result = asyncio.run(backend.sync_firebase_accounts(payload))
        self.assertEqual(result["synced"], 1)
        with backend.db_conn() as conn:
            row = conn.execute("SELECT encrypted_auth FROM firebase_accounts WHERE host=?",
                               ("example-checker.firebaseio.com",)).fetchone()
        self.assertIsNotNone(row)
        self.assertNotIn(b"test-auth-secret", bytes(row[0]))

        empty = backend.FirebaseAccountsSync(accounts=[])
        result = asyncio.run(backend.sync_firebase_accounts(empty))
        self.assertEqual(result["synced"], 0)
        with backend.db_conn() as conn:
            count = conn.execute("SELECT COUNT(*) FROM firebase_accounts").fetchone()[0]
        self.assertEqual(count, 0)

        # Exercise the same Firebase node discovery used by the website Auto Check view.
        with backend.db_conn() as conn:
            encrypted = backend._fernet().encrypt(b"inventory-auth")
            conn.execute(
                "INSERT INTO firebase_accounts(host,database_url,encrypted_auth,updated_at) VALUES(?,?,?,?)",
                ("inventory-test.firebaseio.com", "https://inventory-test.firebaseio.com", encrypted, "now")
            )
        import telegram_control_bot as bot
        class FakeResponse:
            def __init__(self, status, data): self.status_code, self._data = status, data
            def json(self): return self._data
        class FakeClient:
            def __init__(self, *args, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def get(self, url, **kwargs):
                if url.endswith("/clients.json"):
                    return FakeResponse(200, {
                        "device-A": {"name":"Test Phone","mobNo":"+91 98765 43210","status":"online","model":"Galaxy"}
                    })
                return FakeResponse(404, None)
        original_client = bot.httpx.AsyncClient
        bot.httpx.AsyncClient = FakeClient
        try:
            instance = bot.TelegramControlBot(backend)
            devices, scanned, errors = asyncio.run(instance._inventory())
        finally:
            bot.httpx.AsyncClient = original_client
        self.assertEqual(scanned, 1)
        self.assertEqual(errors, 0)
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0]["id"], "device-A")
        self.assertEqual(devices[0]["phone"], "9876543210")
        self.assertTrue(devices[0]["online"])
        self.assertEqual(devices[0]["model"], "Galaxy")

        # Telegram notification content must remain metadata-only.
        with backend.db_conn() as conn:
            conn.execute("INSERT OR REPLACE INTO telegram_providers(sender,selected) VALUES(?,1)", ("TEST-SENDER",))
        sent_messages = []
        async def fake_send(message, max_retries=4, dedupe_fingerprint=None):
            sent_messages.append(message)
            return 1
        original_send = backend._telegram_send
        backend._telegram_send = fake_send
        try:
            result = asyncio.run(backend._server_forward_sms(
                "inventory-test.firebaseio.com:device-A",
                {"sender":"TEST-SENDER","body":"Your verification code is 739184","timestamp":"now"}
            ))
        finally:
            backend._telegram_send = original_send
        self.assertTrue(result.get("content_hidden"))
        self.assertEqual(len(sent_messages), 1)
        self.assertNotIn("739184", sent_messages[0])
        self.assertNotIn("verification code", sent_messages[0])
        self.assertIn("TEST-SENDER", sent_messages[0])


    def test_persistent_per_chat_delivery_retry(self):
        import sys
        sys.path.insert(0, str(ROOT))
        import app as backend
        backend._telegram_settings_cache = ("test-token", ["chat-A", "chat-B"], [])
        with backend.db_conn() as conn:
            conn.execute("DELETE FROM firebase_sms_deliveries WHERE fingerprint=?",
                         ("persistent-test-fingerprint",))
            conn.execute("DELETE FROM firebase_sms_seen WHERE fingerprint=?",
                         ("persistent-test-fingerprint",))
        sent = []
        fail_b = {"value": True}

        class FakeResponse:
            status_code = 200
            def __init__(self, ok): self._ok = ok
            def json(self): return {"ok": self._ok}

        class FakeClient:
            def __init__(self, *args, **kwargs): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def post(self, url, json):
                chat = json["chat_id"]
                sent.append(chat)
                if chat == "chat-B" and fail_b["value"]:
                    return FakeResponse(False)
                return FakeResponse(True)

        original_client = backend.httpx.AsyncClient
        backend.httpx.AsyncClient = FakeClient
        try:
            with self.assertRaises(backend.HTTPException):
                asyncio.run(backend._telegram_send("safe event metadata", max_retries=1,
                                                   dedupe_fingerprint="persistent-test-fingerprint"))
            fail_b["value"] = False
            delivered = asyncio.run(backend._telegram_send("safe event metadata", max_retries=1,
                                                           dedupe_fingerprint="persistent-test-fingerprint"))
        finally:
            backend.httpx.AsyncClient = original_client
            backend._telegram_settings_cache = None

        self.assertEqual(sent, ["chat-A", "chat-B", "chat-B"])
        self.assertEqual(delivered, 1)
        with backend.db_conn() as conn:
            rows = conn.execute(
                "SELECT chat_id FROM firebase_sms_deliveries WHERE fingerprint=? ORDER BY chat_id",
                ("persistent-test-fingerprint",)
            ).fetchall()
            seen = conn.execute(
                "SELECT 1 FROM firebase_sms_seen WHERE fingerprint=?",
                ("persistent-test-fingerprint",)
            ).fetchone()
        self.assertEqual([r[0] for r in rows], ["chat-A", "chat-B"])
        self.assertIsNotNone(seen)

    def test_environment_sender_filter_is_honored(self):
        import sys
        sys.path.insert(0, str(ROOT))
        import app as backend
        backend._telegram_settings_cache = ("test-token", ["chat-A"], ["Allowed-Sender"])
        try:
            self.assertTrue(backend._telegram_provider_allowed("allowed-sender"))
            self.assertFalse(backend._telegram_provider_allowed("Other-Sender"))
        finally:
            backend._telegram_settings_cache = None

    def test_device_callbacks_resolve_by_stable_key_after_reorder(self):
        import sys
        sys.path.insert(0, str(ROOT))
        import telegram_control_bot as bot
        import hashlib
        backend = object()
        instance = bot.TelegramControlBot(backend)
        device_a = {"device_key":"host-a:device-1","id":"device-1"}
        device_b = {"device_key":"host-a:device-2","id":"device-2"}
        token = hashlib.sha256(device_a["device_key"].encode()).hexdigest()[:16]
        instance.device_token_map["chat"] = {token: device_a["device_key"]}

        async def reordered_inventory():
            return [device_b, device_a], 1, 0
        instance._inventory = reordered_inventory
        selected = asyncio.run(instance._selected_device("chat", token))
        self.assertEqual(selected["device_key"], "host-a:device-1")


    def test_provider_toggle_keeps_global_mode_and_current_page(self):
        import sys
        from types import SimpleNamespace
        sys.path.insert(0, str(ROOT))
        import telegram_control_bot as bot

        class Selection:
            def __init__(self, senders, all_providers):
                self.senders = senders
                self.all_providers = all_providers

        class FakeBackend:
            ProviderSelection = Selection
            def __init__(self):
                self.items = [{"sender":f"sender-{i}","selected":False} for i in range(25)]
                self.saved = None
            async def get_telegram_providers(self):
                return {"providers":self.items,"all_providers":True}
            async def save_telegram_providers(self, payload):
                self.saved = payload
                for item in self.items:
                    item["selected"] = item["sender"] in payload.senders
                return {"ok":True,"all_providers":payload.all_providers}

        backend = FakeBackend()
        instance = bot.TelegramControlBot(backend)
        instance.provider_results["chat"] = backend.items
        instance.provider_offsets["chat"] = 10
        async def fake_send(*args, **kwargs): pass
        instance._send = fake_send
        asyncio.run(instance._toggle_provider("chat", 0))
        self.assertTrue(backend.saved.all_providers)
        self.assertIn("sender-10", backend.saved.senders)
        self.assertEqual(instance.provider_offsets["chat"], 10)

if __name__ == "__main__":
    unittest.main()
