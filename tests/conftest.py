"""Shared test setup: never touch real Twilio, Google or Sarvam."""

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Fake settings, set before the app is imported. load_dotenv() never
# overrides existing variables, so the real values in .env are not used.
os.environ.update({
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
    "ENABLE_LEGACY_ROUTES": "false",
    "ENABLE_API_DOCS": "false",
    # Most tests send one answer per call; tests/test_follow_up.py turns the
    # follow-up question on (it is on by default in the app)
    "FOLLOW_UP_ENABLED": "false",
    # The understanding step calls Sarvam's chat API; tests that need it turn
    # it on and mock services.understand (it is on by default in the app)
    "UNDERSTANDING_ENABLED": "false",
})


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """Any HTTP request that a test forgot to mock fails loudly."""
    def blocked(*args, **kwargs):
        raise RuntimeError("Real network access is disabled in tests")
    monkeypatch.setattr("requests.sessions.Session.request", blocked)
