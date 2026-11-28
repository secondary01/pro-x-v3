"""OTP Extraction & Confidence Scoring Service."""
from __future__ import annotations
import re

OTP_PATTERNS = [
    (re.compile(r"\b(?:otp|one[\s-]?time\s+pass(?:word|code))\D{0,20}(\d{4,8})\b", re.I), 1.0),
    (re.compile(r"\b(\d{4,8})\D{0,25}(?:is\s+your|is\s+the)\s+(?:otp|code)\b", re.I), 0.95),
    (re.compile(r"verif(?:y|ication)\s+code\D{0,15}(\d{4,8})", re.I), 0.95),
    (re.compile(r"\buse\s+(\d{4,8})\s+to\s+(?:log\s*in|login|verify|sign\s*in)\b", re.I), 0.90),
]


def extract_otp(message: str) -> tuple[str | None, float]:
    for pattern, confidence in OTP_PATTERNS:
        match = pattern.search(message or "")
        if match:
            return match.group(1), confidence
    return None, 0.0
