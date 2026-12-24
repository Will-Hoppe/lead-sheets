"""Folders and bulk organizing: every change returns the actions that undo it."""

import json
import re
import unicodedata

from .errors import MusicError, invalid

MAX_ACTIONS = 5000
MAX_ENTRIES = 2000
MAX_FOLDERS = 500
ENTRY_FIELDS = {"title", "artist", "folder_id", "folder", "tags", "add_tags", "remove_tags", "favorite", "archived"}
SHAPES = {
    "create_folder": ({"name", "folder_id", "parent_id"}, {"name"}),
    "move_folder": ({"folder_id", "parent_id"}, {"folder_id", "parent_id"}),
    "rename_folder": ({"folder_id", "name"}, {"folder_id", "name"}),
    "delete_folder": ({"folder_id"}, {"folder_id"}),
    "update_entries": (ENTRY_FIELDS | {"entry_ids"}, {"entry_ids"}),
}


def fold(value):
    """Compare names the way a person reads them: ignoring case and accents."""
    plain = unicodedata.normalize("NFKD", value)
    return "".join(character for character in plain if not unicodedata.combining(character)).casefold().strip()


def matches(item, query, folder_name=""):
    """Every word must appear somewhere useful, in any order."""
    haystack = fold(" ".join([item["title"], item.get("artist") or "", folder_name, *item["tags"]]))
    return all(word in haystack for word in fold(query).split())


