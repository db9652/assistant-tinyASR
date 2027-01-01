# assistant-tinyASR — Documentation

`assistant-tinyASR` is a lightweight, offline, CPU-based push-to-talk dictation tool powered by **TinyASR** (`tinyasr` 0.3.0 — quantized INT4 Zipformer with built-in Silero VAD). It is designed primarily for **Linux (Pop!_OS 24.04, Wayland/COSMIC & X11)**, with OS-specific audio, clipboard, and typing helpers isolated in [`platform_io.py`](platform_io.py) so Windows and macOS backends can be added later.

---

## 1. Architecture Overview

| File | Role | Runtime |
| :--- | :--- | :--- |
| [`daemon.py`](daemon.py) | Always-on push-to-talk background daemon (`evdev` global hotkey listener, keeps model warm in RAM, spawns recording worker threads, drives the overlay pill). | `.venv/bin/python` |
| [`dictate.py`](dictate.py) | Core streaming transcription pipeline, text post-processing, clipboard/typing delivery, plus standalone CLI modes (interactive, `--toggle`, `--file`, `--list-models`). | `.venv/bin/python` |
| [`indicator.py`](indicator.py) | Minimal non-focus-stealing Wayland overlay pill (`Listening…` / `Transcribing…`) built with GTK 3 and `libgtk-layer-shell`. Controlled over `stdin`. | `/usr/bin/python3` (system PyGObject) |
| [`platform_io.py`](platform_io.py) | Cross-platform helpers for 16 kHz mono PCM audio capture, clipboard copy, text injection, and best-effort desktop notifications. | Imported by `dictate.py` |
| [`requirements.txt`](requirements.txt) | Python dependencies (`tinyasr>=0.3.0`, `evdev>=1.7`). | `pip` |
| [`setup.sh`](setup.sh) | Interactive/flag-driven setup script (system dependency checks, `.venv`, model caching, `input` group check, systemd user unit install). | `bash` |

### Runtime Data Flow (Push-to-Talk Daemon)

```text
/dev/input/event* (evdev)
        │  key down / up matching hotkey combo
        ▼
    daemon.py (PushToTalkDaemon)
        ├──► indicator.py (stdin: "listening" | "processing" | "hide" | "quit")
        │         └─ GTK 3 + libgtk-layer-shell overlay pill (no focus steal)
        └──► worker thread ──► dictate.record_and_stream()
                                    ├──► platform_io.start_audio_capture()
                                    │      (pw-record → parecord → arecord, 16 kHz s16le mono)
                                    ├──► tinyasr.Model.stream().push(chunk)  [250 ms chunks]
                                    ├──► stream.finish() on key release
                                    ├──► format_committed()  [collapse ellipses, fix spacing]
                                    └──► 80 ms settle delay ──► dictate.deliver_text()
                                                                  ├──► platform_io.copy_to_clipboard() (wl-copy / xclip)
                                                                  └──► platform_io.type_text()         (wtype / xdotool)
```

---

## 2. Module Reference

### `daemon.py`
Always-on background service that keeps the TinyASR model warm in memory (~111 MB RSS measured with `indicator.py` running on Pop!_OS 24.04).

* **Keyboard discovery (`open_keyboards`, `is_keyboard_device`):** Scans `/dev/input/event*` via `evdev.list_devices()` and opens any device advertising both `KEY_A` and `KEY_SPACE`. Rescans every `5.0s` for newly connected keyboards and gracefully handles disconnects (stops active recording if the keyboard vanishes).
* **Hotkey parsing (`parse_hotkey`):** Splits `+`-separated tokens (stripping `-` and `_`, case-insensitive).
  * Recognised modifier aliases (`MODIFIER_GROUPS`): `ctrl`, `control`, `leftctrl`, `rightctrl`, `alt`, `leftalt`, `rightalt`, `shift`, `leftshift`, `rightshift`, `super`, `meta`.
  * Any other token is resolved as `evdev.ecodes.KEY_<UPPER>` (for example, `insert`, `f9`, `space`, `pause`, `rightmeta`).
  * Ignores key autorepeat (`ev.value == 2`); triggers on press (`1`) and stops on release (`0`).
