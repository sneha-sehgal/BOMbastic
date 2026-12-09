from __future__ import annotations

import re
from typing import Any

from .normalize import is_numeric_column
from .structure import typed_value


def row_ok(section: str, length: Any, nos: Any, unit_wt: Any, total_wt: Any) -> bool:
    try:
        weight = float(length) / 1000 * int(nos) * float(unit_wt)
        plate = re.match(r"^\s*PL(?:ATE)?\.?\s*(\d+)x", str(section), re.IGNORECASE)
        if plate:
            weight *= int(plate[1]) / 1000
        return abs(weight - float(total_wt)) <= 0.015
    except (TypeError, ValueError, OverflowError):
        return False


def validate_table(table: dict[str, Any]) -> list[dict[str, Any]]:
    issues = []
    headers = table["headers"]
    rows = table["rows"]
    item_number_columns = [i for i, header in enumerate(headers) if "ITEM" in header or "SR NO" in header]
    numeric_columns = [i for i, header in enumerate(headers) if is_numeric_column(header)]
    seen_items: dict[str, int] = {}
    for row_index, row in enumerate(rows, start=2):
        for column_index in numeric_columns:
            if column_index < len(row) and row[column_index].strip() and typed_value(headers[column_index], row[column_index]) is None:
                issues.append(_issue(table, row_index, headers[column_index], "error", "Expected a numeric value."))
        for column_index in item_number_columns:
            value = row[column_index].strip() if column_index < len(row) else ""
            if value:
                if value in seen_items:
                    issues.append(_issue(table, row_index, headers[column_index], "warning", f"Duplicate item number; first seen on row {seen_items[value]}."))
                else:
                    seen_items[value] = row_index
    length_idx = _find(headers, "LENGTH")
    unit_idx = next((i for i, h in enumerate(headers) if "UNIT WT" in h), None)
    count_idx = next((i for i, h in enumerate(headers) if "NOS" in h or "QTY REQD" in h), None)
    if count_idx is None:
        count_idx = next((i for i, h in enumerate(headers) if h == "QTY"), None)
    total_idx = next((i for i, h in enumerate(headers) if "TOTAL WT" in h), None)
    if None not in (length_idx, unit_idx, count_idx, total_idx):
        section_idx = _find(headers, "SECTION")
        flags: list[bool | None] = []
        for row_index, row in enumerate(rows, start=2):
            row_type_index = row_index - 2
            row_type = table.get("row_types", [])
            if row_type_index < len(row_type) and row_type[row_type_index] in {"subtotal", "total", "empty", "header"}:
                flags.append(None)
                continue
            section = row[section_idx] if section_idx is not None and section_idx < len(row) else ""
            valid = row_ok(
                section,
                row[length_idx] if length_idx < len(row) else "",
                row[count_idx] if count_idx < len(row) else "",
                row[unit_idx] if unit_idx < len(row) else "",
                row[total_idx] if total_idx < len(row) else "",
            )
            flags.append(valid)
            if not valid:
                issues.append(_issue(
                    table,
                    row_index,
                    headers[total_idx],
                    "warning",
                    "Stated weight differs from calculated weight by more than 0.015 kg.",
                ))
        table["row_validation"] = flags
    return issues


def _find(headers: list[str], token: str) -> int | None:
    return next((i for i, header in enumerate(headers) if token in header), None)


def _issue(table: dict[str, Any], row: int, column: str, severity: str, message: str) -> dict[str, Any]:
    return {"table": table["name"], "table_id": table["id"], "row": row, "column": column, "severity": severity, "message": message}
