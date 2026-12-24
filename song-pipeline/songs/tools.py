"""The reviewed local programs: yt-dlp, ffmpeg and the SheetSage2 transcriber."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import time
import urllib.parse
import wave

HOME = Path(os.environ.get("BERT_MUSIC_HOME", Path.home() / ".local/share/bert-music"))
AUDIO, SHEETSAGE = HOME / "audio-tools", HOME / "sheetsage2"
MAX_SECONDS = 15 * 60
RATE = 24000                    # the rate the model listens at


def lock():
    here = Path(__file__).resolve().parents[1]
    path = next(p for p in (here / "sheetsage2-lock.json", here.parent / "docs/music/sheetsage2-lock.json") if p.is_file())
    return json.loads(path.read_text())


_checked = set()


def checked(path, expected):
    """Only ever run the exact files that were reviewed."""
    if path not in _checked:
        if not path.is_file():
            raise RuntimeError(f"{path} is missing; see docs/music/adding-songs.md")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise RuntimeError(f"{path} is not the reviewed version; see docs/music/adding-songs.md")
        _checked.add(path)
    return path


def limits(cpu, size):
    def apply():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 10))
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))
    return apply


def run_ytdlp(arguments, timeout=90, folder=None):
    wheel = checked(AUDIO / "yt_dlp.whl", lock()["audio_tools"]["yt_dlp"]["wheel_sha256"])
    boot = "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('yt_dlp',run_name='__main__')"
    with tempfile.TemporaryDirectory(prefix="bert-music-yt-") as scratch:
        command = [sys.executable, "-I", "-c", boot, str(wheel), "--ignore-config", "--no-plugin-dirs", "--no-js-runtimes",
                   "--no-remote-components", "--no-cache-dir", "--no-update", "--no-cookies", "--no-cookies-from-browser",
                   "--no-playlist", "--socket-timeout", "20", "--retries", "3", "--extractor-retries", "2", "--no-progress", *arguments]
        result = subprocess.run(command, cwd=folder or scratch, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                                env={"PATH": "/usr/bin:/bin", "HOME": scratch, "TMPDIR": scratch}, preexec_fn=limits(120, 128 * 1024 * 1024))
    if result.returncode:
        # Error lines name the cause; never repeat signed media addresses.
        lines = [l for l in result.stderr.decode(errors="replace").splitlines() if l.startswith("ERROR")]
        reason = re.sub(r"https?://\S+", "", lines[-1] if lines else "no reason given")[:300]
        raise RuntimeError(f"YouTube did not provide it ({reason})")
    return result.stdout


def video_id(url):
    parts = urllib.parse.urlsplit(url)
    found = ""
    if parts.scheme == "https" and not parts.username:
        if parts.hostname == "youtu.be":
            found = parts.path.strip("/")
        elif parts.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"} and parts.path == "/watch":
            found = urllib.parse.parse_qs(parts.query).get("v", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", found):
        raise ValueError("Give a youtube.com or youtu.be link to one video")
    return found


def seconds_of(wav):
    with wave.open(str(wav)) as sample:
        return sample.getnframes() / sample.getframerate()


def to_wav(source, target):
    """Decode any audio file to the model's mono 24 kHz. Checks the result, not just the exit code."""
    ffmpeg = checked(AUDIO / "ffmpeg", lock()["audio_tools"]["ffmpeg"]["binary_sha256"])
    result = subprocess.run([str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-protocol_whitelist", "file",
                             "-i", str(source), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le",
                             "-t", str(MAX_SECONDS + 1), "-f", "wav", str(target)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180,
                            env={"PATH": "/usr/bin:/bin"}, preexec_fn=limits(120, 128 * 1024 * 1024))
    try:
        seconds = seconds_of(target)
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        seconds = 0
    if seconds < 1 or (result.returncode and result.stderr.strip()):
        raise RuntimeError("The audio could not be decoded")
    if seconds > MAX_SECONDS:
        raise RuntimeError(f"The recording is longer than {MAX_SECONDS // 60} minutes; pick a single song")
    return seconds


def download_audio(url, folder):
    """Fetch one video's audio track into a temporary folder and return a checked WAV."""
    identifier = video_id(url)
    link = "https://www.youtube.com/watch?v=" + identifier
    details = json.loads(run_ytdlp(["--skip-download", "--dump-single-json", link]))
    expected = float(details.get("duration") or 0)
    if not 1 <= expected <= MAX_SECONDS:
        raise RuntimeError(f"The video is {expected / 60:.0f} minutes long; pick a single song")
    failure = None
    for pause in (0, 5, 20):                # YouTube sometimes offers no formats for a moment
        time.sleep(pause)
        try:
            run_ytdlp(["-f", "140/251/bestaudio/best[acodec!=none]", "-o", "audio.%(ext)s", "--max-filesize", "100M", link], timeout=240, folder=str(folder))
            source = next(p for p in Path(folder).glob("audio.*") if p.suffix not in {".wav", ".part"})
            wav = Path(folder) / "song.wav"
            heard = to_wav(source, wav)
            if abs(heard - expected) > 3:
                raise RuntimeError(f"Only {heard:.0f} of {expected:.0f} seconds arrived")
            return wav, {"url": link, "video_title": details.get("title"), "channel": details.get("channel"), "seconds": round(heard, 1)}
        except (RuntimeError, StopIteration, subprocess.TimeoutExpired) as error:
            failure = error
        finally:
            for leftover in Path(folder).glob("audio.*"):
                leftover.unlink()
    raise RuntimeError(str(failure) or "The audio did not download")


def transcribe(wav, folder, say=lambda text: None):
    """Run the local model once and return its ABC. One job at a time uses the GPU."""
    pinned = lock()
    binary = checked(SHEETSAGE / "yue-transcribe", pinned["local_binary_sha256"])
    for name, expected in pinned["models"]["files"].items():
        checked(SHEETSAGE / "models" / name, expected["sha256"])
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    score, log = folder / "transcription.abc", folder / "transcriber.log"
    seconds = seconds_of(wav)
    with (HOME / "transcriber.lock").open("w") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say("waiting for another transcription to finish")
            fcntl.flock(guard, fcntl.LOCK_EX)
        failure = "unknown"
        for attempt in range(2):
            score.unlink(missing_ok=True)
            started = time.monotonic()
            with tempfile.TemporaryDirectory(prefix="bert-music-model-") as scratch, log.open("w") as output:
                try:
                    code = subprocess.run([str(binary), "--model", str(SHEETSAGE / "models/SheetSage2-Q8_0.gguf"), "--audio", str(wav),
                                           "--out", str(score), "--device", "MTL0"], cwd=scratch, stdin=subprocess.DEVNULL,
                                          stdout=output, stderr=output, timeout=300 + 4 * seconds,
                                          env={"PATH": "/usr/bin:/bin", "HOME": scratch, "TMPDIR": scratch},
                                          preexec_fn=limits(1800, 256 * 1024 * 1024)).returncode
                except subprocess.TimeoutExpired:
                    code = "timeout"
            text = log.read_text(errors="replace")
            decoded = [int(n) for n in re.findall(r"\[SheetSage\] Decoded: (\d+) tokens", text)]
            if code == 0 and score.is_file() and decoded and max(decoded) < pinned["inference"]["max_output_tokens"]:
                return score.read_text(), {"seconds": round(time.monotonic() - started), "windows": len(decoded)}
            failure = "the song has more notes than the model can hold" if decoded and max(decoded) >= pinned["inference"]["max_output_tokens"] else f"exit {code}"
            if failure.startswith("the song"):
                break
            time.sleep(5)
    raise RuntimeError(f"The transcription did not finish ({failure}); see {log}")
