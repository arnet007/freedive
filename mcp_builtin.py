"""Built-in zero-key MCP stdio server for Freedive (filesystem, web search, git/GitHub, system)."""

from __future__ import annotations

import html
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import httpx

_TRAY_DIR = Path(__file__).resolve().parent
if str(_TRAY_DIR) not in sys.path:
    sys.path.insert(0, str(_TRAY_DIR))

from research import KnowledgeBase, read_pdf_range, run_deep_research  # noqa: E402
from sandbox import check_python_safety, check_shell_safety, run_python_sandbox, run_shell_sandbox  # noqa: E402

_BLOCKED_NAMES = frozenset({".env", "id_rsa", "id_ed25519", "credentials.json", "cookies", "login data"})
_ALLOWED_ROOTS = [
    Path.home().resolve(),
]


def _resolve_user_path(raw: str) -> Path:
    text = (raw or "").strip()
    if not text:
        return Path.home() / "Downloads"
    low = text.lower()
    shortcuts = {
        "downloads": Path.home() / "Downloads",
        "desktop": Path.home() / "Desktop",
        "documents": Path.home() / "Documents",
        "home": Path.home(),
        "projects": Path.home() / "projects",
    }
    if low in shortcuts:
        return shortcuts[low].resolve()
    p = Path(text).expanduser().resolve()
    if not any(p == root or root in p.parents for root in _ALLOWED_ROOTS):
        raise ValueError(f"Path outside user directory is not allowed: {p}")
    return p


def _is_blocked(path: Path) -> bool:
    return path.name.lower() in _BLOCKED_NAMES or path.suffix.lower() in {".pem", ".key", ".pfx"}


def _tool_fs_list(args: dict[str, Any]) -> str:
    folder = _resolve_user_path(str(args.get("path") or "downloads"))
    if not folder.exists() or not folder.is_dir():
        return f"Directory not found: {folder}"
    limit = max(1, min(int(args.get("limit") or 20), 50))
    items = sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    lines: list[str] = []
    for p in items[:limit]:
        if _is_blocked(p):
            continue
        kind = "DIR" if p.is_dir() else f"{p.stat().st_size // 1024}KB"
        lines.append(f"{p.name} ({kind})")
    return f"{folder}: " + (", ".join(lines) if lines else "empty")


def _tool_fs_read(args: dict[str, Any]) -> str:
    path = _resolve_user_path(str(args.get("path") or ""))
    if not path.exists() or not path.is_file():
        return f"File not found: {path}"
    if _is_blocked(path):
        return "Blocked sensitive file."
    max_chars = max(200, min(int(args.get("max_chars") or 2500), 6000))
    return path.read_text(encoding="utf-8", errors="replace")[:max_chars]


def _tool_fs_search(args: dict[str, Any]) -> str:
    folder = _resolve_user_path(str(args.get("path") or "downloads"))
    query = str(args.get("query") or "").strip().lower()
    if not query:
        return "Missing search query."
    if not folder.exists() or not folder.is_dir():
        return f"Directory not found: {folder}"
    hits: list[str] = []
    # Bound depth/count so searches stay fast
    checked = 0
    for p in folder.rglob("*"):
        checked += 1
        if checked > 2500:
            break
        if query in p.name.lower() and not _is_blocked(p):
            try:
                rel = p.relative_to(folder)
            except ValueError:
                rel = p.name
            hits.append(str(rel))
            if len(hits) >= 15:
                break
    return f"Matches in {folder}: " + (", ".join(hits) if hits else "none")


