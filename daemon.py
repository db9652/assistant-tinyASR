#!/usr/bin/env python3
"""Push-to-talk background daemon for TinyASR (Linux evdev + Wayland/X11).

Keeps the TinyASR model warm in memory, listens for a global hold-to-talk
hotkey via /dev/input/event*, records while the combo is held down, and
copies + types the final transcript into the focused window on release.
"""

from __future__ import annotations

import argparse
import os
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import evdev
from evdev import ecodes
from tinyasr import Model

from dictate import DEFAULT_LANGUAGE, DEFAULT_MODEL, deliver_text, record_and_stream

DEFAULT_HOTKEY = "insert"
MODIFIER_GROUPS: dict[str, set[int]] = {
    "ctrl": {ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL},
    "control": {ecodes.KEY_LEFTCTRL, ecodes.KEY_RIGHTCTRL},
    "leftctrl": {ecodes.KEY_LEFTCTRL},
    "rightctrl": {ecodes.KEY_RIGHTCTRL},
    "alt": {ecodes.KEY_LEFTALT, ecodes.KEY_RIGHTALT},
    "leftalt": {ecodes.KEY_LEFTALT},
    "rightalt": {ecodes.KEY_RIGHTALT},
    "shift": {ecodes.KEY_LEFTSHIFT, ecodes.KEY_RIGHTSHIFT},
    "leftshift": {ecodes.KEY_LEFTSHIFT},
    "rightshift": {ecodes.KEY_RIGHTSHIFT},
    "super": {ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA},
    "meta": {ecodes.KEY_LEFTMETA, ecodes.KEY_RIGHTMETA},
}


def parse_hotkey(spec: str) -> list[set[int]]:
    """Parse a combo like 'ctrl+alt+space' or 'f9' into groups of keycodes."""
    groups: list[set[int]] = []
    for raw in spec.lower().split("+"):
        token = raw.strip().replace("-", "").replace("_", "")
        if not token:
            continue
        if token in MODIFIER_GROUPS:
            groups.append(set(MODIFIER_GROUPS[token]))
            continue
        key_name = f"KEY_{token.upper()}"
        code = getattr(ecodes, key_name, None)
        if code is None:
            raise ValueError(f"Unknown key token {raw!r} in hotkey {spec!r}")
        groups.append({code})
    if not groups:
        raise ValueError(f"Empty hotkey specification: {spec!r}")
    return groups


def is_keyboard_device(dev: evdev.InputDevice) -> bool:
    caps = dev.capabilities().get(ecodes.EV_KEY, [])
    return ecodes.KEY_A in caps and ecodes.KEY_SPACE in caps


def open_keyboards() -> dict[int, evdev.InputDevice]:
    devices: dict[int, evdev.InputDevice] = {}
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
            if is_keyboard_device(dev):
                devices[dev.fd] = dev
            else:
                dev.close()
        except OSError:
            continue
    return devices


def combo_active(pressed: set[int], groups: list[set[int]]) -> bool:
    return all(bool(pressed & g) for g in groups)


