"""Read the transcriber's ABC and the pipeline's own editable ABC.

The dialect is deliberately small: one melody voice (plus an optional LH staff),
"chord" symbols, z/Z rests, ties, (3 triplets, [CEG] dyads/chords, repeats,
numbered endings, M:/K:/P: changes, and w: lines of lyrics. Accidentals last to the barline and
apply to every octave, matching the transcriber.
"""
from fractions import Fraction
import re

from .model import (Bar, Event, LETTERS, Pitch, Score, chord_parts, parse_key, signature_alters)

TOKEN = re.compile(r'''
    (?P<space>[\s`]+) | "(?P<chord>[^"]*)" | (?P<inline>\[(?P<field>[KMP]):(?P<value>[^\]]*)\])
  | (?P<bar>:\|\]?:?(?:\s*\[?[1-9])?|\|\]|\|\||\|:|\[\||\|\s*\[?[1-9](?![0-9/])|\||::|\[[1-9])
  | (?P<triplet>\(3(?::2)?(?::3)?(?!:)) | (?P<multirest>Z(?P<count>\d*))
  | (?P<group>\[(?P<notes>[^\]"|:]+)\](?P<glength>\d*(?:/+\d*)?)(?P<gtie>-?))
  | (?P<rest>[zx])(?P<rlength>\d*(?:/+\d*)?)
  | (?P<note>(?:\^\^|\^|__|_|=)?[A-Ga-g][,']*)(?P<nlength>\d*(?:/+\d*)?)(?P<ntie>-?)
''', re.X)
NOTE = re.compile(r"(\^\^|\^|__|_|=)?([A-Ga-g])([,']*)")
ALTER = {"^^": 2, "^": 1, "=": 0, "_": -1, "__": -2}


def length(text):
    if not text:
        return Fraction(1)
    match = re.fullmatch(r"(\d*)(/*)(\d*)", text)
    top, slashes, bottom = match.groups()
    return Fraction(int(top or 1), int(bottom) if bottom else 2 ** len(slashes))


def meter(text):
    text = {"C": "4/4", "C|": "2/2"}.get(text.strip(), text.strip())
    match = re.fullmatch(r"(\d{1,2})/(1|2|4|8|16)", text)
    if not match or int(match[1]) == 0:
        raise ValueError(f"Unsupported meter: {text}")
    return int(match[1]), int(match[2])


class _Voice:
    def __init__(self, reader):
        self.reader, self.events, self.bars, self.chords = reader, [], [], []
        self.at = Fraction(0)
        self.meter, self.key, self.section = reader.meter, reader.key, None
        self.open_tie = {}
        self.triplet = 0
        self.group = 0
        self.pending = {}
        self.sung = []             # the written notes of the latest line, with None at each barline
        self.fresh_bar()

    def fresh_bar(self):
        self.bar_start, self.accidentals = self.at, {}

    def pitch(self, text):
        accidental, letter, octaves = NOTE.fullmatch(text).groups()
        octave = 5 if letter.islower() else 4
        octave += octaves.count("'") - octaves.count(",")
        letter = letter.upper()
        if accidental:
            self.accidentals[letter] = ALTER[accidental]
        alter = self.accidentals.get(letter, signature_alters(parse_key(self.key)[2]).get(letter, 0))
        return Pitch(letter, alter, octave)

    def add(self, pitches, units, tie):
        duration = units * self.reader.unit
        group = None
        if self.triplet:
            duration *= Fraction(2, 3)
            group = self.group
            self.triplet -= 1
        if pitches:
            event = Event(self.at, duration, tuple(pitches), group)
            previous = self.events[-1] if self.events else None
            joins = self.open_tie.get("at") == self.at and previous and \
                [p.midi for p in previous.pitches] == [p.midi for p in pitches]
            if joins and group is None and previous.tuplet is None:
                previous.dur += duration
                self.sung.append(previous)
            else:
                event.joined = bool(joins)
                self.events.append(event)
                self.sung.append(event)
        elif group is not None:
            self.events.append(Event(self.at, duration, (), group))
        self.at += duration
        self.open_tie = {"at": self.at} if tie else {}

    def close(self, *, repeat_end=False):
        if self.at == self.bar_start:
            if repeat_end and self.bars:
                self.bars[-1].repeat_end = True
            return
        self.sung.append(None)
        self.bars.append(Bar(self.bar_start, self.at - self.bar_start, self.meter, self.key,
                             self.section, repeat_end=repeat_end, **self.pending))
        self.section, self.pending = None, {}
        self.fresh_bar()


