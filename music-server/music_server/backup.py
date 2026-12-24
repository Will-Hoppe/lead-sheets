"""Consistent snapshot command for private off-server archival and restore checks."""
import argparse
import json
from pathlib import Path
import sqlite3

from .store import MusicStore, file_digest


def verify(directory: Path):
    database = directory / "music.sqlite3"
    if not database.is_file() or database.is_symlink():
        raise ValueError("A music snapshot must contain its SQLite database")
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("The snapshot database failed its integrity check")
        if connection.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("The snapshot contains broken relationships")
        assets = connection.execute("SELECT id,size FROM assets").fetchall()
        counts = {name: connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                  for name in ("entries", "revisions", "drafts", "assets")}
    for digest, size in assets:
        path = directory / "blobs" / digest
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size or file_digest(path) != digest:
            raise ValueError("A snapshot document failed its integrity check")
    return counts


def main():
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="action", required=True)
    snapshot = subcommands.add_parser("snapshot")
    snapshot.add_argument("--data", type=Path, required=True)
    snapshot.add_argument("--output", type=Path, required=True)
    check = subcommands.add_parser("verify")
    check.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.action == "snapshot":
        MusicStore(args.data).backup(args.output)
        directory = args.output
    else:
        directory = args.directory
    print(json.dumps({"verified": True, "counts": verify(directory)}))


if __name__ == "__main__":
    main()
