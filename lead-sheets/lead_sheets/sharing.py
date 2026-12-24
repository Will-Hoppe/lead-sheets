"""A folder everyone keeps in iCloud, Dropbox or Google Drive becomes the "Shared" folder in each app.

Each shared song is one file, written only by the person who shared it. Nobody's app
talks to anybody else's, and no server is involved. This speaks the music service's own
JSON protocol through `call`, so it runs inside this app or beside another copy of it.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re

from .config import read_json, write_private

FORMAT, SUFFIX, NAME = "lead-sheet", ".leadsheet", "Shared"
MAX_FILE = 48 * 1024 * 1024
CHUNK = 512 * 1024


class Unusable(ValueError):
    pass


def checked_song(song):
    """The parts of a received song, each of the expected kind. The library checks the music itself."""
    if not isinstance(song, dict) or not re.fullmatch(r"[a-f0-9]{32,64}", str(song.get("id", ""))) or not isinstance(song.get("title"), str) or not song["title"].strip():
        raise Unusable("not a song")
    source, file = song.get("source"), song.get("file")
    if (source is None) == (file is None) or not isinstance(source, (str, type(None))):
        raise Unusable("no music")
    if file is not None and not (isinstance(file, dict) and isinstance(file.get("name"), str) and isinstance(file.get("data"), str)):
        raise Unusable("no file")
    tags = song.get("tags") if isinstance(song.get("tags"), list) else []
    return {"id": song["id"], "title": song["title"].strip()[:240], "artist": str(song.get("artist") or "")[:120],
            "tags": [t for t in tags if isinstance(t, str) and t.strip()][:30], "source": source, "file": file,
            "annotations": song.get("annotations") if isinstance(song.get("annotations"), list) else []}


class SharedFolder:
    def __init__(self, call, state_path):
        self.call, self.state_path = call, Path(state_path)
        self.problems = []

    def _state(self):
        return {"library_folder": None, "sent": {}, "received": {}, **read_json(self.state_path, {})}

    def _save(self, state):
        write_private(self.state_path, json.dumps(state))

    def sync(self, folder, sender):
        folder = Path(folder)
        self.problems = []
        if not folder.is_dir():
            # An unmounted drive must never look like everyone stopped sharing.
            self.problems.append("The shared folder is not available on this computer right now.")
            return {"sent": 0, "received": 0}
        state = self._state()
        listing = self.call("GET", "/v1/entries")
        entries = {e["id"]: e for e in listing["entries"]}
        home = self._library_folder(state, listing["folders"])
        self._save(state)
        inside = {home["id"]}
        while more := {f["id"] for f in listing["folders"] if f["parent_id"] in inside} - inside:
            inside |= more
        sent = self._send(state, folder, sender, [e for e in entries.values() if e.get("folder_id") in inside])
        received = self._receive(state, folder, entries, home["path"])
        return {"sent": sent, "received": received}

    def _library_folder(self, state, folders):
        known = {f["id"]: f for f in folders}
        found = known.get(state["library_folder"]) or next((f for f in folders if not f["parent_id"] and f["name"].casefold() == NAME.casefold()), None)
        if not found:
            folders[:] = self.call("POST", "/v1/entries", {"actions": [{"type": "create_folder", "name": NAME}]})["folders"]
            known = {f["id"]: f for f in folders}
            found = next(f for f in folders if not f["parent_id"] and f["name"].casefold() == NAME.casefold())
        state["library_folder"] = found["id"]
        path, at = [], found
        while at:
            path.insert(0, at["name"])
            at = known.get(at["parent_id"])
        return {"id": found["id"], "path": path}

    # Sending -----------------------------------------------------------------

    def _send(self, state, folder, sender, entries):
        theirs = {r.get("entry_id") for r in state["received"].values()}
        mine = {e["id"]: e for e in entries if e["id"] not in theirs}
        count = 0
        for entry_id, entry in mine.items():
            mark = hashlib.sha256(json.dumps([entry["current_revision_id"], entry["title"], entry.get("artist"), entry["tags"], sender]).encode()).hexdigest()
            before = state["sent"].get(entry_id, {})
            if before.get("mark") == mark and (folder / before["file"]).is_file():
                continue
            label = re.sub(r"[^\w '&()-]+", "", entry["title"]).strip()[:80] or "Song"
            name = f"{label} {entry_id[:8]}{SUFFIX}"
            try:
                content = json.dumps({"format": FORMAT, "version": 1, "from": sender, "songs": [self._song(entry_id)]}, ensure_ascii=False)
                temporary = folder / f".{entry_id[:8]}.part"
                temporary.write_text(content, encoding="utf-8")
                os.replace(temporary, folder / name)
            except OSError:
                self.problems.append(f"“{entry['title']}” could not be written to the shared folder.")
                continue
            if before.get("file") and before["file"] != name:
                (folder / before["file"]).unlink(missing_ok=True)
            state["sent"][entry_id] = {"file": name, "mark": mark}
            self._save(state)
            count += 1
        for entry_id in set(state["sent"]) - set(mine):      # taken out of Shared: stop offering it
            try:
                (folder / state["sent"][entry_id]["file"]).unlink(missing_ok=True)
            except OSError:
                continue
            del state["sent"][entry_id]
            self._save(state)
        return count

    def _song(self, entry_id):
        entry = self.call("GET", f"/v1/entries/{entry_id}")["entry"]
        revision, file = entry["revision"], None
        if revision["source"] is None:
            asset = self.call("GET", f"/v1/assets/{revision['asset_id']}")["asset"]
            data = b"".join(base64.b64decode(self.call("GET", f"/v1/assets/{asset['id']}/chunk?offset={at}&length={min(CHUNK, asset['size'] - at)}")["data"])
                            for at in range(0, asset["size"], CHUNK))
            file = {"name": asset["filename"], "data": base64.b64encode(data).decode()}
        return {"id": entry_id, "title": entry["title"], "artist": entry.get("artist") or "", "tags": entry["tags"],
                "source": revision["source"], "annotations": revision["annotations"], "file": file}

    # Receiving ---------------------------------------------------------------

    def _receive(self, state, folder, entries, path):
        count = 0
        for file in sorted(folder.glob("*" + SUFFIX)):
            try:
                stat = file.stat()
                stamp = [stat.st_size, stat.st_mtime_ns]
                if state.setdefault("seen", {}).get(file.name) == stamp:
                    continue
                if file.is_symlink() or stat.st_size > MAX_FILE:
                    raise Unusable("too large")
                content = json.loads(file.read_text(encoding="utf-8"))
                if not isinstance(content, dict) or content.get("format") != FORMAT or not isinstance(content.get("songs"), list):
                    raise Unusable("not a shared song")
                sender = str(content.get("from") or "someone")[:60]
                for song in map(checked_song, content["songs"]):
                    count += self._take(state, song, sender, entries, path)
            except (OSError, ValueError, RecursionError):
                # Often a file still arriving. It is looked at again next time.
                self.problems.append(f"{file.name} could not be read yet.")
                continue
            except Exception as error:
                self.problems.append(f"{file.name} could not be added: {error}")
                continue
            state["seen"][file.name] = stamp
            self._save(state)
        return count

    def _take(self, state, song, sender, entries, path):
        share = song["id"]
        if share in state["sent"] or share in entries:
            return 0
        digest = hashlib.sha256(json.dumps(song, sort_keys=True).encode()).hexdigest()
        known = state["received"].get(share)
        if known and known.get("draft_id"):                 # stopped halfway last time; applying twice is safe
            return self._finish(state, share, known)
        if known and known["digest"] == digest:
            return 0
        entry = entries.get(known["entry_id"]) if known else None
        if known and (not entry or entry["current_revision_id"] != known["revision_id"]):
            known["digest"] = digest                        # deleted or edited here: the owner's copy wins
            self._save(state)
            return 0
        body = {"title": song["title"], "tags": song["tags"], "notes": song["annotations"], "summary": f"Shared by {sender}"}
        if song["file"]:
            body["asset_id"] = self._upload(song["file"])
        else:
            body["source"] = song["source"]
        if entry and (song["file"] is None) == (entry["kind"] == "editable") and not song["file"]:
            body.update(entry_id=entry["id"], base_revision_id=entry["current_revision_id"], base_title=entry["title"], summary=f"New version from {sender}")
        else:
            body.update(folder=path, artist=song["artist"])
        draft = self.call("POST", "/v1/drafts", body)["draft"]
        state["received"][share] = {"digest": digest, "draft_id": draft["id"]}
        self._save(state)
        return self._finish(state, share, state["received"][share])

    def _finish(self, state, share, known):
        entry = self.call("POST", f"/v1/drafts/{known['draft_id']}/apply", {"acknowledge_uncertain": True})["entry"]
        state["received"][share] = {"digest": known["digest"], "entry_id": entry["id"], "revision_id": entry["current_revision_id"]}
        self._save(state)
        return 1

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
