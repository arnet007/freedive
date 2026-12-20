"""PDF page extraction with exact page citations using pypdf."""

from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader


def extract_pdf_pages(path: Path, *, max_pages: int = 80) -> list[tuple[int, str]]:
    """Return list of (1-indexed page_number, cleaned_text) tuples."""
    reader = PdfReader(str(path))
    pages: list[tuple[int, str]] = []
    limit = min(len(reader.pages), max(1, max_pages))
    for i in range(limit):
        try:
            raw = reader.pages[i].extract_text() or ""
        except Exception:
            raw = ""
        clean = " ".join(raw.split())
        if clean:
            pages.append((i + 1, clean))
    return pages


def read_pdf_range(
    path: Path,
    *,
    start_page: int = 1,
    end_page: int | None = None,
    max_chars: int = 4000,
) -> str:
    """Read a page range from a PDF and format with [filename p.N] citations."""
    if not path.exists() or not path.is_file():
        return f"PDF not found: {path}"
    reader = PdfReader(str(path))
    total = len(reader.pages)
    s = max(1, min(int(start_page), total))
    e = total if end_page is None else max(s, min(int(end_page), total))
    out: list[str] = [f"{path.name} ({total} pages total, showing p.{s}-{e}):"]
    budget = max(300, max_chars)
    used = 0
    for page_no in range(s, e + 1):
        try:
            txt = " ".join((reader.pages[page_no - 1].extract_text() or "").split())
        except Exception as exc:
            txt = f"[extract error: {exc}]"
        if not txt:
            continue
        snippet = txt[: max(120, budget - used)]
        out.append(f"[{path.name} p.{page_no}] {snippet}")
        used += len(snippet)
        if used >= budget:
            break
    return "\n\n".join(out)