* **Modifier release delay:** Sleeps `0.08s` (`80 ms`) after recording finishes before calling `deliver_text()` so held modifier keys from the hotkey finish releasing before `wtype` types.
* **Overlay IPC (`IndicatorClient`):** Launches `indicator.py` with system `/usr/bin/python3` (because PyGObject/GTK 3 is installed in system Python, not `.venv`) and writes ASCII commands to `stdin`.
* **Graceful shutdown:** Traps `SIGINT` and `SIGTERM`, stops any active worker thread (joins up to `2.0s`), sends `quit` to `indicator.py`, and closes all `evdev` handles.

#### CLI Flags & Environment Variables (`daemon.py`)

| Flag | Env Var | Default | Description |
| :--- | :--- | :--- | :--- |
| `--hotkey` | `TINYASR_HOTKEY` | `insert` | Hold-to-talk key or combo (e.g. `insert`, `rightalt`, `f9`, `ctrl+alt+space`). |
| `--model` | `TINYASR_MODEL` | `en-es-it-pt` | TinyASR model pack ID or local model path. |
| `--language` | `TINYASR_LANGUAGE` | `en` | Language code inside the pack, or `auto` to auto-detect among pack languages. |
| `--threads` | `TINYASR_THREADS` | `4` | Number of CPU threads for inference. |
| `--offline` | — | `false` | Refuse network downloads; fail if model is not already cached. |
| `--no-clipboard` | — | `false` | Skip copying the final transcript to the clipboard. |
| `--no-type` | — | `false` | Skip typing the final transcript into the active window. |
| `--no-trailing-space` | — | `false` | Do not append a trailing space when typing into the active window. |
| `--no-log-text` | — | `false` | Do not print/log the final transcript text (or include it in `--toggle` notifications). |
| `--no-indicator` | — | `false` | Do not spawn the floating GTK overlay pill. |

---

### `dictate.py`
Reusable dictation core plus standalone CLI modes.

* **Constants:** `DEFAULT_MODEL = "en-es-it-pt"`, `DEFAULT_LANGUAGE = "en"`, `CHUNK_MS = 250` (`8000` bytes per chunk at 16 kHz mono s16le), `PID_FILE = /tmp/tinyasr-dictate.pid`.
* **`words_to_text(words)`:** Joins TinyASR word tokens, inserting a space between adjacent words unless `w.join` is truthy.
* **`format_committed(chunks)`:**
  * Joins non-empty committed segments with spaces.
  * Collapses ellipses (`..`, `...`, `…`) into a single `.` (`re.sub(r"(?:\.{2,}|…+)", ".", text)`).
  * Inserts a missing space between sentence punctuation (`.`, `?`, `!`) and an uppercase letter (`re.sub(r"([.?!])([A-Z])", r"\1 \2", text)`), without altering decimals (`3.14`) or lowercase filenames (`foo.py`).
* **`record_and_stream(model, language, stop_event, *, show_live=True)`:** Opens mic capture, streams 250 ms PCM chunks into `model.stream(language=language)`, optionally prints live language detection / partials / commits, terminates capture when `stop_event` is set, flushes `stream.finish()`, and returns formatted text.
* **`deliver_text(text, *, use_clipboard, use_type, trailing_space=True, log_text=True)`:** Optionally logs `Final: {text}` (unless `log_text=False`), copies the raw final text to the clipboard (unless `use_clipboard=False`), and types `f"{text} "` (if `trailing_space=True`) into the focused window.

#### Operating Modes (`dictate.py`)

Mutually exclusive mode flags (defaults to interactive terminal mode if none passed):

| Mode | Command | Behaviour |
| :--- | :--- | :--- |
| Interactive | `.venv/bin/python dictate.py` | Press `Enter` to start/stop; prints live partials; type `q` to quit. |
| Toggle (OS shortcut) | `.venv/bin/python dictate.py --toggle` | First invocation records and writes PID to `/tmp/tinyasr-dictate.pid`; second invocation sends `SIGUSR1` to stop, copy, type, and send desktop notification. |
| File transcription | `.venv/bin/python dictate.py --file audio.wav` | Runs `model.transcribe(path, language=lang)` and passes result to `deliver_text()`. |
| List packs | `.venv/bin/python dictate.py --list-models` | Prints all built-in TinyASR model pack IDs (`_models.MODEL_IDS`) and exits. |

