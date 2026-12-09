import logging
import sys
from pathlib import Path

from openpyxl import load_workbook
import cv2
import fitz
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.excel_writer import write_workbook
from app.ingest import extract_embedded_page_image, render_page_region
from app.models import JobOptions
from app.normalize import normalize_header, normalize_section, parse_numeric
from app.pipeline import _merge_continued_tables, process_pdf
from app.table_detect import (
    _merge_split_candidates,
    _header_scan,
    _ocr_words,
    _rapid_words,
    _recognise_cells,
    _recognise_texts,
    _merged_cell_labels,
    _ruled_lines,
    _accept_cell,
    native_tables,
    _prefer_numeric_fallback,
    warm_up,
)
from app.validate import row_ok, validate_table
from app.main import app


def test_warm_up_initializes_ocr_engines_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.table_detect as table_detect

    calls = {"rapid": 0}

    class FakeRapidEngine:
        def __call__(self, _image: np.ndarray, use_cls: bool) -> tuple[None, float]:
            assert use_cls is False
            return None, 0.01

        def text_recognizer(
            self, _crops: list[np.ndarray]
        ) -> tuple[list[tuple[str, float]], float]:
            return [], 0.01

    rapid_engine = FakeRapidEngine()

    def create_rapid_engine() -> object:
        calls["rapid"] += 1
        return rapid_engine

    monkeypatch.setattr(table_detect, "_rapid_engine", None)
    monkeypatch.setattr(table_detect, "_create_rapid_engine", create_rapid_engine)

    warm_up()
    warm_up()

    assert calls == {"rapid": 1}
    assert table_detect._rapid_engine is rapid_engine


