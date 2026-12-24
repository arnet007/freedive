"""Persistent Freefall voice & task worker (keeps whisper:turbo hot in RAM)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from freefall import __version__
from freefall.act.backend import make_input_backend
from freefall.act.executor import Executor
from freefall.act.focus import make_front_app
from freefall.act.interrupt import UserInputMonitor
from freefall.audio import VoicePipeline, make_stt, mic_chunks
from freefall.audio.early import early_enabled
from freefall.audio.local_speech import is_local, problem as local_problem
from freefall.audio.stt import missing_key
from freefall.audio.voice import TranscriptionFailed, VoiceDecisionFailed
from freefall.brain import Brain, BrainConfig
from freefall.capture.backends import make_backend
from freefall.capture.capturer import Capturer
from freefall.capture.displays import cursor_position, pick_display
from freefall.capture.gate import ChangeGate
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import describe_command
from freefall.config import CONFIG_PATHS, DEFAULT_KEY_ENVS, Config, load_config, split_spec
from freefall.decide import get_decider
from freefall.providers import get_provider
from freefall.providers._http import aclose_all
from freefall.safety import KillSwitch, SafetyGate
from freefall.tasks import TaskStore
from freefall.telemetry import Telemetry

_TRAY_DIR = Path(__file__).resolve().parent
if str(_TRAY_DIR) not in sys.path:
    sys.path.insert(0, str(_TRAY_DIR))

from acoustic_wake import acoustic_wake_available, wait_for_wake_word, wake_label  # noqa: E402
from memory_store import MemoryStore  # noqa: E402
from orb import load_ui_prefs  # noqa: E402
from router import SmartRouter  # noqa: E402
from skills_mcp import MCPManager, SkillRegistry  # noqa: E402
from voice_id import VoiceID  # noqa: E402
from wake_word import is_wake_only, match_wake_word  # noqa: E402

_RE_CMD = re.compile(r"cmd\s+\d+\.\d+\s+(.+)$")
_RE_SAY = re.compile(r'^say:\s*"(.*)"\s*$')
_RE_ANSWER = re.compile(r'^answer\s+"(.*)"\s*$')
_RE_TURN = re.compile(r"turn\s+(\d+):")


def emit(kind: str, text: str = "", extra: str = "") -> None:
    payload = json.dumps({"kind": kind, "text": text, "extra": extra}, ensure_ascii=False) + "\n"
    if kind != "log":
        sys.stderr.write(f"[{kind}] {text} {extra}".rstrip() + "\n")
        sys.stderr.flush()
    if _CTRL_WRITER is not None:
        _CTRL_WRITER.write(payload.encode("utf-8"))
    else:
        sys.stdout.write(payload)
        sys.stdout.flush()


_CTRL_WRITER: asyncio.StreamWriter | None = None


class PersistentWorker:
    def __init__(self) -> None:
        self.cfg: Config = load_config()
        self._cfg_mtime = self._config_mtime()
        self._stt_spec = ""
        self._stt = None
        self._provider_spec = ""
        self._provider = None
        self._decider_spec = ""
        self._decider = None
        self._backend = None
        self._display = None

        self.cmd_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.active_task: asyncio.Task | None = None
        self.active_killswitch: KillSwitch | None = None
        self.confirm_future: asyncio.Future[bool] | None = None
        self.waiting_confirm = False
        self._confirm_grace_until = 0.0
        self.live_stop_event: asyncio.Event | None = None
        self._last_live_error: str | None = None

        self.continuous = False
        self.mode = "live_noconfirm"
        self._memory = MemoryStore()
        self._skills = SkillRegistry()
        self._mcp = MCPManager()
        with contextlib.suppress(Exception):
            self._mcp.reload()
        self._router = SmartRouter(self._memory, self._skills, self._mcp, enabled=True)
        self._voice_id = VoiceID()
        self._wake_active_until = 0.0
        self._wake_stop_event: threading.Event | None = None

    @staticmethod
    def _config_mtime() -> float:
        p = CONFIG_PATHS[0]
        try:
            return p.stat().st_mtime if p.exists() else 0.0
        except OSError:
            return 0.0

    def _ensure_resources(self, *, need_stt: bool = True) -> None:
        mtime = self._config_mtime()
        if mtime != self._cfg_mtime:
            self.cfg = load_config()
            self._cfg_mtime = mtime

        if self._provider is None or self._provider_spec != self.cfg.provider:
            self._provider = get_provider(self.cfg.provider, self.cfg)
            self._provider_spec = self.cfg.provider

        dec_spec = self.cfg.decider
        if not self._has_vendor_key(dec_spec):
            dec_spec = "local"
        if self._decider is None or self._decider_spec != dec_spec:
            self._decider = get_decider(dec_spec, self.cfg)
            self._decider_spec = dec_spec

        if self._display is None or self._backend is None:
            self._display = pick_display(self.cfg.display)
            self._backend = make_backend("auto", self.cfg.exclude_bundle_ids)

        if need_stt and (self._stt is None or self._stt_spec != self.cfg.stt):
            if is_local(self.cfg.stt):
                why = local_problem(self.cfg.stt)
                if why:
                    raise RuntimeError(why)
            stt = make_stt(self.cfg.stt, self.cfg)
            if missing_key(stt):
                vendor = split_spec(stt.name)[0]
                envs = ", ".join(DEFAULT_KEY_ENVS.get(vendor, [vendor]))
                raise RuntimeError(f"Missing key for STT {stt.name} ({envs})")
            self._stt = stt
            self._stt_spec = self.cfg.stt

    def _has_vendor_key(self, spec: str) -> bool:
        vendor, rest = split_spec(spec)
        if vendor == "structured":
            vendor, _ = split_spec(rest)
        if vendor == "gemini-decision":
            vendor = "gemini"
        if vendor in {"local", "fake", "ollama", "lmstudio", "vllm", "openai-compatible"}:
            return True
        return bool(self.cfg.api_key(vendor))

    async def warm_stt(self) -> None:
        self._ensure_resources(need_stt=True)
        if self._stt is not None and hasattr(self._stt, "warm"):
            emit("state", "idle", f"Warming {self._stt_spec}...")
            await self._stt.warm()

    def _cancel_active(self) -> None:
        if self._wake_stop_event is not None:
            self._wake_stop_event.set()
        if self.live_stop_event is not None:
            self.live_stop_event.set()
        if self.confirm_future is not None and not self.confirm_future.done():
            self.confirm_future.set_result(False)
        if self.active_killswitch is not None:
            self.active_killswitch.trigger("cancelled by user")
        if self.active_task is not None and not self.active_task.done():
            self.active_task.cancel()

    async def _run_live_realtime_session(self, mode: str) -> None:
        from live_bridge import run_live_realtime

        self._ensure_resources(need_stt=False)
        self._last_live_error = None
        stop_ev = asyncio.Event()
        self.live_stop_event = stop_ev
        loop = asyncio.get_running_loop()

        def ask_live_confirm(summary: str, extra: str = "") -> asyncio.Future[bool]:
            fut: asyncio.Future[bool] = loop.create_future()
            self.confirm_future = fut
            self.waiting_confirm = True
            emit("confirm", summary, extra)
            return fut

        try:
            err = await run_live_realtime(
                self.cfg,
                mode=mode,
                emit_cb=emit,
                confirm_cb=ask_live_confirm,
                stop_event=stop_ev,
            )
            if err:
                self._last_live_error = err
        finally:
            self.waiting_confirm = False
            self.confirm_future = None
            self.live_stop_event = None

    async def _listen_one_utterance(self, brain: Brain) -> str | None:
        assert self._stt is not None
        import numpy as np

        prefs0 = load_ui_prefs()
        ac_model = str(prefs0.get("acoustic_wake_model") or "off")
        acoustic_triggered = False
        if self.continuous and ac_model != "off" and acoustic_wake_available(ac_model):
            stop_ev = threading.Event()
            self._wake_stop_event = stop_ev
            label = wake_label(ac_model)
            emit("state", "standby", f'Wake standby: "{label}"')
            try:
                if ac_model == "nandi_grammar":
                    from nandi_wake import wait_for_nandi_grammar

                    g_res = await asyncio.to_thread(
                        wait_for_nandi_grammar,
                        stop_event=stop_ev,
                        on_unsure=lambda s: emit("detail", f"Wake unsure: {s}"),
                    )
                    if g_res is None:
                        return None
                    score, direct_cmd = g_res
                    emit("detail", f'Acoustic wake "{label}" (score={score:.2f})')
                    try:
                        import winsound

                        winsound.Beep(660, 50)
                        winsound.Beep(880, 70)
                    except Exception:
                        pass
                    if direct_cmd:
                        emit("heard", direct_cmd)
                        return direct_cmd
                    acoustic_triggered = True
                else:
                    score = await asyncio.to_thread(
                        wait_for_wake_word,
                        ac_model,
                        stop_event=stop_ev,
                        threshold=float(prefs0.get("acoustic_wake_threshold", 0.42)),
                        gain=float(prefs0.get("acoustic_wake_gain", 3.0)),
                        on_debug=lambda s: emit("detail", s),
                    )
                    if score is None:
                        return None
                    acoustic_triggered = True
                    emit("detail", f'Acoustic wake "{label}" (score={score:.2f})')
                    try:
                        import winsound

                        winsound.Beep(660, 50)
                        winsound.Beep(880, 70)
                    except Exception:
                        pass
            except asyncio.CancelledError:
                stop_ev.set()
                raise
            finally:
                if self._wake_stop_event is stop_ev:
                    self._wake_stop_event = None

        first: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
        audio_ring: list[np.ndarray] = []
        audio_samples = 0
        max_samples = 16_000 * 4  # keep last 4s for Voice ID check

        def _capture_chunk(chunk):
            nonlocal audio_samples
            try:
                if isinstance(chunk, tuple) and len(chunk) == 2:
                    pcm, rate = chunk
                    raw = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
                    if raw.size and int(rate) != 16_000 and int(rate) > 0:
                        at = np.arange(int(raw.size * 16_000 / int(rate))) * (int(rate) / 16_000)
                        raw = np.interp(at, np.arange(raw.size), raw).astype(np.float32)
                    arr = raw
                else:
                    arr = np.asarray(chunk, dtype=np.float32).reshape(-1)
                if arr.size:
                    audio_ring.append(arr)
                    audio_samples += arr.size
                    while audio_samples > max_samples and len(audio_ring) > 1:
                        audio_samples -= audio_ring.pop(0).size
            except Exception:
                pass

        wake_mode = (not acoustic_triggered) and self.continuous and bool(load_ui_prefs().get("wake_word", False))
        wake_gate_db = float(load_ui_prefs().get("wake_vad_db", -36.0))

        def _is_hallucination(txt: str) -> bool:
            s = (txt or "").strip()
            if not s:
                return True
            # Repeated pattern hallucinations like "2-2-2-2-..." or "आप आप आप आप..."
            if re.search(r"(.{1,6})\1{5,}", s):
                return True
            words = s.lower().split()
            if len(words) >= 8 and len(set(words)) <= max(2, len(words) // 4):
                return True
            return False

        async def _tee_source(src):
            import math
            from collections import deque

            pre_roll: deque[bytes] = deque(maxlen=10)  # ~300ms pre-roll before gate opens
            gate_open_until = 0.0
            async for chunk in src:
                _capture_chunk(chunk)
                if wake_mode and isinstance(chunk, tuple) and len(chunk) == 2:
                    pcm, rate = chunk
                    raw = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16)
                    if raw.size:
                        rms = float(np.sqrt(np.mean(raw.astype(np.float32) ** 2))) / 32768.0
                        db = 20.0 * math.log10(rms) if rms > 1e-6 else -120.0
                    else:
                        db = -120.0
                    now = time.monotonic()
                    if db >= wake_gate_db:
                        if now > gate_open_until and pre_roll:
                            # Flush pre-roll chunks so start of "Hey Nandi" isn't clipped
                            for pr in pre_roll:
                                yield (pr, rate)
                            pre_roll.clear()
                        gate_open_until = now + 0.70  # 700ms hangover keeps soft syllables intact
                        yield chunk
                    elif now <= gate_open_until:
                        yield chunk
                    else:
                        pre_roll.append(pcm)
                        yield (b"\x00" * len(pcm), rate)
                    continue
                yield chunk

        def _check_speaker() -> bool:
            prefs = load_ui_prefs()
            if not prefs.get("voice_id_enabled", True) or not audio_ring:
                return True
            try:
                wav = np.concatenate(audio_ring)
                ok, score = self._voice_id.verify(wav)
                if not ok:
                    emit("detail", f"Voice ID rejected (score={score:.2f})")
                else:
                    emit("detail", f"Voice ID ok (score={score:.2f})")
                return ok
            except Exception:
                return True

        wake_only_text = ""
        wake_only_at = 0.0
        last_wake_ignored = ""
        last_wake_matched = ""
        last_wake_matched_at = 0.0

        def _apply_wake_filter(text: str) -> str | None:
            nonlocal wake_only_text, wake_only_at, last_wake_ignored, last_wake_matched, last_wake_matched_at
            prefs = load_ui_prefs()
            # Wake word gates continuous mic only (explicit PTT/mic-click always listens directly)
            if not (self.continuous and prefs.get("wake_word", False)):
                return text
            norm = text.strip().lower()
            now = time.monotonic()
            matched, rest = match_wake_word(text)
            if matched:
                if is_wake_only(rest):
                    if norm != wake_only_text or (now - wake_only_at) > 2.0:
                        wake_only_text = norm
                        wake_only_at = now
                        self._wake_active_until = now + 22.0
                        emit("detail", f"Wake matched: {text[:48]}")
                        emit("say", "Yes?")
                    return None
                self._wake_active_until = 0.0
                wake_only_text = ""
                if norm != last_wake_matched or (now - last_wake_matched_at) > 2.0:
                    last_wake_matched = norm
                    last_wake_matched_at = now
                    emit("detail", f"Wake matched: {text[:48]}")
                return rest
            # Only suppress the duplicate on_final() of the exact wake-only utterance, never the follow-up command
            if wake_only_text and norm == wake_only_text and (now - wake_only_at) <= 2.0:
                return None
            if now < self._wake_active_until:
                self._wake_active_until = 0.0
                wake_only_text = ""
                return text
            if norm != last_wake_ignored and not _is_hallucination(text):
                last_wake_ignored = norm
                emit("detail", f"Wake ignored: {text[:48]}")
            return None

        def _maybe_voice_confirm(text: str) -> bool:
            if not self.waiting_confirm or self.confirm_future is None or self.confirm_future.done():
                return False
            low = (text or "").strip().lower()
            if re.match(r"^(?:yes|yeah|yep|allow|approve|confirm|go ahead|okay|ok|do it)\b", low):
                self.confirm_future.set_result(True)
                emit("state", "acting", "Voice approved")
                return True
            if re.match(r"^(?:no|nope|deny|don't|do not|cancel|stop|abort|reject)\b", low):
                self.confirm_future.set_result(False)
                emit("state", "idle", "Voice denied")
                return True
            return False

        def on_intent(text: str) -> None:
            if _is_hallucination(text):
                return
            if not wake_mode:
                emit("heard", text)
            if _maybe_voice_confirm(text):
                return
            filtered = _apply_wake_filter(text)
            if not filtered:
                return
            if not _check_speaker():
                return
            if wake_mode:
                emit("heard", filtered)
            brain.task_from_partial = True
            if not first.done():
                first.set_result(filtered)

        def on_final(text: str) -> None:
            if _is_hallucination(text):
                return
            if not wake_mode:
                emit("heard", text)
            if _maybe_voice_confirm(text):
                return
            filtered = _apply_wake_filter(text)
            if not filtered:
                return
            if not _check_speaker():
                return
            brain.add_utterance(filtered)

        pipe = VoicePipeline(
            self._stt,
            # Skip cloud addressed_to_agent when wake word (acoustic or Whisper) already gated the turn
            None if (wake_mode or acoustic_triggered) else self._decider,
            partial_every_s=self.cfg.partial_every_s,
            on_intent=on_intent,
            on_final=on_final,
            early=early_enabled(self.cfg),
        )
        source = _tee_source(mic_chunks())
        if wake_mode:
            emit("state", "listening", 'Listening for "Hey Nandi"...')
        else:
            emit("state", "listening", f"Listening ({self._stt.name})...")

        async def run_pipe() -> None:
            try:
                async with contextlib.aclosing(source):
                    await pipe.run(source)
            except asyncio.CancelledError:
                if not first.done():
                    first.cancel()
                raise
            except Exception as exc:
                if not first.done():
                    first.set_exception(exc)
            else:
                if not first.done():
                    if pipe.stt_failures:
                        first.set_exception(TranscriptionFailed(", ".join(dict.fromkeys(pipe.stt_failures))))
                    elif pipe.had_final_decision_failure:
                        first.set_exception(VoiceDecisionFailed())
                    else:
                        first.set_result(None)

        worker = asyncio.create_task(run_pipe())
        brain._voice_task = worker  # type: ignore[attr-defined]
        try:
            return await first
        except asyncio.CancelledError:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            raise

    async def _run_single(self, *, text_prompt: str | None, mode: str) -> None:
        need_stt = text_prompt is None
        self._ensure_resources(need_stt=need_stt)
        assert self._provider is not None and self._decider is not None
        assert self._display is not None and self._backend is not None

        live = mode in ("live_noconfirm", "live_confirm")
        confirmations = self.cfg.confirmations and mode != "live_noconfirm"

        clock = SessionClock()
        runs_dir = (
            Path(self.cfg.runs_dir)
            if self.cfg.runs_dir
            else Path(__file__).resolve().parent.parent / "freefall-cli" / "runs"
        )
        runs_dir.mkdir(parents=True, exist_ok=True)
        tele = Telemetry(str(runs_dir), clock)

        def out(msg: str) -> None:
            stripped = msg.strip()
            if not stripped:
                return
            emit("log", stripped)
            if m := _RE_TURN.search(stripped):
                emit("state", "thinking", f"Turn {m.group(1)}...")
            elif m := _RE_CMD.search(stripped):
                cmd_text = m.group(1)
                emit("state", "acting", cmd_text)
                if ans := _RE_ANSWER.match(cmd_text):
                    emit("say", ans.group(1))
            elif m := _RE_SAY.search(stripped):
                emit("say", m.group(1))

        killswitch = KillSwitch()
        self.active_killswitch = killswitch
        executor = Executor(make_input_backend(live), clock, killswitch, live=live)
        loop = asyncio.get_running_loop()

        ring = FrameRing(self.cfg.ring_size)
        capturer = Capturer(
            self._backend,
            self._display,
            clock,
            ring,
            fps=self.cfg.fps,
            max_edge=self.cfg.max_edge,
            jpeg_quality=self.cfg.jpeg_quality,
            gate=ChangeGate(self.cfg.change_threshold, self.cfg.heartbeat_s),
            on_capture_lost=lambda: (killswitch.trigger("screen capture failed"), loop.call_soon_threadsafe(executor.release_all)),
        )

        async def ask_popup(cmd, verdict) -> bool:
            fut: asyncio.Future[bool] = loop.create_future()
            self.confirm_future = fut
            self.waiting_confirm = True
            args = getattr(cmd, "args", None) or {}
            extra = ""
            if isinstance(args, dict):
                if "x" in args and "y" in args:
                    extra = json.dumps({"x": args["x"], "y": args["y"]})
                elif "x1" in args and "y1" in args:
                    extra = json.dumps({"x": args["x1"], "y": args["y1"]})
            emit("confirm", f"[confirm] {describe_command(cmd)} ({verdict.reason}). Allow?", extra)
            try:
                return await asyncio.wait_for(fut, timeout=60.0)
            except asyncio.TimeoutError:
                return False
            finally:
                self.waiting_confirm = False
                self.confirm_future = None

        gate = SafetyGate(
            self._decider,
            threshold=self.cfg.risk_threshold,
            timeout_s=self.cfg.risk_timeout_s,
            mode=self.cfg.risk_check,
            confirm=ask_popup,
            live=live,
            confirmations=confirmations,
            fast_path=self.cfg.risk_fast_path,
        )
        tasks = TaskStore(Path(self.cfg.data_dir) / "tasks.sqlite", session=tele.session_id)

        try:
            from freefall.act.ax_win import element_chain as win_ax_chain  # Stage 4 hook if present
        except ImportError:
            win_ax_chain = None

        brain = Brain(
            provider=self._provider,
            decider=self._decider,
            ring=ring,
            executor=executor,
            gate=gate,
            clock=clock,
            telemetry=tele,
            tasks=tasks,
            killswitch=killswitch,
            printer=out,
            cursor=cursor_position,
            ax_chain=win_ax_chain if sys.platform == "win32" else None,
            front_app=make_front_app() if live else None,
            config=BrainConfig(
                max_turns=self.cfg.turns_for("drive" if live else "dry-run"),
                max_seconds=self.cfg.max_seconds,
                max_tokens=self.cfg.max_tokens,
                frames_per_turn=self.cfg.frames_per_turn,
                app_response_timeout_s=self.cfg.app_response_timeout_s,
                coordinate_space=self.cfg.coordinate_space,
                language=self.cfg.stt_language,
                dry_run=not live,
                show_events=True,
            ),
        )

        voice_task = None
        monitor = None
        try:
            task_text = text_prompt
            if task_text is None:
                task_text = await self._listen_one_utterance(brain)
                voice_task = getattr(brain, "_voice_task", None)
                if not task_text:
                    return
                # Route voice commands through memory / direct tools / local Ollama first
                self._router.enabled = bool(load_ui_prefs().get("smart_router", True))
                route = await asyncio.to_thread(self._router.try_handle, task_text)
                if route.handled and route.source == "sandbox_confirm":
                    emit("sandbox_confirm", route.reply, route.source)
                    return
                if route.handled:
                    emit("say", route.reply)
                    emit("finished", f"[{route.source}] {route.reply}")
                    return
                if route.rewritten_prompt:
                    task_text = route.rewritten_prompt

            def on_user_input(kind, keycode=None, at=None) -> None:
                if self.waiting_confirm:
                    return
                if kind == "mouse_move" and time.monotonic() < self._confirm_grace_until:
                    return
                loop.call_soon_threadsafe(brain.interrupt, f"user {kind}", keycode, time.monotonic() if at is None else at)

            executor.user_event_count = lambda: brain.takeovers
            monitor = UserInputMonitor(
                killswitch,
                on_user_input=on_user_input if live else None,
                on_kill=lambda: loop.call_soon_threadsafe(emit, "detail", "Stopped by Esc x2"),
            ).start()
            brain.user_idle = monitor.idle_for

            if monitor.error and live:
                emit("error", f"Input monitor unavailable: {monitor.error}")
                return

            capturer.start()
            emit("state", "thinking", task_text)
            request = tasks.add(task_text, activate=True)
            brain.note_task_id = request.id
            tele.event(
                "session",
                version=__version__,
                live=live,
                provider=self._provider.name,
                decider=self._decider_spec,
                config={k: v for k, v in self.cfg.public_dict().items() if k not in {"key_envs", "base_urls"}},
            )
            task_started_wall = time.time()
            result = await brain.run(task_text)
            if (rec := tasks.get(request.id)) and rec.status != "done":
                tasks.done(request.id)
            summary = result.summary or result.error or result.status
            self._router.context.record_exchange(task_text, summary, source=result.status)
            # Reliable Windows wallpaper post-hook: if the task asked to set a wallpaper
            # and a new image landed in Downloads during the run, apply it via Win32 SPI
            # so premature step_done right after saving never leaves the old wallpaper.
            if live and re.search(r"\bwallpaper|desktop\s+background\b", task_text, re.I):
                try:
                    dl = Path.home() / "Downloads"
                    exts = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
                    fresh = [
                        p
                        for p in dl.iterdir()
                        if p.is_file() and p.suffix.lower() in exts and p.stat().st_mtime >= task_started_wall - 1.5
                    ] if dl.exists() else []
                    if fresh:
                        newest = max(fresh, key=lambda p: p.stat().st_mtime)
                        from mcp_builtin import _tool_set_wallpaper

                        msg = _tool_set_wallpaper({"path": str(newest)})
                        emit("say", msg)
                        summary = f"{summary} ({msg})"
                except Exception as exc:
                    emit("detail", f"Wallpaper hook error: {exc}")
            emit("finished", f"{result.status}: {summary}")
        except asyncio.CancelledError:
            killswitch.trigger("cancelled")
            raise
        except Exception as exc:
            import traceback

            traceback.print_exc(file=sys.stderr)
            self.continuous = False
            emit("error", str(exc))
        finally:
            if "request" in locals() and (rec := tasks.get(request.id)) and rec.status != "done":
                tasks.done(request.id)
            executor.release_all()
            capturer.stop()
            if monitor is not None:
                monitor.stop()
            if voice_task is not None:
                voice_task.cancel()
                with contextlib.suppress(Exception):
                    await asyncio.gather(voice_task, return_exceptions=True)
            tasks.close()
            tele.close()
            if tele.path is not None:
                with contextlib.suppress(OSError):
                    if tele.path.exists() and tele.path.stat().st_size == 0:
                        tele.path.unlink()
            self.active_killswitch = None

    async def run_loop(self) -> None:
        try:
            await self.warm_stt()
            emit("ready", "Worker ready")
        except Exception as exc:
            emit("error", f"Startup failed: {exc}")

        while True:
            if self.continuous and (self.active_task is None or self.active_task.done()):
                # Only auto-start next voice listen when command queue is empty
                if self.cmd_queue.empty():
                    self.active_task = asyncio.create_task(self._run_single(text_prompt=None, mode=self.mode))
                    try:
                        await self._wait_active_or_cmd()
                    except asyncio.CancelledError:
                        pass
                    continue

            msg = await self.cmd_queue.get()
            cmd = msg.get("cmd")
            if cmd == "quit":
                self.continuous = False
                self._cancel_active()
                break
            elif cmd == "set_mode":
                self.mode = msg.get("mode", self.mode)
            elif cmd == "start_listen":
                self.mode = msg.get("mode", self.mode)
                self.continuous = True
                self._cancel_active()
            elif cmd == "start_live_realtime":
                self.mode = msg.get("mode", self.mode)
                self.continuous = False
                self._cancel_active()
                self.active_task = asyncio.create_task(self._run_live_realtime_session(self.mode))
                await self._wait_active_or_cmd()
                if self._last_live_error:
                    emit("error", self._last_live_error)
                    self._last_live_error = None
                else:
                    emit("state", "idle", "Live realtime ended")
            elif cmd == "ptt_once":
                self.mode = msg.get("mode", self.mode)
                self.continuous = False
                self._cancel_active()
                self.active_task = asyncio.create_task(self._run_single(text_prompt=None, mode=self.mode))
                await self._wait_active_or_cmd()
                p_after = load_ui_prefs()
                ac_after = str(p_after.get("acoustic_wake_model") or "off")
                if ac_after != "off" and acoustic_wake_available(ac_after):
                    self.continuous = True
                    emit("state", "standby", f'Wake standby: "{wake_label(ac_after)}"')
                elif p_after.get("wake_word", False):
                    self.continuous = True
                    emit("state", "listening", 'Listening for "Hey Nandi"...')
                else:
                    emit("state", "idle", "PTT finished")
            elif cmd == "stop_listen":
                self.continuous = False
                self._cancel_active()
                emit("state", "idle", "Stopped")
            elif cmd == "cancel":
                self._cancel_active()
                if not self.continuous:
                    emit("state", "idle", "Cancelled")
            elif cmd == "run_text":
                self.mode = msg.get("mode", self.mode)
                self._cancel_active()
                text = (msg.get("text") or "").strip()
                if text:
                    self.active_task = asyncio.create_task(self._run_single(text_prompt=text, mode=self.mode))
                    await self._wait_active_or_cmd()
                    if not self.continuous:
                        emit("state", "idle")
            elif cmd == "confirm":
                approve = bool(msg.get("approve"))
                if approve:
                    self._confirm_grace_until = time.monotonic() + 2.0
                if self.confirm_future is not None and not self.confirm_future.done():
                    self.confirm_future.set_result(approve)

        await aclose_all()

    async def _wait_active_or_cmd(self) -> None:
        """Wait for active_task while immediately processing control commands."""
        assert self.active_task is not None
        while not self.active_task.done():
            cmd_wait = asyncio.create_task(self.cmd_queue.get())
            done, _ = await asyncio.wait(
                {self.active_task, cmd_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cmd_wait in done:
                msg = cmd_wait.result()
                cmd = msg.get("cmd")
                if cmd == "confirm":
                    approve = bool(msg.get("approve"))
                    if approve:
                        self._confirm_grace_until = time.monotonic() + 2.0
                    if self.confirm_future is not None and not self.confirm_future.done():
                        self.confirm_future.set_result(approve)
                elif cmd == "set_mode":
                    self.mode = msg.get("mode", self.mode)
                else:
                    # Re-queue command and cancel active task cleanly
                    await self.cmd_queue.put(msg)
                    if cmd in ("quit", "stop_listen", "cancel", "run_text", "ptt_once", "start_listen", "start_live_realtime"):
                        self._cancel_active()
                        with contextlib.suppress(Exception, asyncio.CancelledError):
                            await self.active_task
                        return
            else:
                cmd_wait.cancel()
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await cmd_wait
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await self.active_task


def _stdin_reader(loop: asyncio.AbstractEventLoop, q: asyncio.Queue[dict[str, Any]]) -> None:
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            continue
        loop.call_soon_threadsafe(q.put_nowait, msg)
    loop.call_soon_threadsafe(q.put_nowait, {"cmd": "quit"})


async def _socket_reader(reader: asyncio.StreamReader, q: asyncio.Queue[dict[str, Any]]) -> None:
    while True:
        raw = await reader.readline()
        if not raw:
            break
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            continue
        try:
            msg = json.loads(text)
            await q.put(msg)
        except json.JSONDecodeError:
            pass
    await q.put({"cmd": "quit"})


async def _amain() -> None:
    global _CTRL_WRITER
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    worker = PersistentWorker()
    if port:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        _CTRL_WRITER = writer
        asyncio.create_task(_socket_reader(reader, worker.cmd_queue))
    else:
        loop = asyncio.get_running_loop()
        threading.Thread(target=_stdin_reader, args=(loop, worker.cmd_queue), daemon=True).start()
    try:
        await worker.run_loop()
    finally:
        if _CTRL_WRITER is not None:
            with contextlib.suppress(Exception):
                await _CTRL_WRITER.drain()
                _CTRL_WRITER.close()


if __name__ == "__main__":
    asyncio.run(_amain())
