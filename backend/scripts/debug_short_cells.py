from __future__ import annotations

import argparse
import csv
import inspect
import re
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

import cv2

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

import app.table_detect as table_detect
from app.models import JobOptions
from app.normalize import is_numeric_column, normalize_header
from app.pipeline import process_pdf

FIELDS = [
    "pdf",
    "table",
    "row",
    "column_header",
    "raw_recognized_text",
    "score",
    "crop_width",
    "crop_height",
    "retried",
    "retry_text",
    "retry_score",
    "selected_text",
    "accepted_after_retry",
    "dropped_by_threshold",
    "crop_path",
]


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("_") or "cell"


def diagnose(pdf_path: Path, output_dir: Path, records: list[dict[str, Any]]) -> None:
    original_ruled_candidate = table_detect._ruled_candidate
    ruled_signature = inspect.signature(original_ruled_candidate)
    original_recognise_cells = table_detect._recognise_cells
    original_recognise_texts = table_detect._recognise_texts
    context: dict[str, Any] | None = None
    candidate_number = 0
    counts = {"retried": 0, "changed": 0}

    def trace_recognise_texts(crops, progress=None):
        nonlocal context
        results = original_recognise_texts(crops, progress)
        if context is not None and context.get("capturing_cells"):
            if not context.get("first_pass_captured"):
                context["first_pass_captured"] = True
                context["first_results"] = results
                places = context["places"]
                retry_indices = []
                for index, ((row_index, column_index), crop, (text, score)) in enumerate(
                    zip(places, crops, results)
                ):
                    normalized = unicodedata.normalize("NFKC", text).strip()
                    short_number = bool(re.fullmatch(r"\d{1,2}", normalized))
                    threshold = (
                        table_detect.SHORT_NUMERIC_MIN_SCORE
                        if short_number
                        else table_detect.MIN_SCORE
                    )
                    if (
                        not normalized
                        or score < threshold
                        or (len(normalized) <= 2 and score < table_detect.SHORT_NUMERIC_RETRY_SCORE)
                    ):
                        retry_indices.append(index)
                    header = context["headers"][column_index] if column_index < len(context["headers"]) else ""
                    if not is_numeric_column(normalize_header(header)) or len(text.strip()) > 2:
                        continue
                    record = {
                        "pdf": pdf_path.name,
                        "table": "",
                        "row": row_index + 1,
                        "column_header": header,
                        "raw_recognized_text": text,
                        "score": score,
                        "crop_width": crop.shape[1],
                        "crop_height": crop.shape[0],
                        "retried": False,
                        "retry_text": "",
                        "retry_score": "",
                        "selected_text": normalized,
                        "accepted_after_retry": table_detect._accept_cell(normalized, score),
                        "dropped_by_threshold": not normalized or score < threshold,
                        "crop": crop,
                    }
                    context["records"].append(record)
                    context["records_by_index"][index] = record
                context["retry_indices"] = retry_indices
                counts["retried"] += len(retry_indices)
            else:
                for index, (text, score) in zip(context["retry_indices"], results):
                    original_text, original_score = context["first_results"][index]
                    selected_text, selected_score = (
                        (text, score) if score > original_score else (original_text, original_score)
                    )
                    selected_text = unicodedata.normalize("NFKC", selected_text).strip()
                    record = context["records_by_index"].get(index)
                    if record is not None:
                        accepted = table_detect._accept_cell(selected_text, selected_score)
                        record.update({
                            "retried": True,
                            "retry_text": text,
                            "retry_score": score,
                            "selected_text": selected_text,
                            "accepted_after_retry": accepted,
                            "dropped_by_threshold": not accepted,
                        })
                    if score > original_score:
                        counts["changed"] += 1
        return results

    def trace_recognise_cells(image, x_bounds, y_bounds, scale, progress=None, offset=(0.0, 0.0)):
        nonlocal context
        if context is None:
            return original_recognise_cells(image, x_bounds, y_bounds, scale, progress, offset=offset)

        sx, sy = scale
        ox, oy = offset
        inset_x, inset_y = max(2, round(sx * 1.2)), max(2, round(sy))
        places = []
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
                if table_detect._cell_crop(cell) is not None:
                    places.append((row_index, column_index))
        context["places"] = places
        context["capturing_cells"] = True
        try:
            return original_recognise_cells(image, x_bounds, y_bounds, scale, progress, offset=offset)
        finally:
            context["capturing_cells"] = False

    def trace_ruled_candidate(*args, **kwargs):
        nonlocal context, candidate_number
        bound = ruled_signature.bind(*args, **kwargs)
        values = bound.arguments
        header_words = values["header_words"]
        x_bounds = values["x_bounds"]
        y_bounds = values["y_bounds"]
        top = max(
            (line for line in y_bounds if line <= min(word.y0 for word in header_words) + 2),
            default=None,
        )
        bottom = min(
            (line for line in y_bounds if line >= max(word.y1 for word in header_words) - 2),
            default=None,
        )
        headers = (
            table_detect._cell_text(header_words, x_bounds, top, bottom)
            if top is not None and bottom is not None
            else []
        )
        previous_context = context
        candidate_records: list[dict[str, Any]] = []
        candidate_number += 1
        context = {
            "headers": headers,
            "records": candidate_records,
            "records_by_index": {},
            "capturing_cells": False,
            "first_pass_captured": False,
        }
        try:
            candidate = original_ruled_candidate(*args, **kwargs)
        finally:
            context = previous_context
        table_name = (candidate or {}).get("name") or f"OCR candidate {candidate_number}"
        for record in candidate_records:
            record["table"] = table_name
            records.append(record)
        return candidate

    table_detect._recognise_texts = trace_recognise_texts
    table_detect._recognise_cells = trace_recognise_cells
    table_detect._ruled_candidate = trace_ruled_candidate
    try:
        with tempfile.TemporaryDirectory(prefix="bom-debug-") as directory:
            process_pdf(
                pdf_path,
                Path(directory),
                JobOptions(render_dpi=300, force_ocr=True),
                lambda *_: None,
            )
    finally:
        table_detect._ruled_candidate = original_ruled_candidate
        table_detect._recognise_cells = original_recognise_cells
        table_detect._recognise_texts = original_recognise_texts
    print(f"Retried short/weak cells: {counts['retried']}; results changed: {counts['changed']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Diagnose short numeric OCR cells in one or more PDFs.")
    parser.add_argument("pdf", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path.cwd())
    arguments = parser.parse_args()
    output_dir = arguments.output_dir.resolve()
    crop_dir = output_dir / "debug_cells"
    output_dir.mkdir(parents=True, exist_ok=True)
    crop_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, Any]] = []
    for pdf_path in arguments.pdf:
        if not pdf_path.is_file():
            raise FileNotFoundError(pdf_path)
        diagnose(pdf_path.resolve(), output_dir, records)

    csv_path = output_dir / "debug_short_cells.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS)
        writer.writeheader()
        for index, record in enumerate(records, start=1):
            crop_path = ""
            if record["dropped_by_threshold"]:
                crop_file = crop_dir / (
                    f"{_safe_name(record['pdf'])}_{_safe_name(record['table'])}"
                    f"_r{record['row']}_c{index}.png"
                )
                if not cv2.imwrite(str(crop_file), record["crop"]):
                    raise OSError(f"Could not save debug crop: {crop_file}")
                crop_path = str(crop_file)
            writer.writerow({field: record.get(field, "") for field in FIELDS[:-1]} | {"crop_path": crop_path})
    print(f"Wrote {len(records)} cells to {csv_path}")
    print(f"Saved dropped-cell crops under {crop_dir}")


if __name__ == "__main__":
    main()
