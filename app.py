"""Main entry point for Freefall Windows Tray + Floating Popup."""

from __future__ import annotations

import ctypes
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from acoustic_wake import acoustic_wake_available, wake_label  # noqa: E402
from env_utils import APP_DIR as ENV_APP_DIR, RUNS_DIR, acquire_single_instance  # noqa: E402
from ghost_cursor import GhostCursor  # noqa: E402
from llm_router import ensure_providers_config  # noqa: E402
from memory_store import MemoryStore  # noqa: E402
from orb import FloatingOrb, load_ui_prefs, save_ui_prefs  # noqa: E402
from overlay import ScreenOverlay, parse_confirm_target  # noqa: E402
from popup import FloatingPopup  # noqa: E402
from profiles import apply_profile, fetch_openrouter_balance, read_active_profile  # noqa: E402
from ripple import ClickRippleOverlay  # noqa: E402
from router import SmartRouter  # noqa: E402
from runner import FreefallRunner, RunMode, RunnerEvent  # noqa: E402
from skills_mcp import MCPManager, SkillRegistry, mcp_config_path, skills_dir  # noqa: E402
from startup import is_startup_enabled, set_startup_enabled  # noqa: E402
from tray_icon import Win32TrayIcon  # noqa: E402
from tts import Speaker, kokoro_available  # noqa: E402
from voice_id import VoiceID, forget_voice, has_voiceprint, voice_id_available  # noqa: E402

MODES: tuple[RunMode, ...] = ("live_noconfirm", "live_confirm", "dry_run")
_LOG_LOCK = threading.Lock()
_APP_LOG = ENV_APP_DIR / "app.log"


