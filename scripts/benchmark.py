"""Compare speech-to-text engines on a folder of recorded replies.

    python scripts/benchmark.py path/to/folder                 # uses Sarvam credits!
    python scripts/benchmark.py path/to/folder --phone-sim     # also test phone-quality audio
    python scripts/benchmark.py path/to/folder --dry-run       # offline, fake engines

The folder holds the audio files and labels.csv with the columns:
    file, language, reference_transcript, expected_reason, speaker_id

Writes results.csv and summary.md (WER, CER, reason accuracy, macro-F1,
latency per engine / audio condition / language). See docs/EXPERIMENT_GUIDE.md.
"""

import argparse
import csv
import importlib.util
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from eval_metrics import error_rates, summary_table  # noqa: E402

from app import config  # noqa: E402
from app.nlp.pipeline import process_reply  # noqa: E402
from app.services import audio  # noqa: E402

logger = logging.getLogger(__name__)

ALL_ENGINES = ("sarvam", "indicconformer")
LABEL_COLUMNS = ("file", "language", "reference_transcript", "expected_reason", "speaker_id")
RESULT_COLUMNS = [
    "file",
    "speaker_id",
    "language",
    "condition",
    "engine",
    "reference_transcript",
    "hypothesis",
    "detected_language",
    "english_text",
    "expected_reason",
    "predicted_reason",
    "reason_source",
    "keyword_reason",
    "llm_reason",
    "needs_review",
    "wer",
    "cer",
    "stt_ms",
    "translate_ms",
    "total_ms",
    "error",
]
INDICCONFORMER_MODEL = "ai4bharat/indic-conformer-600m-multilingual"


# ---------- engines ----------


def engine_available(name):
    """Returns (available, note)."""
    if name == "sarvam":
        if config.env("SARVAM_API_KEY"):
            return True, ""
        return False, "SARVAM_API_KEY not set"
    if name == "indicconformer":
        missing = [
            m for m in ("torch", "torchaudio", "transformers") if not importlib.util.find_spec(m)
        ]
        if not missing:
            return True, ""
        return False, f"skipped: install {', '.join(missing)} to run IndicConformer"
    return False, "unknown engine"


def run_sarvam(wav_path, language):
    """Run one file through the full Sarvam pipeline."""
    return process_reply(audio_path=wav_path, language=language, source="benchmark")


_indic_model = None


def run_indicconformer(wav_path, language):
    """AI4Bharat IndicConformer (needs a known language, not "auto")."""
    global _indic_model
    if language == "auto":
        raise RuntimeError("IndicConformer needs the language; it cannot auto-detect")
    import torch
    import torchaudio
    from transformers import AutoModel

    if _indic_model is None:
        _indic_model = AutoModel.from_pretrained(INDICCONFORMER_MODEL, trust_remote_code=True)
    started = time.perf_counter()
    wav, rate = torchaudio.load(str(wav_path))
    wav = torch.mean(wav, dim=0, keepdim=True)
    if rate != 16000:
        wav = torchaudio.functional.resample(wav, rate, 16000)
    text = _indic_model(wav, language, "ctc")
    stt_ms = round((time.perf_counter() - started) * 1000, 1)
    result = process_reply(text=text, language=language, source="benchmark")
    result["latencies_ms"]["stt"] = stt_ms
    result["latencies_ms"]["total"] += stt_ms
    return result


ENGINE_RUNNERS = {
    "sarvam": run_sarvam,
    "indicconformer": run_indicconformer,
}


# ---------- dry run: fake engines, no network, no ffmpeg ----------


