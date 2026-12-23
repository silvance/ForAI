// Notes & Findings: the examiner's bookmarks, notes and findings for the open case.

import { useCallback, useEffect, useRef, useState } from "react";

import { get, post, put } from "../api/client";
import type {
  Annotation,
  AnnotationDetail,
  AnnotationKind,
  AnnotationList,
  AnnotationStatus,
  AnnotationSummary,
} from "../api/types";
import { AnnotationEditor, AnnotationStatusBadge, KindBadge } from "../components/Annotations";
import { Empty, ErrorNote, Modal, Note } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { SourceViewer } from "../components/SourceViewer";
import { VirtualTable, type Column } from "../components/VirtualTable";
import {
  ANNOTATIONS_CHANGED,
  KIND_LABEL,
  STATUS_LABEL,
  announceAnnotationsChanged,
  headline,
  linkRef,
  type Draft,
} from "../lib/annotations";
import { formatCount, formatUtc, formatUtcSeconds, shortHash } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { buildHash, navigate } from "../lib/router";
import { useApp } from "../state/app";

const PAGE = 100;
type KindFilter = AnnotationKind | "all";

interface Filters {
  kind: KindFilter;
  status: AnnotationStatus | "";
  tag: string;
  text: string;
  includeRemoved: boolean;
}

const NO_FILTERS: Filters = { kind: "all", status: "", tag: "", text: "", includeRemoved: false };

const STATUS_CHOICES: Record<KindFilter, AnnotationStatus[]> = {
  all: [],
  bookmark: ["active", "removed"],
  note: ["active", "removed"],
  finding: ["draft", "confirmed", "withdrawn"],
};

interface StatusChange {
  status: AnnotationStatus;
  title: string;
  text: string;
  reasonRequired: boolean;
  action: string;
  done: string;
}

function changesFor(item: Annotation): StatusChange[] {
  const records = item.links.filter((link) => link.type === "artifact").length;
  if (item.kind === "finding") {
    const toDraft: StatusChange = {
      status: "draft",
      title: "Return finding to draft",
      text: "The finding becomes a draft again and can be edited. The confirmation stays in its history.",
      reasonRequired: false,
      action: "Return to draft",
      done: "Finding returned to draft.",
    };
    const withdraw: StatusChange = {
      status: "withdrawn",
      title: "Withdraw finding",
      text: "The finding is kept, marked as withdrawn, with your reason.",
      reasonRequired: true,
      action: "Withdraw",
      done: "Finding withdrawn.",
    };
    if (item.status === "draft") {
      return [
        {
          status: "confirmed",
          title: "Confirm finding",
          text:
            `You are recording this statement as your own finding, with your name and the time. It refers to ` +
            `${records} stored record${records === 1 ? "" : "s"}. Its wording and its records are fixed while it is confirmed.`,
          reasonRequired: false,
          action: "Confirm",
          done: "Finding confirmed.",
        },
        withdraw,
      ];
    }
    return item.status === "confirmed" ? [toDraft, withdraw] : [toDraft];
  }
  const what = item.kind === "bookmark" ? "bookmark" : "note";
  return item.status === "active"
    ? [
        {
          status: "removed",
          title: `Remove ${what}`,
          text: `The ${what} is no longer listed. Its versions stay in the case and in the audit log.`,
          reasonRequired: false,
          action: "Remove",
          done: `${KIND_LABEL[item.kind]} removed.`,
        },
      ]
    : [
        {
          status: "active",
          title: `Restore ${what}`,
          text: `The ${what} is listed again.`,
          reasonRequired: false,
          action: "Restore",
          done: `${KIND_LABEL[item.kind]} restored.`,
        },
      ];
}

