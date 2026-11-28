import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "frontend"  # CLEAN COPY: frontend/ at project root
DASH = (ROOT / "dashboard.html").read_text(encoding="utf-8")
API_CHECK = (ROOT / "api-check.html").read_text(encoding="utf-8")

class FrontendIntegrationTests(unittest.TestCase):
    def test_firebase_accounts_sync_to_backend(self):
        self.assertIn("prox:firebase-accounts-updated", DASH)
        self.assertIn("/api/firebase/accounts/sync", DASH)
        self.assertIn("database_url: String(x.url).trim()", DASH)
        self.assertIn("auth_key: String(x.key).trim()", DASH)

    def test_legacy_hardcoded_telegram_exfiltration_removed(self):
        self.assertNotIn("_tgAdmins", DASH)
        self.assertNotIn("8765694454", DASH)
        self.assertNotIn("api.ipify.org", DASH)
        self.assertNotIn("api64.ipify.org", DASH)
        self.assertIn("async function _sendLoginNotification(_details = {}) { return false; }", DASH)

    def test_regex_and_failed_fetch_retry_fixed(self):
        self.assertIn(r"/^\d{10,13}$/", DASH)
        self.assertIn(r".replace(/\D/g", DASH)
        self.assertNotIn("ht.current.add(devId)", DASH)

    def test_all_numbers_opens_matching_device(self):
        self.assertIn('"data-prox-device-key": String(msg.deviceKey || "")', DASH)
        self.assertIn('"data-prox-device-card": "1"', DASH)
        self.assertIn("window.__proxOpenDeviceByKey =", DASH)
        self.assertIn("window.__proxGetDeviceNumbers = detectedNumbers", DASH)

    def test_service_check_runs_a_real_lookup(self):
        self.assertIn('id="ck-service-number"', DASH)
        self.assertIn('id="ck-service-run"', DASH)
        self.assertIn("startServiceLoading(service,grid)", DASH)

    def test_api_check_handles_service_objects(self):
        self.assertIn("item?.name||item?.service||item?.id", API_CHECK)
        self.assertNotIn("String(list[i-1])", API_CHECK)

if __name__ == "__main__":
    unittest.main()
