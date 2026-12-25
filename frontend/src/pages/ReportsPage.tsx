// Reports: a report is assembled by the server from the examiner's confirmed findings and
// the case's own facts, stored once, and written as files from what was stored. This page
// composes one (with a preview that stores nothing), lists the stored ones and writes
// their files.

import { useMemo, useState } from "react";

import { get, post } from "../api/client";
import type {
  Annotation,
  ReportFile,
  ReportFormat,
  ReportList,
  ReportMeta,
  ReportOutline,
  ReportRequest,
  ReportView,
} from "../api/types";
import { CopyButton, Empty, ErrorNote, Modal, Note } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { ReportDocument } from "../components/ReportDocument";
import { allAnnotations } from "../lib/annotations";
import { formatBytes, formatCount, formatUtc } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { useApp } from "../state/app";

const FORMATS: { id: ReportFormat; label: string; hint: string }[] = [
  { id: "html", label: "HTML", hint: "One self-contained page with a print layout. For a PDF, open it in a browser and print to PDF." },
  { id: "docx", label: "DOCX", hint: "A word-processor document with the same sections." },
  { id: "csv", label: "CSV", hint: "Findings and their references, one row per reference. An apostrophe is put in where a spreadsheet could take a piece of a value for a formula; the JSON file holds every value as stored." },
  { id: "json", label: "JSON", hint: "The stored report itself, byte for byte; its SHA-256 is the report's content hash." },
];

/** What the server takes into one report; more are refused, never left out. */
const MAX_FINDINGS = 500;

