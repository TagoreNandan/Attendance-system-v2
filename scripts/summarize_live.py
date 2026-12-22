"""Summarise live-call replies logged in data/experiments/results.jsonl.

Step 1 - make a template to fill in by hand:
    python scripts/summarize_live.py --make-template
    -> data/experiments/expected_reasons.csv (one line per live reply)

Step 2 - fill in expected_reason (and optionally reference_transcript), then:
    python scripts/summarize_live.py
    -> data/experiments/live_summary.md

Only lines with an expected_reason count towards accuracy and macro-F1.
"""

import argparse
import csv
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_metrics import fmt, mean, summary_table  # noqa: E402

from app import config  # noqa: E402

logger = logging.getLogger(__name__)

LIVE_SOURCES = ("twilio",)
TEMPLATE_COLUMNS = [
    "id",
    "timestamp",
    "roll",
    "expected_language",
    "detected_language",
    "original_text",
    "english_text",
    "predicted_reason",
    "expected_reason",
    "reference_transcript",
]


def read_log(path, sources):
    """Entries of the experiment log from the given sources."""
    entries = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                entry = json.loads(line)
                if entry.get("source") in sources:
                    entries.append(entry)
    return entries


def make_template(entries, path):
    """Write (or extend) the expected-reasons CSV to fill in by hand."""
    existing = read_expected(path) if path.exists() else {}
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=TEMPLATE_COLUMNS)
        writer.writeheader()
        for entry in entries:
            filled = existing.get(entry["id"], {})
            writer.writerow(
                {
                    **{c: entry.get(c, "") for c in TEMPLATE_COLUMNS},
                    # keep anything already filled in
                    "expected_reason": filled.get("expected_reason", ""),
                    "reference_transcript": filled.get("reference_transcript", ""),
                }
            )
    logger.info(
        f"Wrote {path} with {len(entries)} replies. Fill in expected_reason, then run without --make-template."
    )


def read_expected(path):
    """Read the filled-in expected-reasons CSV."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return {row["id"]: row for row in csv.DictReader(f)}


def summarise(entries, expected, out_path):
    """Write the Markdown summary of the live calls."""
    rows = []
    for entry in entries:
        labels = expected.get(entry["id"], {})
        rows.append(
            {
                "language": entry.get("expected_language") or entry.get("detected_language") or "?",
                "reference": (labels.get("reference_transcript") or "").strip(),
                "hypothesis": entry.get("original_text", ""),
                "expected_reason": (labels.get("expected_reason") or "").strip().upper(),
                "predicted_reason": entry.get("predicted_reason", ""),
                "total_ms": (entry.get("latencies") or {}).get("total"),
                "needs_review": entry.get("needs_review"),
            }
        )

    labelled = sum(1 for r in rows if r["expected_reason"])
    review_rate = mean(1 if r["needs_review"] else 0 for r in rows)
    lines = [
        "# Live call summary",
        "",
        f"- Date: {datetime.now():%Y-%m-%d %H:%M}",
        f"- Live replies: {len(rows)} (with expected_reason: {labelled})",
        f"- Marked needs_review: {fmt(review_rate, True)}",
        "",
        "WER/CER use reference_transcript where you filled it in.",
        "",
        "## By language",
        "",
        summary_table(rows, ["language"]),
        "",
    ]
    out_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info(f"Wrote {out_path}")


def main(argv=None):
    """Make the template or write the summary."""
    experiments = config.data_dir() / "experiments"
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--log", type=Path, default=experiments / "results.jsonl")
    parser.add_argument("--expected", type=Path, default=experiments / "expected_reasons.csv")
    parser.add_argument("--out", type=Path, default=experiments / "live_summary.md")
    parser.add_argument(
        "--make-template", action="store_true", help="write expected_reasons.csv to fill in"
    )
    args = parser.parse_args(argv)

    if not args.log.exists():
        raise SystemExit(f"No log yet at {args.log}. Place some calls first.")
    entries = read_log(args.log, LIVE_SOURCES)

    if args.make_template:
        args.expected.parent.mkdir(parents=True, exist_ok=True)
        make_template(entries, args.expected)
        return
    if not args.expected.exists():
        raise SystemExit(f"{args.expected} not found. Run with --make-template first.")
    summarise(entries, read_expected(args.expected), args.out)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
