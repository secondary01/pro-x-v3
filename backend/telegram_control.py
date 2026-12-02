"""
PRO X Telegram Control Bot — website-aligned edition.
Single bot, same backend SQLite database, real Firebase device discovery.
The bot reads the same Firebase node families as the website Auto Check view.
Telegram notifications expose sender/time metadata only; message bodies and OTPs are not sent.
"""
from __future__ import annotations

import asyncio
import logging
import hashlib
import os
import re
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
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

log = logging.getLogger("prox.telegram_control")

DEVICE_NODES = [
    "clients", "users", "All_User", "all_users", "devices", "data", "user",
    "accounts", "customers", "userList", "user_list", "deviceList",
    "device_list", "sms", "messages", "members"
]

def _phone(value):
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) < 10:
        return ""
    number = digits[-10:]
    return number if re.fullmatch(r"[6-9]\d{9}", number) and len(set(number)) > 2 else ""

def _device_phone(device):
    if not isinstance(device, dict):
        return ""
    keys = ["mobNo", "phoneNumber", "phone", "mobile", "msisdn", "subId",
            "number", "ph", "contact", "whatsapp"]
    for key in keys:
        number = _phone(device.get(key))
        if number:
            return number
    sims = device.get("sims")
    if isinstance(sims, dict):
        sims = list(sims.values())
    if isinstance(sims, list):
        for sim in sims:
            if isinstance(sim, dict):
                for key in ["phoneNumber", "number", "msisdn", "subId", "phone"]:
                    number = _phone(sim.get(key))
                    if number:
                        return number
            else:
                number = _phone(sim)
                if number:
                    return number
    for key, value in device.items():
        if isinstance(value, str) and re.search(r"phone|mobile|number|msisdn", str(key), re.I):
            number = _phone(value)
            if number:
                return number
    return ""

def _device_name(device, device_id):
    for key in ["name", "deviceName", "model", "device", "device_name",
                "modelName", "model_name", "deviceModel", "brand"]:
        value = device.get(key) if isinstance(device, dict) else None
        if value and str(value).strip().lower() not in {"unknown", "null", "none"}:
            return str(value).strip()[:100]
    return str(device_id)[:32] or "Device"

def _is_online(device):
    value = device.get("status") if isinstance(device, dict) else None
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "online", "1", "yes", "active"}
    if isinstance(value, (int, float)):
        return value != 0
    return bool(value)

def _timestamp(value):
    if value is None or value == "":
        return "Time unavailable"
    if isinstance(value, (int, float)):
        stamp = value / 1000 if value > 1e12 else value
        try:
            return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        except (ValueError, OSError, OverflowError):
            return str(value)[:80]
    return str(value)[:80]

