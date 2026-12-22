import os
import unittest
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

# main.py connects to Google Sheets and loads Whisper at import time;
# mock both so the tests run offline without credentials
os.environ.setdefault("BASE_URL", "https://example.test")
patch("oauth2client.service_account.ServiceAccountCredentials.from_json_keyfile_name").start()
patch("gspread.authorize").start()
patch("faster_whisper.WhisperModel").start()

from main import app, transcription_state, call_results, processed_gather_calls, finalize_transcription, detect_reason

client = TestClient(app)

class TestGatherAndRealtimeIntegration(unittest.TestCase):

    def setUp(self):
        transcription_state.clear()
        call_results.clear()
        processed_gather_calls.clear()

    @patch("main.create_daily_sheet")
    def test_gather_action_valid_speech_result(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload = {
            "CallSid": "CA_GATHER_1",
            "SpeechResult": "My child is sick with a high fever",
            "Confidence": "0.95"
        }

        response = client.post(
            "/gather-action?roll=101&subject=Math&section=A&department=CSE",
            data=payload
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("<Hangup", response.text)
        self.assertIn("101", call_results)
        self.assertEqual(call_results["101"]["status"], "Completed")
        self.assertEqual(call_results["101"]["reason"], "SICK")
        self.assertEqual(call_results["101"]["transcript"], "My child is sick with a high fever")

        mock_create_sheet.assert_called_once()
        mock_sheet.append_row.assert_called_once_with([
            "101", "Math", "A", "CSE", "SICK", "My child is sick with a high fever"
        ])

    @patch("main.create_daily_sheet")
    def test_gather_action_empty_speech_result_no_sheet_write(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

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
        self.assertNotIn("102", call_results)
        mock_create_sheet.assert_not_called()

    @patch("main.create_daily_sheet")
    def test_gather_action_duplicate_callback_single_sheet_append(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload = {
            "CallSid": "CA_GATHER_DUP",
            "SpeechResult": "We are traveling to Jammu Kashmir",
            "Confidence": "0.98"
        }

        # First call
        res1 = client.post(
            "/gather-action?roll=103&subject=Chemistry&section=A&department=CSE",
            data=payload
        )
        self.assertEqual(res1.status_code, 200)
        self.assertEqual(mock_sheet.append_row.call_count, 1)

        # Duplicate call
        res2 = client.post(
            "/gather-action?roll=103&subject=Chemistry&section=A&department=CSE",
            data=payload
        )
        self.assertEqual(res2.status_code, 200)
        self.assertIn("<Hangup", res2.text)

        # Sheet append MUST still be exactly 1
        self.assertEqual(mock_sheet.append_row.call_count, 1)

    def test_twiml_gather_endpoint_returns_valid_xml_variants(self):
        # Configuration A (Default / Working Baseline)
        resA = client.get("/twiml-gather?roll=105&subject=English&section=A&department=CSE&variant=A")
        self.assertEqual(resA.status_code, 200)
        self.assertIn("<Gather", resA.text)
        self.assertIn("input=\"speech\"", resA.text)
        self.assertIn("speechTimeout=\"15\"", resA.text)
        self.assertNotIn("speechModel=", resA.text)
        self.assertNotIn("language=", resA.text)
        self.assertIn("/gather-action", resA.text)
        print("\n--- GENERATED TWIML CONFIGURATION A ---")
        print(resA.text.strip())

        # Configuration B (Experimental Conversations + en-IN)
        resB = client.get("/twiml-gather?roll=105&subject=English&section=A&department=CSE&variant=B")
        self.assertEqual(resB.status_code, 200)
        self.assertIn("<Gather", resB.text)
        self.assertIn("input=\"speech\"", resB.text)
        self.assertIn("speechTimeout=\"15\"", resB.text)
        self.assertIn("speechModel=\"experimental_conversations\"", resB.text)
        self.assertIn("language=\"en-IN\"", resB.text)
        self.assertIn("/gather-action", resB.text)
        print("\n--- GENERATED TWIML CONFIGURATION B ---")
        print(resB.text.strip())

    def test_old_recording_endpoint_remains_available(self):
        res = client.post("/recording")
        self.assertEqual(res.status_code, 200)

    @patch("main.create_daily_sheet")
    def test_early_stopped_event_followed_by_transcripts_does_not_prematurely_finalize(self, mock_create_sheet):
        mock_sheet = MagicMock()
        mock_create_sheet.return_value = mock_sheet

        payload1 = {
            "CallSid": "CA_TEST_EARLY_STOP",
            "TranscriptionEvent": "transcription-stopped"
        }
        res1 = client.post("/transcription-callback?roll=104&subject=Math&section=A&department=CSE", data=payload1)
        self.assertEqual(res1.status_code, 200)

        self.assertFalse(transcription_state["CA_TEST_EARLY_STOP"]["finalized"])
        mock_sheet.append_row.assert_not_called()

        payload2 = {
            "CallSid": "CA_TEST_EARLY_STOP",
            "TranscriptionEvent": "transcription-content",
            "SequenceId": "92",
            "TranscriptionData": '{"transcript": "We are traveling to Jammu Kashmir and my child is diagnosed with fever"}'
        }
        res2 = client.post("/transcription-callback?roll=104&subject=Math&section=A&department=CSE", data=payload2)
        self.assertEqual(res2.status_code, 200)

        finalize_transcription("CA_TEST_EARLY_STOP")

        self.assertIn("104", call_results)
        self.assertEqual(call_results["104"]["status"], "Completed")
        self.assertEqual(call_results["104"]["transcript"], "We are traveling to Jammu Kashmir and my child is diagnosed with fever")
        mock_sheet.append_row.assert_called_once()


if __name__ == "__main__":
    unittest.main()
