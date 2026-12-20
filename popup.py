"""Skydive-inspired floating companion popup for Freefall on Windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import time
import tkinter as tk
from typing import Callable

from runner import RunMode

DEFAULT_MACROS: list[tuple[str, str]] = [
    ("New Tab", "Open a new Chrome tab"),
    ("Close Tab", "Close the current Chrome tab"),
    ("Desktop", "Press Win+D to show the desktop"),
    ("Set Wallpaper", "Save this image to Downloads, open it in Windows Photos, set it as desktop background, and press Win+D"),
]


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

BG = "#11151C"
SURFACE = "#1A202C"
BORDER = "#2A3346"
TEXT = "#F3F6FA"
MUTED = "#94A3B8"
ACCENT = "#2EE6D6"
AMBER = "#F59E0B"
DANGER = "#EF4444"

MODE_LABELS: dict[RunMode, tuple[str, str]] = {
    "live_noconfirm": ("LIVE", "#143D39"),
    "live_confirm": ("LIVE+ASK", "#3B2D12"),
    "dry_run": ("DRY", "#263042"),
}


class SPI_WORKAREA(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class FloatingPopup:
    """Always-on-top, capture-excluded floating command and status popup."""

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
        self._history_open = False
        self._history: list[str] = []
        self._state = "idle"
        self._listening = False
        self._drag_offset = (0, 0)
        self._last_app_hwnd = 0

        self.root.title("Freefall")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BORDER)

        self.card = tk.Frame(self.root, bg=BG, padx=14, pady=10)
        self.card.pack(fill="both", expand=True, padx=1, pady=1)

        # Header row (draggable)
        self.header = tk.Frame(self.card, bg=BG)
        self.header.pack(fill="x")

        self.dot = tk.Canvas(self.header, width=10, height=10, bg=BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 8))
        self.dot_id = self.dot.create_oval(1, 1, 9, 9, fill=MUTED, outline="")

        self.status_lbl = tk.Label(
            self.header,
            text="Freefall  •  Idle",
            bg=BG,
            fg=TEXT,
            font=("Segoe UI Semibold", 10),
            anchor="w",
        )
        self.status_lbl.pack(side="left", fill="x", expand=True)

        self.mode_btn = tk.Button(
            self.header,
            text="LIVE",
            bg="#143D39",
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
        self.mode_btn.pack(side="left", padx=(6, 6))

        self.ptt_btn = tk.Button(
            self.header,
            text="PTT",
            bg=SURFACE,
            fg=TEXT,
            activebackground="#263042",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
            command=self._handle_ptt_once,
        )
        self.ptt_btn.pack(side="left", padx=(0, 6))

        self.mic_btn = tk.Button(
            self.header,
            text="Mic Off",
            bg=SURFACE,
            fg=TEXT,
            activebackground="#263042",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=9,
            pady=2,
            font=("Segoe UI Semibold", 8),
            cursor="hand2",
            command=self._handle_toggle_mic,
        )
        self.mic_btn.pack(side="left", padx=(0, 6))

        self.history_btn = tk.Button(
            self.header,
            text="▾",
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
            command=self._toggle_history,
        )
        self.history_btn.pack(side="right", padx=(0, 2))

        self.hide_btn = tk.Button(
            self.header,
            text="—",
            bg=BG,
            fg=MUTED,
            activebackground=SURFACE,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=("Segoe UI", 9),
            cursor="hand2",
            command=self.hide,
        )
        self.hide_btn.pack(side="right")

        # Live detail line (heard speech / running command / result)
        self.detail_lbl = tk.Label(
            self.card,
            text="PTT (Ctrl+Alt+P) • Mic loop (Ctrl+Alt+M) • Abort (Ctrl+Alt+X)",
            bg=BG,
            fg=MUTED,
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=430,
        )
        self.detail_lbl.pack(fill="x", pady=(6, 8))

        # Confirmation row (hidden unless needed)
        self.confirm_frame = tk.Frame(self.card, bg="#2A1619", padx=8, pady=6)
        self.confirm_lbl = tk.Label(
            self.confirm_frame,
            text="",
            bg="#2A1619",
            fg="#FCA5A5",
            font=("Segoe UI", 9),
            anchor="w",
            wraplength=290,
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

        # Input row
        self.input_row = tk.Frame(self.card, bg=SURFACE, padx=8, pady=5)
        self.input_row.pack(fill="x")

        self.entry = tk.Entry(
            self.input_row,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=ACCENT,
            relief="flat",
            bd=0,
            font=("Segoe UI", 10),
        )
        self.entry.pack(side="left", fill="x", expand=True, padx=(2, 8))
        self.entry.bind("<Return>", self._submit_entry)

        self.action_btn = tk.Button(
            self.input_row,
            text="Run",
            bg=ACCENT,
            fg="#0B1117",
            activebackground="#5CF2E4",
            relief="flat",
            bd=0,
            padx=12,
            pady=3,
            font=("Segoe UI Semibold", 9),
            cursor="hand2",
            command=self._handle_action_btn,
        )
        self.action_btn.pack(side="right")

        # Quick action macro pills
        self.macros_row = tk.Frame(self.card, bg=BG)
        self.macros_row.pack(fill="x", pady=(6, 0))
        for label, prompt in _load_macros():
            tk.Button(
                self.macros_row,
                text=label,
                bg=SURFACE,
                fg=MUTED,
                activebackground="#263042",
                activeforeground=TEXT,
                relief="flat",
                bd=0,
                padx=7,
                pady=2,
                font=("Segoe UI", 8),
                cursor="hand2",
                command=lambda p=prompt: self._run_macro(p),
            ).pack(side="left", padx=(0, 5))

        # Collapsible action history drawer (hidden by default)
        self.history_frame = tk.Frame(self.card, bg=SURFACE, padx=8, pady=6)
        hist_hdr = tk.Frame(self.history_frame, bg=SURFACE)
        hist_hdr.pack(fill="x", pady=(0, 4))
        tk.Label(hist_hdr, text="Recent actions", bg=SURFACE, fg=MUTED, font=("Segoe UI Semibold", 8)).pack(side="left")
        tk.Button(
            hist_hdr,
            text="Runs",
            bg=BG,
            fg=MUTED,
            activebackground="#263042",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
            cursor="hand2",
            command=self.on_open_runs,
        ).pack(side="right", padx=(4, 0))
        tk.Button(
            hist_hdr,
            text="Open Log",
            bg=BG,
            fg=ACCENT,
            activebackground="#263042",
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
            cursor="hand2",
            command=self.on_open_log,
        ).pack(side="right")
        self.history_lbl = tk.Label(
            self.history_frame,
            text="No actions yet.",
            bg=SURFACE,
            fg=TEXT,
            font=("Consolas", 8),
            anchor="w",
            justify="left",
            wraplength=430,
        )
        self.history_lbl.pack(fill="x")

        # Drag bindings on header & status label
        for widget in (self.header, self.status_lbl, self.dot):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)

        self._apply_window_styles()
        self._position_bottom_center()
        self._track_foreground()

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

    def _apply_window_styles(self) -> None:
        hwnd = self._hwnd()
        # Exclude popup from screen capture (WDA_EXCLUDEFROMCAPTURE = 0x11)
        ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x00000011)
        # Windows 11 rounded corners (DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2)
        pref = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))

    def set_click_through(self, enabled: bool) -> None:
        """Pass mouse clicks straight through the popup when Freefall is planning/acting."""
        if self._click_through == enabled:
            return
        self._click_through = enabled
        self.root.attributes("-alpha", 0.55 if enabled else 1.0)
        self.root.update_idletasks()

        u32 = ctypes.windll.user32
        u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t

        hwnd = self._hwnd()
        gwl_exstyle = -20
        ws_ex_layered = 0x00080000
        ws_ex_transparent = 0x00000020
        swp_flags = 0x0001 | 0x0002 | 0x0004 | 0x0020  # NOSIZE | NOMOVE | NOZORDER | FRAMECHANGED

        style = u32.GetWindowLongPtrW(hwnd, gwl_exstyle)
        if enabled:
            new_style = style | ws_ex_layered | ws_ex_transparent
        else:
            new_style = style & ~ws_ex_transparent
        u32.SetWindowLongPtrW(hwnd, gwl_exstyle, new_style)
        u32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, swp_flags)
        self._apply_window_styles()

    def _position_bottom_center(self) -> None:
        self.root.update_idletasks()
        w = 470
        h = self.root.winfo_reqheight()
        wa = SPI_WORKAREA()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(wa), 0)  # SPI_GETWORKAREA
        x = wa.left + ((wa.right - wa.left) - w) // 2
        y = wa.bottom - h - 18
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _toggle_history(self) -> None:
        self._history_open = not self._history_open
        if self._history_open:
            self.history_frame.pack(fill="x", pady=(6, 0))
            self.history_btn.config(text="▴", fg=ACCENT)
        else:
            self.history_frame.pack_forget()
            self.history_btn.config(text="▾", fg=MUTED)
        self._repack_height()

    def add_history(self, text: str) -> None:
        clean = " ".join(text.strip().split())
        if not clean:
            return
        stamp = time.strftime("%H:%M:%S")
        self._history.append(f"{stamp}  {clean[:68]}")
        self._history = self._history[-8:]
        self.history_lbl.config(text="\n".join(self._history))
        if self._history_open:
            self._repack_height()

    def _run_macro(self, prompt: str) -> None:
        self._restore_app_focus()
        self.on_send_text(prompt)

    def _repack_height(self) -> None:
        self.root.update_idletasks()
        w = 470
        old_h = self.root.winfo_height()
        h = self.root.winfo_reqheight()
        x = self.root.winfo_x()
        y = self.root.winfo_y()
        # Grow/shrink upward so expanding History keeps the bottom edge anchored
        if old_h > 1 and h != old_h:
            y = max(0, y + (old_h - h))
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _on_drag(self, event: tk.Event) -> None:
        dx, dy = self._drag_offset
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def _submit_entry(self, _event: tk.Event | None = None) -> None:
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
        self.confirm_frame.pack_forget()
        self._repack_height()
        self._restore_app_focus()
        self.root.update_idletasks()
        self.on_confirm(approve)

    def _answer_always_confirm(self) -> None:
        self.confirm_frame.pack_forget()
        self._repack_height()
        self._restore_app_focus()
        self.root.update_idletasks()
        self.on_always_confirm()

    def show(self, focus_input: bool = True) -> None:
        self.root.deiconify()
        self.root.lift()
        self._apply_window_styles()
        self._visible = True
        if focus_input:
            self.entry.focus_force()

    def hide(self) -> None:
        self.root.withdraw()
        self._visible = False

    def toggle(self) -> None:
        if self._visible:
            self.hide()
        else:
            self.show(focus_input=True)

    def set_state(self, state: str, detail: str = "", listening: bool = False, mode: RunMode = "live_noconfirm") -> None:
        self._state = state
        self._listening = listening

        dot_color = {
            "idle": MUTED,
            "listening": ACCENT,
            "thinking": AMBER,
            "acting": AMBER,
            "confirm": DANGER,
            "error": DANGER,
        }.get(state, MUTED)
        self.dot.itemconfig(self.dot_id, fill=dot_color)

        title_map = {
            "idle": "Idle",
            "listening": "Listening...",
            "thinking": "Planning...",
            "acting": "Acting...",
            "confirm": "Confirmation needed",
            "error": "Error",
        }
        self.status_lbl.config(text=f"Freefall  •  {title_map.get(state, state.title())}")

        if listening:
            self.mic_btn.config(text="Mic On", bg="#143D39", fg=ACCENT)
        else:
            self.mic_btn.config(text="Mic Off", bg=SURFACE, fg=TEXT)

        label, bg = MODE_LABELS[mode]
        fg = ACCENT if mode == "live_noconfirm" else (AMBER if mode == "live_confirm" else TEXT)
        self.mode_btn.config(text=label, bg=bg, fg=fg)

        if state in ("thinking", "acting"):
            self.action_btn.config(text="Esc×2", bg=DANGER, fg=TEXT)
        else:
            self.action_btn.config(text="Run", bg=ACCENT, fg="#0B1117")

        if detail:
            self.detail_lbl.config(text=detail)
        self._repack_height()
        self.set_click_through(state in ("thinking", "acting") and self._visible)

    def show_confirmation(self, prompt_text: str, *, pop_open: bool = True) -> None:
        self.confirm_lbl.config(text=prompt_text)
        self.confirm_frame.pack(fill="x", pady=(0, 8), before=self.input_row)
        if pop_open or self._visible:
            self.show(focus_input=False)
        self._repack_height()

    def hide_confirmation(self) -> None:
        if self.confirm_frame.winfo_manager():
            self.confirm_frame.pack_forget()
            self._repack_height()