def _sing(notes, words, number):
    """Standard w: lines: one syllable per written note, - inside words, _ holds, * skips, | next bar."""
    at = 0
    for syllable in re.findall(r"\||\*|_|[^\s|*_-]+-?", words):
        if syllable == "|":
            while at < len(notes) and notes[at] is not None:
                at += 1
            at += 1
            continue
        if at >= len(notes) or notes[at] is None:
            raise ValueError(f"Line {number}: more syllables than notes at {syllable!r}")
        if syllable not in "*_":
            notes[at].lyric = syllable.replace("~", " ")
        at += 1


class Reader:
    def __init__(self, source):
        if len(source.encode()) > 2 * 1024 * 1024 or "\x00" in source or re.search(r"^\s*%%", source, re.M):
            raise ValueError("The ABC source is too large or uses unsupported directives")
        self.source = source
        self.unit, self.meter, self.key = Fraction(1, 8), (4, 4), "C"
        self.fields, self.voices, self.order = {}, {}, []

    def voice(self, name):
        if name not in self.voices:
            self.voices[name] = _Voice(self)
            self.order.append(name)
        return self.voices[name]

    def read(self):
        body, current, section = False, None, None
        for number, line in enumerate(self.source.splitlines(), 1):
            comment = re.match(r"%\s*(.*)$", line)
            if comment:
                # The transcriber labels structure in comments directly above a voice pair.
                if body and re.fullmatch(r"(intro|verse|chorus|bridge|interlude|outro|pre-?chorus|inst(rumental)?|solo|refrain|break|head|coda|tag|vamp)", comment[1].strip().lower()):
                    section = comment[1].strip().title()
                continue
            line = re.sub(r"(?<!\\)%.*$", "", line).rstrip()
            if not line.strip():
                continue
            header = re.match(r"([A-Z]):(?!\|)\s*(.*)$", line)
            if header:
                name, value = header[1], header[2].strip()
                if name == "V":
                    match = re.match(r"(\S+)(.*)$", value)
                    if match[2].strip() and not body:
                        continue
                    current = self.voice(match[1])
                elif name == "K":
                    parse_key(value)
                    if not body or not (current or self.order):
                        self.key, body = value, True
                    else:
                        self._active(current).key = value
                elif name == "M":
                    if body and (current or self.order):
                        self._active(current).meter = meter(value)
                    else:
                        self.meter = meter(value)
                elif name == "L" and not body:
                    self.unit = Fraction(value)
                elif name == "W":
                    raise ValueError(f"Line {number}: put lyrics on w: lines under the notes")
                elif name == "P" and body:
                    section = value                     # belongs to the top voice, whichever is named next
                elif not body:
                    self.fields.setdefault(name, value)
                else:
                    raise ValueError(f"Line {number}: field {name}: is not supported inside the music")
                continue
            if not body:
                raise ValueError(f"Line {number}: music appears before the K: field")
            voice = current or self.voice("1")
            words = re.match(r"w:\s*(.*)$", line)
            if words:
                _sing(voice.sung, words[1], number)
                continue
            voice.sung = []
            if section and voice is self.voices[self.order[0]]:
                voice.section, section = section, None
            self._music(voice, line, number)
        for voice in self.voices.values():
            voice.close()
        return self

    def _active(self, current):
        return current or self.voice("1")

    def _music(self, voice, line, number):
        at = 0
        while at < len(line):
            token = TOKEN.match(line, at)
            if not token:
                raise ValueError(f"Line {number}: cannot read {line[at:at + 12]!r}")
            at = token.end()
            if token["chord"] is not None:
                label = token["chord"].strip()
                if label and not re.match(r"[\^_<>@]", label):
                    voice.chords.append((voice.at, label))
            elif token["inline"]:
                value = token["value"].strip()
                if token["field"] == "K":
                    parse_key(value)
                    voice.key = value
                elif token["field"] == "M":
                    voice.meter = meter(value)
                else:
                    voice.section = value
            elif token["bar"]:
                mark = token["bar"]
                ends = mark.startswith(":")
                voice.close(repeat_end=ends)
                if mark in {"|:", "::"} or (ends and mark.rstrip().endswith(":") and len(mark) > 1):
                    voice.pending["repeat_start"] = True
                ending = re.search(r"([1-9])$", mark)
                if ending:
                    voice.pending["ending"] = int(ending[1])
            elif token["triplet"]:
                voice.triplet, voice.group = 3, voice.group + 1
            elif token["multirest"]:
                for index in range(int(token["count"] or 1)):
                    voice.at += Fraction(*voice.meter)
                    if index < int(token["count"] or 1) - 1:
                        voice.close()
                voice.open_tie = {}
            elif token["group"]:
                names = re.findall(NOTE.pattern, token["notes"])
                pitches = [voice.pitch("".join(name)) for name in names]
                if len(pitches) == 0 or "".join("".join(n) for n in names) != token["notes"].replace(" ", ""):
                    raise ValueError(f"Line {number}: give one length after a [chord], not inside it")
                voice.add(sorted(pitches, key=lambda p: p.midi), length(token["glength"]), token["gtie"])
            elif token["rest"]:
                voice.add((), length(token["rlength"]), "")
            elif token["note"]:
                voice.add([voice.pitch(token["note"])], length(token["nlength"]), token["ntie"])


