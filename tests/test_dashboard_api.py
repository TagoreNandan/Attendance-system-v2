"""Login, /start-calls, /results, worksheets and retry-pending."""

import logging
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.routes.dashboard import parse_rolls, parse_year
from app.services import store
from app.services.caller import place_call
from tests.helpers import FACULTY_EMAIL, FACULTY_SUBJECT, accounts_file_patch, logged_in_client


def student(roll, language="en", phone="910000000001", dept="CSE", section="A", year="3"):
    return {
        "roll": roll,
        "student_name": f"Student {roll}",
        "phone": phone,
        "department": dept,
        "section": section,
        "year": year,
        "language": language,
    }


ROSTER = {
    "00A00A0501": student("00A00A0501", "te"),
    "00A00A0502": student("00A00A0502"),
    "00A00A0503": student("00A00A0503", phone=""),
    "00A00A0504": student("00A00A0504", dept="ECE"),
}

REQUEST = {
    "subject": "Ignored - comes from login",
    "department": "CSE",
    "section": "A",
    "year": "B.Tech 3rd Year",
    "date": "2026-03-05",
    "rolls": [
        "00a00a0501",
        "00A00A0501",
        "00A00A0502",
        "00A00A0503",
        "00A00A0504",
        "NOPE",
        "bad roll!",
    ],
}


