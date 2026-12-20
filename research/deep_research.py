"""Multi-hop web research with real source URLs, inline citations, and saved Markdown reports."""

from __future__ import annotations

import concurrent.futures
import html
import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx

_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
_RESEARCH_MODEL = "google/gemini-3.5-flash-lite"


def research_dir() -> Path:
    return Path.home() / ".freefall" / "research"


def _load_or_key() -> str:
    if k := os.environ.get("OPENROUTER_API_KEY"):
        return k
    try:
        from env_utils import load_windows_env

        return str(load_windows_env().get("OPENROUTER_API_KEY") or "")
    except Exception:
        return ""


def _unwrap_ddg_url(href: str) -> str:
    href = html.unescape(href or "").strip()
    if href.startswith("//"):
        href = "https:" + href
    if "duckduckgo.com/l/" in href:
        qs = parse_qs(urlparse(href).query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    return href


def _ddg_search(query: str, *, max_results: int = 4) -> list[dict[str, str]]:
    """Return list of {title, url, snippet} from DuckDuckGo Lite HTML."""
    r = httpx.get(
        f"https://lite.duckduckgo.com/lite/?q={quote_plus(query)}",
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Freedive/1.0"},
        timeout=8.0,
        follow_redirects=True,
    )
    r.raise_for_status()
    body = r.text
    anchors = re.findall(
        r'<a[^>]+href=[\'"]([^\'"]+)[\'"][^>]*class=[\'"]result-link[\'"][^>]*>(.*?)</a>'
        r'|<a[^>]+class=[\'"]result-link[\'"][^>]*href=[\'"]([^\'"]+)[\'"][^>]*>(.*?)</a>',
        body,
        re.I | re.S,
    )
    snippets = re.findall(r'<td[^>]+class=[\'"]result-snippet[\'"][^>]*>(.*?)</td>', body, re.I | re.S)
    results: list[dict[str, str]] = []
    for i, m in enumerate(anchors):
        raw_href = m[0] or m[2]
        raw_title = m[1] or m[3]
        url = _unwrap_ddg_url(raw_href)
        if not url.startswith(("http://", "https://")):
            continue
        title = html.unescape(re.sub(r"<[^>]+>", "", raw_title)).strip()
        snip = html.unescape(re.sub(r"<[^>]+>", "", snippets[i])).strip() if i < len(snippets) else ""
        results.append({"title": " ".join(title.split()), "url": url, "snippet": " ".join(snip.split())[:240]})
        if len(results) >= max_results:
            break
    return results


def _fetch_page_text(url: str, *, max_chars: int = 2400) -> str:
    try:
        r = httpx.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Freedive/1.0"},
            timeout=6.0,
            follow_redirects=True,
        )
        ctype = (r.headers.get("content-type") or "").lower()
        if "html" not in ctype and "text" not in ctype:
            return ""
        raw = re.sub(r"<(script|style|noscript|nav|footer|header)[^>]*>.*?</\1>", " ", r.text, flags=re.I | re.S)
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        text = " ".join(text.split())
        return text[:max_chars]
    except Exception:
        return ""


