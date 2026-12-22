"""Twilio webhooks for the live call.

    /twiml-gather     intro + question in the parent's language, then <Gather speech>
                      (hangs up at once if voicemail answered)
    /gather-action    the parent's words (or silence -> ask once more); after the
                      first answer, "Anything else?" and a second <Gather>
    /recording-action recorded reply (language "auto", only with RECORDING_ENABLED=true)
    /call-status      final call status (no-answer, busy, failed, canceled, completed)

Every handler answers Twilio straight away; slow work runs in background tasks.
"""

import logging
import re
from datetime import date as date_type

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import Response
from twilio.twiml.voice_response import VoiceResponse

from app import config
from app.nlp import prompts
from app.security import verify_twilio_webhook
from app.services import recognition, store
from app.services.replies import (
    finish_call,
    handle_recorded_reply,
    handle_spoken_reply,
    lowest_confidence,
    record_no_response,
)
from app.services.sheets import normalise_roll

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(verify_twilio_webhook)])

# Speech recognition per language: recognition.py (English settings come from .env)
# Seconds of silence that end the parent's answer: config.speech_timeout_seconds()
# (SPEECH_TIMEOUT_SECONDS, default 4). Twilio stops listening after 60 seconds.
START_SPEAKING_TIMEOUT = "6"  # seconds the parent has to start speaking
MAX_SPEECH_ATTEMPTS = 2  # ask once more if nothing was heard
RECORD_MAX_SECONDS = 20
RECORD_SILENCE_TIMEOUT = 3

SPOKEN_LANGUAGES = ("en", "te", "hi")
CONTEXT_FIELDS = ("roll", "subject", "section", "department", "date")

# AnsweredBy values (answering machine detection) that mean "not a person"
MACHINE_ANSWERS = (
    "machine_start",
    "machine_end_beep",
    "machine_end_silence",
    "machine_end_other",
    "fax",
)

# Final CallStatus values without a conversation -> status shown on the dashboard
UNANSWERED_STATUSES = {
    "no-answer": "No answer",
    "busy": "Busy",
    "failed": "Failed",
    "canceled": "Canceled",
}

DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def recording_enabled():
    # Off by default: Twilio trial accounts block <Record>
    """True when RECORDING_ENABLED is set (paid Twilio accounts only)."""
    return config.env_flag("RECORDING_ENABLED")


def effective_language(language):
    """Roster language -> the flow to use: en / te / hi, or auto (recording only)."""
    language = (language or "en").strip().lower()
    if language == "auto":
        return "auto" if recording_enabled() else "en"
    return language if language in SPOKEN_LANGUAGES else "en"


def twiml(response):
    """Wrap a VoiceResponse as an XML response."""
    return Response(content=str(response), media_type="application/xml")


async def load_call(request: Request):
    """Call details for a webhook: (call dict, Twilio's form fields).

    The details come from the query string we gave Twilio. Any that are
    missing are taken from the call saved by /start-calls, so a row is never
    filed under "UNKNOWN" when we know the real value.
    """
    form = dict(await request.form()) if request.method == "POST" else {}
    params = request.query_params
    call_sid = form.get("CallSid") or params.get("CallSid") or ""
    call = {
        "call_sid": call_sid,
        "roll": normalise_roll(params.get("roll")),
        "subject": (params.get("subject") or "").strip(),
        "section": (params.get("section") or "").strip(),
        "department": (params.get("department") or "").strip(),
        "date": params.get("date") if DATE_PATTERN.match(params.get("date") or "") else "",
    }
    known = store.get_call(call_sid) if call_sid else None
    for field in CONTEXT_FIELDS:
        if not call[field]:
            call[field] = (known or {}).get(field) or ""
    if not call["date"]:
        call["date"] = date_type.today().isoformat()
    for field in ("roll", "subject", "section", "department"):
        if not call[field]:
            logger.warning("Call %s: %s missing from webhook URL", call_sid, field)
            call[field] = "UNKNOWN"
    call["stored_language"] = known["language"] if known else ""
    return call, form


def webhook_url(path, call, **extra):
    """Absolute webhook URL for `path`, carrying the call details in the query string."""
    query = config.query_string({**{k: call[k] for k in CONTEXT_FIELDS}, **extra})
    return f"{config.webhook_base_url()}{path}?{query}"


