"""Multilingual call flow: TwiML per language, language menu, silence,
status callbacks and recording. Twilio, Sheets and Sarvam are mocked."""

import re
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.main import app
from app.nlp import prompts
from app.routes import calls
from app.services import sheets, store

client = TestClient(app)
COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}
QUERY = "roll=00A00A0501&subject=Math&section=A&department=CSE&date=2026-04-01"


class SheetMock:
    """Patches the worksheet and collects appended rows."""

    def __enter__(self):
        sheets._worksheet_cache.clear()
        self.sheet = MagicMock()
        self.patcher = patch("app.services.sheets.create_daily_sheet", return_value=self.sheet)
        self.patcher.start()
        return self

    def __exit__(self, *exc):
        self.patcher.stop()

    @property
    def rows(self):
        return [c[0][0] for c in self.sheet.append_row.call_args_list]


def start_call(call_sid, language="en", roll="00A00A0501"):
    store.record_call_started(call_sid, "2026-04-01", roll, "Math", "A", "CSE", "t@x", language)


class TestTwimlPerLanguage(unittest.TestCase):

    def get(self, lang):
        response = client.get(f"/twiml-gather?{QUERY}&lang={lang}")
        self.assertEqual(response.status_code, 200)
        return response.text

    def gather_tag(self, xml):
        return re.search(r"<Gather [^>]*>", xml).group(0)

    def test_english(self):
        xml = self.get("en")
        # Default: no language attribute (Twilio's en-US), like the first working version
        self.assertNotIn("language=", self.gather_tag(xml))
        self.assertIn('speechTimeout="4"', xml)
        self.assertNotIn('speechTimeout="auto"', xml)
        self.assertNotIn("maxSpeechTime", xml)  # not a <Gather> attribute
        self.assertNotIn("speechModel", xml)
        self.assertIn("was absent today. Please tell us the reason.", xml)

    def test_telugu(self):
        xml = self.get("te")
        self.assertIn('<Gather action="https://example.test/gather-action?', xml)
        self.assertIn('input="speech" language="te-IN"', xml)
        self.assertNotIn("speechModel", xml)  # Twilio's default model
        self.assertIn('speechTimeout="4"', xml)
        self.assertIn('timeout="6"', xml)
        self.assertIn('actionOnEmptyResult="true"', xml)
        self.assertIn('voice="Google.te-IN-Standard-C"', xml)
        self.assertIn("మీ పిల్లలు ఈ రోజు కళాశాలకు రాలేదు. దయచేసి కారణం చెప్పండి.", xml)
        self.assertIn("lang=te", xml)

    def test_hindi(self):
        xml = self.get("hi")
        self.assertIn('language="hi-IN"', xml)
        self.assertIn('speechModel="googlev2_telephony"', xml)
        self.assertIn('speechTimeout="4"', xml)
        self.assertIn(f'voice="{prompts.VOICE_HINDI}"', xml)
        self.assertIn("आपका बच्चा आज कॉलेज नहीं आया। कृपया इसका कारण बताइए।", xml)

    def test_opening_is_short_and_inside_the_gather(self):
        english = (
            "Hello, this is HITAM college. Roll number 00 A 00 A 05 01 was absent today. "
            "Please tell us the reason."
        )
        xml = self.get("en")
        self.assertIn(f'<Say language="en-IN" voice="{prompts.VOICE_ENGLISH}">{english}</Say>', xml)
        self.assertLess(xml.index("<Gather"), xml.index(english))  # parent can answer during it

        short_intro = "Hello, this is HITAM college, about roll number 00 A 00 A 05 01."
        for lang, question in (
            ("te", "మీ పిల్లలు ఈ రోజు కళాశాలకు రాలేదు."),
            ("hi", "आपका बच्चा आज कॉलेज नहीं आया।"),
        ):
            xml = self.get(lang)
            self.assertIn(
                f'<Say language="en-IN" voice="{prompts.VOICE_ENGLISH}">{short_intro}</Say>', xml
            )
            self.assertLess(xml.index("<Gather"), xml.index(short_intro))
            self.assertLess(xml.index(short_intro), xml.index(question))

    def test_unknown_language_falls_back_to_english(self):
        xml = self.get("fr")
        self.assertIn("lang=en", self.gather_tag(xml))
        self.assertNotIn("language=", self.gather_tag(xml))

    def test_auto_without_recording_falls_back_to_english(self):
        xml = self.get("auto")
        self.assertNotIn("<Record", xml)
        self.assertIn("lang=en", self.gather_tag(xml))

    def test_auto_with_recording_enabled(self):
        with patch.dict("os.environ", {"RECORDING_ENABLED": "true"}):
            xml = self.get("auto")
        self.assertIn('<Record action="https://example.test/recording-action?', xml)
        self.assertIn('maxLength="20"', xml)
        self.assertIn('timeout="3"', xml)
        self.assertIn('playBeep="false"', xml)
        self.assertNotIn("<Gather", xml)
        self.assertIn("was absent today. Please tell us the reason.", xml)

    def test_effective_language(self):
        self.assertEqual(calls.effective_language("te"), "te")
        self.assertEqual(calls.effective_language("ask"), "en")
        self.assertEqual(calls.effective_language("auto"), "en")
        self.assertEqual(calls.effective_language(None), "en")
        with patch.dict("os.environ", {"RECORDING_ENABLED": "true"}):
            self.assertEqual(calls.effective_language("auto"), "auto")


