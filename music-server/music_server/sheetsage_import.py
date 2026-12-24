"""Explicitly select a SheetSage2 line before single-voice ABC import."""
import copy
from fractions import Fraction
import re
import xml.etree.ElementTree as ET

from .notation import MEI_NAMESPACE, XML_ID, validate_engraved_mei


def harmony_timestamp(measure, harmony, meter_unit):
    if harmony.get("tstamp"):
        return harmony.get("tstamp")
    anchor = harmony.get("startid", "").removeprefix("#")
    position = Fraction(0)
    def events(element):
        for child in element:
            name = child.tag.rsplit("}", 1)[-1]
            if name in {"note", "rest", "chord", "space", "mRest"}:
                yield child
            else:
                yield from events(child)
    layers = measure.findall(f".//{{{MEI_NAMESPACE}}}layer")
    if len(layers) != 1:
        raise ValueError("Expected one harmony source layer")
    for event in events(layers[0]):
        if event.get(XML_ID) == anchor:
            return str(float(1 + position * meter_unit))
        duration = event.get("dur")
        if not duration or not duration.isdigit() or int(duration) == 0:
            raise ValueError("Cannot resolve a harmony timestamp from this rhythm")
        length = Fraction(1, int(duration))
        dots = int(event.get("dots", "0"))
        if not 0 <= dots <= 3:
            raise ValueError("Unsupported dotted duration")
        position += length * sum((Fraction(1, 2 ** i) for i in range(dots + 1)), Fraction(0))
    raise ValueError("Harmony anchor is not a supported musical event")


def select_abc(source: str, part="Vocal"):
    if part not in {"Vocal", "Ins"}:
        raise ValueError("Select Vocal or Ins explicitly")
    if len(source.encode()) > 2 * 1024 * 1024 or "\x00" in source:
        raise ValueError("The transcription is too large or invalid")
    if re.search(r"^\s*%%|\[V:", source, re.M):
        raise ValueError("Unsupported ABC directives or inline voices require explicit review")
    selected, body, voice = [], False, None
    found = False
    for line in source.splitlines():
        match = re.match(r"V:\s*(\S+)(.*)$", line)
        if match:
            name, attributes = match.groups()
            if name not in {"Vocal", "Ins"}:
                raise ValueError("Unknown transcription voice; review the raw ABC")
            # Initial declarations carry clef/name attributes. Body selectors do not.
            if attributes.strip():
                if body:
                    raise ValueError("Unexpected voice declaration in the score body")
                continue
            body = True
            voice = name
            found |= name == part
            continue
        if not body or voice == part:
            selected.append(line)
    if not found:
        raise ValueError("The selected SheetSage2 voice was not found")
    return "\n".join(selected) + "\n"


