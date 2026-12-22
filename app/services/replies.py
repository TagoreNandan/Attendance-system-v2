"""Save a processed reply everywhere it belongs: the sheet, the status store
and the experiment log.
"""

import logging
from datetime import datetime

from app import config
from app.nlp.classifier import voicemail_phrase
from app.nlp.pipeline import process_reply
from app.nlp.understand import misheard_text
from app.services import experiment_log, recognition, recordings, sheets, store
from app.services.sheet_writer import save_row

logger = logging.getLogger(__name__)


def record_reply(
    call,
    result,
    source,
    call_status="completed",
    confidence=None,
    audio_file="",
    store_status="Completed",
    log_experiment=True,
):
    """`call` holds call_sid, date, roll, subject, section, department, language.

    Returns "saved" or "queued" (the sheet write never loses the row).
    """
    if confidence is None:
        confidence = result.get("confidence")
    sheet_name = sheets.sheet_name_for(
        call["date"], call["department"], call["subject"], call["section"]
    )

    row = sheets.build_row(
        {
            "roll": call["roll"],
            "subject": call["subject"],
            "section": call["section"],
            "department": call["department"],
            "reason": result["reason"],
            # The old "transcript" column shows English so the old view stays readable
            "transcript": result["english_text"] or result["original_text"],
            "time": datetime.now().strftime("%H:%M:%S"),
            "call_sid": call["call_sid"],
            "call_status": call_status,
            "language": result["language"],
            "original_transcript": result["original_text"],
            "english_text": result["english_text"],
            "needs_review": "TRUE" if result["needs_review"] else "FALSE",
            "source": source,
            "confidence": "" if confidence is None else confidence,
            "english_literal": result.get("english_literal", ""),
            "english_meaning": result.get("english_meaning", ""),
            "reason_source": result.get("reason_source", ""),
            "key_phrase": result.get("key_phrase", ""),
            "likely_misheard": misheard_text(result.get("likely_misheard")),
            "keyword_reason": result.get("keyword_reason", ""),
            "llm_reason": result.get("llm_reason", ""),
            "decision_rule": result.get("decision_rule", ""),
        }
    )
    outcome = save_row(sheet_name, row)

    # Completed only now that the row is saved or safely queued
    store.save_result(
        call["call_sid"],
        status=store_status,
        reason=result["reason"],
        needs_review=result["needs_review"],
        original_text=result["original_text"],
        english_text=result["english_text"],
        language=result["language"],
        confidence="" if confidence is None else str(confidence),
        saved=outcome,
    )

    if log_experiment:
        experiment_log.log_reply(
            entry_id=call["call_sid"],
            source=source,
            roll=call["roll"],
            expected_language=call.get("expected_language") or call.get("language", ""),
            result=dict(result, confidence=confidence),
            audio_file=audio_file,
            recognition=recognition.describe(call.get("language")) if source == "twilio" else None,
        )
    logger.info(
        "Roll %s (%s): %s, row %s", call["roll"], call["call_sid"], result["reason"], outcome
    )
    return outcome


def answer_doubt(result, confidence, source):
    """Why this reply may not be a real answer (None if it looks fine).

    A network announcement can be transcribed as a couple of words ("hai na"),
    so very short or low-confidence replies are flagged for a person to check.
    """
    words = len((result["original_text"] or "").split())
    if words < config.check_answer_min_words():
        return f"only {words} word(s)"
    # Twilio's Confidence; Sarvam's language_probability is a different measure
    if source == "twilio" and confidence not in (None, ""):
        try:
            value = float(confidence)
        except (TypeError, ValueError):
            return None
        if value < config.check_answer_min_confidence():
            return f"confidence {value:.2f}"
    return None


