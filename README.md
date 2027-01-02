# Desktop Jarvis

A Windows desktop AI assistant powered by the **Gemini Live API** (`gemini-4-live`) with real-time screen vision, direct Chrome DOM control, Windows UI Automation, built-in `Windows.Media.Ocr` fallback, Set-of-Marks (`[1] [2] ...`) visual tagging, a transparent Win32 floating mascot overlay, and a typing-only offline command mode.

---

## Highlights

- **Listen-First Startup & Live Status Indicator:** Opens the microphone and connects to Gemini Live *before* starting background services (DOM bridge, file indexer, clipboard monitor, continuous screen monitor, screen recall, reminders, OCR worker, Start Apps cache). The floating pill and right-click menu show live status:
  - **Green dot** — `Connected` (`Talk or type` / active state)
  - **Amber dot** — `Connecting` (initial connect or reconnecting)
  - **Grey dot** — `Offline` (no internet — typing-only local mode)
- **Operating Modes (`drive` & `background`):**
  - **Drive mode** (default): full desktop, mouse, keyboard, and browser control. Auto-pauses `execute_goal` if you move the mouse or press a key; say *"resume"* / *"continue"* to pick back up.
  - **Background mode:** operates Chrome tabs silently via the extension DOM bridge (e.g., WhatsApp Web send/watch or hidden-tab browsing) without hijacking your cursor or focus.
- **Offline Mode (Typing-Only):** Automatically switches to local command handling (`offline_commands.py`) when the network/DNS is unreachable, then reconnects once Gemini Live is reachable again. Supports local volume/brightness/system controls, app launching, indexed file search, reminders, and local memory. *(Local Vosk voice recognition has been removed; Gemini Live handles all voice transcription online.)*
- **Multi-Layer UI & Web Control:**
  1. **Chrome DOM Bridge (`chrome_extension/` + `jarvis_ext_bridge.py`) / CDP (`jarvis_cdp.py`):** Direct DOM navigation, snapshots, clicking, typing, dropdown selection, scrolling, and file uploads (`DOM.setFileInputFiles`).
  2. **Windows UI Automation (`click_ui_element`, `list_ui_elements`):** Native C++ `FindAllBuildCache` queries with browser document scoping, `IsOffscreen=False` filtering, positional `index`, and `32px` same-label deduplication.
  3. **Built-in Windows OCR (`Windows.Media.Ocr`):** Persistent WinRT background worker with `0.45s` double-checked caching for text inside images, thumbnails, or custom controls.
  4. **Set-of-Marks (`click_tag`):** Numbered pill badges (`[1]`, `[2]`, ...) over clickable controls with stale-tag invalidation after UI changes.
  5. **Screen Coordinates (`click_screen`):** Normalized `0..1000` clicks with grid overlay and before/after visual change verification.
- **Hybrid Speed & Planning Stack:**
  - Direct tool execution for short `1–6` step tasks.
  - Multi-step `execute_goal` planner with hedged/fallback model routing (`gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`, optional `gemini-decision-2` → `gemini-decision-1`, and optional Groq fallback via `GROQ_API_KEY`).
  - Per-turn UI short-circuit cache (`turn_ui_cache`), `12h` install-stamp-validated Start Apps disk cache (`start_apps_cache.json`, skips OneDrive cloud-only `.lnk` placeholders), `15s` Spotify Play/Pause cache, and `5s` taskbar cache.
- **Privacy Pause:** Automatically pauses continuous live-screen streaming on sensitive windows (e.g., `.env`, sign-in, or payment summary screens). Explicit `see_screen` / `screenshot_and_send` calls still work when requested.
- **Indian English & Telugu/Tenglish Support:** Prompt tuning for Indian sites and apps (BookMyShow, Swiggy, Zomato, Blinkit, Amazon, Flipkart, Hotstar, WhatsApp Web, Spotify) and Tenglish/English dictation.

---

## Keyboard Shortcuts & Safety Controls

