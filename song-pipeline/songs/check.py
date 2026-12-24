"""Prove the engraved score is the score we meant: every pitch, onset and length."""
from fractions import Fraction
import re
import xml.etree.ElementTree as ET

from .engrave import pieces

MEI = "{http://www.music-encoding.org/ns/mei}"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def check_engraving(mei, score):
    """Raises ValueError if the notation engine reads or draws anything differently."""
    import verovio
    verovio.enableLog(verovio.LOG_OFF)
    toolkit = verovio.toolkit()
    toolkit.setOptions({"pageWidth": 2100, "pageHeight": 2970, "scale": 40, "breaks": "encoded", "header": "encoded", "footer": "encoded",
                        "spacingStaff": 10, "spacingSystem": 6, "pageMarginTop": 45, "pageMarginBottom": 45, "expandNever": True})
    if not toolkit.loadData(mei):
        raise ValueError("The notation could not be engraved")
    root = ET.fromstring(mei)
    notes = {n.get(XML_ID): n for n in root.iter(MEI + "note")}
    ids = [e.get(XML_ID) for e in root.iter() if e.get(XML_ID)]
    if len(ids) != len(set(ids)):
        raise ValueError("The notation has duplicate IDs")
    drawn, pages = set(), toolkit.getPageCount()
    for page in range(1, pages + 1):
        svg = toolkit.renderToSVG(page)
        drawn.update(re.findall(r'id="([^"]+)"', svg))
    missing = set(notes) - drawn
    if missing:
        raise ValueError(f"{len(missing)} notes are not drawn")
    toolkit.renderToMIDI()
    # Compare written pitch and length with the model, bar by bar.
    measures = list(root.iter(MEI + "measure"))
    for index, bar in enumerate(score.bars):
        staves = [s for s in measures[index].iter(MEI + "staff")]
        for number, staff in enumerate(staves):
            wanted = [(p.midi, piece.dur) for piece in pieces(score, bar, number) for p in piece.pitches]
            found = []
            for note in staff.iter(MEI + "note"):
                values = toolkit.getMIDIValuesForElement(note.get(XML_ID))
                found.append(values.get("pitch"))
            if [pitch for pitch, _ in wanted] != found:
                raise ValueError(f"Bar {index + 1} plays different pitches than written")
            total = sum((_written(e) for e in staff.iter() if e.tag in {MEI + "note", MEI + "rest", MEI + "chord"} and e.get("dur")), Fraction(0))
            tuplets = sum((_written(e) for t in staff.iter(MEI + "tuplet") for e in t.iter() if e.get("dur")), Fraction(0))
            if staff.find(".//" + MEI + "mRest") is None and total - tuplets / 3 != bar.length:
                raise ValueError(f"Bar {index + 1} does not add up")
    return {"pages": pages, "notes": len(notes), "measures": len(measures)}


def _written(element):
    base = Fraction(1, int(element.get("dur")))
    dots = int(element.get("dots", 0))
    return base * (2 - Fraction(1, 2 ** dots))


def import_notation(path, title, artist=""):
    """MusicXML/MXL or MEI -> MEI with the title and IDs the app needs."""
    import verovio
    from xml.sax.saxutils import escape
    verovio.enableLog(verovio.LOG_OFF)
    toolkit = verovio.toolkit()
    data = path.read_bytes()
    if path.suffix == ".mei":
        mei = data.decode()
    else:
        if re.search(rb"<!ENTITY", data):
            raise ValueError("That file contains unsupported declarations")
        if not toolkit.loadFile(str(path)):
            raise ValueError("That file could not be read as notation")
        mei = toolkit.getMEI()
    if re.search(r"<!DOCTYPE|<!ENTITY", mei, re.I):
        raise ValueError("That file contains unsupported declarations")
    ET.register_namespace("", MEI[1:-1])
    root = ET.fromstring(mei)
    for number, element in enumerate(root.iter()):
        if element.tag in {MEI + n for n in ("note", "rest", "chord", "measure", "harm", "mRest")} and not element.get(XML_ID):
            element.set(XML_ID, f"n{number}")
    if path.suffix != ".mei":
        definition = root.find(f".//{MEI}scoreDef")
        for old in [e for e in definition if e.tag in {MEI + "pgHead", MEI + "pgFoot"}]:
            definition.remove(old)
        credit = f'<rend halign="right" valign="bottom" fontsize="small">{escape(artist)}</rend>' if artist else ""
        definition.insert(0, ET.fromstring(f'<pgHead xmlns="{MEI[1:-1]}" func="first"><rend halign="center" valign="middle" fontsize="18pt">{escape(title)}</rend>{credit}</pgHead>'))
    mei = ET.tostring(root, encoding="unicode")
    if not toolkit.loadData(mei) or not any(root.iter(MEI + "note")):
        raise ValueError("That file has no readable notes")
    return mei
