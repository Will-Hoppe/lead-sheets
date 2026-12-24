"""Where this copy keeps its things, and its small settings file."""
import json
import os
from pathlib import Path
import secrets
import tempfile

HOME = Path(os.environ.get("LEAD_SHEETS_HOME", Path.home() / ".lead-sheets"))
DATA, BACKUPS, RELEASES = HOME / "data", HOME / "backups", HOME / "releases"
ROOT = Path(__file__).resolve().parents[2]          # the release this code belongs to
PORT = 8787


def version():
    return json.loads((ROOT / "version.json").read_text())["version"]


def write_private(path, value):
    """Replace a small file in one step, readable only by its owner."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".writing-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


class Settings:
    """Read fresh each time: the command line and the running app share this file."""

    def __init__(self, path=None):
        self.path = path or HOME / "settings.json"

    def all(self):
        return read_json(self.path, {})

    def get(self, name, default=None):
        return self.all().get(name, default)

    def set(self, **values):
        current = {k: v for k, v in {**self.all(), **values}.items() if v is not None}
        write_private(self.path, json.dumps(current, indent=2, ensure_ascii=False))
        return current

    def secret(self, name):
        value = self.get(name)
        if not value:
            value = secrets.token_urlsafe(32)
            self.set(**{name: value})
        return value
