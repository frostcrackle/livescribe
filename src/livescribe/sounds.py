"""AudioSet sound-event tagging with sherpa-onnx.

Whisper only transcribes speech. This tags non-speech events (music, coughing,
throat clearing, laughter, ...) from the same audio so they can appear in the
captions and the transcript.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from . import config

TAG_LABELS = {
    "Music": "music",
    "Cough": "cough",
    "Throat clearing": "throat clearing",
    "Laughter": "laughter",
    "Sneeze": "sneeze",
    "Applause": "applause",
    "Clapping": "applause",
}


class SoundTagger:
    def __init__(self, model_dir: Path | None = None, threshold: float = 0.25):
        base = Path(model_dir) if model_dir else config.MODEL_DIR / "audio-tagging"
        model = base / "model.int8.onnx"
        labels = base / "class_labels_indices.csv"
        if not model.exists() or not labels.exists():
            raise FileNotFoundError(f"sound tagging model not found in {base}")

        import sherpa_onnx

        cfg = sherpa_onnx.AudioTaggingConfig(
            model=sherpa_onnx.AudioTaggingModelConfig(
                zipformer=sherpa_onnx.OfflineZipformerAudioTaggingModelConfig(
                    model=str(model)
                ),
                num_threads=1,
                provider="cpu",
            ),
            labels=str(labels),
            top_k=5,
        )
        if not cfg.validate():
            raise RuntimeError("invalid audio tagging configuration")
        self.tagger = sherpa_onnx.AudioTagging(cfg)
        self.threshold = threshold

    def events(self, samples: np.ndarray, rate: int = config.SAMPLE_RATE) -> list[tuple[str, float]]:
        stream = self.tagger.create_stream()
        stream.accept_waveform(rate, np.ascontiguousarray(samples, dtype=np.float32))
        return [(event.name, float(event.prob)) for event in self.tagger.compute(stream)]

    def tag(self, samples: np.ndarray, rate: int = config.SAMPLE_RATE) -> str | None:
        """The friendly tag of the most likely allowed event, or None."""
        for name, prob in self.events(samples, rate):
            if prob >= self.threshold:
                label = TAG_LABELS.get(name)
                if label:
                    return label
        return None
