"""Settings read from .env (see .env.example).

Values are read when they are used, not at import time, so tests can change
them with environment variables.
"""

import os
from pathlib import Path
from urllib.parse import quote, urlencode

from dotenv import load_dotenv

load_dotenv()

PROJECT_DIR = Path(__file__).resolve().parent.parent


def env(name: str, default: str = "") -> str:
    """A setting from the environment, stripped; `default` when unset or blank."""
    return (os.getenv(name) or default).strip()


def env_flag(name: str, default: bool = False) -> bool:
    """A true/false setting (1, true, yes, on count as true)."""
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def base_url() -> str:
    """Public https address Twilio uses to reach this server (e.g. ngrok)."""
    return env("BASE_URL").rstrip("/")


# How Twilio webhooks are protected (WEBHOOK_PROTECTION):
#   signature  - Twilio's X-Twilio-Signature must be valid
#   secret_url - the URL must contain WEBHOOK_SECRET (/hooks/<secret>/...);
#                a signature, if Twilio sends one, must also be valid
#   both       - secret URL, and a valid signature (or, on a trial account,
#                no signature header at all)
#   off        - no checks (also when VALIDATE_TWILIO_SIGNATURE=false)
WEBHOOK_MODES = ("signature", "secret_url", "both", "off")


def webhook_protection() -> str:
    """The active webhook protection mode (see WEBHOOK_MODES)."""
    if not env_flag("VALIDATE_TWILIO_SIGNATURE", default=True):
        return "off"
    mode = env("WEBHOOK_PROTECTION", "both").lower()
    return mode if mode in WEBHOOK_MODES else "both"


def webhook_secret() -> str:
    """The secret used in /hooks/<secret>/ webhook URLs."""
    return env("WEBHOOK_SECRET")


def uses_secret_url() -> bool:
    """True when webhook URLs must contain WEBHOOK_SECRET."""
    return webhook_protection() in ("secret_url", "both")


def webhook_base_url() -> str:
    """Start of every URL we give Twilio: BASE_URL, plus /hooks/<secret> when
    the secret-URL protection is on."""
    if uses_secret_url() and webhook_secret():
        return f"{base_url()}/hooks/{quote(webhook_secret(), safe='')}"
    return base_url()


def query_string(params: dict) -> str:
    """Query string for URLs we give Twilio, e.g. "subject=Advanced%20Engineering&lang=te".

    Every URL Twilio calls back is built here, so it is encoded the same way
    every time. Spaces become %20 (not "+") and every other special character
    is percent-encoded, so the URL Twilio signs is exactly the URL we check.
    """
    return urlencode(params, quote_via=quote)


def en_gather_language() -> str:
    """EN_GATHER_LANGUAGE: "default" (no language attribute) or e.g. "en-IN"."""
    return env("EN_GATHER_LANGUAGE", "default")


def speech_timeout_seconds() -> str:
    """Seconds of silence that end an answer (short thinking pauses are allowed)."""
    return str(int(env("SPEECH_TIMEOUT_SECONDS", "4")))


def follow_up_enabled() -> bool:
    """Ask "Anything else?" after the first answer, so a long answer is not cut off."""
    return env_flag("FOLLOW_UP_ENABLED", default=True)


def understanding_enabled() -> bool:
    """Ask Sarvam's chat model what the parent meant (falls back to keywords)."""
    return env_flag("UNDERSTANDING_ENABLED", default=True)


def understanding_min_confidence() -> float:
    """Model answers less sure than this are ignored (keyword reason, CHECK_ANSWER)."""
    return float(env("UNDERSTANDING_MIN_CONFIDENCE", "0.6"))


def understanding_override_confidence() -> float:
    """When keywords find nothing, the model's reason is used from this confidence."""
    return float(env("UNDERSTANDING_OVERRIDE_CONFIDENCE", "0.7"))


def translate_mode() -> str:
    """Sarvam translate mode: formal, modern-colloquial, classic-colloquial or code-mixed."""
    return env("SARVAM_TRANSLATE_MODE", "modern-colloquial")


def check_answer_min_confidence() -> float:
    """Replies Twilio is less sure of than this are marked CHECK_ANSWER."""
    return float(env("CHECK_ANSWER_MIN_CONFIDENCE", "0.5"))


def check_answer_min_words() -> int:
    """Replies with fewer words than this are marked CHECK_ANSWER."""
    return int(env("CHECK_ANSWER_MIN_WORDS", "3"))


def data_dir() -> Path:
    """Folder for the local database, pending rows, audio and experiment logs."""
    path = Path(env("DATA_DIR", "data"))
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path
