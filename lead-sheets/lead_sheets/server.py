"""One small web server: the app's pages, sign-in, settings and the music library."""
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
import logging
import mimetypes
import os
import re
import socket
import subprocess
import sys
import threading
from urllib.parse import parse_qs, quote, unquote, urlsplit

from music_server.errors import MusicError
from music_server.http import MAX_BODY_BYTES, MusicAPI
from music_server.store import MusicStore
from music_server.worker import MusicWorker

from . import config, sharing, songs_setup
from .accounts import SESSION_SECONDS, Accounts
from .assistant import Assistant, search_path
from .launch import UPDATED
from .updates import Updater

COOKIE = "lead_sheets"
WEB = config.ROOT / "web"
SHARE_EVERY = 20
POLICY = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
          "font-src 'self' data:; connect-src 'self' data: blob:; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("font/otf", ".otf")
mimetypes.add_type("font/ttf", ".ttf")


def addresses(port):
    """How a phone on the same Wi-Fi reaches this computer."""
    found = []
    if sys.platform == "darwin":
        try:
            name = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5).stdout.strip()
            if name:
                found.append(f"http://{name}.local:{port}")
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))             # sends nothing; it only picks the outgoing address
            found.append(f"http://{probe.getsockname()[0]}:{port}")
    except OSError:
        pass
    return found


class App:
    def __init__(self, port, restart=lambda: None):
        self.port, self.stopping = port, threading.Event()
        self.settings = config.Settings()
        self.accounts = Accounts(config.HOME / "account.json")
        self.store = MusicStore(config.DATA)
        self.music = MusicAPI(self.store, can_generate=True)
        self.assistant = Assistant(self.settings)
        self.worker = MusicWorker(self.store, executable="", model="", runner=self.assistant.run)
        self.updater = Updater(restart)
        self.mailbox = sharing.Mailbox(self.call, config.DATA / "sharing.json")
        self.shared_lock, self.shared_result, self.wake = threading.Lock(), None, threading.Event()

    def start(self):
        self.worker.start()
        threading.Thread(target=self._receive_forever, name="sharing", daemon=True).start()
        threading.Thread(target=self._look_for_updates, name="update-check", daemon=True).start()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        self.worker.stop()

    def call(self, method, path, body=None):
        return self.music.handle(method, path, body or {})[1]

    def _look_for_updates(self):
        while not self.stopping.is_set():
            self.updater.check(quiet=True)
            self.stopping.wait(6 * 3600)

    def _receive_forever(self):
        while not self.stopping.is_set():
            self.receive()
            self.wake.wait(SHARE_EVERY)
            self.wake.clear()

    def receive(self):
        folder = self.settings.get("shared_folder")
        if not folder or not self.accounts.exists():
            self.shared_result = None
            return
        with self.shared_lock:
            try:
                self.mailbox.receive(folder, self.accounts.name())
                self.shared_result = {"problems": self.mailbox.problems[:5]}
            except Exception as error:
                logging.exception("Sharing failed")
                self.shared_result = {"problems": [f"Sharing stopped for now: {error}"]}

    def send(self, body):
        folder, ids, people = self.settings.get("shared_folder"), body.get("songs"), body.get("people")
        if not all(isinstance(value, list) and value and all(isinstance(item, str) for item in value) for value in (ids, people)):
            raise MusicError(400, "invalid_request", "Choose a song and someone to send it to.")
        if not folder or not os.path.isdir(folder):
            raise MusicError(409, "folder_missing", "The shared folder is not available on this computer right now.")
        try:
            return {"sent_to": self.mailbox.send(folder, self.accounts.name(), ids, people)}
        except sharing.Unusable as error:
            raise MusicError(409, "not_sent", str(error)) from None
        except OSError:
            raise MusicError(409, "not_sent", "The song could not be written to the shared folder. Try again.") from None

    def _people(self):
        folder = self.settings.get("shared_folder")
        try:
            return self.mailbox.people(folder) if folder else []
        except OSError:
            return []

    def status(self, fresh=False):
        return {"name": self.accounts.name(), "assistant": self.assistant.status(fresh), "update": self.updater.status(), "addresses": addresses(self.port),
                "shared": {"folder": self.settings.get("shared_folder"), "people": self._people(), "arrived": self.mailbox.arrived(), **(self.shared_result or {"problems": []})},
                "songs_tool": songs_setup.installed(), "mac": sys.platform == "darwin" and (songs_setup.installed() or (config.ROOT / "transcriber/yue-transcribe").is_file())}

    def change(self, body):
        if set(body) - {"assistant", "shared_folder"} or not body:
            raise MusicError(400, "invalid_setting", "That setting is not available.")
        if "assistant" in body:
            if body["assistant"] not in {"claude", "codex", "off"}:
                raise MusicError(400, "invalid_setting", "Choose Claude, ChatGPT or neither.")
            self.settings.set(assistant=body["assistant"])
        if "shared_folder" in body:
            path = body["shared_folder"]
            if path is not None:
                if not isinstance(path, str) or not os.path.isdir(path):
                    raise MusicError(400, "invalid_folder", "That folder is not on this computer.")
                if os.path.realpath(path) in {os.path.realpath(os.path.expanduser("~")), *(os.path.realpath(r["path"]) for r in sharing.cloud_roots())}:
                    raise MusicError(400, "invalid_folder", "Pick a folder inside it that you share with the others, not the whole drive.")
                try:
                    trial = os.path.join(path, ".lead-sheets-check")
                    with open(trial, "w", encoding="utf-8"):
                        pass
                    os.unlink(trial)
                except OSError:
                    raise MusicError(403, "folder_blocked", "This computer does not let the app write in that folder. Allow it if a permission question is showing, then try again.") from None
            current = self.settings.get("shared_folder")
            if path != current:
                with self.shared_lock:
                    if current:
                        self.mailbox.leave(current)
                    self.settings.set(shared_folder=path)
            self.wake.set()
        return self.status()


