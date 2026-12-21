"""Offline wake-word matcher and prefix stripper for 'Hey Nandi'."""

from __future__ import annotations

from difflib import SequenceMatcher
import re

DEFAULT_WAKE_PHRASE = "Hey Nandi"

# Covers common Whisper phonetic transcriptions of "Hey Nandi" (English, Indian English, & short-clip auto-detect)
_NANDI_ALT = (
    r"(?:nandiya|nandiye|nandia|nandya|nandhi|nandini|nandie|nandee|nandi|"
    r"nandy|nanti|nandi's|nundiya|nundee|nundy|nande|nan\s+di|nan\s+dee|non\s+di)"
)
_GREETINGS = {"hey", "hay", "hi", "he", "a", "oh", "ah", "um", "uh", "ok", "okay", "yo", "ya", "ye", "yeah", "ini", "eh", "aye", "ey"}
_WAKE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        rf"^(?:[\s,.\-!\"']*)(?:oh|ah|um|uh|hey|hay|hi|he|a|ok|okay|yo|ya|ye|yeah|ini|eh|aye|ey)?[\s,.\-]*"
        rf"{_NANDI_ALT}(?:'s)?\b[\s,.\-:!\"'?]*",
        re.I,
    ),
    re.compile(
        rf"\b(?:hey|hay|hi|he|ok|okay|ya|ye|yeah|ini)\s+{_NANDI_ALT}(?:'s)?\b[\s,.\-:!\"'?]*",
        re.I,
    ),
    # Devanagari transcription if Whisper auto-detects Hindi ("हे नंदी" / "नंदिया" / "नंदी")
    re.compile(r"^(?:हे|हाय|हलो|ओ|अरे|या)?\s*(?:नंदिया|नांदी|नंदी|नंती)[\s,।\-:!?]*"),
]


def _phonetic_norm(word: str) -> str:
    w = re.sub(r"[^a-z]", "", (word or "").lower())
    w = w.replace("dh", "d").replace("th", "t").replace("t", "d")
    w = re.sub(r"(?:iya|iye|ia|ya|ye|ee|ie|ey|y)$", "i", w)
    w = w.replace("u", "a")
    return w


def _fuzzy_nandi_word(word: str, *, with_greeting: bool) -> bool:
    clean = re.sub(r"[^a-z]", "", (word or "").lower())
    if not clean or len(clean) < 4 or len(clean) > 8:
        return False
    norm = _phonetic_norm(clean)
    if norm == "nandi":
        return True
    ratio = SequenceMatcher(None, norm, "nandi").ratio()
    if with_greeting and ratio >= 0.78:
        return True
    return clean.startswith("n") and ratio >= 0.80


def _fuzzy_match(raw: str) -> tuple[bool, str]:
    tokens = list(re.finditer(r"[A-Za-z']+", raw))
    if not tokens:
        return False, ""
    w0 = tokens[0].group(0)
    w0_low = re.sub(r"[^a-z]", "", w0.lower())
    if _fuzzy_nandi_word(w0, with_greeting=False):
        rest = re.sub(r"^[\s,.\-:!?\"']+", "", raw[tokens[0].end():]).strip()
        return True, rest
    if w0_low in _GREETINGS and len(tokens) >= 2:
        w1 = tokens[1].group(0)
        if _fuzzy_nandi_word(w1, with_greeting=True):
            rest = re.sub(r"^[\s,.\-:!?\"']+", "", raw[tokens[1].end():]).strip()
            return True, rest
    return False, ""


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
        m = re.search(rf"\b{cp}\b[\s,.\-:!?]*", raw, re.I)
        if m:
            rest = raw[m.end():].strip()
            return True, rest

    for pat in _WAKE_PATTERNS:
        m = pat.search(raw)
        if m:
            rest = raw[m.end():].strip()
            return True, rest
    return _fuzzy_match(raw)


def is_wake_only(remainder: str) -> bool:
    """True when the user only said 'Hey Nandi' without a trailing command yet."""
    clean = re.sub(r"[^a-zA-Z0-9\u0900-\u097F]+", "", remainder or "")
    return len(clean) < 2
