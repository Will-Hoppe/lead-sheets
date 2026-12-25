"""Turn a Score into clean MEI in the owner's lead-sheet style."""
from dataclasses import dataclass
from fractions import Fraction
import re
from xml.sax.saxutils import escape

from .model import parse_key, signature_alters

F = Fraction
WHOLE = {F(1): ("1", 0), F(1, 2): ("2", 0), F(1, 4): ("4", 0), F(1, 8): ("8", 0), F(1, 16): ("16", 0), F(1, 32): ("32", 0),
         F(3, 2): ("1", 1), F(3, 4): ("2", 1), F(3, 8): ("4", 1), F(3, 16): ("8", 1), F(3, 32): ("16", 1), F(1, 64): ("64", 0)}
SYSTEMS_PER_PAGE = 10
LYRIC_COLOR = "#8a8f8b"      # there when you look for it, quiet when you read the notes


@dataclass
class Piece:
    start: Fraction
    dur: Fraction
    pitches: tuple
    tie: bool = False
    tuplet: int | None = None
    lyric: str = ""
    held: bool = False         # carries on a note that already started


def compound(meter):
    return meter[1] >= 8 and meter[0] > 3 and meter[0] % 3 == 0


def split(at, dur, meter, *, rest=False):
    """Split a span inside one bar so that every beat a player counts stays visible."""
    bar = F(*meter)

    def walk(start, size, low, high, parts):
        if size <= 0:
            return []
        whole = start == low and start + size == high
        region = high - low
        edges = [low + region * n / parts for n in range(1, parts)]
        inside = [e for e in edges if start < e < start + size]
        if not inside:
            if parts == 1:
                return [(start, size)]
            bounds = [low, *edges, high]
            index = next(i for i in range(parts) if bounds[i] <= start < bounds[i + 1])
            return walk(start, size, bounds[index], bounds[index + 1], divide(bounds[index + 1] - bounds[index]))
        legal = size in WHOLE
        if whole and legal:
            return [(start, size)]
        aligned = start == low or start + size == high
        if rest:
            keep = legal and start == low and size in {F(1, 2), F(3, 8)} and region > size and WHOLE[size][1] == int(compound(meter))
        elif parts == 3 or region > F(1, 2):
            keep = legal and aligned                      # dotted half, half in 3/4
        else:
            middle = start + size / 2 == low + region / 2  # eighth-quarter-eighth
            keep = legal and (aligned or middle)
        if keep:
            return [(start, size)]
        edge = min(inside, key=lambda e: (abs(e - (low + high) / 2), e))
        return walk(start, edge - start, low, high, parts) + walk(edge, start + size - edge, low, high, parts)

    def divide(region):
        if region <= F(1, 64):
            return 1
        if compound(meter) and region == F(3, meter[1]):
            return 3
        return 2

    if at == 0 and dur == bar and dur in WHOLE:
        return [(at, dur)]
    if compound(meter):
        top = meter[0] // 3
    elif meter[0] % 2 and meter[0] > 1:
        top = meter[0]
    else:
        top = 2
    return walk(at, dur, F(0), bar, top)


def pieces(score, bar, staff=0, breaks=()):
    """The written notes and rests of one bar, ties included."""
    found, at = [], bar.start
    offset = F(*bar.meter) - bar.length if bar is score.bars[0] else F(0)  # a pickup ends on the barline

    def emit(start, end, pitches, tie, tuplet=None):
        if tuplet is not None:
            found.append(Piece(start, end - start, pitches, tie, tuplet))
            return
        cuts = [start, *sorted(b for b in breaks if start < b < end), end]
        spans = [span for a, b in zip(cuts, cuts[1:])
                 for span in split(a - bar.start + offset, b - a, bar.meter, rest=not pitches)]
        for index, (begin, size) in enumerate(spans):
            found.append(Piece(begin + bar.start - offset, size, pitches, bool(pitches) and (tie or index < len(spans) - 1)))

    everything = score.staves[staff]
    for index, event in enumerate(everything):
        if event.end <= bar.start or event.start >= bar.end:
            continue
        start, end = max(event.start, bar.start), min(event.end, bar.end)
        if start > at:
            emit(at, start, (), False)
        following = everything[index + 1] if index + 1 < len(everything) else None
        first = len(found)
        emit(start, end, event.pitches, event.end > bar.end or bool(following and following.joined), event.tuplet)
        for number, piece in enumerate(found[first:]):
            piece.held = bool(number) or start > event.start or event.joined
            piece.lyric = "" if piece.held else event.lyric
        at = end
    if at < bar.end:
        emit(at, bar.end, (), False)
    return found


