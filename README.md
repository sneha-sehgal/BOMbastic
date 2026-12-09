---
title: BOM Extractor
emoji: 📐
colorFrom: blue
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# BOM Extractor

A local-first web app for finding fabrication bill-of-materials tables in PDF drawings, reviewing extracted values, and exporting Excel or CSV. It uses free, open-source libraries and does not send drawings to a cloud service.

## Deploy on Hugging Face

Create a Hugging Face Space with the Docker SDK and CPU Basic hardware, then push this repository to it. The container serves the frontend and API on port `7860`. See the [Hugging Face Docker Spaces guide](https://huggingface.co/docs/hub/spaces-sdks-docker) for setup details.

When hosted, uploaded drawings are processed on the Space instance rather than on the visitor's computer. Use a private Space for confidential drawings.

> **Parser scope:** the first implementation detects ruled tables reliably when a PDF exposes usable table lines. OCR and grid extraction are available for scanned pages, but dense, rotated, partially ruled drawings may require manual review. The drawing in `samples/drawing_sample_3_1.pdf` is included as a target fixture; the current native detector does not yet extract its BOM correctly.

## Architecture

```mermaid
flowchart LR
  Browser[React review UI] -->|multipart PDF and options| API[FastAPI]
  API --> Queue[Background job]
  Queue --> Native[PyMuPDF and pdfplumber]
  Queue --> OCR[OpenCV and local RapidOCR]
  Native --> Struct[Normalize and validate]
  OCR --> Struct
  Struct --> XLSX[openpyxl workbook]
  API -->|status, preview, result, downloads| Browser
```

## Requirements

- Python 3.11+
- Node.js 18+ and npm
- RapidOCR with ONNX Runtime for local CPU OCR; models are bundled with the package

### Windows setup

1. Install Python 3.11+ and Node.js 18+.
2. In the project root, create and activate a virtual environment:

   ```powershell
   py -3.11 -m venv .venv
   .venv\Scripts\activate
   pip install -r backend\requirements.txt
   npm install
   npm --prefix frontend install
   ```

3. Run `run.bat`, or use `npm run dev`. Open the Vite URL shown in the terminal (normally `http://localhost:5173`).

### macOS / Linux setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
npm install
npm --prefix frontend install
```

Then start both services with `npm run dev`. RapidOCR's models are bundled with the installed package, so OCR does not download models at runtime.

The backend API is at `http://localhost:8000`; its health check is `/api/health`.

RapidOCR is the only OCR engine and runs locally on CPU through ONNX Runtime. The backend installs `rapidocr-onnxruntime==1.2.3`, which supports Windows, macOS, and Linux.

## Configuration

| Setting | Default | Description |
|---|---:|---|
| OCR engine | RapidOCR (ONNX Runtime) | Local CPU OCR using bundled models; no model download configuration is needed |
| `MAX_UPLOAD_MB` | `50` | Maximum upload size |
| `MAX_PDF_PAGES` | `20` | Page-count limit |
| `JOB_TTL_HOURS` | `12` | Temporary job lifetime |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated Vite origins |

Header-detection vocabulary is loaded from `backend/app/config/keywords.yaml`; edit its `header_keywords` list when tailoring the classifier to a drawing family.

## API

- `POST /api/jobs` — multipart `file` and JSON-string `options`; returns a job ID.
- `GET /api/jobs/{id}/status` and `/events` — processing stage/progress.
- `GET /api/jobs/{id}/result` — tables and validation issues.
- `GET /api/jobs/{id}/page/{n}.png?overlay=1` — rendered page preview.
- `PUT /api/jobs/{id}/tables/{table_id}` — save edited headers and rows.
- `GET /api/jobs/{id}/download.xlsx` and `/download.csv` — exports.

## Tests

```bash
cd backend
pytest
```

## Known limitations and tuning

- Native parsing uses ruled-grid and text-alignment discovery from pdfplumber. OCR also recovers ruled and borderless grids from aligned text, combines adjacent chunks with repeated headers, and merges matching continuations across pages. Ambiguous layouts and merged cells still need manual review.
- Rotated section labels in merged table cells are recovered with RapidOCR; verify labels and values during review. Full-page orientation correction, tile-based rendering of extreme page sizes, and per-column OCR tuning are not yet implemented.
- Rendering and OCR analysis cap very large page dimensions at 6,000 pixels to reduce CPU and memory use while retaining readable text for BOM extraction.
- RapidOCR runs locally on CPU and recognizes individual ruled-table cell crops to preserve small numeric values. Its detection and recognition models are bundled with the package and are not downloaded at runtime.
- Weight checks apply when recognized length, unit-weight, quantity, and total-weight columns are present. Length is assumed to be millimetres.
- Rows with the required weight columns receive a `PASS`/`CHECK` flag in the review grid and workbook. The check compares calculated and stated total weight within 0.015 kg; plate sections apply their first `PL...x` dimension as the width factor. Verify OCR values and units against the drawing.
- Title-block extraction is best-effort native text label proximity, not a full title-block detector.
- Debug intermediate image output and automatic expiry cleanup are not yet implemented. Job files are stored under the OS temporary directory; expired jobs are removed when accessed.
- The fixture `samples/drawing_sample_3_1.pdf` is a dense fabrication drawing. Its rasterized BOM grid is extracted with local OCR; as with all OCR output, verify quantities and weights against the source before fabrication.
- If table detection misses a ruled table, increase render DPI for OCR or force OCR for image-only pages.

This project is a review aid: always verify quantities and weights against the source drawing before fabrication.
