"""Understanding step (Sarvam chat model), PARENT_UNAWARE, new sheet columns,
experiment log and scripts/reprocess_rows.py. All Sarvam calls are mocked."""

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from fastapi.testclient import TestClient

from app.main import app
from app.nlp import understand
from app.nlp.classifier import classify
from app.nlp.pipeline import process_reply
from app.services import experiment_log, sheets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import reprocess_rows  # noqa: E402

client = TestClient(app)
COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}

# The live Telugu reply (shortened): misheard English words and slang
TELUGU_REPLY = (
    "మా అబ్బాయి కాలేజీకి వెళ్ళాడు అనుకున్నాను, నాకు తెలీదు. బయట తిరుగుతున్నాడేమో. "
    "క్వాలిటీస్ కి షెడ్యూలర్ గా వెళ్ళమని చెప్తాను, అపెండెన్స్మెంట్ తక్కువ అవుతుంది, "
    "బంక కొట్టొద్దు అని చెప్తాను"
)
TELUGU_LITERAL = (
    "I thought my boy went to college, I don't know. I am wandering outside. "
    "I will tell him to go to qualities as a scheduler, appendancement will be less, "
    "I will say don't hit the gum"
)
TELUGU_MEANING = {
    "english_meaning": "The parent did not know their son skipped college; he is probably roaming outside. "
    "They will tell him to attend classes regularly and not bunk, as his attendance is low.",
    "reason": "PARENT_UNAWARE",
    "key_phrase": "కాలేజీకి వెళ్ళాడు అనుకున్నాను, నాకు తెలీదు",
    "likely_misheard": [
        {"heard": "క్వాలిటీస్", "probably": "classes"},
        {"heard": "షెడ్యూలర్", "probably": "regular"},
        {"heard": "అపెండెన్స్మెంట్", "probably": "attendance"},
    ],
    "confidence": 0.9,
}


def chat_response(content, status=200, usage=None):
    response = MagicMock(status_code=status, text="error body")
    response.json.return_value = {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": usage or {"prompt_tokens": 600, "completion_tokens": 150, "total_tokens": 750},
    }
    return response


