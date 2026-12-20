"""OpenJarvis-inspired local PDF tool, SQLite FTS5 knowledge index, and multi-hop deep research."""

from .deep_research import research_dir, run_deep_research
from .knowledge import KnowledgeBase, default_kb_path
from .pdf_tool import extract_pdf_pages, read_pdf_range

__all__ = [
    "extract_pdf_pages",
    "read_pdf_range",
    "KnowledgeBase",
    "default_kb_path",
    "run_deep_research",
    "research_dir",
]
