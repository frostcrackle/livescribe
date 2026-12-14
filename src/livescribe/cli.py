"""Command line entry point."""
from __future__ import annotations

import argparse
import os
from datetime import datetime
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from . import apps, config
from .asr import Engine, WhisperServer
from .system import SystemTap
from .tap import PortTap


def _ensure_overlay_runtime() -> None:
    """gtk4-layer-shell must be linked before libwayland; PyGObject loads it too late."""
    if os.environ.get("LIVESCRIBE_OVERLAY_RUNTIME") == "1":
        return
    candidates = [
        "/usr/lib/libgtk4-layer-shell.so",
        "/usr/lib/x86_64-linux-gnu/libgtk4-layer-shell.so",
        "/usr/local/lib/libgtk4-layer-shell.so",
    ]
    preload = next((path for path in candidates if Path(path).exists()), None)
    if preload is None:
        return
    env = dict(os.environ)
    env["LIVESCRIBE_OVERLAY_RUNTIME"] = "1"
    existing = env.get("LD_PRELOAD")
    env["LD_PRELOAD"] = f"{preload}:{existing}" if existing else preload
    env.setdefault("GDK_BACKEND", "wayland")
    os.execvpe(sys.executable, [sys.executable, "-m", "livescribe", *sys.argv[1:]], env)


def _model(path: str | None) -> Path:
    model = Path(path).expanduser() if path else config.default_model()
    if model is None or not model.exists():
        raise SystemExit(
            "no model found. Put a ggml model in ~/.local/share/livescribe/models "
            "or pass --model /path/to/ggml-model.bin"
        )
    return model


def _server(model: Path, threads: int, beam_size: int | None = None, prompt: str = "") -> WhisperServer:
    binary = config.server_binary()
    if binary is None or not Path(binary).exists():
        raise SystemExit(
            "whisper-server not found. Run scripts/build_whisper.sh, or set LIVESCRIBE_SERVER."
        )
    server = WhisperServer(
        binary, model, threads=threads, beam_size=beam_size, prompt=prompt
    )
    server.start()
    return server


def _overlay_or_none(no_overlay: bool):
    if no_overlay:
        return None
    from .overlay import Overlay

    ui = config.load_ui()
    return Overlay(
        position=ui["position"],
        screen=int(ui["screen"]),
        dx=int(ui["dx"]),
        dy=int(ui["dy"]),
    )


def cmd_list(_args: argparse.Namespace) -> int:
    grouped = apps.applications()
    if not grouped:
        print("nothing is playing audio")
        return 0
    width = max(len(name) for name in grouped)
    for name, streams in sorted(grouped.items(), key=lambda item: item[0].lower()):
        media = " | ".join(s.media for s in streams if s.media)
        count = f"{len(streams)} stream{'s' if len(streams) != 1 else ''}"
        print(f"{name:<{width}}  {count:<10}  {media}")
    return 0


def _tagger():
    try:
        from .sounds import SoundTagger

        return SoundTagger()
    except Exception:
        return None


