from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
import pdfplumber
import yaml

from .normalize import clean_text, header_score, is_numeric_column, normalize_header

logger = logging.getLogger(__name__)
MAX_OCR_DIMENSION = 6000
FAST_HEADER_SCAN = True
MAX_LINE_DETECTION_DIMENSION = 3000
LINE_INK_THRESHOLD = 225
MIN_SCORE = 30
SHORT_NUMERIC_MIN_SCORE = 10
SHORT_NUMERIC_RETRY_SCORE = 50
SHORT_CELL_SCALE = 2
CELL_SOURCE_ALIGNMENT_TOLERANCE_PT = 1.0
DEFAULT_KEYWORDS = [
    "ITEM", "MARK", "SECTION", "SIZE", "DESCRIPTION", "QTY", "NOS", "LENGTH",
    "UNIT WT", "TOTAL WT", "WEIGHT", "REMARKS", "MATERIAL", "SR NO", "PART NO",
]


@dataclass(frozen=True)
class OCRWord:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    confidence: float

    @property
    def center_x(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def center_y(self) -> float:
        return (self.y0 + self.y1) / 2


def _keywords() -> list[str]:
    config_path = Path(__file__).parent / "config" / "keywords.yaml"
    with config_path.open(encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file)
    keywords = config.get("header_keywords", DEFAULT_KEYWORDS)
    if not isinstance(keywords, list) or not all(isinstance(item, str) for item in keywords):
        raise ValueError(f"Invalid header_keywords in {config_path}")
    return keywords


def _valid_header(cells: list[Any], keywords: list[str]) -> bool:
    text = " ".join(clean_text(cell).upper() for cell in cells if clean_text(cell))
    matched = {keyword for keyword in keywords if keyword in text}
    if {"SECTION", "WEIGHT"}.issubset(matched):
        return True
    return len(matched) >= 3 and bool(matched.intersection(
        {"ITEM", "MARK", "SECTION", "DESCRIPTION", "LENGTH", "NOS", "QTY", "WEIGHT", "MATERIAL"}
    ))


def native_tables(pdf_path: Path, page_number: int) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    keywords = _keywords()
    settings = [
        {
            "vertical_strategy": "lines",
            "horizontal_strategy": "lines",
            "snap_tolerance": 4,
            "join_tolerance": 4,
            "intersection_tolerance": 5,
            "edge_min_length": 12,
        },
        {
            "vertical_strategy": "text",
            "horizontal_strategy": "text",
            "min_words_vertical": 3,
            "min_words_horizontal": 1,
            "intersection_tolerance": 5,
        },
    ]
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[page_number - 1]
        seen: set[tuple[int, int, int, int]] = set()
        for table_settings in settings:
            try:
                tables = page.find_tables(table_settings=table_settings)
            except AttributeError:
                tables = []
            for table in tables:
                extracted = table.extract()
                rows = [
                    [clean_text(cell) for cell in row]
                    for row in extracted
                    if row and any(clean_text(cell) for cell in row)
                ]
                if len(rows) < 2:
                    continue
                header_index = _header_row_index(rows, keywords)
                if header_index is None or not _valid_header(rows[header_index], keywords):
                    continue
                bbox = tuple(float(value) for value in table.bbox)
                area = max(0, bbox[2] - bbox[0]) * max(0, bbox[3] - bbox[1])
                if area > page.width * page.height * 0.65:
                    continue
                key = tuple(round(value) for value in bbox)
                if key in seen:
                    continue
                seen.add(key)
                score = header_score(rows[header_index], keywords)
                candidates.append({
                    "bbox": list(bbox),
                    "rows": rows[header_index:],
                    "confidence": min(0.99, 0.65 + score * 0.025),
                })
            if candidates:
                break
    return candidates


def _header_row_index(rows: list[list[str]], keywords: list[str]) -> int | None:
    for index, row in enumerate(rows[:5]):
        if header_score(row, keywords) >= 3 or _valid_header(row, keywords):
            return index
    return None


def ocr_tables(
    image_path: Path,
    dpi: int,
    page_size: tuple[float, float] | None = None,
    progress: Callable[[int, int], None] | None = None,
    cell_progress: Callable[[int, int], None] | None = None,
    cell_image: np.ndarray | None = None,
    cell_image_rect: tuple[float, float, float, float] | None = None,
    cell_image_dpi: float | None = None,
    rendered_dpi: float | None = None,
    cell_image_provider: Callable[
        [tuple[float, float, float, float]],
        tuple[np.ndarray, tuple[float, float, float, float], float],
    ] | None = None,
) -> list[dict[str, Any]]:
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("Could not load rendered page image for OCR")
    full_image = image
    resize_ratio = min(1.0, MAX_OCR_DIMENSION / max(image.shape[:2]))
    if resize_ratio < 1:
        image = cv2.resize(
            image,
            (round(image.shape[1] * resize_ratio), round(image.shape[0] * resize_ratio)),
            interpolation=cv2.INTER_AREA,
        )
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    line_resize_ratio = min(1.0, MAX_LINE_DETECTION_DIMENSION / max(gray.shape))
    if line_resize_ratio < 1:
        line_gray = cv2.resize(
            gray,
            (round(gray.shape[1] * line_resize_ratio), round(gray.shape[0] * line_resize_ratio)),
            interpolation=cv2.INTER_AREA,
        )
    else:
        line_gray = gray
    horizontal, vertical = _ruled_lines(line_gray)
    line_to_image_x = image.shape[1] / line_gray.shape[1]
    line_to_image_y = image.shape[0] / line_gray.shape[0]
    regions = [
        (
            round(x0 * line_to_image_x),
            round(y0 * line_to_image_y),
            round(x1 * line_to_image_x),
            round(y1 * line_to_image_y),
        )
        for x0, y0, x1, y1 in _line_table_regions(horizontal, vertical, line_gray.shape)
    ]
    has_ruled_regions = bool(regions)
    words: list[OCRWord] = []
    global _rapid_engine
    engine = _rapid_engine
    regions = regions or [(0, 0, image.shape[1], image.shape[0])]
    for region_index, (x0, y0, x1, y1) in enumerate(regions, start=1):
        if progress:
            progress(region_index, len(regions))
        if FAST_HEADER_SCAN:
            crop_words, engine = _header_scan(
                image[y0:y1, x0:x1],
                engine,
                scan_bottom=True,
                fallback_to_full=not has_ruled_regions,
            )
        else:
            crop_words, engine = _ocr_words(image[y0:y1, x0:x1], engine)
        _rapid_engine = engine
        words.extend(
            OCRWord(
                word.text,
                word.x0 + x0,
                word.y0 + y0,
                word.x1 + x0,
                word.y1 + y0,
                word.confidence,
            )
            for word in crop_words
        )
    if not words:
        return []

    keywords = _keywords()
    headers = _header_groups(words, keywords)
    if not headers:
        return []

    results: list[dict[str, Any]] = []
    scale_x = image.shape[1] / page_size[0] if page_size else dpi / 72 * resize_ratio
    scale_y = image.shape[0] / page_size[1] if page_size else dpi / 72 * resize_ratio
    line_words = [
        OCRWord(
            word.text,
            word.x0 / line_to_image_x,
            word.y0 / line_to_image_y,
            word.x1 / line_to_image_x,
            word.y1 / line_to_image_y,
            word.confidence,
        )
        for word in words
    ]
    line_scale_x = line_gray.shape[1] / page_size[0] if page_size else dpi / 72 * resize_ratio / line_to_image_x
    line_scale_y = line_gray.shape[0] / page_size[1] if page_size else dpi / 72 * resize_ratio / line_to_image_y

    for index, (header_words, header_score_value) in enumerate(headers):
        line_header_words = [
            OCRWord(
                word.text,
                word.x0 / line_to_image_x,
                word.y0 / line_to_image_y,
                word.x1 / line_to_image_x,
                word.y1 / line_to_image_y,
                word.confidence,
            )
            for word in header_words
        ]
        next_line_header_words = None
        if index + 1 < len(headers):
            next_line_header_words = [
                OCRWord(
                    word.text,
                    word.x0 / line_to_image_x,
                    word.y0 / line_to_image_y,
                    word.x1 / line_to_image_x,
                    word.y1 / line_to_image_y,
                    word.confidence,
                )
                for word in headers[index + 1][0]
            ]
        x_bounds = _table_columns(line_header_words, vertical, line_gray.shape)
        if len(x_bounds) >= 3:
            y_bounds = _horizontal_boundaries(horizontal, x_bounds[0], x_bounds[-1])
            candidate = _ruled_candidate(
                line_words,
                line_header_words,
                next_line_header_words,
                x_bounds,
                y_bounds,
                header_score_value,
                line_scale_x,
                line_scale_y,
                full_image,
                (full_image.shape[1] / line_gray.shape[1], full_image.shape[0] / line_gray.shape[0]),
                horizontal,
                cell_progress,
                cell_image,
                cell_image_rect,
                cell_image_dpi,
                rendered_dpi,
                cell_image_provider,
            )
        else:
            candidate = None
        is_ruled_candidate = candidate is not None
        if candidate is None:
            candidate = _borderless_candidate(
                words,
                header_words,
                headers[index + 1][0] if index + 1 < len(headers) else None,
                header_score_value,
                scale_x,
                scale_y,
                gray.shape,
            )
        if candidate:
            if is_ruled_candidate:
                candidate["bbox_pixels"] = [
                    round(candidate["bbox_pixels"][0] * line_to_image_x),
                    round(candidate["bbox_pixels"][1] * line_to_image_y),
                    round(candidate["bbox_pixels"][2] * line_to_image_x),
                    round(candidate["bbox_pixels"][3] * line_to_image_y),
                ]
            results.append(candidate)

    return _merge_split_candidates(results, gray.shape[0] / scale_y)


def _header_groups(
    words: list[OCRWord], keywords: list[str]
) -> list[tuple[list[OCRWord], int]]:
    heights = [word.y1 - word.y0 for word in words if word.y1 > word.y0]
    line_height = float(np.median(heights)) if heights else 10.0
    max_span = max(24.0, line_height * 2.6)
    candidates: list[tuple[list[OCRWord], int, float]] = []
    rows = _text_rows(words, line_height)
    centers = [float(np.median([word.center_y for word in row])) for row in rows]
    page_width = max(word.x1 for word in words)
    horizontal_gap = max(80.0, page_width * 0.025)
    for index, row in enumerate(rows):
        group = list(row)
        following = index + 1
        while following < len(rows) and centers[following] - centers[index] <= max_span:
            group.extend(rows[following])
            following += 1
        for column_group in _horizontal_word_groups(group, horizontal_gap):
            values = [
                word.center_y
                for word in column_group
                if re.fullmatch(r"\d+\.\d{2}", word.text.strip())
            ]
            if values:
                column_group = [
                    word
                    for word in column_group
                    if word.center_y < min(values) - line_height * 0.5
                ]
            if not column_group:
                continue
            if not _valid_header([word.text for word in column_group], keywords):
                continue
            score = header_score([word.text for word in column_group], keywords)
            center = float(np.mean([word.center_y for word in column_group]))
            min_x = min(word.x0 for word in column_group)
            max_x = max(word.x1 for word in column_group)
            duplicate = any(
                abs(center - existing[2]) <= max(24.0, line_height * 2)
                and min_x < max(word.x0 for word in existing[0])
                and max_x > min(word.x1 for word in existing[0])
                for existing in candidates
            )
            if not duplicate:
                candidates.append((column_group, score, center))
    candidates.sort(key=lambda candidate: candidate[2])
    return [(group, score) for group, score, _ in candidates]


def _horizontal_word_groups(words: list[OCRWord], max_gap: float) -> list[list[OCRWord]]:
    groups: list[list[OCRWord]] = []
    for word in sorted(words, key=lambda item: item.x0):
        if not groups or word.x0 - max(item.x1 for item in groups[-1]) > max_gap:
            groups.append([word])
        else:
            groups[-1].append(word)
    return groups


def _ruled_lines(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ink = np.where(gray < LINE_INK_THRESHOLD, 255, 0).astype(np.uint8)
    height, width = gray.shape
    horizontal_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(12, min(width // 80, 240)), 1)
    )
    vertical_kernel = cv2.getStructuringElement(
        cv2.MORPH_RECT, (1, max(12, min(height // 80, 240)))
    )
    horizontal = cv2.morphologyEx(ink, cv2.MORPH_OPEN, horizontal_kernel)
    vertical = cv2.morphologyEx(ink, cv2.MORPH_OPEN, vertical_kernel)
    return horizontal, vertical


def _line_table_regions(
    horizontal_lines: np.ndarray, vertical_lines: np.ndarray, image_shape: tuple[int, ...]
) -> list[tuple[int, int, int, int]]:
    height, width = image_shape[:2]
    vertical_projection = np.count_nonzero(vertical_lines, axis=0)
    vertical_centers = _line_centers(vertical_projection, max(60, height * 0.06))
    proposals: list[tuple[float, tuple[int, int, int, int]]] = []
    minimum_width = max(120, width * 0.04)
    maximum_width = width * 0.45
    for left_index, left in enumerate(vertical_centers):
        for right_index in range(left_index + 3, len(vertical_centers)):
            right = vertical_centers[right_index]
            region_width = right - left
            if region_width > maximum_width:
                break
            if region_width < minimum_width:
                continue
            projection = np.count_nonzero(horizontal_lines[:, left:right], axis=1)
            rows = _line_centers(projection, max(16, region_width * 0.55), gap=5)
            if len(rows) < 20:
                continue
            row_gaps = np.diff(rows)
            median_gap = float(np.median(row_gaps))
            if median_gap <= 0 or float(np.median(np.abs(row_gaps - median_gap))) / median_gap > 0.35:
                continue
            columns = right_index - left_index + 1
            score = len(rows) * columns * region_width
            proposals.append((score, (left, rows[0], right, rows[-1])))

    selected: list[tuple[int, int, int, int]] = []
    for _, bbox in sorted(proposals, key=lambda proposal: proposal[0], reverse=True):
        x0, y0, x1, y1 = bbox
        area = max(1, (x1 - x0) * (y1 - y0))
        overlaps = False
        for other in selected:
            ox0, oy0, ox1, oy1 = other
            intersection = max(0, min(x1, ox1) - max(x0, ox0)) * max(0, min(y1, oy1) - max(y0, oy0))
            smaller_area = min(area, max(1, (ox1 - ox0) * (oy1 - oy0)))
            if intersection / smaller_area > 0.8:
                overlaps = True
                break
        if not overlaps:
            selected.append(bbox)
        if len(selected) == 6:
            break
    return selected


def _line_centers(projection: np.ndarray, threshold: float, gap: int = 4) -> list[int]:
    selected = np.where(projection >= threshold)[0]
    if not len(selected):
        return []
    groups = np.split(selected, np.where(np.diff(selected) > gap)[0] + 1)
    return [int(round(float(group.mean()))) for group in groups if len(group)]


def _table_columns(
    header_words: list[OCRWord], vertical_lines: np.ndarray, image_shape: tuple[int, ...]
) -> list[int]:
    height, width = image_shape[:2]
    min_x = min(word.x0 for word in header_words)
    max_x = max(word.x1 for word in header_words)
    projection = np.count_nonzero(vertical_lines, axis=0)
    centers = _line_centers(projection, max(60, height * 0.06))
    padding = max(20, width * 0.05)
    left = [center for center in centers if min_x - padding <= center <= min_x]
    right = [center for center in centers if max_x <= center <= max_x + padding]
    if not left or not right:
        return []
    x0, x1 = max(left), min(right)
    bounds = [x0, *[center for center in centers if x0 < center < x1], x1]
    bounds = sorted(set(bounds))
    if len(bounds) < 3 or x1 - x0 > width * 0.6:
        return []
    return bounds


def _horizontal_boundaries(
    horizontal_lines: np.ndarray, x0: int, x1: int
) -> list[int]:
    if x1 <= x0:
        return []
    projection = np.count_nonzero(horizontal_lines[:, x0:x1], axis=1)
    return _line_centers(projection, max(12, (x1 - x0) * 0.55), gap=5)


def _ruled_candidate(
    words: list[OCRWord],
    header_words: list[OCRWord],
    next_header_words: list[OCRWord] | None,
    x_bounds: list[int],
    y_bounds: list[int],
    confidence: int,
    scale_x: float,
    scale_y: float,
    full_image: np.ndarray | None = None,
    full_scale: tuple[float, float] = (1.0, 1.0),
    horizontal_lines: np.ndarray | None = None,
    cell_progress: Callable[[int, int], None] | None = None,
    cell_image: np.ndarray | None = None,
    cell_image_rect: tuple[float, float, float, float] | None = None,
    cell_image_dpi: float | None = None,
    rendered_dpi: float | None = None,
    cell_image_provider: Callable[
        [tuple[float, float, float, float]],
        tuple[np.ndarray, tuple[float, float, float, float], float],
    ] | None = None,
) -> dict[str, Any] | None:
    header_top = min(word.y0 for word in header_words)
    header_bottom = max(word.y1 for word in header_words)
    top_line = max((line for line in y_bounds if line <= header_top + 2), default=None)
    bottom_line = min((line for line in y_bounds if line >= header_bottom - 2), default=None)
    if top_line is None or bottom_line is None or bottom_line <= top_line:
        return None

    stop_line = None
    if next_header_words:
        next_top = min(word.y0 for word in next_header_words)
        stop_line = max(
            (line for line in y_bounds if bottom_line < line <= next_top + 3),
            default=None,
        )
    row_bounds = [bottom_line]
    row_bounds.extend(line for line in y_bounds if line > bottom_line and (stop_line is None or line <= stop_line))
    if len(row_bounds) < 3:
        return None

    header = _cell_text(header_words, x_bounds, top_line, bottom_line)
    rows: list[list[str]] = []
    confidences: list[float] = [word.confidence for word in header_words if word.confidence > 0]
    cell_ocr_dpi = None
    if full_image is not None:
        recognition_image = full_image
        recognition_scale = full_scale
        recognition_offset = (0.0, 0.0)
        cell_ocr_dpi = rendered_dpi
        table_rect = (
            x_bounds[0] / scale_x,
            row_bounds[0] / scale_y,
            x_bounds[-1] / scale_x,
            row_bounds[-1] / scale_y,
        )
        source = None
        if cell_image is not None and cell_image_rect is not None and cell_image_dpi is not None:
            cx0, cy0, cx1, cy1 = cell_image_rect
            if (
                cx0 - CELL_SOURCE_ALIGNMENT_TOLERANCE_PT <= table_rect[0]
                and cy0 - CELL_SOURCE_ALIGNMENT_TOLERANCE_PT <= table_rect[1]
                and table_rect[2] <= cx1 + CELL_SOURCE_ALIGNMENT_TOLERANCE_PT
                and table_rect[3] <= cy1 + CELL_SOURCE_ALIGNMENT_TOLERANCE_PT
            ):
                source = (cell_image, cell_image_rect, cell_image_dpi)
        if source is None and cell_image_provider is not None:
            source = cell_image_provider(table_rect)
        if source is not None:
            source_image, source_rect, source_dpi = source
            cx0, cy0, cx1, cy1 = source_rect
            pixels_per_point_x = source_image.shape[1] / (cx1 - cx0)
            pixels_per_point_y = source_image.shape[0] / (cy1 - cy0)
            recognition_image = source_image
            recognition_scale = (
                pixels_per_point_x / scale_x,
                pixels_per_point_y / scale_y,
            )
            recognition_offset = (cx0 * pixels_per_point_x, cy0 * pixels_per_point_y)
            cell_ocr_dpi = source_dpi
        if cell_ocr_dpi is not None:
            logger.info("Cell OCR uses %.1f DPI for candidate at %s", cell_ocr_dpi, table_rect)
        recognised = _recognise_cells(
            recognition_image,
            x_bounds,
            row_bounds,
            recognition_scale,
            cell_progress,
            offset=recognition_offset,
        )
    else:
        recognised = None
    labels = (
        _merged_cell_labels(
            full_image,
            horizontal_lines,
            x_bounds[0],
            x_bounds[1],
            row_bounds,
            full_scale,
            cell_progress,
        )
        if full_image is not None and horizontal_lines is not None and not _is_abstract(header)
        else []
    )
    for row_index, (y0, y1) in enumerate(zip(row_bounds, row_bounds[1:])):
        row_words = [
            word for word in words
            if y0 <= word.center_y < y1 and x_bounds[0] <= word.center_x <= x_bounds[-1]
        ]
        fallback_cells = _cell_text(row_words, x_bounds, y0, y1)
        if recognised is not None:
            cells = []
            for column_index, (text, score) in enumerate(recognised[row_index]):
                fallback = fallback_cells[column_index]
                column_header = header[column_index] if column_index < len(header) else ""
                if not text or _prefer_numeric_fallback(column_header, text, fallback, score):
                    text = fallback or text
                cells.append(text)
            label = next(
                (text for top, bottom, text in labels if top <= (y0 + y1) / 2 < bottom),
                None,
            )
            if label is not None:
                cells[0] = ""
            if any(cells):
                if label is not None:
                    cells[0] = label
                rows.append(cells)
                confidences.extend(score for text, score in recognised[row_index] if text)
            continue
        cells = fallback_cells
        if any(cells):
            rows.append(cells)
            confidences.extend(word.confidence for word in row_words if word.confidence > 0)
    if len(rows) < 2:
        return None

    y0 = top_line
    y1 = row_bounds[-1]
    bbox = [x_bounds[0] / scale_x, y0 / scale_y, x_bounds[-1] / scale_x, y1 / scale_y]
    names = {text for _, _, text in labels if text.startswith("SECTION")}
    return {
        "bbox": bbox,
        "bbox_pixels": [x_bounds[0], y0, x_bounds[-1], y1],
        "rows": [header, *rows],
        "confidence": min(0.99, (sum(confidences) / max(len(confidences), 1)) / 100),
        "name": "Abstract" if _is_abstract(header) else (names.pop() if len(names) == 1 else None),
        "cell_ocr_dpi": cell_ocr_dpi,
    }


def _prefer_numeric_fallback(
    header: str, recognised: str, fallback: str, confidence: float
) -> bool:
    if not is_numeric_column(normalize_header(header)):
        return False
    if not re.fullmatch(r"[+-]?\d[\d,]*(?:\.\d+)?", clean_text(fallback)):
        return False
    normalized_recognised = unicodedata.normalize("NFKC", clean_text(recognised))
    normalized_fallback = unicodedata.normalize("NFKC", clean_text(fallback))
    if re.fullmatch(r"\d{1,2}", normalized_recognised):
        return normalized_fallback == normalized_recognised
    return (
        not re.fullmatch(r"[+-]?\d[\d,]*(?:\.\d+)?", normalized_recognised)
        or confidence < 70
    )


_rapid_engine: Any | None = None


def warm_up() -> None:
    engine = _get_rapid_engine()
    blank = np.full((32, 32, 3), 255, dtype=np.uint8)
    _ocr_words(blank, engine)
    _recognise_texts([blank])


def _get_rapid_engine() -> Any:
    global _rapid_engine
    if _rapid_engine is None:
        _rapid_engine = _create_rapid_engine()
    return _rapid_engine


def _create_rapid_engine() -> Any:
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise RuntimeError(
            "RapidOCR is not installed. Install rapidocr-onnxruntime, then retry."
        ) from exc
    engine = RapidOCR()
    engine.text_detector.postprocess_op.max_candidates = 5000
    return engine


def _header_scan(
    image: np.ndarray,
    engine: Any | None,
    *,
    scan_bottom: bool,
    fallback_to_full: bool,
) -> tuple[list[OCRWord], Any | None]:
    height = image.shape[0]
    top_end = max(300, round(height * 0.15))
    bottom_start = round(height * 0.78)
    if top_end >= bottom_start:
        return _ocr_words(image, engine)
    top, engine = _ocr_words(image[:top_end], engine)
    keywords = _keywords()
    if top and _header_groups(top, keywords):
        if scan_bottom:
            bottom, engine = _ocr_words(image[bottom_start:], engine)
            if any("ABSTRACT" in word.text.upper() for word in bottom):
                return top + [
                    OCRWord(
                        word.text,
                        word.x0,
                        word.y0 + bottom_start,
                        word.x1,
                        word.y1 + bottom_start,
                        word.confidence,
                    )
                    for word in bottom
                ], engine
        return top, engine
    if scan_bottom:
        bottom, engine = _ocr_words(image[bottom_start:], engine)
        if bottom and _header_groups(bottom, keywords):
            return [
                OCRWord(
                    word.text,
                    word.x0,
                    word.y0 + bottom_start,
                    word.x1,
                    word.y1 + bottom_start,
                    word.confidence,
                )
                for word in bottom
            ], engine
    if not fallback_to_full:
        return top, engine
    return _ocr_words(image, engine)


def _merged_cell_labels(
    image: np.ndarray,
    horizontal_lines: np.ndarray,
    x0: int,
    x1: int,
    row_bounds: list[int],
    scale: tuple[float, float],
    progress: Callable[[int, int], None] | None = None,
) -> list[tuple[int, int, str]]:
    sx, sy = scale
    lines = sorted({
        row_bounds[0],
        row_bounds[-1],
        *(
            y for y in _horizontal_boundaries(horizontal_lines, x0, x1)
            if row_bounds[0] + 3 < y < row_bounds[-1] - 3
        ),
    })
    row_height = float(np.median(np.diff(row_bounds)))
    spans: list[tuple[int, int]] = []
    crops: list[np.ndarray] = []
    for top, bottom in zip(lines, lines[1:]):
        if bottom - top < row_height * 2.5:
            continue
        crop = _cell_crop(image[
            round(top * sy) + 4:round(bottom * sy) - 4,
            round(x0 * sx) + 5:round(x1 * sx) - 5,
        ])
        if crop is None or crop.shape[0] <= crop.shape[1]:
            continue
        spans.append((top, bottom))
        crops.extend([
            cv2.rotate(crop, cv2.ROTATE_90_CLOCKWISE),
            cv2.rotate(crop, cv2.ROTATE_90_COUNTERCLOCKWISE),
        ])
    results = _recognise_texts(crops, progress) if crops else []
    labels = []
    for index, (top, bottom) in enumerate(spans):
        pair = results[2 * index:2 * index + 2]
        text, score = max(pair, key=lambda result: ("SECT" in result[0].upper(), result[1]))
        text = unicodedata.normalize("NFKC", text).strip()
        text = re.sub(r"^SECTION\s*[-:]?\s*", "SECTION ", text, flags=re.IGNORECASE)
        if text and score >= 50:
            labels.append((top, bottom, text))
    return labels


def _recognise_texts(
    crops: list[np.ndarray],
    progress: Callable[[int, int], None] | None = None,
) -> list[tuple[str, float]]:
    engine = _get_rapid_engine()
    order = sorted(range(len(crops)), key=lambda index: crops[index].shape[1] / crops[index].shape[0])
    results: list[tuple[str, float]] = [("", 0.0)] * len(crops)
    batch_size = 32
    for start in range(0, len(order), batch_size):
        batch_order = order[start:start + batch_size]
        batch, _elapsed = engine.text_recognizer([crops[i] for i in batch_order])
        for index, (text, score) in zip(batch_order, batch):
            results[index] = (
                str(text).strip(),
                float(score) * 100,
            )
        if progress:
            progress(min(start + len(batch_order), len(order)), len(order))
    return results


def _cell_crop(cell: np.ndarray) -> np.ndarray | None:
    if min(cell.shape[:2]) < 8:
        return None
    ink = cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY) < 160
    ink[ink.mean(axis=1) > 0.8, :] = False
    ink[:, ink.mean(axis=0) > 0.8] = False
    points = np.argwhere(ink)
    if len(points) < 15:
        return None
    (top, left), (bottom, right) = points.min(0), points.max(0)
    return cv2.copyMakeBorder(
        cell[top:bottom + 1, left:right + 1],
        10,
        10,
        12,
        12,
        cv2.BORDER_CONSTANT,
        value=(255, 255, 255),
    )


def _recognise_cells(
    image: np.ndarray,
    x_bounds: list[int],
    y_bounds: list[int],
    scale: tuple[float, float],
    progress: Callable[[int, int], None] | None = None,
    offset: tuple[float, float] = (0.0, 0.0),
) -> list[list[tuple[str, float]]]:
    sx, sy = scale
    ox, oy = offset
    inset_x, inset_y = max(2, round(sx * 1.2)), max(2, round(sy))
    grid = [[("", 0.0)] * (len(x_bounds) - 1) for _ in y_bounds[1:]]
    crops: list[np.ndarray] = []
    places: list[tuple[int, int]] = []
    for row_index, (y0, y1) in enumerate(zip(y_bounds, y_bounds[1:])):
        for column_index, (x0, x1) in enumerate(zip(x_bounds, x_bounds[1:])):
            crop_y0 = max(0, round(y0 * sy - oy) + inset_y)
            crop_y1 = min(image.shape[0], round(y1 * sy - oy) - inset_y)
            crop_x0 = max(0, round(x0 * sx - ox) + inset_x)
            crop_x1 = min(image.shape[1], round(x1 * sx - ox) - inset_x)
            cell = image[
                crop_y0:crop_y1,
                crop_x0:crop_x1,
            ]
            crop = _cell_crop(cell)
            if crop is not None:
                crops.append(crop)
                places.append((row_index, column_index))
    recognised = _recognise_texts(crops, progress) if crops else []
    normalised = [
        (unicodedata.normalize("NFKC", text).strip(), score)
        for text, score in recognised
    ]
    retry_indices = [
        index
        for index, (text, score) in enumerate(normalised)
        if not text
        or not _accept_cell(text, score)
        or (len(text) <= 2 and score < SHORT_NUMERIC_RETRY_SCORE)
    ]
    changed = 0
    if retry_indices:
        retry_crops = [
            cv2.resize(
                crops[index],
                None,
                fx=SHORT_CELL_SCALE,
                fy=SHORT_CELL_SCALE,
                interpolation=cv2.INTER_CUBIC,
            )
            for index in retry_indices
        ]
        retried = _recognise_texts(retry_crops)
        for index, (text, score) in zip(retry_indices, retried):
            text = unicodedata.normalize("NFKC", text).strip()
            if score > normalised[index][1]:
                normalised[index] = (text, score)
                changed += 1
    logger.info("Retried %d short/weak cells; %d results changed", len(retry_indices), changed)

    for (row_index, column_index), (text, score) in zip(places, normalised):
        if _accept_cell(text, score):
            grid[row_index][column_index] = (text, score)
    return grid


def _accept_cell(text: str, score: float) -> bool:
    short_number = bool(re.fullmatch(r"\d{1,2}", text))
    threshold = SHORT_NUMERIC_MIN_SCORE if short_number else MIN_SCORE
    return score >= threshold


def _cell_text(
    words: list[OCRWord], x_bounds: list[int], y0: float, y1: float
) -> list[str]:
    cells: list[str] = []
    for left, right in zip(x_bounds, x_bounds[1:]):
        parts = [
            word for word in words
            if left <= word.center_x < right and y0 - 1 <= word.center_y <= y1 + 1
        ]
        cells.append(" ".join(word.text for word in sorted(parts, key=lambda word: (word.center_y, word.x0))))
    return cells


def _borderless_candidate(
    words: list[OCRWord],
    header_words: list[OCRWord],
    next_header_words: list[OCRWord] | None,
    confidence: int,
    scale_x: float,
    scale_y: float,
    image_shape: tuple[int, ...],
) -> dict[str, Any] | None:
    header_top = min(word.y0 for word in header_words)
    header_bottom = max(word.y1 for word in header_words)
    x_min = min(word.x0 for word in header_words)
    x_max = max(word.x1 for word in header_words)
    height = float(np.median([word.y1 - word.y0 for word in words if word.y1 > word.y0]) or 10)
    page_width = image_shape[1]
    margin = max(20, height * 4)
    region = [
        word for word in words
        if x_min - margin <= word.center_x <= x_max + margin
        and word.center_y > header_bottom
        and (next_header_words is None or word.center_y < min(item.y0 for item in next_header_words))
    ]
    if len(region) < 6:
        return None

    positions = sorted(word.x0 for word in region)
    tolerance = max(5, height * 0.65)
    clusters: list[list[float]] = []
    for position in positions:
        if not clusters or position - float(np.mean(clusters[-1])) > tolerance:
            clusters.append([position])
        else:
            clusters[-1].append(position)
    min_frequency = max(2, int(len(region) * 0.015))
    anchors = [float(np.mean(cluster)) for cluster in clusters if len(cluster) >= min_frequency]
    anchors = _dedupe_positions(sorted(anchors), tolerance)
    if len(anchors) < 3 or anchors[-1] - anchors[0] > page_width * 0.6:
        return None

    boundaries = [max(0, int(anchors[0] - margin))]
    boundaries.extend(int((left + right) / 2) for left, right in zip(anchors, anchors[1:]))
    boundaries.append(min(page_width, int(anchors[-1] + margin)))
    header = _cell_text(header_words, boundaries, header_top, header_bottom)
    y_rows = _text_rows(region, height)
    rows = []
    for row_words in y_rows:
        if row_words:
            cells = _cell_text(row_words, boundaries, min(word.y0 for word in row_words), max(word.y1 for word in row_words))
            if any(cells):
                rows.append(cells)
    if len(rows) < 2:
        return None
    bbox = [
        boundaries[0] / scale_x,
        header_top / scale_y,
        boundaries[-1] / scale_x,
        max(word.y1 for word in region) / scale_y,
    ]
    return {
        "bbox": bbox,
        "bbox_pixels": [boundaries[0], int(header_top), boundaries[-1], int(max(word.y1 for word in region))],
        "rows": [header, *rows],
        "confidence": min(0.85, confidence / 100),
        "name": "Abstract" if _is_abstract(header) else None,
    }


def _text_rows(words: list[OCRWord], line_height: float) -> list[list[OCRWord]]:
    rows: list[list[OCRWord]] = []
    centers: list[float] = []
    tolerance = max(3, line_height * 0.8)
    for word in sorted(words, key=lambda item: item.center_y):
        index = next(
            (i for i, center in enumerate(centers) if abs(word.center_y - center) <= tolerance),
            None,
        )
        if index is None:
            rows.append([word])
            centers.append(word.center_y)
        else:
            rows[index].append(word)
            centers[index] = float(np.mean([item.center_y for item in rows[index]]))
    return [sorted(row, key=lambda item: item.x0) for row in rows]


def _dedupe_positions(values: list[float], tolerance: float) -> list[float]:
    result: list[float] = []
    for value in values:
        if not result or value - result[-1] > tolerance:
            result.append(value)
        else:
            result[-1] = (result[-1] + value) / 2
    return result


def _is_abstract(headers: list[str]) -> bool:
    text = " ".join(headers).upper()
    return "SECTION" in text and "WEIGHT" in text and len(headers) <= 5


def _merge_split_candidates(
    candidates: list[dict[str, Any]], page_height: float
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda item: item["bbox"][1]):
        if merged:
            previous = merged[-1]
            previous_headers = [normalize_header(value) for value in previous["rows"][0]]
            current_headers = [normalize_header(value) for value in candidate["rows"][0]]
            same_columns = previous_headers == current_headers
            same_name = previous.get("name") == candidate.get("name")
            gap = candidate["bbox"][1] - previous["bbox"][3]
            if same_columns and same_name and 0 <= gap <= page_height * 0.025:
                previous["rows"].extend(candidate["rows"][1:])
                previous["bbox"][2] = max(previous["bbox"][2], candidate["bbox"][2])
                previous["bbox"][3] = candidate["bbox"][3]
                previous["bbox_pixels"][2] = max(previous["bbox_pixels"][2], candidate["bbox_pixels"][2])
                previous["bbox_pixels"][3] = candidate["bbox_pixels"][3]
                previous["confidence"] = min(previous["confidence"], candidate["confidence"])
                continue
        merged.append(candidate)
    return merged


def _ocr_words(
    image: np.ndarray, engine: Any | None = None
) -> tuple[list[OCRWord], Any | None]:
    if engine is None:
        engine = _get_rapid_engine()
    return _rapid_words(image, engine), engine


def _rapid_words(image: np.ndarray, engine: Any | None) -> list[OCRWord]:
    if engine is None:
        raise RuntimeError("RapidOCR engine is not initialized")
    results, _elapsed = engine(image, use_cls=False)
    words = []
    for box, text, score in results or []:
        points = np.asarray(box, dtype=float).reshape(-1, 2)
        words.append(OCRWord(
            unicodedata.normalize("NFKC", str(text)).strip(),
            float(points[:, 0].min()),
            float(points[:, 1].min()),
            float(points[:, 0].max()),
            float(points[:, 1].max()),
            float(score) * 100,
        ))
    return words
