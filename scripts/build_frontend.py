#!/usr/bin/env python3
"""PRO X Complete Single-Folder Frontend Bundler. CLEAN COPY.

Layout (see ../CLEAN_NOTES.md):
  scripts/build_frontend.py  (this file)
  frontend/src/dashboard.modular.html  (template)
  frontend/assets/css/*.css, frontend/assets/js/*.js  (modules)
  frontend/dashboard.html  (built output)

  CSS is still inlined into dashboard.html (as before).
  JS is NOT inlined any more: dashboard.html keeps <script src="...">
  references to frontend/assets/js/*.js, so the HTML stays small and
  the JavaScript lives in its own files. The src is rewritten to the
  absolute /frontend/assets/js/ URL, which the backend serves via its
  /frontend StaticFiles mount — so it loads identically from / and
  from /{account_slot}.
"""
from __future__ import annotations
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TEMPLATE = ROOT / "frontend" / "src" / "dashboard.modular.html"
OUT = ROOT / "frontend" / "dashboard.html"
CSS_DIR = ROOT / "frontend" / "assets" / "css"
JS_DIR = ROOT / "frontend" / "assets" / "js"

def build() -> None:
    if not TEMPLATE.exists():
        print("Template not found:", TEMPLATE)
        return
    html = TEMPLATE.read_text(encoding="utf-8")
    css_files = ["01-tailwind-core.css", "02-checker-panel.css", "03-modals-and-filters.css"]
    js_files = [
        # 00-api-client.js FIRST: it defines window.__proxApi, which 01-05 call.
        ("00-api-client.js", ""),
        ("01-react-dashboard-app.js", 'type="module"'),
        ("02-checker-engine.js", ""),
        ("03-sms-numbers-ping-modal.js", ""),
        ("04-firebase-backend-sync.js", ""),
        ("05-hlr-telecom-offline.js", ""),
    ]
    for fname in css_files:
        p = CSS_DIR / fname
        if p.exists():
            for prefix in ("../assets/css/", "./", "/frontend/assets/css/", ""):
                tag = f'<link rel="stylesheet" href="{prefix}{fname}">'
                if tag in html:
                    html = html.replace(tag, f"<style>\n{p.read_text(encoding='utf-8')}</style>")
    for fname, attr in js_files:
        p = JS_DIR / fname
        if not p.exists():
            print("JS file missing, left as-is:", fname)
            continue
        # Do NOT inline the JS: keep the <script src="..."> reference,
        # only rewrite its path to the absolute /frontend URL served by
        # the backend's /frontend StaticFiles mount. Load order and the
        # type="module" attribute are preserved exactly as in the template,
        # so execution order / defer behaviour is unchanged.
        attr_prefix = f"{attr} " if attr else ""
        for prefix in ("../assets/js/", "./", "/frontend/assets/js/", ""):
            tag = f'<script {attr_prefix}src="{prefix}{fname}"></script>'
            if tag in html:
                html = html.replace(tag, f'<script {attr_prefix}src="/frontend/assets/js/{fname}"></script>')
    OUT.write_text(html, encoding="utf-8")
    print(f"Built {OUT} ({OUT.stat().st_size} bytes)")

if __name__ == "__main__":
    build()
