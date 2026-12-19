"""Windows Startup folder shortcut helper for Freedive."""

from __future__ import annotations

import os
from pathlib import Path

from env_utils import APP_DIR

SHORTCUT_NAME = "Freedive.lnk"


def startup_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        return Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / SHORTCUT_NAME
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / SHORTCUT_NAME


def is_startup_enabled() -> bool:
    return startup_shortcut_path().exists()


def set_startup_enabled(enabled: bool) -> bool:
    """Create or remove the Windows Startup shortcut. Returns the resulting state."""
    lnk = startup_shortcut_path()
    if not enabled:
        if lnk.exists():
            lnk.unlink()
        return False

    import win32com.client

    lnk.parent.mkdir(parents=True, exist_ok=True)
    target = APP_DIR / "launch.cmd"
    shell = win32com.client.Dispatch("WScript.Shell")
    shortcut = shell.CreateShortcut(str(lnk))
    shortcut.TargetPath = str(target)
    shortcut.WorkingDirectory = str(APP_DIR)
    shortcut.Description = "Freedive — Freefall Windows Tray & Voice Companion"
    shortcut.WindowStyle = 7  # Minimized so no flash of cmd window
    shortcut.Save()
    return True
