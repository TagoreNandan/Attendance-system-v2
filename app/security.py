"""Request checks used as FastAPI dependencies.

require_faculty       -> the dashboard user must be logged in (session cookie)
verify_twilio_webhook -> the webhook really comes from Twilio
                         (see WEBHOOK_PROTECTION in config.py)
"""

import hmac
import logging
import re

from fastapi import HTTPException, Request
from twilio.request_validator import RequestValidator

from app import config

logger = logging.getLogger(__name__)


def require_faculty(request: Request):
    """Return the logged-in faculty {"email", "name", "subject"} or reply 401."""
    faculty = request.session.get("faculty")
    if not faculty:
        raise HTTPException(status_code=401, detail="Please log in.")
    return faculty


def raw_query(request: Request):
    """The query string exactly as it arrived, without decoding or re-ordering."""
    return request.scope.get("query_string", b"").decode("latin-1")


def public_url(request: Request):
    """The URL Twilio called. Behind ngrok the server sees http://localhost:8001,
    so the public part comes from BASE_URL; the path and the raw query string
    come from the request itself."""
    url = config.base_url() + request.url.path
    query = raw_query(request)
    if query:
        url += "?" + query
    return url


def _space_encoding_hint(validator, request, params, signature):
    """For the log only: would the signature match if "+" and "%20" were swapped?

    This is never used to accept a request; it shows whether a proxy or
    Twilio changed how spaces are written in the URL.
    """
    query = raw_query(request)
    if "+" in query:
        swapped = query.replace("+", "%20")
    elif "%20" in query:
        swapped = query.replace("%20", "+")
    else:
        return "no spaces in query"
    other = config.base_url() + request.url.path + "?" + swapped
    if validator.validate(other, params, signature):
        return "would match with '+' and '%20' swapped"
    return "space encoding is not the cause"


def safe_path(path):
    """The path with the webhook secret hidden, for logs."""
    return re.sub(r"^/hooks/[^/]+", "/hooks/***", path)


def mask_secret(text):
    """Replace the webhook secret anywhere in a log text."""
    secret = config.webhook_secret()
    text = str(text)
    if secret and secret in text:
        text = text.replace(secret, "***")
    return re.sub(r"/hooks/[^/?\s]+", "/hooks/***", text)


class SecretMaskFilter(logging.Filter):
    """Hides the webhook secret in log lines, e.g. uvicorn's access log, which
    prints the full request path."""

    def filter(self, record):
        """Mask the secret in the record; never drops it."""
        if isinstance(record.args, tuple):
            record.args = tuple(mask_secret(a) if isinstance(a, str) else a for a in record.args)
        if isinstance(record.msg, str):
            record.msg = mask_secret(record.msg)
        return True


def _reject(request, why):
    # Path without the secret; no query string (it holds student details)
    logger.warning("Rejected webhook %s %s: %s", request.method, safe_path(request.url.path), why)
    raise HTTPException(status_code=403, detail="Forbidden")


def _secret_matches(request):
    """None if fine, otherwise the reason for rejecting."""
    expected = config.webhook_secret()
    if not expected:
        return "WEBHOOK_SECRET not set in .env"
    given = request.path_params.get("webhook_secret")
    if given is None:
        return "URL has no webhook secret (expected /hooks/<secret>/...)"
    # Constant-time comparison, so the secret cannot be guessed letter by letter
    if not hmac.compare_digest(given.encode(), expected.encode()):
        return "wrong webhook secret"
    return None


async def _signature_problem(request, signature):
    """None if the X-Twilio-Signature is valid, otherwise the reason."""
    token = config.env("TWILIO_TOKEN")  # read now, not at import time
    if not token:
        return "TWILIO_TOKEN not set"

    # POST: Twilio signs the URL plus the form fields; GET: the URL only
    params = {}
    if request.method == "POST":
        form = await request.form()  # Starlette caches this for the route
        params = dict(form)

    validator = RequestValidator(token)
    if validator.validate(public_url(request), params, signature):
        return None
    return (
        "signature does not match (query string: {}; {}). "
        "Check BASE_URL matches the ngrok address."
    ).format(
        "yes" if raw_query(request) else "no",
        _space_encoding_hint(validator, request, params, signature),
    )


async def verify_twilio_webhook(request: Request):
    """Reply 403 unless the webhook passes the checks for WEBHOOK_PROTECTION."""
    mode = config.webhook_protection()
    if mode == "off":
        return

    if mode in ("secret_url", "both"):
        problem = _secret_matches(request)
        if problem:
            _reject(request, problem)

    signature = request.headers.get("X-Twilio-Signature", "")
    if not signature:
        if mode == "signature" or (
            mode == "both" and not config.env_flag("TWILIO_TRIAL_MODE", default=True)
        ):
            # Header names only (no values), to see what Twilio did send
            names = ", ".join(sorted(request.headers.keys()))
            _reject(request, f"no X-Twilio-Signature header (headers received: {names})")
        return  # secret_url, or both on a trial account: the secret URL is enough

    # A signature that is present must always be valid
    problem = await _signature_problem(request, signature)
    if problem:
        _reject(request, problem)
