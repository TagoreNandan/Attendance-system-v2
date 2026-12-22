"""Attendance notification server.

Run locally:  uvicorn app.main:app --port 8001   (and expose it with ngrok)
"""

import logging
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app import config
from app.routes import auth, calls, dashboard
from app.security import SecretMaskFilter
from app.services import sheet_writer
from app.services.caller import trial_mode
from app.services.replies import close_stale_calls
from app.services.sheets import RosterError, SheetsConfigError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# uvicorn's access log prints request paths; hide the webhook secret in them
for _name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(SecretMaskFilter())
logger = logging.getLogger(__name__)

SESSION_MAX_AGE_SECONDS = 8 * 60 * 60
STALE_CHECK_EVERY_SECONDS = 30


def _retry_pending_rows() -> None:
    try:
        if sheet_writer.pending_count():
            logger.info("Retrying queued sheet rows: %s", sheet_writer.retry_pending())
    except Exception:
        logger.exception("Retrying queued rows failed")


def build_time() -> str:
    """When the newest .py file was saved, to tell which code is running."""
    newest = max(
        path.stat().st_mtime
        for path in config.PROJECT_DIR.glob("**/*.py")
        if ".venv" not in path.parts
    )
    return datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M")


def _close_stale_calls_forever(stop: threading.Event) -> None:
    """Every 30 s, close calls that never got a reply or a status callback."""
    while not stop.wait(STALE_CHECK_EVERY_SECONDS):
        try:
            close_stale_calls()
        except Exception:
            logger.exception("Closing stale calls failed")


def _on_off(flag: bool) -> str:
    return "on" if flag else "off"


def startup_line() -> str:
    """One line summarising the settings the server started with."""
    return (
        f"Attendance server ready | build: {build_time()} "
        f"| languages: {', '.join(calls.SPOKEN_LANGUAGES)} "
        f"| recording: {_on_off(calls.recording_enabled())} "
        f"| signature check: {_on_off(config.env_flag('VALIDATE_TWILIO_SIGNATURE', default=True))} "
        f"| twilio: {'trial' if trial_mode() else 'full'} mode "
        f"| webhooks: {webhook_mode_text()}"
    )


def webhook_mode_text() -> str:
    """The webhook protection mode, with a warning if its secret is missing."""
    mode = config.webhook_protection()
    if config.uses_secret_url() and not config.webhook_secret():
        return f"{mode} (WEBHOOK_SECRET missing!)"
    return mode


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Log the startup line and run the background threads while the app is up."""
    logger.info(startup_line())
    # Rows that could not be written last time; done in the background so a
    # slow Google API does not delay startup
    threading.Thread(target=_retry_pending_rows, daemon=True).start()
    stop = threading.Event()
    threading.Thread(target=_close_stale_calls_forever, args=(stop,), daemon=True).start()
    yield
    stop.set()


def _session_secret() -> str:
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
app.include_router(calls.router)
app.include_router(calls.router, prefix=WEBHOOK_PREFIX)
app.include_router(auth.router)
app.include_router(dashboard.router)


@app.exception_handler(SheetsConfigError)
@app.exception_handler(RosterError)
async def sheets_problem(request: Request, error: Exception):
    """Reply 503 with the reason when Google Sheets is misconfigured."""
    logger.error("Google Sheets problem: %s", error)
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.get("/")
def serve_ui():
    """The dashboard page."""
    return FileResponse(config.PROJECT_DIR / "frontend" / "index.html")
