"""Flatten our text labels into a derivative PDF; leave the original untouched."""
from pathlib import Path
import pymupdf

from .errors import MusicError

FONT = Path(__file__).resolve().parents[2] / "public/music/fonts/DejaVuSans.ttf"


def annotated_original(path: Path, notes: list[dict]) -> bytes:
    original = pymupdf.open(path)
    try:
        if original.is_pdf:
            document = original
        else:
            document = pymupdf.open("pdf", original.convert_to_pdf())
        try:
            font = pymupdf.Font(fontfile=str(FONT))
            for item in notes:
                anchor = item["anchor"]
                if anchor["type"] != "page" or not 1 <= anchor["page"] <= document.page_count:
                    raise MusicError(409, "annotation_review", "Review this annotation's page before exporting.")
                page = document[anchor["page"] - 1]
                # The browser's reference label size is defined on an 840px page.
                size = item["font_size"] * page.rect.width / 840
                x, y = anchor["x"] * page.rect.width, anchor["y"] * page.rect.height
                color = tuple(int(item["color"][offset:offset + 2], 16) / 255 for offset in (1, 3, 5))
                lines = item["text"].split("\n")
                if y + len(lines) * size * 1.2 > page.rect.height or any(x + font.text_length(line, fontsize=size) > page.rect.width for line in lines):
                    raise MusicError(422, "annotation_overflow", "An annotation extends beyond its printed page. Move or resize it before exporting.")
                page.insert_font(fontname="MusicAnnotation", fontfile=str(FONT))
                for index, line in enumerate(lines):
                    if any(not font.has_glyph(ord(character)) for character in line if not character.isspace()):
                        raise MusicError(422, "unsupported_annotation_text", "An annotation contains a character this export font cannot display.")
                    # Browser coordinates refer to the displayed (possibly rotated)
                    # page. Write in the page's native coordinate space.
                    position = pymupdf.Point(x, y + size * (.94 + 1.2 * index)) * page.derotation_matrix
                    page.insert_text(position, line, fontsize=size, fontname="MusicAnnotation", color=color, rotate=(360 - page.rotation) % 360, overlay=True)
            document.subset_fonts()
            return document.tobytes(garbage=3, deflate=True)
        finally:
            if document is not original:
                document.close()
    finally:
        original.close()
