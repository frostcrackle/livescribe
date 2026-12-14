"""A small control window: pick an application, start and stop captions."""
from __future__ import annotations

import os
import signal
import socket
import subprocess
from datetime import datetime
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import apps, config

POSITIONS = (
    "bottom-center",
    "bottom-left",
    "bottom-right",
    "top-center",
    "top-left",
    "top-right",
)


class Picker:
    def __init__(self, initial_app: str | None = None, autostart: bool = False):
        self.initial_app = initial_app
        self.autostart = autostart
        self.ui = config.load_ui()
        self._suppress = True
        self.app = Gtk.Application(application_id="io.github.livescribe.Picker")
        self.app.connect("activate", self._on_activate)
        self.window: Gtk.ApplicationWindow | None = None
        self.app_names: list[str] = []
        self.labels: list[str] = []
        self.models: list = []
        self.child: subprocess.Popen[str] | None = None
        self.reader: threading.Thread | None = None

    # -- construction ---------------------------------------------------
    def _on_activate(self, app: Gtk.Application) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(
            b"""
            .title { font-size: 20px; font-weight: 700; }
            .status { color: alpha(currentColor, 0.65); }
            .caption { font-family: monospace; color: alpha(currentColor, 0.85); }
            """
        )
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

        window = Gtk.ApplicationWindow(application=app)
        window.set_title("livescribe")
        window.set_default_size(700, 690)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(18)
        outer.set_margin_bottom(18)
        outer.set_margin_start(18)
        outer.set_margin_end(18)

        title = Gtk.Label(label="Live captions for one application")
        title.set_xalign(0)
        title.add_css_class("title")
        outer.append(title)

        grid = Gtk.Grid(row_spacing=8, column_spacing=10)
        grid.set_hexpand(True)

        grid.attach(self._label("Application"), 0, 0, 1, 1)
        self.app_dropdown = Gtk.DropDown.new_from_strings(["Nothing is playing"])
        self.app_dropdown.set_hexpand(True)
        grid.attach(self.app_dropdown, 1, 0, 1, 1)
        self.refresh_button = Gtk.Button(label="Refresh")
        self.refresh_button.connect("clicked", lambda *_: self.refresh_apps())
        grid.attach(self.refresh_button, 2, 0, 1, 1)

        grid.attach(self._label("Model"), 0, 1, 1, 1)
        self.model_dropdown = Gtk.DropDown.new_from_strings(["Default model"])
        self.model_dropdown.set_hexpand(True)
        grid.attach(self.model_dropdown, 1, 1, 1, 1)
        choose = Gtk.Button(label="Choose…")
        choose.connect("clicked", self._choose_model)
        grid.attach(choose, 2, 1, 1, 1)

        grid.attach(self._label("Language"), 0, 2, 1, 1)
        self.language = Gtk.Entry()
        self.language.set_text("en")
        self.language.set_hexpand(False)
        self.language.set_width_chars(8)
        grid.attach(self.language, 1, 2, 1, 1)

        grid.attach(self._label("Placement"), 0, 3, 1, 1)
        placement = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.position_dropdown = Gtk.DropDown.new_from_strings(list(POSITIONS))
        self.position_dropdown.set_selected(
            POSITIONS.index(self.ui["position"]) if self.ui["position"] in POSITIONS else 0
        )
        placement.append(self.position_dropdown)
        self.screen_dropdown = Gtk.DropDown.new_from_strings(self._screen_labels())
        screens = self._screen_labels()
        self.screen_dropdown.set_selected(min(int(self.ui["screen"]), max(0, len(screens) - 1)))
        placement.append(self.screen_dropdown)
        grid.attach(placement, 1, 3, 2, 1)

        nudge = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for label, dx, dy in (("←", -40, 0), ("→", 40, 0), ("↑", 0, 30), ("↓", 0, -30)):
            button = Gtk.Button(label=label)
            button.set_tooltip_text("Move the overlay")
            button.connect("clicked", lambda _b, dx=dx, dy=dy: self._nudge(dx, dy))
            nudge.append(button)
        reset = Gtk.Button(label="Reset")
        reset.set_tooltip_text("Clear the arrow-key offset")
        reset.connect("clicked", lambda *_: self._reset_offset())
        nudge.append(reset)
        grid.attach(self._label("Move"), 0, 4, 1, 1)
        grid.attach(nudge, 1, 4, 2, 1)

        self.position_dropdown.connect("notify::selected", self._position_changed)
        self.screen_dropdown.connect("notify::selected", self._screen_changed)

        grid.attach(self._label("Style"), 0, 5, 1, 1)
        style = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.font_names = self._font_names()
        self.font_dropdown = Gtk.DropDown.new_from_strings(self.font_names)
        self.font_dropdown.set_hexpand(True)
        self.font_dropdown.set_enable_search(True)
        if self.ui["font"] in self.font_names:
            self.font_dropdown.set_selected(self.font_names.index(self.ui["font"]))
        style.append(self.font_dropdown)
        self.sizes = [20, 24, 28, 30, 32, 36, 40, 44, 48, 56]
        self.size_dropdown = Gtk.DropDown.new_from_strings([f"{size} px" for size in self.sizes])
        self.size_dropdown.set_selected(
            self.sizes.index(int(self.ui["font_size"])) if int(self.ui["font_size"]) in self.sizes else 3
        )
        style.append(self.size_dropdown)
        grid.attach(style, 1, 5, 2, 1)

        grid.attach(self._label("Opacity"), 0, 6, 1, 1)
        self.opacity_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.15, 1.0, 0.05
        )
        self.opacity_scale.set_digits(2)
        self.opacity_scale.set_draw_value(True)
        self.opacity_scale.set_hexpand(True)
        self.opacity_scale.set_value(float(self.ui["opacity"]))
        grid.attach(self.opacity_scale, 1, 6, 2, 1)

        self.font_dropdown.connect("notify::selected", self._style_changed)
        self.size_dropdown.connect("notify::selected", self._style_changed)
        self.opacity_scale.connect("value-changed", self._style_changed)

        grid.attach(self._label("Pause"), 0, 7, 1, 1)
        self.pauses = [0.3, 0.4, 0.45, 0.5, 0.7, 1.0]
        self.pause_dropdown = Gtk.DropDown.new_from_strings(
            [f"{pause:g} s" for pause in self.pauses]
        )
        if float(self.ui["pause"]) in self.pauses:
            self.pause_dropdown.set_selected(self.pauses.index(float(self.ui["pause"])))
        self.pause_dropdown.set_tooltip_text("Silence that ends a caption line; applies on next start")
        self.pause_dropdown.connect("notify::selected", self._pause_changed)
        grid.attach(self.pause_dropdown, 1, 7, 2, 1)

        grid.attach(self._label("Engine"), 0, 8, 1, 1)
        self.engine_dropdown = Gtk.DropDown.new_from_strings(
            ["Utterance (accurate)", "Streaming (low latency)"]
        )
        self.engine_dropdown.set_selected(0 if self.ui.get("engine", "utterance") == "utterance" else 1)
        self.engine_dropdown.set_tooltip_text("Applies on next start")
        self.engine_dropdown.connect("notify::selected", self._engine_changed)
        grid.attach(self.engine_dropdown, 1, 8, 2, 1)

        outer.append(grid)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.start_button = Gtk.Button(label="Start captions")
        self.start_button.add_css_class("suggested-action")
        self.start_button.connect("clicked", lambda *_: self.start())
        self.stop_button = Gtk.Button(label="Stop")
        self.stop_button.add_css_class("destructive-action")
        self.stop_button.connect("clicked", lambda *_: self.stop())
        self.stop_button.set_sensitive(False)
        buttons.append(self.start_button)
        buttons.append(self.stop_button)
        self.save_check = Gtk.CheckButton(label="Save transcript")
        self.save_check.set_active(bool(self.ui.get("save", True)))
        self.save_check.connect("toggled", self._save_toggled)
        buttons.append(self.save_check)
        open_transcripts = Gtk.Button(label="Transcripts")
        open_transcripts.set_tooltip_text("Open the transcript folder")
        open_transcripts.connect("clicked", self._open_transcripts)
        buttons.append(open_transcripts)
        outer.append(buttons)

        self.status = Gtk.Label(label="Pick an application that is playing audio.")
        self.status.set_xalign(0)
        self.status.set_wrap(True)
        self.status.add_css_class("status")
        outer.append(self.status)

        self.last_line = Gtk.Label(label="")
        self.last_line.set_xalign(0)
        self.last_line.set_wrap(True)
        self.last_line.set_lines(3)
        self.last_line.set_ellipsize(Pango.EllipsizeMode.END)
        self.last_line.add_css_class("caption")
        self.last_line.set_vexpand(True)
        self.last_line.set_valign(Gtk.Align.START)
        outer.append(self.last_line)

        hint = Gtk.Label(
            label="Captions appear in a click-through strip at the bottom of the active screen."
        )
        hint.set_xalign(0)
        hint.set_wrap(True)
        hint.add_css_class("status")
        outer.append(hint)

        window.set_child(outer)
        window.connect("close-request", self._on_close)
        window.present()

        self.window = window
        self._suppress = False
        self.refresh_apps()
        self.refresh_models()
        if self.initial_app:
            self._select_app(self.initial_app)
        if self.autostart:
            GLib.idle_add(self._autostart)
        GLib.timeout_add_seconds(3, self._auto_refresh)
        signal.signal(signal.SIGINT, lambda *_: GLib.idle_add(self._quit_clean))
        signal.signal(signal.SIGTERM, lambda *_: GLib.idle_add(self._quit_clean))

    def _screen_labels(self) -> list[str]:
        display = Gdk.Display.get_default()
        labels: list[str] = []
        if display is not None:
            monitors = display.get_monitors()
            for index in range(monitors.get_n_items()):
                monitor = monitors.get_item(index)
                geometry = monitor.get_geometry()
                labels.append(f"Screen {index + 1} — {monitor.get_model()}")
        return labels or ["Screen 1"]

    def _font_names(self) -> list[str]:
        display = Gdk.Display.get_default()
        names = ["Sans"]
        if display is not None:
            font_map = Gtk.Label().get_pango_context().get_font_map()
            names = sorted({f.get_name() for f in font_map.list_families()})
            if "Sans" in names:
                names.remove("Sans")
            names.insert(0, "Sans")
        return names

    def _engine_changed(self, *_args) -> None:
        if self._suppress:
            return
        engine = "utterance" if self.engine_dropdown.get_selected() == 0 else "streaming"
        self.ui["engine"] = engine
        config.save_ui(engine=engine)

    def _pause_changed(self, *_args) -> None:
        if self._suppress:
            return
        pause = self.pauses[self.pause_dropdown.get_selected()]
        self.ui["pause"] = pause
        config.save_ui(pause=pause)

    def _style_changed(self, *_args) -> None:
        if self._suppress:
            return
        font = self.font_names[self.font_dropdown.get_selected()]
        size = self.sizes[self.size_dropdown.get_selected()]
        opacity = round(float(self.opacity_scale.get_value()), 2)
        self.ui["font"] = font
        self.ui["font_size"] = size
        self.ui["opacity"] = opacity
        config.save_ui(font=font, font_size=size, opacity=opacity)
        if self.child is not None:
            self._send(f"font {font}")
            self._send(f"fontsize {size}")
            self._send(f"opacity {opacity}")

    def _position_changed(self, *_args) -> None:
        if self._suppress:
            return
        position = POSITIONS[self.position_dropdown.get_selected()]
        self.ui["position"] = position
        self.ui["dx"] = 0
        self.ui["dy"] = 0
        config.save_ui(position=position, dx=0, dy=0)
        if self.child is not None:
            self._send(f"position {position}")

    def _screen_changed(self, *_args) -> None:
        if self._suppress:
            return
        screen = self.screen_dropdown.get_selected()
        self.ui["screen"] = screen
        config.save_ui(screen=screen)
        if self.child is not None:
            self._send(f"screen {screen}")

    def _nudge(self, dx: int, dy: int) -> None:
        self.ui["dx"] = int(self.ui.get("dx", 0)) + dx
        self.ui["dy"] = int(self.ui.get("dy", 0)) + dy
        config.save_ui(dx=self.ui["dx"], dy=self.ui["dy"])
        if self.child is not None:
            self._send(f"nudge {dx} {dy}")

    def _reset_offset(self) -> None:
        self.ui["dx"] = 0
        self.ui["dy"] = 0
        config.save_ui(dx=0, dy=0)
        if self.child is not None:
            self._send("reset")

    def _send(self, command: str) -> None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.5)
                sock.connect(str(config.SOCKET_PATH))
                sock.sendall((command + "\n").encode())
        except OSError:
            pass

    @staticmethod
    def _label(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text)
        label.set_xalign(0)
        return label

    # -- lists ----------------------------------------------------------
    def refresh_apps(self) -> None:
        if self.child is not None:
            return
        grouped = apps.applications()
        names = list(grouped)
        labels = ["All audio output"] + [
            f"{name} — {len(grouped[name])} stream(s)" for name in names
        ]
        app_names = [None] + names
        if labels == self.labels and app_names == self.app_names:
            self.start_button.set_sensitive(True)
            return
        self.labels = labels
        previous = self._selected_app()
        self.app_dropdown.set_model(Gtk.StringList.new(labels))
        self.app_names = app_names
        if previous in app_names:
            self.app_dropdown.set_selected(app_names.index(previous))
        else:
            self.app_dropdown.set_selected(0)
        self.start_button.set_sensitive(True)
        if names:
            self.status.set_text("Pick an application, or caption all output.")
        else:
            self.status.set_text("Nothing is playing; All audio output is still available.")

    def refresh_models(self) -> None:
        self.models = []
        labels = ["Default model"]
        if config.MODEL_DIR.is_dir():
            for path in sorted(config.MODEL_DIR.glob("*.bin")) + sorted(
                config.MODEL_DIR.glob("*.ggml")
            ):
                self.models.append(path)
                labels.append(path.name)
        self.model_dropdown.set_model(Gtk.StringList.new(labels))

    def _auto_refresh(self) -> bool:
        if self.window is None:
            return False
        self.refresh_apps()
        return True

    def _select_app(self, name: str) -> None:
        if name in self.app_names:
            self.app_dropdown.set_selected(self.app_names.index(name))

    def _autostart(self) -> bool:
        self.start()
        return False

    def _quit_clean(self) -> bool:
        self.stop()
        if self.child is not None:
            try:
                self.child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.child.kill()
        self.app.quit()
        return False

    def _selected_app(self) -> str | None:
        index = self.app_dropdown.get_selected()
        if 0 <= index < len(self.app_names):
            return self.app_names[index]
        return None

    def _save_toggled(self, *_args) -> None:
        self.ui["save"] = bool(self.save_check.get_active())
        config.save_ui(save=self.ui["save"])

    def _open_transcripts(self, *_args) -> None:
        config.TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["xdg-open", str(config.TRANSCRIPT_DIR)])

    def _selected_model(self):
        index = self.model_dropdown.get_selected()
        if 1 <= index <= len(self.models):
            return self.models[index - 1]
        return None

    def _choose_model(self, *_args) -> None:
        dialog = Gtk.FileDialog(title="Choose a whisper.cpp model")
        filters = Gtk.FileFilter()
        filters.set_name("whisper.cpp models")
        filters.add_pattern("*.bin")
        filters.add_pattern("*.ggml")
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(filters)
        dialog.set_filters(store)
        dialog.open(self.window, None, self._model_chosen)

    def _model_chosen(self, dialog, result) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file is None:
            return
        path = file.get_path()
        if not path:
            return
        from pathlib import Path

        self.models.insert(0, Path(path))
        labels = ["Default model"] + [m.name for m in self.models]
        self.model_dropdown.set_model(Gtk.StringList.new(labels))
        self.model_dropdown.set_selected(1)

    # -- session --------------------------------------------------------
    def start(self) -> None:
        if self.child is not None:
            return
        name = self._selected_app()
        if name is None:
            cmd = [sys.executable, "-m", "livescribe", "run", "--all"]
            slug = "all-output"
        else:
            cmd = [sys.executable, "-m", "livescribe", "run", "--app", name]
            slug = name.replace("/", "_").replace(" ", "-")
        model = self._selected_model()
        if model is not None:
            cmd += ["--model", str(model)]
        language = self.language.get_text().strip()
        if language:
            cmd += ["--language", language]
        if self.engine_dropdown.get_selected() == 1:
            cmd += ["--streaming"]
        if self.save_check.get_active():
            config.TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            path = config.TRANSCRIPT_DIR / f"{stamp}-{slug}.txt"
            cmd += ["--save", str(path)]
        cmd += [
            "--screen",
            str(self.ui["screen"]),
            "--position",
            self.ui["position"],
            "--dx",
            str(self.ui["dx"]),
            "--dy",
            str(self.ui["dy"]),
            "--font",
            self.ui["font"],
            "--font-size",
            str(self.ui["font_size"]),
            "--opacity",
            str(self.ui["opacity"]),
            "--pause",
            str(self.ui["pause"]),
        ]

        env = os.environ.copy()
        self.child = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            env=env,
        )
        self.start_button.set_sensitive(False)
        self.stop_button.set_sensitive(True)
        self.refresh_button.set_sensitive(False)
        self.app_dropdown.set_sensitive(False)
        self.status.set_text(f"Starting — listening to {name}…")
        self.last_line.set_text("")
        self.reader = threading.Thread(target=self._read_output, daemon=True)
        self.reader.start()

    def _read_output(self) -> None:
        assert self.child is not None and self.child.stdout is not None
        for line in self.child.stdout:
            GLib.idle_add(self._on_line, line.strip())
        code = self.child.wait()
        GLib.idle_add(self._on_exit, code)

    def _on_line(self, line: str) -> bool:
        if not line:
            return False
        if line.startswith("["):
            self.last_line.set_text(line)
        elif line.startswith("status:"):
            self.status.set_text(line[7:].strip())
        elif "error" in line.lower() or "Traceback" in line or "no app matching" in line:
            self.status.set_text(line)
        return False

    def _on_exit(self, code: int) -> bool:
        self.child = None
        self.start_button.set_sensitive(bool(self.app_names))
        self.stop_button.set_sensitive(False)
        self.refresh_button.set_sensitive(True)
        self.app_dropdown.set_sensitive(True)
        if code == 0:
            self.status.set_text("Stopped.")
        else:
            self.status.set_text(f"Stopped (exit {code}). See the message above.")
        self.refresh_apps()
        return False

    def stop(self) -> None:
        if self.child is None:
            return
        self.status.set_text("Stopping…")
        self.child.terminate()

    def _on_close(self, *_args) -> bool:
        if self.child is not None:
            self.child.terminate()
            try:
                self.child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.child.kill()
        return False

    def run(self) -> None:
        self.app.run([])


def main() -> int:
    Picker().run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
