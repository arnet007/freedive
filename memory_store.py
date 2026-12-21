"""Persistent SQLite memory and per-action approval store for Freedive."""

from __future__ import annotations

import contextlib
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path

_RE_STOP = frozenset(
    {
        "the", "a", "an", "to", "of", "in", "on", "for", "with", "is", "are", "be",
        "and", "or", "my", "me", "i", "it", "this", "that", "as", "at", "by", "from",
        "please", "can", "you", "do", "what", "how", "when", "where", "who",
    }
)
_RE_CONFIRM_PREFIX = re.compile(r"^\[confirm\]\s*", re.I)
_RE_ALLOW_SUFFIX = re.compile(r"\s*\([^)]*\)\s*\.?\s*(?:Allow\?|Run it\?.*)?$", re.I)
_RE_CLICK_COORDS = re.compile(r"^(click|double|move|drag)\s+\d+\s+\d+(?:\s+(left|right|middle))?\b", re.I)
_RE_PRESS = re.compile(r"^(press|hotkey)\s+([a-z0-9_+ -]+)$", re.I)

_RE_REMEMBER = re.compile(r"^(?:please\s+)?remember(?:\s+that|\s*:)\s+(.+)$", re.I)
_RE_FORGET = re.compile(r"^(?:please\s+)?forget(?:\s+about|\s+that|\s*:)?\s+(.+)$", re.I)
_RE_LIST_MEM = re.compile(r"^(?:what do you remember|list memories|show memories|my memories)\??$", re.I)


def default_db_path() -> Path:
    return Path.home() / ".freefall" / "memory.sqlite"


def normalize_approval_pattern(confirm_text: str) -> str:
    """Turn a verbose confirmation prompt into a canonical, safe approval key."""
    raw = " ".join((confirm_text or "").strip().split())
    raw = _RE_CONFIRM_PREFIX.sub("", raw)
    # Preserve named target in parens for click if short and non-reason
    target_match = re.search(r"\(([^()]{1,40})\)", raw)
    core = _RE_ALLOW_SUFFIX.sub("", raw).strip()
    core = re.sub(r"\.\s*Allow\?$", "", core, flags=re.I).strip()

    if m := _RE_PRESS.match(core):
        verb = m.group(1).lower()
        combo = "+".join(part.strip().lower() for part in m.group(2).replace(" ", "+").split("+") if part.strip())
        return f"{verb} {combo}"

    if m := _RE_CLICK_COORDS.match(core):
        verb = m.group(1).lower()
        btn = (m.group(2) or "left").lower()
        if target_match:
            reason = target_match.group(1).strip().lower()
            # Ignore generic safety reasons; use specific target labels
            if not any(k in reason for k in ("unknown", "focused", "quits", "closes", "risk", "submit", "delete")):
                return f"{verb} {btn} ({reason})"
        return f"{verb} {btn}"

    if core.lower().startswith(("shell:", "python:")):
        return core.lower()[:80]

    return core.lower()[:80]


def _keywords(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{2,}", (text or "").lower())
    return {w for w in words if w not in _RE_STOP}


class MemoryStore:
    """Thread-safe SQLite store for user memories and 'Always allow' approval rules."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.path = db_path or default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pattern TEXT NOT NULL UNIQUE,
                    label TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.commit()

    # ── Persistent Memories ────────────────────────────────────────────────

    def add_memory(self, text: str, tags: str = "") -> int:
        clean = " ".join((text or "").strip().split())
        if not clean:
            return 0
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM memories WHERE lower(text) = lower(?) LIMIT 1",
                (clean,),
            ).fetchone()
            if row:
                conn.execute("UPDATE memories SET updated_at = ?, tags = ? WHERE id = ?", (now, tags, row["id"]))
                conn.commit()
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO memories (text, tags, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (clean, tags.strip(), now, now),
            )
            conn.commit()
            return int(cur.lastrowid or 0)

    def list_memories(self, limit: int = 50) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, text, tags, updated_at FROM memories ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def forget_memory(self, query_or_id: str) -> int:
        q = (query_or_id or "").strip()
        if not q:
            return 0
        with self._lock, self._connect() as conn:
            if q.isdigit():
                cur = conn.execute("DELETE FROM memories WHERE id = ?", (int(q),))
            else:
                cur = conn.execute("DELETE FROM memories WHERE lower(text) LIKE ?", (f"%{q.lower()}%",))
            conn.commit()
            return int(cur.rowcount or 0)

    def recall(self, query: str, limit: int = 5) -> list[str]:
        rows = self.list_memories(limit=100)
        if not rows:
            return []
        q_keys = _keywords(query)
        scored: list[tuple[int, float, str]] = []
        for row in rows:
            txt = row["text"]
            m_keys = _keywords(txt + " " + row.get("tags", ""))
            overlap = len(q_keys & m_keys)
            if overlap > 0:
                scored.append((overlap, float(row["updated_at"]), txt))
        if scored:
            scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return [item[2] for item in scored[:limit]]
        return []

    def format_prompt_context(self, query: str, limit: int = 4) -> str:
        items = self.recall(query, limit=limit)
        if not items:
            return ""
        joined = "; ".join(items)
        return f"[User memory: {joined}]"

    def handle_memory_command(self, text: str) -> str | None:
        clean = " ".join((text or "").strip().split())
        if not clean:
            return None
        if m := _RE_REMEMBER.match(clean):
            fact = m.group(1).strip().rstrip(".")
            if fact:
                self.add_memory(fact)
                return f"Remembered: {fact}"
        if m := _RE_FORGET.match(clean):
            target = m.group(1).strip().rstrip(".")
            if target:
                removed = self.forget_memory(target)
                return f"Forgot {removed} matching memory item(s)." if removed else f"No memory matched '{target}'."
        if _RE_LIST_MEM.match(clean):
            items = self.list_memories(limit=10)
            if not items:
                return "No saved memories yet. Say 'remember that ...' to save one."
            lines = [f"#{r['id']}: {r['text']}" for r in items]
            return "Saved memories: " + " | ".join(lines)
        return None

    # ── Persistent Approvals ("Always Allow") ──────────────────────────────

    def always_allow(self, confirm_text: str, label: str = "") -> str:
        pattern = normalize_approval_pattern(confirm_text)
        if not pattern:
            return ""
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO approvals (pattern, label, created_at, hit_count)
                VALUES (?, ?, ?, 0)
                ON CONFLICT(pattern) DO UPDATE SET label = excluded.label
                """,
                (pattern, (label or confirm_text)[:120], now),
            )
            conn.commit()
        return pattern

    def is_auto_allowed(self, confirm_text: str) -> tuple[bool, str]:
        pattern = normalize_approval_pattern(confirm_text)
        if not pattern:
            return False, ""
        # Never blindly auto-approve unrestricted click without target or arbitrary type commands
        if pattern in ("click left", "click right", "click middle") or pattern.startswith("type "):
            return False, pattern
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id FROM approvals WHERE pattern = ? LIMIT 1", (pattern,)).fetchone()
            if row:
                conn.execute("UPDATE approvals SET hit_count = hit_count + 1 WHERE id = ?", (row["id"],))
                conn.commit()
                return True, pattern
        return False, pattern

    def list_approvals(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, pattern, label, hit_count, created_at FROM approvals ORDER BY hit_count DESC, created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def remove_approval(self, pattern: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM approvals WHERE lower(pattern) = lower(?)", (pattern.strip(),))
            conn.commit()
            return int(cur.rowcount or 0)

    def clear_approvals(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM approvals")
            conn.commit()
            return int(cur.rowcount or 0)