| Shortcut / Action | Behavior |
| :--- | :--- |
| **`Ctrl+Alt+J`** | Launch Jarvis globally via Start Menu shortcut even when closed *(configurable in Settings → General → Launch Shortcut & Startup)* |
| **`Ctrl+Space`** | Toggle mic mute / unmute globally *(fallbacks: `Ctrl+Alt+J`, `Ctrl+Shift+J`; override via `JARVIS_SUMMON_HOTKEY`)* |
| **`Ctrl+Alt+Space`** | Toggle inline text input bar *(fallback: `Ctrl+Shift+Space`; override via `JARVIS_INPUT_HOTKEY`)* |
| **`Alt+Space`** | Pause / resume Jarvis session *(fallback: `Ctrl+Alt+P`; override via `JARVIS_PAUSE_HOTKEY`)* |
| **`Esc` × 2** | Emergency stop: cancels and forgets all active goals, watches, and queued tool calls, mutes any trailing output from the killed turn, and clears the caption until your next spoken or typed command |
| **Mouse top-left corner** | PyAutoGUI failsafe (`pyautogui.FAILSAFE = True`) |
| **Voice / UI quit** | Say *"Quit Jarvis"* / *"Terminate yourself"*, right-click the mascot → **Quit Jarvis**, or press `Ctrl+C` in the terminal |

> **Note:** Because `Ctrl+Space` is registered globally, it will intercept editor autocomplete (e.g., VS Code / Antigravity IDE) while Jarvis is running. Set `JARVIS_SUMMON_HOTKEY=Ctrl+Alt+J` in `.env` if you want to keep `Ctrl+Space` free for your editor.

---

## Project Structure

| File / Folder | Purpose |
| :--- | :--- |
| `desktop_jarvis.py` | Main Gemini Live session, audio I/O, listen-first startup, deferred service boot, privacy pause, safety guards, and tool declarations |
| `overlay.py` | Transparent floating cloud mascot, live status pill (`Connected` / `Connecting` / `Offline`), mic/speaker controls, inline typing bar, and streaming reply captions |
| `layered_window.py` | Win32 `UpdateLayeredWindow` renderer for non-activating transparent overlay windows |
| `jarvis_menu.py` | Right-click context menu and colored status header |
| `jarvis_hotkeys.py` / `jarvis_shortcuts.py` | Global Win32 hotkeys (`RegisterHotKey`), double-tap `Esc` kill switch, wake-word matcher, and Start Menu `Ctrl+Alt+J` / Startup shortcut manager |
| `jarvis_config.py` | Portable `%APPDATA%\Jarvis-Beta` paths, `.env` loader, UI settings, and API key setup dialog |
| `jarvis_tools.py` | Tool dispatcher, `turn_ui_cache`, Spotify Play/Pause cache, `32px` spatial dedup, and reply sentence deduplication |
| `jarvis_windows.py` | Window/app matching, `12h` Start Apps disk cache (`0x441000` OneDrive skip), browser tab control, and local instant commands |
| `jarvis_whatsapp.py` | Fast WhatsApp send, sequential/fast message deletion, chat watcher, and unread digest |
| `jarvis_cdp.py` / `jarvis_ext_bridge.py` | Chrome DevTools Protocol client and WebSocket bridge (`127.0.0.1:9223`) for `chrome_extension/` |
| `chrome_extension/` | Manifest V3 **Jarvis DOM Bridge** extension (`manifest.json`, `background.js`, `popup.html`, `popup.js`) |
| `jarvis_monitor.py` | Continuous local background screen monitor (ad/intro skip, safe popup dismiss, screen rules) |
| `jarvis_planner.py` / `jarvis_decisions.py` / `jarvis_groq.py` | Multi-step goal planner, decision model router, and optional Groq fallback |
| `jarvis_file_index.py` / `jarvis_embeddings.py` / `disk_assistant.py` | SQLite file index, content/OCR indexing, semantic search, and recent-file lookup |
| `jarvis_state.py` / `jarvis_routines.py` / `jarvis_clipboard_history.py` | Persistent preferences/style/memory, routines, and secret-redacting clipboard history |
| `jarvis_navigation.py` / `jarvis_notifications.py` / `jarvis_system.py` | Conditional watches, GitHub Actions watch, Windows notification analysis, and system/layout controls |
| `offline_commands.py` | Typing-only offline command handler |
| `screen_recall.py` / `screen_xray.py` | Rolling deduped screen timeline and live web X-ray lookup |
| `file_transform.py` / `folder_qa.py` / `doc_maker.py` | File shrink/convert (including `.docx` → `.pdf` via Word COM or ReportLab fallback), PDF page extraction, multi-file Q&A/diff, and `.docx`/`.pptx`/`.xlsx`/`.pdf` creation |
| `reminders.py` / `memory_graph.py` | Persistent reminders with in-memory `winsound` chime and structured long-term memory vault |
| `audio_mixer.py` / `smart_snip.py` / `smart_writer.py` | Per-app audio mixer, smart region/QR snip, and atomic draft/code writer |
| `hologram_view.py` / `holo_layered_window.py` / `hologram_host.py` | Optional 3D hologram recent-files viewer |
| `Jarvis.pyw` / `Launch Jarvis.bat` / `Launch Fast Chrome.bat` | Windowless GUI launcher, double-click launcher, and isolated CDP Chrome launcher |

