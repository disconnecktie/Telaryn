// Explicit create-only import; preserve exact uploaded bytes through approval.
import { useRef, useState } from "react";
import { applyProjectImport, previewProjectImport } from "../../api";
import "./ProjectImportPanel.css";

const MAX_BYTES = 20 * 1024 * 1024;
const countLabels = {
  tickets: "Tickets", acceptance_criteria: "Acceptance criteria", subtasks: "Subtasks",
  updates: "Ticket updates", status_history: "Status transitions",
  activity_history: "Activity records", lifecycle_history: "Lifecycle events",
  ai_context_policy_history: "AI policy events", unavailable_attachments: "Unavailable attachments",
};

function Counts({ counts }) {
  return <dl className="project-import-counts">{Object.entries(countLabels).map(([key, label]) =>
    <div key={key}><dt>{label}</dt><dd>{counts?.[key] ?? 0}</dd></div>
  )}</dl>;
}

function Messages({ title, items }) {
  if (!items?.length) return null;
  return <section><h3>{title}</h3><ul>{items.map((item, index) => <li key={index}>{item}</li>)}</ul></section>;
}

export default function ProjectImportPanel({ onImported }) {
  const dialogRef = useRef(null);
  const triggerRef = useRef(null);
  const fileRef = useRef(null);
  const running = useRef(false);
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [result, setResult] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [approved, setApproved] = useState(false);
  const [refreshFailed, setRefreshFailed] = useState(false);

  function reset() {
    setFile(null); setPreview(null); setResult(null); setError("");
    setApproved(false); setRefreshFailed(false);
    if (fileRef.current) fileRef.current.value = "";
  }

  function close() {
    if (running.current) return;
    dialogRef.current?.close();
    reset();
    triggerRef.current?.focus();
  }

  function chooseFile(event) {
    const selected = event.target.files?.[0] || null;
    setFile(null); setPreview(null); setApproved(false); setError("");
    if (!selected) return;
    if (!selected.name.toLowerCase().endsWith(".json") || !selected.size || selected.size > MAX_BYTES) {
      setError("Choose a nonempty JSON export no larger than 20 MiB.");
      return;
    }
    setFile(selected);
  }

  async function inspect() {
    if (!file || running.current) return;
    running.current = true; setBusy("preview"); setError(""); setPreview(null); setApproved(false);
    try {
      setPreview(await previewProjectImport(file));
    } catch (cause) {
      setError(cause.message || "Could not preview this project.");
    } finally { running.current = false; setBusy(""); }
  }

  async function refresh(imported) {
    try { await onImported(imported); setRefreshFailed(false); }
    catch { setRefreshFailed(true); }
  }

  async function apply() {
    if (!file || !approved || !preview?.can_import || !preview.approval_token || running.current) return;
    running.current = true; setBusy("import"); setError("");
    try {
      const imported = await applyProjectImport(file, preview.approval_token);
      setResult(imported); setPreview(null); setFile(null); setApproved(false);
      await refresh(imported);
    } catch (cause) {
      setError((cause.message || "Could not confirm the import.") + " Check Projects or preview again before retrying.");
      setPreview(null); setApproved(false);
    } finally { running.current = false; setBusy(""); }
  }

  async function retryRefresh() {
    if (!result || running.current) return;
    running.current = true; setBusy("refresh");
    try { await refresh(result); }
    finally { running.current = false; setBusy(""); }
  }

  function downloadSummary() {
    const blob = new Blob([JSON.stringify(result, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "project-import-summary.json";
    document.body.appendChild(link);
    try { link.click(); } finally { link.remove(); URL.revokeObjectURL(url); }
  }

  return <>
    <button ref={triggerRef} type="button" className="secondary-button"
      onClick={() => { reset(); dialogRef.current.showModal(); }}>Import Project</button>
    <dialog ref={dialogRef} className="project-import-dialog" aria-labelledby="project-import-title"
      onCancel={(event) => { event.preventDefault(); close(); }}>
      <h2 id="project-import-title">{result ? "Project imported" : "Import Project"}</h2>
      {result ? <>
        <p role="status">{result.project.name} was imported as {result.project.local_reference}.</p>
        <Counts counts={result.counts} />
        <details><summary>Reference mappings ({result.reference_mappings.length})</summary>
          <ul>{result.reference_mappings.map((mapping) =>
            <li key={mapping.public_reference}>{mapping.source_local_reference} → {mapping.destination_local_reference} · {mapping.public_reference}</li>
          )}</ul>
        </details>
        <Messages title="Warnings" items={result.warnings} />
        {refreshFailed && <p role="alert">Import succeeded, but workspace refresh failed. Retry refresh, not the import.</p>}
        <div className="project-import-actions">
          <button type="button" className="secondary-button" onClick={downloadSummary}>Download summary</button>
          {refreshFailed && <button type="button" className="secondary-button" disabled={!!busy} onClick={retryRefresh}>Retry refresh</button>}
          <button type="button" className="secondary-button" disabled={!!busy} onClick={close}>Done</button>
        </div>
      </> : <>
        <p>Create a new project from a Telaryn JSON export. Existing work will not be merged or overwritten.</p>
        <label className="project-import-file">Project export (.json, up to 20 MiB)
          <input ref={fileRef} type="file" accept=".json,application/json" disabled={!!busy} onChange={chooseFile} />
        </label>
        {error && <p role="alert">{error}</p>}
        {preview && <>
          <h3>{preview.project.name} · {preview.project.local_reference}</h3>
          <p>{preview.project.archived ? "Archived project" : "Active project"} · {preview.project.private ? "AI context disabled" : "AI context enabled"}</p>
          <Counts counts={preview.counts} />
          <p>Ticket statuses: {Object.entries(preview.ticket_statuses).map(([status, count]) => status.replaceAll("_", " ") + ": " + count).join(", ") || "None"}</p>
          <Messages title="Conflicts" items={preview.conflicts} />
          <Messages title="Warnings" items={preview.warnings} />
          {preview.can_import && <label className="project-import-approval">
            <input type="checkbox" checked={approved} disabled={!!busy} onChange={(event) => setApproved(event.target.checked)} />
            I approve creating this project and its supported records in my current workspace.
          </label>}
        </>}
        <div className="project-import-actions">
          <button type="button" className="secondary-button" disabled={!!busy} onClick={close}>Cancel</button>
          <button type="button" className="secondary-button" disabled={!file || !!busy} onClick={inspect}>{busy === "preview" ? "Validating…" : "Preview import"}</button>
          {preview?.can_import && <button type="button" className="ai-button" disabled={!approved || !!busy || !preview.approval_token} onClick={apply}>{busy === "import" ? "Importing…" : "Import approved project"}</button>}
        </div>
        {busy === "import" && <p role="status">Import in progress. Do not close or reload this page.</p>}
      </>}
    </dialog>
  </>;
}
