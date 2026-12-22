"""The live English call flow (/twiml-gather -> /gather-action)."""

import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.services import sheets, store

client = TestClient(app)

COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}


class TestGatherIntegration(unittest.TestCase):

    def setUp(self):
        sheets._worksheet_cache.clear()

    @patch("app.services.sheets.create_daily_sheet")
    def test_gather_action_valid_speech_result(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload = {
            "CallSid": "CA_GATHER_1",
            "SpeechResult": "My child is sick with a high fever",
            "Confidence": "0.95",
        }

        response = client.post(
            "/gather-action?roll=101&subject=Math&section=A&department=CSE&date=2026-03-02",
            data=payload,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("<Hangup", response.text)

        saved = store.get_call("CA_GATHER_1")
        self.assertEqual(saved["status"], "Completed")
        self.assertEqual(saved["reason"], "SICK")
        self.assertEqual(saved["original_text"], "My child is sick with a high fever")

        mock_create_sheet.assert_called_once_with("2026-03-02_CSE_Math_A")
        row = mock_sheet.append_row.call_args[0][0]
        # The original six columns are unchanged
        self.assertEqual(
            row[:6], ["101", "Math", "A", "CSE", "SICK", "My child is sick with a high fever"]
        )
        self.assertEqual(row[COLUMN["call_sid"]], "CA_GATHER_1")
        self.assertEqual(row[COLUMN["confidence"]], "0.95")
        self.assertEqual(row[COLUMN["source"]], "twilio")
        self.assertEqual(row[COLUMN["needs_review"]], "FALSE")

    @patch("app.services.sheets.create_daily_sheet")
    def test_gather_action_empty_speech_result_no_sheet_write(self, mock_create_sheet):
        payload = {"CallSid": "CA_GATHER_EMPTY", "SpeechResult": "   ", "Confidence": "0.0"}

        response = client.post(
            "/gather-action?roll=102&subject=Physics&section=B&department=CSE", data=payload
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("<Hangup", response.text)
        self.assertIsNone(store.get_call("CA_GATHER_EMPTY"))
        mock_create_sheet.assert_not_called()

    @patch("app.services.sheets.create_daily_sheet")
    def test_gather_action_duplicate_callback_single_sheet_append(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload = {
            "CallSid": "CA_GATHER_DUP",
            "SpeechResult": "We are traveling to Jammu Kashmir",
            "Confidence": "0.98",
        }

        res1 = client.post(
            "/gather-action?roll=103&subject=Chemistry&section=A&department=CSE", data=payload
        )
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(mock_sheet.append_row.call_count, 1)

        res2 = client.post(
            "/gather-action?roll=103&subject=Chemistry&section=A&department=CSE", data=payload
        )
        self.assertEqual(res2.status_code, 200)
        self.assertIn("<Hangup", res2.text)

        # Sheet append MUST still be exactly 1
        self.assertEqual(mock_sheet.append_row.call_count, 1)

    def test_twiml_gather_english(self):
        # English: Twilio's default model and language; 4 s of silence ends the answer
        res = client.get(
            "/twiml-gather?roll=105&subject=English&section=A&department=CSE&date=2026-03-02&lang=en"
        )
        self.assertEqual(res.status_code, 200)
        self.assertIn("<Gather", res.text)
        self.assertIn('input="speech"', res.text)
        gather = res.text[
            res.text.index("<Gather") : res.text.index(">", res.text.index("<Gather"))
        ]
        self.assertNotIn("language=", gather)
        self.assertIn('speechTimeout="4"', res.text)
        self.assertIn('timeout="6"', res.text)
        self.assertIn('actionOnEmptyResult="true"', res.text)
        self.assertNotIn("speechModel=", res.text)
        self.assertIn("https://example.test/gather-action?", res.text)
        self.assertIn("date=2026-03-02", res.text)
        self.assertIn("lang=en", res.text)

    def test_subject_with_spaces_is_encoded_in_action_url(self):
        res = client.get("/twiml-gather?roll=105&subject=Data%20Science&section=A&department=CSE")
        self.assertIn("subject=Data%20Science", res.text)

    def test_removed_legacy_routes_are_not_served(self):
        self.assertEqual(client.post("/recording").status_code, 404)
        self.assertEqual(client.post("/transcription-callback").status_code, 404)


if __name__ == "__main__":
    unittest.main()
