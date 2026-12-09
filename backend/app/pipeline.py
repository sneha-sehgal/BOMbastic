from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

from .excel_writer import write_workbook
from .ingest import extract_embedded_page_image, inspect_pdf, render_page, render_page_region
from .models import JobOptions
from .structure import structure_table
from .table_detect import native_tables, ocr_tables
from .title_block import extract_drawing_info
from .validate import validate_table

logger = logging.getLogger(__name__)
Progress = Callable[[str, int, str], None]


def process_pdf(pdf_path: Path, job_dir: Path, options: JobOptions, progress: Progress) -> dict[str, Any]:
    started = time.monotonic()
    progress("Rendering pages", 10, "Inspecting PDF pages")
    pages = inspect_pdf(pdf_path, max_pages=int(os.getenv("MAX_PDF_PAGES", "20")))
    tables = []
    low_resolution_pages: set[int] = set()
    for page in pages:
        render_path = job_dir / f"page-{page.number}.png"
        render_width, render_height = render_page(pdf_path, page.number, options.render_dpi, render_path)
        rendered_dpi = min(render_width / page.width, render_height / page.height) * 72
        if options.force_ocr:
            found = []
        elif page.has_text:
            progress("Detecting tables", 20 + int(55 * page.number / len(pages)), f"Searching page {page.number} for native tables")
            found = native_tables(pdf_path, page.number)
        else:
            found = []
        if not found:
            progress("Reading cells", 25 + int(55 * page.number / len(pages)), f"Using RapidOCR on page {page.number}")
            embedded = extract_embedded_page_image(pdf_path, page.number)
            if embedded is not None and embedded.dpi >= 250 and embedded.dpi > rendered_dpi:
                cell_image = embedded.image
                cell_image_rect = embedded.rect
                cell_image_dpi = embedded.dpi
            else:
                cell_image = None
                cell_image_rect = None
                cell_image_dpi = None
            cell_progress = 75

            def report_cell_progress(index: int, total: int) -> None:
                nonlocal cell_progress
                cell_progress = max(cell_progress, 75 + round(8 * index / total))
                progress(
                    "Reading cells",
                    cell_progress,
                    f"Recognizing cell crops {index} of {total}",
                )

            def provide_cell_image(
                rect: tuple[float, float, float, float],
            ) -> tuple[Any, tuple[float, float, float, float], float]:
                rendered_cell = render_page_region(
                    pdf_path,
                    page.number,
                    rect,
                    max(options.render_dpi, 300),
                )
                return rendered_cell.image, rendered_cell.rect, rendered_cell.dpi

            found = ocr_tables(
                render_path,
                options.render_dpi,
                page_size=(page.width, page.height),
                progress=lambda index, total: progress(
                    "Reading cells",
                    75,
                    f"Scanning table region {index} of {total} on page {page.number}",
                ),
                cell_progress=report_cell_progress,
                cell_image=cell_image,
                cell_image_rect=cell_image_rect,
                cell_image_dpi=cell_image_dpi,
                rendered_dpi=rendered_dpi,
                cell_image_provider=provide_cell_image,
            )
        for candidate in found:
            cell_ocr_dpi = candidate.get("cell_ocr_dpi")
            if cell_ocr_dpi is not None and cell_ocr_dpi < 250:
                low_resolution_pages.add(page.number)
                logger.warning(
                    "Page %s cell OCR resolution is %.1f DPI; single-digit cells may be unreliable",
                    page.number,
                    cell_ocr_dpi,
                )
            table_id = f"p{page.number}-t{len(tables) + 1}"
            table = structure_table(candidate["rows"], table_id, page.number, candidate["bbox"], candidate["confidence"])
            if table:
                if candidate.get("name"):
                    table["name"] = candidate["name"]
                table["regions"] = [{"page": page.number, "bbox": candidate["bbox"]}]
                tables.append(table)
    tables = _merge_continued_tables(tables)
    progress("Validating", 85, "Checking extracted values")
    issues = []
    for table in tables:
        table["issues"] = validate_table(table)
        issues.extend(table["issues"])
    issues.extend(
        {
            "table": f"Page {page_number}",
            "table_id": "",
            "row": 0,
            "column": "Resolution",
            "severity": "warning",
            "message": "Low resolution: single-digit cells may be unreliable.",
        }
        for page_number in sorted(low_resolution_pages)
    )
    result = {
        "metadata": {"file_name": pdf_path.name, "pages_processed": len(pages), "processing_seconds": round(time.monotonic() - started, 2)},
        "tables": tables,
        "issues": issues,
        "drawing_info": extract_drawing_info(pdf_path),
    }
    progress("Building Excel", 95, "Preparing downloadable workbooks")
    write_workbook(job_dir / "result.xlsx", result, merge_boms=options.merge_boms)
    logger.info("Processed %s pages and %s tables in %.2fs", len(pages), len(tables), time.monotonic() - started)
    return result


def _merge_continued_tables(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for table in tables:
        if merged:
            previous = merged[-1]
            same_columns = previous["headers"] == table["headers"]
            both_generic_names = previous["name"].startswith("BOM ") and table["name"].startswith("BOM ")
            same_name = previous["name"] == table["name"] or both_generic_names
            consecutive_pages = table["page"] == previous["page"] + 1
            previous_ends_with_total = bool(previous["row_types"]) and previous["row_types"][-1] in {"subtotal", "total"}
            if same_columns and same_name and consecutive_pages and not previous_ends_with_total:
                previous["rows"].extend(table["rows"])
                previous["row_types"].extend(table["row_types"])
                previous["regions"].extend(table["regions"])
                previous["confidence"] = min(previous["confidence"], table["confidence"])
                continue
        merged.append(table)
    return merged
