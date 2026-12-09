from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class JobOptions(BaseModel):
    render_dpi: int = 300
    force_ocr: bool = False
    merge_boms: bool = False

    @field_validator("render_dpi")
    @classmethod
    def valid_dpi(cls, value: int) -> int:
        if value not in {150, 200, 300, 400}:
            raise ValueError("render_dpi must be 150, 200, 300, or 400")
        return value


class TableEdit(BaseModel):
    headers: list[str] = Field(min_length=1)
    rows: list[list[str]]