class TestLogin(unittest.TestCase):

    def test_protected_routes_need_login(self):
        client = TestClient(app)
        for method, path in (
            ("post", "/start-calls"),
            ("get", "/results"),
            ("get", "/api/worksheets"),
            ("get", "/api/worksheets/x"),
            ("post", "/api/retry-pending"),
            ("get", "/api/pending-count"),
            ("get", "/api/me"),
        ):
            response = client.request(method.upper(), path)
            self.assertEqual(response.status_code, 401, path)

    def test_login_sets_session_and_logout_clears_it(self):
        client = logged_in_client()
        self.assertEqual(client.get("/api/me").json()["subject"], FACULTY_SUBJECT)
        self.assertEqual(client.post("/api/logout").status_code, 200)
        self.assertEqual(client.get("/api/me").status_code, 401)

    def test_wrong_password(self):
        client = TestClient(app)
        with accounts_file_patch():
            response = client.post("/api/login", json={"email": FACULTY_EMAIL, "password": "wrong"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(client.get("/api/me").status_code, 401)

    def test_api_docs_disabled_by_default(self):
        client = TestClient(app)
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(client.get(path).status_code, 404, path)

    def test_removed_test_call_route(self):
        client = logged_in_client()
        self.assertEqual(
            client.post("/start-transcription-test-call", json={"phone": "1"}).status_code, 404
        )


class TestStartCalls(unittest.TestCase):

    def setUp(self):
        self.client = logged_in_client()

    def test_batch(self):
        sids = iter(["CA_B1", "CA_B2"])
        with (
            patch("app.routes.dashboard.load_roster", return_value=ROSTER) as roster,
            patch(
                "app.routes.dashboard.place_call",
                side_effect=lambda *a, **k: {"sid": next(sids), "error": None},
            ) as call,
        ):
            response = self.client.post("/start-calls", json=REQUEST)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        statuses = {r["roll"]: r["status"] for r in body["results"]}
        self.assertEqual(
            statuses,
            {
                "00A00A0501": "Calling",
                "00A00A0502": "Calling",
                "00A00A0503": "No Number",
                "00A00A0504": "Mismatch (Dept/Section/Year)",
                "NOPE": "Invalid Roll",
                "BAD ROLL!": "Invalid Roll",
            },
        )
        self.assertEqual(body["date"], "2026-03-05")
        roster.assert_called_once()  # roster read once for the whole batch
        self.assertEqual(call.call_count, 2)
        # Subject comes from the login, date from the dashboard
        self.assertEqual(
            call.call_args_list[0][0],
            ("910000000001", "00A00A0501", FACULTY_SUBJECT, "A", "CSE", "2026-03-05", "te"),
        )
        self.assertNotIn("phone", str(body))

        saved = store.get_call("CA_B1")
        self.assertEqual(saved["language"], "te")
        self.assertEqual(saved["faculty_email"], FACULTY_EMAIL)

        results = self.client.get("/results?date=2026-03-05").json()
        self.assertEqual(results["00A00A0501"]["status"], "Calling")
        self.assertEqual(results["00A00A0501"]["language"], "te")

    def test_twilio_error_is_reported(self):
        with (
            patch("app.routes.dashboard.load_roster", return_value=ROSTER),
            patch(
                "app.routes.dashboard.place_call",
                return_value={"sid": None, "error": "unverified number"},
            ),
        ):
            response = self.client.post("/start-calls", json=dict(REQUEST, rolls=["00A00A0502"]))
        self.assertEqual(response.json()["results"][0]["status"], "Twilio Error: unverified number")

    def test_bad_date(self):
        with patch("app.routes.dashboard.load_roster", return_value=ROSTER):
            response = self.client.post("/start-calls", json=dict(REQUEST, date="05/03/2026"))
        self.assertEqual(response.status_code, 400)

    def test_roster_problem_returns_503(self):
        from app.services.sheets import SheetsConfigError

        with patch(
            "app.routes.dashboard.load_roster",
            side_effect=SheetsConfigError("MASTER_SHEET_ID is not set"),
        ):
            response = self.client.post("/start-calls", json=REQUEST)
        self.assertEqual(response.status_code, 503)
        self.assertIn("MASTER_SHEET_ID", response.json()["detail"])

    def test_parse_helpers(self):
        self.assertEqual(parse_rolls("a1, A1\nb2  c3"), ["A1", "B2", "C3"])
        self.assertEqual(parse_year("B.Tech 4th Year"), "4")
        self.assertEqual(parse_year(""), "")


class TestWorksheetRoutes(unittest.TestCase):

    def setUp(self):
        self.client = logged_in_client()

    def test_list_and_get(self):
        with patch(
            "app.routes.dashboard.list_all_sheets",
            return_value=[{"title": "2026-03-05_CSE_Math_A"}],
        ):
            self.assertEqual(
                self.client.get("/api/worksheets").json()[0]["title"], "2026-03-05_CSE_Math_A"
            )
        with patch("app.routes.dashboard.get_sheet_data", return_value=None):
            self.assertEqual(self.client.get("/api/worksheets/nope").status_code, 404)

    def test_retry_pending(self):
        with patch(
            "app.routes.dashboard.sheet_writer.retry_pending",
            return_value={"saved": 2, "still_pending": 0},
        ):
            response = self.client.post("/api/retry-pending")
        self.assertEqual(response.json(), {"saved": 2, "still_pending": 0})


class TestPlaceCall(unittest.TestCase):

    @patch.dict("os.environ", {"TWILIO_TRIAL_MODE": "false"})
    def test_request_and_logging(self):
        response = MagicMock(status_code=201)
        response.json.return_value = {"sid": "CA_PLACE_1", "to": "+910000000001"}
        with (
            patch("app.services.caller.requests.post", return_value=response) as post,
            self.assertLogs("app.services.caller", level=logging.INFO) as logs,
        ):
            result = place_call(
                "910000000001", "00A00A0501", "Data Science", "A", "CSE", "2026-03-05"
            )

        self.assertEqual(result, {"sid": "CA_PLACE_1", "error": None})
        data = post.call_args[1]["data"]
        self.assertEqual(data["To"], "+910000000001")
        self.assertTrue(data["Url"].startswith("https://example.test/twiml-gather?"))
        self.assertIn("subject=Data%20Science", data["Url"])
        self.assertIn("date=2026-03-05", data["Url"])
        self.assertIn("lang=en", data["Url"])
        self.assertTrue(data["StatusCallback"].startswith("https://example.test/call-status?"))
        self.assertIn("roll=00A00A0501", data["StatusCallback"])
        self.assertEqual(data["StatusCallbackMethod"], "POST")
        self.assertEqual(data["Timeout"], 30)
        self.assertIn("timeout", post.call_args[1])
        log_text = "\n".join(logs.output)
        self.assertIn("CA_PLACE_1", log_text)
        self.assertNotIn("9000000001", log_text)  # phone number never logged

    def test_twilio_error(self):
        response = MagicMock(status_code=400)
        response.json.return_value = {"code": 21219, "message": "The number is unverified"}
        with patch("app.services.caller.requests.post", return_value=response):
            result = place_call("910000000001", "R1", "Math", "A", "CSE", "2026-03-05")
        self.assertEqual(result, {"sid": None, "error": "The number is unverified"})


if __name__ == "__main__":
    unittest.main()
