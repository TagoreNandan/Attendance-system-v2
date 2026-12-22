"""After the live test: Telugu TwiML, CHECK_ANSWER for short or low-confidence
answers, Indian network announcements, dashboard highlight. Network mocked."""

import re
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app import config
from app.main import app
from app.nlp.classifier import voicemail_phrase
from app.services import sheets, store

client = TestClient(app)
COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}
QUERY = "roll=00A00A1001&subject=Math&section=A&department=CSE&date=2026-07-01"


def reply(call_sid, text, lang="en", confidence=None, translation=None):
    """Post a reply to /gather-action and return the saved sheet row."""
    sheets._worksheet_cache.clear()
    form = {"CallSid": call_sid, "SpeechResult": text}
    if confidence is not None:
        form["Confidence"] = confidence
    sheet = MagicMock()
    with (
        patch("app.services.sheets.create_daily_sheet", return_value=sheet),
        patch("app.services.sarvam.translate_to_english", return_value=translation or text),
    ):
        response = client.post(f"/gather-action?{QUERY}&lang={lang}", data=form)
    assert response.status_code == 200
    return sheet.append_row.call_args[0][0]


class TestTeluguTwiml(unittest.TestCase):

    def test_telugu_uses_default_speech_model(self):
        xml = client.get(f"/twiml-gather?{QUERY}&lang=te").text
        gather = re.search(r"<Gather [^>]*>", xml).group(0)
        self.assertIn('language="te-IN"', gather)
        self.assertNotIn("speechModel", gather)
        self.assertIn('speechTimeout="4"', gather)
        self.assertIn('timeout="6"', gather)
        self.assertIn('voice="Google.te-IN-Standard-C"', xml)

    def test_fallback_speaks_telugu_lines_in_english_but_listens_in_telugu(self):
        with patch("app.nlp.prompts.SPEAK_TELUGU_LINES_IN_ENGLISH", True):
            xml = client.get(f"/twiml-gather?{QUERY}&lang=te").text
        self.assertNotIn("te-IN-Standard", xml)
        self.assertIn("Your child was absent today.", xml)
        gather = re.search(r"<Gather [^>]*>", xml).group(0)
        self.assertIn('language="te-IN"', gather)

    def test_hindi_and_english_unchanged(self):
        self.assertIn(
            'speechModel="googlev2_telephony"', client.get(f"/twiml-gather?{QUERY}&lang=hi").text
        )
        self.assertNotIn("speechModel", client.get(f"/twiml-gather?{QUERY}&lang=en").text)


class TestCheckAnswer(unittest.TestCase):

    def test_two_word_announcement_is_check_answer(self):
        # The live case: a network announcement transcribed as "hai na"
        row = reply("CA_CHK_1", "hai na", confidence="0.9")
        self.assertEqual(row[COLUMN["call_status"]], "CHECK_ANSWER")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")
        self.assertEqual(row[COLUMN["original_transcript"]], "hai na")
        self.assertEqual(store.get_call("CA_CHK_1")["status"], "Check answer")
        self.assertTrue(store.get_call("CA_CHK_1")["needs_review"])

    def test_low_confidence_is_check_answer_and_keeps_reason(self):
        row = reply("CA_CHK_2", "my son has fever today", confidence="0.31")
        self.assertEqual(row[COLUMN["call_status"]], "CHECK_ANSWER")
        self.assertEqual(row[COLUMN["reason"]], "SICK")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")

    def test_clear_answer_is_completed(self):
        row = reply("CA_CHK_3", "my son has fever today", confidence="0.92")
        self.assertEqual(row[COLUMN["call_status"]], "completed")
        self.assertEqual(row[COLUMN["needs_review"]], "FALSE")

    def test_thresholds(self):
        # Exactly at the limits is fine; a missing Confidence only uses the word rule
        self.assertEqual(
            reply("CA_CHK_4", "he has fever", confidence="0.5")[COLUMN["call_status"]], "completed"
        )
        self.assertEqual(reply("CA_CHK_5", "he has fever")[COLUMN["call_status"]], "completed")
        self.assertEqual(
            reply("CA_CHK_6", "fever", confidence="")[COLUMN["call_status"]], "CHECK_ANSWER"
        )

    def test_thresholds_come_from_config(self):
        self.assertEqual(
            (config.check_answer_min_words(), config.check_answer_min_confidence()), (3, 0.5)
        )
        with patch.dict(
            "os.environ", {"CHECK_ANSWER_MIN_WORDS": "1", "CHECK_ANSWER_MIN_CONFIDENCE": "0.2"}
        ):
            self.assertEqual(
                reply("CA_CHK_7", "fever", confidence="0.3")[COLUMN["call_status"]], "completed"
            )
            self.assertEqual(
                reply("CA_CHK_8", "fever", confidence="0.1")[COLUMN["call_status"]], "CHECK_ANSWER"
            )

    def test_short_telugu_answer(self):
        row = reply(
            "CA_CHK_9", "జ్వరం వచ్చింది", lang="te", confidence="0.8", translation="Got fever"
        )
        self.assertEqual(row[COLUMN["call_status"]], "CHECK_ANSWER")
        self.assertEqual(row[COLUMN["reason"]], "SICK")

    def test_voicemail_wins_over_check_answer(self):
        row = reply("CA_CHK_10", "switched off", confidence="0.2")
        self.assertEqual(row[COLUMN["call_status"]], "VOICEMAIL")
        self.assertEqual(row[COLUMN["reason"]], "NO_RESPONSE")


