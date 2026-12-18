"""Windows environment, paths, and single-instance helpers for Freefall Tray."""

from __future__ import annotations

import ctypes
import os
import winreg
from pathlib import Path

APP_DIR = Path(r"C:\Users\sumit\freefall-tray")
CLI_DIR = Path(r"C:\Users\sumit\freefall-cli")
FREEFALL_EXE = CLI_DIR / ".venv" / "Scripts" / "freefall.exe"
PYTHONW_EXE = CLI_DIR / ".venv" / "Scripts" / "pythonw.exe"
RUNS_DIR = CLI_DIR / "runs"
ICON_DIR = APP_DIR / "icons"

MUTEX_NAME = "Global\\FreefallWindowsTraySingleton"


def _read_reg_env(root: int, subkey: str) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with winreg.OpenKey(root, subkey) as key:
            _, count, _ = winreg.QueryInfoKey(key)
            for i in range(count):
                name, val, _ = winreg.EnumValue(key, i)
                if isinstance(val, str):
                    values[name] = val
    except OSError:
        pass
    return values


def load_windows_env() -> dict[str, str]:
    """Return process env overlaid with fresh Machine and User Windows registry env."""
    env = os.environ.copy()
    machine = _read_reg_env(
        winreg.HKEY_LOCAL_MACHINE,
        r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
    )
    user = _read_reg_env(winreg.HKEY_CURRENT_USER, r"Environment")
    for k, v in machine.items():
        if k.upper() != "PATH" and v:
            env[k] = v
    for k, v in user.items():
        if k.upper() != "PATH" and v:
            env[k] = v
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def acquire_single_instance() -> int | None:
    """Create a named Windows mutex; return handle if first instance, else None."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, True, MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return None
    return handle
