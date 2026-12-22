"""Shared test setup: never touch real Twilio, Google or Sarvam."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Every setting named in .env.example is blanked first, then the fake values
# below are set, all before the app is imported. load_dotenv() never
# overrides existing variables (even empty ones), so nothing from the real
# .env (keys, secrets, experiment settings) reaches the tests; blank values
# mean "use the default".
for line in (ROOT / ".env.example").read_text().splitlines():
    name = line.split("=", 1)[0].strip()
    if "=" in line and name and not name.startswith("#"):
        os.environ[name] = ""

os.environ.update(
    {
        "BASE_URL": "https://example.test",
        "DATA_DIR": tempfile.mkdtemp(prefix="attendance-tests-"),
        "SECRET_KEY": "test-secret",
        "TWILIO_SID": "ACtest",
        "TWILIO_TOKEN": "test-token",
        "TWILIO_FROM": "+15550000000",
        "SARVAM_API_KEY": "test-sarvam-key",
        "MASTER_SHEET_ID": "test-master",
        "ATTENDANCE_SHEET_ID": "test-attendance",
        "VALIDATE_TWILIO_SIGNATURE": "false",
        "ENABLE_API_DOCS": "false",
        # Most tests send one answer per call; tests/test_follow_up.py turns the
        # follow-up question on (it is on by default in the app)
        "FOLLOW_UP_ENABLED": "false",
        # The understanding step calls Sarvam's chat API; tests that need it turn
        # it on and mock app.nlp.understand (it is on by default in the app)
        "UNDERSTANDING_ENABLED": "false",
    }
)


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """Any HTTP request that a test forgot to mock fails loudly."""

    def blocked(*args, **kwargs):
        raise RuntimeError("Real network access is disabled in tests")

    monkeypatch.setattr("requests.sessions.Session.request", blocked)
