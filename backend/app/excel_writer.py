from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

YELLOW = "FFE600"
LIGHT_GREY = "E7E7E7"


def write_workbook(destination: Path, result: dict[str, Any], merge_boms: bool = False) -> None:
    workbook = Workbook()
    summary = workbook.active
    summary.title = "Summary"
    summary.append(["BOM Extractor Summary", ""])
    summary.append(["File", result["metadata"]["file_name"]])
    summary.append(["Processed", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    summary.append(["Pages processed", result["metadata"]["pages_processed"]])
    summary.append(["Tables found", len(result["tables"])])
    summary.append(["Validation issues", len(result["issues"])])
    summary.append(["Drawing info", "; ".join(f"{key}: {value}" for key, value in result["drawing_info"].items())])
    _format_sheet(summary, header_row=1)

    all_boms = []
    for table in result["tables"]:
        sheet_name = _safe_sheet_name(table["name"], workbook.sheetnames)
        sheet = workbook.create_sheet(sheet_name)
        headers = list(table["headers"])
        row_validation = table.get("row_validation", [])
        has_row_validation = any(value is not None for value in row_validation)
        if has_row_validation:
            headers.append("Row Check")
        if merge_boms and table["name"].lower() != "abstract":
            headers.append("Source Table")
        sheet.append(headers)
        for row_index, row in enumerate(table["rows"]):
            values = list(row)
            if has_row_validation:
                flag = row_validation[row_index] if row_index < len(row_validation) else None
                values.append("PASS" if flag is True else "CHECK" if flag is False else "N/A")
            if merge_boms and table["name"].lower() != "abstract":
                values.append(table["name"])
                all_boms.append(values)
            sheet.append(values)
            if row_index < len(table["row_types"]) and table["row_types"][row_index] in {"subtotal", "total"}:
                for cell in sheet[sheet.max_row]:
                    cell.font = Font(bold=True)
                    cell.fill = PatternFill("solid", fgColor=LIGHT_GREY)
        _format_sheet(sheet)
    if merge_boms and all_boms:
        sheet = workbook.create_sheet(_safe_sheet_name("All BOMs", workbook.sheetnames))
        first = next((table for table in result["tables"] if table["name"].lower() != "abstract"), None)
        if first:
            headers = list(first["headers"])
            if any(value is not None for value in first.get("row_validation", [])):
                headers.append("Row Check")
            headers.append("Source Table")
            sheet.append(headers)
            for row in all_boms:
                sheet.append(row)
            _format_sheet(sheet)

    info = workbook.create_sheet("Drawing Info")
    info.append(["Field", "Value"])
    for key, value in result["drawing_info"].items():
        info.append([key.replace("_", " ").title(), value])
    _format_sheet(info)

    issues = workbook.create_sheet("Validation Issues")
    issues.append(["Table", "Row", "Column", "Severity", "Message"])
    for item in result["issues"]:
        issues.append([item["table"], item["row"], item["column"], item["severity"], item["message"]])
    _format_sheet(issues)
    workbook.save(destination)


def _format_sheet(sheet: Any, header_row: int = 1) -> None:
    thin = Side(style="thin", color="B7B7B7")
    for cell in sheet[header_row]:
        cell.font = Font(bold=True, color="000000")
        cell.fill = PatternFill("solid", fgColor=YELLOW)
        cell.border = Border(bottom=thin)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.freeze_panes = f"A{header_row + 1}"
    sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        letter = get_column_letter(column[0].column)
        max_width = max((len(str(cell.value or "")) for cell in column), default=8)
        sheet.column_dimensions[letter].width = min(max(max_width + 2, 10), 48)
        for cell in column[1:]:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def _safe_sheet_name(name: str, existing: list[str]) -> str:
    base = "".join(char for char in name if char not in "[]:*?/\\")[:31] or "BOM"
    candidate = base
    index = 2
    while candidate in existing:
        suffix = f" {index}"
        candidate = base[:31 - len(suffix)] + suffix
        index += 1
    return candidate
