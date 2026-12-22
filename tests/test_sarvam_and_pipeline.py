"""Sarvam client and pipeline. All HTTP calls are mocked: no credits are used."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from app.nlp.pipeline import guess_language_from_script, process_reply
from app.services import sarvam


def http_response(status=200, body=None, text=""):
    response = MagicMock(status_code=status, text=text)
    response.json.return_value = body or {}
    return response


class TestSarvamClient(unittest.TestCase):

    def setUp(self):
        self.audio = Path(tempfile.mkdtemp()) / "reply.wav"
        self.audio.write_bytes(b"RIFF fake")

    def test_speech_to_text_request(self):
        body = {"transcript": " జ్వరం ", "language_code": "te-IN", "language_probability": 0.93}
        with patch(
            "app.services.sarvam.requests.post", return_value=http_response(body=body)
        ) as post:
            result = sarvam.speech_to_text(self.audio, "unknown")

        self.assertEqual(
            result, {"transcript": "జ్వరం", "language_code": "te-IN", "language_probability": 0.93}
        )
        args, kwargs = post.call_args
        self.assertEqual(args[0], sarvam.STT_URL)
        self.assertEqual(kwargs["headers"], {"api-subscription-key": "test-sarvam-key"})
        self.assertEqual(kwargs["data"]["model"], sarvam.STT_MODEL)
        self.assertEqual(kwargs["data"]["language_code"], "unknown")
        self.assertIn("file", kwargs["files"])
        self.assertIn("timeout", kwargs)

    def test_language_codes(self):
        self.assertEqual(sarvam.to_sarvam_code("te"), "te-IN")
        self.assertEqual(sarvam.to_sarvam_code("auto"), "unknown")
        self.assertEqual(sarvam.to_short_code("hi-IN"), "hi")
        self.assertEqual(sarvam.to_short_code(None), "")
        with self.assertRaises(sarvam.SarvamError):
            sarvam.to_sarvam_code("fr")

    def test_translate_request(self):
        body = {"translated_text": "My son has fever", "source_language_code": "te-IN"}
        with patch(
            "app.services.sarvam.requests.post", return_value=http_response(body=body)
        ) as post:
            english = sarvam.translate_to_english("మా అబ్బాయికి జ్వరం", "te")
        self.assertEqual(english, "My son has fever")
        payload = post.call_args[1]["json"]
        self.assertEqual(payload["source_language_code"], "te-IN")
        self.assertEqual(payload["target_language_code"], "en-IN")
        self.assertEqual(payload["model"], sarvam.TRANSLATE_MODEL)

    def test_translate_auto_and_long_input(self):
        with patch(
            "app.services.sarvam.requests.post",
            return_value=http_response(body={"translated_text": "x"}),
        ) as post:
            sarvam.translate_to_english("क" * 5000, "auto")
        payload = post.call_args[1]["json"]
        self.assertEqual(payload["source_language_code"], "auto")
        self.assertEqual(len(payload["input"]), sarvam.TRANSLATE_MAX_CHARS)

    def test_translate_skips_english_and_empty(self):
        with patch("app.services.sarvam.requests.post") as post:
            self.assertEqual(sarvam.translate_to_english("He has fever", "en"), "He has fever")
            self.assertEqual(sarvam.translate_to_english("  ", "te"), "")
        post.assert_not_called()

    def test_clear_errors(self):
        for status, words in ((402, "no credits"), (403, "key rejected"), (500, "server error")):
            with patch(
                "app.services.sarvam.requests.post",
                return_value=http_response(status=status, text="oops"),
            ):
                with self.assertRaises(sarvam.SarvamError) as ctx:
                    sarvam.translate_to_english("नमस्ते", "hi")
            self.assertIn(words, str(ctx.exception))
            self.assertNotIn("test-sarvam-key", str(ctx.exception))

    def test_timeout_becomes_sarvam_error(self):
        with patch("app.services.sarvam.requests.post", side_effect=requests.Timeout()):
            with self.assertRaises(sarvam.SarvamError):
                sarvam.speech_to_text(self.audio)

    def test_missing_key(self):
        with patch.dict("os.environ", {"SARVAM_API_KEY": ""}):
            with self.assertRaises(sarvam.SarvamError):
                sarvam.translate_to_english("नमस्ते", "hi")


class TestPipeline(unittest.TestCase):

    def test_english_text_skips_translation(self):
        with patch("app.services.sarvam.translate_to_english") as translate:
            result = process_reply(text="He has fever", language="en", source="twilio")
        translate.assert_not_called()
        self.assertEqual(result["reason"], "SICK")
        self.assertEqual(result["english_text"], "He has fever")
        self.assertEqual(result["engine"], "twilio")
        self.assertFalse(result["needs_review"])
        self.assertEqual(
            set(result["latencies_ms"]), {"stt", "translate", "classify", "understand", "total"}
        )

    def test_telugu_text_is_translated(self):
        with patch(
            "app.services.sarvam.translate_to_english", return_value="We went to our village"
        ) as translate:
            result = process_reply(text="మేము ఊరికి వెళ్ళాము", language="te", source="twilio")
        translate.assert_called_once_with("మేము ఊరికి వెళ్ళాము", "te")
        self.assertEqual(result["reason"], "TRAVEL")
        self.assertEqual(result["original_text"], "మేము ఊరికి వెళ్ళాము")

    def test_translation_failure_uses_native_keywords_and_flags_review(self):
        with patch(
            "app.services.sarvam.translate_to_english", side_effect=sarvam.SarvamError("no credits")
        ):
            result = process_reply(text="उसे बुखार है", language="hi", source="twilio")
        self.assertEqual(result["original_text"], "उसे बुखार है")
        self.assertEqual(result["english_text"], "")
        self.assertEqual(result["reason"], "SICK")  # from the Hindi keyword list
        self.assertTrue(result["needs_review"])
        self.assertIn("no credits", result["error"])

    def test_translation_failure_without_keyword_is_other(self):
        with patch(
            "app.services.sarvam.translate_to_english", side_effect=sarvam.SarvamError("down")
        ):
            result = process_reply(text="నేను రేపు పంపిస్తాను", language="te", source="twilio")
        self.assertEqual(result["reason"], "OTHER")
        self.assertTrue(result["needs_review"])

    def test_audio_with_auto_language(self):
        stt = {
            "transcript": "घर में शादी है",
            "language_code": "hi-IN",
            "language_probability": 0.9,
        }
        with (
            patch("app.services.sarvam.speech_to_text", return_value=stt) as speech,
            patch(
                "app.services.sarvam.translate_to_english",
                return_value="There is a wedding at home",
            ),
        ):
            result = process_reply(audio_path="x.wav", language="auto", source="benchmark")
        speech.assert_called_once_with("x.wav", "unknown")
        self.assertEqual(result["language"], "hi")
        self.assertEqual(result["engine"], "sarvam")
        self.assertEqual(result["reason"], "FUNCTION")
        self.assertEqual(result["confidence"], 0.9)

    def test_stt_failure_never_raises(self):
        with patch("app.services.sarvam.speech_to_text", side_effect=sarvam.SarvamError("down")):
            result = process_reply(audio_path="x.wav", language="te", source="benchmark")
        self.assertEqual(result["reason"], "OTHER")
        self.assertTrue(result["needs_review"])
        self.assertEqual(result["original_text"], "")

    def test_auto_text_language_guessed_from_script(self):
        self.assertEqual(guess_language_from_script("జ్వరం"), "te")
        self.assertEqual(guess_language_from_script("बुखार"), "hi")
        self.assertEqual(guess_language_from_script("fever"), "en")
        with patch("app.services.sarvam.translate_to_english", return_value="fever") as translate:
            result = process_reply(text="జ్వరం", language="auto", source="twilio")
        translate.assert_called_once_with("జ్వరం", "te")
        self.assertEqual(result["language"], "te")


if __name__ == "__main__":
    unittest.main()
