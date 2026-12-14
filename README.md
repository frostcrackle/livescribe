# livescribe

Low-latency live captions for **one application**, on your own Whisper model, with your own GPU.

```
$ livescribe list
Firefox       3 streams   (1219) An Unthinkable Healing - YouTube | Merrily We Go (2026)
Discord       1 stream    voice

$ livescribe run --app Firefox
```

A transparent caption strip appears over your screen and follows whatever that application
plays — a browser tab, a media player, a game — while the rest of your desktop audio is
untouched.

## Why another one

Existing Linux caption tools each miss something:

| | per-app | < 2 s | own model | GPU on AMD |
|---|---|---|---|---|
| Live Captions (GNOME) | no | yes | no | n/a |
| Live Translation | via routing | ~2–3 s | yes | Vulkan |
| Vibe | no | ~2–5 s | yes | Vulkan |
| WhisperLiveKit | no | yes | yes | CUDA only |
| **livescribe** | **yes** | **yes** | **yes** | **Vulkan** |

## How it works

```
selected app ──► its normal sink ──► your speakers (untouched)
       │
       └─ PipeWire port tap ──► 16 kHz mono ──► rolling utterance window
                                                       │
                                             whisper-server (Vulkan)
                                                       │
                                             GTK4 layer-shell overlay
```

* **Per-app capture.** PipeWire's PulseAudio protocol has no per-stream capture, and moving a
  stream with `pactl` is reverted when EasyEffects pins it. livescribe instead creates a capture
  stream with autoconnect off and links the application's output ports into it. The application
  keeps playing to its normal sink; PipeWire fans the audio out as a second copy, so nothing is
  rerouted and nothing is interrupted. **All audio output** is also available: it records the
  default sink's monitor instead of one application.
* **Transcripts and sound tags.** Finalized lines and sound events can be appended to a text file
  (the picker saves one per session by default). A small AudioSet tagger labels non-speech events
  such as `[music]`, `[cough]`, `[throat clearing]`, `[laughter]`, `[sneeze]` and `[applause]`.
* **Utterance decoding (default).** Silero VAD cuts the audio at pauses; each whole utterance is
  decoded once with full context. Nothing is merged, re-flowed or rewritten: a line appears when
  the speaker pauses (plus ~0.2 s decode), and `[music]`/`[cough]` tags fill non-speech gaps.
  On a 2-minute *Tears of Steel* dialogue window this measured **20.4% WER** against the official
  subtitles — the same as a full-context decode (21.2%), and far better than sliding-window
  streaming.
* **Streaming fallback.** `--streaming` keeps the old lower-latency sliding-window engine for
  material where waiting for a pause is unacceptable.
* **Line endings.** A short pause (0.45 s by default) ends a line when the text ends like a
  sentence; without punctuation it waits for a real stop, and any line is closed after 12 s even
  in non-stop speech. This copes with jump-cut video, where natural pauses are edited out.
* **Overlay.** GTK4 on the `wlr-layer-shell` overlay layer, click-through, two-line label.
  On KDE, `libgtk4-layer-shell` must be preloaded before libwayland; the CLI does that itself.

Measured on a Ryzen 9700X + Radeon RX 9070 XT (RADV, Mesa 26.3), `ggml-large-v3-turbo-q5_0`:

* decode: **0.16–0.20 s** per window (up to 10 s of audio)
* newest words on screen: **~0.2–0.7 s** after they are spoken (500 ms hop + decode)
* a line is frozen **~1 s** after the speaker stops

## Requirements

* Linux with PipeWire and `pipewire-pulse` (PulseAudio-compatible), `parec`, `pactl`
* Python 3.11+, PyGObject, GTK4, `gtk4-layer-shell`
* A Wayland compositor that supports `wlr-layer-shell` (KWin, wlroots). X11 is not supported.
* Vulkan (AMD RADV, Intel ANV, or NVIDIA) with `glslc`
* A whisper.cpp ggml model

On Arch/CachyOS:

```bash
sudo pacman -S python-gobject gtk4 gtk4-layer-shell libpulse pipewire-pulse cmake gcc glslc
```

## Build and run

```bash
git clone <this repo> livescribe
cd livescribe

# whisper.cpp + Vulkan, vendoring Vulkan/SPIR-V headers (no sudo, no system headers)
./scripts/build_whisper.sh

# a model (574 MB); any whisper.cpp ggml model works, put it here or pass --model
./scripts/get_model.sh

./bin/livescribe                    # picker window
./bin/livescribe list               # what is playing
./bin/livescribe run --app Firefox  # headless
```

