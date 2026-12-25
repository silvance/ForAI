// The examiner's own records as they appear across the application: labels, the editor
// dialog, and the section of the record viewer that lists what was written about a record.

import { useEffect, useState } from "react";

import { post, put } from "../api/client";
import type { Annotation, AnnotationDetail, AnnotationLink } from "../api/types";
import {
  ANNOTATIONS_CHANGED,
  KIND_LABEL,
  MAX_QUOTE,
  STATUS_LABEL,
  allAnnotations,
  announceAnnotationsChanged,
  headline,
  linkRef,
  parseTags,
  type Draft,
} from "../lib/annotations";
import { formatCount, formatUtc } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { buildHash } from "../lib/router";
import { selectedText } from "../lib/unseen";
import { useApp } from "../state/app";
import { ErrorNote, Modal, Note } from "./common";
import { Icon } from "./Icon";

export function KindBadge({ item }: { item: Pick<Annotation, "kind" | "origin"> }) {
  return (
    <>
      <span className="badge">
        <Icon name={item.kind === "bookmark" ? "bookmark" : item.kind === "note" ? "note" : "check"} />{" "}
        {KIND_LABEL[item.kind]}
      </span>
      {item.origin === "ai_assisted" ? (
        <span className="badge ai" title="This item was drafted from a model's answer. It keeps its link to that AI run.">
          <Icon name="robot" /> drafted from AI answer
        </span>
      ) : null}
    </>
  );
}

export function AnnotationStatusBadge({ item }: { item: Pick<Annotation, "kind" | "status"> }) {
  if (item.kind !== "finding") {
    return item.status === "removed" ? <span className="badge">removed</span> : null;
  }
  const tone = item.status === "confirmed" ? "confirmed" : item.status === "withdrawn" ? "danger" : "unsupported";
  return <span className={`badge ${tone}`}>{STATUS_LABEL[item.status]}</span>;
}

