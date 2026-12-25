"""A small written-score model: bars, notes and chord symbols on one timeline.

Times are Fractions of a whole note. Everything the pipeline does to a song
(cleaning rhythm, folding repeats, spelling) happens here, before engraving.
"""
from dataclasses import dataclass, field
from fractions import Fraction
import re

LETTERS = "CDEFGAB"
NATURAL = dict(zip(LETTERS, (0, 2, 4, 5, 7, 9, 11)))
SHARPS = "FCGDAEB"
MAJOR = {"C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6, "C#": 7,
         "F": -1, "Bb": -2, "Eb": -3, "Ab": -4, "Db": -5, "Gb": -6, "Cb": -7}
MINOR = {"A": 0, "E": 1, "B": 2, "F#": 3, "C#": 4, "G#": 5, "D#": 6, "A#": 7,
         "D": -1, "G": -2, "C": -3, "F": -4, "Bb": -5, "Eb": -6, "Ab": -7}
MODES = {"mix": -1, "dor": -2, "phr": -4, "lyd": 1, "loc": -5}


@dataclass(frozen=True)
class Pitch:
    letter: str
    alter: int
    octave: int

    @property
    def midi(self):
        return 12 * (self.octave + 1) + NATURAL[self.letter] + self.alter


@dataclass
class Event:
    start: Fraction
    dur: Fraction
    pitches: tuple            # empty for an explicit rest; rests are otherwise implied
    tuplet: int | None = None  # events sharing an ID are engraved as one 3:2 group
    joined: bool = False       # tied to the previous event although separately written
    lyric: str = ""            # the syllable sung here; a trailing "-" means the word goes on

    @property
    def end(self):
        return self.start + self.dur


@dataclass
class Bar:
    start: Fraction
    length: Fraction
    meter: tuple
    key: str
    section: str | None = None
    repeat_start: bool = False
    repeat_end: bool = False
    ending: int | None = None
    doubt: bool = False        # the two hearings disagreed here

    @property
    def end(self):
        return self.start + self.length


@dataclass
class Score:
    bars: list = field(default_factory=list)
    staves: list = field(default_factory=lambda: [[]])  # event lists, top staff first
    chords: list = field(default_factory=list)           # (start, label)
    title: str = ""
    artist: str = ""
    bpm: int | None = None
    feel: str = ""

    @property
    def end(self):
        return self.bars[-1].end if self.bars else Fraction(0)

    def events_in(self, bar, staff=0):
        return [e for e in self.staves[staff] if e.start < bar.end and e.end > bar.start]

    def chords_in(self, bar):
        return [c for c in self.chords if bar.start <= c[0] < bar.end]


def parse_key(key):
    """'G#m', 'Bb', 'D dor' -> (tonic, minor, signature)."""
    match = re.fullmatch(r"\s*([A-G])([#b]?)\s*(m|min|minor|maj|major|mix|dor|phr|lyd|loc)?[a-z]*\s*", key or "")
    if not match:
        raise ValueError(f"Unknown key: {key!r}")
    tonic, mode = match[1] + match[2], match[3] or ""
    if mode in {"m", "min", "minor"}:
        return tonic, True, MINOR[tonic]
    if mode in MODES:
        signature = MAJOR[tonic] + MODES[mode]
        if abs(signature) > 7:
            raise ValueError(f"Unsupported key: {key!r}")
        return tonic, mode in {"dor", "phr", "loc"}, signature
    return tonic, False, MAJOR[tonic]


def signature_alters(signature):
    if signature >= 0:
        return {letter: 1 for letter in SHARPS[:signature]}
    return {letter: -1 for letter in SHARPS[::-1][:-signature]}


def simplest_key(key):
    """Seven-accidental keys read better as their five-accidental twin."""
    tonic, minor, signature = parse_key(key)
    if abs(signature) < 7:
        return key
    table = MINOR if minor else MAJOR
    twin = next(k for k, v in table.items() if v == signature - 12 * (1 if signature > 0 else -1))
    return twin + ("m" if minor else "")


# Scale degrees by semitones above the tonic: (letter steps, chromatic distance).
_MAJOR_DEGREES = [0, 0, 1, 2, 2, 3, 3, 4, 5, 5, 6, 6]        # 1 #1 2 b3 3 4 #4 5 b6 6 b7 7
_MINOR_DEGREES = [0, 1, 1, 2, 2, 3, 3, 4, 5, 5, 6, 6]        # 1 b2 2 b3 3 4 #4 5 b6 6 b7 7


