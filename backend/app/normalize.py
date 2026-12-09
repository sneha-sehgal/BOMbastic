from __future__ import annotations

import re
from typing import Any

from rapidfuzz import fuzz, process


HEADER_SYNONYMS = {
    "erection mark": "ERECTION MARK",
    "erection mkd": "ERECTION MARK",
    "mark": "ERECTION MARK",
    "item no": "ITEM NO",
    "item number": "ITEM NO",
    "sr no": "SR NO",
    "section": "SECTION",
    "abstract section": "SECTION",
    "description": "DESCRIPTION",
    "length": "LENGTH",
    "length in mm": "LENGTH IN mm",
    "nos reqd": "NOS REQD",
    "qty": "QTY",
    "qty reqd": "QTY REQD",
    "unit wt": "UNIT WT",
    "unit wt kg/m": "UNIT WT (Kg/m)",
    "unit wt (kg/m)": "UNIT WT (Kg/m)",
    "unit wt kgs": "UNIT WT (Kgs)",
    "unit wt (kgs)": "UNIT WT (Kgs)",
    "total wt": "TOTAL WT",
    "total wt kgs": "TOTAL WT (Kgs)",
    "total wt (kgs)": "TOTAL WT (Kgs)",
    "qty weight": "QTY. WEIGHT",
    "remarks": "REMARKS",
    "weight": "WEIGHT",
}

NUMERIC_HINTS = ("NO", "QTY", "LENGTH", "WT", "WEIGHT", "NOS")


def clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def normalize_header(value: Any) -> str:
    text = clean_text(value).upper().replace(".", "")
    text = re.sub(r"^[|!1]+TEM\b", "ITEM", text)
    text = text.replace("|", "").replace("]", "").replace("}", "")
    text = text.strip(" '\"‘’`")
    text = re.sub(r"\s+", " ", text)
    key = text.lower()
    if key in HEADER_SYNONYMS:
        return HEADER_SYNONYMS[key]
    return text


def normalize_section(value: Any) -> str:
    text = clean_text(value)
    text = re.sub(r"^[|!1]SMB", "ISMB", text, flags=re.IGNORECASE)
    text = re.sub(r"^[|!1]SMC", "ISMC", text, flags=re.IGNORECASE)
    text = text.replace("×", "x").replace("X", "x")
    text = re.sub(r"\s*x\s*", "x", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"^(?:PLATE|PLT\.?|PL\.?)\s*(\d)", r"PL.\1", text, flags=re.IGNORECASE)
    text = re.sub(r"^(ISA)\s*", "ISA ", text, flags=re.IGNORECASE)
    text = re.sub(r"^(ISMC|ISMB|ISJB|ISHB)\s*", r"\1 ", text, flags=re.IGNORECASE)
    return text.strip().strip("_")


def parse_numeric(value: Any, *, integer: bool = False) -> int | float | None:
    text = clean_text(value)
    if not text:
        return None
    text = text.replace(",", ".")
    text = text.translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "S": "5", "B": "8"}))
    match = re.search(r"-?\d+(?:\.\d+)?", text)
    if not match:
        return None
    number = float(match.group())
    return int(number) if integer and number.is_integer() else number


def header_score(cells: list[Any], keywords: list[str]) -> int:
    candidate_text = " ".join(normalize_header(cell) for cell in cells if clean_text(cell))
    if not candidate_text:
        return 0
    score = 0
    for keyword in keywords:
        if keyword in candidate_text:
            score += 1
            continue
        match = process.extractOne(keyword, [candidate_text], scorer=fuzz.partial_ratio)
        if match and match[1] >= 80:
            score += 1
    return score


def normalize_rows(rows: list[list[Any]]) -> tuple[list[str], list[list[str]]]:
    if not rows:
        return [], []
    headers = [normalize_header(cell) for cell in rows[0]]
    width = len(headers)
    normalized = []
    for row in rows[1:]:
        values = [clean_text(cell) for cell in row[:width]]
        normalized.append(values + [""] * (width - len(values)))
    return headers, normalized


def is_numeric_column(header: str) -> bool:
    upper = header.upper()
    return any(hint in upper for hint in NUMERIC_HINTS)
