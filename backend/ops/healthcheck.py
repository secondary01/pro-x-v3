#!/usr/bin/env python3
"""Deployment health probe for PRO X. Uses only the Python standard library."""
import json, os, sys, urllib.request, urllib.error

BASE = os.getenv("PROX_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.getenv("DASHBOARD_TOKEN", "")
URLS = ("/api/health", "/api/ready", "/api/metrics")

def request(path):
    headers = {"Accept": "application/json"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    req = urllib.request.Request(BASE + path, headers=headers)
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))

def main():
    failed = False
    for path in URLS:
        try:
            data = request(path)
            print(path, json.dumps(data, ensure_ascii=False))
            if path == "/api/ready" and not data.get("ready", False):
                failed = True
        except Exception as exc:
            failed = True
            print(path, "FAILED:", type(exc).__name__, str(exc))
    return 1 if failed else 0

if __name__ == "__main__":
    raise SystemExit(main())
