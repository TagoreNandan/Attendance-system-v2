"""One place that turns a reply (text or audio) into a classified result.

    process_reply(text="...", language="te", source="twilio")
    process_reply(audio_path="data/audio/x.wav", language="auto", source="benchmark")

Steps: speech-to-text (audio only) -> literal translation (Telugu/Hindi) ->
keyword classifier -> understanding step (Sarvam chat model) -> decide_reason()
picks the final reason from both. Both results are always kept.

Never raises. If translation fails, the original text is classified with
the Telugu/Hindi keywords and marked needs_review. If speech-to-text fails
there is no text, so the reply is OTHER / needs_review. If the understanding
step fails, the keyword result is used.
"""

import logging
import re
import time

from app import config
from app.nlp import understand
from app.nlp.classifier import classify
from app.nlp.keywords import UNAWARE_REASON
from app.services import sarvam

logger = logging.getLogger(__name__)

TELUGU_LETTERS = re.compile("[ఀ-౿]")
DEVANAGARI_LETTERS = re.compile("[ऀ-ॿ]")


def guess_language_from_script(text):
    """Telugu or Devanagari letters -> "te"/"hi", otherwise "en"."""
    if TELUGU_LETTERS.search(text or ""):
        return "te"
    if DEVANAGARI_LETTERS.search(text or ""):
        return "hi"
    return "en"


# Names of the decision rules (stored as decision_rule in the sheet and the log)
RULE_KEYWORDS_ONLY = "keywords_only"  # no model answer (off, failed or invalid)
RULE_LOW_CONFIDENCE = "low_confidence_llm_ignored"
RULE_AGREE = "agree"
RULE_PARENT_UNAWARE = "parent_unaware"
RULE_MODEL_FILLS_GAP = "model_over_no_keywords"
RULE_DISAGREE = "disagree_check"


def decide_reason(keyword_reason, keyword_needs_review, llm_reason=None, llm_confidence=None):
    """Pick the final reason from the keyword classifier and the model.

    Returns (final_reason, needs_review, rule, check_answer). Rules, in order:
    1. No model answer          -> keyword reason.
    2. Model confidence below UNDERSTANDING_MIN_CONFIDENCE (default 0.6)
                                -> the model is ignored: keyword reason (OTHER
       if the keywords found nothing), and a person must check it
       (needs_review and call_status CHECK_ANSWER).
    3. Both agree               -> that reason.
    4. Either says PARENT_UNAWARE -> PARENT_UNAWARE (most important case).
    5. Keywords found nothing (OTHER) and the model is sure
       (confidence >= UNDERSTANDING_OVERRIDE_CONFIDENCE, default 0.7)
                                -> the model's reason.
    6. Any other disagreement   -> the model's reason, but a person must check
       it (needs_review and call_status CHECK_ANSWER).
    OTHER and PARENT_UNAWARE always need review.
    """
    if not llm_reason:
        final, needs_review, rule, check = (
            keyword_reason,
            keyword_needs_review,
            RULE_KEYWORDS_ONLY,
            False,
        )
    elif (llm_confidence or 0) < config.understanding_min_confidence():
        final, needs_review, rule, check = keyword_reason, True, RULE_LOW_CONFIDENCE, True
    elif llm_reason == keyword_reason:
        final, needs_review, rule, check = llm_reason, False, RULE_AGREE, False
    elif UNAWARE_REASON in (llm_reason, keyword_reason):
        final, needs_review, rule, check = UNAWARE_REASON, True, RULE_PARENT_UNAWARE, False
    elif (
        keyword_reason == "OTHER"
        and (llm_confidence or 0) >= config.understanding_override_confidence()
    ):
        final, needs_review, rule, check = llm_reason, False, RULE_MODEL_FILLS_GAP, False
    else:
        final, needs_review, rule, check = llm_reason, True, RULE_DISAGREE, True

    if final in ("OTHER", UNAWARE_REASON):
        needs_review = True
    return final, needs_review, rule, check


def _ms(start):
    return round((time.perf_counter() - start) * 1000, 1)


