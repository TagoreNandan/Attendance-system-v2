"""Configurable English recognition (EN_GATHER_LANGUAGE, EN_SPEECH_MODEL),
its record in the experiment log, and the extra SICK keywords. Network mocked."""

import json
import re
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.nlp.classifier import classify
from app.services import experiment_log, recognition, sheets

client = TestClient(app)
QUERY = "roll=R1&subject=Math&section=A&department=CSE&date=2026-12-24"


def gather_tags(xml):
    return re.findall(r"<Gather [^>]*>", xml)


def twiml(lang="en", **env):
    with patch.dict("os.environ", env):
        return client.get(f"/twiml-gather?{QUERY}&lang={lang}").text


class TestEnglishGatherSettings(unittest.TestCase):

    def test_default_is_like_the_original_config_a(self):
        gather = gather_tags(twiml())[0]
        self.assertNotIn("language=", gather)
        self.assertNotIn("speechModel", gather)
        self.assertIn('input="speech"', gather)
        self.assertIn('speechTimeout="4"', gather)
        self.assertIn('timeout="6"', gather)

    def test_default_spelled_out(self):
        for value in ("default", "DEFAULT", ""):
            self.assertNotIn("language=", gather_tags(twiml(EN_GATHER_LANGUAGE=value))[0], value)

    def test_en_in(self):
        gather = gather_tags(twiml(EN_GATHER_LANGUAGE="en-IN"))[0]
        self.assertIn('language="en-IN"', gather)
        self.assertNotIn("speechModel", gather)

    def test_speech_model(self):
        gather = gather_tags(twiml(EN_GATHER_LANGUAGE="en-IN", EN_SPEECH_MODEL="phone_call"))[0]
        self.assertIn('speechModel="phone_call"', gather)
        self.assertIn('speechTimeout="4"', gather)  # a number, as Twilio requires with a model

    def test_retry_and_follow_up_use_the_same_settings(self):
        env = {
            "EN_GATHER_LANGUAGE": "en-IN",
            "EN_SPEECH_MODEL": "phone_call",
            "FOLLOW_UP_ENABLED": "true",
        }
        with patch.dict("os.environ", env):
            retry = client.post(
                f"/gather-action?{QUERY}&lang=en&attempt=1",
                data={"CallSid": "CA_EN_RETRY", "SpeechResult": ""},
            ).text
            follow_up = client.post(
                f"/gather-action?{QUERY}&lang=en&attempt=1",
                data={"CallSid": "CA_EN_FU", "SpeechResult": "He has fever today"},
            ).text
        for xml in (retry, follow_up):
            gather = gather_tags(xml)[0]
            self.assertIn('language="en-IN"', gather)
            self.assertIn('speechModel="phone_call"', gather)

    def test_telugu_and_hindi_unchanged(self):
        env = {"EN_GATHER_LANGUAGE": "en-IN", "EN_SPEECH_MODEL": "phone_call"}
        telugu = gather_tags(twiml("te", **env))[0]
        self.assertIn('language="te-IN"', telugu)
        self.assertNotIn("speechModel", telugu)
        hindi = gather_tags(twiml("hi", **env))[0]
        self.assertIn('language="hi-IN"', hindi)
        self.assertIn('speechModel="googlev2_telephony"', hindi)

    def test_describe(self):
        self.assertEqual(
            recognition.describe("en"), {"gather_language": "default", "speech_model": ""}
        )
        with patch.dict(
            "os.environ", {"EN_GATHER_LANGUAGE": "en-IN", "EN_SPEECH_MODEL": "phone_call"}
        ):
            self.assertEqual(
                recognition.describe("en"),
                {"gather_language": "en-IN", "speech_model": "phone_call"},
            )
        self.assertEqual(
            recognition.describe("hi"),
            {"gather_language": "hi-IN", "speech_model": "googlev2_telephony"},
        )
        self.assertEqual(
            recognition.describe("te"), {"gather_language": "te-IN", "speech_model": ""}
        )
        self.assertEqual(recognition.describe("auto"), {"gather_language": "", "speech_model": ""})


class TestExperimentLog(unittest.TestCase):

    def logged(self, call_sid, lang, text, **env):
        sheets._worksheet_cache.clear()
        with (
            patch.dict("os.environ", env),
            patch("app.services.sheets.create_daily_sheet", return_value=MagicMock()),
            patch("app.services.sarvam.translate_to_english", return_value="He has fever"),
        ):
            client.post(
                f"/gather-action?{QUERY}&lang={lang}",
                data={"CallSid": call_sid, "SpeechResult": text},
            )
        lines = experiment_log.results_file().read_text(encoding="utf-8").splitlines()
        return next(json.loads(line) for line in lines if json.loads(line)["id"] == call_sid)

    def test_english_settings_are_logged(self):
        record = self.logged("CA_LOG_EN_DEFAULT", "en", "He has fever today")
        self.assertEqual((record["gather_language"], record["speech_model"]), ("default", ""))

        record = self.logged(
            "CA_LOG_EN_IN",
            "en",
            "He has fever today",
            EN_GATHER_LANGUAGE="en-IN",
            EN_SPEECH_MODEL="phone_call",
        )
        self.assertEqual(
            (record["gather_language"], record["speech_model"]), ("en-IN", "phone_call")
        )

    def test_hindi_settings_are_logged(self):
        record = self.logged("CA_LOG_HI", "hi", "उसे आज बुखार है")
        self.assertEqual(
            (record["gather_language"], record["speech_model"]), ("hi-IN", "googlev2_telephony")
        )


class TestSickKeywords(unittest.TestCase):

    def test_fever_words(self):
        for text in (
            "He has 102 degrees since morning",
            "the thermometer showed 101 degree",
            "he has temperature",
            "he is unwell",
            "she is not well today",
            "high degree fever",
        ):
            self.assertEqual(classify(text)[0], "SICK", text)

    def test_degree_alone_is_not_sick(self):
        for text in ("He studies in a degree college", "his degree exam is today"):
            self.assertEqual(classify(text)[0], "OTHER", text)


class TestRealEnvIsolated(unittest.TestCase):

    def test_real_env_values_do_not_reach_tests(self):
        import os

        for name in ("WEBHOOK_SECRET", "EN_GATHER_LANGUAGE", "EN_SPEECH_MODEL"):
            self.assertEqual(os.environ.get(name, ""), "", name)
        self.assertEqual(os.environ["SARVAM_API_KEY"], "test-sarvam-key")


if __name__ == "__main__":
    unittest.main()