class DryRun:
    """Fake engines so the whole script can be checked offline."""

    def __init__(self, labels):
        self.reference_by_wav = {}
        self.labels = labels

    def prepare_audio(self, source, wav_path, phone):
        """Convert to 16 kHz WAV, optionally with simulated phone audio."""
        label = self.labels[Path(source).name]
        transcript = label["reference_transcript"]
        if phone:
            transcript = " ".join(transcript.split()[:-1])  # phone audio "loses" a word
        self.reference_by_wav[str(wav_path)] = (transcript, label["language"])
        return wav_path

    def fake_stt(self, wav_path, language="unknown"):
        """Return the reference transcript as if it were recognised."""
        transcript, true_language = self.reference_by_wav[str(wav_path)]
        return {
            "transcript": transcript,
            "language_code": f"{true_language}-IN",
            "language_probability": 0.9,
        }

    def patches(self):
        """Mocks that replace the network calls during a dry run."""
        return [
            patch("app.services.sarvam.speech_to_text", side_effect=self.fake_stt),
            patch("app.services.sarvam.translate_to_english", side_effect=lambda text, lang: text),
            # No chat model offline: the keyword classifier is used
            patch("app.nlp.understand.understand", side_effect=RuntimeError("dry run")),
        ]


# ---------- main ----------


def read_labels(path):
    """Read labels.csv into {file name: label row}."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [c for c in LABEL_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise SystemExit(f"labels.csv is missing columns: {', '.join(missing)}")
        return {
            row["file"].strip(): {k: (row[k] or "").strip() for k in LABEL_COLUMNS}
            for row in reader
        }


def prepare_audio(source, wav_path, phone):
    """Convert to 16 kHz WAV, optionally with simulated phone audio."""
    audio.to_wav_16k(source, wav_path)
    if phone:
        audio.simulate_phone(wav_path, wav_path)
    return wav_path


def parse_args(argv=None):
    """Command-line options."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("folder", type=Path, help="folder with audio files and labels.csv")
    parser.add_argument("--labels", type=Path, help="labels file (default: FOLDER/labels.csv)")
    parser.add_argument(
        "--engines",
        default=",".join(ALL_ENGINES),
        help="comma separated: " + ", ".join(ALL_ENGINES),
    )
    parser.add_argument(
        "--phone-sim", action="store_true", help="also run every file with simulated phone audio"
    )
    parser.add_argument(
        "--auto-language", action="store_true", help="do not tell engines the language"
    )
    parser.add_argument(
        "--out", type=Path, help="output folder (default: data/experiments/benchmark-<time>)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="fake engines; works offline, uses no credits"
    )
    parser.add_argument("--yes", action="store_true", help="do not ask before using Sarvam credits")
    return parser.parse_args(argv)


def main(argv=None):
    """Run the benchmark and write results.csv and summary.md."""
    args = parse_args(argv)
    labels = read_labels(args.labels or args.folder / "labels.csv")
    out_dir = (
        args.out or config.data_dir() / "experiments" / f"benchmark-{datetime.now():%Y%m%d-%H%M%S}"
    )
    work_dir = out_dir / "audio"
    work_dir.mkdir(parents=True, exist_ok=True)

    requested = [e.strip() for e in args.engines.split(",") if e.strip()]
    engines, notes = [], []
    for name in requested:
        available, note = (
            (True, "") if args.dry_run and name != "indicconformer" else engine_available(name)
        )
        if args.dry_run and name == "indicconformer":
            available, note = False, "skipped in --dry-run"
        if available:
            engines.append(name)
        else:
            notes.append(f"- **{name}**: {note}")
    if not engines:
        raise SystemExit("No engine available. " + " ".join(notes))

    conditions = ["clean", "phone"] if args.phone_sim else ["clean"]
    dry = DryRun(labels) if args.dry_run else None

    if (
        not args.dry_run
        and not args.yes
        and ("sarvam" in engines or any(label["language"] != "en" for label in labels.values()))
    ):
        minutes = len(labels) * len(conditions) * 10 / 60  # rough: ~10 s per reply
        answer = input(
            f"This uses Sarvam credits (about {minutes:.1f} minutes of audio plus translations "
            f"and the understanding step). Continue? [y/N] "
        )
        if answer.strip().lower() != "y":
            raise SystemExit("Cancelled.")

    active_patches = dry.patches() if dry else []
    for p in active_patches:
        p.start()
    try:
        rows = run_all(args, labels, engines, conditions, work_dir, dry)
    finally:
        for p in active_patches:
            p.stop()

    write_outputs(out_dir, rows, notes, args)
    logger.info(f"Wrote {out_dir / 'results.csv'} and {out_dir / 'summary.md'}")
    return out_dir


