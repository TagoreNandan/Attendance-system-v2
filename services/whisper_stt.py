"""Offline speech-to-text with faster-whisper.

The model is loaded the first time it is used (it takes a few seconds and
a few hundred MB of memory), not when the server starts.
"""

import threading

WHISPER_MODEL_SIZE = "base"

_model = None
_model_lock = threading.Lock()


def get_model():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel(WHISPER_MODEL_SIZE, compute_type="int8")
    return _model


def transcribe(audio_path, language=None):
    """Returns (text, detected_language). language: "en", "te", "hi" or None for auto."""
    segments, info = get_model().transcribe(str(audio_path), language=language)
    text = "".join(segment.text for segment in segments).strip()
    return text, getattr(info, "language", "") or ""
