"""Older call flows, kept for reference and experiments.

Included only when ENABLE_LEGACY_ROUTES=true in .env.
- /twiml + /recording: record the reply and transcribe it with faster-whisper
- /twiml-realtime + /transcription-callback: Twilio real-time transcription
"""

import asyncio
import json
import logging
import time
import uuid
from datetime import date as date_type

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from fastapi.responses import FileResponse, Response
from twilio.twiml.voice_response import VoiceResponse

import config
from pipeline import process_reply
from security import verify_twilio_webhook
from services import recordings, store, whisper_stt
from services.replies import record_reply

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(verify_twilio_webhook)])

def _empty_twiml():
    return Response(content="<Response></Response>", media_type="application/xml")


def _call_from_query(request, call_sid):
    params = request.query_params
    return {
        "call_sid": call_sid,
        "roll": (params.get("roll") or "UNKNOWN").upper(),
        "subject": params.get("subject") or "UNKNOWN",
        "section": params.get("section") or "UNKNOWN",
        "department": params.get("department") or "UNKNOWN",
        "date": date_type.today().isoformat(),
        "language": "en",
    }


def _save_text_reply(call, text, source):
    store.claim_reply(call["call_sid"], call["date"], call["roll"], call["subject"],
                      call["section"], call["department"])
    result = process_reply(text=text, language="en", source=source)
    record_reply(call, result, source=source)
    return result


# -------------------- AUDIO --------------------

@router.get("/question-audio")
def question_audio():
    return FileResponse(config.PROJECT_DIR / "question.mp3", media_type="audio/mpeg")


# -------------------- RECORD + WHISPER --------------------

@router.api_route("/twiml", methods=["GET", "POST"])
async def twiml(request: Request):
    params = {k: request.query_params.get(k) or "" for k in ("roll", "subject", "section", "department")}
    action_url = f"{config.webhook_base_url()}/recording?{config.query_string(params)}"

    response = VoiceResponse()
    response.say("Please tell the reason for absence after the beep.")
    response.record(action=action_url, method="POST", max_length=30, timeout=5, play_beep=True)
    response.pause(length=2)
    return Response(content=str(response), media_type="application/xml")


async def _read_form(request):
    return dict(await request.form())


@router.post("/recording")
async def recording(request: Request, background_tasks: BackgroundTasks):
    form = await _read_form(request)
    recording_url = form.get("RecordingUrl")
    if not recording_url:
        logger.warning("Recording callback without RecordingUrl")
        return _empty_twiml()

    call_sid = form.get("CallSid") or f"REC_{uuid.uuid4().hex[:8]}"
    call = _call_from_query(request, call_sid)
    # Download + Whisper are slow, so reply to Twilio first
    background_tasks.add_task(_download_and_transcribe, call, recording_url)
    return _empty_twiml()


def _download_and_transcribe(call, recording_url):
    try:
        audio_path = recordings.download_recording(recording_url, call["call_sid"])
        text, _ = whisper_stt.transcribe(audio_path)
        _save_text_reply(call, text, source="legacy_record")
    except Exception:
        logger.exception("Recording for %s could not be processed", call["call_sid"])


# -------------------- REAL-TIME TRANSCRIPTION --------------------

transcription_state = {}


def finalize_transcription(call_sid: str):
    state = transcription_state.get(call_sid)
    if not state or state.get("finalized"):
        return
    state["finalized"] = True

    timer_task = state.get("timer_task")
    if timer_task and not timer_task.done():
        timer_task.cancel()

    text = (state.get("transcript") or "").strip() or "No speech detected"
    call = {
        "call_sid": call_sid,
        "roll": state.get("roll") or "UNKNOWN",
        "subject": state.get("subject") or "UNKNOWN",
        "section": state.get("section") or "UNKNOWN",
        "department": state.get("department") or "UNKNOWN",
        "date": date_type.today().isoformat(),
        "language": "en",
    }
    try:
        _save_text_reply(call, text, source="legacy_realtime")
    except Exception:
        logger.exception("Saving real-time transcript failed for %s", call_sid)


