"""A0: /gather-action must answer Twilio at once, even if Google Sheets is slow."""

import asyncio
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

from app.main import app
from app.services import sheets, store

SLOW_WRITE_SECONDS = 20


async def call_app(path, form):
    """Run the ASGI app directly and record when the response body was sent.

    TestClient waits for background tasks before returning, so it cannot show
    when Twilio would actually receive the reply.
    """
    body = urlencode(form).encode()
    path_only, _, query = path.partition("?")
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": path_only,
        "raw_path": path_only.encode(),
        "root_path": "",
        "query_string": query.encode(),
        "scheme": "https",
        "server": ("example.test", 443),
        "client": ("127.0.0.1", 1234),
        "headers": [
            (b"host", b"example.test"),
            (b"content-type", b"application/x-www-form-urlencoded"),
            (b"content-length", str(len(body)).encode()),
        ],
    }
    sent = {"body": b"", "body_sent_at": None}
    received = False

    async def receive():
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)

    async def send(message):
        if message["type"] == "http.response.body":
            sent["body"] += message.get("body", b"")
            if not message.get("more_body") and sent["body_sent_at"] is None:
                sent["body_sent_at"] = time.monotonic()

    started = time.monotonic()
    task = asyncio.ensure_future(app(scope, receive, send))
    return started, sent, task


class TestGatherRespondsImmediately(unittest.TestCase):

    def setUp(self):
        sheets._worksheet_cache.clear()

    def check_slow_write(self, path, form, call_sid):
        """Post with a 20-second sheet write; the TwiML must still go out at once."""
        release = threading.Event()
        written = threading.Event()
        sheet = MagicMock()

        def slow_append(row, *args, **kwargs):
            # Simulates a Sheets API call that takes 20 seconds; the test
            # releases it early once the response has been checked.
            release.wait(timeout=SLOW_WRITE_SECONDS)
            written.set()

        sheet.append_row.side_effect = slow_append

        async def scenario():
            with patch("app.services.sheets.create_daily_sheet", return_value=sheet):
                started, sent, task = await call_app(path, form)
                # Wait until the response body has gone out
                while sent["body_sent_at"] is None:
                    await asyncio.sleep(0.01)
                    self.assertLess(time.monotonic() - started, 2, "TwiML was not sent quickly")

                self.assertLess(sent["body_sent_at"] - started, 1.0)
                self.assertIn(b"<Hangup", sent["body"])
                self.assertIn(b"Thank you", sent["body"])
                self.assertFalse(written.is_set(), "row should still be being written")
                self.assertEqual(store.get_call(call_sid)["status"], "Processing")

                release.set()
                await asyncio.wait_for(task, timeout=5)

        asyncio.run(scenario())

        self.assertTrue(written.is_set())
        sheet.append_row.assert_called_once()
        saved = store.get_call(call_sid)
        self.assertEqual(saved["status"], "Completed")
        self.assertEqual(saved["reason"], "SICK")
        self.assertEqual(saved["saved"], "saved")
        return sheet.append_row.call_args[0][0]

    def test_slow_sheet_write_does_not_delay_twiml(self):
        self.check_slow_write(
            "/gather-action?roll=201&subject=Math&section=A&department=CSE",
            {"CallSid": "CA_SLOW_1", "SpeechResult": "He has fever"},
            "CA_SLOW_1",
        )

    def test_follow_up_answer_also_returns_at_once(self):
        # With the follow-up question, the row is written after the second answer
        store.save_first_part(
            "CA_SLOW_2", "2026-01-02", "202", "Math", "A", "CSE", "en", "He has fever"
        )
        with patch.dict("os.environ", {"FOLLOW_UP_ENABLED": "true"}):
            row = self.check_slow_write(
                "/gather-action?roll=202&subject=Math&section=A&department=CSE&date=2026-01-02&lang=en&stage=2",
                {"CallSid": "CA_SLOW_2", "SpeechResult": "since Monday night"},
                "CA_SLOW_2",
            )
        self.assertEqual(row[5], "He has fever since Monday night")


class TestSheetWriterRetries(unittest.TestCase):

    def test_retries_then_queues_and_retry_pending_saves(self):
        from app.services import sheet_writer

        with patch(
            "app.services.sheets.append_row", side_effect=RuntimeError("Sheets down")
        ) as failing:
            outcome = sheet_writer.save_row(
                "2026-01-01_CSE_Math_A", ["301", "Math"], sleep=lambda s: None
            )
        self.assertEqual(outcome, "queued")
        self.assertEqual(failing.call_count, 4)  # first try + 3 retries
        self.assertGreaterEqual(sheet_writer.pending_count(), 1)

        with patch("app.services.sheets.append_row") as working:
            result = sheet_writer.retry_pending()
        self.assertGreaterEqual(result["saved"], 1)
        self.assertEqual(result["still_pending"], 0)
        working.assert_any_call("2026-01-01_CSE_Math_A", ["301", "Math"])
        self.assertEqual(sheet_writer.pending_count(), 0)

    def test_succeeds_after_one_failure(self):
        from app.services import sheet_writer

        with patch(
            "app.services.sheets.append_row", side_effect=[RuntimeError("blip"), None]
        ) as flaky:
            outcome = sheet_writer.save_row("S", ["1"], sleep=lambda s: None)
        self.assertEqual(outcome, "saved")
        self.assertEqual(flaky.call_count, 2)


if __name__ == "__main__":
    unittest.main()
