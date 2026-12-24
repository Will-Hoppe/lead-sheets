"""Bounded validation/rendering of imported originals; never modifies their bytes."""

from pathlib import Path

import pymupdf

from .errors import MusicError

MAX_DOCUMENT_PAGES = 200
MAX_IMAGE_PIXELS = 40_000_000


def image_dimensions(path: Path, kind: str):
    """Read only image headers before asking a decoder to allocate pixels."""
    with path.open("rb") as image:
        if kind == "png":
            header = image.read(24)
            if len(header) != 24 or header[12:16] != b"IHDR":
                raise ValueError("Invalid PNG header")
            return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")
        image.seek(2)
        while True:
            marker = image.read(1)
            if not marker:
                raise ValueError("Missing JPEG dimensions")
            if marker != b"\xff":
                raise ValueError("Invalid JPEG marker")
            code = image.read(1)
            while code == b"\xff":
                code = image.read(1)
            if not code or code in {b"\xda", b"\xd9"}:
                raise ValueError("Missing JPEG dimensions")
            if code[0] in {0x01, 0xD8, *range(0xD0, 0xD8)}:
                continue
            length = int.from_bytes(image.read(2), "big")
            if length < 2:
                raise ValueError("Invalid JPEG segment")
            if code[0] in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                dimensions = image.read(5)
                if len(dimensions) != 5:
                    raise ValueError("Invalid JPEG dimensions")
                return int.from_bytes(dimensions[3:5], "big"), int.from_bytes(dimensions[1:3], "big")
            image.seek(length - 2, 1)


def inspect_document(path: Path) -> dict:
    with path.open("rb") as source:
        header = source.read(16)
    if header.startswith(b"%PDF-"):
        mime, kind = "application/pdf", "pdf"
    elif header.startswith(b"\x89PNG\r\n\x1a\n"):
        mime, kind = "image/png", "png"
    elif header.startswith(b"\xff\xd8\xff"):
        mime, kind = "image/jpeg", "jpeg"
    else:
        raise MusicError(415, "unsupported_document", "Choose a PDF, PNG, or JPEG file.")
    try:
        if kind != "pdf":
            width, height = image_dimensions(path, kind)
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise MusicError(400, "image_size", "Please resize this image to under 40 megapixels.")
        with pymupdf.open(path, filetype=kind) as document:
            if document.needs_pass:
                raise MusicError(400, "encrypted_pdf", "Please unlock this PDF before uploading it.")
            if document.page_count < 1 or document.page_count > MAX_DOCUMENT_PAGES:
                raise MusicError(400, "page_limit", "A score must have between 1 and 200 pages.")
            sizes = []
            for page in document:
                rect = page.rect
                if rect.is_empty or rect.is_infinite or rect.width > 20000 or rect.height > 20000:
                    raise MusicError(400, "page_size", "This document has an unsupported page size.")
                sizes.append({"width": rect.width, "height": rect.height})
            return {"mime": mime, "kind": "static", "pages": sizes}
    except MusicError:
        raise
    except Exception as error:
        raise MusicError(400, "invalid_document", "This file could not be read as a score.") from error


def page_image(path: Path, page: int, output: Path, width: int = 1400):
    with pymupdf.open(path) as document:
        if page < 1 or page > document.page_count:
            raise MusicError(404, "page_not_found", "This page is unavailable.")
        selected = document[page - 1]
        scale = min(width / selected.rect.width, 2.5)
        selected.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).save(output)