def _llm_chat(messages: list[dict[str, str]], *, key: str, max_tokens: int = 500) -> str:
    r = httpx.post(
        _OPENROUTER_URL,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={"model": _RESEARCH_MODEL, "max_tokens": max_tokens, "messages": messages},
        timeout=18.0,
    )
    r.raise_for_status()
    return str((((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "")).strip()


def _plan_queries(topic: str, key: str) -> list[str]:
    if not key:
        return [topic]
    try:
        raw = _llm_chat(
            [
                {
                    "role": "system",
                    "content": "Return ONLY a JSON array of 2 to 3 focused web search queries to thoroughly research the topic.",
                },
                {"role": "user", "content": topic},
            ],
            key=key,
            max_tokens=120,
        )
        m = re.search(r"\[.*\]", raw, re.S)
        if m:
            arr = json.loads(m.group(0))
            if isinstance(arr, list):
                cleaned = [str(q).strip() for q in arr if str(q).strip()][:3]
                if cleaned:
                    return cleaned
    except Exception:
        pass
    return [topic]


def run_deep_research(topic: str, *, max_sources: int = 4, out_dir: Path | None = None) -> dict[str, Any]:
    """Run 2-hop web research, synthesize a cited Markdown report, and save it."""
    clean_topic = " ".join((topic or "").strip().split())
    if not clean_topic:
        raise ValueError("Empty research topic.")
    key = _load_or_key()
    t0 = time.monotonic()

    # Hop 1: plan & run focused queries
    queries = _plan_queries(clean_topic, key)
    seen_urls: set[str] = set()
    sources: list[dict[str, str]] = []
    for q in queries:
        try:
            for item in _ddg_search(q, max_results=3):
                u = item["url"]
                if u in seen_urls:
                    continue
                seen_urls.add(u)
                sources.append(item)
                if len(sources) >= max_sources + 2:
                    break
        except Exception:
            continue

    top_sources = sources[: max(1, min(max_sources, 6))]
    if not top_sources:
        return {
            "topic": clean_topic,
            "summary": f"No web sources found for '{clean_topic}'.",
            "report_path": "",
            "sources": [],
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    # Hop 2: fetch full page excerpts concurrently
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        excerpts = list(ex.map(lambda s: _fetch_page_text(s["url"]), top_sources))

    context_blocks: list[str] = []
    for idx, (src, body) in enumerate(zip(top_sources, excerpts), start=1):
        txt = body or src.get("snippet", "")
        context_blocks.append(f"[{idx}] {src['title']}\nURL: {src['url']}\nExcerpt: {txt[:1800]}")
    joined_ctx = "\n\n".join(context_blocks)

    report_body = ""
    spoken_summary = ""
    if key:
        try:
            report_body = _llm_chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "Write a clear, concise research brief using ONLY the provided numbered sources. "
                            "Cite claims inline like [1], [2]. Structure with a 2-sentence Overview followed by 3-6 crisp bullet findings. "
                            "Do not invent facts or links."
                        ),
                    },
                    {"role": "user", "content": f"Topic: {clean_topic}\n\nSources:\n{joined_ctx}"},
                ],
                key=key,
                max_tokens=520,
            )
            spoken_summary = _llm_chat(
                [
                    {
                        "role": "system",
                        "content": "Summarize this research brief in 2 short plain-English sentences suitable for speaking aloud (no markdown, no brackets, no emojis).",
                    },
                    {"role": "user", "content": report_body},
                ],
                key=key,
                max_tokens=110,
            )
        except Exception:
            report_body = ""

    if not report_body:
        report_body = "\n".join(f"- **{s['title']}** [{i}]: {s['snippet']}" for i, s in enumerate(top_sources, start=1))
    if not spoken_summary:
        spoken_summary = f"Researched {clean_topic} across {len(top_sources)} sources and saved a cited report."

    # Save Markdown report with numbered citations
    target_dir = out_dir or research_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", clean_topic.lower()).strip("-")[:48] or "research"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_file = target_dir / f"{stamp}-{slug}.md"

    ref_lines = [f"{i}. [{s['title']}]({s['url']})" for i, s in enumerate(top_sources, start=1)]
    md = "\n".join(
        [
            f"# Research: {clean_topic}",
            "",
            f"Generated: `{time.strftime('%Y-%m-%d %H:%M:%S')}` | Queries: `{', '.join(queries)}` | Sources: **{len(top_sources)}**",
            "",
            report_body,
            "",
            "## Sources",
            "",
            *ref_lines,
            "",
        ]
    )
    out_file.write_text(md, encoding="utf-8")

    return {
        "topic": clean_topic,
        "summary": spoken_summary,
        "report_path": str(out_file),
        "sources": top_sources,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }
