"""Audio conversion with ffmpeg (used by scripts/benchmark.py).

Install on macOS with:  brew install ffmpeg
"""

import shutil
import subprocess
from pathlib import Path

FFMPEG_TIMEOUT_SECONDS = 60


class AudioError(RuntimeError):
    """ffmpeg is missing or could not convert the audio."""


def ffmpeg_available():
    """True when ffmpeg is on the PATH."""
    return shutil.which("ffmpeg") is not None


def _run_ffmpeg(args):
    if not ffmpeg_available():
        raise AudioError("ffmpeg is not installed. On macOS run: brew install ffmpeg")
    try:
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
            check=True,
            capture_output=True,
            timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except subprocess.CalledProcessError as error:
        message = error.stderr.decode(errors="ignore").strip()[:300]
        raise AudioError(f"ffmpeg could not convert the audio: {message}") from error
    except subprocess.TimeoutExpired as error:
        raise AudioError("ffmpeg took too long") from error


def to_wav_16k(source, target):
    """Any audio file -> 16 kHz, mono, 16-bit WAV (what speech engines expect)."""
    _run_ffmpeg(["-i", str(source), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(target)])
    return Path(target)


def simulate_phone(source, target):
    """Make clean audio sound like a phone call.

    Phone lines carry 300-3400 Hz at 8 kHz with mu-law compression, so we
    band-limit, encode to 8 kHz mu-law, then convert back to 16 kHz WAV.
    """
    target = Path(target)
    narrowband = target.with_name(target.stem + "_8k_mulaw.wav")
    try:
        _run_ffmpeg(
            [
                "-i",
                str(source),
                "-af",
                "highpass=f=300,lowpass=f=3400",
                "-ac",
                "1",
                "-ar",
                "8000",
                "-c:a",
                "pcm_mulaw",
                str(narrowband),
            ]
        )
        to_wav_16k(narrowband, target)
    finally:
        narrowband.unlink(missing_ok=True)
    return target
