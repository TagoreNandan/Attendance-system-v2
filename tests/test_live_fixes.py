"""Fixes after the first live test: subject in the call URL, voicemail
detection, startup line. Twilio and Sheets are mocked."""

import json
import logging
import re
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from app.main import app, startup_line
from app.nlp.classifier import voicemail_phrase
from app.security import require_faculty
from app.services import experiment_log, sheets, store
from tests.helpers import FACULTY_SUBJECT, logged_in_client

client = TestClient(app)
COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}

ROSTER = {
    "00A00A0601": {
        "roll": "00A00A0601",
        "student_name": "",
        "phone": "910000000006",
        "department": "CSE",
        "section": "A",
        "year": "3",
        "language": "en",
    },
}


class SheetMock:
    def __enter__(self):
        sheets._worksheet_cache.clear()
        self.sheet = MagicMock()
        self.patcher = patch("app.services.sheets.create_daily_sheet", return_value=self.sheet)
        self.create = self.patcher.start()
        return self

    def __exit__(self, *exc):
        self.patcher.stop()

    @property
    def rows(self):
        return [c[0][0] for c in self.sheet.append_row.call_args_list]


def twilio_created(sid):
    response = MagicMock(status_code=201)
    response.json.return_value = {"sid": sid}
    return response


def path_of(url):
    """https://example.test/x?y -> /x?y (what the test client needs)."""
    parts = urlsplit(url.replace("&amp;", "&"))
    return f"{parts.path}?{parts.query}"


class TestSubjectReachesCallAndSheet(unittest.TestCase):

    def test_logged_in_subject_flows_to_url_and_sheet_name(self):
        session = logged_in_client()
        with (
            patch("app.routes.dashboard.load_roster", return_value=ROSTER),
            patch(
                "app.services.caller.requests.post", return_value=twilio_created("CA_SUBJ_1")
            ) as post,
        ):
            # The browser does not send a subject (and a wrong one is ignored)
            body = session.post(
                "/start-calls",
                json={
                    "subject": "UNKNOWN",
                    "department": "CSE",
                    "section": "A",
                    "year": "B.Tech 3rd Year",
                    "date": "2026-05-01",
                    "rolls": ["00a00a0601"],
                },
            ).json()

        self.assertEqual(body["results"][0]["status"], "Calling")
        call_url = post.call_args[1]["data"]["Url"]
        self.assertEqual(parse_qs(urlsplit(call_url).query)["subject"], [FACULTY_SUBJECT])
        status_url = post.call_args[1]["data"]["StatusCallback"]
        self.assertEqual(parse_qs(urlsplit(status_url).query)["subject"], [FACULTY_SUBJECT])
        self.assertEqual(store.get_call("CA_SUBJ_1")["subject"], FACULTY_SUBJECT)

        # Follow the call: Twilio fetches the TwiML, then posts the reply
        twiml = client.post(
            path_of(call_url), data={"CallSid": "CA_SUBJ_1", "AnsweredBy": "human"}
        ).text
        action_url = re.search(r'<Gather action="([^"]+)"', twiml).group(1)
        self.assertIn(f"subject={FACULTY_SUBJECT}", action_url)

        with SheetMock() as sheet:
            client.post(
                path_of(action_url), data={"CallSid": "CA_SUBJ_1", "SpeechResult": "He has fever"}
            )
        sheet.create.assert_called_once_with(f"2026-05-01_CSE_{FACULTY_SUBJECT}_A")
        self.assertEqual(sheet.rows[0][COLUMN["subject"]], FACULTY_SUBJECT)

    def test_missing_url_details_are_taken_from_the_saved_call(self):
        store.record_call_started(
            "CA_SUBJ_2", "2026-05-02", "00A00A0602", "Physics", "B", "ECE", "t@x", "en"
        )
        with SheetMock() as sheet:
            client.post(
                "/gather-action?roll=00A00A0602&lang=en",
                data={"CallSid": "CA_SUBJ_2", "SpeechResult": "He has fever"},
            )
        sheet.create.assert_called_once_with("2026-05-02_ECE_Physics_B")

    def test_account_without_subject_cannot_start_calls(self):
        # Pretend the logged-in account has a blank subject
        app.dependency_overrides[require_faculty] = lambda: {
            "email": "x@y",
            "name": "X",
            "subject": " ",
        }
        try:
            with patch("app.routes.dashboard.load_roster", return_value=ROSTER):
                response = client.post("/start-calls", json={"rolls": ["00A00A0601"]})
        finally:
            app.dependency_overrides.clear()
        self.assertEqual(response.status_code, 400)
        self.assertIn("no subject", response.json()["detail"])


