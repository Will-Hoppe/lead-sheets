"""Starting with the computer, on macOS, Linux and Windows."""
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
import sys

from . import config

UPDATED = 75                                            # agreed with launcher.py
LABEL = "app.lead-sheets"


def free_port(start=config.PORT):
    for port in range(start, start + 50):
        with socket.socket() as probe:
            if os.name != "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("0.0.0.0", port))
                return port
            except OSError:
                continue
    raise RuntimeError("No free port was found")


def agent_path():
    return Path.home() / f"Library/LaunchAgents/{LABEL}.plist"


def unit_path():
    return Path.home() / ".config/systemd/user/lead-sheets.service"


def start_with_computer():
    """Run now and at every sign-in. Returns False when this system has no way to."""
    program = str(config.HOME / "bin/lead-sheets")
    if sys.platform == "darwin":
        path = agent_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        log = str(config.HOME / "app.log")
        path.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": [program, "serve"], "RunAtLoad": True, "KeepAlive": True,
                                         "ProcessType": "Interactive", "StandardOutPath": log, "StandardErrorPath": log}))
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
        return subprocess.run(["launchctl", "bootstrap", domain, str(path)], capture_output=True).returncode == 0
    if sys.platform.startswith("linux") and shutil.which("systemctl"):
        path = unit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"[Unit]\nDescription=Lead Sheets\n\n[Service]\nExecStart={program} serve\nRestart=always\n\n[Install]\nWantedBy=default.target\n")
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        return subprocess.run(["systemctl", "--user", "enable", "--now", "lead-sheets"], capture_output=True).returncode == 0
    return False


def stop_starting():
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
        agent_path().unlink(missing_ok=True)
    elif unit_path().is_file():
        subprocess.run(["systemctl", "--user", "disable", "--now", "lead-sheets"], capture_output=True)
        unit_path().unlink()


def restart():
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    elif unit_path().is_file():
        subprocess.run(["systemctl", "--user", "restart", "lead-sheets"], capture_output=True)
