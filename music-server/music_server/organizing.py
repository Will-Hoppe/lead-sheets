"""Turns a spoken organizing request into checked library changes."""

from .errors import MusicError
from .library import fold, folder_paths
from .store import identifier

NULLABLE_TEXT = {"type": ["string", "null"]}
FOLDER_PATH = {"type": ["array", "null"], "items": {"type": "string"}}
RESULT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["summary", "blocked_reason", "actions"],
    "properties": {
        "summary": {"type": "string"}, "blocked_reason": NULLABLE_TEXT,
        "actions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["type", "folder", "into", "name", "songs", "title", "artist", "add_tags", "remove_tags", "favorite"],
            "properties": {
                "type": {"type": "string", "enum": ["create_folder", "rename_folder", "move_folder", "delete_folder", "move", "update", "delete", "restore"]},
                "folder": FOLDER_PATH, "into": FOLDER_PATH, "name": NULLABLE_TEXT,
                "songs": {"type": "array", "items": {"type": "integer"}},
                "title": NULLABLE_TEXT, "artist": NULLABLE_TEXT,
                "add_tags": {"type": "array", "items": {"type": "string"}},
                "remove_tags": {"type": "array", "items": {"type": "string"}},
                "favorite": {"type": ["boolean", "null"]},
            },
        }},
    },
}

INSTRUCTIONS = """You organize the owner's private sheet-music library in BERT.ram.
Return the changes to make. The app applies them immediately and offers Undo, so do
what was asked without seeking confirmation. No tools, commands or network are needed.

Songs are referred to by their integer "n" from the library below. "selected" songs and
"open_folder" show what the owner is looking at: "these", "this folder" and "here" mean those.
Each song lives in at most one folder. Folders can hold folders. Tags and favorites are
independent of folders.

A folder is always written as its path: the list of names from the top level down, such as
["Rock", "Radiohead"]. Paths follow your own earlier actions in the same reply.

Actions (set unused fields to null, or [] for lists):
- create_folder: folder, the full path. Missing levels are created; an existing folder is reused.
- rename_folder: folder (its current path) and name (only the new last name).
- move_folder: folder, and into (the path that should hold it, or [] for the top level).
- delete_folder: folder. What it holds is kept and moves up one level.
- move: songs and folder (created if missing), or folder null to take songs out of folders.
- update: songs with any of title (one song only), artist, add_tags, remove_tags, favorite.
- delete: songs. Only when the owner explicitly asks to delete or remove songs from the library.
- restore: songs marked deleted.

When the owner names a folder without saying where it is, use the existing folder of that name
wherever it is; create a new one inside the open folder only if they say "here" or "in this folder",
otherwise at the top level. Reuse existing folder names, artists and tags with their exact spelling. Fill artist only when
the owner says it or you are confident who recorded or wrote that specific title; otherwise
leave it alone. When sorting a whole library, prefer a few useful folders over many small ones,
and leave a song where it is if you cannot place it. Change nothing beyond the request.

This request cannot create, transcribe or edit music. If part of the request needs that, do the
organizing part and say plainly in the summary what was not done. If nothing can be done, return
no actions and give the reason in blocked_reason; otherwise blocked_reason is null.
The summary is one short past-tense sentence for a notification, such as
"Moved 4 songs to Radiohead".
"""


def context(store, request):
    folders = store.folders()
    names = folder_paths(folders)
    songs, selected = [], set(request.get("selection", []))
    for item in store.list_entries(sort="title") + store.list_entries(sort="title", archived=True):
        songs.append({"n": len(songs) + 1, "id": item["id"], "title": item["title"], "artist": item["artist"],
                      "folder": names.get(item["folder_id"]), "tags": item["tags"], "favorite": item["favorite"],
                      "selected": item["id"] in selected, "deleted": item["archived"],
                      "added": item["created_at"][:10], "edited": item["updated_at"][:10]})
    return {"folders": [{"id": item["id"], "parent_id": item["parent_id"], "path": names[item["id"]], "songs": item["count"]} for item in folders],
            "open_folder": names.get(request.get("folder_id")), "tags": store.tag_pool(), "songs": songs}


def _unusable():
    raise MusicError(502, "invalid_generation", "That request could not be turned into library changes. Nothing was changed; please try rewording it.")


def resolve(result, library):
    """Map the agent's names and numbers onto real items; anything unknown stops the batch."""
    if not isinstance(result, dict) or not isinstance(result.get("actions"), list):
        _unusable()
    if result.get("blocked_reason") and not result["actions"]:
        raise MusicError(400, "not_organized", str(result["blocked_reason"])[:1900])
    ids = {song["n"]: song["id"] for song in library["songs"]}
    # Follow the folders as they change, so later paths can refer to earlier actions.
    tree = {item["id"]: (item["path"][-1], item["parent_id"]) for item in library["folders"]}
    actions = []

    def locate(path, create=False):
        if not isinstance(path, list) or not path or any(not isinstance(name, str) or not name.strip() for name in path):
            _unusable()
        parent = None
        for name in path:
            found = next((key for key, (known, above) in tree.items() if above == parent and fold(known) == fold(name)), None)
            if found is None:
                if not create:
                    _unusable()
                found = identifier()
                actions.append({"type": "create_folder", "name": name, "folder_id": found, "parent_id": parent})
                tree[found] = (name, parent)
            parent = found
        return parent

    for item in result["actions"]:
        if not isinstance(item, dict):
            _unusable()
        kind, numbers = item.get("type"), item.get("songs") or []
        if kind == "create_folder":
            locate(item.get("folder"), create=True)
        elif kind == "rename_folder":
            folder_id, name = locate(item.get("folder")), item.get("name")
            if not isinstance(name, str):
                _unusable()
            actions.append({"type": kind, "folder_id": folder_id, "name": name})
            tree[folder_id] = (name, tree[folder_id][1])
        elif kind == "move_folder":
            folder_id = locate(item.get("folder"))
            parent = locate(item["into"], create=True) if item.get("into") else None
            actions.append({"type": kind, "folder_id": folder_id, "parent_id": parent})
            tree[folder_id] = (tree[folder_id][0], parent)
        elif kind == "delete_folder":
            folder_id = locate(item.get("folder"))
            actions.append({"type": kind, "folder_id": folder_id})
            _, above = tree.pop(folder_id)
            tree.update({key: (name, above) for key, (name, parent) in tree.items() if parent == folder_id})
        elif kind in {"move", "update", "delete", "restore"}:
            if not numbers or any(type(number) is not int or number not in ids for number in numbers):
                _unusable()
            change = {"type": "update_entries", "entry_ids": [ids[number] for number in numbers]}
            if kind == "move":
                change["folder_id"] = locate(item["folder"], create=True) if item.get("folder") else None
            elif kind == "update":
                change.update({field: item[field] for field in ("title", "artist", "favorite") if item.get(field) is not None})
                change.update({field: item[field] for field in ("add_tags", "remove_tags") if item.get(field)})
                if len(change) < 3:
                    continue
            else:
                change["archived"] = kind == "delete"
            actions.append(change)
        else:
            _unusable()
    summary = str(result.get("summary") or "").strip()[:2000]
    return summary or ("Library updated" if actions else "Nothing needed to change"), actions
