"""Attendance notification server.

Run locally:  uvicorn main:app --port 8001   (and expose it with ngrok)
"""

import json
import logging
import re
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import date as date_type, datetime
from typing import Optional

import bcrypt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

import call_routes
import config
from security import SecretMaskFilter, require_faculty
from services import sheet_writer, store
from services.caller import place_call, trial_mode
from services.replies import close_stale_calls
from services.sheets import RosterError, SheetsConfigError, list_all_sheets, get_sheet_data, load_roster, normalise_roll

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# uvicorn's access log prints request paths; hide the webhook secret in them
for _name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(SecretMaskFilter())
logger = logging.getLogger("main")

FACULTY_ACCOUNTS_FILE = config.PROJECT_DIR / "faculty_accounts.json"
ROLL_PATTERN = re.compile(r"^[A-Z0-9-]{1,20}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SESSION_MAX_AGE_SECONDS = 8 * 60 * 60
STALE_CHECK_EVERY_SECONDS = 30


def _retry_pending_rows():
    try:
        if sheet_writer.pending_count():
            logger.info("Retrying queued sheet rows: %s", sheet_writer.retry_pending())
    except Exception:
        logger.exception("Retrying queued rows failed")


def build_time():
    """When the newest .py file was saved, to tell which code is running."""
    newest = max(path.stat().st_mtime for path in config.PROJECT_DIR.glob("**/*.py")
                 if ".venv" not in path.parts)
    return datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M")


def _close_stale_calls_forever(stop):
    """Every 30 s, close calls that never got a reply or a status callback."""
    while not stop.wait(STALE_CHECK_EVERY_SECONDS):
        try:
            close_stale_calls()
        except Exception:
            logger.exception("Closing stale calls failed")


def startup_line():
    on_off = lambda flag: "on" if flag else "off"  # noqa: E731
    return (
        f"Attendance server ready | build: {build_time()} "
        f"| languages: {', '.join(call_routes.SPOKEN_LANGUAGES)} "
        f"| recording: {on_off(call_routes.recording_enabled())} "
        f"| signature check: {on_off(config.env_flag('VALIDATE_TWILIO_SIGNATURE', default=True))} "
        f"| twilio: {'trial' if trial_mode() else 'full'} mode "
        f"| webhooks: {webhook_mode_text()}"
    )


def webhook_mode_text():
    mode = config.webhook_protection()
    if config.uses_secret_url() and not config.webhook_secret():
        return f"{mode} (WEBHOOK_SECRET missing!)"
    return mode


@asynccontextmanager
async def lifespan(app):
    print(startup_line(), flush=True)
    # Rows that could not be written last time; done in the background so a
    # slow Google API does not delay startup
    threading.Thread(target=_retry_pending_rows, daemon=True).start()
    stop = threading.Event()
    threading.Thread(target=_close_stale_calls_forever, args=(stop,), daemon=True).start()
    yield
    stop.set()


def _session_secret():
    key = config.env("SECRET_KEY")
    if not key:
        logger.warning("SECRET_KEY is not set; logins will end when the server restarts")
        key = secrets.token_urlsafe(32)
    return key


docs_enabled = config.env_flag("ENABLE_API_DOCS")
app = FastAPI(
    lifespan=lifespan,
    docs_url="/docs" if docs_enabled else None,
    redoc_url="/redoc" if docs_enabled else None,
    openapi_url="/openapi.json" if docs_enabled else None,
)
app.add_middleware(
    SessionMiddleware,
    secret_key=_session_secret(),
    session_cookie="attendance_session",
    max_age=SESSION_MAX_AGE_SECONDS,
    same_site="lax",
    https_only=config.env_flag("SESSION_HTTPS_ONLY"),
)

app.mount("/static", StaticFiles(directory=config.PROJECT_DIR / "frontend"), name="static")
# Twilio webhooks: /hooks/<WEBHOOK_SECRET>/... and the plain paths. Which of
# them are accepted is decided in security.verify_twilio_webhook.
WEBHOOK_PREFIX = "/hooks/{webhook_secret}"
app.include_router(call_routes.router)
app.include_router(call_routes.router, prefix=WEBHOOK_PREFIX)
if config.env_flag("ENABLE_LEGACY_ROUTES"):
    import legacy_routes
    app.include_router(legacy_routes.router)
    app.include_router(legacy_routes.router, prefix=WEBHOOK_PREFIX)


@app.exception_handler(SheetsConfigError)
@app.exception_handler(RosterError)
async def sheets_problem(request: Request, error: Exception):
    logger.error("Google Sheets problem: %s", error)
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.get("/")
def serve_ui():
    return FileResponse(config.PROJECT_DIR / "frontend" / "index.html")


# -------------------- LOGIN --------------------

@app.post("/api/login")
def api_login(data: dict, request: Request):
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "").encode()

    try:
        with open(FACULTY_ACCOUNTS_FILE) as f:
            accounts = json.load(f)
    except FileNotFoundError:
        logger.error("faculty_accounts.json not found. Create it with scripts/add_faculty.py")
        raise HTTPException(status_code=503, detail="Login is not configured on the server.")

    account = accounts.get(email)

    # bcrypt only accepts up to 72 bytes; unknown e-mails are rejected like wrong passwords
    if (
        not account or
        len(password) > 72 or
        not bcrypt.checkpw(password, account["password_hash"].encode())
    ):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    request.session.clear()
    request.session["faculty"] = {"email": email, "name": account["name"], "subject": account["subject"]}
    return {"name": account["name"], "subject": account["subject"]}