class TestAnsweringMachine(unittest.TestCase):

    QUERY = "roll=00A00A0603&subject=Math&section=A&department=CSE&date=2026-05-03&lang=te"

    @patch.dict("os.environ", {"TWILIO_TRIAL_MODE": "false"})
    def test_place_call_asks_for_machine_detection(self):
        from app.services.caller import place_call

        with patch(
            "app.services.caller.requests.post", return_value=twilio_created("CA_AMD_0")
        ) as post:
            place_call("910000000006", "00A00A0603", "Math", "A", "CSE", "2026-05-03", "en")
        data = post.call_args[1]["data"]
        self.assertEqual(data["MachineDetection"], "Enable")
        self.assertEqual(data["MachineDetectionTimeout"], 10)

    def test_machine_or_fax_hangs_up_and_saves_voicemail_row(self):
        for index, answered_by in enumerate(("machine_start", "fax", "machine_end_beep")):
            call_sid = f"CA_AMD_{index}"
            roll = f"00A00A07{index}"
            store.record_call_started(call_sid, "2026-05-03", roll, "Math", "A", "CSE", "t@x", "te")
            with SheetMock() as sheet:
                response = client.post(
                    f"/twiml-gather?{self.QUERY.replace('00A00A0603', roll)}",
                    data={"CallSid": call_sid, "AnsweredBy": answered_by},
                )
                # The status callback that follows adds nothing
                client.post(
                    f"/call-status?{self.QUERY.replace('00A00A0603', roll)}",
                    data={"CallSid": call_sid, "CallStatus": "completed"},
                )

            self.assertIn("<Hangup", response.text)
            self.assertNotIn("<Say", response.text)
            self.assertNotIn("<Gather", response.text)
            self.assertEqual(len(sheet.rows), 1, answered_by)
            row = sheet.rows[0]
            self.assertEqual(row[COLUMN["call_status"]], "VOICEMAIL")
            self.assertEqual(row[COLUMN["reason"]], "NO_RESPONSE")
            self.assertEqual(row[COLUMN["original_transcript"]], "")
            self.assertEqual(store.get_call(call_sid)["status"], "Voicemail")

    def test_human_and_unknown_continue_the_call(self):
        for answered_by in ("human", "unknown", ""):
            response = client.post(
                f"/twiml-gather?{self.QUERY}",
                data={"CallSid": "CA_AMD_HUMAN", "AnsweredBy": answered_by},
            )
            self.assertIn("<Gather", response.text, answered_by)
            self.assertIn('language="te-IN"', response.text)


class TestVoicemailPhrases(unittest.TestCase):

    def test_phrases(self):
        self.assertIsNotNone(voicemail_phrase("The number you are calling is switched off"))
        self.assertIsNotNone(voicemail_phrase("Please record your message at the tone"))
        self.assertIsNotNone(
            voicemail_phrase("", "The subscriber is not reachable, please try again later")
        )
        self.assertIsNotNone(voicemail_phrase("आप जिस नंबर पर कॉल कर रहे हैं वह स्विच ऑफ है"))
        self.assertIsNotNone(voicemail_phrase("మీరు కాల్ చేస్తున్న వ్యక్తి అందుబాటులో లేరు"))
        self.assertIsNone(voicemail_phrase("He has fever and is not well"))
        self.assertIsNone(voicemail_phrase("We went to a wedding", None))

    def test_voicemail_transcript_is_saved_as_voicemail(self):
        text = "The number you are calling is not reachable. Please try again later."
        with SheetMock() as sheet:
            client.post(
                "/gather-action?roll=00A00A0604&subject=Math&section=A&department=CSE&lang=en",
                data={"CallSid": "CA_VM_TEXT", "SpeechResult": text},
            )
        row = sheet.rows[0]
        self.assertEqual(row[COLUMN["call_status"]], "VOICEMAIL")
        self.assertEqual(row[COLUMN["reason"]], "NO_RESPONSE")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")
        self.assertEqual(row[COLUMN["original_transcript"]], text)  # kept for checking
        self.assertEqual(store.get_call("CA_VM_TEXT")["status"], "Voicemail")

        # Not a parent's reply, so not part of the experiment results
        log = experiment_log.results_file()
        ids = (
            [json.loads(line)["id"] for line in log.read_text(encoding="utf-8").splitlines()]
            if log.exists()
            else []
        )
        self.assertNotIn("CA_VM_TEXT", ids)

    def test_translated_voicemail_is_caught(self):
        with (
            SheetMock() as sheet,
            patch(
                "app.services.sarvam.translate_to_english",
                return_value="The person you are calling is not available",
            ),
        ):
            client.post(
                "/gather-action?roll=00A00A0605&subject=Math&section=A&department=CSE&lang=te",
                data={
                    "CallSid": "CA_VM_TE",
                    "SpeechResult": "మీరు కాల్ చేస్తున్న వ్యక్తి స్పందించడం లేదు",
                },
            )
        self.assertEqual(sheet.rows[0][COLUMN["call_status"]], "VOICEMAIL")


class TestStartupAndPending(unittest.TestCase):

    def test_startup_line(self):
        line = startup_line()
        self.assertRegex(
            line,
            r"^Attendance server ready \| build: \d{4}-\d{2}-\d{2} \d{2}:\d{2} "
            r"\| languages: en, te, hi \| recording: off \| signature check: off "
            r"\| twilio: trial mode \| webhooks: off$",
        )
        with patch.dict(
            "os.environ",
            {
                "VALIDATE_TWILIO_SIGNATURE": "true",
                "RECORDING_ENABLED": "true",
                "TWILIO_TRIAL_MODE": "false",
            },
        ):
            self.assertTrue(
                startup_line().endswith(
                    "| recording: on | signature check: on | twilio: full mode | webhooks: both (WEBHOOK_SECRET missing!)"
                )
            )

    def test_startup_line_is_logged_when_server_starts(self):
        with (
            patch("app.main._retry_pending_rows"),
            self.assertLogs("app.main", logging.INFO) as logs,
        ):
            with TestClient(app):
                pass
        self.assertIn("Attendance server ready | build:", "\n".join(logs.output))

    def test_pending_count(self):
        with patch("app.routes.dashboard.sheet_writer.pending_count", return_value=3):
            self.assertEqual(logged_in_client().get("/api/pending-count").json(), {"pending": 3})


if __name__ == "__main__":
    unittest.main()
