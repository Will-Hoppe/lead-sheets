"""Temporary reading-key changes; canonical sources and revisions stay untouched."""
from copy import deepcopy
from dataclasses import dataclass
import json
import re
import sys
import xml.etree.ElementTree as ET

from .notation import MEI_NAMESPACE, XML_ID, validate_mei

NS = f"{{{MEI_NAMESPACE}}}"
ET.register_namespace("", MEI_NAMESPACE)
LETTERS = "cdefgab"
NATURAL = (0, 2, 4, 5, 7, 9, 11)
ACCIDENTALS = {"n": 0, "s": 1, "f": -1, "ss": 2, "x": 2, "ff": -2, "ts": 3, "tf": -3}
ACCID_CODE = {value: key for key, value in ACCIDENTALS.items() if key != "x" and abs(value) <= 2}
PITCH = r"([A-G])([b#♭♯𝄫𝄪x]{0,4})"
ROOT = re.compile(r"^" + PITCH)
BASS = re.compile(r"/" + PITCH + r"$")
SIG_ATTRIBUTES = ("keysig", "key.sig", "sig")


def signature(element):
    for name in SIG_ATTRIBUTES:
        value = element.get(name)
        if value is not None and (name != "sig" or element.tag == NS + "keySig"):
            if value == "0":
                return 0
            match = re.fullmatch(r"(\d+)([sf])", value)
            if not match:
                raise ValueError("This key signature cannot be transposed automatically.")
            return int(match[1]) * (1 if match[2] == "s" else -1)
    return None


def signature_text(fifths):
    return "0" if not fifths else f"{abs(fifths)}{'s' if fifths > 0 else 'f'}"


def tonic(fifths):
    letter = (4 * fifths) % 7
    pitch = (7 * fifths) % 12
    accidental = (pitch - NATURAL[letter] + 6) % 12 - 6
    return letter, accidental


def initial_signature(root):
    score = root.find(".//" + NS + "scoreDef")
    if score is None:
        return None
    staff = score.find(".//" + NS + "staffDef")
    for element in (staff, score):
        if element is None:
            continue
        result = signature(element)
        if result is not None:
            return result
        key = element.find(NS + "keySig")
        if key is not None and signature(key) is not None:
            return signature(key)
    return None