class TestUnderstandClient(unittest.TestCase):

    def test_valid_json(self):
        with patch(
            "app.nlp.understand.requests.post",
            return_value=chat_response(json.dumps(TELUGU_MEANING)),
        ) as post:
            result = understand.understand(TELUGU_REPLY, "te", TELUGU_LITERAL)

        self.assertEqual(result["reason"], "PARENT_UNAWARE")
        self.assertEqual(result["confidence"], 0.9)
        self.assertEqual(len(result["likely_misheard"]), 3)
        self.assertAlmostEqual(result["cost_inr"], (600 * 10 + 150 * 25) / 1_000_000)

        url, kwargs = post.call_args[0][0], post.call_args[1]
        self.assertEqual(url, understand.CHAT_URL)
        self.assertEqual(kwargs["headers"], {"api-subscription-key": "test-sarvam-key"})
        body = kwargs["json"]
        self.assertEqual(body["model"], "sarvam-105b")
        self.assertEqual(body["temperature"], 0)
        self.assertIsNone(body["reasoning_effort"])
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertIn("Language: Telugu", body["messages"][1]["content"])
        self.assertIn(TELUGU_REPLY, body["messages"][1]["content"])
        self.assertIn("PARENT_UNAWARE", body["messages"][0]["content"])
        self.assertIn("timeout", kwargs)

    def test_model_from_config(self):
        with (
            patch.dict("os.environ", {"SARVAM_CHAT_MODEL": "sarvam-105b-conversations"}),
            patch(
                "app.nlp.understand.requests.post",
                return_value=chat_response(json.dumps(TELUGU_MEANING)),
            ) as post,
        ):
            understand.understand("he has fever", "en")
        self.assertEqual(post.call_args[1]["json"]["model"], "sarvam-105b-conversations")

    def test_json_inside_code_fence(self):
        content = "```json\n" + json.dumps(TELUGU_MEANING) + "\n```"
        with patch("app.nlp.understand.requests.post", return_value=chat_response(content)):
            self.assertEqual(understand.understand(TELUGU_REPLY, "te")["reason"], "PARENT_UNAWARE")

    def test_invalid_replies_raise(self):
        bad_replies = [
            "Sorry, I cannot help.",
            "{not json}",
            json.dumps(dict(TELUGU_MEANING, reason="HOLIDAY")),
            json.dumps(dict(TELUGU_MEANING, confidence=1.7)),
            json.dumps(dict(TELUGU_MEANING, confidence="high")),
            json.dumps(dict(TELUGU_MEANING, english_meaning="")),
            json.dumps(["a list"]),
        ]
        for content in bad_replies:
            with patch("app.nlp.understand.requests.post", return_value=chat_response(content)):
                with self.assertRaises(understand.UnderstandError, msg=content):
                    understand.understand("he has fever", "en")

    def test_http_errors_and_timeout_raise(self):
        with patch("app.nlp.understand.requests.post", return_value=chat_response("", status=402)):
            with self.assertRaises(understand.UnderstandError) as ctx:
                understand.understand("he has fever", "en")
        self.assertIn("no credits", str(ctx.exception))
        with patch("app.nlp.understand.requests.post", side_effect=requests.Timeout()):
            with self.assertRaises(understand.UnderstandError):
                understand.understand("he has fever", "en")

    def test_misheard_never_touches_numbers_or_units(self):
        meaning = dict(
            TELUGU_MEANING,
            likely_misheard=[
                {"heard": "101 degrees Celsius", "probably": "101 degrees Fahrenheit"},
                {"heard": "Celsius", "probably": "Fahrenheit"},
                {"heard": "102", "probably": "103"},
                {"heard": "fever", "probably": "Fever"},  # no real change
                {"heard": "క్వాలిటీస్", "probably": "classes"},
            ],
        )
        result = understand.validate(meaning)
        self.assertEqual(
            result["likely_misheard"], [{"heard": "క్వాలిటీస్", "probably": "classes"}]
        )

    def test_misheard_at_most_three(self):
        items = [{"heard": f"word{c}", "probably": f"other{c}"} for c in "abcde"]
        self.assertEqual(
            len(
                understand.validate(dict(TELUGU_MEANING, likely_misheard=items))["likely_misheard"]
            ),
            3,
        )

    def test_celsius_reply_is_not_listed_as_misheard(self):
        # The model wrongly "corrects" the temperature; it must not reach the sheet
        meaning = dict(
            TELUGU_MEANING,
            reason="SICK",
            confidence=0.9,
            english_meaning="The parent says their child has a fever of 101 degrees Celsius.",
            likely_misheard=[
                {"heard": "101 degrees Celsius", "probably": "101 degrees Fahrenheit"}
            ],
        )
        with (
            patch.dict("os.environ", {"UNDERSTANDING_ENABLED": "true"}),
            patch(
                "app.nlp.understand.requests.post", return_value=chat_response(json.dumps(meaning))
            ),
        ):
            result = process_reply(
                text="He has fever, 101 degrees Celsius", language="en", source="twilio"
            )
        self.assertEqual(result["reason"], "SICK")
        self.assertEqual(result["likely_misheard"], [])
        self.assertEqual(understand.misheard_text(result["likely_misheard"]), "")

    def test_misheard_text_and_cost_estimate(self):
        self.assertEqual(
            understand.misheard_text(TELUGU_MEANING["likely_misheard"][:2]),
            "క్వాలిటీస్→classes; షెడ్యూలర్→regular",
        )
        self.assertEqual(understand.misheard_text([]), "")
        self.assertLess(understand.estimate_cost_inr([TELUGU_REPLY]), 0.05)


class PipelineTest(unittest.TestCase):

    def setUp(self):
        env = patch.dict("os.environ", {"UNDERSTANDING_ENABLED": "true"})
        env.start()
        self.addCleanup(env.stop)


