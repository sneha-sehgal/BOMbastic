from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import fitz
import numpy as np

MAX_RENDER_DIMENSION = 6000


@dataclass
class PageInfo:
    number: int
    width: float
    height: float
    has_text: bool
    words: list[tuple]


@dataclass(frozen=True)
class EmbeddedPageImage:
    image: np.ndarray
    rect: tuple[float, float, float, float]
    dpi: float


def inspect_pdf(path: Path, max_pages: int) -> list[PageInfo]:
    try:
        document = fitz.open(path)
    except Exception as exc:
        raise ValueError(f"Unable to read PDF: {exc}") from exc
    if document.page_count == 0:
        raise ValueError("The PDF contains no pages")
    if document.page_count > max_pages:
        raise ValueError(f"PDF has {document.page_count} pages; the limit is {max_pages}")
    pages = []
    for index, page in enumerate(document):
        words = page.get_text("words")
        usable = [word[4] for word in words if len(word) > 4 and any(char.isalnum() for char in word[4])]
        sane = sum(any(char.isalpha() or char.isdigit() for char in word) for word in usable)
        has_text = len(usable) >= 8 and sane / max(len(usable), 1) >= 0.65
        pages.append(PageInfo(index + 1, page.rect.width, page.rect.height, has_text, words))
    document.close()
    return pages


def extract_embedded_page_image(path: Path, page_number: int) -> EmbeddedPageImage | None:
    with fitz.open(path) as document:
        page = document[page_number - 1]
        images = page.get_images(full=True)
        if len(images) != 1:
            return None
        xref = images[0][0]
        placements = page.get_image_rects(xref, transform=True)
        if len(placements) != 1:
            return None
        rect, transform = placements[0]
        if abs(transform.b) > 0.01 or abs(transform.c) > 0.01 or transform.a <= 0 or transform.d <= 0:
            return None

        extracted = document.extract_image(xref)
        image = cv2.imdecode(np.frombuffer(extracted["image"], dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError(f"Could not decode embedded image on PDF page {page_number}")

        rotation = page.rotation
        if rotation == 90:
            image = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
        elif rotation == 180:
            image = cv2.rotate(image, cv2.ROTATE_180)
        elif rotation == 270:
            image = cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
        elif rotation != 0:
            return None

        display_rect = rect * page.rotation_matrix
        dpi_x = image.shape[1] / display_rect.width * 72
        dpi_y = image.shape[0] / display_rect.height * 72
        return EmbeddedPageImage(
            image,
            (display_rect.x0, display_rect.y0, display_rect.x1, display_rect.y1),
            min(dpi_x, dpi_y),
        )


def render_page_region(
    path: Path,
    page_number: int,
    rect: tuple[float, float, float, float],
    dpi: int,
) -> EmbeddedPageImage:
    with fitz.open(path) as document:
        page = document[page_number - 1]
        clip = fitz.Rect(*rect) & page.rect
        if clip.is_empty or clip.width <= 0 or clip.height <= 0:
            raise ValueError(f"Invalid table crop on PDF page {page_number}: {rect}")
        pixmap = page.get_pixmap(
            matrix=fitz.Matrix(dpi / 72, dpi / 72),
            clip=clip,
            alpha=False,
        )
        rgb = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
            pixmap.height,
            pixmap.width,
            pixmap.n,
        )
        image = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        effective_dpi = min(pixmap.width / clip.width, pixmap.height / clip.height) * 72
        return EmbeddedPageImage(
            image,
            (clip.x0, clip.y0, clip.x1, clip.y1),
            effective_dpi,
        )


def render_page(path: Path, page_number: int, dpi: int, destination: Path) -> tuple[int, int]:
    document = fitz.open(path)
    page = document[page_number - 1]
    pixmap = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), alpha=False)
    if max(pixmap.width, pixmap.height) > MAX_RENDER_DIMENSION:
        scale = MAX_RENDER_DIMENSION / max(pixmap.width, pixmap.height)
        pixmap = page.get_pixmap(matrix=fitz.Matrix(dpi / 72 * scale, dpi / 72 * scale), alpha=False)
    pixmap.save(destination)
    size = (pixmap.width, pixmap.height)
    document.close()
    return size
