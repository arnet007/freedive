"""Short-term dialogue & app ContextMemory with secret/PII redaction (Jiwa-inspired)."""

from __future__ import annotations

import re
import threading
import time
from typing import Any

_MAX_ENTRIES = 16
_TTL_SECONDS = 30 * 60  # 30 minutes rolling dialogue window

# Patterns that must never be stored in dialogue context (mirrors Jiwa context-memory.js)
_SECRET_RE = re.compile(
    r"(?:"
    r"\b(?:sk-|nvapi-|AIza|ghp_|gho_|xox[baprs]-)[A-Za-z0-9_\-]{8,}|"
    r"\b(?:password|passcode|api[_\s-]?key|secret|bearer|token|otp|verification\s+code|pin|ssn|cvv|card\s+number|aadhaar)\b|"
    r"(?:\d[ -]?){12,19}"
    r")",
    re.I,
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


def redact_secrets(text: str) -> str:
    """Redact API keys, tokens, emails, and long card/ID digit runs before logging or storing."""
    if not text:
        return ""
    out = re.sub(r"\b(?:sk-|nvapi-|AIza|ghp_|gho_|xox[baprs]-)[A-Za-z0-9_\-]{8,}", "[REDACTED_KEY]", text)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = re.sub(r"\b(?:\d[ -]?){12,19}\b", "[REDACTED_NUMBER]", out)
    return out


def safe_excerpt(value: str, max_len: int = 260) -> str:
    """Keep short, safe dialogue only; drop sensitive prompts containing secrets/passwords/OTPs."""
    raw = " ".join((value or "").strip().split())
    if not raw or len(raw) > 480:
        return ""
    if _SECRET_RE.search(raw):
        return ""
    if re.search(r"पासवर्ड|ओटीपी|सीक्रेट", raw):
        return ""
    cleaned = _EMAIL_RE.sub("[email]", raw)
    return cleaned[:max_len]


class ContextMemory:
    """Thread-safe rolling buffer of recent voice/text exchanges and opened apps."""

    def __init__(self, *, max_entries: int = _MAX_ENTRIES, ttl_s: float = _TTL_SECONDS) -> None:
        self._max = max_entries
        self._ttl = ttl_s
        self._lock = threading.Lock()
        self._entries: list[dict[str, Any]] = []

    def _prune_unlocked(self, now: float) -> None:
        cutoff = now - self._ttl
        self._entries = [e for e in self._entries if float(e.get("at", 0.0)) >= cutoff][-self._max:]

    def record_exchange(self, user_text: str, reply_text: str = "", *, source: str = "") -> None:
        q = safe_excerpt(user_text)
        if not q:
            return
        a = safe_excerpt(reply_text)
        now = time.monotonic()
        with self._lock:
            self._entries.append({"kind": "turn", "q": q, "a": a, "src": source, "at": now})
            self._prune_unlocked(now)

    def record_app(self, app_name: str) -> None:
        name = re.sub(r"[^a-zA-Z0-9 ._-]+", "", (app_name or "").strip()).lower()[:32]
        if not name:
            return
        now = time.monotonic()
        with self._lock:
            self._entries.append({"kind": "app", "app": name, "at": now})
            self._prune_unlocked(now)

    def record_layout(self, layout_spec: dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            self._entries.append({"kind": "layout", "layout": dict(layout_spec), "at": now})
            self._prune_unlocked(now)

    def recent_turns(self, limit: int = 4) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            self._prune_unlocked(now)
            turns = [e for e in self._entries if e.get("kind") == "turn"]
            return list(turns[-limit:])

    def recent_apps(self, limit: int = 2) -> list[str]:
        now = time.monotonic()
        with self._lock:
            self._prune_unlocked(now)
            seen: list[str] = []
            for e in reversed(self._entries):
                if e.get("kind") == "app":
                    nm = str(e["app"])
                    if nm not in seen:
                        seen.append(nm)
                    if len(seen) >= limit:
                        break
            return seen

    def last_app(self) -> str | None:
        apps = self.recent_apps(limit=1)
        return apps[0] if apps else None

    def last_layout(self) -> dict[str, Any] | None:
        now = time.monotonic()
        with self._lock:
            self._prune_unlocked(now)
            for e in reversed(self._entries):
                if e.get("kind") == "layout":
                    return dict(e["layout"])
            return None

    def last_answer(self) -> str | None:
        now = time.monotonic()
        with self._lock:
            self._prune_unlocked(now)
            for e in reversed(self._entries):
                if e.get("kind") == "turn" and e.get("a"):
                    return str(e["a"])
            return None

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def format_recent_context(self, limit: int = 3) -> str:
        """Compact recent-turn summary attached to router/GUI prompts so 'that/it/both' resolves."""
        turns = self.recent_turns(limit=limit)
        if not turns:
            return ""
        parts: list[str] = []
        for t in turns:
            line = f"User: {t['q']}"
            if t.get("a"):
                line += f" -> Assistant: {t['a'][:140]}"
            parts.append(line)
        return "[Recent context: " + " | ".join(parts) + "]"
