"""Follow-up question ("Anything else?"), 4-second pauses, shorter intro and
roll-number grouping. Twilio, Sheets and Sarvam are mocked."""

import os
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app import config
from app.main import app
from app.nlp import prompts
from app.services import sheets, store
from app.services.replies import close_stale_calls

client = TestClient(app)
COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}
QUERY = "roll=00E00A0517&subject=Math&section=A&department=CSE&date=2026-08-01"


class FollowUpTest(unittest.TestCase):
    """Follow-up on, sheet and translation mocked; collects written rows."""

    def setUp(self):
        env = patch.dict("os.environ", {"FOLLOW_UP_ENABLED": "true"})
        env.start()
        self.addCleanup(env.stop)
        sheets._worksheet_cache.clear()
        self.sheet = MagicMock()
        sheet_patch = patch("app.services.sheets.create_daily_sheet", return_value=self.sheet)
        sheet_patch.start()
        self.addCleanup(sheet_patch.stop)
        self.translate = MagicMock(side_effect=lambda text, lang: f"EN({text})")
        translate_patch = patch("app.services.sarvam.translate_to_english", self.translate)
        translate_patch.start()
        self.addCleanup(translate_patch.stop)

    def post(self, call_sid, speech="", lang="te", stage=1, attempt=1, confidence=None):
        form = {"CallSid": call_sid, "SpeechResult": speech}
        if confidence is not None:
            form["Confidence"] = confidence
        response = client.post(
            f"/gather-action?{QUERY}&lang={lang}&attempt={attempt}&stage={stage}", data=form
        )
        self.assertEqual(response.status_code, 200)
        return response.text

    def start(self, call_sid, roll="00E00A0517", lang="te"):
        store.record_call_started(call_sid, "2026-08-01", roll, "Math", "A", "CSE", "t@x", lang)

    @property
    def rows(self):
        return [c[0][0] for c in self.sheet.append_row.call_args_list]


class TestTwoPartAnswer(FollowUpTest):

    def test_first_answer_gets_follow_up_question(self):
        self.start("CA_FU_1")
        xml = self.post("CA_FU_1", "మా అబ్బాయికి నిన్న రాత్రి నుండి", confidence="0.8")

        self.assertIn("ఇంకా ఏమైనా చెప్పాలా?", xml)
        self.assertNotIn("<Hangup", xml.split("</Gather>")[0])
        gather = re.search(r"<Gather [^>]*>", xml).group(0)
        self.assertIn("stage=2", gather)
        self.assertIn('language="te-IN"', gather)
        self.assertIn('speechTimeout="4"', gather)
        self.assertIn('timeout="6"', gather)
        self.assertIn('actionOnEmptyResult="true"', gather)
        # Nothing saved to the sheet yet; the first part is kept in SQLite
        self.assertEqual(self.rows, [])
        saved = store.get_call("CA_FU_1")
        self.assertEqual(saved["status"], "Listening")
        self.assertEqual(saved["first_part"], "మా అబ్బాయికి నిన్న రాత్రి నుండి")
        self.assertEqual(saved["first_confidence"], "0.8")

    def test_two_parts_are_combined_into_one_row(self):
        self.start("CA_FU_2")
        self.post("CA_FU_2", "మా అబ్బాయికి నిన్న రాత్రి నుండి", confidence="0.8")
        xml = self.post("CA_FU_2", "జ్వరం వచ్చింది", stage=2, confidence="0.7")

        self.assertIn("ధన్యవాదాలు, మీ సమాధానం నమోదు చేయబడింది.", xml)
        self.assertIn("<Hangup", xml)
        self.assertEqual(len(self.rows), 1)
        row = self.rows[0]
        combined = "మా అబ్బాయికి నిన్న రాత్రి నుండి జ్వరం వచ్చింది"
        self.assertEqual(row[COLUMN["original_transcript"]], combined)
        self.translate.assert_called_once_with(
            combined, "te"
        )  # translated once, on the whole answer
        self.assertEqual(row[COLUMN["english_text"]], f"EN({combined})")
        self.assertEqual(row[COLUMN["reason"]], "SICK")
        self.assertEqual(row[COLUMN["confidence"]], "0.7")  # the lower of the two
        self.assertEqual(store.get_call("CA_FU_2")["status"], "Completed")

    def test_empty_follow_up_closes_with_first_part(self):
        self.start("CA_FU_3", lang="en")
        self.post("CA_FU_3", "He has fever since yesterday", lang="en", confidence="0.9")
        xml = self.post("CA_FU_3", "", lang="en", stage=2)

        self.assertIn(prompts.PROMPTS["en"]["closing"], xml)
        self.assertNotIn(prompts.PROMPTS["en"]["no_response"], xml)
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(
            self.rows[0][COLUMN["original_transcript"]], "He has fever since yesterday"
        )
        self.assertEqual(self.rows[0][COLUMN["reason"]], "SICK")
        self.translate.assert_not_called()

    def test_answer_after_retry_also_gets_follow_up(self):
        self.start("CA_FU_4", lang="hi")
        xml = self.post("CA_FU_4", "", lang="hi")
        self.assertIn("attempt=2", xml)
        xml = self.post("CA_FU_4", "उसे कल से बुखार है", lang="hi", attempt=2)
        self.assertIn("क्या आप कुछ और बताना चाहेंगे?", xml)
        self.assertIn('speechModel="googlev2_telephony"', xml)  # same settings as the question
        self.assertEqual(self.rows, [])


