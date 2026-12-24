import { useRef, useState, type FormEvent } from "react";

import { del, post, uploadRaw } from "../api/client";
import type { AuditVerification, CaseInfo, CaseListItem, ExportResult } from "../api/types";
import { CopyButton, ErrorNote, Modal, Note, ProgressBar, StatusBadge } from "../components/common";
import { Icon } from "../components/Icon";
import { formatBytes, formatUtcSeconds } from "../lib/format";
import { navigate } from "../lib/router";
import { useApp } from "../state/app";
import { useSession } from "../state/session";

function CreateCaseDialog({ onClose }: { onClose: () => void }) {
  const app = useApp();
  const [caseNumber, setCaseNumber] = useState("");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      const created = await post<CaseInfo>("/api/cases", {
        case_number: caseNumber.trim(),
        name: name.trim(),
        description,
      });
      await app.refreshCases();
      app.openCase(created.case_uuid);
      app.notify(`Case ${created.case_number} created.`, "ok");
      onClose();
      navigate("/evidence");
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="New case" onClose={onClose}>
      <form className="stack" onSubmit={submit} id="create-case-form">
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="new-case-number">Case number</label>
          <input
            id="new-case-number"
            type="text"
            required
            value={caseNumber}
            onChange={(e) => setCaseNumber(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="new-case-name">Case name</label>
          <input id="new-case-name" type="text" required value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="new-case-description">Description</label>
          <textarea
            id="new-case-description"
            rows={3}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>
        <p className="muted">
          The current examiner profile is recorded as the creator. Each case has its own database and audit log.
        </p>
        <div className="row">
          <span className="spacer" />
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn primary" disabled={busy || !caseNumber.trim() || !name.trim()}>
            Create case
          </button>
        </div>
      </form>
    </Modal>
  );
}

function DeleteCaseDialog({ item, onClose }: { item: CaseListItem; onClose: () => void }) {
  const app = useApp();
  const [typed, setTyped] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const matches = typed === item.case_number;

  const submit = async () => {
    setBusy(true);
    try {
      const result = await del<{ exports_remaining?: string[]; exports_uncertain?: string[] }>(`/api/cases/${item.case_uuid}`, {
        confirm_case_number: typed,
      });
      if (app.caseUuid === item.case_uuid) app.openCase(null);
      await app.refreshCases();
      const kept = result?.exports_remaining?.length ?? 0;
      const uncertain = result?.exports_uncertain ?? [];
      app.notify(
        [
          `Case ${item.case_number} deleted.`,
          kept > 0
            ? `${kept} file(s) exported from it (archives, translation files, files of reports) remain in the exports folder and still hold its data; remove them yourself if they should go too.`
            : "",
          uncertain.length > 0
            ? `${uncertain.length} older file(s) there may be of this case or of another one whose number is written the same way in a file name; look at them before removing any: ${uncertain.slice(0, 5).join(", ")}${uncertain.length > 5 ? " …" : ""}`
            : "",
        ]
          .filter(Boolean)
          .join(" "),
        kept > 0 || uncertain.length > 0 ? "info" : "ok",
      );
      onClose();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={`Delete case ${item.case_number}`}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn danger" disabled={!matches || busy} onClick={() => void submit()}>
            Delete case permanently
          </button>
        </>
      }
    >
      <div className="stack">
        <Note kind="error">
          This permanently removes the case database, stored source copies, indexes and the case audit log from
          this workstation. It cannot be undone. Export the case first if you may need it again.
        </Note>
        <ErrorNote error={error} />
        <div className="field">
          <label htmlFor="delete-confirm">
            Type the case number <span className="mono">{item.case_number}</span> to confirm
          </label>
          <input
            id="delete-confirm"
            type="text"
            autoComplete="off"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
        </div>
      </div>
    </Modal>
  );
}

function ExportDialog({ result, onClose }: { result: ExportResult; onClose: () => void }) {
  return (
    <Modal
      title="Case export created"
      onClose={onClose}
      footer={
        <>
          <a className="btn primary" href={result.download_url} download={result.file_name}>
            <Icon name="download" /> Download archive
          </a>
          <button className="btn" onClick={onClose}>
            Close
          </button>
        </>
      }
    >
      <div className="kv">
        <div className="k">File name</div>
        <div className="v mono">{result.file_name}</div>
        <div className="k">Size</div>
        <div className="v">
          {formatBytes(result.size)} ({result.files} files)
        </div>
        <div className="k">SHA-256</div>
        <div className="v mono">
          {result.sha256} <CopyButton text={result.sha256} label="Copy SHA-256" />
        </div>
        <div className="k">Saved on this workstation in</div>
        <div className="v mono">{result.directory}</div>
        <div className="k">Audit head at export</div>
        <div className="v mono">
          #{result.audit_head.seq} · {result.audit_head.hash}
        </div>
      </div>
      {result.warnings && result.warnings.length > 0 ? (
        <Note kind="warn">
          <strong>Not everything is in this archive.</strong>
          <ul style={{ margin: "4px 0 0 18px" }}>
            {result.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </Note>
      ) : null}
      <p className="muted" style={{ marginTop: 8 }}>
        Record the SHA-256 with your case notes so the archive can be checked after transfer. The archive stays in
        the exports folder until you remove it, even if the case is deleted later.
      </p>
    </Modal>
  );
}

export function CasesPage() {
  const app = useApp();
  const session = useSession();
  const [creating, setCreating] = useState(false);
  const [deleting, setDeleting] = useState<CaseListItem | null>(null);
  const [exported, setExported] = useState<ExportResult | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [importState, setImportState] = useState<{ sent: number; total: number } | null>(null);
  const [imported, setImported] = useState<{ case: CaseInfo; audit_verification: AuditVerification } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  const act = async (item: CaseListItem, action: "archive" | "reopen" | "export") => {
    setBusy(`${item.case_uuid}:${action}`);
    setError(null);
    try {
      if (action === "export") {
        setExported(await post<ExportResult>(`/api/cases/${item.case_uuid}/export`));
      } else {
        await post(`/api/cases/${item.case_uuid}/${action}`);
        app.notify(`Case ${item.case_number} ${action === "archive" ? "archived" : "reopened"}.`, "ok");
      }
      await app.refreshCases();
      if (app.caseUuid === item.case_uuid) await app.refreshCase();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };

  const importArchive = async (file: File) => {
    setError(null);
    setImportState({ sent: 0, total: file.size });
    try {
      const upload = uploadRaw<{ case: CaseInfo; audit_verification: AuditVerification }>(
        "/api/cases/import",
        file,
        (sent, total) => setImportState({ sent, total }),
      );
      const result = await upload.promise;
      setImported(result);
      await app.refreshCases();
    } catch (err) {
      setError(err);
    } finally {
      setImportState(null);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  return (
    <div className="page">
      <div className="page-head">
        <h1>Cases</h1>
        <span className="spacer" />
        <input
          ref={fileRef}
          type="file"
          accept=".zip,application/zip"
          className="sr-only"
          aria-label="Case archive file"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) void importArchive(file);
          }}
        />
        <button className="btn" onClick={() => fileRef.current?.click()} disabled={importState !== null}>
          <Icon name="upload" /> Import case archive…
        </button>
        <button className="btn primary" onClick={() => setCreating(true)}>
          <Icon name="plus" /> New case
        </button>
      </div>

      <div className="stack">
        <ErrorNote error={error} />
        {importState ? (
          <Note kind="info">
            Uploading case archive… {formatBytes(importState.sent)} of {formatBytes(importState.total)}
            <ProgressBar current={importState.sent} total={importState.total} label="Archive upload" />
          </Note>
        ) : null}
        {imported ? (
          <Note kind={imported.audit_verification.ok ? "ok" : "warn"}>
            <p>
              Imported case <span className="mono">{imported.case.case_number}</span> — {imported.case.name}.
            </p>
            <p>
              Integrity check: {imported.audit_verification.ok ? "no problems found" : "PROBLEMS FOUND"} (
              {imported.audit_verification.entries} log entries, {imported.audit_verification.artifacts_checked ?? 0}{" "}
              records, head #{imported.audit_verification.head_seq}).{" "}
              {imported.audit_verification.matches_manifest_head === false
                ? "The log's head hash differs from the one written in the archive manifest. "
                : ""}
              {imported.audit_verification.note}
            </p>
            <div className="row">
              <button
                className="btn small"
                onClick={() => {
                  app.openCase(imported.case.case_uuid);
                  setImported(null);
                  navigate("/audit");
                }}
              >
                Open case
              </button>
              <button className="btn small ghost" onClick={() => setImported(null)}>
                Dismiss
              </button>
            </div>
          </Note>
        ) : null}

        <section className="panel">
          <div className="table-scroll">
            <table className="plain" aria-label="Cases">
              <thead>
                <tr>
                  <th>Case number</th>
                  <th>Name</th>
                  <th>Status</th>
                  <th>Created</th>
                  <th>Updated</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {app.cases.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="muted" style={{ padding: 24, textAlign: "center" }}>
                      No cases yet. Create a case, or import a case archive exported from this application.
                    </td>
                  </tr>
                ) : null}
                {app.cases.map((item) => {
                  const isOpen = app.caseUuid === item.case_uuid;
                  return (
                    <tr key={item.case_uuid}>
                      <td className="mono">{item.case_number}</td>
                      <td>
                        {item.name} {isOpen ? <span className="badge ok">open in workbench</span> : null}
                      </td>
                      <td>
                        <StatusBadge status={item.status} />
                      </td>
                      <td className="mono nowrap">{formatUtcSeconds(item.created_at)}</td>
                      <td className="mono nowrap">{formatUtcSeconds(item.updated_at)}</td>
                      <td>
                        <div className="row wrap" style={{ gap: 4 }}>
                          <button
                            className="btn small"
                            disabled={isOpen}
                            onClick={() => {
                              app.openCase(item.case_uuid);
                              navigate("/");
                            }}
                          >
                            Open
                          </button>
                          {item.status === "archived" ? (
                            <button
                              className="btn small"
                              disabled={busy !== null}
                              onClick={() => void act(item, "reopen")}
                            >
                              Reopen
                            </button>
                          ) : (
                            <button
                              className="btn small"
                              disabled={busy !== null}
                              onClick={() => void act(item, "archive")}
                            >
                              Archive
                            </button>
                          )}
                          <button
                            className="btn small"
                            disabled={busy !== null}
                            onClick={() => void act(item, "export")}
                          >
                            {busy === `${item.case_uuid}:export` ? "Exporting…" : "Export"}
                          </button>
                          <button
                            className="btn small danger"
                            disabled={!session.administrator}
                            title={session.administrator ? undefined : "Only an administrator deletes a case."}
                            onClick={() => setDeleting(item)}
                          >
                            Delete…
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
        <p className="muted">
          Archiving makes a case read-only. Exporting writes a ZIP archive with the case database, stored source
          copies and a manifest of SHA-256 hashes. Cases are kept separate: searches and AI questions never cross
          from one case into another.
        </p>
      </div>

      {creating ? <CreateCaseDialog onClose={() => setCreating(false)} /> : null}
      {deleting ? <DeleteCaseDialog item={deleting} onClose={() => setDeleting(null)} /> : null}
      {exported ? <ExportDialog result={exported} onClose={() => setExported(null)} /> : null}
    </div>
  );
}
