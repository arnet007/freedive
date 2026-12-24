"""Skydive-style native 'Ask Anything....' pill bar (single-pass 32-bit layered RGBA)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import time
import tkinter as tk
from typing import Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from runner import RunMode

DEFAULT_MACROS: list[tuple[str, str]] = [
    ("New Tab", "Open a new Chrome tab"),
    ("Close Tab", "Close the current Chrome tab"),
    ("Desktop", "Press Win+D to show the desktop"),
    ("Set Wallpaper", "Save this image to Downloads, open it in Windows Photos, set it as desktop background, and press Win+D"),
]

BG = "#0B1020"
DRAWER_BG = "#0D0A1C"
SURFACE = "#17142B"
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
PILL_PAD = 12
WIN_W = PILL_W + 2 * PILL_PAD
WIN_H = PILL_H + 2 * PILL_PAD
ENTRY_X = 68
ENTRY_W = 358
ENTRY_H = 32
PLACEHOLDER = "Ask Anything...."

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004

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


class SPI_WORKAREA(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


def _make_pill_frame(*, mic_active: bool = False, busy: bool = False) -> Image.Image:
    """Render the ENTIRE Skydive pill bar in a single 2x supersampled RGBA pass."""
    ss = 2
    W, H, P = PILL_W * ss, PILL_H * ss, PILL_PAD * ss
    iw, ih = W + 2 * P, H + 2 * P

    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    nx = xx / max(1, W - 1)
    ny = yy / max(1, H - 1)

    # Smooth cyan -> obsidian (#0B1020) -> violet horizontal gradient
    left_c = np.array((7.0, 26.0, 36.0), dtype=np.float32)
    mid_c = np.array((11.0, 16.0, 32.0), dtype=np.float32)
    right_c = np.array((24.0, 10.0, 46.0), dtype=np.float32)
    t = nx[..., None]
    base = np.where(
        t < 0.5,
        left_c + (mid_c - left_c) * (t * 2.0),
        mid_c + (right_c - mid_c) * ((t - 0.5) * 2.0),
    )

    # Edge-biased radial blooms so the center band matches entry bg (#0B1020) seamlessly
    d_cyan = np.sqrt(((nx - 0.14) * 2.3) ** 2 + ((ny - 0.42) * 1.1) ** 2)
    cyan_w = np.clip(1.0 - d_cyan / 0.56, 0.0, 1.0) ** 2.2
    base += cyan_w[..., None] * np.array((0.0, 195.0, 225.0), dtype=np.float32) * 0.52

    d_vio = np.sqrt(((nx - 0.87) * 2.2) ** 2 + ((ny - 0.58) * 1.1) ** 2)
    vio_w = np.clip(1.0 - d_vio / 0.58, 0.0, 1.0) ** 2.1
    base += vio_w[..., None] * np.array((130.0, 62.0, 240.0), dtype=np.float32) * 0.58

    # Keep the flat entry strip strictly blended to #0B1020
    ex_mask = np.clip((nx - 0.14) / 0.08, 0.0, 1.0) * np.clip((0.78 - nx) / 0.08, 0.0, 1.0)
    base = base * (1.0 - 0.85 * ex_mask[..., None]) + mid_c * (0.85 * ex_mask[..., None])

    pill = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), mode="RGB").convert("RGBA")
    r = H // 2
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=r, fill=255)
    pill.putalpha(mask)

    # Outer metallic rim + subtle cyan inner sheen
    d = ImageDraw.Draw(pill)
    d.rounded_rectangle((1, 1, W - 2, H - 2), radius=r, outline=(135, 145, 180, 195), width=3)
    d.rounded_rectangle((4, 4, W - 5, H - 5), radius=r - 3, outline=(0, 240, 255, 72), width=2)

    # ── Left circular glowing cyan upward chevron button ──────────────────
    cx, cy, cr = 31 * ss, H // 2, 22 * ss
    d.ellipse((cx - cr, cy - cr, cx + cr, cy + cr), fill=(26, 28, 38, 255), outline=(115, 125, 148, 185), width=2)
    d.pieslice((cx - cr + 3, cy - cr + 3, cx + cr - 3, cy + cr - 3), start=195, end=345, fill=(58, 62, 82, 95))
    chev_glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    cgd = ImageDraw.Draw(chev_glow)
    pts = [(cx - 12, cy + 8), (cx, cy - 11), (cx + 12, cy + 8), (cx, cy + 3)]
    cgd.polygon(pts, fill=(0, 240, 255, 255))
    pill = Image.alpha_composite(pill, chev_glow.filter(ImageFilter.GaussianBlur(radius=4)))
    pill = Image.alpha_composite(pill, chev_glow)

    # ── Right circular vector microphone button ──────────────────────────
    mx, my, mr = (PILL_W - 76) * ss, H // 2, 18 * ss
    d = ImageDraw.Draw(pill)
    if mic_active:
        d.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=(11, 52, 66, 240), outline=(0, 240, 255, 225), width=3)
        mfg = (0, 240, 255, 255)
    else:
        d.ellipse((mx - mr, my - mr, mx + mr, my + mr), fill=(30, 25, 52, 215), outline=(125, 135, 170, 145), width=2)
        mfg = (226, 232, 240, 240)
    mg = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mgd = ImageDraw.Draw(mg)
    mgd.rounded_rectangle((mx - 7, my - 17, mx + 7, my + 3), radius=7, outline=mfg, width=4)
    mgd.arc((mx - 14, my - 10, mx + 14, my + 12), start=0, end=180, fill=mfg, width=4)
    mgd.line((mx, my + 12, mx, my + 20), fill=mfg, width=4)
    mgd.line((mx - 8, my + 20, mx + 8, my + 20), fill=mfg, width=4)
    if mic_active:
        pill = Image.alpha_composite(pill, mg.filter(ImageFilter.GaussianBlur(radius=4)))
    pill = Image.alpha_composite(pill, mg)

    # ── Far-right circular send arrow / stop square button ───────────────
    ax, ay, ar = (PILL_W - 31) * ss, H // 2, 19 * ss
    d = ImageDraw.Draw(pill)
    if busy:
        d.ellipse((ax - ar, ay - ar, ax + ar, ay + ar), fill=(68, 22, 34, 240), outline=(248, 113, 113, 210), width=2)
        d.rounded_rectangle((ax - 9, ay - 9, ax + 9, ay + 9), radius=3, fill=(248, 113, 113, 255))
    else:
        d.ellipse((ax - ar, ay - ar, ax + ar, ay + ar), fill=(32, 26, 58, 230), outline=(145, 130, 215, 155), width=2)
        ag = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        agd = ImageDraw.Draw(ag)
        agd.line((ax - 11, ay, ax + 11, ay), fill=(248, 250, 252, 250), width=4)
        agd.line((ax + 3, ay - 9, ax + 12, ay), fill=(248, 250, 252, 250), width=4)
        agd.line((ax + 3, ay + 9, ax + 12, ay), fill=(248, 250, 252, 250), width=4)
        pill = Image.alpha_composite(pill, ag)

    # Soft outer cyan/violet glow onto transparent canvas
    canvas = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
    glow = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.rounded_rectangle((P, P, P + W // 2, P + H - 1), radius=r, fill=(0, 210, 255, 80))
    gd.rounded_rectangle((P + W // 2, P, P + W - 1, P + H - 1), radius=r, fill=(139, 92, 246, 92))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=P * 0.65))
    canvas = Image.alpha_composite(canvas, glow)
    canvas.alpha_composite(pill, (P, P))
    return canvas.resize((WIN_W, WIN_H), Image.Resampling.LANCZOS)


def _blit_layered(hwnd: int, img: Image.Image, x: int, y: int, *, alpha_mult: int = 255) -> None:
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


class FloatingPopup:
    """Native Skydive 'Ask Anything....' layered capsule pill + seamless entry + upward drawer."""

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
        self._drag_origin: tuple[int, int, int, int] | None = None
        self._dragged = False
        self._last_app_hwnd = 0
        self._has_placeholder = True

        # Pre-render 4 crisp pill button combinations once at startup
        self._frames: dict[tuple[bool, bool], Image.Image] = {
            (False, False): _make_pill_frame(mic_active=False, busy=False),
            (True, False): _make_pill_frame(mic_active=True, busy=False),
            (False, True): _make_pill_frame(mic_active=False, busy=True),
            (True, True): _make_pill_frame(mic_active=True, busy=True),
        }

        wa = SPI_WORKAREA()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(wa), 0)
        self._pill_x = wa.left + ((wa.right - wa.left) - PILL_W) // 2
        self._pill_y = wa.bottom - PILL_H - 22

        # ── Layer 1: Flat frameless text input (self.root) ───────────────
        self.root.title("Freedive Input")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG)

        self.entry = tk.Entry(
            self.root,
            bg=BG,
            fg="#CBD5E1",
            insertbackground=ACCENT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=("Segoe UI", 13),
        )
        self.entry.pack(fill="both", expand=True)
        self.entry.insert(0, PLACEHOLDER)
        self.entry.bind("<FocusIn>", self._clear_placeholder)
        self.entry.bind("<FocusOut>", self._restore_placeholder)
        self.entry.bind("<Return>", self._submit_entry)
        self.entry.bind("<Escape>", lambda _e: self.hide())

        # ── Layer 2: Single-pass 32-bit layered pill artwork ─────────────
        self._pill_win = tk.Toplevel(self.root)
        self._pill_win.overrideredirect(True)
        self._pill_win.attributes("-topmost", True)
        self._pill_win.geometry(f"{WIN_W}x{WIN_H}+{self._pill_x - PILL_PAD}+{self._pill_y - PILL_PAD}")
        self._pill_win.bind("<ButtonPress-1>", self._on_pill_press)
        self._pill_win.bind("<B1-Motion>", self._on_pill_drag)
        self._pill_win.bind("<ButtonRelease-1>", self._on_pill_release)
        self._pill_hwnd = 0

        # ── Layer 3: Upward-expanding drawer / confirm Toplevel ──────────
        self._drawer_win = tk.Toplevel(self.root)
        self._drawer_win.withdraw()
        self._drawer_win.overrideredirect(True)
        self._drawer_win.attributes("-topmost", True)
        self._drawer_win.configure(bg=BORDER)

        self._drawer_card = tk.Frame(self._drawer_win, bg=DRAWER_BG, padx=14, pady=10)
        self._drawer_card.pack(fill="both", expand=True, padx=1, pady=1)

        self.drawer_frame = tk.Frame(self._drawer_card, bg=DRAWER_BG)
        hdr = tk.Frame(self.drawer_frame, bg=DRAWER_BG)
        hdr.pack(fill="x")
        self.dot = tk.Canvas(hdr, width=10, height=10, bg=DRAWER_BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 8))
        self.dot_id = self.dot.create_oval(1, 1, 9, 9, fill=MAGENTA, outline="")

        self.status_lbl = tk.Label(
            hdr, text="Freedive  •  Idle", bg=DRAWER_BG, fg=TEXT, font=("Segoe UI Semibold", 9), anchor="w"
        )
        self.status_lbl.pack(side="left", fill="x", expand=True)

        self.mode_btn = tk.Button(
            hdr, text="LIVE", bg="#0B2E36", fg=ACCENT, relief="flat", bd=0, padx=8, pady=2,
            font=("Segoe UI Semibold", 8), cursor="hand2", command=self._handle_cycle_mode,
        )
        self.mode_btn.pack(side="left", padx=(4, 4))

        self.mic_btn = tk.Button(
            hdr, text="Mic Off", bg=SURFACE, fg=TEXT, relief="flat", bd=0, padx=8, pady=2,
            font=("Segoe UI Semibold", 8), cursor="hand2", command=self._handle_toggle_mic,
        )
        self.mic_btn.pack(side="left", padx=(0, 4))

        for label, cb in (("Log", self.on_open_log), ("Runs", self.on_open_runs)):
            tk.Button(
                hdr, text=label, bg=SURFACE, fg=MUTED, relief="flat", bd=0, padx=6, pady=2,
                font=("Segoe UI", 8), cursor="hand2", command=cb,
            ).pack(side="left", padx=(0, 4))

        tk.Button(
            hdr, text="—", bg=DRAWER_BG, fg=MUTED, relief="flat", bd=0, padx=5, pady=1,
            font=("Segoe UI", 9), cursor="hand2", command=self.hide,
        ).pack(side="right")

        self.detail_lbl = tk.Label(
            self.drawer_frame,
            text="PTT (Ctrl+Alt+P) • Mic loop (Ctrl+Alt+M) • Abort (Ctrl+Alt+X)",
            bg=DRAWER_BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", justify="left", wraplength=PILL_W - 36,
        )
        self.detail_lbl.pack(fill="x", pady=(6, 6))

        macros_row = tk.Frame(self.drawer_frame, bg=DRAWER_BG)
        macros_row.pack(fill="x", pady=(0, 6))
        for label, prompt in _load_macros():
            tk.Button(
                macros_row, text=label, bg=SURFACE, fg=MUTED, activebackground="#262040",
                activeforeground=TEXT, relief="flat", bd=0, padx=8, pady=2,
                font=("Segoe UI", 8), cursor="hand2", command=lambda p=prompt: self._run_macro(p),
            ).pack(side="left", padx=(0, 5))

        hist_box = tk.Frame(self.drawer_frame, bg=SURFACE, padx=8, pady=6)
        hist_box.pack(fill="x")
        self.history_lbl = tk.Label(
            hist_box, text="No actions yet.", bg=SURFACE, fg="#CBD5E1",
            font=("Consolas", 8), anchor="w", justify="left", wraplength=PILL_W - 52,
        )
        self.history_lbl.pack(fill="x")

        # Confirmation strip inside drawer window
        self.confirm_frame = tk.Frame(self._drawer_card, bg="#28121A", padx=10, pady=6)
        self.confirm_lbl = tk.Label(
            self.confirm_frame, text="", bg="#28121A", fg="#FECACA",
            font=("Segoe UI", 9), anchor="w", wraplength=310, justify="left",
        )
        self.confirm_lbl.pack(side="left", fill="x", expand=True)
        for text_lbl, bg_c, fg_c, cmd_fn in (
            ("Allow", "#166534", TEXT, lambda: self._answer_confirm(True)),
            ("Always", "#0F3D3E", ACCENT, self._answer_always_confirm),
            ("Deny", "#7F1D1D", TEXT, lambda: self._answer_confirm(False)),
        ):
            tk.Button(
                self.confirm_frame, text=text_lbl, bg=bg_c, fg=fg_c, relief="flat", bd=0,
                padx=7, pady=2, font=("Segoe UI Semibold", 8), cursor="hand2", command=cmd_fn,
            ).pack(side="right", padx=(5, 0))

        self._init_hwds()
        self._sync_positions()
        self._track_foreground()

    def _get_hwnd(self, widget: tk.Misc) -> int:
        widget.update_idletasks()
        return ctypes.windll.user32.GetParent(widget.winfo_id()) or widget.winfo_id()

    def _init_hwds(self) -> None:
        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t

        entry_hwnd = self._get_hwnd(self.root)
        self._pill_hwnd = self._get_hwnd(self._pill_win)
        drawer_hwnd = self._get_hwnd(self._drawer_win)

        # Pill layered window: per-pixel alpha, no-activate, toolwindow, capture-excluded
        ex = u32.GetWindowLongPtrW(self._pill_hwnd, _GWL_EXSTYLE)
        u32.SetWindowLongPtrW(self._pill_hwnd, _GWL_EXSTYLE, ex | _WS_EX_LAYERED | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
        u32.SetWindowDisplayAffinity(self._pill_hwnd, _WDA_EXCLUDEFROMCAPTURE)

        # Entry window: capture-excluded toolwindow
        ee = u32.GetWindowLongPtrW(entry_hwnd, _GWL_EXSTYLE)
        u32.SetWindowLongPtrW(entry_hwnd, _GWL_EXSTYLE, ee | _WS_EX_TOOLWINDOW)
        u32.SetWindowDisplayAffinity(entry_hwnd, _WDA_EXCLUDEFROMCAPTURE)

        # Drawer window: Windows 11 smooth rounded corners, capture-excluded
        de = u32.GetWindowLongPtrW(drawer_hwnd, _GWL_EXSTYLE)
        u32.SetWindowLongPtrW(drawer_hwnd, _GWL_EXSTYLE, de | _WS_EX_TOOLWINDOW)
        u32.SetWindowDisplayAffinity(drawer_hwnd, _WDA_EXCLUDEFROMCAPTURE)
        pref = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(drawer_hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))

    def _current_frame(self) -> Image.Image:
        mic_active = self._listening or self._state == "listening"
        busy = self._state in ("thinking", "acting")
        return self._frames[(mic_active, busy)]

    def _sync_positions(self) -> None:
        ex = self._pill_x + ENTRY_X
        ey = self._pill_y + (PILL_H - ENTRY_H) // 2
        self.root.geometry(f"{ENTRY_W}x{ENTRY_H}+{ex}+{ey}")

        if self._visible:
            alpha_m = 132 if self._click_through else 255
            _blit_layered(self._pill_hwnd, self._current_frame(), self._pill_x - PILL_PAD, self._pill_y - PILL_PAD, alpha_mult=alpha_m)
            # Keep entry strip strictly ABOVE the layered pill artwork
            u32 = ctypes.windll.user32
            u32.SetWindowPos(self._pill_hwnd, self._get_hwnd(self.root), 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE)

        if self._visible and (self._drawer_open or self._confirm_open):
            self._drawer_win.update_idletasks()
            dh = self._drawer_win.winfo_reqheight()
            dx = self._pill_x + 8
            dy = max(8, self._pill_y - dh - 8)
            self._drawer_win.geometry(f"{PILL_W - 16}x{dh}+{dx}+{dy}")
            if self._drawer_win.state() != "normal":
                self._drawer_win.deiconify()
            self._drawer_win.lift()
        else:
            if self._drawer_win.winfo_exists() and self._drawer_win.state() == "normal":
                self._drawer_win.withdraw()

    def _on_pill_press(self, event: tk.Event) -> None:
        self._drag_origin = (event.x_root, event.y_root, self._pill_x, self._pill_y)
        self._dragged = False
        self._press_local_x = event.x - PILL_PAD

    def _on_pill_drag(self, event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        sx, sy, wx, wy = self._drag_origin
        dx, dy = event.x_root - sx, event.y_root - sy
        if abs(dx) > 4 or abs(dy) > 4:
            self._dragged = True
        if self._dragged:
            self._pill_x = wx + dx
            self._pill_y = wy + dy
            self._sync_positions()

    def _on_pill_release(self, _event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        dragged = self._dragged
        lx = self._press_local_x
        self._drag_origin = None
        self._dragged = False
        if dragged:
            return
        # Hit-test circular buttons inside the pill
        if 0 <= lx <= 58:
            self._toggle_drawer()
        elif PILL_W - 96 <= lx <= PILL_W - 54:
            self._handle_ptt_once()
        elif PILL_W - 53 <= lx <= PILL_W:
            self._handle_action_btn()
        else:
            self.entry.focus_force()

    def _clear_placeholder(self, _event: tk.Event | None = None) -> None:
        if self._has_placeholder:
            self.entry.delete(0, tk.END)
            self.entry.config(fg=TEXT)
            self._has_placeholder = False

    def _restore_placeholder(self, _event: tk.Event | None = None) -> None:
        if not self.entry.get().strip():
            self.entry.delete(0, tk.END)
            self.entry.insert(0, PLACEHOLDER)
            self.entry.config(fg=MUTED)
            self._has_placeholder = True

    def _track_foreground(self) -> None:
        try:
            fg = ctypes.windll.user32.GetForegroundWindow()
            ours = {self._get_hwnd(self.root), self._pill_hwnd}
            if fg and fg not in ours:
                self._last_app_hwnd = fg
        except Exception:
            pass
        self.root.after(250, self._track_foreground)

    def _restore_app_focus(self) -> None:
        hwnd = self._last_app_hwnd
        if not hwnd:
            return
        u32 = ctypes.windll.user32
        if u32.IsWindow(hwnd):
            u32.SetForegroundWindow(hwnd)

    def _handle_cycle_mode(self) -> None:
        self.on_cycle_mode()

    def _handle_ptt_once(self) -> None:
        self.on_ptt_once()

    def _handle_toggle_mic(self) -> None:
        self.on_toggle_mic()

    def set_click_through(self, enabled: bool) -> None:
        if self._click_through == enabled:
            return
        self._click_through = enabled
        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t

        self.root.attributes("-alpha", 0.52 if enabled else 1.0)
        for hwnd in (self._get_hwnd(self.root), self._pill_hwnd):
            if not hwnd:
                continue
            style = u32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
            if enabled:
                u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style | _WS_EX_LAYERED | _WS_EX_TRANSPARENT)
            else:
                u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style & ~_WS_EX_TRANSPARENT)
            u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOZORDER | _SWP_FRAMECHANGED | _SWP_NOACTIVATE)
        self._sync_positions()

    def _toggle_drawer(self) -> None:
        self._drawer_open = not self._drawer_open
        if self._drawer_open:
            self.drawer_frame.pack(fill="x")
        else:
            self.drawer_frame.pack_forget()
        self._sync_positions()

    def add_history(self, text: str) -> None:
        clean = " ".join(text.strip().split())
        if not clean:
            return
        stamp = time.strftime("%H:%M:%S")
        self._history.append(f"{stamp}  {clean[:68]}")
        self._history = self._history[-8:]
        self.history_lbl.config(text="\n".join(self._history))
        if self._drawer_open:
            self._sync_positions()

    def _run_macro(self, prompt: str) -> None:
        self._restore_app_focus()
        self.on_send_text(prompt)

    def _submit_entry(self, _event: tk.Event | None = None) -> None:
        if self._has_placeholder:
            return
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, tk.END)
        # Keep focus on the bar so follow-up questions work immediately without Ctrl+Alt+Space!
        self.on_send_text(text)

    def _handle_action_btn(self) -> None:
        if self._state in ("thinking", "acting"):
            self.on_stop_task()
        else:
            self._submit_entry()

    def _answer_confirm(self, approve: bool) -> None:
        self.hide_confirmation()
        self._restore_app_focus()
        self.on_confirm(approve)

    def _answer_always_confirm(self) -> None:
        self.hide_confirmation()
        self._restore_app_focus()
        self.on_always_confirm()

    def show(self, focus_input: bool = True) -> None:
        self._visible = True
        self.set_click_through(False)
        self._pill_win.deiconify()
        self.root.deiconify()
        self.root.attributes("-alpha", 1.0)
        self.root.lift()
        self._sync_positions()
        if focus_input:
            self.entry.focus_force()

    def hide(self) -> None:
        self._visible = False
        self.root.withdraw()
        self._pill_win.withdraw()
        if self._drawer_win.winfo_exists():
            self._drawer_win.withdraw()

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
            "standby": "#38BDF8",
            "listening": ACCENT,
            "thinking": VIOLET,
            "acting": AMBER,
            "confirm": DANGER,
            "error": DANGER,
        }.get(state, MAGENTA)
        self.dot.itemconfig(self.dot_id, fill=dot_color)

        title_map = {
            "idle": "Idle",
            "standby": "Wake Standby",
            "listening": "Listening...",
            "thinking": "Thinking...",
            "acting": "Acting...",
            "confirm": "Confirm",
            "error": "Error",
        }
        self.status_lbl.config(text=f"Freedive  •  {title_map.get(state, state.title())}")

        if listening:
            self.mic_btn.config(text="Mic On", bg="#0B2E36", fg=ACCENT)
        else:
            self.mic_btn.config(text="Mic Off", bg=SURFACE, fg=TEXT)

        label, bg = MODE_LABELS[mode]
        fg = ACCENT if mode == "live_noconfirm" else (AMBER if mode == "live_confirm" else TEXT)
        self.mode_btn.config(text=label, bg=bg, fg=fg)

        if detail:
            self.detail_lbl.config(text=detail)

        # Only turn click-through ON during real screen-clicking 'acting' state,
        # NEVER during fast local 'thinking' queries (prevents stuck/unclickable bars!).
        self.set_click_through(state == "acting" and self._visible)
        self._sync_positions()

    def show_confirmation(self, prompt_text: str, *, pop_open: bool = True) -> None:
        self.confirm_lbl.config(text=prompt_text)
        self._confirm_open = True
        self.confirm_frame.pack(fill="x", pady=(4, 0))
        if pop_open or self._visible:
            self.show(focus_input=False)
        self._sync_positions()

    def hide_confirmation(self) -> None:
        if self._confirm_open or self.confirm_frame.winfo_manager():
            self._confirm_open = False
            self.confirm_frame.pack_forget()
            self._sync_positions()
