"""Download a Twilio call recording (needs a paid account; trial accounts block <Record>)."""

import re
import time

import requests

from app import config

DOWNLOAD_TIMEOUT_SECONDS = 30
# The recording can take a moment to become available after the call
DOWNLOAD_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 2


def safe_file_stem(call_sid):
    """Only letters, digits, '-' and '_' so a CallSid can be used as a file name."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(call_sid))[:64] or "recording"


def download_recording(recording_url, call_sid, sleep=time.sleep):
    """Save <recording_url>.wav as data/audio/<CallSid>.wav and return the path."""
    audio_dir = config.data_dir() / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    path = audio_dir / f"{safe_file_stem(call_sid)}.wav"
    auth = (config.env("TWILIO_SID"), config.env("TWILIO_TOKEN"))

    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        response = requests.get(recording_url + ".wav", auth=auth, timeout=DOWNLOAD_TIMEOUT_SECONDS)
        if response.status_code == 200:
            path.write_bytes(response.content)
            return path
        if response.status_code != 404 or attempt == DOWNLOAD_ATTEMPTS:
            response.raise_for_status()
        sleep(RETRY_DELAY_SECONDS)
    raise RuntimeError("Recording could not be downloaded")
