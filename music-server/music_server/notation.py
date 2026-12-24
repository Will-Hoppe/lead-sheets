"""Validate semantic notation without replacing it with a renderer round-trip."""

import re
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET


MEI_NAMESPACE = "http://www.music-encoding.org/ns/mei"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"
MAX_SOURCE_BYTES = 2 * 1024 * 1024


def validate_mei(source: str) -> dict:
    if not isinstance(source, str) or len(source.encode()) > MAX_SOURCE_BYTES:
        raise ValueError("The notation source is too large.")
    if re.search(r"<!DOCTYPE|<!ENTITY", source, re.I):
        raise ValueError("External XML declarations are not allowed.")
    try:
        root = ET.fromstring(source)
    except ET.ParseError as error:
        raise ValueError("The notation source is not valid XML.") from error
    if root.tag != f"{{{MEI_NAMESPACE}}}mei":
        raise ValueError("The editable source must be an MEI score.")
    ids = set()
    counts = {"measure": 0, "note": 0, "staff": 0}
    elements = list(root.iter())
    if len(elements) > 50000:
        raise ValueError("The notation source contains too many elements.")
    for element in elements:
        local = element.tag.rsplit("}", 1)[-1]
        if local in {"graphic", "svg", "include", "script", "iframe"}:
            raise ValueError("Editable scores must contain notation, not embedded images or scripts.")
        for attribute, value in element.attrib.items():
            name = attribute.rsplit("}", 1)[-1].lower()
            if name.startswith("on") or name in {"href", "src"} or (name == "target" and not value.startswith("#")):
                raise ValueError("External notation resources are not allowed.")
        identifier = element.get(XML_ID)
        if identifier:
            if identifier in ids or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,159}", identifier):
                raise ValueError("Notation element IDs must be unique and valid.")
            ids.add(identifier)
        if local in counts:
            counts[local] += 1
    if counts["measure"] == 0 or counts["note"] == 0:
        raise ValueError("The score must contain measures and musical notes.")
    return {**counts, "ids": ids}


def validate_engraved_mei(source: str) -> dict:
    details = validate_mei(source)
    try:
        result = subprocess.run([sys.executable, "-m", "music_server.engraving"], input=source.encode(), capture_output=True, timeout=30, cwd=Path(__file__).resolve().parents[1])
    except subprocess.TimeoutExpired as error:
        raise ValueError("This notation took too long to engrave. Try a smaller corrected score.") from error
    if result.returncode:
        raise ValueError("This notation could not be fully engraved. Ask for a corrected preview.")
    details["rendered_ids"] = set(json.loads(result.stdout)["rendered_ids"])
    return details