/** Create a note or finding, or write a new version of one. */
export function AnnotationEditor({
  caseUuid,
  draft,
  existing,
  onClose,
  onSaved,
}: {
  caseUuid: string;
  draft?: Draft;
  existing?: Annotation;
  onClose: () => void;
  onSaved: (saved: AnnotationDetail) => void;
}) {
  const start = existing ?? draft;
  if (!start) throw new Error("AnnotationEditor needs a draft or an existing item");
  const kind = start.kind;
  const [title, setTitle] = useState(start.title);
  const [body, setBody] = useState(start.body);
  const [tags, setTags] = useState(start.tags.join(", "));
  const [links, setLinks] = useState<AnnotationLink[]>(start.links.map((l) => ({ type: l.type, id: l.id, quote: l.quote })));
  const [reason, setReason] = useState("");
  const [recordId, setRecordId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const aiAssisted = start.origin === "ai_assisted";

  const addRecord = () => {
    const id = Number(recordId.trim().replace(/^ART-/i, ""));
    if (!Number.isInteger(id) || id < 1) return;
    if (!links.some((l) => l.type === "artifact" && l.id === id)) {
      setLinks([...links, { type: "artifact", id, quote: "" }]);
    }
    setRecordId("");
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    const common = { title, body, tags: parseTags(tags), links };
    try {
      const saved = existing
        ? await put<AnnotationDetail>(`/api/cases/${caseUuid}/annotations/${existing.item_uuid}`, {
            ...common,
            expected_version: existing.version,
            reason,
          })
        : await post<AnnotationDetail>(`/api/cases/${caseUuid}/annotations`, { ...common, kind, origin: start.origin });
      announceAnnotationsChanged();
      onSaved(saved);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const heading = existing ? `Edit ${kind} (new version ${existing.version + 1})` : `New ${kind}`;
  return (
    <Modal
      title={heading}
      onClose={onClose}
      wide
      footer={
        <>
          <span className="faint">
            Saved as a new version. Earlier versions are kept and every version is recorded in the audit log.
          </span>
          <span className="spacer" />
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button className="btn primary" disabled={busy} onClick={() => void save()}>
            {existing ? "Save new version" : kind === "finding" ? "Save draft finding" : "Save note"}
          </button>
        </>
      }
    >
      <div className="stack">
        {aiAssisted ? (
          <Note kind="info">
            This finding is drafted from a model&apos;s answer and stays marked as such. A model&apos;s answer is a lead,
            not evidence: write the statement yourself and check it against the linked records before you confirm it.
          </Note>
        ) : null}
        {kind === "finding" ? (
          <div className="field">
            <label htmlFor="ann-title">Title</label>
            <input id="ann-title" value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} />
          </div>
        ) : null}
        <div className="field">
          <label htmlFor="ann-body">{kind === "finding" ? "Statement" : "Note"}</label>
          <textarea
            id="ann-body"
            rows={kind === "finding" ? 7 : 5}
            value={body}
            maxLength={50000}
            onChange={(e) => setBody(e.target.value)}
          />
          {draft?.insertable ? (
            <details>
              <summary>The model&apos;s answer (not evidence)</summary>
              <div className="thinking">{draft.insertable}</div>
              <button
                className="btn small"
                style={{ marginTop: 4 }}
                onClick={() => setBody((current) => (current.trim() ? `${current}\n\n` : "") + draft.insertable)}
              >
                <Icon name="copy" /> Copy the answer text into the statement
              </button>
            </details>
          ) : null}
        </div>
        <div className="field">
          <label htmlFor="ann-tags">Tags (separated by commas)</label>
          <input id="ann-tags" value={tags} onChange={(e) => setTags(e.target.value)} />
        </div>
        <div className="field" role="group" aria-label="Linked records and AI runs">
          <span className="label">Refers to</span>
          {draft?.notice ? (
            <Note kind="warn" role="alert">
              {draft.notice}
            </Note>
          ) : null}
          {links.length === 0 ? <span className="muted">Nothing linked.</span> : null}
          {links.map((link, index) => (
            <div className="ann-link" key={`${link.type}-${link.id}`}>
              <span className={`badge ${link.type === "artifact" ? "evidence" : "ai"}`}>{linkRef(link)}</span>
              <input
                aria-label={`Quoted text from ${linkRef(link)}`}
                placeholder={
                  link.type === "artifact"
                    ? "Optional: text quoted from this record (checked against the record)"
                    : "Optional: text quoted from the model's answer (checked against the answer)"
                }
                value={link.quote}
                maxLength={MAX_QUOTE}
                onChange={(e) => setLinks(links.map((l, i) => (i === index ? { ...l, quote: e.target.value } : l)))}
              />
              {aiAssisted && link.type === "ai_run" ? (
                <span className="faint" title="An item drafted from a model's answer keeps its link to that AI run.">
                  kept
                </span>
              ) : (
                <button
                  className="btn ghost small"
                  aria-label={`Remove link to ${linkRef(link)}`}
                  onClick={() => setLinks(links.filter((_, i) => i !== index))}
                >
                  <Icon name="x" />
                </button>
              )}
            </div>
          ))}
          <div className="row">
            <input
              aria-label="Record number to link"
              placeholder="Record number, e.g. ART-12"
              style={{ width: 200 }}
              value={recordId}
              onChange={(e) => setRecordId(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  addRecord();
                }
              }}
            />
            <button className="btn small" onClick={addRecord} disabled={!recordId.trim()}>
              <Icon name="plus" /> Link record
            </button>
          </div>
        </div>
        {existing ? (
          <div className="field">
            <label htmlFor="ann-reason">Reason for the change (optional)</label>
            <input id="ann-reason" value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} />
          </div>
        ) : null}
        {error ? <ErrorNote error={error} /> : null}
      </div>
    </Modal>
  );
}

export interface RecordAnnotations {
  items: Annotation[];
  bookmark: Annotation | null;
  error: unknown;
  busy: boolean;
  toggleBookmark: () => Promise<void>;
}