def interval_for_key(base, target, semitones):
    """Choose the requested key spelling without changing the requested register."""
    old_letter, old_acc = tonic(base)
    new_letter, new_acc = tonic(target)
    old_midi = 60 + NATURAL[old_letter] + old_acc
    new_midi = old_midi + semitones
    octave = (new_midi - NATURAL[new_letter] - new_acc) // 12 - 1
    steps = octave * 7 + new_letter - (4 * 7 + old_letter)
    direction = -1 if steps < 0 or (steps == 0 and semitones < 0) else 1
    degree = abs(steps) % 7
    expected = NATURAL[degree] + 12 * (abs(steps) // 7)
    difference = abs(semitones) - expected
    perfect = degree in {0, 3, 4}
    if difference == 0:
        quality = "P" if perfect else "M"
    elif difference > 0:
        quality = "A" * difference
    elif not perfect and difference == -1:
        quality = "m"
    else:
        quality = "d" * (-difference if perfect else -difference - 1)
    return ("-" if direction < 0 else "") + quality + str(abs(steps) + 1)


def accidental_number(text):
    return sum({"b": -1, "♭": -1, "𝄫": -2, "#": 1, "♯": 1, "𝄪": 2, "x": 2}[character] for character in text)


def chord_pitches(text):
    root, bass = ROOT.match(text), BASS.search(text)
    if root is None:
        return None
    def pitch(match):
        return (NATURAL[LETTERS.index(match[1].lower())] + accidental_number(match[2])) % 12
    return pitch(root), pitch(bass) if bass else None


def optional_parentheses(text):
    opening = "(" if text.startswith("(") else ""
    core = text[len(opening):]
    closing = ")" if core.endswith(")") and core.count(")") > core.count("(") else ""
    return opening, core[:-1] if closing else core, closing


def replace_text(element, text, template=None):
    children = [deepcopy(child) for child in template] if template else []
    for child in list(element):
        element.remove(child)
    element.text = None
    if children:
        element.extend(children)
        for child in children:
            for descendant in child.iter():
                descendant.text = None
                descendant.tail = None
        leaf = next((node for node in element.iter() if node is not element and not len(node) and node.tag != NS + "lb"), element)
        leaf.text = text
    else:
        element.text = text


@dataclass(frozen=True)
class Key:
    original: int
    normalized: int
    steps: int


def key_context(fifths):
    practical = fifths
    while practical > 7:
        practical -= 12
    while practical < -7:
        practical += 12
    return Key(fifths, practical, (fifths - practical) // 12)


def key_accidental(fifths, letter):
    order = "fcgdaeb" if fifths >= 0 else "beadgcf"
    return (1 if fifths >= 0 else -1) * sum(order[index % 7] == letter for index in range(abs(fifths)))


def respell_pitch(letter, accidental, octave, steps):
    old_index = LETTERS.index(letter)
    pitch = (octave + 1) * 12 + NATURAL[old_index] + accidental
    index = octave * 7 + old_index + steps
    new_octave, new_letter = divmod(index, 7)
    new_accidental = pitch - ((new_octave + 1) * 12 + NATURAL[new_letter])
    if new_accidental not in ACCID_CODE:
        raise ValueError("This spelling needs accidentals beyond double sharps/flats.")
    return LETTERS[new_letter], new_accidental, new_octave


def respell_chord(text, steps):
    def replacement(match):
        prefix = "/" if match[0].startswith("/") else ""
        letter, accidental, _ = respell_pitch(match[1].lower(), accidental_number(match[2]), 4, steps)
        symbol = {0: "", 1: "♯", -1: "♭", 2: "𝄪", -2: "𝄫"}[accidental]
        return prefix + letter.upper() + symbol
    return BASS.sub(replacement, ROOT.sub(replacement, text, count=1), count=1)


def normalize_keys(root):
    """Avoid theoretical 8+-accidental keys after a global chromatic shift."""
    state = {"global": key_context(0), "staffs": {}}
    carry = {}
    tied_ends = {tie.get("endid", "").lstrip("#") for tie in root.iter(NS + "tie")}

    def walk(element, staff=None):
        tag = element.tag.removeprefix(NS)
        if tag == "measure":
            carry.clear()
        if tag in {"staff", "staffDef"}:
            staff = element.get("n", staff)
        fifths = signature(element)
        if fifths is not None:
            key = key_context(fifths)
            if staff is None:
                state["global"] = key
                state["staffs"].clear()
            else:
                state["staffs"][staff] = key
            for name in SIG_ATTRIBUTES:
                if element.get(name) is not None and (name != "sig" or tag == "keySig"):
                    element.set(name, signature_text(key.normalized))
            if key.steps:
                for pname_name, accid_name in (("key.pname", "key.accid"), ("pname", "accid")):
                    if element.get(pname_name) and element.get(pname_name) in LETTERS:
                        name, acc, _ = respell_pitch(element.get(pname_name), ACCIDENTALS.get(element.get(accid_name), 0), 4, key.steps)
                        element.set(pname_name, name)
                        if acc:
                            element.set(accid_name, ACCID_CODE[acc])
                        else:
                            element.attrib.pop(accid_name, None)
        key = state["staffs"].get(staff or element.get("staff", "1").split()[0], state["global"])
        if tag == "note" and key.steps and element.get("pname") in LETTERS:
            letter, octave = element.get("pname"), int(element.get("oct"))
            accidental_element = element.find(NS + "accid")
            encoded = element.get("accid.ges") or (accidental_element.get("accid.ges") if accidental_element is not None else None)
            visible = element.get("accid") or (accidental_element.get("accid") if accidental_element is not None else None)
            code = encoded or visible
            if code is not None and code not in ACCIDENTALS:
                raise ValueError("Microtonal accidentals cannot be transposed by this tool.")
            old_accidental = ACCIDENTALS[code] if code is not None else key_accidental(key.original, letter)
            name, accidental, new_octave = respell_pitch(letter, old_accidental, octave, key.steps)
            element.set("pname", name)
            element.set("oct", str(new_octave))
            if element.get("oct.ges"):
                element.set("oct.ges", str(int(element.get("oct.ges")) + new_octave - octave))
            for attribute in ("accid", "accid.ges"):
                element.attrib.pop(attribute, None)
            if accidental_element is None:
                accidental_element = ET.SubElement(element, NS + "accid")
            accidental_element.attrib.pop("accid", None)
            accidental_element.set("accid.ges", ACCID_CODE[accidental])
            slot = (staff, name, new_octave)
            expected = carry.get(slot, key_accidental(key.normalized, name))
            if visible or (accidental != expected and element.get(XML_ID) not in tied_ends):
                accidental_element.set("accid", ACCID_CODE[accidental])
            carry[slot] = accidental
        if tag == "harm" and key.steps:
            replace_text(element, respell_chord("".join(element.itertext()), key.steps))
        if tag == "reh" and re.fullmatch(r"\s*Key:\s*[A-G][♭♯b#]?\s*", "".join(element.itertext())):
            letter, accidental = tonic(key.normalized)
            label = LETTERS[letter].upper() + {-1: "♭", 0: "", 1: "♯"}[accidental]
            replace_text(element, "Key: " + label, list(element))
        for child in list(element):
            walk(child, staff)
    walk(root)


def transpose(source, semitones, target_signature=None):
    details = validate_mei(source)
    if type(semitones) is not int or not -24 <= semitones <= 24:
        raise ValueError("Choose a transposition between -24 and +24 semitones.")
    if target_signature is not None and (type(target_signature) is not int or not -7 <= target_signature <= 7):
        raise ValueError("Choose a supported key signature.")
    root = ET.fromstring(source)
    base = initial_signature(root)
    if target_signature is not None and (base is None or (7 * target_signature - 7 * base - semitones) % 12):
        target_signature = None
    if semitones == 0 and (target_signature is None or target_signature == base):
        return {"source": source, "base_signature": base, "signature": base}
    for element in root.iter():
        if element.tag in {NS + "note", NS + "accid"}:
            for attribute in ("accid", "accid.ges"):
                if element.get(attribute) is not None and element.get(attribute) not in ACCIDENTALS:
                    raise ValueError("Microtonal accidentals cannot be transposed by this tool.")
    harmonies = {}
    keys = {}
    for index, element in enumerate(root.iter()):
        fifths = signature(element)
        if fifths is not None:
            identifier = element.get(XML_ID) or f"reading-key-{index}"
            while not element.get(XML_ID) and identifier in details["ids"]:
                identifier += "_"
            element.set(XML_ID, identifier)
            keys[identifier] = fifths
    first_note = next((note for note in root.iter(NS + "note") if note.get("pname") in LETTERS and note.get("oct")), None)
    if first_note is None:
        raise ValueError("This score has no supported pitched notes to transpose.")
    if not first_note.get(XML_ID):
        identifier = "reading-reference-note"
        while identifier in details["ids"]:
            identifier += "_"
        first_note.set(XML_ID, identifier)
    for index, harmony in enumerate(root.iter(NS + "harm")):
        identifier = harmony.get(XML_ID)
        if not identifier:
            identifier = f"reading-harmony-{index}"
            while identifier in details["ids"]:
                identifier += "_"
            harmony.set(XML_ID, identifier)
        text = "".join(harmony.itertext()).strip()
        opening, core, closing = optional_parentheses(text)
        harmonies[identifier] = (opening, core, closing, list(harmony))
        replace_text(harmony, core)
    interval = interval_for_key(base, target_signature, semitones) if target_signature is not None else str(semitones)
    import verovio
    toolkit = verovio.toolkit()
    toolkit.setOptions({"transpose": interval, "breaks": "encoded", "pageWidth": 2100, "pageHeight": 2970})
    if not toolkit.loadData(ET.tostring(root, encoding="unicode")):
        raise ValueError("This score could not be transposed.")
    result = ET.fromstring(toolkit.getMEI({"scoreBased": True}))
    moved_note = next((note for note in result.iter(NS + "note") if note.get(XML_ID) == first_note.get(XML_ID)), None)
    if moved_note is None:
        raise ValueError("Transposition lost a reference note.")
    diatonic_steps = int(moved_note.get("oct")) * 7 + LETTERS.index(moved_note.get("pname")) - int(first_note.get("oct")) * 7 - LETTERS.index(first_note.get("pname"))
    moved_notes = {note.get(XML_ID): note for note in result.iter(NS + "note")}
    for note in root.iter(NS + "note"):
        if note.get("pname") not in LETTERS or not note.get("oct") or not note.get(XML_ID):
            continue
        moved = moved_notes.get(note.get(XML_ID))
        if moved is None or int(moved.get("oct")) * 7 + LETTERS.index(moved.get("pname")) - int(note.get("oct")) * 7 - LETTERS.index(note.get("pname")) != diatonic_steps:
            raise ValueError("Mixed staff spellings cannot be transposed reliably.")
    fifths_change = 7 * semitones - 12 * diatonic_steps
    # Native MEI export omits zero-valued keysig attributes. Reinsert every
    # encoded key declaration, including cancellations in modulating studies.
    for element in result.iter():
        identifier = element.get(XML_ID)
        if identifier in keys:
            attribute = "sig" if element.tag == NS + "keySig" else "keysig"
            element.set(attribute, signature_text(keys[identifier] + fifths_change))
    normalize_keys(result)
    for harmony in result.iter(NS + "harm"):
        opening, original, closing, style = harmonies[harmony.get(XML_ID)]
        text = "".join(harmony.itertext()).strip()
        before, after = chord_pitches(original), chord_pitches(text)
        if before is not None:
            expected = tuple((pitch + semitones) % 12 if pitch is not None else None for pitch in before)
            if after != expected:
                raise ValueError("A chord label could not be transposed reliably. Edit it into a standard chord symbol first.")
        elif text != original:
            raise ValueError("A nonstandard chord label changed unexpectedly.")
        replace_text(harmony, opening + text + closing, style)
    # Retain the supplied score's metadata rather than native export bookkeeping.
    old_head, new_head = root.find(NS + "meiHead"), result.find(NS + "meiHead")
    if old_head is not None and new_head is not None:
        result.remove(new_head)
        result.insert(0, deepcopy(old_head))
    serialized = ET.tostring(result, encoding="unicode")
    checked = validate_mei(serialized)
    if checked["note"] != details["note"] or not details["ids"].issubset(checked["ids"]):
        raise ValueError("Transposition did not preserve the score's musical objects.")
    return {"source": serialized, "base_signature": base, "signature": initial_signature(result)}


if __name__ == "__main__":
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
        import verovio
        verovio.enableLog(verovio.LOG_OFF)
        payload = json.loads(sys.stdin.read(3 * 1024 * 1024))
        print(json.dumps(transpose(**payload), ensure_ascii=False))
    except Exception as error:
        print(json.dumps({"error": str(error)}))
        raise SystemExit(1)
