"""Win32 system tray icon, multi-state icons, and global hotkeys."""

from __future__ import annotations

import ctypes
import queue
import threading
from pathlib import Path
from typing import Callable

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw

from env_utils import ICON_DIR

WM_TRAYICON = win32con.WM_USER + 20
WM_UPDATE_STATE = win32con.WM_USER + 21
WM_QUIT_TRAY = win32con.WM_USER + 22
WM_SET_CONFIRM_HOTKEYS = win32con.WM_USER + 23

ID_SHOW_HIDE = 1001
ID_TOGGLE_MIC = 1002
ID_PTT_ONCE = 1003
ID_LIVE_REALTIME = 1004
ID_CANCEL_TASK = 1005
ID_TOGGLE_TTS = 1006
ID_MODE_LIVE_NOCONFIRM = 1007
ID_MODE_LIVE_CONFIRM = 1008
ID_MODE_DRY = 1009
ID_OPEN_RUNS = 1010
ID_EXIT = 1011
ID_BALANCE_INFO = 1012
ID_REFRESH_BALANCE = 1013
ID_PROFILE_CLOUD_ACCURATE = 1014
ID_PROFILE_CLOUD_FAST = 1015
ID_PROFILE_LOCAL = 1016
ID_TOGGLE_STARTUP = 1017
ID_TOGGLE_RIPPLE = 1018
ID_OPEN_LOG = 1019
ID_TOGGLE_ORB = 1020
ID_TOGGLE_DRAW = 1021
ID_TOGGLE_ROUTER = 1022
ID_TOGGLE_KOKORO = 1023
ID_RELOAD_SKILLS_MCP = 1024
ID_OPEN_SKILLS = 1025
ID_EDIT_MCP = 1026
ID_CLEAR_APPROVALS = 1027
ID_ASSISTANT_INFO = 1028
ID_OPEN_APP_LOG = 1029
ID_RUN_LEARNING = 1030
ID_OPEN_RESEARCH = 1031
ID_TOGGLE_GHOST = 1032
ID_TOGGLE_WAKE = 1033
ID_TOGGLE_VOICE_ID = 1034
ID_ENROLL_VOICE = 1035
ID_FORGET_VOICE = 1036
ID_EDIT_PROVIDERS = 1037
ID_ACOUSTIC_WAKE_OFF = 1038
ID_ACOUSTIC_WAKE_JARVIS = 1039
ID_ACOUSTIC_WAKE_ALEXA = 1040
ID_ACOUSTIC_WAKE_MYCROFT = 1041
ID_ACOUSTIC_WAKE_NANDI = 1042

HOTKEY_TOGGLE_POPUP = 1
HOTKEY_TOGGLE_MIC = 2
HOTKEY_PTT_ONCE = 3
HOTKEY_CANCEL = 4
HOTKEY_LIVE_REALTIME = 5
HOTKEY_CONFIRM_ALLOW = 6
HOTKEY_CONFIRM_DENY = 7
HOTKEY_CONFIRM_ALWAYS = 8

STATE_COLORS: dict[str, tuple[str, str]] = {
    "idle": ("#1E2430", "#8B95A5"),
    "standby": ("#132B3D", "#38BDF8"),
    "listening": ("#0F3D3E", "#2EE6D6"),
    "thinking": ("#3B2D12", "#FBBF24"),
    "acting": ("#3B2D12", "#F59E0B"),
    "confirm": ("#451A1A", "#F87171"),
    "error": ("#451A1A", "#EF4444"),
}


def ensure_state_icons() -> dict[str, Path]:
    """Generate crisp multi-resolution .ico files for each agent state."""
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for state, (bg, fg) in STATE_COLORS.items():
        path = ICON_DIR / f"freefall_{state}.ico"
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse((4, 4, 60, 60), fill=bg, outline=fg, width=5)
        # Inner microphone / wave dot glyph
        draw.ellipse((20, 20, 44, 44), fill=fg)
        img.save(path, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48)])
        paths[state] = path
    return paths


