// Identifiers found in records (e-mail addresses, numbers, URLs ...), names a model has
// suggested, and the examiner's identity groups. The page always says how many records
// the list is based on; nothing here merges two identifiers on its own.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { get, post } from "../api/client";
import type {
  EntityDetail,
  EntityList,
  EntityMention,
  EntityRow,
  EntityStatus,
  Facets,
  IdentityGroup,
  IdentityMember,
  IdentityView,
  Job,
  Scope,
} from "../api/types";
import { CopyButton, Empty, ErrorNote, Modal, Note, ProgressBar } from "../components/common";
import { GroupDetail, GroupEditor, memberKey } from "../components/IdentityGroups";
import { Panes } from "../components/Panes";
import { RunRecord } from "../components/RunRecord";
import { ScopeFilters } from "../components/ScopeFilters";
import { SourceViewer } from "../components/SourceViewer";
import { VirtualTable, type Column } from "../components/VirtualTable";
import { formatCount, formatUtc, formatUtcSeconds } from "../lib/format";
import { SharedIdentifiers } from "../components/Correlation";
import { useInterval, useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { buildScope, emptyFilters, type FilterState } from "../lib/scope";
import { useApp } from "../state/app";

const PAGE = 200;
const JOB_KINDS = ["entities", "entity_names"];
type Tab = "identifiers" | "shared" | "groups";
type Source = "any" | "pattern" | "model";

function SourceBadge({ row }: { row: { source: string; inferred: boolean } }) {
  if (row.source === "pattern") {
    return (
      <span className="badge evidence" title="Found in the record text by a fixed pattern">
        Pattern
      </span>
    );
  }
  return (
    <span
      className="badge ai"
      title="Suggested by a model and found in the record text. A suggestion, not an observation by the workbench."
    >
      Model-suggested
    </span>
  );
}

function Detail({
  caseUuid,
  entityId,
  scope,
  onOpenEntity,
  onOpenGroup,
  onOpenRecord,
  onOpenRun,
}: {
  caseUuid: string;
  entityId: number;
  scope: Scope;
  onOpenEntity: (id: number) => void;
  onOpenGroup: (uuid: string) => void;
  onOpenRecord: (id: number) => void;
  onOpenRun: (id: number) => void;
}) {
  const base = `/api/cases/${caseUuid}/entities/${entityId}`;
  const scopeKey = JSON.stringify(scope);
  const detail = useLoad(() => post<EntityDetail>(base, { scope }), [base, scopeKey]);
  const [mentions, setMentions] = useState<EntityMention[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [error, setError] = useState<unknown>(null);
  const token = useRef(0);
  const asked = useRef<number | null>(null);

  const loadMentions = useCallback(
    async (after: number | null) => {
      // A further part is asked for once: pressed twice, the same records were put in twice.
      if (after !== null && asked.current === after) return;
      asked.current = after;
      const mine = after === null ? ++token.current : token.current;
      try {
        const page = await post<{ items: EntityMention[]; next_after_id: number | null }>(`${base}/mentions`, {
          scope,
          limit: 100,
          ...(after === null ? {} : { after_id: after }),
        });
        if (token.current !== mine) return;
        setMentions((previous) => (after === null ? page.items : [...previous, ...page.items]));
        setNext(page.next_after_id);
      } catch (err) {
        if (token.current === mine) setError(err);
        if (asked.current === after) asked.current = null;      // it can be asked for again
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [base, scopeKey],
  );
  useEffect(() => {
    setMentions([]);
    setNext(null);
    setError(null);
    void loadMentions(null);
  }, [loadMentions]);

  if (detail.error) return <ErrorNote error={detail.error} />;
  if (!detail.data) return <div className="pane-body muted">Loading…</div>;
  const d = detail.data;
  return (
    <>
      <div className="pane-head">
        <h2>{d.entity.kind_label}</h2>
        <span className="spacer" />
        <button
          className="btn small"
          title="Search every record for this text, including records where identifiers have not been looked for"
          onClick={() => navigate("/search", { q: d.spellings[0]?.raw ?? d.entity.value, m: "keyword" })}
        >
          Search for this text
        </button>
      </div>
      <div className="pane-body stack ent-detail">
        <div>
          <div className="row">
            <strong className="mono ent-title">{d.entity.value}</strong>
            <CopyButton text={d.entity.value} label="Copy the identifier" />
          </div>
          <div className="row">
            <SourceBadge row={{ source: d.entity.inferred ? "model" : "pattern", inferred: d.entity.inferred }} />
            {d.groups.map((group) => (
              <button key={group.item_uuid} className="badge confirmed ent-group" onClick={() => onOpenGroup(group.item_uuid)}>
                In group: {group.name}
              </button>
            ))}
          </div>
        </div>
        {d.entity.inferred ? (
          <Note kind="warn">
            A model suggested that this text is a name. The workbench checked only that the text stands in each record
            listed below. Whether it is a name, and whose, is for you to judge from the records.
          </Note>
        ) : null}
        <div className="kv">
          <div className="k">Records in scope</div>
          <div className="v">
            {formatCount(d.records)} ({formatCount(d.mentions)} mention(s))
          </div>
          <div className="k">Earliest record time</div>
          <div className="v mono">{d.first_utc ? `${formatUtc(d.first_utc)} UTC` : "—"}</div>
          <div className="k">Latest record time</div>
          <div className="v mono">{d.last_utc ? `${formatUtc(d.last_utc)} UTC` : "—"}</div>
          <div className="k">Records without a placed time</div>
          <div className="v">{formatCount(d.records_without_time)}</div>
          <div className="k">Datasets</div>
          <div className="v">{d.datasets.map((x) => `${x.name} (${formatCount(x.records)})`).join(", ") || "—"}</div>
          <div className="k">As written</div>
          <div className="v mono">
            {d.spellings.map((x) => `${x.raw} ×${x.mentions}`).join("   ")}
            {d.spellings_total > d.spellings.length ? (
              <span className="muted">
                {" "}
                (the {d.spellings.length} most frequent of {formatCount(d.spellings_total)} spellings)
              </span>
            ) : null}
          </div>
        </div>
        <span className="faint">The times are those of the records that mention the identifier, not of the identifier itself.</span>

        <div>
          <h3>Where it stands</h3>
          <ErrorNote error={error} />
          <ul className="ent-mentions" aria-label="Mentions">
            {mentions.map((item) => (
              <li key={item.mention.mention_id}>
                <div className="row ent-mention-head">
                  <button className="linklike mono nowrap" onClick={() => onOpenRecord(item.id)} title="Open the record">
                    {item.ref}
                  </button>
                  <span className="muted">
                    {item.artifact_type} · {item.ts_utc ? `${formatUtc(item.ts_utc)} UTC` : "no placed time"}
                  </span>
                  <span className="spacer" />
                  {item.mention.ai_run_id ? (
                    <button className="linklike nowrap" onClick={() => onOpenRun(item.mention.ai_run_id as number)}>
                      AI run #{item.mention.ai_run_id}
                    </button>
                  ) : null}
                </div>
                <div className="ent-context">
                  {item.mention.char_start > item.mention.before.length ? "… " : ""}
                  {item.mention.before}
                  <mark>{item.mention.text}</mark>
                  {item.mention.after}
                  {item.mention.after.length >= 80 ? " …" : ""}
                </div>
              </li>
            ))}
          </ul>
          {next !== null ? (
            <button className="btn small" onClick={() => void loadMentions(next)}>
              Load more
            </button>
          ) : null}
        </div>

        <div>
          <h3>Other identifiers in the same records</h3>
          {d.found_together.length ? (
            <>
              <span className="faint">
                Standing in the same record does not show that two identifiers belong to the same person or device.
                {d.found_together_limited ? " Counted over the first 5,000 records only." : ""}
              </span>
              <table className="ent-table">
                <tbody>
                  {d.found_together.map((other) => (
                    <tr key={other.id}>
                      <td className="faint">{other.kind_label}</td>
                      <td className="mono ent-value">
                        <button className="linklike" onClick={() => onOpenEntity(other.id)}>
                          {other.value}
                        </button>
                      </td>
                      <td className="num">{formatCount(other.shared_records)} shared</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          ) : (
            <span className="muted">None found.</span>
          )}
        </div>
      </div>
    </>
  );
}

export function EntitiesPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const { readOnly, notifyError } = useApp();
  const facets = useLoad(() => get<Facets>(`${base}/facets`), [caseUuid]);
  const status = useLoad(() => get<EntityStatus>(`${base}/entities/status`), [caseUuid]);
  const jobs = useLoad(() => get<{ jobs: Job[] }>(`${base}/jobs`), [caseUuid]);
  const [showRemoved, setShowRemoved] = useState(false);
  const groups = useLoad(
    () => get<{ items: IdentityGroup[] }>(`${base}/identities${showRemoved ? "?include_removed=true" : ""}`),
    [caseUuid, showRemoved],
  );

  const [filters, setFilters] = useState<FilterState>(emptyFilters);
  const [text, setText] = useState("");
  const [kinds, setKinds] = useState<string[]>([]);
  const [source, setSource] = useState<Source>("any");
  const [sort, setSort] = useState<"records" | "value" | "kind">("records");
  const [list, setList] = useState<EntityList | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [chosen, setChosen] = useState<Map<string, IdentityMember>>(new Map());
  const [editor, setEditor] = useState<{ group: IdentityGroup | null; members: IdentityMember[] } | null>(null);
  const [adding, setAdding] = useState(false);
  const [asking, setAsking] = useState(false);
  const [maxRecords, setMaxRecords] = useState("200");
  const [record, setRecord] = useState<number | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const token = useRef(0);

  const tab: Tab = params.tab === "groups" ? "groups" : params.tab === "shared" ? "shared" : "identifiers";
  const [sharedTotal, setSharedTotal] = useState<number | null>(null);
  const entityId = params.e ? Number(params.e) || null : null;
  const groupUuid = params.g ?? null;
  const go = useCallback(
    (next: { tab?: Tab; e?: number | null; g?: string | null }) =>
      navigate("/entities", {
        tab: (next.tab ?? tab) === "identifiers" ? undefined : next.tab ?? tab,
        e: next.e ?? undefined,
        g: next.g ?? undefined,
      }),
    [tab],
  );

  const scope: Scope = useMemo(() => buildScope(filters), [filters]);
  const query = useMemo(() => ({ scope, kinds, text, source, sort }), [scope, kinds, text, source, sort]);

  const load = useCallback(async () => {
    token.current += 1;
    const mine = token.current;
    setLoading(true);
    setError(null);
    try {
      const data = await post<EntityList>(`${base}/entities/query`, { ...query, limit: PAGE });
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
      const data = await post<EntityList>(`${base}/entities/query`, { ...query, limit: PAGE, offset: list.next_offset });
      if (token.current === mine) setList({ ...data, items: [...list.items, ...data.items] });
    } catch (err) {
      if (token.current === mine) setError(err);
    }
  };

  // Jobs of this page: shown while they run, and the lists reloaded when one ends.
  const mine = (jobs.data?.jobs ?? []).filter((job) => JOB_KINDS.includes(job.kind));
  const active = mine.filter((job) => job.status === "queued" || job.status === "running");
  const lastJob = mine[0] ?? null;
  const wasActive = useRef(false);
  useInterval(() => void jobs.reload(), 1000, active.length > 0);
  useEffect(() => {
    if (wasActive.current && active.length === 0) {
      void loadRef.current();
      void status.reload();
    }
    wasActive.current = active.length > 0;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active.length]);

  const start = async (path: string, body?: unknown) => {
    try {
      await post(`${base}/entities/${path}`, body);
      void jobs.reload();
    } catch (err) {
      notifyError(err);
    }
  };

  const kindLabel = useCallback(
    (kind: string) => status.data?.kinds.find((k) => k.kind === kind)?.label ?? kind,
    [status.data],
  );
  const toggleKind = (kind: string) => setKinds(kinds.includes(kind) ? kinds.filter((k) => k !== kind) : [...kinds, kind]);
  const toggleChosen = (row: EntityRow) => {
    const next = new Map(chosen);
    const key = memberKey(row);
    if (next.has(key)) next.delete(key);
    else next.set(key, { kind: row.kind, value: row.value });
    setChosen(next);
  };
  const afterGroupChange = (view?: IdentityView) => {
    setEditor(null);
    setAdding(false);
    setChosen(new Map());
    void groups.reload();
    void loadRef.current();
    if (view) go({ tab: "groups", g: view.item.item_uuid });
  };
  const addTo = async (group: IdentityGroup) => {
    const members = new Map(group.members.map((m) => [memberKey(m), { kind: m.kind, value: m.value }]));
    chosen.forEach((member, key) => members.set(key, member));
    setAdding(false);
    setEditor({ group, members: [...members.values()] });
  };

  const coverage = list?.coverage ?? status.data?.coverage ?? null;
  const columns: Column<EntityRow>[] = [
    {
      key: "pick",
      header: "",
      width: "30px",
      render: (r) => (
        <input
          type="checkbox"
          checked={chosen.has(memberKey(r))}
          aria-label={`Choose ${r.value} for a group`}
          onClick={(e) => e.stopPropagation()}
          onChange={() => toggleChosen(r)}
        />
      ),
    },
    {
      key: "kind",
      header: "Kind",
      width: "128px",
      // "(suggested)" is what the next column but two says, with more room.
      render: (r) => <span className="muted">{r.kind_label.replace(" (suggested)", "")}</span>,
    },
    { key: "value", header: "Identifier", width: "minmax(170px, 2fr)", className: "mono", render: (r) => r.value },
    { key: "records", header: "Records", width: "64px", className: "num", render: (r) => formatCount(r.records) },
    { key: "mentions", header: "Mentions", width: "70px", className: "num", render: (r) => formatCount(r.mentions) },
    { key: "source", header: "Found by", width: "138px", render: (r) => <SourceBadge row={r} /> },
    {
      key: "groups",
      header: "Your groups",
      width: "minmax(96px, 1fr)",
      render: (r) => (r.groups.length ? r.groups.map((g) => g.name).join(", ") : <span className="faint">—</span>),
    },
  ];
  const activeGroups = (groups.data?.items ?? []).filter((g) => g.status === "active");

  const filtersPane = (
    <>
      <div className="pane-head">
        <h2>Filters</h2>
      </div>
      <div className="pane-body">
        <div className="filter-group">
          <h3>
            <label htmlFor="ent-text">Identifier contains</label>
          </h3>
          <input id="ent-text" type="text" value={text} maxLength={500} onChange={(e) => setText(e.target.value)} autoComplete="off" spellCheck={false} />
        </div>
        <div className="filter-group" role="group" aria-label="Kind of identifier">
          <h3>Kind</h3>
          <div className="filter-list ent-kinds">
            {(status.data?.kinds ?? []).map((kind) => (
              <label className="check" key={kind.kind}>
                <input type="checkbox" checked={kinds.includes(kind.kind)} onChange={() => toggleKind(kind.kind)} />
                <span>{kind.label}</span>
                <span className="count">{formatCount(list?.by_kind[kind.kind] ?? 0)}</span>
              </label>
            ))}
          </div>
        </div>
        <div className="filter-group">
          <h3>
            <label htmlFor="ent-source">Found by</label>
          </h3>
          <select id="ent-source" value={source} onChange={(e) => setSource(e.target.value as Source)}>
            <option value="any">Patterns or a model</option>
            <option value="pattern">Patterns only</option>
            <option value="model">Model suggestions only</option>
          </select>
        </div>
        <ScopeFilters facets={facets.data} value={filters} onChange={setFilters} idPrefix="ent" />
      </div>
    </>
  );

  const identifierList = (
    <>
      {coverage ? (
        <div className="ent-coverage">
          <Note kind={coverage.records_not_examined > 0 || coverage.stale ? "warn" : "info"}>
            <div data-testid="coverage-statement">{coverage.statement}</div>
            <div data-testid="names-statement" className="ent-names">
              {coverage.names_statement}
            </div>
          </Note>
        </div>
      ) : null}
      {chosen.size ? (
        <div className="row ent-chosen" role="group" aria-label="Chosen identifiers">
          <strong>{chosen.size} chosen</strong>
          <button className="btn small" disabled={readOnly} onClick={() => setEditor({ group: null, members: [...chosen.values()] })}>
            New identity group…
          </button>
          <button className="btn small" disabled={readOnly || activeGroups.length === 0} onClick={() => setAdding(true)}>
            Add to a group…
          </button>
          <button className="btn small ghost" onClick={() => setChosen(new Map())}>
            Clear
          </button>
        </div>
      ) : null}
      <ErrorNote error={error} />
      <VirtualTable
        rows={list?.items ?? []}
        columns={columns}
        rowKey={(r) => r.id}
        ariaLabel="Identifiers"
        selectedKey={entityId}
        onSelect={(r) => go({ e: r.id })}
        keyboard
        minWidth={700}
        onEndReached={() => void loadMore()}
        empty={
          loading ? (
            <span className="muted">Loading…</span>
          ) : (
            <Empty title="No identifiers to show">
              {status.data && status.data.coverage.records_examined === 0
                ? "Identifiers have not been looked for in this case yet. Use “Look for identifiers”."
                : "Nothing matches the filters. That is not a statement about the records: see the note above."}
            </Empty>
          )
        }
      />
    </>
  );

  const groupList = (
    <>
      <div className="row ent-chosen">
        <label className="check nowrap">
          <input type="checkbox" checked={showRemoved} onChange={(e) => setShowRemoved(e.target.checked)} />
          Show removed groups
        </label>
      </div>
      <div className="faint ent-hint">Groups are made on the Identifiers list: choose identifiers, then “New identity group…”.</div>
      <ErrorNote error={groups.error} />
      <div className="table-scroll">
        <table className="ent-table ent-groups">
          <thead>
            <tr>
              <th>Group</th>
              <th>Stands for</th>
              <th className="num">Identifiers</th>
              <th>Last version</th>
            </tr>
          </thead>
          <tbody>
            {(groups.data?.items ?? []).map((group) => (
              <tr key={group.item_uuid} className={group.item_uuid === groupUuid ? "selected" : undefined}>
                <td>
                  <button className="linklike" onClick={() => go({ tab: "groups", g: group.item_uuid })}>
                    {group.name}
                  </button>
                  {group.status === "removed" ? <span className="badge danger"> Removed</span> : null}
                </td>
                <td>{group.category}</td>
                <td className="num">{group.members.length}</td>
                <td className="muted">
                  v{group.version} · {group.created_by_name} · {formatUtcSeconds(group.created_at)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {groups.data && groups.data.items.length === 0 ? (
          <Empty title="No identity groups">
            The workbench never groups identifiers itself. A group exists only when you make one.
          </Empty>
        ) : null}
      </div>
    </>
  );

  const listPane = (
    <>
      <div className="searchbar">
        <div className="seg-toggle" role="group" aria-label="Which list">
          <button className={`btn small${tab === "identifiers" ? " active" : ""}`} aria-pressed={tab === "identifiers"} onClick={() => go({ tab: "identifiers" })}>
            Identifiers ({formatCount(list?.total ?? 0)})
          </button>
          <button
            className={`btn small${tab === "shared" ? " active" : ""}`}
            aria-pressed={tab === "shared"}
            title="Identifiers that stand in records of more than one evidence item or dataset"
            onClick={() => go({ tab: "shared" })}
          >
            In more than one item{sharedTotal === null ? "" : ` (${formatCount(sharedTotal)})`}
          </button>
          <button className={`btn small${tab === "groups" ? " active" : ""}`} aria-pressed={tab === "groups"} onClick={() => go({ tab: "groups" })}>
            Identity groups ({formatCount(activeGroups.length)})
          </button>
        </div>
        <span className="spacer" />
        {tab === "identifiers" ? (
          <>
            <label className="sr-only" htmlFor="ent-sort">
              Order
            </label>
            <select id="ent-sort" value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
              <option value="records">Most records first</option>
              <option value="value">By identifier</option>
              <option value="kind">By kind</option>
            </select>
            <button
              className="btn small"
              disabled={readOnly || active.length > 0}
              title="Run the fixed patterns over every record not examined yet"
              onClick={() => void start("extract")}
            >
              Look for identifiers
            </button>
            <button
              className="btn small"
              disabled={readOnly || active.length > 0}
              title="Ask the configured local model for names of people, organisations and places"
              onClick={() => setAsking(true)}
            >
              Ask the model for names…
            </button>
          </>
        ) : null}
      </div>
      {active.length ? (
        <div className="ent-job" role="status">
          <span>
            {active[0].kind === "entities" ? "Looking for identifiers" : "Asking the model for names"}:{" "}
            {formatCount(active[0].progress_current)} of {formatCount(active[0].progress_total)} record(s)
          </span>
          <ProgressBar current={active[0].progress_current} total={active[0].progress_total} />
          <button className="btn small" onClick={() => void post(`${base}/jobs/${active[0].id}/cancel`).then(() => jobs.reload())}>
            Stop
          </button>
        </div>
      ) : lastJob && (lastJob.status === "failed" || lastJob.message) ? (
        <div className="ent-job">
          <Note kind={lastJob.status === "failed" ? "error" : lastJob.status === "cancelled" ? "warn" : "info"}>
            Last run ({lastJob.kind === "entities" ? "patterns" : "model"}, {lastJob.status}):{" "}
            {lastJob.status === "failed" ? lastJob.error : lastJob.message}
          </Note>
        </div>
      ) : null}
      {tab === "identifiers" ? (
        identifierList
      ) : tab === "shared" ? (
        <SharedIdentifiers
          caseUuid={caseUuid}
          scope={scope}
          kinds={kinds}
          text={text}
          source={source}
          selectedId={entityId}
          onOpen={(id) => go({ e: id })}
          onTotal={setSharedTotal}
        />
      ) : (
        groupList
      )}
    </>
  );

  const viewerPane =
    tab === "groups" ? (
      groupUuid ? (
        <GroupDetail
          key={groupUuid}
          caseUuid={caseUuid}
          itemUuid={groupUuid}
          scope={scope}
          readOnly={readOnly}
          kindLabel={kindLabel}
          onOpenEntity={(id) => go({ tab: "identifiers", e: id })}
          onChanged={() => afterGroupChange()}
        />
      ) : (
        <Empty title="No group selected">Select a group to see its identifiers and its versions.</Empty>
      )
    ) : entityId ? (
      <Detail
        key={entityId}
        caseUuid={caseUuid}
        entityId={entityId}
        scope={scope}
        onOpenEntity={(id) => go({ e: id })}
        onOpenGroup={(uuid) => go({ tab: "groups", g: uuid })}
        onOpenRecord={setRecord}
        onOpenRun={setRunId}
      />
    ) : (
      <Empty title="No identifier selected">Select an identifier to see the records it stands in.</Empty>
    );

  const compact = window.innerWidth < 1700;
  const limit = Number(maxRecords);
  const limitValid = Number.isInteger(limit) && limit >= 1 && limit <= 5000;
  return (
    <>
      <Panes
        storageKey="entities"
        panes={[
          { id: "filters", label: "Filters", width: compact ? 232 : 264, min: 200, max: 480, content: filtersPane },
          { id: "list", label: "Identifiers", content: listPane },
          { id: "viewer", label: "Detail", width: compact ? 400 : 460, min: 300, max: 900, content: viewerPane },
        ]}
      />
      {editor ? (
        <GroupEditor
          caseUuid={caseUuid}
          group={editor.group}
          members={editor.members}
          kindLabel={kindLabel}
          onClose={() => setEditor(null)}
          onSaved={afterGroupChange}
        />
      ) : null}
      {adding ? (
        <Modal title="Add the chosen identifiers to a group" onClose={() => setAdding(false)}>
          <ul className="ent-members">
            {activeGroups.map((group) => (
              <li key={group.item_uuid}>
                <button className="linklike" onClick={() => void addTo(group)}>
                  {group.name}
                </button>
                <span className="faint">
                  {group.category} · {group.members.length} identifier(s)
                </span>
              </li>
            ))}
          </ul>
        </Modal>
      ) : null}
      {asking ? (
        <Modal
          title="Ask the model for names"
          onClose={() => setAsking(false)}
          footer={
            <>
              <button className="btn" onClick={() => setAsking(false)}>
                Cancel
              </button>
              <button
                className="btn primary"
                disabled={!limitValid}
                onClick={() => {
                  setAsking(false);
                  void start("suggest-names", { scope, max_records: limit });
                }}
              >
                Start
              </button>
            </>
          }
        >
          <div className="stack">
            <span>
              The configured local model is given records from the current scope that it has not answered for yet, in
              order of record number, a few at a time. Each request is recorded as an AI run. A name it returns is kept
              only if that exact text stands in the record, and is shown as model-suggested.
            </span>
            <Note kind="warn">
              A model misses names and takes other words for names. This is a way to find records to read, not a list
              of the people in the case.
            </Note>
            <div className="field">
              <label htmlFor="ent-max">Records to give to the model in this run (1 to 5,000)</label>
              <input id="ent-max" type="text" inputMode="numeric" value={maxRecords} onChange={(e) => setMaxRecords(e.target.value)} aria-invalid={!limitValid} />
            </div>
          </div>
        </Modal>
      ) : null}
      {record !== null ? (
        <Modal title={`Record ART-${record}`} onClose={() => setRecord(null)} wide>
          <SourceViewer caseUuid={caseUuid} artifactId={record} onOpenArtifact={setRecord} />
        </Modal>
      ) : null}
      {runId !== null ? <RunRecord caseUuid={caseUuid} runId={runId} onClose={() => setRunId(null)} /> : null}
    </>
  );
}
