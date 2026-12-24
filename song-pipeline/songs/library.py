"""Save songs into the sheet-music app. Safe to run again after any failure."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from .find import plain, same_name
from .tools import HOME

APP = os.environ.get("MUSIC_APP_URL", "")      # where a person opens the music; the installed command sets it


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        raise RuntimeError("The music service redirected unexpectedly")


class Rejected(RuntimeError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def settings():
    values = {}
    path = HOME / "audio-tools/music-service.env"
    if path.is_file():
        for line in path.read_text().splitlines():
            name, sign, value = line.partition("=")
            if sign:
                values[name.strip()] = value.strip().strip("\"'")
    values.update({k: os.environ[k] for k in ("MUSIC_API_URL", "MUSIC_API_TOKEN") if os.environ.get(k)})
    return values


class Library:
    def __init__(self, url=None, token=None):
        values = settings()
        self.url, self.token = url or values.get("MUSIC_API_URL", ""), token or values.get("MUSIC_API_TOKEN", "")
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"} or parts.username or parts.path not in {"", "/"}:
            raise RuntimeError("The music service address must be this computer's private tunnel")
        if len(self.token) < 32:
            raise RuntimeError("The music service token is missing")
        self.port, self.tunnel = parts.port or 80, None

    def __enter__(self):
        if not self._listening():
            script = next((p for p in (Path(__file__).resolve().parents[1] / "music-local-tunnel.sh",
                                       Path(__file__).resolve().parents[2] / "scripts/music-local-tunnel.sh") if p.is_file()), None)
            if not script:
                raise RuntimeError("The private tunnel script is missing")
            for _ in range(3):
                self.tunnel = subprocess.Popen(["/bin/sh", str(script)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL, env={**os.environ, "MUSIC_LOCAL_PORT": str(self.port)},
                                               start_new_session=True)
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and self.tunnel.poll() is None and not self._listening():
                    time.sleep(.3)
                if self._listening():
                    break
                self.__exit__()
                time.sleep(2)
            else:
                raise RuntimeError("Could not reach the music service through the private tunnel. Finished songs are kept on this Mac; run `songs save` to try again")
        try:
            self.features = self.call("GET", "/v1/health")
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        if self.tunnel:
            # The script and its ssh run in a group of their own; stop both.
            for stop in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(self.tunnel.pid, stop)
                    self.tunnel.wait(5)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except ProcessLookupError:
                    break
        self.tunnel = None

    def _listening(self):
        with socket.socket() as probe:
            probe.settimeout(1)
            return probe.connect_ex(("127.0.0.1", self.port)) == 0

    def call(self, method, path, body=None, *, repeat=True):
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(4 if repeat else 1):
            request = urllib.request.Request(self.url.rstrip("/") + path, data=data, method=method, headers={
                "Authorization": "Bearer " + self.token, **({"Content-Type": "application/json"} if data else {})})
            try:
                with urllib.request.build_opener(NoRedirect).open(request, timeout=60) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                try:
                    detail = json.load(error).get("error", {})
                except ValueError:
                    detail = {}
                if error.code < 500 or attempt == 3 or not repeat:
                    raise Rejected(error.code, detail.get("code", ""), detail.get("message", f"The music service answered {error.code}")) from None
            except (urllib.error.URLError, OSError, TimeoutError) as error:
                if attempt == 3 or not repeat:
                    raise RuntimeError(f"The music service did not answer ({error})") from None
            time.sleep(2 ** attempt)

    @property
    def folders(self):
        return bool(self.features.get("can_organize"))

    def ensure_folder(self, folder):
        """Make a plain folder straight away. A path is made when its first song is filed."""
        if isinstance(folder, str):
            known = self.call("GET", "/v1/entries").get("folders", [])
            if not any(plain(f["name"]) == plain(folder) for f in known):
                self.call("POST", "/v1/entries", {"actions": [{"type": "create_folder", "name": folder}]})

    def entries(self):
        return self.call("GET", "/v1/entries")["entries"]

    def find(self, title, artist):
        """An existing copy of the same song. Without a stored artist, an equal title counts."""
        matches = [e for e in self.entries() if e["kind"] == "editable" and same_name(e["title"], title)
                   and (not e.get("artist") or not artist or plain(e["artist"]) == plain(artist))]
        return matches[0] if matches else None

    def save(self, state, mei, summary, remember):
        """Create the song, or add a new version of it. `remember` persists progress between steps."""
        entry = None
        if state.get("entry_id"):
            try:
                entry = self.call("GET", "/v1/entries/" + state["entry_id"])["entry"]
            except Rejected as error:
                if error.status != 404:
                    raise
        body = {"title": state["title"], "source": mei, "notes": [], "summary": summary[:1900], "tags": state.get("tags", [])}
        if self.folders:
            # A song already filed stays where it is now, in case it was moved in the app.
            body.update({k: state[k] for k in (() if entry and state.get("filed") else ("artist", "folder")) if state.get(k)})
        if entry:
            if entry["revision"]["source"] == mei:
                remember(revision_id=entry["current_revision_id"], draft_id=None, saved=True)
                return entry
            body.update(entry_id=entry["id"], base_revision_id=entry["current_revision_id"], base_title=entry["title"], title=entry["title"],
                        notes=entry["revision"].get("annotations", []))
            if state.get("revision_id") and entry["current_revision_id"] != state["revision_id"] and not state.get("overwrite_edits"):
                raise RuntimeError("This song was edited in the app since it was made here. Add --replace to put the new version on top; the edited one stays in History")
        # An unapplied draft is invisible, so repeating this first step can never duplicate a song.
        draft = self.call("POST", "/v1/drafts", body)["draft"]
        remember(draft_id=draft["id"])
        return self.finish(draft["id"], mei, remember)

    def finish(self, draft, mei, remember):
        # Applying the same draft twice returns the same song.
        applied = self.call("POST", f"/v1/drafts/{draft}/apply", {"acknowledge_uncertain": True})["entry"]
        saved = self.call("GET", "/v1/entries/" + applied["id"])["entry"]
        if saved["revision"]["source"] != mei:
            raise RuntimeError("The saved song does not match what was sent; check it in the app")
        remember(entry_id=saved["id"], revision_id=saved["current_revision_id"], draft_id=None, saved=True)
        return saved

    def file(self, songs):
        """Put already-saved songs into their folders."""
        actions = [{"type": "update_entries", "entry_ids": [s["entry_id"]], "folder": s["folder"], **({"artist": s["artist"]} if s.get("artist") else {})}
                   for s in songs]
        return self.call("POST", "/v1/entries", {"actions": actions})
