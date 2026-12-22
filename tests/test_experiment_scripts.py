"""Experiment logging, metrics and the two scripts (offline, no credits)."""

import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import benchmark  # noqa: E402
import summarize_live  # noqa: E402
from eval_metrics import accuracy, error_rates, macro_f1, normalise_text  # noqa: E402

from app.main import app  # noqa: E402
from app.services import experiment_log, sheets  # noqa: E402

LABELS = [
    {
        "file": "te_01.webm",
        "language": "te",
        "reference_transcript": "మా అబ్బాయికి జ్వరం వచ్చింది",
        "expected_reason": "SICK",
        "speaker_id": "S1",
    },
    {
        "file": "hi_01.webm",
        "language": "hi",
        "reference_transcript": "घर में शादी है।",
        "expected_reason": "FUNCTION",
        "speaker_id": "S2",
    },
    {
        "file": "en_01.webm",
        "language": "en",
        "reference_transcript": "We went to our village.",
        "expected_reason": "TRAVEL",
        "speaker_id": "S3",
    },
]


class TestMetrics(unittest.TestCase):

    def test_normalise_removes_punctuation_and_danda(self):
        self.assertEqual(normalise_text("घर में शादी है।"), "घर में शादी है")
        self.assertEqual(normalise_text("Hello,  World!"), "hello world")
        self.assertEqual(normalise_text("జ్వరం."), "జ్వరం")  # vowel signs kept

    def test_error_rates(self):
        wer, cer = error_rates(["a b c d"], ["a b c d"])
        self.assertEqual((wer, cer), (0.0, 0.0))
        wer, _ = error_rates(["a b c d"], ["a b c"])
        self.assertAlmostEqual(wer, 0.25)
        self.assertEqual(error_rates([""], ["x"]), (None, None))

    def test_accuracy_and_macro_f1(self):
        expected = ["SICK", "SICK", "TRAVEL", ""]
        predicted = ["SICK", "OTHER", "TRAVEL", "SICK"]
        self.assertAlmostEqual(accuracy(expected, predicted), 2 / 3)
        # SICK: p=1 r=.5 f1=.667 ; TRAVEL: f1=1 -> mean .833
        self.assertAlmostEqual(macro_f1(expected, predicted), (2 / 3 + 1) / 2)


class TestBenchmarkDryRun(unittest.TestCase):

    def test_dry_run_offline(self):
        folder = Path(tempfile.mkdtemp())
        with open(folder / "labels.csv", "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(LABELS[0]))
            writer.writeheader()
            writer.writerows(LABELS)
        out = folder / "out"

        benchmark.main([str(folder), "--dry-run", "--phone-sim", "--out", str(out)])

        with open(out / "results.csv", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        # 3 files x 2 conditions x 1 engine (indicconformer skipped)
        self.assertEqual(len(rows), 6)
        clean_sarvam = [r for r in rows if r["engine"] == "sarvam" and r["condition"] == "clean"]
        self.assertTrue(all(float(r["wer"]) == 0 for r in clean_sarvam))
        self.assertEqual(
            {r["predicted_reason"] for r in clean_sarvam}, {"SICK", "FUNCTION", "TRAVEL"}
        )

        summary = (out / "summary.md").read_text(encoding="utf-8")
        self.assertIn("| sarvam | clean | te |", summary)
        self.assertIn("indicconformer", summary)  # listed as not run


class TestLiveLogging(unittest.TestCase):

    @patch("app.services.sheets.create_daily_sheet", return_value=MagicMock())
    def test_live_reply_is_logged_and_summarised(self, _sheet):
        sheets._worksheet_cache.clear()
        TestClient(app).post(
            "/gather-action?roll=401&subject=Math&section=A&department=CSE",
            data={
                "CallSid": "CA_LOG_1",
                "SpeechResult": "There is a wedding at home",
                "Confidence": "0.8",
            },
        )
        entries = summarize_live.read_log(experiment_log.results_file(), ("twilio",))
        entry = next(e for e in entries if e["id"] == "CA_LOG_1")
        self.assertEqual(entry["predicted_reason"], "FUNCTION")
        self.assertEqual(entry["confidence"], "0.8")
        self.assertEqual(entry["roll"], "401")
        self.assertIn("total", entry["latencies"])

        folder = Path(tempfile.mkdtemp())
        expected = folder / "expected_reasons.csv"
        summarize_live.main(["--make-template", "--expected", str(expected)])
        with open(expected, encoding="utf-8") as f:
            template = list(csv.DictReader(f))
        for row in template:
            row["expected_reason"] = "FUNCTION" if row["id"] == "CA_LOG_1" else ""
        with open(expected, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=summarize_live.TEMPLATE_COLUMNS)
            writer.writeheader()
            writer.writerows(template)

        out = folder / "live_summary.md"
        summarize_live.main(["--expected", str(expected), "--out", str(out)])
        text = out.read_text(encoding="utf-8")
        self.assertIn("with expected_reason: 1", text)
        self.assertIn("100.0%", text)


if __name__ == "__main__":
    unittest.main()
