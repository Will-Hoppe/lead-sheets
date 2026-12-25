"""Merge two independent hearings of a song into one better transcription.

The model sometimes drops a beat (one 3/4 bar in a 4/4 song) or slips the
barline so chords change mid-bar. It rarely slips in the same place twice, so
bars are lined up by harmony and melody and the steadier version of each is kept.
"""
import copy
from fractions import Fraction

from .arrange import _features, _melody_match, _same, prevailing
from .model import Event, Score, chord_parts

F = Fraction


def _root(label):
    parts = chord_parts(label) if label else None
    return parts[0] if parts else None


def bar_costs(score):
    """0 for a bar that sits right; more when its length or its chord changes look slipped."""
    main, costs = F(*prevailing(score)), []
    previous = None
    for index, bar in enumerate(score.bars):
        cost = 0.0 if bar.length == main or index in (0, len(score.bars) - 1) else 2.0
        changes = []
        for at, label in score.chords_in(bar):
            if label != previous:
                changes.append(at - bar.start)
            previous = label
        late = [c for c in changes if c > F(1, 16)]
        if late and not any(c <= F(1, 16) for c in changes) and bar.end - bar.start - late[-1] > F(1, 8):
            cost += 1.0
        costs.append(cost)
    return costs


def slips(score):
    costs = bar_costs(score)
    return sum(costs) / max(len(costs), 1)


def align(first, second):
    """Pairs of bar numbers (either side None for a bar only one hearing has), with a likeness."""
    a, b = _features(first), _features(second)
    roots_a, roots_b = [[_root(x) for x in r[1]] for r in a], [[_root(x) for x in r[1]] for r in b]
    gap = -.45
    likeness = {}

    def alike(i, j):
        if (i, j) not in likeness:
            harmony = _same(roots_a[i], roots_b[j]) if roots_a[i] and roots_b[j] else 0
            silent = not any(x is not None for x in a[i][2]) and not any(x is not None for x in b[j][2])
            likeness[i, j] = harmony, None if silent else _melody_match(a[i][2], b[j][2])
        harmony, melody = likeness[i, j]
        return harmony + (melody if melody is not None else .4) - .9

    rows, columns = len(a) + 1, len(b) + 1
    best = [[0.0] * columns for _ in range(rows)]
    step = [[None] * columns for _ in range(rows)]
    for i in range(1, rows):
        best[i][0], step[i][0] = i * gap, "a"
    for j in range(1, columns):
        best[0][j], step[0][j] = j * gap, "b"
    for i in range(1, rows):
        for j in range(1, columns):
            best[i][j], step[i][j] = max((best[i - 1][j - 1] + alike(i - 1, j - 1), "both"),
                                         (best[i - 1][j] + gap, "a"), (best[i][j - 1] + gap, "b"))
    i, j, path = len(a), len(b), []
    while i or j:
        kind = step[i][j]
        if kind == "both":
            i, j = i - 1, j - 1
            harmony, melody = likeness[i, j]
            path.append((i, j, harmony, melody))
        elif kind == "a":
            i -= 1
            path.append((i, None, 0, 0))
        else:
            j -= 1
            path.append((None, j, 0, 0))
    return path[::-1]


def _agrees(pair):
    return pair[0] is not None and pair[1] is not None and pair[2] >= .5 and (pair[3] is None or pair[3] >= .5)


def combine(first, second):
    """Each hearing is (score, instrumental events). Returns (score, instrumental, facts)."""
    a, b = first[0], second[0]
    path = align(a, b)
    both = [p for p in path if p[0] is not None and p[1] is not None]
    voiced = [p[3] for p in both if p[3] is not None]
    longest = max(len(a.bars), len(b.bars))
    facts = {"chords_agree": round(sum(p[2] for p in both) / longest, 2),
             "melody_agrees": round(sum(voiced) / max(len(voiced) + longest - len(both), 1), 2), "bars_from_second": 0}
    same_pulse = prevailing(a) == prevailing(b) and a.bpm and b.bpm and abs(a.bpm / b.bpm - 1) < .1
    if not same_pulse:
        better = second if slips(b) + .1 < slips(a) else first
        facts["bars_from_second"] = len(b.bars) if better is second else 0
        facts["pulse_differs"] = True
        chosen = copy.deepcopy(better)
        agreed = {p[0 if better is first else 1] for p in path if _agrees(p)}
        for index, bar in enumerate(chosen[0].bars):
            bar.doubt = index not in agreed
        return chosen[0], chosen[1], facts
    costs_a, costs_b = bar_costs(a), bar_costs(b)
    plan, index = [], 0                                       # (which hearing, bar number, doubtful)
    while index < len(path):
        pair = path[index]
        if _agrees(pair):
            use_b = costs_a[pair[0]] > costs_b[pair[1]]
            plan.append((1, pair[1], False) if use_b else (0, pair[0], False))
            index += 1
            continue
        stop = index
        while stop < len(path) and not _agrees(path[stop]):
            stop += 1
        from_a = [p[0] for p in path[index:stop] if p[0] is not None]
        from_b = [p[1] for p in path[index:stop] if p[1] is not None]
        cost_a, cost_b = sum(costs_a[n] for n in from_a), sum(costs_b[n] for n in from_b)
        if from_b and (cost_b + .5 < cost_a or not from_a and len(from_b) % 2 == 0 and cost_b == 0):
            plan += [(1, n, True) for n in from_b]
        elif not from_b and all(costs_a[n] >= 2 and not a.events_in(a.bars[n]) for n in from_a):
            pass                                              # a silent odd bar that only one hearing has is a slip
        else:
            plan += [(0, n, True) for n in from_a]
        index = stop
    score, instrumental = _splice(plan, first, second)
    facts["bars_from_second"] = sum(which for which, _, _ in plan)
    return score, instrumental, facts


def _splice(plan, first, second):
    hearings, at = (first, second), F(0)
    result, extra = Score(bpm=first[0].bpm, title=first[0].title, artist=first[0].artist), []
    before = None
    # Section names come from one hearing only; mixing two sets makes nonsense of the form.
    main = 0 if sum(which == 0 for which, _, _ in plan) * 2 >= len(plan) else 1
    names = _section_map(hearings[main][0])
    section = None
    for which, number, doubt in plan:
        score, instrumental = hearings[which]
        source = score.bars[number]
        bar = copy.copy(source)
        bar.start, bar.doubt = at, doubt
        name = names[number] if which == main else section
        bar.section = name if name != section or (which == main and source.section) else None
        section = name
        for events, target in ((score.staves[0], result.staves[0]), (instrumental, extra)):
            for event in events:
                if event.start >= source.end or event.end <= source.start:
                    continue
                start, end = max(event.start, source.start), min(event.end, source.end)
                last = target[-1] if target else None
                if event.start < source.start and last and last.end == at + start - source.start and \
                        [p.midi for p in last.pitches] == [p.midi for p in event.pitches]:
                    last.dur += end - start                     # still the same held note
                else:
                    target.append(Event(at + start - source.start, end - start, event.pitches))
        here = [(at + when - source.start, label) for when, label in score.chords_in(source)]
        if not here or here[0][0] != at:
            sounding = [label for when, label in score.chords if when < source.start]
            if sounding and before != (which, number - 1):
                here.insert(0, (at, sounding[-1]))
        result.chords += here
        result.bars.append(bar)
        before = which, number
        at += source.length
    return result, extra


def _section_map(score):
    names, name = [], None
    for bar in score.bars:
        name = bar.section or name
        names.append(name)
    return names
