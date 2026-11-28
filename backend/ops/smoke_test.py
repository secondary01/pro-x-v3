#!/usr/bin/env python3
"""Safe smoke tests for a running PRO X API; no external actions are triggered."""
import json, os, urllib.request, urllib.error
base=os.getenv("PROX_BASE_URL","http://127.0.0.1:8000").rstrip("/")
token=os.getenv("DASHBOARD_TOKEN","")
def get(path):
    h={"Accept":"application/json"}
    if token: h["Authorization"]="Bearer "+token
    req=urllib.request.Request(base+path,headers=h)
    with urllib.request.urlopen(req,timeout=8) as r:
        return json.loads(r.read().decode())
checks=[("/api/health",lambda x: x.get("database_ok") is True),
        ("/api/ready",lambda x: x.get("ready") is True),
        ("/api/metrics",lambda x: isinstance(x.get("uptime_seconds"),(int,float)))]
bad=[]
for path, test in checks:
    try:
        value=get(path)
        ok=test(value)
        print(("PASS" if ok else "FAIL"),path)
        if not ok: bad.append(path)
    except Exception as e:
        print("FAIL",path,type(e).__name__,str(e))
        bad.append(path)
raise SystemExit(bool(bad))