function Outline({ outline, stored }: { outline: ReportOutline; stored: boolean }) {
  return (
    <div className="report-outline">
      <span>
        {outline.findings} confirmed finding{outline.findings === 1 ? "" : "s"}
      </span>
      {outline.drafts ? <span className="badge warn">{outline.drafts} draft{outline.drafts === 1 ? "" : "s"}, marked as not approved</span> : null}
      {outline.notes ? <span>{outline.notes} note{outline.notes === 1 ? "" : "s"}</span> : null}
      <span>{outline.references} reference{outline.references === 1 ? "" : "s"}</span>
      {outline.remarks.length ? (
        <ul className="report-remarks" aria-label={stored ? "About this report" : "Before you store this"}>
          {outline.remarks.map((remark) => (
            <li key={remark}>{remark}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function emptyRequest(): ReportRequest {
  return {
    title: "",
    scope_statement: "",
    methodology_statement: "",
    limitations_statement: "",
    finding_uuids: null,
    include_drafts: false,
    include_notes: false,
    note_tag: "",
    verify: true,
  };
}

export function ReportsPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const { cases } = useApp();
  const archived = cases.find((c) => c.case_uuid === caseUuid)?.status === "archived";
  const base = `/api/cases/${caseUuid}`;
  const selected = params.report || "";

  const list = useLoad<ReportList>(() => get(`${base}/reports`), [caseUuid]);
  const stored = useLoad<ReportView>(selected ? () => get(`${base}/reports/${selected}`) : null, [caseUuid, selected]);
  const findings = useLoad<Annotation[]>(() => allAnnotations(caseUuid, { kind: "finding" }), [caseUuid]);

  const [request, setRequest] = useState<ReportRequest>(emptyRequest);
  const [preview, setPreview] = useState<ReportView | null>(null);
  const [busy, setBusy] = useState<"" | "preview" | "store" | ReportFormat>("");
  const [error, setError] = useState<unknown>(null);
  const [written, setWritten] = useState<ReportFile | null>(null);

  const change = (patch: Partial<ReportRequest>) => {
    setRequest((current) => ({ ...current, ...patch }));
    setPreview(null); // what was previewed is no longer what would be stored
  };

  const choosable = useMemo(
    () =>
      (findings.data ?? []).filter(
        (item) => item.status === "confirmed" || (request.include_drafts && item.status === "draft"),
      ),
    [findings.data, request.include_drafts],
  );
  const confirmedCount = (findings.data ?? []).filter((item) => item.status === "confirmed").length;

  const chosenCount = choosable.filter((item) => request.finding_uuids?.includes(item.item_uuid)).length;

  const body = (): ReportRequest => ({
    ...request,
    finding_uuids:
      request.finding_uuids === null
        ? null
        : request.finding_uuids.filter((uuid) => choosable.some((item) => item.item_uuid === uuid)),
  });

  const run = async (what: "preview" | "store") => {
    setBusy(what);
    setError(null);
    try {
      if (what === "preview") {
        setPreview(await post<ReportView>(`${base}/reports/preview`, body()));
      } else {
        const made = await post<{ report: ReportMeta }>(`${base}/reports`, body());
        setPreview(null);
        setRequest(emptyRequest());
        await list.reload();
        navigate("/reports", { report: made.report.report_uuid });
      }
    } catch (err) {
      setError(err);
    } finally {
      setBusy("");
    }
  };

  const write = async (format: ReportFormat) => {
    setBusy(format);
    setError(null);
    try {
      setWritten(await post<ReportFile>(`${base}/reports/${selected}/files`, { format }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy("");
    }
  };

  const listPane = (
    <>
      <div className="pane-head">
        <span>Stored reports</span>
        <button className="btn small" onClick={() => navigate("/reports")} disabled={!selected}>
          <Icon name="plus" /> New report
        </button>
      </div>
      <div className="pane-body">
        {list.error ? <ErrorNote error={list.error} /> : null}
        {list.data && list.data.reports.length === 0 ? (
          <Empty title="No report has been stored">
            A stored report is kept as it was assembled; the case can change afterwards, the report does not.
          </Empty>
        ) : null}
        {list.data && list.data.total > list.data.reports.length ? (
          <p className="report-list-cut small">
            The case holds {list.data.total} stored reports. The newest {list.data.reports.length} are listed here.
          </p>
        ) : null}
        <ul className="report-list">
          {(list.data?.reports ?? []).map((report) => (
            <li key={report.report_uuid}>
              <button
                className={`report-list-item${report.report_uuid === selected ? " selected" : ""}`}
                onClick={() => navigate("/reports", { report: report.report_uuid })}
              >
                <strong dir="auto">{report.title}</strong>
                <span className="muted small">
                  {formatUtc(report.created_at)} · {report.created_by_name}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </>
  );

  const composePane = (
    <>
      <div className="pane-head">
        <span>New report</span>
      </div>
      <div className="pane-body pad">
        {archived ? <Note kind="info">This case is archived: its stored reports can be read and written as files, but no new report can be stored.</Note> : null}
        <div className="stack">
          <div className="field">
            <label htmlFor="report-title">Title</label>
            <input id="report-title" value={request.title} maxLength={200} onChange={(e) => change({ title: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="report-scope">Examination scope — your statement</label>
            <textarea id="report-scope" rows={4} maxLength={8000} value={request.scope_statement} onChange={(e) => change({ scope_statement: e.target.value })} />
            <span className="hint">What you were asked to examine and what you looked at. The workbench adds what the case holds; it does not know what you read.</span>
          </div>
          <div className="field">
            <label htmlFor="report-method">Analysis methodology — your statement</label>
            <textarea id="report-method" rows={4} maxLength={8000} value={request.methodology_statement} onChange={(e) => change({ methodology_statement: e.target.value })} />
            <span className="hint">The workbench adds the importers, versions and model tasks used in this case.</span>
          </div>
          <div className="field">
            <label htmlFor="report-limits">Limitations — your statement</label>
            <textarea id="report-limits" rows={3} maxLength={8000} value={request.limitations_statement} onChange={(e) => change({ limitations_statement: e.target.value })} />
          </div>
          <fieldset className="report-choice">
            <legend>Findings</legend>
            <label className="check">
              <input type="radio" name="report-findings" checked={request.finding_uuids === null} onChange={() => change({ finding_uuids: null })} />
              Every confirmed finding ({findings.data ? formatCount(confirmedCount) : "…"})
            </label>
            <label className="check">
              <input type="radio" name="report-findings" checked={request.finding_uuids !== null} onChange={() => change({ finding_uuids: [] })} />
              Only the ones I choose
            </label>
            {findings.error ? <ErrorNote error={findings.error} /> : null}
            {request.finding_uuids !== null && findings.data && choosable.length > 0 ? (
              <span className="hint">
                {formatCount(chosenCount)} of {formatCount(choosable.length)} chosen. A report holds at
                most {MAX_FINDINGS}.
              </span>
            ) : null}
            {request.finding_uuids !== null && findings.data ? (
              <ul className="report-pick">
                {choosable.length === 0 ? <li className="muted">No confirmed finding in this case.</li> : null}
                {choosable.map((item) => (
                  <li key={item.item_uuid}>
                    <label className="check">
                      <input
                        type="checkbox"
                        checked={request.finding_uuids?.includes(item.item_uuid) ?? false}
                        onChange={(e) =>
                          change({
                            finding_uuids: e.target.checked
                              ? [...(request.finding_uuids ?? []), item.item_uuid]
                              : (request.finding_uuids ?? []).filter((uuid) => uuid !== item.item_uuid),
                          })
                        }
                      />
                      <span dir="auto">{item.title}</span>
                      {item.status === "draft" ? <span className="badge warn">Draft</span> : null}
                      {item.origin === "ai_assisted" ? <span className="badge ai">AI-assisted</span> : null}
                    </label>
                  </li>
                ))}
              </ul>
            ) : null}
            <label className="check">
              <input type="checkbox" checked={request.include_drafts} onChange={(e) => change({ include_drafts: e.target.checked })} />
              Also include drafts, in a section of their own marked "not approved"
            </label>
          </fieldset>
          <fieldset className="report-choice">
            <legend>Notes</legend>
            <label className="check">
              <input type="checkbox" checked={request.include_notes} onChange={(e) => change({ include_notes: e.target.checked })} />
              Include my notes
            </label>
            {request.include_notes ? (
              <div className="field">
                <label htmlFor="report-tag">Only notes with this tag (empty: all)</label>
                <input id="report-tag" value={request.note_tag} maxLength={60} onChange={(e) => change({ note_tag: e.target.value })} />
              </div>
            ) : null}
          </fieldset>
          <label className="check">
            <input type="checkbox" checked={request.verify} onChange={(e) => change({ verify: e.target.checked })} />
            Run case verification and state its result in the report (takes longer on a large case)
          </label>
          {error && !selected ? <ErrorNote error={error} /> : null}
          <div className="row">
            <button className="btn" disabled={!request.title.trim() || busy !== ""} onClick={() => void run("preview")}>
              {busy === "preview" ? "Assembling…" : "Preview"}
            </button>
            <button
              className="btn primary"
              disabled={!request.title.trim() || busy !== "" || archived}
              title="Assemble the report now and keep it as it is"
              onClick={() => void run("store")}
            >
              {busy === "store" ? "Storing…" : "Store report"}
            </button>
          </div>
        </div>
      </div>
    </>
  );

  const previewPane = (
    <>
      <div className="pane-head">
        <span>Preview — not stored</span>
      </div>
      <div className="pane-body pad">
        {preview ? (
          <>
            <Outline outline={preview.outline} stored={false} />
            <ReportDocument sections={preview.sections} />
          </>
        ) : (
          <Empty title="Nothing previewed">
            The preview shows what the report would hold now. Nothing is stored and case verification is not run until you store the report.
          </Empty>
        )}
      </div>
    </>
  );

  // Only the report that is selected, and only as the server gave it: one it refuses is not
  // shown, and no file of it is offered.
  const shown = !stored.error && stored.data?.report?.report_uuid === selected ? stored.data : null;
  const meta = shown?.report;
  const storedPane = (
    <>
      <div className="pane-head">
        <span>Stored report</span>
        <span className="row">
          {(shown ? FORMATS : []).map((format) => (
            <button key={format.id} className="btn small" title={format.hint} disabled={busy !== ""} onClick={() => void write(format.id)}>
              <Icon name="download" /> {busy === format.id ? "Writing…" : format.label}
            </button>
          ))}
        </span>
      </div>
      <div className="pane-body pad">
        {stored.error ? <ErrorNote error={stored.error} /> : null}
        {error && selected ? <ErrorNote error={error} /> : null}
        {shown && meta ? (
          <>
            <h2 className="report-title" dir="auto">
              {meta.title}
            </h2>
            <div className="kv">
              <div className="k">Stored</div>
              <div className="v">
                {formatUtc(meta.created_at)} by {meta.created_by_name} ({meta.created_by_id})
              </div>
              <div className="k">Content SHA-256</div>
              <div className="v mono">
                {meta.content_sha256} <CopyButton text={meta.content_sha256} />
              </div>
            </div>
            <Note kind="info">
              This is the report as it was assembled. What changed in the case afterwards is not in it; store a new report for that. For a PDF, write the HTML file, open it in a browser and print it.
            </Note>
            <Outline outline={shown.outline} stored />
            <ReportDocument sections={shown.sections} />
          </>
        ) : null}
      </div>
    </>
  );

  return (
    <div className="page flush">
      <Panes
        storageKey={selected ? "reports-stored" : "reports-new"}
        panes={
          selected
            ? [
                { id: "list", label: "Stored reports", width: 280, min: 200, max: 480, content: listPane },
                { id: "report", label: "Stored report", content: storedPane },
              ]
            : [
                { id: "list", label: "Stored reports", width: 280, min: 200, max: 480, content: listPane },
                { id: "compose", label: "New report", width: 440, min: 340, max: 700, content: composePane },
                { id: "preview", label: "Preview", content: previewPane },
              ]
        }
      />
      {written ? (
        <Modal
          title="File written"
          onClose={() => setWritten(null)}
          footer={
            <>
              <a className="btn primary" href={written.download_url} download={written.file_name}>
                <Icon name="download" /> Download the file
              </a>
              <button className="btn" onClick={() => setWritten(null)}>
                Close
              </button>
            </>
          }
        >
          <div className="kv">
            <div className="k">File name</div>
            <div className="v mono">{written.file_name}</div>
            <div className="k">Folder</div>
            <div className="v mono">{written.directory}</div>
            <div className="k">Size</div>
            <div className="v">{formatBytes(written.size_bytes)}</div>
            <div className="k">SHA-256</div>
            <div className="v mono">
              {written.sha256} <CopyButton text={written.sha256} />
            </div>
          </div>
          <Note kind="info">
            The file's name and hash are in the audit log. The file holds text from the evidence: keep it where the case may be kept.
            {written.format === "html" ? " For a PDF, open it in a browser and print it to PDF." : ""}
          </Note>
        </Modal>
      ) : null}
    </div>
  );
}