---

## Setup

### 1. Prerequisites
- **OS:** Windows 10 or Windows 11 (required for Win32 layered overlay, UI Automation, and `Windows.Media.Ocr`).
- **Python:** Python 3.10+ (tested on Python 3.13; `Launch Jarvis.bat` prefers `%LOCALAPPDATA%\Python\bin\pythonw.exe`).

### 2. Install Dependencies
```powershell
pip install -r requirements.txt
```

Optional extras (not required for core usage):
- `fpdf2` — needed if you want `.pdf` creation in `create_document` (Word/PPTX/Excel creation and `.docx` → `.pdf` conversion via Word COM / ReportLab already work without it).

### 3. Configure API Keys
Create a `.env` file in the repository root (or save keys via the first-run setup UI / `--setup`; `.env` is git-ignored):

```env
GEMINI_API_KEY=your_primary_gemini_api_key
GEMINI_API_KEY_2=your_optional_backup_key
GROQ_API_KEY=your_optional_groq_key
```

Common optional environment variables:

| Variable | Default / Purpose |
| :--- | :--- |
| `GEMINI_LIVE_MODEL` | `gemini-4-live` |
| `GEMINI_LIVE_VOICE` | `Aoede` |
| `GEMINI_SILENCE_MS` | `300` (VAD end-of-speech silence threshold in ms) |
| `DESKTOP_PLANNER_MODEL` / `DESKTOP_PLANNER_FALLBACK_MODEL` | `gemini-3.5-flash-lite` / `gemini-3.1-flash-lite` |
| `DESKTOP_DECISION_ENABLED` / `DESKTOP_DECISION_MODELS` | Optional fast DOM/verification decision routing |
| `GROQ_FAST_MODEL` / `GROQ_VISION_MODEL` | Optional Groq fallback model overrides |
| `DESKTOP_LIVE_MAX_DIM` / `DESKTOP_LIVE_QUALITY` | `1280` / `65` (live-screen JPEG size & quality) |
| `DESKTOP_PRIVACY_PAUSE_LIVE` | `1` (pause live frames on sensitive windows) |
| `DESKTOP_GOAL_TIMEOUT` | `300` seconds (per `execute_goal` call) |
| `JARVIS_AUTO_MONITOR` | `1` (enable continuous background monitor) |
| `JARVIS_AUTO_PAUSE_ON_INPUT` | Auto-pause Drive-mode goals on user mouse/key input |
| `JARVIS_ENABLE_ROUTINES` | `0` (set `1` to enable scheduled routines) |
| `JARVIS_SUMMON_HOTKEY` / `JARVIS_INPUT_HOTKEY` / `JARVIS_PAUSE_HOTKEY` | `Ctrl+Space` / `Ctrl+Alt+Space` / `Alt+Space` |
| `JARVIS_CDP_PORT` / `JARVIS_EXT_PORT` | `9222` / `9223` |
| `JARVIS_RECALL_*` | Screen recall retention, poll interval, max entries/RAM, JPEG quality/dim |

### 4. Connect the Chrome Extension (Recommended for Fast DOM & Background Mode)
1. Open `chrome://extensions` in Chrome and enable **Developer mode**.
2. Click **Load unpacked** and select the `chrome_extension/` folder.
3. Start Jarvis once and copy the pairing token from `%APPDATA%\Jarvis-Beta\ext_bridge_token.txt`.
4. Open the **Jarvis DOM Bridge** extension popup and paste the token once.

Alternatively, run `Launch Fast Chrome.bat` to launch an isolated Chrome profile with CDP enabled on `127.0.0.1:9222`.

---

## Running Jarvis

### Quick Launch (Windowless GUI Overlay)
Double-click `Launch Jarvis.bat`, or run:
```powershell
pythonw Jarvis.pyw
```

### Terminal Launch (with Console Logs)
```powershell
python desktop_jarvis.py
```