def test_app_lifespan_runs_warm_up(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.api as api

    calls: list[bool] = []
    monkeypatch.setattr(api, "warm_up", lambda: calls.append(True))

    with TestClient(app) as client:
        assert client.get("/api/health").json() == {"status": "ok"}

    assert calls == [True]


def test_numeric_normalization_only_parses_number() -> None:
    assert parse_numeric("O12,5") == 12.5
    assert parse_numeric("n/a") is None


def test_section_normalization() -> None:
    assert normalize_section("ISA 75 X 75 X 6") == "ISA 75x75x6"
    assert normalize_section("|SMB600_") == "ISMB 600"
    assert normalize_section("PLATE 1200x30") == "PL.1200x30"
    assert normalize_section("PL.250x30") == "PL.250x30"


def test_numeric_cell_falls_back_when_cell_recognition_is_malformed() -> None:
    assert _prefer_numeric_fallback("TOTAL WT", "1825€", "18256.02", 91)
    assert not _prefer_numeric_fallback("SECTION", "PLATE 1200x30", "PL.1200x30", 91)


def test_numeric_fallback_does_not_override_a_short_digit() -> None:
    assert not _prefer_numeric_fallback("NOS REQD", "2", "3", 42)
    assert _prefer_numeric_fallback("NOS REQD", "2", "2", 42)


def test_short_numeric_threshold_does_not_change_longer_values() -> None:
    assert not _accept_cell("2", 9.99)
    assert _accept_cell("2", 10)
    assert not _accept_cell("123", 29.99)
    assert _accept_cell("123", 30)


def test_rapid_words_normalize_full_width_digits() -> None:
    box = [[1, 2], [11, 2], [11, 12], [1, 12]]

    class RapidEngine:
        def __call__(self, _image: np.ndarray, use_cls: bool) -> tuple[list, float]:
            assert use_cls is False
            return [(box, "２", "0.9"), (box, "１２", "0.9")], 0.01

    words = _rapid_words(np.zeros((20, 20, 3), dtype=np.uint8), RapidEngine())

    assert [word.text for word in words] == ["2", "12"]


def test_recognise_cells_accepts_normalized_full_width_digits(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.table_detect as table_detect

    image = np.full((50, 100, 3), 255, dtype=np.uint8)
    image[15:35, 10:20] = 0
    image[15:35, 60:70] = 0
    calls = 0

    def recognize(crops: list[np.ndarray], _progress: object | None = None) -> list[tuple[str, float]]:
        nonlocal calls
        calls += 1
        values = [("２", 20.0), ("１２", 20.0)]
        if calls > 1:
            return [(text, 25.0) for text, _score in values]
        return values

    monkeypatch.setattr(table_detect, "_recognise_texts", recognize)

    result = _recognise_cells(image, [0, 50, 100], [0, 50], (1.0, 1.0))

    assert result == [[("2", 25.0), ("12", 25.0)]]


def test_recognise_cells_retries_weak_short_results_at_double_size(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import app.table_detect as table_detect

    caplog.set_level(logging.INFO, logger="app.table_detect")
    image = np.full((50, 150, 3), 255, dtype=np.uint8)
    for left in (10, 60, 110):
        image[15:35, left:left + 10] = 0
    calls: list[list[tuple[int, ...]]] = []

    def recognize(crops: list[np.ndarray], _progress: object | None = None) -> list[tuple[str, float]]:
        calls.append([crop.shape for crop in crops])
        if len(calls) == 1:
            return [("", 0.0), ("1", 20.0), ("123", 40.0)]
        return [("4", 55.0), ("2", 45.0)]

    monkeypatch.setattr(table_detect, "_recognise_texts", recognize)

    result = _recognise_cells(image, [0, 50, 100, 150], [0, 50], (1.0, 1.0))

    assert len(calls) == 2
    assert len(calls[0]) == 3
    assert len(calls[1]) == 2
    assert calls[1] == [(height * 2, width * 2, channels) for height, width, channels in calls[0][:2]]
    assert result == [[("4", 55.0), ("2", 45.0), ("123", 40.0)]]
    assert "Retried 2 short/weak cells; 2 results changed" in caplog.text


def test_embedded_sample_image_retains_native_resolution() -> None:
    sample = Path(__file__).parents[2] / "samples" / "drawing_sample_3_1.pdf"

    embedded = extract_embedded_page_image(sample, 1)

    assert embedded is not None
    assert embedded.image.shape[:2] == (12567, 2229)
    assert embedded.dpi == pytest.approx(400, abs=1)


def test_table_region_rendering_uses_at_least_300_dpi() -> None:
    sample = Path(__file__).parents[2] / "samples" / "drawing_sample_3_1.pdf"
    rect = (132.5, 2127.8, 262.9, 2322.2)

    region = render_page_region(sample, 1, rect, 300)

    assert region.dpi >= 300
    assert region.image.shape[1] > 500
    assert region.image.shape[0] > 700


def test_pipeline_reports_low_cell_ocr_resolution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.pipeline as pipeline
    from app.ingest import PageInfo

    monkeypatch.setattr(
        pipeline,
        "inspect_pdf",
        lambda *_args, **_kwargs: [PageInfo(1, 100, 100, False, [])],
    )
    monkeypatch.setattr(pipeline, "render_page", lambda *_args, **_kwargs: (100, 100))
    monkeypatch.setattr(pipeline, "extract_embedded_page_image", lambda *_args: None)
    monkeypatch.setattr(
        pipeline,
        "ocr_tables",
        lambda *_args, **_kwargs: [{
            "rows": [],
            "bbox": [0, 0, 100, 100],
            "confidence": 0.5,
            "cell_ocr_dpi": 200,
        }],
    )
    monkeypatch.setattr(pipeline, "structure_table", lambda *_args: None)
    monkeypatch.setattr(pipeline, "validate_table", lambda *_args: [])
    monkeypatch.setattr(pipeline, "write_workbook", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(pipeline, "extract_drawing_info", lambda *_args: {})

    result = pipeline.process_pdf(
        tmp_path / "input.pdf",
        tmp_path,
        JobOptions(),
        lambda *_args: None,
    )

    assert any(
        issue["message"] == "Low resolution: single-digit cells may be unreliable."
        for issue in result["issues"]
    )


def test_ocr_header_normalization() -> None:
    assert normalize_header("||TEM NO.") == "ITEM NO"
    assert normalize_header("ERECTION MKD.") == "ERECTION MARK"
    assert normalize_header("|UNIT WT.| (Kgs)") == "UNIT WT (Kgs)"
    assert normalize_header("LENGTH] IN mm.") == "LENGTH IN mm"
    assert normalize_header("LENGTH} IN mm.") == "LENGTH IN mm"
    assert normalize_header("‘SECTION") == "SECTION"
    assert normalize_header("ABSTRACT SECTION") == "SECTION"


def test_weight_validation_flags_mismatch() -> None:
    table = {
        "id": "p1-t1", "name": "BOM", "headers": ["LENGTH IN mm", "NOS REQD", "UNIT WT (Kg/m)", "TOTAL WT (Kgs)"],
        "rows": [["1000", "2", "10", "15"]],
    }
    issues = validate_table(table)
    assert len(issues) == 1
    assert "differs from calculated" in issues[0]["message"]
    assert table["row_validation"] == [False]


def test_row_ok_uses_plate_area_and_absolute_tolerance() -> None:
    assert row_ok("PLATE 250x10", "1000", "2", "78.5", "39.25")
    assert row_ok("ISMB 200", "1000", "2", "10", "20.014")
    assert not row_ok("ISMB 200", "1000", "2", "10", "20.016")
    assert not row_ok("ISMB 200", "", "2", "10", "20")


def test_ruled_line_threshold_retains_light_grid_lines() -> None:
    gray = np.full((100, 100), 255, dtype=np.uint8)
    gray[40, 10:90] = 210
    gray[60, 10:90] = 240

    horizontal, _ = _ruled_lines(gray)

    assert horizontal[40].any()
    assert not horizontal[60].any()


def test_rapid_cell_recognition_maps_text_to_cells(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.table_detect as table_detect

    image = np.full((100, 100, 3), 255, dtype=np.uint8)
    cv2.putText(image, "1", (15, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2)
    seen_crops: list[np.ndarray] = []

    def recognize(
        crops: list[np.ndarray], _progress: object | None = None
    ) -> list[tuple[str, float]]:
        seen_crops.extend(crops)
        return [("1", 91.0)]

    monkeypatch.setattr(table_detect, "_recognise_texts", recognize)

    result = _recognise_cells(image, [0, 50, 100], [0, 50, 100], (1.0, 1.0))

    assert len(seen_crops) == 1
    assert result == [[("1", 91.0), ("", 0.0)], [("", 0.0), ("", 0.0)]]


def test_validate_table_sets_row_flags_and_skips_subtotals() -> None:
    table = {
        "id": "p1-t1",
        "name": "BOM",
        "headers": ["SECTION", "LENGTH", "NOS REQD", "UNIT WT", "TOTAL WT"],
        "rows": [
            ["ISMB 200", "1000", "2", "10", "20"],
            ["ISMB 200", "1000", "2", "10", "15"],
            ["SUB TOTAL", "", "", "", "35"],
        ],
        "row_types": ["item", "item", "subtotal"],
    }

    issues = validate_table(table)

    assert table["row_validation"] == [True, False, None]
    assert len(issues) == 1
    assert issues[0]["row"] == 3


def test_excel_writer_creates_expected_sheets(tmp_path: Path) -> None:
    result = {
        "metadata": {"file_name": "sample.pdf", "pages_processed": 1},
        "tables": [{"id": "p1-t1", "name": "SECTION 4", "headers": ["ITEM NO", "SECTION"], "rows": [["1", "PLATE 10"]], "row_types": ["item"], "row_validation": [False]}],
        "issues": [], "drawing_info": {},
    }
    output = tmp_path / "test.xlsx"
    write_workbook(output, result)
    workbook = load_workbook(output)
    assert "Summary" in workbook.sheetnames
    assert "SECTION 4" in workbook.sheetnames
    assert workbook["SECTION 4"]["C1"].value == "Row Check"
    assert workbook["SECTION 4"]["C2"].value == "CHECK"


def test_excel_writer_creates_workbook_when_no_tables_are_found(tmp_path: Path) -> None:
    output = tmp_path / "empty-result.xlsx"
    write_workbook(
        output,
        {"metadata": {"file_name": "drawing.pdf", "pages_processed": 1}, "tables": [], "issues": [], "drawing_info": {}},
    )

    workbook = load_workbook(output)
    assert "Summary" in workbook.sheetnames
    assert "Validation Issues" in workbook.sheetnames


def test_native_parser_finds_ruled_bom(tmp_path: Path) -> None:
    pdf_path = tmp_path / "ruled-bom.pdf"
    _create_ruled_bom_pdf(pdf_path)

    tables = native_tables(pdf_path, 1)
    assert len(tables) == 1
    assert tables[0]["rows"][1][1] == "PLATE 10"


def test_native_parser_finds_borderless_bom(tmp_path: Path) -> None:
    pdf_path = tmp_path / "borderless-bom.pdf"
    _create_borderless_bom_pdf(pdf_path)

    tables = native_tables(pdf_path, 1)
    assert len(tables) == 1
    assert tables[0]["rows"][0][:3] == ["ITEM NO", "SECTION", "LENGTH"]
    assert tables[0]["rows"][1][1] == "PLATE 10"


def test_repeated_header_split_is_rejoined() -> None:
    headers = ["ITEM NO", "SECTION", "LENGTH"]
    first = {"bbox": [10, 10, 100, 40], "bbox_pixels": [10, 10, 100, 40], "rows": [headers, ["1", "PLATE 10", "1000"]], "name": None, "confidence": 0.9}
    second = {"bbox": [10, 45, 100, 80], "bbox_pixels": [10, 45, 100, 80], "rows": [headers, ["2", "ISMC 200", "2000"]], "name": None, "confidence": 0.8}

    tables = _merge_split_candidates([first, second], page_height=1000)

    assert len(tables) == 1
    assert tables[0]["rows"] == [headers, ["1", "PLATE 10", "1000"], ["2", "ISMC 200", "2000"]]


def test_matching_tables_across_pages_are_merged() -> None:
    first = {
        "headers": ["ITEM NO", "SECTION"], "name": "BOM p1-t1", "page": 1,
        "rows": [["1", "PLATE 10"]], "row_types": ["item"], "regions": [{"page": 1, "bbox": [0, 0, 10, 10]}],
        "confidence": 0.9,
    }
    second = {
        "headers": ["ITEM NO", "SECTION"], "name": "BOM p2-t1", "page": 2,
        "rows": [["2", "ISMC 200"]], "row_types": ["item"], "regions": [{"page": 2, "bbox": [0, 0, 10, 10]}],
        "confidence": 0.8,
    }

    tables = _merge_continued_tables([first, second])

    assert len(tables) == 1
    assert tables[0]["rows"] == [["1", "PLATE 10"], ["2", "ISMC 200"]]
    assert [region["page"] for region in tables[0]["regions"]] == [1, 2]


def test_merged_vertical_section_label_is_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.table_detect as table_detect

    image = np.full((100, 50, 3), 255, dtype=np.uint8)
    image[18:55, 10:24] = 0
    horizontal = np.zeros((100, 50), dtype=np.uint8)
    for y in (10, 70, 90):
        horizontal[y, :40] = 255
    monkeypatch.setattr(
        table_detect,
        "_recognise_texts",
        lambda crops, _progress=None: [("SECTION 4A", 95), ("", 0)],
    )

    labels = _merged_cell_labels(image, horizontal, 0, 40, [10, 30, 50, 70, 90], (1, 1))

    assert labels == [(10, 70, "SECTION 4A")]


def test_rapid_cell_batches_report_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.table_detect as table_detect

    class FakeRecognizer:
        def text_recognizer(
            self, input: list[np.ndarray]
        ) -> tuple[list[tuple[str, float]], float]:
            return [("1", 0.9) for _ in input], 0.01

    monkeypatch.setattr(table_detect, "_rapid_engine", FakeRecognizer())
    updates: list[tuple[int, int]] = []
    crops = [np.zeros((12, 24, 3), dtype=np.uint8) for _ in range(65)]

    result = _recognise_texts(crops, lambda done, total: updates.append((done, total)))

    assert len(result) == 65
    assert updates == [(32, 65), (64, 65), (65, 65)]


def test_header_scan_avoids_full_region_when_ruled_table_header_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.table_detect as table_detect

    calls: list[tuple[int, ...]] = []
    word = table_detect.OCRWord("ITEM", 1, 1, 20, 10, 95)

    def fake_ocr(image: np.ndarray, engine: object | None) -> tuple[list, object | None]:
        calls.append(image.shape)
        return [word], engine

    monkeypatch.setattr(table_detect, "_ocr_words", fake_ocr)
    monkeypatch.setattr(table_detect, "_header_groups", lambda words, keywords: [(words, 3)])

    words, _ = _header_scan(
        np.zeros((1000, 100, 3), dtype=np.uint8),
        None,
        scan_bottom=True,
        fallback_to_full=False,
    )

    assert words == [word]
    assert calls == [(300, 100, 3), (220, 100, 3)]


def test_rapid_ocr_result_shape_is_supported() -> None:
    class RapidEngine:
        def __call__(self, _image: np.ndarray, use_cls: bool) -> tuple[list, float]:
            assert use_cls is False
            return [([ [1, 2], [11, 2], [11, 12], [1, 12] ], "SECTION", "0.95")], 0.01

    words = _rapid_words(np.zeros((20, 20, 3), dtype=np.uint8), RapidEngine())

    assert [(word.text, word.confidence) for word in words] == [("SECTION", 95.0)]


def test_missing_rapid_runtime_reports_install_guidance(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.table_detect as table_detect

    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)

    with pytest.raises(RuntimeError, match="RapidOCR is not installed"):
        table_detect._create_rapid_engine()


def test_sample_drawing_extracts_bom_and_abstract(tmp_path: Path) -> None:
    sample = Path(__file__).parents[2] / "samples" / "drawing_sample_3_1.pdf"
    result = process_pdf(
        sample,
        tmp_path,
        JobOptions(),
        lambda _stage, _percent, _message: None,
    )

    assert len(result["tables"]) == 2
    bom = next(table for table in result["tables"] if table["name"] == "SECTION 4")
    abstract = next(table for table in result["tables"] if table["name"] == "Abstract")
    assert len(bom["rows"]) >= 100
    assert any(row[2].startswith("ISMB") for row in bom["rows"])
    assert len(bom["row_validation"]) == len(bom["rows"])
    assert any(flag is False for flag in bom["row_validation"])
    assert not any(
        issue["message"] == "Low resolution: single-digit cells may be unreliable."
        for issue in result["issues"]
    )
    assert any(set(row[0].upper().split()) >= {"TOTAL", "WEIGHT"} and row[1] == "18256.02" for row in abstract["rows"])
    assert (tmp_path / "result.xlsx").exists()


def test_upload_pipeline_returns_workbook(tmp_path: Path) -> None:
    pdf_path = tmp_path / "upload-bom.pdf"
    _create_ruled_bom_pdf(pdf_path)
    client = TestClient(app)
    response = client.post(
        "/api/jobs",
        files={"file": ("sample.pdf", pdf_path.read_bytes(), "application/pdf")},
        data={"options": '{"render_dpi":150}'},
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]

    status = client.get(f"/api/jobs/{job_id}/status")
    assert status.json()["complete"] is True
    result = client.get(f"/api/jobs/{job_id}/result")
    assert len(result.json()["tables"]) == 1
    preview = client.get(f"/api/jobs/{job_id}/page/1.png?overlay=1")
    assert preview.status_code == 200
    assert preview.content.startswith(b"\x89PNG")
    download = client.get(f"/api/jobs/{job_id}/download.xlsx")
    assert download.status_code == 200
    assert download.content[:2] == b"PK"


def test_upload_without_detected_bom_still_returns_workbook(tmp_path: Path) -> None:
    pdf_path = tmp_path / "notes-only.pdf"
    document = fitz.open()
    page = document.new_page(width=200, height=100)
    page.insert_text((20, 40), "Notes only")
    document.save(pdf_path)
    document.close()
    client = TestClient(app)

    response = client.post(
        "/api/jobs",
        files={"file": ("notes-only.pdf", pdf_path.read_bytes(), "application/pdf")},
        data={"options": '{"render_dpi":150}'},
    )
    assert response.status_code == 202
    job_id = response.json()["job_id"]

    assert client.get(f"/api/jobs/{job_id}/status").json()["complete"] is True
    assert client.get(f"/api/jobs/{job_id}/result").json()["tables"] == []
    download = client.get(f"/api/jobs/{job_id}/download.xlsx")
    assert download.status_code == 200
    assert download.content[:2] == b"PK"


def _create_ruled_bom_pdf(pdf_path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=500, height=300)
    x_positions = [30, 130, 260, 360, 470]
    y_positions = [40, 85, 130, 175]
    for x in x_positions:
        page.draw_line((x, y_positions[0]), (x, y_positions[-1]))
    for y in y_positions:
        page.draw_line((x_positions[0], y), (x_positions[-1], y))
    values = [
        ["ITEM NO", "SECTION", "LENGTH", "TOTAL WT"],
        ["1", "PLATE 10", "1000", "78.5"],
        ["2", "ISMC 200", "2000", "50"],
    ]
    for row_index, row in enumerate(values):
        for column_index, value in enumerate(row):
            page.insert_text((x_positions[column_index] + 4, y_positions[row_index] + 28), value, fontsize=9)
    document.save(pdf_path)
    document.close()


def _create_borderless_bom_pdf(pdf_path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=500, height=300)
    x_positions = [30, 140, 290, 390]
    values = [
        ["ITEM NO", "SECTION", "LENGTH", "TOTAL WT"],
        ["1", "PLATE 10", "1000", "78.5"],
        ["2", "ISMC 200", "2000", "50"],
    ]
    for row_index, row in enumerate(values):
        y = 50 + row_index * 40
        for column_index, value in enumerate(row):
            page.insert_text((x_positions[column_index], y), value, fontsize=10)
    document.save(pdf_path)
    document.close()