class TestDuplicates(FollowUpTest):

    def test_repeated_first_stage_webhook(self):
        self.start("CA_FU_DUP1")
        first = self.post("CA_FU_DUP1", "మా అబ్బాయికి జ్వరం")
        again = self.post("CA_FU_DUP1", "something else")  # same webhook sent twice
        self.assertIn("ఇంకా ఏమైనా చెప్పాలా?", again)
        self.assertEqual(first, again)
        self.assertEqual(store.get_call("CA_FU_DUP1")["first_part"], "మా అబ్బాయికి జ్వరం")

        self.post("CA_FU_DUP1", "వచ్చింది", stage=2)
        self.assertEqual(len(self.rows), 1)

    def test_repeated_second_stage_webhook(self):
        self.start("CA_FU_DUP2", lang="en")
        self.post("CA_FU_DUP2", "He has a bad fever", lang="en")
        self.post("CA_FU_DUP2", "and a cough", lang="en", stage=2)
        again = self.post("CA_FU_DUP2", "and a cough", lang="en", stage=2)
        self.assertEqual(len(self.rows), 1)
        self.assertIn("<Hangup", again)
        self.assertNotIn("<Say", again)

    def test_first_stage_after_call_finished(self):
        self.start("CA_FU_DUP3", lang="en")
        self.post("CA_FU_DUP3", "He has a bad fever", lang="en")
        self.post("CA_FU_DUP3", "", lang="en", stage=2)
        late = self.post("CA_FU_DUP3", "He has a bad fever", lang="en")
        self.assertIn("<Hangup", late)
        self.assertNotIn("<Gather", late)
        self.assertEqual(len(self.rows), 1)


class TestHangUpDuringFollowUp(FollowUpTest):

    def test_status_callback_saves_first_part(self):
        self.start("CA_FU_HUP")
        self.post("CA_FU_HUP", "మేము ఊరికి వెళ్ళాము", confidence="0.9")
        client.post(
            f"/call-status?{QUERY}&lang=te",
            data={"CallSid": "CA_FU_HUP", "CallStatus": "completed"},
        )
        self.assertEqual(len(self.rows), 1)
        row = self.rows[0]
        self.assertEqual(row[COLUMN["original_transcript"]], "మేము ఊరికి వెళ్ళాము")
        self.assertEqual(row[COLUMN["reason"]], "TRAVEL")
        self.assertNotEqual(row[COLUMN["call_status"]], "NO_REPLY")

    def test_stale_listening_call_saves_first_part(self):
        self.start("CA_FU_STALE", roll="00E00A0599", lang="en")
        self.post("CA_FU_STALE", "There is a wedding in our family", lang="en")
        old = "2000-01-01T00:00:00"
        with sqlite3.connect(store._db_path()) as conn:
            conn.execute("UPDATE calls SET updated_at = ? WHERE call_sid = ?", (old, "CA_FU_STALE"))
        close_stale_calls()
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(self.rows[0][COLUMN["reason"]], "FUNCTION")