### CLI Flags (`desktop_jarvis.py` & `Jarvis.pyw`)
- `--fps <0.1..2.0>` — live screen capture rate (default: `0.5`).
- `--model <name>` — override the Gemini Live model (default: `gemini-4-live`).
- `--replies` — start with spoken TTS replies unmuted (default: muted, captions displayed below the mascot).
- `--setup` — open the API key setup dialog before starting.
- `--live-screen` — accepted for compatibility (enabled by default).

---

## Built-in Tools

- **Apps, Windows & System:** `open_app`, `list_open_windows`, `focus_window`, `close_window`, `list_installed_apps`, `system_control`, `focus_mode`, `window_layout`, `app_audio`, `set_operating_mode`, `get_operating_mode`, `open_settings`, `quit_jarvis`
- **Screen, Vision & Input:** `see_screen`, `xray_screen`, `list_ui_elements`, `click_ui_element`, `click_tag`, `click_screen`, `hover_screen`, `type_text`, `press_hotkey`, `scroll_screen`, `wait_for_screen`, `read_image_text`, `annotate_screen`, `clear_annotations`, `smart_snip`, `screenshot_and_send`
- **Multi-Step Planning:** `execute_goal`, `pause_goal`, `resume_goal`
- **Browser & Media:** `cdp_open`, `cdp_navigate`, `cdp_snapshot`, `cdp_read_page`, `cdp_read_tabs`, `cdp_click`, `cdp_type`, `cdp_select`, `cdp_scroll`, `manage_tabs`, `save_form_profile`, `get_form_profile`, `autofill_form`, `get_site_playbook`, `youtube_control`, `set_auto_next`
- **Messaging & Notifications:** `send_chat_message`, `delete_chat_message` (`count=1..20` sequentially), `watch_chat`, `stop_watching`, `whatsapp_digest`, `analyze_notifications`
- **Monitoring & History:** `start_screen_monitor`, `stop_screen_monitor`, `screen_monitor_status`, `add_monitor_rule`, `list_monitor_rules`, `remove_monitor_rule`, `skip_ad`, `watch_task`, `list_watches`, `stop_watch`, `watch_github_action`, `recall_screen_history`
- **Files, Docs & Memory:** `find_file`, `read_file_snippet`, `open_file`, `share_file`, `upload_file`, `compare_disk_files`, `organize_downloads`, `hologram_files`, `create_document`, `transform_and_send_file`, `smart_write`, `reminder`, `add_reminder`, `list_reminders`, `cancel_reminder`, `add_routine`, `list_routines`, `remove_routine`, `memory_vault`, `remember_fact`, `set_communication_style`, `list_memories`, `forget_fact`, `list_clipboard_history`, `paste_clipboard_item`, `clear_clipboard_history`

---

## Running Tests

Run any module's unittest suite with `JARVIS_AUTO_PAUSE_ON_INPUT=0`:

```powershell
$env:JARVIS_AUTO_PAUSE_ON_INPUT='0'
python -m unittest tests.test_shortcuts tests.test_micro_opts tests.test_live_stream tests.test_cloud_controls tests.test_captions tests.test_ported_modules tests.test_chat_delete tests.test_new_upgrades tests.test_speed_upgrades tests.test_operating_modes tests.test_jarvis_decisions tests.test_auto_next -v
```

---

## Known Limitations

- **Closed-tab / closed-Chrome monitoring:** `add_monitor_rule` and `watch_task` only observe the **visible foreground screen** (and Windows toast notifications). Only `watch_github_action` polls in the background with Chrome closed.
- **Chat deletion:** `delete_chat_message` currently targets **WhatsApp**; Instagram Web unsend must be done via hover → three dots → `Unsend` → confirm `Unsend`.
- **Financial & sensitive steps:** Passcodes, PINs, OTPs, and final real-money payment submissions must be completed manually.
- **PDF creation:** `create_document` supports `.docx`, `.pptx`, and `.xlsx` out of the box; `.pdf` generation requires `fpdf2` (`.docx` → `.pdf` conversion in `transform_and_send_file` already works via Word COM or ReportLab).
- **Cleanup note after Vosk removal:** If `.jarvis_deps\vosk\` still holds locked DLLs from an older running session, close Jarvis and delete `.jarvis_deps`:
  ```powershell
  Remove-Item -LiteralPath '.\.jarvis_deps' -Recurse -Force
  ```
