"""Keeps the app running and swaps versions. Standard library only; copied beside the releases.

lead-sheets serve      run the app, restarting it after an update
lead-sheets <command>  run a command of the installed version
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import urllib.request

HOME = Path(os.environ.get("LEAD_SHEETS_HOME", Path(__file__).resolve().parent))
CURRENT, PREVIOUS, FAILED = HOME / "current.txt", HOME / "previous.txt", HOME / "failed-update.txt"
UPDATED = 75            # the app exits with this after preparing a new version
START_SECONDS = 90


def release(pointer=CURRENT):
    return HOME / "releases" / pointer.read_text().strip()


def command(root, *arguments):
    python = root / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    path = os.pathsep.join([str(root / "music-server"), str(root / "lead-sheets")])
    # -P: a file named like a Python module in the folder someone stands in must not be run.
    return [str(python), "-P", "-m", "lead_sheets", *arguments], {**os.environ, "PYTHONPATH": path, "LEAD_SHEETS_HOME": str(HOME)}


def answers(version, process):
    """True once the new version replies; False when it stops or stays silent."""
    port = json.loads((HOME / "settings.json").read_text()).get("port", 8787)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + START_SECONDS
    while time.monotonic() < deadline and process.poll() is None:
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/session", timeout=3) as response:
                if json.load(response).get("version") == version:
                    return True
        except (OSError, ValueError):
            pass
        time.sleep(.5)
    return False


def serve():
    process = None

    def stop(*_):
        if process and process.poll() is None:
            process.terminate()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    quick_failures = 0
    while True:
        root, started = release(), time.monotonic()
        arguments, environment = command(root, "run")
        process = subprocess.Popen(arguments, env=environment, cwd=HOME)
        if PREVIOUS.is_file():
            if answers(root.name, process):
                PREVIOUS.unlink()
                FAILED.unlink(missing_ok=True)
            else:
                process.kill()
                process.wait()
                FAILED.write_text(root.name)
                os.replace(PREVIOUS, CURRENT)       # back to the version that worked
                continue
        code = process.wait()
        if code == UPDATED:
            continue
        quick_failures = quick_failures + 1 if time.monotonic() - started < 10 else 0
        time.sleep(min(60, 2 ** quick_failures))


def main():
    if sys.argv[1:] == ["serve"]:
        return serve()
    arguments, environment = command(release(), *(sys.argv[1:] or ["open"]))
    raise SystemExit(subprocess.run(arguments, env=environment).returncode)


if __name__ == "__main__":
    main()
