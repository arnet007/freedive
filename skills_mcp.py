"""Lightweight agentskills.io-style skills catalog and pure-Python MCP stdio client."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def skills_dir() -> Path:
    return Path.home() / ".freefall" / "skills"


def mcp_config_path() -> Path:
    return Path.home() / ".freefall" / "mcp_servers.json"


_STARTER_SKILLS: dict[str, str] = {
    "set-wallpaper.md": (
        "---\n"
        "name: set-wallpaper\n"
        "description: Download an image and set it as Windows desktop background\n"
        "triggers: wallpaper, desktop background\n"
        "mode: gui\n"
        "---\n"
        "Save the selected image to Downloads (Win+R shell:downloads if needed), "
        "open it in Windows Photos, click '...' -> Set as -> Background, then press Win+D to verify.\n"
    ),
    "find-download.md": (
        "---\n"
        "name: find-download\n"
        "description: Locate recently downloaded files safely on Windows\n"
        "triggers: my download, downloaded file, downloads folder\n"
        "mode: gui\n"
        "---\n"
        "Use Win+R then 'shell:downloads' or Ctrl+J in Chrome to find the real Downloads folder "
        "(avoid guessing between Desktop and OneDrive\\Desktop).\n"
    ),
    "system-status.md": (
        "---\n"
        "name: system-status\n"
        "description: Report CPU, RAM, disk, and battery status without touching the screen\n"
        "triggers: system status, pc status, cpu usage, ram usage, battery status\n"
        "mode: tool\n"
        "tool: system_status\n"
        "---\n"
        "Runs the local Windows system status check directly via PowerShell/CIM without screenshots.\n"
    ),
}


@dataclass
class Skill:
    name: str
    description: str
    triggers: list[str] = field(default_factory=list)
    mode: str = "gui"  # gui | tool
    tool: str = ""
    body: str = ""
    path: Path | None = None


def _parse_skill_md(path: Path) -> Skill | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    meta: dict[str, str] = {}
    body = raw.strip()
    if raw.startswith("---"):
        parts = raw.split("---", 2)
        if len(parts) == 3:
            header, rest = parts[1], parts[2]
            body = rest.strip()
            for line in header.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip().lower()] = v.strip()
    name = meta.get("name") or path.stem
    triggers = [t.strip().lower() for t in meta.get("triggers", "").split(",") if t.strip()]
    return Skill(
        name=name,
        description=meta.get("description", ""),
        triggers=triggers,
        mode=meta.get("mode", "gui").lower(),
        tool=meta.get("tool", "").strip(),
        body=body,
        path=path,
    )


class SkillRegistry:
    """Loads local Markdown skill definitions from %USERPROFILE%\\.freefall\\skills."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = directory or skills_dir()
        self.skills: list[Skill] = []
        self.reload()

    def ensure_defaults(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        for filename, content in _STARTER_SKILLS.items():
            target = self.directory / filename
            if not target.exists():
                try:
                    target.write_text(content, encoding="utf-8")
                except OSError:
                    pass

    def reload(self) -> int:
        self.ensure_defaults()
        loaded: list[Skill] = []
        for path in sorted(self.directory.glob("*.md")):
            skill = _parse_skill_md(path)
            if skill is not None:
                loaded.append(skill)
        self.skills = loaded
        return len(loaded)

    def match(self, text: str) -> Skill | None:
        low = (text or "").lower()
        if not low:
            return None
        for skill in self.skills:
            if skill.name.lower() in low and re.search(rf"\b{re.escape(skill.name.lower())}\b", low):
                return skill
            for trig in skill.triggers:
                if trig and trig in low:
                    return skill
        return None


# ── Lightweight MCP stdio JSON-RPC 2.0 Client ──────────────────────────────


@dataclass
class MCPTool:
    server: str
    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)


class _MCPStdioSession:
    """Short-lived or pooled stdio JSON-RPC 2.0 connection to one MCP server."""

    def __init__(self, name: str, command: str, args: list[str], env: dict[str, str] | None = None) -> None:
        self.name = name
        self.command = command
        self.args = args
        self.env = env or {}
        self._proc: subprocess.Popen[bytes] | None = None
        self._seq = 0
        self._lock = threading.Lock()

    def _start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        full_env = os.environ.copy()
        full_env.update({str(k): str(v) for k, v in self.env.items()})
        cmd = self.command
        if sys.platform == "win32":
            resolved = shutil.which(cmd) or shutil.which(cmd + ".cmd")
            if resolved:
                cmd = resolved
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            [cmd, *self.args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=full_env,
            creationflags=flags,
        )
        self._rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "freedive", "version": "0.1.0"},
            },
            timeout=6.0,
        )
        self._notify("notifications/initialized", {})

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        if self._proc is None or self._proc.stdin is None:
            return
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        self._proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self._proc.stdin.flush()

    def _rpc(self, method: str, params: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        self._seq += 1
        req_id = self._seq
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        self._proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
        self._proc.stdin.flush()

        result_holder: list[dict[str, Any] | None] = [None]
        err_holder: list[str | None] = [None]

        def _read_until_id() -> None:
            try:
                assert self._proc is not None and self._proc.stdout is not None
                while True:
                    raw = self._proc.stdout.readline()
                    if not raw:
                        err_holder[0] = "MCP server closed stdout"
                        return
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if data.get("id") == req_id:
                        result_holder[0] = data
                        return
            except Exception as exc:
                err_holder[0] = str(exc)

        t = threading.Thread(target=_read_until_id, daemon=True)
        t.start()
        t.join(timeout=timeout)
        if t.is_alive():
            raise TimeoutError(f"MCP '{self.name}' timed out on {method}")
        if err_holder[0]:
            raise RuntimeError(err_holder[0])
        payload = result_holder[0] or {}
        if "error" in payload:
            raise RuntimeError(str(payload["error"]))
        return payload.get("result") or {}

    def list_tools(self) -> list[MCPTool]:
        with self._lock:
            self._start()
            res = self._rpc("tools/list", {}, timeout=6.0)
            tools: list[MCPTool] = []
            for item in res.get("tools", []):
                if isinstance(item, dict) and item.get("name"):
                    tools.append(
                        MCPTool(
                            server=self.name,
                            name=str(item["name"]),
                            description=str(item.get("description", "")),
                            input_schema=item.get("inputSchema") or {},
                        )
                    )
            return tools

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None, timeout: float = 15.0) -> str:
        with self._lock:
            self._start()
            res = self._rpc("tools/call", {"name": tool_name, "arguments": arguments or {}}, timeout=timeout)
            content = res.get("content") or []
            chunks: list[str] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    chunks.append(str(part.get("text", "")))
            return "\n".join(chunks).strip() or json.dumps(res)[:600]

    def close(self) -> None:
        with self._lock:
            if self._proc is not None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=2)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._proc = None


