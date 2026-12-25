"""Uses the owner's own Claude or ChatGPT plan, through the program they signed in to."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time

from music_server.errors import MusicError
from music_server.worker import RESULT_SCHEMA, MusicWorker

NAMES = {"claude": "Claude", "codex": "ChatGPT"}
MAX_RESULT = 3 * 1024 * 1024
FAILED = "{} could not finish this. Your saved music is unchanged; please try again."


def search_path():
    """Programs started at sign-in get a bare PATH, so add the usual homes of these tools."""
    home = Path.home()
    extra = [home / ".local/bin", home / ".claude/local", home / ".codex/bin", home / ".npm-global/bin", home / "bin",
             Path("/opt/homebrew/bin"), Path("/usr/local/bin"), *sorted((home / ".nvm/versions/node").glob("*/bin"), reverse=True)]
    return os.pathsep.join([*map(str, extra), os.environ.get("PATH", os.defpath)])


def environment():
    # Settings of a surrounding agent session must not leak into the owner's own runs.
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_CODE_", "CLAUDECODE", "LEAD_SHEETS_", "PYTHON"))}
    return {**kept, "PATH": search_path()}


def find(kind):
    return shutil.which(kind, path=search_path())


def signed_in(kind):
    program = find(kind)
    if not program:
        return False
    command = [program, "auth", "status"] if kind == "claude" else [program, "login", "status"]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20, env=environment())
    except (OSError, subprocess.TimeoutExpired):
        return False
    if kind == "claude":
        try:
            return bool(json.loads(result.stdout).get("loggedIn"))
        except (ValueError, AttributeError):
            return False
    return result.returncode == 0


class Assistant:
    def __init__(self, settings):
        self.settings = settings
        self.checked, self.state, self.lock = 0.0, {}, threading.Lock()

    def status(self, fresh=False):
        with self.lock:
            if fresh or time.monotonic() - self.checked > 60 or not self.state:
                self.state = {kind: "ready" if signed_in(kind) else "signed-out" if find(kind) else "missing" for kind in NAMES}
                self.checked = time.monotonic()
            state = dict(self.state)
        return self._describe(state)

    def last_known(self):
        """Without asking the programs again, which can take seconds."""
        return self._describe({**dict.fromkeys(NAMES, "missing"), **self.state})

    def _describe(self, state):
        choice = self.settings.get("assistant")
        if choice not in (*NAMES, "off"):
            choice = next((kind for kind in NAMES if state[kind] == "ready"), None)
        return {"choice": choice, "programs": state, "ready": state.get(choice) == "ready"}

    def run(self, prompt, images, directory, schema=RESULT_SCHEMA, *, web=False, started=lambda stop: None):
        """`web` lets it look things up online, and nothing else. `started` is given a way to stop it."""
        status = self.status()
        kind = status["choice"]
        if not status["ready"]:
            raise MusicError(503, "assistant_missing", "Connect Claude or ChatGPT in Settings first.")
        directory = Path(directory)
        if kind == "codex":
            runner = MusicWorker.__new__(MusicWorker)       # the same careful Codex command the original app uses
            runner.executable, runner.model, runner.process = find("codex"), None, None
            started(lambda: runner.process and runner.process.poll() is None and runner.process.terminate())
            return runner._run_codex(prompt, images, directory, schema, ('web_search="live"', 'model_reasoning_effort="high"') if web else ('web_search="disabled"',))
        return self._claude(prompt, images, directory, schema, web, started)

    def _claude(self, prompt, images, directory, schema, web=False, started=lambda stop: None):
        if images:
            prompt += "\n\nBefore answering, use the Read tool to look at every page image in the current folder: " + ", ".join(i.name for i in images)
        command = [find("claude"), "-p", "--safe-mode", "--restricted", "--strict-mcp-config", "--no-session-persistence",
                   "--tools", "Read" if images else "WebSearch,WebFetch" if web else "", *(["--allowedTools", "WebSearch,WebFetch"] if web else []), "--output-format", "json", "--json-schema", json.dumps(schema)]
        try:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=directory, env=environment()) as process:
                started(process.terminate)
                try:
                    output, errors = process.communicate(prompt.encode(), timeout=900)
                except BaseException:
                    process.kill()
                    raise
        except OSError as error:
            raise MusicError(502, "assistant_failed", FAILED.format("Claude")) from error
        (directory / "assistant.log").write_bytes(errors[-20000:])
        if b"unknown option" in errors:
            raise MusicError(502, "assistant_old", "Your copy of Claude Code is too old. Run “claude update” on your computer, then try again.")
        try:
            if len(output) > MAX_RESULT:
                raise ValueError
            answer = json.loads(output)
        except ValueError:
            raise MusicError(502, "assistant_failed", FAILED.format("Claude")) from None
        if answer.get("is_error") or not isinstance(answer.get("structured_output"), dict):
            self.checked = 0.0                              # it may have been signed out; look again
            reason = str(answer.get("result") or "")[:300]
            raise MusicError(502, "assistant_failed", f"Claude could not finish this ({reason})." if reason else FAILED.format("Claude"))
        return answer["structured_output"]
