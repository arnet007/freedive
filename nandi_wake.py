"""Windows System.Speech constrained-grammar wake word for custom 'Hey Nandi' (Jiwa-inspired)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import threading
from typing import Callable

_DIR = Path(__file__).resolve().parent
_SCRIPT = _DIR / "nandi_wake.ps1"
_SPEC = _DIR / "nandi_wake.json"
_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def nandi_grammar_available() -> bool:
    return _SCRIPT.exists() and _SPEC.exists()


def _strip_wake_prefix(phrase: str) -> str:
    low = (phrase or "").strip().lower()
    try:
        spec = json.loads(_SPEC.read_text(encoding="utf-8"))
        prefixes = sorted((p.lower() for p in spec.get("wake", [])), key=len, reverse=True)
        for p in prefixes:
            if low == p:
                return ""
            if low.startswith(p + " "):
                return low[len(p):].strip()
    except Exception:
        pass
    return low


def wait_for_nandi_grammar(
    *,
    stop_event: threading.Event,
    on_unsure: Callable[[str], None] | None = None,
) -> tuple[float, str] | None:
    """Wait locally for 'Hey Nandi' (optionally + fixed command) via Windows System.Speech.

    Returns (confidence, trailing_command_or_empty) on trigger, or None if cancelled.
    """
    if not nandi_grammar_available():
        return None
    proc = subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(_SCRIPT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
        creationflags=_NO_WIN,
    )
    result: list[tuple[float, str]] = []

    def _watcher() -> None:
        while not stop_event.is_set() and proc.poll() is None:
            stop_event.wait(0.1)
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    wt = threading.Thread(target=_watcher, daemon=True)
    wt.start()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if stop_event.is_set():
                break
            raw = line.strip()
            if raw.startswith("HEARD "):
                parts = raw.split(" ", 2)
                if len(parts) == 3:
                    conf = float(parts[1])
                    phrase = parts[2].strip()
                    cmd = _strip_wake_prefix(phrase)
                    # Ignore standalone non-wake command words unless preceded by "hey nandi"
                    if phrase.lower() == cmd and not any(phrase.lower().startswith(p) for p in ("hey ", "hi ", "ok ", "okay ", "hello ", "nandi")):
                        continue
                    result.append((conf, cmd))
                    break
            elif raw.startswith("UNSURE ") and on_unsure is not None:
                on_unsure(raw)
    except Exception:
        pass
    finally:
        stop_event.set()
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                pass
    return result[0] if result else None
