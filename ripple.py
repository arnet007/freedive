"""Click-through, capture-excluded visual ripple overlay for pointer actions."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import re
import tkinter as tk

from freefall.capture.displays import pick_display

_RE_PTR = re.compile(r"\b(?:click|double|move|drag)\s+(\d+)\s+(\d+)\b", re.I)
_TRANSPARENT_KEY = "#010203"
_ACCENT = "#2EE6D6"
_AMBER = "#F59E0B"


def parse_pointer_command(text: str) -> tuple[int, int, bool] | None:
    """Extract (x, y, is_right) from an acting command string, or None."""
    if not text:
        return None
    m = _RE_PTR.search(text)
    if not m:
        return None
    is_right = bool(re.search(r"\bright\b", text, re.I))
    return int(m.group(1)), int(m.group(2)), is_right


def _shot_dimensions(disp_w: float, disp_h: float, max_edge: int = 1280) -> tuple[float, float]:
    if disp_w <= 0 or disp_h <= 0:
        return 1280.0, 720.0
    scale = min(1.0, max_edge / max(disp_w, disp_h))
    return round(disp_w * scale), round(disp_h * scale)


class ClickRippleOverlay:
    """Displays a brief non-interactive ring at the target screen coordinates."""

    def __init__(self, root: tk.Tk, *, enabled: bool = True, max_edge: int = 1280) -> None:
        self.root = root
        self.enabled = enabled
        self.max_edge = max_edge
        try:
            d = pick_display(0)
            self._disp_x, self._disp_y = float(d.x), float(d.y)
            self._disp_w, self._disp_h = float(d.width_pt), float(d.height_pt)
        except Exception:
            self._disp_x, self._disp_y, self._disp_w, self._disp_h = 0.0, 0.0, 1920.0, 1080.0
        self._shot_w, self._shot_h = _shot_dimensions(self._disp_w, self._disp_h, max_edge)

    def toggle(self) -> bool:
        self.enabled = not self.enabled
        return self.enabled

    def shot_to_screen(self, sx: int, sy: int) -> tuple[int, int]:
        px = self._disp_x + (sx / self._shot_w) * self._disp_w
        py = self._disp_y + (sy / self._shot_h) * self._disp_h
        return int(round(px)), int(round(py))

    def show_for_command(self, cmd_text: str) -> None:
        if not self.enabled:
            return
        parsed = parse_pointer_command(cmd_text)
        if parsed is None:
            return
        sx, sy, is_right = parsed
        px, py = self.shot_to_screen(sx, sy)
        self._spawn_ripple(px, py, color=_AMBER if is_right else _ACCENT)

    def _spawn_ripple(self, px: int, py: int, *, color: str = _ACCENT) -> None:
        size = 76
        half = size // 2
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-transparentcolor", _TRANSPARENT_KEY)
        win.attributes("-alpha", 0.9)
        win.configure(bg=_TRANSPARENT_KEY)
        win.geometry(f"{size}x{size}+{px - half}+{py - half}")

        canvas = tk.Canvas(win, width=size, height=size, bg=_TRANSPARENT_KEY, highlightthickness=0)
        canvas.pack()
        ring_id = canvas.create_oval(half - 8, half - 8, half + 8, half + 8, outline=color, width=3)
        dot_id = canvas.create_oval(half - 3, half - 3, half + 3, half + 3, fill=color, outline="")

        win.update_idletasks()
        try:
            u32 = ctypes.windll.user32
            u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
            ex = u32.GetWindowLongPtrW(hwnd, -20)
            # WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            u32.SetWindowLongPtrW(hwnd, -20, ex | 0x00080000 | 0x00000020 | 0x08000000 | 0x00000080)
            u32.SetWindowDisplayAffinity(hwnd, 0x00000011)  # WDA_EXCLUDEFROMCAPTURE
        except Exception:
            pass

        steps = 10

        def animate(frame: int = 0) -> None:
            if not win.winfo_exists():
                return
            if frame >= steps:
                win.destroy()
                return
            r = 8 + int((half - 12) * (frame / (steps - 1)))
            canvas.coords(ring_id, half - r, half - r, half + r, half + r)
            if frame >= 4:
                canvas.itemconfig(dot_id, state="hidden")
            alpha = max(0.08, 0.92 * (1.0 - frame / steps))
            win.attributes("-alpha", alpha)
            win.after(55, animate, frame + 1)

        animate(0)
