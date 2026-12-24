"""The music library's transactional interface: immutable originals and revisions."""

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3

from .documents import inspect_document
from .errors import MusicError, invalid
from . import library
from .notation import validate_engraved_mei
from .exports import annotated_original

MAX_FILE_BYTES = 32 * 1024 * 1024
CHUNK_BYTES = 512 * 1024


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def identifier():
    return secrets.token_hex(16)


def text(value, maximum=240, *, empty=False):
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        invalid("A text field is missing or too long.")
    return value.strip()


def score_tags(value):
    if not isinstance(value, list) or len(value) > 30:
        invalid("Choose at most 30 tags.")
    result = {}
    for item in value:
        tag = text(item, 60)
        result.setdefault(tag.casefold(), tag)
    return list(result.values())


def valid_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32,64}", value):
        raise MusicError(404, "not_found", "This music item is unavailable.")
    return value


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def file_digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def reading_settings(semitones, signature=None):
    if type(semitones) is not int or not -24 <= semitones <= 24:
        invalid("Choose a transposition between -24 and +24 semitones.")
    if signature is not None and (type(signature) is not int or not -7 <= signature <= 7):
        invalid("Choose a supported key signature.")
    return {"transpose_semitones": semitones, "transpose_signature": signature}


def annotations(value, element_ids=None):
    if not isinstance(value, list) or len(value) > 250:
        invalid("A score can have at most 250 annotations.")
    result, seen = [], set()
    for item in value:
        if not isinstance(item, dict):
            invalid("An annotation is invalid.")
        note_id = valid_id(item.get("id"))
        if note_id in seen:
            invalid("Annotation IDs must be unique.")
        seen.add(note_id)
        body = text(item.get("text"), 1000)
        color = item.get("color", "#235a8c")
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            invalid("The annotation color is invalid.")
        size = item.get("font_size", 16)
        if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or not 8 <= size <= 48:
            invalid("Choose an annotation size between 8 and 48.")
        anchor = item.get("anchor")
        if not isinstance(anchor, dict):
            invalid("An annotation must have a position.")
        uncertain = item.get("needs_review", False) is True
        if anchor.get("type") == "page":
            page, x, y = anchor.get("page"), anchor.get("x"), anchor.get("y")
            if type(page) is not int or not 1 <= page <= 200:
                invalid("The annotation page is invalid.")
            if any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or not 0 <= n <= 1 for n in (x, y)):
                invalid("Place annotations within the page.")
            clean_anchor = {"type": "page", "page": page, "x": x, "y": y}
        elif anchor.get("type") == "element":
            element = text(anchor.get("element_id"), 160)
            dx, dy = anchor.get("dx", 0), anchor.get("dy", -2)
            # The smallest supported staff size on a 3000px page can put a
            # perfectly valid blank-page label over 600 staff spaces away.
            if any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or abs(n) > 1000 for n in (dx, dy)):
                invalid("The annotation offset is invalid.")
            clean_anchor = {"type": "element", "element_id": element, "dx": dx, "dy": dy}
            if element_ids is not None and element not in element_ids:
                uncertain = True
        else:
            invalid("The annotation anchor is invalid.")
        result.append({"id": note_id, "text": body, "color": color.lower(), "font_size": size,
                       "anchor": clean_anchor, "needs_review": uncertain})
    return result


class MusicStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.blobs = self.root / "blobs"
        self.uploads = self.root / "uploads"
        self.blobs.mkdir(exist_ok=True, mode=0o700)
        self.uploads.mkdir(exist_ok=True, mode=0o700)
        self.database = self.root / "music.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
              CREATE TABLE IF NOT EXISTS assets (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, mime TEXT NOT NULL,
                size INTEGER NOT NULL, document TEXT NOT NULL, created_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS uploads (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, size INTEGER NOT NULL,
                received INTEGER NOT NULL DEFAULT 0, asset_id TEXT, created_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS entries (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
                source_entry_id TEXT REFERENCES entries(id), current_revision_id TEXT,
                tags TEXT NOT NULL DEFAULT '[]', favorite INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS revisions (
                id TEXT PRIMARY KEY, entry_id TEXT NOT NULL REFERENCES entries(id),
                parent_id TEXT, title TEXT NOT NULL, source TEXT, asset_id TEXT REFERENCES assets(id),
                annotations TEXT NOT NULL, summary TEXT NOT NULL, created_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS drafts (
                id TEXT PRIMARY KEY, entry_id TEXT, source_entry_id TEXT, base_revision_id TEXT,
                title TEXT NOT NULL, source TEXT, asset_id TEXT, annotations TEXT NOT NULL,
                summary TEXT NOT NULL, status TEXT NOT NULL, error TEXT, messages TEXT NOT NULL,
                request TEXT, applied_revision_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
              CREATE INDEX IF NOT EXISTS revisions_entry ON revisions(entry_id,created_at);
              CREATE INDEX IF NOT EXISTS drafts_status ON drafts(status,created_at);
              CREATE TABLE IF NOT EXISTS imports (request_id TEXT PRIMARY KEY, entry_id TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS exports (revision_id TEXT PRIMARY KEY, asset_id TEXT NOT NULL REFERENCES assets(id));
              CREATE TABLE IF NOT EXISTS tag_pool (name_key TEXT PRIMARY KEY, name TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS draft_metadata (draft_id TEXT PRIMARY KEY REFERENCES drafts(id), tags TEXT NOT NULL, base_title TEXT);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
            if "transpose_semitones" not in columns:
                db.execute("ALTER TABLE entries ADD COLUMN transpose_semitones INTEGER NOT NULL DEFAULT 0")
            if "transpose_signature" not in columns:
                db.execute("ALTER TABLE entries ADD COLUMN transpose_signature INTEGER")
            library.migrate(db)
            for row in db.execute("SELECT tags FROM entries WHERE archived=0"):
                self._remember_tags(db, json.loads(row[0]))
        os.chmod(self.database, 0o600)

    @contextmanager
    def connect(self, write=False):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _row(db, table, item_id):
        valid_id(item_id)
        if table not in {"entries", "revisions", "assets", "uploads", "drafts"}:
            raise RuntimeError("Invalid storage table")
        row = db.execute(f"SELECT * FROM {table} WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise MusicError(404, "not_found", "This music item is unavailable.")
        return dict(row)

    @staticmethod
    def _public(row):
        result = dict(row)
        for field in ("tags", "annotations", "messages", "document"):
            if field in result:
                result[field] = json.loads(result[field])
        for field in ("favorite", "archived"):
            if field in result:
                result[field] = bool(result[field])
        if "artist" in result:
            result["artist"] = result["artist"] or ""
        result.pop("request", None)
        return result

    def list_entries(self, *, query="", tag="", favorite=False, sort="recent", archived=False, folder=""):
        query = text(query, 200, empty=True)
        tag = text(tag, 60, empty=True)
        with self.connect() as db:
            rows = db.execute("SELECT * FROM entries WHERE archived=? ORDER BY updated_at DESC LIMIT 2000", (int(archived),)).fetchall()
            names = {key: " ".join(path) for key, path in library.folder_paths(library.folders(db)).items()}
        items = [self._public(row) for row in rows]
        items = [item for item in items if library.matches(item, query, names.get(item["folder_id"], "")) and (not folder or item["folder_id"] == (None if folder == "none" else folder)) and (not tag or tag.casefold() in {value.casefold() for value in item["tags"]}) and (not favorite or item["favorite"])]
        if sort == "title":
            items.sort(key=lambda item: (library.fold(item["title"]), item["id"]))
        elif sort == "artist":
            items.sort(key=lambda item: (not item["artist"], library.fold(item["artist"]), library.fold(item["title"]), item["id"]))
        elif sort == "added":
            items.sort(key=lambda item: item["created_at"], reverse=True)
        return items

    def folders(self):
        with self.connect() as db:
            return library.folders(db)

    def organize(self, actions):
        """Apply every change or none, and return the actions that reverse them."""
        with self.connect(write=True) as db:
            return self._organize(db, actions)

    def _organize(self, db, actions):
        organizer = library.Organizer(db, timestamp=now(), identifier=identifier, clean_text=text,
                                      clean_tags=score_tags, remember_tags=self._remember_tags)
        return organizer.run(actions)

    @staticmethod
    def _remember_tags(db, tags):
        db.executemany("INSERT OR IGNORE INTO tag_pool(name_key,name) VALUES(?,?)", [(tag.casefold(), tag) for tag in tags])

    def tag_pool(self):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT name FROM tag_pool ORDER BY name_key")]

    def get_entry(self, entry_id):
        with self.connect() as db:
            entry = self._public(self._row(db, "entries", entry_id))
            revision = self._public(self._row(db, "revisions", entry["current_revision_id"]))
            history = db.execute("SELECT id,parent_id,summary,created_at FROM revisions WHERE entry_id=? ORDER BY created_at DESC", (entry_id,)).fetchall()
        return {**entry, "revision": revision, "history": [dict(row) for row in history]}

    def update_entry(self, entry_id, changes):
        if not isinstance(changes, dict) or not changes or set(changes) - {"title", "tags", "favorite", "archived", "transpose_semitones", "transpose_signature"}:
            invalid("The library changes are invalid.")
        values = {}
        if "title" in changes:
            values["title"] = text(changes["title"])
        if "tags" in changes:
            values["tags"] = encode(score_tags(changes["tags"]))
        for flag in ("favorite", "archived"):
            if flag in changes:
                if type(changes[flag]) is not bool:
                    invalid("The library toggle is invalid.")
                values[flag] = int(changes[flag])
        if "transpose_semitones" in changes or "transpose_signature" in changes:
            if "transpose_semitones" not in changes:
                invalid("Include the reading offset with its key spelling.")
            values.update(reading_settings(changes["transpose_semitones"], changes.get("transpose_signature")))
        values["updated_at"] = now()
        with self.connect(write=True) as db:
            current = self._row(db, "entries", entry_id)
            if "transpose_semitones" in values and current["kind"] != "editable":
                invalid("Create an editable copy before transposing a PDF or image.")
            db.execute("UPDATE entries SET " + ",".join(f"{name}=?" for name in values) + " WHERE id=?", (*values.values(), entry_id))
            if "tags" in values or values.get("archived") == 0:
                self._remember_tags(db, json.loads(values.get("tags", current["tags"])))
        return self.get_entry(entry_id)

    def start_upload(self, filename, size):
        filename = text(filename).replace("\\", "/").split("/")[-1]
        filename = "".join(character for character in filename if ord(character) >= 32)[:200] or "score"
        if type(size) is not int or not 1 <= size <= MAX_FILE_BYTES:
            invalid("Choose a score file smaller than 32 MB.")
        upload_id = identifier()
        with self.connect(write=True) as db:
            db.execute("INSERT INTO uploads(id,filename,size,created_at) VALUES(?,?,?,?)", (upload_id, filename, size, now()))
            (self.uploads / upload_id).touch(mode=0o600, exist_ok=False)
        return {"id": upload_id, "chunk_bytes": CHUNK_BYTES, "received": 0}

    def append_upload(self, upload_id, offset, encoded):
        if type(offset) is not int or offset < 0 or not isinstance(encoded, str) or len(encoded) > (CHUNK_BYTES * 4 // 3 + 8):
            invalid("The upload chunk is invalid.")
        try:
            chunk = base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError) as error:
            raise MusicError(400, "invalid_chunk", "The upload chunk is invalid.") from error
        if not chunk or len(chunk) > CHUNK_BYTES:
            invalid("The upload chunk is too large or empty.")
        with self.connect(write=True) as db:
            upload = self._row(db, "uploads", upload_id)
            if upload["asset_id"]:
                raise MusicError(409, "upload_finished", "This upload is already complete.")
            if offset + len(chunk) > upload["size"] or offset > upload["received"]:
                raise MusicError(409, "upload_offset", "Please resume the upload from its last saved chunk.")
            path = self.uploads / upload_id
            with path.open("r+b") as target:
                if offset < upload["received"]:
                    target.seek(offset)
                    if offset + len(chunk) > upload["received"] or target.read(len(chunk)) != chunk:
                        raise MusicError(409, "upload_offset", "This upload chunk conflicts with a saved chunk.")
                    return {"received": upload["received"]}
                target.seek(offset)
                target.write(chunk)
                target.flush()
                os.fsync(target.fileno())
            received = offset + len(chunk)
            db.execute("UPDATE uploads SET received=? WHERE id=?", (received, upload_id))
        return {"received": received}

    def finish_upload(self, upload_id):
        with self.connect(write=True) as db:
            upload = self._row(db, "uploads", upload_id)
            if upload["asset_id"]:
                return self._public(self._row(db, "assets", upload["asset_id"]))
            if upload["received"] != upload["size"]:
                raise MusicError(409, "upload_incomplete", "Finish uploading this score first.")
            path = self.uploads / upload_id
            details = inspect_document(path)
            digest = file_digest(path)
            destination = self.blobs / digest
            if destination.exists():
                if file_digest(destination) != digest:
                    raise MusicError(500, "storage_integrity", "The score storage needs attention.")
            else:
                # Keeping the upload until commit makes crash recovery/retry safe.
                temporary = self.blobs / (".pending-" + upload_id)
                with temporary.open("wb") as target, path.open("rb") as source:
                    os.chmod(temporary, 0o600)
                    shutil.copyfileobj(source, target, CHUNK_BYTES)
                    target.flush()
                    os.fsync(target.fileno())
                os.replace(temporary, destination)
            db.execute("INSERT OR IGNORE INTO assets VALUES(?,?,?,?,?,?)", (digest, upload["filename"], details["mime"], upload["size"], encode(details), now()))
            db.execute("UPDATE uploads SET asset_id=? WHERE id=?", (digest, upload_id))
        path.unlink(missing_ok=True)
        return self.get_asset(digest)

    def get_asset(self, asset_id):
        with self.connect() as db:
            return self._public(self._row(db, "assets", asset_id))

    def export_original(self, entry_id, revision_id):
        entry = self.get_entry(entry_id)
        with self.connect() as db:
            revision = self._public(self._row(db, "revisions", revision_id))
            cached = db.execute("SELECT asset_id FROM exports WHERE revision_id=?", (revision_id,)).fetchone()
        if revision["entry_id"] != entry["id"]:
            invalid("Choose a revision belonging to this score.")
        if revision["source"] or not revision["asset_id"]:
            invalid("Use the notation export for this editable score.")
        if cached:
            return self.get_asset(cached["asset_id"])
        content = annotated_original(self.asset_path(revision["asset_id"]), revision["annotations"])
        upload = self.start_upload(revision["title"][:180] + " - annotated.pdf", len(content))
        for offset in range(0, len(content), CHUNK_BYTES):
            self.append_upload(upload["id"], offset, base64.b64encode(content[offset:offset + CHUNK_BYTES]).decode())
        asset = self.finish_upload(upload["id"])
        with self.connect(write=True) as db:
            db.execute("INSERT OR IGNORE INTO exports VALUES(?,?)", (revision_id, asset["id"]))
        return asset

    def asset_path(self, asset_id):
        self.get_asset(asset_id)
        path = self.blobs / asset_id
        if not path.is_file() or path.is_symlink():
            raise MusicError(503, "asset_missing", "This score file is temporarily unavailable.")
        return path

    def asset_chunk(self, asset_id, offset, length=CHUNK_BYTES):
        if type(offset) is not int or offset < 0 or type(length) is not int or not 1 <= length <= CHUNK_BYTES:
            invalid("The file range is invalid.")
        path = self.asset_path(asset_id)
        with path.open("rb") as source:
            source.seek(offset)
            data = source.read(length)
        return {"data": base64.b64encode(data).decode(), "offset": offset, "length": len(data)}

    def import_asset(self, asset_id, title, request_id=None):
        self.get_asset(asset_id)
        if request_id is not None:
            valid_id(request_id)
            with self.connect() as db:
                receipt = db.execute("SELECT entry_id FROM imports WHERE request_id=?", (request_id,)).fetchone()
            if receipt:
                return self.get_entry(receipt["entry_id"])
        draft = self.create_draft(title=title, asset_id=asset_id, summary="Imported original", notes=[])
        return self.apply_draft(draft["id"], import_request_id=request_id)

    def _content_annotations(self, source, asset_id, notes, *, rendered_ids=None):
        ids = None
        if source is not None:
            try:
                ids = rendered_ids if rendered_ids is not None else validate_engraved_mei(source)["rendered_ids"]
            except ValueError as error:
                raise MusicError(400, "invalid_notation", str(error)) from error
        if asset_id:
            self.get_asset(asset_id)
        notes = annotations(notes or [], ids)
        if source is None and any(note["anchor"]["type"] != "page" for note in notes):
            invalid("Static PDF annotations must be placed on a page.")
        if asset_id and source is None:
            count = len(self.get_asset(asset_id)["document"]["pages"])
            if any(note["anchor"]["page"] > count for note in notes):
                invalid("An annotation refers to a missing page.")
        return notes

    def create_draft(self, *, title, source=None, asset_id=None, notes=None, entry_id=None,
                     source_entry_id=None, summary="Edited score", base_revision_id=None,
                     messages=None, status="ready", request=None, tags=None, base_title=None, folder=None, artist=None):
        title = text(title)
        summary = text(summary, 2000)
        tags = score_tags([] if tags is None else tags)
        folder = encode(library.folder_reference(folder)) if folder is not None else None
        artist = text(artist, 120, empty=True) if artist is not None else None
        if base_title is not None:
            base_title = text(base_title)
        if source is None and asset_id is None and status == "ready":
            invalid("Create notation or choose a score file before saving.")
        if status not in {"ready", "queued"}:
            invalid("The draft status is invalid.")
        notes = self._content_annotations(source, asset_id, notes)
        with self.connect(write=True) as db:
            if status == "queued" and db.execute("SELECT count(*) FROM drafts WHERE status IN ('queued','working')").fetchone()[0] >= 8:
                raise MusicError(429, "queue_full", "Let the current music requests finish before starting another.")
            if source_entry_id:
                self._row(db, "entries", source_entry_id)
            if entry_id:
                entry = self._row(db, "entries", entry_id)
                base_revision_id = base_revision_id or entry["current_revision_id"]
                if base_title is None:
                    base_title = self._row(db, "revisions", base_revision_id)["title"]
                base = self._row(db, "revisions", base_revision_id)
                if base["entry_id"] != entry_id:
                    invalid("The revision does not belong to this score.")
                if entry["kind"] == "static" and (source is not None or asset_id != base["asset_id"]):
                    invalid("Keep the original intact and create a separate editable copy.")
            draft_id, timestamp = identifier(), now()
            db.execute("INSERT INTO drafts(id,entry_id,source_entry_id,base_revision_id,title,source,asset_id,annotations,summary,status,error,messages,request,applied_revision_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                draft_id, entry_id, source_entry_id, base_revision_id, title, source, asset_id,
                encode(notes), summary, status, None, encode(messages or []),
                encode(request) if request is not None else None, None, timestamp, timestamp,
            ))
            db.execute("INSERT INTO draft_metadata(draft_id,tags,base_title,folder,artist) VALUES(?,?,?,?,?)", (draft_id, encode(tags), base_title if entry_id else None, folder, artist))
        return self.get_draft(draft_id)

    def get_draft(self, draft_id):
        with self.connect() as db:
            draft = self._public(self._row(db, "drafts", draft_id))
            row = db.execute("SELECT tags,base_title,folder,artist,outcome FROM draft_metadata WHERE draft_id=?", (draft_id,)).fetchone()
            draft["tags"] = json.loads(row[0]) if row else []
            draft["base_title"] = row[1] if row else None
            draft["folder"] = json.loads(row[2]) if row and row[2] else None
            draft["artist"] = row[3] if row else None
            if row and row[4]:
                draft["outcome"] = json.loads(row[4])
            if draft["entry_id"] and draft["base_title"] is None:
                draft["base_title"] = self._row(db, "revisions", draft["base_revision_id"])["title"]
            return draft

    def apply_draft(self, draft_id, *, acknowledge_uncertain=False, import_request_id=None, transpose_semitones=None, transpose_signature=None):
        candidate = self.get_draft(draft_id)
        reading = reading_settings(transpose_semitones, transpose_signature) if transpose_semitones is not None else None
        if reading is not None and not candidate["source"]:
            invalid("Create an editable copy before transposing a PDF or image.")
        rendered_ids = set()
        if candidate["status"] == "ready":
            if candidate["source"]:
                rendered_ids = validate_engraved_mei(candidate["source"])["rendered_ids"]
            self._content_annotations(candidate["source"], candidate["asset_id"], candidate["annotations"], rendered_ids=rendered_ids)
        with self.connect(write=True) as db:
            draft = self._row(db, "drafts", draft_id)
            if import_request_id:
                receipt = db.execute("SELECT entry_id FROM imports WHERE request_id=?", (import_request_id,)).fetchone()
                if receipt:
                    entry_id = receipt["entry_id"]
                    return self.get_entry(entry_id)
            if draft["status"] == "applied":
                if not draft["applied_revision_id"]:
                    raise MusicError(409, "not_a_score", "This request organized the library; there is no score to apply.")
                revision = self._row(db, "revisions", draft["applied_revision_id"])
                entry_id = revision["entry_id"]
            else:
                if draft["status"] != "ready":
                    raise MusicError(409, "draft_not_ready", "Wait for this score preview to finish.")
                if any(note["needs_review"] for note in json.loads(draft["annotations"])) and not acknowledge_uncertain:
                    raise MusicError(409, "annotation_review", "Review the uncertain annotation positions before applying.")
                if draft["source"]:
                    if any(note["anchor"]["type"] == "element" and note["anchor"]["element_id"] not in rendered_ids for note in json.loads(draft["annotations"])):
                        raise MusicError(409, "annotation_anchor_missing", "Place or remove the annotations whose musical anchors are missing before applying.")
                timestamp = now()
                entry_id = draft["entry_id"] or identifier()
                if draft["entry_id"]:
                    current = self._row(db, "entries", entry_id)
                    if current["current_revision_id"] != draft["base_revision_id"]:
                        raise MusicError(409, "stale_revision", "This score changed on another device. Review a new preview before applying.")
                    metadata = db.execute("SELECT base_title FROM draft_metadata WHERE draft_id=?", (draft_id,)).fetchone()
                    baseline_title = metadata[0] if metadata and metadata[0] is not None else self._row(db, "revisions", draft["base_revision_id"])["title"]
                    if baseline_title is not None and current["title"] != baseline_title and current["title"] != draft["title"]:
                        raise MusicError(409, "stale_title", "The title changed on another device. Review a fresh preview before applying.")
                else:
                    db.execute("INSERT INTO entries(id,title,kind,source_entry_id,created_at,updated_at) VALUES(?,?,?,?,?,?)", (
                        entry_id, draft["title"], "editable" if draft["source"] else "static", draft["source_entry_id"], timestamp, timestamp,
                    ))
                revision_id = identifier()
                db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,?,?)", (
                    revision_id, entry_id, draft["base_revision_id"], draft["title"], draft["source"], draft["asset_id"],
                    draft["annotations"], draft["summary"], timestamp,
                ))
                db.execute("UPDATE entries SET current_revision_id=?,title=?,kind=?,updated_at=? WHERE id=?", (
                    revision_id, draft["title"], "editable" if draft["source"] else "static", timestamp, entry_id,
                ))
                tag_row = db.execute("SELECT tags,folder,artist FROM draft_metadata WHERE draft_id=?", (draft_id,)).fetchone()
                # Like tags, these only fill gaps: an edit never moves a song that has a home.
                if tag_row and tag_row["folder"] and (not draft["entry_id"] or not current["folder_id"]):
                    folder_id, _ = library.find_or_create(db, json.loads(tag_row["folder"]), timestamp, identifier)
                    db.execute("UPDATE entries SET folder_id=? WHERE id=?", (folder_id, entry_id))
                if tag_row and tag_row["artist"] and (not draft["entry_id"] or not current["artist"]):
                    db.execute("UPDATE entries SET artist=? WHERE id=?", (tag_row["artist"], entry_id))
                pending_tags = json.loads(tag_row[0]) if tag_row else []
                if pending_tags and (not draft["entry_id"] or not json.loads(current["tags"])):
                    db.execute("UPDATE entries SET tags=? WHERE id=?", (encode(pending_tags), entry_id))
                    self._remember_tags(db, pending_tags)
                db.execute("UPDATE drafts SET status='applied',applied_revision_id=?,updated_at=? WHERE id=?", (revision_id, timestamp, draft_id))
                if reading is not None:
                    db.execute("UPDATE entries SET transpose_semitones=?,transpose_signature=? WHERE id=?", (reading["transpose_semitones"], reading["transpose_signature"], entry_id))
                if import_request_id:
                    db.execute("INSERT INTO imports VALUES(?,?)", (import_request_id, entry_id))
        return self.get_entry(entry_id)

    def queue_request(self, payload):
        if not isinstance(payload, dict) or set(payload) - {"prompt", "mode", "entry_id", "base_revision_id", "base_title", "base_draft_id", "source_entry_id", "asset_ids", "selection", "folder_id"}:
            invalid("The music request is invalid.")
        prompt = text(payload.get("prompt"), 12000)
        mode = payload.get("mode", "compose")
        if mode == "organize":
            return self._queue_organizing(prompt, payload)
        if mode not in {"compose", "convert", "annotate"}:
            invalid("The music action is invalid.")
        entry_id = payload.get("entry_id")
        source_entry_id = payload.get("source_entry_id")
        title, source, asset_id, notes, messages, base_revision = "Untitled", None, None, [], [], None
        base_title = payload.get("base_title")
        if payload.get("base_draft_id"):
            base = self.get_draft(payload["base_draft_id"])
            if base["status"] not in {"ready", "error"}:
                raise MusicError(409, "draft_busy", "Wait for this draft to finish before revising it.")
            title, source, asset_id, notes = base["title"], base["source"], base["asset_id"], base["annotations"]
            entry_id, source_entry_id, base_revision, messages = base["entry_id"], base["source_entry_id"], base["base_revision_id"], base["messages"]
            base_title = base.get("base_title")
        elif entry_id:
            entry = self.get_entry(entry_id)
            if payload.get("base_revision_id") != entry["current_revision_id"]:
                raise MusicError(409, "stale_revision", "Reload this score before requesting an edit.")
            title, source, asset_id = entry["title"], entry["revision"]["source"], entry["revision"]["asset_id"]
            notes, base_revision = entry["revision"]["annotations"], entry["current_revision_id"]
            if mode == "convert":
                source_entry_id, entry_id, base_revision = entry_id, None, None
                title = title + " — editable"
                notes = []
        if mode == "convert" and source_entry_id:
            original = self.get_entry(source_entry_id)
            if not asset_id:
                asset_id = original["revision"]["asset_id"]
            if not asset_id:
                invalid("Choose an original PDF or image to recreate.")
        assets = payload.get("asset_ids", [])
        if not isinstance(assets, list) or len(assets) > 8:
            invalid("Attach at most eight files to a music request.")
        for item in assets:
            self.get_asset(item)
        if mode == "convert" and not asset_id and not assets:
            invalid("Choose a PDF or image to recreate.")
        if mode == "annotate" and not asset_id and source is None:
            invalid("Open a score before asking for annotations.")
        with self.connect() as db:
            queued = db.execute("SELECT count(*) FROM drafts WHERE status IN ('queued','working')").fetchone()[0]
        if queued >= 8:
            raise MusicError(429, "queue_full", "Let the current music requests finish before starting another.")
        messages = messages[-20:] + [{"role": "user", "content": prompt}]
        return self.create_draft(title=title, source=source, asset_id=asset_id, notes=notes,
                                 entry_id=entry_id, source_entry_id=source_entry_id, base_revision_id=base_revision,
                                 base_title=base_title,
                                 summary="Preparing score preview", messages=messages, status="queued",
                                 request={"prompt": prompt, "mode": mode, "asset_ids": assets})

    def _queue_organizing(self, prompt, payload):
        if set(payload) - {"prompt", "mode", "selection", "folder_id"}:
            invalid("An organizing request only needs a prompt and what is selected.")
        selection, folder_id = payload.get("selection", []), payload.get("folder_id")
        if not isinstance(selection, list) or len(selection) > library.MAX_ENTRIES:
            invalid("The selected sheets are invalid.")
        for item in selection:
            valid_id(item)
        if folder_id is not None:
            valid_id(folder_id)
        return self.create_draft(title="Organize library", summary="Organizing your library", status="queued",
                                 messages=[{"role": "user", "content": prompt}],
                                 request={"prompt": prompt, "mode": "organize", "asset_ids": [], "selection": selection, "folder_id": folder_id})

    def complete_organizing(self, draft_id, summary, actions):
        """Organizing applies at once; the stored outcome carries its undo."""
        summary = text(summary, 2000)
        with self.connect(write=True) as db:
            draft = self._row(db, "drafts", draft_id)
            if draft["status"] != "working":
                raise MusicError(409, "draft_cancelled", "This request is no longer active.")
            outcome = self._organize(db, actions) if actions else {"undo": [], "changed": []}
            messages = json.loads(draft["messages"]) + [{"role": "assistant", "content": summary}]
            db.execute("UPDATE drafts SET status='applied',summary=?,messages=?,updated_at=? WHERE id=?", (summary, encode(messages), now(), draft_id))
            db.execute("UPDATE draft_metadata SET outcome=? WHERE draft_id=?", (encode(outcome), draft_id))
        return self.get_draft(draft_id)

    def claim_request(self):
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM drafts WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("UPDATE drafts SET status='working',updated_at=? WHERE id=?", (now(), row["id"]))
            draft = self._public(row)
            tag_row = db.execute("SELECT tags FROM draft_metadata WHERE draft_id=?", (row["id"],)).fetchone()
            draft["tags"] = json.loads(tag_row[0]) if tag_row else []
            draft["request"] = json.loads(row["request"])
            draft["status"] = "working"
            return draft

    def complete_request(self, draft_id, result):
        title, summary = text(result.get("title")), text(result.get("summary"), 2000)
        tags = score_tags(result.get("tags", []))
        with self.connect() as db:
            draft = self._row(db, "drafts", draft_id)
        if draft["status"] != "working":
            raise MusicError(409, "draft_cancelled", "This request is no longer active.")
        source = result.get("source")
        if source is None:
            source = draft["source"]
        if source is None and draft["asset_id"] is None:
            invalid("The request did not produce a score preview.")
        request = json.loads(draft["request"])
        if request["mode"] == "convert" and source is None:
            invalid("Recreation must produce editable musical notation.")
        recreate_original_id = None
        if draft["entry_id"]:
            entry = self.get_entry(draft["entry_id"])
            if entry["kind"] == "static" and source is not None:
                recreate_original_id = entry["id"]
        notes = self._content_annotations(source, draft["asset_id"], result.get("annotations", json.loads(draft["annotations"])))
        messages = json.loads(draft["messages"]) + [{"role": "assistant", "content": summary}]
        with self.connect(write=True) as db:
            if recreate_original_id:
                db.execute("UPDATE drafts SET entry_id=NULL,base_revision_id=NULL,source_entry_id=? WHERE id=? AND status='working'", (recreate_original_id, draft_id))
            db.execute("UPDATE drafts SET title=?,source=?,annotations=?,summary=?,messages=?,status='ready',updated_at=? WHERE id=? AND status='working'", (
                title, source, encode(notes), summary, encode(messages), now(), draft_id,
            ))
            db.execute("INSERT INTO draft_metadata(draft_id,tags) VALUES(?,?) ON CONFLICT(draft_id) DO UPDATE SET tags=excluded.tags", (draft_id, encode(tags)))
        return self.get_draft(draft_id)

    def fail_request(self, draft_id, message):
        with self.connect(write=True) as db:
            db.execute("UPDATE drafts SET status='error',error=?,updated_at=? WHERE id=? AND status IN ('working','queued')", (text(message, 2000), now(), valid_id(draft_id)))

    def interrupt_recovery(self):
        with self.connect(write=True) as db:
            db.execute("UPDATE drafts SET status='error',error=?,updated_at=? WHERE status='working'", (
                "The music worker restarted. Your saved score is unchanged; you can retry this request.", now(),
            ))

    def restore(self, entry_id, revision_id, expected_current):
        with self.connect() as db:
            entry = self._row(db, "entries", entry_id)
            old = self._row(db, "revisions", revision_id)
        if old["entry_id"] != entry_id:
            invalid("The revision does not belong to this score.")
        if entry["current_revision_id"] != expected_current:
            raise MusicError(409, "stale_revision", "This score changed. Reload its history before restoring.")
        draft = self.create_draft(title=old["title"], source=old["source"], asset_id=old["asset_id"],
                                  notes=json.loads(old["annotations"]), entry_id=entry_id,
                                  base_revision_id=expected_current, summary="Restored earlier version")
        return self.apply_draft(draft["id"], acknowledge_uncertain=True)

    def backup(self, destination: Path):
        """Create a consistent DB copy plus every immutable referenced document."""
        destination.mkdir(parents=True, exist_ok=False, mode=0o700)
        with self.connect() as source:
            target = sqlite3.connect(destination / "music.sqlite3")
            try:
                source.backup(target)
            finally:
                target.close()
        with sqlite3.connect(destination / "music.sqlite3") as db:
            hashes = [row[0] for row in db.execute("SELECT id FROM assets")]
        (destination / "blobs").mkdir(mode=0o700)
        for digest in hashes:
            shutil.copy2(self.blobs / digest, destination / "blobs" / digest)
            if file_digest(destination / "blobs" / digest) != digest:
                raise MusicError(500, "backup_integrity", "A music backup file failed its integrity check.")
        return {"assets": len(hashes), "path": str(destination)}
