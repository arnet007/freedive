"""Animated, capture-excluded, click-through AI Ghost Cursor (Win32 UpdateLayeredWindow)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import tkinter as tk

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from freefall.capture.displays import pick_display
from ripple import _shot_dimensions, parse_pointer_command

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WDA_EXCLUDEFROMCAPTURE = 0x00000011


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


def _make_cursor_sprite(size: int = 64, *, accent: tuple[int, int, int] = (0, 240, 255)) -> Image.Image:
    """Render 2x supersampled glowing AI cursor pointer with tip anchored at (20, 20)."""
    ss = 2
    S = size * ss
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    tip_x, tip_y = 20 * ss, 20 * ss

    # Outer glowing ring around tip
    ring = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    rd.ellipse((tip_x - 14, tip_y - 14, tip_x + 14, tip_y + 14), outline=(*accent, 210), width=4)
    img = Image.alpha_composite(img, ring.filter(ImageFilter.GaussianBlur(radius=5)))
    img = Image.alpha_composite(img, ring)

    # Crisp futuristic pointer arrow anchored at (tip_x, tip_y)
    pts = [
        (tip_x, tip_y),
        (tip_x + 6, tip_y + 38),
        (tip_x + 18, tip_y + 26),
        (tip_x + 36, tip_y + 24),
    ]
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.polygon(pts, fill=(*accent, 220))
    img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(radius=6)))

    body = ImageDraw.Draw(img)
    body.polygon(pts, fill=(14, 18, 36, 245), outline=(*accent, 255))
    body.line([*pts, pts[0]], fill=(*accent, 255), width=3)
    # Tiny bright tip dot
    body.ellipse((tip_x - 3, tip_y - 3, tip_x + 3, tip_y + 3), fill=(255, 255, 255, 255))
    return img.resize((size, size), Image.Resampling.LANCZOS)


def _blit_cursor(hwnd: int, img: Image.Image, x: int, y: int, *, alpha_mult: int = 255) -> None:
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
    blend = _BLENDFUNCTION(0, 0, int(max(0, min(255, alpha_mult))), 1)
    u32.UpdateLayeredWindow(hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(sz), hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2)
    g32.SelectObject(hdc_mem, old_bm)
    g32.DeleteObject(hbm)
    g32.DeleteDC(hdc_mem)
    u32.ReleaseDC(0, hdc_screen)


class GhostCursor:
    """Smoothly glides a glowing capture-excluded AI pointer to target coordinates."""

    SIZE = 64
    TIP = 20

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

        self._sprite_left = _make_cursor_sprite(self.SIZE, accent=(0, 240, 255))
        self._sprite_right = _make_cursor_sprite(self.SIZE, accent=(245, 158, 11))
        self._cur_sprite = self._sprite_left
        self._x = self._disp_x + self._disp_w / 2
        self._y = self._disp_y + self._disp_h / 2
        self._anim_id: str | None = None
        self._fade_id: str | None = None
        self._win: tk.Toplevel | None = None
        self._hwnd = 0

    def toggle(self) -> bool:
        self.enabled = not self.enabled
        if not self.enabled:
            self.hide()
        return self.enabled

    def shot_to_screen(self, sx: int, sy: int) -> tuple[float, float]:
        px = self._disp_x + (sx / self._shot_w) * self._disp_w
        py = self._disp_y + (sy / self._shot_h) * self._disp_h
        return px, py

    def _ensure_win(self) -> None:
        if self._win is not None and self._win.winfo_exists() and self._hwnd:
            return
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.geometry(f"{self.SIZE}x{self.SIZE}+0+0")
        win.update_idletasks()
        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        hwnd = u32.GetParent(win.winfo_id()) or win.winfo_id()
        ex = u32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ex | _WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
        try:
            u32.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass
        self._win = win
        self._hwnd = hwnd

    def show_for_command(self, cmd_text: str) -> None:
        if not self.enabled:
            return
        parsed = parse_pointer_command(cmd_text)
        if parsed is None:
            return
        sx, sy, is_right = parsed
        tx, ty = self.shot_to_screen(sx, sy)
        self.move_to(tx, ty, is_right=is_right)

    def move_to(self, tx: float, ty: float, *, is_right: bool = False) -> None:
        if not self.enabled:
            return
        self._ensure_win()
        assert self._win is not None
        if self._anim_id is not None:
            try:
                self._win.after_cancel(self._anim_id)
            except Exception:
                pass
            self._anim_id = None
        if self._fade_id is not None:
            try:
                self._win.after_cancel(self._fade_id)
            except Exception:
                pass
            self._fade_id = None

        self._cur_sprite = self._sprite_right if is_right else self._sprite_left
        if self._win.state() != "normal":
            self._win.deiconify()
        ctypes.windll.user32.SetWindowPos(self._hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040)

        start_x, start_y = self._x, self._y
        steps = 12

        def _step(i: int = 0) -> None:
            if not self._win or not self._win.winfo_exists():
                return
            t = (i + 1) / steps
            # Smooth cubic ease-out glide
            ease = 1.0 - (1.0 - t) ** 3
            cx = start_x + (tx - start_x) * ease
            cy = start_y + (ty - start_y) * ease
            self._x, self._y = cx, cy
            _blit_cursor(self._hwnd, self._cur_sprite, int(round(cx - self.TIP)), int(round(cy - self.TIP)), alpha_mult=248)
            if i + 1 < steps:
                self._anim_id = self._win.after(18, _step, i + 1)
            else:
                self._anim_id = None
                self._fade_id = self._win.after(1400, self._fade_out)

        _step(0)

    def _fade_out(self, step: int = 0) -> None:
        if not self._win or not self._win.winfo_exists():
            return
        total = 8
        alpha = int(248 * (1.0 - (step + 1) / total))
        if alpha <= 8:
            self._fade_id = None
            self.hide()
            return
        _blit_cursor(self._hwnd, self._cur_sprite, int(round(self._x - self.TIP)), int(round(self._y - self.TIP)), alpha_mult=alpha)
        self._fade_id = self._win.after(45, self._fade_out, step + 1)

    def hide(self) -> None:
        if self._win is not None and self._win.winfo_exists():
            for attr in ("_anim_id", "_fade_id"):
                tid = getattr(self, attr)
                if tid is not None:
                    try:
                        self._win.after_cancel(tid)
                    except Exception:
                        pass
                    setattr(self, attr, None)
            self._win.withdraw()

    def close(self) -> None:
        self.hide()
        if self._win is not None and self._win.winfo_exists():
            try:
                self._win.destroy()
            except Exception:
                pass