def cmd_run(args: argparse.Namespace) -> int:
    model = _model(args.model)
    if args.device:
        app_name = None
        app_label = f"Output {args.device}"
    elif args.all:
        app_name = None
        app_label = "All audio output"
    else:
        if not args.app:
            raise SystemExit("pass --app NAME, or --all for the whole output")
        app_name = apps.resolve(args.app)
        app_label = app_name
    print(f"livescribe: capturing {app_label} with {model.name}", flush=True)

    save = None
    if args.save:
        path = Path(args.save).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        save = path.open("a", encoding="utf-8", buffering=1)
        save.write(f"# livescribe {datetime.now():%Y-%m-%d %H:%M:%S} — {app_label}\n")

    def write_line(text: str) -> None:
        if save is not None:
            save.write(f"[{datetime.now():%H:%M:%S}] {text}\n")
            save.flush()

    server = _server(model, args.threads, args.beam_size, args.prompt or "")
    ui = config.load_ui()
    for key in ("position", "screen", "dx", "dy", "font", "font_size", "opacity"):
        value = getattr(args, key, None)
        if value is not None:
            ui[key] = value
    config.save_ui(**ui)
    overlay = None
    if not args.no_overlay:
        from .overlay import Overlay

        overlay = Overlay(
            position=ui["position"],
            screen=int(ui["screen"]),
            dx=int(ui["dx"]),
            dy=int(ui["dy"]),
            font=ui["font"],
            font_size=int(ui["font_size"]),
            opacity=float(ui["opacity"]),
        )
    stop = threading.Event()

    def on_update(prev: str, committed: str, tentative: str, final: bool) -> None:
        if overlay is not None:
            overlay.update("", committed, tentative)
        if final and (committed or prev):
            line = committed or prev
            print(f"[{engine.audio_time:7.2f}s  lag {engine.lag:4.2f}s] {line}", flush=True)
            write_line(line)

    def on_event(tag: str) -> None:
        if overlay is not None:
            overlay.update("", f"[{tag}]", "")
        print(f"[{engine.audio_time:7.2f}s] [{tag}]", flush=True)
        write_line(f"[{tag}]")

    if args.streaming:
        engine = Engine(
            server,
            on_update,
            language=args.language or None,
            window=args.window,
            hop=args.hop,
            pause=args.pause,
            tagger=_tagger(),
            on_event=on_event,
        )
    else:
        from .utterance import UtteranceEngine

        engine = UtteranceEngine(
            server,
            on_update,
            language=args.language or None,
            min_silence=args.pause,
            tagger=_tagger(),
            on_event=on_event,
        )
    if args.all or args.device:
        tap = SystemTap(engine.feed, device=args.device)
    else:
        tap = PortTap(app_name, engine.feed)
    tap.start()
    print(f"status: listening to {app_label}", flush=True)
    if args.streaming:
        worker = threading.Thread(target=engine.run, args=(stop,), daemon=True)
        worker.start()

    def status_loop() -> None:
        warned = False
        while not stop.wait(1.0):
            if getattr(engine, "non_speech", False):
                warned = False
                continue
            vad = getattr(engine, "vad", None)
            if vad is not None:
                try:
                    if vad.is_speech_detected():
                        warned = False
                        continue
                except Exception:
                    pass
            quiet = engine.audio_time - engine.last_speech_at
            if quiet > 4.0 and not warned:
                print(
                    "status: waiting for audio — check that the app is playing and not muted",
                    flush=True,
                )
                warned = True
            elif quiet <= 2.0:
                warned = False

    threading.Thread(target=status_loop, daemon=True).start()

    def shutdown(*_args) -> None:
        if stop.is_set():
            return
        stop.set()
        tap.stop()
        if not args.streaming:
            engine.stop()
        server.stop()
        if save is not None:
            save.close()

    def on_signal(*_args) -> None:
        shutdown()
        if overlay is not None:
            overlay.quit()
        stop.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    try:
        if overlay is not None:
            overlay.run()
        else:
            while not stop.wait(0.5):
                pass
    finally:
        shutdown()
    return 0


