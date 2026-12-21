"""Fast Windows media, audio, brightness, screenshot, lock, and app-launch controls (no vision tokens)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import datetime as dt
import io
import os
from pathlib import Path
import re
import subprocess
from typing import Any

# Virtual-key codes for media & volume control
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT_TRACK = 0xB0
_VK_MEDIA_PREV_TRACK = 0xB1
_VK_MEDIA_STOP = 0xB2
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002

_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Common app / folder shortcuts for instant zero-GUI launching
_APP_ALIASES: dict[str, tuple[str, str]] = {
    "chrome": ("startfile", "chrome"),
    "google chrome": ("startfile", "chrome"),
    "edge": ("startfile", "msedge"),
    "microsoft edge": ("startfile", "msedge"),
    "firefox": ("startfile", "firefox"),
    "notepad": ("startfile", "notepad.exe"),
    "calculator": ("startfile", "calc.exe"),
    "calc": ("startfile", "calc.exe"),
    "explorer": ("startfile", "explorer.exe"),
    "file explorer": ("startfile", "explorer.exe"),
    "files": ("startfile", "explorer.exe"),
    "settings": ("startfile", "ms-settings:"),
    "windows settings": ("startfile", "ms-settings:"),
    "display settings": ("startfile", "ms-settings:display"),
    "sound settings": ("startfile", "ms-settings:sound"),
    "wifi settings": ("startfile", "ms-settings:network-wifi"),
    "bluetooth settings": ("startfile", "ms-settings:bluetooth"),
    "task manager": ("startfile", "taskmgr.exe"),
    "paint": ("startfile", "mspaint.exe"),
    "photos": ("startfile", "ms-photos:"),
    "terminal": ("startfile", "wt.exe"),
    "windows terminal": ("startfile", "wt.exe"),
    "powershell": ("startfile", "powershell.exe"),
    "cmd": ("startfile", "cmd.exe"),
    "command prompt": ("startfile", "cmd.exe"),
    "vscode": ("cmd", "code"),
    "vs code": ("cmd", "code"),
    "visual studio code": ("cmd", "code"),
    "spotify": ("startfile", "spotify:"),
    "downloads": ("path", str(Path.home() / "Downloads")),
    "desktop": ("path", str(Path.home() / "Desktop")),
    "documents": ("path", str(Path.home() / "Documents")),
    "pictures": ("path", str(Path.home() / "Pictures")),
}


def _tap_vk(vk: int, count: int = 1) -> None:
    u32 = ctypes.windll.user32
    for _ in range(max(1, count)):
        u32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY, 0)
        u32.keybd_event(vk, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)


# --- CoreAudio pure-ctypes IAudioEndpointVolume (exact 0-100% get/set/mute) ---

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(s: str) -> _GUID:
    import uuid

    u = uuid.UUID(s)
    g = _GUID()
    g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
    b = u.bytes_le[8:]
    for i in range(8):
        g.Data4[i] = b[i]
    return g


_CLSID_MMDeviceEnumerator = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_IMMDeviceEnumerator = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_IAudioEndpointVolume = _guid("5CDF2C82-841E-4546-9722-0CF74078229A")
_CLSCTX_ALL = 0x17
_eRender = 0
_eConsole = 0


def _with_endpoint_volume(fn):
    """Open default render endpoint IAudioEndpointVolume via COM vtable, run fn(ptr, vtbl), release."""
    ole32 = ctypes.windll.ole32
    hr_init = ole32.CoInitialize(None)
    need_uninit = hr_init in (0, 1)
    enum_ptr = ctypes.c_void_p()
    dev_ptr = ctypes.c_void_p()
    vol_ptr = ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(_CLSID_MMDeviceEnumerator),
            None,
            _CLSCTX_ALL,
            ctypes.byref(_IID_IMMDeviceEnumerator),
            ctypes.byref(enum_ptr),
        )
        if hr != 0 or not enum_ptr.value:
            raise OSError(f"CoCreateInstance failed: {hr:#x}")

        enum_vtbl = ctypes.cast(
            ctypes.cast(enum_ptr, ctypes.POINTER(ctypes.c_void_p)).contents,
            ctypes.POINTER(ctypes.c_void_p),
        )
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint is slot 4
        get_def = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)
        )(enum_vtbl[4])
        hr = get_def(enum_ptr, _eRender, _eConsole, ctypes.byref(dev_ptr))
        if hr != 0 or not dev_ptr.value:
            raise OSError(f"GetDefaultAudioEndpoint failed: {hr:#x}")

        dev_vtbl = ctypes.cast(
            ctypes.cast(dev_ptr, ctypes.POINTER(ctypes.c_void_p)).contents,
            ctypes.POINTER(ctypes.c_void_p),
        )
        # IMMDevice::Activate is slot 3
        activate = ctypes.WINFUNCTYPE(
            ctypes.c_long,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(dev_vtbl[3])
        hr = activate(dev_ptr, ctypes.byref(_IID_IAudioEndpointVolume), _CLSCTX_ALL, None, ctypes.byref(vol_ptr))
        if hr != 0 or not vol_ptr.value:
            raise OSError(f"IMMDevice::Activate failed: {hr:#x}")

        vol_vtbl = ctypes.cast(
            ctypes.cast(vol_ptr, ctypes.POINTER(ctypes.c_void_p)).contents,
            ctypes.POINTER(ctypes.c_void_p),
        )
        return fn(vol_ptr, vol_vtbl)
    finally:
        for ptr in (vol_ptr, dev_ptr, enum_ptr):
            if ptr.value:
                try:
                    vt = ctypes.cast(
                        ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents,
                        ctypes.POINTER(ctypes.c_void_p),
                    )
                    rel = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
                    rel(ptr)
                except Exception:
                    pass
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def get_volume() -> tuple[int, bool]:
    """Return (percent_0_100, is_muted)."""
    def _op(vol_ptr, vtbl):
        # slot 9: GetMasterVolumeLevelScalar(float*)
        # slot 15: GetMute(BOOL*)
        level = ctypes.c_float(0.0)
        muted = ctypes.c_int(0)
        ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))(vtbl[9])(
            vol_ptr, ctypes.byref(level)
        )
        ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(vtbl[15])(
            vol_ptr, ctypes.byref(muted)
        )
        return int(round(max(0.0, min(1.0, level.value)) * 100)), bool(muted.value)

    return _with_endpoint_volume(_op)


def set_volume(percent: int) -> str:
    lvl = max(0, min(100, int(percent)))
    try:
        def _op(vol_ptr, vtbl):
            # slot 7: SetMasterVolumeLevelScalar(float, LPCGUID)
            hr = ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p
            )(vtbl[7])(vol_ptr, ctypes.c_float(lvl / 100.0), None)
            if hr != 0:
                raise OSError(f"SetMasterVolumeLevelScalar failed: {hr:#x}")
            return lvl

        _with_endpoint_volume(_op)
        return f"Volume set to {lvl}%."
    except Exception:
        return f"Could not set exact volume ({lvl}%)."


def adjust_volume(delta: int) -> str:
    try:
        cur, _ = get_volume()
        return set_volume(cur + int(delta))
    except Exception:
        steps = max(1, min(15, abs(int(delta)) // 2))
        _tap_vk(_VK_VOLUME_UP if delta >= 0 else _VK_VOLUME_DOWN, count=steps)
        direction = "up" if delta >= 0 else "down"
        return f"Turned volume {direction}."


def set_mute(mute: bool | None = None) -> str:
    """Mute, unmute, or toggle mute (when mute is None)."""
    try:
        def _op(vol_ptr, vtbl):
            cur_muted = ctypes.c_int(0)
            ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))(vtbl[15])(
                vol_ptr, ctypes.byref(cur_muted)
            )
            target = (not bool(cur_muted.value)) if mute is None else bool(mute)
            # slot 14: SetMute(BOOL, LPCGUID)
            ctypes.WINFUNCTYPE(
                ctypes.c_long, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p
            )(vtbl[14])(vol_ptr, int(target), None)
            return target

        now_muted = _with_endpoint_volume(_op)
        return "Audio muted." if now_muted else "Audio unmuted."
    except Exception:
        _tap_vk(_VK_VOLUME_MUTE)
        return "Toggled mute."


def media_action(action: str) -> str:
    a = (action or "").strip().lower()
    mapping = {
        "play": (_VK_MEDIA_PLAY_PAUSE, "Toggled play/pause."),
        "pause": (_VK_MEDIA_PLAY_PAUSE, "Toggled play/pause."),
        "play_pause": (_VK_MEDIA_PLAY_PAUSE, "Toggled play/pause."),
        "resume": (_VK_MEDIA_PLAY_PAUSE, "Toggled play/pause."),
        "next": (_VK_MEDIA_NEXT_TRACK, "Skipped to next track."),
        "skip": (_VK_MEDIA_NEXT_TRACK, "Skipped to next track."),
        "prev": (_VK_MEDIA_PREV_TRACK, "Went to previous track."),
        "previous": (_VK_MEDIA_PREV_TRACK, "Went to previous track."),
        "stop": (_VK_MEDIA_STOP, "Stopped media playback."),
    }
    entry = mapping.get(a)
    if entry is None:
        return f"Unknown media action: {action}"
    _tap_vk(entry[0])
    return entry[1]


# --- Display Brightness (WMI laptop backlight) ---

def get_brightness() -> int | None:
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop | Select-Object -First 1).CurrentBrightness",
            ],
            text=True,
            timeout=5,
            creationflags=_NO_WIN,
            stderr=subprocess.DEVNULL,
        ).strip()
        return int(out)
    except Exception:
        return None


def set_brightness(percent: int) -> str:
    lvl = max(0, min(100, int(percent)))
    try:
        ps = (
            f"$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop | Select-Object -First 1; "
            f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={lvl}}} | Out-Null; "
            f"Write-Output 'OK'"
        )
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps],
            text=True,
            timeout=6,
            creationflags=_NO_WIN,
            stderr=subprocess.DEVNULL,
        ).strip()
        if "OK" in out:
            return f"Brightness set to {lvl}%."
    except Exception:
        pass
    return "Brightness control is not supported on this display."


def adjust_brightness(delta: int) -> str:
    cur = get_brightness()
    if cur is None:
        return "Brightness control is not supported on this display."
    return set_brightness(cur + int(delta))


# --- Lock, Sleep, Screenshot, Open App ---

def lock_pc() -> str:
    ok = ctypes.windll.user32.LockWorkStation()
    return "Locked your PC." if ok else "Could not lock workstation."


def sleep_pc() -> str:
    ok = ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
    return "Putting PC to sleep." if ok else "Could not suspend PC."


def take_screenshot(*, save_file: bool = True, to_clipboard: bool = True) -> str:
    import mss
    from PIL import Image

    with mss.mss() as sct:
        mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        shot = sct.grab(mon)
        img = Image.frombytes("RGB", shot.size, shot.rgb)

    saved_name = ""
    if save_file:
        out_dir = Path.home() / "Pictures" / "Screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = out_dir / f"Freedive-{stamp}.png"
        img.save(out_path, format="PNG")
        saved_name = out_path.name

    clip_ok = False
    if to_clipboard:
        try:
            import win32clipboard

            buf = io.BytesIO()
            img.save(buf, format="BMP")
            dib = buf.getvalue()[14:]  # strip BITMAPFILEHEADER for CF_DIB
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32clipboard.CF_DIB, dib)
                clip_ok = True
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            clip_ok = False

    if clip_ok and saved_name:
        return f"Screenshot copied to clipboard and saved as {saved_name}."
    if clip_ok:
        return "Screenshot copied to clipboard."
    if saved_name:
        return f"Screenshot saved as {saved_name}."
    return "Screenshot failed."


def open_app(name: str) -> tuple[bool, str]:
    """Launch a known Windows app/folder instantly without vision turns."""
    key = re.sub(r"^(?:the|my|app|application)\s+", "", (name or "").strip().lower()).strip(" .!?")
    entry = _APP_ALIASES.get(key)
    if entry is None:
        return False, f"Unknown quick app: {name}"
    kind, target = entry
    try:
        if kind == "path":
            Path(target).mkdir(parents=True, exist_ok=True)
            os.startfile(target)
        elif kind == "startfile":
            os.startfile(target)
        elif kind == "cmd":
            subprocess.Popen([target], creationflags=_NO_WIN)
        return True, f"Opened {key.title()}."
    except Exception as exc:
        return False, f"Could not open {key}: {exc}"


def list_supported_apps() -> list[str]:
    return sorted({k for k in _APP_ALIASES if " " not in k or k in ("file explorer", "task manager", "vs code")})


def handle_control_query(text: str) -> tuple[str, str] | None:
    """Fast regex dispatcher for media/system control. Returns (source, reply) or None.

    Returns ("sandbox_confirm", json_payload) for sleep so it always asks first.
    """
    clean = (text or "").strip().rstrip("?.!")
    low = clean.lower()

    # Volume queries
    if re.match(r"^(?:what(?:'s| is)\s+(?:the\s+|my\s+)?volume|check\s+volume|volume\s+level)$", low):
        try:
            lvl, muted = get_volume()
            return "control", f"Volume is {lvl}% ({'muted' if muted else 'unmuted'})."
        except Exception:
            return "control", "Could not read system volume."
    if m := re.match(r"^(?:set\s+|change\s+|turn\s+)?(?:the\s+|my\s+)?volume\s+(?:to\s+|at\s+)?(\d{1,3})\s*%?$", low):
        return "control", set_volume(int(m.group(1)))
    if re.match(r"^(?:mute|silence)(?:\s+(?:the\s+|my\s+)?(?:audio|sound|volume|pc|speakers?))?$", low):
        return "control", set_mute(True)
    if re.match(r"^(?:unmute)(?:\s+(?:the\s+|my\s+)?(?:audio|sound|volume|pc|speakers?))?$", low):
        return "control", set_mute(False)
    if m := re.match(r"^(?:turn\s+)?(?:the\s+)?volume\s+(up|down|higher|lower)(?:\s+by\s+(\d{1,2})\s*%?)?$", low):
        step = int(m.group(2)) if m.group(2) else 10
        return "control", adjust_volume(step if m.group(1) in ("up", "higher") else -step)
    if m := re.match(r"^(?:increase|raise|turn\s+up)\s+(?:the\s+)?volume(?:\s+by\s+(\d{1,2})\s*%?)?$", low):
        return "control", adjust_volume(int(m.group(1)) if m.group(1) else 10)
    if m := re.match(r"^(?:decrease|lower|turn\s+down)\s+(?:the\s+)?volume(?:\s+by\s+(\d{1,2})\s*%?)?$", low):
        return "control", adjust_volume(-(int(m.group(1)) if m.group(1) else 10))

    # Media controls
    if re.match(r"^(?:pause|play|resume|play\s*/?\s*pause|pause\s+music|play\s+music|resume\s+music|pause\s+video|play\s+video)$", low):
        return "control", media_action("play_pause")
    if re.match(r"^(?:next\s+(?:track|song|video)|skip(?:\s+(?:track|song|this))?)$", low):
        return "control", media_action("next")
    if re.match(r"^(?:previous\s+(?:track|song|video)|prev\s+track|go\s+back\s+a\s+song|last\s+song)$", low):
        return "control", media_action("prev")
    if re.match(r"^stop\s+(?:music|media|playback)$", low):
        return "control", media_action("stop")

    # Brightness controls
    if re.match(r"^(?:what(?:'s| is)\s+(?:the\s+|my\s+)?brightness|check\s+brightness|brightness\s+level)$", low):
        b = get_brightness()
        return "control", f"Brightness is {b}%." if b is not None else "Brightness control unavailable on this display."
    if m := re.match(r"^(?:set\s+|change\s+)?(?:the\s+|screen\s+)?brightness\s+(?:to\s+|at\s+)?(\d{1,3})\s*%?$", low):
        return "control", set_brightness(int(m.group(1)))
    if m := re.match(r"^(?:turn\s+)?(?:screen\s+)?brightness\s+(up|down|higher|lower)(?:\s+by\s+(\d{1,2})\s*%?)?$", low):
        step = int(m.group(2)) if m.group(2) else 15
        return "control", adjust_brightness(step if m.group(1) in ("up", "higher") else -step)
    if m := re.match(r"^(?:increase|raise|turn\s+up)\s+(?:the\s+|screen\s+)?brightness(?:\s+by\s+(\d{1,2})\s*%?)?$", low):
        return "control", adjust_brightness(int(m.group(1)) if m.group(1) else 15)
    if m := re.match(r"^(?:decrease|lower|dim|turn\s+down)\s+(?:the\s+|screen\s+)?brightness(?:\s+by\s+(\d{1,2})\s*%?)?$", low):
        return "control", adjust_brightness(-(int(m.group(1)) if m.group(1) else 15))

    # Screenshot
    if re.match(r"^(?:take\s+a?\s*screenshot|capture\s+(?:the\s+)?screen|screenshot(?:\s+to\s+clipboard)?)$", low):
        return "control", take_screenshot(save_file=True, to_clipboard=True)

    # Lock PC
    if re.match(r"^lock\s+(?:my\s+|the\s+)?(?:pc|computer|screen|laptop|windows)$", low):
        return "control", lock_pc()

    # Sleep PC — always require explicit confirmation!
    if re.match(r"^(?:put\s+(?:my\s+|the\s+)?(?:pc|computer|laptop)\s+to\s+sleep|sleep\s+(?:my\s+|the\s+)?(?:pc|computer|laptop))$", low):
        import json

        payload = {
            "kind": "shell",
            "code": "rundll32.exe powrprof.dll,SetSuspendState 0,1,0",
            "read_only": False,
            "prompt": "[confirm] Put PC to sleep now? Allow?",
        }
        return "sandbox_confirm", json.dumps(payload)

    # Instant known-app launch (ONLY simple "open <app>" with no extra clause like "and set wallpaper"!)
    if m := re.match(r"^(?:open|launch)\s+(?:my\s+|the\s+)?([a-zA-Z ]{2,22})$", low):
        app_name = m.group(1).strip()
        if app_name in _APP_ALIASES:
            ok, reply = open_app(app_name)
            if ok:
                return "control", reply

    return None
