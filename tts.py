"""Non-blocking TTS helper: Kokoro local neural TTS with Windows SAPI fallback."""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

_SVSFlagsAsync = 1
_SVSFPurgeBeforeSpeak = 2

KOKORO_MODEL_DIR = Path.home() / ".freefall" / "models" / "kokoro"
KOKORO_MODEL_PATH = KOKORO_MODEL_DIR / "kokoro-v1.0.int8.onnx"
KOKORO_VOICES_PATH = KOKORO_MODEL_DIR / "voices-v1.0.bin"
DEFAULT_KOKORO_VOICE = "af_heart"


def kokoro_available() -> bool:
    return KOKORO_MODEL_PATH.exists() and KOKORO_VOICES_PATH.exists()


class Speaker:
    """Speaks replies asynchronously: instant Windows SAPI by default, optional Kokoro ONNX."""

    def __init__(
        self,
        enabled: bool = True,
        *,
        engine: str = "sapi",  # sapi (instant) | kokoro (neural, slower on CPU) | auto
        voice: str = DEFAULT_KOKORO_VOICE,
        speed: float = 1.05,
    ) -> None:
        self.enabled = enabled
        self.engine_pref = engine if engine in ("sapi", "kokoro", "auto") else "sapi"
        self.voice = voice
        self.speed = speed
        self.active_engine = "sapi"
        self._last_text = ""
        self._last_at = 0.0
        self._stop_event = threading.Event()
        self._q: queue.Queue[str | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def say(self, text: str) -> None:
        if not self.enabled:
            return
        clean = " ".join((text or "").split())
        if not clean:
            return
        now = time.monotonic()
        # Avoid re-speaking duplicate back-to-back answer turns
        if clean.lower() == self._last_text.lower() and (now - self._last_at) < 4.0:
            return
        self._last_text = clean
        self._last_at = now
        self._stop_event.set()
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._q.put(clean)

    def stop_speaking(self) -> None:
        self._stop_event.set()
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass
        self._q.put("")

    def toggle(self) -> bool:
        self.enabled = not self.enabled
        if not self.enabled:
            self.stop_speaking()
        return self.enabled

    def set_engine(self, engine: str) -> str:
        if engine in ("auto", "kokoro", "sapi"):
            self.engine_pref = engine
        return self.engine_pref

    def close(self) -> None:
        self._stop_event.set()
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass
        self._q.put(None)

    def _init_kokoro(self):
        if not kokoro_available():
            return None
        try:
            from kokoro_onnx import Kokoro

            return Kokoro(str(KOKORO_MODEL_PATH), str(KOKORO_VOICES_PATH))
        except Exception:
            return None

    def _speak_kokoro(self, kokoro, text: str) -> bool:
        try:
            import sounddevice as sd

            self._stop_event.clear()
            samples, sr = kokoro.create(text, voice=self.voice, speed=self.speed)
            if self._stop_event.is_set() or not self.enabled:
                return True
            sd.stop()
            sd.play(samples, samplerate=sr, blocking=False)
            return True
        except Exception:
            return False

    def _run(self) -> None:
        kokoro = None
        if self.engine_pref == "kokoro":
            kokoro = self._init_kokoro()

        sapi = None
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            sapi = win32com.client.Dispatch("SAPI.SpVoice")
            sapi.Rate = 1
            try:
                voices = sapi.GetVoices()
                for i in range(voices.Count):
                    if "Zira" in voices.Item(i).GetDescription():
                        sapi.Voice = voices.Item(i)
                        break
            except Exception:
                pass
        except Exception:
            sapi = None

        self.active_engine = "kokoro" if (self.engine_pref == "kokoro" and kokoro is not None) else "sapi"
        try:
            while True:
                item = self._q.get()
                if item is None:
                    break
                if item == "":
                    try:
                        import sounddevice as sd

                        sd.stop()
                    except Exception:
                        pass
                    if sapi is not None:
                        try:
                            sapi.Speak("", _SVSFlagsAsync | _SVSFPurgeBeforeSpeak)
                        except Exception:
                            pass
                    continue
                if not self.enabled:
                    continue

                want_kokoro = self.engine_pref == "kokoro"
                if want_kokoro and kokoro is None and kokoro_available():
                    kokoro = self._init_kokoro()

                if want_kokoro and kokoro is not None:
                    if self._speak_kokoro(kokoro, item):
                        self.active_engine = "kokoro"
                        continue
                if sapi is not None:
                    self.active_engine = "sapi"
                    try:
                        sapi.Speak(item, _SVSFlagsAsync | _SVSFPurgeBeforeSpeak)
                    except Exception:
                        pass
        finally:
            if sapi is not None:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    pass
