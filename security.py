"""Request checks used as FastAPI dependencies.

require_faculty         -> the dashboard user must be logged in (session cookie)
verify_twilio_signature -> the webhook really comes from Twilio
"""

import logging

from fastapi import HTTPException, Request
from twilio.request_validator import RequestValidator

import config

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


async def verify_twilio_signature(request: Request):
    if not config.env_flag("VALIDATE_TWILIO_SIGNATURE", default=True):
        return

    token = config.env("TWILIO_TOKEN")
    signature = request.headers.get("X-Twilio-Signature", "")
    if not token or not signature:
        logger.warning("Rejected webhook %s: missing signature or TWILIO_TOKEN", request.url.path)
        raise HTTPException(status_code=403, detail="Invalid Twilio signature")

    # POST: Twilio signs the URL plus the form fields; GET: the URL only
    params = {}
    if request.method == "POST":
        form = await request.form()  # Starlette caches this for the route
        params = dict(form)

    validator = RequestValidator(token)
    if not validator.validate(public_url(request), params, signature):
        # Path and a yes/no only: the query string holds student details
        logger.warning(
            "Rejected webhook %s %s: signature does not match (query string: %s; %s). "
            "Check BASE_URL matches the ngrok address.",
            request.method, request.url.path, "yes" if raw_query(request) else "no",
            _space_encoding_hint(validator, request, params, signature),
        )
        raise HTTPException(status_code=403, detail="Invalid Twilio signature")