class TestReplies(unittest.TestCase):

    def test_telugu_reply_is_translated_and_stored(self):
        start_call("CA_TE_REPLY", "te")
        with (
            SheetMock() as sheet,
            patch(
                "app.services.sarvam.translate_to_english", return_value="Our son has fever"
            ) as translate,
        ):
            response = client.post(
                f"/gather-action?{QUERY}&lang=te&attempt=1",
                data={
                    "CallSid": "CA_TE_REPLY",
                    "SpeechResult": "మా అబ్బాయికి జ్వరం వచ్చింది",
                    "Confidence": "0.87",
                },
            )

        self.assertIn("ధన్యవాదాలు, మీ సమాధానం నమోదు చేయబడింది.", response.text)
        self.assertIn("<Hangup", response.text)
        translate.assert_called_once_with("మా అబ్బాయికి జ్వరం వచ్చింది", "te")
        row = sheet.rows[0]
        self.assertEqual(row[COLUMN["reason"]], "SICK")
        self.assertEqual(row[COLUMN["language"]], "te")
        self.assertEqual(row[COLUMN["original_transcript"]], "మా అబ్బాయికి జ్వరం వచ్చింది")
        self.assertEqual(row[COLUMN["english_text"]], "Our son has fever")
        self.assertEqual(row[COLUMN["confidence"]], "0.87")
        self.assertEqual(row[COLUMN["needs_review"]], "FALSE")
        self.assertEqual(store.get_call("CA_TE_REPLY")["status"], "Completed")

    def test_hindi_translation_failure_uses_hindi_keywords(self):
        from app.services.sarvam import SarvamError

        start_call("CA_HI_FAIL", "hi")
        with (
            SheetMock() as sheet,
            patch(
                "app.services.sarvam.translate_to_english", side_effect=SarvamError("no credits")
            ),
        ):
            response = client.post(
                f"/gather-action?{QUERY}&lang=hi",
                data={"CallSid": "CA_HI_FAIL", "SpeechResult": "घर में शादी है"},
            )

        self.assertIn("धन्यवाद", response.text)
        row = sheet.rows[0]
        self.assertEqual(row[COLUMN["reason"]], "FUNCTION")
        self.assertEqual(row[COLUMN["original_transcript"]], "घर में शादी है")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")

    def test_english_reply_does_not_use_sarvam(self):
        with SheetMock(), patch("app.services.sarvam.translate_to_english") as translate:
            client.post(
                f"/gather-action?{QUERY}&lang=en",
                data={"CallSid": "CA_EN_1", "SpeechResult": "he has fever"},
            )
        translate.assert_not_called()


