"""The live English call flow (/twiml-gather -> /gather-action) and the legacy routes."""

import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import legacy_routes
from main import app
from services import sheets, store

client = TestClient(app)

# A separate app with the legacy routes switched on
legacy_app = FastAPI()
legacy_app.include_router(legacy_routes.router)
legacy_client = TestClient(legacy_app)

COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}


class TestGatherAndRealtimeIntegration(unittest.TestCase):

    def setUp(self):
        legacy_routes.transcription_state.clear()
        sheets._worksheet_cache.clear()

    @patch("services.sheets.create_daily_sheet")
    def test_gather_action_valid_speech_result(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload = {
            "CallSid": "CA_GATHER_1",
            "SpeechResult": "My child is sick with a high fever",
            "Confidence": "0.95"
        }

        response = client.post(
            "/gather-action?roll=101&subject=Math&section=A&department=CSE&date=2026-03-02",
            data=payload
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
        self.assertEqual(row[:6], ["101", "Math", "A", "CSE", "SICK", "My child is sick with a high fever"])
        self.assertEqual(row[COLUMN["call_sid"]], "CA_GATHER_1")
        self.assertEqual(row[COLUMN["confidence"]], "0.95")
        self.assertEqual(row[COLUMN["source"]], "twilio")
        self.assertEqual(row[COLUMN["needs_review"]], "FALSE")

    @patch("services.sheets.create_daily_sheet")
    def test_gather_action_empty_speech_result_no_sheet_write(self, mock_create_sheet):
        payload = {
            "CallSid": "CA_GATHER_EMPTY",
            "SpeechResult": "   ",
            "Confidence": "0.0"
        }

        response = client.post(
            "/gather-action?roll=102&subject=Physics&section=B&department=CSE",
            data=payload
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("<Hangup", response.text)
        self.assertIsNone(store.get_call("CA_GATHER_EMPTY"))
        mock_create_sheet.assert_not_called()

    @patch("services.sheets.create_daily_sheet")
    def test_gather_action_duplicate_callback_single_sheet_append(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload = {
            "CallSid": "CA_GATHER_DUP",
            "SpeechResult": "We are traveling to Jammu Kashmir",
            "Confidence": "0.98"
        }

        res1 = client.post("/gather-action?roll=103&subject=Chemistry&section=A&department=CSE", data=payload)
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(mock_sheet.append_row.call_count, 1)

        res2 = client.post("/gather-action?roll=103&subject=Chemistry&section=A&department=CSE", data=payload)
        self.assertEqual(res2.status_code, 200)
        self.assertIn("<Hangup", res2.text)

        # Sheet append MUST still be exactly 1
        self.assertEqual(mock_sheet.append_row.call_count, 1)

    def test_twiml_gather_english(self):
        # English: Twilio's default model and language; 4 s of silence ends the answer
        res = client.get("/twiml-gather?roll=105&subject=English&section=A&department=CSE&date=2026-03-02&lang=en")
        self.assertEqual(res.status_code, 200)
        self.assertIn("<Gather", res.text)
        self.assertIn("input=\"speech\"", res.text)
        gather = res.text[res.text.index("<Gather"):res.text.index(">", res.text.index("<Gather"))]
        self.assertNotIn("language=", gather)
        self.assertIn("speechTimeout=\"4\"", res.text)
        self.assertIn("timeout=\"6\"", res.text)
        self.assertIn("actionOnEmptyResult=\"true\"", res.text)
        self.assertNotIn("speechModel=", res.text)
        self.assertIn("https://example.test/gather-action?", res.text)
        self.assertIn("date=2026-03-02", res.text)
        self.assertIn("lang=en", res.text)

    def test_subject_with_spaces_is_encoded_in_action_url(self):
        res = client.get("/twiml-gather?roll=105&subject=Data%20Science&section=A&department=CSE")
        self.assertIn("subject=Data%20Science", res.text)

    # ---------- legacy routes ----------

    def test_legacy_routes_are_off_by_default(self):
        self.assertEqual(client.post("/recording").status_code, 404)
        self.assertEqual(client.post("/transcription-callback").status_code, 404)

    def test_old_recording_endpoint_remains_available(self):
        res = legacy_client.post("/recording")
        self.assertEqual(res.status_code, 200)

    @patch("services.sheets.create_daily_sheet")
    def test_early_stopped_event_followed_by_transcripts_does_not_prematurely_finalize(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload1 = {
            "CallSid": "CA_TEST_EARLY_STOP",
            "TranscriptionEvent": "transcription-stopped"
        }
        res1 = legacy_client.post("/transcription-callback?roll=104&subject=Math&section=A&department=CSE", data=payload1)
        self.assertEqual(res1.status_code, 200)

        self.assertFalse(legacy_routes.transcription_state["CA_TEST_EARLY_STOP"]["finalized"])
        mock_sheet.append_row.assert_not_called()

        payload2 = {
            "CallSid": "CA_TEST_EARLY_STOP",
            "TranscriptionEvent": "transcription-content",
            "SequenceId": "92",
            "TranscriptionData": '{"transcript": "We are traveling to Jammu Kashmir and my child is diagnosed with fever"}'
        }
        res2 = legacy_client.post("/transcription-callback?roll=104&subject=Math&section=A&department=CSE", data=payload2)
        self.assertEqual(res2.status_code, 200)

        legacy_routes.finalize_transcription("CA_TEST_EARLY_STOP")

        saved = store.get_call("CA_TEST_EARLY_STOP")
        self.assertEqual(saved["status"], "Completed")
        self.assertEqual(saved["original_text"], "We are traveling to Jammu Kashmir and my child is diagnosed with fever")
        mock_sheet.append_row.assert_called_once()

    @patch("services.whisper_stt.transcribe", return_value=("He has fever", "en"))
    @patch("services.sheets.create_daily_sheet")
    def test_legacy_recording_downloads_and_transcribes(self, mock_create_sheet, mock_transcribe):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet
        audio = MagicMock(content=b"RIFF....", status_code=200)

        with patch("services.recordings.requests.get", return_value=audio) as mock_get:
            res = legacy_client.post(
                "/recording?roll=106&subject=Math&section=A&department=CSE",
                data={"RecordingUrl": "https://api.twilio.com/rec/RE1", "CallSid": "CA_REC_1"},
            )

        self.assertEqual(res.status_code, 200)
        self.assertEqual(mock_get.call_args[0][0], "https://api.twilio.com/rec/RE1.wav")
        self.assertIn("timeout", mock_get.call_args[1])
        self.assertEqual(store.get_call("CA_REC_1")["reason"], "SICK")
        mock_sheet.append_row.assert_called_once()

    def test_whisper_model_is_not_loaded_at_import(self):
        from services import whisper_stt
        self.assertIsNone(whisper_stt._model)



if __name__ == "__main__":
    unittest.main()
