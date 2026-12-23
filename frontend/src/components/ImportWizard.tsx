// Import wizard: preview a registered source file, adjust importer options and column
// mapping (each change re-runs the preview on the server), then start ingestion.

import { useEffect, useRef, useState } from "react";

import { ApiError, post } from "../api/client";
import type { EvidenceItem, Mapping, PreviewResult, SourceFile } from "../api/types";
import { formatBytes, formatUtc } from "../lib/format";
import { useApp } from "../state/app";
import { ErrorNote, Modal, Note, TsBadge } from "./common";
import { MappingForm } from "./MappingForm";

const DELIMITER_LABEL: Record<string, string> = { ",": "comma ( , )", "\t": "tab", ";": "semicolon ( ; )", "|": "pipe ( | )" };

export function ImportWizard({
  caseUuid,
  source,
  evidenceItems,
  onClose,
  onStarted,
}: {
  caseUuid: string;
  source: SourceFile;
  evidenceItems: EvidenceItem[];
  onClose: () => void;
  onStarted: () => void;
}) {
  const { notify } = useApp();
  const [preview, setPreview] = useState<PreviewResult | null>(null);
  const [importer, setImporter] = useState<string | null>(null);
  const [options, setOptions] = useState<Record<string, unknown>>({});
  const [mapping, setMapping] = useState<Mapping | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [name, setName] = useState(source.original_filename);
  const [sourceTool, setSourceTool] = useState("");
  const [sourceToolVersion, setSourceToolVersion] = useState("");
  const [evidenceId, setEvidenceId] = useState<string>(source.evidence_item_id ? String(source.evidence_item_id) : "");
  const [starting, setStarting] = useState(false);
  const [duplicate, setDuplicate] = useState<string | null>(null);
  const token = useRef(0);

  const runPreview = async (
    nextImporter: string | null,
    nextOptions: Record<string, unknown>,
    nextMapping: Mapping | null,
  ) => {
    token.current += 1;
    const mine = token.current;
    setLoading(true);
    try {
      const result = await post<PreviewResult>(`/api/cases/${caseUuid}/sources/${source.id}/preview`, {
        importer: nextImporter,
        options: nextOptions,
        mapping: nextMapping,
      });
      if (token.current !== mine) return;
      setPreview(result);
      setImporter(result.importer.name);
      setOptions(result.options);
      setMapping(result.mapping);
      setError(null);
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  };

  useEffect(() => {
    void runPreview(null, {}, null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseUuid, source.id]);

  const changeImporter = (value: string) => {
    setImporter(value);
    void runPreview(value, {}, null);
  };
  // Changing how the file is read can change the field list, so the mapping is
  // suggested afresh; changing the mapping keeps the options.
  const changeOption = (key: string, value: unknown) => {
    const next = { ...options, [key]: value };
    setOptions(next);
    void runPreview(importer, next, null);
  };
  const changeMapping = (next: Mapping) => {
    setMapping(next);
    void runPreview(importer, options, next);
  };

  const start = async (allowDuplicate: boolean) => {
    if (!preview || !mapping || !importer) return;
    setStarting(true);
    try {
      await post(`/api/cases/${caseUuid}/sources/${source.id}/ingest`, {
        name: name.trim() || source.original_filename,
        importer,
        options,
        mapping,
        source_tool: sourceTool.trim(),
        source_tool_version: sourceToolVersion.trim(),
        evidence_item_id: evidenceId ? Number(evidenceId) : null,
        allow_duplicate_source: allowDuplicate,
      });
      notify(`Ingestion of “${name}” started.`, "ok");
      onStarted();
    } catch (err) {
      if (err instanceof ApiError && err.code === "duplicate_source" && !allowDuplicate) {
        setDuplicate(err.message);
      } else {
        setError(err);
      }
    } finally {
      setStarting(false);
    }
  };

  const choices = preview?.choices ?? {};
  const isCsv = "delimiter" in options || "header_row" in options;
  const isJson = "mode" in options || "record_path" in options;
  const fields = preview?.fields ?? [];
  const recordPaths = ((choices.record_path as unknown[]) ?? []).map((p) => String(p));

  return (
    <Modal
      title={`Import ${source.original_filename}`}
      onClose={onClose}
      wide
      footer={
        <>
          {loading ? <span className="muted">Updating preview…</span> : null}
          <span className="spacer" />
          <button className="btn" onClick={onClose}>
            Close
          </button>
          <button
            className="btn primary"
            disabled={!preview || !mapping || starting || loading || preview.records.length === 0}
            onClick={() => void start(false)}
          >
            Start ingestion
          </button>
        </>
      }
    >
      <div className="stack">
        <div className="row wrap muted">
          <span>
            Source file <strong>{source.original_filename}</strong> · {formatBytes(source.size_bytes)}
          </span>
          <span className="mono">SHA-256 {source.sha256}</span>
        </div>
        <Note kind="info">
          The stored copy of the source file is never changed. Importing reads it and writes normalised records
          to the case database, each linked back to its row or element in the file.
        </Note>
        <ErrorNote error={error} />
        {duplicate ? (
          <Note kind="warn" role="alert">
            <p>{duplicate}</p>
            <p>Importing it again creates a second dataset over the same file. Records will be marked as duplicates.</p>
            <div className="row">
              <button className="btn" onClick={() => setDuplicate(null)}>
                Do not import again
              </button>
              <button
                className="btn danger"
                onClick={() => {
                  setDuplicate(null);
                  void start(true);
                }}
              >
                Import again anyway
              </button>
            </div>
          </Note>
        ) : null}

        {preview ? (
          <>
            {preview.notes.map((note, index) => (
              <Note kind="warn" key={index}>
                {note}
              </Note>
            ))}

            <section className="panel">
              <header>
                <h2>1 · How to read the file</h2>
              </header>
              <div className="body form-grid">
                <div className="field">
                  <label htmlFor="wiz-importer">Importer</label>
                  <select id="wiz-importer" value={importer ?? ""} onChange={(e) => changeImporter(e.target.value)}>
                    {preview.candidates.map((candidate) => (
                      <option key={candidate.name} value={candidate.name}>
                        {candidate.label} ({Math.round(candidate.confidence * 100)}% match)
                      </option>
                    ))}
                  </select>
                  <span className="hint">
                    {preview.importer.label} v{preview.importer.version} — generic importer; no tool-specific
                    layout is assumed.
                  </span>
                </div>
                <div className="field">
                  <label htmlFor="wiz-encoding">Text encoding</label>
                  <select
                    id="wiz-encoding"
                    value={String(options.encoding ?? "")}
                    onChange={(e) => changeOption("encoding", e.target.value)}
                  >
                    {[...new Set([String(options.encoding ?? ""), ...((choices.encoding as string[]) ?? [])])]
                      .filter(Boolean)
                      .map((encoding) => (
                        <option key={encoding} value={encoding}>
                          {encoding}
                        </option>
                      ))}
                  </select>
                </div>
                {isCsv ? (
                  <>
                    <div className="field">
                      <label htmlFor="wiz-delimiter">Delimiter</label>
                      <select
                        id="wiz-delimiter"
                        value={String(options.delimiter ?? ",")}
                        onChange={(e) => changeOption("delimiter", e.target.value)}
                      >
                        {((choices.delimiter as string[]) ?? [",", "\t", ";", "|"]).map((d) => (
                          <option key={d} value={d}>
                            {DELIMITER_LABEL[d] ?? d}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="field">
                      <label htmlFor="wiz-header-row">Header row (line number)</label>
                      <input
                        id="wiz-header-row"
                        type="number"
                        min={1}
                        value={Number(options.header_row ?? 1)}
                        disabled={options.has_header === false}
                        onChange={(e) => changeOption("header_row", Math.max(1, Number(e.target.value) || 1))}
                      />
                      <label className="check">
                        <input
                          type="checkbox"
                          checked={options.has_header !== false}
                          onChange={(e) => changeOption("has_header", e.target.checked)}
                        />
                        File has a header row
                      </label>
                    </div>
                  </>
                ) : null}
                {isJson ? (
                  <>
                    <div className="field">
                      <label htmlFor="wiz-mode">Structure</label>
                      <select
                        id="wiz-mode"
                        value={String(options.mode ?? "document")}
                        onChange={(e) => changeOption("mode", e.target.value)}
                      >
                        {((choices.mode as string[]) ?? ["document", "jsonl"]).map((mode) => (
                          <option key={mode} value={mode}>
                            {mode === "jsonl" ? "JSON Lines (one record per line)" : "Single JSON document"}
                          </option>
                        ))}
                      </select>
                    </div>
                    {options.mode !== "jsonl" ? (
                      <div className="field">
                        <label htmlFor="wiz-record-path">Record path</label>
                        <input
                          id="wiz-record-path"
                          type="text"
                          list="wiz-record-paths"
                          defaultValue={String(options.record_path ?? "")}
                          key={String(options.record_path ?? "")}
                          onBlur={(e) => {
                            if (e.target.value !== String(options.record_path ?? ""))
                              changeOption("record_path", e.target.value);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") (e.target as HTMLInputElement).blur();
                          }}
                        />
                        <datalist id="wiz-record-paths">
                          {recordPaths.map((path) => (
                            <option key={path} value={path} />
                          ))}
                        </datalist>
                        <span className="hint">
                          Where the array of records sits in the document
                          {recordPaths.length ? ` — found: ${recordPaths.map((p) => p || "(top level)").join(", ")}` : ""}
                        </span>
                      </div>
                    ) : null}
                  </>
                ) : null}
              </div>
            </section>

            <section className="panel">
              <header>
                <h2>2 · Column mapping</h2>
                <span className="muted">{fields.length} fields detected</span>
                <span className="spacer" />
                <button className="btn small" onClick={() => changeMapping(preview.suggested_mapping)}>
                  Use suggested mapping
                </button>
              </header>
              <div className="body">
                {mapping ? (
                  <MappingForm
                    fields={fields}
                    mapping={mapping}
                    onChange={changeMapping}
                    missingFields={preview.mapping_missing_fields}
                  />
                ) : null}
              </div>
            </section>

            <section className="panel">
              <header>
                <h2>3 · Preview</h2>
                <span className="muted">first {preview.records.length} records, as they would be stored</span>
              </header>
              <div className="table-scroll" style={{ maxHeight: 300 }}>
                <table className="plain preview-table">
                  <thead>
                    <tr>
                      <th>Location</th>
                      <th>Timestamp (UTC)</th>
                      <th>Status</th>
                      <th>Type</th>
                      <th>Actor</th>
                      <th>Title</th>
                      <th>Notes</th>
                      {fields.map((field) => (
                        <th key={field} className="mono">
                          {field}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {preview.records.map((record) => (
                      <tr key={record.locator}>
                        <td className="mono">{record.locator}</td>
                        <td className="mono">
                          {record.normalised.ts_utc ? (
                            formatUtc(record.normalised.ts_utc)
                          ) : (
                            <span className="faint">{record.normalised.ts_original ?? "—"}</span>
                          )}
                        </td>
                        <td>
                          <TsBadge status={record.normalised.ts_status} />
                        </td>
                        <td>{record.normalised.artifact_type}</td>
                        <td title={record.normalised.actor ?? ""}>{record.normalised.actor}</td>
                        <td title={record.normalised.title ?? ""}>{record.normalised.title}</td>
                        <td style={{ whiteSpace: "normal", minWidth: 160 }}>
                          {record.injection_flags.length > 0 ? (
                            <span className="badge warn" title={record.injection_flags.join(", ")}>
                              instruction-like text
                            </span>
                          ) : null}
                          {record.warnings.map((warning, index) => (
                            <div key={index} className="muted">
                              {warning}
                            </div>
                          ))}
                        </td>
                        {fields.map((field) => (
                          <td key={field} className="mono" title={record.fields[field] ?? ""}>
                            {record.fields[field] ?? ""}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="panel">
              <header>
                <h2>4 · Dataset details</h2>
              </header>
              <div className="body form-grid">
                <div className="field">
                  <label htmlFor="wiz-name">Dataset name</label>
                  <input id="wiz-name" type="text" value={name} onChange={(e) => setName(e.target.value)} />
                </div>
                <div className="field">
                  <label htmlFor="wiz-evidence">Evidence item</label>
                  <select id="wiz-evidence" value={evidenceId} onChange={(e) => setEvidenceId(e.target.value)}>
                    <option value="">— not linked —</option>
                    {evidenceItems.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.evidence_number} — {item.description}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="field">
                  <label htmlFor="wiz-tool">Source tool (declared by you)</label>
                  <input
                    id="wiz-tool"
                    type="text"
                    value={sourceTool}
                    onChange={(e) => setSourceTool(e.target.value)}
                    placeholder="Tool that produced this export"
                  />
                  <span className="hint">Recorded as your declaration. The workbench does not verify it.</span>
                </div>
                <div className="field">
                  <label htmlFor="wiz-tool-version">Source tool version (declared)</label>
                  <input
                    id="wiz-tool-version"
                    type="text"
                    value={sourceToolVersion}
                    onChange={(e) => setSourceToolVersion(e.target.value)}
                  />
                </div>
              </div>
            </section>
          </>
        ) : loading ? (
          <p className="muted">Reading the file…</p>
        ) : null}
      </div>
    </Modal>
  );
}
