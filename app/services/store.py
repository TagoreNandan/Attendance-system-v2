"""Small SQLite store (data/app.db) for call status, replacing in-memory dicts.

One row per call. A row is found by its Twilio CallSid, or by
(date, roll, subject) - calling the same student again for the same subject
on the same day replaces the earlier row.
"""

import sqlite3
import threading
from datetime import datetime, timedelta

from app import config

_lock = threading.Lock()

# A call's final answer (reply, silence, no-answer, ...) is saved only while
# the call is still in one of these statuses; later duplicates are ignored.
# "Listening": the first part of the answer is stored, the follow-up is running.
CLAIMABLE_STATUSES = ("Calling", "Listening", "")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    call_sid      TEXT UNIQUE,
    date          TEXT NOT NULL,
    roll          TEXT NOT NULL,
    subject       TEXT NOT NULL,
    section       TEXT DEFAULT '',
    department    TEXT DEFAULT '',
    faculty_email TEXT DEFAULT '',
    language      TEXT DEFAULT 'en',
    status        TEXT DEFAULT '',
    reason        TEXT DEFAULT '',
    needs_review  INTEGER DEFAULT 0,
    original_text TEXT DEFAULT '',
    english_text  TEXT DEFAULT '',
    confidence    TEXT DEFAULT '',
    saved         TEXT DEFAULT '',
    first_part    TEXT DEFAULT '',
    first_confidence TEXT DEFAULT '',
    updated_at    TEXT,
    UNIQUE (date, roll, subject)
)
"""

# Columns added after the first version; added to an existing data/app.db
_ADDED_COLUMNS = {"first_part": "TEXT DEFAULT ''", "first_confidence": "TEXT DEFAULT ''"}

# Columns that save_result() may change
_UPDATABLE = {
    "status",
    "reason",
    "needs_review",
    "original_text",
    "english_text",
    "confidence",
    "saved",
    "language",
}


def _db_path():
    return config.data_dir() / "app.db"


def _connect():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(calls)")}
    for name, definition in _ADDED_COLUMNS.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE calls ADD COLUMN {name} {definition}")
    return conn


def _now():
    return datetime.now().isoformat(timespec="seconds")


def record_call_started(
    call_sid,
    date,
    roll,
    subject,
    section="",
    department="",
    faculty_email="",
    language="en",
    status="Calling",
):
    """Save a new call (or replace the earlier call for this date/roll/subject)."""
    with _lock, _connect() as conn:
        conn.execute(
            """
            INSERT INTO calls (call_sid, date, roll, subject, section, department,
                               faculty_email, language, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (date, roll, subject) DO UPDATE SET
                call_sid = excluded.call_sid, section = excluded.section,
                department = excluded.department, faculty_email = excluded.faculty_email,
                language = excluded.language, status = excluded.status,
                reason = '', needs_review = 0, original_text = '', english_text = '',
                confidence = '', saved = '', first_part = '', first_confidence = '',
                updated_at = excluded.updated_at
            """,
            (
                call_sid,
                date,
                roll,
                subject,
                section,
                department,
                faculty_email,
                language,
                status,
                _now(),
            ),
        )


def get_call(call_sid):
    """The stored call for a CallSid as a dict, or None."""
    with _lock, _connect() as conn:
        row = conn.execute("SELECT * FROM calls WHERE call_sid = ?", (call_sid,)).fetchone()
    return dict(row) if row else None


def claim_reply(call_sid, date, roll, subject, section="", department="", language="en"):
    """Mark the call as Processing. Returns False if its outcome was already handled.

    Twilio can post the same reply twice, and the status callback arrives
    after the reply; only the first one is processed.
    """
    with _lock, _connect() as conn:
        row = conn.execute("SELECT status FROM calls WHERE call_sid = ?", (call_sid,)).fetchone()
        if row and row["status"] not in CLAIMABLE_STATUSES:
            return False
        if row is None:
            # Call not started from this server's database (e.g. data/ was wiped)
            conn.execute(
                """
                INSERT INTO calls (call_sid, date, roll, subject, section, department,
                                   language, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Processing', ?)
                ON CONFLICT (date, roll, subject) DO UPDATE SET
                    call_sid = excluded.call_sid, status = 'Processing',
                    updated_at = excluded.updated_at
                """,
                (call_sid, date, roll, subject, section, department, language, _now()),
            )
        else:
            conn.execute(
                "UPDATE calls SET status = 'Processing', updated_at = ? WHERE call_sid = ?",
                (_now(), call_sid),
            )
    return True


def save_first_part(
    call_sid, date, roll, subject, section, department, language, text, confidence=None
):
    """Keep the first part of an answer while the follow-up question runs.

    Returns True if it was stored now; False if this call already has a first
    part (Twilio sent the same webhook twice) or is already finished.
    """
    with _lock, _connect() as conn:
        row = conn.execute(
            "SELECT status, first_part FROM calls WHERE call_sid = ?", (call_sid,)
        ).fetchone()
        if row and (row["status"] not in CLAIMABLE_STATUSES or row["first_part"]):
            return False
        values = (text, "" if confidence is None else str(confidence), _now())
        if row is None:
            # Call not started from this server's database (e.g. data/ was wiped)
            conn.execute(
                """
                INSERT INTO calls (call_sid, date, roll, subject, section, department, language,
                                   status, first_part, first_confidence, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'Listening', ?, ?, ?)
                ON CONFLICT (date, roll, subject) DO UPDATE SET
                    call_sid = excluded.call_sid, status = 'Listening', first_part = excluded.first_part,
                    first_confidence = excluded.first_confidence, updated_at = excluded.updated_at
                """,
                (call_sid, date, roll, subject, section, department, language, *values),
            )
        else:
            conn.execute(
                "UPDATE calls SET status = 'Listening', first_part = ?, first_confidence = ?, "
                "updated_at = ? WHERE call_sid = ?",
                (*values, call_sid),
            )
    return True


def save_result(call_sid, **fields):
    """Update result columns for one call (see _UPDATABLE)."""
    unknown = set(fields) - _UPDATABLE
    if unknown:
        raise ValueError(f"Unknown fields: {unknown}")
    if not fields:
        return
    if "needs_review" in fields:
        fields["needs_review"] = 1 if fields["needs_review"] else 0
    assignments = ", ".join(f"{name} = ?" for name in fields)
    with _lock, _connect() as conn:
        conn.execute(
            f"UPDATE calls SET {assignments}, updated_at = ? WHERE call_sid = ?",
            (*fields.values(), _now(), call_sid),
        )


def stale_calls(older_than_seconds):
    """Calls still "Calling" or "Listening" whose last update is older than the given age."""
    cutoff = (datetime.now() - timedelta(seconds=older_than_seconds)).isoformat(timespec="seconds")
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM calls WHERE status IN ('Calling', 'Listening') AND updated_at < ?",
            (cutoff,),
        ).fetchall()
    return [dict(row) for row in rows]


def results_for(faculty_email, date):
    """{roll: status info} for one faculty member's calls on one date."""
    with _lock, _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM calls WHERE faculty_email = ? AND date = ? ORDER BY id",
            (faculty_email, date),
        ).fetchall()
    return {
        row["roll"]: {
            "status": row["status"],
            "language": row["language"],
            "reason": row["reason"],
            "needs_review": bool(row["needs_review"]),
            "subject": row["subject"],
            "updated_at": row["updated_at"],
        }
        for row in rows
    }
