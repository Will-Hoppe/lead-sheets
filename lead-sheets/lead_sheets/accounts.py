"""One owner per copy: a name and password made on first use, and signed-in devices."""
import hashlib
import hmac
import json
import secrets
import threading
import time

from music_server.errors import MusicError

from .config import read_json, write_private

SESSION_SECONDS = 180 * 24 * 3600
FREE_TRIES, WAIT = 5, 30


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _scramble(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32).hex()


class Accounts:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.failures, self.blocked_until = 0, 0.0

    def _read(self):
        return read_json(self.path, {"account": None, "setup": None, "sessions": {}})

    def _write(self, state):
        write_private(self.path, json.dumps(state, ensure_ascii=False))

    def exists(self):
        return bool(self._read()["account"])

    def name(self):
        return (self._read()["account"] or {}).get("name", "")

    def setup_code(self):
        """A one-time code, shown only on this computer, that lets its holder choose the password."""
        with self.lock:
            state, code = self._read(), secrets.token_urlsafe(18)
            state["setup"] = _digest(code)
            self._write(state)
        return code

    def create(self, code, name, password):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            raise MusicError(400, "invalid_name", "Type your name, up to 60 letters.")
        if not isinstance(password, str) or not 8 <= len(password) <= 200:
            raise MusicError(400, "invalid_password", "Choose a password of at least 8 characters.")
        with self.lock:
            state = self._read()
            if not isinstance(code, str) or not state["setup"] or not hmac.compare_digest(_digest(code), state["setup"]):
                raise MusicError(403, "setup_code", "This setup link has been used or replaced. Run “lead-sheets open” on your computer for a new one.")
            salt = secrets.token_hex(16)
            # A new password signs every other device out.
            state = {"account": {"name": name.strip(), "salt": salt, "password": _scramble(password, salt)}, "setup": None, "sessions": {}}
            return self._start(state)

    def sign_in(self, password):
        with self.lock:
            if time.monotonic() < self.blocked_until:
                raise MusicError(429, "wait", "Too many wrong tries. Wait half a minute and try again.")
            state = self._read()
            account = state["account"]
            given = password if isinstance(password, str) and len(password) <= 200 else ""
            if not account or not hmac.compare_digest(_scramble(given, account["salt"]), account["password"]):
                self.failures += 1
                if self.failures >= FREE_TRIES:
                    self.blocked_until = time.monotonic() + WAIT
                raise MusicError(401, "wrong_password", "That password is not right.")
            self.failures = 0
            return self._start(state)

    def _start(self, state):
        token, now = secrets.token_urlsafe(32), time.time()
        sessions = {k: v for k, v in state["sessions"].items() if v > now}
        state["sessions"] = {**sessions, _digest(token): now + SESSION_SECONDS}
        self._write(state)
        return token

    def signed_in(self, token):
        return bool(token) and self._read()["sessions"].get(_digest(token), 0) > time.time()

    def sign_out(self, token):
        with self.lock:
            state = self._read()
            state["sessions"].pop(_digest(token), None)
            self._write(state)
