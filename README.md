# Freedive — Freefall Windows Tray & Voice Companion

> Built on top of **[Freefall](https://github.com/walidboulanouar/freefall)** (`v0.3.0`) by **[Walid Boulanouar](https://github.com/walidboulanouar)**. All core agent planning, safety gating, speech pipelines, Live realtime engine, and Windows input/capture architecture come from upstream [walidboulanouar/freefall](https://github.com/walidboulanouar/freefall).

Custom Windows desktop companion (`freedive`, local tray workspace `%USERPROFILE%\freefall-tray` + forked enhancements on `%USERPROFILE%\freefall-cli`) adding a system tray icon, capture-excluded floating popup, persistent local speech worker, Windows UI Automation, and Live realtime voice mode.

## Features Added

### 1. System Tray Icon & Skydive-Style Floating Popup (`%USERPROFILE%\freefall-tray`)
* **Multi-state Win32 tray icon** ([`tray_icon.py`](tray_icon.py)): Changes color by state (`idle`, `listening`, `thinking`, `acting`, `confirm`, `error`), with a right-click menu for modes, TTS, runs folder, and controls.
* **Always-on-top floating pill** ([`popup.py`](popup.py)):
  * **Capture-excluded (`WDA_EXCLUDEFROMCAPTURE`):** Invisible to `mss` screen captures so Freefall's vision model sees cleanly through the popup.
  * **Click-through while acting (`WS_EX_TRANSPARENT` + `alpha = 0.55`):** Passes mouse clicks straight through during `thinking` and `acting`, then restores full solid clickability on `listening`, `idle`, `confirm`, or `error`.
  * **Inline confirmation bar:** Displays `[confirm]` prompts with **Allow / Deny** buttons without requiring a terminal window.
  * **Quick text bar:** Type and submit commands directly from the popup.

### 2. Persistent Local Voice Worker (`worker.py` + `runner.py`)
* Runs a single long-lived worker process over a loopback TCP control socket (`stdin=DEVNULL` to avoid Windows pipe deadlocks).
* Keeps the local ONNX speech model (`whisper:turbo`) warm in RAM across commands so back-to-back voice requests start immediately without reloading weights.
* Reloads `%USERPROFILE%\.config\freefall\config.toml` automatically when modified.

### 3. Spoken Replies (TTS), Push-to-Talk, and Abort Controls
* **Windows SAPI TTS** ([`tts.py`](tts.py)): Speaks Freefall's `say "..."` replies asynchronously without blocking the UI (`Speak Replies (TTS)` toggle in tray menu).
* **Global Hotkeys:**
  * `Ctrl+Alt+Space` — Show / Hide floating popup
  * `Ctrl+Alt+P` — Push-to-Talk once (listens for one spoken command, runs it, then stops mic)
  * `Ctrl+Alt+M` — Start / Stop continuous voice listening loop
  * `Ctrl+Alt+L` — Start Gemini Live realtime voice + screen mode
  * `Ctrl+Alt+X` — Abort current task immediately (in addition to `Esc` twice)
  * `Alt+Y` / `Alt+A` / `Alt+N` — Allow / Always Allow / Deny pending confirmation (active **only** while confirmation tooltip is open)

### 4. Windows UI Automation (`ax_win.py` in `%USERPROFILE%\freefall-cli`)
* Pure `ctypes` COM vtable integration with `UIAutomationCore.dll` (`IUIAutomation`) in `%USERPROFILE%\freefall-cli\src\freefall\act\ax_win.py`, wired into `cli.py` and `worker.py`.
* Resolves UI elements at the cursor/target (`Button`, `TextField`, `Window`, etc.) while skipping text on password fields (`CurrentIsPassword`).

### 5. Windows Prompt & Task Store Hygiene (`freefall-cli`)
* Enhanced `_WINDOWS_SHORTCUTS` in `%USERPROFILE%\freefall-cli\src\freefall\brain\prompt.py` with Windows guidance (`shell:downloads` / `Ctrl+J` over split `Desktop` vs. `OneDrive\Desktop`, waiting for Save dialogs before typing filenames, and `win+d` after setting wallpaper).
* [`worker.py`](worker.py) automatically marks completed/aborted tasks `done` in `%USERPROFILE%\.freefall\tasks.sqlite` so stale tasks do not accumulate in future prompts.

### 6. Live Realtime Voice Bridge (`live_bridge.py`)
* Local `Session` subclass (`WindowsLiveSession`) connecting Freefall's `LiveAgent` (`gemini-live:gemini-live-1`) to Windows `SendInput`, `mss` screen capture, foreground Windows UI Automation (`ax.query`), and 24 kHz `sounddevice` mic input + audio playback.
* Automatically flushes partial user transcripts, stops cleanly on Gemini quota errors (`code=1011`) or repeated refusal loops, and labels `DRY-RUN simulated` mode clearly.

### 7. Desktop Polish, Profiles & Click Feedback (`profiles.py`, `ripple.py`, `startup.py`)
* **OpenRouter balance & Profile switcher** ([`profiles.py`](profiles.py)): Displays remaining OpenRouter credits right in the tray menu with **Refresh OpenRouter Balance**, and switches `config.toml` between **Cloud Accurate** (`claude-sonnet-5.5`), **Cloud Fast** (`gemini-3.5-flash-lite`), and **Local (Ollama)** (auto-detects installed models).
* **Click-target ripple overlay** ([`ripple.py`](ripple.py)): Draws a brief capture-excluded, click-through ring at target screen coordinates for pointer actions (`Show Click Ripple` toggle in tray menu).
* **Action History & Quick Action macros** ([`popup.py`](popup.py)): Collapsible recent-actions drawer (`▾`) with **Open Log** / **Runs** buttons plus 1-click quick action pills (`New Tab`, `Close Tab`, `Desktop`, `Set Wallpaper`; customizable via `%USERPROFILE%\.freefall\macros.json`).
* **Start with Windows** ([`startup.py`](startup.py)): Creates/removes `Freedive.lnk` in your Windows Startup folder directly from the tray menu.

### 8. Skydive-Inspired Compact Orb, Screen Drawings & Inline Confirm Tooltip (`orb.py`, `overlay.py`)
* **Top-center compact pulsing orb** ([`orb.py`](orb.py)): Always-on-top, capture-excluded (`WDA_EXCLUDEFROMCAPTURE`), draggable translucent orb with a compact status pill underneath (`Idle`, `Listening`, `Working`, `Confirm`, `Error`) and quick stop (`■`) / PTT (`●`) dot. Click the orb or press `Ctrl+Alt+Space` to toggle the full popup card. UI toggles (`Compact Orb Mode`, `Show Screen Drawings`, `Show Click Ripple`) and orb position persist in `%USERPROFILE%\.freefall\ui.json`.
* **Transparent `ink.draw` screen overlay & floating captions** ([`overlay.py`](overlay.py)): Full-screen click-through, capture-excluded canvas rendering `circle`, `rect`, `arrow`, `label`, `step`, `answer`, and `clear` events from both standard dispatch and Gemini Live, plus borderless floating `say` captions directly below the top orb (`Show Screen Drawings` toggle in tray menu).
* **Inline target-anchored confirmation tooltip** ([`overlay.py`](overlay.py), [`tray_icon.py`](tray_icon.py)): Sleek clickable black pill anchored beside the target `(x, y)` coordinates (or centered below the top orb for keyboard shortcuts). Registers temporary one-shot global hotkeys **`Alt+Y`** (`Allow`), **`Alt+A`** (`Always`), and **`Alt+N`** (`Deny`) **only while a confirmation is pending**, then unregisters them immediately afterward.

### 9. OpenJarvis-Inspired Local AI Upgrades (`tts.py`, `router.py`, `memory_store.py`, `skills_mcp.py`)
* **Kokoro local neural TTS** ([`tts.py`](tts.py)): Uses `kokoro-onnx` (`kokoro-v1.0.int8.onnx` + `voices-v1.0.bin` in `%USERPROFILE%\.freefall\models\kokoro\`) for natural offline spoken replies via `sounddevice`, with automatic fallback to Windows `SAPI.SpVoice`. Toggle in tray → **Assistant → Kokoro Neural TTS**.
* **Smart hybrid local router** ([`router.py`](router.py)): Routes non-GUI requests (time/date, math, CPU/RAM/battery/disk status, weather, local file read/summarize, pure text Q&A via local Ollama `qwen2.5-coder:7b`) directly without taking screenshots or spending cloud vision tokens. GUI commands automatically pass through to Freefall's planner. Toggle in tray → **Assistant → Smart Local Router**.
* **Persistent memory & approval store** ([`memory_store.py`](memory_store.py)): SQLite database at `%USERPROFILE%\.freefall\memory.sqlite`:
  * Say or type *"remember that ..."*, *"forget ..."*, or *"what do you remember?"* — relevant memories are automatically attached to future GUI and local prompts.
  * Clicking **Always** (or pressing **`Alt+A`**) on a confirmation stores a canonical rule (never wildcarding unrestricted clicks or arbitrary `type` commands) so safe repeated actions auto-approve. Manage rules in tray → **Assistant → Clear Always-Allow Rules**.
* **Skills catalog & MCP stdio bridge** ([`skills_mcp.py`](skills_mcp.py)):
  * Markdown skills (`agentskills.io`-style frontmatter) live in `%USERPROFILE%\.freefall\skills\` (auto-seeds `set-wallpaper.md`, `find-download.md`, `system-status.md`).
  * Pure-Python stdio JSON-RPC 2.0 MCP client configured via `%USERPROFILE%\.freefall\mcp_servers.json` (connect OpenJarvis or any external MCP server, then invoke `mcp <server> <tool> {json}`). Reload live from tray → **Assistant → Reload Skills & MCP**.

### 10. Neural HUD Desktop GUI (`web_ui.py`, `web/index.html`)
* Full Skydive-style obsidian/violet/cyan Neural HUD with 3D animated plasma filament orb, glowing command pill bar, quick action chips, slide-over Session Log drawer, live `LIVE+ASK` confirmation banner (`Allow`/`Always`/`Deny`), and Core & Controls modal (profile switcher, balance, router/TTS/overlay toggles, skills/MCP reload).
* Served strictly on `127.0.0.1` via Python stdlib HTTP + Server-Sent Events (SSE) with zero extra dependencies; launches in a chromeless Edge/Chrome `--app=` window from tray → **Open Neural HUD (GUI)** or `app.py --gui`.

---

## Launchers & Files

| Path | Purpose |
|---|---|
| `app.py` | Main tray + popup coordinator |
| `orb.py` | Top-center translucent pulsing orb, compact status pill, and `%USERPROFILE%\.freefall\ui.json` prefs |
| `overlay.py` | Click-through `ink.draw` canvas, floating `say` captions, and target-anchored confirm tooltip |
| `popup.py` | Floating borderless Tkinter UI (`WDA_EXCLUDEFROMCAPTURE`, `WS_EX_TRANSPARENT`, macros, history) |
| `tray_icon.py` | Win32 `Shell_NotifyIcon` tray icon, menu, and global hotkeys |
| `worker.py` | Persistent Freefall worker process (`whisper:turbo` kept hot in RAM) |
| `runner.py` | Loopback TCP supervisor for `worker.py` |
| `tts.py` | Non-blocking Kokoro ONNX neural TTS with Windows `SAPI.SpVoice` fallback |
| `router.py` | Smart hybrid router (direct tools + local Ollama) avoiding vision tokens for non-GUI requests |
| `memory_store.py` | Persistent SQLite memories and `Always allow` approval rules |
| `skills_mcp.py` | Markdown skills catalog (`%USERPROFILE%\.freefall\skills`) and stdio MCP client |
| `web_ui.py` | Loopback `127.0.0.1` HTTP + SSE server and `--app=` launcher for the Neural HUD |
| `web/index.html` | Skydive-style Neural HUD with 3D plasma orb, glowing pill bar, and live Session Log |
| `live_bridge.py` | Windows adapter for Freefall `LiveAgent` realtime voice + `ax.query` |
| `profiles.py` | OpenRouter balance fetcher & Cloud/Local `config.toml` profile switcher |
| `ripple.py` | Capture-excluded, click-through pointer ripple overlay |
| `startup.py` | Windows Startup folder shortcut toggle |
| `env_utils.py` | Windows Registry env loader (`OPENROUTER_API_KEY`, `GEMINI_API_KEY`) & single-instance mutex |
| `launch.cmd` | Launches `app.py` via `pythonw.exe` (used by Desktop/Startup shortcuts) |

## Active Configuration (`%USERPROFILE%\.config\freefall\config.toml`)
* **Planner (`provider`):** `openrouter:anthropic/claude-sonnet-5.5`
* **Safety / Voice Decider (`decider`):** `structured:openrouter:google/gemini-3.5-flash-lite`
* **Local Speech-to-Text (`stt`):** `whisper:turbo`
* **Limits:** `max_turns = 30`, `max_seconds = 240.0`

## How to Run
Double-click **Freefall Voice** on your Desktop or run:
```cmd
%USERPROFILE%\freefall-tray\launch.cmd
```
Pass `--listen` to start continuous listening automatically on launch.

---

## Known Limitations & Mode Selection

### When to Use Which Voice Mode
* **PTT / Continuous `whisper:turbo` (`Ctrl+Alt+P` / `Ctrl+Alt+M`):** Recommended for multi-step UI tasks, form fills, file/Downloads navigation, Windows Photos, and image-gallery/wallpaper workflows. Uses `openrouter:anthropic/claude-sonnet-5.5` step-by-step and does not trigger content-safety refusals on photo galleries.
  * Prefer **`Ctrl+Alt+P` (Hold-to-Talk)** for long multi-clause commands so pauses mid-sentence do not split a single request into separate utterances (`task_from_partial` / `needs_replan`).
* **Gemini Live Realtime (`Ctrl+Alt+L`):** Best for fast conversational queries, quick single actions, navigation, or delegating complex tasks (`"delegate this to the planner"`).

### Observed Limitations
1. **Gemini Live refusal lock (`"I'm just a language model and can't help with that."`):**
   * Gemini Live (`gemini-live:gemini-live-1`) applies Google's built-in audio/vision safety filters (for example when browsing celebrity/person photo galleries or unsupported capabilities).
   * Once emitted inside a Live WebSocket session, that refusal stays in the conversation context and repeats on subsequent turns. **Fix:** Toggle **`Ctrl+Alt+L` off and back on** to start a fresh WebSocket session (or use `Ctrl+Alt+P` for gallery/photo workflows).
2. **Gemini Live unexecuted claims:**
   * Because Live is an audio-first realtime model, it can occasionally speak a completion message (*"Done / saved"*) without actually invoking `act` or `task("delegate", ...)`. Explicitly asking it to *"use delegate"* or switching to **`Ctrl+Alt+P`** avoids this.
3. **`0`-byte `.jsonl` files & Live logging:**
   * `runs/*.jsonl` files are opened when `Listening (whisper:turbo)` begins (`worker.py`) and only written after speech is transcribed. Cancelling or switching into `Ctrl+Alt+L` before speaking leaves a `0`-byte `.jsonl` file behind.
   * Live realtime sessions do not create `runs/*.jsonl` logs; their actions and model speech are written to `worker.log` instead (`[detail] Live act: ...`, `[detail] Live: ...`), and Google `inputTranscription` chunks may omit `finished: true` so `[heard]` lines may not appear for user Live turns.
4. **Mouse movement right after `LIVE+ASK` confirmation:**
   * Clicking **Allow** restores foreground focus to the previous app, but moving the cursor immediately afterward triggers `user mouse_move` interrupts while the planner is starting Turn 2. Pausing hand movement briefly after clicking **Allow** (or using **`LIVE`** mode) avoids unintended mid-turn pauses.

---

## Credits & Upstream Attribution

* **Upstream project:** [**walidboulanouar/freefall**](https://github.com/walidboulanouar/freefall) ([Releases](https://github.com/walidboulanouar/freefall/releases)) — Created by [@walidboulanouar](https://github.com/walidboulanouar).
* **Freedive** builds upon Freefall's desktop control engine, streaming planner, safety gate, voice/STT pipeline, and Gemini Live realtime agent to deliver an integrated Windows system tray, Skydive-style capture-excluded floating popup, persistent warm voice worker, and Windows UI Automation bridge.
* **Modified Freefall CLI branch:** [`freefall-windows-enhancements`](https://github.com/arnet007/freedive/tree/freefall-windows-enhancements) (local `%USERPROFILE%\freefall-cli`, `windows-enhancements` branch) contains `ax_win.py`, Windows prompt shortcuts, verifier fixes, and Live grounding improvements.
