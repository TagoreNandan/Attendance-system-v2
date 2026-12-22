"""Understanding step: ask Sarvam's chat model what the parent actually meant.

Twilio's transcript of a natural reply can contain misheard words (English
words written in Telugu/Devanagari script) and slang, and a literal
translation of it can be poor. The model reads the original transcript and
returns a short English meaning and the reason, as JSON.

    understand(original_text, language, english_literal) -> dict
    Raises UnderstandError on any problem; pipeline.py then falls back to the
    translation + keyword classifier.

Docs: https://docs.sarvam.ai/api-reference-docs/chat/completions
Every call uses Sarvam credits; tests mock this module.
"""

import json
import re

import requests

from app import config
from app.nlp.keywords import ALL_REASONS
from app.services import sarvam

CHAT_URL = "https://api.sarvam.ai/v1/chat/completions"
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 20
MAX_OUTPUT_TOKENS = 500
MAX_INPUT_CHARS = 3000
MAX_MISHEARD = 3

# A "misheard" item touching these is dropped: numbers, units, temperatures
# are usually transcribed correctly and must not be "corrected"
_NOT_MISHEARD = re.compile(r"\d|celsius|fahrenheit|degree|°", re.IGNORECASE)

# Sarvam price list (https://www.sarvam.ai/api-pricing), sarvam-105b, INR per 1M tokens
PRICE_INPUT_PER_MILLION = 10.0
PRICE_OUTPUT_PER_MILLION = 25.0

LANGUAGE_NAMES = {"en": "English", "te": "Telugu", "hi": "Hindi"}

SYSTEM_PROMPT = """You help a college understand parents' replies to an automated phone call.
The college asked the parent: "Why was your child absent today?"
You get an automatic phone transcript of the parent's reply, in Telugu, Hindi or English.
It may contain speech-recognition errors, especially English words (class, attendance,
regular, exam) written in Telugu or Devanagari script and misheard as similar-sounding
words, and colloquial slang (for example "బంక కొట్టొద్దు" means "don't bunk class").

Rules:
- Do not invent details that are not in the transcript. If a word is unclear, stay vague
  (for example "had a health problem") instead of guessing a specific illness, place or event.
- Write english_meaning in the third person, as a note for the college: the parent is
  speaking to the college about their child. Start with "The parent says". Do not write
  "I", "you" or "I asked him" unless you are quoting what the parent clearly said.
- likely_misheard: list a word only if it clearly does not make sense in the sentence and you
  are sure what was said. Never "correct" numbers, units (Celsius, Fahrenheit, degrees), dates,
  names, or words that already make sense. At most 3 items. If unsure, return an empty list [].
- Lower the confidence when the transcript is short, unclear or could mean different things.

Reasons:
- SICK: illness, injury, doctor or hospital, or any health problem (even if unclear which).
- TRAVEL: out of town, gone to the village or home town, on a journey.
- FUNCTION: wedding, festival, pooja, funeral or another family event.
- BUSY: the parent cannot talk right now.
- CALLBACK: the parent asks to be called later.
- NOT_INTERESTED: the parent refuses to answer, or it is the wrong number.
- PARENT_UNAWARE: the parent did not know about the absence, thought the child was in
  college, or does not know where the child is. Use it even if they also say something else,
  for example asking the college to be strict.
- OTHER: anything else, or the reply does not give a reason.

Reply with JSON only, exactly these keys:
{"english_meaning": "1-2 plain English sentences, third person, starting with 'The parent says'",
 "reason": "one of SICK, TRAVEL, FUNCTION, BUSY, CALLBACK, NOT_INTERESTED, PARENT_UNAWARE, OTHER",
 "key_phrase": "the words from the original transcript that carry the reason",
 "likely_misheard": [{"heard": "word as transcribed", "probably": "what was probably said"}],
 "confidence": a number from 0 to 1}

Examples:
Transcript (English): "Actually he had some health problem yesterday, so he could not come"
{"english_meaning": "The parent says their child had a health problem yesterday and could not come.",
 "reason": "SICK", "key_phrase": "he had some health problem", "likely_misheard": [], "confidence": 0.85}

Transcript (Telugu): "మా వాడు ఎక్కడ తిరుగుతున్నాడో మాకు తెలీదండి"
{"english_meaning": "The parent says they do not know where their son is going.",
 "reason": "PARENT_UNAWARE", "key_phrase": "ఎక్కడ తిరుగుతున్నాడో మాకు తెలీదండి", "likely_misheard": [],
 "confidence": 0.9}

Transcript (Telugu): "ఒకసారి గట్టిగా చెప్పండి క్లాసులు బంక కొట్టొద్దని, ఎక్కడికి వెళ్తున్నాడో నాకు తెలీదు"
{"english_meaning": "The parent says they do not know where their son goes and asks the college to tell him firmly not to bunk classes.",
 "reason": "PARENT_UNAWARE", "key_phrase": "ఎక్కడికి వెళ్తున్నాడో నాకు తెలీదు", "likely_misheard": [],
 "confidence": 0.85}

Transcript (Hindi): "बच्चे की तबीयत ठीक नहीं थी"
{"english_meaning": "The parent says their child was not well.",
 "reason": "SICK", "key_phrase": "तबीयत ठीक नहीं थी", "likely_misheard": [], "confidence": 0.9}

Transcript (Hindi): "घर में शादी है जी"
{"english_meaning": "The parent says there is a wedding in the family.",
 "reason": "FUNCTION", "key_phrase": "घर में शादी है", "likely_misheard": [], "confidence": 0.95}"""


