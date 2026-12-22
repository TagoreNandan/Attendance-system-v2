"""Twilio speech-recognition settings for each call language.

Used for the <Gather> on the call and recorded in the experiment log, so
results with different settings can be compared. See the speechModel and
language sections of https://www.twilio.com/docs/voice/twiml/gather
"""

from app import config

FIXED = {
    # Google's telephony model is trained on phone audio and supports hi-IN
    "hi": {"language": "hi-IN", "speech_model": "googlev2_telephony"},
    # Twilio's default model. googlev2_long made the Telugu <Gather> fail on a
    # live call ("application error" right after the intro); Twilio's default
    # model supports every language in Google's STT V2 list, including te-IN.
    "te": {"language": "te-IN", "speech_model": None},
}


def settings_for(language):
    """{"language": "hi-IN" or None, "speech_model": "..." or None} for en/te/hi.

    English comes from .env for side-by-side tests:
      EN_GATHER_LANGUAGE=default -> no language attribute (Twilio's en-US),
                                    like the first working version
      EN_GATHER_LANGUAGE=en-IN   -> language="en-IN"
      EN_SPEECH_MODEL=<name>     -> speechModel="<name>" (empty: none)
    """
    if language in FIXED:
        return dict(FIXED[language])
    gather_language = config.en_gather_language()
    return {
        "language": None if gather_language.lower() in ("", "default") else gather_language,
        "speech_model": config.env("EN_SPEECH_MODEL") or None,
    }


def describe(language):
    """For the experiment log: {"gather_language": "default"/"en-IN"/..., "speech_model": "..."}."""
    if language not in ("en", "te", "hi"):
        return {"gather_language": "", "speech_model": ""}
    settings = settings_for(language)
    return {
        "gather_language": settings["language"] or "default",
        "speech_model": settings["speech_model"] or "",
    }
