"""Persistent worker supervisor over loopback TCP (avoids Windows stdin pipe stalls)."""

from __future__ import annotations

import json
import queue
import socket
import subprocess
import threading
from dataclasses import dataclass
from typing import Literal

from env_utils import APP_DIR, CLI_DIR, load_windows_env

RunMode = Literal["live_noconfirm", "live_confirm", "dry_run"]

PYTHON_EXE = CLI_DIR / ".venv" / "Scripts" / "python.exe"
WORKER_SCRIPT = APP_DIR / "worker.py"
WORKER_LOG = APP_DIR / "worker.log"


@dataclass
class RunnerEvent:
    kind: str  # ready | state | heard | say | detail | confirm | finished | error | log
    text: str = ""
    extra: str = ""


class FreefallRunner:
    """Supervises one persistent worker.py process so whisper:turbo stays hot in RAM."""

    def __init__(self, event_queue: queue.Queue[RunnerEvent]) -> None:
        self.events = event_queue
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._conn: socket.socket | None = None
        self._server: socket.socket | None = None
        self._continuous_voice = False
        self._mode: RunMode = "live_noconfirm"
        self._shutting_down = False
        self._ensure_worker()

    @property
    def mode(self) -> RunMode:
        with self._lock:
            return self._mode

    def set_mode(self, mode: RunMode) -> None:
        with self._lock:
            self._mode = mode
        self._send({"cmd": "set_mode", "mode": mode})

    @property
    def continuous_voice(self) -> bool:
        with self._lock:
            return self._continuous_voice

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._shutting_down:
                return
            if self._proc is not None and self._proc.poll() is None and self._conn is not None:
                return

            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            srv.settimeout(15.0)
            port = srv.getsockname()[1]
            self._server = srv

            env = load_windows_env()
            log_file = open(WORKER_LOG, "w", encoding="utf-8")
            proc = subprocess.Popen(
                [str(PYTHON_EXE), "-u", str(WORKER_SCRIPT), str(port)],
                cwd=str(CLI_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self._proc = proc

        # Accept outside lock so other calls don't deadlock; assign conn under lock
        try:
            conn, _ = srv.accept()
            conn.settimeout(None)
        except OSError as exc:
            self.events.put(RunnerEvent("error", f"Worker failed to connect: {exc}"))
            return
        finally:
            try:
                srv.close()
            except OSError:
                pass

        with self._lock:
            self._conn = conn
            self._server = None
        threading.Thread(target=self._read_loop, args=(proc, conn, log_file), daemon=True).start()

    def _send(self, payload: dict) -> None:
        self._ensure_worker()
        with self._lock:
            conn = self._conn
        if conn is not None:
            try:
                conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            except OSError:
                pass

    def _read_loop(self, proc: subprocess.Popen[bytes], conn: socket.socket, log_file) -> None:
        buf = b""
        try:
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                        self.events.put(RunnerEvent(ev.get("kind", "log"), ev.get("text", ""), ev.get("extra", "")))
                    except json.JSONDecodeError:
                        self.events.put(RunnerEvent("log", line))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
            try:
                log_file.close()
            except OSError:
                pass

        rc = proc.wait()
        with self._lock:
            was_shutdown = self._shutting_down
            self._continuous_voice = False
            if self._proc is proc:
                self._proc = None
                self._conn = None
        if not was_shutdown and rc != 0:
            self.events.put(RunnerEvent("error", f"Worker exited ({rc})"))

    def start_voice_loop(self) -> None:
        with self._lock:
            self._continuous_voice = True
            mode = self._mode
        self._send({"cmd": "start_listen", "mode": mode})

    def run_ptt_once(self) -> None:
        """Listen for a single spoken command, execute it, then return to idle."""
        with self._lock:
            self._continuous_voice = False
            mode = self._mode
        self._send({"cmd": "ptt_once", "mode": mode})

    def start_live_realtime(self) -> None:
        """Start always-on Gemini Live realtime voice + screen mode."""
        with self._lock:
            self._continuous_voice = False
            mode = self._mode
        self._send({"cmd": "start_live_realtime", "mode": mode})

    def run_text(self, prompt: str) -> None:
        clean = prompt.strip()
        if not clean:
            return
        with self._lock:
            mode = self._mode
        self._send({"cmd": "run_text", "text": clean, "mode": mode})

    def stop_listening(self) -> None:
        with self._lock:
            self._continuous_voice = False
        self._send({"cmd": "stop_listen"})

    def cancel_current_task(self) -> None:
        self._send({"cmd": "cancel"})

    def send_confirmation(self, approve: bool) -> None:
        self._send({"cmd": "confirm", "approve": approve})

    def shutdown(self) -> None:
        with self._lock:
            self._shutting_down = True
            self._continuous_voice = False
            proc = self._proc
            conn = self._conn
        if conn is not None:
            try:
                conn.sendall((json.dumps({"cmd": "quit"}) + "\n").encode("utf-8"))
            except OSError:
                pass
        if proc and proc.poll() is None:
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        timeout=5,
                    )
                except Exception:
                    pass
