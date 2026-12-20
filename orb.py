"""Skydive-inspired top-center compact pulsing orb and status pill."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
from pathlib import Path
import tkinter as tk
from typing import Any, Callable

from freefall.capture.displays import pick_display

_TRANSPARENT_KEY = "#010203"
_PILL_BG = "#10151D"
_PILL_BORDER = "#2A3346"
_TEXT = "#F3F6FA"
_MUTED = "#94A3B8"

_GWL_EXSTYLE = -20
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WDA_EXCLUDEFROMCAPTURE = 0x00000011

DEFAULT_UI_PREFS: dict[str, Any] = {
    "compact_orb": True,
    "show_drawings": True,
    "show_ripple": True,
    "smart_router": True,
    "tts_engine": "auto",  # auto | kokoro | sapi
}

STATE_STYLE: dict[str, tuple[str, str, str]] = {
    # state: (label, ring_color, core_color)
    "idle": ("Idle", "#334155", "#64748B"),
    "listening": ("Listening", "#2EE6D6", "#5CF2E4"),
    "thinking": ("Working", "#F59E0B", "#FCD34D"),
    "acting": ("Working", "#F59E0B", "#FBBF24"),
    "confirm": ("Confirm", "#EF4444", "#FCA5A5"),
    "error": ("Error", "#EF4444", "#F87171"),
}


def ui_prefs_path() -> Path:
    return Path.home() / ".freefall" / "ui.json"


def load_ui_prefs(path: Path | None = None) -> dict[str, Any]:
    target = path or ui_prefs_path()
    prefs = dict(DEFAULT_UI_PREFS)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key in ("compact_orb", "show_drawings", "show_ripple", "smart_router"):
                if key in raw:
                    prefs[key] = bool(raw[key])
            if raw.get("tts_engine") in ("auto", "kokoro", "sapi"):
                prefs["tts_engine"] = str(raw["tts_engine"])
            for key in ("orb_x", "orb_y"):
                if isinstance(raw.get(key), (int, float)):
                    prefs[key] = int(raw[key])
    except Exception:
        pass
    return prefs


def save_ui_prefs(prefs: dict[str, Any], path: Path | None = None) -> None:
    target = path or ui_prefs_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(prefs, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def _blend_hex(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
    r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
    r = int(round(r1 + (r2 - r1) * t))
    g = int(round(g1 + (g2 - g1) * t))
    b = int(round(b1 + (b2 - b1) * t))
    return f"#{r:02x}{g:02x}{b:02x}"


class FloatingOrb:
    """Compact always-on-top translucent orb + pill anchored at top-center."""

    WIDTH = 152
    HEIGHT = 80

    def __init__(
        self,
        root: tk.Tk,
        *,
        on_expand: Callable[[], None],
        on_stop: Callable[[], None],
        on_ptt: Callable[[], None],
        on_move: Callable[[int, int], None] | None = None,
        initial_pos: tuple[int, int] | None = None,
    ) -> None:
        self.root = root
        self.on_expand = on_expand
        self.on_stop = on_stop
        self.on_ptt = on_ptt
        self.on_move = on_move

        self._state = "idle"
        self._visible = False
        self._phase = 0.0
        self._anim_id: str | None = None
        self._drag_origin: tuple[int, int, int, int] | None = None
        self._dragged = False

        try:
            d = pick_display(0)
            self._disp_x, self._disp_y = int(d.x), int(d.y)
            self._disp_w, self._disp_h = int(d.width_pt), int(d.height_pt)
        except Exception:
            self._disp_x, self._disp_y, self._disp_w, self._disp_h = 0, 0, 1920, 1080

        self.win = tk.Toplevel(self.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-transparentcolor", _TRANSPARENT_KEY)
        self.win.attributes("-alpha", 0.94)
        self.win.configure(bg=_TRANSPARENT_KEY)

        self.canvas = tk.Canvas(
            self.win,
            width=self.WIDTH,
            height=self.HEIGHT,
            bg=_TRANSPARENT_KEY,
            highlightthickness=0,
            cursor="hand2",
        )
        self.canvas.pack()

        cx = self.WIDTH // 2
        cy = 24
        self._halo_id = self.canvas.create_oval(cx - 21, cy - 21, cx + 21, cy + 21, fill="#1E293B", outline="")
        self._ring_id = self.canvas.create_oval(cx - 17, cy - 17, cx + 17, cy + 17, fill="#10151D", outline="#334155", width=2)
        self._core_id = self.canvas.create_oval(cx - 9, cy - 9, cx + 9, cy + 9, fill="#64748B", outline="")

        # Compact status pill underneath the orb
        self.pill = tk.Frame(
            self.canvas,
            bg=_PILL_BORDER,
            padx=1,
            pady=1,
        )
        self.pill_inner = tk.Frame(self.pill, bg=_PILL_BG, padx=9, pady=2)
        self.pill_inner.pack(fill="both", expand=True)

        self.state_lbl = tk.Label(
            self.pill_inner,
            text="Idle",
            bg=_PILL_BG,
            fg=_TEXT,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
        )
        self.state_lbl.pack(side="left")

        self.action_lbl = tk.Label(
            self.pill_inner,
            text="●",
            bg=_PILL_BG,
            fg="#2EE6D6",
            font=("Segoe UI Symbol", 8),
            padx=4,
            cursor="hand2",
        )
        self.action_lbl.pack(side="left", padx=(4, 0))
        self.action_lbl.bind("<Button-1>", self._on_action_click)

        self.canvas.create_window(cx, 62, window=self.pill, anchor="center")

        for widget in (self.canvas, self.pill_inner, self.state_lbl):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._end_drag)

        if initial_pos is not None:
            px, py = self._clamp(initial_pos[0], initial_pos[1])
        else:
            px = self._disp_x + (self._disp_w - self.WIDTH) // 2
            py = self._disp_y + 10
        self.win.geometry(f"{self.WIDTH}x{self.HEIGHT}+{px}+{py}")

    def _clamp(self, x: int, y: int) -> tuple[int, int]:
        x = max(self._disp_x + 4, min(x, self._disp_x + self._disp_w - self.WIDTH - 4))
        y = max(self._disp_y + 4, min(y, self._disp_y + self._disp_h - self.HEIGHT - 4))
        return x, y

    def _apply_styles(self) -> None:
        self.win.update_idletasks()
        try:
            u32 = ctypes.windll.user32
            u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            hwnd = u32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            ex = u32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
            u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ex | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
            u32.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass

    @property
    def visible(self) -> bool:
        return self._visible

    def bottom_anchor_y(self) -> int:
        if self._visible and self.win.winfo_exists():
            return max(92, (self.win.winfo_y() - self._disp_y) + self.HEIGHT + 8)
        return 94

    def show(self) -> None:
        if self._visible:
            return
        self._visible = True
        self.win.deiconify()
        self.win.lift()
        self._apply_styles()
        self._render_frame()
        self._schedule_anim()

    def hide(self) -> None:
        self._visible = False
        if self._anim_id is not None:
            try:
                self.win.after_cancel(self._anim_id)
            except Exception:
                pass
            self._anim_id = None
        if self.win.winfo_exists():
            self.win.withdraw()

    def set_state(self, state: str) -> None:
        self._state = state if state in STATE_STYLE else "idle"
        label, ring_color, _ = STATE_STYLE[self._state]
        self.state_lbl.config(text=label, fg=ring_color if self._state != "idle" else _TEXT)
        if self._state in ("listening", "thinking", "acting", "confirm"):
            self.action_lbl.config(text="■", fg="#F87171")
        else:
            self.action_lbl.config(text="●", fg="#2EE6D6")
        if self._visible:
            self._render_frame()

    def _schedule_anim(self) -> None:
        if self._anim_id is not None:
            try:
                self.win.after_cancel(self._anim_id)
            except Exception:
                pass
            self._anim_id = None
        if not self._visible or not self.win.winfo_exists():
            return
        delay = 140 if self._state == "idle" else 75
        self._anim_id = self.win.after(delay, self._tick)

    def _tick(self) -> None:
        self._anim_id = None
        if not self._visible or not self.win.winfo_exists():
            return
        speed = 0.14 if self._state == "idle" else (0.34 if self._state in ("thinking", "acting") else 0.24)
        self._phase = (self._phase + speed) % (math.tau)
        self._render_frame()
        self._schedule_anim()

    def _render_frame(self) -> None:
        _, ring_color, core_color = STATE_STYLE.get(self._state, STATE_STYLE["idle"])
        wave = 0.5 + 0.5 * math.sin(self._phase)
        cx, cy = self.WIDTH // 2, 24

        halo_r = (19 + 2 * wave) if self._state == "idle" else (20 + 4 * wave)
        core_r = (8 + 1 * wave) if self._state == "idle" else (8 + 2.5 * wave)
        halo_fill = _blend_hex(_PILL_BG, ring_color, 0.18 + 0.18 * wave)
        core_fill = _blend_hex(ring_color, core_color, wave)

        self.canvas.coords(self._halo_id, cx - halo_r, cy - halo_r, cx + halo_r, cy + halo_r)
        self.canvas.itemconfig(self._halo_id, fill=halo_fill)
        self.canvas.itemconfig(self._ring_id, outline=ring_color)
        self.canvas.coords(self._core_id, cx - core_r, cy - core_r, cx + core_r, cy + core_r)
        self.canvas.itemconfig(self._core_id, fill=core_fill)

    def _on_action_click(self, _event: tk.Event) -> str:
        if self._state in ("listening", "thinking", "acting", "confirm"):
            self.on_stop()
        else:
            self.on_ptt()
        return "break"

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_origin = (event.x_root, event.y_root, self.win.winfo_x(), self.win.winfo_y())
        self._dragged = False

    def _on_drag(self, event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        sx, sy, wx, wy = self._drag_origin
        dx = event.x_root - sx
        dy = event.y_root - sy
        if abs(dx) > 4 or abs(dy) > 4:
            self._dragged = True
        if self._dragged:
            nx, ny = self._clamp(wx + dx, wy + dy)
            self.win.geometry(f"{self.WIDTH}x{self.HEIGHT}+{nx}+{ny}")

    def _end_drag(self, _event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        dragged = self._dragged
        self._drag_origin = None
        self._dragged = False
        if dragged:
            if self.on_move is not None:
                self.on_move(self.win.winfo_x(), self.win.winfo_y())
        else:
            self.on_expand()

    def close(self) -> None:
        self.hide()
        if self.win.winfo_exists():
            try:
                self.win.destroy()
            except Exception:
                pass
