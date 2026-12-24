"""Native engraving check in a short-lived process, separate from HTTP serving."""
import json
import sys
import xml.etree.ElementTree as ET

import verovio

from .notation import validate_mei, XML_ID, MEI_NAMESPACE


def check(source: str):
    details = validate_mei(source)
    root = ET.fromstring(source)
    notes = root.findall(f".//{{{MEI_NAMESPACE}}}note")
    if any(not note.get(XML_ID) for note in notes):
        raise ValueError("Generated notes need stable musical IDs")
    expected = {note.get(XML_ID) for note in notes}
    toolkit = verovio.toolkit()
    toolkit.setOptions({"pageWidth": 2100, "pageHeight": 2970, "scale": 40, "breaks": "encoded"})
    if not toolkit.loadData(source) or not 1 <= toolkit.getPageCount() <= 200:
        raise ValueError("The notation cannot fit a supported print layout")
    visible = set()
    anchors = set()
    for number in range(1, toolkit.getPageCount() + 1):
        svg = ET.fromstring(toolkit.renderToSVG(number))
        visible.update(element.get("id") for element in svg.iter() if "note" in element.get("class", "").split())
        anchors.update(element.get("id") for element in svg.iter()
                       if element.get("id") in details["ids"]
                       and any(child.tag.rsplit("}", 1)[-1] in {"path", "use", "text", "line", "polygon", "polyline", "circle", "ellipse"} for child in element.iter()))
    if not expected.issubset(visible):
        raise ValueError("Some musical notes are missing from the engraved pages")
    return {"pages": toolkit.getPageCount(), "notes": details["note"], "rendered_ids": sorted(anchors)}


if __name__ == "__main__":
    try:
        print(json.dumps(check(sys.stdin.read(2 * 1024 * 1024 + 1))))
    except Exception:
        print(json.dumps({"error": "The generated notation failed its engraving check"}))
        raise SystemExit(1)