def _spread_endings(bars):
    """An ending runs to its repeat sign; the last one is as long as the first."""
    active, count, first = None, 0, 0
    for index, bar in enumerate(bars):
        if bar.ending:
            first = count if bar.ending == 2 else first
            active, count = bar.ending, 0
        elif active:
            closed = bars[index - 1].repeat_end or bar.section or bar.repeat_start
            if closed or (active > 1 and count >= max(first, 1)):
                active = None
            bar.ending = active
        count += bool(active)


def read_score(source):
    """The pipeline's own editable ABC, as one score."""
    reader = Reader(source).read()
    if not reader.order:
        raise ValueError("The ABC has no music")
    first = reader.voices[reader.order[0]]
    for name in reader.order[1:]:
        other = reader.voices[name]
        if [(b.start, b.length) for b in other.bars] != [(b.start, b.length) for b in first.bars]:
            different = next((i for i, (a, b) in enumerate(zip(first.bars, other.bars)) if (a.start, a.length) != (b.start, b.length)),
                             min(len(first.bars), len(other.bars)))
            raise ValueError(f"Voice {name} stops matching the melody at bar {different + 1}")
        first.chords += other.chords
    _spread_endings(first.bars)
    tempo = re.search(r"(\d+)\s*$", reader.fields.get("Q", ""))
    feel = re.search(r'"([^"]+)"', reader.fields.get("Q", ""))
    score = Score(first.bars, [reader.voices[name].events for name in reader.order],
                  sorted(first.chords), reader.fields.get("T", ""), reader.fields.get("C", ""),
                  int(tempo[1]) if tempo else None, feel[1] if feel else "")
    check_bars(score)
    return score


def check_bars(score):
    for index, bar in enumerate(score.bars):
        full = Fraction(*bar.meter)
        following = score.bars[index + 1] if index + 1 < len(score.bars) else None
        # Pickups, and bars split around a repeat sign, may be short.
        partial = index == 0 or following is None or bar.repeat_end or bar.repeat_start or \
            following.repeat_start or score.bars[index - 1].repeat_end
        if bar.length > full or (bar.length < full and not partial):
            raise ValueError(f"Bar {index + 1} lasts {bar.length} of a whole note, but the meter is {bar.meter[0]}/{bar.meter[1]}")
    for _, label in score.chords:
        if not chord_parts(label) and label.upper() not in {"N.C.", "NC"}:
            raise ValueError(f"Unknown chord symbol: {label!r}")


def read_transcription(source):
    """The model's two voices: (score with the vocal line, instrumental events, notes about repairs)."""
    reader = Reader(source).read()
    vocal, instrumental = reader.voices.get("Vocal"), reader.voices.get("Ins")
    if not vocal or not instrumental:
        raise ValueError("The transcription does not contain both expected voices")
    events, issues = instrumental.events, []
    if [(b.start, b.length) for b in vocal.bars] != [(b.start, b.length) for b in instrumental.bars]:
        # Never line a melody up against bars it was not heard in.
        events = []
        issues.append("The instrumental line did not line up with the vocal bars, so it was left out")
    tempo = re.search(r"(\d+)\s*$", reader.fields.get("Q", ""))
    score = Score(vocal.bars, [vocal.events], vocal.chords, bpm=int(tempo[1]) if tempo else None)
    return score, events, issues


