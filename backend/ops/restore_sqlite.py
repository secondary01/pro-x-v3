#!/usr/bin/env python3
"""Restore a verified SQLite backup. Stops if the target already exists."""
import sqlite3, sys
from pathlib import Path
if len(sys.argv) != 3:
    raise SystemExit("Usage: python3 restore_sqlite.py BACKUP.db TARGET.db")
backup, target = map(Path, sys.argv[1:])
if not backup.is_file():
    raise SystemExit("Backup file does not exist")
if target.exists():
    raise SystemExit("Target already exists; move it aside before restoring")
with sqlite3.connect(f"file:{backup}?mode=ro", uri=True) as src:
    if src.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SystemExit("Backup failed integrity check")
    with sqlite3.connect(target) as dst:
        src.backup(dst)
print(f"Restored verified backup to {target}")