def _beam_spans(meter):
    if compound(meter):
        return F(3, meter[1])
    return F(1, 4) if meter[1] <= 4 else F(1, meter[1]) * meter[0]


def layout(score):
    """Bars per line: four where they fit comfortably, fewer when they are busy."""
    weights = []
    for bar in score.bars:
        notes = max(len(pieces(score, bar, s)) for s in range(len(score.staves)))
        weights.append(max(notes, 2.5 * len(score.chords_in(bar)), 3) + 1.5)
    breaks, index = [], 0
    while index < len(score.bars):
        stop = index + 1
        while stop < len(score.bars) and not score.bars[stop].section and not score.bars[stop].repeat_start:
            stop += 1
        block = stop - index
        for size in (4, 3, 2, 1):
            if size == 3 and block % 3:
                continue
            lines = [weights[i:min(i + size, stop)] for i in range(index, stop, size)]
            if size == 1 or max(map(sum, lines)) <= 42:
                break
        starts = list(range(index, stop, size))
        if len(starts) > 1 and stop - starts[-1] == 1 and size > 1 and sum(weights[starts[-2]:stop]) <= 46:
            starts.pop()                                      # no lonely last bar
        breaks += starts
        index = stop
    # Two very short neighbouring sections can share a line.
    merged = [0]
    for start in breaks[1:]:
        upcoming = next((b for b in breaks if b > start), len(score.bars))
        if upcoming - merged[-1] <= 4 and sum(weights[merged[-1]:upcoming]) <= 42 and not score.bars[start].repeat_start:
            continue
        merged.append(start)
    return merged


