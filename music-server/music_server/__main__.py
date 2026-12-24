import argparse
import logging
import os
from pathlib import Path

from .http import MusicAPI, create_http_server
from .store import MusicStore
from .worker import MusicWorker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8796)
    parser.add_argument("--data", type=Path, default=Path(os.environ.get("MUSIC_DATA_DIR", ".state")))
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    token = os.environ.get("MUSIC_API_TOKEN", "")
    store = MusicStore(arguments.data)
    executable = os.environ.get("MUSIC_CODEX_BIN")
    server = create_http_server(("127.0.0.1", arguments.port), MusicAPI(store, can_generate=bool(executable)), token)
    worker = MusicWorker(store, executable=executable, model=os.environ.get("MUSIC_CODEX_MODEL", "gpt-6.1-sol")) if executable else None
    if worker:
        worker.start()
    logging.info("Music service listening on loopback port %s", arguments.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if worker:
            worker.stop()
        server.server_close()


if __name__ == "__main__":
    main()
