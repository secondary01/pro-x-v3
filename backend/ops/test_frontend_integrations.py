"""Pure-HTML frontend integration tests (post-JS-removal rewrite, 2026-11-28).

The old JS dashboard (frontend/dashboard.html + frontend/assets/js/00-05)
was deleted. The frontend is now 8 Jinja2 templates in backend/templates/,
rendered server-side by backend/app.py. These tests assert that reality:
zero JavaScript anywhere served, forms present, no secrets baked in.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # project root
TEMPLATES_DIR = ROOT / "backend" / "templates"
TEMPLATE_NAMES = (
    "base.html",
    "login.html",
    "dashboard.html",
    "checker.html",
    "devices.html",
    "sms.html",
    "accounts.html",
    "settings.html",
)

FORBIDDEN = ("<script", "onclick", "onsubmit", "onload", "onerror",
             "onchange", "oninput", "javascript:", "XMLHttpRequest", "fetch(")


def _read(name):
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


class FrontendIntegrationTests(unittest.TestCase):
    def test_all_templates_exist(self):
        for name in TEMPLATE_NAMES:
            self.assertTrue((TEMPLATES_DIR / name).is_file(), f"missing template {name}")

    def test_zero_javascript_in_templates(self):
        for name in TEMPLATE_NAMES:
            html = _read(name)
            for pat in FORBIDDEN:
                self.assertNotIn(pat, html, f"{pat!r} found in {name}")

    def test_no_js_files_anywhere_in_repo(self):
        js_files = [p for p in ROOT.rglob("*.js")
                    if "__pycache__" not in p.parts]
        self.assertEqual(js_files, [], f"JS files remain: {js_files}")

    def test_login_form_posts_token(self):
        html = _read("login.html")
        self.assertIn('action="/login"', html)
        self.assertIn('name="token"', html)
        self.assertIn('type="password"', html)

    def test_dashboard_keeps_original_look_and_flow(self):
        html = _read("dashboard.html")
        self.assertIn("PRO X", html)
        self.assertIn("NexChecker", html)
        self.assertIn('action="/checker"', html)
        self.assertIn("Firebase Accounts", html)
        self.assertIn("Telegram", html)

    def test_checker_form_has_platform_and_phone(self):
        html = _read("checker.html")
        self.assertIn('action="/checker"', html)
        self.assertIn('name="platform"', html)
        self.assertIn('name="phone"', html)
        # Platforms come from the server (Jinja loop), not hardcoded in HTML.
        self.assertIn("{% for p in platforms %}", html)
        self.assertIn('name="platform"', html)

    def test_accounts_form_posts_to_server(self):
        html = _read("accounts.html")
        self.assertIn('action="/accounts/add"', html)
        self.assertIn('name="database_url"', html)
        self.assertIn('name="auth_key"', html)

    def test_no_secrets_baked_into_templates(self):
        # Tokens/keys are entered in the browser or set as env vars on the
        # server — no real token value or real Firebase host may appear in
        # a template. (The env-var NAME "DASHBOARD_TOKEN" in prose is fine;
        # the only firebaseio host allowed is the generic placeholder.)
        for name in TEMPLATE_NAMES:
            html = _read(name)
            self.assertNotRegex(html, r"bot\d+:[A-Za-z0-9_-]{35}", name)
            self.assertEqual(
                html.count("firebaseio.com"),
                html.count("your-project-default-rtdb.firebaseio.com"),
                f"real Firebase host in {name}",
            )


if __name__ == "__main__":
    unittest.main()
