#!/usr/bin/env python3
"""Split frontend/dashboard.html into a thin shell + CSS/JS modules.

Replaces scripts/build_frontend.py (which re-bundled everything back into
one 1.38 MB file). This script does the opposite: it extracts the inline
<style> / <script> blocks VERBATIM into frontend/assets/* and leaves a thin
dashboard.html shell that references them.

Layout produced:
  frontend/dashboard.html            thin shell (HTML structure only)
  frontend/assets/css/01-tailwind-core.css
  frontend/assets/css/02-checker-panel.css
  frontend/assets/css/03-modals-and-filters.css
  frontend/assets/js/00-api-client.js
  frontend/assets/js/01-react-dashboard-app.js   (type="module")
  frontend/assets/js/02-checker-engine.js
  frontend/assets/js/03-sms-numbers-ping-modal.js
  frontend/assets/js/04-firebase-backend-sync.js
  frontend/assets/js/05-hlr-telecom-offline.js
  frontend/assets/js/06-power-layer.js

Guarantees:
  * Extraction is byte-exact: block bodies are copied verbatim (no trim).
  * Script order and attributes are preserved (classic scripts stay
    parser-blocking and in order; the module script stays deferred).
  * A manifest (scripts/split_frontend.manifest.json) records the sha256
    of the original file and of every extracted asset.
  * `split_frontend.py --verify` reassembles the original from the shell
    + assets and fails unless the sha256 matches the manifest exactly.

Usage:
  python3 scripts/split_frontend.py           # split (writes shell+assets)
  python3 scripts/split_frontend.py --verify  # verify reassembly only
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DASHBOARD = ROOT / "frontend" / "dashboard.html"
CSS_DIR = ROOT / "frontend" / "assets" / "css"
JS_DIR = ROOT / "frontend" / "assets" / "js"
MANIFEST = HERE / "split_frontend.manifest.json"

# (kind, asset relative path, shell reference tag)
PLAN = [
    ("style", "assets/css/01-tailwind-core.css",
     '<link rel="stylesheet" href="/frontend/assets/css/01-tailwind-core.css">'),
    ("style", "assets/css/02-checker-panel.css",
     '<link rel="stylesheet" href="/frontend/assets/css/02-checker-panel.css">'),
    ("style", "assets/css/03-modals-and-filters.css",
     '<link rel="stylesheet" href="/frontend/assets/css/03-modals-and-filters.css">'),
    ("script", "assets/js/00-api-client.js",
     '<script src="/frontend/assets/js/00-api-client.js"></script>'),
    ("script", "assets/js/01-react-dashboard-app.js",
     '<script type="module" src="/frontend/assets/js/01-react-dashboard-app.js"></script>'),
    ("script", "assets/js/02-checker-engine.js",
     '<script src="/frontend/assets/js/02-checker-engine.js"></script>'),
    ("script", "assets/js/03-sms-numbers-ping-modal.js",
     '<script src="/frontend/assets/js/03-sms-numbers-ping-modal.js"></script>'),
    ("script", "assets/js/04-firebase-backend-sync.js",
     '<script src="/frontend/assets/js/04-firebase-backend-sync.js"></script>'),
    ("script", "assets/js/05-hlr-telecom-offline.js",
     '<script src="/frontend/assets/js/05-hlr-telecom-offline.js"></script>'),
    ("script", "assets/js/06-power-layer.js",
     '<script src="/frontend/assets/js/06-power-layer.js"></script>'),
]

OPEN_TAG = {"style": "<style>", "script": "<script>"}
CLOSE_TAG = {"style": "</style>", "script": "</script>"}


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def scan_blocks(src: str, tagname: str):
    """Sequential scan: find <tag>...</tag> blocks in document order.

    A naive findall would also match '<script>' strings that live INSIDE
    an earlier script block (the React bundle contains one); scanning
    sequentially past each closing tag is the only correct way.
    """
    blocks, pos = [], 0
    open_re = re.compile(r"<%s[^>]*>" % tagname)
    close = "</%s>" % tagname
    while True:
        m = open_re.search(src, pos)
        if not m:
            break
        end = src.find(close, m.end())
        if end == -1:
            raise RuntimeError(f"unclosed <{tagname}> at offset {m.start()}")
        blocks.append({
            "open_tag": m.group(0), "open_start": m.start(),
            "body_start": m.end(), "close_start": end,
            "close_end": end + len(close), "body": src[m.end():end],
        })
        pos = end + len(close)
    return blocks


def split() -> dict:
    original = DASHBOARD.read_text(encoding="utf-8")
    styles = scan_blocks(original, "style")
    scripts = scan_blocks(original, "script")
    by_kind = {"style": styles, "script": scripts}
    counts = {"style": len(styles), "script": len(scripts)}
    expected = {"style": 3, "script": 7}
    if counts != expected:
        raise RuntimeError(f"unexpected block counts {counts}, expected {expected}")

    # Replace blocks from the END of the file backwards so offsets stay valid.
    shell = original
    manifest_blocks = []
    plan_idx = {"style": 0, "script": 0}
    replacements = []
    for kind, rel, ref in PLAN:
        block = by_kind[kind][plan_idx[kind]]
        plan_idx[kind] += 1
        replacements.append((block["open_start"], block["close_end"], ref))
        asset_path = ROOT / "frontend" / rel
        asset_path.parent.mkdir(parents=True, exist_ok=True)
        asset_path.write_text(block["body"], encoding="utf-8")
        manifest_blocks.append({
            "kind": kind, "asset": rel, "ref": ref,
            "open_tag": block["open_tag"],
            "bytes": len(block["body"].encode("utf-8")),
            "sha256": sha256_text(block["body"]),
        })
    for start, end, ref in sorted(replacements, reverse=True):
        shell = shell[:start] + ref + shell[end:]
    DASHBOARD.write_text(shell, encoding="utf-8")

    manifest = {
        "original_file": "frontend/dashboard.html",
        "original_bytes": len(original.encode("utf-8")),
        "original_sha256": sha256_text(original),
        "shell_bytes": len(shell.encode("utf-8")),
        "shell_sha256": sha256_text(shell),
        "blocks": manifest_blocks,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def verify() -> bool:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    shell = DASHBOARD.read_text(encoding="utf-8")
    if sha256_text(shell) != manifest["shell_sha256"]:
        print("FAIL: shell hash mismatch (shell was edited after the split)")
        return False
    rebuilt = shell
    for b in manifest["blocks"]:
        asset = (ROOT / "frontend" / b["asset"]).read_text(encoding="utf-8")
        if sha256_text(asset) != b["sha256"]:
            print(f"FAIL: asset hash mismatch: {b['asset']}")
            return False
        if b["ref"] not in rebuilt:
            print(f"FAIL: ref tag missing from shell: {b['ref']}")
            return False
        rebuilt = rebuilt.replace(
            b["ref"], b["open_tag"] + asset + CLOSE_TAG[b["kind"]], 1)
    ok = sha256_text(rebuilt) == manifest["original_sha256"]
    print(f"reassembled bytes: {len(rebuilt.encode('utf-8'))} "
          f"(original {manifest['original_bytes']})")
    print("reassembly byte-identical:", ok)
    return ok


def main(argv) -> int:
    if "--verify" in argv:
        return 0 if verify() else 1
    manifest = split()
    print(f"original: {manifest['original_bytes']} bytes "
          f"sha256={manifest['original_sha256'][:16]}...")
    print(f"shell:    {manifest['shell_bytes']} bytes")
    for b in manifest["blocks"]:
        print(f"  {b['asset']}: {b['bytes']} bytes")
    print("verifying reassembly...")
    return 0 if verify() else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