@app.post("/api/logout")
def api_logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/me")
def api_me(faculty: dict = Depends(require_faculty)):
    return {"name": faculty["name"], "subject": faculty["subject"]}


# -------------------- START CALLS --------------------

def parse_rolls(raw):
    """Accept a list or a comma/space separated string; upper-case and de-duplicate."""
    if isinstance(raw, str):
        raw = re.split(r"[\s,]+", raw)
    rolls = []
    for value in raw or []:
        roll = normalise_roll(value)
        if roll and roll not in rolls:
            rolls.append(roll)
    return rolls


def parse_year(raw):
    """"B.Tech 3rd Year" -> "3"."""
    match = re.search(r"[1-4]", str(raw or ""))
    return match.group(0) if match else ""


def parse_date(raw):
    raw = str(raw or "").strip()
    if not raw:
        return date_type.today().isoformat()
    if not DATE_PATTERN.match(raw):
        raise HTTPException(status_code=400, detail="Date must look like YYYY-MM-DD.")
    try:
        return date_type.fromisoformat(raw).isoformat()
    except ValueError:
        raise HTTPException(status_code=400, detail="Date is not a real calendar date.")


@app.post("/start-calls")
def start_calls(data: dict, faculty: dict = Depends(require_faculty)):
    # Sync route: FastAPI runs it in a worker thread, so the roster read and
    # Twilio requests do not block the event loop.
    # The subject always comes from the logged-in account, never from the browser
    subject = str(faculty.get("subject") or "").strip()
    if not subject:
        raise HTTPException(status_code=400, detail="Your account has no subject. Set one with scripts/add_faculty.py.")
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

        if (student["department"], student["section"], student["year"]) != (department, section, year):
            results.append({"roll": roll, "status": "Mismatch (Dept/Section/Year)"})
            continue

        language = call_routes.effective_language(student["language"])
        call = place_call(student["phone"], roll, subject, section, department, date, language)
        if call["error"]:
            results.append({"roll": roll, "status": f"Twilio Error: {call['error']}"})
            continue

        store.record_call_started(
            call["sid"], date, roll, subject, section, department,
            faculty_email=faculty["email"], language=language,
        )
        results.append({
            "roll": roll,
            "status": "Calling",
            "language": language,
            "student_name": student["student_name"],
        })

    return {"date": date, "results": results}


@app.get("/results")
def get_results(date: Optional[str] = None, faculty: dict = Depends(require_faculty)):
    """Status of this faculty member's calls for one date (default today)."""
    return store.results_for(faculty["email"], parse_date(date))


# -------------------- SHEETS API --------------------

@app.get("/api/worksheets")
def api_list_worksheets(faculty: dict = Depends(require_faculty)):
    return list_all_sheets()


@app.get("/api/worksheets/{title}")
def api_get_worksheet(title: str, faculty: dict = Depends(require_faculty)):
    rows = get_sheet_data(title)
    if rows is None:
        raise HTTPException(status_code=404, detail="Worksheet not found.")
    return rows


@app.get("/api/pending-count")
def api_pending_count(faculty: dict = Depends(require_faculty)):
    """Rows waiting in data/pending_rows.jsonl (shows the retry button)."""
    return {"pending": sheet_writer.pending_count()}


@app.post("/api/retry-pending")
def api_retry_pending(faculty: dict = Depends(require_faculty)):
    return sheet_writer.retry_pending()
