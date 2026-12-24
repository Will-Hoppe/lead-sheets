"""Carries locked songs to and from the place their links point to.

The browser locks and unlocks them, and the key is only in the link, so neither this
program nor that place can read a song on its way.
"""
import json
import os
import re
import urllib.error
import urllib.request

from music_server.errors import MusicError

MAX_PACKAGE = 4_000_000


def place():
    return os.environ.get("LEAD_SHEETS_LINKS", "https://notion-life-system.vercel.app")


def _ask(path, data=None, timeout=40):
    headers = {"User-Agent": "lead-sheets", **({"Content-Type": "application/octet-stream"} if data is not None else {})}
    try:
        with urllib.request.urlopen(urllib.request.Request(place() + path, data=data, headers=headers), timeout=timeout) as response:
            answer = response.read(MAX_PACKAGE + 1)
    except urllib.error.HTTPError as error:
        try:
            told = json.loads(error.read(10_000))["error"]
            raise MusicError(error.code, str(told["code"])[:60], str(told["message"])[:300]) from None
        except (ValueError, KeyError, TypeError):
            raise MusicError(502, "links_unavailable", "Links are not working right now.") from None
    except OSError:
        raise MusicError(502, "links_unavailable", "Links need the internet, and this computer could not reach it.") from None
    if len(answer) > MAX_PACKAGE:
        raise MusicError(502, "links_unavailable", "Links are not working right now.")
    return answer


def ready():
    try:
        return json.loads(_ask("/api/song-links", timeout=6)).get("ok") is True
    except (MusicError, ValueError, AttributeError):
        return False


def send(data):
    try:
        url = json.loads(_ask("/api/song-links", data))["url"]
    except (ValueError, KeyError, TypeError):
        url = ""
    if not isinstance(url, str) or not url.startswith(place() + "/s/"):
        raise MusicError(502, "links_unavailable", "Links are not working right now.")
    return url


def fetch(name):
    if not re.fullmatch(r"[A-Za-z0-9_-]{22}", name):
        raise MusicError(404, "not_found", "This link is incomplete.")
    return _ask(f"/api/song-links/{name}")