function ItemDetail({ caseUuid, itemUuid, onChanged }: { caseUuid: string; itemUuid: string; onChanged: () => void }) {
  const { readOnly, notify } = useApp();
  const { data, error, reload } = useLoad<AnnotationDetail>(
    () => get<AnnotationDetail>(`/api/cases/${caseUuid}/annotations/${itemUuid}`),
    [caseUuid, itemUuid],
  );
  const [editing, setEditing] = useState(false);
  const [change, setChange] = useState<StatusChange | null>(null);
  const [reason, setReason] = useState("");
  const [changeError, setChangeError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const [record, setRecord] = useState<number | null>(null);

  useEffect(() => {
    const onChange = () => void reload();
    window.addEventListener(ANNOTATIONS_CHANGED, onChange);
    return () => window.removeEventListener(ANNOTATIONS_CHANGED, onChange);
  }, [reload]);

  if (error) {
    return (
      <div style={{ padding: 10 }}>
        <ErrorNote error={error} />
      </div>
    );
  }
  if (!data || data.item.item_uuid !== itemUuid) return <Empty title="Loading…" />;
  const item = data.item;
  const editable = !readOnly && item.kind !== "bookmark" && item.status !== "removed" && item.status !== "confirmed";

  const apply = async () => {
    if (!change) return;
    setBusy(true);
    setChangeError(null);
    try {
      await put(`/api/cases/${caseUuid}/annotations/${item.item_uuid}`, {
        expected_version: item.version,
        status: change.status,
        reason: reason.trim(),
      });
      setChange(null);
      setReason("");
      notify(change.done, "ok");
      announceAnnotationsChanged();
      onChanged();
    } catch (err) {
      setChangeError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div data-testid="annotation-detail">
      <div className="section">
        <div className="row wrap">
          <KindBadge item={item} />
          <AnnotationStatusBadge item={item} />
          <span className="spacer" />
          <span className="faint">version {item.version}</span>
        </div>
        {item.title ? <div className="ann-title">{item.title}</div> : null}
        {item.body ? <div className="ann-body">{item.body}</div> : null}
        {item.kind === "finding" && item.status !== "confirmed" ? (
          <div style={{ marginTop: 8 }}>
            <Note kind={item.status === "withdrawn" ? "error" : "warn"}>
              {item.status === "withdrawn" ? (
                <>
                  <strong>Withdrawn.</strong> {item.reason}
                </>
              ) : (
                <>
                  <strong>Draft.</strong> Not confirmed by an examiner. A finding can be confirmed once it has a
                  statement and refers to at least one stored record.
                </>
              )}
            </Note>
          </div>
        ) : null}
        {item.tags.length > 0 ? (
          <div className="row wrap" style={{ marginTop: 8 }}>
            {item.tags.map((tag) => (
              <span className="badge plain" key={tag}>
                {tag}
              </span>
            ))}
          </div>
        ) : null}
        <div className="row wrap" style={{ marginTop: 10 }}>
          {editable ? (
            <button className="btn small" onClick={() => setEditing(true)}>
              Edit
            </button>
          ) : null}
          {changesFor(item).map((option) => (
            <button
              key={option.status}
              className={`btn small${option.status === "confirmed" ? " primary" : ""}`}
              disabled={readOnly}
              onClick={() => {
                setChangeError(null);
                setReason("");
                setChange(option);
              }}
            >
              {option.action}
            </button>
          ))}
        </div>
      </div>

      <div className="section">
        <h3>Refers to</h3>
        {item.links.length === 0 ? <span className="muted">Nothing linked.</span> : null}
        {item.links.map((link) => (
          <div className="ann-item" key={`${link.type}-${link.id}`}>
            <div className="row wrap">
              {link.type === "artifact" ? (
                <button className="btn small" onClick={() => setRecord(link.id)} title="Open the stored record">
                  <Icon name="doc" /> {linkRef(link)}
                </button>
              ) : (
                <span className="badge ai">
                  <Icon name="robot" /> {linkRef(link)}
                </span>
              )}
              {link.target === null ? <span className="badge danger">not found</span> : null}
              {link.type === "artifact" && link.target ? (
                <span className="muted truncate">
                  {link.target.artifact_type}
                  {link.target.title ? ` · ${link.target.title}` : ""}
                  {link.target.ts_utc ? ` · ${formatUtc(link.target.ts_utc)}` : ""}
                </span>
              ) : null}
              {link.type === "ai_run" && link.target ? (
                <>
                  <span className="muted truncate">
                    “{link.target.question}” · {link.target.model} · {formatUtc(link.target.started_at)}
                  </span>
                  {link.target.conversation_id ? (
                    <a href={buildHash("/analysis", { c: link.target.conversation_id })}>Open conversation</a>
                  ) : null}
                </>
              ) : null}
            </div>
            {link.quote ? (
              <div className="ann-quote" title={`Quoted from ${linkRef(link)}; checked against it when saved`}>
                {link.quote}
              </div>
            ) : null}
          </div>
        ))}
      </div>

      <div className="section">
        <h3>History</h3>
        {data.history.map((version) => (
          <details className="ann-version" key={version.version}>
            <summary>
              <span className="mono">v{version.version}</span> · {STATUS_LABEL[version.status]} ·{" "}
              {version.created_by_name} ({version.created_by_id}) · {formatUtcSeconds(version.created_at)}
              {version.reason ? <> — “{version.reason}”</> : null}
            </summary>
            {version.title ? <strong>{version.title}</strong> : null}
            {version.body ? <div className="ann-body">{version.body}</div> : null}
            <div className="faint">
              refers to: {version.links.length ? version.links.map(linkRef).join(", ") : "nothing"} · content hash{" "}
              <span className="mono">{shortHash(version.content_sha256, 16)}</span>
            </div>
          </details>
        ))}
      </div>

      {editing ? (
        <AnnotationEditor
          caseUuid={caseUuid}
          existing={item}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            onChanged();
          }}
        />
      ) : null}
      {change ? (
        <Modal
          title={change.title}
          onClose={() => setChange(null)}
          footer={
            <>
              <span className="spacer" />
              <button className="btn" onClick={() => setChange(null)}>
                Cancel
              </button>
              <button
                className="btn primary"
                disabled={busy || (change.reasonRequired && !reason.trim())}
                onClick={() => void apply()}
              >
                {change.action}
              </button>
            </>
          }
        >
          <div className="stack">
            <p style={{ margin: 0 }}>{change.text}</p>
            <div className="field">
              <label htmlFor="ann-change-reason">{change.reasonRequired ? "Reason" : "Reason (optional)"}</label>
              <textarea id="ann-change-reason" rows={3} value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} />
            </div>
            {changeError ? <ErrorNote error={changeError} /> : null}
          </div>
        </Modal>
      ) : null}
      {record !== null ? (
        <Modal title={`Record ART-${record}`} wide onClose={() => setRecord(null)}>
          <SourceViewer caseUuid={caseUuid} artifactId={record} />
        </Modal>
      ) : null}
    </div>
  );
}

