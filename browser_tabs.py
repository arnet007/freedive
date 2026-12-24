"""Fast zero-vision browser tab controls via Win32 focus + keyboard shortcuts (Jiwa-inspired)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import re
import time

from window_control import find_window, list_app_windows

_BROWSERS = ("chrome", "edge", "brave", "firefox")
_BROWSER_PROCS = {
    "chrome": "chrome.exe",
    "edge": "msedge.exe",
    "brave": "brave.exe",
    "firefox": "firefox.exe",
}

_VK_CONTROL = 0x11
_VK_SHIFT = 0x10
_VK_TAB = 0x09
_VK_W = 0x57
_VK_T = 0x54
_VK_1 = 0x31
_KEYUP = 0x0002


def _send_combo(*vks: int, delay_s: float = 0.03) -> None:
    u32 = ctypes.windll.user32
    for vk in vks:
        u32.keybd_event(vk, 0, 0, 0)
    time.sleep(delay_s)
    for vk in reversed(vks):
        u32.keybd_event(vk, 0, _KEYUP, 0)
    time.sleep(0.05)


def _focus_browser(browser: str = "") -> tuple[int | None, str]:
    if browser:
        hwnd = find_window(browser)
        if not hwnd:
            return None, f"{browser.title()} is not open."
        ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(hwnd))
        time.sleep(0.08)
        return hwnd, browser.title()

    # Prefer active window if it's already a browser, else most recent browser window
    wins = list_app_windows()
    proc_to_name = {v: k for k, v in _BROWSER_PROCS.items()}
    for w in wins:
        if w["proc"] in proc_to_name:
            hwnd = w["hwnd"]
            ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(hwnd))
            time.sleep(0.08)
            return hwnd, proc_to_name[w["proc"]].title()
    return None, "No open browser window found."


def _switch_to_index(index: int) -> None:
    idx = max(1, min(8, int(index)))
    _send_combo(_VK_CONTROL, _VK_1 + idx - 1)


def _switch_to_last() -> None:
    _send_combo(_VK_CONTROL, 0x39)  # Ctrl+9 jumps to last tab in Chrome/Edge/Brave/Firefox


def new_tab(browser: str = "") -> str:
    hwnd, name = _focus_browser(browser)
    if not hwnd:
        return name
    _send_combo(_VK_CONTROL, _VK_T)
    return f"Opened a new {name} tab."


def reopen_tab(browser: str = "") -> str:
    hwnd, name = _focus_browser(browser)
    if not hwnd:
        return name
    _send_combo(_VK_CONTROL, _VK_SHIFT, _VK_T)
    return f"Reopened the last closed {name} tab."


def switch_tab(target: str, browser: str = "") -> str:
    hwnd, name = _focus_browser(browser)
    if not hwnd:
        return name
    if target == "next":
        _send_combo(_VK_CONTROL, _VK_TAB)
        return f"Switched to next {name} tab."
    if target == "prev":
        _send_combo(_VK_CONTROL, _VK_SHIFT, _VK_TAB)
        return f"Switched to previous {name} tab."
    if target == "last":
        _switch_to_last()
        return f"Switched to last {name} tab."
    if target.startswith("index:"):
        n = int(target.split(":", 1)[1])
        _switch_to_index(n)
        return f"Switched to {name} tab {n}."
    return f"Unknown tab target: {target}"


def close_tab(target: str = "current", browser: str = "") -> str:
    hwnd, name = _focus_browser(browser)
    if not hwnd:
        return name
    if target == "current":
        _send_combo(_VK_CONTROL, _VK_W)
        return f"Closed current {name} tab."
    if target == "last":
        _switch_to_last()
        time.sleep(0.06)
        _send_combo(_VK_CONTROL, _VK_W)
        return f"Closed last {name} tab."
    if target.startswith("index:"):
        n = int(target.split(":", 1)[1])
        _switch_to_index(n)
        time.sleep(0.06)
        _send_combo(_VK_CONTROL, _VK_W)
        return f"Closed {name} tab {n}."
    if target == "all":
        _send_combo(_VK_CONTROL, _VK_SHIFT, _VK_W)
        return f"Closed all {name} tabs (window)."
    if target in ("others", "right", "left"):
        # Safe bounded UIAutomation tab-menu close via Shift+F10 context menu is brittle across locales;
        # use clean Chrome/Edge keyboard shortcut fallback on tab bar only for safe 'others' via UIA?
        # Even cleaner: copy exact reliable count via UIAutomation TabItem elements when available!
        try:
            closed = _close_relative_uia(hwnd, target)
            if closed >= 0:
                return f"Closed {closed} {name} tab(s)."
        except Exception:
            pass
        return f"Could not safely locate {target} tabs in {name}."
    return f"Unknown tab target: {target}"


def _close_relative_uia(hwnd: int, target: str) -> int:
    """Use freefall's UIAutomation or fallback tab enumeration to close others/left/right safely."""
    import ctypes.wintypes as wt

    # Try safe Ctrl+PageDown/Tab title check loop (bounded max 20 tabs, no destructive infinite loop)
    def _title() -> str:
        ln = ctypes.windll.user32.GetWindowTextLengthW(wt.HWND(hwnd))
        if ln <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(ln + 1)
        ctypes.windll.user32.GetWindowTextW(wt.HWND(hwnd), buf, ln + 1)
        return buf.value

    orig = _title()
    if not orig:
        return -1

    # Walk right once to count total tabs and find current index
    titles: list[str] = [orig]
    for _ in range(25):
        _send_combo(_VK_CONTROL, _VK_TAB, delay_s=0.02)
        time.sleep(0.06)
        t = _title()
        if t == orig:
            break
        titles.append(t)
    total = len(titles)
    if total <= 1:
        return 0

    if target == "others":
        # Close next tab repeatedly (total - 1) times so only original stays open
        closed = 0
        for _ in range(total - 1):
            _send_combo(_VK_CONTROL, _VK_TAB, delay_s=0.02)
            time.sleep(0.05)
            _send_combo(_VK_CONTROL, _VK_W, delay_s=0.02)
            time.sleep(0.06)
            closed += 1
        return closed

    # Find current tab 1-based position by jumping to tab 1 and walking right
    _switch_to_index(1)
    time.sleep(0.06)
    pos = 1
    for i in range(1, total + 1):
        if _title() == orig:
            pos = i
            break
        if i < total:
            _send_combo(_VK_CONTROL, _VK_TAB, delay_s=0.02)
            time.sleep(0.05)

    if target == "right":
        to_close = total - pos
        for _ in range(to_close):
            _send_combo(_VK_CONTROL, _VK_TAB, delay_s=0.02)
            time.sleep(0.05)
            _send_combo(_VK_CONTROL, _VK_W, delay_s=0.02)
            time.sleep(0.06)
        return to_close

    if target == "left":
        to_close = pos - 1
        for _ in range(to_close):
            _switch_to_index(1)
            time.sleep(0.05)
            _send_combo(_VK_CONTROL, _VK_W, delay_s=0.02)
            time.sleep(0.06)
        return to_close

    return 0


