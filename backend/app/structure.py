from __future__ import annotations

import re
from typing import Any

from .normalize import clean_text, is_numeric_column, normalize_rows, normalize_section, parse_numeric


def structure_table(raw_rows: list[list[Any]], table_id: str, page: int, bbox: list[float], confidence: float) -> dict[str, Any]:
    headers, rows = normalize_rows(raw_rows)
    if not headers:
        return {}
    headers = [header or f"COLUMN {index + 1}" for index, header in enumerate(headers)]
    row_types = []
    for row in rows:
        joined = " ".join(row).upper()
        if "GRAND TOTAL" in joined or re.search(r"\bTOTAL\b", joined):
            kind = "total"
        elif "SUB TOTAL" in joined or "SUBTOTAL" in joined:
            kind = "subtotal"
        elif not any(row):
            kind = "empty"
        else:
            kind = "item"
        for index, header in enumerate(headers):
            if "SECTION" in header and index < len(row):
                row[index] = normalize_section(row[index])
        row_types.append(kind)
    name = _table_name(headers, rows, table_id)
    return {
        "id": table_id,
        "name": name,
        "page": page,
        "bbox": bbox,
        "headers": headers,
        "rows": rows,
        "row_types": row_types,
        "confidence": round(confidence, 3),
    }


def _table_name(headers: list[str], rows: list[list[str]], table_id: str) -> str:
    for row in rows[:3]:
        for value in row:
            match = re.search(r"\b(SECTION\s+[A-Z0-9]+[A-Z]?)\b", value, re.IGNORECASE)
            if match:
                return match.group(1).upper()
    if any("WEIGHT" in header for header in headers) and len(headers) <= 3:
        return "Abstract"
    return f"BOM {table_id}"


def typed_value(header: str, value: str) -> int | float | str | None:
    if not clean_text(value):
        return None
    if is_numeric_column(header):
        return parse_numeric(value, integer="NO" in header or "NOS" in header or "QTY" in header)
    return clean_text(value)
