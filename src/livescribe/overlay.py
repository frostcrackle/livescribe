"""A click-through caption strip on the wlr-layer-shell overlay layer.

Placement is a preset plus dx/dy offsets; typography is font, size and background
opacity. Both are remembered and can be changed live over a Unix socket.

Captions are paged, not reflowed: the committed transcript is wrapped to the
strip width and only its last two lines are drawn, so text already on screen does
not move when new words arrive.
"""
from __future__ import annotations

import os
import socket
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("Gtk4LayerShell", "1.0")

import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402
from gi.repository import Gtk4LayerShell as LayerShell  # noqa: E402

from . import config  # noqa: E402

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
        font: str = "Sans",
        font_size: int = 30,
        opacity: float = 0.78,
        width: int = 900,
        app_id: str = "io.github.livescribe.Overlay",
    ):
        self.position = position if position in POSITIONS else "bottom-center"
        self.screen = max(0, int(screen))
        self.dx = int(dx)
        self.dy = int(dy)
        self.font = font or "Sans"
        self.font_size = max(12, min(72, int(font_size)))
        self.opacity = max(0.15, min(1.0, float(opacity)))
        self.box_width = width
        self.app = Gtk.Application(application_id=app_id)
        self.app.connect("activate", self._on_activate)
        self.window: Gtk.ApplicationWindow | None = None
        self.box: Gtk.Box | None = None
        self.label: Gtk.Label | None = None
        self._provider: Gtk.CssProvider | None = None
        self._last_committed = ""
        self._last_shown = ""
        self._sock: socket.socket | None = None
        self._sock_stop = threading.Event()

    # -- styling --------------------------------------------------------
    @property
    def box_height(self) -> int:
        return int(2 * self.font_size * 1.34) + 20

    def _css(self) -> bytes:
        return (
            f".caption-box {{ background-color: rgba(0, 0, 0, {self.opacity:.2f}); "
            "border-radius: 16px; padding: 8px 26px; }"
            ".caption { color: #ffffff; font-weight: 600; }"
        ).encode()

    def _apply_font(self) -> None:
        if self.label is None or self.box is None:
            return
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_family_new(self.font))
        attrs.insert(Pango.attr_size_new(self.font_size * Pango.SCALE))
        self.label.set_attributes(attrs)
        self.box.set_size_request(self.box_width, self.box_height)
        self._apply_text(self._last_committed)

    def _apply_opacity(self) -> None:
        if self._provider is not None:
            self._provider.load_from_data(self._css())

    # -- construction ---------------------------------------------------
    def _on_activate(self, app: Gtk.Application) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(self._css())
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        self._provider = provider

        window = Gtk.ApplicationWindow(application=app)
        window.add_css_class("overlay")
        window.set_decorated(False)
        window.set_resizable(False)
        window.set_default_size(self.box_width, -1)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("caption-box")
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.END)
        box.set_size_request(self.box_width, self.box_height)
        box.set_opacity(0.0)

        label = Gtk.Label()
        label.add_css_class("caption")
        label.set_wrap(False)
        label.set_xalign(0.0)
        label.set_justify(Gtk.Justification.LEFT)
        label.set_valign(Gtk.Align.END)
        label.set_vexpand(True)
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
        self._apply_font()
        self._apply_screen()
        self._apply_placement()

        window.connect("realize", self._on_realize)
        window.connect("notify::default-width", lambda *_: self._punch_through())
        window.connect("notify::default-height", lambda *_: self._punch_through())
        window.connect("map", lambda *_: self._punch_through())
        window.present()
        GLib.idle_add(self._punch_through)
        self._start_socket()

    def _on_realize(self, window: Gtk.Window) -> None:
        self._punch_through()

    def _punch_through(self) -> bool:
        """Keep the whole surface click-through, including after a resize."""
        try:
            surface = self.window.get_surface() if self.window is not None else None
            if surface is not None:
                surface.set_input_region(cairo.Region())
        except Exception as error:
            print(f"overlay: click-through unavailable: {error}", flush=True)
        return False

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
        vertical_offset = self.dy if vertical == "bottom" else -self.dy
        LayerShell.set_anchor(self.window, vertical_edge, True)
        LayerShell.set_margin(self.window, vertical_edge, max(0, 90 + vertical_offset))

        if horizontal == "center":
            geometry = self._monitor_geometry()
            monitor_width = geometry.width if geometry else 2560
            left = max(0, (monitor_width - self.box_width) // 2 + self.dx)
            self.window.set_default_size(self.box_width, -1)
            LayerShell.set_anchor(self.window, LayerShell.Edge.LEFT, True)
            LayerShell.set_margin(self.window, LayerShell.Edge.LEFT, left)
        elif horizontal == "left":
            self.window.set_default_size(self.box_width, -1)
            LayerShell.set_anchor(self.window, LayerShell.Edge.LEFT, True)
            LayerShell.set_margin(self.window, LayerShell.Edge.LEFT, max(0, 120 + self.dx))
        else:
            self.window.set_default_size(self.box_width, -1)
            LayerShell.set_anchor(self.window, LayerShell.Edge.RIGHT, True)
            LayerShell.set_margin(self.window, LayerShell.Edge.RIGHT, max(0, 120 - self.dx))

    # -- setters --------------------------------------------------------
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

    def set_font(self, family: str) -> None:
        family = family.strip()
        if not family:
            return
        self.font = family
        self._apply_font()
        config.save_ui(font=self.font)

    def set_font_size(self, size: int) -> None:
        self.font_size = max(12, min(72, int(size)))
        self._apply_font()
        config.save_ui(font_size=self.font_size)

    def set_opacity(self, value: float) -> None:
        self.opacity = max(0.15, min(1.0, float(value)))
        self._apply_opacity()
        config.save_ui(opacity=self.opacity)

    # -- commands -------------------------------------------------------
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
        command, _, rest = data.partition(" ")
        rest = rest.strip()
        if command == "position" and rest:
            # A preset means that preset: drop nudges from the previous one.
            self.set_placement(position=rest, dx=0, dy=0)
        elif command == "reset":
            self.set_placement(dx=0, dy=0)
        elif command == "nudge" and rest:
            parts = rest.split()
            if len(parts) >= 2:
                self.set_placement(dx=self.dx + int(parts[0]), dy=self.dy + int(parts[1]))
        elif command == "screen" and rest:
            self.set_screen(int(rest))
        elif command == "font" and rest:
            self.set_font(rest)
        elif command == "fontsize" and rest:
            self.set_font_size(int(rest))
        elif command == "opacity" and rest:
            self.set_opacity(float(rest))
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
        GLib.idle_add(self._apply_text, committed)

    def _apply_text(self, committed: str) -> bool:
        if self.box is None or self.label is None:
            return False
        self._last_committed = committed
        if not committed:
            self.box.set_opacity(0.0)
            self._last_shown = ""
            self.label.set_text("")
            return False
        self.box.set_opacity(1.0)

        layout = self.label.create_pango_layout(committed)
        width = max(200, self.box_width - 52)
        layout.set_width(width * Pango.SCALE)
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        lines = layout.get_lines()
        chunks: list[str] = []
        for line in lines:
            start = int(line.start_index)
            length = int(line.length)
            if length > 0:
                chunk = committed[start : start + length].strip()
                if chunk:
                    chunks.append(chunk)
        if not chunks:
            chunks = [committed]
        shown = "\n".join(chunks[-2:])
        import os
        if os.environ.get("LIVESCRIBE_DEBUG"):
            print("overlay text:", repr(committed[:50]), "lines", len(lines), "chunks", len(chunks), "shown", repr(shown[:60]), flush=True)
        if shown != self._last_shown:
            self._last_shown = shown
            self.label.set_text(shown)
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
