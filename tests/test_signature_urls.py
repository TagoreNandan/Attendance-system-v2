"""Twilio signature validation with real signatures on URLs that carry a
query string, as Twilio sends them through ngrok. Network is mocked."""

import logging
import re
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app import config
from app.main import app
from app.services import caller, sheets

client = TestClient(app)
TOKEN = "sig-token"
# These tests check the signature itself, on the plain paths
SIGNED_ENV = {
    "VALIDATE_TWILIO_SIGNATURE": "true",
    "WEBHOOK_PROTECTION": "signature",
    "TWILIO_TOKEN": TOKEN,
}

CONTEXT = {
    "roll": "00A00A0501",
    "subject": "Advanced Engineering",
    "section": "A",
    "department": "CSE",
    "date": "2026-12-22",
    "lang": "te",
}
SPECIAL = dict(CONTEXT, subject="R&D / Lab #1 + Café", department="E&C")
CALL_FORM = {
    "CallSid": "CA_SIG_URL",
    "AccountSid": "ACtest",
    "From": "+15550000000",
    "To": "+910000000001",
    "CallStatus": "in-progress",
    "Direction": "outbound-api",
}


def sign(url, params):
    return RequestValidator(TOKEN).compute_signature(url, params)


def local_path(url):
    """https://example.test/x?y -> /x?y, keeping the query string exactly."""
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


