"""Private JSON protocol behind the existing owner-authenticated Next.js relay."""

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from urllib.parse import parse_qs, urlsplit

from .errors import MusicError, invalid
from .store import CHUNK_BYTES, MusicStore
from .reading import transpose_for_reading

MAX_BODY_BYTES = 3 * 1024 * 1024


def fields(body, allowed, required=()):
    if not isinstance(body, dict) or set(body) - set(allowed) or set(required) - set(body):
        invalid("The music action is invalid.")
    return body


class MusicAPI:
    def __init__(self, store: MusicStore, *, can_generate=False):
        self.store = store
        self.can_generate = can_generate

    def handle(self, method, target, body):
        url = urlsplit(target)
        if len(target) > 2500:
            invalid("The music request URL is too long.")
        parts = url.path.strip("/").split("/")
        if not parts or parts[0] != "v1":
            raise MusicError(404, "not_found", "This music action is unavailable.")
        path = parts[1:]
        query = parse_qs(url.query, keep_blank_values=True)
        if any(len(value) != 1 for value in query.values()):
            invalid("The music query is invalid.")

        if path == ["health"] and method == "GET":
            return 200, {"ok": True, "version": 1, "can_generate": self.can_generate, "can_transpose": True, "can_tags": True, "can_organize": True}
        if path == ["transpose"] and method == "POST":
            fields(body, {"source", "semitones", "target_signature"}, {"source", "semitones"})
            return 200, transpose_for_reading(**body)
        if path == ["entries"] and method == "GET":
            if set(query) - {"query", "tag", "favorite", "sort", "archived", "folder"}:
                invalid("The library filters are invalid.")
            return 200, {"entries": self.store.list_entries(
                query=query.get("query", [""])[0], tag=query.get("tag", [""])[0],
                favorite=query.get("favorite", ["false"])[0] == "true",
                sort=query.get("sort", ["recent"])[0], archived=query.get("archived", ["false"])[0] == "true",
                folder=query.get("folder", [""])[0],
            ), "tag_pool": self.store.tag_pool(), "folders": self.store.folders()}
        if path == ["entries"] and method == "POST":
            fields(body, {"actions"}, {"actions"})
            return 200, {**self.store.organize(body["actions"]), "folders": self.store.folders()}
        if len(path) == 2 and path[0] == "entries":
            if method == "GET":
                return 200, {"entry": self.store.get_entry(path[1])}
            if method == "PATCH":
                return 200, {"entry": self.store.update_entry(path[1], body)}
        if path == ["entries", "import"] and method == "POST":
            fields(body, {"asset_id", "title", "request_id"}, {"asset_id", "title", "request_id"})
            return 201, {"entry": self.store.import_asset(**body)}
        if len(path) == 3 and path[0] == "entries" and path[2] == "restore" and method == "POST":
            fields(body, {"revision_id", "expected_current"}, {"revision_id", "expected_current"})
            return 200, {"entry": self.store.restore(path[1], **body)}
        if len(path) == 3 and path[0] == "entries" and path[2] == "export" and method == "POST":
            fields(body, {"revision_id"}, {"revision_id"})
            return 200, {"asset": self.store.export_original(path[1], body["revision_id"])}
        if path == ["uploads"] and method == "POST":
            fields(body, {"filename", "size"}, {"filename", "size"})
            return 201, {"upload": self.store.start_upload(**body)}
        if len(path) == 3 and path[0] == "uploads" and method == "POST":
            if path[2] == "chunks":
                fields(body, {"offset", "data"}, {"offset", "data"})
                return 200, self.store.append_upload(path[1], body["offset"], body["data"])
            if path[2] == "finish":
                fields(body, set())
                return 200, {"asset": self.store.finish_upload(path[1])}
        if len(path) == 2 and path[0] == "assets" and method == "GET":
            return 200, {"asset": self.store.get_asset(path[1])}
        if len(path) == 3 and path[0] == "assets" and path[2] == "chunk" and method == "GET":
            if set(query) - {"offset", "length"}:
                invalid("The file range is invalid.")
            return 200, self.store.asset_chunk(path[1], int(query.get("offset", ["0"])[0]), int(query.get("length", [str(CHUNK_BYTES)])[0]))
        if path == ["drafts"] and method == "POST":
            fields(body, {"title", "source", "asset_id", "notes", "entry_id", "source_entry_id", "summary", "base_revision_id", "base_title", "tags", "folder", "artist"}, {"title"})
            if body.get("entry_id") and not body.get("base_revision_id"):
                invalid("Include the score revision being edited.")
            return 201, {"draft": self.store.create_draft(**body)}
        if len(path) == 2 and path[0] == "drafts" and method == "GET":
            return 200, {"draft": self.store.get_draft(path[1])}
        if len(path) == 3 and path[0] == "drafts" and path[2] == "apply" and method == "POST":
            fields(body, {"acknowledge_uncertain", "transpose_semitones", "transpose_signature"})
            if "transpose_signature" in body and "transpose_semitones" not in body:
                invalid("Include the reading offset with its key spelling.")
            if "transpose_semitones" in body and type(body["transpose_semitones"]) is not int:
                invalid("The reading offset must be an integer.")
            if "acknowledge_uncertain" in body and type(body["acknowledge_uncertain"]) is not bool:
                invalid("The annotation review choice is invalid.")
            return 200, {"entry": self.store.apply_draft(path[1], **body)}
        if path == ["requests"] and method == "POST":
            if not self.can_generate:
                raise MusicError(503, "generation_unavailable", "Music editing is not connected to Codex yet. Your library is still available.")
            return 202, {"draft": self.store.queue_request(body)}
        raise MusicError(404, "not_found", "This music action is unavailable.")


def create_http_server(address, api: MusicAPI, token: str):
    if len(token.encode()) < 32:
        raise ValueError("Music service requires a private token of at least 32 bytes")
    if address[0] not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("Music service must listen on loopback")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            # Never log prompts, bearer tokens, filenames or document content.
            pass

        def _send(self, status, payload):
            encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                self.wfile.write(encoded)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _handle(self):
            authorization = self.headers.get("Authorization", "")
            if not hmac.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
                return self._send(401, {"error": {"code": "unauthorized", "message": "Authentication required."}})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0 or length > MAX_BODY_BYTES or self.headers.get("Transfer-Encoding"):
                    raise MusicError(413, "body_too_large", "The music request is too large.")
                body = {}
                if self.command in {"POST", "PATCH"}:
                    if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                        raise MusicError(415, "content_type", "Please send JSON.")
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        invalid("The request was interrupted.")
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        invalid("The music request must be a JSON object.")
                status, result = api.handle(self.command, self.path, body)
                self._send(status, result)
            except MusicError as error:
                self._send(error.status, {"error": {"code": error.code, "message": error.message}})
            except (ValueError, TypeError, UnicodeDecodeError):
                self._send(400, {"error": {"code": "invalid_request", "message": "The music request is invalid."}})
            except Exception:
                logging.exception("Music request failed")
                self._send(500, {"error": {"code": "music_error", "message": "The music action failed. Your saved version is unchanged."}})

        do_GET = _handle
        do_POST = _handle
        do_PATCH = _handle

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self):
            connection, client = super().get_request()
            connection.settimeout(30)
            return connection, client

    return Server(address, Handler)
