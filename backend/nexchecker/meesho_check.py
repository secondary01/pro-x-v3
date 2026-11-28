#!/usr/bin/env python3
"""
Meesho Silent Registration Checker (PriceTrackerPro / Meesho Engine)
=================================================================
Ultra-fast, authoritative Meesho registration checking without sending
any OTP or SMS to the target number.

Usage:
  python meesho_check.py 6000000000
  python meesho_check.py 6000000000 6000000001 6000000002
  python meesho_check.py --raw 6000000000
"""

from __future__ import annotations

import argparse
import sys
import time
from typing import Any

try:  # vendored into PRO X as backend.nexchecker (see NEXCHECKER_NOTES.md)
    from .meesho_client import MeeshoClient, clean_phone
except ImportError:  # standalone script run
    from meesho_client import MeeshoClient, clean_phone  # type: ignore

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BULK_DELAY = 0.5


def check_meesho(mobile: str) -> dict[str, Any]:
    norm = clean_phone(mobile)
    if len(norm) != 10 or norm[0] not in "6789":
        return {
            "status": "ERROR",
            "mobile": norm,
            "error": "invalid 10-digit Indian mobile",
            "raw": None,
        }
    # The upstream token is not shipped in this vendored copy (see
    # meesho_client.py). Fail fast with a setup hint instead of calling the
    # upstream with an empty token.
    import os as _os
    if not _os.getenv("MEESHO_API_TOKEN", "").strip():
        return {
            "status": "ERROR",
            "mobile": norm,
            "error": "Meesho needs setup: set MEESHO_API_TOKEN (from your NexChecker setup) in Render Environment and redeploy.",
            "registered": False,
            "fresh": False,
            "raw": None,
        }

    try:
        client = MeeshoClient()
        # The upstream Meesho service occasionally answers "timeout" on the
        # first try. Retry briefly instead of reporting a failed check.
        res = client.check_number(norm)
        for _ in range(2):
            if not res.error or "timeout" not in str(res.error).lower():
                break
            time.sleep(1.5)
            res = client.check_number(norm)
        if res.error:
            return {
                "status": "ERROR",
                "mobile": norm,
                "error": res.error,
                "registered": False,
                "fresh": False,
                "raw": res.raw,
            }
        if res.registered:
            status = "REGISTERED"
        elif res.fresh:
            status = "NOT_REGISTERED"
        else:
            return {
                "status": "UNKNOWN",
                "mobile": norm,
                "error": "Indeterminate registration status",
                "registered": False,
                "fresh": False,
                "raw": res.raw,
            }
        return {
            "status": status,
            "mobile": norm,
            "registered": res.registered,
            "fresh": res.fresh,
            "raw": res.raw,
        }
    except Exception as e:
        return {
            "status": "ERROR",
            "mobile": norm,
            "error": f"{type(e).__name__}: {e}",
            "raw": None,
        }


def pretty_print(result: dict) -> None:
    status = result.get("status")
    mobile = result.get("mobile", "")

    if status == "REGISTERED":
        print(
            f"""❰ ✅ 𝗔𝗖𝗖𝗢𝗨𝗡𝗧 𝗙𝗢𝗨𝗡𝗗 🎯 ❱
┏━━━━━━━━━━━━━━━━━━━━┓
✓ sᴛᴀᴛᴜs ʀᴇɢɪsᴛᴇʀᴇᴅ
🎯 ᴘʟᴀᴛғᴏʀᴍ 🛒 ᴍᴇᴇsʜᴏ
📱 ɴᴜᴍʙᴇʀ {mobile}
┗━━━━━━━━━━━━━━━━━━━━┛
🎯 Active Meesho account detected."""
        )
    elif status == "NOT_REGISTERED":
        print(
            f"""❰ ❌ 𝗡𝗢𝗧 𝗥𝗘𝗚𝗜𝗦𝗧𝗘𝗥𝗘𝗗 ❱
┏━━━━━━━━━━━━━━━━━━━━┓
✗ sᴛᴀᴛᴜs ᴜɴʀᴇɢɪsᴛᴇʀᴇᴅ
🎯 ᴘʟᴀᴛғᴏʀᴍ 🛒 ᴍᴇᴇsʜᴏ
📱 ɴᴜᴍʙᴇʀ {mobile}
┗━━━━━━━━━━━━━━━━━━━━┛
✅ No active Meesho account on this number (FRESH)."""
        )
    else:
        print(f"Result: {result}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Meesho silent registration checker")
    ap.add_argument("mobiles", nargs="+", help="10-digit mobile number(s)")
    ap.add_argument("--raw", action="store_true", help="always print full result dict")
    args = ap.parse_args()

    total = len(args.mobiles)
    for i, raw in enumerate(args.mobiles, 1):
        mobile = clean_phone(raw)
        print(f"[{i}/{total}] {mobile} ... ", end="", flush=True)
        result = check_meesho(mobile)
        print(result.get("status", "ERROR"))
        if args.raw or result.get("status") not in ("REGISTERED", "NOT_REGISTERED"):
            print(f"Result: {result}")
        else:
            pretty_print(result)
        if i < total:
            time.sleep(BULK_DELAY)


if __name__ == "__main__":
    main()
