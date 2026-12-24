"""Exercise packaged engraving and export dependencies before a release switch."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from .engraving import check
from .exports import annotated_original, FONT
from .reading import transpose_for_reading


def verify():
    if not FONT.is_file() or not FONT.with_name("DejaVu-LICENSE.txt").is_file():
        raise RuntimeError("The release must include its annotation font and license")
    with TemporaryDirectory(prefix="music-release-check-") as scratch:
        pdf, image = Path(scratch) / "original.pdf", Path(scratch) / "original.png"
        with pymupdf.open() as document:
            page = document.new_page(width=400, height=600)
            page.insert_text((40, 40), "Original release protocol")
            page.get_pixmap().save(image)
            document.save(pdf)
        notes = [{"anchor": {"type": "page", "page": 1, "x": .1, "y": .3},
                  "text": "Export ♭9", "font_size": 16, "color": "#2456a3"}]
        for original in (pdf, image):
            before = original.read_bytes()
            content = annotated_original(original, notes)
            with pymupdf.open("pdf", content) as exported:
                if exported.page_count != 1 or "Export ♭9" not in exported[0].get_text():
                    raise RuntimeError("Packaged annotated export failed its content check")
            if original.read_bytes() != before:
                raise RuntimeError("Export changed an original")
    source = Path(__file__).resolve().parents[1] / "fixtures/ii-v-i.mei"
    engraved = check(source.read_text())
    if engraved["notes"] != 216 or engraved["pages"] != 2:
        raise RuntimeError("Packaged engraving failed the supplied-voicing check")
    reading = transpose_for_reading(source.read_text(), 2)
    if reading["base_signature"] != 0 or reading["signature"] != 2 or check(reading["source"])["notes"] != 216:
        raise RuntimeError("Packaged reading transposition failed its notation check")
    return {"pdf_export": True, "image_export": True, "unicode_font": True,
            "originals_unchanged": True, "engraved_notes": 216, "engraved_pages": 2, "reading_transposition": True}


if __name__ == "__main__":
    print(json.dumps(verify()))
