# assistant-tinyASR

A minimal, offline CPU dictation tool powered by **TinyASR** (`tinyasr` 0.3.0, quantized INT4 Zipformer + Silero VAD).

Currently tailored for **Linux (Pop!_OS 24.04, Wayland/COSMIC & X11)** using tools already on the system (`pw-record`, `wl-copy`, `wtype`). OS-specific capture, clipboard, and typing helpers live in `platform_io.py` so Windows and macOS backends can be added cleanly later.

## Setup

Run the automated setup script:

```bash
./setup.sh --install-deps --add-input-group
```

Or set up manually:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

Models are downloaded once on first run and cached under `~/.cache/tinyasr/`.

- Default pack: `en-es-it-pt` (use `--language en` for English, or `--language auto`)
- Other useful packs: `hi-mr-ur`, `ta-te-kn-ml`, `fr-de`, `en-ru-uk`
- List all 38 packs: `.venv/bin/python dictate.py --list-models`

## Usage

### 1. Interactive terminal dictation
```bash
.venv/bin/python dictate.py
```
Press `Enter` to start speaking (live partial transcription prints in the terminal), press `Enter` again to stop. The final text is copied to your clipboard and typed into the active window.

Pass `--no-type` for clipboard-only mode.

### 2. Always-on push-to-talk daemon (systemd user service)
The background daemon keeps the model warm in RAM (~73 MB) and listens globally via `evdev` (requires being in the `input` group, already set up on this system).

- **Default hotkey:** Hold **`Insert`**, speak, release → types (`wtype`) directly into the focused window (configured offline with `--no-log-text --no-clipboard` by default, so transcripts aren't logged to `journald` or left in the clipboard).
- **Service file:** `~/.config/systemd/user/tinyasr-dictate.service`
- **Manage it:**
  ```bash
  systemctl --user status tinyasr-dictate
  systemctl --user restart tinyasr-dictate
  journalctl --user -u tinyasr-dictate -f
  ```
- **Change hotkey / language:** Edit `--hotkey insert` (e.g. `rightalt`, `f9`, `ctrl+alt+space`) or add `--language auto` in `~/.config/systemd/user/tinyasr-dictate.service`, then run `systemctl --user daemon-reload && systemctl --user restart tinyasr-dictate`.

### 3. Toggle mode (optional OS hotkey)
Bind your desktop custom shortcut to:
```bash
/path/to/assistant-tinyASR/.venv/bin/python /path/to/assistant-tinyASR/dictate.py --toggle
```
- First press starts recording in the background.
- Second press stops recording, copies the transcript (`wl-copy`), and types it (`wtype`) into your focused window.

### 4. Transcribe an audio file
```bash
.venv/bin/python dictate.py --file path/to/audio.wav --no-type --no-clipboard
```

## Reference Files
- [`DOCUMENTATION.md`](DOCUMENTATION.md) — Architecture, CLI flags, env vars, caveats, and troubleshooting.
- [`setup.sh`](setup.sh) — Automated setup script (deps, `.venv`, model cache, systemd unit).
- [`uninstall.sh`](uninstall.sh) — Stops and removes the systemd unit (optionally `.venv` and model cache).
- [`.env.example`](.env.example) — Reference list of `TINYASR_*` environment variables read by `daemon.py`.
- [`tinyasr-dictate.service.example`](tinyasr-dictate.service.example) — Template for `~/.config/systemd/user/tinyasr-dictate.service`.

## Windows & macOS roadmap
- Replace `start_audio_capture` in `platform_io.py` with `sounddevice` (PortAudio) for cross-platform mic capture.
- Add `pynput` or OS hotkey hooks and native typing (`SendInput` on Windows, `CGEvent` on macOS).
