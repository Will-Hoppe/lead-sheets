"""The lead-sheets command."""
import argparse
import json
import logging
import subprocess
import sys
import time
import urllib.request
import webbrowser

from . import assistant, config, launch, updates
from .accounts import Accounts

INSTALL = {"claude": "curl -fsSL https://claude.ai/install.sh | bash", "codex": "curl -fsSL https://chatgpt.com/codex/install.sh | sh"}


def address():
    return f"http://localhost:{config.Settings().get('port', config.PORT)}"


def answering():
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(address() + "/api/session", timeout=3) as response:
            return "version" in json.load(response)
    except (OSError, ValueError):
        return False


def show(link):
    print(f"\n  Open this on this computer:  {link}\n")
    webbrowser.open(link)


def open_app(new_password=False):
    accounts = Accounts(config.HOME / "account.json")
    for _ in range(60):
        if answering():
            break
        time.sleep(1)
    else:
        raise SystemExit("The app is not running. Start it with: lead-sheets serve")
    show(address() if accounts.exists() and not new_password else f"{address()}/#setup={accounts.setup_code()}")


def connect(kind):
    """Install and sign in to the owner's own AI program."""
    label = assistant.NAMES[kind]
    if not assistant.find(kind):
        print(f"Installing the {label} program from its maker…")
        subprocess.run(["/bin/sh", "-c", INSTALL[kind]], check=True)
    if not assistant.find(kind):
        raise SystemExit(f"{label} did not install. Open a new Terminal window and run this again.")
    if not assistant.signed_in(kind):
        print(f"Sign in to {label} in the browser window that opens.")
        subprocess.run([assistant.find(kind), *(["auth", "login"] if kind == "claude" else ["login"])], env=assistant.environment())
    if not assistant.signed_in(kind):
        raise SystemExit(f"{label} is not signed in yet. Run this again when you are ready: lead-sheets connect {kind}")
    config.Settings().set(assistant=kind)
    print(f"{label} is connected. You can now ask for edits inside the app.")


def main():
    if sys.argv[1:2] == ["songs"]:                      # everything after it belongs to that tool
        from .songs_setup import run
        raise SystemExit(run(sys.argv[2:]))
    parser = argparse.ArgumentParser(prog="lead-sheets", description="Your own sheet-music app.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    commands.add_parser("open", help="open the app in your browser")
    commands.add_parser("reset-password", help="choose a new password; your songs stay")
    commands.add_parser("connect", help="connect your own Claude or ChatGPT plan").add_argument("which", choices=["claude", "chatgpt", "codex"])
    commands.add_parser("add-songs-setup", help="install the tool that makes lead sheets from recordings (Apple silicon Macs)")
    commands.add_parser("update", help="install the newest version")
    commands.add_parser("backup", help="copy all your songs to a dated folder")
    commands.add_parser("status", help="show version and what is connected")
    commands.add_parser("uninstall", help="stop the app and starting with the computer; your songs stay")
    commands.add_parser("run")
    install = commands.add_parser("finish-install")
    install.add_argument("--no-autostart", action="store_true")
    given = parser.parse_args()
    settings = config.Settings()

    if given.command == "run":
        logging.basicConfig(level=logging.WARNING)
        from .server import run
        from .songs_setup import teach
        teach()
        raise SystemExit(run(settings.get("port", config.PORT)))
    if given.command == "finish-install":
        launch.stop_starting()                          # an earlier copy would otherwise hold the port
        if not settings.get("port"):
            settings.set(port=launch.free_port())
        started = not given.no_autostart and launch.start_with_computer()
        print("Lead Sheets is installed" + (" and starts with your computer." if started else ". Start it with: lead-sheets serve"))
    elif given.command == "open":
        open_app()
    elif given.command == "reset-password":
        open_app(new_password=True)
    elif given.command == "connect":
        connect("codex" if given.which == "chatgpt" else given.which)
    elif given.command == "add-songs-setup":
        from .songs_setup import set_up
        set_up()
    elif given.command == "update":
        version = updates.download_and_prepare()
        if updates.order(version) <= updates.order(config.version()):
            return print(f"You already have the newest version ({config.version()}).")
        print(f"Backed up your songs to {updates.back_up()}")
        updates.switch(version)
        launch.restart()
        print(f"Updated to {version}.")
    elif given.command == "backup":
        print(updates.back_up())
    elif given.command == "uninstall":
        launch.stop_starting()
        print(f"Stopped. Your songs are still in {config.DATA}. Delete {config.HOME} to remove everything.")
    else:
        print(json.dumps({"version": config.version(), "running": answering(), "address": address(), "assistant": assistant.Assistant(settings).status(),
                          "shared_folder": settings.get("shared_folder"), "songs": str(config.DATA)}, indent=2))


if __name__ == "__main__":
    sys.exit(main())