All `daemon.py` model/output flags (`--model`, `--language`, `--threads`, `--offline`, `--no-clipboard`, `--no-type`, `--no-trailing-space`, `--no-log-text`) are also supported by `dictate.py`.

---

### `indicator.py`
A standalone GTK 3 + Wayland layer-shell overlay pill (`TinyASR Indicator`).

* Self-re-executes with `LD_PRELOAD=/usr/lib/x86_64-linux-gnu/libgtk-layer-shell.so.0` before importing `gi` so layer-shell initializes before GTK creates Wayland surfaces.
* Anchored near the bottom center (`EDGE_BOTTOM = 3`, margin `76px`, `LAYER_OVERLAY = 3`, `KEYBOARD_MODE_NONE = 0`, `exclusive_zone = 0`) so it never steals focus or shifts windows.
* Reads newline-delimited commands from `stdin` via `GLib.io_add_watch`:
  * `listening` — red pulsing dot (`450 ms` toggle) + `"Listening…"`
  * `processing` — amber dot + `"Transcribing…"`
  * `hide` — hides window and stops pulse timer
  * `quit` — exits the GLib main loop cleanly (also exits on `EOF` / `HUP`)

---

### `platform_io.py`
OS abstraction layer using `SAMPLE_RATE = 16000`, `CHANNELS = 1`, `SAMPLE_BYTES = 2` (signed 16-bit little-endian PCM).

| Capability | Wayland (Linux) | X11 (Linux) | macOS | Windows |
| :--- | :--- | :--- | :--- | :--- |
| Audio capture | `pw-record` → `parecord` → `arecord` | `pw-record` → `parecord` → `arecord` | Not implemented | Not implemented |
| Clipboard copy | `wl-copy --` (fallback: `xclip`) | `xclip -selection clipboard` | `pbcopy` | `clip` (UTF-16LE) |
| Active-window typing | `wtype -- <text>` (fallback: `xdotool`) | `xdotool type --clearmodifiers -- <text>` | Not implemented | Not implemented |
| Notifications | `notify-send` (best-effort) | `notify-send` (best-effort) | No-op | No-op |

Using `--` before the text argument in `wl-copy`, `wtype`, and `xdotool` ensures transcripts starting with `-` are not parsed as CLI flags.

---

## 3. Models & Cache

* Models are downloaded once on first run and stored under **`~/.cache/tinyasr/`** (the default `en-es-it-pt` pack + Silero VAD occupies ~33 MB on disk).
* Default pack: `en-es-it-pt` (supports English, Spanish, Italian, Portuguese).
* Other useful packs: `hi-mr-ur`, `ta-te-kn-ml`, `fr-de`, `en-ru-uk`.
* List all built-in packs:
  ```bash
  .venv/bin/python dictate.py --list-models
  ```
* Because the systemd unit runs with `--offline`, pre-download any new model pack before switching to it in the service:
  ```bash
  .venv/bin/python -c "from tinyasr import Model; Model('en-ru-uk')"
  ```

---

## 4. Systemd User Service

Unit file location: `~/.config/systemd/user/tinyasr-dictate.service`

```ini
[Unit]
Description=TinyASR Push-to-Talk Dictation Daemon
After=graphical-session.target pipewire.service
PartOf=graphical-session.target

[Service]
Type=simple
WorkingDirectory=/path/to/assistant-tinyASR
ExecStart=/path/to/assistant-tinyASR/.venv/bin/python /path/to/assistant-tinyASR/daemon.py --offline --hotkey insert --no-log-text --no-clipboard
Restart=on-failure
RestartSec=3

[Install]
WantedBy=graphical-session.target default.target
```

Common management commands:

```bash
systemctl --user status tinyasr-dictate       # Check live status, RAM, recent logs
systemctl --user restart tinyasr-dictate      # Restart after config or code changes
systemctl --user stop tinyasr-dictate         # Stop daemon
systemctl --user disable tinyasr-dictate      # Disable autostart on login
journalctl --user -u tinyasr-dictate -f       # Stream live logs
```

