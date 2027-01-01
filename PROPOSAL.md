# Proposal: Rust Migration & Cross-Platform Support

**Status:** Draft (deferred — current Python implementation remains active on Pop!_OS)  
**Target:** Single self-contained Rust binary supporting **Linux (Wayland/COSMIC & X11)**, **macOS (Apple Silicon & Intel)**, and **Windows (x86_64)**

---

## 1. Executive Summary

The current Python implementation (`assistant-tinyASR`) works reliably on Pop!_OS 24.04 at ~111 MB RSS and already uses the compiled Rust **TinyASR** engine underneath via the `tinyasr` `0.3.0` PyPI package. Because speed and transcription accuracy are already determined by the underlying Rust/SIMD engine, migrating the host wrapper to Rust is **not** required for day-to-day performance on Linux.

Migrating *does* become worthwhile when distributing the app to other machines or platforms:
* **Single binary distribution** — eliminates `.venv`, Python version mismatches, system PyGObject requirements, and the dual-Python subprocess for the overlay pill.
* **True cross-platform builds** — avoids missing prebuilt PyPI wheels on Windows and Intel Macs by compiling directly against upstream Rust `dkaraush/tinyasr`.
* **Lower footprint** — estimated **~60–80 MB RSS** (down from ~111 MB) and instant startup.
* **Cleaner licensing** — upstream `dkaraush/tinyasr` is **Apache-2.0**, avoiding the `GPL-3.0-or-later` licence attached to the third-party `tinyasr` Python wheel if you later want to relicense under MIT/Apache-2.0 *(note: engineering context, not legal advice; verify licenses of all linked crates and models at migration time)*.

---

## 2. Current Baseline vs Target Architecture

### Current (Python, Linux-only)
* `daemon.py` (`.venv/bin/python`) — `evdev` hotkey listener + `tinyasr` Python wheel + worker thread
* `dictate.py` — streaming loop, text formatting, CLI modes
* `platform_io.py` — spawns `pw-record`/`parecord`/`arecord`, `wl-copy`/`xclip`, `wtype`/`xdotool`
* `indicator.py` (`/usr/bin/python3`) — separate GTK 3 + `libgtk-layer-shell` process over `stdin` IPC

### Target (Single Rust Binary)

```mermaid
flowchart TD
    Main["assistant-tinyasr (single Rust binary)"]
    Main --> CLI["CLI / Config (clap + optional TOML)"]
    Main --> ASR["ASR Core (dkaraush/tinyasr + Silero VAD + SIMD)"]
    Main --> Audio["Audio Capture Trait (cpal + rubato resampler to 16 kHz mono)"]
    Main --> Hotkey["Global Hotkey Trait"]
    Main --> Inject["Clipboard & Text Injection Trait"]
    Main --> UI["Optional Overlay Pill / Tray"]

    Hotkey --> HL["Linux: evdev (multi-keyboard, hot-plug)"]
    Hotkey --> HM["macOS: CGEventTap / rdev"]
    Hotkey --> HW["Windows: WH_KEYBOARD_LL / rdev"]

    Inject --> IL["Linux: wl-clipboard-rs + wtype / uinput / xdotool"]
    Inject --> IM["macOS: pbcopy / arboard + CGEvent (or Cmd+V)"]
    Inject --> IW["Windows: arboard + SendInput Unicode (or Ctrl+V)"]

    UI --> UL["Linux: gtk-layer-shell or iced/libcosmic"]
    UI --> UM["macOS: AppKit NSPanel or tray-icon"]
    UI --> UW["Windows: Win32 layered topmost window or tray-icon"]
```

---

## 3. Proposed Repository Layout

```text
assistant-tinyASR/
├── Cargo.toml
├── src/
│   ├── main.rs          # Entry point, lifecycle, signal handling
│   ├── cli.rs           # clap flags, env vars, optional config loader
│   ├── asr.rs           # TinyASR model loading, streaming, formatting
│   ├── audio.rs         # cpal capture + resampler (device rate → 16 kHz s16le mono)
│   ├── hotkey/
│   │   ├── mod.rs       # HotkeyListener trait + combo parser
│   │   ├── linux.rs     # evdev watcher with hot-plug rescan
│   │   ├── macos.rs     # CGEventTap / rdev listener
│   │   └── windows.rs   # Low-level keyboard hook / rdev listener
│   ├── inject/
│   │   ├── mod.rs       # TextInjector + Clipboard traits
│   │   ├── linux.rs     # Wayland (wl-clipboard-rs + wtype/uinput) & X11
│   │   ├── macos.rs     # arboard + CGEvent / Cmd+V
│   │   └── windows.rs   # arboard + SendInput / Ctrl+V
│   └── ui/
│       ├── mod.rs       # Indicator trait (no-op fallback for --no-indicator)
│       └── ...          # Platform overlay pill / optional system tray
└── packaging/
    ├── linux/tinyasr-dictate.service
    ├── macos/com.local.tinyasr-dictate.plist
    └── windows/         # MSI / portable zip / startup helper
```