def to_mei(score):
    alters_key = parse_key(score.bars[0].key)[2]
    keysig = lambda value: "0" if value == 0 else f"{abs(value)}{'s' if value > 0 else 'f'}"
    grand = len(score.staves) > 1
    breaks = layout(score)
    systems = {start: number for number, start in enumerate(breaks)}
    per_page = 5 if grand else SYSTEMS_PER_PAGE
    title = escape(score.title or "Untitled")
    credit = f'<rend halign="right" valign="bottom" fontsize="small">{escape(score.artist)}</rend>' if score.artist else ""
    pace = ", ".join(filter(None, [score.feel, f"{score.bpm} bpm" if score.bpm else ""]))
    if pace:
        credit = f'<rend halign="left" valign="bottom" fontsize="small">{escape(pace)}</rend>' + credit
    first = score.bars[0]
    out = [f'''<?xml version="1.0" encoding="UTF-8"?>
<mei xmlns="http://www.music-encoding.org/ns/mei" meiversion="5.0"><meiHead><fileDesc><titleStmt><title>{title}</title>{f"<respStmt><persName>{escape(score.artist)}</persName></respStmt>" if score.artist else ""}</titleStmt><pubStmt/></fileDesc></meiHead>
<music><body><mdiv><score><scoreDef meter.count="{first.meter[0]}" meter.unit="{first.meter[1]}" key.sig="{keysig(alters_key)}"{f' midi.bpm="{score.bpm}"' if score.bpm else ''}><pgHead func="first"><rend halign="center" valign="middle" fontsize="18pt">{title}</rend>{credit}</pgHead>''']
    staff_defs = '<staffDef n="1" lines="5" clef.shape="G" clef.line="2"/>'
    if grand:
        out[0] += f'<staffGrp symbol="brace" bar.thru="true">{staff_defs}<staffDef n="2" lines="5" clef.shape="F" clef.line="4"/></staffGrp></scoreDef><section>'
    else:
        out[0] += f"<staffGrp>{staff_defs}</staffGrp></scoreDef><section>"
    previous, open_ending, pending, ties, mid_word = first, None, {}, {}, [False]
    number = 0 if first.length < F(*first.meter) else 1
    for index, bar in enumerate(score.bars):
        name = f"m{index + 1}"
        before = score.bars[index - 1] if index else None
        following = score.bars[index + 1] if index + 1 < len(score.bars) else None
        starts_ending = bar.ending and (not before or before.ending != bar.ending or before.repeat_end)
        if open_ending and (not bar.ending or starts_ending):
            out.append("</ending>")
            open_ending = None
        if index and index in systems:
            out.append("<pb/>" if systems[index] % per_page == 0 else "<sb/>")
        if bar.meter != previous.meter or bar.key != previous.key:
            change = ""
            if bar.meter != previous.meter:
                change += f' meter.count="{bar.meter[0]}" meter.unit="{bar.meter[1]}"'
            if bar.key != previous.key:
                change += f' key.sig="{keysig(parse_key(bar.key)[2])}"'
            out.append(f"<scoreDef{change}/>")
        if starts_ending:
            open_ending = bar.ending
            out.append(f'<ending n="{bar.ending}" xml:id="ending{index + 1}">')
        sides = ' left="rptstart"' if bar.repeat_start else ""
        if bar.repeat_end:
            sides += ' right="rptend"'
        elif following is None:
            sides += ' right="end"'
        elif following.section and not following.repeat_start:
            sides += ' right="dbl"'
        partial = ' metcon="false"' if bar.length < F(*bar.meter) else ""
        body = [f'<measure n="{number}" xml:id="{name}"{sides}{partial}>']
        number += 1
        unit = bar.meter[1]
        stamp = lambda at: f"{float((at - bar.start) * unit) + 1:g}"
        if index == 0 and score.bpm:
            # Printed in the heading, where it cannot collide with labels or chords.
            body.append(f'<tempo xml:id="tempo1" staff="1" tstamp="1" midi.bpm="{score.bpm}" visible="false"/>')
        if bar.section:
            body.append(f'<reh xml:id="{name}-section" staff="1" tstamp="1" place="above" ho="-9" vo="3">{escape(bar.section)}</reh>')
        for order, (at, label) in enumerate(score.chords_in(bar)):
            aside = ' ho="3"' if starts_ending and at == bar.start else ""        # clear of the ending's number
            body.append(f'<harm xml:id="{name}-h{order + 1}" staff="1" tstamp="{stamp(at)}" place="above"{aside}>{escape(label)}</harm>')
        for staff in range(len(score.staves)):
            content = _layer(score, bar, staff, name, pending, ties, mid_word)
            body.append(f'<staff n="{staff + 1}"><layer n="1">{content}</layer></staff>')
        body.append(f"<!--ties {name}--></measure>")
        out.append("".join(body))
        previous = bar
    if open_ending:
        out.append("</ending>")
    out.append("</section></score></mdiv></body></music></mei>")
    # A tie belongs to the bar where it starts, which is known only once it lands.
    return re.sub(r"<!--ties (m\d+)-->", lambda match: "".join(ties.get(match[1], [])), "\n".join(out))