class Reply(Exception):
    def __init__(self, status, payload, cookie=None):
        self.status, self.payload, self.cookie = status, payload, cookie


def make_handler(app):
    local_token = app.settings.secret("local_token")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version, sys_version = "LeadSheets", ""
        timeout = 60

        def log_message(self, *_):
            pass                                        # never log titles, prompts or codes

        # Replies
        def _headers(self, status, kind, length, extra=()):
            self.send_response(status)
            for name, value in {"Content-Type": kind, "Content-Length": str(length), "X-Content-Type-Options": "nosniff",
                                "Referrer-Policy": "no-referrer", "Content-Security-Policy": POLICY, **dict(extra)}.items():
                self.send_header(name, value)
            self.end_headers()

        def _json(self, status, payload, cookie=None):
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            extra = {"Cache-Control": "no-store"}
            if cookie is not None:
                extra["Set-Cookie"] = f"{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_SECONDS if cookie else 0}"
            self._headers(status, "application/json; charset=utf-8", len(data), extra)
            if self.command != "HEAD":
                self.wfile.write(data)

        def _token(self):
            try:
                cookie = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
            except CookieError:
                return ""
            return cookie.value if cookie else ""

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if self.headers.get("Transfer-Encoding") or not 0 <= length <= MAX_BODY_BYTES:
                self.close_connection = True
                raise MusicError(413, "body_too_large", "That is too large to send at once.")
            raw = self.rfile.read(length)
            if self.command in {"GET", "HEAD"}:
                return {}
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                raise MusicError(415, "content_type", "Please send JSON.")
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise MusicError(400, "invalid_request", "The request is invalid.")
            return body

        # Routes
        def _handle(self):
            try:
                body = self._body()
                url = urlsplit(self.path)
                if url.path.startswith("/v1/"):         # tools on this computer, such as the song adder
                    given = self.headers.get("Authorization", "").encode()
                    if not hmac.compare_digest(given, f"Bearer {local_token}".encode()):
                        raise MusicError(401, "unauthorized", "Authentication required.")
                    return self._json(*app.music.handle(self.command, self.path, body))
                if not url.path.startswith("/api/"):
                    return self._page(url.path)
                # A browser only lets this app's own pages send this header.
                if self.command not in {"GET", "HEAD"} and self.headers.get("x-csrf-protection") != "1":
                    raise MusicError(403, "forbidden", "Open this from the app.")
                return self._api(url, body)
            except Reply as reply:
                self._json(reply.status, reply.payload, reply.cookie)
            except MusicError as error:
                message = "Connect Claude or ChatGPT in Settings first." if error.code == "generation_unavailable" else error.message
                self._json(error.status, {"error": {"code": error.code, "message": message}})
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
            except (ValueError, TypeError, UnicodeDecodeError):
                self._json(400, {"error": {"code": "invalid_request", "message": "The request is invalid."}})
            except Exception:
                logging.exception("Request failed")
                self._json(500, {"error": {"code": "app_error", "message": "Something went wrong. Your saved music is unchanged."}})

        do_GET = do_HEAD = do_POST = do_PATCH = _handle

        def _api(self, url, body):
            action, token = (self.command, url.path), self._token()
            inside = app.accounts.signed_in(token)
            if action == ("GET", "/api/session"):
                state = "ready" if inside else "signed-out" if app.accounts.exists() else "setup"
                return self._json(200, {"state": state, "version": config.version()})
            if action == ("POST", "/api/setup"):
                fresh = app.accounts.create(body.get("code"), body.get("name"), body.get("password"))
                app.wake.set()
                raise Reply(200, {"ok": True}, fresh)
            if action == ("POST", "/api/login"):
                raise Reply(200, {"ok": True}, app.accounts.sign_in(body.get("password")))
            if not inside:
                raise MusicError(401, "unauthorized", "Please sign in again.")
            if action == ("POST", "/api/logout"):
                app.accounts.sign_out(token)
                raise Reply(200, {"ok": True}, "")
            if action == ("GET", "/api/status"):
                return self._json(200, app.status(fresh=url.query == "fresh=1"))
            if action == ("POST", "/api/settings"):
                return self._json(200, app.change(body))
            if action == ("POST", "/api/send"):
                return self._json(200, app.send(body))
            if action == ("GET", "/api/browse"):
                try:
                    return self._json(200, sharing.browse(parse_qs(url.query).get("path", [None])[0]))
                except PermissionError:
                    raise MusicError(403, "folder_blocked", "This computer does not let the app look in that folder.") from None
            if action == ("POST", "/api/update/check"):
                return self._json(200, app.updater.check())
            if action == ("POST", "/api/update/install"):
                app.updater.install()
                return self._json(202, app.updater.status())
            if url.path.startswith("/api/music/file/"):
                return self._file(url)
            if url.path.startswith("/api/music/"):
                if action == ("POST", "/api/music/requests") and not app.assistant.status()["ready"]:
                    raise MusicError(503, "generation_unavailable", "")
                target = "/v1/" + url.path.removeprefix("/api/music/") + (f"?{url.query}" if url.query else "")
                return self._json(*app.music.handle(self.command, target, body))
            raise MusicError(404, "not_found", "This is not available.")

        def _file(self, url):
            asset = app.store.get_asset(url.path.rsplit("/", 1)[-1])
            how = "attachment" if parse_qs(url.query).get("download") == ["1"] else "inline"
            self._send_file(app.store.asset_path(asset["id"]), asset["mime"], {
                "Cache-Control": "private, no-cache", "ETag": f'"{asset["id"]}"', "Content-Disposition": f"{how}; filename*=UTF-8''{quote(asset['filename'])}"})

        def _page(self, path):
            if self.command not in {"GET", "HEAD"}:
                raise MusicError(405, "method", "This is not available.")
            wanted = (WEB / unquote(path).lstrip("/")).resolve()
            if not wanted.is_relative_to(WEB.resolve()) or not wanted.is_file():
                if path not in {"/", "/music"}:
                    raise MusicError(404, "not_found", "This page does not exist.")
                wanted = WEB / "index.html"
            # Built files carry their content in their name; everything else is checked each time.
            lasting = path.startswith("/assets/")
            self._send_file(wanted, mimetypes.guess_type(wanted.name)[0] or "application/octet-stream",
                            {"Cache-Control": "public, max-age=31536000, immutable" if lasting else "no-cache", "ETag": f'"{config.version()}-{wanted.stat().st_size}"'})

        def _send_file(self, path, kind, extra):
            size = path.stat().st_size
            if self.headers.get("If-None-Match") == extra.get("ETag") and not self.headers.get("Range"):
                return self._headers(304, kind, 0, extra)
            start, end, status = 0, size - 1, 200
            extra = {**extra, "Accept-Ranges": "bytes"}
            if kind.startswith("text/") or kind.endswith("json"):
                kind += "; charset=utf-8"
            if wanted := self.headers.get("Range"):
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", wanted)
                if match and any(match.groups()):
                    first, last = match.groups()
                    start, end = (int(first), min(int(last), end) if last else end) if first else (max(0, size - int(last)), end)
                    status = 206
                if status != 206 or start > end:
                    return self._headers(416, kind, 0, {**extra, "Content-Range": f"bytes */{size}"})
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            self._headers(status, kind, end - start + 1, extra)
            if self.command == "HEAD":
                return
            with path.open("rb") as stream:
                stream.seek(start)
                left = end - start + 1
                while left:
                    block = stream.read(min(left, 256 * 1024))
                    if not block:
                        self.close_connection = True
                        return
                    self.wfile.write(block)
                    left -= len(block)

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *_):
        pass                                            # a phone leaving Wi-Fi is not worth a log entry


def run(port, host="0.0.0.0"):
    os.environ["PATH"] = search_path()
    outcome = {"code": 0}

    def restart():
        outcome["code"] = UPDATED
        threading.Thread(target=server.shutdown, daemon=True).start()

    app = App(port, restart)
    server = Server((host, port), make_handler(app))
    app.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
        server.server_close()
    return outcome["code"]
