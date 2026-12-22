"""Sarvam AI REST API: speech-to-text and translation to English.

Docs: https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe
      https://docs.sarvam.ai/api-reference-docs/text/translate
Every call uses credits; tests mock this module.
"""

from pathlib import Path

import requests

from app import config

STT_URL = "https://api.sarvam.ai/speech-to-text"
TRANSLATE_URL = "https://api.sarvam.ai/translate"

STT_MODEL = "saaras:v4"  # current recommended speech-to-text model
TRANSLATE_MODEL = "mayura:v1"  # supports te/hi -> en and source "auto"
TRANSLATE_MAX_CHARS = 1000  # input limit for mayura:v1

# language_code "unknown" makes Sarvam detect the language itself
AUTO_DETECT = "unknown"

# Our short codes -> Sarvam's BCP-47 codes
LANGUAGE_CODES = {
    "en": "en-IN",
    "te": "te-IN",
    "hi": "hi-IN",
    "auto": AUTO_DETECT,
    "unknown": AUTO_DETECT,
}

CONNECT_TIMEOUT = 5
READ_TIMEOUT = 30


class SarvamError(RuntimeError):
    """A Sarvam API call failed."""


def to_sarvam_code(language):
    """Short language code (en, te, hi, auto) -> Sarvam's code, e.g. te-IN."""
    language = (language or "unknown").strip()
    if language in LANGUAGE_CODES:
        return LANGUAGE_CODES[language]
    if language.endswith("-IN"):
        return language
    raise SarvamError(f"Unsupported language: {language}")


def to_short_code(sarvam_code):
    """ "te-IN" -> "te". Unknown or empty -> ""."""
    return (sarvam_code or "").split("-")[0].lower()


def _api_key():
    key = config.env("SARVAM_API_KEY")
    if not key:
        raise SarvamError("SARVAM_API_KEY is not set in .env")
    return key


def _check(response, what):
    if response.status_code == 200:
        try:
            return response.json()
        except ValueError as error:
            raise SarvamError(f"Sarvam {what}: response was not JSON") from error
    explanations = {
        400: "bad request (check language code / audio format)",
        402: "no credits left",
        403: "API key rejected",
        413: "audio file too large",
        429: "rate limit reached",
    }
    reason = explanations.get(response.status_code, "server error")
    # Only a short part of the body, never the request (which holds the key)
    detail = response.text[:200].replace("\n", " ")
    raise SarvamError(f"Sarvam {what} failed: HTTP {response.status_code} {reason}: {detail}")


def speech_to_text(audio_path, language="unknown"):
    """Transcribe an audio file (best: 16 kHz mono WAV, under 30 seconds).

    Returns {"transcript", "language_code", "language_probability"}.
    """
    audio_path = Path(audio_path)
    data = {"model": STT_MODEL, "language_code": to_sarvam_code(language), "mode": "transcribe"}
    try:
        with open(audio_path, "rb") as audio:
            response = requests.post(
                STT_URL,
                headers={"api-subscription-key": _api_key()},
                files={"file": (audio_path.name, audio, "audio/wav")},
                data=data,
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            )
    except requests.RequestException as error:
        raise SarvamError(
            f"Sarvam speech-to-text: network error ({type(error).__name__})"
        ) from error

    body = _check(response, "speech-to-text")
    return {
        "transcript": (body.get("transcript") or "").strip(),
        "language_code": body.get("language_code") or "",
        "language_probability": body.get("language_probability"),
    }


def translate_to_english(text, source_language):
    """Translate Telugu/Hindi (or "auto") text to English. Returns the English text."""
    text = (text or "").strip()
    if not text:
        return ""
    source = to_sarvam_code(source_language)
    if source == AUTO_DETECT:
        source = "auto"
    if source == "en-IN":
        return text

    payload = {
        "input": text[:TRANSLATE_MAX_CHARS],
        "source_language_code": source,
        "target_language_code": "en-IN",
        "model": TRANSLATE_MODEL,
        # Parents speak colloquially; mayura:v1 supports colloquial modes
        "mode": config.translate_mode(),
    }
    try:
        response = requests.post(
            TRANSLATE_URL,
            headers={"api-subscription-key": _api_key()},
            json=payload,
            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
        )
    except requests.RequestException as error:
        raise SarvamError(f"Sarvam translate: network error ({type(error).__name__})") from error

    body = _check(response, "translate")
    return (body.get("translated_text") or "").strip()
