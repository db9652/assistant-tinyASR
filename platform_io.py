"""Cross-platform audio capture, clipboard, and text-injection helpers.

Linux (Wayland/COSMIC & X11) works out of the box using system tools
(`pw-record`/`parecord`/`arecord`, `wl-copy`, `wtype`/`xdotool`).
Windows and macOS adapters can be plugged in behind the same functions.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_BYTES = 2  # signed 16-bit little-endian PCM


def is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or (
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    )


def start_audio_capture(sample_rate: int = SAMPLE_RATE) -> subprocess.Popen[bytes]:
    """Start capturing raw 16 kHz mono s16le PCM to stdout."""
    if sys.platform.startswith("linux"):
        if shutil.which("pw-record"):
            cmd = [
                "pw-record",
                f"--rate={sample_rate}",
                f"--channels={CHANNELS}",
                "--format=s16",
                "-",
            ]
        elif shutil.which("parecord"):
            cmd = [
                "parecord",
                f"--rate={sample_rate}",
                f"--channels={CHANNELS}",
                "--format=s16le",
                "--raw",
            ]
        elif shutil.which("arecord"):
            cmd = [
                "arecord",
                "-q",
                "-f",
                "S16_LE",
                "-r",
                str(sample_rate),
                "-c",
                str(CHANNELS),
                "-t",
                "raw",
                "-",
            ]
        else:
            raise RuntimeError(
                "No supported Linux audio recorder found (need pw-record, parecord, or arecord)."
            )
        return subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )

    raise NotImplementedError(
        f"Live audio capture is not implemented for {sys.platform} yet. "
        "Add a sounddevice/PortAudio backend here for Windows/macOS."
    )


def copy_to_clipboard(text: str) -> bool:
    """Copy text to the system clipboard. Returns True if successful."""
    if not text:
        return False

    if sys.platform.startswith("linux"):
        if is_wayland() and shutil.which("wl-copy"):
            subprocess.run(["wl-copy", "--"], input=text.encode("utf-8"), check=False)
            return True
        if shutil.which("xclip"):
            subprocess.run(
                ["xclip", "-selection", "clipboard"],
                input=text.encode("utf-8"),
                check=False,
            )
            return True
        return False

    if sys.platform == "darwin" and shutil.which("pbcopy"):
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=False)
        return True

    if sys.platform == "win32":
        subprocess.run(["clip"], input=text.encode("utf-16le"), check=False)
        return True

    return False


def type_text(text: str) -> bool:
    """Type text into the currently focused window. Returns True if successful."""
    if not text:
        return False

    if sys.platform.startswith("linux"):
        if is_wayland() and shutil.which("wtype"):
            # `--` prevents text starting with `-` from being parsed as flags.
            res = subprocess.run(["wtype", "--", text], check=False)
            return res.returncode == 0
        if shutil.which("xdotool"):
            res = subprocess.run(
                ["xdotool", "type", "--clearmodifiers", "--", text],
                check=False,
            )
            return res.returncode == 0
        return False

    return False


def notify(title: str, body: str) -> None:
    """Best-effort desktop notification."""
    if sys.platform.startswith("linux") and shutil.which("notify-send"):
        subprocess.run(["notify-send", title, body], check=False)