class TestNetworkAnnouncements(unittest.TestCase):

    ANNOUNCEMENTS = [
        "The number you have dialled is not reachable at the moment",
        "The person you are calling is busy on another call, please try after some time",
        "आप जिस नंबर पर कॉल कर रहे हैं वह अभी उत्तर नहीं दे रहे हैं",
        "कृपया थोड़ी देर बाद प्रयास करें",
        "आपके द्वारा डायल किया गया नंबर अभी स्विच ऑफ है",
        "aap jis number par call kar rahe hain vah abhi uttar nahi de rahe hain",
        "kripya thodi der baad call karein",
        "మీరు డయల్ చేసిన నంబర్ ప్రస్తుతం స్పందించడం లేదు",
        "మీరు కాల్ చేస్తున్న వ్యక్తి వేరే కాల్‌లో ఉన్నారు",
        "దయచేసి కొద్దిసేపటి తర్వాత ప్రయత్నించండి",
        "meeru dial chesina number andubatulo ledu",
    ]

    PARENT_REPLIES = [
        "He has fever, please call after some time",
        "We went to our village for a wedding",
        "उसे बुखार है, वह कल आएगा",
        "बच्चा गांव गया है",
        "బాబుకి జ్వరం వచ్చింది",
        "మేము ఊరికి వెళ్ళాము",
        "bachche ko bukhar hai",
    ]

    def test_announcements_are_recognised(self):
        for text in self.ANNOUNCEMENTS:
            self.assertIsNotNone(voicemail_phrase(text), text)

    def test_parent_replies_are_not(self):
        for text in self.PARENT_REPLIES:
            self.assertIsNone(voicemail_phrase(text), text)

    def test_hindi_announcement_saved_as_voicemail(self):
        text = "आप जिस नंबर पर कॉल कर रहे हैं वह अभी उत्तर नहीं दे रहे हैं"
        row = reply(
            "CA_ANN_HI",
            text,
            lang="hi",
            confidence="0.9",
            translation="The number you are calling is not answering right now",
        )
        self.assertEqual(row[COLUMN["call_status"]], "VOICEMAIL")
        self.assertEqual(row[COLUMN["reason"]], "NO_RESPONSE")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")


class TestDashboardHighlight(unittest.TestCase):

    def test_check_answer_rows_are_highlighted(self):
        script = (config.PROJECT_DIR / "frontend" / "script.js").read_text(encoding="utf-8")
        style = (config.PROJECT_DIR / "frontend" / "style.css").read_text(encoding="utf-8")
        self.assertIn('row.call_status === "CHECK_ANSWER"', script)  # transcripts view
        self.assertIn('row.status === "Check answer"', script)  # live status table
        self.assertIn(".data-table tr.check-answer td", style)

    def test_live_status_reports_check_answer(self):
        store.record_call_started(
            "CA_CHK_LIVE2", "2026-07-01", "00A00A1002", "Math", "A", "CSE", "t@x", "en"
        )
        reply("CA_CHK_LIVE2", "ok", confidence="0.9")
        results = store.results_for("t@x", "2026-07-01")
        self.assertEqual(results["00A00A1002"]["status"], "Check answer")
        self.assertTrue(results["00A00A1002"]["needs_review"])


if __name__ == "__main__":
    unittest.main()