def _ffmpeg_pcm(path: Path) -> np.ndarray:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(config.SAMPLE_RATE),
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def cmd_demo(args: argparse.Namespace) -> int:
    model = _model(args.model)
    server = _server(model, args.threads, args.beam_size, args.prompt or "")
    overlay = None  # demo prints; the overlay is for live capture
    stop = threading.Event()
    last_shown = ""
    save = None
    if args.save:
        path = Path(args.save).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        save = path.open("w", encoding="utf-8", buffering=1)

    def on_update(prev: str, committed: str, tentative: str, final: bool) -> None:
        nonlocal last_shown
        if overlay is not None:
            overlay.update(prev, committed, tentative)
        line = ((prev or committed) if final else f"{committed} {tentative}").strip()
        if final and line and save is not None:
            save.write(line + "\n")
            save.flush()
        if line and line != last_shown:
            last_shown = line
            print(f"[{engine.audio_time:7.2f}s  lag {engine.lag:4.2f}s] {line}", flush=True)

    def on_event(tag: str) -> None:
        print(f"[{engine.audio_time:7.2f}s] [{tag}]", flush=True)

    engine = Engine(
        server,
        on_update,
        language=args.language or None,
        window=args.window,
        hop=args.hop,
        pause=args.pause,
        tagger=None if getattr(args, "no_sounds", False) else _tagger(),
        on_event=on_event,
        stale_reset=args.stale_reset,
        final_hypothesis=args.final_hypothesis,
        always_decode=args.always_decode,
        filters=not args.no_filters,
    )
    if args.utterance:
        from .utterance import UtteranceEngine

        engine = UtteranceEngine(
            server,
            on_update,
            language=args.language or None,
            min_silence=args.vad_silence,
            max_utterance=args.window,
        )
        audio = _ffmpeg_pcm(Path(args.file).expanduser())
        chunk = config.FRAME_SAMPLES
        for start in range(0, len(audio), chunk):
            engine.feed(audio[start : start + chunk])
            if args.realtime:
                time.sleep(chunk / config.SAMPLE_RATE)
        engine.finish()
        server.stop()
        if save is not None:
            save.close()
        print(
            f"utterances={engine.decodes}  avg decode={engine.lag:.2f}s",
            flush=True,
        )
        return 0

    worker = threading.Thread(target=engine.run, args=(stop,), daemon=True)
    worker.start()

    audio = _ffmpeg_pcm(Path(args.file).expanduser())
    chunk = config.FRAME_SAMPLES
    print(f"livescribe: {len(audio) / config.SAMPLE_RATE:.1f}s of audio", flush=True)
    try:
        for start in range(0, len(audio), chunk):
            if stop.is_set():
                break
            engine.feed(audio[start : start + chunk])
            if args.realtime:
                time.sleep(chunk / config.SAMPLE_RATE)
        time.sleep(2.0)
    finally:
        stop.set()
        time.sleep(0.2)
        engine.finish()
        server.stop()
        if save is not None:
            save.close()

    decodes = engine.decodes or 1
    print(
        f"decodes={engine.decodes}  avg={engine.decode_seconds / decodes:.2f}s  "
        f"last lag={engine.lag:.2f}s",
        flush=True,
    )
    return 0


def cmd_overlay_demo(_args: argparse.Namespace) -> int:
    from .overlay import Overlay

    ui = config.load_ui()
    overlay = Overlay(
        position=ui["position"],
        screen=int(ui["screen"]),
        dx=int(ui["dx"]),
        dy=int(ui["dy"]),
        font=ui["font"],
        font_size=int(ui["font_size"]),
        opacity=float(ui["opacity"]),
    )
    messages = [
        ("", "And so, my fellow Americans,", "ask not what your country can do for you"),
        ("And so, my fellow Americans, ask not what your country can do for you.", "", ""),
    ]

    def cycle(index: int = 0) -> bool:
        prev, committed, tentative = messages[index % len(messages)]
        overlay.update(prev, committed, tentative)
        if index >= 9:
            overlay.quit()
            return False
        from gi.repository import GLib

        GLib.timeout_add(1500, cycle, index + 1)
        return False

    from gi.repository import GLib

    GLib.timeout_add(800, cycle, 0)
    overlay.run()
    return 0