export function NotesPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const { readOnly } = useApp();
  const base = `/api/cases/${caseUuid}/annotations`;
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [textDraft, setTextDraft] = useState("");
  const [items, setItems] = useState<Annotation[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const token = useRef(0);
  const selected = params.item || null;
  const summary = useLoad<AnnotationSummary>(() => get<AnnotationSummary>(`${base}/summary`), [caseUuid]);

  const load = useCallback(
    async (beforeId: number | null) => {
      token.current += 1;
      const mine = token.current;
      setLoading(true);
      try {
        const page = await post<AnnotationList>(`${base}/query`, {
          kind: filters.kind === "all" ? undefined : filters.kind,
          status: filters.status || undefined,
          tag: filters.tag || undefined,
          text: filters.text || undefined,
          include_removed: filters.includeRemoved,
          limit: PAGE,
          before_id: beforeId ?? undefined,
        });
        if (token.current !== mine) return;
        setItems((current) => (beforeId === null ? page.items : [...current, ...page.items]));
        setNext(page.next_before_id);
        setError(null);
      } catch (err) {
        if (token.current === mine) setError(err);
      } finally {
        if (token.current === mine) setLoading(false);
      }
    },
    [base, filters],
  );

  const refresh = useCallback(() => {
    void load(null);
    void summary.reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  useEffect(() => {
    refresh();
    window.addEventListener(ANNOTATIONS_CHANGED, refresh);
    return () => window.removeEventListener(ANNOTATIONS_CHANGED, refresh);
  }, [refresh]);

  const set = (patch: Partial<Filters>) => setFilters((current) => ({ ...current, ...patch }));
  const counts = summary.data?.counts;
  const kinds: { kind: KindFilter; label: string; count: number | null }[] = [
    { kind: "all", label: "All", count: null },
    { kind: "finding", label: "Findings", count: counts ? counts.finding.draft + counts.finding.confirmed + counts.finding.withdrawn : null },
    { kind: "note", label: "Notes", count: counts ? counts.note.active : null },
    { kind: "bookmark", label: "Bookmarks", count: counts ? counts.bookmark.active : null },
  ];

  const columns: Column<Annotation>[] = [
    { key: "kind", header: "Kind", width: "92px", render: (row) => KIND_LABEL[row.kind] },
    {
      key: "status",
      header: "Status",
      width: "178px",
      render: (row) => <AnnotationStatusBadge item={row} />,
    },
    {
      key: "text",
      header: "Title or text",
      width: "minmax(220px, 1fr)",
      render: (row) => (
        <span className="truncate">
          {row.origin === "ai_assisted" ? <Icon name="robot" title="Drafted from a model's answer" /> : null} {headline(row)}
        </span>
      ),
    },
    {
      key: "links",
      header: "Refers to",
      width: "150px",
      render: (row) => (
        <span className="truncate mono">
          {row.links.slice(0, 2).map(linkRef).join(", ")}
          {row.links.length > 2 ? ` +${row.links.length - 2}` : ""}
        </span>
      ),
    },
    { key: "changed", header: "Last changed (UTC)", width: "150px", className: "mono", render: (row) => formatUtc(row.created_at) },
    { key: "by", header: "By", width: "120px", render: (row) => <span className="truncate">{row.created_by_name}</span> },
  ];

  const filterPane = (
    <>
      <div className="pane-head">
        <h2>Filter</h2>
        <span className="spacer" />
        <button className="btn ghost small" onClick={() => { setFilters(NO_FILTERS); setTextDraft(""); }}>
          Clear
        </button>
      </div>
      <div className="pane-body">
        <div className="filter-group" role="group" aria-label="Kind">
          <h3>Kind</h3>
          <div className="stack filter-list" style={{ gap: 4 }}>
            {kinds.map((entry) => (
              <label className="check" key={entry.kind}>
                <input
                  type="radio"
                  name="ann-kind"
                  checked={filters.kind === entry.kind}
                  onChange={() => set({ kind: entry.kind, status: "" })}
                />
                {entry.label}
                {entry.count !== null ? <span className="count">{formatCount(entry.count)}</span> : null}
              </label>
            ))}
          </div>
        </div>
        {filters.kind !== "all" ? (
          <div className="filter-group">
            <h3>
              <label htmlFor="ann-status">Status</label>
            </h3>
            <select id="ann-status" value={filters.status} onChange={(e) => set({ status: e.target.value as AnnotationStatus | "" })}>
              <option value="">Any{filters.includeRemoved ? "" : " (not removed)"}</option>
              {STATUS_CHOICES[filters.kind].map((status) => (
                <option key={status} value={status}>
                  {STATUS_LABEL[status]}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        <div className="filter-group">
          <h3>
            <label htmlFor="ann-text">Text</label>
          </h3>
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              set({ text: textDraft.trim() });
            }}
          >
            <input id="ann-text" value={textDraft} maxLength={200} onChange={(e) => setTextDraft(e.target.value)} />
            <button className="btn small" type="submit">
              Apply
            </button>
          </form>
        </div>
        <div className="filter-group" role="group" aria-label="Tags">
          <h3>Tags</h3>
          {(summary.data?.tags ?? []).length === 0 ? <span className="muted">No tags yet.</span> : null}
          <div className="stack filter-list" style={{ gap: 4 }}>
            {(summary.data?.tags ?? []).map((entry) => (
              <label className="check" key={entry.tag}>
                <input
                  type="checkbox"
                  checked={filters.tag === entry.tag}
                  onChange={(e) => set({ tag: e.target.checked ? entry.tag : "" })}
                />
                <span className="truncate">{entry.tag}</span>
                <span className="count">{formatCount(entry.n)}</span>
              </label>
            ))}
          </div>
        </div>
        <div className="filter-group">
          <label className="check">
            <input type="checkbox" checked={filters.includeRemoved} onChange={(e) => set({ includeRemoved: e.target.checked })} />
            Include removed notes and bookmarks
          </label>
        </div>
      </div>
    </>
  );

  const begin = (kind: "note" | "finding") => setDraft({ kind, title: "", body: "", tags: [], links: [], origin: "examiner" });
  const listPane = (
    <>
      <div className="pane-head">
        <h2>Notes &amp; findings</h2>
        <span className="faint">
          {formatCount(items.length)}
          {next !== null ? "+" : ""} listed
        </span>
        <span className="spacer" />
        <button className="btn small" disabled={readOnly} onClick={() => begin("note")}>
          <Icon name="plus" /> Note
        </button>
        <button className="btn small" disabled={readOnly} onClick={() => begin("finding")}>
          <Icon name="plus" /> Finding
        </button>
      </div>
      {error ? (
        <div style={{ padding: 10 }}>
          <ErrorNote error={error} />
        </div>
      ) : null}
      <VirtualTable<Annotation>
        ariaLabel="Notes, bookmarks and findings, most recently changed first"
        rows={items}
        columns={columns}
        rowKey={(row) => row.item_uuid}
        selectedKey={selected}
        onSelect={(row) => navigate("/notes", { item: row.item_uuid })}
        onEndReached={() => {
          if (next !== null && !loading) void load(next);
        }}
        keyboard
        minWidth={800}
        empty={
          <Empty title={loading ? "Loading…" : "Nothing here yet"}>
            Bookmark a record or add a note from the record view in Search, Evidence or AI Analysis; draft a finding
            there, here, or from a model&apos;s answer.
          </Empty>
        }
      />
    </>
  );

  const detailPane = (
    <>
      <div className="pane-head">
        <h2>Detail</h2>
      </div>
      <div className="pane-body">
        {selected ? (
          <ItemDetail key={selected} caseUuid={caseUuid} itemUuid={selected} onChanged={refresh} />
        ) : (
          <Empty title="Nothing selected">
            Notes and findings are yours: nothing here was written by a model unless it is marked as drafted from an AI
            answer, and nothing counts as a finding until you confirm it.
          </Empty>
        )}
      </div>
    </>
  );

  return (
    <div className="page flush">
      <Panes
        storageKey="notes"
        panes={[
          { id: "filters", label: "Filter", width: 230, min: 180, max: 400, content: filterPane },
          { id: "list", label: "Notes and findings", content: listPane },
          { id: "detail", label: "Detail", width: window.innerWidth < 1500 ? 400 : 520, min: 320, max: 900, content: detailPane },
        ]}
      />
      {draft ? (
        <AnnotationEditor
          caseUuid={caseUuid}
          draft={draft}
          onClose={() => setDraft(null)}
          onSaved={(saved) => {
            setDraft(null);
            navigate("/notes", { item: saved.item.item_uuid });
          }}
        />
      ) : null}
    </div>
  );
}