def run_all(args, labels, engines, conditions, work_dir, dry):
    """Run every file through every engine and audio condition."""
    rows = []
    for file_name, label in labels.items():
        source = args.folder / file_name
        if not dry and not source.exists():
            logger.info(f"Missing audio file, skipped: {file_name}")
            continue
        language = "auto" if args.auto_language else label["language"]

        for condition in conditions:
            wav_path = work_dir / f"{Path(file_name).stem}_{condition}.wav"
            try:
                if dry:
                    dry.prepare_audio(source, wav_path, condition == "phone")
                else:
                    prepare_audio(source, wav_path, condition == "phone")
            except audio.AudioError as error:
                logger.info(f"{file_name}: {error}")
                continue

            for engine in engines:
                logger.info(f"{file_name} [{condition}] {engine} ...")
                try:
                    result = ENGINE_RUNNERS[engine](wav_path, language)
                except Exception as error:  # one bad file must not stop the run
                    result = {
                        "original_text": "",
                        "english_text": "",
                        "language": "",
                        "reason": "",
                        "needs_review": True,
                        "latencies_ms": {},
                        "error": str(error),
                    }
                wer, cer = error_rates([label["reference_transcript"]], [result["original_text"]])
                latencies = result.get("latencies_ms") or {}
                rows.append(
                    {
                        "file": file_name,
                        "speaker_id": label["speaker_id"],
                        "language": label["language"],
                        "condition": condition,
                        "engine": engine,
                        "reference_transcript": label["reference_transcript"],
                        "hypothesis": result["original_text"],
                        "detected_language": result["language"],
                        "english_text": result["english_text"],
                        "expected_reason": label["expected_reason"].upper(),
                        "predicted_reason": result["reason"],
                        "needs_review": result["needs_review"],
                        "reason_source": result.get("reason_source", ""),
                        "keyword_reason": result.get("keyword_reason", ""),
                        "llm_reason": result.get("llm_reason", ""),
                        "wer": "" if wer is None else round(wer, 4),
                        "cer": "" if cer is None else round(cer, 4),
                        "stt_ms": latencies.get("stt", ""),
                        "translate_ms": latencies.get("translate", ""),
                        "total_ms": latencies.get("total", ""),
                        "error": result.get("error") or "",
                    }
                )
    return rows


def write_outputs(out_dir, rows, notes, args):
    """Write results.csv and summary.md."""
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=RESULT_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    table_rows = [
        dict(r, reference=r["reference_transcript"], hypothesis=r["hypothesis"]) for r in rows
    ]
    lines = [
        "# Speech-to-text benchmark",
        "",
        f"- Date: {datetime.now():%Y-%m-%d %H:%M}",
        f"- Audio folder: `{args.folder.name}`",
        f"- Files: {len({r['file'] for r in rows})}, results: {len(rows)}",
        f"- Language given to engines: {'no (auto-detect)' if args.auto_language else 'yes'}",
        f"- Dry run (fake engines): {'yes' if args.dry_run else 'no'}",
        "",
        "WER/CER are corpus-level after lower-casing and removing punctuation (including । and ॥).",
        "Macro-F1 averages F1 over the reasons present in labels.csv.",
        "",
        "## By engine, audio condition and language",
        "",
        summary_table(table_rows, ["engine", "condition", "language"]),
        "",
        "## By engine and audio condition (all languages)",
        "",
        summary_table(table_rows, ["engine", "condition"]),
        "",
    ]
    errors = [r for r in rows if r["error"]]
    if errors:
        lines += (
            ["## Errors", ""]
            + [f"- {r['file']} / {r['engine']} / {r['condition']}: {r['error']}" for r in errors]
            + [""]
        )
    if notes:
        lines += ["## Engines not run", ""] + notes + [""]
    (out_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
