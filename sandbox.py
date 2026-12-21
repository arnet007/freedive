"""Safe, approval-gated Python (code_interpreter) and shell (shell_exec) sandbox for Freedive."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

_TIMEOUT_S = 15.0
_MAX_OUTPUT = 3000

_BLOCKED_SHELL_RE = re.compile(
    r"("
    r"\bformat\s+[a-z]:|"
    r"\bdiskpart\b|"
    r"\bbcdedit\b|"
    r"\breg\s+delete\s+hklm\b|"
    r"\brm\s+-rf\s+/|"
    r"\bdel\s+/[sqf]+\s+[a-z]:\\|"
    r"\brmdir\s+/s\s+/q\s+[a-z]:\\|"
    r"\bremove-item\b.*-recurse.*\s+[a-z]:\\?\s*$|"
    r"\bshutdown\b|"
    r"\brestart-computer\b|"
    r"\bstop-computer\b|"
    r"\bcipher\s+/w"
    r")",
    re.I,
)

_READ_ONLY_SHELL_RE = re.compile(
    r"^\s*(?:"
    r"get-date|get-location|get-childitem|get-process|get-service|get-psdrive|get-ciminstance|"
    r"dir|ls|pwd|whoami|hostname|echo|ver|date\s+/t|time\s+/t|"
    r"ipconfig|tasklist|where\.exe|python(?:\.exe)?\s+--version|node\s+-v|"
    r"git\s+(?:status|log|branch|diff|rev-parse)\b"
    r")(?:\s|$)",
    re.I,
)

_SENSITIVE_ENV_RE = re.compile(r"(?:_API_KEY|_TOKEN|_SECRET|_PASSWORD|BEARER|CREDENTIAL)$", re.I)
_PYTHON_MUTATING_NAMES = frozenset({"subprocess", "shutil", "socket", "ctypes", "winreg", "urllib", "httpx", "requests"})
_PYTHON_MUTATING_CALLS = frozenset({"remove", "unlink", "rmdir", "rmtree", "system", "popen", "exec", "eval"})


def sandbox_work_dir() -> Path:
    d = Path.home() / ".freefall" / "sandbox_work"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _scrubbed_env() -> dict[str, str]:
    """Remove API keys and secrets from sandbox child processes."""
    return {k: v for k, v in os.environ.items() if not _SENSITIVE_ENV_RE.search(k)}


def check_shell_safety(cmd: str) -> tuple[bool, bool, str]:
    """Return (allowed, is_read_only, reason)."""
    clean = (cmd or "").strip()
    if not clean:
        return False, False, "Empty command."
    if _BLOCKED_SHELL_RE.search(clean):
        return False, False, "Blocked destructive command."
    read_only = bool(_READ_ONLY_SHELL_RE.match(clean)) and not any(tok in clean for tok in (";", "| remove-", "| del ", "> ", ">> "))
    return True, read_only, "read-only" if read_only else "shell command"


def check_python_safety(code: str) -> tuple[bool, bool, str]:
    """Return (allowed, is_read_only, reason) using AST inspection."""
    clean = (code or "").strip()
    if not clean:
        return False, False, "Empty Python code."
    read_only = True
    try:
        tree = ast.parse(clean)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any(a.name.split(".")[0] in _PYTHON_MUTATING_NAMES for a in node.names):
                    read_only = False
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module.split(".")[0] in _PYTHON_MUTATING_NAMES:
                    read_only = False
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    if node.func.id in _PYTHON_MUTATING_CALLS:
                        read_only = False
                    elif node.func.id == "open":
                        # Writing files requires approval
                        mode_arg = ""
                        if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                            mode_arg = str(node.args[1].value)
                        for kw in node.keywords:
                            if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                                mode_arg = str(kw.value.value)
                        if any(ch in mode_arg for ch in ("w", "a", "x", "+")):
                            read_only = False
                elif isinstance(node.func, ast.Attribute) and node.func.attr in _PYTHON_MUTATING_CALLS:
                    read_only = False
    except SyntaxError:
        read_only = False
    return True, read_only, "pure python" if read_only else "python with side effects"


@dataclass
class SandboxResult:
    ok: bool
    kind: str  # shell | python
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    elapsed_ms: int = 0
    blocked: bool = False

    def full_text(self) -> str:
        if self.blocked:
            return self.stderr or "Blocked by sandbox."
        parts: list[str] = []
        if self.stdout.strip():
            parts.append(self.stdout.strip())
        if self.stderr.strip():
            parts.append(f"ERR: {self.stderr.strip()}")
        text = "\n".join(parts) or f"(exit {self.returncode}, no output)"
        return text[:_MAX_OUTPUT]

    def spoken_summary(self) -> str:
        if self.blocked:
            return self.stderr or "Blocked by sandbox safety rules."
        raw = " ".join((self.stdout or self.stderr).strip().split())
        if not raw:
            return f"{self.kind.title()} finished with exit code {self.returncode}."
        if len(raw) > 220:
            raw = raw[:217] + "..."
        return raw


def run_shell_sandbox(command: str, *, timeout_s: float = _TIMEOUT_S) -> SandboxResult:
    allowed, _, reason = check_shell_safety(command)
    if not allowed:
        return SandboxResult(ok=False, kind="shell", stderr=reason, returncode=-1, blocked=True)
    t0 = time.monotonic()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            cwd=str(sandbox_work_dir()),
            env=_scrubbed_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            creationflags=flags,
        )
        return SandboxResult(
            ok=proc.returncode == 0,
            kind="shell",
            stdout=proc.stdout[:_MAX_OUTPUT],
            stderr=proc.stderr[:_MAX_OUTPUT],
            returncode=proc.returncode,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(ok=False, kind="shell", stderr=f"Timed out after {timeout_s:.0f}s.", returncode=-2, elapsed_ms=int((time.monotonic() - t0) * 1000))
    except Exception as exc:
        return SandboxResult(ok=False, kind="shell", stderr=str(exc), returncode=-1, elapsed_ms=int((time.monotonic() - t0) * 1000))


def run_python_sandbox(code: str, *, timeout_s: float = _TIMEOUT_S) -> SandboxResult:
    allowed, _, reason = check_python_safety(code)
    if not allowed:
        return SandboxResult(ok=False, kind="python", stderr=reason, returncode=-1, blocked=True)
    t0 = time.monotonic()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            cwd=str(sandbox_work_dir()),
            env=_scrubbed_env(),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            creationflags=flags,
        )
        return SandboxResult(
            ok=proc.returncode == 0,
            kind="python",
            stdout=proc.stdout[:_MAX_OUTPUT],
            stderr=proc.stderr[:_MAX_OUTPUT],
            returncode=proc.returncode,
            elapsed_ms=int((time.monotonic() - t0) * 1000),
        )
    except subprocess.TimeoutExpired:
        return SandboxResult(ok=False, kind="python", stderr=f"Timed out after {timeout_s:.0f}s.", returncode=-2, elapsed_ms=int((time.monotonic() - t0) * 1000))
    except Exception as exc:
        return SandboxResult(ok=False, kind="python", stderr=str(exc), returncode=-1, elapsed_ms=int((time.monotonic() - t0) * 1000))
