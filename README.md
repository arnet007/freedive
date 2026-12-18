# Freefall Windows Tray & Voice Companion

Custom Windows desktop companion built on top of [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall) (`v0.3.0`, cloned in `C:\Users\sumit\freefall-cli`), adding a system tray icon, capture-excluded floating popup, persistent local speech worker, Windows UI Automation, and Live realtime voice mode.

## Features Added

### 1. System Tray Icon & Skydive-Style Floating Popup (`C:\Users\sumit\freefall-tray`)
* **Multi-state Win32 tray icon** ([`tray_icon.py`](tray_icon.py)): Changes color by state (`idle`, `listening`, `thinking`, `acting`, `confirm`, `error`), with a right-click menu for modes, TTS, runs folder, and controls.
* **Always-on-top floating pill** ([`popup.py`](popup.py)):
  * **Capture-excluded (`WDA_EXCLUDEFROMCAPTURE`):** Invisible to `mss` screen captures so Freefall's vision model sees cleanly through the popup.
  * **Click-through while acting (`WS_EX_TRANSPARENT` + `alpha = 0.55`):** Passes mouse clicks straight through during `thinking` and `acting`, then restores full solid clickability on `listening`, `idle`, `confirm`, or `error`.
  * **Inline confirmation bar:** Displays `[confirm]` prompts with **Allow / Deny** buttons without requiring a terminal window.
  * **Quick text bar:** Type and submit commands directly from the popup.

### 2. Persistent Local Voice Worker (`worker.py` + `runner.py`)
* Runs a single long-lived worker process over a loopback TCP control socket (`stdin=DEVNULL` to avoid Windows pipe deadlocks).
* Keeps the local ONNX speech model (`whisper:turbo`) warm in RAM across commands so back-to-back voice requests start immediately without reloading weights.
* Reloads `C:\Users\sumit\.config\freefall\config.toml` automatically when modified.

### 3. Spoken Replies (TTS), Push-to-Talk, and Abort Controls
* **Windows SAPI TTS** ([`tts.py`](tts.py)): Speaks Freefall's `say "..."` replies asynchronously without blocking the UI (`Speak Replies (TTS)` toggle in tray menu).
* **Global Hotkeys:**
  * `Ctrl+Alt+Space` — Show / Hide floating popup
  * `Ctrl+Alt+P` — Push-to-Talk once (listens for one spoken command, runs it, then stops mic)
  * `Ctrl+Alt+M` — Start / Stop continuous voice listening loop
  * `Ctrl+Alt+L` — Start Gemini Live realtime voice + screen mode
  * `Ctrl+Alt+X` — Abort current task immediately (in addition to `Esc` twice)

### 4. Windows UI Automation (`ax_win.py` in `C:\Users\sumit\freefall-cli`)
* Pure `ctypes` COM vtable integration with `UIAutomationCore.dll` (`IUIAutomation`) in `C:\Users\sumit\freefall-cli\src\freefall\act\ax_win.py`, wired into `cli.py` and `worker.py`.
* Resolves UI elements at the cursor/target (`Button`, `TextField`, `Window`, etc.) while skipping text on password fields (`CurrentIsPassword`).

### 5. Windows Prompt & Task Store Hygiene (`freefall-cli`)
* Enhanced `_WINDOWS_SHORTCUTS` in `C:\Users\sumit\freefall-cli\src\freefall\brain\prompt.py` with Windows guidance (`shell:downloads` / `Ctrl+J` over split `Desktop` vs. `OneDrive\Desktop`, waiting for Save dialogs before typing filenames, and `win+d` after setting wallpaper).
* [`worker.py`](worker.py) automatically marks completed/aborted tasks `done` in `C:\Users\sumit\.freefall\tasks.sqlite` so stale tasks do not accumulate in future prompts.

### 6. Live Realtime Voice Bridge (`live_bridge.py`)
* Local `Session` subclass (`WindowsLiveSession`) connecting Freefall's `LiveAgent` (`gemini-live:gemini-live-1`) to Windows `SendInput`, `mss` screen capture, and 24 kHz `sounddevice` mic input + audio playback.

---

## Launchers & Files

| Path | Purpose |
|---|---|
| `app.py` | Main tray + popup coordinator |
| `popup.py` | Floating borderless Tkinter UI (`WDA_EXCLUDEFROMCAPTURE`, `WS_EX_TRANSPARENT`) |
| `tray_icon.py` | Win32 `Shell_NotifyIcon` tray icon, menu, and global hotkeys |
| `worker.py` | Persistent Freefall worker process (`whisper:turbo` kept hot in RAM) |
| `runner.py` | Loopback TCP supervisor for `worker.py` |
| `tts.py` | Non-blocking Windows `SAPI.SpVoice` speaker |
| `live_bridge.py` | Windows adapter for Freefall `LiveAgent` realtime voice |
| `env_utils.py` | Windows Registry env loader (`OPENROUTER_API_KEY`, `GEMINI_API_KEY`) & single-instance mutex |
| `launch.cmd` | Launches `app.py` via `pythonw.exe` (used by Desktop shortcut `Freefall Voice.lnk`) |

## Active Configuration (`C:\Users\sumit\.config\freefall\config.toml`)
* **Planner (`provider`):** `openrouter:anthropic/claude-sonnet-5.5`
* **Safety / Voice Decider (`decider`):** `structured:openrouter:google/gemini-2.5-flash-lite`
* **Local Speech-to-Text (`stt`):** `whisper:turbo`
* **Limits:** `max_turns = 30`, `max_seconds = 240.0`

## How to Run
Double-click **Freefall Voice** on your Desktop or run:
```cmd
C:\Users\sumit\freefall-tray\launch.cmd
```
Pass `--listen` to start continuous listening automatically on launch.