class MCPManager:
    """Manages configured stdio MCP servers from %USERPROFILE%\\.freefall\\mcp_servers.json."""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or mcp_config_path()
        self.sessions: dict[str, _MCPStdioSession] = {}
        self.tools: list[MCPTool] = []
        self.last_errors: dict[str, str] = {}
        self.ensure_template()

    def ensure_template(self) -> None:
        builtin = Path(__file__).resolve().parent / "mcp_builtin.py"
        default_cfg = {
            "mcpServers": {
                "freedive-core": {
                    "command": sys.executable,
                    "args": [str(builtin)],
                    "env": {},
                }
            }
        }
        if not self.config_path.exists():
            try:
                self.config_path.parent.mkdir(parents=True, exist_ok=True)
                self.config_path.write_text(json.dumps(default_cfg, indent=2) + "\n", encoding="utf-8")
            except OSError:
                pass
            return
        # Upgrade empty starter template created before built-in MCP server existed
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("mcpServers") == {}:
                self.config_path.write_text(json.dumps(default_cfg, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass

    def tool_specs(self) -> list[dict[str, Any]]:
        """Export all discovered MCP tools as OpenAI-compatible function-calling schemas."""
        specs: list[dict[str, Any]] = []
        for t in self.tools:
            safe_srv = re.sub(r"[^a-zA-Z0-9_-]", "_", t.server)
            safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", t.name)
            fn_name = f"mcp__{safe_srv}__{safe_name}"[:64]
            schema = t.input_schema if isinstance(t.input_schema, dict) and t.input_schema else {"type": "object", "properties": {}}
            specs.append(
                {
                    "type": "function",
                    "function": {
                        "name": fn_name,
                        "description": f"[{t.server}] {t.description}"[:400],
                        "parameters": schema,
                    },
                }
            )
        return specs

    def call_by_fullname(self, fn_name: str, arguments: dict[str, Any] | None = None) -> tuple[str, str]:
        """Resolve an OpenAI tool-call name 'mcp__srv__tool' back to (label, output)."""
        for t in self.tools:
            safe_srv = re.sub(r"[^a-zA-Z0-9_-]", "_", t.server)
            safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", t.name)
            if f"mcp__{safe_srv}__{safe_name}"[:64] == fn_name:
                return f"{t.server}.{t.name}", self.call(t.server, t.name, arguments)
        raise KeyError(f"Unknown MCP tool function: {fn_name}")

    def reload(self) -> tuple[int, int]:
        self.close()
        self.last_errors.clear()
        self.tools.clear()
        self.ensure_template()
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.last_errors["config"] = str(exc)
            return 0, 0
        servers = raw.get("mcpServers") if isinstance(raw, dict) else {}
        if not isinstance(servers, dict):
            return 0, 0
        for name, cfg in servers.items():
            if not isinstance(cfg, dict) or not cfg.get("command"):
                continue
            cmd = str(cfg["command"])
            args = [str(a) for a in cfg.get("args", [])] if isinstance(cfg.get("args"), list) else []
            env = cfg.get("env") if isinstance(cfg.get("env"), dict) else {}
            sess = _MCPStdioSession(name, cmd, args, env)
            self.sessions[name] = sess
            try:
                self.tools.extend(sess.list_tools())
            except Exception as exc:
                self.last_errors[name] = str(exc)
        return len(self.sessions), len(self.tools)

    def call(self, server: str, tool_name: str, arguments: dict[str, Any] | None = None) -> str:
        sess = self.sessions.get(server)
        if sess is None:
            raise KeyError(f"Unknown MCP server: {server}")
        return sess.call_tool(tool_name, arguments)

    def summary(self) -> str:
        if not self.sessions:
            return "MCP: 0 servers"
        err = f" ({len(self.last_errors)} err)" if self.last_errors else ""
        return f"MCP: {len(self.sessions)} srv, {len(self.tools)} tools{err}"

    def close(self) -> None:
        for sess in self.sessions.values():
            sess.close()
        self.sessions.clear()
