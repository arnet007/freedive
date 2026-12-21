"""Click-through, capture-excluded ink.draw overlay, floating captions, and inline confirm tooltip."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import tkinter as tk
from typing import Any, Callable

from freefall.capture.displays import pick_display

from ripple import _shot_dimensions, parse_pointer_command

_TRANSPARENT_KEY = "#010203"
_BG = "#0F131A"
_BORDER = "#2A3346"
_TEXT = "#F3F6FA"
_MUTED = "#94A3B8"
_ACCENT = "#2EE6D6"
_DEFAULT_INK = "#4285FF"
_DANGER = "#F87171"

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WDA_EXCLUDEFROMCAPTURE = 0x00000011


def _get_display_bounds() -> tuple[float, float, float, float]:
    try:
        d = pick_display(0)
        return float(d.x), float(d.y), float(d.width_pt), float(d.height_pt)
    except Exception:
        return 0.0, 0.0, 1920.0, 1080.0


def _apply_exstyle(win: tk.Toplevel, *, click_through: bool, rounded: bool = False) -> None:
    win.update_idletasks()
    try:
        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
        ex = u32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        flags = _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
        if click_through:
            u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ex | _WS_EX_LAYERED | _WS_EX_TRANSPARENT | flags)
        else:
            u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, (ex | flags) & ~_WS_EX_TRANSPARENT)
        u32.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)
        if rounded:
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        # Always assert HWND_TOPMOST (-1) with SWP_SHOWWINDOW | SWP_NOACTIVATE | SWP_FRAMECHANGED
        u32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0020 | 0x0040)
    except Exception:
        pass


def parse_confirm_target(extra: str = "", text: str = "") -> tuple[int, int] | None:
    """Extract shot-space (x, y) from JSON extra payload or fallback command text."""
    if extra:
        try:
            data = json.loads(extra)
            if isinstance(data, dict) and "x" in data and "y" in data:
                return int(round(float(data["x"]))), int(round(float(data["y"])))
        except Exception:
            pass
    parsed = parse_pointer_command(text)
    if parsed is not None:
        return parsed[0], parsed[1]
    return None


def clamp_anchor(
    anchor_x: int,
    anchor_y: int,
    box_w: int,
    box_h: int,
    disp_x: float,
    disp_y: float,
    disp_w: float,
    disp_h: float,
    *,
    offset_x: int = 18,
    offset_y: int = -12,
    margin: int = 12,
) -> tuple[int, int]:
    """Place tooltip beside (anchor_x, anchor_y) while staying inside display bounds."""
    left = int(disp_x) + margin
    top = int(disp_y) + margin
    right = int(disp_x + disp_w) - box_w - margin
    bottom = int(disp_y + disp_h) - box_h - margin

    px = anchor_x + offset_x
    if px > right:
        px = anchor_x - box_w - offset_x
    py = anchor_y + offset_y
    if py > bottom:
        py = anchor_y - box_h - 10

    px = max(left, min(px, max(left, right)))
    py = max(top, min(py, max(top, bottom)))
    return px, py


def _safe_color(color: Any, fallback: str = _DEFAULT_INK) -> str:
    if isinstance(color, str) and color.startswith("#") and len(color) in (4, 7):
        return color
    return fallback


class ScreenOverlay:
    """Full-screen transparent ink.draw canvas + floating caption + inline confirm tooltip."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        enabled: bool = True,
        max_edge: int = 1280,
        top_anchor_y: int = 94,
    ) -> None:
        self.root = root
        self.enabled = enabled
        self.max_edge = max_edge
        self.top_anchor_y = top_anchor_y

        self._disp_x, self._disp_y, self._disp_w, self._disp_h = _get_display_bounds()
        self._shot_w, self._shot_h = _shot_dimensions(self._disp_w, self._disp_h, max_edge)

        # Full-screen ink canvas (lazy-shown only while items exist)
        self._ink_win: tk.Toplevel | None = None
        self._ink_canvas: tk.Canvas | None = None
        self._ink_seq = 0
        self._ink_items: dict[int, list[int]] = {}
        self._ink_timers: dict[int, str] = {}

        # Floating borderless caption pill (for `say` / clarifications)
        self._cap_win: tk.Toplevel | None = None
        self._cap_lbl: tk.Label | None = None
        self._cap_timer: str | None = None

        # Target-anchored inline confirmation tooltip (clickable, no focus steal)
        self._cfm_win: tk.Toplevel | None = None
        self._cfm_lbl: tk.Label | None = None
        self._cfm_cb: Callable[[bool], None] | None = None
        self._cfm_always_cb: Callable[[], None] | None = None

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if not enabled:
            self.clear_ink()

    def toggle_enabled(self) -> bool:
        self.set_enabled(not self.enabled)
        return self.enabled

    def shot_to_screen(self, sx: float, sy: float) -> tuple[int, int]:
        px = self._disp_x + (float(sx) / self._shot_w) * self._disp_w
        py = self._disp_y + (float(sy) / self._shot_h) * self._disp_h
        return int(round(px)), int(round(py))

    def _to_canvas(self, sx: float, sy: float) -> tuple[int, int]:
        # Full-screen canvas origin is (disp_x, disp_y)
        px = (float(sx) / self._shot_w) * self._disp_w
        py = (float(sy) / self._shot_h) * self._disp_h
        return int(round(px)), int(round(py))

    def _ensure_ink_window(self) -> tk.Canvas:
        if self._ink_win is not None and self._ink_win.winfo_exists() and self._ink_canvas is not None:
            return self._ink_canvas
        win = tk.Toplevel(self.root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-transparentcolor", _TRANSPARENT_KEY)
        win.configure(bg=_TRANSPARENT_KEY)
        w, h = int(round(self._disp_w)), int(round(self._disp_h))
        x, y = int(round(self._disp_x)), int(round(self._disp_y))
        win.geometry(f"{w}x{h}+{x}+{y}")
        canvas = tk.Canvas(win, width=w, height=h, bg=_TRANSPARENT_KEY, highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        self._ink_win = win
        self._ink_canvas = canvas
        return canvas

    def _show_ink_window(self) -> None:
        if self._ink_win is None or not self._ink_win.winfo_exists():
            return
        if self._ink_win.state() != "normal":
            self._ink_win.deiconify()
            self._ink_win.lift()
            _apply_exstyle(self._ink_win, click_through=True, rounded=False)

    def _maybe_hide_ink_window(self) -> None:
        if not self._ink_items and self._ink_win is not None and self._ink_win.winfo_exists():
            self._ink_win.withdraw()

    def clear_ink(self) -> None:
        if self._ink_canvas is not None and self._ink_win is not None and self._ink_win.winfo_exists():
            for timer_id in list(self._ink_timers.values()):
                try:
                    self._ink_win.after_cancel(timer_id)
                except Exception:
                    pass
            self._ink_canvas.delete("all")
        self._ink_timers.clear()
        self._ink_items.clear()
        self._maybe_hide_ink_window()

    def draw(self, payload: dict[str, Any]) -> None:
        """Render an ink.draw payload on the click-through screen overlay."""
        if not isinstance(payload, dict):
            return
        shape = str(payload.get("shape") or "").strip().lower()
        if shape == "clear":
            self.clear_ink()
            return
        if not self.enabled or not shape:
            return

        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        color = _safe_color(payload.get("color"), _DEFAULT_INK)
        try:
            ttl_ms = int(payload.get("ttl_ms") or 2500)
        except Exception:
            ttl_ms = 2500
        ttl_ms = max(400, min(ttl_ms, 15000))

        canvas = self._ensure_ink_window()
        self._show_ink_window()
        ids: list[int] = []

        try:
            if shape == "circle":
                if "r" in params:
                    cx, cy = self._to_canvas(params.get("x", 0), params.get("y", 0))
                    r = max(10, int(round(float(params["r"]) * (self._disp_w / self._shot_w))))
                    ids.append(canvas.create_oval(cx - r - 3, cy - r - 3, cx + r + 3, cy + r + 3, outline="#0B1117", width=5))
                    ids.append(canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline=color, width=3))
                else:
                    x1, y1 = self._to_canvas(params.get("x", 0), params.get("y", 0))
                    x2, y2 = self._to_canvas(
                        float(params.get("x", 0)) + float(params.get("w", 28)),
                        float(params.get("y", 0)) + float(params.get("h", 28)),
                    )
                    ids.append(canvas.create_oval(x1 - 3, y1 - 3, x2 + 3, y2 + 3, outline="#0B1117", width=5))
                    ids.append(canvas.create_oval(x1, y1, x2, y2, outline=color, width=3))
            elif shape == "rect":
                x1, y1 = self._to_canvas(params.get("x", 0), params.get("y", 0))
                x2, y2 = self._to_canvas(
                    float(params.get("x", 0)) + float(params.get("w", 100)),
                    float(params.get("y", 0)) + float(params.get("h", 60)),
                )
                ids.append(canvas.create_rectangle(x1 - 2, y1 - 2, x2 + 2, y2 + 2, outline="#0B1117", width=4))
                ids.append(canvas.create_rectangle(x1, y1, x2, y2, outline=color, width=2, dash=(8, 4)))
            elif shape == "arrow":
                x1, y1 = self._to_canvas(params.get("x1", 0), params.get("y1", 0))
                x2, y2 = self._to_canvas(params.get("x2", 0), params.get("y2", 0))
                ids.append(canvas.create_line(x1, y1, x2, y2, fill="#0B1117", width=6, arrow=tk.LAST, arrowshape=(14, 18, 7)))
                ids.append(canvas.create_line(x1, y1, x2, y2, fill=color, width=3, arrow=tk.LAST, arrowshape=(12, 16, 6)))
            elif shape in ("label", "step", "answer"):
                px, py = self._to_canvas(params.get("x", 0), params.get("y", 0))
                text = str(params.get("text") or "").strip()[:140]
                if not text and shape == "step" and params.get("n") is not None:
                    text = f"Step {params['n']}"
                if not text:
                    return
                if shape == "step" and params.get("n") is not None:
                    badge_txt = str(params["n"])
                    text_id = canvas.create_text(
                        px + 28,
                        py,
                        text=text,
                        fill=_TEXT,
                        font=("Segoe UI Semibold", 10),
                        anchor="w",
                    )
                    bbox = canvas.bbox(text_id)
                    if bbox:
                        bx1, by1, bx2, by2 = bbox[0] - 32, bbox[1] - 5, bbox[2] + 10, bbox[3] + 5
                        pill_id = canvas.create_rectangle(bx1, by1, bx2, by2, fill=_BG, outline=color, width=2)
                        badge_id = canvas.create_oval(bx1 + 5, by1 + 4, bx1 + 25, by2 - 4, fill=color, outline="")
                        num_id = canvas.create_text(
                            bx1 + 15,
                            (by1 + by2) // 2,
                            text=badge_txt,
                            fill="#0B1117",
                            font=("Segoe UI Semibold", 9),
                        )
                        canvas.tag_raise(badge_id, pill_id)
                        canvas.tag_raise(num_id, badge_id)
                        canvas.tag_raise(text_id, pill_id)
                        ids.extend([pill_id, badge_id, num_id, text_id])
                else:
                    text_id = canvas.create_text(
                        px + 10,
                        py,
                        text=text,
                        fill=_TEXT,
                        font=("Segoe UI Semibold", 10),
                        anchor="w",
                    )
                    bbox = canvas.bbox(text_id)
                    if bbox:
                        pill_id = canvas.create_rectangle(
                            bbox[0] - 8,
                            bbox[1] - 5,
                            bbox[2] + 8,
                            bbox[3] + 5,
                            fill=_BG,
                            outline=color if shape == "answer" else _BORDER,
                            width=2,
                        )
                        canvas.tag_raise(text_id, pill_id)
                        ids.extend([pill_id, text_id])
        except Exception:
            for item_id in ids:
                canvas.delete(item_id)
            return

        if not ids:
            return
        self._ink_seq += 1
        gid = self._ink_seq
        self._ink_items[gid] = ids
        if self._ink_win is not None:
            self._ink_timers[gid] = self._ink_win.after(ttl_ms, lambda g=gid: self._remove_group(g))

    def _remove_group(self, gid: int) -> None:
        self._ink_timers.pop(gid, None)
        ids = self._ink_items.pop(gid, None)
        if ids and self._ink_canvas is not None and self._ink_win is not None and self._ink_win.winfo_exists():
            for item_id in ids:
                self._ink_canvas.delete(item_id)
        self._maybe_hide_ink_window()

    def show_caption(self, text: str, ttl_ms: int = 4500) -> None:
        """Float a borderless dark caption pill right below the top-center orb."""
        clean = " ".join((text or "").strip().split())
        if not clean:
            return
        if len(clean) > 220:
            clean = clean[:217] + "..."

        if self._cap_win is None or not self._cap_win.winfo_exists():
            win = tk.Toplevel(self.root)
            win.withdraw()
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.attributes("-alpha", 0.94)
            win.configure(bg=_BORDER)
            inner = tk.Frame(win, bg=_BG, padx=16, pady=8)
            inner.pack(fill="both", expand=True, padx=1, pady=1)
            lbl = tk.Label(
                inner,
                text="",
                bg=_BG,
                fg=_TEXT,
                font=("Segoe UI", 10),
                wraplength=520,
                justify="center",
            )
            lbl.pack()
            self._cap_win = win
            self._cap_lbl = lbl

        assert self._cap_win is not None and self._cap_lbl is not None
        if self._cap_timer is not None:
            try:
                self._cap_win.after_cancel(self._cap_timer)
            except Exception:
                pass
            self._cap_timer = None

        self._cap_lbl.config(text=clean)
        self._cap_win.update_idletasks()
        w = max(140, self._cap_win.winfo_reqwidth())
        h = self._cap_win.winfo_reqheight()
        x = int(self._disp_x + (self._disp_w - w) // 2)
        y = int(self._disp_y + self.top_anchor_y)
        self._cap_win.geometry(f"{w}x{h}+{x}+{y}")
        self._cap_win.deiconify()
        self._cap_win.lift()
        _apply_exstyle(self._cap_win, click_through=True, rounded=True)
        self._cap_timer = self._cap_win.after(max(1200, ttl_ms), self.hide_caption)

    def hide_caption(self) -> None:
        self._cap_timer = None
        if self._cap_win is not None and self._cap_win.winfo_exists():
            self._cap_win.withdraw()

    def show_confirm(
        self,
        prompt_text: str,
        target_xy: tuple[int, int] | None,
        on_answer: Callable[[bool], None],
        on_always: Callable[[], None] | None = None,
    ) -> None:
        """Show sleek black confirmation pill anchored beside target_xy (or below top orb)."""
        self._cfm_cb = on_answer
        self._cfm_always_cb = on_always
        if self._cfm_win is None or not self._cfm_win.winfo_exists():
            win = tk.Toplevel(self.root)
            win.withdraw()
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.attributes("-alpha", 0.96)
            win.configure(bg=_BORDER)

            card = tk.Frame(win, bg=_BG, padx=12, pady=8)
            card.pack(fill="both", expand=True, padx=1, pady=1)

            top_row = tk.Frame(card, bg=_BG)
            top_row.pack(fill="x")
            dot = tk.Canvas(top_row, width=8, height=8, bg=_BG, highlightthickness=0)
            dot.pack(side="left", padx=(0, 7))
            dot.create_oval(0, 0, 8, 8, fill=_DANGER, outline="")
            lbl = tk.Label(
                top_row,
                text="",
                bg=_BG,
                fg=_TEXT,
                font=("Segoe UI Semibold", 9),
                anchor="w",
                justify="left",
                wraplength=340,
            )
            lbl.pack(side="left", fill="x", expand=True)

            bot_row = tk.Frame(card, bg=_BG)
            bot_row.pack(fill="x", pady=(6, 0))
            tk.Label(
                bot_row,
                text="Alt+Y: Allow · Alt+A: Always · Alt+N: Deny",
                bg=_BG,
                fg=_MUTED,
                font=("Segoe UI", 8),
            ).pack(side="left")

            tk.Button(
                bot_row,
                text="Deny",
                bg="#7F1D1D",
                fg=_TEXT,
                activebackground="#991B1B",
                activeforeground=_TEXT,
                relief="flat",
                bd=0,
                padx=8,
                pady=2,
                font=("Segoe UI Semibold", 8),
                cursor="hand2",
                command=lambda: self._emit_confirm(False),
            ).pack(side="right", padx=(5, 0))
            tk.Button(
                bot_row,
                text="Always",
                bg="#0F3D3E",
                fg=_ACCENT,
                activebackground="#145354",
                activeforeground=_TEXT,
                relief="flat",
                bd=0,
                padx=8,
                pady=2,
                font=("Segoe UI Semibold", 8),
                cursor="hand2",
                command=self._emit_always,
            ).pack(side="right", padx=(5, 0))
            tk.Button(
                bot_row,
                text="Allow",
                bg="#166534",
                fg=_TEXT,
                activebackground="#15803D",
                activeforeground=_TEXT,
                relief="flat",
                bd=0,
                padx=8,
                pady=2,
                font=("Segoe UI Semibold", 8),
                cursor="hand2",
                command=lambda: self._emit_confirm(True),
            ).pack(side="right", padx=(8, 0))

            self._cfm_win = win
            self._cfm_lbl = lbl

        assert self._cfm_win is not None and self._cfm_lbl is not None
        summary = " ".join((prompt_text or "").strip().split())
        if len(summary) > 120:
            summary = summary[:117] + "..."
        self._cfm_lbl.config(text=summary)
        self._cfm_win.update_idletasks()
        w = max(250, self._cfm_win.winfo_reqwidth())
        h = self._cfm_win.winfo_reqheight()

        if target_xy is not None:
            px_anchor, py_anchor = self.shot_to_screen(target_xy[0], target_xy[1])
            x, y = clamp_anchor(
                px_anchor,
                py_anchor,
                w,
                h,
                self._disp_x,
                self._disp_y,
                self._disp_w,
                self._disp_h,
            )
        else:
            x = int(self._disp_x + (self._disp_w - w) // 2)
            y = int(self._disp_y + self.top_anchor_y)

        self._cfm_win.geometry(f"{w}x{h}+{x}+{y}")
        self._cfm_win.deiconify()
        self._cfm_win.attributes("-topmost", True)
        self._cfm_win.lift()
        _apply_exstyle(self._cfm_win, click_through=False, rounded=True)
        self._cfm_win.update_idletasks()

    def _emit_confirm(self, approve: bool) -> None:
        cb = self._cfm_cb
        self.hide_confirm()
        if cb is not None:
            cb(approve)

    def _emit_always(self) -> None:
        always_cb = self._cfm_always_cb
        cb = self._cfm_cb
        self.hide_confirm()
        if always_cb is not None:
            always_cb()
        elif cb is not None:
            cb(True)

    def hide_confirm(self) -> None:
        self._cfm_cb = None
        self._cfm_always_cb = None
        if self._cfm_win is not None and self._cfm_win.winfo_exists():
            self._cfm_win.withdraw()

    def close(self) -> None:
        self.clear_ink()
        self.hide_caption()
        self.hide_confirm()
        for win in (self._ink_win, self._cap_win, self._cfm_win):
            if win is not None and win.winfo_exists():
                try:
                    win.destroy()
                except Exception:
                    pass