class TestPipelineWithUnderstanding(PipelineTest):

    def test_telugu_example_becomes_parent_unaware(self):
        with (
            patch("app.services.sarvam.translate_to_english", return_value=TELUGU_LITERAL),
            patch(
                "app.nlp.understand.requests.post",
                return_value=chat_response(json.dumps(TELUGU_MEANING)),
            ),
        ):
            result = process_reply(text=TELUGU_REPLY, language="te", source="twilio")

        self.assertEqual(result["reason"], "PARENT_UNAWARE")
        self.assertEqual(result["reason_source"], "both")  # keywords and model agree
        self.assertTrue(result["needs_review"])
        self.assertIn("did not know", result["english_meaning"])
        self.assertIn("he is", result["english_meaning"])  # pronoun fixed
        self.assertNotIn("I am wandering", result["english_meaning"])
        self.assertEqual(result["english_text"], result["english_meaning"])
        self.assertEqual(result["english_literal"], TELUGU_LITERAL)
        self.assertEqual(result["keyword_reason"], "PARENT_UNAWARE")  # "తెలీదు" in the keyword list
        self.assertEqual(result["llm_reason"], "PARENT_UNAWARE")

    def test_invalid_json_falls_back_to_keywords(self):
        with patch(
            "app.nlp.understand.requests.post", return_value=chat_response("not json at all")
        ):
            result = process_reply(text="My son has high fever", language="en", source="twilio")
        self.assertEqual(result["reason"], "SICK")
        self.assertEqual(result["reason_source"], "keywords")
        self.assertEqual(result["english_meaning"], "")
        self.assertEqual(result["english_text"], "My son has high fever")
        self.assertIn("JSON", result["llm_error"])

    def test_timeout_falls_back_to_keywords(self):
        with (
            patch(
                "app.services.sarvam.translate_to_english", return_value="We went to our village"
            ),
            patch("app.nlp.understand.requests.post", side_effect=requests.Timeout()),
        ):
            result = process_reply(text="మేము ఊరికి వెళ్ళాము", language="te", source="twilio")
        self.assertEqual(result["reason"], "TRAVEL")
        self.assertEqual(result["reason_source"], "keywords")
        self.assertEqual(result["english_text"], "We went to our village")
        self.assertIsNotNone(result["llm_error"])

    def test_english_rambling_reply_also_understood(self):
        meaning = dict(
            TELUGU_MEANING,
            english_meaning="The child is unwell with a fever and will come tomorrow.",
            reason="SICK",
            likely_misheard=[],
            confidence=0.95,
        )
        rambling = (
            "yes yes hello actually what happened is yesterday night he was not feeling, uh, so"
        )
        with (
            patch(
                "app.nlp.understand.requests.post", return_value=chat_response(json.dumps(meaning))
            ) as post,
            patch("app.services.sarvam.translate_to_english") as translate,
        ):
            result = process_reply(text=rambling, language="en", source="twilio")
        post.assert_called_once()
        translate.assert_not_called()
        self.assertEqual(result["reason"], "SICK")
        # The keyword list finds nothing in this rambling reply; the model does
        self.assertEqual(result["keyword_reason"], "OTHER")
        self.assertFalse(result["needs_review"])

    def test_low_model_confidence_needs_review(self):
        meaning = dict(TELUGU_MEANING, reason="SICK", confidence=0.4)
        with patch(
            "app.nlp.understand.requests.post", return_value=chat_response(json.dumps(meaning))
        ):
            result = process_reply(text="he has fever today", language="en", source="twilio")
        self.assertEqual(result["reason"], "SICK")
        self.assertTrue(result["needs_review"])

    def test_disabled_makes_no_chat_call(self):
        with (
            patch.dict("os.environ", {"UNDERSTANDING_ENABLED": "false"}),
            patch("app.nlp.understand.requests.post") as post,
        ):
            result = process_reply(text="he has fever today", language="en", source="twilio")
        post.assert_not_called()
        self.assertEqual(result["reason_source"], "keywords")


