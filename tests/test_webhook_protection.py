"""Webhook protection: secret URL (/hooks/<secret>/...), X-Twilio-Signature,
and the four WEBHOOK_PROTECTION modes. Twilio and Sheets are mocked."""

import logging
import os
import re
import unittest
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

import config
import legacy_routes
import security
from main import app, startup_line
from services import caller, sheets

client = TestClient(app)
SECRET = "s3cr3t-Webhook_Value-0123456789abcdefghijklmnop"
TOKEN = "tok-123"
QUERY = "roll=R1&subject=Math&section=A&department=CSE&date=2026-12-23&lang=en"
FORM = {"CallSid": "CA_WH", "CallStatus": "ringing"}


def env(mode="both", trial="true", **extra):
    values = {"VALIDATE_TWILIO_SIGNATURE": "true", "WEBHOOK_PROTECTION": mode, "TWILIO_TRIAL_MODE": trial,
              "WEBHOOK_SECRET": SECRET, "TWILIO_TOKEN": TOKEN}
    values.update(extra)
    return patch.dict("os.environ", values)


def sign(path, params, token=TOKEN):
    return RequestValidator(token).compute_signature("https://example.test" + path, params)


def post(path, signature=None, data=FORM):
    headers = {"X-Twilio-Signature": signature} if signature else {}
    return client.post(path, data=data, headers=headers)


SECRET_PATH = f"/hooks/{SECRET}/call-status?{QUERY}"
PLAIN_PATH = f"/call-status?{QUERY}"
WRONG_PATH = f"/hooks/not-the-secret/call-status?{QUERY}"


class TestModeBoth(unittest.TestCase):
    """Default mode: secret URL, plus a valid signature (or none on trial)."""

    def test_default_mode_is_both(self):
        with patch.dict("os.environ", {"VALIDATE_TWILIO_SIGNATURE": "true"}):
            os.environ.pop("WEBHOOK_PROTECTION", None)
            self.assertEqual(config.webhook_protection(), "both")
        with env(mode="nonsense"):
            self.assertEqual(config.webhook_protection(), "both")

    def test_secret_without_signature_on_trial(self):
        with env():
            self.assertEqual(post(SECRET_PATH).status_code, 204)

    def test_secret_and_valid_signature(self):
        with env():
            self.assertEqual(post(SECRET_PATH, sign(SECRET_PATH, FORM)).status_code, 204)

    def test_secret_and_wrong_signature(self):
        with env():
            self.assertEqual(post(SECRET_PATH, "wrong").status_code, 403)

    def test_wrong_or_missing_secret(self):
        with env():
            self.assertEqual(post(WRONG_PATH, sign(WRONG_PATH, FORM)).status_code, 403)
            # The old path is not accepted, even with a valid signature
            self.assertEqual(post(PLAIN_PATH, sign(PLAIN_PATH, FORM)).status_code, 403)

    def test_paid_account_needs_signature(self):
        with env(trial="false"), self.assertLogs("security", logging.WARNING) as logs:
            self.assertEqual(post(SECRET_PATH).status_code, 403)
        text = "\n".join(logs.output)
        self.assertIn("no X-Twilio-Signature header (headers received:", text)
        self.assertIn("content-type", text)          # header names ...
        self.assertNotIn("application/x-www-form-urlencoded", text)  # ... not values
        with env(trial="false"):
            self.assertEqual(post(SECRET_PATH, sign(SECRET_PATH, FORM)).status_code, 204)

    def test_secret_not_configured(self):
        with env(WEBHOOK_SECRET=""), self.assertLogs("security", logging.WARNING) as logs:
            self.assertEqual(post(SECRET_PATH).status_code, 403)
        self.assertIn("WEBHOOK_SECRET not set", "\n".join(logs.output))

    def test_secret_compared_in_constant_time(self):
        with env(), patch("security.hmac.compare_digest", wraps=security.hmac.compare_digest) as compare:
            post(SECRET_PATH)
        compare.assert_called_once()


