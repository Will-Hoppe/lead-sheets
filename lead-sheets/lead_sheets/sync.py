"""The computer's side of keeping a phone and this library the same. The phone decides (web/device/merging.ts); this only reports
what is here and saves what the phone worked out, completely or not at all."""
import base64
import hashlib
import json

from music_server import library
from music_server.errors import MusicError
from music_server.notation import validate_mei
from music_server.store import CHUNK_BYTES, annotations, encode, reading_settings, score_tags, text, valid_id

FIELDS = ("id", "title", "kind", "source_entry_id", "current_revision_id", "tags", "favorite", "archived", "artist", "folder_id", "transpose_semitones", "transpose_signature", "created_at", "updated_at")
VERSION = ("id", "entry_id", "parent_id", "title", "source", "asset_id", "annotations", "summary", "created_at")


def _index(db, public):
    versions = {}
    for row in db.execute("SELECT id,entry_id FROM revisions ORDER BY created_at,id"):
        versions.setdefault(row["entry_id"], []).append(row["id"])
    songs = [{**{name: song[name] for name in FIELDS}, "saved_at": song["saved_at"], "versions": versions[song["id"]]} for song in map(public, db.execute(
        "SELECT e.*,r.created_at AS saved_at FROM entries e JOIN revisions r ON r.id=e.current_revision_id ORDER BY e.id"))]
    folders = [dict(row) for row in db.execute("SELECT id,name,parent_id,created_at FROM folders ORDER BY id")]
    return {"songs": songs, "folders": folders, "stamp": hashlib.sha256(encode([songs, folders]).encode()).hexdigest()}


def index(store):
    with store.connect() as db:
        return {**_index(db, store._public), "assets": [row[0] for row in db.execute("SELECT id FROM assets ORDER BY id")]}


def versions(store, ids):
    with store.connect() as db:
        rows = [store._public(store._row(db, "revisions", item)) for item in ids[:200]]
    return [{name: row[name] for name in VERSION} for row in rows]


def asset(store, asset_id):
    return store.get_asset(asset_id), store.asset_path(asset_id).read_bytes()


def keep_asset(store, asset_id, filename, content):
    if hashlib.sha256(content).hexdigest() != asset_id:
        raise MusicError(400, "invalid_file", "A file did not arrive whole.")
    try:
        store.asset_path(asset_id)
    except MusicError:
        upload = store.start_upload(filename, len(content))
        for offset in range(0, len(content), CHUNK_BYTES):
            store.append_upload(upload["id"], offset, base64.b64encode(content[offset:offset + CHUNK_BYTES]).decode())
        store.finish_upload(upload["id"])


def _version(db, item):
    source, asset_id, ids = item["source"], item["asset_id"], None
    if source is not None:
        try:
            ids = validate_mei(source)["ids"]
        except ValueError as error:
            raise MusicError(400, "invalid_notation", str(error)) from error
    elif not asset_id:
        raise MusicError(400, "invalid_request", "A song arrived without its music.")
    notes = annotations(item["annotations"], ids)
    db.execute("INSERT OR IGNORE INTO revisions VALUES(?,?,?,?,?,?,?,?,?)", (
        valid_id(item["id"]), valid_id(item["entry_id"]), item["parent_id"] and valid_id(item["parent_id"]), text(item["title"]), source, asset_id,
        encode(notes), text(item["summary"], 2000), text(item["created_at"], 40)))


def _folders(db, wanted):
    """Names may trade places, so every folder steps aside before any takes its new name."""
    db.execute("UPDATE folders SET name_key=id")
    for folder in wanted:
        name = library.folder_name(folder["name"])
        db.execute("""INSERT INTO folders(id,parent_id,name,name_key,created_at) VALUES(?,?,?,?,?)
          ON CONFLICT(id) DO UPDATE SET parent_id=excluded.parent_id,name=excluded.name""",
                   (valid_id(folder["id"]), folder["parent_id"], name, folder["id"], text(folder["created_at"], 40)))
    kept = {folder["id"] for folder in wanted}
    for (folder_id,) in db.execute("SELECT id FROM folders").fetchall():
        if folder_id not in kept:
            db.execute("UPDATE entries SET folder_id=NULL WHERE folder_id=?", (folder_id,))
            db.execute("DELETE FROM folders WHERE id=?", (folder_id,))
    for folder in wanted:
        db.execute("UPDATE folders SET name_key=? WHERE id=?", (library.fold(folder["name"]), folder["id"]))


def _song(store, db, song):
    reading = reading_settings(song["transpose_semitones"], song["transpose_signature"])
    current = db.execute("SELECT source FROM revisions WHERE id=? AND entry_id=?", (song["current_revision_id"], song["id"])).fetchone()
    if current is None:
        raise MusicError(400, "invalid_request", "A song arrived without its music.")
    tags = score_tags(song["tags"])
    values = {"title": text(song["title"]), "kind": "static" if current["source"] is None else "editable", "current_revision_id": song["current_revision_id"], "tags": encode(tags),
              "favorite": int(song["favorite"] is True), "archived": int(song["archived"] is True), "artist": text(song["artist"], 120, empty=True), "folder_id": song["folder_id"],
              **reading, "updated_at": text(song["updated_at"], 40)}
    db.execute("UPDATE entries SET " + ",".join(f"{name}=?" for name in values) + " WHERE id=?", (*values.values(), song["id"]))
    store._remember_tags(db, tags)


def apply(store, stamp, folders, songs, new_versions):
    """Refused when something here changed since the phone looked, so a change made meanwhile is never written over."""
    with store.connect(write=True) as db:
        if _index(db, store._public)["stamp"] != stamp:
            return {"changed": True}
        db.execute("PRAGMA defer_foreign_keys=ON")
        if folders is not None:
            _folders(db, folders)
        for song in songs:
            db.execute("INSERT OR IGNORE INTO entries(id,title,kind,created_at,updated_at) VALUES(?,?,?,?,?)", (
                valid_id(song["id"]), text(song["title"]), "editable", text(song["created_at"], 40), text(song["updated_at"], 40)))
            if song["source_entry_id"] and db.execute("SELECT 1 FROM entries WHERE id=?", (song["source_entry_id"],)).fetchone():
                db.execute("UPDATE entries SET source_entry_id=? WHERE id=?", (song["source_entry_id"], song["id"]))
        for item in new_versions:
            _version(db, item)
        for song in songs:
            _song(store, db, song)
        return {"stamp": _index(db, store._public)["stamp"]}


def answer(store, request, body):
    """One request from a paired phone."""
    wanted = request.get("do")
    if wanted == "index":
        found = index(store)
        stamp = found.pop("stamp")
        return ({"stamp": stamp, "same": True}, b"") if stamp == request.get("unless") else ({"stamp": stamp}, encode(found).encode())
    if wanted == "versions":
        return {}, encode(versions(store, json.loads(body))).encode()
    if wanted == "asset":
        return asset(store, request["id"])
    if wanted == "keep-asset":
        keep_asset(store, request["id"], request["filename"], body)
        return {}, b""
    if wanted == "apply":
        given = json.loads(body)
        return apply(store, request["stamp"], given["folders"], given["songs"], given["versions"]), b""
    raise MusicError(400, "unknown", "Update Lead Sheets on the computer, then sync again.")