def save_processed_reply(call, result, source, confidence=None, audio_file=""):
    """Save a processed reply; voicemail and doubtful answers are marked."""
    phrase = voicemail_phrase(
        result["original_text"], result.get("english_literal") or result["english_text"]
    )
    if phrase:
        # e.g. "The number you are calling is switched off": keep the text so
        # a person can check it, but it is not the parent's reason
        logger.info("Roll %s (%s): voicemail phrase %r", call["roll"], call["call_sid"], phrase)
        result = dict(result, reason="NO_RESPONSE", needs_review=True, matched_keywords=[phrase])
        return record_reply(
            call,
            result,
            source=source,
            call_status="VOICEMAIL",
            confidence=confidence,
            audio_file=audio_file,
            store_status="Voicemail",
            log_experiment=False,
        )

    doubt = answer_doubt(result, confidence, source)
    if not doubt and result.get("check_answer"):
        doubt = (
            f"keywords said {result.get('keyword_reason')}, model said {result.get('llm_reason')}"
        )
    if doubt:
        # Keep the detected reason, but a person must confirm it
        logger.info("Roll %s (%s): check answer (%s)", call["roll"], call["call_sid"], doubt)
        result = dict(result, needs_review=True)
        return record_reply(
            call,
            result,
            source=source,
            call_status="CHECK_ANSWER",
            confidence=confidence,
            audio_file=audio_file,
            store_status="Check answer",
        )
    return record_reply(call, result, source=source, confidence=confidence, audio_file=audio_file)


def handle_spoken_reply(call, text, confidence=None):
    """Background task for /gather-action: process Twilio's transcript and save it."""
    try:
        result = process_reply(text=text, language=call.get("language") or "en", source="twilio")
        save_processed_reply(call, result, source="twilio", confidence=confidence)
    except Exception:
        logger.exception(
            "Roll %s (%s): saving the reply failed", call.get("roll"), call.get("call_sid")
        )
        store.save_result(call["call_sid"], status="Error")


def record_no_response(call, call_status, store_status):
    """Row for a call without a spoken reply (silent, unanswered, busy, ...)."""
    try:
        result = {
            "original_text": "",
            "english_text": "",
            "language": call.get("language") or "",
            "reason": "NO_RESPONSE",
            "needs_review": False,
            "confidence": None,
        }
        record_reply(
            call,
            result,
            source="twilio",
            call_status=call_status,
            store_status=store_status,
            log_experiment=False,
        )
    except Exception:
        logger.exception(
            "Roll %s (%s): saving the no-response row failed",
            call.get("roll"),
            call.get("call_sid"),
        )
        store.save_result(call["call_sid"], status="Error")


# A call still "Calling" after this long never sent a reply or a status
# callback (trial accounts may not send StatusCallback); close it as NO_RESPONSE
STALE_CALL_SECONDS = 3 * 60


def close_stale_calls(older_than_seconds=STALE_CALL_SECONDS):
    """Write a NO_RESPONSE row for every call stuck in "Calling". Returns how many."""
    closed = 0
    for row in store.stale_calls(older_than_seconds):
        call = {
            key: row[key]
            for key in ("call_sid", "date", "roll", "subject", "section", "department", "language")
        }
        # claim_reply is False if a reply arrived in the meantime
        if store.claim_reply(call["call_sid"], call["date"], call["roll"], call["subject"]):
            logger.info(
                "Roll %s (%s): no reply or status after %d s",
                call["roll"],
                call["call_sid"],
                older_than_seconds,
            )
            finish_call(call, "NO_STATUS", "No response")
            closed += 1
    return closed


def lowest_confidence(*values):
    """The lowest of Twilio's Confidence values (each may be missing)."""
    numbers = []
    for value in values:
        try:
            numbers.append(float(value))
        except (TypeError, ValueError):
            pass
    return min(numbers) if numbers else None


def finish_call(call, call_status, store_status):
    """The call ended without a final answer (claimed already by the caller).

    If the parent gave a first answer and then hung up during the follow-up
    question, that first answer is saved. Otherwise a NO_RESPONSE row is written.
    """
    known = store.get_call(call["call_sid"]) or {}
    if known.get("first_part"):
        handle_spoken_reply(call, known["first_part"], known.get("first_confidence") or None)
    else:
        record_no_response(call, call_status, store_status)


def handle_recorded_reply(call, recording_url):
    """Background task for /recording-action: download, transcribe (language
    detected by Sarvam), translate, classify and save."""
    try:
        audio_path = recordings.download_recording(recording_url, call["call_sid"])
        result = process_reply(audio_path=audio_path, language="unknown", source="twilio")
        save_processed_reply(call, result, source="twilio_recording", audio_file=audio_path.name)
    except Exception:
        logger.exception(
            "Roll %s (%s): recorded reply failed", call.get("roll"), call.get("call_sid")
        )
        store.save_result(call["call_sid"], status="Error")
