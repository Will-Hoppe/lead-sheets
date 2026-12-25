"""Phones and tablets that connect straight to this computer over the home Wi-Fi."""
import hmac
import ipaddress
import logging
import re
import socket
import subprocess
import sys

from music_server.errors import MusicError

from . import config, sync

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
    def __init__(self, port, store, name, songs=None):
        self.port, self.store, self.name, self.songs, self.link, self.identity, self.changes = port, store, name, songs, None, None, 0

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

    def forget(self):
        """Every phone has to be paired again."""
        if self.link:
            self.identity.change_key()
            for session in list(self.link.sessions.values()):
                session.trusted = False

    def introduction(self):
        """Everything a phone must know to connect. Only for someone who is signed in."""
        if not self.link or not self.link.listening:
            return {"ready": False}
        return {"ready": True, "name": self.title(), "hosts": hosts(), "port": self.port, "user": self.identity.user, "password": self.identity.password,
                "fingerprint": self.identity.fingerprint, "key": self.identity.key_phrase}

    def title(self):
        name = self.name()
        return f"{name}’s computer" if name else "your computer"

    def answer(self, session, request, body):
        """The password only opens the connection, and someone listening on the Wi-Fi could replay that. The key travels inside it."""
        if request.get("do") == "check":
            return {"received": len(body)}, bytes(min(int(request.get("send", 0)), MAX_CHECK))
        if request.get("do") == "hello":
            session.trusted = hmac.compare_digest(str(request.get("key")).encode(), self.identity.key_phrase.encode())
        if not session.trusted:
            return {"error": "This computer does not know this phone any more. Pair them again.", "code": "unpaired"}, b""
        if request["do"] == "hello":
            return {"name": self.title(), "hosts": hosts(), "library": self.identity.library}, b""
        try:
            if request["do"] == "songs":                    # asked for on the phone, made on this computer
                return self.songs.act(request["act"]) if request.get("act") else self.songs.list(), b""
            reply, content = sync.answer(self.store, request, body)
            if request["do"] == "apply" and "stamp" in reply:
                self.changes += 1                       # an open page looks at this to know when to load the list again
            return reply, content
        except MusicError as error:
            return {"error": error.message, "code": error.code}, b""