def _tool_web_search(args: dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return "Missing search query."
    max_results = max(1, min(int(args.get("max_results") or 4), 6))
    # DuckDuckGo Lite HTML (zero API key, fast plain HTML)
    try:
        r = httpx.get(
            f"https://lite.duckduckgo.com/lite/?q={quote_plus(query)}",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Freedive/1.0"},
            timeout=7.0,
            follow_redirects=True,
        )
        r.raise_for_status()
        body = r.text
        links = re.findall(r'<a[^>]+class=[\'"]result-link[\'"][^>]*>(.*?)</a>', body, re.I | re.S)
        snippets = re.findall(r'<td[^>]+class=[\'"]result-snippet[\'"][^>]*>(.*?)</td>', body, re.I | re.S)
        results: list[str] = []
        for i in range(min(max_results, len(links))):
            title = html.unescape(re.sub(r"<[^>]+>", "", links[i])).strip()
            snip = html.unescape(re.sub(r"<[^>]+>", "", snippets[i])).strip() if i < len(snippets) else ""
            snip = " ".join(snip.split())[:180]
            results.append(f"{i + 1}. {title} — {snip}" if snip else f"{i + 1}. {title}")
        if results:
            return "\n".join(results)
    except Exception:
        pass
    # Fallback: DuckDuckGo Instant Answer JSON
    try:
        r = httpx.get(
            f"https://api.duckduckgo.com/?q={quote_plus(query)}&format=json&no_html=1&skip_disambig=1",
            timeout=6.0,
        )
        data = r.json()
        abstract = str(data.get("AbstractText") or "").strip()
        if abstract:
            return abstract[:600]
        topics = [str(t.get("Text", "")).strip() for t in data.get("RelatedTopics", []) if isinstance(t, dict) and t.get("Text")]
        if topics:
            return "\n".join(topics[:max_results])
    except Exception as exc:
        return f"Web search failed: {exc}"
    return f"No web results found for '{query}'."


def _run_git(repo_path: Path, git_args: list[str]) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = subprocess.check_output(
        ["git", "-C", str(repo_path), *git_args],
        text=True,
        timeout=6,
        stderr=subprocess.STDOUT,
        creationflags=flags,
    ).strip()
    return out


def _tool_git_status(args: dict[str, Any]) -> str:
    repo = _resolve_user_path(str(args.get("path") or str(Path(__file__).resolve().parent)))
    try:
        branch = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
        st = _run_git(repo, ["status", "-s"])
        return f"{repo.name} ({branch}): " + (st.replace("\n", "; ") if st else "clean")
    except Exception as exc:
        return f"git status failed: {exc}"


def _tool_git_log(args: dict[str, Any]) -> str:
    repo = _resolve_user_path(str(args.get("path") or str(Path(__file__).resolve().parent)))
    count = max(1, min(int(args.get("count") or 5), 15))
    try:
        return _run_git(repo, ["log", f"-n{count}", "--oneline"]) or "No commits."
    except Exception as exc:
        return f"git log failed: {exc}"


def _tool_github_repo_info(args: dict[str, Any]) -> str:
    repo = str(args.get("repo") or "").strip().strip("/")
    repo = re.sub(r"^https?://github\.com/", "", repo, flags=re.I)
    if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        return "Provide repo as 'owner/name', e.g. 'arnet007/freedive'."
    try:
        r = httpx.get(
            f"https://api.github.com/repos/{repo}",
            headers={"User-Agent": "freedive-mcp", "Accept": "application/vnd.github+json"},
            timeout=6.0,
        )
        r.raise_for_status()
        d = r.json()
        return (
            f"{d.get('full_name')}: {d.get('description') or 'no description'} | "
            f"stars={d.get('stargazers_count')} forks={d.get('forks_count')} "
            f"issues={d.get('open_issues_count')} lang={d.get('language')} updated={str(d.get('updated_at', ''))[:10]}"
        )
    except Exception as exc:
        return f"GitHub lookup failed: {exc}"


def _tool_set_wallpaper(args: dict[str, Any]) -> str:
    """Set a local image (or the newest image in Downloads) as Windows desktop wallpaper."""
    import ctypes

    raw = str(args.get("path") or "latest").strip()
    downloads = Path.home() / "Downloads"
    exts = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
    target: Path | None = None

    if not raw or raw.lower() in ("latest", "newest", "last", "downloads"):
        candidates = [p for p in downloads.iterdir() if p.is_file() and p.suffix.lower() in exts] if downloads.exists() else []
        if not candidates:
            return "No image files found in Downloads."
        target = max(candidates, key=lambda p: p.stat().st_mtime)
    else:
        cand = Path(raw)
        if not cand.is_absolute():
            cand = downloads / raw
        target = _resolve_user_path(str(cand))
        if not target.exists() or not target.is_file():
            # Try fuzzy substring match inside Downloads
            low = raw.lower()
            matches = [p for p in downloads.iterdir() if p.is_file() and p.suffix.lower() in exts and low in p.name.lower()] if downloads.exists() else []
            if matches:
                target = max(matches, key=lambda p: p.stat().st_mtime)
            else:
                return f"Image not found: {raw}"

    if target.suffix.lower() not in exts:
        return f"Unsupported image format: {target.name}"

    apply_path = target
    # Windows SystemParametersInfoW does not support WebP natively — convert to PNG cache
    if target.suffix.lower() == ".webp":
        from PIL import Image

        out_dir = Path.home() / ".freefall" / "cache"
        out_dir.mkdir(parents=True, exist_ok=True)
        apply_path = out_dir / "wallpaper_current.png"
        Image.open(target).convert("RGB").save(apply_path, format="PNG")

    ok = ctypes.windll.user32.SystemParametersInfoW(20, 0, str(apply_path.resolve()), 3)
    if not ok:
        return f"Windows failed to set wallpaper: {target.name}"
    return f"Desktop wallpaper set to {target.name}."


def _tool_pdf_read(args: dict[str, Any]) -> str:
    raw_path = str(args.get("path") or "").strip()
    if not raw_path:
        return "Provide a PDF path or filename in Downloads."
    cand = Path(raw_path)
    if not cand.is_absolute():
        cand = Path.home() / "Downloads" / raw_path
    path = _resolve_user_path(str(cand))
    if not path.exists() and not Path(raw_path).is_absolute():
        # Try Documents fallback
        alt = _resolve_user_path(str(Path.home() / "Documents" / raw_path))
        if alt.exists():
            path = alt
    start_p = int(args.get("start_page") or 1)
    end_p = int(args["end_page"]) if args.get("end_page") is not None else start_p + 1
    return read_pdf_range(path, start_page=start_p, end_page=end_p, max_chars=3500)


def _tool_kb_index(args: dict[str, Any]) -> str:
    folder = _resolve_user_path(str(args.get("path") or "documents"))
    kb = KnowledgeBase()
    res = kb.index_path(folder, max_files=int(args.get("max_files") or 120))
    st = kb.stats()
    return (
        f"Indexed {res['indexed']} file(s) ({res['chunks']} chunks), skipped {res['skipped']} unchanged, "
        f"{res['errors']} errors. Total index: {st['files']} files, {st['chunks']} chunks."
    )


def _tool_kb_search(args: dict[str, Any]) -> str:
    query = str(args.get("query") or "").strip()
    if not query:
        return "Missing search query."
    kb = KnowledgeBase()
    hits = kb.search(query, limit=max(1, min(int(args.get("limit") or 4), 8)))
    if not hits:
        st = kb.stats()
        if st["files"] == 0:
            return "Knowledge index is empty. Call kb_index on Documents or Downloads first."
        return f"No indexed document matches for '{query}'."
    return "\n".join(f"[{h['cite']}] {h['excerpt']}" for h in hits)


def _tool_deep_research(args: dict[str, Any]) -> str:
    topic = str(args.get("topic") or "").strip()
    if not topic:
        return "Missing research topic."
    res = run_deep_research(topic, max_sources=int(args.get("max_sources") or 4))
    path_note = f"\nReport saved: {res['report_path']}" if res.get("report_path") else ""
    src_note = f"\nSources: {len(res.get('sources') or [])} ({res['elapsed_ms']} ms)"
    return f"{res['summary']}{src_note}{path_note}"


def _tool_shell_exec(args: dict[str, Any]) -> str:
    cmd = str(args.get("command") or "").strip()
    allowed, read_only, reason = check_shell_safety(cmd)
    if not allowed:
        return f"Blocked: {reason}"
    if not read_only:
        return f"Approval required: run '{cmd}' explicitly via 'shell: {cmd}' in Freedive."
    return run_shell_sandbox(cmd).full_text()


def _tool_code_interpreter(args: dict[str, Any]) -> str:
    code = str(args.get("code") or "").strip()
    allowed, read_only, reason = check_python_safety(code)
    if not allowed:
        return f"Blocked: {reason}"
    if not read_only:
        return f"Approval required: run mutating Python explicitly via 'python: {code}' in Freedive."
    return run_python_sandbox(code).full_text()


def _tool_volume_control(args: dict[str, Any]) -> str:
    from system_control import adjust_volume, get_volume, set_mute, set_volume

    act = str(args.get("action") or "get").strip().lower()
    val = args.get("value")
    if act == "get":
        lvl, muted = get_volume()
        return f"Volume is {lvl}% ({'muted' if muted else 'unmuted'})."
    if act == "set":
        return set_volume(int(val if val is not None else 50))
    if act == "up":
        return adjust_volume(abs(int(val if val is not None else 10)))
    if act == "down":
        return adjust_volume(-abs(int(val if val is not None else 10)))
    if act == "mute":
        return set_mute(True)
    if act == "unmute":
        return set_mute(False)
    if act == "toggle_mute":
        return set_mute(None)
    return f"Unknown volume action: {act}"


def _tool_media_control(args: dict[str, Any]) -> str:
    from system_control import media_action

    return media_action(str(args.get("action") or "play_pause"))


def _tool_brightness_control(args: dict[str, Any]) -> str:
    from system_control import adjust_brightness, get_brightness, set_brightness

    act = str(args.get("action") or "get").strip().lower()
    val = args.get("value")
    if act == "get":
        b = get_brightness()
        return f"Brightness is {b}%." if b is not None else "Brightness control unavailable."
    if act == "set":
        return set_brightness(int(val if val is not None else 50))
    if act == "up":
        return adjust_brightness(abs(int(val if val is not None else 15)))
    if act == "down":
        return adjust_brightness(-abs(int(val if val is not None else 15)))
    return f"Unknown brightness action: {act}"


def _tool_take_screenshot(_args: dict[str, Any]) -> str:
    from system_control import take_screenshot

    return take_screenshot(save_file=True, to_clipboard=True)


def _tool_open_app(args: dict[str, Any]) -> str:
    from system_control import open_app

    _ok, reply = open_app(str(args.get("name") or ""))
    return reply


def _tool_window_control(args: dict[str, Any]) -> str:
    from window_control import snap_window, swap_windows, tile_windows, undo_layout, window_action

    act = str(args.get("action") or "").strip().lower()
    target = str(args.get("target") or "active").strip()
    targets = args.get("targets") or []
    monitor = int(args["monitor"]) if args.get("monitor") else None
    if act in ("snap_left", "left"):
        return snap_window(target, "left", monitor=monitor)
    if act in ("snap_right", "right"):
        return snap_window(target, "right", monitor=monitor)
    if act == "side_by_side":
        return tile_windows([str(t) for t in targets], mode="side_by_side", monitor=monitor)
    if act == "grid":
        return tile_windows([str(t) for t in targets], mode="grid", monitor=monitor)
    if act == "swap":
        return swap_windows(monitor=monitor)
    if act == "undo":
        return undo_layout()
    if act in ("minimize", "maximize", "restore", "close"):
        return window_action(target, act)
    return f"Unknown window action: {act}"


def _tool_browser_tab_control(args: dict[str, Any]) -> str:
    from browser_tabs import close_tab, new_tab, reopen_tab, switch_tab

    act = str(args.get("action") or "").strip().lower()
    target = str(args.get("target") or "current").strip().lower()
    browser = str(args.get("browser") or "").strip().lower()
    if act == "new":
        return new_tab(browser)
    if act == "reopen":
        return reopen_tab(browser)
    if act == "switch":
        return switch_tab(target, browser)
    if act == "close" and target in ("current", "last"):
        return close_tab(target, browser)
    if act == "close" and target.startswith("index:"):
        return close_tab(target, browser)
    return "Bulk tab closes (all/others/left/right) require user confirmation."


def _tool_lock_pc(_args: dict[str, Any]) -> str:
    from system_control import lock_pc

    return lock_pc()


def _tool_system_status(_args: dict[str, Any]) -> str:
    ps = (
        "$cpu=(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average;"
        "$os=Get-CimInstance Win32_OperatingSystem;"
        "$ramUsed=[math]::Round(($os.TotalVisibleMemorySize-$os.FreePhysicalMemory)/1MB,1);"
        "$ramTot=[math]::Round($os.TotalVisibleMemorySize/1MB,1);"
        "$d=Get-PSDrive C;"
        "$free=[math]::Round($d.Free/1GB,1);"
        "$bat=Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Select-Object -First 1;"
        "$bs=if($bat){\", Battery $($bat.EstimatedChargeRemaining)%\"}else{''};"
        "Write-Output \"CPU $([math]::Round($cpu))% | RAM ${ramUsed}/${ramTot} GB | C: ${free} GB free${bs}\""
    )
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            timeout=6,
            creationflags=flags,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception as exc:
        return f"System status failed: {exc}"


TOOLS: list[dict[str, Any]] = [
    {
        "name": "fs_list",
        "description": "List recent files in a user directory (shortcuts: downloads, desktop, documents, home, projects).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Folder path or shortcut like 'downloads' or 'desktop'."},
                "limit": {"type": "integer", "description": "Max entries to return (default 15)."},
            },
        },
        "fn": _tool_fs_list,
    },
    {
        "name": "fs_read",
        "description": "Read the text contents of a local file inside the user's home directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Full path to file inside user directory."},
                "max_chars": {"type": "integer", "description": "Max characters to read."},
            },
            "required": ["path"],
        },
        "fn": _tool_fs_read,
    },
    {
        "name": "fs_search",
        "description": "Search filenames inside a user folder (e.g., find a PDF or image in Downloads).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Substring to match in filenames."},
                "path": {"type": "string", "description": "Folder shortcut or path (default 'downloads')."},
            },
            "required": ["query"],
        },
        "fn": _tool_fs_search,
    },
    {
        "name": "web_search",
        "description": "Search the live web for current facts, news, documentation, prices, or answers without opening Chrome.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Web search query."},
                "max_results": {"type": "integer", "description": "Number of results (1-6)."},
            },
            "required": ["query"],
        },
        "fn": _tool_web_search,
    },
    {
        "name": "git_status",
        "description": "Check branch and modified files in a local git repo (defaults to freefall-tray).",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Path to git repository."}},
        },
        "fn": _tool_git_status,
    },
    {
        "name": "git_log",
        "description": "Show recent commits in a local git repo (defaults to freefall-tray).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to git repository."},
                "count": {"type": "integer", "description": "Number of commits (default 5)."},
            },
        },
        "fn": _tool_git_log,
    },
    {
        "name": "github_repo_info",
        "description": "Fetch live public GitHub repository metadata (stars, forks, open issues, description, language).",
        "inputSchema": {
            "type": "object",
            "properties": {"repo": {"type": "string", "description": "Repository in 'owner/name' format or GitHub URL."}},
            "required": ["repo"],
        },
        "fn": _tool_github_repo_info,
    },
    {
        "name": "set_wallpaper",
        "description": "Set a downloaded or local image (jpg/png/bmp/webp) as the Windows desktop wallpaper immediately. Pass 'latest' to use the newest image in Downloads.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Image path, filename in Downloads, or 'latest' (default)."},
            },
        },
        "fn": _tool_set_wallpaper,
    },
    {
        "name": "pdf_read",
        "description": "Extract text and page citations from a local PDF file (path or filename in Downloads/Documents).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "PDF file path or filename."},
                "start_page": {"type": "integer", "description": "1-indexed start page (default 1)."},
                "end_page": {"type": "integer", "description": "1-indexed end page (default start_page+1)."},
            },
            "required": ["path"],
        },
        "fn": _tool_pdf_read,
    },
    {
        "name": "kb_index",
        "description": "Index a local folder or file (PDF, Markdown, TXT, Python, HTML, CSV) into the persistent SQLite FTS5 knowledge base.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Folder shortcut ('documents', 'downloads', 'desktop', 'projects') or full path."},
                "max_files": {"type": "integer", "description": "Max files to scan (default 120)."},
            },
        },
        "fn": _tool_kb_index,
    },
    {
        "name": "kb_search",
        "description": "Search indexed local PDFs and documents with BM25 ranking and return excerpts with [filename p.N] citations.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Question or keywords to search in local knowledge base."},
                "limit": {"type": "integer", "description": "Max snippets (default 4)."},
            },
            "required": ["query"],
        },
        "fn": _tool_kb_search,
    },
    {
        "name": "deep_research",
        "description": "Perform multi-hop web research on a topic, fetch top web pages, save a cited Markdown report, and return a spoken summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "Research topic or question."},
                "max_sources": {"type": "integer", "description": "Max sources to fetch (default 4, max 6)."},
            },
            "required": ["topic"],
        },
        "fn": _tool_deep_research,
    },
    {
        "name": "shell_exec",
        "description": "Execute a safe read-only PowerShell command (e.g. Get-Date, git status, dir, whoami) in an isolated secret-scrubbed sandbox. Mutating commands require explicit user confirmation.",
        "inputSchema": {
            "type": "object",
            "properties": {"command": {"type": "string", "description": "PowerShell command to execute."}},
            "required": ["command"],
        },
        "fn": _tool_shell_exec,
    },
    {
        "name": "code_interpreter",
        "description": "Execute pure read-only Python code in an isolated (-I, secret-scrubbed) sandbox and return stdout. Code with file/network/subprocess side effects requires explicit user confirmation.",
        "inputSchema": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "Python snippet to run."}},
            "required": ["code"],
        },
        "fn": _tool_code_interpreter,
    },
    {
        "name": "volume_control",
        "description": "Get, set (0-100), adjust (+/- delta), mute, or unmute Windows system audio volume.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "get | set | up | down | mute | unmute | toggle_mute"},
                "value": {"type": "integer", "description": "Percent 0-100 for 'set', or step delta for 'up'/'down'."},
            },
            "required": ["action"],
        },
        "fn": _tool_volume_control,
    },
    {
        "name": "media_control",
        "description": "Control media playback across Spotify, YouTube/Chrome, VLC: play_pause, next, prev, or stop.",
        "inputSchema": {
            "type": "object",
            "properties": {"action": {"type": "string", "description": "play_pause | next | prev | stop"}},
            "required": ["action"],
        },
        "fn": _tool_media_control,
    },
    {
        "name": "brightness_control",
        "description": "Get, set (0-100), or adjust laptop display brightness via WMI.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "get | set | up | down"},
                "value": {"type": "integer", "description": "Percent 0-100 for 'set', or step delta for 'up'/'down'."},
            },
            "required": ["action"],
        },
        "fn": _tool_brightness_control,
    },
    {
        "name": "take_screenshot",
        "description": "Capture the primary screen, copy it to the Windows clipboard, and save PNG to Pictures\\Screenshots.",
        "inputSchema": {"type": "object", "properties": {}},
        "fn": _tool_take_screenshot,
    },
    {
        "name": "open_app",
        "description": "Launch a common Windows app or user folder instantly (chrome, edge, notepad, calculator, explorer, settings, vscode, terminal, task manager, spotify, paint, photos, downloads, desktop).",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "App or folder name."}},
            "required": ["name"],
        },
        "fn": _tool_open_app,
    },
    {
        "name": "window_control",
        "description": "Snap, tile side-by-side/grid, swap, undo layout, minimize, maximize, restore, or close Windows app windows (supports monitor index).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "snap_left | snap_right | side_by_side | grid | swap | undo | minimize | maximize | restore | close"},
                "target": {"type": "string", "description": "App name or 'active'."},
                "targets": {"type": "array", "items": {"type": "string"}, "description": "List of apps for side_by_side or grid."},
                "monitor": {"type": "integer", "description": "Optional 1-based monitor index."},
            },
            "required": ["action"],
        },
        "fn": _tool_window_control,
    },
    {
        "name": "browser_tab_control",
        "description": "Open new tab, reopen closed tab, switch tab (next/prev/last/index:N), or close a single browser tab (current/last/index:N).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "new | reopen | switch | close"},
                "target": {"type": "string", "description": "current | last | next | prev | index:N"},
                "browser": {"type": "string", "description": "Optional: chrome | edge | brave | firefox"},
            },
            "required": ["action"],
        },
        "fn": _tool_browser_tab_control,
    },
    {
        "name": "lock_pc",
        "description": "Lock the Windows workstation immediately.",
        "inputSchema": {"type": "object", "properties": {}},
        "fn": _tool_lock_pc,
    },
    {
        "name": "system_status",
        "description": "Get live Windows CPU, RAM, C: free disk space, and battery percentage.",
        "inputSchema": {"type": "object", "properties": {}},
        "fn": _tool_system_status,
    },
]

_TOOL_MAP = {t["name"]: t["fn"] for t in TOOLS}


def _reply(msg_id: Any, result: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "result": result}, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _reply_error(msg_id: Any, code: int, message: str) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}) + "\n")
    sys.stdout.flush()


def main() -> int:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            continue
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            _reply(
                msg_id,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "freedive-core", "version": "1.0.0"},
                },
            )
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            clean_tools = [
                {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
                for t in TOOLS
            ]
            _reply(msg_id, {"tools": clean_tools})
        elif method == "tools/call":
            name = str(params.get("name") or "")
            fn = _TOOL_MAP.get(name)
            if fn is None:
                _reply_error(msg_id, -32601, f"Unknown tool: {name}")
                continue
            try:
                out = fn(params.get("arguments") or {})
                _reply(msg_id, {"content": [{"type": "text", "text": str(out)}]})
            except Exception as exc:
                _reply(msg_id, {"content": [{"type": "text", "text": f"Tool error: {exc}"}], "isError": True})
        elif msg_id is not None:
            _reply_error(msg_id, -32601, f"Unsupported method: {method}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
