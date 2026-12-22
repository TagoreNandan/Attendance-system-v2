"""One place that turns a reply (text or audio) into a classified result.

    process_reply(text="...", language="te", source="twilio")
    process_reply(audio_path="data/audio/x.wav", language="auto", source="benchmark")

Never raises. If translation fails, the original text is classified with
the Telugu/Hindi keywords and marked needs_review. If speech-to-text fails
there is no text, so the reply is OTHER / needs_review.
"""

import logging
import re
import time

from classifier import classify
from services import sarvam

logger = logging.getLogger(__name__)

TELUGU_LETTERS = re.compile("[ఀ-౿]")
DEVANAGARI_LETTERS = re.compile("[ऀ-ॿ]")


def guess_language_from_script(text):
    """Telugu or Devanagari letters -> "te"/"hi", otherwise "en"."""
    if TELUGU_LETTERS.search(text or ""):
        return "te"
    if DEVANAGARI_LETTERS.search(text or ""):
        return "hi"
    return "en"


def _ms(start):
    return round((time.perf_counter() - start) * 1000, 1)


def process_reply(text=None, audio_path=None, language="en", source="twilio"):
    started = time.perf_counter()
    language = (language or "en").strip().lower()
    result = {
        "original_text": "",
        "english_text": "",
        "language": language,
        "reason": "OTHER",
        "matched_keywords": [],
        "needs_review": True,
        "engine": "",
        "confidence": None,
        "error": None,
        "latencies_ms": {"stt": 0.0, "translate": 0.0, "classify": 0.0, "total": 0.0},
    }

    try:
        # 1. Speech to text (only for audio; Twilio already gives us text)
        if audio_path is not None:
            result["engine"] = "sarvam"
            step = time.perf_counter()
            stt = sarvam.speech_to_text(audio_path, language if language != "auto" else "unknown")
            result["latencies_ms"]["stt"] = _ms(step)
            result["original_text"] = stt["transcript"]
            result["confidence"] = stt["language_probability"]
            detected = sarvam.to_short_code(stt["language_code"])
            if detected:
                result["language"] = detected
        else:
            result["engine"] = "twilio" if source == "twilio" else "text"
            result["original_text"] = (text or "").strip()

        if result["language"] in ("auto", "unknown", ""):
            result["language"] = guess_language_from_script(result["original_text"])

        # 2. Translate to English (English replies skip this)
        translation_failed = False
        if result["language"] == "en" or not result["original_text"]:
            result["english_text"] = result["original_text"]
        else:
            step = time.perf_counter()
            try:
                result["english_text"] = sarvam.translate_to_english(result["original_text"], result["language"])
            except sarvam.SarvamError as error:
                # Keep the Telugu/Hindi text; the classifier falls back to its
                # native-language keywords and a person checks the result
                logger.error("Translation failed (%s): %s", source, error)
                result["error"] = str(error)
                translation_failed = True
            result["latencies_ms"]["translate"] = _ms(step)

        # 3. Classify
        step = time.perf_counter()
        reason, matched, needs_review = classify(result["english_text"], result["original_text"])
        result["latencies_ms"]["classify"] = _ms(step)
        result.update(reason=reason, matched_keywords=matched,
                      needs_review=needs_review or translation_failed)

    except Exception as error:
        # Keep whatever text we have; a person reviews it on the dashboard
        logger.error("process_reply failed (%s): %s", source, error)
        result.update(reason="OTHER", needs_review=True, error=str(error))

    result["latencies_ms"]["total"] = _ms(started)
    return result