def import_part(source: str, title: str, part="Vocal"):
    import verovio
    selected = select_abc(source, part)
    # A title is plain metadata, never injected as ABC directives.
    title = " ".join(title.split())[:180] or "Untitled transcription"
    selected = re.sub(r"^T:.*$", lambda _: "T:" + title, selected, count=1, flags=re.M)
    toolkit = verovio.toolkit()
    if not toolkit.loadData(selected):
        raise ValueError("The selected vocal transcription cannot be imported")
    mei = toolkit.getMEI()
    root = ET.fromstring(mei)
    namespace = {"m": MEI_NAMESPACE}
    if len(root.findall(".//m:staffDef", namespace)) != 1:
        raise ValueError("Expected one selected staff after import")
    if part == "Ins":
        # Upstream always attaches harmony to the Vocal line, even when it has
        # rests only. Transfer by measure/timestamp only when measure maps agree.
        harmony_toolkit = verovio.toolkit()
        if not harmony_toolkit.loadData(select_abc(source, "Vocal")):
            raise ValueError("Cannot inspect the source harmony")
        harmony_root = ET.fromstring(harmony_toolkit.getMEI())
        if harmony_root.find(".//m:tuplet", namespace) is not None or harmony_root.find(".//m:tupletSpan", namespace) is not None:
            raise ValueError("Tuplet harmony placement requires review before instrumental import")
        units = {element.get("meter.unit") for element in harmony_root.findall(".//m:scoreDef", namespace) if element.get("meter.unit")}
        if len(units) > 1:
            raise ValueError("Changing beat units requires review before instrumental import")
        original_measures = harmony_root.findall(".//m:measure", namespace)
        selected_measures = root.findall(".//m:measure", namespace)
        if len(original_measures) != len(selected_measures):
            raise ValueError("Instrumental/harmony measure maps differ; review raw ABC")
        meter_unit = int(harmony_root.find(".//m:scoreDef", namespace).get("meter.unit", "4"))
        for index, (original, target) in enumerate(zip(original_measures, selected_measures)):
            if original.get("n") != target.get("n"):
                raise ValueError("Instrumental/harmony measure numbering differs")
            for number, harmony in enumerate(original.findall("m:harm", namespace)):
                timestamp = harmony_timestamp(original, harmony, meter_unit)
                item = copy.deepcopy(harmony)
                for descendant in item.iter():
                    descendant.attrib.pop(XML_ID, None)
                item.set(XML_ID, f"sheetsage-harmony-{index + 1}-{number + 1}")
                item.attrib.pop("startid", None)
                item.set("tstamp", timestamp)
                target.insert(0, item)
    score_definition = root.find(".//m:scoreDef", namespace)
    if score_definition is not None:
        # ABC's title already generates a page header. Replace that generated
        # header rather than adding a second title to the engraving.
        for generated_header in score_definition.findall("m:pgHead", namespace):
            score_definition.remove(generated_header)
        header = ET.Element(f"{{{MEI_NAMESPACE}}}pgHead", {"func": "first"})
        score_definition.insert(0, header)
        heading = ET.SubElement(header, f"{{{MEI_NAMESPACE}}}rend",
                                {"halign": "center", "fontfam": "LilyJAZZ Text", "fontsize": "16pt"})
        heading.text = title
    # Preserve tempo explicitly: the ABC importer warns it does not fully support Q.
    tempo = re.search(r"^Q:1/4=(\d+)\s*$", selected, re.M)
    first_measure = root.find(".//m:measure", namespace)
    if tempo and first_measure is not None:
        value = int(tempo[1])
        if not 20 <= value <= 400:
            raise ValueError("Review the inferred tempo")
        # Native default places tempo below chord symbols. Keep this generated
        # mark above the harmony row; do not change tempo or note timing.
        mark = ET.Element(f"{{{MEI_NAMESPACE}}}tempo", {"staff": "1", "tstamp": "1", "midi.bpm": str(value), "vo": "12"})
        mark.text = "Quarter = " + str(value)
        first_measure.insert(0, mark)
    ET.register_namespace("", MEI_NAMESPACE)
    mei = ET.tostring(root, encoding="unicode")
    details = validate_engraved_mei(mei)
    return selected, mei, {key: len(value) if isinstance(value, set) else value for key, value in details.items()}


if __name__ == "__main__":
    import argparse
    import base64
    import json
    from pathlib import Path
    import verovio
    parser = argparse.ArgumentParser(description="Import a retained SheetSage2 ABC without rerunning inference")
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--title", default="Untitled transcription")
    parser.add_argument("--part", choices=("Vocal", "Ins"), default="Vocal")
    args = parser.parse_args()
    if args.source.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("The notation source is too large")
    selected, mei, details = import_part(args.source.read_text(), args.title, args.part)
    renderer = verovio.toolkit()
    if not renderer.loadData(mei):
        raise ValueError("The validated notation failed MIDI import")
    midi = base64.b64decode(renderer.renderToMIDI(), validate=True)
    if not midi.startswith(b"MThd") or len(midi) > 2 * 1024 * 1024:
        raise ValueError("The renderer did not produce a supported MIDI file")
    for name, data in [("selected.abc", selected.encode()), ("score.mei", mei.encode()), ("score.mid", midi)]:
        with (args.output / name).open("xb") as target:
            target.write(data)
    print(json.dumps(details))
