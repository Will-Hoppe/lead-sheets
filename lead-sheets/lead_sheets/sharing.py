"""Sending a song to someone puts a copy of it in their library. Nothing stays connected.

People who share an iCloud, Dropbox or Google Drive folder each have an inbox in it, a
subfolder with their name. Sending writes one file to an inbox; the app it belongs to adds
the song as that person's own and removes the file. Nobody's app talks to anybody else's,
and no server is involved. This speaks the music service's own JSON protocol through
`call`, so it runs inside this app or beside another copy of it.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

from .config import read_json, write_private

FORMAT, SUFFIX = "lead-sheet", ".leadsheet"
INBOX = re.compile(r"(.+) \(([a-f0-9]{8})\)")
MAX_FILE = 48 * 1024 * 1024
CHUNK = 512 * 1024
KEEP_DONE, KEEP_ARRIVED = 2000, 5


class Unusable(ValueError):
    pass


def checked_song(song):
    """The parts of a received song, each of the expected kind. The library checks the music itself."""
    if not isinstance(song, dict) or not isinstance(song.get("title"), str) or not song["title"].strip():
        raise Unusable("not a song")
    source, file = song.get("source"), song.get("file")
    if (source is None) == (file is None) or not isinstance(source, (str, type(None))):
        raise Unusable("no music")
    if file is not None and not (isinstance(file, dict) and isinstance(file.get("name"), str) and isinstance(file.get("data"), str)):
        raise Unusable("no file")
    tags = song.get("tags") if isinstance(song.get("tags"), list) else []
    return {"title": song["title"].strip()[:240], "artist": str(song.get("artist") or "")[:120],
            "tags": [t for t in tags if isinstance(t, str) and t.strip()][:30], "source": source, "file": file,
            "annotations": song.get("annotations") if isinstance(song.get("annotations"), list) else []}


def _inboxes(folder):
    found = []
    for path in sorted(folder.iterdir()):
        match = INBOX.fullmatch(path.name)
        if match and path.is_dir() and not path.is_symlink():
            found.append({"id": match[2], "name": match[1], "path": path})
    return found


class Mailbox:
    def __init__(self, call, state_path):
        self.call, self.state_path = call, Path(state_path)
        self.problems = []

    def _state(self):
        state = {"me": None, "arriving": {}, "done": [], "arrived": [], **read_json(self.state_path, {})}
        if not state["me"]:
            state["me"] = secrets.token_hex(4)
            self._save(state)
        return state

    def _save(self, state):
        write_private(self.state_path, json.dumps(state))

    def arrived(self):
        """The newest songs that came in, for showing."""
        return self._state()["arrived"]

    def people(self, folder):
        """Everyone else with an inbox in the folder."""
        me = self._state()["me"]
        return list({box["id"]: {"id": box["id"], "name": box["name"]} for box in _inboxes(Path(folder)) if box["id"] != me}.values())

    def leave(self, folder):
        """Stop being offered as someone to send to. Songs still waiting are left where they are."""
        me = self._state()["me"]
        try:
            for box in _inboxes(Path(folder)):
                if box["id"] == me:
                    box["path"].rmdir()
        except OSError:
            pass

    # Sending -----------------------------------------------------------------

    def send(self, folder, sender, entry_ids, people, without_tags=()):
        """Put a copy of each song in each person's inbox. Returns the names it was sent to."""
        boxes = {box["id"]: box for box in _inboxes(Path(folder))}
        if not entry_ids or not people or any(person not in boxes for person in people):
            raise Unusable("That person is not in the shared folder any more.")
        songs = [self._song(entry_id) for entry_id in dict.fromkeys(entry_ids)]
        for song in songs:
            song["tags"] = [tag for tag in song["tags"] if tag not in without_tags]
            label = re.sub(r"[^\w '&()-]+", "", song["title"]).strip()[:80] or "Song"
            for person in dict.fromkeys(people):
                delivery = secrets.token_hex(8)         # sending the same song again is a new copy
                content = json.dumps({"format": FORMAT, "version": 1, "from": sender, "delivery": delivery, "songs": [song]}, ensure_ascii=False)
                if len(content.encode()) > MAX_FILE:
                    raise Unusable(f"“{song['title']}” is too large to send.")
                box = boxes[person]["path"]
                temporary = box / f".{delivery}.part"
                try:
                    temporary.write_text(content, encoding="utf-8")
                    os.replace(temporary, box / f"{label} {delivery}{SUFFIX}")
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    raise
        return [boxes[person]["name"] for person in dict.fromkeys(people)]

    def _song(self, entry_id):
        entry = self.call("GET", f"/v1/entries/{entry_id}")["entry"]
        revision, file = entry["revision"], None
        if revision["source"] is None:
            asset = self.call("GET", f"/v1/assets/{revision['asset_id']}")["asset"]
            data = b"".join(base64.b64decode(self.call("GET", f"/v1/assets/{asset['id']}/chunk?offset={at}&length={min(CHUNK, asset['size'] - at)}")["data"])
                            for at in range(0, asset["size"], CHUNK))
            file = {"name": asset["filename"], "data": base64.b64encode(data).decode()}
        return {"title": entry["title"], "artist": entry.get("artist") or "", "tags": entry["tags"],
                "source": revision["source"], "annotations": revision["annotations"], "file": file}

    # Receiving ---------------------------------------------------------------

    def receive(self, folder, name):
        """Keep this person's inbox in place and add what is in it to the library. Returns how many songs came in."""
        folder, count = Path(folder), 0
        self.problems = []
        if not folder.is_dir():
            self.problems.append("The shared folder is not available on this computer right now.")
            return 0
        state = self._state()
        for box in self._own_inboxes(folder, state["me"], name):
            for file in sorted(box.glob("*" + SUFFIX)):
                try:
                    count += self._open(state, file)
                except (OSError, ValueError, RecursionError):
                    # Often a file still arriving. It is looked at again next time.
                    self.problems.append(f"{file.name} could not be read yet.")
                except Exception as error:
                    self.problems.append(f"{file.name} could not be added: {error}")
        return count

    def _own_inboxes(self, folder, me, name):
        wanted = folder / f"{re.sub(r'[^\w \'&-]+', '', name).strip()[:60] or 'Someone'} ({me})"
        mine = [box["path"] for box in _inboxes(folder) if box["id"] == me]
        if wanted not in mine:
            if mine:                                    # the person changed their name
                os.replace(mine.pop(), wanted)
            else:
                wanted.mkdir()
            mine.append(wanted)
        return mine

    def _open(self, state, file):
        if file.is_symlink() or file.stat().st_size > MAX_FILE:
            raise Unusable("too large")
        raw = file.read_bytes()
        key = hashlib.sha256(raw).hexdigest()
        if key in state["done"]:                        # added before, but the file could not be removed
            file.unlink(missing_ok=True)
            return 0
        content = json.loads(raw)
        if not isinstance(content, dict) or content.get("format") != FORMAT or not isinstance(content.get("songs"), list) or not content["songs"]:
            raise Unusable("not a sent song")
        sender = str(content.get("from") or "someone")[:60]
        songs = [checked_song(song) for song in content["songs"]]
        drafts = state["arriving"].setdefault(key, [])
        for index, song in enumerate(songs):
            if index == len(drafts):
                drafts.append(self._draft(song, sender))
                self._save(state)
            # Applying the same draft twice is safe, so stopping halfway never makes a second copy.
            self.call("POST", f"/v1/drafts/{drafts[index]}/apply", {"acknowledge_uncertain": True})
        del state["arriving"][key]
        state["done"] = [*state["done"], key][-KEEP_DONE:]
        state["arrived"] = [*({"title": song["title"], "from": sender, "at": int(time.time())} for song in reversed(songs)), *state["arrived"]][:KEEP_ARRIVED]
        self._save(state)
        try:
            file.unlink(missing_ok=True)
        except OSError:
            pass
        return len(songs)

    def _draft(self, song, sender):
        body = {"title": song["title"], "artist": song["artist"], "tags": song["tags"], "notes": song["annotations"], "summary": f"Sent by {sender}"}
        if song["file"]:
            body["asset_id"] = self._upload(song["file"])
        else:
            body["source"] = song["source"]
        return self.call("POST", "/v1/drafts", body)["draft"]["id"]

    def _upload(self, file):
        data = base64.b64decode(file["data"], validate=True)
        upload = self.call("POST", "/v1/uploads", {"filename": file["name"][:200] or "score", "size": len(data)})["upload"]
        for at in range(0, len(data), CHUNK):
            self.call("POST", f"/v1/uploads/{upload['id']}/chunks", {"offset": at, "data": base64.b64encode(data[at:at + CHUNK]).decode()})
        return self.call("POST", f"/v1/uploads/{upload['id']}/finish", {})["asset"]["id"]