class IndicatorClient:
    """Thin client controlling the system-GTK Wayland overlay pill over stdin."""

    def __init__(self, enabled: bool = True) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        if not enabled or not sys.platform.startswith("linux"):
            return
        script = Path(__file__).resolve().with_name("indicator.py")
        py = shutil.which("/usr/bin/python3") or shutil.which("python3")
        if not py or not script.exists():
            return
        try:
            self._proc = subprocess.Popen(
                [py, str(script)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            self._proc = None

    def send(self, command: str) -> None:
        if self._proc is None or self._proc.poll() is not None or self._proc.stdin is None:
            return
        try:
            self._proc.stdin.write(f"{command}\n".encode("ascii"))
            self._proc.stdin.flush()
        except OSError:
            self._proc = None

    def close(self) -> None:
        if self._proc is None:
            return
        self.send("quit")
        try:
            self._proc.wait(timeout=1.0)
        except Exception:
            self._proc.kill()
        self._proc = None


class PushToTalkDaemon:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.language = None if args.language.lower() == "auto" else args.language
        self.hotkey_groups = parse_hotkey(args.hotkey)
        self.shutdown = threading.Event()
        self.recording_stop: threading.Event | None = None
        self.worker: threading.Thread | None = None
        self.indicator = IndicatorClient(enabled=not args.no_indicator)

        print(
            f"Loading TinyASR model '{args.model}' (lang={self.language or 'auto'}, threads={args.threads})...",
            flush=True,
        )
        t0 = time.monotonic()
        self.model = Model(args.model, offline=args.offline, threads=args.threads)
        print(
            f"Ready in {time.monotonic() - t0:.2f}s. Hold [{args.hotkey}] to dictate.",
            flush=True,
        )

    def start_recording(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            return
        stop_event = threading.Event()
        self.recording_stop = stop_event

        def _run() -> None:
            print("[listening]", flush=True)
            self.indicator.send("listening")
            t0 = time.monotonic()
            try:
                text = record_and_stream(
                    self.model,
                    self.language,
                    stop_event,
                    show_live=False,
                )
                elapsed = time.monotonic() - t0
                print(f"[stopped after {elapsed:.2f}s]", flush=True)
                self.indicator.send("processing")
                # Small pause so modifier keys from the hotkey finish releasing before wtype.
                time.sleep(0.08)
                deliver_text(
                    text,
                    use_clipboard=not self.args.no_clipboard,
                    use_type=not self.args.no_type,
                    trailing_space=not self.args.no_trailing_space,
                    log_text=not self.args.no_log_text,
                )
            finally:
                self.indicator.send("hide")

        self.worker = threading.Thread(target=_run, daemon=True)
        self.worker.start()

    def stop_recording(self) -> None:
        if self.recording_stop is not None and not self.recording_stop.is_set():
            self.indicator.send("processing")
            self.recording_stop.set()

    def run(self) -> int:
        devices = open_keyboards()
        if not devices:
            print(
                "Error: no accessible keyboard devices found under /dev/input/event*.",
                file=sys.stderr,
                flush=True,
            )
            return 1
        print(
            f"Monitoring keyboards: {', '.join(f'{d.path} ({d.name})' for d in devices.values())}",
            flush=True,
        )

        pressed: set[int] = set()
        was_active = False
        last_rescan = time.monotonic()

        try:
            while not self.shutdown.is_set():
                now = time.monotonic()
                if not devices or now - last_rescan >= 5.0:
                    last_rescan = now
                    known_paths = {d.path for d in devices.values()}
                    for path in evdev.list_devices():
                        if path in known_paths:
                            continue
                        try:
                            dev = evdev.InputDevice(path)
                            if is_keyboard_device(dev):
                                devices[dev.fd] = dev
                                print(f"Added keyboard: {dev.path} ({dev.name})", flush=True)
                            else:
                                dev.close()
                        except OSError:
                            continue

                if not devices:
                    time.sleep(1.0)
                    continue

                try:
                    ready, _, _ = select.select(list(devices.keys()), [], [], 0.25)
                except (OSError, ValueError):
                    continue

                for fd in ready:
                    dev = devices.get(fd)
                    if dev is None:
                        continue
                    try:
                        events = dev.read()
                    except OSError:
                        print(f"Removed keyboard: {dev.path}", flush=True)
                        devices.pop(fd, None)
                        try:
                            dev.close()
                        except OSError:
                            pass
                        pressed.clear()
                        if was_active:
                            was_active = False
                            self.stop_recording()
                        continue

                    for ev in events:
                        if ev.type != ecodes.EV_KEY:
                            continue
                        if ev.value == 1:  # key down
                            pressed.add(ev.code)
                        elif ev.value == 0:  # key up
                            pressed.discard(ev.code)
                        else:  # autorepeat (value == 2)
                            continue

                        active = combo_active(pressed, self.hotkey_groups)
                        if active and not was_active:
                            was_active = True
                            self.start_recording()
                        elif not active and was_active:
                            was_active = False
                            self.stop_recording()
        finally:
            self.stop_recording()
            if self.worker is not None and self.worker.is_alive():
                self.worker.join(timeout=2.0)
            self.indicator.close()
            for dev in devices.values():
                try:
                    dev.close()
                except OSError:
                    pass
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Push-to-talk background daemon for TinyASR."
    )
    parser.add_argument(
        "--hotkey",
        default=os.environ.get("TINYASR_HOTKEY", DEFAULT_HOTKEY),
        help=f"Hold-to-talk hotkey combo (default: {DEFAULT_HOTKEY}).",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("TINYASR_MODEL", DEFAULT_MODEL),
        help=f"TinyASR model pack ID or path (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--language",
        default=os.environ.get("TINYASR_LANGUAGE", DEFAULT_LANGUAGE),
        help=f"Language code inside the pack or 'auto' (default: {DEFAULT_LANGUAGE}).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=int(os.environ.get("TINYASR_THREADS", "4")),
        help="CPU threads for inference (default: 4).",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Refuse network downloads; only use cached models.",
    )
    parser.add_argument(
        "--no-clipboard",
        action="store_true",
        help="Do not copy the final transcript to the clipboard.",
    )
    parser.add_argument(
        "--no-type",
        action="store_true",
        help="Do not type the final transcript into the active window.",
    )
    parser.add_argument(
        "--no-trailing-space",
        action="store_true",
        help="Do not append a trailing space when typing into the active window.",
    )
    parser.add_argument(
        "--no-log-text",
        action="store_true",
        help="Do not print/log the final transcript text.",
    )
    parser.add_argument(
        "--no-indicator",
        action="store_true",
        help="Disable the floating on-screen listening pill.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    daemon = PushToTalkDaemon(args)

    def _stop(_signum, _frame) -> None:
        daemon.shutdown.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    return daemon.run()


if __name__ == "__main__":
    raise SystemExit(main())
