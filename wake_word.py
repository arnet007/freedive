"""Offline wake-word matcher and prefix stripper for 'Hey Nandi'."""

from __future__ import annotations

import re

DEFAULT_WAKE_PHRASE = "Hey Nandi"

# Covers common Whisper phonetic transcriptions of "Hey Nandi" (English & Indian English)
_NANDI_ALT = (
    r"(?:nandiya|nandiye|nandia|nandya|nandhi|nandini|nandie|nandee|nandi|"
    r"nandy|nundiya|nundee|nundy|nande|nan\s+di|nan\s+dee|non\s+di)"
)
_WAKE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        rf"^(?:[\s,.\-!\"']*)(?:oh|ah|um|uh|hey|hay|hi|he|a|ok|okay|yo)?[\s,.\-]*"
        rf"{_NANDI_ALT}(?:'s)?\b[\s,.\-:!\"']*",
        re.I,
    ),
    re.compile(
        rf"\b(?:hey|hay|hi|he|ok|okay)\s+{_NANDI_ALT}(?:'s)?\b[\s,.\-:!\"']*",
        re.I,
    ),
    # Devanagari transcription if Whisper auto-detects Hindi ("हे नंदी" / "नंदिया" / "नंदी")
    re.compile(r"^(?:हे|हाय|हलो|ओ|अरे)?\s*(?:नंदिया|नांदी|नंदी)[\s,।\-:!]*"),
]


def match_wake_word(text: str, custom_phrase: str = "") -> tuple[bool, str]:
    """Check if transcript contains 'Hey Nandi' (or custom phrase).

    Returns (matched, remainder_command).
    If matched with empty remainder, user just called the wake word and expects follow-up listening.
    """
    raw = (text or "").strip()
    if not raw:
        return False, ""

    if custom_phrase and custom_phrase.strip().lower() != DEFAULT_WAKE_PHRASE.lower():
        cp = re.escape(custom_phrase.strip())
        m = re.search(rf"\b{cp}\b[\s,.\-:!]*", raw, re.I)
        if m:
            rest = raw[m.end():].strip()
            return True, rest

    for pat in _WAKE_PATTERNS:
        m = pat.search(raw)
        if m:
            rest = raw[m.end():].strip()
            return True, rest
    return False, ""


def is_wake_only(remainder: str) -> bool:
    """True when the user only said 'Hey Nandi' without a trailing command yet."""
    clean = re.sub(r"[^a-zA-Z0-9\u0900-\u097F]+", "", remainder or "")
    return len(clean) < 2