def _log_app(tag: str, message: str) -> None:
    """Append timestamped app/router/TTS/UI events to app.log (auto-trimmed >1 MB)."""
    try:
        clean = " ".join(str(message or "").splitlines()).strip()
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] [{tag}] {clean}\n"
        with _LOG_LOCK:
            if _APP_LOG.exists() and _APP_LOG.stat().st_size > 1_048_576:
                tail = _APP_LOG.read_bytes()[-524_288:]
                _APP_LOG.write_bytes(tail)
            with open(_APP_LOG, "a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception:
        pass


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
        self._prefs = load_ui_prefs()
        self._confirm_pending = False
        self._pending_confirm_text = ""
        self._pending_sandbox: dict | None = None
        self._route_gen = 0
        self._last_user_text = ""

        self.memory = MemoryStore()
        self.skills = SkillRegistry()
        self.mcp = MCPManager()
        self.router = SmartRouter(
            self.memory,
            self.skills,
            self.mcp,
            enabled=bool(self._prefs.get("smart_router", True)),
        )

        tts_engine = str(self._prefs.get("tts_engine", "kokoro"))
        self.speaker = Speaker(enabled=True, engine=tts_engine, log_fn=_log_app)
        _log_app("start", f"Freedive started (router={self.router.enabled}, tts={tts_engine}, compact_orb={self._prefs.get('compact_orb', True)})")
        self.ripple = ClickRippleOverlay(self.root, enabled=bool(self._prefs.get("show_ripple", True)))
        self.ghost_cursor = GhostCursor(self.root, enabled=bool(self._prefs.get("show_ghost_cursor", True)))
        self.overlay = ScreenOverlay(self.root, enabled=bool(self._prefs.get("show_drawings", True)))
        init_orb_pos = None
        if "orb_x" in self._prefs and "orb_y" in self._prefs:
            init_orb_pos = (int(self._prefs["orb_x"]), int(self._prefs["orb_y"]))
        self.orb = FloatingOrb(
            self.root,
            on_expand=self.popup_toggle,
            on_stop=self._on_cancel,
            on_ptt=self._on_ptt_once,
            on_move=self._on_orb_moved,
            initial_pos=init_orb_pos,
        )
        self.runner = FreefallRunner(self.runner_events)
        self.popup = FloatingPopup(
            self.root,
            on_send_text=self._on_send_text,
            on_toggle_mic=self._on_toggle_mic,
            on_ptt_once=self._on_ptt_once,
            on_stop_task=self.runner.cancel_current_task,
            on_cycle_mode=self._on_cycle_mode,
            on_confirm=self._on_confirm,
            on_always_confirm=self._on_always_confirm,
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
            get_extra=lambda: (
                self._balance_text,
                self._active_profile,
                is_startup_enabled(),
                self.ripple.enabled,
                bool(self._prefs.get("compact_orb", True)),
                self.overlay.enabled,
                self.router.enabled,
                self.speaker.engine_pref == "kokoro",
                self._assistant_summary(),
                self.ghost_cursor.enabled,
                bool(self._prefs.get("wake_word", False)),
                bool(self._prefs.get("voice_id_enabled", True)),
                str(self._prefs.get("acoustic_wake_model", "off")),
            ),
        )
        if self._prefs.get("compact_orb", True):
            self.popup.hide()
            self.orb.show()
        self.overlay.top_anchor_y = self.orb.bottom_anchor_y()
        self.tray.start()
        self._refresh_balance_async()
        self._reload_skills_mcp_async(notify=False)
        self._refresh_ui()
        self.root.after(60, self._poll)

    def _assistant_summary(self) -> str:
        m_cnt = len(self.memory.list_memories(limit=200))
        a_cnt = len(self.memory.list_approvals())
        s_cnt = len(self.skills.skills)
        vid = "ON" if (self._prefs.get("voice_id_enabled", True) and has_voiceprint()) else "none"
        return f"Mem:{m_cnt} · Rules:{a_cnt} · Skills:{s_cnt} · VoiceID:{vid} · {self.mcp.summary()}"

    def _reload_skills_mcp_async(self, notify: bool = True) -> None:
        def _job() -> None:
            s_cnt = self.skills.reload()
            srv_cnt, tool_cnt = self.mcp.reload()
            msg = f"Reloaded: {s_cnt} skills, {srv_cnt} MCP server(s), {tool_cnt} tools"
            _log_app("mcp", msg)
            if notify:
                self.runner_events.put(RunnerEvent("detail", msg))

        threading.Thread(target=_job, daemon=True).start()

    def popup_toggle(self) -> None:
        self.popup.toggle()

    def _on_orb_moved(self, x: int, y: int) -> None:
        self._prefs["orb_x"] = int(x)
        self._prefs["orb_y"] = int(y)
        save_ui_prefs(self._prefs)
        self.overlay.top_anchor_y = self.orb.bottom_anchor_y()

    def _refresh_ui(self) -> None:
        self.popup.set_state(
            self._state,
            detail=self._detail,
            listening=self.runner.continuous_voice,
            mode=self.runner.mode,
        )
        orb_label = ""
        if self._state == "standby":
            ac_m = str(self._prefs.get("acoustic_wake_model", "off"))
            orb_label = f"Wake: {wake_label(ac_m).replace(' (Grammar)', '')}" if ac_m != "off" else "Standby"
        self.orb.set_state(self._state, label=orb_label)
        self.tray.update(self._state)

    def _on_send_text(self, text: str) -> None:
        self._route_gen += 1
        gen = self._route_gen
        self._state = "thinking"
        self._detail = f"Routing: {text}"
        _log_app("send", text)
        self._last_user_text = text
        self._refresh_ui()

        def _route_job() -> None:
            t0 = time.monotonic()
            try:
                res = self.router.try_handle(text)
            except Exception as exc:
                _log_app("error", f"Router error on {text!r}: {exc}")
                if gen == self._route_gen:
                    self.runner_events.put(RunnerEvent("error", f"Router error: {exc}"))
                return
            dt = (time.monotonic() - t0) * 1000
            if gen != self._route_gen:
                _log_app("route", f"stale reply dropped ({dt:.0f}ms): {text}")
                return
            if res.handled and res.source == "sandbox_confirm":
                _log_app("sandbox", f"requesting approval: {res.reply[:120]}")
                self.runner_events.put(RunnerEvent("sandbox_confirm", res.reply, res.source))
            elif res.handled and res.source == "voice_id_enroll":
                _log_app("voice_id", "starting enrollment from natural language")
                self.runner_events.put(RunnerEvent("enroll_voice_req", "", ""))
            elif res.handled:
                _log_app("route", f"[{res.source}] ({dt:.0f}ms) {res.reply}")
                self.runner_events.put(RunnerEvent("local_reply", res.reply, res.source))
            else:
                _log_app("route", f"[dispatch_gui] ({dt:.0f}ms) {text}")
                prompt = res.rewritten_prompt or text
                self.runner_events.put(RunnerEvent("dispatch_gui", prompt, text))

        threading.Thread(target=_route_job, daemon=True).start()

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
        if self.runner.continuous_voice:
            self.runner.stop_listening()
            self._state = "idle"
            self._detail = "Mic off"
            self._refresh_ui()
            return
        if self._state == "listening":
            self._route_gen += 1
            self.runner.cancel_current_task()
            self._state = "idle"
            self._detail = "Mic off"
            self._refresh_ui()
            return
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
        self._route_gen += 1
        self._clear_confirm_ui()
        self.speaker.stop_speaking()
        self.overlay.clear_ink()
        self.runner.cancel_current_task()
        self._state = "listening" if self.runner.continuous_voice else "idle"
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

    def _clear_confirm_ui(self) -> None:
        if self._confirm_pending:
            self._confirm_pending = False
            self.tray.set_confirm_hotkeys(False)
        self._pending_confirm_text = ""
        self._pending_sandbox = None
        self.overlay.hide_confirm()
        self.popup.hide_confirmation()

    def _on_confirm(self, approve: bool) -> None:
        sb = self._pending_sandbox
        self._clear_confirm_ui()
        if sb is not None:
            if approve:
                self._exec_sandbox_async(sb["kind"], sb["code"])
            else:
                self._state = "listening" if self.runner.continuous_voice else "idle"
                self._detail = f"Denied {sb['kind']}"
                _log_app("sandbox", f"denied {sb['kind']}: {sb['code'][:80]}")
                self._refresh_ui()
            return
        self.runner.send_confirmation(approve)

    def _on_always_confirm(self) -> None:
        sb = self._pending_sandbox
        pat_source = self._pending_confirm_text
        if pat_source:
            pat = self.memory.always_allow(pat_source)
            if pat:
                _log_app("confirm", f"saved always-allow rule: {pat}")
                self.popup.add_history(f"Always allowed: {pat}")
        if sb is not None:
            self._clear_confirm_ui()
            self._exec_sandbox_async(sb["kind"], sb["code"])
            return
        self._on_confirm(True)

    def _exec_sandbox_async(self, kind: str, code: str) -> None:
        self._state = "thinking"
        self._detail = f"Running {kind}..."
        self._refresh_ui()

        def _job() -> None:
            if kind == "tab_close":
                from browser_tabs import close_tab

                info = json.loads(code)
                summary = close_tab(str(info.get("target") or "others"), str(info.get("browser") or ""))
                _log_app("tab", summary)
                self.runner_events.put(RunnerEvent("local_reply", summary, "tab"))
                return
            from sandbox import run_python_sandbox, run_shell_sandbox

            res = run_python_sandbox(code) if kind == "python" else run_shell_sandbox(code)
            summary = res.spoken_summary()
            _log_app("sandbox", f"{kind} ok={res.ok} ({res.elapsed_ms}ms): {summary[:140]}")
            self.runner_events.put(RunnerEvent("local_reply", summary, f"sandbox:{kind}"))

        threading.Thread(target=_job, daemon=True).start()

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

    def _toggle_orb(self) -> None:
        compact = not bool(self._prefs.get("compact_orb", True))
        self._prefs["compact_orb"] = compact
        save_ui_prefs(self._prefs)
        if compact:
            self.orb.show()
            self.popup.hide()
            self._detail = "Compact orb mode: ON"
        else:
            self.orb.hide()
            self.popup.show(focus_input=False)
            self._detail = "Compact orb mode: OFF"
        self.overlay.top_anchor_y = self.orb.bottom_anchor_y()
        self._refresh_ui()

    def _toggle_draw(self) -> None:
        on = self.overlay.toggle_enabled()
        self._prefs["show_drawings"] = on
        save_ui_prefs(self._prefs)
        self._detail = "Screen drawings: ON" if on else "Screen drawings: OFF"
        self._refresh_ui()

    def _toggle_ripple(self) -> None:
        on = self.ripple.toggle()
        self._prefs["show_ripple"] = on
        save_ui_prefs(self._prefs)
        self._detail = "Click ripple: ON" if on else "Click ripple: OFF"
        self._refresh_ui()

    def _toggle_ghost(self) -> None:
        on = self.ghost_cursor.toggle()
        self._prefs["show_ghost_cursor"] = on
        save_ui_prefs(self._prefs)
        self._detail = "AI Ghost Cursor: ON" if on else "AI Ghost Cursor: OFF"
        self._refresh_ui()

    def _toggle_wake(self) -> None:
        on = not bool(self._prefs.get("wake_word", False))
        self._prefs["wake_word"] = on
        if on:
            self._prefs["acoustic_wake_model"] = "off"
        save_ui_prefs(self._prefs)
        self._detail = 'Legacy Whisper wake "Hey Nandi": ON' if on else 'Legacy Whisper wake "Hey Nandi": OFF'
        _log_app("wake", self._detail)
        if on:
            self._state = "listening"
            self.runner.start_voice_loop()
        self._refresh_ui()

    def _set_acoustic_wake(self, model_key: str) -> None:
        if model_key != "off" and not acoustic_wake_available(model_key):
            msg = f"Acoustic wake model missing: {model_key}"
            _log_app("error", msg)
            self._detail = msg
            self._refresh_ui()
            return
        self._prefs["acoustic_wake_model"] = model_key
        if model_key != "off":
            self._prefs["wake_word"] = False
        save_ui_prefs(self._prefs)
        if model_key == "off":
            self._detail = "Acoustic wake word: OFF"
            _log_app("wake", self._detail)
            if self.runner.continuous_voice:
                self.runner.stop_listening()
                self._state = "idle"
        else:
            lbl = wake_label(model_key)
            self._detail = f'Acoustic wake standby: "{lbl}"'
            _log_app("wake", self._detail)
            self._state = "standby"
            self.runner.start_voice_loop()
        self._refresh_ui()

    def _toggle_voice_id(self) -> None:
        on = not bool(self._prefs.get("voice_id_enabled", True))
        self._prefs["voice_id_enabled"] = on
        save_ui_prefs(self._prefs)
        if on and not has_voiceprint():
            self._detail = "Voice ID: ON (enroll your voice from tray menu)"
        else:
            self._detail = "Voice ID: ON (only answer me)" if on else "Voice ID: OFF"
        _log_app("voice_id", self._detail)
        self._refresh_ui()

    def _enroll_voice_async(self) -> None:
        if not voice_id_available():
            msg = "Voice ID model missing (voxceleb_resnet34_LM.onnx)."
            _log_app("error", msg)
            self.runner_events.put(RunnerEvent("error", msg))
            return

        resume_mic = self.runner.continuous_voice
        if resume_mic:
            self.runner.stop_listening()

        self._state = "listening"
        self._detail = "Voice ID enrollment: speak 3 phrases..."
        self._refresh_ui()

        def _job() -> None:
            try:
                vid = VoiceID()

                def _prompt(msg: str) -> None:
                    _log_app("voice_id", msg)
                    self.runner_events.put(RunnerEvent("detail", msg))
                    self.runner_events.put(RunnerEvent("voice_caption", msg))

                vp_path = vid.enroll_from_mic(on_prompt=_prompt, clip_seconds=3.2)
                self._prefs["voice_id_enabled"] = True
                save_ui_prefs(self._prefs)
                done_msg = "Voice ID enrolled! I will now verify your voice on commands."
                _log_app("voice_id", f"saved voiceprint: {vp_path}")
                self.runner_events.put(RunnerEvent("local_reply", done_msg, "voice_id"))
            except Exception as exc:
                _log_app("error", f"Voice ID enrollment failed: {exc}")
                self.runner_events.put(RunnerEvent("error", f"Voice ID enrollment failed: {exc}"))
            finally:
                if resume_mic:
                    self.runner.start_voice_loop()

        threading.Thread(target=_job, daemon=True).start()

    def _forget_voice(self) -> None:
        removed = forget_voice()
        msg = "Voiceprint deleted." if removed else "No saved voiceprint to delete."
        _log_app("voice_id", msg)
        self._detail = msg
        self._refresh_ui()

    def _edit_providers_config(self) -> None:
        p = ensure_providers_config()
        os.startfile(str(p))

    def _toggle_router(self) -> None:
        on = self.router.toggle()
        self._prefs["smart_router"] = on
        save_ui_prefs(self._prefs)
        self._detail = "Smart local router: ON" if on else "Smart local router: OFF"
        self._refresh_ui()

    def _toggle_kokoro(self) -> None:
        new_engine = "sapi" if self.speaker.engine_pref == "kokoro" else "kokoro"
        self.speaker.set_engine(new_engine)
        self._prefs["tts_engine"] = new_engine
        save_ui_prefs(self._prefs)
        if new_engine == "kokoro" and not kokoro_available():
            self._detail = "Kokoro model missing — using Windows SAPI"
        elif new_engine == "kokoro":
            self._detail = "TTS: Kokoro neural (CUDA GPU)"
        else:
            self._detail = "TTS: Windows SAPI"
        self._refresh_ui()

    def _run_learning_async(self) -> None:
        def _job() -> None:
            try:
                from learning import format_spoken_summary, report_path, run_learning_cycle

                state = run_learning_cycle(skills_dir=self.skills.directory)
                summary = format_spoken_summary(state)
                _log_app("learning", summary)
                self.runner_events.put(RunnerEvent("local_reply", summary, "learning"))
                rp = report_path()
                if rp.exists():
                    os.startfile(str(rp))
            except Exception as exc:
                _log_app("error", f"Learning cycle failed: {exc}")
                self.runner_events.put(RunnerEvent("error", f"Learning failed: {exc}"))

        threading.Thread(target=_job, daemon=True).start()

    def _open_research_folder(self) -> None:
        from research import research_dir

        d = research_dir()
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))

    def _open_skills_folder(self) -> None:
        d = skills_dir()
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))

    def _edit_mcp_config(self) -> None:
        p = mcp_config_path()
        self.mcp.ensure_template()
        os.startfile(str(p))

    def _clear_approvals(self) -> None:
        removed = self.memory.clear_approvals()
        self._detail = f"Cleared {removed} always-allow rule(s)"
        self._refresh_ui()

    def _open_app_log(self) -> None:
        if not _APP_LOG.exists():
            _log_app("info", "App log created")
        os.startfile(str(_APP_LOG))

    def _open_worker_log(self) -> None:
        log_path = ENV_APP_DIR / "worker.log"
        if log_path.exists():
            os.startfile(str(log_path))

    def _open_runs_folder(self) -> None:
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(RUNS_DIR))

    def _quit(self) -> None:
        self._clear_confirm_ui()
        self.mcp.close()
        self.ghost_cursor.close()
        self.orb.close()
        self.overlay.close()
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
            elif action == "toggle_orb":
                self._toggle_orb()
            elif action == "toggle_draw":
                self._toggle_draw()
            elif action == "toggle_ripple":
                self._toggle_ripple()
            elif action == "toggle_ghost":
                self._toggle_ghost()
            elif action == "toggle_wake":
                self._toggle_wake()
            elif action == "set_acoustic_wake":
                self._set_acoustic_wake(arg)
            elif action == "toggle_voice_id":
                self._toggle_voice_id()
            elif action == "enroll_voice":
                self._enroll_voice_async()
            elif action == "forget_voice":
                self._forget_voice()
            elif action == "edit_providers":
                self._edit_providers_config()
            elif action == "toggle_router":
                self._toggle_router()
            elif action == "toggle_kokoro":
                self._toggle_kokoro()
            elif action == "reload_skills_mcp":
                self._reload_skills_mcp_async(notify=True)
            elif action == "run_learning":
                self._run_learning_async()
            elif action == "open_research":
                self._open_research_folder()
            elif action == "open_skills":
                self._open_skills_folder()
            elif action == "edit_mcp":
                self._edit_mcp_config()
            elif action == "clear_approvals":
                self._clear_approvals()
            elif action == "confirm_hotkey":
                if self._confirm_pending:
                    if arg == "always":
                        self._on_always_confirm()
                    else:
                        self._on_confirm(arg == "allow")
            elif action == "open_log":
                self._open_worker_log()
            elif action == "open_app_log":
                self._open_app_log()
            elif action == "open_runs":
                self._open_runs_folder()
            elif action == "quit":
                self._quit()
                return

        while not self.runner_events.empty():
            ev = self.runner_events.get_nowait()
            if ev.kind == "ready":
                self._detail = "Ready (PTT: Ctrl+Alt+P • Mic: Ctrl+Alt+M)"
                ac_m = str(self._prefs.get("acoustic_wake_model", "off"))
                if self._start_listening or self._prefs.get("wake_word", False) or ac_m != "off":
                    self._start_listening = False
                    if not self.runner.continuous_voice:
                        self.runner.start_voice_loop()
                        if ac_m != "off":
                            self._state = "standby"
                            self._detail = f'Acoustic wake standby: "{wake_label(ac_m)}"'
                        else:
                            self._state = "listening"
                            self._detail = 'Listening for "Hey Nandi"...'
            elif ev.kind == "state":
                # Do NOT dismiss an active confirmation dialog when the planner streams its
                # next command in the same turn (e.g. `press ctrl+w` followed by `done "..."`).
                if self._confirm_pending and ev.text in ("acting", "thinking"):
                    continue
                if self._confirm_pending and ev.text in ("idle", "listening"):
                    self._clear_confirm_ui()
                self._state = ev.text
                if ev.extra:
                    self._detail = ev.extra
                    if (ev.text == "listening" and "Hey Nandi" in ev.extra) or (ev.text == "standby" and "Wake standby:" in ev.extra):
                        self.runner._continuous_voice = True
                if ev.text == "acting" and ev.extra:
                    self.ghost_cursor.show_for_command(ev.extra)
                    self.ripple.show_for_command(ev.extra)
                    self.popup.add_history(f"→ {ev.extra}")
            elif ev.kind == "heard":
                self._last_user_text = ev.text
                self._detail = f'Heard: "{ev.text}"'
                self.popup.add_history(f'Heard: "{ev.text}"')
                _log_app("heard", ev.text)
            elif ev.kind == "say":
                self._detail = ev.text
                _log_app("say", f"({self.speaker.active_engine}) {ev.text}")
                self.overlay.top_anchor_y = self.orb.bottom_anchor_y()
                self.overlay.show_caption(ev.text)
                self.speaker.say(ev.text)
            elif ev.kind == "ink":
                try:
                    payload = json.loads(ev.text)
                    if isinstance(payload, dict):
                        self.overlay.draw(payload)
                except Exception:
                    pass
            elif ev.kind == "detail":
                self._detail = ev.text
                if ev.text.startswith("Live act: "):
                    self.ghost_cursor.show_for_command(ev.text)
                    self.ripple.show_for_command(ev.text)
                    self.popup.add_history(ev.text.removeprefix("Live act: "))
                elif ev.text.startswith(("Wake ignored:", "Voice ID rejected:", "Voice ID ok")):
                    _log_app("filter", ev.text)
                    self.popup.add_history(ev.text)
                elif ev.text.startswith(("Wake matched:", "Acoustic wake", "Wake mic", "Wake near-miss", "Wake unsure", "Wake callback")):
                    _log_app("wake", ev.text)
                    self.popup.add_history(ev.text)
            elif ev.kind == "voice_caption":
                self.overlay.top_anchor_y = self.orb.bottom_anchor_y()
                self.overlay.show_caption(ev.text)
                self.popup.add_history(ev.text)
            elif ev.kind == "enroll_voice_req":
                self._enroll_voice_async()
            elif ev.kind == "local_reply":
                self._state = "listening" if self.runner.continuous_voice else "idle"
                src = ev.extra or "local"
                self._detail = ev.text
                self.popup.add_history(f"[{src}] {ev.text}")
                self.overlay.top_anchor_y = self.orb.bottom_anchor_y()
                self.overlay.show_caption(ev.text)
                self.speaker.say(ev.text)
            elif ev.kind == "dispatch_gui":
                self._state = "thinking"
                self._detail = f"Running: {ev.extra or ev.text}"
                self.runner.run_text(ev.text)
            elif ev.kind == "sandbox_confirm":
                try:
                    info = json.loads(ev.text)
                except Exception:
                    continue
                kind = str(info.get("kind") or "shell")
                code = str(info.get("code") or "")
                prompt = str(info.get("prompt") or f"[confirm] {kind}: {code[:80]}")
                auto_ok, pat = self.memory.is_auto_allowed(prompt)
                if self.runner.mode == "dry_run":
                    msg = f"[DRY-RUN] Would run {kind}: {code[:80]}"
                    _log_app("sandbox", msg)
                    self.popup.add_history(msg)
                    self.overlay.show_caption(msg)
                    self.speaker.say(msg)
                    continue
                if auto_ok or (self.runner.mode == "live_noconfirm" and bool(info.get("read_only"))):
                    _log_app("sandbox", f"auto-run {kind} ({'rule:' + pat if auto_ok else 'read-only'})")
                    self._exec_sandbox_async(kind, code)
                    continue
                _log_app("confirm", prompt)
                self._state = "confirm"
                self._detail = "Approve sandbox run (Alt+Y / Alt+A / Alt+N)"
                self._confirm_pending = True
                self._pending_confirm_text = prompt
                self._pending_sandbox = {"kind": kind, "code": code}
                self.tray.set_confirm_hotkeys(True)
                self.overlay.top_anchor_y = self.orb.bottom_anchor_y()
                self.overlay.show_confirm(prompt, None, self._on_confirm, on_always=self._on_always_confirm)
                self.popup.add_history(prompt)
                if not self._prefs.get("compact_orb", True):
                    self.popup.show_confirmation(prompt, pop_open=True)
                self.speaker.say("Confirmation needed.")
            elif ev.kind == "confirm":
                auto_ok, pat = self.memory.is_auto_allowed(ev.text)
                if auto_ok:
                    _log_app("confirm", f"auto-allowed: {pat}")
                    self.popup.add_history(f"✓ Auto-allowed: {pat}")
                    self.runner.send_confirmation(True)
                    continue
                _log_app("confirm", ev.text)
                self._state = "confirm"
                self._detail = "Waiting for confirmation (Alt+Y / Alt+A / Alt+N)"
                self._confirm_pending = True
                self._pending_confirm_text = ev.text
                self.tray.set_confirm_hotkeys(True)
                self.overlay.top_anchor_y = self.orb.bottom_anchor_y()
                target_xy = parse_confirm_target(ev.extra, ev.text)
                self.overlay.show_confirm(ev.text, target_xy, self._on_confirm, on_always=self._on_always_confirm)
                self.popup.add_history(ev.text)
                if not self._prefs.get("compact_orb", True):
                    self.popup.show_confirmation(ev.text, pop_open=True)
                else:
                    self.popup.show_confirmation(ev.text, pop_open=False)
                self.speaker.say("Confirmation needed.")
            elif ev.kind == "finished":
                self._clear_confirm_ui()
                self._state = "listening" if self.runner.continuous_voice else "idle"
                self._detail = f"Done: {ev.text}"
                _log_app("finished", ev.text)
                self.popup.add_history(f"✓ {ev.text}")
                # Mirror voice/GUI completions into text router's short-term context
                if self._last_user_text:
                    self.router.context.record_exchange(self._last_user_text, ev.text, source="worker")
            elif ev.kind == "error":
                self._clear_confirm_ui()
                self._state = "error"
                self._detail = ev.text
                _log_app("error", ev.text)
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