class Win32TrayIcon:
    """Runs a native Windows notification area icon on a dedicated Win32 message thread."""

    def __init__(
        self,
        action_queue: queue.Queue[tuple[str, str]],
        get_state: Callable[[], tuple[str, bool, str, bool]],
        get_extra: Callable[[], tuple[str, str, bool, bool, bool, bool, bool, bool, str, bool, bool, bool]] | None = None,
    ) -> None:
        self.actions = action_queue
        self.get_state = get_state
        self.get_extra = get_extra or (
            lambda: ("OpenRouter: checking...", "cloud_accurate", False, True, True, True, True, True, "Mem: 0 · Rules: 0", True, False, True)
        )
        self.icon_paths = ensure_state_icons()
        self._hicons: dict[str, int] = {}
        self._hwnd: int = 0
        self._current_state = "idle"
        self._confirm_hotkeys_on = False
        self._taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def update(self, state: str) -> None:
        self._current_state = state if state in STATE_COLORS else "idle"
        if self._hwnd:
            try:
                win32api.PostMessage(self._hwnd, WM_UPDATE_STATE, 0, 0)
            except Exception:
                pass

    def set_confirm_hotkeys(self, active: bool) -> None:
        if self._hwnd:
            try:
                win32api.PostMessage(self._hwnd, WM_SET_CONFIRM_HOTKEYS, 1 if active else 0, 0)
            except Exception:
                pass

    def stop(self) -> None:
        if self._hwnd:
            try:
                win32api.PostMessage(self._hwnd, WM_QUIT_TRAY, 0, 0)
            except Exception:
                pass

    def _load_icons(self) -> None:
        for state, path in self.icon_paths.items():
            flags = win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE
            self._hicons[state] = win32gui.LoadImage(0, str(path), win32con.IMAGE_ICON, 0, 0, flags)

    def _run_loop(self) -> None:
        self._load_icons()
        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = "FreefallTrayWindowClass"
        wc.lpfnWndProc = self._wndproc
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error:
            pass

        self._hwnd = win32gui.CreateWindow(
            wc.lpszClassName,
            "Freefall Tray",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            wc.hInstance,
            None,
        )
        self._add_tray_icon()
        user32 = ctypes.windll.user32
        mods = win32con.MOD_CONTROL | win32con.MOD_ALT | 0x4000  # MOD_NOREPEAT prevents key-hold spam
        # Global hotkeys: Ctrl+Alt+Space (popup), Ctrl+Alt+M (mic loop), Ctrl+Alt+P (PTT once), Ctrl+Alt+X (abort), Ctrl+Alt+L (live)
        user32.RegisterHotKey(self._hwnd, HOTKEY_TOGGLE_POPUP, mods, win32con.VK_SPACE)
        user32.RegisterHotKey(self._hwnd, HOTKEY_TOGGLE_MIC, mods, ord("M"))
        user32.RegisterHotKey(self._hwnd, HOTKEY_PTT_ONCE, mods, ord("P"))
        user32.RegisterHotKey(self._hwnd, HOTKEY_CANCEL, mods, ord("X"))
        user32.RegisterHotKey(self._hwnd, HOTKEY_LIVE_REALTIME, mods, ord("L"))
        self._ready.set()
        win32gui.PumpMessages()

    def _tooltip(self) -> str:
        state, listening, mode, _ = self.get_state()
        mic = "Mic On" if listening else "Mic Off"
        return f"Freefall ({state.title()}) - {mic} [{mode}]"[:127]

    def _add_tray_icon(self) -> None:
        hicon = self._hicons.get(self._current_state) or next(iter(self._hicons.values()))
        nid = (
            self._hwnd,
            0,
            win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
            WM_TRAYICON,
            hicon,
            self._tooltip(),
        )
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
        except win32gui.error:
            pass

    def _modify_tray_icon(self) -> None:
        hicon = self._hicons.get(self._current_state) or next(iter(self._hicons.values()))
        nid = (
            self._hwnd,
            0,
            win32gui.NIF_ICON | win32gui.NIF_TIP,
            WM_TRAYICON,
            hicon,
            self._tooltip(),
        )
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except win32gui.error:
            self._add_tray_icon()

    def _remove_tray_icon(self) -> None:
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self._hwnd, 0))
        except win32gui.error:
            pass

    def _show_menu(self) -> None:
        _, listening, mode, tts_on = self.get_state()
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_SHOW_HIDE, "Show / Hide Popup (Ctrl+Alt+Space)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_PTT_ONCE, "Talk Once - Push-to-Talk (Ctrl+Alt+P)")
        mic_label = "Stop Continuous Mic (Ctrl+Alt+M)" if listening else "Start Continuous Mic (Ctrl+Alt+M)"
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_TOGGLE_MIC, mic_label)
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_LIVE_REALTIME, "Start Gemini Live Realtime (Ctrl+Alt+L)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_CANCEL_TASK, "Abort Current Task (Ctrl+Alt+X)")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        tts_flag = win32con.MF_STRING | (win32con.MF_CHECKED if tts_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(menu, tts_flag, ID_TOGGLE_TTS, "Speak Replies (TTS)")

        mode_menu = win32gui.CreatePopupMenu()
        for item_id, label, key in (
            (ID_MODE_LIVE_NOCONFIRM, "Live (auto-allow Enter/clicks)", "live_noconfirm"),
            (ID_MODE_LIVE_CONFIRM, "Live (ask every confirmation)", "live_confirm"),
            (ID_MODE_DRY, "Dry-run (plan only)", "dry_run"),
        ):
            flags = win32con.MF_STRING | (win32con.MF_CHECKED if mode == key else win32con.MF_UNCHECKED)
            win32gui.AppendMenu(mode_menu, flags, item_id, label)
        win32gui.AppendMenu(menu, win32con.MF_POPUP, mode_menu, "Mode")

        (
            balance_text,
            active_profile,
            startup_on,
            ripple_on,
            compact_on,
            draw_on,
            router_on,
            kokoro_on,
            assistant_summary,
            ghost_on,
            wake_on,
            voice_id_on,
            acoustic_wake_model,
        ) = self.get_extra()
        profile_menu = win32gui.CreatePopupMenu()
        for item_id, label, key in (
            (ID_PROFILE_CLOUD_ACCURATE, "Cloud Accurate (claude-sonnet-5.5)", "cloud_accurate"),
            (ID_PROFILE_CLOUD_FAST, "Cloud Fast (gemini-3.5-flash-lite)", "cloud_fast"),
            (ID_PROFILE_LOCAL, "Local (Ollama)", "local"),
        ):
            flags = win32con.MF_STRING | (win32con.MF_CHECKED if active_profile == key else win32con.MF_UNCHECKED)
            win32gui.AppendMenu(profile_menu, flags, item_id, label)
        win32gui.AppendMenu(menu, win32con.MF_POPUP, profile_menu, "Profile")

        assistant_menu = win32gui.CreatePopupMenu()
        router_flag = win32con.MF_STRING | (win32con.MF_CHECKED if router_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(assistant_menu, router_flag, ID_TOGGLE_ROUTER, "Smart Local Router (Ollama + Tools)")
        kokoro_flag = win32con.MF_STRING | (win32con.MF_CHECKED if kokoro_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(assistant_menu, kokoro_flag, ID_TOGGLE_KOKORO, "Kokoro Neural TTS (GPU)")
        ac_wake_menu = win32gui.CreatePopupMenu()
        for item_id, label, key in (
            (ID_ACOUSTIC_WAKE_OFF, "Off", "off"),
            (ID_ACOUSTIC_WAKE_NANDI, 'Hey Nandi (Windows Grammar)', "nandi_grammar"),
            (ID_ACOUSTIC_WAKE_JARVIS, 'Hey Jarvis (openWakeWord ONNX)', "hey_jarvis"),
            (ID_ACOUSTIC_WAKE_ALEXA, 'Alexa (openWakeWord ONNX)', "alexa"),
            (ID_ACOUSTIC_WAKE_MYCROFT, 'Hey Mycroft (openWakeWord ONNX)', "hey_mycroft"),
        ):
            flags = win32con.MF_STRING | (win32con.MF_CHECKED if acoustic_wake_model == key else win32con.MF_UNCHECKED)
            win32gui.AppendMenu(ac_wake_menu, flags, item_id, label)
        win32gui.AppendMenu(assistant_menu, win32con.MF_POPUP, ac_wake_menu, "Acoustic Wake Word (ONNX)")
        wake_flag = win32con.MF_STRING | (win32con.MF_CHECKED if wake_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(assistant_menu, wake_flag, ID_TOGGLE_WAKE, 'Legacy Whisper Wake ("Hey Nandi")')
        vid_flag = win32con.MF_STRING | (win32con.MF_CHECKED if voice_id_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(assistant_menu, vid_flag, ID_TOGGLE_VOICE_ID, "Voice ID (Only Answer Me)")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_ENROLL_VOICE, "Enroll My Voice (3 phrases)")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_FORGET_VOICE, "Forget My Voice")
        win32gui.AppendMenu(assistant_menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING | win32con.MF_GRAYED, ID_ASSISTANT_INFO, assistant_summary)
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_RELOAD_SKILLS_MCP, "Reload Skills & MCP")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_RUN_LEARNING, "Run Learning & Open Report")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_OPEN_RESEARCH, "Open Research Folder")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_OPEN_SKILLS, "Open Skills Folder")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_EDIT_PROVIDERS, "Edit Providers JSON (NVIDIA / Free)")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_EDIT_MCP, "Edit MCP Servers JSON")
        win32gui.AppendMenu(assistant_menu, win32con.MF_STRING, ID_CLEAR_APPROVALS, "Clear Always-Allow Rules")
        win32gui.AppendMenu(menu, win32con.MF_POPUP, assistant_menu, "Assistant")

        orb_flag = win32con.MF_STRING | (win32con.MF_CHECKED if compact_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(menu, orb_flag, ID_TOGGLE_ORB, "Compact Orb Mode")
        draw_flag = win32con.MF_STRING | (win32con.MF_CHECKED if draw_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(menu, draw_flag, ID_TOGGLE_DRAW, "Show Screen Drawings")
        ghost_flag = win32con.MF_STRING | (win32con.MF_CHECKED if ghost_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(menu, ghost_flag, ID_TOGGLE_GHOST, "Show AI Ghost Cursor")
        ripple_flag = win32con.MF_STRING | (win32con.MF_CHECKED if ripple_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(menu, ripple_flag, ID_TOGGLE_RIPPLE, "Show Click Ripple")
        startup_flag = win32con.MF_STRING | (win32con.MF_CHECKED if startup_on else win32con.MF_UNCHECKED)
        win32gui.AppendMenu(menu, startup_flag, ID_TOGGLE_STARTUP, "Start with Windows")

        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_GRAYED, ID_BALANCE_INFO, balance_text)
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_REFRESH_BALANCE, "Refresh OpenRouter Balance")
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_OPEN_APP_LOG, "Open App Log (Router + TTS)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_OPEN_LOG, "Open Worker Log")
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_OPEN_RUNS, "Open Runs Folder")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, ID_EXIT, "Exit Freefall")

        x, y = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(self._hwnd)
        cmd = win32gui.TrackPopupMenu(
            menu,
            win32con.TPM_LEFTALIGN | win32con.TPM_RETURNCMD,
            x,
            y,
            0,
            self._hwnd,
            None,
        )
        win32gui.PostMessage(self._hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)

        if cmd == ID_SHOW_HIDE:
            self.actions.put(("toggle_popup", ""))
        elif cmd == ID_TOGGLE_MIC:
            self.actions.put(("toggle_mic", ""))
        elif cmd == ID_PTT_ONCE:
            self.actions.put(("ptt_once", ""))
        elif cmd == ID_LIVE_REALTIME:
            self.actions.put(("live_realtime", ""))
        elif cmd == ID_CANCEL_TASK:
            self.actions.put(("cancel", ""))
        elif cmd == ID_TOGGLE_TTS:
            self.actions.put(("toggle_tts", ""))
        elif cmd == ID_MODE_LIVE_NOCONFIRM:
            self.actions.put(("set_mode", "live_noconfirm"))
        elif cmd == ID_MODE_LIVE_CONFIRM:
            self.actions.put(("set_mode", "live_confirm"))
        elif cmd == ID_MODE_DRY:
            self.actions.put(("set_mode", "dry_run"))
        elif cmd == ID_REFRESH_BALANCE:
            self.actions.put(("refresh_balance", ""))
        elif cmd == ID_PROFILE_CLOUD_ACCURATE:
            self.actions.put(("set_profile", "cloud_accurate"))
        elif cmd == ID_PROFILE_CLOUD_FAST:
            self.actions.put(("set_profile", "cloud_fast"))
        elif cmd == ID_PROFILE_LOCAL:
            self.actions.put(("set_profile", "local"))
        elif cmd == ID_TOGGLE_STARTUP:
            self.actions.put(("toggle_startup", ""))
        elif cmd == ID_TOGGLE_ORB:
            self.actions.put(("toggle_orb", ""))
        elif cmd == ID_TOGGLE_DRAW:
            self.actions.put(("toggle_draw", ""))
        elif cmd == ID_TOGGLE_RIPPLE:
            self.actions.put(("toggle_ripple", ""))
        elif cmd == ID_TOGGLE_ROUTER:
            self.actions.put(("toggle_router", ""))
        elif cmd == ID_TOGGLE_KOKORO:
            self.actions.put(("toggle_kokoro", ""))
        elif cmd == ID_RELOAD_SKILLS_MCP:
            self.actions.put(("reload_skills_mcp", ""))
        elif cmd == ID_RUN_LEARNING:
            self.actions.put(("run_learning", ""))
        elif cmd == ID_OPEN_RESEARCH:
            self.actions.put(("open_research", ""))
        elif cmd == ID_TOGGLE_GHOST:
            self.actions.put(("toggle_ghost", ""))
        elif cmd == ID_TOGGLE_WAKE:
            self.actions.put(("toggle_wake", ""))
        elif cmd == ID_ACOUSTIC_WAKE_OFF:
            self.actions.put(("set_acoustic_wake", "off"))
        elif cmd == ID_ACOUSTIC_WAKE_NANDI:
            self.actions.put(("set_acoustic_wake", "nandi_grammar"))
        elif cmd == ID_ACOUSTIC_WAKE_JARVIS:
            self.actions.put(("set_acoustic_wake", "hey_jarvis"))
        elif cmd == ID_ACOUSTIC_WAKE_ALEXA:
            self.actions.put(("set_acoustic_wake", "alexa"))
        elif cmd == ID_ACOUSTIC_WAKE_MYCROFT:
            self.actions.put(("set_acoustic_wake", "hey_mycroft"))
        elif cmd == ID_TOGGLE_VOICE_ID:
            self.actions.put(("toggle_voice_id", ""))
        elif cmd == ID_ENROLL_VOICE:
            self.actions.put(("enroll_voice", ""))
        elif cmd == ID_FORGET_VOICE:
            self.actions.put(("forget_voice", ""))
        elif cmd == ID_EDIT_PROVIDERS:
            self.actions.put(("edit_providers", ""))
        elif cmd == ID_OPEN_SKILLS:
            self.actions.put(("open_skills", ""))
        elif cmd == ID_EDIT_MCP:
            self.actions.put(("edit_mcp", ""))
        elif cmd == ID_CLEAR_APPROVALS:
            self.actions.put(("clear_approvals", ""))
        elif cmd == ID_OPEN_APP_LOG:
            self.actions.put(("open_app_log", ""))
        elif cmd == ID_OPEN_LOG:
            self.actions.put(("open_log", ""))
        elif cmd == ID_OPEN_RUNS:
            self.actions.put(("open_runs", ""))
        elif cmd == ID_EXIT:
            self.actions.put(("quit", ""))

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == self._taskbar_created:
            self._add_tray_icon()
            return 0
        if msg == WM_UPDATE_STATE:
            self._modify_tray_icon()
            return 0
        if msg == WM_SET_CONFIRM_HOTKEYS:
            user32 = ctypes.windll.user32
            want = bool(wparam)
            if want and not self._confirm_hotkeys_on:
                cmods = win32con.MOD_ALT | 0x4000  # MOD_NOREPEAT
                user32.RegisterHotKey(hwnd, HOTKEY_CONFIRM_ALLOW, cmods, ord("Y"))
                user32.RegisterHotKey(hwnd, HOTKEY_CONFIRM_DENY, cmods, ord("N"))
                user32.RegisterHotKey(hwnd, HOTKEY_CONFIRM_ALWAYS, cmods, ord("A"))
                self._confirm_hotkeys_on = True
            elif not want and self._confirm_hotkeys_on:
                user32.UnregisterHotKey(hwnd, HOTKEY_CONFIRM_ALLOW)
                user32.UnregisterHotKey(hwnd, HOTKEY_CONFIRM_DENY)
                user32.UnregisterHotKey(hwnd, HOTKEY_CONFIRM_ALWAYS)
                self._confirm_hotkeys_on = False
            return 0
        if msg == WM_QUIT_TRAY:
            user32 = ctypes.windll.user32
            user32.UnregisterHotKey(hwnd, HOTKEY_TOGGLE_POPUP)
            user32.UnregisterHotKey(hwnd, HOTKEY_TOGGLE_MIC)
            user32.UnregisterHotKey(hwnd, HOTKEY_PTT_ONCE)
            user32.UnregisterHotKey(hwnd, HOTKEY_CANCEL)
            user32.UnregisterHotKey(hwnd, HOTKEY_LIVE_REALTIME)
            if self._confirm_hotkeys_on:
                user32.UnregisterHotKey(hwnd, HOTKEY_CONFIRM_ALLOW)
                user32.UnregisterHotKey(hwnd, HOTKEY_CONFIRM_DENY)
                user32.UnregisterHotKey(hwnd, HOTKEY_CONFIRM_ALWAYS)
                self._confirm_hotkeys_on = False
            self._remove_tray_icon()
            win32gui.DestroyWindow(hwnd)
            win32gui.PostQuitMessage(0)
            return 0
        if msg == win32con.WM_HOTKEY:
            if wparam == HOTKEY_TOGGLE_POPUP:
                self.actions.put(("toggle_popup", ""))
            elif wparam == HOTKEY_TOGGLE_MIC:
                self.actions.put(("toggle_mic", ""))
            elif wparam == HOTKEY_PTT_ONCE:
                self.actions.put(("ptt_once", ""))
            elif wparam == HOTKEY_CANCEL:
                self.actions.put(("cancel", ""))
            elif wparam == HOTKEY_LIVE_REALTIME:
                self.actions.put(("live_realtime", ""))
            elif wparam == HOTKEY_CONFIRM_ALLOW:
                self.actions.put(("confirm_hotkey", "allow"))
            elif wparam == HOTKEY_CONFIRM_ALWAYS:
                self.actions.put(("confirm_hotkey", "always"))
            elif wparam == HOTKEY_CONFIRM_DENY:
                self.actions.put(("confirm_hotkey", "deny"))
            return 0
        if msg == WM_TRAYICON:
            if lparam == win32con.WM_LBUTTONUP:
                self.actions.put(("toggle_popup", ""))
            elif lparam == win32con.WM_RBUTTONUP:
                self._show_menu()
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
