"""Main entry point for Freefall Windows Tray + Floating Popup."""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from env_utils import APP_DIR as ENV_APP_DIR, RUNS_DIR, acquire_single_instance  # noqa: E402
from popup import FloatingPopup  # noqa: E402
from profiles import apply_profile, fetch_openrouter_balance, read_active_profile  # noqa: E402
from ripple import ClickRippleOverlay  # noqa: E402
from runner import FreefallRunner, RunMode, RunnerEvent  # noqa: E402
from startup import is_startup_enabled, set_startup_enabled  # noqa: E402
from tray_icon import Win32TrayIcon  # noqa: E402
from tts import Speaker  # noqa: E402

MODES: tuple[RunMode, ...] = ("live_noconfirm", "live_confirm", "dry_run")


class FreefallTrayApp:
    def __init__(self, start_listening: bool = False) -> None:
        # Per-monitor DPI awareness v2 for sharp rendering on scaled displays
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            pass

        self.root = tk.Tk()
        self.runner_events: queue.Queue[RunnerEvent] = queue.Queue()
        self.tray_actions: queue.Queue[tuple[str, str]] = queue.Queue()
        self._state = "idle"
        self._detail = "Loading whisper:turbo... (PTT: Ctrl+Alt+P • Mic: Ctrl+Alt+M)"
        self._start_listening = start_listening
        self._balance_text = "OpenRouter: checking..."
        self._active_profile = read_active_profile()

        self.speaker = Speaker(enabled=True)
        self.ripple = ClickRippleOverlay(self.root, enabled=True)
        self.runner = FreefallRunner(self.runner_events)
        self.popup = FloatingPopup(
            self.root,
            on_send_text=self._on_send_text,
            on_toggle_mic=self._on_toggle_mic,
            on_ptt_once=self._on_ptt_once,
            on_stop_task=self.runner.cancel_current_task,
            on_cycle_mode=self._on_cycle_mode,
            on_confirm=self._on_confirm,
            on_open_log=self._open_worker_log,
            on_open_runs=self._open_runs_folder,
        )
        self.tray = Win32TrayIcon(
            self.tray_actions,
            get_state=lambda: (
                self._state,
                self.runner.continuous_voice,
                self.runner.mode,
                self.speaker.enabled,
            ),
            get_extra=lambda: (self._balance_text, self._active_profile, is_startup_enabled(), self.ripple.enabled),
        )
        self.tray.start()
        self._refresh_balance_async()
        self._refresh_ui()
        self.root.after(60, self._poll)

    def _refresh_ui(self) -> None:
        self.popup.set_state(
            self._state,
            detail=self._detail,
            listening=self.runner.continuous_voice,
            mode=self.runner.mode,
        )
        self.tray.update(self._state)

    def _on_send_text(self, text: str) -> None:
        self._state = "thinking"
        self._detail = f"Running: {text}"
        self._refresh_ui()
        self.runner.run_text(text)

    def _on_toggle_mic(self) -> None:
        if self.runner.continuous_voice:
            self.runner.stop_listening()
            self._state = "idle"
            self._detail = "Mic paused (Ctrl+Alt+M to resume)"
            self._refresh_ui()
        else:
            self._state = "listening"
            self._detail = "Listening continuously..."
            self._refresh_ui()
            self.runner.start_voice_loop()

    def _on_ptt_once(self) -> None:
        self._state = "listening"
        self._detail = "Speak one command..."
        self._refresh_ui()
        self.runner.run_ptt_once()

    def _on_live_realtime(self) -> None:
        self._state = "listening"
        self._detail = "Connecting Gemini Live realtime..."
        self._refresh_ui()
        self.runner.start_live_realtime()

    def _on_cancel(self) -> None:
        self.speaker.stop_speaking()
        self.runner.cancel_current_task()
        self._detail = "Aborted"
        self._refresh_ui()

    def _on_toggle_tts(self) -> None:
        on = self.speaker.toggle()
        self._detail = "Spoken replies: ON" if on else "Spoken replies: OFF"
        self._refresh_ui()

    def _on_cycle_mode(self) -> None:
        # Keep the popup pill strictly between LIVE and LIVE+ASK so clicks never
        # silently drop into simulated DRY mode; DRY stays in the tray menu.
        next_mode: RunMode = "live_confirm" if self.runner.mode == "live_noconfirm" else "live_noconfirm"
        self._set_mode(next_mode)

    def _set_mode(self, mode: RunMode) -> None:
        self.runner.set_mode(mode)
        self._detail = f"Mode switched to {mode}"
        self._refresh_ui()
        if self.runner.continuous_voice:
            self.runner.start_voice_loop()

    def _on_confirm(self, approve: bool) -> None:
        self.runner.send_confirmation(approve)

    def _refresh_balance_async(self, notify_popup: bool = False) -> None:
        self._balance_text = "OpenRouter: checking..."

        def _job() -> None:
            text = fetch_openrouter_balance()
            self._balance_text = text
            if notify_popup:
                self.runner_events.put(RunnerEvent("detail", text))

        threading.Thread(target=_job, daemon=True).start()

    def _set_profile(self, profile: str) -> None:
        try:
            _, _, note = apply_profile(profile)
            self._active_profile = profile
            self._detail = note
        except Exception as exc:
            self._state = "error"
            self._detail = f"Profile switch failed: {exc}"
        self._refresh_ui()

    def _toggle_startup(self) -> None:
        try:
            new_state = set_startup_enabled(not is_startup_enabled())
            self._detail = "Start with Windows: ON" if new_state else "Start with Windows: OFF"
        except Exception as exc:
            self._state = "error"
            self._detail = f"Startup toggle failed: {exc}"
        self._refresh_ui()

    def _toggle_ripple(self) -> None:
        on = self.ripple.toggle()
        self._detail = "Click ripple: ON" if on else "Click ripple: OFF"
        self._refresh_ui()

    def _open_worker_log(self) -> None:
        log_path = ENV_APP_DIR / "worker.log"
        if log_path.exists():
            os.startfile(str(log_path))

    def _open_runs_folder(self) -> None:
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(RUNS_DIR))

    def _quit(self) -> None:
        self.speaker.close()
        self.runner.shutdown()
        self.tray.stop()
        self.root.quit()

    def _poll(self) -> None:
        while not self.tray_actions.empty():
            action, arg = self.tray_actions.get_nowait()
            if action == "toggle_popup":
                self.popup.toggle()
            elif action == "toggle_mic":
                self._on_toggle_mic()
            elif action == "ptt_once":
                self._on_ptt_once()
            elif action == "live_realtime":
                self._on_live_realtime()
            elif action == "cancel":
                self._on_cancel()
            elif action == "toggle_tts":
                self._on_toggle_tts()
            elif action == "set_mode" and arg in MODES:
                self._set_mode(arg)  # type: ignore[arg-type]
            elif action == "set_profile" and arg in ("cloud_accurate", "cloud_fast", "local"):
                self._set_profile(arg)
            elif action == "refresh_balance":
                self._refresh_balance_async(notify_popup=True)
            elif action == "toggle_startup":
                self._toggle_startup()
            elif action == "toggle_ripple":
                self._toggle_ripple()
            elif action == "open_log":
                self._open_worker_log()
            elif action == "open_runs":
                self._open_runs_folder()
            elif action == "quit":
                self._quit()
                return

        while not self.runner_events.empty():
            ev = self.runner_events.get_nowait()
            if ev.kind == "ready":
                self._detail = "Ready (PTT: Ctrl+Alt+P • Mic: Ctrl+Alt+M)"
                if self._start_listening:
                    self._start_listening = False
                    self._on_toggle_mic()
            elif ev.kind == "state":
                self._state = ev.text
                if ev.extra:
                    self._detail = ev.extra
                if ev.text == "acting" and ev.extra:
                    self.ripple.show_for_command(ev.extra)
                    self.popup.add_history(f"→ {ev.extra}")
            elif ev.kind == "heard":
                self._detail = f'Heard: "{ev.text}"'
                self.popup.add_history(f'Heard: "{ev.text}"')
            elif ev.kind == "say":
                self._detail = ev.text
                self.speaker.say(ev.text)
            elif ev.kind == "detail":
                self._detail = ev.text
                if ev.text.startswith("Live act: "):
                    self.ripple.show_for_command(ev.text)
                    self.popup.add_history(ev.text.removeprefix("Live act: "))
            elif ev.kind == "confirm":
                self._state = "confirm"
                self._detail = "Waiting for your confirmation"
                self.popup.add_history(ev.text)
                self.popup.show_confirmation(ev.text)
                self.speaker.say("Confirmation needed.")
            elif ev.kind == "finished":
                self._state = "listening" if self.runner.continuous_voice else "idle"
                self._detail = f"Done: {ev.text}"
                self.popup.add_history(f"✓ {ev.text}")
            elif ev.kind == "error":
                self._state = "error"
                self._detail = ev.text
                self.popup.add_history(f"✗ {ev.text}")
            self._refresh_ui()

        self.root.after(60, self._poll)

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:
    mutex = acquire_single_instance()
    if mutex is None:
        return 0
    start_listening = "--listen" in sys.argv[1:]
    app = FreefallTrayApp(start_listening=start_listening)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
