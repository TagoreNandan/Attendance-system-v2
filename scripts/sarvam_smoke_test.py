"""Check that SARVAM_API_KEY works. Run by hand; uses about 1 second of credits.

    python scripts/sarvam_smoke_test.py

Sends 1 second of silence to speech-to-text and one short Hindi sentence to
translate, then prints what came back.
"""

import logging
import sys
import tempfile
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import sarvam  # noqa: E402

logger = logging.getLogger(__name__)


def one_second_of_silence(path):
    """Write a 1 second, 16 kHz silent WAV file."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)


def main():
    """Call speech-to-text and translate once each."""
    with tempfile.TemporaryDirectory() as folder:
        audio_path = Path(folder) / "silence.wav"
        one_second_of_silence(audio_path)
        try:
            stt = sarvam.speech_to_text(audio_path, "unknown")
            logger.info(f"speech-to-text OK ({sarvam.STT_MODEL}): {stt}")
            english = sarvam.translate_to_english("मेरे बेटे को बुखार है", "hi")
            logger.info(f"translate OK ({sarvam.TRANSLATE_MODEL}): {english!r}")
        except sarvam.SarvamError as error:
            raise SystemExit(f"Sarvam check failed: {error}") from error


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