def _units(duration):
    return "" if duration == 1 else str(duration.numerator) if duration.denominator == 1 else \
        f"{duration.numerator if duration.numerator != 1 else ''}/{duration.denominator}"


def write_score(score):
    """Compact ABC that a person or an AI can edit, with bar numbers in comments."""
    from .engrave import pieces
    unit = Fraction(1, 16) if any((e.start % Fraction(1, 8) or e.dur % Fraction(1, 8)) and e.tuplet is None
                                  for staff in score.staves for e in staff) else Fraction(1, 8)
    first = score.bars[0]
    out = ["X:1", "T:" + score.title, "C:" + score.artist, f"M:{first.meter[0]}/{first.meter[1]}",
           f"L:1/{unit.denominator}"]
    if score.bpm:
        out.append("Q:" + (f'"{score.feel}" ' if score.feel else "") + f"1/4={score.bpm}")
    out.append("K:" + first.key)
    names = ["1"] if len(score.staves) == 1 else ["RH", "LH"]
    lines, words = [[] for _ in score.bars], [""] * len(score.bars)
    for staff, name in enumerate(names):
        previous = first
        for index, bar in enumerate(score.bars):
            text = ""
            if bar.meter != previous.meter:
                text += f"[M:{bar.meter[0]}/{bar.meter[1]}]"
            if bar.key != previous.key:
                text += f"[K:{bar.key}]"
            alters, state = signature_alters(parse_key(bar.key)[2]), {}
            chords = score.chords_in(bar) if staff == 0 else []
            tuplet = None
            for piece in pieces(score, bar, staff, [c[0] for c in chords]):
                for chord in [c for c in chords if c[0] == piece.start]:
                    text += f'"{chord[1]}"'
                if piece.tuplet is not None and piece.tuplet != tuplet:
                    text += "(3"
                tuplet = piece.tuplet
                written = piece.dur * (Fraction(3, 2) if piece.tuplet is not None else 1) / unit
                names_out = []
                for pitch in piece.pitches:
                    mark = ""
                    if state.get(pitch.letter, alters.get(pitch.letter, 0)) != pitch.alter:
                        state[pitch.letter] = pitch.alter
                        mark = {2: "^^", 1: "^", 0: "=", -1: "_", -2: "__"}[pitch.alter]
                    octave = pitch.octave - 4
                    letter = pitch.letter.lower() + "'" * (octave - 1) if octave > 0 else pitch.letter + "," * -octave
                    names_out.append(mark + letter)
                body = "z" if not names_out else names_out[0] if len(names_out) == 1 else "[" + "".join(names_out) + "]"
                text += body + _units(written) + ("-" if piece.tie else "") + " "
                if staff == 0 and piece.pitches:
                    words[index] += (piece.lyric.replace(" ", "~") or ("_" if piece.held else "*")) + " "
            lines[index].append(text.strip())
            previous = bar
    group = []

    def flush():
        if not group:
            return
        for staff, name in enumerate(names):
            if len(names) > 1:
                out.append("V:" + name)
            line = ""
            for position, index in enumerate(group):
                bar, before = score.bars[index], score.bars[index - 1] if index else None
                opening = ""
                if bar.repeat_start:
                    opening = "|:"
                if bar.ending and (not before or before.ending != bar.ending or before.repeat_end):
                    opening = f"[{bar.ending}"
                line += (" " if line else "") + opening + (" " if opening else "") + lines[index][staff]
                line += " :|" if bar.repeat_end else " |"
            out.append(line)
            if staff == 0 and any(set(words[i]) - set("*_ ") for i in group):
                out.append("w: " + "| ".join(words[i] for i in group).rstrip(" *|"))

    for index, bar in enumerate(score.bars):
        if bar.section or len(group) == 4:
            flush()
            group = []
            out.append(f"% bar {index + 1}")
            if bar.section:
                if len(names) > 1:
                    out.append("V:RH")
                out.append("P:" + bar.section)
        group.append(index)
    flush()
    return "\n".join(out) + "\n"
