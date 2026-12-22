"""Reliable sheet writes.

save_row() tries to append a row to a daily worksheet. If Google Sheets keeps
failing, the row is stored in data/pending_rows.jsonl so nothing is lost, and
retry_pending() writes those rows later (on startup or from the dashboard).
"""

import json
import logging
import threading
import time

from app import config
from app.services import sheets

logger = logging.getLogger(__name__)

# Seconds to wait before each retry (first attempt + 3 retries)
RETRY_DELAYS = (1, 2, 4)

_queue_lock = threading.Lock()


def save_row(sheet_name, row, sleep=time.sleep):
    """Append one row. Returns "saved", or "queued" if every attempt failed."""
    for attempt, delay in enumerate((0,) + RETRY_DELAYS, start=1):
        if delay:
            sleep(delay)
        try:
            sheets.append_row(sheet_name, row)
            return "saved"
        except Exception as error:
            logger.warning("Sheet write attempt %d to %s failed: %s", attempt, sheet_name, error)

    _add_to_queue(sheet_name, row)
    return "queued"


def _pending_file():
    return config.data_dir() / "pending_rows.jsonl"


def _add_to_queue(sheet_name, row):
    path = _pending_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _queue_lock, open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"sheet_name": sheet_name, "row": row}, ensure_ascii=False) + "\n")
    logger.error("Queued row for %s in %s", sheet_name, path)


def pending_count():
    """Number of rows waiting in the pending queue."""
    path = _pending_file()
    if not path.exists():
        return 0
    with _queue_lock, open(path, encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())


def retry_pending():
    """Try every queued row once. Rows that still fail stay in the queue."""
    path = _pending_file()
    with _queue_lock:
        if not path.exists():
            return {"saved": 0, "still_pending": 0}
        with open(path, encoding="utf-8") as f:
            entries = [json.loads(line) for line in f if line.strip()]

        still_pending = []
        for entry in entries:
            try:
                sheets.append_row(entry["sheet_name"], entry["row"])
            except Exception as error:
                logger.warning("Pending row for %s still failing: %s", entry["sheet_name"], error)
                still_pending.append(entry)

        with open(path, "w", encoding="utf-8") as f:
            for entry in still_pending:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return {"saved": len(entries) - len(still_pending), "still_pending": len(still_pending)}
