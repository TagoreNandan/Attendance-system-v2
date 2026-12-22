"""Twilio trial accounts: limited call parameters, fallback retry, and calls
that never get a status callback. All Twilio and Sheets calls are mocked."""

import logging
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from app.services import caller, sheets, store
from app.services.replies import close_stale_calls

COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}
TRIAL_ERROR = {
    "code": 21236,
    "message": "Invalid or disallowed parameters provided - "
    "trial accounts have limited parameter access",
}


def twilio_response(status, body):
    response = MagicMock(status_code=status)
    response.json.return_value = body
    return response


def call_once():
    return caller.place_call("910000000001", "00A00A0801", "Math", "A", "CSE", "2026-06-01", "te")


class TestCallParameters(unittest.TestCase):

    def setUp(self):
        caller.reset_state()
        self.addCleanup(caller.reset_state)

    def sent(self, post):
        return [c[1]["data"] for c in post.call_args_list]

    def test_trial_mode_is_the_default(self):
        self.assertTrue(caller.trial_mode())

    def test_trial_mode_sends_only_four_parameters(self):
        with patch(
            "app.services.caller.requests.post", return_value=twilio_response(201, {"sid": "CA_T1"})
        ) as post:
            result = call_once()
        self.assertEqual(result, {"sid": "CA_T1", "error": None})
        data = self.sent(post)[0]
        self.assertEqual(set(data), {"To", "From", "Url", "StatusCallback"})
        self.assertIn("lang=te", data["Url"])
        self.assertTrue(data["StatusCallback"].startswith("https://example.test/call-status?"))

    @patch.dict("os.environ", {"TWILIO_TRIAL_MODE": "false"})
    def test_full_mode_sends_extra_parameters(self):
        with patch(
            "app.services.caller.requests.post", return_value=twilio_response(201, {"sid": "CA_F1"})
        ) as post:
            call_once()
        data = self.sent(post)[0]
        self.assertEqual(data["MachineDetection"], "Enable")
        self.assertEqual(data["MachineDetectionTimeout"], 10)
        self.assertEqual(data["Timeout"], 30)
        self.assertEqual(data["StatusCallbackMethod"], "POST")

    def test_trial_error_retries_with_minimal_set_and_remembers_it(self):
        responses = [
            twilio_response(400, TRIAL_ERROR),
            twilio_response(201, {"sid": "CA_T2"}),
            twilio_response(201, {"sid": "CA_T3"}),
        ]
        with (
            patch("app.services.caller.requests.post", side_effect=responses) as post,
            self.assertLogs("app.services.caller", level=logging.INFO) as logs,
        ):
            first = call_once()
            second = call_once()

        self.assertEqual(first["sid"], "CA_T2")
        self.assertEqual(second["sid"], "CA_T3")
        sent = self.sent(post)
        self.assertEqual(
            len(sent), 3
        )  # retry once, then the next call goes straight to the small set
        self.assertIn("StatusCallback", sent[0])
        self.assertEqual(set(sent[1]), {"To", "From", "Url"})
        self.assertEqual(set(sent[2]), {"To", "From", "Url"})
        accepted = [line for line in logs.output if "accepted calls with parameters" in line]
        self.assertEqual(len(accepted), 1)  # logged once, not per call
        self.assertIn("To, From, Url", accepted[0])

    def test_working_set_is_logged_once(self):
        with (
            patch(
                "app.services.caller.requests.post",
                return_value=twilio_response(201, {"sid": "CA_T4"}),
            ),
            self.assertLogs("app.services.caller", level=logging.INFO) as logs,
        ):
            call_once()
            call_once()
        accepted = [line for line in logs.output if "accepted calls with parameters" in line]
        self.assertEqual(len(accepted), 1)
        self.assertIn("To, From, Url, StatusCallback", accepted[0])

    def test_other_errors_are_not_retried(self):
        error = {"code": 21219, "message": "The number +91... is unverified"}
        with patch(
            "app.services.caller.requests.post", return_value=twilio_response(400, error)
        ) as post:
            result = call_once()
        self.assertEqual(post.call_count, 1)
        self.assertEqual(result["sid"], None)
        self.assertIn("unverified", result["error"])

    def test_minimal_set_also_refused(self):
        with patch(
            "app.services.caller.requests.post", return_value=twilio_response(400, TRIAL_ERROR)
        ) as post:
            result = call_once()
        self.assertEqual(post.call_count, 2)  # only one retry
        self.assertIn("trial accounts", result["error"])
        self.assertFalse(caller._use_minimal)

    @patch.dict("os.environ", {"TWILIO_TRIAL_MODE": "false"})
    def test_full_mode_does_not_fall_back(self):
        with patch(
            "app.services.caller.requests.post", return_value=twilio_response(400, TRIAL_ERROR)
        ) as post:
            result = call_once()
        self.assertEqual(post.call_count, 1)
        self.assertIsNone(result["sid"])


