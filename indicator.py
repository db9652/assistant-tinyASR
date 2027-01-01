#!/usr/bin/env python3
"""Minimal non-focus-stealing Wayland overlay pill for TinyASR.

Run with /usr/bin/python3 (uses system GTK 3 + libgtk-layer-shell.so.0).
Controlled over stdin, one command per line:
  listening   - show red pulsing "Listening..." pill
  processing  - show amber "Transcribing..." pill
  hide        - hide the pill
  quit        - exit cleanly
"""

from __future__ import annotations

import ctypes
import os
import sys

# Ensure layer-shell is loaded before GTK initializes Wayland surfaces.
LAYER_SHELL_SO = "/usr/lib/x86_64-linux-gnu/libgtk-layer-shell.so.0"
if os.path.exists(LAYER_SHELL_SO) and LAYER_SHELL_SO not in os.environ.get("LD_PRELOAD", ""):
    env = os.environ.copy()
    prev = env.get("LD_PRELOAD", "")
    env["LD_PRELOAD"] = f"{LAYER_SHELL_SO}:{prev}" if prev else LAYER_SHELL_SO
    os.execve(sys.executable, [sys.executable, *sys.argv], env)

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

# gtk-layer-shell 0.8 enum values
LAYER_OVERLAY = 3
EDGE_BOTTOM = 3
KEYBOARD_MODE_NONE = 0

CSS = b"""
window.tinyasr-pill {
    background-color: transparent;
}
.pill-box {
    background-color: rgba(24, 24, 28, 0.92);
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 999px;
    padding: 8px 16px;
}
.pill-dot-listening {
    background-color: #ff453a;
    border-radius: 999px;
    min-width: 10px;
    min-height: 10px;
}
.pill-dot-dim {
    background-color: rgba(255, 69, 58, 0.35);
    border-radius: 999px;
    min-width: 10px;
    min-height: 10px;
}
.pill-dot-processing {
    background-color: #ffb340;
    border-radius: 999px;
    min-width: 10px;
    min-height: 10px;
}
.pill-label {
    color: #f5f5f7;
    font-size: 13px;
    font-weight: 600;
}
"""


def _load_layer_shell() -> ctypes.CDLL | None:
    if not os.path.exists(LAYER_SHELL_SO):
        return None
    try:
        lib = ctypes.CDLL(LAYER_SHELL_SO, mode=ctypes.RTLD_GLOBAL)
        lib.gtk_layer_is_supported.restype = ctypes.c_int
        if not lib.gtk_layer_is_supported():
            return None
        lib.gtk_layer_init_for_window.argtypes = [ctypes.c_void_p]
        lib.gtk_layer_set_layer.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.gtk_layer_set_anchor.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.gtk_layer_set_margin.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.gtk_layer_set_keyboard_mode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.gtk_layer_set_exclusive_zone.argtypes = [ctypes.c_void_p, ctypes.c_int]
        return lib
    except OSError:
        return None


def _gtk_window_ptr(win: Gtk.Window) -> int:
    ctypes.pythonapi.PyCapsule_GetPointer.restype = ctypes.c_void_p
    ctypes.pythonapi.PyCapsule_GetPointer.argtypes = [ctypes.py_object, ctypes.c_char_p]
    return ctypes.pythonapi.PyCapsule_GetPointer(win.__gpointer__, None)


class ListeningIndicator:
    def __init__(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.win.set_title("TinyASR Indicator")
        self.win.set_decorated(False)
        self.win.set_resizable(False)
        self.win.set_accept_focus(False)
        self.win.set_focus_on_map(False)
        self.win.set_skip_taskbar_hint(True)
        self.win.set_skip_pager_hint(True)
        self.win.set_keep_above(True)
        self.win.set_app_paintable(True)
        screen = self.win.get_screen()
        visual = screen.get_rgba_visual()
        if visual is not None:
            self.win.set_visual(visual)
        self.win.get_style_context().add_class("tinyasr-pill")

        lib = _load_layer_shell()
        if lib is not None:
            ptr = _gtk_window_ptr(self.win)
            lib.gtk_layer_init_for_window(ptr)
            lib.gtk_layer_set_layer(ptr, LAYER_OVERLAY)
            lib.gtk_layer_set_anchor(ptr, EDGE_BOTTOM, 1)
            lib.gtk_layer_set_margin(ptr, EDGE_BOTTOM, 76)
            lib.gtk_layer_set_keyboard_mode(ptr, KEYBOARD_MODE_NONE)
            lib.gtk_layer_set_exclusive_zone(ptr, 0)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.get_style_context().add_class("pill-box")

        self.dot = Gtk.Box()
        self.dot.set_valign(Gtk.Align.CENTER)
        self.dot.get_style_context().add_class("pill-dot-listening")

        self.label = Gtk.Label(label="Listening…")
        self.label.get_style_context().add_class("pill-label")

        box.pack_start(self.dot, False, False, 0)
        box.pack_start(self.label, False, False, 0)
        self.win.add(box)

        self._pulse_timer: int | None = None
        self._pulse_bright = True
        self._state = "hidden"

        # Watch stdin non-blockingly inside the GLib main loop.
        channel = GLib.IOChannel.unix_new(sys.stdin.fileno())
        GLib.io_add_watch(channel, GLib.IO_IN | GLib.IO_HUP, self._on_stdin)

    def _clear_dot_classes(self) -> None:
        ctx = self.dot.get_style_context()
        for cls in ("pill-dot-listening", "pill-dot-dim", "pill-dot-processing"):
            ctx.remove_class(cls)

    def _stop_pulse(self) -> None:
        if self._pulse_timer is not None:
            GLib.source_remove(self._pulse_timer)
            self._pulse_timer = None

    def _toggle_pulse(self) -> bool:
        if self._state != "listening":
            self._pulse_timer = None
            return False
        self._pulse_bright = not self._pulse_bright
        self._clear_dot_classes()
        self.dot.get_style_context().add_class(
            "pill-dot-listening" if self._pulse_bright else "pill-dot-dim"
        )
        return True

    def set_state(self, state: str) -> None:
        state = state.strip().lower()
        if state == "listening":
            self._state = "listening"
            self._pulse_bright = True
            self._clear_dot_classes()
            self.dot.get_style_context().add_class("pill-dot-listening")
            self.label.set_text("Listening…")
            self.win.show_all()
            self._stop_pulse()
            self._pulse_timer = GLib.timeout_add(450, self._toggle_pulse)
        elif state == "processing":
            self._state = "processing"
            self._stop_pulse()
            self._clear_dot_classes()
            self.dot.get_style_context().add_class("pill-dot-processing")
            self.label.set_text("Transcribing…")
            self.win.show_all()
        elif state == "hide":
            self._state = "hidden"
            self._stop_pulse()
            self.win.hide()
        elif state == "quit":
            self._stop_pulse()
            Gtk.main_quit()

    def _on_stdin(self, source: GLib.IOChannel, condition: GLib.IOCondition) -> bool:
        if condition & GLib.IO_HUP:
            Gtk.main_quit()
            return False
        try:
            status, line, _length, _term = source.read_line()
        except Exception:
            Gtk.main_quit()
            return False
        if status == GLib.IOStatus.NORMAL and line:
            self.set_state(line)
        elif status == GLib.IOStatus.EOF:
            Gtk.main_quit()
            return False
        return True


def main() -> int:
    ListeningIndicator()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
