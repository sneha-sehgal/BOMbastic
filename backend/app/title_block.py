from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import fitz


LABELS = {
    "drawing_number": r"drawing\s*(?:no|number)",
    "job_number": r"job\s*(?:no|number)",
    "revision": r"revision|rev",
    "date": r"\bdate\b",
    "client": r"\bclient\b",
    "project": r"\bproject\b",
    "title": r"\bdrawing\s*title|\btitle\b",
    "scale": r"\bscale\b",
    "drawn_by": r"\bdrawn\s*by",
    "checked_by": r"\bchecked\s*by",
    "approved_by": r"\bapproved\s*by",
}


def extract_drawing_info(pdf_path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {}
    document = fitz.open(pdf_path)
    try:
        for page in document:
            words = page.get_text("words")
            for key, pattern in LABELS.items():
                if key in result:
                    continue
                label = re.compile(pattern, re.IGNORECASE)
                for word in words:
                    if label.search(word[4]):
                        nearby = [item for item in words if item[1] <= word[3] + 20 and item[0] > word[2] and item[0] - word[2] < 160]
                        value = " ".join(item[4] for item in sorted(nearby, key=lambda item: (item[1], item[0])))
                        if value:
                            result[key] = value.strip()
                            break
    finally:
        document.close()
    return result