_ORDINAL_MAP = {
    "first": 1, "1st": 1, "one": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
}


def handle_tab_query(text: str) -> tuple[str, str] | None:
    """Fast regex parser for browser tab commands.

    Destructive multi-tab closes (all/others/left/right) return ('sandbox_confirm', payload)
    so the user always confirms before bulk-closing tabs.
    """
    low = " ".join((text or "").strip().rstrip("?.!").lower().split())
    if "tab" not in low:
        return None

    browser = ""
    if mb := re.search(r"\b(chrome|edge|brave|firefox)\b", low):
        browser = mb.group(1)

    # New tab / reopen closed tab
    if re.match(r"^(?:open\s+(?:a\s+)?new|new)\s+(?:(?:chrome|edge|brave|firefox|browser)\s+)?tab$", low):
        return "tab", new_tab(browser)
    if re.match(r"^(?:reopen|restore|undo\s+close)\s+(?:the\s+|my\s+)?(?:last\s+|closed\s+)?(?:(?:chrome|edge|brave|firefox)\s+)?tab$", low):
        return "tab", reopen_tab(browser)

    # Switch tab
    if re.match(r"^(?:switch\s+to\s+|go\s+to\s+)?(?:the\s+)?next\s+(?:(?:chrome|edge|brave|firefox)\s+)?tab$", low):
        return "tab", switch_tab("next", browser)
    if re.match(r"^(?:switch\s+to\s+|go\s+to\s+)?(?:the\s+)?(?:prev|previous)\s+(?:(?:chrome|edge|brave|firefox)\s+)?tab$", low):
        return "tab", switch_tab("prev", browser)
    if re.match(r"^(?:switch\s+to\s+|go\s+to\s+)?(?:the\s+)?last\s+(?:(?:chrome|edge|brave|firefox)\s+)?tab$", low):
        return "tab", switch_tab("last", browser)
    if m := re.match(r"^(?:switch\s+to\s+|go\s+to\s+)?(?:the\s+)?(?:(?:chrome|edge|brave|firefox)\s+)?tab\s+(?:number\s+)?([1-8])$", low):
        return "tab", switch_tab(f"index:{m.group(1)}", browser)
    if m := re.match(r"^(?:switch\s+to\s+|go\s+to\s+)?(?:the\s+)?(first|second|third|fourth|fifth|sixth|seventh|eighth|[1-8](?:st|nd|rd|th))\s+(?:(?:chrome|edge|brave|firefox)\s+)?tab$", low):
        idx = _ORDINAL_MAP.get(m.group(1)) or int(re.sub(r"\D", "", m.group(1)))
        return "tab", switch_tab(f"index:{idx}", browser)

    # Close tab (must start with close)
    if not low.startswith("close "):
        return None
    rest = low[6:].strip()
    rest = re.sub(r"^(?:the|my)\s+", "", rest)
    rest = re.sub(r"^(?:chrome|edge|brave|firefox|browser)\s+", "", rest)

    # Normalize "all chrome tabs" -> "all tabs"
    if m := re.match(r"^(all|other|others|left|right)\s+(?:chrome|edge|brave|firefox|browser)\s+tabs?$", rest):
        rest = f"{m.group(1)} tabs"

    target = ""
    if re.match(r"^(?:this|current|active)?\s*tab$", rest):
        target = "current"
    elif re.match(r"^last\s+tab$", rest):
        target = "last"
    elif m := re.match(r"^tab\s+(?:number\s+)?([1-8])$", rest):
        target = f"index:{m.group(1)}"
    elif m := re.match(r"^(first|second|third|fourth|fifth|sixth|seventh|eighth|[1-8](?:st|nd|rd|th))\s+tab$", rest):
        idx = _ORDINAL_MAP.get(m.group(1)) or int(re.sub(r"\D", "", m.group(1)))
        target = f"index:{idx}"
    elif re.match(r"^(?:all(?:\s+open)?|every)\s+tabs?$", rest):
        target = "all"
    elif re.match(r"^(?:all\s+)?others?\s+tabs?$", rest):
        target = "others"
    elif re.match(r"^tabs?\s+(?:to\s+(?:the\s+)?)?right$|^right(?:\s+side)?\s+tabs?$", rest):
        target = "right"
    elif re.match(r"^tabs?\s+(?:to\s+(?:the\s+)?)?left$|^left(?:\s+side)?\s+tabs?$", rest):
        target = "left"

    if not target:
        return None

    # Single-tab close runs instantly (zero nag dialog); bulk closes always ask confirmation!
    if target in ("all", "others", "left", "right"):
        label = f"{browser.title()} " if browser else "browser "
        payload = {
            "kind": "tab_close",
            "code": json.dumps({"target": target, "browser": browser}),
            "read_only": False,
            "prompt": f"[confirm] Close {target} {label}tabs? Allow?",
        }
        return "sandbox_confirm", json.dumps(payload)

    return "tab", close_tab(target, browser)
