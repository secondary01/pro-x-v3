import os
import unittest
from fastapi.testclient import TestClient

os.environ["DASHBOARD_TOKEN"] = "prod-admin-token"
os.environ["VIEWER_TOKEN"] = "prod-viewer-token"

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as backend


class ProductionV3RegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(backend.app)
        cls.admin_hdr = {"Authorization": "Bearer prod-admin-token"}
        cls.viewer_hdr = {"Authorization": "Bearer prod-viewer-token"}

    def test_security_headers_and_auth_roles(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(r.headers.get("x-frame-options"), "DENY")
        self.assertEqual(r.headers.get("referrer-policy"), "no-referrer")

        # AUTH REMOVED 2026-12-05 by explicit user decision: the panel + API are
        # fully public now. No token is required anywhere; a wrong/legacy key
        # (e.g. ?key=123) is simply ignored and the endpoint still answers 200.
        self.assertEqual(self.client.get("/api/v3/performance?key=123").status_code, 200)
        # No headers at all: still 200 (public)
        self.assertEqual(self.client.get("/api/v3/performance").status_code, 200)
        # A POST that used to require the admin token now works with no token.
        self.assertEqual(self.client.post("/api/v3/maintenance/purge?days=30").status_code, 200)
        # Tokens, if sent, are ignored (no 401/403 anywhere).
        self.assertEqual(self.client.get("/api/v3/performance", headers=self.viewer_hdr).status_code, 200)
        self.assertEqual(self.client.post("/api/v3/maintenance/purge?days=30", headers=self.viewer_hdr).status_code, 200)
        # Admin token succeeds (as before, now just ignored)
        self.assertEqual(self.client.post("/api/v3/maintenance/purge?days=30", headers=self.admin_hdr).status_code, 200)

    def test_global_blocklist_and_delta_engine(self):
        r0 = self.client.get("/api/v3/fleet/delta?since=0&limit=50", headers=self.admin_hdr)
        self.assertEqual(r0.status_code, 200)
        seq0 = r0.json()["seq"]

        # Block provider -> Telegram SMS forward skips it
        self.assertEqual(
            self.client.post("/api/v3/providers/blocked", json={"sender": "UNIT-SPAM"}, headers=self.admin_hdr).status_code,
            200,
        )
        r_blk = self.client.post(
            "/api/telegram/sms",
            json={"database_host": "unit.firebaseio.com", "device_id": "d1", "sender": "UNIT-SPAM", "body": "OTP 123456"},
            headers=self.admin_hdr,
        )
        self.assertEqual(r_blk.status_code, 200)
        self.assertEqual(r_blk.json().get("skipped"), "provider_blocked")

        # Unblock provider
        r_del = self.client.delete("/api/v3/providers/blocked/UNIT-SPAM", headers=self.admin_hdr)
        self.assertEqual(r_del.status_code, 200)
        self.assertTrue(r_del.json().get("removed"))

        # Allowed SMS publishes delta immediately
        r_ok = self.client.post(
            "/api/telegram/sms",
            json={"database_host": "unit.firebaseio.com", "device_id": "d2", "sender": "UNIT-OTP", "body": "Your OTP is 778899"},
            headers=self.admin_hdr,
        )
        self.assertEqual(r_ok.status_code, 200)
        r1 = self.client.get(f"/api/v3/fleet/delta?since={seq0}&limit=50", headers=self.admin_hdr)
        self.assertEqual(r1.status_code, 200)
        j1 = r1.json()
        self.assertGreater(j1["seq"], seq0)
        self.assertTrue(any(m.get("otp") == "778899" for m in j1["messages"]))

    def test_favorites_webhooks_templates_manifest(self):
        # PWA manifest
        rm = self.client.get("/manifest.json")
        self.assertEqual(rm.status_code, 200)
        self.assertEqual(rm.json().get("short_name"), "PRO X")

        # Favorite accounts toggle
        rf1 = self.client.post("/api/v3/accounts/favorites/toggle", json={"url": "https://unit-fav.firebaseio.com"}, headers=self.admin_hdr)
        self.assertEqual(rf1.status_code, 200)
        self.assertTrue(rf1.json().get("favorite"))
        rf2 = self.client.post("/api/v3/accounts/favorites/toggle", json={"url": "https://unit-fav.firebaseio.com"}, headers=self.admin_hdr)
        self.assertFalse(rf2.json().get("favorite"))

        # Webhooks validation & CRUD
        self.assertEqual(
            self.client.post("/api/v3/webhooks", json={"name": "bad", "url": "javascript:alert(1)"}, headers=self.admin_hdr).status_code,
            400,
        )
        rw = self.client.post("/api/v3/webhooks", json={"name": "UnitHook", "url": "https://example.com/hook"}, headers=self.admin_hdr)
        self.assertEqual(rw.status_code, 200)
        whs = self.client.get("/api/v3/webhooks", headers=self.admin_hdr).json()["webhooks"]
        wh_id = next(x["id"] for x in whs if x["name"] == "UnitHook")
        self.assertTrue(self.client.delete(f"/api/v3/webhooks/{wh_id}", headers=self.admin_hdr).json().get("deleted"))

        # Call-forward templates CRUD
        rt = self.client.post("/api/v3/call-forward/templates", json={"name": "UnitOffice", "number": "9876543210", "sim": 1}, headers=self.admin_hdr)
        self.assertEqual(rt.status_code, 200)
        self.assertTrue(self.client.delete("/api/v3/call-forward/templates/UnitOffice", headers=self.admin_hdr).json().get("deleted"))


if __name__ == "__main__":
    unittest.main()
