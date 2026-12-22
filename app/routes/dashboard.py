"""Dashboard API: start a batch of calls, show their status, read the worksheets."""

import re
from datetime import date as date_type
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from app.routes import calls
from app.security import require_faculty
from app.services import sheet_writer, store
from app.services.caller import place_call
from app.services.sheets import get_sheet_data, list_all_sheets, load_roster, normalise_roll

router = APIRouter()

ROLL_PATTERN = re.compile(r"^[A-Z0-9-]{1,20}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_rolls(raw) -> list:
    """Accept a list or a comma/space separated string; upper-case and de-duplicate."""
    if isinstance(raw, str):
        raw = re.split(r"[\s,]+", raw)
    rolls = []
    for value in raw or []:
        roll = normalise_roll(value)
        if roll and roll not in rolls:
            rolls.append(roll)
    return rolls


def parse_year(raw) -> str:
    """ "B.Tech 3rd Year" -> "3"."""
    match = re.search(r"[1-4]", str(raw or ""))
    return match.group(0) if match else ""


def parse_date(raw) -> str:
    """ISO date from the request, or today when empty. Invalid dates reply 400."""
    raw = str(raw or "").strip()
    if not raw:
        return date_type.today().isoformat()
    if not DATE_PATTERN.match(raw):
        raise HTTPException(status_code=400, detail="Date must look like YYYY-MM-DD.")
    try:
        return date_type.fromisoformat(raw).isoformat()
    except ValueError:
        raise HTTPException(status_code=400, detail="Date is not a real calendar date.") from None


@router.post("/start-calls")
def start_calls(data: dict, faculty: dict = Depends(require_faculty)):
    """Call the parent of every valid roll number in the request."""
    # Sync route: FastAPI runs it in a worker thread, so the roster read and
    # Twilio requests do not block the event loop.
    # The subject always comes from the logged-in account, never from the browser
    subject = str(faculty.get("subject") or "").strip()
    if not subject:
        raise HTTPException(
            status_code=400,
            detail="Your account has no subject. Set one with scripts/add_faculty.py.",
        )
    department = str(data.get("department") or "UNKNOWN").strip()
    section = str(data.get("section") or "UNKNOWN").replace("Section", "").strip()
    year = parse_year(data.get("year"))
    date = parse_date(data.get("date"))
    rolls = parse_rolls(data.get("rolls"))

    roster = load_roster()  # read once for the whole batch
    results = []

    for roll in rolls:
        if not ROLL_PATTERN.match(roll) or roll not in roster:
            results.append({"roll": roll, "status": "Invalid Roll"})
            continue

        student = roster[roll]
        if not student["phone"]:
            results.append({"roll": roll, "status": "No Number"})
            continue

        if (student["department"], student["section"], student["year"]) != (
            department,
            section,
            year,
        ):
            results.append({"roll": roll, "status": "Mismatch (Dept/Section/Year)"})
            continue

        language = calls.effective_language(student["language"])
        call = place_call(student["phone"], roll, subject, section, department, date, language)
        if call["error"]:
            results.append({"roll": roll, "status": f"Twilio Error: {call['error']}"})
            continue

        store.record_call_started(
            call["sid"],
            date,
            roll,
            subject,
            section,
            department,
            faculty_email=faculty["email"],
            language=language,
        )
        results.append(
            {
                "roll": roll,
                "status": "Calling",
                "language": language,
                "student_name": student["student_name"],
            }
        )

    return {"date": date, "results": results}


@router.get("/results")
def get_results(date: Optional[str] = None, faculty: dict = Depends(require_faculty)):
    """Status of this faculty member's calls for one date (default today)."""
    return store.results_for(faculty["email"], parse_date(date))


@router.get("/api/worksheets")
def api_list_worksheets(faculty: dict = Depends(require_faculty)):
    """Titles of all worksheets in the attendance spreadsheet."""
    return list_all_sheets()


@router.get("/api/worksheets/{title}")
def api_get_worksheet(title: str, faculty: dict = Depends(require_faculty)):
    """All rows of one worksheet."""
    rows = get_sheet_data(title)
    if rows is None:
        raise HTTPException(status_code=404, detail="Worksheet not found.")
    return rows


@router.get("/api/pending-count")
def api_pending_count(faculty: dict = Depends(require_faculty)):
    """Rows waiting in data/pending_rows.jsonl (shows the retry button)."""
    return {"pending": sheet_writer.pending_count()}


@router.post("/api/retry-pending")
def api_retry_pending(faculty: dict = Depends(require_faculty)):
    """Try to write the queued rows to Google Sheets again."""
    return sheet_writer.retry_pending()