def cmd_picker(args: argparse.Namespace) -> int:
    from .picker import Picker

    Picker(initial_app=args.app, autostart=args.start).run()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="livescribe",
        description="Low-latency live captions for one application, on your own Whisper model.",
    )
    sub = parser.add_subparsers(dest="command", required=False)

    p_list = sub.add_parser("list", help="list applications currently playing audio")
    p_list.set_defaults(func=cmd_list)

    p_run = sub.add_parser("run", help="caption one application")
    p_run.add_argument("--app", "-a", help="application name, as shown by list")
    p_run.add_argument("--all", action="store_true", help="capture the whole default output instead of one app")
    p_run.add_argument("--device", help="capture this Pulse source/monitor instead (advanced)")
    p_run.add_argument("--save", help="append the transcript to this text file")
    p_run.add_argument("--model", "-m", help="path to a whisper.cpp ggml model")
    p_run.add_argument("--language", "-l", default="en", help="spoken language (default: en)")
    p_run.add_argument("--beam-size", type=int, help="whisper beam size (default: greedy)")
    p_run.add_argument("--prompt", help="names and terms to bias the decoder")
    p_run.add_argument("--streaming", action="store_true",
                       help="use the old sliding-window engine instead of utterance decoding")
    p_run.add_argument("--window", type=float, default=config.WINDOW_SECONDS, help="decode window in seconds")
    p_run.add_argument("--hop", type=float, default=config.HOP_SECONDS, help="decode interval in seconds")
    p_run.add_argument("--pause", type=float, default=config.SILENCE_FINALIZE_SECONDS,
                       help="silence in seconds that ends a caption line")
    p_run.add_argument("--threads", type=int, default=6, help="whisper threads")
    p_run.add_argument("--no-overlay", action="store_true", help="print captions instead of drawing them")
    p_run.add_argument("--screen", type=int, help="monitor index (default: from config)")
    p_run.add_argument("--position", choices=["bottom-center", "bottom-left", "bottom-right",
                        "top-center", "top-left", "top-right"], help="overlay position preset")
    p_run.add_argument("--dx", type=int, help="horizontal offset in px")
    p_run.add_argument("--dy", type=int, help="vertical offset in px")
    p_run.add_argument("--font", help="caption font family")
    p_run.add_argument("--font-size", type=int, help="caption font size in px")
    p_run.add_argument("--opacity", type=float, help="caption background opacity 0.15-1.0")
    p_run.set_defaults(func=cmd_run)

    p_demo = sub.add_parser("demo", help="run the pipeline over an audio file, without capturing audio")
    p_demo.add_argument("--file", "-f", required=True)
    p_demo.add_argument("--model", "-m")
    p_demo.add_argument("--language", "-l", default="en")
    p_demo.add_argument("--window", type=float, default=config.WINDOW_SECONDS)
    p_demo.add_argument("--hop", type=float, default=config.HOP_SECONDS)
    p_demo.add_argument("--pause", type=float, default=config.SILENCE_FINALIZE_SECONDS)
    p_demo.add_argument("--threads", type=int, default=6)
    p_demo.add_argument("--no-overlay", action="store_true")
    p_demo.add_argument("--realtime", action="store_true", help="feed at playback speed (default: as fast as possible)")
    p_demo.add_argument("--save", help="write finalized lines to this text file")
    p_demo.add_argument("--beam-size", type=int, help="whisper beam size (default: greedy)")
    p_demo.add_argument("--prompt", help="names and terms to bias the decoder")
    p_demo.add_argument("--stale-reset", type=int, default=config.STALE_RESET_DECODES,
                        help="replace the line after N non-overlapping hypotheses (0: never)")
    p_demo.add_argument("--final-hypothesis", action="store_true",
                        help="use the corrected final hypothesis when a line closes")
    p_demo.add_argument("--no-sounds", action="store_true", help="disable sound-event tagging")
    p_demo.add_argument("--always-decode", action="store_true",
                        help="decode continuously instead of gating on the VAD")
    p_demo.add_argument("--no-filters", action="store_true",
                        help="keep every segment instead of dropping quiet/no-speech ones")
    p_demo.add_argument("--utterance", action="store_true",
                        help="decode whole VAD utterances once instead of streaming")
    p_demo.add_argument("--vad-silence", type=float, default=0.5,
                        help="silence in seconds that closes a VAD utterance")
    p_demo.set_defaults(func=cmd_demo)

    p_ov = sub.add_parser("overlay-demo", help="show the caption overlay with sample text")
    p_ov.set_defaults(func=cmd_overlay_demo)

    p_pick = sub.add_parser("picker", help="open the picker window")
    p_pick.add_argument("--app", help="preselect an application")
    p_pick.add_argument("--start", action="store_true", help="start captions immediately")
    p_pick.set_defaults(func=cmd_picker, no_overlay=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        argv = ["picker"]
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "no_overlay", False):
        _ensure_overlay_runtime()
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
