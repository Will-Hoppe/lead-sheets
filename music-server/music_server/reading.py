"""Bounded native reading transforms behind the authenticated music protocol."""
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import BoundedSemaphore

from .errors import MusicError
from .notation import validate_mei
from .transposition import transpose

_native = BoundedSemaphore(1)


@lru_cache(maxsize=8)
def _cached(source, semitones, target_signature):
    if semitones == 0 and target_signature is None:
        return transpose(source, 0)
    if not _native.acquire(timeout=2):
        raise MusicError(503, "transpose_busy", "Another reading key is being prepared. Please try again.")
    try:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "music_server.transposition"],
                input=json.dumps({"source": source, "semitones": semitones, "target_signature": target_signature}, ensure_ascii=False).encode(),
                capture_output=True, timeout=20, cwd=Path(__file__).resolve().parents[1],
                env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            )
        except subprocess.TimeoutExpired as error:
            raise MusicError(422, "transpose_timeout", "This score took too long to transpose. Try a smaller score.") from error
        try:
            payload = json.loads(result.stdout)
        except (ValueError, UnicodeDecodeError) as error:
            raise MusicError(422, "transpose_failed", "This reading key could not be prepared.") from error
        if result.returncode or "error" in payload:
            raise MusicError(422, "transpose_failed", payload.get("error", "This reading key could not be prepared.")[:240])
        return payload
    finally:
        _native.release()


def transpose_for_reading(source, semitones, target_signature=None):
    try:
        validate_mei(source)
        if type(semitones) is not int or not -24 <= semitones <= 24:
            raise ValueError("Choose a transposition between -24 and +24 semitones.")
        if target_signature is not None and (type(target_signature) is not int or not -7 <= target_signature <= 7):
            raise ValueError("Choose a supported key signature.")
    except ValueError as error:
        raise MusicError(422, "invalid_transposition", str(error)) from error
    return dict(_cached(source, semitones, target_signature))
