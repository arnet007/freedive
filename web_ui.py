"""Loopback HTTP + Server-Sent Events (SSE) server for the Freedive Neural HUD."""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

WEB_DIR = Path(__file__).resolve().parent / "web"
INDEX_HTML = WEB_DIR / "index.html"


def _find_app_browser() -> str | None:
    """Prefer Edge/Chrome for chromeless --app= desktop HUD windows."""
    candidates = [
        shutil.which("msedge"),
        shutil.which("chrome"),
        str(Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe"),
        str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Microsoft/Edge/Application/msedge.exe"),
        str(Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Google/Chrome/Application/chrome.exe"),
        str(Path(os.environ.get("LocalAppData", "")) / "Google/Chrome/Application/chrome.exe"),
    ]
    for path in candidates:
        if path and Path(path).exists():
            return str(path)
    return None


class WebUIServer:
    """Serves the Skydive-inspired Freedive Neural HUD strictly on 127.0.0.1."""

    def __init__(
        self,
        *,
        get_snapshot: Callable[[], dict[str, Any]],
        on_send: Callable[[str], None],
        on_action: Callable[[str, str], None],
        on_confirm: Callable[[str], None],
        preferred_port: int = 18765,
    ) -> None:
        self._get_snapshot = get_snapshot
        self._on_send = on_send
        self._on_action = on_action
        self._on_confirm = on_confirm
        self._clients_lock = threading.Lock()
        self._clients: list[queue.Queue[str | None]] = []
        self._history_lock = threading.Lock()
        self._history: list[dict[str, str]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = preferred_port
        self.url = ""

    def start(self) -> str:
        if self._server is not None:
            return self.url

        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, payload: Any, code: int = 200) -> None:
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)

            def _read_json(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0 or length > 65536:
                    return {}
                raw = self.rfile.read(length)
                try:
                    data = json.loads(raw.decode("utf-8"))
                    return data if isinstance(data, dict) else {}
                except Exception:
                    return {}

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path in ("/", "/index.html"):
                    try:
                        html = INDEX_HTML.read_bytes()
                    except OSError:
                        self.send_error(HTTPStatus.NOT_FOUND, "HUD index.html not found")
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(html)
                    return

                if path == "/api/state":
                    snap = owner._get_snapshot()
                    with owner._history_lock:
                        snap["history"] = list(owner._history[-40:])
                    self._send_json(snap)
                    return

                if path == "/api/events":
                    q: queue.Queue[str | None] = queue.Queue(maxsize=128)
                    with owner._clients_lock:
                        owner._clients.append(q)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    try:
                        # Push initial snapshot immediately
                        init_msg = json.dumps({"type": "snapshot", "data": owner._get_snapshot()}, ensure_ascii=False)
                        self.wfile.write(f"data: {init_msg}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        while True:
                            try:
                                item = q.get(timeout=15.0)
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                                continue
                            if item is None:
                                break
                            self.wfile.write(f"data: {item}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        with owner._clients_lock:
                            if q in owner._clients:
                                owner._clients.remove(q)
                    return

                self.send_error(HTTPStatus.NOT_FOUND)

            def do_POST(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                body = self._read_json()
                if path == "/api/send":
                    text = str(body.get("text") or "").strip()
                    if text:
                        owner._on_send(text)
                    self._send_json({"ok": True})
                    return
                if path == "/api/action":
                    action = str(body.get("action") or "").strip()
                    arg = str(body.get("arg") or "").strip()
                    if action:
                        owner._on_action(action, arg)
                    self._send_json({"ok": True})
                    return
                if path == "/api/confirm":
                    decision = str(body.get("decision") or "deny").strip().lower()
                    owner._on_confirm(decision)
                    self._send_json({"ok": True})
                    return
                self.send_error(HTTPStatus.NOT_FOUND)

        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        except OSError:
            self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def open_window(self) -> None:
        if not self.url:
            self.start()
        browser = _find_app_browser()
        if browser:
            try:
                subprocess.Popen(
                    [browser, f"--app={self.url}", "--window-size=1180,820"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            except Exception:
                pass
        webbrowser.open(self.url)

    def _broadcast(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False)
        with self._clients_lock:
            dead: list[queue.Queue[str | None]] = []
            for q in self._clients:
                try:
                    q.put_nowait(data)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._clients.remove(q)

    def push_snapshot(self) -> None:
        if self._server is not None:
            self._broadcast({"type": "snapshot", "data": self._get_snapshot()})

    def push_log(self, role: str, text: str, badge: str = "", *, speak: bool = False) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        with self._history_lock:
            self._history.append({"role": role, "text": clean, "badge": badge})
            self._history = self._history[-80:]
        if self._server is not None:
            self._broadcast({"type": "log", "role": role, "text": clean, "badge": badge, "speak": speak})

    def stop(self) -> None:
        with self._clients_lock:
            for q in self._clients:
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
            self._clients.clear()
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