class TestEmptySpeech(unittest.TestCase):

    def test_reask_once_then_no_speech_row(self):
        start_call("CA_SILENT", "te")
        with SheetMock() as sheet:
            first = client.post(
                f"/gather-action?{QUERY}&lang=te&attempt=1",
                data={"CallSid": "CA_SILENT", "SpeechResult": ""},
            )
            # Asked again, in Telugu, as attempt 2
            self.assertIn("క్షమించండి, మాకు వినిపించలేదు.", first.text)
            self.assertIn("attempt=2", first.text)
            self.assertIn('language="te-IN"', first.text)
            self.assertEqual(sheet.rows, [])
            self.assertEqual(store.get_call("CA_SILENT")["status"], "Calling")

            second = client.post(
                f"/gather-action?{QUERY}&lang=te&attempt=2", data={"CallSid": "CA_SILENT"}
            )
            self.assertIn("మాకు సమాధానం రాలేదు.", second.text)
            self.assertIn("<Hangup", second.text)

            # The call then ends; no second row is written
            client.post(
                f"/call-status?{QUERY}&lang=te",
                data={"CallSid": "CA_SILENT", "CallStatus": "completed"},
            )

        self.assertEqual(len(sheet.rows), 1)
        row = sheet.rows[0]
        self.assertEqual(row[COLUMN["call_status"]], "NO_SPEECH")
        self.assertEqual(row[COLUMN["reason"]], "NO_RESPONSE")
        self.assertEqual(row[COLUMN["original_transcript"]], "")
        saved = store.get_call("CA_SILENT")
        self.assertEqual((saved["status"], saved["reason"]), ("No speech", "NO_RESPONSE"))


class TestStatusCallbacks(unittest.TestCase):

    def post_status(self, call_sid, status):
        return client.post(
            f"/call-status?{QUERY}&lang=en", data={"CallSid": call_sid, "CallStatus": status}
        )

    def test_unanswered_statuses_write_a_row(self):
        for status, label in (
            ("no-answer", "No answer"),
            ("busy", "Busy"),
            ("failed", "Failed"),
            ("canceled", "Canceled"),
        ):
            call_sid = f"CA_STATUS_{status}"
            start_call(call_sid, roll=f"R{status.upper()}")
            with SheetMock() as sheet:
                response = self.post_status(call_sid, status)
            self.assertEqual(response.status_code, 204)
            self.assertEqual(len(sheet.rows), 1, status)
            row = sheet.rows[0]
            self.assertEqual(row[COLUMN["call_status"]], status)
            self.assertEqual(row[COLUMN["reason"]], "NO_RESPONSE")
            self.assertEqual(row[COLUMN["call_sid"]], call_sid)
            self.assertEqual(store.get_call(call_sid)["status"], label)

    def test_status_after_reply_writes_nothing(self):
        start_call("CA_STATUS_REPLIED")
        with SheetMock() as sheet:
            client.post(
                f"/gather-action?{QUERY}&lang=en",
                data={"CallSid": "CA_STATUS_REPLIED", "SpeechResult": "He has fever"},
            )
            self.post_status("CA_STATUS_REPLIED", "completed")
        self.assertEqual(len(sheet.rows), 1)
        self.assertEqual(sheet.rows[0][COLUMN["reason"]], "SICK")

    def test_hang_up_before_replying(self):
        start_call("CA_STATUS_HUNGUP")
        with SheetMock() as sheet:
            self.post_status("CA_STATUS_HUNGUP", "completed")
            self.post_status("CA_STATUS_HUNGUP", "completed")  # duplicate callback
        self.assertEqual(len(sheet.rows), 1)
        self.assertEqual(sheet.rows[0][COLUMN["call_status"]], "NO_REPLY")
        self.assertEqual(store.get_call("CA_STATUS_HUNGUP")["status"], "No reply")

    def test_in_progress_statuses_are_ignored(self):
        start_call("CA_STATUS_RINGING")
        with SheetMock() as sheet:
            self.post_status("CA_STATUS_RINGING", "ringing")
        self.assertEqual(sheet.rows, [])
        self.assertEqual(store.get_call("CA_STATUS_RINGING")["status"], "Calling")


