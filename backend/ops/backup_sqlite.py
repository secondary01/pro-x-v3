#!/usr/bin/env python3
"""Consistent SQLite backup using the online backup API."""
import os, sqlite3, sys
from pathlib import Path
from datetime import datetime, timezone

source = Path(os.getenv("CHECKER_DB_PATH", Path(__file__).resolve().parents[1] / "checker_cache.db"))
target = Path(sys.argv[1] if len(sys.argv) > 1 else f"prox-backup-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.db")
if not source.exists():
    raise SystemExit(f"Database not found: {source}")
target.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as src, sqlite3.connect(target) as dst:
    src.backup(dst)
with sqlite3.connect(target) as check:
    result = check.execute("PRAGMA integrity_check").fetchone()[0]
if result != "ok":
    target.unlink(missing_ok=True)
    raise SystemExit("Backup integrity check failed")
print(f"Backup verified: {target} ({target.stat().st_size} bytes)")
