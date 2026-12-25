"""Fetch a newer version, prove it works here, back up the songs, then switch to it."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

from . import config

REPOSITORY = "Will-Hoppe/lead-sheets"
VERSION_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/main/version.json"
ARCHIVE_URL = f"https://codeload.github.com/{REPOSITORY}/tar.gz/refs/heads/main"
MAX_ARCHIVE = 200 * 1024 * 1024
KEEP_BACKUPS = 10
OFFLINE = ("dns error", "error sending request", "failed to fetch", "connection reset", "timed out")   # how uv reports a network problem


def sources():
    other = os.environ.get("LEAD_SHEETS_SOURCE")        # a local folder served for testing
    return (f"{other}/version.json", f"{other}/lead-sheets.tar.gz") if other else (VERSION_URL, ARCHIVE_URL)


def order(version):
    if not re.fullmatch(r"\d{1,6}(\.\d{1,6}){1,3}", version):
        raise ValueError("Unknown version")
    return tuple(int(part) for part in version.split("."))


def fetch(url, limit, target=None):
    request = urllib.request.Request(url, headers={"User-Agent": "lead-sheets", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=60) as response:
        size, parts = 0, []
        while block := response.read(1024 * 1024):
            size += len(block)
            if size > limit:
                raise ValueError("The download is larger than expected")
            target.write(block) if target else parts.append(block)
    return b"".join(parts)


def latest():
    facts = json.loads(fetch(sources()[0], 100_000))
    order(facts["version"])
    return {"version": facts["version"], "notes": [str(n)[:300] for n in facts.get("notes", [])][:12]}


def uv():
    own = config.HOME / "bin" / ("uv.exe" if os.name == "nt" else "uv")
    found = str(own) if own.is_file() else shutil.which("uv")
    if not found:
        raise RuntimeError("The installer's helper (uv) is missing; run the install command again")
    return found


def prepare(tree):
    """Turn an unpacked download into a ready release, or raise with nothing changed."""
    version = json.loads((tree / "version.json").read_text())["version"]
    order(version)
    config.RELEASES.mkdir(parents=True, exist_ok=True)
    target, building = config.RELEASES / version, config.RELEASES / f".building-{version}"
    shutil.rmtree(building, ignore_errors=True)
    shutil.copytree(tree, building, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__"))
    python = building / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    environment = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}}
    for command in ([uv(), "venv", "--quiet", "--relocatable", "--python", "3.13", str(building / ".venv")],
                    [uv(), "pip", "install", "--quiet", "--only-binary", ":all:", "--python", str(python), "-r", str(building / "music-server/requirements.txt")]):
        for pause in (5, 15, 0):
            result = subprocess.run(command, capture_output=True, text=True, env=environment, timeout=900)
            offline = bool(result.returncode) and any(sign in result.stderr.lower() for sign in OFFLINE)
            if not offline:
                break
            time.sleep(pause)
        if offline:
            raise RuntimeError("The music tools could not be downloaded, because this computer could not reach pypi.org. Check the internet connection, turn off any VPN or ad blocker, and try again.")
        if result.returncode:
            raise RuntimeError("The music tools could not be installed: " + result.stderr.strip()[-600:])
    check = subprocess.run([str(python), "-m", "music_server.release_check"], cwd=building / "music-server", capture_output=True, text=True, env=environment, timeout=300)
    if check.returncode:
        raise RuntimeError("The new version did not pass its own check on this computer: " + check.stderr.strip()[-600:])
    if target.exists():
        shutil.rmtree(target)
    os.replace(building, target)
    return version


def back_up():
    """A full copy of the songs, kept on this computer."""
    from music_server.store import MusicStore
    target = config.BACKUPS / time.strftime("%Y-%m-%d-%H%M%S")
    config.BACKUPS.mkdir(parents=True, exist_ok=True, mode=0o700)
    MusicStore(config.DATA).backup(target)
    for old in sorted(p for p in config.BACKUPS.iterdir() if re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{6}", p.name))[:-KEEP_BACKUPS]:
        shutil.rmtree(old)
    return target


def switch(version):
    current = config.HOME / "current.txt"
    if current.is_file() and current.read_text().strip() != version:
        config.write_private(config.HOME / "previous.txt", current.read_text())
    shutil.copy2(config.RELEASES / version / "lead-sheets/launcher.py", config.HOME / "launcher.new")
    os.replace(config.HOME / "launcher.new", config.HOME / "launcher.py")
    config.write_private(current, version)
    keep = {version, (config.HOME / "previous.txt").read_text().strip() if (config.HOME / "previous.txt").is_file() else version}
    for old in config.RELEASES.iterdir():
        if old.name not in keep:
            shutil.rmtree(old, ignore_errors=True)


def download_and_prepare():
    with tempfile.TemporaryDirectory(prefix="lead-sheets-update-") as scratch:
        archive, tree = Path(scratch) / "download.tar.gz", Path(scratch) / "tree"
        with archive.open("wb") as stream:
            fetch(sources()[1], MAX_ARCHIVE, stream)
        with tarfile.open(archive) as bundle:
            bundle.extractall(tree, filter="data")
        inside = [p for p in tree.iterdir() if p.is_dir()]
        root = tree if (tree / "version.json").is_file() else inside[0]
        return prepare(root)


class Updater:
    """Checks a few times a day and installs when asked."""

    def __init__(self, restart):
        self.restart, self.lock = restart, threading.Lock()
        self.found, self.error, self.working, self.checked = None, "", False, 0.0

    def status(self):
        here = config.version()
        failed = config.HOME / "failed-update.txt"
        return {"version": here, "available": self.found if self.found and order(self.found["version"]) > order(here) else None,
                "working": self.working, "error": self.error,
                "went_back": failed.read_text().strip() if failed.is_file() else None}

    def check(self, quiet=False):
        try:
            self.found, self.checked = latest(), time.time()
            if not quiet:
                self.error = ""
        except (OSError, ValueError, KeyError) as error:
            if not quiet:
                self.error = "No released version was found yet." if isinstance(error, urllib.error.HTTPError) and error.code == 404 else "Could not check for updates. Check the internet connection."
        return self.status()

    def install(self):
        with self.lock:
            if self.working:
                return
            self.working, self.error = True, ""
        threading.Thread(target=self._install, name="update", daemon=True).start()

    def _install(self):
        try:
            version = download_and_prepare()
            if order(version) <= order(config.version()):
                self.working = False
                return
            back_up()
            switch(version)
            self.restart()
        except Exception as error:
            self.error = f"The update did not install, and nothing changed. {error}"[:700]
            self.working = False
