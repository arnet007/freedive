"""Windows Live realtime voice + screen bridge using Freefall's LiveAgent."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import queue
import sys
import threading
import time
from typing import Callable

import sounddevice as sd

from freefall.act.ax_win import element_chain as win_ax_chain, foreground_elements as win_fg_elements
from freefall.act.backend import make_input_backend
from freefall.act.interrupt import UserInputMonitor
from freefall.act.mapping import Mapping
from freefall.capture.backends import make_backend
from freefall.capture.capturer import Capturer
from freefall.capture.displays import cursor_position, pick_display
from freefall.capture.gate import ChangeGate
from freefall.config import Config
from freefall.safety import KillSwitch
from freefall.server.session import Session


class _AudioPlayer:
    """Plays 24 kHz mono PCM16 audio chunks from Gemini Live without blocking the loop."""

    def __init__(self, rate: int = 24_000) -> None:
        self.rate = rate
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stream: sd.RawOutputStream | None = None

    def start(self) -> None:
        def cb(outdata, frames, _t, _status) -> None:
            need = frames * 2
            with self._lock:
                if len(self._buf) >= need:
                    outdata[:] = bytes(self._buf[:need])
                    del self._buf[:need]
                else:
                    avail = len(self._buf)
                    outdata[:avail] = bytes(self._buf)
                    outdata[avail:] = b"\x00" * (need - avail)
                    self._buf.clear()

        self._stream = sd.RawOutputStream(
            samplerate=self.rate,
            channels=1,
            dtype="int16",
            blocksize=1200,
            callback=cb,
        )
        self._stream.start()

    def push(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            self._buf.extend(pcm)
            # Cap backlog to ~4 s so barge-in stays responsive
            max_bytes = self.rate * 2 * 4
            if len(self._buf) > max_bytes:
                del self._buf[: len(self._buf) - max_bytes]

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()

    def stop(self) -> None:
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.stop()
                self._stream.close()
            self._stream = None


def _format_live_error(raw: str) -> str:
    low = raw.lower()
    if "quota" in low or "1011" in low or "429" in low or "rate limit" in low:
        return "Gemini Live quota exceeded — use Ctrl+Alt+P / Ctrl+Alt+M (whisper:turbo + OpenRouter)."
    return f"Live realtime failed: {raw}"


def _is_refusal_reply(text: str) -> bool:
    low = text.lower()
    return "just a language model" in low or "can't help with that" in low or "cannot help with that" in low


class WindowsLiveSession(Session):
    """Local Session bridge executing LiveAgent actions on Windows via SendInput."""

    def __init__(
        self,
        cfg: Config,
        *,
        mode: str,
        emit_cb: Callable[[str, str, str], None],
        confirm_cb: Callable[[str], asyncio.Future[bool]],
        player: _AudioPlayer,
        user_idle_fn: Callable[[], float],
        stop_event: asyncio.Event | None = None,
    ) -> None:
        super().__init__(cfg, ws=None)
        self.mode = mode  # "drive" or "dry-run"
        self.modes = {"dry-run", "drive"}
        self.consent = True
        self.owner = True
        self.platform = "windows"
        self.capabilities = {"ax.query"} if sys.platform == "win32" else set()
        self.confirmations = mode != "drive_noconfirm"
        self._emit_cb = emit_cb
        self._confirm_cb = confirm_cb
        self._player = player
        self._user_idle_fn = user_idle_fn
        self._stop_event = stop_event
        self._input_backend = make_input_backend(mode != "dry-run")
        self._user_transcript_buf = ""
        self._refusal_streak = 0
        self.stop_reason: str | None = None

    def _flush_user_transcript(self) -> None:
        txt = self._user_transcript_buf.strip()
        if txt:
            self._user_transcript_buf = ""
            self._emit_cb("heard", txt, "")

    async def ax_query(self):
        """Return foreground Windows UI Automation elements mapped into screenshot px."""
        if sys.platform != "win32":
            return None
        frame = self.ring.newest()
        if frame is None:
            return None
        raw = await asyncio.to_thread(win_fg_elements)
        if not raw:
            return None
        m = Mapping.for_frame(frame)
        mapped: list[dict] = []
        for item in raw:
            x1, y1 = m.to_shot(item["x"], item["y"])
            x2, y2 = m.to_shot(item["x"] + item["w"], item["y"] + item["h"])
            w, h = int(round(x2 - x1)), int(round(y2 - y1))
            if w <= 0 or h <= 0:
                continue
            if x2 < 0 or y2 < 0 or x1 >= frame.width or y1 >= frame.height:
                continue
            mapped.append(
                {
                    "role": item["role"],
                    "title": item["title"],
                    "x": int(round(x1)),
                    "y": int(round(y1)),
                    "w": w,
                    "h": h,
                }
            )
        return mapped or None

    async def live_act(self, lines):
        if lines:
            self._emit_cb("state", "acting", "; ".join(lines[:2])[:80])
        try:
            res = await super().live_act(lines)
            for line in res:
                self._emit_cb("detail", f"Live act: {line}", "")
            return res
        finally:
            if not self.stopping:
                self._emit_cb("state", "listening", "Live listening...")

    def brain(self, provider=None, decider=None, planning=False, model=None):
        b = super().brain(provider=provider, decider=decider, planning=planning, model=model)
        b.executor.backend = self._input_backend
        b.ax_chain = win_ax_chain if sys.platform == "win32" else None
        b.cursor = cursor_position
        b.user_idle = self._user_idle_fn
        return b

    async def emit(self, kind, **data):
        if kind == "live.state":
            if data.get("on"):
                suffix = " [DRY-RUN simulated]" if self.mode == "dry-run" else ""
                self._emit_cb("state", "listening", f"Live ({data.get('provider', 'gemini-live')}){suffix}...")
            elif data.get("error"):
                msg = _format_live_error(str(data["error"]))
                self.stop_reason = msg
                self._emit_cb("error", msg, "")
                if self._stop_event is not None:
                    self._stop_event.set()
        elif kind == "error":
            self._emit_cb("error", str(data.get("message") or data.get("code") or "Error"), "")
        elif kind == "done":
            summary = str(data.get("summary") or data.get("status") or "Done")
            self._emit_cb("detail", f"Task: {summary}", "")
        elif kind == "say":
            self._emit_cb("say", str(data.get("text", "")), "")
        elif kind == "live.transcript":
            role = data.get("role")
            txt = str(data.get("text", "")).strip()
            if role == "user":
                if txt:
                    if data.get("final"):
                        self._user_transcript_buf = ""
                        self._emit_cb("heard", txt, "")
                    else:
                        self._user_transcript_buf = txt
            elif role == "agent":
                # Flush buffered user input before Gemini's reply even if finished=true never arrived.
                self._flush_user_transcript()
                if txt and data.get("final"):
                    self._emit_cb("detail", f"Live: {txt}", "")
                    if _is_refusal_reply(txt):
                        self._refusal_streak += 1
                        if self._refusal_streak >= 2:
                            msg = (
                                "Gemini Live hit a refusal loop — stopped. "
                                "Use Ctrl+Alt+P / Ctrl+Alt+M, or press Ctrl+Alt+L to restart fresh."
                            )
                            self.stop_reason = msg
                            self._emit_cb("error", msg, "")
                            if self._stop_event is not None:
                                self._stop_event.set()
                    else:
                        self._refusal_streak = 0
        elif kind == "live.activity":
            if data.get("interrupted"):
                self._player.clear()
            elif data.get("who") == "user":
                if data.get("active"):
                    self._emit_cb("state", "listening", "Live listening...")
                else:
                    self._flush_user_transcript()
        elif kind == "computer.label.updated":
            lbl = str(data.get("label", ""))
            if lbl == "Working":
                self._emit_cb("state", "acting", "Live acting...")
            elif lbl == "Listening":
                self._emit_cb("state", "listening", "Live listening...")
        elif kind == "ink.draw":
            payload = {
                "shape": data.get("shape"),
                "params": data.get("params") or {},
                "color": data.get("color"),
                "ttl_ms": data.get("ttl_ms"),
            }
            self._emit_cb("ink", json.dumps(payload, ensure_ascii=False), "")
        elif kind == "live.barge":
            self._player.clear()

    async def emit_media(self, kind, payload):
        if kind == 3 and payload:
            self._player.push(payload)

    async def request(self, key, kind, timeout, **data):
        if kind == "confirm.request":
            summary = f"[confirm] {data.get('summary', 'Allow action?')}"
            extra = ""
            if "x" in data and "y" in data:
                try:
                    extra = json.dumps({"x": int(round(float(data["x"]))), "y": int(round(float(data["y"])))})
                except Exception:
                    extra = ""
            fut = self._confirm_cb(summary, extra)
            try:
                return await asyncio.wait_for(fut, timeout=timeout)
            except asyncio.TimeoutError:
                return False
        return None


async def run_live_realtime(
    cfg: Config,
    *,
    mode: str,
    emit_cb: Callable[[str, str, str], None],
    confirm_cb: Callable[[str], asyncio.Future[bool]],
    stop_event: asyncio.Event,
) -> str | None:
    """Run one Live realtime session until stop_event or Esc x2. Returns an error message if stopped by failure."""
    live_cfg = copy.copy(cfg)
    # LiveAgent refuses when cfg.stt is local; switch copy to cloud so live_start runs
    live_cfg.stt = "gemini:gemini-3.5-flash-lite"
    # Use the user's configured planner provider (e.g. openrouter:anthropic/claude-sonnet-5.5)
    # for @"target" visual grounding unless grounder was explicitly overridden in config.toml.
    if live_cfg.provider and ("grounder" not in getattr(cfg, "named", []) or not live_cfg.grounder):
        live_cfg.grounder = live_cfg.provider

    live = mode in ("live_noconfirm", "live_confirm")
    session_mode = "dry-run" if not live else "drive"

    display = pick_display(live_cfg.display)
    backend = make_backend("auto", live_cfg.exclude_bundle_ids)
    killswitch = KillSwitch()
    player = _AudioPlayer(24_000)

    loop = asyncio.get_running_loop()
    monitor = UserInputMonitor(
        killswitch,
        on_kill=lambda: (
            loop.call_soon_threadsafe(emit_cb, "detail", "Live stopped by Esc x2", ""),
            loop.call_soon_threadsafe(stop_event.set),
        ),
    ).start()

    if monitor.error and live:
        monitor.stop()
        msg = f"Input monitor unavailable: {monitor.error}"
        emit_cb("error", msg, "")
        return msg

    session = WindowsLiveSession(
        live_cfg,
        mode=session_mode,
        emit_cb=emit_cb,
        confirm_cb=confirm_cb,
        player=player,
        user_idle_fn=monitor.idle_for,
        stop_event=stop_event,
    )
    session.confirmations = mode != "live_noconfirm"

    capturer = Capturer(
        backend,
        display,
        session.clock,
        session.ring,
        fps=min(2.0, live_cfg.fps),
        max_edge=live_cfg.max_edge,
        jpeg_quality=live_cfg.jpeg_quality,
        gate=ChangeGate(live_cfg.change_threshold, live_cfg.heartbeat_s),
        on_capture_lost=lambda: loop.call_soon_threadsafe(stop_event.set),
    )

    mic_stream: sd.RawInputStream | None = None
    capturer.start()
    try:
        await asyncio.wait_for(session.live_start(provider=live_cfg.live_provider, speak=True), timeout=15.0)
        player.start()

        def mic_cb(indata, _frames, _t, _status) -> None:
            if session.live is not None and not stop_event.is_set():
                data = bytes(indata)
                loop.call_soon_threadsafe(session.live.feed_audio, data)

        mic_stream = sd.RawInputStream(
            samplerate=24_000,
            channels=1,
            dtype="int16",
            blocksize=720,
            callback=mic_cb,
        )
        mic_stream.start()
        await stop_event.wait()
    except asyncio.TimeoutError:
        msg = "Gemini Live timed out while connecting — use Ctrl+Alt+P / Ctrl+Alt+M (whisper:turbo + OpenRouter)."
        session.stop_reason = msg
        emit_cb("error", msg, "")
    except Exception as exc:
        msg = _format_live_error(str(exc))
        session.stop_reason = msg
        emit_cb("error", msg, "")
    finally:
        session._flush_user_transcript()
        if mic_stream is not None:
            with contextlib.suppress(Exception):
                mic_stream.stop()
                mic_stream.close()
        player.stop()
        with contextlib.suppress(Exception):
            await session.live_stop(notify=False)
        capturer.stop()
        monitor.stop()
    return session.stop_reason
