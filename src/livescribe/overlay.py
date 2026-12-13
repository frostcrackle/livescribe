"""A click-through caption strip on the wlr-layer-shell overlay layer."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")

import cairo  # noqa: E402
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402
from gi.repository import Gtk4LayerShell as LayerShell  # noqa: E402

_CSS = b"""
window.overlay { background: transparent; }
.caption-box { background-color: rgba(0, 0, 0, 0.78); border-radius: 16px; padding: 8px 26px; }
.caption { color: #ffffff; font-weight: 600; }
.caption-prev { color: rgba(255, 255, 255, 0.60); font-weight: 500; }
"""


class Overlay:
    def __init__(
        self,
        width: int = 1100,
        margin_bottom: int = 90,
        font_size: int = 30,
        app_id: str = "io.github.livescribe.Overlay",
    ):
        self.width = width
        self.margin_bottom = margin_bottom
        self.font_size = font_size
        self.app = Gtk.Application(application_id=app_id)
        self.app.connect("activate", self._on_activate)
        self.window: Gtk.ApplicationWindow | None = None
        self.box: Gtk.Box | None = None
        self.prev_label: Gtk.Label | None = None
        self.cur_label: Gtk.Label | None = None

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

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("caption-box")
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.END)
        box.set_opacity(0.0)

        prev = Gtk.Label()
        prev.set_use_markup(True)
        prev.add_css_class("caption-prev")
        prev.add_css_class("caption")
        prev.set_wrap(True)
        prev.set_justify(Gtk.Justification.CENTER)
        prev.set_max_width_chars(58)
        prev.set_visible(False)

        cur = Gtk.Label()
        cur.set_use_markup(True)
        cur.add_css_class("caption")
        cur.set_wrap(True)
        cur.set_justify(Gtk.Justification.CENTER)
        cur.set_max_width_chars(58)
        cur.set_lines(2)
        cur.set_ellipsize(Pango.EllipsizeMode.START)

        box.append(prev)
        box.append(cur)
        window.set_child(box)

        if not LayerShell.is_supported():
            print(
                "overlay: wlr-layer-shell is unavailable; captions will be a normal window. "
                "Install gtk4-layer-shell and run on a Wayland session.",
                flush=True,
            )
        LayerShell.init_for_window(window)
        LayerShell.set_namespace(window, "livescribe")
        LayerShell.set_layer(window, LayerShell.Layer.OVERLAY)
        LayerShell.set_anchor(window, LayerShell.Edge.BOTTOM, True)
        LayerShell.set_anchor(window, LayerShell.Edge.LEFT, True)
        LayerShell.set_anchor(window, LayerShell.Edge.RIGHT, True)
        LayerShell.set_margin(window, LayerShell.Edge.BOTTOM, self.margin_bottom)
        LayerShell.set_margin(window, LayerShell.Edge.LEFT, 120)
        LayerShell.set_margin(window, LayerShell.Edge.RIGHT, 120)
        LayerShell.set_keyboard_mode(window, LayerShell.KeyboardMode.NONE)
        LayerShell.set_exclusive_zone(window, -1)

        window.connect("realize", self._on_realize)
        window.present()

        self.window = window
        self.box = box
        self.prev_label = prev
        self.cur_label = cur

    def _on_realize(self, window: Gtk.Window) -> None:
        # An empty input region makes the whole surface click-through.
        try:
            surface = window.get_surface()
            if surface is not None:
                surface.set_input_region(cairo.Region())
        except Exception as error:  # older GTK/GDK: fall back to a strip that takes clicks
            print(f"overlay: click-through unavailable: {error}", flush=True)

    # -- updates --------------------------------------------------------
    def update(self, prev: str, committed: str, tentative: str) -> None:
        GLib.idle_add(self._apply, prev, committed, tentative)

    def _apply(self, prev: str, committed: str, tentative: str) -> bool:
        if self.box is None or self.prev_label is None or self.cur_label is None:
            return False
        has_text = bool(committed or tentative)
        self.box.set_opacity(1.0 if has_text else 0.0)
        self.prev_label.set_visible(False)
        markup = GLib.markup_escape_text(committed)
        if tentative:
            tail = GLib.markup_escape_text(tentative)
            markup = f'{markup} <span foreground="#aeb6bf">{tail}</span>' if markup else tail
        self.cur_label.set_markup(markup)
        return False

    # -- lifecycle ------------------------------------------------------
    def run(self) -> None:
        self.app.run([])

    def quit(self) -> None:
        GLib.idle_add(self.app.quit)