/** Everything written about one record, kept current while other views change it. */
export function useRecordAnnotations(caseUuid: string, artifactId: number | null): RecordAnnotations {
  const { notifyError } = useApp();
  const [busy, setBusy] = useState(false);
  const { data, error, reload } = useLoad<Annotation[]>(
    artifactId === null ? null : () => allAnnotations(caseUuid, { artifact_id: artifactId }),
    [caseUuid, artifactId],
  );
  useEffect(() => {
    const onChange = () => void reload();
    window.addEventListener(ANNOTATIONS_CHANGED, onChange);
    return () => window.removeEventListener(ANNOTATIONS_CHANGED, onChange);
  }, [reload]);

  const items = data ?? [];
  const bookmark = items.find((item) => item.kind === "bookmark" && item.status === "active") ?? null;
  const toggleBookmark = async () => {
    if (artifactId === null) return;
    setBusy(true);
    try {
      if (bookmark) {
        await put(`/api/cases/${caseUuid}/annotations/${bookmark.item_uuid}`, {
          expected_version: bookmark.version,
          status: "removed",
        });
      } else {
        await post(`/api/cases/${caseUuid}/annotations`, {
          kind: "bookmark",
          links: [{ type: "artifact", id: artifactId }],
        });
      }
      announceAnnotationsChanged();
    } catch (err) {
      notifyError(err);
      await reload();
    } finally {
      setBusy(false);
    }
  };
  return { items, bookmark, error, busy, toggleBookmark };
}

/** The record viewer's section for notes and findings about the record on show. */
export function RecordNotes({
  caseUuid,
  artifactId,
  state,
}: {
  caseUuid: string;
  artifactId: number;
  state: RecordAnnotations;
}) {
  const { readOnly, notify } = useApp();
  const [draft, setDraft] = useState<Draft | null>(null);
  const written = state.items.filter((item) => item.kind !== "bookmark");

  const begin = (kind: "note" | "finding") => {
    // Text selected in the record becomes the quotation; the server checks that it
    // really occurs in the record before the note is stored.
    const selection = selectedText().trim();
    const tooLong = selection.length > MAX_QUOTE;
    setDraft({
      kind,
      title: "",
      body: "",
      tags: [],
      origin: "examiner",
      links: [{ type: "artifact", id: artifactId, quote: tooLong ? "" : selection }],
      // Not cut to what fits: a quotation cannot say that it is only the beginning.
      notice: tooLong
        ? `The text you selected was not taken: it is longer than the ${formatCount(MAX_QUOTE)} characters a quotation can hold. Close this and select a shorter passage, or type or paste one into the field below.`
        : undefined,
    });
  };

  return (
    <div className="section" data-testid="record-notes">
      <h3>
        <Icon name="note" /> Your notes and findings on this record
      </h3>
      {state.error ? <ErrorNote error={state.error} /> : null}
      {written.length === 0 ? <span className="muted">None yet.</span> : null}
      {written.map((item) => (
        <div className="ann-item" key={item.item_uuid}>
          <div className="row wrap">
            <KindBadge item={item} />
            <AnnotationStatusBadge item={item} />
            <span className="spacer" />
            <span className="faint">
              {item.created_by_name} · {formatUtc(item.created_at)}
            </span>
          </div>
          <a href={buildHash("/notes", { item: item.item_uuid })}>{headline(item)}</a>
          {item.links
            .filter((link) => link.type === "artifact" && link.id === artifactId && link.quote)
            .map((link) => (
              <div className="ann-quote" key={link.id}>
                {link.quote}
              </div>
            ))}
        </div>
      ))}
      <div className="row" style={{ marginTop: 6 }}>
        <button className="btn small" disabled={readOnly} onMouseDown={(e) => e.preventDefault()} onClick={() => begin("note")}>
          <Icon name="plus" /> Add note
        </button>
        <button className="btn small" disabled={readOnly} onMouseDown={(e) => e.preventDefault()} onClick={() => begin("finding")}>
          <Icon name="plus" /> Draft finding
        </button>
        <span className="faint">Select text in the record first to quote it.</span>
      </div>
      {draft ? (
        <AnnotationEditor
          caseUuid={caseUuid}
          draft={draft}
          onClose={() => setDraft(null)}
          onSaved={() => {
            setDraft(null);
            notify(draft.kind === "finding" ? "Draft finding saved." : "Note saved.", "ok");
          }}
        />
      ) : null}
    </div>
  );
}
