"""Start outgoing calls through the Twilio REST API.

Twilio trial accounts reject some call parameters ("trial accounts have
limited parameter access"). With TWILIO_TRIAL_MODE=true (the default) only
To, From, Url and StatusCallback are sent; if Twilio still refuses, the call
is retried once with just To, From and Url, and that smaller set is used for
the rest of the server run.
"""

import logging
import threading

import requests

from app import config

logger = logging.getLogger(__name__)

TWILIO_CALLS_URL = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
REQUEST_TIMEOUT_SECONDS = 15
# Seconds to let the phone ring before Twilio gives up (status "no-answer")
RING_TIMEOUT_SECONDS = 30
# Answering machine detection: Twilio sends AnsweredBy (human, machine_start,
# fax, unknown) to /twiml-gather. After this many seconds it answers "unknown"
# and the call goes on as if a person answered.
MACHINE_DETECTION = "Enable"
MACHINE_DETECTION_TIMEOUT_SECONDS = 10

# Words in Twilio's error message when a trial account refuses a parameter
TRIAL_PARAMETER_ERRORS = ("limited parameter access", "disallowed parameters")

# Parameter sets, from most to least complete
FULL = "To, From, Url, StatusCallback, Timeout, MachineDetection"
TRIAL = "To, From, Url, StatusCallback"
MINIMAL = "To, From, Url"

_state_lock = threading.Lock()
_use_minimal = False  # set after Twilio refused the trial set
_logged_set = None  # parameter set already reported in the log


def trial_mode():
    """True for a Twilio trial account (TWILIO_TRIAL_MODE, default true)."""
    return config.env_flag("TWILIO_TRIAL_MODE", default=True)


def _with_plus(number):
    number = str(number).strip()
    return number if number.startswith("+") else "+" + number


def _parameters(parameter_set, to, from_number, call_url, status_url):
    data = {"To": _with_plus(to), "From": _with_plus(from_number), "Url": call_url}
    if parameter_set in (TRIAL, FULL):
        # Tells us how the call ended (no-answer, busy, failed, completed, ...)
        data["StatusCallback"] = status_url
    if parameter_set == FULL:
        data.update(
            {
                "StatusCallbackMethod": "POST",
                "Timeout": RING_TIMEOUT_SECONDS,
                # So a voicemail greeting is not saved as the parent's answer
                "MachineDetection": MACHINE_DETECTION,
                "MachineDetectionTimeout": MACHINE_DETECTION_TIMEOUT_SECONDS,
            }
        )
    return data


def _send(sid, token, data):
    """POST to Twilio. Returns (status_code, body); raises on network/JSON errors."""
    response = requests.post(
        TWILIO_CALLS_URL.format(sid=sid),
        data=data,
        auth=(sid, token),
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    return response.status_code, response.json()


def _is_trial_parameter_error(status_code, body):
    message = str(body.get("message") or "").lower()
    return status_code >= 400 and any(words in message for words in TRIAL_PARAMETER_ERRORS)


def _log_working_set(parameter_set):
    """Say once per server start which parameters Twilio accepted."""
    global _logged_set
    with _state_lock:
        if _logged_set == parameter_set:
            return
        _logged_set = parameter_set
    logger.info("Twilio accepted calls with parameters: %s", parameter_set)


def place_call(to, roll, subject, section, department, date, language="en"):
    """Ask Twilio to call `to`. Returns {"sid": ..., "error": None} or {"sid": None, "error": "..."}.

    `language` is en / te / hi (or auto) and is passed to /twiml-gather.
    """
    global _use_minimal
    sid = config.env("TWILIO_SID")
    token = config.env("TWILIO_TOKEN")
    from_number = config.env("TWILIO_FROM")
    base_url = config.base_url()
    if not (sid and token and from_number and base_url):
        return {
            "sid": None,
            "error": "Twilio settings missing in .env (TWILIO_SID, TWILIO_TOKEN, TWILIO_FROM, BASE_URL)",
        }
    if config.uses_secret_url() and not config.webhook_secret():
        return {
            "sid": None,
            "error": "WEBHOOK_SECRET is not set in .env (needed for WEBHOOK_PROTECTION)",
        }
    # Includes /hooks/<secret> when the secret-URL protection is on
    base_url = config.webhook_base_url()

    query = config.query_string(
        {
            "roll": roll,
            "subject": subject,
            "section": section,
            "department": department,
            "date": date,
            "lang": language,
        }
    )
    call_url = f"{base_url}/twiml-gather?{query}"
    status_url = f"{base_url}/call-status?{query}"

    if not trial_mode():
        parameter_set = FULL
    else:
        parameter_set = MINIMAL if _use_minimal else TRIAL

    try:
        status_code, body = _send(
            sid, token, _parameters(parameter_set, to, from_number, call_url, status_url)
        )
        if parameter_set == TRIAL and _is_trial_parameter_error(status_code, body):
            logger.warning(
                "Twilio refused StatusCallback on this trial account; retrying with %s", MINIMAL
            )
            parameter_set = MINIMAL
            status_code, body = _send(
                sid, token, _parameters(MINIMAL, to, from_number, call_url, status_url)
            )
            if status_code < 400:
                with _state_lock:
                    _use_minimal = True  # skip the refused set for the next calls
    except (requests.RequestException, ValueError) as error:
        logger.error("Roll %s: could not reach Twilio (%s)", roll, type(error).__name__)
        return {"sid": None, "error": "Could not reach Twilio"}

    if status_code >= 400 or not body.get("sid"):
        message = body.get("message") or f"HTTP {status_code}"
        logger.error("Roll %s: Twilio refused the call (code %s)", roll, body.get("code"))
        return {"sid": None, "error": message}

    _log_working_set(parameter_set)
    logger.info("Roll %s: call started, CallSid %s", roll, body["sid"])
    return {"sid": body["sid"], "error": None}


def reset_state():
    """Forget what was learned about the account (used by tests)."""
    global _use_minimal, _logged_set
    with _state_lock:
        _use_minimal = False
        _logged_set = None