def make_old(call_sid, seconds=200):
    """Pretend the call was last updated `seconds` ago."""
    from datetime import datetime, timedelta

    old = (datetime.now() - timedelta(seconds=seconds)).isoformat(timespec="seconds")
    with sqlite3.connect(store._db_path()) as conn:
        conn.execute("UPDATE calls SET updated_at = ? WHERE call_sid = ?", (old, call_sid))


class TestStaleCalls(unittest.TestCase):

    def setUp(self):
        sheets._worksheet_cache.clear()
        self.sheet = MagicMock()
        patcher = patch("app.services.sheets.create_daily_sheet", return_value=self.sheet)
        patcher.start()
        self.addCleanup(patcher.stop)

    def rows_for(self, call_sid):
        rows = [c[0][0] for c in self.sheet.append_row.call_args_list]
        return [r for r in rows if r[COLUMN["call_sid"]] == call_sid]

    def test_call_without_reply_or_status_is_closed_after_3_minutes(self):
        store.record_call_started(
            "CA_STALE_1", "2026-06-02", "00A00A0901", "Math", "A", "CSE", "t@x", "te"
        )
        make_old("CA_STALE_1")
        store.record_call_started(
            "CA_FRESH_1", "2026-06-02", "00A00A0902", "Math", "A", "CSE", "t@x", "en"
        )

        close_stale_calls()
        close_stale_calls()  # running again changes nothing

        rows = self.rows_for("CA_STALE_1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][COLUMN["reason"]], "NO_RESPONSE")
        self.assertEqual(rows[0][COLUMN["call_status"]], "NO_STATUS")
        self.assertEqual(rows[0][COLUMN["language"]], "te")
        # The live status table reads this
        results = store.results_for("t@x", "2026-06-02")
        self.assertEqual(results["00A00A0901"]["status"], "No response")
        self.assertEqual(results["00A00A0901"]["reason"], "NO_RESPONSE")
        # A call started a moment ago is left alone
        self.assertEqual(results["00A00A0902"]["status"], "Calling")
        self.assertEqual(self.rows_for("CA_FRESH_1"), [])

    def test_answered_call_is_not_closed(self):
        store.record_call_started(
            "CA_STALE_2", "2026-06-02", "00A00A0903", "Math", "A", "CSE", "t@x", "en"
        )
        store.save_result("CA_STALE_2", status="Completed", reason="SICK")
        make_old("CA_STALE_2")
        self.assertEqual(close_stale_calls(), 0)
        self.assertEqual(self.rows_for("CA_STALE_2"), [])

    def test_voicemail_phrase_still_caught_in_trial_mode(self):
        from fastapi.testclient import TestClient

        from app.main import app

        self.assertTrue(caller.trial_mode())
        TestClient(app).post(
            "/gather-action?roll=00A00A0904&subject=Math&section=A&department=CSE&lang=en",
            data={
                "CallSid": "CA_TRIAL_VM",
                "SpeechResult": "The person you are calling is switched off",
            },
        )
        row = self.rows_for("CA_TRIAL_VM")[0]
        self.assertEqual(row[COLUMN["call_status"]], "VOICEMAIL")
        self.assertEqual(row[COLUMN["reason"]], "NO_RESPONSE")


if __name__ == "__main__":
    unittest.main()
