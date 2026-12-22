"""Google Sheets access: the student roster and the daily attendance worksheets.

Nothing connects to Google at import time. The client and spreadsheets are
opened the first time they are needed and then reused.
"""

import logging
import threading
from functools import lru_cache

import gspread

from app import config

logger = logging.getLogger(__name__)

# Columns of every daily worksheet. The first six are the original layout;
# the rest are appended so older sheets keep working.
OLD_HEADERS = ["roll", "subject", "section", "department", "reason", "transcript"]
WORKSHEET_HEADERS = OLD_HEADERS + [
    "time",
    "call_sid",
    "call_status",
    "language",
    "original_transcript",
    "english_text",
    "needs_review",
    "source",
    "confidence",
    # Understanding step. english_text = english_meaning when available,
    # otherwise the literal translation
    "english_literal",
    "english_meaning",
    "reason_source",
    "key_phrase",
    "likely_misheard",
    # How the final reason (the "reason" column) was chosen; see pipeline.decide_reason
    "keyword_reason",
    "llm_reason",
    "decision_rule",
]

ROSTER_REQUIRED = ["roll", "phone", "department", "section", "year"]
# Roster language values. "auto" is used only when RECORDING_ENABLED=true.
LANGUAGES = ("en", "te", "hi", "auto")
LANGUAGE_NAMES = {"english": "en", "telugu": "te", "hindi": "hi"}

_worksheet_cache = {}
_worksheet_lock = threading.Lock()


class SheetsConfigError(RuntimeError):
    """A Google Sheets setting is missing from .env."""


class RosterError(RuntimeError):
    """The roster sheet is empty or missing required columns."""


def _required_env(name):
    value = config.env(name)
    if not value:
        raise SheetsConfigError(f"{name} is not set in .env (see .env.example)")
    return value


@lru_cache(maxsize=1)
def get_client():
    """One authorised gspread client for the whole app."""
    credentials_file = config.env("GOOGLE_CREDENTIALS_FILE", "credentials.json")
    path = config.PROJECT_DIR / credentials_file
    return gspread.service_account(filename=str(path))


@lru_cache(maxsize=1)
def _master_spreadsheet():
    return get_client().open_by_key(_required_env("MASTER_SHEET_ID"))


@lru_cache(maxsize=1)
def _attendance_spreadsheet():
    spreadsheet = get_client().open_by_key(_required_env("ATTENDANCE_SHEET_ID"))
    expected_title = config.env("ATTENDANCE_SHEET_TITLE")
    if expected_title and spreadsheet.title != expected_title:
        logger.warning(
            "ATTENDANCE_SHEET_ID opens %r, expected %r", spreadsheet.title, expected_title
        )
    return spreadsheet


# ---------- ROSTER ----------


def normalise_language(value):
    """Roster value -> en/te/hi/auto. Accepts "Telugu", "HINDI", ... too.
    Blank or anything else -> en."""
    value = str(value or "").strip().lower()
    value = LANGUAGE_NAMES.get(value, value)
    return value if value in LANGUAGES else "en"


def normalise_roll(value):
    """Roll number trimmed and upper-cased."""
    return str(value or "").strip().upper()


def load_roster():
    """Read the roster once. Returns {ROLL: student dict}."""
    rows = _master_spreadsheet().sheet1.get_all_values()
    if not rows:
        raise RosterError("The roster sheet is empty")

    headers = [h.strip().lower() for h in rows[0]]
    missing = [h for h in ROSTER_REQUIRED if h not in headers]
    if missing:
        raise RosterError(f"Roster is missing columns: {', '.join(missing)}")

    roster = {}
    for row in rows[1:]:
        values = dict(zip(headers, (str(cell).strip() for cell in row)))
        roll = normalise_roll(values.get("roll"))
        if not roll:
            continue
        roster[roll] = {
            "roll": roll,
            "student_name": values.get("student_name", ""),
            "phone": values.get("phone", ""),
            "department": values.get("department", ""),
            "section": values.get("section", ""),
            "year": values.get("year", ""),
            "language": normalise_language(values.get("language")),
        }
    return roster


# ---------- DAILY WORKSHEETS ----------


def sheet_name_for(date, department, subject, section):
    """Daily worksheet title, e.g. 2026-01-15_CSE_Math_A."""
    return f"{date}_{department}_{subject}_{section}"


def _clean_header(cells):
    """Lower-case header names, without the blank cells at the end."""
    names = [str(c).strip().lower() for c in cells]
    while names and not names[-1]:
        names.pop()
    return names


def _upgrade_headers(ws):
    """Make sure row 1 holds the full header set before rows are appended.

    Worksheets made before the extra columns existed have only the first six
    names (sometimes followed by blank cells); those are extended.
    """
    header = _clean_header(ws.row_values(1))
    if header == WORKSHEET_HEADERS:
        return
    if header != WORKSHEET_HEADERS[: len(header)]:
        logger.warning("Worksheet %s has unexpected headers %s; leaving them", ws.title, header)
        return
    if ws.col_count < len(WORKSHEET_HEADERS):
        ws.add_cols(len(WORKSHEET_HEADERS) - ws.col_count)
    ws.update([WORKSHEET_HEADERS], "A1")


def create_daily_sheet(name):
    """Return the worksheet called `name`, creating it if needed."""
    with _worksheet_lock:
        if name in _worksheet_cache:
            return _worksheet_cache[name]

        spreadsheet = _attendance_spreadsheet()
        try:
            ws = spreadsheet.worksheet(name)
            _upgrade_headers(ws)
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=name, rows=1000, cols=len(WORKSHEET_HEADERS))
            ws.append_row(WORKSHEET_HEADERS)

        _worksheet_cache[name] = ws
        return ws


def build_row(fields):
    """Turn a dict into a row in WORKSHEET_HEADERS order (missing -> "")."""
    return ["" if fields.get(h) is None else str(fields.get(h)) for h in WORKSHEET_HEADERS]


def append_row(sheet_name, row):
    """Append one row to the daily worksheet, creating it if needed.

    RAW stops a transcript that starts with "=" from becoming a formula.
    """
    try:
        create_daily_sheet(sheet_name).append_row(row, value_input_option="RAW")
    except Exception:
        # The worksheet may have been deleted or renamed; look it up again next time
        with _worksheet_lock:
            _worksheet_cache.pop(sheet_name, None)
        raise


def list_all_sheets():
    """Titles of all worksheets in the attendance spreadsheet."""
    return [{"title": ws.title} for ws in _attendance_spreadsheet().worksheets()]


def get_sheet_data(title):
    """All rows of a worksheet as dicts with every known field."""
    try:
        ws = _attendance_spreadsheet().worksheet(title)
    except gspread.WorksheetNotFound:
        return None

    rows = ws.get_all_values()
    if not rows:
        return []

    # Column number of each known name. Blank or unknown header cells are
    # ignored, and if a name appears twice the first column wins.
    columns = {}
    for index, name in enumerate(_clean_header(rows[0])):
        if name in WORKSHEET_HEADERS and name not in columns:
            columns[name] = index

    records = []
    for row in rows[1:]:
        if not any(str(cell).strip() for cell in row):
            continue  # skip empty rows
        records.append(
            {
                name: (row[columns[name]] if name in columns and columns[name] < len(row) else "")
                for name in WORKSHEET_HEADERS
            }
        )
    return records
