"""Twilio signature checks and ffmpeg audio conversion (Sheets mocked)."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from app.main import app
from app.services import audio

client = TestClient(app)


class TestTwilioSignature(unittest.TestCase):

    def setUp(self):
        self.env = patch.dict(
            "os.environ",
            {
                "VALIDATE_TWILIO_SIGNATURE": "true",
                "WEBHOOK_PROTECTION": "signature",
                "TWILIO_TOKEN": "sig-token",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def sign(self, path, params):
        # Twilio signs the public (ngrok) URL, not http://localhost:8001
        return RequestValidator("sig-token").compute_signature(
            "https://example.test" + path, params
        )

    def test_missing_signature_rejected(self):
        response = client.post(
            "/gather-action?roll=1", data={"CallSid": "CA_SIG0", "SpeechResult": "fever"}
        )
        self.assertEqual(response.status_code, 403)

    def test_wrong_signature_rejected(self):
        response = client.post(
            "/gather-action?roll=1",
            data={"CallSid": "CA_SIG1", "SpeechResult": "fever"},
            headers={"X-Twilio-Signature": "bogus"},
        )
        self.assertEqual(response.status_code, 403)

    def test_tampered_body_rejected(self):
        path = "/gather-action?roll=1&subject=Math&section=A&department=CSE"
        signature = self.sign(path, {"CallSid": "CA_SIG2", "SpeechResult": "fever"})
        response = client.post(
            path,
            data={"CallSid": "CA_SIG2", "SpeechResult": "wedding"},
            headers={"X-Twilio-Signature": signature},
        )
        self.assertEqual(response.status_code, 403)

    @patch("app.services.sheets.create_daily_sheet")
    def test_valid_signature_accepted(self, mock_sheet):
        path = "/gather-action?roll=1&subject=Math&section=A&department=CSE"
        params = {"CallSid": "CA_SIG3", "SpeechResult": "He has fever"}
        response = client.post(
            path, data=params, headers={"X-Twilio-Signature": self.sign(path, params)}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("<Hangup", response.text)

    def test_valid_signature_on_get(self):
        path = "/twiml-gather?roll=1&subject=Math&section=A&department=CSE"
        response = client.get(path, headers={"X-Twilio-Signature": self.sign(path, {})})
        self.assertEqual(response.status_code, 200)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
class TestRealFfmpeg(unittest.TestCase):
    """Runs the real ffmpeg on a generated tone (local only, no network)."""

    def test_convert_and_simulate_phone(self):
        import subprocess
        import wave

        folder = Path(tempfile.mkdtemp())
        tone = folder / "tone.ogg"
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=1",
                "-ar",
                "44100",
                "-ac",
                "2",
                str(tone),
            ],
            check=True,
        )

        wav = audio.to_wav_16k(tone, folder / "tone.wav")
        phone = audio.simulate_phone(wav, folder / "tone_phone.wav")
        for path in (wav, phone):
            with wave.open(str(path)) as w:
                self.assertEqual(
                    (w.getframerate(), w.getnchannels(), w.getsampwidth()), (16000, 1, 2)
                )
        self.assertFalse((folder / "tone_phone_8k_mulaw.wav").exists())


if __name__ == "__main__":
    unittest.main()
