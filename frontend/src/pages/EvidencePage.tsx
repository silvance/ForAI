import { useEffect, useRef, useState, type DragEvent, type FormEvent } from "react";

import { get, patch, post, uploadRaw } from "../api/client";
import type { Dataset, EvidenceItem, Job, SourceFile } from "../api/types";
import { ErrorNote, Modal, Note, ProgressBar, StatusBadge } from "../components/common";
import { Icon } from "../components/Icon";
import { ImportWizard } from "../components/ImportWizard";
import { formatBytes, formatCount, formatUtcSeconds, shortHash } from "../lib/format";
import { useInterval, useLoad } from "../lib/hooks";
import { useApp } from "../state/app";

function EvidenceItemDialog({
  caseUuid,
  item,
  onClose,
  onSaved,
}: {
  caseUuid: string;
  item: EvidenceItem | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [number, setNumber] = useState(item?.evidence_number ?? "");
  const [description, setDescription] = useState(item?.description ?? "");
  const [itemType, setItemType] = useState(item?.item_type ?? "");
  const [notes, setNotes] = useState(item?.notes ?? "");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    const body = { evidence_number: number.trim(), description, item_type: itemType, notes };
    try {
      if (item) await patch(`/api/cases/${caseUuid}/evidence/${item.id}`, body);
      else await post(`/api/cases/${caseUuid}/evidence`, body);
      onSaved();
      onClose();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={item ? `Edit evidence item ${item.evidence_number}` : "New evidence item"} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="ev-number">Evidence number</label>
          <input id="ev-number" type="text" required value={number} onChange={(e) => setNumber(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="ev-description">Description</label>
          <input
            id="ev-description"
            type="text"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="ev-type">Item type</label>
          <input
            id="ev-type"
            type="text"
            value={itemType}
            onChange={(e) => setItemType(e.target.value)}
            placeholder="e.g. mobile phone, laptop, cloud export"
          />
        </div>
        <div className="field">
          <label htmlFor="ev-notes">Notes</label>
          <textarea id="ev-notes" rows={3} value={notes} onChange={(e) => setNotes(e.target.value)} />
        </div>
        <div className="row">
          <span className="spacer" />
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={busy || !number.trim()}>
            Save
          </button>
        </div>
      </form>
    </Modal>
  );
}

function WithdrawDialog({
  caseUuid,
  dataset,
  onClose,
  onDone,
}: {
  caseUuid: string;
  dataset: Dataset;
  onClose: () => void;
  onDone: () => void;
}) {
  const [reason, setReason] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      await post(`/api/cases/${caseUuid}/datasets/${dataset.id}/withdraw`, { withdrawn: true, reason: reason.trim() });
      onDone();
      onClose();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal
      title={`Withdraw dataset “${dataset.name}”`}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn danger" disabled={busy || !reason.trim()} onClick={() => void submit()}>
            Withdraw dataset
          </button>
        </>
      }
    >
      <div className="stack">
        <p>
          Withdrawing hides this dataset’s {formatCount(dataset.record_count)} records from search and AI
          retrieval. Nothing is deleted: the records, the source file and earlier AI runs that cited them remain,
          and the dataset can be restored. The withdrawal and your reason are written to the audit log.
        </p>
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="withdraw-reason">Reason (required)</label>
          <textarea id="withdraw-reason" rows={3} value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
      </div>
    </Modal>
  );
}

interface SourcePage {
  sources: SourceFile[];
  total: number;
  next_before_id: number | null;
}

interface UploadState {
  name: string;
  sent: number;
  total: number;
  abort: () => void;
}

export function EvidencePage({ caseUuid }: { caseUuid: string }) {
  const app = useApp();
  const base = `/api/cases/${caseUuid}`;
  const evidence = useLoad(() => get<{ evidence_items: EvidenceItem[] }>(`${base}/evidence`), [caseUuid]);
  const sources = useLoad(() => get<SourcePage>(`${base}/sources`), [caseUuid]);
  // Pages after the first, as far as they were asked for; the first one is loaded again
  // with everything else.
  const [olderSources, setOlderSources] = useState<{ first: SourcePage; pages: SourcePage[] } | null>(null);
  const datasets = useLoad(() => get<{ datasets: Dataset[] }>(`${base}/datasets`), [caseUuid]);
  const jobs = useLoad(() => get<{ jobs: Job[]; total?: number }>(`${base}/jobs`), [caseUuid]);

  const [editing, setEditing] = useState<EvidenceItem | "new" | null>(null);
  const [wizard, setWizard] = useState<SourceFile | null>(null);
  const [withdrawing, setWithdrawing] = useState<Dataset | null>(null);
  const [upload, setUpload] = useState<UploadState | null>(null);
  const [uploadEvidence, setUploadEvidence] = useState("");
  const [over, setOver] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [pathValue, setPathValue] = useState("");
  const [pathCopy, setPathCopy] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const readOnly = app.readOnly;

  const sourcePages = sources.data
    ? [sources.data, ...(olderSources?.first === sources.data ? olderSources.pages : [])]
    : [];
  const sourceList = sourcePages.flatMap((page) => page.sources);
  const nextSources = sourcePages[sourcePages.length - 1]?.next_before_id ?? null;
  const showOlderSources = async () => {
    const first = sources.data;
    if (!first || nextSources === null) return;
    try {
      const page = await get<SourcePage>(`${base}/sources?before_id=${nextSources}`);
      setOlderSources({ first, pages: [...sourcePages.slice(1), page] });
    } catch (err) {
      app.notifyError(err);
    }
  };

  const jobList = jobs.data?.jobs ?? [];
  const anyActive = jobList.some((job) => job.active || job.status === "queued" || job.status === "running");
  const wasActive = useRef(false);

  const refreshDatasets = () => {
    void datasets.reload();
    void app.refreshCase();
  };
  const refreshAll = () => {
    void datasets.reload();
    void jobs.reload();
    void sources.reload();
    void app.refreshIndex();
    void app.refreshCase();
  };

  useInterval(
    () => {
      void jobs.reload();
      void datasets.reload();
      void app.refreshStatus();
    },
    1500,
    anyActive,
  );
  useEffect(() => {
    if (wasActive.current && !anyActive) {
      refreshAll();
      void app.refreshStatus();
    }
    wasActive.current = anyActive;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [anyActive]);

  // A short import can end between the answer about the datasets and the one about the jobs:
  // no job runs then, and the dataset would stand here as being read for good. Asked again,
  // once for each list of jobs that shows none running.
  const askedAgainFor = useRef<unknown>(null);
  useEffect(() => {
    if (!jobs.data || anyActive || askedAgainFor.current === jobs.data) return;
    if (!datasets.data?.datasets.some((d) => d.status === "pending" || d.status === "ingesting")) return;
    askedAgainFor.current = jobs.data;
    refreshDatasets();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobs.data, datasets.data, anyActive]);

  const startUpload = async (file: File) => {
    if (readOnly) return;
    setError(null);
    const query = new URLSearchParams({ filename: file.name });
    if (uploadEvidence) query.set("evidence_item_id", uploadEvidence);
    const handle = uploadRaw<SourceFile>(`${base}/sources/upload?${query.toString()}`, file, (sent, total) =>
      setUpload((current) => (current ? { ...current, sent, total } : current)),
    );
    setUpload({ name: file.name, sent: 0, total: file.size, abort: handle.abort });
    try {
      const source = await handle.promise;
      void sources.reload();
      setWizard(source);
    } catch (err) {
      setError(err);
    } finally {
      setUpload(null);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const onDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setOver(false);
    const file = event.dataTransfer.files?.[0];
    if (file && !upload) void startUpload(file);
  };

  const importPath = async (event: FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      const source = await post<SourceFile>(`${base}/sources/path`, {
        path: pathValue.trim(),
        evidence_item_id: uploadEvidence ? Number(uploadEvidence) : null,
        copy_into_case: pathCopy,
      });
      void sources.reload();
      setPathValue("");
      setWizard(source);
    } catch (err) {
      setError(err);
    }
  };

  const jobAction = async (job: Job, action: "cancel" | "resume") => {
    try {
      await post(`${base}/jobs/${job.id}/${action}`);
      void jobs.reload();
    } catch (err) {
      app.notifyError(err);
    }
  };

  // The line at the top of the page counts the case's records. A short import can end between
  // the answer about the case and the one about the datasets, with no job ever seen running:
  // the count then stood at what it was before the import (a browser test met it as "0
  // records" beside a dataset of 32). The case is asked again whenever a dataset is seen in
  // another state than before.
  const states = datasets.data ? datasets.data.datasets.map((d) => `${d.id}:${d.status}`).join(" ") : null;
  const statesBefore = useRef<string | null>(null);
  useEffect(() => {
    if (states === null) return;
    if (statesBefore.current !== null && statesBefore.current !== states) void app.refreshCase();
    statesBefore.current = states;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [states]);

  const restore = async (dataset: Dataset) => {
    try {
      await post(`${base}/datasets/${dataset.id}/withdraw`, { withdrawn: false, reason: "" });
      refreshAll();
    } catch (err) {
      app.notifyError(err);
    }
  };

  const buildEmbeddings = async () => {
    try {
      await post(`${base}/index/embed`);
      app.notify("Embedding job started.", "ok");
      void jobs.reload();
      void app.refreshStatus();
    } catch (err) {
      app.notifyError(err);
    }
  };

  const index = app.indexStatus;
  const items = evidence.data?.evidence_items ?? [];
  const policy = app.status?.policy;

  return (
    <div className="page">
      <div className="page-head">
        <h1>Evidence</h1>
      </div>
      <div className="stack">
        <ErrorNote error={error ?? evidence.error ?? datasets.error} />

        <section className="panel">
          <header>
            <h2>Import a file</h2>
            <span className="muted">read by an importer named after the file's format; the preview says which</span>
          </header>
          <div className="body stack">
            <div
              className={`dropzone${over ? " over" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                if (!readOnly) setOver(true);
              }}
              onDragLeave={() => setOver(false)}
              onDrop={onDrop}
              aria-label="Drop a file here to import"
            >
              {upload ? (
                <>
                  <div>
                    Uploading <strong>{upload.name}</strong> — {formatBytes(upload.sent)} of {formatBytes(upload.total)}
                  </div>
                  <div style={{ width: "min(420px, 100%)" }}>
                    <ProgressBar current={upload.sent} total={upload.total} label="Upload progress" />
                  </div>
                  <button className="btn small" onClick={upload.abort}>
                    Cancel upload
                  </button>
                </>
              ) : (
                <>
                  <Icon name="upload" />
                  <div>Drop an export file here, or</div>
                  <input
                    ref={fileRef}
                    type="file"
                    className="sr-only"
                    aria-label="Evidence file"
                    onChange={(e) => {
                      const file = e.target.files?.[0];
                      if (file) void startUpload(file);
                    }}
                  />
                  <div className="row wrap" style={{ justifyContent: "center" }}>
                    <button className="btn primary" disabled={readOnly} onClick={() => fileRef.current?.click()}>
                      Choose file…
                    </button>
                    <label htmlFor="upload-evidence" className="muted">
                      Link to evidence item
                    </label>
                    <select
                      id="upload-evidence"
                      value={uploadEvidence}
                      onChange={(e) => setUploadEvidence(e.target.value)}
                    >
                      <option value="">— none —</option>
                      {items.map((item) => (
                        <option key={item.id} value={item.id}>
                          {item.evidence_number}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="faint">
                    A working copy is stored inside the case and hashed (SHA-256). The file you selected is not
                    modified.
                  </div>
                </>
              )}
            </div>

            {policy?.path_import_enabled ? (
              <form className="row wrap" onSubmit={importPath}>
                <label htmlFor="path-import" className="muted">
                  Or register a file already on this workstation
                </label>
                <input
                  id="path-import"
                  type="text"
                  className="mono"
                  style={{ flex: 1, minWidth: 260 }}
                  value={pathValue}
                  onChange={(e) => setPathValue(e.target.value)}
                  placeholder={policy.import_roots[0] ? `${policy.import_roots[0]}…` : "Full path"}
                />
                <label className="check">
                  <input type="checkbox" checked={pathCopy} onChange={(e) => setPathCopy(e.target.checked)} />
                  Copy into case
                </label>
                <button type="submit" className="btn" disabled={readOnly || !pathValue.trim()}>
                  Register path
                </button>
                <span className="faint" style={{ flexBasis: "100%" }}>
                  Allowed folders: {policy.import_roots.join(", ")}. Files are opened read-only.
                </span>
              </form>
            ) : null}
          </div>
        </section>

        <section className="panel">
          <header>
            <h2>Datasets</h2>
            <span className="muted">{formatCount(datasets.data?.datasets.length ?? 0)}</span>
          </header>
          <div className="table-scroll">
            <table className="plain" aria-label="Datasets">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Status</th>
                  <th className="num">Records</th>
                  <th className="num">Warnings</th>
                  <th className="num">Duplicates</th>
                  <th>Importer</th>
                  <th>Source tool (declared)</th>
                  <th>Source file</th>
                  <th>Evidence</th>
                  <th>Created</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {(datasets.data?.datasets ?? []).length === 0 ? (
                  <tr>
                    <td colSpan={11} className="muted" style={{ padding: 16, textAlign: "center" }}>
                      No datasets yet. Import a file above.
                    </td>
                  </tr>
                ) : null}
                {(datasets.data?.datasets ?? []).map((dataset) => (
                  <tr key={dataset.id}>
                    <td>
                      {dataset.name}
                      {dataset.withdrawn ? (
                        <div className="muted" style={{ fontSize: 12 }}>
                          Withdrawn: {dataset.withdrawn_reason}
                        </div>
                      ) : null}
                    </td>
                    <td>
                      <StatusBadge status={dataset.status} />{" "}
                      {dataset.withdrawn ? <span className="badge warn">withdrawn</span> : null}
                    </td>
                    <td className="num">{formatCount(dataset.record_count)}</td>
                    <td className="num">{formatCount(dataset.warning_count)}</td>
                    <td className="num">{formatCount(dataset.duplicate_count)}</td>
                    <td className="mono nowrap">
                      {dataset.importer} {dataset.importer_version}
                    </td>
                    <td>
                      {dataset.source_tool ? (
                        `${dataset.source_tool} ${dataset.source_tool_version}`.trim()
                      ) : (
                        <span className="faint">not declared</span>
                      )}
                    </td>
                    <td title={`SHA-256 ${dataset.source_sha256}`}>
                      {dataset.original_filename}
                      <div className="mono faint">
                        {formatBytes(dataset.size_bytes)} · {shortHash(dataset.source_sha256)}
                      </div>
                    </td>
                    <td className="mono">{dataset.evidence_number ?? "—"}</td>
                    <td className="mono nowrap">{formatUtcSeconds(dataset.created_at)}</td>
                    <td>
                      {dataset.withdrawn ? (
                        <button className="btn small" disabled={readOnly} onClick={() => void restore(dataset)}>
                          Restore
                        </button>
                      ) : (
                        <button className="btn small" disabled={readOnly} onClick={() => setWithdrawing(dataset)}>
                          Withdraw…
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <div className="grid-2">
          <section className="panel">
            <header>
              <h2>Jobs</h2>
              {anyActive ? <span className="badge">updating</span> : null}
              <span className="spacer" />
              <button className="btn small ghost" onClick={() => void jobs.reload()} aria-label="Refresh jobs">
                <Icon name="refresh" />
              </button>
            </header>
            {(jobs.data?.total ?? 0) > jobList.length ? (
              <p className="muted" style={{ padding: "0 10px" }}>
                The newest {formatCount(jobList.length)} of {formatCount(jobs.data?.total ?? 0)} are listed.
              </p>
            ) : null}
            <div className="table-scroll" style={{ maxHeight: 320 }}>
              <table className="plain" aria-label="Jobs">
                <thead>
                  <tr>
                    <th>Job</th>
                    <th>Status</th>
                    <th>Progress</th>
                    <th>Message</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {jobList.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="muted" style={{ padding: 16, textAlign: "center" }}>
                        No jobs have run in this case.
                      </td>
                    </tr>
                  ) : null}
                  {jobList.map((job) => {
                    const running = job.status === "running" || job.status === "queued";
                    return (
                      <tr key={job.id}>
                        <td className="mono nowrap">
                          {job.kind} #{job.id}
                        </td>
                        <td>
                          <StatusBadge status={job.status} />
                        </td>
                        <td style={{ minWidth: 130 }}>
                          {running ? (
                            <ProgressBar current={job.progress_current} total={job.progress_total} />
                          ) : null}
                          <span className="mono">
                            {formatCount(job.progress_current)}
                            {job.progress_total > 0 ? ` / ${formatCount(job.progress_total)}` : ""}
                            {job.kind === "ingest" ? " bytes" : ""}
                          </span>
                        </td>
                        <td>
                          {job.message}
                          {job.error ? <div style={{ color: "var(--danger)" }}>{job.error}</div> : null}
                        </td>
                        <td>
                          {running ? (
                            <button className="btn small" onClick={() => void jobAction(job, "cancel")}>
                              Cancel
                            </button>
                          ) : job.status === "interrupted" || job.status === "cancelled" || job.status === "failed" ? (
                            <button
                              className="btn small"
                              disabled={readOnly}
                              onClick={() => void jobAction(job, "resume")}
                            >
                              Resume
                            </button>
                          ) : null}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          <section className="panel">
            <header>
              <h2>Semantic index</h2>
            </header>
            <div className="body stack">
              {index ? (
                <>
                  <div>
                    <strong>
                      {formatCount(index.embedded_chunks)} of {formatCount(index.total_chunks)}
                    </strong>{" "}
                    passages embedded
                    {index.embedding_model ? (
                      <>
                        {" "}
                        with <span className="mono">{index.embedding_model}</span>
                      </>
                    ) : null}
                  </div>
                  <ProgressBar current={index.embedded_chunks} total={Math.max(index.total_chunks, 1)} label="Embedding coverage" />
                  {index.detail ? <Note kind="warn">{index.detail}</Note> : null}
                  {index.withdrawn_chunks ? (
                    <p className="muted">
                      {formatCount(index.withdrawn_chunks)} passage(s) belong to withdrawn datasets and are not given to
                      the embedding model.
                    </p>
                  ) : null}
                  {index.shortened_chunks > 0 ? (
                    <Note kind="warn">
                      {formatCount(index.shortened_chunks)} passage(s) are longer than the embedding model accepts.
                      Only their beginning is represented in semantic search; the other search modes read them
                      in full.
                    </Note>
                  ) : null}
                  {index.active_index && !index.shortening_reported ? (
                    <p className="muted">
                      {index.shortening_unknown
                        ? `Not known: ${index.shortening_unknown}.`
                        : "This type of endpoint does not say whether it shortened passages that were too long for the embedding model."}
                    </p>
                  ) : null}
                  {index.total_chunks > 0 && index.embedded_chunks < index.total_chunks ? (
                    <p className="muted">
                      Semantic and hybrid search only cover embedded passages; results say so when the index is
                      incomplete. Full-text, keyword and regular-expression search do not depend on it.
                    </p>
                  ) : null}
                </>
              ) : (
                <span className="muted">Index status is not available.</span>
              )}
              <div className="row">
                <button
                  className="btn"
                  disabled={readOnly || !index || index.total_chunks === 0 || index.embedded_chunks + (index.withdrawn_chunks ?? 0) >= index.total_chunks}
                  onClick={() => void buildEmbeddings()}
                >
                  <Icon name="play" /> Build embeddings
                </button>
                <span className="faint">Runs on the configured local inference server.</span>
              </div>
            </div>
          </section>
        </div>

        <div className="grid-2">
          <section className="panel">
            <header>
              <h2>Evidence items</h2>
              <span className="spacer" />
              <button className="btn small" disabled={readOnly} onClick={() => setEditing("new")}>
                <Icon name="plus" /> New item
              </button>
            </header>
            <div className="table-scroll">
              <table className="plain" aria-label="Evidence items">
                <thead>
                  <tr>
                    <th>Number</th>
                    <th>Description</th>
                    <th>Type</th>
                    <th className="num">Datasets</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {items.length === 0 ? (
                    <tr>
                      <td colSpan={5} className="muted" style={{ padding: 16, textAlign: "center" }}>
                        No evidence items recorded.
                      </td>
                    </tr>
                  ) : null}
                  {items.map((item) => (
                    <tr key={item.id}>
                      <td className="mono">{item.evidence_number}</td>
                      <td>
                        {item.description}
                        {item.notes ? <div className="muted" style={{ fontSize: 12 }}>{item.notes}</div> : null}
                      </td>
                      <td>{item.item_type}</td>
                      <td className="num">{formatCount(item.datasets ?? 0)}</td>
                      <td>
                        <button className="btn small" disabled={readOnly} onClick={() => setEditing(item)}>
                          Edit
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="panel">
            <header>
              <h2>Registered source files</h2>
            </header>
            <div className="table-scroll" style={{ maxHeight: 320 }}>
              <table className="plain" aria-label="Source files">
                <thead>
                  <tr>
                    <th>File</th>
                    <th>SHA-256</th>
                    <th className="num">Datasets</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {sourceList.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="muted" style={{ padding: 16, textAlign: "center" }}>
                        No files registered.
                      </td>
                    </tr>
                  ) : null}
                  {sourceList.map((source) => (
                    <tr key={source.id}>
                      <td>
                        {source.original_filename}
                        <div className="faint">
                          {formatBytes(source.size_bytes)} · {source.detected_format || "unknown"} ·{" "}
                          {formatUtcSeconds(source.registered_at)}
                        </div>
                      </td>
                      <td className="mono" title={source.sha256}>
                        {shortHash(source.sha256, 16)}
                      </td>
                      <td className="num">{formatCount(source.datasets?.length ?? 0)}</td>
                      <td>
                        <button className="btn small" disabled={readOnly} onClick={() => setWizard(source)}>
                          Import…
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {nextSources !== null ? (
                <div className="row wrap" style={{ padding: 8 }}>
                  <span className="muted">
                    The newest {formatCount(sourceList.length)} of {formatCount(sources.data?.total ?? 0)} source files.
                  </span>
                  <button className="btn small" onClick={() => void showOlderSources()}>
                    Show older ones
                  </button>
                </div>
              ) : null}
            </div>
          </section>
        </div>
      </div>

      {editing ? (
        <EvidenceItemDialog
          caseUuid={caseUuid}
          item={editing === "new" ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            void evidence.reload();
            void app.refreshCase();
          }}
        />
      ) : null}
      {wizard ? (
        <ImportWizard
          caseUuid={caseUuid}
          source={wizard}
          evidenceItems={items}
          onClose={() => setWizard(null)}
          onStarted={() => {
            setWizard(null);
            refreshAll();
            void app.refreshStatus();
          }}
        />
      ) : null}
      {withdrawing ? (
        <WithdrawDialog
          caseUuid={caseUuid}
          dataset={withdrawing}
          onClose={() => setWithdrawing(null)}
          onDone={refreshAll}
        />
      ) : null}
    </div>
  );
}
