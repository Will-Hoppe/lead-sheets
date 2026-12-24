"""Turn a literal transcription into the kind of lead sheet a player would write.

Each step keeps every sung pitch in order. Rhythm is only tidied by less than
one transcriber step, and anything uncertain is returned as a note to review.
"""
from collections import Counter
import copy
from fractions import Fraction
import statistics

from .model import Bar, Event, Pitch, chord_tones, parse_key, simplest_key, spell_chord, spell_pitch

F = Fraction
STEP = F(1, 16)      # the transcriber hears four steps per quarter-note beat


def prevailing(score):
    totals = Counter()
    for bar in score.bars:
        totals[bar.meter] += bar.length
    return totals.most_common(1)[0][0]


def _scale(score, events, factor):
    for bar in score.bars:
        bar.start, bar.length = bar.start * factor, bar.length * factor
        count, unit = bar.meter
        bar.meter = (int(count * factor), unit) if (count * factor).denominator == 1 else (count, int(unit / factor))
    for event in [e for staff in score.staves for e in staff] + events:
        event.start, event.dur = event.start * factor, event.dur * factor
    score.chords = [(at * factor, label) for at, label in score.chords]
    score.bpm = round(score.bpm * factor) if score.bpm else None


def _join_bars(bars, meter):
    first = bars[0]
    return Bar(first.start, sum((b.length for b in bars), F(0)), meter, first.key, first.section, doubt=any(b.doubt for b in bars))


def fix_pulse(score, events, pulse="auto"):
    """Write 2/4-at-68 as 4/4-at-136, and pair fast 2/4 bars, as the owner's sheets do."""
    step = STEP
    main = prevailing(score)
    if pulse == "double" or (pulse == "auto" and main == (2, 4) and (score.bpm or 120) <= 100):
        _scale(score, events, F(2))
        step *= 2
        if main[0] >= 3:                    # 4/4 becomes two 4/4 bars, not one 8/4 bar
            _halve_bars(score, main)
    elif pulse == "half":
        _scale(score, events, F(1, 2))
        step /= 2
    main = prevailing(score)
    if main == (2, 4):
        joined, index = [], 0
        while index < len(score.bars):
            pair = score.bars[index:index + 2]
            if len(pair) == 2 and all(b.length == F(1, 2) for b in pair) and not pair[1].section and pair[0].key == pair[1].key:
                joined.append(_join_bars(pair, (4, 4)))
                index += 2
            else:
                joined.append(pair[0])
                index += 1
        score.bars = joined
    return step


def _halve_bars(score, meter):
    size, bars = F(*meter), []
    for bar in score.bars:
        if bar.length != 2 * size:
            bars.append(bar)
            continue
        bars += [Bar(bar.start, size, meter, bar.key, bar.section, doubt=bar.doubt),
                 Bar(bar.start + size, size, meter, bar.key, doubt=bar.doubt)]
    score.bars = bars


def fix_bars(score):
    """Rejoin bars the transcriber broke apart (3/4 + 1/4)."""
    main = prevailing(score)
    size, bars, index = F(*main), [], 0
    while index < len(score.bars):
        bar = score.bars[index]
        if bar.length >= size or index == 0:
            bars.append(bar)
            index += 1
            continue
        stop, total = index + 1, bar.length
        while stop < len(score.bars) and total < size and score.bars[stop].length < size and not score.bars[stop].section:
            total += score.bars[stop].length
            stop += 1
        if stop - index > 1 and total <= size:
            meter = main if total == size else (int(total * main[1]), main[1]) if (total * main[1]).denominator == 1 else None
            if meter:
                bars.append(_join_bars(score.bars[index:stop], meter))
                index = stop
                continue
        bars.append(bar)
        index += 1
    score.bars = bars


def unswing(score, events):
    """A long-short feel is written as plain eighths marked Swing."""
    phases = Counter()
    notes = [e for e in score.staves[0]] or events
    for event in notes:
        phases[(event.start % F(1, 4)) / STEP] += 1
    late, straight, early = phases[3], phases[2], phases[1]
    if late < 12 or late < 2 * straight or early > .35 * late:
        return False

    def ease(at):
        return at - STEP if (at % F(1, 4)) == 3 * STEP else at
    for line in [score.staves[0], events]:
        for event in line:
            start, end = ease(event.start), ease(event.end)
            event.start, event.dur = start, max(end - start, STEP)
    score.chords = [(ease(at), label) for at, label in score.chords]
    score.feel = score.feel or "Swing"
    return True


