from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import fitz
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw

from .excel_writer import write_workbook
from .models import JobOptions, TableEdit
from .pipeline import process_pdf
from .table_detect import warm_up

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "50")) * 1024 * 1024
MAX_PAGES = int(os.getenv("MAX_PDF_PAGES", "20"))
JOB_TTL_SECONDS = int(os.getenv("JOB_TTL_HOURS", "12")) * 3600
ROOT = Path(tempfile.gettempdir()) / "bom-extractor-jobs"
ROOT.mkdir(parents=True, exist_ok=True)
JOBS: dict[str, dict[str, Any]] = {}
LOCK = threading.RLock()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    warm_up()
    yield


app = FastAPI(title="BOM Extractor", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/jobs", status_code=202)
async def create_job(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    options: str = Form("{}"),
) -> dict[str, str]:
    if file.content_type not in {"application/pdf", "application/octet-stream"} and not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(415, "Only PDF files are accepted")
    try:
        parsed_options = JobOptions.model_validate_json(options)
    except Exception as exc:
        raise HTTPException(422, f"Invalid processing options: {exc}") from exc
    contents = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(contents) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit")
    if not contents.startswith(b"%PDF-"):
        raise HTTPException(415, "The uploaded file does not have a valid PDF signature")
    job_id = uuid.uuid4().hex
    job_dir = ROOT / job_id
    job_dir.mkdir()
    safe_name = Path(file.filename or "drawing.pdf").name
    if not safe_name.lower().endswith(".pdf"):
        safe_name += ".pdf"
    pdf_path = job_dir / "input.pdf"
    pdf_path.write_bytes(contents)
    try:
        with fitz.open(pdf_path) as document:
            if not document.page_count:
                raise ValueError("PDF contains no pages")
            if document.page_count > MAX_PAGES:
                raise ValueError(f"PDF has {document.page_count} pages; the limit is {MAX_PAGES}")
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(422, f"Invalid or unsupported PDF: {exc}") from exc
    with LOCK:
        JOBS[job_id] = {
            "created": time.time(),
            "directory": job_dir,
            "status": {"stage": "Uploading", "percent": 0, "message": "Upload received", "complete": False},
            "result": None,
            "error": None,
            "file_name": safe_name,
            "options": parsed_options,
        }
    background_tasks.add_task(_run_job, job_id)
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}/status")
def job_status(job_id: str) -> dict[str, Any]:
    job = _get_job(job_id)
    return {**job["status"], "error": job["error"]}


@app.get("/api/jobs/{job_id}/result")
def job_result(job_id: str) -> dict[str, Any]:
    job = _get_job(job_id)
    if job["error"]:
        raise HTTPException(500, job["error"])
    if job["result"] is None:
        raise HTTPException(409, "Processing is not complete")
    return job["result"]


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str) -> StreamingResponse:
    _get_job(job_id)
    async def stream():
        while True:
            job = _get_job(job_id)
            yield f"data: {json.dumps(job['status'])}\n\n"
            if job["status"]["complete"] or job["error"]:
                break
            import asyncio
            await asyncio.sleep(0.5)
    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/api/jobs/{job_id}/page/{page_number}.png")
def page_preview(job_id: str, page_number: int, overlay: int = 0) -> FileResponse:
    job = _get_job(job_id)
    source = job["directory"] / f"page-{page_number}.png"
    if not source.exists():
        raise HTTPException(404, "Page preview not found")
    if not overlay or job["result"] is None:
        return FileResponse(source, media_type="image/png")
    image = Image.open(source).convert("RGB")
    draw = ImageDraw.Draw(image)
    with fitz.open(job["directory"] / "input.pdf") as document:
        page = document[page_number - 1]
        scale_x = image.width / page.rect.width
        scale_y = image.height / page.rect.height
    for table in job["result"]["tables"]:
        regions = table.get("regions", [{"page": table["page"], "bbox": table["bbox"]}])
        for region in regions:
            if region["page"] != page_number:
                continue
            x0, y0, x1, y1 = region["bbox"]
            draw.rectangle(
                (x0 * scale_x, y0 * scale_y, x1 * scale_x, y1 * scale_y),
                outline="#FFE600",
                width=max(3, round(min(scale_x, scale_y) * 2)),
            )
    output = job["directory"] / f"page-{page_number}-overlay.png"
    image.save(output)
    return FileResponse(output, media_type="image/png")


@app.put("/api/jobs/{job_id}/tables/{table_id}")
def update_table(job_id: str, table_id: str, edited: TableEdit) -> dict[str, str]:
    job = _get_job(job_id)
    if job["result"] is None:
        raise HTTPException(409, "Processing is not complete")
    table = next((item for item in job["result"]["tables"] if item["id"] == table_id), None)
    if table is None:
        raise HTTPException(404, "Table not found")
    if any(len(row) != len(edited.headers) for row in edited.rows):
        raise HTTPException(422, "Each row must contain the same number of cells as the header")
    table["headers"] = edited.headers
    table["rows"] = edited.rows
    from .validate import validate_table
    table["issues"] = validate_table(table)
    job["result"]["issues"] = [issue for item in job["result"]["tables"] for issue in item.get("issues", [])]
    write_workbook(job["directory"] / "result.xlsx", job["result"], job["options"].merge_boms)
    return {"status": "saved"}


@app.get("/api/jobs/{job_id}/download.xlsx")
def download_xlsx(job_id: str) -> FileResponse:
    job = _get_job(job_id)
    if job["result"] is None:
        raise HTTPException(409, "Processing is not complete")
    return FileResponse(job["directory"] / "result.xlsx", filename="bom-extractor.xlsx")


@app.get("/api/jobs/{job_id}/download.csv")
def download_csv(job_id: str) -> StreamingResponse:
    job = _get_job(job_id)
    if job["result"] is None:
        raise HTTPException(409, "Processing is not complete")
    import csv
    import io
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Source Table", "Page", *max((table["headers"] for table in job["result"]["tables"]), key=len, default=[])])
    for table in job["result"]["tables"]:
        writer.writerows([[table["name"], table["page"], *row] for row in table["rows"]])
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="bom-extractor.csv"'})


def _get_job(job_id: str) -> dict[str, Any]:
    with LOCK:
        job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(404, "Job not found or expired")
    if time.time() - job["created"] > JOB_TTL_SECONDS:
        with LOCK:
            JOBS.pop(job_id, None)
        shutil.rmtree(job["directory"], ignore_errors=True)
        raise HTTPException(404, "Job expired")
    return job


def _run_job(job_id: str) -> None:
    job = _get_job(job_id)
    def update(stage: str, percent: int, message: str) -> None:
        with LOCK:
            job["status"] = {"stage": stage, "percent": percent, "message": message, "complete": False}
    try:
        input_path = job["directory"] / "input.pdf"
        result = process_pdf(input_path, job["directory"], job["options"], update)
        result["metadata"]["file_name"] = job["file_name"]
        with LOCK:
            job["result"] = result
            job["status"] = {"stage": "Complete", "percent": 100, "message": f"Found {len(result['tables'])} table(s)", "complete": True}
    except Exception as exc:
        logger.exception("Job %s failed", job_id)
        with LOCK:
            job["error"] = str(exc)
            job["status"] = {"stage": "Failed", "percent": 100, "message": str(exc), "complete": True}


STATIC_DIR = Path(os.environ.get("STATIC_DIR", Path(__file__).resolve().parents[2] / "static"))
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="web")
