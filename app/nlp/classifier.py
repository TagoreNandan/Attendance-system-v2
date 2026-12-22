"""Turn a parent's reply into an absence reason.

classify(english_text, original_text) -> (reason, matched_keywords, needs_review)

Rules:
- Keywords match whole words/phrases only ("bus" does not match "business").
- Each keyword group counts once per category.
- BUSY / CALLBACK / NOT_INTERESTED are used only when no absence reason
  (SICK / TRAVEL / FUNCTION) was found.
- PARENT_UNAWARE always needs review. Specific phrases ("don't know where he
  is", "thought he went to college") win over everything; general ones
  ("I don't know", "తెలీదు", "पता नहीं") count only when no absence reason
  (SICK / TRAVEL / FUNCTION) is mentioned.
- No match, or a tie between absence reasons -> OTHER, needs_review=True.
- More than one absence reason found -> best one, but needs_review=True.
"""

import re

from app.nlp.keywords import (
    ABSENCE_REASONS,
    CONTACT_REASONS,
    ENGLISH_KEYWORDS,
    INDIC_KEYWORDS,
    UNAWARE_GENERIC,
    UNAWARE_REASON,
    UNAWARE_SPECIFIC,
    VOICEMAIL_PHRASES,
)

# Telugu and Devanagari letters and vowel signs, so a keyword is not matched
# in the middle of a word in those scripts
_INDIC_CHARS = "ऀ-ॿఀ-౿"


def _is_indic(word):
    return bool(re.search(f"[{_INDIC_CHARS}]", word))


def _keyword_pattern(word):
    """Regex for one keyword.

    English/romanised words need a boundary on both sides. Telugu and Hindi
    words add endings ("జ్వరం" -> "జ్వరంతో"), so native-script keywords are
    matched as the start of a word.
    """
    body = r"\s+".join(re.escape(part) for part in word.split())
    start = rf"(?<![\w{_INDIC_CHARS}])"
    end = "" if _is_indic(word) else rf"(?![\w{_INDIC_CHARS}])"
    return re.compile(start + body + end, re.IGNORECASE)


def _compile(keyword_table):
    return {
        category: [[(word, _keyword_pattern(word)) for word in group] for group in groups]
        for category, groups in keyword_table.items()
    }


_ENGLISH = _compile(ENGLISH_KEYWORDS)
_INDIC = _compile(INDIC_KEYWORDS)
_VOICEMAIL = [(phrase, _keyword_pattern(phrase)) for phrase in VOICEMAIL_PHRASES]
_UNAWARE_SPECIFIC = _compile({UNAWARE_REASON: [UNAWARE_SPECIFIC]})
_UNAWARE_GENERIC = _compile({UNAWARE_REASON: [UNAWARE_GENERIC]})


def _normalise(text):
    # Treat curly apostrophes like straight ones ("don’t" -> "don't")
    return (text or "").replace("’", "'").lower()


def _score(compiled_table, texts):
    """Return ({category: number of matched groups}, [matched keywords])."""
    scores = {}
    matched = []
    for category, groups in compiled_table.items():
        for group in groups:
            for word, pattern in group:
                if any(pattern.search(text) for text in texts):
                    scores[category] = scores.get(category, 0) + 1
                    matched.append(word)
                    break  # one hit per group is enough
    return scores, matched


def classify(english_text, original_text=None):
    """Classify a reply. Returns (reason, matched_keywords, needs_review); see the module docstring."""
    texts = [_normalise(english_text)]
    if original_text and original_text != english_text:
        texts.append(_normalise(original_text))

    # A clear "I did not know" phrase (any language) wins over everything
    _, unaware_words = _score(_UNAWARE_SPECIFIC, texts)
    if unaware_words:
        return UNAWARE_REASON, unaware_words, True

    scores, matched = _score(_ENGLISH, texts)
    if not scores:
        # Secondary signal: Telugu/Hindi words (native or romanised)
        scores, matched = _score(_INDIC, texts)

    absence = {c: scores[c] for c in ABSENCE_REASONS if scores.get(c)}

    if not absence:
        # A general "I don't know" counts only when no absence reason was given
        _, unaware_words = _score(_UNAWARE_GENERIC, texts)
        if unaware_words:
            return UNAWARE_REASON, unaware_words, True
        for category in CONTACT_REASONS:
            if scores.get(category):
                return category, matched, False
        return "OTHER", matched, True

    best_score = max(absence.values())
    leaders = [c for c, s in absence.items() if s == best_score]
    if len(leaders) > 1:
        return "OTHER", matched, True

    # Several different absence reasons in one reply: keep the best, but flag it
    return leaders[0], matched, len(absence) > 1


def voicemail_phrase(*texts):
    """The first voicemail/network-greeting phrase found in the texts, or None."""
    cleaned = [_normalise(t) for t in texts if t]
    for phrase, pattern in _VOICEMAIL:
        if any(pattern.search(text) for text in cleaned):
            return phrase
    return None
