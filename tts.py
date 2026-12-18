"""Non-blocking Windows SAPI text-to-speech helper for Freefall Tray."""

from __future__ import annotations

import queue
import threading

_SVSFlagsAsync = 1
_SVSFPurgeBeforeSpeak = 2


class Speaker:
    """Speaks short Freefall replies asynchronously using Windows SAPI.SpVoice."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._q: queue.Queue[str | None] = queue.Queue()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def say(self, text: str) -> None:
        if not self.enabled:
            return
        clean = " ".join((text or "").split())
        if clean:
            self._q.put(clean)

    def stop_speaking(self) -> None:
        self._q.put("")

    def toggle(self) -> bool:
        self.enabled = not self.enabled
        if not self.enabled:
            self.stop_speaking()
        return self.enabled

    def close(self) -> None:
        self._q.put(None)

    def _run(self) -> None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voice.Rate = 1
        except Exception:
            return

        try:
            while True:
                item = self._q.get()
                if item is None:
                    break
                if item == "":
                    try:
                        voice.Speak("", _SVSFlagsAsync | _SVSFPurgeBeforeSpeak)
                    except Exception:
                        pass
                    continue
                if not self.enabled:
                    continue
                try:
                    voice.Speak(item, _SVSFlagsAsync | _SVSFPurgeBeforeSpeak)
                except Exception:
                    pass
        finally:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass
