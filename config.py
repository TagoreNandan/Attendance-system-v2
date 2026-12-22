"""Settings read from .env (see .env.example).

Values are read when they are used, not at import time, so tests can change
them with environment variables.
"""

import os
from pathlib import Path
from urllib.parse import quote, urlencode

from dotenv import load_dotenv

load_dotenv()

PROJECT_DIR = Path(__file__).resolve().parent


def env(name, default=""):
    return (os.getenv(name) or default).strip()


def env_flag(name, default=False):
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def base_url():
    """Public https address Twilio uses to reach this server (e.g. ngrok)."""
    return env("BASE_URL").rstrip("/")


def query_string(params):
    """Query string for URLs we give Twilio, e.g. "subject=Advanced%20Engineering&lang=te".

    Every URL Twilio calls back is built here, so it is encoded the same way
    every time. Spaces become %20 (not "+") and every other special character
    is percent-encoded, so the URL Twilio signs is exactly the URL we check.
    """
    return urlencode(params, quote_via=quote)


def speech_timeout_seconds():
    """Seconds of silence that end an answer (short thinking pauses are allowed)."""
    return str(int(env("SPEECH_TIMEOUT_SECONDS", "4")))


def follow_up_enabled():
    """Ask "Anything else?" after the first answer, so a long answer is not cut off."""
    return env_flag("FOLLOW_UP_ENABLED", default=True)


def understanding_enabled():
    """Ask Sarvam's chat model what the parent meant (falls back to keywords)."""
    return env_flag("UNDERSTANDING_ENABLED", default=True)


def understanding_min_confidence():
    """Model answers less sure than this are ignored (keyword reason, CHECK_ANSWER)."""
    return float(env("UNDERSTANDING_MIN_CONFIDENCE", "0.6"))


def understanding_override_confidence():
    """When keywords find nothing, the model's reason is used from this confidence."""
    return float(env("UNDERSTANDING_OVERRIDE_CONFIDENCE", "0.7"))


def translate_mode():
    """Sarvam translate mode: formal, modern-colloquial, classic-colloquial or code-mixed."""
    return env("SARVAM_TRANSLATE_MODE", "modern-colloquial")


def check_answer_min_confidence():
    """Replies Twilio is less sure of than this are marked CHECK_ANSWER."""
    return float(env("CHECK_ANSWER_MIN_CONFIDENCE", "0.5"))


def check_answer_min_words():
    """Replies with fewer words than this are marked CHECK_ANSWER."""
    return int(env("CHECK_ANSWER_MIN_WORDS", "3"))


def data_dir():
    """Folder for the local database, pending rows, audio and experiment logs."""
    path = Path(env("DATA_DIR", "data"))
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path
