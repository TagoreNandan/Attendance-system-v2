"""Run the understanding step again on the rows of one worksheet, for comparison.

    python scripts/reprocess_rows.py 2026-12-22_CSE_Math_A            # dry run (no Sarvam calls)
    python scripts/reprocess_rows.py 2026-12-22_CSE_Math_A --run      # asks, then uses credits

Reads the worksheet from Google Sheets and writes a CSV (default
data/experiments/reprocess-<worksheet>.csv). The sheet itself is never changed.

The dry run re-runs only the keyword classifier (free) and prints the
estimated cost of the understanding step. --run also calls Sarvam's chat
model for every row with a transcript, after you confirm.
"""

import argparse
import csv
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.nlp import understand  # noqa: E402
from app.nlp.classifier import classify  # noqa: E402
from app.services import sheets  # noqa: E402

logger = logging.getLogger(__name__)

COLUMNS = [
    "time",
    "roll",
    "language",
    "call_status",
    "original_transcript",
    "english_literal",
    "sheet_reason",
    "keyword_reason",
    "llm_reason",
    "english_meaning",
    "key_phrase",
    "likely_misheard",
    "llm_confidence",
    "error",
]
# Rows without a parent's words (no answer, voicemail, ...) are skipped
SKIP_STATUSES = {
    "NO_SPEECH",
    "NO_REPLY",
    "NO_STATUS",
    "VOICEMAIL",
    "no-answer",
    "busy",
    "failed",
    "canceled",
}


def rows_to_process(title):
    """Rows of the worksheet that contain a parent's words."""
    rows = sheets.get_sheet_data(title)
    if rows is None:
        raise SystemExit(f"Worksheet {title!r} not found.")
    return [
        r
        for r in rows
        if (r.get("original_transcript", "").strip() or r.get("transcript", "").strip())
        and r.get("call_status") not in SKIP_STATUSES
    ]


def reprocess(row, run_llm):
    """Re-run the classifier (and optionally the model) on one row."""
    original = row.get("original_transcript") or row.get("transcript") or ""
    # english_literal is new; older rows only have english_text
    literal = row.get("english_literal") or row.get("english_text") or ""
    language = row.get("language") or "en"
    keyword_reason, _, _ = classify(literal, original)
    out = {
        "time": row.get("time", ""),
        "roll": row.get("roll", ""),
        "language": language,
        "call_status": row.get("call_status", ""),
        "original_transcript": original,
        "english_literal": literal,
        "sheet_reason": row.get("reason", ""),
        "keyword_reason": keyword_reason,
        "llm_reason": "",
        "english_meaning": "",
        "key_phrase": "",
        "likely_misheard": "",
        "llm_confidence": "",
        "error": "",
    }
    if run_llm:
        try:
            meaning = understand.understand(original, language, literal)
            out.update(
                llm_reason=meaning["reason"],
                english_meaning=meaning["english_meaning"],
                key_phrase=meaning["key_phrase"],
                likely_misheard=understand.misheard_text(meaning["likely_misheard"]),
                llm_confidence=meaning["confidence"],
            )
        except Exception as error:
            out["error"] = str(error)
    return out


def main(argv=None, ask=input):
    """Re-run the classifiers on a worksheet and write a CSV."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("worksheet", help="worksheet title, e.g. 2026-12-22_CSE_Math_A")
    parser.add_argument("--run", action="store_true", help="really call Sarvam (default: dry run)")
    parser.add_argument("--yes", action="store_true", help="do not ask before using credits")
    parser.add_argument("--out", type=Path, help="CSV file to write")
    args = parser.parse_args(argv)

    rows = rows_to_process(args.worksheet)
    texts = [r.get("original_transcript") or r.get("transcript") for r in rows]
    cost = understand.estimate_cost_inr(texts)
    logger.info(f"{len(rows)} rows with a transcript in {args.worksheet}.")
    logger.info(
        f"Estimated cost of the understanding step ({understand.chat_model()}): about ₹{cost:.2f}"
    )

    run_llm = args.run
    if run_llm and not args.yes:
        if ask("Call Sarvam for these rows now? [y/N] ").strip().lower() != "y":
            logger.info("Cancelled; writing a dry-run CSV instead.")
            run_llm = False
    if not run_llm:
        logger.info("Dry run: only the keyword classifier is re-run (no Sarvam calls).")

    out_path = args.out or config.data_dir() / "experiments" / f"reprocess-{args.worksheet}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(reprocess(row, run_llm))
    logger.info(f"Wrote {out_path}")
    return out_path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
