"""Phones and tablets that connect straight to this computer over the home Wi-Fi."""
import ipaddress
import logging
import re
import socket
import subprocess
import sys

from . import config

MAX_CHECK = 16 * 1024 * 1024


def hosts():
    """Where this computer can be found at home: its name first on a Mac, then every private address it has."""
    found = []
    def ask(*command):
        try:
            return subprocess.run(command, capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    if sys.platform == "darwin":
        if name := ask("/usr/sbin/scutil", "--get", "LocalHostName").strip():
            found.append(f"{name}.local")
        known = re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)", ask("/sbin/ifconfig"))
    else:
        known = [address for address in ask("hostname", "-I").split() if ":" not in address]
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))             # sends nothing; it only picks the outgoing address
            known.insert(0, probe.getsockname()[0])
    except OSError:
        pass
    at_home = lambda address: address.is_private and not address.is_loopback and not address.is_link_local
    return found + [address for address in dict.fromkeys(known) if at_home(ipaddress.IPv4Address(address))]


class Phones:
    def __init__(self, port):
        self.port, self.link, self.identity = port, None, None

    def start(self):
        try:
            from .direct import Identity, Link
            self.identity = Identity(config.HOME / "phones.json")
            self.link = Link(self.identity, self.port, self.answer).start()
        except Exception:                               # the app itself must still open
            logging.exception("Phones cannot connect directly")

    def stop(self):
        if self.link:
            self.link.stop()

    def introduction(self):
        """Everything a phone must know to connect. Only for someone who is signed in."""
        if not self.link:
            return {"ready": False}
        return {"ready": True, "hosts": hosts(), "port": self.port, "user": self.identity.user, "password": self.identity.password, "fingerprint": self.identity.fingerprint}

    def answer(self, _, request, body):
        if request.get("do") == "check":
            return {"received": len(body)}, bytes(min(int(request.get("send", 0)), MAX_CHECK))
        return {"error": "This is not available. Update Lead Sheets on the computer."}, b""
