"""Helpers shared by the API tests."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import bcrypt
from fastapi.testclient import TestClient

from app.main import app

FACULTY_EMAIL = "teacher@example.edu"
FACULTY_PASSWORD = "correct-horse-1"
FACULTY_SUBJECT = "Math"

_accounts_dir = Path(tempfile.mkdtemp(prefix="faculty-"))
ACCOUNTS_FILE = _accounts_dir / "faculty_accounts.json"
ACCOUNTS_FILE.write_text(
    json.dumps(
        {
            FACULTY_EMAIL: {
                "name": "Test Teacher",
                "subject": FACULTY_SUBJECT,
                "password_hash": bcrypt.hashpw(
                    FACULTY_PASSWORD.encode(), bcrypt.gensalt(4)
                ).decode(),
            }
        }
    )
)


def accounts_file_patch():
    return patch("app.routes.auth.FACULTY_ACCOUNTS_FILE", ACCOUNTS_FILE)


def logged_in_client():
    """A TestClient that already holds a valid session cookie."""
    client = TestClient(app)
    with accounts_file_patch():
        response = client.post(
            "/api/login", json={"email": FACULTY_EMAIL, "password": FACULTY_PASSWORD}
        )
    assert response.status_code == 200, response.text
    return client


def fake_result(
    reason="SICK", language="en", original="He has fever", english=None, needs_review=False
):
    """A dict shaped like pipeline.process_reply() output."""
    return {
        "original_text": original,
        "english_text": original if english is None else english,
        "language": language,
        "reason": reason,
        "matched_keywords": [],
        "needs_review": needs_review,
        "engine": "twilio",
        "confidence": None,
        "error": None,
        "latencies_ms": {"stt": 0, "translate": 0, "classify": 0, "total": 0},
    }
