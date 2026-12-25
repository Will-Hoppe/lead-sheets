"""songs: from a song's name to a saved lead sheet in the sheet-music app.

  songs add --folder "Radiohead" --artist "Radiohead" "Reckoner" "Nude"
  songs show radiohead-reckoner        what was made, and what to double-check
  songs save radiohead-reckoner        save after editing its song.abc (or retry a failed save)
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from . import abc, arrange, check, combine, engrave, find, tools
from .library import APP, Library

JOBS = tools.HOME / "songs"


def say(text):
    print(text, flush=True)


class Job:
    """One song's folder. Every finished step is kept, so a rerun picks up where it stopped."""

    def __init__(self, name):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,120}", name):
            raise ValueError(f"No song called {name!r}; `songs list` shows them")
        self.name, self.folder = name, JOBS / name
        path = self.folder / "job.json"
        self.state = json.loads(path.read_text()) if path.is_file() else {}

    @classmethod
    def named(cls, title, artist):
        return cls("-".join(find.plain(f"{artist} {title}").split())[:100] or "song")

    @classmethod
    def all(cls):
        return [cls(p.parent.name) for p in sorted(JOBS.glob("*/job.json"))]

    def remember(self, **changes):
        self.state.update(changes)
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = self.folder / "job.json.tmp"
        temporary.write_text(json.dumps({k: v for k, v in self.state.items() if v is not None}, indent=2, ensure_ascii=False))
        temporary.replace(self.folder / "job.json")

    def path(self, name):
        return self.folder / name


KEYS = ["C", "Db", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
MINOR_KEYS = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "G#", "A", "Bb", "B"]


def transpose(score, instrumental, semitones):
    from .model import NATURAL, Pitch, chord_parts, parse_key

    def move(pitch):
        octave, pc = divmod(pitch.midi + semitones, 12)
        name = KEYS[pc]
        return Pitch(name[0], name.count("#") - name.count("b"), octave - 1)

    for event in score.staves[0] + instrumental:
        event.pitches = tuple(move(p) for p in event.pitches)
    for bar in score.bars:
        tonic, minor, _ = parse_key(bar.key)
        pc = (NATURAL[tonic[0]] + tonic.count("#") - tonic[1:].count("b") + semitones) % 12
        bar.key = (MINOR_KEYS if minor else KEYS)[pc] + ("m" if minor else "")
    moved = []
    for at, label in score.chords:
        parts = chord_parts(label)
        if parts:
            root, quality, bass = parts
            label = KEYS[(root + semitones) % 12] + quality + ("/" + KEYS[(bass + semitones) % 12] if bass is not None else "")
        moved.append((at, label))
    score.chords = moved