async def _delayed_finalize(call_sid: str, delay: float = 5.0):
    await asyncio.sleep(delay)
    state = transcription_state.get(call_sid)
    if not state or state.get("finalized"):
        return

    time_since_last_update = time.time() - state.get("last_updated", 0)
    if time_since_last_update < delay - 0.5:
        remaining = delay - time_since_last_update
        state["timer_task"] = asyncio.create_task(_delayed_finalize(call_sid, delay=remaining))
        return

    await asyncio.get_running_loop().run_in_executor(None, finalize_transcription, call_sid)


@router.api_route("/twiml-realtime", methods=["GET", "POST"])
async def twiml_realtime(request: Request):
    params = {k: request.query_params.get(k) or "UNKNOWN" for k in ("roll", "subject", "section", "department")}
    callback_url = f"{config.webhook_base_url()}/transcription-callback?{config.query_string(params)}"

    response = VoiceResponse()
    start = response.start()
    start.transcription(status_callback_url=callback_url, track="inbound_track", partial_results=True)
    response.say("Please tell the reason for your child's absence after the beep.")
    response.pause(length=45)
    return Response(content=str(response), media_type="application/xml")


@router.api_route("/twiml-transcription-test", methods=["GET", "POST"])
async def twiml_transcription_test(request: Request):
    response = VoiceResponse()
    start = response.start()
    start.transcription(
        status_callback_url=f"{config.webhook_base_url()}/transcription-callback",
        track="inbound_track",
        partial_results=True,
    )
    response.say("Please speak your reason for absence now for the real time transcription test.")
    response.pause(length=15)
    return Response(content=str(response), media_type="application/xml")


@router.post("/transcription-callback")
async def transcription_callback(request: Request):
    payload = await _read_form(request)
    params = request.query_params

    call_sid = payload.get("CallSid") or "DEFAULT_CALL"
    roll = params.get("roll") or payload.get("roll") or "UNKNOWN"
    subject = params.get("subject") or payload.get("subject") or "UNKNOWN"
    section = params.get("section") or payload.get("section") or "UNKNOWN"
    department = params.get("department") or payload.get("department") or "UNKNOWN"
    event = payload.get("TranscriptionEvent") or ""

    if call_sid not in transcription_state:
        transcription_state[call_sid] = {
            "call_sid": call_sid, "roll": roll, "subject": subject,
            "section": section, "department": department, "transcript": "",
            "sequence_id": -1, "stopped": False, "finalized": False,
            "last_updated": time.time(), "timer_task": None,
        }
    state = transcription_state[call_sid]

    if event == "transcription-stopped":
        state["stopped"] = True

    # Fill in details that were missing on earlier callbacks
    for key, value in (("roll", roll), ("subject", subject), ("section", section), ("department", department)):
        if value != "UNKNOWN" and state[key] == "UNKNOWN":
            state[key] = value

    transcript_text = None
    raw_data = payload.get("TranscriptionData")
    if raw_data:
        try:
            data = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
            if isinstance(data, dict):
                transcript_text = data.get("transcript") or data.get("text")
        except ValueError:
            pass
    if not transcript_text:
        transcript_text = payload.get("TranscriptionText") or payload.get("transcript")

    try:
        seq_id = int(payload.get("SequenceId", -1))
    except (TypeError, ValueError):
        seq_id = -1

    # Keep the longest / newest partial transcript
    if transcript_text and not state.get("finalized"):
        clean_text = transcript_text.strip()
        if len(clean_text) >= len(state["transcript"]) or seq_id > state["sequence_id"]:
            state["transcript"] = clean_text
            state["sequence_id"] = seq_id
            state["last_updated"] = time.time()

    # Finalise 5 s after the last callback
    if not state.get("finalized"):
        if state.get("timer_task") and not state["timer_task"].done():
            state["timer_task"].cancel()
        state["timer_task"] = asyncio.create_task(_delayed_finalize(call_sid, delay=5.0))

    return _empty_twiml()