The picker lists every application currently playing audio. Choose one, press **Start
captions**, and the overlay appears; **Stop** ends it. Pick the monitor and position in the same
window; the arrow buttons move the overlay live and the choice is remembered for next time.
Font, size and background opacity are in the same window, and their changes apply live. The
Pause control tunes how much silence ends a line; it applies to the next Start. The **Engine**
control chooses utterance decoding (accurate, the default) or streaming (lower latency). Choose
**All audio output** in the application list to caption everything playing on the default output.
**Save transcript** writes finalized lines and sound tags to
`~/.local/share/livescribe/transcripts/`; the **Transcripts** button opens that folder. It can
also be launched straight into a session, which makes a convenient desktop shortcut:

```bash
./bin/livescribe picker --app Firefox --start
```

`Ctrl-C` stops the session and removes the capture stream.

Optional install:

```bash
python3 -m pip install --user -e .
livescribe run --app mpv
```

## Options

```
livescribe run --app Firefox \
  --model ~/.local/share/livescribe/models/ggml-large-v3-turbo-q5_0.bin \
  --language en \
  --window 10 --hop 0.5 --pause 0.45 \
  --font "Sans" --font-size 30 --opacity 0.78 \
  --no-overlay
```

* `--language auto` lets Whisper detect it; `en` is the default.
* `--window` is the longest context sent to the model; `--hop` is the decode interval.
* `--pause` is the silence that ends a caption line (the picker exposes it too; it applies to
  the next Start). In utterance mode it is the VAD pause that closes an utterance.
* `--streaming` selects the old sliding-window engine; the picker's **Engine** control does the
  same.
* `--no-overlay` prints committed lines in the terminal.
* `--font`, `--font-size` and `--opacity` set the caption style; the picker edits the same values.
* `--all` captures the whole default output instead of one application.
* `--save FILE` appends finalized lines and sound tags to a text file.
* `--device SOURCE` captures a specific monitor instead of the default one.

`livescribe demo --file talk.wav --realtime` runs the whole pipeline over a file, without
capturing audio — useful to try a model.

## Sound events (optional)

Sound tagging uses [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) and its AudioSet
Zipformer model. Install it into the project venv:

```bash
./scripts/install_sounds.sh
```

Without it, transcription works exactly as before; only the sound tags are missing.
GTCRN speech enhancement is also available (`scripts/enhance.py`) but is not applied by default:
on the test film it cleaned the background noise and *lowered* accuracy (28.3% vs 20.4% WER).

## Models

Any `ggml-*.bin` from [whisper.cpp](https://github.com/ggml-org/whisper.cpp) works. Put them in
`~/.local/share/livescribe/models/` or pass `--model`.

On a Radeon RX 9070 XT (Vulkan), `ggml-large-v3` (f16, 2.9 GB, ~3 GB VRAM) decodes an 11 s
window in about 0.32 s after a 0.67 s load — barely slower than `large-v3-turbo` q5_0
(~0.27 s) and more accurate. It is the model to pick when accuracy matters.

### An application lists the microphone but captures silence

Some PipeWire versions deliver no capture buffers at the default 2 s Pulse fragment. Shorten it:

```ini
# ~/.config/pipewire/pipewire-pulse.conf.d/99-capture-frag.conf
pulse.properties = {
    pulse.default.frag = 960/48000
    pulse.min.frag = 256/48000
}
```

Then `systemctl --user restart pipewire-pulse` and restart the application. Native PipeWire
capture is unaffected; this is specific to the PulseAudio protocol.

## Limitations

* One application at a time. All of that application's streams move (every browser tab), not one
  tab. Per-stream selection is a future feature.
* Captions are revised as the window grows; only a pause freezes a line.
* Utterances longer than `--window` (10 s) lose their beginning from later hypotheses.
* Music and overlapping speakers produce unreliable text.
* The overlay needs a layer-shell compositor. On KDE the preload is handled automatically; if
  `gtk4-layer-shell` is missing, there is no overlay.
* The picker only lists applications that are playing audio at that moment.

## Roadmap

* Per-stream selection (one tab, not the whole browser).
* Word-level timestamp commitment for a steadier line.
* Optional translation of the caption language.

## License

MIT.