def spoken_language(request: Request):
    """The call language from the `lang` query parameter (en, te or hi)."""
    language = request.query_params.get("lang") or "en"
    return language if language in SPOKEN_LANGUAGES else "en"


def add_speech_gather(response, call, language, line, attempt=1, stage=1):
    """<Gather input="speech"> in `language`.

    line: "opening" (intro + question), "retry" or "follow_up".
    stage 1 is the main answer, stage 2 the answer to the follow-up question.
    """
    settings = recognition.settings_for(language)
    options = {}
    if settings["language"]:
        options["language"] = settings["language"]  # none: Twilio's default (en-US)
    if settings["speech_model"]:
        options["speech_model"] = settings["speech_model"]
    gather = response.gather(
        action=webhook_url("/gather-action", call, lang=language, attempt=attempt, stage=stage),
        method="POST",
        input="speech",
        speech_timeout=config.speech_timeout_seconds(),
        timeout=START_SPEAKING_TIMEOUT,
        # Call /gather-action even on silence, so we can ask again
        action_on_empty_result=True,
        **options,
    )
    if line == "opening":
        prompts.add_opening(gather, language, call["roll"])
    else:
        prompts.say_line(gather, language, line)
    # Only reached if Twilio does not call the action URL
    prompts.say_line(response, language, "no_response" if stage == 1 else "closing")
    response.hangup()


def claim(call):
    """True for the first final answer of a call; False for duplicates."""
    return store.claim_reply(
        call["call_sid"],
        call["date"],
        call["roll"],
        call["subject"],
        call["section"],
        call["department"],
        call.get("language", "en"),
    )


# -------------------- ASK THE QUESTION --------------------


@router.api_route("/twiml-gather", methods=["GET", "POST"])
async def twiml_gather(request: Request, background_tasks: BackgroundTasks):
    """Twilio's first request when the parent answers: play the question and listen."""
    call, form = await load_call(request)
    language = effective_language(request.query_params.get("lang"))
    response = VoiceResponse()

    # With MachineDetection=Enable Twilio tells us who answered
    answered_by = (form.get("AnsweredBy") or request.query_params.get("AnsweredBy") or "").lower()
    if answered_by in MACHINE_ANSWERS:
        logger.info(
            "Roll %s (%s): answered by %s, hanging up", call["roll"], call["call_sid"], answered_by
        )
        call["language"] = language
        if call["call_sid"] and claim(call):
            background_tasks.add_task(record_no_response, call, "VOICEMAIL", "Voicemail")
        response.hangup()
        return twiml(response)

    if language == "auto":
        # Paid accounts only: record the reply and let Sarvam detect the language
        prompts.add_opening(response, "en", call["roll"])
        response.record(
            action=webhook_url("/recording-action", call),
            method="POST",
            max_length=RECORD_MAX_SECONDS,
            timeout=RECORD_SILENCE_TIMEOUT,
            play_beep=False,
        )
        prompts.say_line(response, "en", "no_response")
        response.hangup()
    else:
        add_speech_gather(response, call, language, "opening")

    return twiml(response)


# -------------------- RECEIVE THE ANSWER --------------------


