// Communications: the records of profiled datasets read as conversations. The list says
// what part of the records in scope it covers and what holds each conversation together;
// nothing is treated as a message until the examiner has said how a dataset is to be read.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { get, post } from "../api/client";
import type { CommCoverage, CommStatus, CommThreadList, CommThreadRow, Facets, Job, Scope } from "../api/types";
import { CommProfiles } from "../components/CommProfiles";
import { Empty, ErrorNote, Modal, Note, ProgressBar } from "../components/common";
import { Conversation } from "../components/Conversation";
import { Panes } from "../components/Panes";
import { RunRecord } from "../components/RunRecord";
import { ScopeFilters } from "../components/ScopeFilters";
import { SourceViewer } from "../components/SourceViewer";
import { VirtualTable, type Column } from "../components/VirtualTable";
import { formatCount, formatUtc } from "../lib/format";
import { useInterval, useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { buildScope, emptyFilters, type FilterState } from "../lib/scope";
import { useApp } from "../state/app";

const PAGE = 100;
type Basis = "any" | "thread_field" | "participants";
type Sort = "recent" | "oldest" | "messages" | "label";

interface Person {
  name: string;
  sent: number;
  received: number;
}

interface Loose {
  id: number;
  ts_utc: string | null;
  artifact_type: string;
  source_locator: string;
  snippet: string;
}

function NotInAConversation({
  caseUuid,
  scope,
  onOpenRecord,
  onClose,
}: {
  caseUuid: string;
  scope: Scope;
  onOpenRecord: (id: number) => void;
  onClose: () => void;
}) {
  const [items, setItems] = useState<Loose[]>([]);
  const [next, setNext] = useState<number | null>(0);
  const [error, setError] = useState<unknown>(null);
  const more = useCallback(
    async (after: number, keep: Loose[]) => {
      try {
        const page = await post<{ items: Loose[]; next_after_id: number | null }>(
          `/api/cases/${caseUuid}/comms/unthreaded/query`,
          { scope, after_id: after },
        );
        setItems([...keep, ...page.items]);
        setNext(page.next_after_id);
      } catch (err) {
        setError(err);
      }
    },
    [caseUuid, scope],
  );
  useEffect(() => {
    void more(0, []);
  }, [more]);
  return (
    <Modal title="Not in a conversation" onClose={onClose} wide>
      <div className="stack">
        <div className="muted">
          Records of profiled datasets that have neither a thread identifier nor a sender or recipient. They are in no
          conversation; they are still records of the case and are found by search, on the timeline and in Evidence.
        </div>
        <ErrorNote error={error} />
        <ul className="ent-mentions" aria-label="Records in no conversation">
          {items.map((item) => (
            <li key={item.id}>
              <div className="row ent-mention-head">
                <button className="linklike mono nowrap" onClick={() => onOpenRecord(item.id)}>
                  ART-{item.id}
                </button>
                <span className="muted">
                  {item.artifact_type} · {item.ts_utc ? `${formatUtc(item.ts_utc)} UTC` : "no usable time"} · {item.source_locator}
                </span>
              </div>
              <div className="ent-context">{item.snippet}</div>
            </li>
          ))}
        </ul>
        {next ? (
          <button className="btn small" onClick={() => void more(next, items)}>
            Show more
          </button>
        ) : null}
      </div>
    </Modal>
  );
}

export function CommunicationsPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const { readOnly, notifyError } = useApp();
  const facets = useLoad(() => get<Facets>(`${base}/facets`), [caseUuid]);
  const status = useLoad(() => get<CommStatus>(`${base}/comms/status`), [caseUuid]);
  const jobs = useLoad(() => get<{ jobs: Job[] }>(`${base}/jobs`), [caseUuid]);

  const [filters, setFilters] = useState<FilterState>(emptyFilters);
  const [text, setText] = useState("");
  const [basis, setBasis] = useState<Basis>("any");
  const [sort, setSort] = useState<Sort>("recent");
  const [people, setPeople] = useState<string[]>([]);
  const [personText, setPersonText] = useState("");
  const [list, setList] = useState<CommThreadList | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [profiles, setProfiles] = useState(false);
  const [loose, setLoose] = useState(false);
  const [record, setRecord] = useState<number | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const token = useRef(0);

  const threadId = params.t ? Number(params.t) || null : null;
  const scope: Scope = useMemo(() => buildScope(filters), [filters]);
  const scopeKey = JSON.stringify(scope);
  const query = useMemo(
    () => ({ scope, text, basis, sort, participants: people }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [scopeKey, text, basis, sort, people],
  );
  const known = useLoad(
    () => post<{ items: Person[]; total: number; note: string }>(`${base}/comms/participants/query`, { scope, text: personText, limit: 60 }),
    [base, scopeKey, personText],
  );

  const load = useCallback(async () => {
    token.current += 1;
    const mine = token.current;
    setLoading(true);
    setError(null);
    try {
      const data = await post<CommThreadList>(`${base}/comms/threads/query`, { ...query, limit: PAGE });
      if (token.current === mine) setList(data);
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  }, [base, query]);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    const timer = window.setTimeout(() => void loadRef.current(), 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  const loadMore = async () => {
    if (!list || list.next_offset === null || loading) return;
    const mine = token.current;
    try {
      const data = await post<CommThreadList>(`${base}/comms/threads/query`, { ...query, limit: PAGE, offset: list.next_offset });
      if (token.current === mine) setList({ ...data, items: [...list.items, ...data.items] });
    } catch (err) {
      if (token.current === mine) setError(err);
    }
  };

  // The build job: shown while it runs; everything is reloaded when it ends.
  const builds = (jobs.data?.jobs ?? []).filter((job) => job.kind === "comms");
  const active = builds.filter((job) => job.status === "queued" || job.status === "running");
  const lastBuild = builds[0] ?? null;
  const wasActive = useRef(false);
  useInterval(() => void jobs.reload(), 1000, active.length > 0);
  useEffect(() => {
    if (wasActive.current && active.length === 0) {
      void loadRef.current();
      void status.reload();
      void known.reload();
    }
    wasActive.current = active.length > 0;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active.length]);

  const build = async () => {
    try {
      await post(`${base}/comms/build`);
      void jobs.reload();
    } catch (err) {
      notifyError(err);
    }
  };
  const togglePerson = (name: string) => setPeople(people.includes(name) ? people.filter((p) => p !== name) : [...people, name]);

  const coverage: CommCoverage | null = list?.coverage ?? null;
  const profiled = (status.data?.datasets ?? []).filter((d) => d.profile?.status === "active").length;
  const columns: Column<CommThreadRow>[] = [
    { key: "label", header: "Conversation", width: "minmax(150px, 2fr)", render: (r) => r.label },
    {
      key: "basis",
      header: "Held together by",
      width: "146px",
      render: (r) =>
        r.basis === "thread_field" ? (
          <span className="badge evidence" title={r.basis_label}>
            Thread identifier
          </span>
        ) : (
          <span className="badge warn" title={r.basis_label}>
            Same participants
          </span>
        ),
    },
    {
      key: "people",
      header: "Participants",
      width: "minmax(140px, 2fr)",
      render: (r) =>
        r.participants.length ? (
          `${r.participants.join(", ")}${r.participant_count > r.participants.length ? ` +${r.participant_count - r.participants.length}` : ""}`
        ) : (
          <span className="faint">none given</span>
        ),
    },
    {
      key: "messages",
      header: "Messages",
      width: "86px",
      className: "num",
      render: (r) => (r.messages === r.messages_total ? formatCount(r.messages) : `${formatCount(r.messages)} of ${formatCount(r.messages_total)}`),
    },
    {
      key: "undated",
      header: "No time",
      width: "64px",
      className: "num",
      render: (r) => (r.undated ? formatCount(r.undated) : <span className="faint">—</span>),
    },
    { key: "first", header: "First (UTC)", width: "128px", className: "mono", render: (r) => formatUtc(r.first_utc) },
    { key: "last", header: "Last (UTC)", width: "128px", className: "mono", render: (r) => formatUtc(r.last_utc) },
  ];

  const filtersPane = (
    <>
      <div className="pane-head">
        <h2>Filters</h2>
      </div>
      <div className="pane-body">
        <div className="filter-group">
          <h3>
            <label htmlFor="com-text">Conversation name contains</label>
          </h3>
          <input id="com-text" type="text" value={text} maxLength={300} onChange={(e) => setText(e.target.value)} autoComplete="off" spellCheck={false} />
        </div>
        <div className="filter-group">
          <h3>
            <label htmlFor="com-basis">Held together by</label>
          </h3>
          <select id="com-basis" value={basis} onChange={(e) => setBasis(e.target.value as Basis)}>
            <option value="any">Either</option>
            <option value="thread_field">A thread identifier in the source</option>
            <option value="participants">The same participants only</option>
          </select>
        </div>
        <div className="filter-group" role="group" aria-label="Participants">
          <h3>
            <label htmlFor="com-person">Participants (all chosen take part)</label>
          </h3>
          <input
            id="com-person"
            type="text"
            placeholder="Find a sender or recipient"
            value={personText}
            maxLength={300}
            onChange={(e) => setPersonText(e.target.value)}
            autoComplete="off"
            spellCheck={false}
          />
          <div className="filter-list">
            {people
              .filter((name) => !(known.data?.items ?? []).some((p) => p.name === name))
              .map((name) => (
                <label className="check" key={name}>
                  <input type="checkbox" checked onChange={() => togglePerson(name)} />
                  <span>{name}</span>
                </label>
              ))}
            {(known.data?.items ?? []).map((person) => (
              <label className="check" key={person.name} title={`${person.sent} sent, ${person.received} received in scope`}>
                <input type="checkbox" checked={people.includes(person.name)} onChange={() => togglePerson(person.name)} />
                <span>{person.name}</span>
                <span className="count">{formatCount(person.sent + person.received)}</span>
              </label>
            ))}
          </div>
          <div className="faint">
            {known.data && known.data.total > known.data.items.length
              ? `${formatCount(known.data.items.length)} of ${formatCount(known.data.total)} shown. `
              : ""}
            Values as written: two spellings are two entries.
          </div>
        </div>
        <ScopeFilters facets={facets.data} value={filters} onChange={setFilters} idPrefix="comscope" />
      </div>
    </>
  );

  const listPane = (
    <>
      <div className="searchbar">
        <strong>Conversations ({formatCount(list?.total ?? 0)})</strong>
        <span className="spacer" />
        <label className="sr-only" htmlFor="com-sort">
          Order
        </label>
        <select id="com-sort" value={sort} onChange={(e) => setSort(e.target.value as Sort)}>
          <option value="recent">Latest message first</option>
          <option value="oldest">Earliest message first</option>
          <option value="messages">Most messages first</option>
          <option value="label">By name</option>
        </select>
        {status.data?.needs_build ? (
          <button className="btn small primary" disabled={readOnly || active.length > 0} onClick={() => void build()}>
            Build conversations
          </button>
        ) : null}
        <button className="btn small" onClick={() => setProfiles(true)}>
          Profiles… ({profiled})
        </button>
      </div>
      {active.length ? (
        <div className="ent-job" role="status">
          <span>
            Building conversations: {formatCount(active[0].progress_current)} of {formatCount(active[0].progress_total)} record(s)
          </span>
          <ProgressBar current={active[0].progress_current} total={active[0].progress_total} />
          <button className="btn small" onClick={() => void post(`${base}/jobs/${active[0].id}/cancel`).then(() => jobs.reload())}>
            Stop
          </button>
        </div>
      ) : lastBuild && lastBuild.status !== "complete" ? (
        <div className="ent-job">
          <Note kind={lastBuild.status === "failed" ? "error" : "warn"}>
            Last build {lastBuild.status}: {lastBuild.error || lastBuild.message || "it can be started again and continues where it stopped."}
          </Note>
        </div>
      ) : null}
      {coverage ? (
        <div className="ent-coverage">
          <Note kind={coverage.not_built || coverage.datasets_without_profile.length ? "warn" : "info"}>
            <span data-testid="comms-coverage">{coverage.statement}</span>
            {coverage.not_in_a_conversation ? (
              <>
                {" "}
                <button className="linklike" onClick={() => setLoose(true)}>
                  Show the {formatCount(coverage.not_in_a_conversation)} not in a conversation
                </button>
              </>
            ) : null}
          </Note>
        </div>
      ) : null}
      <ErrorNote error={error} />
      <VirtualTable
        rows={list?.items ?? []}
        columns={columns}
        rowKey={(r) => r.id}
        ariaLabel="Conversations"
        selectedKey={threadId}
        onSelect={(r) => navigate("/communications", { t: r.id })}
        keyboard
        minWidth={860}
        onEndReached={() => void loadMore()}
        empty={
          loading ? (
            <span className="muted">Loading…</span>
          ) : profiled === 0 ? (
            <Empty title="No dataset is read as communications yet">
              Say which fields of a dataset hold the sender, the recipients and the message text: open “Profiles…”.
            </Empty>
          ) : (
            <Empty title="No conversations to show">Nothing matches the filters. See the note above for what the list covers.</Empty>
          )
        }
      />
    </>
  );

  const viewerPane = threadId ? (
    <Conversation key={threadId} caseUuid={caseUuid} threadId={threadId} onOpenRecord={setRecord} onOpenRun={setRunId} />
  ) : (
    <Empty title="No conversation selected">Select a conversation to read its messages in order.</Empty>
  );

  const compact = window.innerWidth < 1700;
  return (
    <>
      <Panes
        storageKey="communications"
        panes={[
          { id: "filters", label: "Filters", width: compact ? 232 : 264, min: 200, max: 480, content: filtersPane },
          { id: "list", label: "Conversations", content: listPane },
          { id: "viewer", label: "Conversation", width: compact ? 520 : 640, min: 340, max: 1100, content: viewerPane },
        ]}
      />
      {profiles ? (
        <CommProfiles
          caseUuid={caseUuid}
          status={status.data}
          onClose={() => setProfiles(false)}
          onChanged={() => {
            void status.reload();
            void jobs.reload();
            void loadRef.current();
          }}
        />
      ) : null}
      {loose ? <NotInAConversation caseUuid={caseUuid} scope={scope} onOpenRecord={setRecord} onClose={() => setLoose(false)} /> : null}
      {record !== null ? (
        <Modal title={`Record ART-${record}`} onClose={() => setRecord(null)} wide>
          <SourceViewer caseUuid={caseUuid} artifactId={record} onOpenArtifact={setRecord} />
        </Modal>
      ) : null}
      {runId !== null ? <RunRecord caseUuid={caseUuid} runId={runId} onClose={() => setRunId(null)} /> : null}
    </>
  );
}