---

## 4. Crate Mapping

| Responsibility | Current Python | Proposed Rust Crate(s) | Notes |
| :--- | :--- | :--- | :--- |
| ASR engine + VAD | `tinyasr` (PyPI) | `tinyasr` (upstream git/vendored) | Zero-dependency core with AVX2 / AVX-512 / NEON SIMD. |
| Audio capture | `pw-record` subprocess | `cpal` (+ `rubato` or linear resampler) | Captures device native rate (44.1/48 kHz) and resamples to 16 kHz mono `i16`. |
| Linux global hotkey | `evdev` | `evdev` + `nix::poll` / `mio` | Preserves true hold-to-talk + hot-plug support on Wayland/COSMIC. |
| macOS / Windows hotkey | *(not implemented)* | `rdev` or native `core-graphics` / `windows` | Must emit both key-down and key-up events (`global-hotkey` is press-only in some setups). |
| Clipboard | `wl-copy` / `xclip` / `pbcopy` / `clip` | `arboard` (plus `wl-clipboard-rs` on Wayland) | Supports optional save/restore of previous clipboard contents. |
| Text injection | `wtype` / `xdotool` | Linux: `wtype` or `zwp_virtual_keyboard_v1` / `evdev::uinput`<br>macOS: `CGEvent` (`enigo` / `core-graphics`)<br>Windows: `SendInput` (`enigo` / `windows`) | Keep clipboard-paste fallback (`Ctrl+V` / `Cmd+V`) for terminals & non-ASCII text. |
| Overlay pill | `indicator.py` (GTK 3 + layer-shell) | Linux: `gtk` + `gtk-layer-shell` (or `iced`/`libcosmic`)<br>macOS/Win: native non-focus-stealing panel or `winit`/`egui` | Optional Cargo feature (`--features ui`) so headless builds stay tiny. |
| System tray (optional) | *(none)* | `tray-icon` / `ksni` | Pause/resume, switch language pack, quit. |
| CLI & config | `argparse` + env vars | `clap` + `serde` + `toml` | Retain `TINYASR_*` env vars and CLI flag parity. |
| Signals / shutdown | `signal` | `ctrlc` / `signal-hook` | Clean worker join + release audio stream. |
| Toggle IPC (`--toggle`) | PID file + `SIGUSR1` | Local Unix socket / Windows named pipe | Replaces POSIX-only `SIGUSR1` across all three OSes. |

---

## 5. Phase-by-Phase Implementation Plan

> Estimates assume one developer working part-time/full-time with access to target hardware for testing Phases 3 and 4.

### Phase 0 — Pre-flight & API Verification (**~0.5 day**)
* Confirm upstream `dkaraush/tinyasr` Cargo feature flags, model cache layout (`~/.cache/tinyasr/`), and licensing (`Apache-2.0` vs vendored weights/Silero notices).
* Install Rust toolchain (`rustup` or `sudo apt install rustc cargo`) and Linux dev headers (`pkg-config`, `libasound2-dev`).
* Freeze CLI flags, hotkey string syntax, and text formatting rules (`format_committed`) as unit-testable fixtures shared with the Python baseline.

### Phase 1 — Linux Headless MVP (**~1–2 days**)
* Create Cargo project on a dedicated branch (`feat/rust-migration`) — keep `main` and the running Python service untouched.
* Implement `asr.rs` (streaming 250 ms chunks + `stream.finish()` + punctuation/ellipsis cleanup).
* Implement `audio.rs` (`cpal` + 16 kHz mono resampling) with a `pw-record` fallback check if PipeWire buffering behaves differently.
* Implement `hotkey/linux.rs` (`evdev` key-down/key-up, autorepeat filtering, 80 ms modifier release delay).
* Implement `inject/linux.rs` (`wl-copy` + `wtype`, with optional `uinput`/clipboard-paste mode).
* **Exit criteria:** Hold `Insert` on Pop!_OS COSMIC → records, transcribes, copies, and types cleanly with zero dropped characters.

### Phase 2 — Linux Full Parity & Cutover (**~1–2 days**)
* Add hot-plug keyboard rescanning, `--file`, `--list-models`, `--offline`, and `--toggle` (via Unix socket).
* Add optional embedded overlay pill (`--features ui`, `gtk` + `gtk-layer-shell`, or COSMIC layer-shell) — removing the second Python process.
* Add systemd user unit template (`packaging/linux/tinyasr-dictate.service`), benchmark RSS and latency against the Python baseline (~111 MB RSS).
* **Exit criteria:** Matches or beats current Python daemon on latency, reliability, and memory; opt-in switch via `setup.sh` / service update.

### Phase 3 — macOS Support (**~1–2 days**, requires Mac hardware)
* Implement `hotkey/macos.rs` (`CGEventTap` / `rdev`, supporting `rightalt`/`fn`/combos since Macs lack `Insert`).
* Implement `inject/macos.rs` (`CGEvent` Unicode typing + `Cmd+V` fallback with clipboard save/restore).
* Add LaunchAgent plist (`~/Library/LaunchAgents/`) and first-run permission guidance for:
  * **Microphone**
  * **Accessibility** (text injection)
  * **Input Monitoring** (global hotkey)