def process_reply(text=None, audio_path=None, language="en", source="twilio"):
    """Transcribe (audio only), translate, classify and decide the reason for one reply."""
    started = time.perf_counter()
    language = (language or "en").strip().lower()
    result = {
        "original_text": "",
        "english_literal": "",  # word-for-word machine translation
        "english_meaning": "",  # what the parent meant (understanding step)
        "english_text": "",  # best English: meaning if available, else literal
        "language": language,
        "reason": "OTHER",
        "reason_source": "keywords",
        "matched_keywords": [],
        "needs_review": True,
        "keyword_reason": "",
        "keyword_needs_review": True,
        "decision_rule": RULE_KEYWORDS_ONLY,
        "check_answer": False,  # the two classifiers disagree: a person must check
        "llm_reason": "",
        "llm_confidence": None,
        "llm_error": None,
        "llm_cost_inr": 0.0,
        "key_phrase": "",
        "likely_misheard": [],
        "engine": "",
        "confidence": None,
        "error": None,
        "latencies_ms": {
            "stt": 0.0,
            "translate": 0.0,
            "classify": 0.0,
            "understand": 0.0,
            "total": 0.0,
        },
    }

    try:
        # 1. Speech to text (only for audio; Twilio already gives us text)
        if audio_path is not None:
            result["engine"] = "sarvam"
            step = time.perf_counter()
            stt = sarvam.speech_to_text(audio_path, language if language != "auto" else "unknown")
            result["latencies_ms"]["stt"] = _ms(step)
            result["original_text"] = stt["transcript"]
            result["confidence"] = stt["language_probability"]
            detected = sarvam.to_short_code(stt["language_code"])
            if detected:
                result["language"] = detected
        else:
            result["engine"] = "twilio" if source == "twilio" else "text"
            result["original_text"] = (text or "").strip()

        if result["language"] in ("auto", "unknown", ""):
            result["language"] = guess_language_from_script(result["original_text"])

        # 2. Literal translation to English (English replies skip this)
        translation_failed = False
        if result["language"] == "en" or not result["original_text"]:
            result["english_literal"] = result["original_text"]
        else:
            step = time.perf_counter()
            try:
                result["english_literal"] = sarvam.translate_to_english(
                    result["original_text"], result["language"]
                )
            except sarvam.SarvamError as error:
                # Keep the Telugu/Hindi text; the classifier falls back to its
                # native-language keywords and a person checks the result
                logger.error("Translation failed (%s): %s", source, error)
                result["error"] = str(error)
                translation_failed = True
            result["latencies_ms"]["translate"] = _ms(step)

        # 3. Keyword classifier (always run, so the paper can compare it)
        step = time.perf_counter()
        reason, matched, needs_review = classify(result["english_literal"], result["original_text"])
        result["latencies_ms"]["classify"] = _ms(step)
        needs_review = needs_review or translation_failed
        result.update(
            reason=reason,
            matched_keywords=matched,
            needs_review=needs_review,
            keyword_reason=reason,
            keyword_needs_review=needs_review,
        )

        # 4. Understanding step; on any failure the keyword result stays
        if result["original_text"] and config.understanding_enabled():
            step = time.perf_counter()
            try:
                meaning = understand.understand(
                    result["original_text"], result["language"], result["english_literal"]
                )
                result.update(
                    reason_source="llm",
                    english_meaning=meaning["english_meaning"],
                    key_phrase=meaning["key_phrase"],
                    likely_misheard=meaning["likely_misheard"],
                    llm_reason=meaning["reason"],
                    llm_confidence=meaning["confidence"],
                    llm_cost_inr=meaning.get("cost_inr", 0.0),
                )
            except Exception as error:
                logger.warning("Understanding step failed (%s), using keywords: %s", source, error)
                result["llm_error"] = str(error)
            result["latencies_ms"]["understand"] = _ms(step)

        # 5. Final reason from both classifiers
        final, needs_review, rule, check = decide_reason(
            result["keyword_reason"],
            result["keyword_needs_review"],
            result["llm_reason"],
            result["llm_confidence"],
        )
        result.update(
            reason=final, needs_review=needs_review, decision_rule=rule, check_answer=check
        )
        # Which classifier the final reason came from
        if rule == RULE_KEYWORDS_ONLY or final != result["llm_reason"]:
            result["reason_source"] = "keywords"
        elif final == result["keyword_reason"]:
            result["reason_source"] = "both"
        else:
            result["reason_source"] = "llm"

    except Exception as error:
        # Keep whatever text we have; a person reviews it on the dashboard
        logger.error("process_reply failed (%s): %s", source, error)
        result.update(reason="OTHER", needs_review=True, error=str(error))

    if result["reason"] == UNAWARE_REASON:
        result["needs_review"] = True  # always shown to a person
    result["english_text"] = result["english_meaning"] or result["english_literal"]
    result["latencies_ms"]["total"] = _ms(started)
    return result
