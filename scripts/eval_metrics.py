"""Metrics shared by benchmark.py and summarize_live.py.

WER/CER use jiwer (pip install -r requirements-dev.txt). Text is normalised
first: lower-case, punctuation removed (including the Indic danda । and ॥),
spaces collapsed. Vowel signs in Telugu/Hindi are kept.
"""

import unicodedata
from collections import defaultdict

import jiwer


def normalise_text(text):
    """Lower-case, remove punctuation and collapse spaces before scoring."""
    text = unicodedata.normalize("NFC", str(text or "")).lower()
    # Unicode category "P*" is punctuation; the danda characters are in it too
    cleaned = "".join(" " if unicodedata.category(ch).startswith("P") else ch for ch in text)
    return " ".join(cleaned.split())


def error_rates(references, hypotheses):
    """Corpus-level (WER, CER) over pairs with a non-empty reference."""
    pairs = [(normalise_text(r), normalise_text(h)) for r, h in zip(references, hypotheses)]
    pairs = [(r, h) for r, h in pairs if r]
    if not pairs:
        return None, None
    refs = [r for r, _ in pairs]
    hyps = [h for _, h in pairs]
    return jiwer.wer(refs, hyps), jiwer.cer(refs, hyps)


def accuracy(expected, predicted):
    """Share of labelled items predicted correctly (blank labels are skipped)."""
    pairs = [(e, p) for e, p in zip(expected, predicted) if e]
    if not pairs:
        return None
    return sum(e == p for e, p in pairs) / len(pairs)


def macro_f1(expected, predicted):
    """Average F1 over the reasons that appear in the expected labels."""
    pairs = [(e, p) for e, p in zip(expected, predicted) if e]
    if not pairs:
        return None
    counts = defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0})
    for e, p in pairs:
        if e == p:
            counts[e]["tp"] += 1
        else:
            counts[e]["fn"] += 1
            counts[p]["fp"] += 1
    labels = {e for e, _ in pairs}
    scores = []
    for label in labels:
        c = counts[label]
        precision = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else 0.0
        recall = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else 0.0
        scores.append(2 * precision * recall / (precision + recall) if precision + recall else 0.0)
    return sum(scores) / len(scores)


def mean(values):
    """Average of the values, or None when empty."""
    values = [float(v) for v in values if v not in (None, "")]
    return sum(values) / len(values) if values else None


def fmt(value, percent=False):
    """Format a number for a Markdown table."""
    if value is None:
        return "–"
    return f"{value * 100:.1f}%" if percent else f"{value:.0f}"


def summary_table(rows, group_keys):
    """Markdown table with one line per group. Each row is a dict with:
    reference, hypothesis, expected_reason, predicted_reason, total_ms."""
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[k] for k in group_keys)].append(row)

    header = [*group_keys, "n", "WER", "CER", "reason acc.", "macro-F1", "avg latency (ms)"]
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for key in sorted(groups):
        items = groups[key]
        wer, cer = error_rates([r["reference"] for r in items], [r["hypothesis"] for r in items])
        expected = [r["expected_reason"] for r in items]
        predicted = [r["predicted_reason"] for r in items]
        cells = [
            *key,
            str(len(items)),
            fmt(wer, True),
            fmt(cer, True),
            fmt(accuracy(expected, predicted), True),
            fmt(macro_f1(expected, predicted), True),
            fmt(mean(r["total_ms"] for r in items)),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
