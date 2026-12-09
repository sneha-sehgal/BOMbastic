import { ChangeEvent, DragEvent, useEffect, useMemo, useState } from "react";
import DinoGame from "./components/DinoGame";

const API = import.meta.env.VITE_API_URL ?? "";
const stages = ["Uploading", "Rendering pages", "Detecting tables", "Reading cells", "Validating", "Building Excel"];

type Table = {
  id: string;
  name: string;
  page: number;
  headers: string[];
  rows: string[][];
  bbox: number[];
  confidence: number;
  row_types: string[];
  row_validation?: (boolean | null)[];
  issues: Issue[];
};
type Issue = { table: string; row: number; column: string; severity: string; message: string };
type Result = {
  metadata: { file_name: string; pages_processed: number; processing_seconds: number };
  tables: Table[];
  issues: Issue[];
  drawing_info: Record<string, string>;
};
type Status = { stage: string; percent: number; message: string; complete: boolean; error?: string | null };

export default function App() {
  const [file, setFile] = useState<File | null>(null);
  const [jobId, setJobId] = useState("");
  const [status, setStatus] = useState<Status | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [selectedId, setSelectedId] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [optionsOpen, setOptionsOpen] = useState(false);
  const [dpi, setDpi] = useState(300);
  const [forceOcr, setForceOcr] = useState(false);
  const [mergeBoms, setMergeBoms] = useState(false);
  const [dragging, setDragging] = useState(false);

  const selectedTable = useMemo(
    () => result?.tables.find((table) => table.id === selectedId) ?? result?.tables[0] ?? null,
    [result, selectedId],
  );
  const previewUrl = selectedTable && jobId
    ? `${API}/api/jobs/${jobId}/page/${selectedTable.page}.png?overlay=1`
    : "";

  useEffect(() => {
    if (!jobId) return;
    let active = true;
    let timeout: number | undefined;
    const poll = async () => {
      try {
        const response = await fetch(`${API}/api/jobs/${jobId}/status`);
        if (!response.ok) throw new Error(await response.text());
        const next: Status = await response.json();
        if (!active) return;
        setStatus(next);
        if (next.complete) {
          if (next.error) {
            setError(next.error);
            setBusy(false);
            return;
          }
          const resultResponse = await fetch(`${API}/api/jobs/${jobId}/result`);
          if (!resultResponse.ok) throw new Error(await resultResponse.text());
          const data: Result = await resultResponse.json();
          if (!active) return;
          setResult(data);
          setSelectedId(data.tables[0]?.id ?? "");
          setBusy(false);
        } else {
          timeout = window.setTimeout(poll, 800);
        }
      } catch (reason) {
        if (!active) return;
        setError(reason instanceof Error ? reason.message : "Could not read processing status.");
        setBusy(false);
      }
    };
    void poll();
    return () => {
      active = false;
      if (timeout !== undefined) window.clearTimeout(timeout);
    };
  }, [jobId]);

  function chooseFile(candidate?: File) {
    if (!candidate) return;
    setError("");
    setResult(null);
    if (candidate.type !== "application/pdf" && !candidate.name.toLowerCase().endsWith(".pdf")) {
      setError("Choose a PDF file.");
      return;
    }
    if (candidate.size > 50 * 1024 * 1024) {
      setError("The PDF must be smaller than 50 MB.");
      return;
    }
    setFile(candidate);
  }

  function onInput(event: ChangeEvent<HTMLInputElement>) {
    chooseFile(event.target.files?.[0]);
  }
  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    chooseFile(event.dataTransfer.files?.[0]);
  }
  async function startJob() {
    if (!file) return;
    setBusy(true);
    setJobId("");
    setError("");
    setStatus({ stage: "Uploading", percent: 5, message: "Uploading PDF", complete: false });
    const form = new FormData();
    form.append("file", file);
    form.append("options", JSON.stringify({ render_dpi: dpi, force_ocr: forceOcr, merge_boms: mergeBoms }));
    try {
      const response = await fetch(`${API}/api/jobs`, { method: "POST", body: form });
      if (!response.ok) throw new Error(await response.text());
      const data: { job_id: string } = await response.json();
      setJobId(data.job_id);
    } catch (reason) {
      setBusy(false);
      setError(reason instanceof Error ? reason.message : "Upload failed.");
    }
  }
  function reset() {
    setFile(null);
    setJobId("");
    setStatus(null);
    setResult(null);
    setSelectedId("");
    setError("");
    setBusy(false);
  }
  async function saveTable(table: Table) {
    try {
      const response = await fetch(`${API}/api/jobs/${jobId}/tables/${table.id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ headers: table.headers, rows: table.rows }),
      });
      if (!response.ok) throw new Error(await response.text());
      const updated: Result = await (await fetch(`${API}/api/jobs/${jobId}/result`)).json();
      setResult(updated);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to save edits.");
    }
  }
  function updateCell(rowIndex: number, columnIndex: number, value: string) {
    if (!result || !selectedTable) return;
    const updatedRows = selectedTable.rows.map((row, r) => row.map((cell, c) => r === rowIndex && c === columnIndex ? value : cell));
    setResult({ ...result, tables: result.tables.map((table) => table.id === selectedTable.id ? { ...table, rows: updatedRows } : table) });
  }

  return (
    <main className="shell">
      <header className="topbar">
        <a className="brand" href="#" onClick={(event) => { event.preventDefault(); reset(); }}>
          <span className="brand-mark" aria-hidden="true" />
          <span><b>BOMbastic</b></span>
        </a>
        <span className="local-badge"><span /> LOCAL PROCESSING</span>
      </header>

      {!result && !busy && (
        <section className="hero">
          <div className="eyebrow">DRAWING TO DATA</div>
          <h1>Turn drawing BOMs<br />into Excel in seconds.</h1>
          <p>Extract, review and validate bill of materials tables from fabrication drawings.</p>
          <div
            className={`dropzone ${dragging ? "dragging" : ""}`}
            onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
            onDragLeave={() => setDragging(false)}
            onDrop={onDrop}
          >
            <div className="upload-icon" aria-hidden="true">↑</div>
            <h2>{file ? file.name : "Drop your drawing PDF here"}</h2>
            <p>{file ? `${(file.size / 1024 / 1024).toFixed(2)} MB · Ready to process` : "or browse files from your computer"}</p>
            <label className="button button-outline">
              Browse files
              <input aria-label="Browse PDF files" type="file" accept="application/pdf,.pdf" onChange={onInput} />
            </label>
            <small>PDF only · Up to 50 MB · Up to 20 pages</small>
          </div>
          <button className="options-toggle" onClick={() => setOptionsOpen(!optionsOpen)} aria-expanded={optionsOpen}>
            <span>Processing options</span><span>{optionsOpen ? "−" : "+"}</span>
          </button>
          {optionsOpen && <div className="options-panel">
            <label>Render DPI<select value={dpi} onChange={(event) => setDpi(Number(event.target.value))}>{[150, 200, 300, 400].map((value) => <option key={value}>{value}</option>)}</select></label>
            <div className="ocr-install-note" role="status">
              <strong>RapidOCR (ONNX Runtime)</strong>
              <span>OCR runs locally on CPU using bundled models.</span>
            </div>
            <label className="check-option"><input type="checkbox" checked={forceOcr} onChange={(event) => setForceOcr(event.target.checked)} /> Treat as scanned (force OCR)</label>
            <label className="check-option"><input type="checkbox" checked={mergeBoms} onChange={(event) => setMergeBoms(event.target.checked)} /> Merge BOMs into one sheet</label>
          </div>}
          <button className="button button-primary start-button" disabled={!file} onClick={() => void startJob()}>Extract BOM <span aria-hidden="true">→</span></button>
          {error && <div className="error-banner" role="alert">{error}</div>}
        </section>
      )}

      {busy && (
        <section className="processing-card">
          <div className="eyebrow">PROCESSING DRAWING</div>
          <h1>{status?.stage ?? "Preparing upload"}</h1>
          <DinoGame />
          <div className="processing-message">
            <span className="progress-spinner" aria-hidden="true" />
            <p>{status?.message ?? "Extracting BOM..."}</p>
          </div>
          <div className="progress-track"><div style={{ width: `${status?.percent ?? 5}%` }} /></div>
          <div className="progress-meta"><span>{status?.percent ?? 5}%</span><span>{file?.name}</span></div>
          <div className="stage-list">{stages.map((stage, index) => {
            const current = stages.indexOf(status?.stage ?? "");
            const done = index < current;
            return <span key={stage} className={done ? "done" : index === current ? "current" : ""}>{done ? "✓" : String(index + 1).padStart(2, "0")} &nbsp;{stage}</span>;
          })}</div>
          {error && <div className="error-banner" role="alert">{error}</div>}
        </section>
      )}

      {result && !selectedTable && (
        <section className="results">
          <div className="results-heading">
            <div><div className="eyebrow">EXTRACTION COMPLETE</div><h1>No BOM tables detected</h1><p>{result.metadata.file_name} · {result.metadata.pages_processed} page(s) processed</p></div>
            <div className="actions">
              <a className="button button-primary" href={`${API}/api/jobs/${jobId}/download.xlsx`}>Download Excel ↓</a>
              <a className="button button-secondary" href={`${API}/api/jobs/${jobId}/download.csv`}>Download CSV</a>
              <button className="button button-secondary" onClick={reset}>Upload another</button>
            </div>
          </div>
          <div className="empty-state">Try treating the PDF as scanned, or increase the render DPI and run it again.</div>
        </section>
      )}

      {result && selectedTable && (
        <section className="results">
          <div className="results-heading">
            <div><div className="eyebrow">EXTRACTION COMPLETE</div><h1>Review your BOM</h1><p>{result.metadata.file_name} · Processed in {result.metadata.processing_seconds}s</p></div>
            <div className="actions">
              <a className="button button-primary" href={`${API}/api/jobs/${jobId}/download.xlsx`}>Download Excel ↓</a>
              <a className="button button-secondary" href={`${API}/api/jobs/${jobId}/download.csv`}>Download CSV</a>
            </div>
          </div>
          <div className="summary-cards">
            <Summary label="PAGES PROCESSED" value={result.metadata.pages_processed} />
            <Summary label="TABLES FOUND" value={result.tables.length} />
            <Summary label="ROWS EXTRACTED" value={result.tables.reduce((sum, table) => sum + table.rows.length, 0)} />
            <Summary label="FLAGGED CELLS" value={result.issues.length} warning={result.issues.length > 0} />
          </div>
          <div className="review-layout">
            <aside className="preview-panel">
              <div className="panel-title"><span>DRAWING PREVIEW</span><span>PAGE {selectedTable.page}</span></div>
              <div className="preview-image"><img src={previewUrl} alt={`Page ${selectedTable.page} with detected BOM regions highlighted`} /></div>
              <div className="detected-list"><div className="panel-title"><span>DETECTED TABLES</span><span>{result.tables.length}</span></div>
                {result.tables.map((table) => <button key={table.id} className={`table-select ${table.id === selectedTable.id ? "active" : ""}`} onClick={() => setSelectedId(table.id)}>
                  <span><i />{table.name}</span><small>Page {table.page} · {table.rows.length} rows</small>
                </button>)}
              </div>
            </aside>
            <div className="data-panel">
              <div className="data-heading"><div><h2>{selectedTable.name}</h2><p>{selectedTable.rows.length} rows · confidence {Math.round(selectedTable.confidence * 100)}%</p></div><button className="button button-secondary small" onClick={() => void saveTable(selectedTable)}>Save edits</button></div>
              {result.tables.length === 0 && <p>No tables found in this drawing. Try enabling force OCR or increasing render DPI.</p>}
              <div className="grid-scroll"><table><thead><tr>{selectedTable.headers.map((header, index) => <th key={`${header}-${index}`}>{header}</th>)}{selectedTable.row_validation?.some((value) => value !== null && value !== undefined) && <th>ROW CHECK</th>}</tr></thead>
                <tbody>{selectedTable.rows.map((row, rowIndex) => <tr key={rowIndex} className={[
                  ["subtotal", "total"].includes(selectedTable.row_types[rowIndex]) ? "summary-row" : "",
                  selectedTable.row_validation?.[rowIndex] === false ? "row-validation-failed" : "",
                ].filter(Boolean).join(" ")}>
                  {selectedTable.headers.map((_, columnIndex) => {
                    const issue = selectedTable.issues?.find((item) => item.row === rowIndex + 2 && item.column === selectedTable.headers[columnIndex]);
                    return <td key={columnIndex} className={issue ? "invalid-cell" : ""} title={issue?.message}>
                      <input aria-label={`Row ${rowIndex + 1}, ${selectedTable.headers[columnIndex]}`} value={row[columnIndex] ?? ""} onChange={(event) => updateCell(rowIndex, columnIndex, event.target.value)} />
                    </td>;
                  })}
                  {selectedTable.row_validation?.some((value) => value !== null && value !== undefined) && <td className={selectedTable.row_validation[rowIndex] === false ? "row-check-failed" : "row-check-status"}>
                    {selectedTable.row_validation[rowIndex] === true ? "PASS" : selectedTable.row_validation[rowIndex] === false ? "CHECK" : "—"}
                  </td>}
                </tr>)}</tbody>
              </table></div>
              {result.issues.length > 0 && <div className="issues"><strong>Validation notes</strong>{result.issues.slice(0, 5).map((issue, index) => <p key={index}><span>{issue.severity}</span> {issue.table}, row {issue.row}: {issue.message}</p>)}</div>}
              {result.tables.length === 0 && <button className="button button-secondary" onClick={reset}>Upload another</button>}
            </div>
          </div>
          <div className="bottom-actions"><button className="button button-secondary" onClick={reset}>Upload another drawing</button><span>All processing runs locally on your machine.</span></div>
          {error && <div className="error-banner" role="alert">{error}</div>}
        </section>
      )}
      <footer>Built for careful review · Your drawings stay on your machine</footer>
    </main>
  );
}

function Summary({ label, value, warning = false }: { label: string; value: number; warning?: boolean }) {
  return <div className="summary-card"><span>{label}</span><strong className={warning ? "warning" : ""}>{value}</strong></div>;
}