class UnderstandError(RuntimeError):
    """The understanding step failed; the caller falls back to keywords."""


def chat_model():
    """Sarvam chat model name (SARVAM_CHAT_MODEL)."""
    return config.env("SARVAM_CHAT_MODEL", "sarvam-105b")


def estimate_tokens(text):
    """Rough token count for cost estimates (Indic scripts use more tokens per letter)."""
    return len(SYSTEM_PROMPT) // 4 + len(text or "") // 2 + 40


def estimate_cost_inr(texts):
    """Rough cost in rupees of understanding these transcripts."""
    input_tokens = sum(estimate_tokens(t) for t in texts)
    output_tokens = 150 * len(texts)
    return (
        input_tokens * PRICE_INPUT_PER_MILLION + output_tokens * PRICE_OUTPUT_PER_MILLION
    ) / 1_000_000


def cost_from_usage(usage):
    """Cost in rupees from the token usage the API reports."""
    usage = usage or {}
    return (
        usage.get("prompt_tokens", 0) * PRICE_INPUT_PER_MILLION
        + usage.get("completion_tokens", 0) * PRICE_OUTPUT_PER_MILLION
    ) / 1_000_000


def _user_message(original_text, language, english_literal):
    message = (
        f"Language: {LANGUAGE_NAMES.get(language, language)}\n"
        f"Transcript: {original_text[:MAX_INPUT_CHARS]}"
    )
    if english_literal and english_literal != original_text:
        message += f"\nMachine translation (may be wrong): {english_literal[:MAX_INPUT_CHARS]}"
    return message


def _json_from(content):
    """The JSON object in the model's reply (tolerates ```json fences)."""
    content = (content or "").strip()
    fenced = re.search(r"\{.*\}", content, re.DOTALL)
    if not fenced:
        raise UnderstandError("no JSON object in the reply")
    try:
        return json.loads(fenced.group(0))
    except ValueError as error:
        raise UnderstandError(f"reply is not valid JSON ({error})") from error


def validate(data):
    """Check the model's JSON and return a clean copy. Raises UnderstandError."""
    if not isinstance(data, dict):
        raise UnderstandError("reply is not a JSON object")

    meaning = data.get("english_meaning")
    if not isinstance(meaning, str) or not meaning.strip():
        raise UnderstandError("english_meaning missing")

    reason = str(data.get("reason") or "").strip().upper()
    if reason not in ALL_REASONS:
        raise UnderstandError(f"unknown reason {reason!r}")

    try:
        confidence = float(data.get("confidence"))
    except (TypeError, ValueError) as error:
        raise UnderstandError("confidence is not a number") from error
    if not 0 <= confidence <= 1:
        raise UnderstandError("confidence outside 0-1")

    misheard = []
    for item in data.get("likely_misheard") or []:
        if not (isinstance(item, dict) and item.get("heard") and item.get("probably")):
            continue
        heard, probably = str(item["heard"]).strip(), str(item["probably"]).strip()
        if heard.lower() == probably.lower() or _NOT_MISHEARD.search(heard + " " + probably):
            continue  # not a real correction, or a number/unit the model should not touch
        misheard.append({"heard": heard[:60], "probably": probably[:60]})

    return {
        "english_meaning": meaning.strip()[:600],
        "reason": reason,
        "key_phrase": str(data.get("key_phrase") or "").strip()[:200],
        "likely_misheard": misheard[:MAX_MISHEARD],
        "confidence": confidence,
    }


def understand(original_text, language, english_literal=""):
    """Returns {english_meaning, reason, key_phrase, likely_misheard, confidence, cost_inr}."""
    if not (original_text or "").strip():
        raise UnderstandError("empty transcript")
    try:
        key = sarvam._api_key()
    except sarvam.SarvamError as error:
        raise UnderstandError(str(error)) from error

    payload = {
        "model": chat_model(),
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _user_message(original_text, language, english_literal)},
        ],
        "temperature": 0,
        "reasoning_effort": None,  # no hidden reasoning: faster and cheaper
        "max_tokens": MAX_OUTPUT_TOKENS,
        "response_format": {"type": "json_object"},
    }
    try:
        response = requests.post(
            CHAT_URL,
            headers={"api-subscription-key": key},
            json=payload,
            timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
        )
    except requests.RequestException as error:
        raise UnderstandError(f"network error ({type(error).__name__})") from error

    try:
        body = sarvam._check(response, "chat")
        content = body["choices"][0]["message"]["content"]
    except sarvam.SarvamError as error:
        raise UnderstandError(str(error)) from error
    except (KeyError, IndexError, TypeError) as error:
        raise UnderstandError("unexpected response shape") from error

    result = validate(_json_from(content))
    result["cost_inr"] = cost_from_usage(body.get("usage"))
    return result


def misheard_text(items):
    """[{"heard": "క్వాలిటీస్", "probably": "classes"}] -> "క్వాలిటీస్→classes"."""
    return "; ".join(f"{item['heard']}→{item['probably']}" for item in items or [])