* Add macOS notification support (`osascript` or `notify-rust`) and test on Apple Silicon (`aarch64-apple-darwin`) and optionally Intel (`x86_64-apple-darwin`).
* **Exit criteria:** Hold-to-talk works across Safari, VS Code, Terminal, and Slack/Notes with cold-login autostart.

### Phase 4 — Windows Support (**~1–2 days**, requires Windows hardware)
* Implement `hotkey/windows.rs` (low-level `WH_KEYBOARD_LL` hook or `rdev` supporting press/release).
* Implement `inject/windows.rs` (Win32 `SendInput` Unicode + `Ctrl+V` fallback).
* Add `#![windows_subsystem = "windows"]` release build option (no stray console window).
* Switch `--toggle` IPC to a Windows named pipe (or disable gracefully if deferred).
* Package Startup folder / Task Scheduler installer script (`setup.ps1`) and test in Notepad, VS Code, Chrome, and Windows Terminal.
* **Exit criteria:** Clean push-to-talk dictation on Windows 10/11 with no console window and verified audio device hot-switching.

### Phase 5 — CI/CD, Packaging & Release (**~1 day**)
* GitHub Actions build matrix:
  * `x86_64-unknown-linux-gnu` (and optional `aarch64`)
  * `aarch64-apple-darwin` (and optional `x86_64`)
  * `x86_64-pc-windows-msvc`
* Publish versioned tarballs/zips with SHA-256 checksums on GitHub Releases.
* Optional future upgrades: Homebrew formula, `.deb`/AppImage, Windows code signing & macOS notarization (note: unsigned binaries trigger Gatekeeper/SmartScreen warnings).

### Total Rough Estimate
* **Linux-only Rust port (Phases 0–2):** **~2.5–4.5 days**
* **Full cross-platform release (Phases 0–5):** **~5.5–9.5 days**

---

## 6. Key Technical Trade-offs & Decisions

| Decision | Option A | Option B | Recommendation |
| :--- | :--- | :--- | :--- |
| **Audio capture** | `cpal` + resampler | Spawn `pw-record` (Linux) | Use **`cpal`** for true cross-platform single-binary purity; fall back to testing PipeWire latency early in Phase 1. |
| **Text injection** | Direct virtual typing (`wtype` / `CGEvent` / `SendInput`) | Clipboard + `Ctrl+V` / `Cmd+V` (with restore) | Support **both** behind a `--paste-mode` flag — direct typing avoids clobbering clipboard; clipboard paste is faster and safer for long text & Unicode. |
| **Overlay UI** | Feature-gated native pill (`gtk-layer-shell` / AppKit / Win32) | Unified cross-platform UI (`egui` / `iced`) | Start with **no UI / headless (`--no-indicator`)** in Phase 1, then add native Linux pill or `tray-icon` + simple topmost window. |
| **License** | Keep `GPL-3.0` | Switch to `MIT` / `Apache-2.0` | Confirm upstream `dkaraush/tinyasr` and Silero VAD terms before choosing; dropping the Python wrapper makes `Apache-2.0`/`MIT` viable if no GPL crate is linked. |
| **Hotwords / Config** | CLI flags + env vars only | Add `config.toml` + hotwords file | Add optional `config.toml` during Phase 2 once Rust `serde` is already in place. |

---

## 7. Risks & Mitigations

* **Missing `input` / Accessibility / Input Monitoring permissions:** Fail fast with clear, actionable OS-specific instructions rather than silent no-ops.
* **macOS notarization & Windows SmartScreen:** Unsigned binaries are fine for personal/dev releases, but public end-user distribution benefits from Apple Developer signing and Windows code signing.
* **Audio resampling bugs / latency:** Always test 44.1 kHz *and* 48 kHz microphones (built-in, USB, Bluetooth) to verify no pitch shift or clipped syllables when resampling to 16 kHz mono.
* **Held modifiers bleeding into typed text:** Retain the configurable post-release settle delay (default `80 ms`, matching the current Python daemon) before firing synthetic keystrokes.
* **Model size & offline UX:** Keep models external (downloaded once into the OS cache dir, not embedded in the binary) so release binaries stay small (~10–25 MB) and users can pick any of the 75 languages.

---

## 8. Decision Checklist Before Starting

1. Confirm target scope: **Linux-only first** (Phases 0–2) or **multi-OS from day one**?
2. Confirm default delivery strategy: **direct typing** (current behavior), **clipboard paste with restore**, or **configurable toggle**?
3. Confirm whether an **overlay pill** is required in v1 of the Rust port or can be a Phase 2 feature flag.
4. Confirm desired repository layout: replace Python on `main` after parity, or keep Python in `legacy/` / a release tag.
