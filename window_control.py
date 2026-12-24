"""Pure-ctypes Win32 window snapping, tiling, swap, undo-layout, and multi-monitor control (Jiwa-inspired)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import threading
from typing import Any

# Win32 constants
_SW_MINIMIZE = 6
_SW_MAXIMIZE = 3
_SW_RESTORE = 9
_WM_CLOSE = 0x0010
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_MONITOR_DEFAULTTONEAREST = 2
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_APP_PROCS: dict[str, tuple[str, ...]] = {
    "chrome": ("chrome.exe",),
    "google chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "microsoft edge": ("msedge.exe",),
    "brave": ("brave.exe",),
    "firefox": ("firefox.exe",),
    "notepad": ("notepad.exe",),
    "calculator": ("calculatorapp.exe", "applicationframehost.exe"),
    "calc": ("calculatorapp.exe", "applicationframehost.exe"),
    "explorer": ("explorer.exe",),
    "file explorer": ("explorer.exe",),
    "files": ("explorer.exe",),
    "vscode": ("code.exe",),
    "vs code": ("code.exe",),
    "terminal": ("windowsterminal.exe",),
    "powershell": ("powershell.exe", "pwsh.exe", "windowsterminal.exe"),
    "cmd": ("cmd.exe", "windowsterminal.exe"),
    "word": ("winword.exe",),
    "excel": ("excel.exe",),
    "powerpoint": ("powerpnt.exe",),
    "slack": ("slack.exe",),
    "spotify": ("spotify.exe",),
    "paint": ("mspaint.exe",),
    "task manager": ("taskmgr.exe",),
    "settings": ("systemsettings.exe", "applicationframehost.exe"),
    "photos": ("photos.exe", "microsoft.photos.exe", "applicationframehost.exe"),
}

_CURRENT_WIN_RE = re.compile(
    r"^(?:active|current|foreground|focused|this|it|this\s+(?:window|app|one)|current\s+(?:window|app))$",
    re.I,
)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_uint32),
    ]


# Undo stack storing previous window states: list[list[(hwnd, rect_tuple, was_maximized, was_minimized)]]
_UNDO_LOCK = threading.Lock()
_UNDO_STACK: list[list[tuple[int, tuple[int, int, int, int], bool, bool]]] = []


def _u32():
    return ctypes.windll.user32


def _get_proc_name(hwnd: int) -> str:
    pid = wintypes.DWORD(0)
    _u32().GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    if not pid.value:
        return ""
    k32 = ctypes.windll.kernel32
    hproc = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        sz = wintypes.DWORD(512)
        if k32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
            return buf.value.rsplit("\\", 1)[-1].lower()
        return ""
    finally:
        k32.CloseHandle(hproc)


def _get_title(hwnd: int) -> str:
    length = _u32().GetWindowTextLengthW(wintypes.HWND(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _u32().GetWindowTextW(wintypes.HWND(hwnd), buf, length + 1)
    return buf.value.strip()


def _get_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = _RECT()
    _u32().GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
    return (int(r.left), int(r.top), int(r.right), int(r.bottom))


def _get_dwm_border_offsets(hwnd: int) -> tuple[int, int, int, int]:
    """Return invisible DWM shadow border insets (left, top, right, bottom) so snapped windows sit flush."""
    try:
        wr = _get_rect(hwnd)
        er = _RECT()
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            _DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(er),
            ctypes.sizeof(er),
        )
        if hr != 0:
            return (0, 0, 0, 0)
        return (er.left - wr[0], er.top - wr[1], wr[2] - er.right, wr[3] - er.bottom)
    except Exception:
        return (0, 0, 0, 0)


def list_monitors() -> list[tuple[int, int, int, int]]:
    """Return list of monitor work areas (left, top, right, bottom), primary first."""
    monitors: list[tuple[bool, tuple[int, int, int, int]]] = []
    cb_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(_RECT), ctypes.c_ssize_t)

    def _cb(hmon, _hdc, _lprect, _lparam):
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if _u32().GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(mi)):
            rc = mi.rcWork
            is_prim = bool(mi.dwFlags & 1)
            monitors.append((is_prim, (rc.left, rc.top, rc.right, rc.bottom)))
        return 1

    _u32().EnumDisplayMonitors(None, None, cb_type(_cb), 0)
    monitors.sort(key=lambda item: (not item[0], item[1][0], item[1][1]))
    return [m[1] for m in monitors]


def _work_area_for_hwnd(hwnd: int, monitor_index: int | None = None) -> tuple[int, int, int, int]:
    mons = list_monitors()
    if monitor_index is not None and 1 <= monitor_index <= len(mons):
        return mons[monitor_index - 1]
    hmon = _u32().MonitorFromWindow(wintypes.HWND(hwnd), _MONITOR_DEFAULTTONEAREST)
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if hmon and _u32().GetMonitorInfoW(ctypes.c_void_p(hmon), ctypes.byref(mi)):
        rc = mi.rcWork
        return (rc.left, rc.top, rc.right, rc.bottom)
    return mons[0] if mons else (0, 0, 1920, 1040)


def list_app_windows() -> list[dict[str, Any]]:
    """List top-level visible app windows in z-order (front to back)."""
    out: list[dict[str, Any]] = []
    cb_type = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, ctypes.c_ssize_t)
    u = _u32()

    def _cb(hwnd, _lparam):
        if not u.IsWindowVisible(hwnd):
            return 1
        title = _get_title(hwnd)
        if not title:
            return 1
        ex = u.GetWindowLongW(hwnd, _GWL_EXSTYLE)
        if ex & _WS_EX_TOOLWINDOW:
            return 1
        proc = _get_proc_name(hwnd)
        if proc in ("textinputhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe", "progman"):
            return 1
        if title in ("Program Manager", "Windows Input Experience"):
            return 1
        out.append({"hwnd": int(hwnd), "title": title, "proc": proc})
        return 1

    u.EnumWindows(cb_type(_cb), 0)
    return out


def find_window(target: str) -> int | None:
    """Resolve 'active' / app alias / title substring to a visible top-level HWND."""
    raw = (target or "").strip().lower()
    raw = re.sub(r"^(?:the|my)\s+", "", raw)
    raw = re.sub(r"\s+window$", "", raw).strip()
    if not raw or _CURRENT_WIN_RE.match(raw):
        fg = _u32().GetForegroundWindow()
        return int(fg) if fg else None

    fg = int(_u32().GetForegroundWindow() or 0)
    wins = list_app_windows()
    procs = _APP_PROCS.get(raw)
    matches: list[int] = []
    for w in wins:
        proc = w["proc"]
        title_low = w["title"].lower()
        if procs:
            if proc in procs and (proc != "applicationframehost.exe" or raw in title_low):
                matches.append(w["hwnd"])
            elif raw in title_low and raw in ("calculator", "settings", "photos"):
                matches.append(w["hwnd"])
        elif raw in title_low or raw == proc.removesuffix(".exe"):
            matches.append(w["hwnd"])
    if not matches:
        return None
    return fg if fg in matches else matches[0]


def _save_undo(hwnds: list[int]) -> None:
    u = _u32()
    snap: list[tuple[int, tuple[int, int, int, int], bool, bool]] = []
    for h in hwnds:
        if h and u.IsWindow(wintypes.HWND(h)):
            snap.append((h, _get_rect(h), bool(u.IsZoomed(wintypes.HWND(h))), bool(u.IsIconic(wintypes.HWND(h)))))
    if snap:
        with _UNDO_LOCK:
            _UNDO_STACK.append(snap)
            if len(_UNDO_STACK) > 12:
                _UNDO_STACK.pop(0)


def _place_window(hwnd: int, box: tuple[int, int, int, int], *, activate: bool = True) -> None:
    u = _u32()
    wh = wintypes.HWND(hwnd)
    if u.IsZoomed(wh) or u.IsIconic(wh):
        u.ShowWindow(wh, _SW_RESTORE)
    bl, bt, br, bb = _get_dwm_border_offsets(hwnd)
    x = int(box[0] - bl)
    y = int(box[1] - bt)
    w = max(200, int((box[2] - box[0]) + bl + br))
    h = max(150, int((box[3] - box[1]) + bt + bb))
    flags = _SWP_NOZORDER | (0 if activate else _SWP_NOACTIVATE)
    u.SetWindowPos(wh, None, x, y, w, h, flags)
    if activate:
        u.SetForegroundWindow(wh)


def snap_window(target: str, side: str, *, monitor: int | None = None) -> str:
    hwnd = find_window(target)
    if not hwnd:
        return f"No open window found for '{target}'."
    _save_undo([hwnd])
    l, t, r, b = _work_area_for_hwnd(hwnd, monitor)
    mid = (l + r) // 2
    box = (l, t, mid, b) if side == "left" else (mid, t, r, b)
    _place_window(hwnd, box)
    lbl = "active window" if _CURRENT_WIN_RE.match((target or "").strip().lower()) else target.title()
    return f"Snapped {lbl} to the {side}."


def window_action(target: str, action: str) -> str:
    hwnd = find_window(target)
    if not hwnd:
        return f"No open window found for '{target}'."
    u = _u32()
    wh = wintypes.HWND(hwnd)
    lbl = "active window" if _CURRENT_WIN_RE.match((target or "").strip().lower()) else target.title()
    if action == "minimize":
        _save_undo([hwnd])
        u.ShowWindow(wh, _SW_MINIMIZE)
        return f"Minimized {lbl}."
    if action == "maximize":
        _save_undo([hwnd])
        u.ShowWindow(wh, _SW_MAXIMIZE)
        return f"Maximized {lbl}."
    if action == "restore":
        u.ShowWindow(wh, _SW_RESTORE)
        u.SetForegroundWindow(wh)
        return f"Restored {lbl}."
    if action == "close":
        u.PostMessageW(wh, _WM_CLOSE, 0, 0)
        return f"Closed {lbl}."
    return f"Unknown window action: {action}"


def tile_windows(targets: list[str], *, mode: str = "side_by_side", monitor: int | None = None) -> str:
    hwnds: list[int] = []
    names: list[str] = []
    for t in targets:
        h = find_window(t)
        if h and h not in hwnds:
            hwnds.append(h)
            names.append(t.title())
    if not hwnds:
        # Fallback: pick top 2 visible app windows
        for w in list_app_windows():
            if w["hwnd"] not in hwnds:
                hwnds.append(w["hwnd"])
                names.append(w["title"][:24])
            if len(hwnds) >= (4 if mode == "grid" else 2):
                break
    if len(hwnds) < 2:
        return "Need at least two open windows to arrange side by side."

    _save_undo(hwnds)
    l, t, r, b = _work_area_for_hwnd(hwnds[0], monitor)
    mid_x = (l + r) // 2
    mid_y = (t + b) // 2
    if mode == "grid" and len(hwnds) >= 3:
        slots = [
            (l, t, mid_x, mid_y),
            (mid_x, t, r, mid_y),
            (l, mid_y, mid_x, b),
            (mid_x, mid_y, r, b),
        ]
        for h, box in zip(hwnds[:4], slots):
            _place_window(h, box, activate=False)
        _u32().SetForegroundWindow(wintypes.HWND(hwnds[0]))
        return f"Tiled {min(4, len(hwnds))} windows in a grid."

    _place_window(hwnds[0], (l, t, mid_x, b), activate=False)
    _place_window(hwnds[1], (mid_x, t, r, b), activate=True)
    return f"Arranged {names[0]} and {names[1]} side by side."


def swap_windows(*, monitor: int | None = None) -> str:
    wins = list_app_windows()[:2]
    if len(wins) < 2:
        return "Need at least two open windows to swap."
    h1, h2 = wins[0]["hwnd"], wins[1]["hwnd"]
    _save_undo([h1, h2])
    r1 = _get_rect(h1)
    r2 = _get_rect(h2)
    # If not already snapped left/right, simply place them on opposite halves
    l, t, r, b = _work_area_for_hwnd(h1, monitor)
    mid = (l + r) // 2
    c1x = (r1[0] + r1[2]) / 2
    c2x = (r2[0] + r2[2]) / 2
    if abs(c1x - c2x) > 120:
        if c1x < c2x:
            _place_window(h1, (mid, t, r, b), activate=False)
            _place_window(h2, (l, t, mid, b), activate=True)
        else:
            _place_window(h1, (l, t, mid, b), activate=False)
            _place_window(h2, (mid, t, r, b), activate=True)
    else:
        _place_window(h1, r2, activate=False)
        _place_window(h2, r1, activate=True)
    return "Swapped the two windows."


def undo_layout() -> str:
    with _UNDO_LOCK:
        if not _UNDO_STACK:
            return "No previous window layout to restore."
        snap = _UNDO_STACK.pop()
    u = _u32()
    restored = 0
    for h, rect, was_max, was_min in snap:
        if not u.IsWindow(wintypes.HWND(h)):
            continue
        wh = wintypes.HWND(h)
        if was_max:
            u.ShowWindow(wh, _SW_MAXIMIZE)
        elif was_min:
            u.ShowWindow(wh, _SW_MINIMIZE)
        else:
            u.ShowWindow(wh, _SW_RESTORE)
            u.SetWindowPos(wh, None, rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1], _SWP_NOZORDER | _SWP_NOACTIVATE)
        restored += 1
    return f"Restored previous layout ({restored} window(s))." if restored else "Previous windows are no longer open."


def handle_window_query(text: str, *, recent_apps: list[str] | None = None) -> tuple[str, str] | None:
    """Fast regex dispatcher for window & layout commands. Returns (source, reply) or None."""
    clean = " ".join((text or "").strip().rstrip("?.!").split())
    low = clean.lower()

    monitor: int | None = None
    if mm := re.search(r"\b(?:on\s+(?:the\s+)?)?(?:monitor|display|screen)\s+([1-4]|one|two|three|four)\b", low):
        num_map = {"one": 1, "two": 2, "three": 3, "four": 4}
        monitor = int(num_map.get(mm.group(1), mm.group(1)))
        low = (low[:mm.start()] + " " + low[mm.end():]).strip()
        low = re.sub(r"\s{2,}", " ", low)

    if re.match(r"^(?:undo|restore)\s+(?:the\s+)?(?:last\s+|previous\s+)?(?:window\s+)?layout$", low):
        return "window", undo_layout()
    if re.match(r"^(?:swap|switch)\s+(?:the\s+)?(?:two\s+)?(?:windows|sides|positions|left\s+and\s+right)$", low):
        return "window", swap_windows(monitor=monitor)

    # Side-by-side / grid tiling
    if re.match(r"^(?:put|show|arrange|tile)?\s*(?:both(?:\s+windows)?|them|these\s+two)\s+(?:side\s+by\s+side|next\s+to\s+each\s+other|split\s+screen)$", low):
        return "window", tile_windows(recent_apps or [], mode="side_by_side", monitor=monitor)
    if m := re.match(
        r"^(?:(?:tile|arrange|put|place|split|show)\s+)?(.+?)\s+(?:side\s+by\s+side|next\s+to\s+each\s+other|in\s+(?:a\s+)?(?:2x2\s+)?grid|split\s+screen)$",
        low,
    ):
        raw_list = m.group(1).strip()
        parts = [p.strip() for p in re.split(r"\s*(?:,\s*(?:and\s+)?|\s+(?:and|&|\+)\s+)\s*", raw_list) if p.strip()]
        mode = "grid" if "grid" in low else "side_by_side"
        return "window", tile_windows(parts, mode=mode, monitor=monitor)

    # Snap left / right
    if m := re.match(
        r"^(?:(?:snap|move|put|dock|shift|place)\s+)?(.+?)\s+(?:to\s+|on\s+|onto\s+)?(?:the\s+)?(left|right)(?:\s+side|\s+half)?(?:\s+of\s+(?:the\s+)?screen)?$",
        low,
    ):
        subj = m.group(1).strip()
        side = m.group(2)
        if subj and not re.search(r"\b(?:tab|tabs|click|scroll|turn|go|move\s+mouse|arrow)\b", low):
            if find_window(subj) is not None or _CURRENT_WIN_RE.match(subj) or subj in _APP_PROCS:
                return "window", snap_window(subj, side, monitor=monitor)

    # Close / minimize / maximize / restore window (never intercept "close tab"!)
    if m := re.match(r"^(close|minimi[sz]e|maximi[sz]e|restore)\s+(.+)$", low):
        act_raw = m.group(1).replace("ise", "ize")
        target = m.group(2).strip()
        if "tab" in target:
            return None
        if target in _APP_PROCS or _CURRENT_WIN_RE.match(target) or target.endswith(" window"):
            return "window", window_action(target, act_raw)

    return None