def tidy_rhythm(line, step):
    """Close gaps shorter than a step, and don't write clipped sixteenths before rests."""
    line.sort(key=lambda e: e.start)
    for index, event in enumerate(line):
        following = line[index + 1].start if index + 1 < len(line) else None
        gap = following - event.end if following is not None else 4 * step
        if 0 < gap <= step and event.end % F(1, 4):         # a rest on the beat is worth reading
            event.dur += gap
        elif gap >= step and event.dur == step and event.start % (2 * step) == 0:
            event.dur += step
    return line


def tidy_chords(score, step):
    """Put changes on the beat they belong to and print a symbol only when it says something."""
    beat = F(1, 4)
    snapped = {}
    for at, label in score.chords:
        near = round(at / beat) * beat
        snapped[near if abs(near - at) <= step else at] = label
    chords, last, last_bar = [], None, None
    starts = {b.start: i for i, b in enumerate(score.bars)}
    for at in sorted(snapped):
        index = next((i for i, b in enumerate(score.bars) if b.start <= at < b.end), None)
        if index is None:
            continue
        bar = score.bars[index]
        label = spell_chord(snapped[at], bar.key)
        restate = at in starts and (bar.section or last_bar is None or index - last_bar >= 4)
        if label == last and not restate:
            continue
        chords.append((at, label))
        last, last_bar = label, index
    # A new section restates its chord even when the harmony simply carries on.
    placed = {at for at, _ in chords}
    for bar in score.bars[1:]:
        if bar.section and bar.start not in placed:
            sounding = [label for at, label in chords if at < bar.start]
            if sounding:
                chords.append((bar.start, sounding[-1]))
    score.chords = sorted(chords)