def _layer(score, bar, staff, name, pending, ties, mid_word):
    written = pieces(score, bar, staff)
    prefix = f"{name}-" if staff == 0 else f"{name}-s{staff + 1}-"
    if all(not p.pitches for p in written):
        return f'<mRest xml:id="{prefix}r1"/>' if bar.length == F(*bar.meter) else \
            "".join(_rest(p, f"{prefix}r{i + 1}") for i, p in enumerate(written))
    alters = signature_alters(parse_key(bar.key)[2])
    state, items = {}, []
    for index, piece in enumerate(written):
        identifier = f"{prefix}{index + 1}"
        if not piece.pitches:
            items.append((piece, _rest(piece, identifier)))
            pending.pop(staff, None)
            continue
        incoming = pending.pop(staff, {})
        value = piece.dur * F(3, 2) if piece.tuplet is not None else piece.dur
        if value not in WHOLE:
            raise ValueError(f"Bar {bar.start}: a note length of {value} cannot be written")
        dur, dots = WHOLE[value]
        rhythm = f' dur="{dur}"' + (f' dots="{dots}"' if dots else "")
        notes, outgoing, verse = [], {}, ""
        if piece.lyric and staff == 0:
            starts, goes_on = not mid_word[0], piece.lyric.endswith("-")
            position = {(True, True): "i", (False, True): "m", (False, False): "t"}.get((starts, goes_on))
            place = f' wordpos="{position}"' + (' con="d"' if goes_on else "") if position else ""
            verse = f'<verse xml:id="{identifier}-v" n="1" color="{LYRIC_COLOR}"><syl xml:id="{identifier}-syl"{place}>{escape(piece.lyric.rstrip("-"))}</syl></verse>'
            mid_word[0] = goes_on
        for order, pitch in enumerate(piece.pitches):
            note = identifier if len(piece.pitches) == 1 else f"{identifier}-{order + 1}"
            place = pitch.letter, pitch.octave
            tied = pitch.midi in incoming
            sounding = state.get(place, alters.get(pitch.letter, 0))
            accidental = {2: "x", 1: "s", 0: "n", -1: "f", -2: "ff"}[pitch.alter]
            if sounding != pitch.alter and not tied:
                state[place] = pitch.alter
                mark = f' accid="{accidental}"'
            else:
                mark = f' accid.ges="{accidental}"' if pitch.alter else ""
            if tied:
                origin = incoming[pitch.midi]
                ties.setdefault(origin.split("-")[0], []).append(f'<tie xml:id="{note}-tie" startid="#{origin}" endid="#{note}"/>')
            if piece.tie:
                outgoing[pitch.midi] = note
            length = rhythm if len(piece.pitches) == 1 else ""
            notes.append(f'<note xml:id="{note}" pname="{pitch.letter.lower()}" oct="{pitch.octave}"{length}{mark}' + (f">{verse}</note>" if verse and len(piece.pitches) == 1 else "/>"))
        pending[staff] = outgoing
        items.append((piece, notes[0] if len(notes) == 1 else f'<chord xml:id="{identifier}"{rhythm}>{"".join(notes)}{verse}</chord>'))
    return _group(items, bar, prefix)


def _rest(piece, identifier):
    value = piece.dur * F(3, 2) if piece.tuplet is not None else piece.dur
    dur, dots = WHOLE[value]
    return f'<rest xml:id="{identifier}" dur="{dur}"' + (f' dots="{dots}"' if dots else "") + "/>"


def _group(items, bar, prefix):
    """Beam by the beat, and join two beats of plain eighths in simple meters."""
    span, out, index = _beam_spans(bar.meter), [], 0
    beamable = lambda p: p.pitches and p.dur * (F(3, 2) if p.tuplet is not None else 1) < F(1, 4)
    while index < len(items):
        piece = items[index][0]
        if piece.tuplet is not None:
            stop = index
            while stop < len(items) and items[stop][0].tuplet == piece.tuplet:
                stop += 1
            inner = "".join(x for _, x in items[index:stop])
            if all(beamable(p) for p, _ in items[index:stop]) and stop - index > 1:
                inner = f"<beam>{inner}</beam>"
            out.append(f'<tuplet xml:id="{prefix}t{index + 1}" num="3" numbase="2">{inner}</tuplet>')
            index = stop
            continue
        if not beamable(piece):
            out.append(items[index][1])
            index += 1
            continue

        def run(size):
            window = (piece.start - bar.start) // size
            stop = index
            while stop < len(items) and beamable(items[stop][0]) and items[stop][0].tuplet is None and \
                    (items[stop][0].start - bar.start) // size == window:
                stop += 1
            return stop

        stop = run(span)
        if span == F(1, 4) and bar.meter[0] % 2 == 0:
            wide = run(F(1, 2))
            if all(p.dur == F(1, 8) for p, _ in items[index:wide]) and (piece.start - bar.start) % F(1, 2) == 0:
                stop = max(stop, wide)
        inner = "".join(x for _, x in items[index:stop])
        out.append(f"<beam>{inner}</beam>" if stop - index > 1 else inner)
        index = stop
    return "".join(out)