class TestParentUnawareKeywords(unittest.TestCase):

    def test_all_three_languages(self):
        for english, original in (
            ("I don't know, I thought he went to college", None),
            ("", "నాకు తెలీదు, కాలేజీకి వెళ్ళాడు అనుకున్నాను"),
            ("", "మాకు తెలియదు అండి"),
            ("", "मुझे पता नहीं, वो कॉलेज गया था"),
            ("mujhe pata nahi tha", None),
        ):
            reason, matched, needs_review = classify(english, original)
            self.assertEqual(reason, "PARENT_UNAWARE", english or original)
            self.assertTrue(needs_review)
            self.assertTrue(matched)

    def test_general_phrase_does_not_override_absence_reason(self):
        self.assertEqual(classify("He has fever, I don't know when he'll be back")[0], "SICK")
        self.assertEqual(
            classify("We went to the village, I don't know when we will return")[0], "TRAVEL"
        )
        self.assertEqual(classify("", "వాడికి జ్వరం, ఎప్పుడు వస్తాడో తెలీదు")[0], "SICK")
        self.assertEqual(classify("", "घर में शादी है, पता नहीं कब लौटेगा")[0], "FUNCTION")

    def test_general_phrase_beats_busy_and_callback(self):
        self.assertEqual(classify("I don't know, I am busy now")[0], "PARENT_UNAWARE")

    def test_specific_phrase_wins(self):
        self.assertEqual(
            classify("I don't know where he goes instead of college")[0], "PARENT_UNAWARE"
        )
        self.assertEqual(
            classify("I thought he went to college, maybe he has fever")[0], "PARENT_UNAWARE"
        )
        self.assertEqual(
            classify("", "జ్వరం అన్నాడు, కానీ ఎక్కడ తిరుగుతున్నాడో తెలీదు")[0], "PARENT_UNAWARE"
        )
        self.assertEqual(classify("", "बुखार था, पर कहाँ गया पता नहीं")[0], "PARENT_UNAWARE")
        self.assertEqual(classify("wo to college gaya tha, shaadi mein nahi")[0], "PARENT_UNAWARE")

    def test_other_replies_unchanged(self):
        self.assertEqual(classify("He has fever")[0], "SICK")
        self.assertEqual(classify("I will send him tomorrow")[0], "OTHER")


class TestSheetAndLog(PipelineTest):

    def test_row_and_experiment_log_have_both_results(self):
        sheets._worksheet_cache.clear()
        sheet = MagicMock()
        with (
            patch("app.services.sheets.create_daily_sheet", return_value=sheet),
            patch("app.services.sarvam.translate_to_english", return_value=TELUGU_LITERAL),
            patch(
                "app.nlp.understand.requests.post",
                return_value=chat_response(json.dumps(TELUGU_MEANING)),
            ),
        ):
            client.post(
                "/gather-action?roll=00E00A0517&subject=Math&section=A&department=CSE&lang=te",
                data={"CallSid": "CA_UND_1", "SpeechResult": TELUGU_REPLY, "Confidence": "0.9"},
            )

        row = sheet.append_row.call_args[0][0]
        self.assertEqual(len(row), len(sheets.WORKSHEET_HEADERS))
        self.assertEqual(
            sheets.WORKSHEET_HEADERS[-8:-3],
            [
                "english_literal",
                "english_meaning",
                "reason_source",
                "key_phrase",
                "likely_misheard",
            ],
        )
        self.assertEqual(row[COLUMN["reason"]], "PARENT_UNAWARE")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")
        self.assertEqual(row[COLUMN["english_literal"]], TELUGU_LITERAL)
        self.assertEqual(row[COLUMN["english_meaning"]], TELUGU_MEANING["english_meaning"])
        self.assertEqual(row[COLUMN["english_text"]], TELUGU_MEANING["english_meaning"])
        self.assertEqual(row[COLUMN["reason_source"]], "both")
        self.assertIn("క్వాలిటీస్→classes", row[COLUMN["likely_misheard"]])
        self.assertEqual(row[COLUMN["key_phrase"]], TELUGU_MEANING["key_phrase"])

        lines = experiment_log.results_file().read_text(encoding="utf-8").splitlines()
        record = next(json.loads(line) for line in lines if json.loads(line)["id"] == "CA_UND_1")
        self.assertEqual(record["keyword_reason"], "PARENT_UNAWARE")
        self.assertEqual(record["llm_reason"], "PARENT_UNAWARE")
        self.assertEqual(record["reason_source"], "both")
        self.assertEqual(record["english_literal"], TELUGU_LITERAL)
        self.assertGreater(record["llm_cost_inr"], 0)

    def test_header_upgrade_from_previous_layout(self):
        sheets._worksheet_cache.clear()
        ws = MagicMock(col_count=15)
        ws.row_values.return_value = sheets.WORKSHEET_HEADERS[:15]  # the layout before this step
        spreadsheet = MagicMock()
        spreadsheet.worksheet.return_value = ws
        with patch("app.services.sheets._attendance_spreadsheet", return_value=spreadsheet):
            sheets.create_daily_sheet("prev_layout")
        ws.add_cols.assert_called_once_with(len(sheets.WORKSHEET_HEADERS) - 15)
        ws.update.assert_called_once_with([sheets.WORKSHEET_HEADERS], "A1")

    def test_translate_uses_colloquial_mode(self):
        from app.services import sarvam

        response = MagicMock(status_code=200)
        response.json.return_value = {"translated_text": "x"}
        with patch("app.services.sarvam.requests.post", return_value=response) as post:
            sarvam.translate_to_english("నాకు తెలీదు", "te")
        self.assertEqual(post.call_args[1]["json"]["mode"], "modern-colloquial")