def cloud_roots(home=None):
    """Synced drives found on this computer."""
    home = home or Path.home()
    storage = home / "Library/CloudStorage"
    found = [("iCloud Drive", home / "Library/Mobile Documents/com~apple~CloudDocs"), ("Dropbox", home / "Dropbox"), ("OneDrive", home / "OneDrive")]
    if storage.is_dir():
        for path in sorted(storage.iterdir()):
            drive = path / "My Drive"
            found.append((path.name.split("-")[0].replace("GoogleDrive", "Google Drive"), drive if drive.is_dir() else path))
    return [{"name": name, "path": str(path)} for name, path in found if path.is_dir()]


def browse(path=None):
    """Folders to choose from, starting at the synced drives."""
    if not path:
        return {"path": None, "parent": None, "folders": [*cloud_roots(), {"name": "Home folder", "path": str(Path.home())}]}
    here = Path(path).expanduser().resolve()
    if not here.is_dir():
        raise Unusable("That folder is not on this computer.")
    folders = [{"name": p.name, "path": str(p)} for p in sorted(here.iterdir(), key=lambda p: p.name.casefold()) if not p.name.startswith(".") and p.is_dir()]
    return {"path": str(here), "parent": str(here.parent) if here != here.parent else None, "folders": folders[:500]}