class TelegramControlBot:
    def __init__(self, backend):
        self.backend = backend
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        raw_ids = os.getenv("TELEGRAM_CONTROL_CHAT_IDS", "").strip() or os.getenv("TELEGRAM_CHAT_IDS", "").strip()
        self.allowed = {x.strip() for x in raw_ids.split(",") if x.strip()}
        self.offset = 0
        self.task = None
        self.lock = None
        self.http = None
        self.results = {}
        self.service_results = {}
        self.provider_results = {}
        self.provider_offsets = {}
        self.device_token_map = {}
        self.auto_targets = {}
        self.search_queries = {}
        self.busy = set()
        self.pending_inputs = {}

    @property
    def configured(self):
        return bool(self.token and self.allowed)

    async def start(self):
        if not self.configured:
            log.info("telegram.control_disabled missing_token_or_chat_allowlist=true")
            return
        lock_path = os.getenv("TELEGRAM_CONTROL_LOCK_PATH", "").strip()
        if not lock_path:
            lock_path = str(Path(self.backend.DB_PATH).with_suffix(".telegram-control.lock"))
        Path(lock_path).resolve().parent.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(lock_path)
        try:
            self.lock.acquire(timeout=0)
        except FileLockTimeout:
            log.info("telegram.control_skipped leader=false")
            return
        self.http = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(40, connect=10))
        # This bot uses long polling; remove any stale webhook and publish the command menu.
        await self._api("deleteWebhook", {"drop_pending_updates": False})
        with suppress(Exception):
            await self._api("setMyCommands", {"commands": [
                {"command":"start","description":"Open PRO X control menu"},
                {"command":"menu","description":"Show the main menu"},
                {"command":"help","description":"Show all bot commands"},
                {"command":"services","description":"List checker services"},
                {"command":"check","description":"Manual check: /check SERVICE NUMBER"},
                {"command":"autocheck","description":"Check all online devices"},
                {"command":"devices","description":"List Firebase devices"},
                {"command":"search","description":"Search devices"},
                {"command":"favorites","description":"Show starred devices"},
                {"command":"recent","description":"Recent check results"},
                {"command":"firebase","description":"Firebase account status"},
                {"command":"worker","description":"Firebase worker status"},
                {"command":"providers","description":"Manage sender filters"},
                {"command":"stats","description":"Analytics & check stats"},
                {"command":"watches","description":"List watched devices"},
                {"command":"alias","description":"Set device alias: /alias QUERY NAME"},
                {"command":"note","description":"Set device note: /note QUERY TEXT"},
                {"command":"bulk","description":"Bulk check: /bulk SERVICE N1,N2"},
                {"command":"legend","description":"Open Ultimate Command Hub"},
                {"command":"matrix","description":"Multi-service matrix check"},
                {"command":"feed","description":"Recent SMS event feed"},
                {"command":"ping_discover","description":"Ping devices to find unknown SIM numbers"},
                {"command":"verified","description":"List ping-verified device numbers"},
                {"command":"poll","description":"Trigger Firebase poll now"},
                {"command":"pause","description":"Pause Telegram SMS alerts"},
                {"command":"resume","description":"Resume Telegram SMS alerts"},
                {"command":"presets","description":"Manage service presets"},
                {"command":"online","description":"Show online devices only"},
                {"command":"tag","description":"Tag device: /tag QUERY TAG"},
                {"command":"tags","description":"List all device tags"},
                {"command":"export","description":"Recent checks summary"},
                {"command":"ping","description":"Bot & worker latency check"},
                {"command":"health","description":"Backend health"},
                {"command":"audit","description":"Recent audit log"}
            ]})
        self.task = asyncio.create_task(self._poll_loop(), name="prox-telegram-control")
        log.info("telegram.control_started allowlisted_chats=%d", len(self.allowed))

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        if self.http:
            await self.http.aclose()
            self.http = None
        if self.lock and self.lock.is_locked:
            self.lock.release()

    async def _api(self, method, payload=None):
        response = await self.http.post(
            f"https://api.telegram.org/bot{self.token}/{method}", json=payload or {}
        )
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code != 200 or not data.get("ok"):
            raise RuntimeError(f"Telegram {method} failed (HTTP {response.status_code})")
        return data.get("result")

    async def _send(self, chat_id, text, keyboard=None):
        payload = {"chat_id": chat_id, "text": str(text)[:3900], "disable_web_page_preview": True}
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        await self._api("sendMessage", payload)

    async def _edit(self, chat_id, message_id, text, keyboard=None):
        payload = {"chat_id": chat_id, "message_id": message_id,
                   "text": str(text)[:3900], "disable_web_page_preview": True}
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        await self._api("editMessageText", payload)

    async def _answer(self, callback_id, text=""):
        with suppress(Exception):
            await self._api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:180]})

    def _allowed(self, chat_id):
        return str(chat_id) in self.allowed

    async def _poll_loop(self):
        while True:
            try:
                updates = await self._api("getUpdates", {
                    "offset": self.offset, "timeout": 25,
                    "allowed_updates": ["message", "callback_query"]
                })
                for update in updates or []:
                    self.offset = max(self.offset, int(update.get("update_id", 0)) + 1)
                    try:
                        if update.get("message"):
                            await self._message(update["message"])
                        elif update.get("callback_query"):
                            await self._callback(update["callback_query"])
                    except Exception as exc:
                        log.exception("telegram.control_update_failed error=%s", type(exc).__name__)
                        msg = update.get("message") or (update.get("callback_query") or {}).get("message") or {}
                        cid = str((msg.get("chat") or {}).get("id", ""))
                        if self._allowed(cid):
                            with suppress(Exception):
                                await self._send(cid, f"Action failed: {type(exc).__name__}. Check backend logs.")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("telegram.control_poll_error error=%s", type(exc).__name__)
                await asyncio.sleep(5)

    def _menu(self):
        return [
            [{"text":"👑 Ultimate Hub","callback_data":"legend"},
             {"text":"🟢 Online Only","callback_data":"online"}],
            [{"text":"📡 Ping Find No.","callback_data":"ping_help"},
             {"text":"✅ Verified Nos","callback_data":"verified"}],
            [{"text":"🧮 Matrix Info","callback_data":"matrix_help"},
             {"text":"⚡ Poll Now","callback_data":"poll_now"}],
            [{"text":"📡 SMS Feed","callback_data":"feed"},
             {"text":"🔕 Alert Toggle","callback_data":"toggle_pause"}],
            [{"text":"🔎 Manual Check","callback_data":"manual"},
             {"text":"📡 Auto Check","callback_data":"autodev"}],
            [{"text":"🧩 Services","callback_data":"services"},
             {"text":"📱 Devices","callback_data":"devices"}],
            [{"text":"⭐ Favourites","callback_data":"favorites"},
             {"text":"🔥 Firebase","callback_data":"firebase"}],
            [{"text":"⚙ Worker","callback_data":"worker"},
             {"text":"📨 Providers","callback_data":"providers"}],
            [{"text":"🕘 Recent Checks","callback_data":"recent"},
             {"text":"📊 Cache","callback_data":"cache"}],
            [{"text":"📈 Stats","callback_data":"stats"},
             {"text":"🔔 Watched","callback_data":"watches"}],
            [{"text":"🚫 Blocklist","callback_data":"blocked"},
             {"text":"ℹ Help","callback_data":"help"}],
            [{"text":"🩺 Health","callback_data":"health"},
             {"text":"📋 Audit","callback_data":"audit"}],
            [{"text":"ℹ Help","callback_data":"help"}],
        ]

    async def _message(self, message):
        chat_id = str((message.get("chat") or {}).get("id", ""))
        if not self._allowed(chat_id):
            return
        text = (message.get("text") or "").strip()
        if not text:
            return
        if not text.startswith("/"):
            pending = self.pending_inputs.pop(chat_id, None)
            if pending == "firebase_add":
                await self._firebase_add(chat_id, message, text.split())
            elif pending == "block_provider":
                await self._block_provider(chat_id, [text])
            elif pending == "manual_check":
                await self._manual_check(chat_id, f"/check {text}")
            elif pending == "search_device":
                await self._devices(chat_id, text, 0)
            return
        self.pending_inputs.pop(chat_id, None)
        bits = text.split()
        command = bits[0].split("@")[0].lower()
        args = bits[1:]
        if command in {"/start", "/menu"}:
            await self._send(chat_id, "PRO X • Website Control\nChoose a module:", self._menu())
        elif command in {"/help", "help"}:
            await self._help(chat_id)
        elif command == "/services":
            await self._services(chat_id)
        elif command == "/check":
            await self._manual_check(chat_id, text)
        elif command == "/autocheck":
            await self._auto_check(chat_id, text.partition(" ")[2].strip())
        elif command in {"/devices", "/search"}:
            await self._devices(chat_id, " ".join(args), 0)
        elif command == "/favorites":
            await self._favorites(chat_id)
        elif command == "/watch":
            await self._watch_command(chat_id, args, True)
        elif command == "/unwatch":
            await self._watch_command(chat_id, args, False)
        elif command == "/firebase":
            await self._firebase(chat_id)
        elif command == "/firebase_add":
            await self._firebase_add(chat_id, message, args)
        elif command == "/firebase_remove":
            await self._firebase_remove(chat_id, args)
        elif command == "/worker":
            await self._worker(chat_id)
        elif command == "/providers":
            await self._providers(chat_id)
        elif command == "/provider":
            await self._provider(chat_id, args)
        elif command == "/provider_all":
            await self._provider_all(chat_id, args)
        elif command == "/block":
            await self._block_provider(chat_id, args)
        elif command == "/unblock":
            await self._unblock_provider(chat_id, args)
        elif command == "/blocked":
            await self._blocked_list(chat_id)
        elif command == "/recent":
            await self._recent(chat_id)
        elif command == "/cache":
            await self._cache(chat_id)
        elif command == "/cache_clear":
            await self.backend.clear_cache()
            self.backend.audit_event("cache.clear", actor="telegram")
            await self._send(chat_id, "Check cache cleared.")
        elif command == "/audit":
            await self._audit(chat_id)
        elif command == "/health":
            await self._health(chat_id)
        elif command == "/metrics":
            await self._metrics(chat_id)
        elif command == "/stats":
            await self._stats(chat_id)
        elif command == "/watches":
            await self._watches(chat_id)
        elif command == "/alias":
            await self._alias_command(chat_id, args)
        elif command == "/unalias":
            await self._unalias_command(chat_id, args)
        elif command == "/note":
            await self._note_command(chat_id, args)
        elif command == "/bulk":
            await self._bulk_check(chat_id, text)
        elif command == "/ping":
            await self._ping(chat_id)
        elif command == "/legend":
            await self._legend_hub(chat_id)
        elif command == "/online":
            await self._online_devices(chat_id)
        elif command == "/tag":
            await self._tag_command(chat_id, args)
        elif command == "/tags":
            await self._tags_list(chat_id)
        elif command == "/export":
            await self._export_summary(chat_id)
        elif command == "/matrix":
            await self._matrix_command(chat_id, text)
        elif command == "/feed":
            await self._feed_command(chat_id)
        elif command == "/poll":
            await self._poll_now_command(chat_id)
        elif command == "/pause":
            await self._set_pause_command(chat_id, True)
        elif command == "/resume":
            await self._set_pause_command(chat_id, False)
        elif command == "/presets":
            await self._presets_command(chat_id)
        elif command == "/preset_save":
            await self._preset_save_command(chat_id, args)
        elif command == "/ping_discover":
            await self._ping_discover_command(chat_id, args)
        elif command == "/verified":
            await self._verified_numbers_command(chat_id)
        else:
            await self._send(chat_id, "Unknown command. Use /menu or /help.")

    async def _help(self, chat_id):
        await self._send(chat_id,
            "PRO X Telegram Commands\n\n"
            "/menu - Main menu\n/services - Service list\n"
            "/check SERVICE NUMBER - Manual check\n/autocheck SERVICE - Check all online devices\n"
            "/devices - Device inventory\n/search WORD - Search ID, phone, name, model or Firebase host\n"
            "/favorites - Saved devices\n/watch DEVICE_ID - Enable new-message alerts\n/unwatch DEVICE_ID - Disable alerts\n"
            "/firebase - Registered Firebase accounts\n"
            "/firebase_add URL AUTH_KEY - Register Firebase account (command is deleted after processing)\n"
            "/firebase_remove HOST - Remove account\n/worker - Worker status\n"
            "/providers - Provider filter list\n/provider SENDER on|off\n/provider_all on|off\n/block SENDER | /unblock SENDER | /blocked\n"
            "/stats - Analytics & check summary\n/watches - List watched devices\n/alias QUERY NAME - Set device nickname\n/unalias QUERY - Remove device nickname\n/note QUERY TEXT - Save device note\n/bulk SERVICE N1,N2 - Bulk check up to 10 numbers\n/ping - Latency & worker check\n/cache, /cache_clear, /audit, /health, /metrics\n\n"
            "Device SMS history is shown as sender/time metadata only. SMS body and OTP values are not sent to Telegram.")

    async def _callback(self, query):
        msg = query.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if not self._allowed(chat_id):
            await self._answer(query.get("id", ""), "Not authorized")
            return
        data = str(query.get("data") or "")
        await self._answer(query.get("id", ""))
        if data == "help":
            await self._help(chat_id)
        elif data == "manual":
            self.pending_inputs[chat_id] = "manual_check"
            await self._send(chat_id, "🔎 Manual Check\nReply with: SERVICE NUMBER\nExample: Swiggy 9876543210", [[{"text":"❌ Cancel","callback_data":"menu"}]])
        elif data == "blocked":
            await self._blocked_list(chat_id)
        elif data == "blk_add_prompt":
            self.pending_inputs[chat_id] = "block_provider"
            await self._send(chat_id, "🚫 Block Provider\nReply with the sender/provider name to block everywhere (e.g. VM-BGCITY-T):", [[{"text":"❌ Cancel","callback_data":"blocked"}]])
        elif data.startswith("unblk:"):
            await self._unblock_provider(chat_id, [data.split(":", 1)[1]])
            await self._blocked_list(chat_id)
        elif data == "fb_add_prompt":
            self.pending_inputs[chat_id] = "firebase_add"
            await self._send(chat_id, "🔥 Add Firebase Account(s)\nPaste one or more Firebase RTDB URLs (default key = 123), or URL AUTH_KEY:", [[{"text":"❌ Cancel","callback_data":"firebase"}]])
        elif data.startswith("fb_del:"):
            await self._firebase_remove(chat_id, [data.split(":", 1)[1]])
            await self._firebase(chat_id)
        elif data == "menu":
            self.pending_inputs.pop(chat_id, None)
            await self._send(chat_id, "PRO X Control Menu", self._menu())
        elif data == "services":
            await self._services(chat_id)
        elif data == "autodev":
            await self._devices(chat_id, "", 0, auto=True)
        elif data == "devices":
            await self._devices(chat_id, "", 0)
        elif data == "favorites":
            await self._favorites(chat_id)
        elif data == "firebase":
            await self._firebase(chat_id)
        elif data == "worker":
            await self._worker(chat_id)
        elif data == "providers":
            await self._providers(chat_id)
        elif data == "cache":
            await self._cache(chat_id)
        elif data == "recent":
            await self._recent(chat_id)
        elif data == "health":
            await self._health(chat_id)
        elif data == "audit":
            await self._audit(chat_id)
        elif data == "stats":
            await self._stats(chat_id)
        elif data == "watches":
            await self._watches(chat_id)
        elif data == "legend":
            await self._legend_hub(chat_id)
        elif data == "online":
            await self._online_devices(chat_id)
        elif data == "tags":
            await self._tags_list(chat_id)
        elif data == "matrix_help":
            await self._send(chat_id, "Matrix Check\nUsage:\n/matrix S1,S2 N1,N2\nExample:\n/matrix Swiggy,Flipkart,Amazon 9876543210,9123456789")
        elif data == "poll_now":
            await self._poll_now_command(chat_id)
        elif data == "feed":
            await self._feed_command(chat_id)
        elif data == "ping_help":
            await self._send(chat_id, "📡 Self-Ping Number Discovery\nFind unknown SIM numbers by making devices send their ID (`PROX-ID:device_id`) via SMS to your receiver device.\n\nUsage:\n/ping_discover RECEIVER_10_DIGIT_NUMBER [all|unknown]\nExample:\n/ping_discover 9876543210")
        elif data == "verified":
            await self._verified_numbers_command(chat_id)
        elif data == "toggle_pause":
            st = await self.backend.get_system_settings()
            await self._set_pause_command(chat_id, not st.get("alerts_paused", False))
        elif data.startswith("devpage:"):
            _, offset, mode = data.split(":")
            await self._devices(chat_id, self.search_queries.get(chat_id, ""), int(offset), auto=(mode == "auto"))
        elif data.startswith("detail:"):
            await self._device_detail(chat_id, data.split(":",1)[1])
        elif data.startswith("fav:"):
            await self._toggle_favorite(chat_id, data.split(":",1)[1])
        elif data.startswith("watch:"):
            await self._toggle_watch(chat_id, data.split(":",1)[1])
        elif data.startswith("autoselect:"):
            try:
                service = self.service_results.get(chat_id, [])[int(data.split(":",1)[1])]
            except (ValueError, IndexError):
                await self._send(chat_id, "Service selection expired. Run /services or /autocheck again.")
                return
            await self._auto_check(chat_id, [service])
        elif data.startswith("autodevice:"):
            try:
                _, service_index, device_token = data.split(":")
                service = self.service_results[chat_id][int(service_index)]
                device = await self._selected_device(chat_id, device_token)
                if not device:
                    raise KeyError("device")
                await self._auto_check(chat_id, service, [device])
            except (ValueError, IndexError, KeyError):
                await self._send(chat_id, "Device or service selection expired. Open the device again.")
        elif data.startswith("providerpage:"):
            await self._providers(chat_id, int(data.split(":",1)[1]))
        elif data.startswith("provider:"):
            await self._toggle_provider(chat_id, int(data.split(":",1)[1]))

    async def _services(self, chat_id):
        self.auto_targets.pop(chat_id, None)
        result = await self.backend.services()
        items = result.get("services", result.get("data", [])) if isinstance(result, dict) else result
        if not isinstance(items, list):
            await self._send(chat_id, "Service list unavailable: unexpected API response.")
            return
        names = []
        for item in items:
            name = item.get("name") or item.get("service") or item.get("id") if isinstance(item, dict) else str(item)
            if name and str(name).strip():
                names.append(str(name).strip())
        names = list(dict.fromkeys(names))[:60]
        self.service_results[chat_id] = names
        if not names:
            await self._send(chat_id, "No services returned by the API.")
            return
        rows = []
        for i in range(0, len(names), 2):
            rows.append([{"text": names[i][:55], "callback_data": f"autoselect:{i}"}] +
                        ([{"text": names[i+1][:55], "callback_data": f"autoselect:{i+1}"}] if i+1 < len(names) else []))
        await self._send(chat_id, "Services\nTap a service to run Auto Check on online devices.\nFor a single number use /check SERVICE NUMBER.", rows)

    async def _manual_check(self, chat_id, raw_text):
        parts = str(raw_text).split()
        if len(parts) < 3:
            await self._send(chat_id, "Usage: /check SERVICE NAME NUMBER")
            return
        number = parts[-1]
        service = " ".join(parts[1:-1])[:80]
        try:
            payload = self.backend.CheckRequest(service=service, number=number)
            class Client: host = "telegram-control"
            class Request: client = Client()
            result = await self.backend.check_number(payload, Request())
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            await self._send(chat_id, f"Manual check failed: {str(detail)[:300]}")
            return
        await self._send(chat_id,
            "Manual Check Result\n"
            f"Service: {result.get('service', service)}\n"
            f"Number: {result.get('number', number)}\n"
            f"Verdict: {result.get('verdict', 'UNKNOWN')}\n"
            f"Operator: {result.get('operator') or 'N/A'}\n"
            f"Registered: {result.get('is_registered')}\n"
            f"In database: {result.get('in_database')}\n"
            f"Cached: {result.get('cached', False)}")

    async def _inventory(self):
        with self.backend.db_conn() as conn:
            accounts = conn.execute(
                "SELECT host,database_url,encrypted_auth FROM firebase_accounts ORDER BY host"
            ).fetchall()
            verified_rows = conn.execute("SELECT device_key, device_id, sim_slot, phone FROM verified_device_numbers ORDER BY sim_slot ASC").fetchall()
            verified_slots_by_key = {}
            verified_slots_by_id = {}
            for r_k, r_id, r_sim, r_ph in verified_rows:
                verified_slots_by_key.setdefault(r_k, {})[int(r_sim)] = r_ph
                verified_slots_by_id.setdefault(r_id, {})[int(r_sim)] = r_ph
        devices, errors, scanned = [], 0, 0
        sem = asyncio.Semaphore(8)

        async def _scan_account(client, host, database_url, encrypted_auth):
            nonlocal errors, scanned
            async with sem:
                try:
                    auth = self.backend._fernet().decrypt(bytes(encrypted_auth)).decode()
                    records = None
                    for node in DEVICE_NODES:
                        response = await client.get(
                            f"{database_url}/{quote(node, safe='')}.json",
                            params={"auth": auth},
                            headers={"Accept": "application/json"},
                        )
                        if response.status_code in (401, 403):
                            errors += 1
                            break
                        if response.status_code == 404:
                            continue
                        if response.status_code != 200:
                            errors += 1
                            continue
                        value = response.json()
                        if isinstance(value, dict) and value:
                            records = value
                            break
                    scanned += 1
                    if not isinstance(records, dict):
                        return []
                    out = []
                    for device_id, raw in records.items():
                        if not isinstance(raw, dict):
                            continue
                        device_key = f"{host}:{device_id}"
                        slot_map = {**verified_slots_by_id.get(str(device_id), {}), **verified_slots_by_key.get(device_key, {})}
                        sim0_p = slot_map.get(0, "")
                        sim1_p = slot_map.get(1, "")
                        raw_sims = raw.get("sims")
                        if isinstance(raw_sims, dict):
                            raw_sims = list(raw_sims.values())
                        if isinstance(raw_sims, list):
                            if len(raw_sims) > 0 and not sim0_p:
                                s0 = raw_sims[0]
                                sim0_p = _device_phone(s0) if isinstance(s0, dict) else _phone(s0)
                            if len(raw_sims) > 1 and not sim1_p:
                                s1 = raw_sims[1]
                                sim1_p = _device_phone(s1) if isinstance(s1, dict) else _phone(s1)
                        primary_p = sim0_p or sim1_p or _device_phone(raw)
                        all_p = list(dict.fromkeys([p for p in [sim0_p, sim1_p, _device_phone(raw)] if p]))
                        out.append({
                            "host": host, "database_url": database_url, "auth": auth,
                            "id": str(device_id), "device_key": device_key,
                            "name": _device_name(raw, device_id),
                            "phone": primary_p,
                            "sim0_phone": sim0_p,
                            "sim1_phone": sim1_p,
                            "all_phones": all_p,
                            "online": _is_online(raw),
                            "model": str(raw.get("model") or raw.get("deviceModel") or raw.get("modelName") or ""),
                            "brand": str(raw.get("brand") or ""),
                            "provider": str(raw.get("provider") or raw.get("network") or ""),
                        })
                    return out
                except Exception as exc:
                    errors += 1
                    log.warning("telegram.device_scan_failed host=%s error=%s", host, type(exc).__name__)
                    return []

        async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(15, connect=8)) as client:
            batches = await asyncio.gather(*[
                _scan_account(client, host, database_url, encrypted_auth)
                for host, database_url, encrypted_auth in accounts
            ])
            for batch in batches:
                devices.extend(batch)
        # Deduplicate on database host + device id, matching the website's composite identity.
        unique = {}
        for item in devices:
            unique[item["device_key"]] = item
        return list(unique.values()), scanned, errors

    async def _devices(self, chat_id, query="", offset=0, auto=False):
        if chat_id in self.busy:
            await self._send(chat_id, "A device scan is already running.")
            return
        self.busy.add(chat_id)
        try:
            items, scanned, errors = await self._inventory()
        finally:
            self.busy.discard(chat_id)
        self.search_queries[chat_id] = query
        q = query.casefold().strip()
        if q:
            q_digits = re.sub(r"\D", "", q)
            q_phone = q_digits[-10:] if len(q_digits) >= 10 else q_digits
            filtered = []
            for item in items:
                haystack = " ".join(str(item.get(k,"")) for k in
                                    ["id","phone","name","model","brand","provider","host","device_key"]).casefold()
                phone_digits = re.sub(r"\D", "", str(item.get("phone", "")))
                if q in haystack or (q_phone and q_phone in phone_digits):
                    filtered.append(item)
            items = filtered
        if auto:
            items = [x for x in items if x["online"] and x["phone"]]
            if not items:
                await self._send(chat_id, "No online devices with valid phone numbers were found.")
                return
            names = await self._service_names()
            if not names:
                await self._send(chat_id, "Device scan complete, but service list is unavailable.")
                return
            self.results[chat_id] = items
            self.auto_targets[chat_id] = items
            self.service_results[chat_id] = names
            rows = []
            for i in range(0, min(len(names), 40), 2):
                rows.append([{"text": names[i][:50], "callback_data": f"autoselect:{i}"}] +
                            ([{"text": names[i+1][:50], "callback_data": f"autoselect:{i+1}"}] if i+1 < len(names) else []))
            await self._send(chat_id,
                f"Auto Check Ready\nOnline devices with phone numbers: {len(items)}\n"
                "Choose a service to check all of them.", rows)
            return
        self.results[chat_id] = items
        self.device_token_map[chat_id] = {
            hashlib.sha256(item["device_key"].encode()).hexdigest()[:16]: item["device_key"]
            for item in items
        }
        total = len(items)
        page = items[offset:offset+6]
        if not page:
            await self._send(chat_id, "No matching devices found." if q else "No devices found. Connect Firebase accounts on the website first.")
            return
        favorites = self._favorite_keys(chat_id)
        watches = self._watch_keys()
        lines = [f"Device Inventory · {total} devices" + (f" · Search: {query}" if q else ""),
                 f"Firebase databases scanned: {scanned} · Read errors: {errors}"]
        keyboard = []
        for device in page:
            token = hashlib.sha256(device["device_key"].encode()).hexdigest()[:16]
            mark = "🟢" if device["online"] else "⚪"
            fav = "⭐" if (device["device_key"] in favorites or device["id"] in favorites) else "☆"
            watch = "🔔" if device["device_key"] in watches else "🔕"
            sim_info = f"SIM 0: {device.get('sim0_phone') or '—'} | SIM 1: {device.get('sim1_phone') or '—'}" if (device.get('sim0_phone') or device.get('sim1_phone')) else (device['phone'] or 'Not found')
            lines.append(f"\n{mark} {device['name']}\nID: {device['id']}\nPhone: {sim_info}\nModel: {device['model'] or 'Not provided'}\nFirebase: {device['host']}")
            keyboard.append([
                {"text":"Details", "callback_data":f"detail:{token}"},
                {"text":fav, "callback_data":f"fav:{token}"},
                {"text":watch, "callback_data":f"watch:{token}"}
            ])
        nav = []
        if offset > 0:
            nav.append({"text":"◀ Previous", "callback_data":f"devpage:{max(0,offset-6)}:normal"})
        if offset + 6 < total:
            nav.append({"text":"Next ▶", "callback_data":f"devpage:{offset+6}:normal"})
        if nav:
            keyboard.append(nav)
        await self._send(chat_id, "\n".join(lines), keyboard)

    async def _service_names(self):
        result = await self.backend.services()
        items = result.get("services", result.get("data", [])) if isinstance(result, dict) else result
        if not isinstance(items, list):
            return []
        names = []
        for item in items:
            name = item.get("name") or item.get("service") or item.get("id") if isinstance(item, dict) else str(item)
            if name:
                names.append(str(name).strip())
        return list(dict.fromkeys(x for x in names if x))[:60]

    def _favorite_keys(self, chat_id):
        with self.backend.db_conn() as conn:
            rows = conn.execute("SELECT device_key FROM telegram_device_favorites WHERE chat_id=?", (chat_id,)).fetchall()
        keys = {r[0] for r in rows}
        with self.backend.db_conn() as conn:
            website_rows = conn.execute("SELECT device_id FROM website_device_favorites").fetchall()
        keys.update(r[0] for r in website_rows)
        return keys

    def _watch_keys(self):
        with self.backend.db_conn() as conn:
            rows = conn.execute("SELECT device_key FROM telegram_device_watches WHERE enabled=1").fetchall()
        return {r[0] for r in rows}

    async def _selected_device(self, chat_id, identifier):
        token = str(identifier)
        device_key = self.device_token_map.get(chat_id, {}).get(token)
        if not device_key and (isinstance(identifier, int) or token.isdigit()):
            items = self.results.get(chat_id, [])
            index = int(identifier)
            return items[index] if 0 <= index < len(items) else None
        if not device_key:
            return None
        # Re-resolve against the current inventory by stable Firebase host + device ID.
        items, _, _ = await self._inventory()
        return next((item for item in items if item["device_key"] == device_key), None)

    async def _device_detail(self, chat_id, index):
        device = await self._selected_device(chat_id, index)
        if not device:
            await self._send(chat_id, "Device list expired. Run /devices again.")
            return
        recent = []
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=12) as client:
                response = await client.get(
                    f"{device['database_url']}/messages/{quote(device['id'], safe='')}.json",
                    params={"auth":device["auth"], "orderBy":'"$key"', "limitToLast":"3"},
                    headers={"Accept":"application/json"}
                )
            if response.status_code == 200:
                data = response.json()
                if isinstance(data, dict):
                    records = list(data.values())
                elif isinstance(data, list):
                    records = data
                else:
                    records = []
                for record in records[-3:]:
                    if not isinstance(record, dict):
                        record = {}
                    sender = record.get("sender") or record.get("from") or record.get("address") or "Unknown sender"
                    if hasattr(self.backend, "_is_provider_blocked") and self.backend._is_provider_blocked(str(sender)):
                        continue
                    stamp = record.get("timestamp") or record.get("timeStamp") or record.get("createdAt") or record.get("date") or record.get("time")
                    recent.append(f"• {str(sender)[:100]} — {_timestamp(stamp)}")
        except Exception as exc:
            log.info("telegram.device_recent_failed device=%s error=%s", device["id"], type(exc).__name__)
        alias_val = note_val = ""
        try:
            with self.backend.db_conn() as conn:
                arow = conn.execute("SELECT alias FROM device_aliases WHERE device_key=?", (device["device_key"],)).fetchone()
                nrow = conn.execute("SELECT note FROM device_notes WHERE device_key=?", (device["device_key"],)).fetchone()
                trow = conn.execute("SELECT tag FROM device_tags WHERE device_key=?", (device["device_key"],)).fetchone()
                alias_val = arow[0] if arow else ""
                note_val = nrow[0] if nrow else ""
                tag_val = trow[0] if trow else ""
        except Exception:
            tag_val = "" 
        lines = [
            "Device Details",
            f"Name: {device['name']}" + (f" ({alias_val})" if alias_val else ""),
            f"ID: {device['id']}",
            f"Primary Phone: {device['phone'] or 'Not found'}",
            f"SIM 0 (Slot 1): {device.get('sim0_phone') or 'Unknown'}",
            f"SIM 1 (Slot 2): {device.get('sim1_phone') or 'Unknown'}",
            f"Model: {device['model'] or 'Not provided'}",
            f"Brand: {device['brand'] or 'Not provided'}",
            f"Status: {'ONLINE' if device['online'] else 'OFFLINE'}",
            f"Firebase: {device['host']}",
        ]
        if tag_val:
            lines.append(f"Tag: [{tag_val}]")
        if note_val:
            lines.append(f"Note: {note_val}")
        lines.append("\nLast 3 message events (sender/time only):")
        lines.extend(recent or ["No recent message metadata available."])
        token = hashlib.sha256(device["device_key"].encode()).hexdigest()[:16]
        self.device_token_map.setdefault(chat_id, {})[token] = device["device_key"]
        keyboard = [[{"text":"⭐ Toggle Favourite", "callback_data":f"fav:{token}"},
                    {"text":"🔔 Toggle Live Alerts", "callback_data":f"watch:{token}"}]]
        if device["online"] and device["phone"]:
            names = await self._service_names()
            if names:
                self.service_results[chat_id] = names
                rows = []
                for i in range(0, min(len(names), 20), 2):
                    rows.append([{"text":names[i][:45],"callback_data":f"autodevice:{i}:{token}"}] +
                                 ([{"text":names[i+1][:45],"callback_data":f"autodevice:{i+1}:{token}"}] if i+1 < len(names) else []))
                keyboard.extend(rows)
        await self._send(chat_id, "\n".join(lines), keyboard)

    async def _toggle_favorite(self, chat_id, index):
        device = await self._selected_device(chat_id, index)
        if not device:
            await self._send(chat_id, "Device list expired. Run /devices again.")
            return
        with self.backend.db_conn() as conn:
            exists = conn.execute("SELECT 1 FROM telegram_device_favorites WHERE chat_id=? AND device_key=?",
                                  (chat_id, device["device_key"])).fetchone()
            if exists:
                conn.execute("DELETE FROM telegram_device_favorites WHERE chat_id=? AND device_key=?",
                             (chat_id, device["device_key"]))
                status = "removed from"
            else:
                conn.execute("INSERT INTO telegram_device_favorites(chat_id,device_key,created_at) VALUES(?,?,?)",
                             (chat_id, device["device_key"], datetime.now(timezone.utc).isoformat()))
                status = "added to"
        self.backend.audit_event("telegram.favorite", f"{status} {device['device_key']}", actor="telegram")
        await self._send(chat_id, f"{device['name']} {status} favourites.")

    async def _toggle_watch(self, chat_id, index):
        device = await self._selected_device(chat_id, index)
        if not device:
            await self._send(chat_id, "Device list expired. Run /devices again.")
            return
        with self.backend.db_conn() as conn:
            row = conn.execute("SELECT enabled FROM telegram_device_watches WHERE device_key=?",
                               (device["device_key"],)).fetchone()
            if row and row[0]:
                conn.execute("UPDATE telegram_device_watches SET enabled=0,updated_at=? WHERE device_key=?",
                             (datetime.now(timezone.utc).isoformat(), device["device_key"]))
                status = "disabled"
            else:
                conn.execute("INSERT INTO telegram_device_watches(device_key,enabled,updated_at) VALUES(?,1,?) "
                             "ON CONFLICT(device_key) DO UPDATE SET enabled=1,updated_at=excluded.updated_at",
                             (device["device_key"], datetime.now(timezone.utc).isoformat()))
                status = "enabled"
        self.backend.audit_event("telegram.watch", f"{status} {device['device_key']}", actor="telegram")
        await self._send(chat_id, f"Live new-message alerts {status} for {device['name']}.")

    async def _watch_command(self, chat_id, args, enabled):
        if not args:
            await self._send(chat_id, "Usage: /watch DEVICE_ID or /unwatch DEVICE_ID")
            return
        query = " ".join(args).casefold()
        items, _, _ = await self._inventory()
        matches = [x for x in items if query in x["id"].casefold() or query in x["device_key"].casefold()]
        if len(matches) != 1:
            await self._send(chat_id, f"Found {len(matches)} matches. Use /devices and select the device button.")
            return
        device = matches[0]
        with self.backend.db_conn() as conn:
            conn.execute("INSERT INTO telegram_device_watches(device_key,enabled,updated_at) VALUES(?,?,?) "
                         "ON CONFLICT(device_key) DO UPDATE SET enabled=excluded.enabled,updated_at=excluded.updated_at",
                         (device["device_key"], 1 if enabled else 0, datetime.now(timezone.utc).isoformat()))
        await self._send(chat_id, f"Live alerts {'enabled' if enabled else 'disabled'} for {device['name']}.")

    async def _favorites(self, chat_id):
        keys = self._favorite_keys(chat_id)
        if not keys:
            await self._send(chat_id, "No favourite devices yet. Open /devices and tap ☆.")
            return
        items, _, _ = await self._inventory()
        items = [x for x in items if x["device_key"] in keys or x["id"] in keys]
        self.results[chat_id] = items
        self.device_token_map[chat_id] = {
            hashlib.sha256(item["device_key"].encode()).hexdigest()[:16]: item["device_key"]
            for item in items
        }
        if not items:
            await self._send(chat_id, "Saved favourites were not found in the current Firebase inventory.")
            return
        lines = ["Favourite Devices"]
        keyboard = []
        for item in items[:30]:
            token = hashlib.sha256(item["device_key"].encode()).hexdigest()[:16]
            lines.append(f"{len(lines)}. {item['name']} · {item['id']} · {'ONLINE' if item['online'] else 'OFFLINE'}")
            keyboard.append([{"text":f"Open {item['name'][:35]}","callback_data":f"detail:{token}"}])
        await self._send(chat_id, "\n".join(lines), keyboard)

    async def _auto_check(self, chat_id, service_input, devices_override=None):
        if chat_id in self.busy:
            await self._send(chat_id, "A check is already running for this chat.")
            return
        service = " ".join(service_input) if isinstance(service_input, list) else str(service_input)
        service = service.strip()[:80]
        if not service:
            await self._send(chat_id, "Usage: /autocheck SERVICE NAME")
            return
        devices = devices_override if devices_override is not None else self.auto_targets.get(chat_id)
        if not devices:
            devices, _, _ = await self._inventory()
        targets = [d for d in devices if d["online"] and d["phone"]]
        if not targets:
            await self._send(chat_id, "No online devices with valid phone numbers.")
            return
        self.busy.add(chat_id)
        registered = fresh = unknown = failed = 0
        await self._send(chat_id, f"Auto Check started\nService: {service}\nOnline devices: {len(targets)}")
        interval = max(1.1, float(getattr(self.backend, "MIN_SECONDS_BETWEEN_CHECKS", 5)) + 0.2)
        try:
            for index, device in enumerate(targets, start=1):
                try:
                    payload = self.backend.CheckRequest(service=service, number=device["phone"])
                    class Client: host = "telegram-auto-check"
                    class Request: client = Client()
                    result = await self.backend.check_number(payload, Request())
                    verdict = result.get("verdict", "UNKNOWN")
                    was_cached = bool(result.get("cached"))
                    if verdict == "ACTIVE":
                        registered += 1
                    elif verdict == "EMPTY":
                        fresh += 1
                    else:
                        unknown += 1
                except Exception as exc:
                    was_cached = False
                    failed += 1
                    unknown += 1
                    log.info("telegram.autocheck_failed device=%s error=%s", device["id"], type(exc).__name__)
                if index == 1 or index % 5 == 0 or index == len(targets):
                    await self._send(chat_id, f"Auto Check progress: {index}/{len(targets)}\n✓ Registered: {registered}\n× Fresh: {fresh}\n? Unknown: {unknown}\nFailed requests: {failed}")
                if index < len(targets) and not was_cached:
                    await asyncio.sleep(interval)
        finally:
            self.busy.discard(chat_id)
        self.backend.audit_event("telegram.autocheck", f"service={service} total={len(targets)} registered={registered} fresh={fresh}", actor="telegram")
        await self._send(chat_id,
            f"Auto Check Complete\nService: {service}\nChecked: {len(targets)}\n"
            f"Registered: {registered}\nFresh: {fresh}\nUnknown: {unknown}\nFailed: {failed}")

    async def _firebase(self, chat_id):
        data = await self.backend.list_firebase_accounts()
        accounts = data.get("accounts", [])
        kb = [
            [{"text":"➕ Add Firebase","callback_data":"fb_add_prompt"}, {"text":"⚡ Poll Now","callback_data":"poll_now"}],
        ]
        if not accounts:
            kb.append([{"text":"◀ Menu","callback_data":"menu"}])
            await self._send(chat_id, "No Firebase accounts registered yet. Tap ➕ Add Firebase or use /firebase_add URL [AUTH_KEY].", kb)
            return
        lines = [f"🔥 Registered Firebase Accounts ({len(accounts)})"]
        for item in accounts[:30]:
            host = item.get("host", "")
            lines.append(f"• {host}")
        for item in accounts[:6]:
            host = item.get("host", "")
            if host:
                kb.append([{"text": f"🗑 Remove {host[:28]}", "callback_data": f"fb_del:{host[:52]}"}])
        kb.append([{"text":"◀ Menu","callback_data":"menu"}])
        await self._send(chat_id, "\n".join(lines), kb)

    async def _firebase_add(self, chat_id, message, args):
        if not args:
            self.pending_inputs[chat_id] = "firebase_add"
            await self._send(chat_id, "Usage: /firebase_add HTTPS_DATABASE_URL [AUTH_KEY]\nOr paste multiple Firebase URLs (default key = 123):")
            return
        # Remove the command message promptly because it contains a Firebase credential.
        with suppress(Exception):
            await self._api("deleteMessage", {"chat_id":chat_id,"message_id":message.get("message_id")})
        pairs = []
        if len(args) == 2 and not ("firebaseio.com" in args[1] or "firebasedatabase.app" in args[1]):
            pairs.append((args[0], args[1]))
        else:
            for tok in args:
                for u in tok.replace(",", " ").split():
                    u = u.strip()
                    if u:
                        pairs.append((u, "123"))
        added, failed = [], []
        for u, k in pairs:
            try:
                payload = self.backend.FirebaseAccountRegistration(database_url=u, auth_key=k)
                res = await self.backend.register_firebase_account(payload)
                added.append(res.get("host") or u)
            except Exception as exc:
                failed.append(f"{u}: {exc}")
        if added and hasattr(self.backend, "_warm_delta_bg"):
            with suppress(Exception):
                asyncio.create_task(self.backend._warm_delta_bg())
        msg_parts = []
        if added:
            msg_parts.append(f"✅ Registered {len(added)} Firebase account(s):\n" + "\n".join(f"• {h}" for h in added[:20]))
        if failed:
            msg_parts.append("⚠️ Skipped:\n" + "\n".join(failed[:5]))
        await self._send(chat_id, "\n\n".join(msg_parts) or "No valid Firebase URLs found.", [[{"text":"🔥 Firebase Menu","callback_data":"firebase"}]])

    async def _firebase_remove(self, chat_id, args):
        if len(args) != 1:
            await self._send(chat_id, "Usage: /firebase_remove HOST")
            return
        result = await self.backend.delete_firebase_account(args[0])
        await self._send(chat_id, "Firebase account removed." if result.get("deleted") else "No matching Firebase account.")

    async def _worker(self, chat_id):
        data = await self.backend.firebase_worker_status()
        await self._send(chat_id, "Firebase Worker\n" + "\n".join(f"{k}: {v}" for k,v in data.items()))

    async def _block_provider(self, chat_id, args):
        sender = " ".join(args or []).strip()
        if not sender:
            await self._send(chat_id, "Usage: /block SENDER_NAME")
            return
        now = datetime.now(timezone.utc).isoformat()
        with self.backend.db_conn() as conn:
            conn.execute(
                "INSERT INTO blocked_providers(sender_key, display_name, blocked_at) VALUES(?,?,?) "
                "ON CONFLICT(sender_key) DO UPDATE SET display_name=excluded.display_name, blocked_at=excluded.blocked_at",
                (sender.casefold(), sender, now),
            )
        self.backend.audit_event("provider.block", f"sender={sender}", actor="telegram")
        await self._send(chat_id, f"🚫 Blocked globally: {sender}")

    async def _unblock_provider(self, chat_id, args):
        sender = " ".join(args or []).strip()
        if not sender:
            await self._send(chat_id, "Usage: /unblock SENDER_NAME")
            return
        with self.backend.db_conn() as conn:
            cur = conn.execute("DELETE FROM blocked_providers WHERE sender_key=?", (sender.casefold(),))
        self.backend.audit_event("provider.unblock", f"sender={sender}", actor="telegram")
        await self._send(chat_id, f"✅ Unblocked: {sender}" if cur.rowcount else f"Not found in blocklist: {sender}")

    async def _blocked_list(self, chat_id):
        with self.backend.db_conn() as conn:
            rows = conn.execute("SELECT sender_key, display_name FROM blocked_providers ORDER BY blocked_at DESC").fetchall()
        kb = [[{"text":"➕ Block Provider","callback_data":"blk_add_prompt"}]]
        if not rows:
            kb.append([{"text":"◀ Menu","callback_data":"menu"}])
            await self._send(chat_id, "No globally blocked providers.", kb)
            return
        lines = [f"🚫 Globally Blocked Providers ({len(rows)}):"] + [f"• {r[1]}" for r in rows[:30]]
        for sk, disp in rows[:8]:
            kb.append([{"text": f"✅ Turn On: {disp[:28]}", "callback_data": f"unblk:{sk[:52]}"}])
        kb.append([{"text":"◀ Menu","callback_data":"menu"}])
        await self._send(chat_id, "\n".join(lines), kb)

    async def _providers(self, chat_id, offset=0):
        data = await self.backend.get_telegram_providers()
        providers = data.get("providers", [])
        self.provider_results[chat_id] = providers
        offset = max(0, min(int(offset), max(0, len(providers) - 1)))
        self.provider_offsets[chat_id] = offset
        page_size = 10
        page = providers[offset:offset + page_size]
        showing = f"{offset + 1}-{offset + len(page)}" if page else "0-0"
        lines = [f"Provider Filters · All providers: {data.get('all_providers', False)}",
                 f"Known providers: {len(providers)} · Showing {showing}"]
        keyboard = []
        for relative_index, item in enumerate(page):
            mark = "🟢" if item.get("selected") else "⚪"
            lines.append(f"{mark} {item.get('sender')}")
            keyboard.append([{"text":f"{'Disable' if item.get('selected') else 'Enable'} {str(item.get('sender'))[:40]}",
                              "callback_data":f"provider:{relative_index}"}])
        nav = []
        if offset > 0:
            nav.append({"text":"◀ Previous","callback_data":f"providerpage:{max(0,offset-page_size)}"})
        if offset + page_size < len(providers):
            nav.append({"text":"Next ▶","callback_data":f"providerpage:{offset+page_size}"})
        if nav:
            keyboard.append(nav)
        await self._send(chat_id, "\n".join(lines), keyboard)

    async def _toggle_provider(self, chat_id, index):
        providers = self.provider_results.get(chat_id, [])
        absolute_index = self.provider_offsets.get(chat_id, 0) + index
        if index < 0 or absolute_index >= len(providers):
            await self._send(chat_id, "Provider list expired. Run /providers again.")
            return
        sender = providers[absolute_index].get("sender", "")
        current = await self.backend.get_telegram_providers()
        selected = {x["sender"] for x in current.get("providers", []) if x.get("selected")}
        if sender in selected:
            selected.remove(sender)
            state = "disabled"
        else:
            selected.add(sender)
            state = "enabled"
        await self.backend.save_telegram_providers(
            self.backend.ProviderSelection(senders=sorted(selected), all_providers=current.get("all_providers", False)))
        await self._send(chat_id, f"Provider '{sender}' {state}.")
        await self._providers(chat_id, self.provider_offsets.get(chat_id, 0))

    async def _provider(self, chat_id, args):
        if len(args) < 2 or args[-1].lower() not in {"on","off"}:
            await self._send(chat_id, "Usage: /provider SENDER on|off")
            return
        sender = " ".join(args[:-1])
        current = await self.backend.get_telegram_providers()
        selected = {x["sender"] for x in current.get("providers", []) if x.get("selected")}
        if args[-1].lower() == "on":
            selected.add(sender)
        else:
            selected.discard(sender)
        result = await self.backend.save_telegram_providers(
            self.backend.ProviderSelection(senders=sorted(selected), all_providers=current.get("all_providers", False)))
        await self._send(chat_id, f"Provider '{sender}' set {args[-1].upper()}.")

    async def _provider_all(self, chat_id, args):
        if len(args) != 1 or args[0].lower() not in {"on","off"}:
            await self._send(chat_id, "Usage: /provider_all on|off")
            return
        current = await self.backend.get_telegram_providers()
        result = await self.backend.save_telegram_providers(
            self.backend.ProviderSelection(
                senders=[x["sender"] for x in current.get("providers", []) if x.get("selected")],
                all_providers=args[0].lower() == "on"))
        await self._send(chat_id, f"All provider mode: {'ON' if result.get('all_providers') else 'OFF'}")

    async def _recent(self, chat_id):
        with self.backend.db_conn() as conn:
            rows = conn.execute(
                "SELECT checked_at,service,number,verdict,operator FROM check_cache ORDER BY checked_at DESC LIMIT 20"
            ).fetchall()
        if not rows:
            await self._send(chat_id, "No recent checks are stored yet.")
            return
        lines = ["Recent Check Results"]
        for checked_at, service, number, verdict, operator in rows:
            lines.append(f"• {checked_at} | {service} | {number} | {verdict} | {operator or 'N/A'}")
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _cache(self, chat_id):
        data = await self.backend.cache_stats()
        await self._send(chat_id, "Cache Statistics\n" + "\n".join(f"{k}: {v}" for k,v in data.items()))

    async def _audit(self, chat_id):
        data = await self.backend.audit_events(15)
        events = data.get("events", [])
        lines = ["Recent Audit Events"]
        for event in events:
            lines.append(f"• {event.get('at','')} | {event.get('actor','')} | {event.get('action','')}")
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _health(self, chat_id):
        data = await self.backend.health()
        await self._send(chat_id, "Backend Health\n" + "\n".join(f"{k}: {v}" for k,v in data.items()))

    async def _metrics(self, chat_id):
        data = await self.backend.runtime_metrics()
        await self._send(chat_id, "Runtime Metrics\n" + "\n".join(f"{k}: {v}" for k,v in data.items()))

    async def _stats(self, chat_id):
        data = await self.backend.analytics_stats()
        c = data.get("checks", {})
        f = data.get("firebase", {})
        top = ", ".join(f"{x['service']} ({x['count']})" for x in c.get("top_services", [])[:5]) or "None yet"
        lines = [
            "PRO X Analytics",
            f"Uptime: {data.get('uptime_seconds', 0)}s",
            f"Checks: {c.get('total', 0)} (Active: {c.get('active', 0)} · Fresh: {c.get('empty', 0)})",
            f"Top Services: {top}",
            f"Firebase Accounts: {f.get('accounts', 0)}",
            f"Seen SMS Events: {f.get('seen_sms', 0)} · Deliveries: {f.get('telegram_deliveries', 0)}",
            f"Watched Devices: {f.get('watched_devices', 0)} · Aliases: {f.get('aliases', 0)} · Notes: {f.get('notes', 0)}",
        ]
        await self._send(chat_id, "\n".join(lines))

    async def _watches(self, chat_id):
        keys = sorted(self._watch_keys())
        if not keys:
            await self._send(chat_id, "No watched devices right now. Open /devices and tap 🔔 to enable alerts.")
            return
        items, _, _ = await self._inventory()
        by_key = {x["device_key"]: x for x in items}
        lines = [f"Watched Devices ({len(keys)})"]
        keyboard = []
        self.device_token_map.setdefault(chat_id, {})
        for k in keys[:25]:
            dev = by_key.get(k)
            label = f"{dev['name']} ({dev['id']})" if dev else k
            lines.append(f"🔔 {label}")
            if dev:
                token = hashlib.sha256(k.encode()).hexdigest()[:16]
                self.device_token_map[chat_id][token] = k
                keyboard.append([{"text": f"Open {dev['name'][:32]}", "callback_data": f"detail:{token}"}])
        await self._send(chat_id, "\n".join(lines)[:3900], keyboard or None)

    async def _alias_command(self, chat_id, args):
        if len(args) < 2:
            await self._send(chat_id, "Usage: /alias DEVICE_QUERY ALIAS_NAME")
            return
        query = args[0].casefold()
        alias_name = " ".join(args[1:]).strip()[:80]
        items, _, _ = await self._inventory()
        matches = [x for x in items if query in x["id"].casefold() or query in x["device_key"].casefold() or query in x["name"].casefold()]
        if len(matches) != 1:
            await self._send(chat_id, f"Found {len(matches)} matching devices. Be more specific with device ID.")
            return
        dev = matches[0]
        await self.backend.set_device_alias(self.backend.DeviceAliasRequest(device_key=dev["device_key"], alias=alias_name))
        await self._send(chat_id, f"Alias saved: {dev['id']} -> {alias_name}")

    async def _unalias_command(self, chat_id, args):
        if not args:
            await self._send(chat_id, "Usage: /unalias DEVICE_QUERY")
            return
        query = " ".join(args).casefold()
        items, _, _ = await self._inventory()
        matches = [x for x in items if query in x["id"].casefold() or query in x["device_key"].casefold()]
        if len(matches) != 1:
            await self._send(chat_id, f"Found {len(matches)} matching devices. Be more specific.")
            return
        dev = matches[0]
        await self.backend.delete_device_alias(dev["device_key"])
        await self._send(chat_id, f"Alias removed for {dev['id']}.")

    async def _note_command(self, chat_id, args):
        if len(args) < 2:
            await self._send(chat_id, "Usage: /note DEVICE_QUERY NOTE_TEXT")
            return
        query = args[0].casefold()
        note_text = " ".join(args[1:]).strip()[:500]
        items, _, _ = await self._inventory()
        matches = [x for x in items if query in x["id"].casefold() or query in x["device_key"].casefold()]
        if len(matches) != 1:
            await self._send(chat_id, f"Found {len(matches)} matching devices. Be more specific.")
            return
        dev = matches[0]
        await self.backend.set_device_note(self.backend.DeviceNoteRequest(device_key=dev["device_key"], note=note_text))
        await self._send(chat_id, f"Note saved for {dev['id']}.")

    async def _bulk_check(self, chat_id, raw_text):
        parts = str(raw_text).split(maxsplit=2)
        if len(parts) < 3:
            await self._send(chat_id, "Usage: /bulk SERVICE NUM1,NUM2,...")
            return
        service = parts[1].strip()[:80]
        nums = [x.strip() for x in re.split(r"[,\s]+", parts[2]) if x.strip()][:10]
        if not nums:
            await self._send(chat_id, "Provide at least 1 phone number.")
            return
        await self._send(chat_id, f"Running bulk check on {len(nums)} numbers for {service}...")
        try:
            res = await self.backend.bulk_check_numbers(self.backend.BulkCheckRequest(service=service, numbers=nums))
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            await self._send(chat_id, f"Bulk check failed: {str(detail)[:300]}")
            return
        lines = [
            f"Bulk Check Complete · {res['service']}",
            f"Total: {res['total']} · Active: {res['active']} · Fresh: {res['empty']} · Unknown: {res['unknown']}",
        ]
        for item in res.get("results", [])[:15]:
            lines.append(f"• {item.get('number')} -> {item.get('verdict')} ({item.get('operator') or 'N/A'})")
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _ping(self, chat_id):
        h = await self.backend.health()
        m = await self.backend.runtime_metrics()
        await self._send(
            chat_id,
            f"Pong!\nUptime: {m.get('uptime_seconds')}s\nDB OK: {h.get('database_ok')}\nWorker Running: {h.get('worker_running')}\nAccounts: {h.get('registered_accounts')}",
        )

    async def _legend_hub(self, chat_id):
        stats = await self.backend.analytics_stats()
        health = await self.backend.health()
        c = stats.get("checks", {})
        f = stats.get("firebase", {})
        top = ", ".join(f"{x['service']} ({x['count']})" for x in c.get("top_services", [])[:3]) or "None"
        text = (
            "🏆 PRO X LEGEND HUB\n\n"
            f"Worker: {'🟢 ONLINE' if health.get('worker_running') else '⚪ STANDBY'} · DB: {'✅' if health.get('database_ok') else '❌'}\n"
            f"Checks: {c.get('total', 0)} (Active: {c.get('active', 0)} | Fresh: {c.get('empty', 0)})\n"
            f"Top Services: {top}\n"
            f"Firebase Accounts: {f.get('accounts', 0)} · Seen SMS: {f.get('seen_sms', 0)}\n"
            f"Watched: {f.get('watched_devices', 0)} · Aliases: {f.get('aliases', 0)} · Notes: {f.get('notes', 0)}"
        )
        kb = [
            [{"text": "🟢 Online Devices", "callback_data": "online"}, {"text": "🔔 Watched", "callback_data": "watches"}],
            [{"text": "📈 Full Stats", "callback_data": "stats"}, {"text": "🏷️ Tags", "callback_data": "tags"}],
            [{"text": "📡 Auto Check", "callback_data": "autodev"}, {"text": "🩺 Health", "callback_data": "health"}],
        ]
        await self._send(chat_id, text, kb)

    async def _online_devices(self, chat_id):
        items, scanned, errors = await self._inventory()
        online = [x for x in items if x["online"]]
        if not online:
            await self._send(chat_id, f"No online devices found (scanned {scanned} DBs, errors {errors}).")
            return
        self.results[chat_id] = online
        self.device_token_map[chat_id] = {
            hashlib.sha256(x["device_key"].encode()).hexdigest()[:16]: x["device_key"] for x in online
        }
        lines = [f"🟢 Online Devices ({len(online)})"]
        kb = []
        for d in online[:15]:
            token = hashlib.sha256(d["device_key"].encode()).hexdigest()[:16]
            lines.append(f"• {d['name']} | {d['phone'] or 'No phone'} | {d['id']}")
            kb.append([{"text": f"Open {d['name'][:30]}", "callback_data": f"detail:{token}"}])
        await self._send(chat_id, "\n".join(lines)[:3900], kb)

    async def _tag_command(self, chat_id, args):
        if len(args) < 2:
            await self._send(chat_id, "Usage: /tag DEVICE_QUERY TAG_NAME")
            return
        query = args[0].casefold()
        tag_val = " ".join(args[1:]).strip()[:40]
        items, _, _ = await self._inventory()
        matches = [x for x in items if query in x["id"].casefold() or query in x["device_key"].casefold() or query in x["name"].casefold()]
        if len(matches) != 1:
            await self._send(chat_id, f"Found {len(matches)} matching devices. Be more specific.")
            return
        dev = matches[0]
        await self.backend.set_device_tag(self.backend.DeviceTagRequest(device_key=dev["device_key"], tag=tag_val))
        await self._send(chat_id, f"Tag saved: {dev['id']} -> [{tag_val}]")

    async def _tags_list(self, chat_id):
        data = await self.backend.list_device_tags()
        rows = data.get("tags", [])
        if not rows:
            await self._send(chat_id, "No device tags yet. Use /tag DEVICE_QUERY TAG_NAME")
            return
        lines = ["🏷️ Device Tags"]
        for r in rows[:40]:
            lines.append(f"• [{r['tag']}] {r['device_key']}")
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _export_summary(self, chat_id):
        data = await self.backend.check_history(limit=25)
        items = data.get("items", [])
        if not items:
            await self._send(chat_id, "No check history to export yet.")
            return
        lines = [f"📄 Recent Checks Snapshot ({len(items)})"]
        for x in items:
            lines.append(f"{x['verdict']} | {x['service']} | {x['number']} | {x.get('operator') or 'N/A'}")
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _matrix_command(self, chat_id, raw_text):
        parts = str(raw_text).split(maxsplit=2)
        if len(parts) < 3:
            await self._send(chat_id, "Usage: /matrix SERVICE1,SERVICE2 NUM1,NUM2\nExample: /matrix Swiggy,Flipkart 9876543210,9123456789")
            return
        services = [s.strip() for s in parts[1].split(",") if s.strip()][:8]
        numbers = [n.strip() for n in re.split(r"[,\s]+", parts[2]) if n.strip()][:10]
        if not services or not numbers:
            await self._send(chat_id, "Provide at least 1 service and 1 phone number.")
            return
        await self._send(chat_id, f"Running Matrix Check: {len(numbers)} numbers × {len(services)} services...")
        try:
            res = await self.backend.matrix_check_numbers(
                self.backend.MatrixCheckRequest(services=services, numbers=numbers)
            )
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            await self._send(chat_id, f"Matrix check failed: {str(detail)[:300]}")
            return
        s = res.get("summary", {})
        lines = [
            f"🧮 Matrix Check Complete ({s.get('total_cells', 0)} lookups)",
            f"Active: {s.get('active', 0)} · Fresh: {s.get('empty', 0)} · Unknown: {s.get('unknown', 0)}",
        ]
        matrix = res.get("matrix", {})
        for num in res.get("numbers", []):
            row_map = matrix.get(num, {})
            cells = []
            for svc in res.get("services", []):
                v = (row_map.get(svc) or {}).get("verdict", "?")
                mark = "✅" if v == "ACTIVE" else ("⚪" if v == "EMPTY" else "❓")
                cells.append(f"{svc}:{mark}")
            lines.append(f"📱 {num} -> " + " | ".join(cells))
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _feed_command(self, chat_id):
        data = await self.backend.get_sms_event_feed(limit=15)
        events = data.get("events", [])
        if not events:
            await self._send(chat_id, "No SMS events logged yet.")
            return
        lines = ["📡 Recent SMS Event Feed (metadata only)"]
        for ev in events:
            if hasattr(self.backend, "_is_provider_blocked") and self.backend._is_provider_blocked(ev.get("sender", "")):
                continue
            lines.append(f"• {ev['device_name']} ({ev['device_id']}) | Sender: {ev['sender']} | Time: {ev['timestamp'] or ev['at']}")
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _poll_now_command(self, chat_id):
        await self._send(chat_id, "⚡ Running immediate Firebase poll...")
        res = await self.backend.trigger_firebase_poll_now()
        await self._send(chat_id, f"✅ Firebase poll complete in {res.get('duration_ms', 0)} ms.")

    async def _set_pause_command(self, chat_id, paused: bool):
        await self.backend.update_system_setting(
            self.backend.SystemSettingRequest(key="alerts_paused", value="1" if paused else "0")
        )
        await self._send(chat_id, f"Telegram SMS forwarding alerts {'🔕 PAUSED' if paused else '🔔 RESUMED'}.")

    async def _presets_command(self, chat_id):
        data = await self.backend.list_presets()
        presets = data.get("presets", [])
        if not presets:
            await self._send(chat_id, "No saved presets yet. Use /preset_save NAME S1,S2,S3")
            return
        lines = ["🎛️ Saved Service Presets"]
        for p in presets:
            lines.append(f"• {p['name']}: {', '.join(p.get('services', []))}")
        await self._send(chat_id, "\n".join(lines)[:3900])

    async def _preset_save_command(self, chat_id, args):
        if len(args) < 2:
            await self._send(chat_id, "Usage: /preset_save NAME SERVICE1,SERVICE2,...")
            return
        name = args[0].strip()[:50]
        svcs = [x.strip() for x in " ".join(args[1:]).split(",") if x.strip()]
        if not svcs:
            await self._send(chat_id, "Provide at least 1 service name.")
            return
        res = await self.backend.save_preset(self.backend.PresetSaveRequest(name=name, services=svcs))
        await self._send(chat_id, f"Preset '{res['name']}' saved with {len(res['services'])} services.")

    async def _ping_discover_command(self, chat_id, args):
        if not args:
            await self._send(chat_id, "Usage: /ping_discover RECEIVER_NUMBER [both|0|1] [unknown|all]\nExample: /ping_discover 9876543210 both")
            return
        receiver = args[0].strip()
        sim_mode = args[1].strip().lower() if len(args) >= 2 and args[1].strip().lower() in ("both", "0", "1") else "both"
        only_unknown = True if len(args) < 3 else (args[2].strip().lower() != "all")
        await self._send(chat_id, f"📡 Queuing Dual-SIM Self-Ping SMS (`PROX-ID:<id>|SIM:0` & `SIM:1`) to receiver {receiver} (SIM mode: {sim_mode})...")
        try:
            res = await self.backend.trigger_ping_discovery(
                self.backend.PingBroadcastRequest(receiver_number=receiver, sim_mode=sim_mode, only_unknown_numbers=only_unknown, only_online=True)
            )
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            await self._send(chat_id, f"Ping discovery failed: {str(detail)[:300]}")
            return
        await self._send(
            chat_id,
            f"✅ Dual-SIM Ping Broadcast Queued!\nReceiver: +91 {res['receiver_number']}\nTarget Devices: {res['targeted_devices']}\nSMS Queued (SIM 0 + SIM 1): {res['sms_queued']}\n\nJaise hi receiver par SMS aaye, /poll ya /verified chala kar SIM 0 aur SIM 1 dono ke numbers dekh lo!",
        )

    async def _verified_numbers_command(self, chat_id):
        data = await self.backend.list_verified_device_numbers()
        rows = data.get("verified", [])
        if not rows:
            await self._send(chat_id, "No ping-verified numbers yet. Use /ping_discover RECEIVER_NUMBER or the website Ping Discovery tool.")
            return
        lines = [f"✅ Ping-Verified Device Numbers ({len(rows)})"]
        for r in rows[:35]:
            lines.append(f"• +91 {r['phone']} -> {r['device_id']} (SIM {r['sim_slot']} · {r['host']})")
        await self._send(chat_id, "\n".join(lines)[:3900])
