"""The optional tool that makes lead sheets from recordings, on this Mac, with reviewed files only."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import urllib.request
import zipfile

from . import config

NEEDS_MACOS = 14                                         # what the shipped transcriber was built for
HOME = config.HOME / "songs"
BINARY, MODELS, AUDIO = HOME / "sheetsage2/yue-transcribe", HOME / "sheetsage2/models", HOME / "audio-tools"


def installed():
    return BINARY.is_file()


def lock():
    return json.loads((config.ROOT / "docs/music/sheetsage2-lock.json").read_text())


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(url, target, expected, label, unpack=None):
    """Download once. A file that is not exactly the reviewed one is thrown away."""
    if target.is_file() and digest(target) == expected[-1]:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "lead-sheets"})
    with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as stream:
        total, done, shown = int(response.headers.get("Content-Length") or 0), 0, -10
        while block := response.read(1024 * 1024):
            stream.write(block)
            done += len(block)
            if total and done * 100 // total >= shown + 10:
                shown = done * 100 // total
                print(f"  {label}: {shown}%", flush=True)
    if digest(partial) != expected[0]:
        partial.unlink()
        raise SystemExit(f"{label} did not arrive as expected. Run this again; if it keeps failing, wait for an update.")
    if unpack:
        with zipfile.ZipFile(partial) as wheel, wheel.open(unpack) as source, target.open("wb") as stream:
            shutil.copyfileobj(source, stream)
        partial.unlink()
        if digest(target) != expected[1]:
            target.unlink()
            raise SystemExit(f"{label} did not unpack as expected.")
    else:
        os.replace(partial, target)


def unsuitable():
    """Why this computer cannot run the listener, or nothing when it can."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return "Making lead sheets from recordings needs a Mac with an Apple chip (M1 or newer). Everything else in the app works here."
    version = platform.mac_ver()[0]
    if 11 <= int(version.split(".")[0] or 0) < NEEDS_MACOS:   # an Apple chip never has 10; some programs are told so
        return f"Making lead sheets from recordings needs macOS {NEEDS_MACOS} or newer, and this Mac has {version}. Update it in System Settings, under General. Everything else in the app works now."
    return ""


def set_up():
    if reason := unsuitable():
        raise SystemExit(reason)
    pinned = lock()
    shipped = config.ROOT / "transcriber/yue-transcribe"
    if not shipped.is_file() or digest(shipped) != pinned["local_binary_sha256"]:
        raise SystemExit("This version does not include the transcriber. Check for an update and try again.")
    if shutil.disk_usage(config.HOME).free < 3 * 1024 ** 3:
        raise SystemExit("This needs about 3 GB of free space while it installs.")
    print("Downloading the music listener. It is about 1 GB, so this can take a while.")
    print("Its model is free for personal, noncommercial use only (CC BY-NC 4.0).")
    models, tools = pinned["models"], pinned["audio_tools"]
    for name, file in models["files"].items():
        fetch(f"https://huggingface.co/{models['repository']}/resolve/{models['revision']}/{name}", MODELS / name, (file["sha256"],), name.split("-")[0])
    fetch(tools["yt_dlp"]["wheel_url"], AUDIO / "yt_dlp.whl", (tools["yt_dlp"]["wheel_sha256"],), "Video tool")
    ffmpeg = tools["ffmpeg"]
    fetch(ffmpeg["wheel_url"], AUDIO / "ffmpeg", (ffmpeg["wheel_sha256"], ffmpeg["binary_sha256"]), "Audio tool", ffmpeg["binary_member"])
    (AUDIO / "ffmpeg").chmod(0o755)
    shutil.copy2(shipped, BINARY)
    BINARY.chmod(0o755)
    teach()
    print("Done. Tap + in Lead Sheets and name some songs.")


def teach():
    """Give the owner's Claude and Codex the instructions, and keep them current after updates."""
    if not installed():
        return
    skill = config.HOME / "skill/add-lead-sheets"
    shutil.rmtree(skill, ignore_errors=True)
    shutil.copytree(config.ROOT / "lead-sheets/skill/add-lead-sheets", skill)
    for home in (Path.home() / ".claude", Path.home() / ".codex"):
        link = home / "skills/add-lead-sheets"
        if home.is_dir() and not (link.exists() or link.is_symlink()):
            link.parent.mkdir(exist_ok=True)
            link.symlink_to(skill)


def command(arguments):
    """The song tool, told where this app is and how to save into it."""
    settings = config.Settings()
    url = f"http://127.0.0.1:{settings.get('port', config.PORT)}"
    environment = {**os.environ, "PYTHONPATH": str(config.ROOT / "song-pipeline"), "BERT_MUSIC_HOME": str(HOME), "MUSIC_APP_URL": url.replace("127.0.0.1", "localhost"),
                   "MUSIC_API_URL": url, "MUSIC_API_TOKEN": settings.secret("local_token")}
    (HOME / "songs").mkdir(parents=True, exist_ok=True, mode=0o700)
    return [sys.executable, "-P", "-m", "songs", *arguments], environment


def run(arguments):
    if not installed():
        raise SystemExit("Set this up first: lead-sheets add-songs-setup")
    line, environment = command(arguments)
    return subprocess.run(line, env=environment).returncode
