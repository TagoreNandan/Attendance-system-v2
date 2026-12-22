"""Faculty login, logout and session lookup for the dashboard."""

import json
import logging

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request

from app import config
from app.security import require_faculty

logger = logging.getLogger(__name__)

router = APIRouter()

FACULTY_ACCOUNTS_FILE = config.PROJECT_DIR / "faculty_accounts.json"


@router.post("/api/login")
def api_login(data: dict, request: Request):
    """Check e-mail and password against faculty_accounts.json and start a session."""
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "").encode()

    try:
        with open(FACULTY_ACCOUNTS_FILE) as f:
            accounts = json.load(f)
    except FileNotFoundError:
        logger.error("faculty_accounts.json not found. Create it with scripts/add_faculty.py")
        raise HTTPException(
            status_code=503, detail="Login is not configured on the server."
        ) from None

    account = accounts.get(email)

    # bcrypt only accepts up to 72 bytes; unknown e-mails are rejected like wrong passwords
    if (
        not account
        or len(password) > 72
        or not bcrypt.checkpw(password, account["password_hash"].encode())
    ):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    request.session.clear()
    request.session["faculty"] = {
        "email": email,
        "name": account["name"],
        "subject": account["subject"],
    }
    return {"name": account["name"], "subject": account["subject"]}


@router.post("/api/logout")
def api_logout(request: Request):
    """End the session."""
    request.session.clear()
    return {"ok": True}


@router.get("/api/me")
def api_me(faculty: dict = Depends(require_faculty)):
    """Name and subject of the logged-in faculty member."""
    return {"name": faculty["name"], "subject": faculty["subject"]}
