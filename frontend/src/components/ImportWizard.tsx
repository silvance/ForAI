// Import wizard: preview a registered source file, adjust importer options and column
// mapping (each change re-runs the preview on the server), then start ingestion.

import { useEffect, useRef, useState } from "react";

import { ApiError, get, post } from "../api/client";
import type { EvidenceItem, ImporterInfo, Mapping, PreviewResult, SourceFile } from "../api/types";
import { formatBytes, formatUtc } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { holdsUnseen } from "../lib/unseen";
import { useApp } from "../state/app";
import { ErrorNote, Modal, Note, TsBadge } from "./common";
import { changedOptions, ImporterOptions } from "./ImporterOptions";
import { MappingForm } from "./MappingForm";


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
  // Why the file could not be read as chosen; what is shown of it then is of an earlier choice.
  const [unread, setUnread] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const all = useLoad(() => get<{ importers: ImporterInfo[] }>("/api/importers"), []);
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
      setUnread(null);
      setError(null);
    } catch (err) {
      if (token.current === mine) setUnread(err);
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
    setOptions({});
    void runPreview(value, {}, null);
  };
  // Changing how the file is read can change the field list, so the mapping is
  // suggested afresh; changing the mapping keeps the options.
  const changeOption = (key: string, value: unknown) => {
    const next = changedOptions(options, key, value);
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

  // Of the importer that is chosen now, not of the one before it.
  const current = preview && preview.importer.name === importer ? preview : null;
  const choices = current?.choices ?? {};
  const fields = current?.fields ?? [];
  const candidates = preview?.candidates ?? [];
  const others = (all.data?.importers ?? []).filter((item) => !candidates.some((c) => c.name === item.name));
  const notRecognised = unread instanceof ApiError && unread.code === "importer_not_recognised";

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
            disabled={!current || !mapping || starting || loading || unread !== null || current.records.length === 0}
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
        {source.notice ? (
          <Note kind={source.evidence_choice_ignored ? "warn" : "info"} role="status">
            {source.notice}
          </Note>
        ) : null}
        <ErrorNote error={error} />
        {notRecognised ? (
          <Note kind="warn" role="alert">
            No importer recognises this file. If you know what it holds, choose the importer that is to read it; the
            preview then shows what that one makes of it. Your choice is recorded with the import.
          </Note>
        ) : (
          <ErrorNote error={unread} />
        )}
        <ErrorNote error={all.error} />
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

        {(current?.notes ?? []).map((note, index) => (
          <Note kind="warn" key={index}>
            {note}
          </Note>
        ))}

        {preview || (all.data && unread) ? (
          <section className="panel">
            <header>
              <h2>1 · How to read the file</h2>
            </header>
            <div className="body form-grid">
              <div className="field">
                <label htmlFor="wiz-importer">Importer</label>
                <select id="wiz-importer" value={importer ?? ""} onChange={(e) => changeImporter(e.target.value)}>
                  {importer ? null : (
                    <option value="" disabled>
                      Choose…
                    </option>
                  )}
                  {candidates.map((candidate) => (
                    <option key={candidate.name} value={candidate.name}>
                      {candidate.label} ({Math.round(candidate.confidence * 100)}% match)
                    </option>
                  ))}
                  {others.length ? (
                    <optgroup label={preview || notRecognised ? "Do not recognise this file" : "All importers"}>
                      {others.map((item) => (
                        <option key={item.name} value={item.name}>
                          {item.label}
                        </option>
                      ))}
                    </optgroup>
                  ) : null}
                </select>
                {current ? (
                  <span className="hint">
                    {current.importer.label} v{current.importer.version} — reads the file format; no layout of a
                    particular tool is assumed.
                  </span>
                ) : null}
              </div>
              <ImporterOptions options={options} choices={choices} onChange={changeOption} />
            </div>
          </section>
        ) : null}

        {current ? (
          <>
            <section className="panel">
              <header>
                <h2>2 · Column mapping</h2>
                <span className="muted">{fields.length} fields detected</span>
                <span className="spacer" />
                <button className="btn small" onClick={() => changeMapping(current.suggested_mapping)}>
                  Use suggested mapping
                </button>
              </header>
              <div className="body">
                {mapping ? (
                  <MappingForm
                    fields={fields}
                    mapping={mapping}
                    onChange={changeMapping}
                    missingFields={current.mapping_missing_fields}
                  />
                ) : null}
              </div>
            </section>

            <section className="panel">
              <header>
                <h2>3 · Preview</h2>
                <span className="muted">first {current.records.length} records, as they would be stored</span>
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
                    {current.records.map((record) => (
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
                  {holdsUnseen(name) ? (
                    // A field shows a name as the browser draws it; here it is written out.
                    <p className="muted" role="note">
                      This name holds characters that cannot be seen. Written out: {name}
                    </p>
                  ) : null}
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