class TestModeSecretUrl(unittest.TestCase):

    def test_secret_is_enough(self):
        with env(mode="secret_url", trial="false"):
            self.assertEqual(post(SECRET_PATH).status_code, 204)

    def test_present_signature_must_be_valid(self):
        with env(mode="secret_url"):
            self.assertEqual(post(SECRET_PATH, "wrong").status_code, 403)
            self.assertEqual(post(SECRET_PATH, sign(SECRET_PATH, FORM)).status_code, 204)

    def test_wrong_secret(self):
        with env(mode="secret_url"):
            self.assertEqual(post(WRONG_PATH).status_code, 403)
            self.assertEqual(post(PLAIN_PATH).status_code, 403)


class TestModeSignature(unittest.TestCase):

    def test_plain_path_with_valid_signature(self):
        with env(mode="signature"):
            self.assertEqual(post(PLAIN_PATH, sign(PLAIN_PATH, FORM)).status_code, 204)

    def test_missing_signature(self):
        with env(mode="signature"), self.assertLogs("security", logging.WARNING) as logs:
            self.assertEqual(post(PLAIN_PATH).status_code, 403)
        self.assertIn("no X-Twilio-Signature header", "\n".join(logs.output))

    def test_wrong_signature(self):
        with env(mode="signature"):
            self.assertEqual(post(PLAIN_PATH, "wrong").status_code, 403)

    def test_token_not_set(self):
        with env(mode="signature", TWILIO_TOKEN=""), self.assertLogs("security", logging.WARNING) as logs:
            self.assertEqual(post(PLAIN_PATH, sign(PLAIN_PATH, FORM)).status_code, 403)
        self.assertIn("TWILIO_TOKEN not set", "\n".join(logs.output))

    def test_token_read_at_request_time(self):
        # The token is set in the environment only now, long after import
        with env(mode="signature", TWILIO_TOKEN="set-after-import"):
            good = post(PLAIN_PATH, sign(PLAIN_PATH, FORM, token="set-after-import"))
            old = post(PLAIN_PATH, sign(PLAIN_PATH, FORM, token=TOKEN))
        self.assertEqual(good.status_code, 204)
        self.assertEqual(old.status_code, 403)


class TestModeOff(unittest.TestCase):

    def test_off(self):
        for values in ({"VALIDATE_TWILIO_SIGNATURE": "false"}, {"WEBHOOK_PROTECTION": "off"}):
            with env(**values):
                self.assertEqual(post(PLAIN_PATH).status_code, 204, values)
                self.assertEqual(post(SECRET_PATH).status_code, 204, values)


class TestEveryWebhookRoute(unittest.TestCase):
    """The same check runs on every Twilio route, including /call-status."""

    ROUTES = [("get", "/twiml-gather"), ("post", "/twiml-gather"), ("post", "/gather-action"),
              ("post", "/call-status"), ("post", "/recording-action")]

    def test_wrong_secret_rejected_everywhere(self):
        with env():
            for method, route in self.ROUTES:
                for path in (f"/hooks/wrong{route}?{QUERY}", f"{route}?{QUERY}"):
                    response = client.request(method.upper(), path, data=FORM if method == "post" else None)
                    self.assertEqual(response.status_code, 403, (method, path))

    def test_right_secret_accepted_everywhere(self):
        sheets._worksheet_cache.clear()
        with env(), patch("services.sheets.create_daily_sheet", return_value=MagicMock()):
            for method, route in self.ROUTES:
                path = f"/hooks/{SECRET}{route}?{QUERY}"
                response = client.request(method.upper(), path, data=dict(FORM, CallSid=f"CA_{route}")
                                          if method == "post" else None)
                self.assertNotEqual(response.status_code, 403, (method, route))

    def test_legacy_routes_use_the_same_check(self):
        legacy_app = FastAPI()
        legacy_app.include_router(legacy_routes.router)
        legacy_app.include_router(legacy_routes.router, prefix="/hooks/{webhook_secret}")
        legacy = TestClient(legacy_app)
        with env():
            self.assertEqual(legacy.post("/recording").status_code, 403)
            self.assertEqual(legacy.post("/hooks/wrong/recording").status_code, 403)
            self.assertEqual(legacy.post(f"/hooks/{SECRET}/recording").status_code, 200)


