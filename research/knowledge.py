"""Incremental SQLite FTS5 local document index with BM25 search and citations."""

from __future__ import annotations

import contextlib
import html
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .pdf_tool import extract_pdf_pages

_INDEX_EXTS = frozenset({".pdf", ".md", ".txt", ".py", ".json", ".html", ".htm", ".csv", ".toml", ".yaml", ".yml"})
_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".cache", "dist", "build", "runs"})
_BLOCKED_NAMES = frozenset({".env", "id_rsa", "id_ed25519", "credentials.json", "cookies", "login data", "config.toml"})


def default_kb_path() -> Path:
    return Path.home() / ".freefall" / "knowledge.sqlite"


def _chunk_text(text: str, *, chunk_size: int = 850, overlap: int = 120) -> list[str]:
    clean = " ".join((text or "").split())
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]
    chunks: list[str] = []
    start = 0
    step = max(200, chunk_size - overlap)
    while start < len(clean):
        part = clean[start : start + chunk_size].strip()
        if part:
            chunks.append(part)
        if start + chunk_size >= len(clean):
            break
        start += step
    return chunks


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.I | re.S)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return " ".join(html.unescape(txt).split())


def _safe_fts_query(query: str) -> str:
    words = [w for w in re.findall(r"[a-zA-Z0-9]{2,}", (query or "").lower())]
    if not words:
        return ""
    # Use OR so multi-word natural-language questions match richly while BM25 ranks exact hits first
    return " OR ".join(f'"{w}"' for w in words[:8])


class KnowledgeBase:
    """Thread-safe SQLite FTS5 knowledge store for local PDFs and text/code folders."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.path = db_path or default_kb_path()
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
                CREATE TABLE IF NOT EXISTS files (
                    path TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL,
                    chunks INTEGER NOT NULL DEFAULT 0,
                    indexed_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    path UNINDEXED,
                    cite UNINDEXED,
                    content
                )
                """
            )
            conn.commit()

    def _extract_file_chunks(self, path: Path) -> list[tuple[str, str]]:
        """Return list of (citation_label, chunk_text)."""
        ext = path.suffix.lower()
        out: list[tuple[str, str]] = []
        if ext == ".pdf":
            for page_no, page_txt in extract_pdf_pages(path, max_pages=80):
                for ch in _chunk_text(page_txt):
                    out.append((f"{path.name} p.{page_no}", ch))
            return out
        raw = path.read_text(encoding="utf-8", errors="replace")[:120_000]
        if ext in (".html", ".htm"):
            raw = _strip_html(raw)
        for i, ch in enumerate(_chunk_text(raw), start=1):
            out.append((f"{path.name} #{i}", ch))
        return out

    def index_path(self, target: Path, *, max_files: int = 120) -> dict[str, int]:
        """Incrementally index a single file or directory into SQLite FTS5."""
        if not target.exists():
            return {"indexed": 0, "skipped": 0, "errors": 0, "chunks": 0}
        candidates: list[Path] = []
        if target.is_file():
            candidates = [target]
        else:
            for p in target.rglob("*"):
                if len(candidates) >= max_files:
                    break
                if any(part.lower() in _SKIP_DIRS for part in p.parts):
                    continue
                if not p.is_file():
                    continue
                if p.name.lower() in _BLOCKED_NAMES or p.suffix.lower() in {".pem", ".key", ".pfx"}:
                    continue
                if p.suffix.lower() in _INDEX_EXTS:
                    try:
                        if p.stat().st_size <= 8_000_000:
                            candidates.append(p)
                    except OSError:
                        continue

        indexed = 0
        skipped = 0
        errors = 0
        total_chunks = 0
        now = time.time()

        with self._lock, self._connect() as conn:
            for fp in candidates:
                fp_str = str(fp.resolve())
                try:
                    st = fp.stat()
                except OSError:
                    errors += 1
                    continue
                prev = conn.execute("SELECT mtime, size FROM files WHERE path = ?", (fp_str,)).fetchone()
                if prev and abs(float(prev["mtime"]) - st.st_mtime) < 0.01 and int(prev["size"]) == st.st_size:
                    skipped += 1
                    continue
                try:
                    chunks = self._extract_file_chunks(fp)
                except Exception:
                    errors += 1
                    continue
                conn.execute("DELETE FROM chunks_fts WHERE path = ?", (fp_str,))
                if chunks:
                    conn.executemany(
                        "INSERT INTO chunks_fts (path, cite, content) VALUES (?, ?, ?)",
                        [(fp_str, cite, body) for cite, body in chunks],
                    )
                conn.execute(
                    """
                    INSERT INTO files (path, name, mtime, size, chunks, indexed_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET
                        name = excluded.name,
                        mtime = excluded.mtime,
                        size = excluded.size,
                        chunks = excluded.chunks,
                        indexed_at = excluded.indexed_at
                    """,
                    (fp_str, fp.name, st.st_mtime, st.st_size, len(chunks), now),
                )
                indexed += 1
                total_chunks += len(chunks)
            conn.commit()
        return {"indexed": indexed, "skipped": skipped, "errors": errors, "chunks": total_chunks}

    def search(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        fts_q = _safe_fts_query(query)
        if not fts_q:
            return []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT path, cite, snippet(chunks_fts, 2, '', '', '...', 36) AS excerpt,
                       bm25(chunks_fts) AS rank
                FROM chunks_fts
                WHERE chunks_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (fts_q, max(1, min(limit, 10))),
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self) -> dict[str, int]:
        with self._lock, self._connect() as conn:
            f_cnt = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            c_cnt = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
            return {"files": int(f_cnt), "chunks": int(c_cnt)}
