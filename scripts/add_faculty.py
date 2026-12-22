"""Create or update a faculty login in faculty_accounts.json.

Usage (from the project root):
    python scripts/add_faculty.py

Only a bcrypt hash of the password is stored. faculty_accounts.json is
gitignored and must never be committed.
"""

import json
import logging
import os
from getpass import getpass
from pathlib import Path

import bcrypt

logger = logging.getLogger(__name__)

ACCOUNTS_FILE = Path(__file__).resolve().parent.parent / "faculty_accounts.json"


def main():
    """Ask for the account details and save them."""
    accounts = {}
    if ACCOUNTS_FILE.exists():
        with open(ACCOUNTS_FILE) as f:
            accounts = json.load(f)

    email = input("Faculty e-mail: ").strip().lower()
    if not email or "@" not in email:
        raise SystemExit("A valid e-mail is required.")

    existing = accounts.get(email, {})
    if existing:
        logger.info(f"Updating existing account for {email} (press Enter to keep current values).")

    name = input(f"Display name [{existing.get('name', '')}]: ").strip() or existing.get("name", "")
    subject = input(f"Subject [{existing.get('subject', '')}]: ").strip() or existing.get(
        "subject", ""
    )
    if not name or not subject:
        raise SystemExit("Name and subject are required.")

    password = getpass("Password: ")
    if password != getpass("Confirm password: "):
        raise SystemExit("Passwords do not match.")
    if len(password) < 8:
        raise SystemExit("Password must be at least 8 characters.")
    if len(password.encode()) > 72:
        raise SystemExit("Password must be at most 72 bytes (bcrypt limit).")

    accounts[email] = {
        "name": name,
        "subject": subject,
        "password_hash": bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode(),
    }

    with open(ACCOUNTS_FILE, "w") as f:
        json.dump(accounts, f, indent=2)
    os.chmod(ACCOUNTS_FILE, 0o600)

    logger.info(f"Saved {email} to {ACCOUNTS_FILE.name}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