To change the hotkey, model, or language, edit `ExecStart=` in the unit file (or re-run `./setup.sh --hotkey rightalt --language auto`), then run:

```bash
systemctl --user daemon-reload && systemctl --user restart tinyasr-dictate
```

---

## 5. Known Caveats & Notes from Code Review

1. **Privacy defaults in systemd service:** The service template (`tinyasr-dictate.service.example` and `setup.sh`) passes `--no-log-text --no-clipboard`, so transcripts are typed directly into the active window without being logged to `journald` or left in the clipboard. Remove those flags if you want logging or clipboard copy enabled.
2. **Hardcoded `libgtk-layer-shell` path:** [`indicator.py`](indicator.py) looks specifically at `/usr/lib/x86_64-linux-gnu/libgtk-layer-shell.so.0` and uses `gtk-layer-shell` 0.8 enum values (`LAYER_OVERLAY = 3`, `EDGE_BOTTOM = 3`, `KEYBOARD_MODE_NONE = 0`). Non-x86_64 systems or non-Debian library paths fall back to a regular undecorated GTK window (or disable with `--no-indicator`).
3. **Optional tools missing is non-fatal:** If `notify-send` (`libnotify-bin`) isn't installed, `--toggle` mode silently skips desktop notifications. On Wayland, `xclip` and `xdotool` are only needed as X11 fallbacks.
4. **Hotkey modifier aliases:** `MODIFIER_GROUPS` includes `leftctrl`/`rightctrl`/`leftalt`/`rightalt`/`leftshift`/`rightshift`, plus generic `ctrl`/`control`/`alt`/`shift`/`super`/`meta`. Left/right-specific Super keys use `evdev` names `leftmeta` / `rightmeta`.
5. **`input` group permissions:** `daemon.py` reads raw key events from `/dev/input/event*` to support true press-and-hold hotkeys on Wayland. Being in the `input` group grants local processes read access to input devices; if you prefer not to use `input` group access, bind a desktop shortcut to `dictate.py --toggle` instead.
6. **Stale PID file on `SIGKILL`:** `run_toggle()` deletes `/tmp/tinyasr-dictate.pid` in a `finally:` block and automatically clears stale PIDs on `ProcessLookupError`/`ValueError`.
7. **Clipboard overwrite (when enabled):** Without `--no-clipboard`, `deliver_text()` replaces the clipboard with the latest transcript and does not save/restore the previous clipboard.

---

## 6. Troubleshooting

* **"no accessible keyboard devices found under /dev/input/event\*":** Ensure your user is in the `input` group (`groups`), run `sudo usermod -aG input "$USER"`, then **log out and log back in**.
* **Daemon fails immediately with `--offline`:** The model pack is not cached yet under `~/.cache/tinyasr/`. Run `./setup.sh` without `--no-download`, or start once without `--offline`.
* **Characters dropped or nothing typed on Wayland:** Ensure `wtype` is installed (`which wtype`) and your compositor exposes `zwp_virtual_keyboard_v1` (COSMIC does).
* **No overlay pill appears:** Verify `/usr/bin/python3 -c "import gi; gi.require_version('Gtk', '3.0')"` succeeds and `/usr/lib/x86_64-linux-gnu/libgtk-layer-shell.so.0` exists (`libgtk-layer-shell0`, `python3-gi`, `gir1.2-gtk-3.0`).
* **Test audio capture independently:**
  ```bash
  pw-record --rate=16000 --channels=1 --format=s16 - | head -c 32000 | wc -c
  # Should output 32000 (1 second of 16 kHz mono s16le PCM).
  ```
* **Check `tinyasr-dictate` logs:** `journalctl --user -u tinyasr-dictate -n 50 --no-pager`

---

## 7. Cross-Platform Roadmap (Windows & macOS)

* Implement `start_audio_capture()` in [`platform_io.py`](platform_io.py) using `sounddevice` (PortAudio) for Windows/macOS microphone capture.
* Add OS-specific global hotkey listeners (`pynput` or native hooks) and text injection (`SendInput` on Windows, `CGEvent` on macOS).
* Replace or bypass `indicator.py` with a native/cross-platform status overlay on non-Linux systems.