class TestDashboard(unittest.TestCase):

    def test_meaning_literal_and_unaware_colour(self):
        root = Path(__file__).resolve().parent.parent / "frontend"
        script = (root / "script.js").read_text(encoding="utf-8")
        style = (root / "style.css").read_text(encoding="utf-8")
        self.assertIn("row.english_meaning ||", script)
        self.assertIn("Literal translation:", script)
        self.assertIn('"status-text unaware"', script)
        self.assertIn(".unaware {", style)

    def test_misheard_is_inside_the_collapsed_literal_section(self):
        script = (Path(__file__).resolve().parent.parent / "frontend" / "script.js").read_text(
            encoding="utf-8"
        )
        cell = script[script.index("function addEnglishCell") : script.index("function detailLine")]
        # Added to the <details> element, not to the cell itself
        self.assertIn("details.appendChild(detailLine(`Misheard: ${misheard}`))", cell)
        self.assertNotIn("td.appendChild(misheard", cell)
        self.assertNotIn("muted", cell)  # same text style as the row
        self.assertIn('createElement("small")', script[script.index("function detailLine") :])


class TestReprocessRows(unittest.TestCase):

    ROWS = [
        {
            "time": "10:00:00",
            "roll": "R1",
            "language": "te",
            "call_status": "completed",
            "original_transcript": TELUGU_REPLY,
            "english_text": TELUGU_LITERAL,
            "reason": "OTHER",
        },
        {
            "time": "10:05:00",
            "roll": "R2",
            "language": "en",
            "call_status": "no-answer",
            "original_transcript": "",
            "reason": "NO_RESPONSE",
        },
        {
            "time": "10:06:00",
            "roll": "R3",
            "language": "en",
            "call_status": "completed",
            "original_transcript": "He has fever",
            "reason": "SICK",
        },
    ]

    def run_script(self, args, answer="y"):
        out = Path(tempfile.mkdtemp()) / "out.csv"
        with patch("reprocess_rows.sheets.get_sheet_data", return_value=self.ROWS):
            reprocess_rows.main([*args, "--out", str(out)], ask=lambda prompt: answer)
        with open(out, encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def test_dry_run_makes_no_sarvam_calls(self):
        with patch("app.nlp.understand.understand") as llm:
            rows = self.run_script(["2026-12-22_CSE_Math_A"])
        llm.assert_not_called()
        self.assertEqual([r["roll"] for r in rows], ["R1", "R3"])  # no-answer row skipped
        self.assertEqual(rows[0]["keyword_reason"], "PARENT_UNAWARE")
        self.assertEqual(rows[0]["llm_reason"], "")

    def test_run_asks_then_calls_and_writes_csv(self):
        meaning = dict(TELUGU_MEANING, cost_inr=0.01)
        with patch("app.nlp.understand.understand", return_value=meaning) as llm:
            rows = self.run_script(["2026-12-22_CSE_Math_A", "--run"], answer="y")
        self.assertEqual(llm.call_count, 2)
        self.assertEqual(rows[0]["llm_reason"], "PARENT_UNAWARE")
        self.assertIn("క్వాలిటీస్→classes", rows[0]["likely_misheard"])

    def test_run_cancelled(self):
        with patch("app.nlp.understand.understand") as llm:
            self.run_script(["2026-12-22_CSE_Math_A", "--run"], answer="n")
        llm.assert_not_called()

    def test_sheet_is_never_written(self):
        with (
            patch("app.nlp.understand.understand", return_value=dict(TELUGU_MEANING)),
            patch("app.services.sheets.append_row") as append,
        ):
            self.run_script(["2026-12-22_CSE_Math_A", "--run", "--yes"])
        append.assert_not_called()


if __name__ == "__main__":
    unittest.main()
