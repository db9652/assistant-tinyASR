#!/usr/bin/env python3
"""Minimal offline dictation tool powered by TinyASR."""

from __future__ import annotations

import argparse
import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

from tinyasr import Commit, Language, Model, Partial, _models

from platform_io import (
    CHANNELS,
    SAMPLE_BYTES,
    SAMPLE_RATE,
    copy_to_clipboard,
    notify,
    start_audio_capture,
    type_text,
)

DEFAULT_MODEL = "en-es-it-pt"
DEFAULT_LANGUAGE = "en"
CHUNK_MS = 250
CHUNK_BYTES = int(SAMPLE_RATE * CHANNELS * SAMPLE_BYTES * CHUNK_MS / 1000)
PID_FILE = Path("/tmp/tinyasr-dictate.pid")


def words_to_text(words) -> str:
    return "".join(
        (" " if i and not w.join else "") + w.text for i, w in enumerate(words)
    )


def format_committed(chunks: list[str]) -> str:
    text = " ".join(part.strip() for part in chunks if part.strip()).strip()
    # Collapse TinyASR's trailing/hesitation ellipses into a single period.
    text = re.sub(r"(?:\.{2,}|…+)", ".", text)
    # Ensure a space if sentence punctuation immediately precedes an uppercase word
    # (without affecting decimals like 3.14 or filenames like foo.py).
    return re.sub(r"([.?!])([A-Z])", r"\1 \2", text)


def record_and_stream(
    model: Model,
    language: str | None,
    stop_event: threading.Event,
    *,
    show_live: bool = True,
) -> str:
    """Capture mic audio until stop_event is set and return final transcript."""
    proc = start_audio_capture(SAMPLE_RATE)
    committed: list[str] = []
    stream = model.stream(language=language)

    def _emit_events(events) -> None:
        for ev in events:
            if isinstance(ev, Language):
                if show_live:
                    print(f"[lang: {ev.code}]", flush=True)
            elif isinstance(ev, Commit):
                text = words_to_text(ev.words)
                if text:
                    committed.append(text)
                    if show_live:
                        print(f"\r\033[K{text}", flush=True)
            elif isinstance(ev, Partial) and show_live:
                draft = words_to_text((*ev.open, *ev.tail))
                print(f"\r\033[K... {draft}", end="", flush=True)

    try:
        stdout = proc.stdout
        assert stdout is not None
        while not stop_event.is_set():
            chunk = stdout.read(CHUNK_BYTES)
            if not chunk:
                break
            _emit_events(stream.push(chunk))
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except Exception:
                proc.kill()
        _emit_events(stream.finish())
        stream.close()
        if show_live:
            print("", flush=True)

    return format_committed(committed)


def deliver_text(
    text: str,
    *,
    use_clipboard: bool,
    use_type: bool,
    trailing_space: bool = True,
    log_text: bool = True,
) -> None:
    if not text:
        print("(no speech detected)", flush=True)
        return
    if log_text:
        print(f"Final: {text}", flush=True)
    if use_clipboard:
        if copy_to_clipboard(text):
            print("[copied to clipboard]", flush=True)
        else:
            print("[clipboard tool unavailable]", flush=True)
    if use_type:
        typed = f"{text} " if trailing_space else text
        if type_text(typed):
            print("[typed into active window]", flush=True)
        else:
            print("[typing tool unavailable; use clipboard paste]", flush=True)


def run_toggle(args: argparse.Namespace) -> int:
    """Toggle recording using a PID file + SIGUSR1 (ideal for OS hotkeys)."""
    if PID_FILE.exists():
        try:
            pid = int(PID_FILE.read_text().strip())
            os.kill(pid, signal.SIGUSR1)
            print(f"Stopping active dictation session (pid {pid}).")
            return 0
        except ProcessLookupError:
            PID_FILE.unlink(missing_ok=True)
        except ValueError:
            PID_FILE.unlink(missing_ok=True)

    PID_FILE.write_text(str(os.getpid()))
    stop_event = threading.Event()

    def _handle_stop(_signum, _frame) -> None:
        stop_event.set()

    signal.signal(signal.SIGUSR1, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    try:
        model = Model(args.model, offline=args.offline, threads=args.threads)
        notify("TinyASR", "Listening...")
        print("Listening... (run --toggle again or Ctrl+C to stop)", flush=True)
        text = record_and_stream(model, args.language, stop_event, show_live=True)
        deliver_text(
            text,
            use_clipboard=not args.no_clipboard,
            use_type=not args.no_type,
            trailing_space=not args.no_trailing_space,
            log_text=not args.no_log_text,
        )
        if text:
            notify("TinyASR", text[:120] if not args.no_log_text else "Done.")
        return 0
    finally:
        PID_FILE.unlink(missing_ok=True)


def run_interactive(args: argparse.Namespace) -> int:
    print(f"Loading model '{args.model}' (threads={args.threads})...", flush=True)
    t0 = time.monotonic()
    model = Model(args.model, offline=args.offline, threads=args.threads)
    print(
        f"Ready in {time.monotonic() - t0:.2f}s. Languages: {', '.join(model.languages)}",
        flush=True,
    )
    print("Press Enter to start/stop dictation. Type 'q' and Enter to quit.\n", flush=True)

    try:
        while True:
            cmd = input("[Enter = start, q = quit] > ").strip().lower()
            if cmd in {"q", "quit", "exit"}:
                break

            stop_event = threading.Event()

            def _wait_enter() -> None:
                try:
                    input()
                except EOFError:
                    pass
                stop_event.set()

            waiter = threading.Thread(target=_wait_enter, daemon=True)
            waiter.start()
            print("Listening... press Enter to stop.", flush=True)
            text = record_and_stream(model, args.language, stop_event, show_live=True)
            deliver_text(
                text,
                use_clipboard=not args.no_clipboard,
                use_type=not args.no_type,
                trailing_space=not args.no_trailing_space,
            )
            print()
    except (KeyboardInterrupt, EOFError):
        print("\nBye.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Lightweight offline dictation powered by TinyASR."
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"TinyASR model pack ID or local path (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--language",
        default=DEFAULT_LANGUAGE,
        help=(
            f"Language code inside the pack (default: {DEFAULT_LANGUAGE}). "
            "Pass 'auto' to auto-detect among languages in the pack."
        ),
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=4,
        help="CPU threads for inference (1-64, default: 4).",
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
        help="Do not print/log the final transcript text (or include it in notifications).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--toggle",
        action="store_true",
        help="Start/stop recording via PID file (bind this command to a global OS hotkey).",
    )
    mode.add_argument(
        "--file",
        type=Path,
        help="Transcribe an audio file instead of recording from the microphone.",
    )
    mode.add_argument(
        "--list-models",
        action="store_true",
        help="List all built-in TinyASR model pack IDs and exit.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.list_models:
        print("\n".join(_models.MODEL_IDS))
        return 0

    lang = None if args.language.lower() == "auto" else args.language

    if args.file:
        model = Model(args.model, offline=args.offline, threads=args.threads)
        result = model.transcribe(args.file, language=lang)
        deliver_text(
            result.text,
            use_clipboard=not args.no_clipboard,
            use_type=not args.no_type,
            trailing_space=not args.no_trailing_space,
            log_text=not args.no_log_text,
        )
        return 0

    args.language = lang
    if args.toggle:
        return run_toggle(args)
    return run_interactive(args)


if __name__ == "__main__":
    raise SystemExit(main())