class TestRecording(unittest.TestCase):

    def setUp(self):
        self.env = patch.dict("os.environ", {"RECORDING_ENABLED": "true"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_recorded_reply_is_downloaded_and_processed(self):
        start_call("CA_REC/../1", "auto")
        download = MagicMock(status_code=200, content=b"RIFF fake wav")
        stt = {
            "transcript": "మేము ఊరికి వెళ్ళాము",
            "language_code": "te-IN",
            "language_probability": 0.95,
        }
        with (
            SheetMock() as sheet,
            patch("app.services.recordings.requests.get", return_value=download) as get,
            patch("app.services.sarvam.speech_to_text", return_value=stt) as speech,
            patch(
                "app.services.sarvam.translate_to_english", return_value="We went to our village"
            ),
        ):
            response = client.post(
                f"/recording-action?{QUERY}",
                data={
                    "CallSid": "CA_REC/../1",
                    "RecordingUrl": "https://api.twilio.com/rec/RE1",
                    "RecordingDuration": "7",
                },
            )

        self.assertIn(prompts.PROMPTS["en"]["closing"], response.text)
        url, kwargs = get.call_args[0][0], get.call_args[1]
        self.assertEqual(url, "https://api.twilio.com/rec/RE1.wav")
        self.assertEqual(kwargs["auth"], ("ACtest", "test-token"))
        self.assertIn("timeout", kwargs)

        audio_path = speech.call_args[0][0]
        self.assertEqual(audio_path.name, "CA_REC____1.wav")  # unique and safe per CallSid
        self.assertEqual(speech.call_args[0][1], "unknown")  # Sarvam detects the language

        row = sheet.rows[0]
        self.assertEqual(row[COLUMN["reason"]], "TRAVEL")
        self.assertEqual(row[COLUMN["language"]], "te")
        self.assertEqual(row[COLUMN["source"]], "twilio_recording")
        self.assertEqual(row[COLUMN["english_text"]], "We went to our village")

    def test_recording_download_retries_while_not_ready(self):
        from app.services import recordings

        not_ready = MagicMock(status_code=404)
        ready = MagicMock(status_code=200, content=b"wav")
        with patch("app.services.recordings.requests.get", side_effect=[not_ready, ready]) as get:
            path = recordings.download_recording(
                "https://api.twilio.com/rec/RE2", "CA_REC_2", sleep=lambda s: None
            )
        self.assertEqual(get.call_count, 2)
        self.assertEqual(path.read_bytes(), b"wav")

    def test_empty_recording_is_no_speech(self):
        start_call("CA_REC_EMPTY", "auto")
        with SheetMock() as sheet:
            client.post(
                f"/recording-action?{QUERY}",
                data={"CallSid": "CA_REC_EMPTY", "RecordingUrl": "", "RecordingDuration": "0"},
            )
        self.assertEqual(sheet.rows[0][COLUMN["call_status"]], "NO_SPEECH")


class TestSignaturesOnNewRoutes(unittest.TestCase):

    def test_unsigned_requests_rejected(self):
        with patch.dict("os.environ", {"VALIDATE_TWILIO_SIGNATURE": "true"}):
            for path in ("/call-status", "/recording-action", "/gather-action"):
                response = client.post(f"{path}?{QUERY}", data={"CallSid": "CA_X"})
                self.assertEqual(response.status_code, 403, path)

    def test_signed_status_callback_accepted(self):
        path = f"/call-status?{QUERY}&lang=en"
        params = {"CallSid": "CA_SIGNED_STATUS", "CallStatus": "ringing"}
        signature = RequestValidator("sig-token").compute_signature(
            "https://example.test" + path, params
        )
        with patch.dict(
            "os.environ",
            {
                "VALIDATE_TWILIO_SIGNATURE": "true",
                "WEBHOOK_PROTECTION": "signature",
                "TWILIO_TOKEN": "sig-token",
            },
        ):
            response = client.post(path, data=params, headers={"X-Twilio-Signature": signature})
        self.assertEqual(response.status_code, 204)


if __name__ == "__main__":
    unittest.main()