class TestGeneratedUrls(unittest.TestCase):

    def setUp(self):
        caller.reset_state()
        self.addCleanup(caller.reset_state)

    def test_call_urls_contain_the_secret(self):
        response = MagicMock(status_code=201)
        response.json.return_value = {"sid": "CA_URL"}
        with env(), patch("services.caller.requests.post", return_value=response) as post_call:
            caller.place_call("919000000001", "R1", "Math", "A", "CSE", "2026-12-23", "en")
        data = post_call.call_args[1]["data"]
        self.assertTrue(data["Url"].startswith(f"https://example.test/hooks/{SECRET}/twiml-gather?"))
        self.assertTrue(data["StatusCallback"].startswith(f"https://example.test/hooks/{SECRET}/call-status?"))

    def test_signature_mode_uses_plain_urls(self):
        response = MagicMock(status_code=201)
        response.json.return_value = {"sid": "CA_URL2"}
        with env(mode="signature"), patch("services.caller.requests.post", return_value=response) as post_call:
            caller.place_call("919000000001", "R1", "Math", "A", "CSE", "2026-12-23", "en")
        self.assertTrue(post_call.call_args[1]["data"]["Url"].startswith("https://example.test/twiml-gather?"))

    def test_no_call_without_secret(self):
        with env(WEBHOOK_SECRET=""), patch("services.caller.requests.post") as post_call:
            result = caller.place_call("919000000001", "R1", "Math", "A", "CSE", "2026-12-23", "en")
        post_call.assert_not_called()
        self.assertIn("WEBHOOK_SECRET", result["error"])

    def test_gather_and_record_actions_contain_the_secret(self):
        with env():
            xml = client.post(f"/hooks/{SECRET}/twiml-gather?{QUERY}", data={"CallSid": "CA_ACT"}).text
        action = re.search(r'<Gather action="([^"]+)"', xml).group(1)
        self.assertTrue(action.startswith(f"https://example.test/hooks/{SECRET}/gather-action?"))
        with env(RECORDING_ENABLED="true"):
            xml = client.post(f"/hooks/{SECRET}/twiml-gather?{QUERY.replace('lang=en', 'lang=auto')}",
                              data={"CallSid": "CA_REC"}).text
        self.assertIn(f"https://example.test/hooks/{SECRET}/recording-action?", xml)

    def test_signed_secret_url_round_trip(self):
        # Twilio signs the full URL, including /hooks/<secret>
        with env(trial="false"):
            path = f"/hooks/{SECRET}/twiml-gather?{QUERY}"
            response = post(path, sign(path, {"CallSid": "CA_RT"}), data={"CallSid": "CA_RT"})
        self.assertEqual(response.status_code, 200)


class TestSecretNeverLogged(unittest.TestCase):

    def test_rejection_logs_hide_the_secret(self):
        with env(), self.assertLogs("security", logging.WARNING) as logs:
            post(SECRET_PATH, "wrong")
            post(WRONG_PATH)
        text = "\n".join(logs.output)
        self.assertIn("/hooks/***/call-status", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("not-the-secret", text)
        self.assertNotIn("R1", text)  # no query string either

    def test_access_log_filter(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                                   ("127.0.0.1:5000", "POST", f"/hooks/{SECRET}/call-status?x=1", "1.1", 204), None)
        with env():
            security.SecretMaskFilter().filter(record)
        line = record.getMessage()
        self.assertNotIn(SECRET, line)
        self.assertIn("/hooks/***/call-status", line)

    def test_startup_line_shows_mode_not_secret(self):
        with env():
            line = startup_line()
        self.assertTrue(line.endswith("| webhooks: both"))
        self.assertNotIn(SECRET, line)
        with env(mode="secret_url", WEBHOOK_SECRET=""):
            self.assertTrue(startup_line().endswith("| webhooks: secret_url (WEBHOOK_SECRET missing!)"))


if __name__ == "__main__":
    unittest.main()
