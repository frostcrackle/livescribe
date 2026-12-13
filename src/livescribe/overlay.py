"""A click-through caption strip on the wlr-layer-shell overlay layer.

Placement is a preset (bottom-center, bottom-left, …) plus small dx/dy offsets,
remembered in ~/.config/livescribe/config.json. A running overlay also listens on
$XDG_RUNTIME_DIR/livescribe.sock, so the picker can move it live.
"""
from __future__ import annotations

import os
import socket
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")

import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402
from gi.repository import Gtk4LayerShell as LayerShell  # noqa: E402

from . import config  # noqa: E402

_CSS = b"""
window.overlay { background: transparent; }
.caption-box { background-color: rgba(0, 0, 0, 0.78); border-radius: 16px; padding: 8px 26px; }
.caption { color: #ffffff; font-weight: 600; }
"""

EDGES = (
    LayerShell.Edge.TOP,
    LayerShell.Edge.BOTTOM,
    LayerShell.Edge.LEFT,
    LayerShell.Edge.RIGHT,
)

POSITIONS = (
    "bottom-center",
    "bottom-left",
    "bottom-right",
    "top-center",
    "top-left",
    "top-right",
)


class Overlay:
    def __init__(
        self,
        position: str = "bottom-center",
        screen: int = 0,
        dx: int = 0,
        dy: int = 0,
        width: int = 1400,
        font_size: int = 30,
        app_id: str = "io.github.livescribe.Overlay",
    ):
        self.position = position if position in POSITIONS else "bottom-center"
        self.screen = max(0, int(screen))
        self.dx = int(dx)
        self.dy = int(dy)
        self.width = width
        self.font_size = font_size
        self.box_width = 1100
        self.box_height = 100
        self._last_markup = ""
        self.app = Gtk.Application(application_id=app_id)
        self.app.connect("activate", self._on_activate)
        self.window: Gtk.ApplicationWindow | None = None
        self.box: Gtk.Box | None = None
        self.label: Gtk.Label | None = None
        self._sock: socket.socket | None = None
        self._sock_stop = threading.Event()

    # -- construction ---------------------------------------------------
    def _on_activate(self, app: Gtk.Application) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(_CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

        window = Gtk.ApplicationWindow(application=app)
        window.add_css_class("overlay")
        window.set_decorated(False)
        window.set_resizable(False)
        window.set_default_size(self.width, -1)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("caption-box")
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.END)
        box.set_size_request(self.box_width, self.box_height)
        box.set_opacity(0.0)

        label = Gtk.Label()
        label.set_use_markup(True)
        label.add_css_class("caption")
        label.set_wrap(True)
        label.set_justify(Gtk.Justification.LEFT)
        label.set_xalign(0.0)
        label.set_valign(Gtk.Align.END)
        label.set_vexpand(True)
        label.set_lines(2)
        label.set_ellipsize(Pango.EllipsizeMode.START)
        box.append(label)
        window.set_child(box)

        if not LayerShell.is_supported():
            print(
                "overlay: wlr-layer-shell is unavailable; run on Wayland with gtk4-layer-shell installed.",
                flush=True,
            )
        LayerShell.init_for_window(window)
        LayerShell.set_namespace(window, "livescribe")
        LayerShell.set_layer(window, LayerShell.Layer.OVERLAY)
        LayerShell.set_keyboard_mode(window, LayerShell.KeyboardMode.NONE)
        LayerShell.set_exclusive_zone(window, -1)

        self.window = window
        self.box = box
        self.label = label
        self._apply_screen()
        self._apply_placement()

        window.connect("realize", self._on_realize)
        window.present()
        self._start_socket()

    def _on_realize(self, window: Gtk.Window) -> None:
        try:
            surface = window.get_surface()
            if surface is not None:
                surface.set_input_region(cairo.Region())
        except Exception as error:
            print(f"overlay: click-through unavailable: {error}", flush=True)

    def _monitors(self):
        display = Gdk.Display.get_default()
        return display.get_monitors() if display else None

    def _monitor_geometry(self):
        monitors = self._monitors()
        if monitors is not None and 0 <= self.screen < monitors.get_n_items():
            return monitors.get_item(self.screen).get_geometry()
        return None

    def _apply_screen(self) -> None:
        if self.window is None:
            return
        monitors = self._monitors()
        if monitors is None:
            return
        if 0 <= self.screen < monitors.get_n_items():
            try:
                LayerShell.set_monitor(self.window, monitors.get_item(self.screen))
            except Exception as error:
                print(f"overlay: could not move to screen {self.screen}: {error}", flush=True)

    def _apply_placement(self) -> None:
        if self.window is None:
            return
        for edge in EDGES:
            LayerShell.set_anchor(self.window, edge, False)
        for edge in EDGES:
            LayerShell.set_margin(self.window, edge, 0)

        vertical, horizontal = self.position.split("-", 1)
        vertical_edge = LayerShell.Edge.TOP if vertical == "top" else LayerShell.Edge.BOTTOM
        # dy is positive upwards, whatever edge we are anchored to.
        vertical_offset = self.dy if vertical == "bottom" else -self.dy
        LayerShell.set_anchor(self.window, vertical_edge, True)
        LayerShell.set_margin(self.window, vertical_edge, max(0, 90 + vertical_offset))

        if horizontal == "center":
            geometry = self._monitor_geometry()
            width = max(400, (geometry.width if geometry else 2560) - 240)
            self.window.set_default_size(width, -1)
            LayerShell.set_anchor(self.window, LayerShell.Edge.LEFT, True)
            LayerShell.set_anchor(self.window, LayerShell.Edge.RIGHT, True)
            LayerShell.set_margin(self.window, LayerShell.Edge.LEFT, max(0, 120 + self.dx))
            LayerShell.set_margin(self.window, LayerShell.Edge.RIGHT, max(0, 120 - self.dx))
        elif horizontal == "left":
            self.window.set_default_size(self.box_width, -1)
            LayerShell.set_anchor(self.window, LayerShell.Edge.LEFT, True)
            LayerShell.set_margin(self.window, LayerShell.Edge.LEFT, max(0, 120 + self.dx))
        else:
            self.window.set_default_size(self.box_width, -1)
            LayerShell.set_anchor(self.window, LayerShell.Edge.RIGHT, True)
            LayerShell.set_margin(self.window, LayerShell.Edge.RIGHT, max(0, 120 - self.dx))

    # -- commands -------------------------------------------------------
    def set_placement(self, position: str | None = None, dx: int | None = None, dy: int | None = None) -> None:
        if position in POSITIONS:
            self.position = position
        if dx is not None:
            self.dx = int(dx)
        if dy is not None:
            self.dy = int(dy)
        self._apply_placement()
        config.save_ui(position=self.position, dx=self.dx, dy=self.dy)

    def set_screen(self, screen: int) -> None:
        self.screen = max(0, int(screen))
        self._apply_screen()
        self._apply_placement()
        config.save_ui(screen=self.screen)

    def _start_socket(self) -> None:
        path = config.SOCKET_PATH
        try:
            path.unlink(missing_ok=True)
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(path))
            os.chmod(path, 0o600)
            server.listen(4)
        except OSError as error:
            print(f"overlay: cannot listen on {path}: {error}", flush=True)
            return
        self._sock = server
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _accept_loop(self) -> None:
        while not self._sock_stop.is_set() and self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                break
            with conn:
                try:
                    data = conn.recv(2048).decode(errors="replace").strip()
                except OSError:
                    continue
            if data:
                GLib.idle_add(self._handle, data)

    def _handle(self, data: str) -> bool:
        parts = data.split()
        if not parts:
            return False
        command = parts[0]
        if command == "position" and len(parts) >= 2:
            # A preset means that preset: drop any nudges from the previous one.
            self.set_placement(position=parts[1], dx=0, dy=0)
        elif command == "reset":
            self.set_placement(dx=0, dy=0)
        elif command == "nudge" and len(parts) >= 3:
            self.set_placement(dx=self.dx + int(parts[1]), dy=self.dy + int(parts[2]))
        elif command == "screen" and len(parts) >= 2:
            self.set_screen(int(parts[1]))
        return False

    def _stop_socket(self) -> None:
        self._sock_stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        config.SOCKET_PATH.unlink(missing_ok=True)

    # -- captions -------------------------------------------------------
    def update(self, prev: str, committed: str, tentative: str) -> None:
        GLib.idle_add(self._apply_text, committed, tentative)

    def _apply_text(self, committed: str, tentative: str) -> bool:
        if self.box is None or self.label is None:
            return False
        has_text = bool(committed or tentative)
        self.box.set_opacity(1.0 if has_text else 0.0)
        markup = GLib.markup_escape_text(committed)
        if tentative:
            tail = GLib.markup_escape_text(tentative)
            markup = f'{markup} <span foreground="#aeb6bf">{tail}</span>' if markup else tail
        if markup != self._last_markup:
            self._last_markup = markup
            self.label.set_markup(markup)
        return False

    # -- lifecycle ------------------------------------------------------
    def run(self) -> None:
        self.app.run([])

    def quit(self) -> None:
        GLib.idle_add(self._quit)

    def _quit(self) -> bool:
        self._stop_socket()
        self.app.quit()
        return False