def migrate(db):
    """Additive only, so the previous release can still run against this database."""
    db.execute("""CREATE TABLE IF NOT EXISTS folders (
      id TEXT PRIMARY KEY, parent_id TEXT REFERENCES folders(id), name TEXT NOT NULL, name_key TEXT NOT NULL, created_at TEXT NOT NULL)""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS folder_siblings ON folders(ifnull(parent_id,''),name_key)")
    for table, columns in {"entries": ("folder_id", "artist"), "draft_metadata": ("folder", "artist", "outcome")}.items():
        existing = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        for column in columns:
            if column not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")


def folders(db):
    return [dict(row) for row in db.execute("""SELECT f.id,f.name,f.parent_id,f.created_at,count(e.id) AS count FROM folders f
      LEFT JOIN entries e ON e.folder_id=f.id AND e.archived=0 GROUP BY f.id ORDER BY f.name_key""")]


def folder_name(value):
    if not isinstance(value, str):
        invalid("Give the folder a name.")
    value = " ".join(value.split())
    if not value or len(value) > 80:
        invalid("Folder names need 1 to 80 characters.")
    return value


def folder_paths(items):
    """Each folder's names from the top level down, by ID."""
    known, paths = {item["id"]: item for item in items}, {}
    for item in items:
        names, current = [], item
        while current:
            names.insert(0, current["name"])
            current = known.get(current["parent_id"])
        paths[item["id"]] = names
    return paths


def folder_reference(value):
    """A folder is named by itself, or by its path from the top level as a list."""
    if isinstance(value, list):
        if not 1 <= len(value) <= 20:
            invalid("The folder path is invalid.")
        return [folder_name(item) for item in value]
    return folder_name(value)


def sibling(db, name, parent_id):
    row = db.execute("SELECT id FROM folders WHERE name_key=? AND parent_id IS ?", (fold(name), parent_id)).fetchone()
    return row[0] if row else None


def ensure_folder(db, name, parent_id, timestamp, folder_id):
    """Return (id, created). Asking for a folder that exists is not an error."""
    name = folder_name(name)
    existing = sibling(db, name, parent_id)
    if existing:
        return existing, False
    if db.execute("SELECT count(*) FROM folders").fetchone()[0] >= MAX_FOLDERS:
        invalid("Remove an unused folder before adding another.")
    db.execute("INSERT INTO folders(id,parent_id,name,name_key,created_at) VALUES(?,?,?,?,?)", (folder_id, parent_id, name, fold(name), timestamp))
    return folder_id, True


def find_or_create(db, reference, timestamp, identifier):
    """Resolve a name or path to (id, created IDs). A bare name finds that folder at any depth."""
    if isinstance(reference, str):
        row = db.execute("SELECT id FROM folders WHERE name_key=? ORDER BY parent_id IS NOT NULL,created_at,id LIMIT 1", (fold(reference),)).fetchone()
        if row:
            return row[0], []
        reference = [reference]
    parent, created = None, []
    for name in reference:
        parent, new = ensure_folder(db, name, parent, timestamp, identifier())
        if new:
            created.append(parent)
    return parent, created


def _folder(db, folder_id):
    row = db.execute("SELECT * FROM folders WHERE id=?", (folder_id,)).fetchone()
    if row is None:
        raise MusicError(404, "folder_missing", "That folder no longer exists.")
    return row


class Organizer:
    """Applies one batch inside the caller's transaction, collecting its inverse."""

    def __init__(self, db, *, timestamp, identifier, clean_text, clean_tags, remember_tags):
        self.db, self.timestamp, self.identifier = db, timestamp, identifier
        self.clean_text, self.clean_tags, self.remember_tags = clean_text, clean_tags, remember_tags
        self.undo, self.changed = [], set()

    def run(self, actions):
        if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_ACTIONS:
            invalid("Send between 1 and 5000 library changes.")
        for action in actions:
            if not isinstance(action, dict) or not isinstance(action.get("type"), str) or action["type"] not in SHAPES:
                invalid("That library change is not supported.")
            allowed, required = SHAPES[action["type"]]
            given = set(action) - {"type"}
            if given - allowed or required - given:
                invalid("A library change is incomplete or has an unknown field.")
            getattr(self, "_" + action["type"])(action)
        return {"undo": self.undo[::-1], "changed": sorted(self.changed)}

    def _create_folder(self, action):
        folder_id, parent_id = action.get("folder_id"), action.get("parent_id")
        if folder_id is not None and (not isinstance(folder_id, str) or not re.fullmatch(r"[a-f0-9]{32}", folder_id)):
            invalid("The folder is invalid.")
        if parent_id is not None:
            _folder(self.db, parent_id)
        folder_id, created = ensure_folder(self.db, action["name"], parent_id, self.timestamp, folder_id or self.identifier())
        if created:
            self.undo.append({"type": "delete_folder", "folder_id": folder_id})

    def _place_folder(self, row, name, parent_id):
        """Rename and/or move one folder, refusing a name its new siblings already use."""
        other = sibling(self.db, name, parent_id)
        if other and other != row["id"]:
            raise MusicError(409, "folder_exists", f"There is already a folder called {name} there.")
        self.db.execute("UPDATE folders SET name=?,name_key=?,parent_id=? WHERE id=?", (name, fold(name), parent_id, row["id"]))

    def _rename_folder(self, action):
        row, name = _folder(self.db, action["folder_id"]), folder_name(action["name"])
        if name != row["name"]:
            self._place_folder(row, name, row["parent_id"])
            self.undo.append({"type": "rename_folder", "folder_id": row["id"], "name": row["name"]})

    def _move_folder(self, action):
        row, parent_id = _folder(self.db, action["folder_id"]), action["parent_id"]
        ancestor = parent_id
        while ancestor is not None:
            if ancestor == row["id"]:
                invalid("A folder cannot go inside itself.")
            ancestor = _folder(self.db, ancestor)["parent_id"]
        if parent_id != row["parent_id"]:
            self._place_folder(row, row["name"], parent_id)
            self.undo.append({"type": "move_folder", "folder_id": row["id"], "parent_id": row["parent_id"]})

    def _delete_folder(self, action):
        """Only the folder goes; what it held moves up one level."""
        row = _folder(self.db, action["folder_id"])
        inside = [item[0] for item in self.db.execute("SELECT id FROM entries WHERE folder_id=? ORDER BY id", (row["id"],))]
        self.db.execute("UPDATE entries SET folder_id=? WHERE folder_id=?", (row["parent_id"], row["id"]))
        self.changed.update(inside)
        # Undo runs in reverse, so the folder is recreated before it is refilled.
        for start in range(0, len(inside), MAX_ENTRIES):
            self.undo.append({"type": "update_entries", "entry_ids": inside[start:start + MAX_ENTRIES], "folder_id": row["id"]})
        for child in self.db.execute("SELECT * FROM folders WHERE parent_id=? ORDER BY name_key", (row["id"],)).fetchall():
            name, number = child["name"], 2
            while sibling(self.db, name, row["parent_id"]) or sibling(self.db, name, row["id"]) not in {None, child["id"]}:
                name, number = f"{child['name'][:74]} {number}", number + 1
            if name != child["name"]:
                self._rename_folder({"folder_id": child["id"], "name": name})
            self.db.execute("UPDATE folders SET parent_id=? WHERE id=?", (row["parent_id"], child["id"]))
            self.undo.append({"type": "move_folder", "folder_id": child["id"], "parent_id": row["id"]})
        self.db.execute("DELETE FROM folders WHERE id=?", (row["id"],))
        self.undo.append({"type": "create_folder", "name": row["name"], "folder_id": row["id"], "parent_id": row["parent_id"]})

    def _update_entries(self, action):
        ids = action["entry_ids"]
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_ENTRIES or any(not isinstance(item, str) for item in ids):
            invalid("Choose at least one sheet.")
        if len(action) < 3:
            invalid("Choose what to change.")
        if "folder" in action and "folder_id" in action:
            invalid("Name the folder or give its ID, not both.")
        if "tags" in action and ("add_tags" in action or "remove_tags" in action):
            invalid("Replace the tags or adjust them, not both.")
        ids = list(dict.fromkeys(ids))
        if "title" in action and len(ids) > 1:
            invalid("Rename one sheet at a time.")
        values = {}
        if "title" in action:
            values["title"] = self.clean_text(action["title"])
        if "artist" in action:
            values["artist"] = self.clean_text(action["artist"], 120, empty=True) if action["artist"] is not None else ""
        for flag in ("favorite", "archived"):
            if flag in action:
                if type(action[flag]) is not bool:
                    invalid("The library toggle is invalid.")
                values[flag] = int(action[flag])
        if action.get("folder") is not None:
            values["folder_id"], created = find_or_create(self.db, folder_reference(action["folder"]), self.timestamp, self.identifier)
            self.undo.extend({"type": "delete_folder", "folder_id": item} for item in created)
        elif "folder" in action or "folder_id" in action:
            target = action.get("folder_id")
            values["folder_id"] = _folder(self.db, target)["id"] if target is not None else None
        added = self.clean_tags(action.get("add_tags", []))
        removed = {tag.casefold() for tag in self.clean_tags(action.get("remove_tags", []))}
        replaced = self.clean_tags(action["tags"]) if "tags" in action else None
        reversals = {}
        for entry_id in ids:
            row = self.db.execute("SELECT * FROM entries WHERE id=?", (entry_id,)).fetchone()
            if row is None:
                raise MusicError(404, "not_found", "One of those sheets is no longer in the library.")
            desired, before = dict(values), json.loads(row["tags"])
            tags = replaced if replaced is not None else self.clean_tags([tag for tag in before if tag.casefold() not in removed] + added)
            if tags != before:
                desired["tags"] = json.dumps(tags, ensure_ascii=False, separators=(",", ":"))
                self.remember_tags(self.db, tags)
            previous = {}
            for field, value in desired.items():
                current = (row[field] or "") if field == "artist" else row[field]
                if current != value:
                    previous[field] = before if field == "tags" else bool(current) if field in {"favorite", "archived"} else current
            if not previous:
                continue
            # Organizing is not editing: "recently edited" order stays put.
            self.db.execute("UPDATE entries SET " + ",".join(f"{field}=?" for field in previous) + " WHERE id=?",
                            (*(desired[field] for field in previous), entry_id))
            self.changed.add(entry_id)
            reversals.setdefault(json.dumps(previous, sort_keys=True), []).append(entry_id)
        for previous, entry_ids in reversals.items():
            self.undo.append({"type": "update_entries", "entry_ids": entry_ids, **json.loads(previous)})