@router.post("/gather-action")
async def gather_action(request: Request, background_tasks: BackgroundTasks):
    """The parent's spoken answer (or silence) from <Gather>."""
    call, form = await load_call(request)
    language = spoken_language(request)
    call["call_sid"] = call["call_sid"] or f"GATHER_CALL_{call['roll']}"
    call["expected_language"] = call["stored_language"] or language
    call["language"] = language
    speech = (form.get("SpeechResult") or "").strip()
    confidence = form.get("Confidence")
    try:
        attempt = int(request.query_params.get("attempt") or 1)
        stage = int(request.query_params.get("stage") or 1)
    except ValueError:
        attempt, stage = MAX_SPEECH_ATTEMPTS, 1

    logger.info(
        "Reply for roll %s (%s), stage %d, attempt %d",
        call["roll"],
        call["call_sid"],
        stage,
        attempt,
    )
    response = VoiceResponse()

    if stage == 2:
        return twiml(finish_answer(response, call, language, speech, confidence, background_tasks))

    if not speech and attempt < MAX_SPEECH_ATTEMPTS:
        add_speech_gather(response, call, language, "retry", attempt=attempt + 1)
        return twiml(response)

    if speech and config.follow_up_enabled():
        # Keep the first part and ask "Anything else?", so an answer with
        # pauses is not cut off. The row is written after the follow-up.
        stored = store.save_first_part(
            call["call_sid"],
            call["date"],
            call["roll"],
            call["subject"],
            call["section"],
            call["department"],
            language,
            speech,
            confidence,
        )
        known = store.get_call(call["call_sid"]) or {}
        if not stored and known.get("status") not in store.CLAIMABLE_STATUSES:
            logger.info("Duplicate reply ignored for %s", call["call_sid"])
            response.hangup()
            return twiml(response)
        # (A repeated first-stage webhook gets the same follow-up question again)
        add_speech_gather(response, call, language, "follow_up", stage=2)
        return twiml(response)

    # Twilio may retry the same webhook; handle each call's answer once
    if not claim(call):
        logger.info("Duplicate reply ignored for %s", call["call_sid"])
        response.hangup()
        return twiml(response)

    # Twilio waits for this response while the parent is on the line, so the
    # slow work (translation, classification, Google Sheets) runs afterwards.
    if speech:
        background_tasks.add_task(handle_spoken_reply, call, speech, confidence)
        prompts.say_line(response, language, "closing")
    else:
        background_tasks.add_task(record_no_response, call, "NO_SPEECH", "No speech")
        prompts.say_line(response, language, "no_response")
    response.hangup()
    return twiml(response)


def finish_answer(response, call, language, speech, confidence, background_tasks):
    """Stage 2: combine the first part with the follow-up answer (may be empty)
    and save ONE row for the call."""
    known = store.get_call(call["call_sid"]) or {}
    if not claim(call):
        logger.info("Duplicate follow-up ignored for %s", call["call_sid"])
        response.hangup()
        return response

    text = " ".join(part for part in (known.get("first_part", ""), speech) if part)
    if text:
        combined_confidence = lowest_confidence(
            known.get("first_confidence"), confidence if speech else None
        )
        background_tasks.add_task(handle_spoken_reply, call, text, combined_confidence)
        prompts.say_line(response, language, "closing")
    else:
        background_tasks.add_task(record_no_response, call, "NO_SPEECH", "No speech")
        prompts.say_line(response, language, "no_response")
    response.hangup()
    return response


@router.post("/recording-action")
async def recording_action(request: Request, background_tasks: BackgroundTasks):
    """The recorded answer from <Record> (RECORDING_ENABLED only)."""
    call, form = await load_call(request)
    call["call_sid"] = call["call_sid"] or f"RECORDING_{call['roll']}"
    call["language"] = "auto"
    call["expected_language"] = call["stored_language"] or "auto"
    recording_url = form.get("RecordingUrl")
    try:
        duration = int(form.get("RecordingDuration") or 0)
    except ValueError:
        duration = 0

    response = VoiceResponse()
    if not claim(call):
        response.hangup()
        return twiml(response)

    if recording_url and duration > 0:
        background_tasks.add_task(handle_recorded_reply, call, recording_url)
        prompts.say_line(response, "en", "closing")
    else:
        background_tasks.add_task(record_no_response, call, "NO_SPEECH", "No speech")
        prompts.say_line(response, "en", "no_response")
    response.hangup()
    return twiml(response)


# -------------------- CALL OUTCOME --------------------


@router.post("/call-status")
async def call_status(request: Request, background_tasks: BackgroundTasks):
    """Twilio's StatusCallback when the call ends.

    Writes a NO_RESPONSE row when there was no conversation (no-answer, busy,
    failed, canceled) or when the parent hung up before answering.
    """
    call, form = await load_call(request)
    status = (form.get("CallStatus") or "").strip().lower()
    call["language"] = call["stored_language"] or request.query_params.get("lang") or "en"
    logger.info("Roll %s (%s) call ended: %s", call["roll"], call["call_sid"], status)

    if not call["call_sid"]:
        return Response(status_code=204)

    if status in UNANSWERED_STATUSES:
        outcome = (status, UNANSWERED_STATUSES[status])
    elif status == "completed":
        outcome = ("NO_REPLY", "No reply")  # answered, but hung up before replying
    else:
        return Response(status_code=204)

    # claim() is False when a reply (or no-speech row) was already saved.
    # finish_call() keeps a first answer if the parent hung up during the follow-up.
    if claim(call):
        background_tasks.add_task(finish_call, call, *outcome)
    return Response(status_code=204)