def fit_octave(line, low=60, high=81):
    """Sung an octave below the staff reads better an octave up, as lead sheets print it."""
    heights = [p.midi for e in line for p in e.pitches]
    if not heights:
        return 0
    middle, shift = statistics.median(heights), 0
    while middle + shift < low + 1 and max(heights) + shift + 12 <= high + 3:
        shift += 12
    while middle + shift > high and min(heights) + shift - 12 >= 57:
        shift -= 12
    if shift:
        for event in line:
            event.pitches = tuple(Pitch(p.letter, p.alter, p.octave + shift // 12) for p in event.pitches)
    return shift // 12


def add_fills(score, instrumental, mode="auto"):
    """Show the instrumental hook where nobody sings for at least two bars."""
    if mode == "none" or not instrumental:
        return 0
    used, index, added = [], 0, []
    while index < len(score.bars):
        stop = index
        while stop < len(score.bars) and not score.events_in(score.bars[stop]):
            stop += 1
        if stop - index >= 2:
            start, end = score.bars[index].start, score.bars[stop - 1].end
            found = [e for e in instrumental if e.start >= start and e.end <= end]
            variety = {p.midi for e in found for p in e.pitches}
            if mode == "all" and found or len(variety) >= 3 and len(found) >= stop - index:
                added += found
                used.append(index)
        index = max(stop, index + 1)
    fit_octave(added)
    score.staves[0] = sorted(score.staves[0] + added, key=lambda e: e.start)
    return len(added)


def respell(score):
    chords = sorted(score.chords)
    for staff in score.staves:
        for event in staff:
            bar = next(b for b in score.bars if b.start <= event.start < b.end)
            sounding = [label for at, label in chords if at <= event.start]
            event.pitches = tuple(spell_pitch(p.midi, bar.key, sounding[-1] if sounding else None) for p in event.pitches)


def trim(score):
    """Drop silent bars around the song, keeping instrumental bars that have chords."""
    first_chord = min((at for at, _ in score.chords), default=score.end)
    first_note = min((e.start for s in score.staves for e in s if e.pitches), default=score.end)
    start = min(first_chord, first_note)
    while len(score.bars) > 1 and score.bars[0].end <= start:
        gone = score.bars.pop(0)
        if gone.section and not score.bars[0].section:
            score.bars[0].section = gone.section
    last_note = max((e.end for s in score.staves for e in s if e.pitches), default=F(0))
    last_chord = max((at for at, _ in score.chords), default=F(0))
    while len(score.bars) > 1 and score.bars[-1].start >= last_note and score.bars[-1].start > last_chord:
        score.bars.pop()
    # A fade-out vamp says nothing after its first four bars.
    tail = [b for b in score.bars if b.start >= last_note]
    vamp = {label for at, label in score.chords if tail and at >= tail[0].start}
    faded = len(tail) > 8 and len(vamp) <= 3
    if faded:
        score.bars = score.bars[:len(score.bars) - len(tail) + 4]
    end = score.bars[-1].end
    score.chords = [c for c in score.chords if score.bars[0].start <= c[0] < end]
    for staff in score.staves:
        staff[:] = [e for e in staff if e.start < end]
        for event in staff:
            event.dur = min(event.dur, end - event.start)
    if score.bars[0].start:                         # start the timeline at zero again
        origin = score.bars[0].start
        for bar in score.bars:
            bar.start -= origin
        for staff in score.staves:
            for event in staff:
                event.start -= origin
        score.chords = [(at - origin, label) for at, label in score.chords]
    return len(tail) - 4 if faded else 0


def _features(score):
    """What each bar sounds like, per eighth for harmony and per sixteenth for melody."""
    rows, chords = [], sorted(score.chords)
    for bar in score.bars:
        harmony = []
        for n in range(int(bar.length / F(1, 8))):
            at = bar.start + n * F(1, 8)
            sounding = [label for start, label in chords if start <= at]
            harmony.append(sounding[-1] if sounding else None)
        melody = []
        events = score.events_in(bar)
        for n in range(int(bar.length / STEP)):
            at = bar.start + n * STEP
            event = next((e for e in events if e.start <= at < e.end), None)
            melody.append(event.pitches[-1].midi if event and event.pitches else None)
        rows.append((bar.length, harmony, melody))
    return rows


def _same(a, b):
    return sum(x == y for x, y in zip(a, b)) / max(len(a), 1)


def _melody_match(a, b):
    """Compare contour, forgiving the small timing shifts that new words bring."""
    if not any(x is not None for x in a) and not any(x is not None for x in b):
        return 1.0
    hits = total = 0
    for one, two in ((a, b), (b, a)):
        for n, pitch in enumerate(one):
            if pitch is None:
                continue
            total += 1
            hits += pitch in two[max(0, n - 3):n + 4]
    return hits / total if total else 0.0


def compare_blocks(rows, first, second, size):
    """(bars at the end that need separate endings, melody match) or None if not a repeat."""
    if second + size > len(rows):
        return None
    pairs = [(rows[first + n], rows[second + n]) for n in range(size)]
    if any(a[0] != b[0] for a, b in pairs):
        return None
    harmony = [_same(a[1], b[1]) for a, b in pairs]
    melody = [_melody_match(a[2], b[2]) for a, b in pairs]
    for tail in range(0, (4 if size >= 16 else 2) + 1):
        body = size - tail
        if min(harmony[:body]) < .5 or sum(harmony[:body]) / body < .9 or sum(melody[:body]) / body < .66:
            continue
        if tail or (min(harmony) > .8 and melody[-1] > .5):
            return tail, sum(melody[:body]) / body
    return None


def fold(score):
    """Write music that comes back as repeats with endings. Returns the folds made."""
    rows, made, index = _features(score), [], 0
    plans = []
    while index < len(score.bars):
        best = None
        if index == 0 or score.bars[index].section or (plans and plans[-1][1] == index):
            for size in range(min(40, (len(score.bars) - index) // 2), 3, -1):
                if size % 4 and not score.bars[index + size].section:
                    continue
                crossing = score.bars[index + size].section
                inner = any(b.section for b in score.bars[index + 1:index + size])
                if inner and not crossing:
                    continue
                # A repeat may not swallow a section that the first time through does not have.
                if any(score.bars[index + size + n].section != score.bars[index + n].section for n in range(1, size)):
                    continue
                match = compare_blocks(rows, index, index + size, size)
                if match and (best is None or size - match[0] > best[0] - best[1]):
                    best = size, match[0], match[1]
        if best:
            size, tail, likeness = best
            plans.append((index, index + 2 * size, size, tail, likeness))
            index += 2 * size
        else:
            index += 1
    if not plans:
        return []
    bars, at = [], F(0)
    order = []                                  # original bar indexes to print, with marks
    cursor = 0
    for first, stop, size, tail, likeness in plans:
        order += [(i, {}) for i in range(cursor, first)]
        for n in range(size):
            marks = {}
            if n == 0:
                marks["repeat_start"] = True
            if n == size - 1:
                marks["repeat_end"] = True
            if tail and n >= size - tail:
                marks["ending"] = 1
            order.append((first + n, marks))
        order += [(first + size + n, {"ending": 2}) for n in range(size - tail, size)]
        made.append({"bars": size, "endings": tail, "melody_match": round(likeness, 2)})
        cursor = stop
    order += [(i, {}) for i in range(cursor, len(score.bars))]
    original, staves, chords = score.bars, [[] for _ in score.staves], []
    placed = {}
    for position, (index, marks) in enumerate(order):
        source = original[index]
        bar = copy.copy(source)
        bar.start = at
        for name, value in marks.items():
            setattr(bar, name, value)
        joined = position and order[position - 1][0] == index - 1   # the bar before is still the bar before
        for number, staff in enumerate(score.staves):
            for event in staff:
                if event.start >= source.end or event.end <= source.start:
                    continue
                if event.start < source.start and joined and placed.get((number, id(event))):
                    continue                                   # already printed whole
                start = max(event.start, source.start)
                end = event.end
                last = index
                while last + 1 < len(original) and original[last].end < end and position + (last - index) + 1 < len(order) \
                        and order[position + (last - index) + 1][0] == last + 1:
                    last += 1
                end = min(end, original[last].end)             # never tie into music that no longer follows
                staves[number].append(Event(at + start - source.start, end - start, event.pitches, event.tuplet))
                placed[number, id(event)] = True
        here = [(at + start - source.start, label) for start, label in score.chords if source.start <= start < source.end]
        if (not here or here[0][0] != at) and (not joined or marks.get("repeat_start") or marks.get("ending")):
            sounding = [label for start, label in score.chords if start < source.start]
            if sounding:
                here.insert(0, (at, sounding[-1]))
        chords += here
        bars.append(bar)
        at += bar.length
        if not position + 1 < len(order) or order[position + 1][0] != index + 1:
            placed = {}
    score.bars, score.staves, score.chords = bars, staves, chords
    return made


def left_hand(score):
    """A playable left hand for the full version: bass note, then a shell above it."""
    from .model import chord_parts, chord_tones
    line = []
    changes = sorted(score.chords) + [(score.end, None)]
    for (at, label), (until, _) in zip(changes, changes[1:]):
        parts = chord_parts(label or "")
        if not parts:
            continue
        root, quality, bass = parts
        tones = chord_tones(label)
        third = next((pc for pc, steps in tones.items() if steps in (2, 1, 3) and pc != root), None)
        top = next((pc for pc, steps in tones.items() if steps in (5, 6)), None)
        fifth = next((pc for pc, steps in tones.items() if steps == 4), None)
        low = 36 + (root if bass is None else bass)
        low += 12 if low < 40 else 0
        shell = [48 + pc + (12 if pc < 4 else 0) for pc in (third, top if top is not None else fifth) if pc is not None]
        for bar in score.bars:
            start, end = max(at, bar.start), min(until, bar.end)
            if start >= end:
                continue
            key = bar.key
            bass_note = (spell_pitch(low, key, label),)
            upper = tuple(spell_pitch(m, key, label) for m in sorted(m for m in set(shell) if m > low + 2))
            if end - start >= F(1, 2) and upper:
                line.append(Event(start, F(1, 4), bass_note))
                line.append(Event(start + F(1, 4), end - start - F(1, 4), upper))
            else:
                line.append(Event(start, end - start, bass_note + upper))
    return line


def settle_keys(score, events):
    """Choose among the keys that were heard so the signature changes only where the notes do.

    Each bar costs its out-of-key notes and chord tones; changing key costs more than a
    few chromatic notes, and less at the start of a section."""
    keys = list(dict.fromkeys(b.key for b in score.bars))
    if len(keys) < 2:
        return
    scales = [{(p + 7 * parse_key(k)[2]) % 12 for p in (0, 2, 4, 5, 7, 9, 11)} for k in keys]
    melody = sorted(events, key=lambda e: e.start)
    best, trail = [0.0] * len(keys), []
    for index, bar in enumerate(score.bars):
        sounding = [p.midi % 12 for e in melody if bar.start <= e.start < bar.end for p in e.pitches]
        for _, label in score.chords_in(bar):
            sounding += chord_tones(label) or ()
        change = 5 if bar.section else 9
        came, costs = [], []
        for k, key in enumerate(keys):
            source = min(range(len(keys)), key=lambda j: best[j] + (j != k) * change) if index else k
            came.append(source)
            costs.append(best[source] + (source != k) * change + sum(p not in scales[k] for p in sounding) + (0 if bar.key == key else .5))
        best = costs
        trail.append(came)
    k = min(range(len(keys)), key=best.__getitem__)
    for bar, came in zip(reversed(score.bars), reversed(trail)):
        bar.key, k = keys[k], came[k]


def arrange(score, instrumental, *, melody="auto", fills="auto", form="folded", pulse="auto", full=False):
    """The whole house style. Returns (score, unfolded copy, report)."""
    report = {"issues": [], "changes": []}
    sung = sum(len(e.pitches) for e in score.staves[0])
    if not sung and not instrumental:
        raise ValueError("No melody was heard in this recording")
    if instrumental and (melody == "instrumental" or sung < min(12, len(instrumental))):
        if melody == "auto":
            report["changes"].append("No sung melody was heard, so the lead instrument carries the tune")
        score.staves[0], instrumental = instrumental, []
    for bar in score.bars:
        bar.key = simplest_key(bar.key)
    settle_keys(score, score.staves[0] + instrumental)
    if unswing(score, instrumental):
        report["changes"].append("Swung eighths are written straight and marked Swing")
    step = fix_pulse(score, instrumental, pulse)
    fix_bars(score)
    tidy_rhythm(score.staves[0], step)
    tidy_rhythm(instrumental, step)
    moved = fit_octave(score.staves[0])
    if moved:
        report["changes"].append(f"Melody is written {abs(moved)} octave{'s' if abs(moved) > 1 else ''} {'above' if moved > 0 else 'below'} the singer to sit on the staff")
    added = add_fills(score, instrumental, fills)
    if added:
        report["changes"].append(f"{added} instrumental notes fill the bars without singing")
    vamped = trim(score)
    if vamped:
        report["changes"].append(f"The closing vamp is written once; {vamped} more bars of it on the recording are left out")
    tidy_chords(score, step)
    respell(score)
    unfolded = copy.deepcopy(score)
    if form == "folded":
        report["folds"] = fold(score)
    if full:
        for version in (score, unfolded):
            version.staves = [version.staves[0], left_hand(version)]
    report["doubtful_bars"] = [i + 1 for i, b in enumerate(score.bars) if b.doubt]
    odd = [i + 1 for i, b in enumerate(score.bars) if b.length != F(*prevailing(score)) and 0 < i < len(score.bars) - 1]
    if odd:
        report["issues"].append(f"Odd-length bars worth a listen: {', '.join(map(str, odd))}")
    report.update(bars=len(score.bars), bars_unfolded=len(unfolded.bars), key=score.bars[0].key,
                  meter="/".join(map(str, prevailing(score))), bpm=score.bpm,
                  sections=[b.section for b in score.bars if b.section],
                  notes=sum(len(e.pitches) for e in score.staves[0]), chords=len(score.chords))
    return score, unfolded, report