def spell_class(pc, key):
    """Name a pitch class the way a reader of this key expects it."""
    tonic, minor, signature = parse_key(key)
    root = NATURAL[tonic[0]] + (1 if tonic.endswith("#") else -1 if tonic.endswith("b") else 0)
    alters = signature_alters(signature)
    for letter in LETTERS:                       # diatonic names always win
        if (NATURAL[letter] + alters.get(letter, 0)) % 12 == pc % 12:
            return letter, alters.get(letter, 0)
    steps = (_MINOR_DEGREES if minor else _MAJOR_DEGREES)[(pc - root) % 12]
    letter = LETTERS[(LETTERS.index(tonic[0]) + steps) % 7]
    alter = (pc - NATURAL[letter] + 6) % 12 - 6
    if abs(alter) > 1:                           # no double accidentals in a reading copy
        plain = [(l, a) for l in LETTERS for a in (0, 1, -1) if (NATURAL[l] + a) % 12 == pc % 12]
        plain.sort(key=lambda item: (item[1] != 0, item[1] * signature < 0))
        return plain[0]
    return letter, alter


CHORD = re.compile(r"^\(?([A-G])([#b]?)([^/]*?)(?:/([A-G])([#b]?))?\)?$")


def chord_parts(label):
    match = CHORD.match(label.replace("♯", "#").replace("♭", "b"))
    if not match:
        return None
    root, accidental, quality, bass, bass_accidental = match.groups()
    number = lambda letter, acc: (NATURAL[letter] + (1 if acc == "#" else -1 if acc == "b" else 0)) % 12
    return number(root, accidental), quality, (number(bass, bass_accidental) if bass else None)


def chord_tones(label):
    """Pitch class -> letter steps above the root, for spelling melody and bass."""
    parts = chord_parts(label)
    if not parts:
        return None
    root, quality, _ = parts
    minor = bool(re.match(r"(m(?!aj)|-|dim|o|ø)", quality))
    diminished = bool(re.match(r"(dim|o|ø)", quality)) or "b5" in quality
    augmented = quality.startswith(("aug", "+")) or "#5" in quality
    tones = {0: 0, (3 if minor else 4): 2, (6 if diminished else 8 if augmented else 7): 4}
    if quality.startswith("sus"):
        tones = {0: 0, (2 if "2" in quality else 5): (1 if "2" in quality else 3), 7: 4}
    if quality.startswith(("dim7", "o7")):
        tones[9] = 6
    elif "maj" in quality:
        tones[11] = 6
    elif re.search(r"7|9|11|13", quality):
        tones[10] = 6
    if re.search(r"(?<!1)6", quality):
        tones[9] = 5
    return {(root + interval) % 12: steps for interval, steps in tones.items()}


def spell_chord(label, key):
    parts = chord_parts(label)
    if not parts:
        return label
    root, quality, bass = parts
    letter, alter = spell_class(root, key)
    tonic, minor, _ = parse_key(key)
    if (letter, alter) == ("D", 1) and parse_key(key)[2] < 4 and not re.match(r"(m(?!aj)|-|dim|o|ø)", quality):
        letter, alter = "E", -1                               # nobody writes D#6 in D major
    above = (root - NATURAL[tonic[0]] - (tonic.endswith("#") - tonic.endswith("b"))) % 12
    if quality.startswith(("dim", "o", "ø")) and alter == -1:  # passing diminished chords rise
        sharp = next(((l, 1) for l in LETTERS if (NATURAL[l] + 1) % 12 == root and l not in "EB"), None)
        letter, alter = sharp if sharp and above in (1, 3, 6, 8) else (letter, alter)
    text = letter + "#" * max(alter, 0) + "b" * max(-alter, 0) + quality
    if bass is not None and bass != root:
        steps = (chord_tones(label) or {}).get(bass)
        name = None
        if steps is not None:
            candidate = LETTERS[(LETTERS.index(letter) + steps) % 7]
            shift = (bass - NATURAL[candidate] + 6) % 12 - 6
            if abs(shift) <= 1:
                name = candidate, shift
        bass_letter, bass_alter = name or spell_class(bass, key)
        text += "/" + bass_letter + "#" * max(bass_alter, 0) + "b" * max(-bass_alter, 0)
    return text


def spell_pitch(midi, key, chord=None):
    """Diatonic first, then the sounding chord's own spelling, then the key's default."""
    pc = midi % 12
    alters = signature_alters(parse_key(key)[2])
    diatonic = any((NATURAL[l] + alters.get(l, 0)) % 12 == pc for l in LETTERS)
    letter, alter = spell_class(pc, key)
    parts = chord_parts(chord) if chord else None
    if parts and not diatonic:
        steps = chord_tones(chord).get(pc)
        if steps is not None:
            root = CHORD.match(chord)[1]
            candidate = LETTERS[(LETTERS.index(root) + steps) % 7]
            shift = (pc - NATURAL[candidate] + 6) % 12 - 6
            if abs(shift) <= 1:
                letter, alter = candidate, shift
    octave = (midi - NATURAL[letter] - alter) // 12 - 1
    return Pitch(letter, alter, octave)