class TestQueryStrings(unittest.TestCase):

    def setUp(self):
        patcher = patch.dict("os.environ", SIGNED_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        sheets._worksheet_cache.clear()

    def url(self, path, params):
        return f"{config.base_url()}{path}?{config.query_string(params)}"

    def test_query_string_round_trips(self):
        query = config.query_string(SPECIAL)
        self.assertNotIn("+", query.replace("%2B", ""))  # spaces are %20, never "+"
        self.assertIn("subject=R%26D%20%2F%20Lab%20%231%20%2B%20Caf%C3%A9", query)
        self.assertEqual({k: v[0] for k, v in parse_qs(query).items()}, SPECIAL)

    def test_get_twiml_gather(self):
        for context in (CONTEXT, SPECIAL):
            url = self.url("/twiml-gather", context)
            response = client.get(local_path(url), headers={"X-Twilio-Signature": sign(url, {})})
            self.assertEqual(response.status_code, 200, context["subject"])
            self.assertIn('language="te-IN"', response.text)

    def test_post_twiml_gather(self):
        for context in (CONTEXT, SPECIAL):
            url = self.url("/twiml-gather", context)
            response = client.post(
                local_path(url),
                data=CALL_FORM,
                headers={"X-Twilio-Signature": sign(url, CALL_FORM)},
            )
            self.assertEqual(response.status_code, 200, context["subject"])

    def test_post_gather_action(self):
        form = dict(
            CALL_FORM, CallSid="CA_SIG_ACTION", SpeechResult="మా అబ్బాయికి జ్వరం", Confidence="0.9"
        )
        url = self.url("/gather-action", dict(SPECIAL, attempt=1))
        with (
            patch("app.services.sheets.create_daily_sheet", return_value=MagicMock()),
            patch("app.services.sarvam.translate_to_english", return_value="Our son has fever"),
        ):
            response = client.post(
                local_path(url), data=form, headers={"X-Twilio-Signature": sign(url, form)}
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("<Hangup", response.text)

    def test_get_gather_action(self):
        url = self.url("/gather-action", dict(CONTEXT, attempt=1))
        response = client.get(local_path(url), headers={"X-Twilio-Signature": sign(url, {})})
        # The route only accepts POST; the point is that the signature check passed
        self.assertEqual(response.status_code, 405)

    def test_tampered_query_rejected(self):
        url = self.url("/twiml-gather", CONTEXT)
        signature = sign(url, CALL_FORM)
        for tampered in (
            url.replace("lang=te", "lang=hi"),
            url.replace("Advanced%20Engineering", "Other%20Subject"),
            url + "&extra=1",
        ):
            response = client.post(
                local_path(tampered), data=CALL_FORM, headers={"X-Twilio-Signature": signature}
            )
            self.assertEqual(response.status_code, 403, tampered)

    def test_reordered_or_re_encoded_query_rejected(self):
        # The check uses the raw query string; a different spelling of the
        # same values is a different URL for Twilio's signature
        url = self.url("/twiml-gather", CONTEXT)
        signature = sign(url, {})
        reordered = url.replace(
            "roll=00A00A0501&subject=Advanced%20Engineering",
            "subject=Advanced%20Engineering&roll=00A00A0501",
        )
        plus_spaces = url.replace("%20", "+")
        for other in (reordered, plus_spaces):
            response = client.get(local_path(other), headers={"X-Twilio-Signature": signature})
            self.assertEqual(response.status_code, 403, other)

    def test_url_signed_with_plus_spaces_is_accepted_as_sent(self):
        # Older call URLs used "+" for spaces; the raw query still validates
        url = (
            f"{config.base_url()}/twiml-gather?roll=00A00A0501&subject=Advanced+Engineering&lang=te"
        )
        response = client.get(local_path(url), headers={"X-Twilio-Signature": sign(url, {})})
        self.assertEqual(response.status_code, 200)

    def test_tampered_form_rejected(self):
        url = self.url("/gather-action", CONTEXT)
        form = dict(CALL_FORM, SpeechResult="He has fever")
        signature = sign(url, form)
        response = client.post(
            local_path(url),
            data=dict(form, SpeechResult="wedding"),
            headers={"X-Twilio-Signature": signature},
        )
        self.assertEqual(response.status_code, 403)

    def test_failure_log_has_no_personal_data(self):
        url = self.url("/twiml-gather", CONTEXT)
        signature = sign(url, {})
        bad = url.replace("%20", "+")
        with self.assertLogs("app.security", level=logging.WARNING) as logs:
            client.get(local_path(bad), headers={"X-Twilio-Signature": signature})
        text = "\n".join(logs.output)
        self.assertIn("/twiml-gather", text)
        self.assertIn("query string: yes", text)
        self.assertIn("would match with '+' and '%20' swapped", text)
        for private in ("00A00A0501", "Advanced", "Engineering", signature):
            self.assertNotIn(private, text)

        with self.assertLogs("app.security", level=logging.WARNING) as logs:
            client.post(
                "/call-status", data={"CallSid": "CA_X"}, headers={"X-Twilio-Signature": "bad"}
            )
        self.assertIn("query string: no", "\n".join(logs.output))


class TestGeneratedUrlsRoundTrip(unittest.TestCase):
    """The URLs we give Twilio, signed as Twilio would sign them, pass the check."""

    def setUp(self):
        patcher = patch.dict("os.environ", SIGNED_ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        caller.reset_state()
        self.addCleanup(caller.reset_state)
        sheets._worksheet_cache.clear()

    def test_place_call_urls_and_action_url(self):
        response = MagicMock(status_code=201)
        response.json.return_value = {"sid": "CA_SIG_RT"}
        with patch("app.services.caller.requests.post", return_value=response) as post:
            caller.place_call(
                "910000000001", "00A00A0501", "Advanced Engineering", "A", "E&C", "2026-12-22", "te"
            )
        data = post.call_args[1]["data"]
        call_url, status_url = data["Url"], data["StatusCallback"]
        self.assertIn("subject=Advanced%20Engineering", call_url)
        self.assertIn("department=E%26C", call_url)

        form = dict(CALL_FORM, CallSid="CA_SIG_RT")
        twiml = client.post(
            local_path(call_url), data=form, headers={"X-Twilio-Signature": sign(call_url, form)}
        )
        self.assertEqual(twiml.status_code, 200)

        # The <Gather action> URL in the TwiML, as Twilio will call it
        action_url = (
            re.search(r'<Gather action="([^"]+)"', twiml.text).group(1).replace("&amp;", "&")
        )
        self.assertIn("subject=Advanced%20Engineering", action_url)
        reply = dict(form, SpeechResult="He has fever")
        with (
            patch("app.services.sheets.create_daily_sheet", return_value=MagicMock()) as sheet,
            patch("app.services.sarvam.translate_to_english", return_value="He has fever"),
        ):
            answer = client.post(
                local_path(action_url),
                data=reply,
                headers={"X-Twilio-Signature": sign(action_url, reply)},
            )
        self.assertEqual(answer.status_code, 200)
        sheet.assert_called_once_with("2026-12-22_E&C_Advanced Engineering_A")

        status = dict(form, CallStatus="completed")
        ended = client.post(
            local_path(status_url),
            data=status,
            headers={"X-Twilio-Signature": sign(status_url, status)},
        )
        self.assertEqual(ended.status_code, 204)


if __name__ == "__main__":
    unittest.main()
