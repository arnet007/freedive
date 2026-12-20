"""Skydive-style native 'Ask Anything....' glowing pill bar and upward drawer."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import time
import tkinter as tk
from typing import Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageTk

from runner import RunMode

DEFAULT_MACROS: list[tuple[str, str]] = [
    ("New Tab", "Open a new Chrome tab"),
    ("Close Tab", "Close the current Chrome tab"),
    ("Desktop", "Press Win+D to show the desktop"),
    ("Set Wallpaper", "Save this image to Downloads, open it in Windows Photos, set it as desktop background, and press Win+D"),
]

BG = "#090717"
SURFACE = "#151226"
BORDER = "#3B3754"
TEXT = "#F8FAFC"
MUTED = "#94A3B8"
ACCENT = "#00F0FF"
VIOLET = "#8B5CF6"
MAGENTA = "#EC4899"
AMBER = "#F59E0B"
DANGER = "#EF4444"
PILL_W = 540
PILL_H = 62
PLACEHOLDER = "Ask Anything...."

MODE_LABELS: dict[RunMode, tuple[str, str]] = {
    "live_noconfirm": ("LIVE", "#0B2E36"),
    "live_confirm": ("LIVE+ASK", "#3B2810"),
    "dry_run": ("DRY", "#1E2236"),
}


def _load_macros() -> list[tuple[str, str]]:
    path = Path.home() / ".freefall" / "macros.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            out = [(str(item["label"]), str(item["prompt"])) for item in data if item.get("label") and item.get("prompt")]
            if out:
                return out[:6]
    except Exception:
        pass
    return list(DEFAULT_MACROS)


def _make_pill_bg(width: int = PILL_W, height: int = PILL_H, *, pad: int = 0) -> Image.Image:
    """Render 4x supersampled anti-aliased Skydive cyan -> obsidian -> violet pill backdrop."""
    ss = 2
    W, H = width * ss, height * ss
    P = pad * ss
    iw, ih = W + 2 * P, H + 2 * P

    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    nx = xx / max(1, W - 1)
    ny = yy / max(1, H - 1)

    # Smooth horizontal gradient blending seamlessly through entry center (#0B1020)
    left_c = np.array((7.0, 26.0, 36.0), dtype=np.float32)
    mid_c = np.array((11.0, 16.0, 32.0), dtype=np.float32)
    right_c = np.array((24.0, 10.0, 46.0), dtype=np.float32)
    t = nx[..., None]
    base = np.where(
        t < 0.5,
        left_c + (mid_c - left_c) * (t * 2.0),
        mid_c + (right_c - mid_c) * ((t - 0.5) * 2.0),
    )

    # Soft radial cyan bloom at left and violet bloom at right (edge-biased so entry center stays clean)
    d_cyan = np.sqrt(((nx - 0.16) * 2.0) ** 2 + ((ny - 0.35) * 1.15) ** 2)
    cyan_w = np.clip(1.0 - d_cyan / 0.62, 0.0, 1.0) ** 2.1
    base += cyan_w[..., None] * np.array((0.0, 185.0, 215.0), dtype=np.float32) * 0.48

    d_vio = np.sqrt(((nx - 0.85) * 2.0) ** 2 + ((ny - 0.60) * 1.15) ** 2)
    vio_w = np.clip(1.0 - d_vio / 0.66, 0.0, 1.0) ** 2.0
    base += vio_w[..., None] * np.array((124.0, 58.0, 237.0), dtype=np.float32) * 0.56

    rgb = np.clip(base, 0, 255).astype(np.uint8)
    pill = Image.fromarray(rgb, mode="RGB").convert("RGBA")

    # Anti-aliased capsule mask
    r = H // 2
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=r, fill=255)
    pill.putalpha(mask)

    # Crisp metallic pill outer bevel + subtle cyan/violet inner sheen
    draw = ImageDraw.Draw(pill)
    draw.rounded_rectangle((1, 1, W - 2, H - 2), radius=r, outline=(130, 140, 175, 190), width=3)
    draw.rounded_rectangle((4, 4, W - 5, H - 5), radius=r - 3, outline=(0, 240, 255, 75), width=2)

    if pad > 0:
        canvas = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
        glow = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.rounded_rectangle((P, P, P + W // 2, P + H - 1), radius=r, fill=(0, 210, 255, 85))
        gd.rounded_rectangle((P + W // 2, P, P + W - 1, P + H - 1), radius=r, fill=(139, 92, 246, 95))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=pad * 0.75))
        canvas = Image.alpha_composite(canvas, glow)
        canvas.alpha_composite(pill, (P, P))
        return canvas.resize((width + 2 * pad, height + 2 * pad), Image.Resampling.LANCZOS)

    return pill.resize((width, height), Image.Resampling.LANCZOS)


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def _blit_layered_rgba(hwnd: int, img: Image.Image, x: int, y: int, *, alpha_mult: int = 255) -> None:
    if not hwnd:
        return
    w, h = img.size
    arr = np.asarray(img, dtype=np.uint8)
    a = arr[..., 3].astype(np.float32) / 255.0
    bgra = np.empty_like(arr)
    bgra[..., 0] = np.clip(arr[..., 2].astype(np.float32) * a, 0, 255).astype(np.uint8)
    bgra[..., 1] = np.clip(arr[..., 1].astype(np.float32) * a, 0, 255).astype(np.uint8)
    bgra[..., 2] = np.clip(arr[..., 0].astype(np.float32) * a, 0, 255).astype(np.uint8)
    bgra[..., 3] = arr[..., 3]
    raw = bgra.tobytes()

    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    hdc_screen = u32.GetDC(0)
    hdc_mem = g32.CreateCompatibleDC(hdc_screen)

    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0

    bits = ctypes.c_void_p()
    hbm = g32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    if not hbm:
        g32.DeleteDC(hdc_mem)
        u32.ReleaseDC(0, hdc_screen)
        return

    old_bm = g32.SelectObject(hdc_mem, hbm)
    ctypes.memmove(bits, raw, len(raw))

    pt_dst = _POINT(int(x), int(y))
    sz = _SIZE(w, h)
    pt_src = _POINT(0, 0)
    blend = _BLENDFUNCTION(0, 0, int(alpha_mult), 1)
    u32.UpdateLayeredWindow(hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz), hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2)

    g32.SelectObject(hdc_mem, old_bm)
    g32.DeleteObject(hbm)
    g32.DeleteDC(hdc_mem)
    u32.ReleaseDC(0, hdc_screen)


def _make_chevron_btn(size: int = 44) -> Image.Image:
    """Render Skydive's dark circular metallic button with glowing cyan upward chevron."""
    scale = 2
    S = size * scale
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = 2 * scale
    d.ellipse((pad, pad, S - pad, S - pad), fill=(26, 28, 36, 255), outline=(105, 115, 135, 180), width=2)
    # Soft top highlight arc
    d.ellipse((pad + 4, pad + 3, S - pad - 4, S // 2 + 12), fill=(52, 56, 72, 110))

    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    cx, cy = S // 2, S // 2
    pts = [
        (cx - 12 * scale // 2, cy + 8 * scale // 2),
        (cx, cy - 10 * scale // 2),
        (cx + 12 * scale // 2, cy + 8 * scale // 2),
        (cx, cy + 3 * scale // 2),
    ]
    gd.polygon(pts, fill=(0, 240, 255, 255))
    bloom = glow.filter(ImageFilter.GaussianBlur(radius=4))
    img = Image.alpha_composite(img, bloom)
    img = Image.alpha_composite(img, glow)
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _make_mic_btn(size: int = 36, *, active: bool = False) -> Image.Image:
    """Render a crisp anti-aliased microphone button matching the Skydive SVG icon."""
    scale = 2
    S = size * scale
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = 2 * scale
    if active:
        d.ellipse((pad, pad, S - pad, S - pad), fill=(11, 52, 66, 235), outline=(0, 240, 255, 220), width=3)
    else:
        d.ellipse((pad, pad, S - pad, S - pad), fill=(26, 22, 46, 220), outline=(120, 130, 165, 135), width=2)

    fg = (0, 240, 255, 255) if active else (226, 232, 240, 240)
    glyph = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glyph)
    cx, cy = S // 2, S // 2
    # Mic capsule
    gd.rounded_rectangle((cx - 7, cy - 17, cx + 7, cy + 3), radius=7, outline=fg, width=4)
    # U-cradle arc
    gd.arc((cx - 14, cy - 10, cx + 14, cy + 12), start=0, end=180, fill=fg, width=4)
    # Stem & base
    gd.line((cx, cy + 12, cx, cy + 20), fill=fg, width=4)
    gd.line((cx - 8, cy + 20, cx + 8, cy + 20), fill=fg, width=4)

    if active:
        bloom = glyph.filter(ImageFilter.GaussianBlur(radius=3.5))
        img = Image.alpha_composite(img, bloom)
    img = Image.alpha_composite(img, glyph)
    return img.resize((size, size), Image.Resampling.LANCZOS)


class SPI_WORKAREA(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class FloatingPopup:
    """Always-on-top, capture-excluded Skydive 'Ask Anything....' pill bar + drawer."""

    def __init__(
        self,
        root: tk.Tk,
        on_send_text: Callable[[str], None],
        on_toggle_mic: Callable[[], None],
        on_ptt_once: Callable[[], None],
        on_stop_task: Callable[[], None],
        on_cycle_mode: Callable[[], None],
        on_confirm: Callable[[bool], None],
        on_always_confirm: Callable[[], None] | None = None,
        on_open_log: Callable[[], None] | None = None,
        on_open_runs: Callable[[], None] | None = None,
    ) -> None:
        self.root = root
        self.on_send_text = on_send_text
        self.on_toggle_mic = on_toggle_mic
        self.on_ptt_once = on_ptt_once
        self.on_stop_task = on_stop_task
        self.on_cycle_mode = on_cycle_mode
        self.on_confirm = on_confirm
        self.on_always_confirm = on_always_confirm or (lambda: on_confirm(True))
        self.on_open_log = on_open_log or (lambda: None)
        self.on_open_runs = on_open_runs or (lambda: None)

        self._visible = True
        self._click_through = False
        self._drawer_open = False
        self._confirm_open = False
        self._history: list[str] = []
        self._state = "idle"
        self._listening = False
        self._drag_offset = (0, 0)
        self._last_app_hwnd = 0
        self._has_placeholder = True

        self.root.title("Freedive")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-transparentcolor", "#010203")
        self.root.configure(bg="#010203")

        # Smooth 32-bit per-pixel alpha layered backdrop window for silky pill edges & neon outer glow
        self._bg_pad = 10
        self._bg_img = _make_pill_bg(PILL_W, PILL_H, pad=self._bg_pad)
        self._bg_win = tk.Toplevel(self.root)
        self._bg_win.withdraw()
        self._bg_win.overrideredirect(True)
        self._bg_win.attributes("-topmost", True)
        self._bg_win.bind("<ButtonPress-1>", self._start_drag)
        self._bg_win.bind("<B1-Motion>", self._on_drag)
        self._bg_hwnd = 0

        # Upward-expanding drawer (hidden when collapsed for pure Skydive pill look)
        self.drawer_frame = tk.Frame(self.root, bg=BG, padx=14, pady=10, highlightthickness=1, highlightbackground=BORDER)

        hdr = tk.Frame(self.drawer_frame, bg=BG)
        hdr.pack(fill="x")
        self.dot = tk.Canvas(hdr, width=10, height=10, bg=BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 8))
        self.dot_id = self.dot.create_oval(1, 1, 9, 9, fill=MAGENTA, outline="")

        self.status_lbl = tk.Label(
            hdr,
            text="Freedive  •  Idle",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI Semibold", 9),
            anchor="w",
        )
        self.status_lbl.pack(side="left", fill="x", expand=True)

        self.mode_btn = tk.Button(
            hdr,
            text="LIVE",
            bg="#0B2E36",
            fg=ACCENT,
            activebackground=SURFACE,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
            command=self._handle_cycle_mode,
        )
        self.mode_btn.pack(side="left", padx=(4, 4))

        self.mic_btn = tk.Button(
            hdr,
            text="Mic Off",
            bg=SURFACE,
            fg=TEXT,
            activebackground="#262040",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
            command=self._handle_toggle_mic,
        )
        self.mic_btn.pack(side="left", padx=(0, 4))

        for label, cb in (("Log", self.on_open_log), ("Runs", self.on_open_runs)):
            tk.Button(
                hdr,
                text=label,
                bg=SURFACE,
                fg=MUTED,
                activebackground="#262040",
                activeforeground=TEXT,
                relief="flat",
                bd=0,
                padx=6,
                pady=2,
                font=("Segoe UI", 8),
                cursor="hand2",
                command=cb,
            ).pack(side="left", padx=(0, 4))

        tk.Button(
            hdr,
            text="—",
            bg=BG,
            fg=MUTED,
            activebackground=SURFACE,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=5,
            pady=1,
            font=("Segoe UI", 9),
            cursor="hand2",
            command=self.hide,
        ).pack(side="right")

        self.detail_lbl = tk.Label(
            self.drawer_frame,
            text="PTT (Ctrl+Alt+P) • Mic loop (Ctrl+Alt+M) • Abort (Ctrl+Alt+X)",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=PILL_W - 36,
        )
        self.detail_lbl.pack(fill="x", pady=(6, 6))

        macros_row = tk.Frame(self.drawer_frame, bg=BG)
        macros_row.pack(fill="x", pady=(0, 6))
        for label, prompt in _load_macros():
            tk.Button(
                macros_row,
                text=label,
                bg=SURFACE,
                fg=MUTED,
                activebackground="#262040",
                activeforeground=TEXT,
                relief="flat",
                bd=0,
                padx=8,
                pady=2,
                font=("Segoe UI", 8),
                cursor="hand2",
                command=lambda p=prompt: self._run_macro(p),
            ).pack(side="left", padx=(0, 5))

        hist_box = tk.Frame(self.drawer_frame, bg=SURFACE, padx=8, pady=6)
        hist_box.pack(fill="x")
        self.history_lbl = tk.Label(
            hist_box,
            text="No actions yet.",
            bg=SURFACE,
            fg="#CBD5E1",
            font=("Consolas", 8),
            anchor="w",
            justify="left",
            wraplength=PILL_W - 52,
        )
        self.history_lbl.pack(fill="x")

        # Confirmation strip (shown only when confirming)
        self.confirm_frame = tk.Frame(self.root, bg="#28121A", padx=12, pady=7, highlightthickness=1, highlightbackground="#7F1D1D")
        self.confirm_lbl = tk.Label(
            self.confirm_frame,
            text="",
            bg="#28121A",
            fg="#FECACA",
            font=("Segoe UI", 9),
            anchor="w",
            wraplength=310,
            justify="left",
        )
        self.confirm_lbl.pack(side="left", fill="x", expand=True)
        tk.Button(
            self.confirm_frame,
            text="Allow",
            bg="#166534",
            fg=TEXT,
            relief="flat",
            bd=0,
            padx=7,
            pady=2,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
            command=lambda: self._answer_confirm(True),
        ).pack(side="right", padx=(5, 0))
        tk.Button(
            self.confirm_frame,
            text="Always",
            bg="#0F3D3E",
            fg=ACCENT,
            relief="flat",
            bd=0,
            padx=7,
            pady=2,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
            command=self._answer_always_confirm,
        ).pack(side="right", padx=(5, 0))
        tk.Button(
            self.confirm_frame,
            text="Deny",
            bg="#7F1D1D",
            fg=TEXT,
            relief="flat",
            bd=0,
            padx=7,
            pady=2,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
            command=lambda: self._answer_confirm(False),
        ).pack(side="right")

        # Signature Skydive 'Ask Anything....' glowing pill bar (transparent canvas over layered RGBA capsule)
        self.pill_canvas = tk.Canvas(self.root, width=PILL_W, height=PILL_H, bg="#010203", highlightthickness=0)
        self.pill_canvas.pack(side="bottom", fill="x")

        # Draw crisp button glyphs composited cleanly onto the layered pill artwork below
        self._chevron_photo = ImageTk.PhotoImage(_make_chevron_btn(44))
        self._chevron_id = self.pill_canvas.create_image(10, 9, anchor="nw", image=self._chevron_photo)
        self.pill_canvas.tag_bind(self._chevron_id, "<Button-1>", lambda _e: self._toggle_drawer())

        self.entry = tk.Entry(
            self.pill_canvas,
            bg="#0B1020",
            fg="#CBD5E1",
            insertbackground=ACCENT,
            relief="flat",
            bd=0,
            font=("Segoe UI", 13),
        )
        self.entry.insert(0, PLACEHOLDER)
        self.entry.bind("<FocusIn>", self._clear_placeholder)
        self.entry.bind("<FocusOut>", self._restore_placeholder)
        self.entry.bind("<Return>", self._submit_entry)
        self.entry.bind("<Escape>", lambda _e: self.hide())
        self.pill_canvas.create_window(66, PILL_H // 2, window=self.entry, anchor="w", width=368, height=34)

        self._mic_idle_photo = ImageTk.PhotoImage(_make_mic_btn(36, active=False))
        self._mic_active_photo = ImageTk.PhotoImage(_make_mic_btn(36, active=True))
        self._mic_btn_id = self.pill_canvas.create_image(PILL_W - 72, PILL_H // 2, anchor="center", image=self._mic_idle_photo)
        self.pill_canvas.tag_bind(self._mic_btn_id, "<Button-1>", lambda _e: self._handle_ptt_once())

        self.action_btn = tk.Button(
            self.pill_canvas,
            text="→",
            bg="#1D1635",
            fg=TEXT,
            activebackground="#2C2252",
            activeforeground=ACCENT,
            relief="flat",
            bd=0,
            font=("Segoe UI Semibold", 13),
            cursor="hand2",
            command=self._handle_action_btn,
        )
        self.pill_canvas.create_window(PILL_W - 30, PILL_H // 2, window=self.action_btn, anchor="center", width=36, height=36)

        # Drag bindings on pill background & drawer header
        for widget in (self.pill_canvas, hdr, self.status_lbl, self.dot):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)

        self._position_bottom_center()
        self._apply_window_styles()
        self._track_foreground()

    def _clear_placeholder(self, _event: tk.Event | None = None) -> None:
        if self._has_placeholder:
            self.entry.delete(0, tk.END)
            self.entry.config(fg=TEXT)
            self._has_placeholder = False

    def _restore_placeholder(self, _event: tk.Event | None = None) -> None:
        if not self.entry.get().strip():
            self.entry.delete(0, tk.END)
            self.entry.insert(0, PLACEHOLDER)
            self.entry.config(fg="#94A3B8")
            self._has_placeholder = True

    def _hwnd(self) -> int:
        self.root.update_idletasks()
        return ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()

    def _track_foreground(self) -> None:
        try:
            fg = ctypes.windll.user32.GetForegroundWindow()
            if fg and fg != self._hwnd():
                self._last_app_hwnd = fg
        except Exception:
            pass
        self.root.after(250, self._track_foreground)

    def _restore_app_focus(self) -> None:
        hwnd = self._last_app_hwnd
        if not hwnd or hwnd == self._hwnd():
            return
        u32 = ctypes.windll.user32
        if u32.IsWindow(hwnd):
            u32.SetForegroundWindow(hwnd)

    def _handle_cycle_mode(self) -> None:
        self.on_cycle_mode()
        self._restore_app_focus()

    def _handle_ptt_once(self) -> None:
        self._restore_app_focus()
        self.on_ptt_once()

    def _handle_toggle_mic(self) -> None:
        self._restore_app_focus()
        self.on_toggle_mic()

    def _sync_bg_window(self) -> None:
        if not self._bg_win.winfo_exists():
            return
        if not self._visible:
            self._bg_win.withdraw()
            return
        self.root.update_idletasks()
        bx = self.root.winfo_x() - self._bg_pad
        by = self.root.winfo_y() + max(0, self.root.winfo_height() - PILL_H) - self._bg_pad
        if not self._bg_hwnd:
            self._bg_win.deiconify()
            self._bg_win.update_idletasks()
            u32 = ctypes.windll.user32
            u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            self._bg_hwnd = u32.GetParent(self._bg_win.winfo_id()) or self._bg_win.winfo_id()
            ex = u32.GetWindowLongPtrW(self._bg_hwnd, -20)
            u32.SetWindowLongPtrW(self._bg_hwnd, -20, ex | 0x00080000 | 0x08000000 | 0x00000080)
            u32.SetWindowDisplayAffinity(self._bg_hwnd, 0x00000011)
        elif self._bg_win.state() != "normal":
            self._bg_win.deiconify()
        alpha_m = 132 if self._click_through else 255
        _blit_layered_rgba(self._bg_hwnd, self._bg_img, bx, by, alpha_mult=alpha_m)
        # Keep layered backdrop strictly right behind interactive controls
        u32 = ctypes.windll.user32
        u32.SetWindowPos(self._bg_hwnd, self._hwnd(), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)

    def _apply_window_styles(self) -> None:
        hwnd = self._hwnd()
        u32 = ctypes.windll.user32
        u32.SetWindowDisplayAffinity(hwnd, 0x00000011)  # WDA_EXCLUDEFROMCAPTURE
        # No SetWindowRgn on the pill! The silky rounded capsule comes from _bg_win (UpdateLayeredWindow).
        if self._drawer_open or self._confirm_open:
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
        self._sync_bg_window()

    def set_click_through(self, enabled: bool) -> None:
        if self._click_through == enabled:
            return
        self._click_through = enabled
        self.root.attributes("-alpha", 0.52 if enabled else 0.98)
        self.root.update_idletasks()

        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t

        hwnd = self._hwnd()
        style = u32.GetWindowLongPtrW(hwnd, -20)
        if enabled:
            new_style = style | 0x00080000 | 0x00000020
        else:
            new_style = style & ~0x00000020
        u32.SetWindowLongPtrW(hwnd, -20, new_style)
        u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020)
        if self._bg_hwnd:
            bs = u32.GetWindowLongPtrW(self._bg_hwnd, -20)
            u32.SetWindowLongPtrW(self._bg_hwnd, -20, (bs | 0x00000020) if enabled else (bs & ~0x00000020))
        self._apply_window_styles()

    def _position_bottom_center(self) -> None:
        self.root.update_idletasks()
        w = PILL_W
        h = max(PILL_H, self.root.winfo_reqheight())
        wa = SPI_WORKAREA()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(wa), 0)
        x = wa.left + ((wa.right - wa.left) - w) // 2
        y = wa.bottom - h - 22
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _toggle_drawer(self) -> None:
        self._drawer_open = not self._drawer_open
        if self._drawer_open:
            self.drawer_frame.pack(side="top", fill="x", pady=(0, 6), before=self.pill_canvas)
        else:
            self.drawer_frame.pack_forget()
        self._repack_height()

    def add_history(self, text: str) -> None:
        clean = " ".join(text.strip().split())
        if not clean:
            return
        stamp = time.strftime("%H:%M:%S")
        self._history.append(f"{stamp}  {clean[:68]}")
        self._history = self._history[-8:]
        self.history_lbl.config(text="\n".join(self._history))
        if self._drawer_open:
            self._repack_height()

    def _run_macro(self, prompt: str) -> None:
        self._restore_app_focus()
        self.on_send_text(prompt)

    def _repack_height(self) -> None:
        self.root.update_idletasks()
        w = PILL_W
        old_h = self.root.winfo_height()
        h = max(PILL_H, self.root.winfo_reqheight())
        x = self.root.winfo_x()
        y = self.root.winfo_y()
        if old_h > 1 and h != old_h:
            y = max(0, y + (old_h - h))
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.update_idletasks()
        self._apply_window_styles()

    def _start_drag(self, event: tk.Event) -> None:
        # Ignore clicks on chevron / mic buttons so they trigger cleanly
        if event.widget is self.pill_canvas and (event.x <= 58 or event.x >= PILL_W - 94):
            return
        self._drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _on_drag(self, event: tk.Event) -> None:
        if event.widget is self.pill_canvas and (event.x <= 58 or event.x >= PILL_W - 94):
            return
        dx, dy = self._drag_offset
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")
        self._sync_bg_window()

    def _submit_entry(self, _event: tk.Event | None = None) -> None:
        if self._has_placeholder:
            return
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, tk.END)
        self._restore_app_focus()
        self.on_send_text(text)

    def _handle_action_btn(self) -> None:
        if self._state in ("thinking", "acting"):
            self.on_stop_task()
        else:
            self._submit_entry()

    def _answer_confirm(self, approve: bool) -> None:
        self.hide_confirmation()
        self._restore_app_focus()
        self.root.update_idletasks()
        self.on_confirm(approve)

    def _answer_always_confirm(self) -> None:
        self.hide_confirmation()
        self._restore_app_focus()
        self.root.update_idletasks()
        self.on_always_confirm()

    def show(self, focus_input: bool = True) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-alpha", 0.98)
        self._visible = True
        self._apply_window_styles()
        if focus_input:
            self.entry.focus_force()

    def hide(self) -> None:
        self.root.withdraw()
        self._visible = False
        if self._bg_win.winfo_exists():
            self._bg_win.withdraw()

    def toggle(self) -> None:
        if self._visible:
            self.hide()
        else:
            self.show(focus_input=True)

    def set_state(self, state: str, detail: str = "", listening: bool = False, mode: RunMode = "live_noconfirm") -> None:
        self._state = state
        self._listening = listening

        dot_color = {
            "idle": MAGENTA,
            "listening": ACCENT,
            "thinking": VIOLET,
            "acting": AMBER,
            "confirm": DANGER,
            "error": DANGER,
        }.get(state, MAGENTA)
        self.dot.itemconfig(self.dot_id, fill=dot_color)

        title_map = {
            "idle": "Idle",
            "listening": "Listening...",
            "thinking": "Thinking...",
            "acting": "Acting...",
            "confirm": "Confirm",
            "error": "Error",
        }
        self.status_lbl.config(text=f"Freedive  •  {title_map.get(state, state.title())}")

        mic_active = listening or state == "listening"
        if listening:
            self.mic_btn.config(text="Mic On", bg="#0B2E36", fg=ACCENT)
        else:
            self.mic_btn.config(text="Mic Off", bg=SURFACE, fg=TEXT)
        self.pill_canvas.itemconfig(
            self._mic_btn_id,
            image=self._mic_active_photo if mic_active else self._mic_idle_photo,
        )

        label, bg = MODE_LABELS[mode]
        fg = ACCENT if mode == "live_noconfirm" else (AMBER if mode == "live_confirm" else TEXT)
        self.mode_btn.config(text=label, bg=bg, fg=fg)

        if state in ("thinking", "acting"):
            self.action_btn.config(text="■", bg="#451A25", fg="#F87171")
        else:
            self.action_btn.config(text="→", bg="#1D1635", fg=TEXT)

        if detail:
            self.detail_lbl.config(text=detail)
        self._repack_height()
        self.set_click_through(state in ("thinking", "acting") and self._visible)

    def show_confirmation(self, prompt_text: str, *, pop_open: bool = True) -> None:
        self.confirm_lbl.config(text=prompt_text)
        self._confirm_open = True
        self.confirm_frame.pack(side="top", fill="x", pady=(0, 6), before=self.pill_canvas)
        if pop_open or self._visible:
            self.show(focus_input=False)
        self._repack_height()

    def hide_confirmation(self) -> None:
        if self._confirm_open or self.confirm_frame.winfo_manager():
            self._confirm_open = False
            self.confirm_frame.pack_forget()
            self._repack_height()
