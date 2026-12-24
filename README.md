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

### 8. Skydive-Inspired 3D Plasma Orb, Pill Bar, Screen Drawings & Inline Confirm Tooltip (`orb.py`, `popup.py`, `overlay.py`)
* **Top-center 3D plasma filament orb** ([`orb.py`](orb.py)): Always-on-top, capture-excluded (`WDA_EXCLUDEFROMCAPTURE`), draggable native Win32 layered window (`UpdateLayeredWindow` with per-pixel alpha) rendering swirling neon magenta/violet/cyan 3D plasma filaments, radial bloom aura, and a frosted status pill (`Idle`, `Listening`, `Thinking`, `Working`, `Confirm`, `Error`). Click the orb (or press `Ctrl+Alt+Space`) to toggle the **"Ask Anything...."** pill bar; UI preferences and dragged orb position persist in `%USERPROFILE%\.freefall\ui.json`.
* **"Ask Anything...." glowing pill bar** ([`popup.py`](popup.py)): Native rounded cyan→obsidian→violet gradient pill with a glowing cyan upward chevron button that expands an upward drawer (mode pill, mic toggle, Log/Runs, quick macros, action history, and `Allow`/`Always`/`Deny` confirm strip).
* **Transparent `ink.draw` screen overlay & floating captions** ([`overlay.py`](overlay.py)): Full-screen click-through, capture-excluded canvas rendering `circle`, `rect`, `arrow`, `label`, `step`, `answer`, and `clear` events from both standard dispatch and Gemini Live, plus borderless floating `say` captions directly below the top orb (`Show Screen Drawings` toggle in tray menu).
* **Inline target-anchored confirmation tooltip** ([`overlay.py`](overlay.py), [`tray_icon.py`](tray_icon.py)): Sleek clickable black pill anchored beside the target `(x, y)` coordinates (or centered below the top orb for keyboard shortcuts). Registers temporary one-shot global hotkeys **`Alt+Y`** (`Allow`), **`Alt+A`** (`Always`), and **`Alt+N`** (`Deny`) **only while a confirmation is pending**, then unregisters them immediately afterward.