class TestFollowUpSwitch(unittest.TestCase):

    def test_on_by_default(self):
        with patch.dict("os.environ"):
            os.environ.pop("FOLLOW_UP_ENABLED", None)
            self.assertTrue(config.follow_up_enabled())

    def test_off_closes_after_first_answer(self):
        sheets._worksheet_cache.clear()
        sheet = MagicMock()
        with (
            patch.dict("os.environ", {"FOLLOW_UP_ENABLED": "false"}),
            patch("app.services.sheets.create_daily_sheet", return_value=sheet),
        ):
            store.record_call_started(
                "CA_FU_OFF", "2026-08-01", "00E00A0518", "Math", "A", "CSE", "t@x", "en"
            )
            xml = client.post(
                f"/gather-action?{QUERY}&lang=en&attempt=1&stage=1",
                data={"CallSid": "CA_FU_OFF", "SpeechResult": "He has fever today"},
            ).text
        self.assertIn(prompts.PROMPTS["en"]["closing"], xml)
        self.assertNotIn("Anything else", xml)
        sheet.append_row.assert_called_once()

    def test_speech_timeout_setting(self):
        self.assertEqual(config.speech_timeout_seconds(), "4")
        with patch.dict("os.environ", {"SPEECH_TIMEOUT_SECONDS": "5"}):
            xml = client.get(f"/twiml-gather?{QUERY}&lang=hi").text
        self.assertIn('speechTimeout="5"', xml)
        self.assertIn('timeout="6"', xml)


class TestPrompts(unittest.TestCase):

    def test_roll_grouping(self):
        self.assertEqual(prompts.roll_for_speech("00E00A0517"), "00 E 00 A 05 17")
        self.assertEqual(prompts.roll_for_speech("00a00a0501"), "00 A 00 A 05 01")
        self.assertEqual(prompts.roll_for_speech("123"), "12 3")
        self.assertEqual(prompts.roll_for_speech("R-AB1"), "R A B 1")

    def test_follow_up_lines(self):
        self.assertEqual(prompts.PROMPTS["en"]["follow_up"], "Anything else you would like to add?")
        self.assertEqual(prompts.PROMPTS["te"]["follow_up"], "ఇంకా ఏమైనా చెప్పాలా?")
        self.assertEqual(prompts.PROMPTS["hi"]["follow_up"], "क्या आप कुछ और बताना चाहेंगे?")

    def test_opening_texts(self):
        xml = client.get(f"/twiml-gather?{QUERY}&lang=en").text
        self.assertIn(
            "Hello, this is HITAM college. Roll number 00 E 00 A 05 17 was absent today. "
            "Please tell us the reason.",
            xml,
        )
        xml = client.get(f"/twiml-gather?{QUERY}&lang=te").text
        self.assertIn("Hello, this is HITAM college, about roll number 00 E 00 A 05 17.", xml)
        self.assertNotIn("automated call", xml)

    def test_openings_are_short(self):
        # The fixed wording, without the roll number: about 2.5 words per second
        self.assertLessEqual(len(prompts.OPENING_ENGLISH.replace("{roll}", "").split()), 15)
        self.assertLessEqual(len(prompts.INTRO_SHORT.replace("{roll}.", "").split()), 8)


class TestStoreMigration(unittest.TestCase):

    def test_old_database_gets_new_columns(self):
        folder = tempfile.mkdtemp()
        with patch.dict("os.environ", {"DATA_DIR": folder}):
            # A data/app.db made before the follow-up existed
            store._db_path().parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(store._db_path()) as conn:
                conn.execute(
                    "CREATE TABLE calls (id INTEGER PRIMARY KEY, call_sid TEXT UNIQUE, date TEXT, "
                    "roll TEXT, subject TEXT, section TEXT, department TEXT, faculty_email TEXT, "
                    "language TEXT, status TEXT, reason TEXT, needs_review INTEGER, original_text TEXT, "
                    "english_text TEXT, confidence TEXT, saved TEXT, updated_at TEXT, "
                    "UNIQUE (date, roll, subject))"
                )
            store.record_call_started("CA_MIG", "2026-08-02", "R1", "Math")
            self.assertTrue(
                store.save_first_part(
                    "CA_MIG", "2026-08-02", "R1", "Math", "A", "CSE", "en", "hello"
                )
            )
            self.assertEqual(store.get_call("CA_MIG")["first_part"], "hello")


if __name__ == "__main__":
    unittest.main()
