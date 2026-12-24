"""Native Skydive-style 3D electric plasma filament orb (Win32 UpdateLayeredWindow)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import math
from pathlib import Path
import tkinter as tk
from typing import Any, Callable

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from freefall.capture.displays import pick_display

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01

DEFAULT_UI_PREFS: dict[str, Any] = {
    "compact_orb": True,
    "show_drawings": True,
    "show_ripple": True,
    "show_ghost_cursor": True,
    "smart_router": True,
    "wake_word": False,
    "acoustic_wake_model": "off",  # off | hey_jarvis | alexa | hey_mycroft
    "voice_id_enabled": True,
    "tts_engine": "kokoro",  # kokoro (CUDA GPU) | sapi
}

# Exact Skydive AI Assistant GUI plasma profiles (RGB tuples)
STATE_PROFILES: dict[str, dict[str, Any]] = {
    "idle": {
        "label": "Idle",
        "speed": 0.045,
        "turb": 1.0,
        "scale": 1.0,
        "delay": 95,
        "colors": ((236, 72, 153), (139, 92, 246), (56, 189, 248)),
        "glow": (192, 38, 211),
        "dot": (232, 121, 249),
    },
    "standby": {
        "label": "Standby",
        "speed": 0.055,
        "turb": 1.15,
        "scale": 1.02,
        "delay": 80,
        "colors": ((56, 189, 248), (99, 102, 241), (45, 212, 191)),
        "glow": (56, 189, 248),
        "dot": (56, 189, 248),
    },
    "listening": {
        "label": "Listening",
        "speed": 0.085,
        "turb": 1.4,
        "scale": 1.06,
        "delay": 55,
        "colors": ((0, 240, 255), (236, 72, 153), (167, 139, 250)),
        "glow": (0, 240, 255),
        "dot": (0, 240, 255),
    },
    "thinking": {
        "label": "Thinking",
        "speed": 0.14,
        "turb": 1.75,
        "scale": 0.96,
        "delay": 50,
        "colors": ((168, 85, 247), (0, 240, 255), (244, 114, 182)),
        "glow": (139, 92, 246),
        "dot": (167, 139, 250),
    },
    "acting": {
        "label": "Working",
        "speed": 0.13,
        "turb": 1.65,
        "scale": 1.02,
        "delay": 50,
        "colors": ((245, 158, 11), (236, 72, 153), (0, 240, 255)),
        "glow": (236, 72, 153),
        "dot": (251, 191, 36),
    },
    "confirm": {
        "label": "Confirm",
        "speed": 0.095,
        "turb": 1.5,
        "scale": 1.04,
        "delay": 55,
        "colors": ((248, 113, 113), (236, 72, 153), (251, 191, 36)),
        "glow": (239, 68, 68),
        "dot": (248, 113, 113),
    },
    "error": {
        "label": "Error",
        "speed": 0.055,
        "turb": 1.25,
        "scale": 0.95,
        "delay": 85,
        "colors": ((239, 68, 68), (190, 24, 93), (248, 113, 113)),
        "glow": (220, 38, 38),
        "dot": (239, 68, 68),
    },
}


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


def ui_prefs_path() -> Path:
    return Path.home() / ".freefall" / "ui.json"


def load_ui_prefs(path: Path | None = None) -> dict[str, Any]:
    target = path or ui_prefs_path()
    prefs = dict(DEFAULT_UI_PREFS)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key in ("compact_orb", "show_drawings", "show_ripple", "show_ghost_cursor", "smart_router", "wake_word", "voice_id_enabled"):
                if key in raw:
                    prefs[key] = bool(raw[key])
            if raw.get("tts_engine") in ("auto", "kokoro", "sapi"):
                prefs["tts_engine"] = str(raw["tts_engine"])
            if raw.get("acoustic_wake_model") in ("off", "nandi_grammar", "hey_jarvis", "alexa", "hey_mycroft"):
                prefs["acoustic_wake_model"] = str(raw["acoustic_wake_model"])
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


def _load_pill_font(size: int = 11) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        r"C:\Windows\Fonts\seguisb.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
    ):
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


class FloatingOrb:
    """Always-on-top, capture-excluded, per-pixel alpha 3D plasma filament orb + pill."""

    WIDTH = 132
    HEIGHT = 138
    ORB_CX = 66
    ORB_CY = 54
    ORB_R = 34.0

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
        self._time = 0.0
        self._anim_id: str | None = None
        self._cur_speed = STATE_PROFILES["idle"]["speed"]
        self._cur_turb = STATE_PROFILES["idle"]["turb"]
        self._cur_scale = STATE_PROFILES["idle"]["scale"]
        self._drag_origin: tuple[int, int, int, int] | None = None
        self._dragged = False
        self._font = _load_pill_font(11)

        try:
            d = pick_display(0)
            self._disp_x, self._disp_y = int(d.x), int(d.y)
            self._disp_w, self._disp_h = int(d.width_pt), int(d.height_pt)
        except Exception:
            self._disp_x, self._disp_y, self._disp_w, self._disp_h = 0, 0, 1920, 1080

        if initial_pos is not None:
            self._x, self._y = self._clamp(initial_pos[0], initial_pos[1])
        else:
            self._x = self._disp_x + (self._disp_w - self.WIDTH) // 2
            self._y = self._disp_y + 10

        # Precompute 3D filament parameters matching Skydive HTML (20 strands x 46 pts)
        n_fil = 20
        n_pts = 46
        self._t = np.linspace(0.0, math.tau, n_pts, dtype=np.float32)
        self._inc = np.array([(math.pi * (i + 0.5)) / n_fil for i in range(n_fil)], dtype=np.float32)
        self._az = np.array([i * 2.39996 for i in range(n_fil)], dtype=np.float32)
        self._f1 = np.array([2 + (i % 4) for i in range(n_fil)], dtype=np.float32)
        self._f2 = np.array([3 + ((i * 2) % 5) for i in range(n_fil)], dtype=np.float32)
        self._phase = np.linspace(0.0, math.tau, n_fil, endpoint=False, dtype=np.float32)
        self._idx = np.arange(n_fil, dtype=np.float32)

        # Precompute normalized radial grid for soft core aura
        yy, xx = np.mgrid[0:self.HEIGHT, 0:self.WIDTH].astype(np.float32)
        dist = np.sqrt((xx - self.ORB_CX) ** 2 + (yy - self.ORB_CY) ** 2)
        self._aura_mask = np.clip(1.0 - dist / (self.ORB_R * 1.55), 0.0, 1.0) ** 2.2
        self._core_mask = np.clip(1.0 - dist / (self.ORB_R * 0.96), 0.0, 1.0) ** 1.6

        # Borderless Tk Toplevel used purely as HWND + mouse event host
        self.win = tk.Toplevel(self.root)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.geometry(f"{self.WIDTH}x{self.HEIGHT}+{self._x}+{self._y}")
        self.win.bind("<ButtonPress-1>", self._start_drag)
        self.win.bind("<B1-Motion>", self._on_drag)
        self.win.bind("<ButtonRelease-1>", self._end_drag)
        self.win.bind("<Button-3>", lambda _e: self.on_stop() if self._state != "idle" else self.on_ptt())

        self._hwnd = 0
        self._layered_ready = False

    def _clamp(self, x: int, y: int) -> tuple[int, int]:
        x = max(self._disp_x + 4, min(x, self._disp_x + self._disp_w - self.WIDTH - 4))
        y = max(self._disp_y + 4, min(y, self._disp_y + self._disp_h - self.HEIGHT - 4))
        return x, y

    def _ensure_layered(self) -> None:
        self.win.update_idletasks()
        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        hwnd = u32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
        self._hwnd = hwnd
        ex = u32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
        u32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, ex | _WS_EX_LAYERED | _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW)
        try:
            u32.SetWindowDisplayAffinity(hwnd, _WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass
        self._layered_ready = True

    def render_image(self) -> Image.Image:
        """Render one RGBA frame of the 3D neon plasma filament orb + state pill."""
        prof = STATE_PROFILES.get(self._state, STATE_PROFILES["idle"])
        t = self._time

        # Subtle audio-like pulse in listening/acting/confirm
        wave = 0.0
        if self._state in ("listening", "acting", "confirm"):
            wave = (math.sin(t * 5.0) * 0.5 + 0.5) * 0.09 + (math.cos(t * 9.0) * 0.5 + 0.5) * 0.04
        base_r = self.ORB_R * (self._cur_scale + wave)

        # 1. Soft dark-obsidian translucent core & neon outer aura (no dark halos!)
        rgb = np.zeros((self.HEIGHT, self.WIDTH, 3), dtype=np.float32)
        alpha = np.zeros((self.HEIGHT, self.WIDTH), dtype=np.float32)

        glow_c = np.array(prof["glow"], dtype=np.float32)
        c0 = np.array(prof["colors"][0], dtype=np.float32)
        c1 = np.array(prof["colors"][1], dtype=np.float32)

        aura_a = self._aura_mask * 0.42
        rgb += aura_a[..., None] * glow_c
        alpha = np.maximum(alpha, aura_a)

        # Subtle obsidian backing inside sphere so filaments pop brightly over light wallpapers
        core_a = self._core_mask * 0.62
        core_col = np.array((8.0, 6.0, 18.0), dtype=np.float32) * 0.7 + (c1 * 0.16 + c0 * 0.14)
        rgb = rgb * (1.0 - core_a[..., None]) + core_col * core_a[..., None]
        alpha = np.clip(alpha + core_a * 0.85, 0.0, 1.0)

        bg = np.zeros((self.HEIGHT, self.WIDTH, 4), dtype=np.uint8)
        bg[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
        bg[..., 3] = np.clip(alpha * 255.0, 0, 255).astype(np.uint8)
        base_img = Image.fromarray(bg, mode="RGBA")

        # 2. Supersampled (2x) silky 3D swirling plasma filaments
        ss = 2
        fw, fh = self.WIDTH * ss, self.HEIGHT * ss
        fil_layer = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(fil_layer)

        rot_y = t * 0.65
        rot_x = math.sin(t * 0.35) * 0.32
        cos_y, sin_y = math.cos(rot_y), math.sin(rot_y)
        cos_x, sin_x = math.cos(rot_x), math.sin(rot_x)

        for i in range(len(self._inc)):
            tt = self._t
            disp = (
                np.sin(tt * self._f1[i] + t * 2.0 + self._phase[i]) * 0.085
                + np.cos(tt * self._f2[i] - t * 1.5 + self._idx[i]) * 0.055
            ) * self._cur_turb
            r = base_r * (1.0 + disp)
            theta = tt + self._az[i]
            phi = np.clip(self._inc[i] + np.sin(tt * 2.0 + t + self._phase[i]) * 0.22, 0.22 * math.pi, 0.78 * math.pi)

            x = r * np.sin(phi) * np.cos(theta)
            y = r * np.cos(phi)
            z = r * np.sin(phi) * np.sin(theta)

            x1 = x * cos_y - z * sin_y
            z1 = z * cos_y + x * sin_y
            y2 = y * cos_x - z1 * sin_x
            z2 = z1 * cos_x + y * sin_x

            persp = 200.0 / (200.0 + z2)
            sx = (self.ORB_CX + x1 * persp) * ss
            sy = (self.ORB_CY + y2 * persp) * ss
            pts = list(zip(sx.tolist(), sy.tolist()))

            col = prof["colors"][i % 3]
            line_a = 225 if (i % 4 == 0) else 155
            width = 3 if (i % 4 == 0) else 2
            draw.line(pts, fill=(*col, line_a), width=width, joint="curve")

        # Luminous rim ring
        rr = base_r * 1.03 * ss
        ocx, ocy = self.ORB_CX * ss, self.ORB_CY * ss
        draw.ellipse((ocx - rr, ocy - rr, ocx + rr, ocy + rr), outline=(*prof["glow"], 95), width=2)

        fil_small = fil_layer.resize((self.WIDTH, self.HEIGHT), Image.Resampling.LANCZOS)
        # Soft additive-style neon bloom pass
        bloom = fil_small.filter(ImageFilter.GaussianBlur(radius=4.5))
        out = Image.alpha_composite(base_img, bloom)
        out = Image.alpha_composite(out, fil_small)

        # 3. Sleek frosted dark status pill underneath orb (precisely centered)
        pill_draw = ImageDraw.Draw(out)
        label = getattr(self, "_label_override", "") or prof["label"]
        bbox = pill_draw.textbbox((0, 0), label, font=self._font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        dot_d = 6
        gap = 6
        inner_w = dot_d + gap + tw
        pw = inner_w + 22
        ph = 22
        px1 = (self.WIDTH - pw) // 2
        py1 = 106
        px2 = px1 + pw
        py2 = py1 + ph
        pill_draw.rounded_rectangle(
            (px1, py1, px2, py2),
            radius=11,
            fill=(11, 9, 24, 215),
            outline=(*prof["glow"], 140),
            width=1,
        )
        start_x = px1 + (pw - inner_w) // 2
        dot_c = prof["dot"]
        dy = (py1 + py2) // 2
        pill_draw.ellipse((start_x, dy - 3, start_x + dot_d, dy + 3), fill=(*dot_c, 255))
        pill_draw.text((start_x + dot_d + gap, dy - th // 2 - bbox[1]), label, font=self._font, fill=(241, 245, 249, 245))
        return out

    def _blit_layered(self, img: Image.Image) -> None:
        """Push premultiplied 32-bit BGRA image to HWND via UpdateLayeredWindow."""
        if not self._hwnd:
            return
        w, h = img.size
        arr = np.asarray(img, dtype=np.uint8)
        # Premultiply RGB by alpha for AC_SRC_ALPHA and reorder RGBA -> BGRA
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
        bmi.biHeight = -h  # top-down DIB
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        bits = ctypes.c_void_p()
        hbm = g32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        if not hbm:
            g32.DeleteDC(hdc_mem)
            u32.ReleaseDC(0, hdc_screen)
            return

        old_bm = g32.SelectObject(hdc_mem, hbm)
        ctypes.memmove(bits, raw, len(raw))

        pt_dst = _POINT(int(self._x), int(self._y))
        sz = _SIZE(w, h)
        pt_src = _POINT(0, 0)
        blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
        u32.UpdateLayeredWindow(
            self._hwnd,
            hdc_screen,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            hdc_mem,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            _ULW_ALPHA,
        )

        g32.SelectObject(hdc_mem, old_bm)
        g32.DeleteObject(hbm)
        g32.DeleteDC(hdc_mem)
        u32.ReleaseDC(0, hdc_screen)

    @property
    def visible(self) -> bool:
        return self._visible

    def bottom_anchor_y(self) -> int:
        if self._visible:
            return max(92, (self._y - self._disp_y) + self.HEIGHT + 4)
        return 94

    def show(self) -> None:
        if self._visible:
            return
        self._visible = True
        self.win.deiconify()
        self.win.lift()
        if not self._layered_ready:
            self._ensure_layered()
        self._render_tick()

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

    def set_state(self, state: str, label: str = "") -> None:
        self._state = state if state in STATE_PROFILES else "idle"
        self._label_override = (label or "")[:18]
        if self._visible and self._layered_ready:
            self._blit_layered(self.render_image())

    def _render_tick(self) -> None:
        self._anim_id = None
        if not self._visible or not self.win.winfo_exists():
            return
        prof = STATE_PROFILES.get(self._state, STATE_PROFILES["idle"])
        self._cur_speed += (prof["speed"] - self._cur_speed) * 0.08
        self._cur_turb += (prof["turb"] - self._cur_turb) * 0.08
        self._cur_scale += (prof["scale"] - self._cur_scale) * 0.08
        self._time += self._cur_speed
        try:
            self._blit_layered(self.render_image())
        except Exception:
            pass
        self._anim_id = self.win.after(int(prof["delay"]), self._render_tick)

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_origin = (event.x_root, event.y_root, self._x, self._y)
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
            self._x, self._y = self._clamp(wx + dx, wy + dy)
            self.win.geometry(f"{self.WIDTH}x{self.HEIGHT}+{self._x}+{self._y}")

    def _end_drag(self, _event: tk.Event) -> None:
        if self._drag_origin is None:
            return
        dragged = self._dragged
        self._drag_origin = None
        self._dragged = False
        if dragged:
            if self.on_move is not None:
                self.on_move(self._x, self._y)
        else:
            self.on_expand()

    def close(self) -> None:
        self.hide()
        if self.win.winfo_exists():
            try:
                self.win.destroy()
            except Exception:
                pass