### 9. OpenJarvis-Inspired Local AI Upgrades (`tts.py`, `router.py`, `memory_store.py`, `skills_mcp.py`)
* **Kokoro local neural TTS (CUDA GPU)** ([`tts.py`](tts.py)): Uses `kokoro-onnx` with `onnxruntime-gpu==1.23.2` (`kokoro-v1.0.fp16-gpu.onnx` + `voices-v1.0.bin` in `%USERPROFILE%\.freefall\models\kokoro\`) and pip CUDA 12 / cuDNN 9 DLLs auto-loaded for natural 100% offline speech (**`~338 ms`** short / **`~1.07 s`** long on RTX 3050, **10× faster than CPU**), with automatic fallback to Windows `SAPI.SpVoice`. Toggle in tray → **Assistant → Kokoro Neural TTS (GPU)**.
* **Smart hybrid local router** ([`router.py`](router.py)): Routes non-GUI requests (time/date, math, CPU/RAM/battery/disk status, weather, local file read/summarize, pure text Q&A via local Ollama `qwen2.5-coder:7b`) directly without taking screenshots or spending cloud vision tokens. GUI commands automatically pass through to Freefall's planner. Toggle in tray → **Assistant → Smart Local Router**.
* **Persistent memory & approval store** ([`memory_store.py`](memory_store.py)): SQLite database at `%USERPROFILE%\.freefall\memory.sqlite`:
  * Say or type *"remember that ..."*, *"forget ..."*, or *"what do you remember?"* — relevant memories are automatically attached to future GUI and local prompts.
  * Clicking **Always** (or pressing **`Alt+A`**) on a confirmation stores a canonical rule (never wildcarding unrestricted clicks or arbitrary `type` commands) so safe repeated actions auto-approve. Manage rules in tray → **Assistant → Clear Always-Allow Rules**.
* **Built-in MCP server & natural-language tool calling** ([`skills_mcp.py`](skills_mcp.py), [`mcp_builtin.py`](mcp_builtin.py), [`router.py`](router.py)):
  * Auto-seeds `freedive-core` in `%USERPROFILE%\.freefall\mcp_servers.json` with 8 zero-API-key tools: `fs_list`, `fs_read`, `fs_search`, `web_search` (DuckDuckGo), `git_status`, `git_log`, `github_repo_info`, and `system_status`.
  * `SmartRouter` automatically exposes **all** connected MCP tools (including any external server you add, such as OpenJarvis or `@modelcontextprotocol/server-filesystem`) to OpenRouter tool calling (`google/gemini-3.5-flash-lite`), so you can ask in plain English (*"what files are in my Downloads?"*, *"how many stars does walidboulanouar/freefall have?"*, *"search the web for ..."*) without typing `mcp <server> <tool> {json}`.
  * Explicit `mcp <server> <tool> {json}` still works, and `npx` auto-resolves to `npx.cmd` on Windows. Reload live from tray → **Assistant → Reload Skills & MCP**.
* **Learning / trace optimization** ([`learning/`](learning/)):
  * Mines `%USERPROFILE%\freefall-cli\runs\*.jsonl` and `app.log` to track tokens, estimated USD cost, latency, and estimated energy (Wh / J) per task, flag premature `step_done` / misrouted queries / high mouse-interrupt runs, tune router timeouts (`%USERPROFILE%\.freefall\learning_state.json`), and propose new Markdown skills (`%USERPROFILE%\.freefall\learning_report.md`).
  * Run from tray → **Assistant → Run Learning & Open Report**, ask *"learning report"* / *"cost and energy stats"*, promote any suggestion with *"promote skill `<name>`"*, or run `python -m learning`.
* **Deep research & local document indexing** ([`research/`](research/)):
  * **PDF reader** (`pdf_read`): page-by-page extraction via `pypdf` with `[file.pdf p.N]` citations.
  * **Knowledge index** (`kb_index`, `kb_search`): incremental SQLite FTS5 index at `%USERPROFILE%\.freefall\knowledge.sqlite` with BM25 search and citations across PDFs, Markdown, TXT, Python, HTML, and CSV (skips `.env`/keys/`.venv`/`node_modules`).
  * **Multi-hop web research** (`deep_research`): plans 2–3 focused queries, fetches top web pages in parallel, writes a numbered cited Markdown brief to `%USERPROFILE%\.freefall\research\`, and speaks a crisp 2-sentence summary. Open via tray → **Assistant → Open Research Folder**.
* **Code / Shell sandbox** ([`sandbox.py`](sandbox.py)):
  * Safe direct execution of Python (`python: <code>`) and PowerShell (`shell: <cmd>`) inside an isolated working directory (`%USERPROFILE%\.freefall\sandbox_work`), with API keys/secrets scrubbed from child env, `15 s` timeout, hard blocks for destructive commands, and **`LIVE+ASK` / `Always` (`Alt+A`)** approval gating.
  * Exposed as read-only MCP tools `shell_exec` and `code_interpreter` (**15** total tools on `freedive-core`); mutating commands always require explicit confirmation.

### 10. OpenUltron-Inspired Upgrades (`llm_router.py`, `voice_id.py`, `wake_word.py`, `ghost_cursor.py`)
* **Free NVIDIA Nemotron + auto-failover router** ([`llm_router.py`](llm_router.py)): Chains **NVIDIA free Nemotron (`NVIDIA_API_KEY`) → OpenRouter `:free` models → OpenRouter `gemini-3.5-flash-lite` → local Ollama**, with 60 s cooldown on HTTP 429/5xx/missing keys and live MCP tool-calling support. Customize in `%USERPROFILE%\.freefall\providers.json` (tray → **Assistant → Edit Providers JSON**).
* **Local Voice ID / speaker verification** ([`voice_id.py`](voice_id.py)): WeSpeaker ResNet34 ONNX (`voxceleb_resnet34_LM.onnx`, 25 MB, pure-numpy 80-bin Fbank) learns **your** voice locally from 3 short spoken phrases (`%USERPROFILE%\.freefall\voiceprint.npy`, never leaves your PC) and ignores TV/strangers. Enroll via tray → **Assistant → Enroll My Voice** or say *"learn my voice"*.
* **True acoustic wake word (`openWakeWord` ONNX)** ([`acoustic_wake.py`](acoustic_wake.py)): Pure-`numpy` + `onnxruntime` (`CPUExecutionProvider`) streaming pipeline (`melspectrogram.onnx` → `embedding_model.onnx` → `hey_jarvis_v0.1.onnx` / `alexa_v0.1.onnx` / `hey_mycroft_v0.1.onnx`, ~<2% CPU, zero Whisper involved while idle). Plays a crisp chime on trigger, then captures one command with `whisper:turbo` + Voice ID and returns to silent standby. Select in tray → **Assistant → Acoustic Wake Word (ONNX)**.
* **Media & system control tools** ([`system_control.py`](system_control.py)): Instant zero-vision-token Windows controls — exact CoreAudio volume get/set/adjust/mute, media play/pause/next/prev/stop, WMI laptop brightness, screenshot-to-clipboard + save, lock PC, confirm-gated sleep, and instant known-app launch (`chrome`, `vscode`, `terminal`, `settings`, `spotify`, etc.). Exposed both via instant router regexes and as MCP tools (**21** total on `freedive-core`).
* **Offline Legacy Whisper Wake Word (`"Hey Nandi"`)** ([`wake_word.py`](wake_word.py)): Optional Whisper-transcript wake matcher (English & Devanagari `"हे नंदी"`). Toggle via tray → **Assistant → Legacy Whisper Wake ("Hey Nandi")**.
* **Animated AI Ghost Cursor** ([`ghost_cursor.py`](ghost_cursor.py)): Capture-excluded, click-through 32-bit layered pointer cursor that smoothly glides (cubic ease-out) to each click target before fading out. Toggle via tray → **Show AI Ghost Cursor**.

### 11. Jiwa-Inspired Window, Tab, Hinglish, Context & Grammar Wake Upgrades (`window_control.py`, `browser_tabs.py`, `hinglish.py`, `context_memory.py`, `nandi_wake.*`)
* **Instant window & layout control** ([`window_control.py`](window_control.py)): Pure-`ctypes` Win32 window snapping (`snap left/right`), **side-by-side** / **2×2 grid** tiling, **swap windows**, **undo layout**, multi-monitor targeting, DWM invisible-border compensation, and `min/max/restore/close`.
* **Zero-vision browser tab control** ([`browser_tabs.py`](browser_tabs.py)): Instant `new tab`, `reopen tab`, `switch tab` (`next`/`prev`/`last`/`1..8`), and single-tab close (`current`/`last`/`index:N`). Bulk closes (`all`/`others`/`left`/`right`) always ask confirmation first.
* **Hindi / Hinglish normalizer & transliterator** ([`hinglish.py`](hinglish.py)): Converts Devanagari and Hinglish phrases (`"Chrome aur Notepad side by side laga do"`, `"pichhla layout wapas lao"`, `"awaaz badhao"`, `"dusra tab band karo"`, `"स्क्रीनशॉट लो"`) into canonical commands for instant local routing.
* **Short-term `ContextMemory` + PII/secret scrubber** ([`context_memory.py`](context_memory.py)): Tracks the last 16 exchanges and recently opened apps (30-min rolling window) while dropping/redacting passwords, API keys, OTPs, emails, and long card numbers. Attached to router and GUI prompts so *"set that image"* or *"both side by side"* resolves automatically.
* **Custom `"Hey Nandi"` Windows Grammar Wake Word** ([`nandi_wake.py`](nandi_wake.py), [`nandi_wake.ps1`](nandi_wake.ps1), [`nandi_wake.json`](nandi_wake.json)): Uses Windows `System.Speech.Recognition` constrained `Choices` grammar locally (~0% CPU, zero Whisper hallucinations, works offline without training). Supports bare `"hey nandi"` and direct phrases like `"hey nandi open chrome"` or `"hey nandi volume up"`. Select in tray → **Assistant → Acoustic Wake Word (ONNX) → Hey Nandi (Windows Grammar)**.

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
| `mcp_builtin.py` | Built-in zero-key MCP server (23 tools: filesystem, web search, git/GitHub, system, wallpaper, PDF, KB, deep research, read-only sandbox, volume/media/brightness/screenshot/app-launch/lock, window & tab control) |
| `window_control.py` | Pure-`ctypes` Win32 snapping, side-by-side/grid tiling, swap, undo layout, multi-monitor |
| `browser_tabs.py` | Fast browser tab actions (`new`, `reopen`, `switch`, single close; confirm-gated bulk closes) |
| `hinglish.py` | Devanagari→Latin transliterator and Hindi/Hinglish command normalizer |
| `context_memory.py` | Short-term dialogue/app `ContextMemory` with PII/secret redaction |
| `nandi_wake.py` | Custom `"Hey Nandi"` wake detector via Windows `System.Speech.Recognition` grammar (`nandi_wake.ps1` + `nandi_wake.json`) |
| `system_control.py` | Instant Windows CoreAudio volume, media keys, WMI brightness, screenshot, lock, confirm-gated sleep & app launcher |
| `acoustic_wake.py` | True acoustic `openWakeWord` ONNX wake detector (`Hey Jarvis`, `Alexa`, `Hey Mycroft`) |
| `sandbox.py` | Approval-gated, secret-scrubbed Python & PowerShell sandbox (`code_interpreter`, `shell_exec`) |
| `llm_router.py` | Multi-provider failover router (`NVIDIA free Nemotron` → `OpenRouter :free` → `Gemini` → `Ollama`) |
| `voice_id.py` | Local WeSpeaker ResNet34 ONNX speaker verification (`voiceprint.npy`) |
| `wake_word.py` | Offline `"Hey Nandi"` wake-word matcher & prefix stripper |
| `ghost_cursor.py` | Capture-excluded, click-through glowing AI ghost cursor |
| `research/` | PDF reader (`pypdf`), SQLite FTS5 knowledge index, and multi-hop cited web research |
| `learning/` | Trace miner, cost/latency/energy estimator, routing tuner, and skill suggester (`python -m learning`) |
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
