"""Append every processed reply to data/experiments/results.jsonl for the paper.

scripts/summarize_live.py reads this file.
"""

import json
import logging
import threading
from datetime import datetime

from app import config

logger = logging.getLogger(__name__)
_lock = threading.Lock()


def results_file():
    """Path of the JSONL experiment log."""
    return config.data_dir() / "experiments" / "results.jsonl"


def log_reply(entry_id, source, roll, expected_language, result, audio_file="", recognition=None):
    """Write one line. `result` is the dict returned by pipeline.process_reply;
    `recognition` the Twilio speech settings ({"gather_language", "speech_model"})."""
    recognition = recognition or {}
    record = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "id": entry_id,
        "source": source,
        "roll": roll,
        "expected_language": expected_language,
        "detected_language": result.get("language", ""),
        "engine": result.get("engine", ""),
        # Twilio speech-recognition settings used on the call
        "gather_language": recognition.get("gather_language", ""),
        "speech_model": recognition.get("speech_model", ""),
        "original_text": result.get("original_text", ""),
        "english_text": result.get("english_text", ""),
        "english_literal": result.get("english_literal", ""),
        "english_meaning": result.get("english_meaning", ""),
        "predicted_reason": result.get("reason", ""),
        "final_reason": result.get("reason", ""),
        "decision_rule": result.get("decision_rule", ""),
        "reason_source": result.get("reason_source", ""),
        # Both classifiers, for comparing them in the paper
        "keyword_reason": result.get("keyword_reason", ""),
        "llm_reason": result.get("llm_reason", ""),
        "llm_confidence": result.get("llm_confidence"),
        "llm_error": result.get("llm_error"),
        "llm_cost_inr": result.get("llm_cost_inr", 0.0),
        "key_phrase": result.get("key_phrase", ""),
        "likely_misheard": result.get("likely_misheard", []),
        "needs_review": bool(result.get("needs_review")),
        "latencies": result.get("latencies_ms", {}),
        "confidence": result.get("confidence"),
        "audio_file": str(audio_file or ""),
    }
    path = results_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as error:
        # Logging for the paper must never break a call
        logger.error("Could not write experiment log: %s", error)
    return record