def raise_semitone(wav, target):
    """The same song a semitone up: a fresh hearing for the model, undone afterwards."""
    ffmpeg = tools.checked(tools.AUDIO / "ffmpeg", tools.lock()["audio_tools"]["ffmpeg"]["binary_sha256"])
    subprocess.run([str(ffmpeg), "-nostdin", "-loglevel", "error", "-y", "-i", str(wav), "-af",
                    f"asetrate={round(tools.RATE * 2 ** (1 / 12))},aresample={tools.RATE}", "-c:a", "pcm_s16le", str(target)],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    if tools.seconds_of(target) < tools.seconds_of(wav) * .9:
        raise RuntimeError("Could not prepare the second hearing")


def hear(job, options):
    """Recording -> two transcriptions kept on disk. The audio is deleted either way."""
    state = job.state
    if job.path("transcription.abc").is_file() and state.get("source") and not options.again:
        return
    with tempfile.TemporaryDirectory(prefix="bert-music-audio-") as scratch:
        scratch = Path(scratch)
        if options.audio:
            wav = scratch / "song.wav"
            source = {"file": Path(options.audio).name, "seconds": round(tools.to_wav(Path(options.audio).expanduser().resolve(), wav), 1)}
        else:
            if options.url:
                choices = [{"url": options.url, "why": ["the link you gave"]}]
            else:
                choices = find.find_recordings(state["title"], state["artist"], state.get("official_seconds"))
                if not choices:
                    raise RuntimeError("No recording of this version was found on YouTube; pass --url or --audio")
            wav = None
            for choice in choices[:4]:
                try:
                    say(f"  recording: {choice.get('title') or choice['url']} ({', '.join(choice['why'])})")
                    wav, source = tools.download_audio(choice["url"], scratch)
                    source["why"] = choice["why"]
                    break
                except Exception as error:
                    say(f"  that one failed ({error}); trying the next")
            if wav is None:
                raise RuntimeError("None of the matching recordings could be downloaded")
        say(f"  listening ({source['seconds']:.0f}s of music)")
        text, run = tools.transcribe(wav, job.folder, say)
        source["runtime"] = run
        job.path("second.abc").unlink(missing_ok=True)
        if not options.quick:
            say("  listening again to double-check")
            try:
                raise_semitone(wav, scratch / "second.wav")
                again, _ = tools.transcribe(scratch / "second.wav", scratch / "second")
                job.path("second.abc").write_text(again)
            except Exception as error:
                say(f"  the double-check did not run ({error})")
    job.remember(source=source)


def write_up(job):
    """Transcriptions -> lead sheet (song.abc), full-length copy and a review report."""
    state = job.state
    options = state.get("options", {})
    score, instrumental, issues = abc.read_transcription(job.path("transcription.abc").read_text())
    facts = None
    if job.path("second.abc").is_file():
        second, more, _ = abc.read_transcription(job.path("second.abc").read_text())
        transpose(second, more, -1)
        if second.bpm:
            second.bpm = round(second.bpm / 2 ** (1 / 12))
        score, instrumental, facts = combine.combine((score, instrumental), (second, more))
    score.title, score.artist = state["title"], state["artist"]
    score, unfolded, report = arrange.arrange(score, instrumental, **options)
    report["issues"] = issues + report["issues"]
    if facts:
        report["second_hearing"] = facts
    job.path("full-length.abc").write_text(abc.write_score(unfolded))
    job.path("song.abc").write_text(abc.write_score(score))
    job.remember(report=report)


def build(job):
    """song.abc -> checked MEI. This is also what runs after a hand or AI edit."""
    score = abc.read_score(job.path("song.abc").read_text())
    score.title, score.artist = score.title or job.state["title"], score.artist or job.state["artist"]
    mei = engrave.to_mei(score)
    details = check.check_engraving(mei, score)
    job.path("song.mei").write_text(mei)
    job.remember(engraving=details, title=score.title, artist=score.artist)
    return mei


def upload(job, library, note=None):
    mei = job.path("song.mei").read_text()
    state = job.state
    source = state.get("source", {})
    origin = source.get("url") or source.get("file") or "supplied notation"
    summary = note or (f"New version of {state['title']}" if state.get("saved") else f"Transcribed from {origin}")
    if state.get("draft_id") and state.get("draft_mei") == _digest(mei):
        try:                                               # an earlier run stopped between sending and saving
            return library.finish(state["draft_id"], mei, job.remember)
        except Exception:
            pass
    if not state.get("entry_id"):
        existing = library.find(state["title"], state["artist"])
        if existing and not state.get("overwrite_edits"):
            refuse_copy(job, existing)
        if existing:
            job.remember(entry_id=existing["id"])
    job.remember(draft_mei=_digest(mei))
    entry = library.save(job.state, mei, summary, job.remember)
    job.remember(filed=library.folders or not state.get("folder"), overwrite_edits=None, error=None)
    return entry


def avoid_copy(job):
    try:
        with Library() as library:
            existing = library.find(job.state["title"], job.state["artist"])
    except Exception:
        return                                             # saving will say what is wrong
    if existing:
        refuse_copy(job, existing)


def refuse_copy(job, existing):
    job.remember(exists=existing["id"])
    raise RuntimeError(f"{existing['title']} is already in the library; add --replace to save this as its new version")


def _digest(text):
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()


def link(state):
    return APP if state.get("entry_id") else ""


def describe(job):
    state, report = job.state, job.state.get("report", {})
    line = f"{state['title']} — {state['artist']}: "
    if state.get("error"):
        return line + "NOT SAVED: " + state["error"]
    if not state.get("saved"):
        return line + ("made, not saved yet" if job.path("song.mei").is_file() else "not finished; run the same `songs add` again to carry on")
    second = report.get("second_hearing")
    agree = f", two hearings agree on {second['chords_agree']:.0%} of chords and {second['melody_agrees']:.0%} of melody" if second else ""
    folder = state.get("folder")
    where = f" in {folder if isinstance(folder, str) else ' > '.join(folder)}" if state.get("folder") and state.get("filed") else ""
    facts = f" {report['key']} {report['meter']}, {report['bars']} bars{agree}" if report else ""
    return line + f"saved{where}.{facts}"


def file_waiting(library):
    """File songs that were saved before the app had folders."""
    if not library.folders:
        return
    waiting = [j for j in Job.all() if j.state.get("saved") and j.state.get("folder") and not j.state.get("filed")]
    known = {e["id"]: e for e in library.entries()} if waiting else {}
    move = [j for j in waiting if j.state["entry_id"] in known and not known[j.state["entry_id"]].get("folder_id")]
    if move:
        library.file([j.state for j in move])
    for job in waiting:
        job.remember(filed=True)


def readings(text, artist):
    """The ways a request can be read: 'Nude', 'Radiohead - Nude', 'Nude by Radiohead'."""
    text, found = " ".join(text.split()), []
    parts = re.split(r"\s+[-–—]\s+", text, maxsplit=1)
    if len(parts) == 2:
        if artist:
            wanted = find.plain(artist)
            found = [(b, a) for a, b in (parts, parts[::-1]) if find.plain(a) == wanted] + [(text, artist), (parts[1], parts[0])]
        else:
            found = [(parts[1], parts[0]), (parts[0], parts[1])]
    elif artist:
        found = [(text, artist)]
    else:
        title, by, who = text.rpartition(" by ")
        found = [(text, "")] + ([(title, who)] if by else [])      # "Stand by Me" is a title
    return found


def understand(text, artist):
    """(what was asked, catalogue entry): the first reading that is a real song wins."""
    options = readings(text, artist)
    for title, who in options:
        known = find.identify(title, who)
        if known:
            return title, who, known
    return *options[-1 if not artist else 0], None


def folder_path(text):
    """'Radiohead', or 'Rock > Radiohead' for a folder inside a folder."""
    levels = [" ".join(part.split()) for part in (text or "").split(">")]
    if not all(levels):
        raise ValueError("Give each folder a name, like 'Rock > Radiohead'")
    return levels if len(levels) > 1 else levels[0]


def add(options):
    if (options.url or options.audio) and len(options.song) != 1:
        raise ValueError("--url and --audio go with exactly one song")
    choices = {"full": options.full, "form": "full" if options.no_repeats else "folded", "pulse": options.pulse, "fills": options.fills,
               "melody": "instrumental" if options.instrumental else "auto"}
    jobs = []
    for text in options.song:
        title, artist, known = understand(text, options.artist)
        details = {"title": known["title"], "artist": artist if find.plain(artist) and find.plain(artist) not in find.plain(known["artist"]) else known["artist"],
                   "official_seconds": known["seconds"], "tags": known["tags"], "album": known["album"], "year": known["year"]} if known else \
                  {"title": title, "artist": artist, "tags": []}
        if options.tag:
            details["tags"] = options.tag
        job = Job.named(details["title"], details["artist"])
        if job.state.get("options") not in (None, choices) or options.again:
            job.path("song.abc").unlink(missing_ok=True)   # asked for differently this time
        job.remember(**details, options=choices, error=None, exists=None, not_for_library=options.no_save or None, **({"folder": folder_path(options.folder), "filed": None} if options.folder else {}),
                     **({"overwrite_edits": True} if options.replace else {}))
        jobs.append(job)
    if options.result:
        Path(options.result).write_text(json.dumps([job.name for job in jobs]))
    if options.folder and not options.no_save:
        try:
            with Library() as library:
                if library.folders:
                    library.ensure_folder(folder_path(options.folder))
                    say(f"Folder ready: {options.folder}")
                else:
                    say("The app has no folders yet; these songs will move into theirs once it does")
        except Exception as error:
            say(f"The app could not be reached yet ({error}); carrying on with the music")
    for number, job in enumerate(jobs, 1):
        say(f"[{number}/{len(jobs)}] {job.state['title']} — {job.state['artist']}")
        try:
            if job.state.get("saved") and not (options.replace or options.again) and job.path("song.mei").is_file():
                say("  already saved")
                continue
            started = time.monotonic()
            if not (options.no_save or options.replace or job.state.get("entry_id")):
                avoid_copy(job)                             # known now, rather than after minutes of listening
            hear(job, options)
            say("  writing it out")
            if not job.path("song.abc").is_file():
                write_up(job)
            build(job)
            if not options.no_save:
                with Library() as library:
                    upload(job, library)
            say(f"  {describe(job)} ({time.monotonic() - started:.0f}s)")
        except Exception as error:
            job.remember(error=str(error) or type(error).__name__)
            say(f"  problem: {job.state['error']}")
    return finish(jobs, options.no_save)


def finish(jobs, no_save=False):
    if not no_save:
        try:
            with Library() as library:
                file_waiting(library)
        except Exception as error:
            say(f"Filing into folders will be retried next time ({error})")
    say("\nResult")
    for job in jobs:
        say(f"- {describe(job)}\n  {job.name}  {link(job.state)}".rstrip())
        for issue in job.state.get("report", {}).get("issues", []):
            say(f"  check: {issue}")
        doubtful = job.state.get("report", {}).get("doubtful_bars", [])
        if doubtful:
            say(f"  check: the two hearings differ in bars {ranges(doubtful)}")
    return 0 if all(j.state.get("saved") or no_save and not j.state.get("error") for j in jobs) else 1


def ranges(numbers):
    """1, 2, 3, 7 -> '1-3, 7'."""
    text, start, last = [], None, None
    for number in [*numbers, None]:
        if start is not None and number != last + 1:
            text.append(str(start) if start == last else f"{start}-{last}")
            start = None
        if number is not None:
            start = number if start is None else start
            last = number
    return ", ".join(text)


def save(options):
    jobs = [Job(n) for n in options.job] if options.job else [j for j in Job.all() if j.path("song.abc").is_file() and not j.state.get("saved") and not j.state.get("not_for_library")]
    if not jobs:
        say("Nothing is waiting to be saved")
        return 0
    for job in jobs:
        if not job.path("song.abc").is_file():
            raise ValueError(f"{job.name} has no song.abc to save")
        try:
            if options.replace:
                job.remember(overwrite_edits=True)
            build(job)
            job.remember(not_for_library=None)
            with Library() as library:
                upload(job, library, options.note)
        except Exception as error:
            job.remember(error=str(error) or type(error).__name__)
    for job in jobs:
        say(f"- {describe(job)}\n  {link(job.state)}".rstrip())
    return 1 if any(j.state.get("error") for j in jobs) else 0


def bring_in(options):
    """Existing notation: the pipeline's ABC, MusicXML/MXL, or MEI."""
    path = Path(options.file).expanduser()
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("That file is too large to be one song")
    job = Job.named(options.title, options.artist)
    job.remember(title=options.title, artist=options.artist, tags=options.tag or [], source={"file": path.name}, error=None,
                 **({"folder": folder_path(options.folder)} if options.folder else {}), **({"overwrite_edits": True} if options.replace else {}))
    if path.suffix == ".abc":
        score = abc.read_score(path.read_text())
        score.title, score.artist = options.title, options.artist or score.artist      # the name asked for wins over the file's
        job.path("song.abc").write_text(abc.write_score(score))
        mei = build(job)
    else:
        mei = check.import_notation(path, options.title, options.artist)
        job.path("song.abc").unlink(missing_ok=True)
        job.path("song.mei").write_text(mei)
    try:
        with Library() as library:
            upload(job, library, f"Imported from {path.name}")
    except Exception as error:
        job.remember(error=str(error) or type(error).__name__)
    return finish([job])


def show(options):
    job = Job(options.job)
    if not job.state:
        raise ValueError(f"No song called {options.job!r}; `songs list` shows them")
    say(describe(job))
    say(f"files: {job.folder}")
    say(json.dumps({k: job.state.get(k) for k in ("source", "report", "engraving") if job.state.get(k)}, indent=2, ensure_ascii=False))
    if job.path("song.abc").is_file():
        say("\n" + job.path("song.abc").read_text())
    return 0


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="songs", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("add", help="find, transcribe and save songs")
    p.add_argument("song", nargs="+", help='"Title" with --artist, or "Artist - Title"')
    p.add_argument("--artist", default="")
    p.add_argument("--folder", help="created if it does not exist; 'Rock > Radiohead' puts one inside another")
    p.add_argument("--tag", action="append", help="instead of the genre found automatically")
    p.add_argument("--full", action="store_true", help="add a left-hand staff (full sheet music, not just a lead sheet)")
    p.add_argument("--instrumental", action="store_true", help="follow the lead instrument instead of the singer")
    p.add_argument("--fills", choices=("auto", "all", "none"), default="auto", help="instrumental lines where nobody sings")
    p.add_argument("--no-repeats", action="store_true", help="write the song out in full")
    p.add_argument("--pulse", choices=("auto", "keep", "double", "half"), default="auto", help="double writes sixteenths as eighths")
    p.add_argument("--url", help="use this YouTube video")
    p.add_argument("--audio", help="use this audio file")
    p.add_argument("--quick", action="store_true", help="skip the second hearing")
    p.add_argument("--again", action="store_true", help="start over from the recording")
    p.add_argument("--replace", action="store_true", help="save as a new version of the song already in the library")
    p.add_argument("--no-save", action="store_true", help="make the files only")
    p.add_argument("--result", help="write the names of these songs' folders to this file, for the app that started this")
    p.set_defaults(run=add)
    p = commands.add_parser("save", help="save edited songs, or everything that could not be saved before")
    p.add_argument("job", nargs="*")
    p.add_argument("--note", help="what changed, for the song's History")
    p.add_argument("--replace", action="store_true")
    p.set_defaults(run=save)
    p = commands.add_parser("import", help="save existing notation (.abc, .musicxml, .mxl, .mei)")
    p.add_argument("file")
    p.add_argument("--title", required=True)
    p.add_argument("--artist", default="")
    p.add_argument("--folder")
    p.add_argument("--tag", action="append")
    p.add_argument("--replace", action="store_true")
    p.set_defaults(run=bring_in)
    p = commands.add_parser("show", help="one song's music, source and things to check")
    p.add_argument("job")
    p.set_defaults(run=show)
    p = commands.add_parser("list", help="every song made here")
    p.set_defaults(run=lambda _: [say(f"{j.name}\n  {describe(j)}") for j in Job.all()] and 0)
    options = parser.parse_args(arguments)
    try:
        return options.run(options) or 0
    except (ValueError, RuntimeError, OSError) as error:
        print(f"Problem: {error}", file=sys.stderr)
        return 1
