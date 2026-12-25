// Triage: a suggested order of reading under a criterion the examiner wrote. The queue
// always lists every record in scope - rated by a model, not rated, decided or not - and
// says how many of them a model has actually rated. Nothing is taken out of any view.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { get, post, put } from "../api/client";
import type {
  Facets,
  Job,
  Scope,
  TriageCounts,
  TriageCriterion,
  TriageDecision,
  TriageItem,
  TriagePriority,
  TriageQueue,
} from "../api/types";
import { Empty, ErrorNote, Modal, Note, ProgressBar } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { RunRecord } from "../components/RunRecord";
import { ScopeFilters } from "../components/ScopeFilters";
import { DECISION_LABEL, DecisionBadge, PRIORITY_LABEL, PriorityBadge, TriageRecordView } from "../components/TriageRecordView";
import { VirtualTable, type Column } from "../components/VirtualTable";
import { formatCount, formatUtc, formatUtcSeconds } from "../lib/format";
import { useInterval, useLoad, useWaiting } from "../lib/hooks";
import { navigate } from "../lib/router";
import { buildScope, emptyFilters, type FilterState } from "../lib/scope";
import { useApp } from "../state/app";

const PAGE = 100;
const PRIORITIES: TriagePriority[] = ["high", "medium", "not_assessed", "low"];
const DECISIONS: TriageDecision[] = ["undecided", "relevant", "follow_up", "not_relevant"];

function toggle<T>(list: T[], value: T): T[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

function CriterionEditor({
  caseUuid,
  criterion,
  onClose,
  onSaved,
}: {
  caseUuid: string;
  criterion: TriageCriterion | null;
  onClose: () => void;
  onSaved: (saved: TriageCriterion) => void;
}) {
  const [name, setName] = useState(criterion?.name ?? "");
  const [description, setDescription] = useState(criterion?.description ?? "");
  const [reason, setReason] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const base = `/api/cases/${caseUuid}/triage/criteria`;
  const reworded = criterion !== null && description.trim() !== criterion.description;
  const rated = criterion?.counts ? criterion.counts.in_scope - criterion.counts.not_assessed : 0;

  const send = async (body: Record<string, unknown>) => {
    setBusy(true);
    setError(null);
    try {
      const saved = criterion
        ? await put<{ item: TriageCriterion }>(`${base}/${criterion.item_uuid}`, { expected_version: criterion.version, ...body })
        : await post<{ item: TriageCriterion }>(base, body);
      onSaved(saved.item);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title={criterion ? "Change the criterion" : "New triage criterion"}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            className="btn primary"
            disabled={busy || !name.trim() || !description.trim()}
            onClick={() => void send({ name, description, ...(criterion?.status === "removed" ? { status: "active" } : {}) })}
          >
            {criterion ? (criterion.status === "removed" ? "Restore as new version" : "Save as new version") : "Create criterion"}
          </button>
        </>
      }
    >
      <div className="stack">
        <label htmlFor="tri-name">Name</label>
        <input id="tri-name" type="text" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
        <label htmlFor="tri-description">What you are looking for</label>
        <textarea id="tri-description" rows={6} value={description} maxLength={4000} onChange={(e) => setDescription(e.target.value)} />
        <div className="faint">
          This description is given to the model word for word with every record it rates. Describe what would make a
          record worth reading early - including records that would speak against it.
        </div>
        {reworded && rated ? (
          <Note kind="warn">
            Ratings belong to a wording. With the description changed, the {formatCount(rated)} rating(s) made so far
            are no longer used for the order; they stay on record, and records are “not assessed” until rated again.
          </Note>
        ) : null}
        <ErrorNote error={error} />
        {criterion && criterion.status === "active" ? (
          <div className="row wrap com-remove">
            <label className="sr-only" htmlFor="tri-reason">
              Reason for removing the criterion
            </label>
            <input
              id="tri-reason"
              type="text"
              placeholder="Reason for removing the criterion (kept with it)"
              value={reason}
              maxLength={2000}
              onChange={(e) => setReason(e.target.value)}
            />
            <button className="btn small" disabled={busy || !reason.trim()} onClick={() => void send({ status: "removed", reason })}>
              Remove criterion
            </button>
          </div>
        ) : null}
      </div>
    </Modal>
  );
}

export function TriagePage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const { readOnly, notify, notifyError } = useApp();
  const facets = useLoad(() => get<Facets>(`${base}/facets`), [caseUuid]);
  const jobs = useLoad(() => get<{ jobs: Job[] }>(`${base}/jobs`), [caseUuid]);

  const [filters, setFilters] = useState<FilterState>(emptyFilters);
  const [priorities, setPriorities] = useState<TriagePriority[]>([]);
  const [decisions, setDecisions] = useState<TriageDecision[]>([]);
  const [showRemoved, setShowRemoved] = useState(false);
  const [list, setList] = useState<TriageQueue | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [editor, setEditor] = useState<{ criterion: TriageCriterion | null } | null>(null);
  const [asking, setAsking] = useState(false);
  const [maxRecords, setMaxRecords] = useState("200");
  const [runId, setRunId] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const token = useRef(0);

  const scope: Scope = useMemo(() => buildScope(filters), [filters]);
  const scopeKey = JSON.stringify(scope);
  const criteria = useLoad(
    () => post<{ items: TriageCriterion[] }>(`${base}/triage/criteria/query`, { scope, include_removed: showRemoved }),
    [base, scopeKey, showRemoved],
  );
  const selectedUuid = params.c ?? "";
  const artifactId = params.r ? Number(params.r) || null : null;
  const selected = criteria.data?.items.find((c) => c.item_uuid === selectedUuid) ?? null;

  // With nothing chosen, open the first criterion there is.
  useEffect(() => {
    const first = criteria.data?.items[0];
    if (!selectedUuid && first) navigate("/triage", { c: first.item_uuid });
  }, [criteria.data, selectedUuid]);

  const query = useMemo(
    () => ({ scope, priorities, decisions }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [scopeKey, priorities, decisions],
  );
  const load = useCallback(async () => {
    if (!selectedUuid) {
      setList(null);
      return;
    }
    token.current += 1;
    const mine = token.current;
    setLoading(true);
    try {
      const data = await post<TriageQueue>(`${base}/triage/criteria/${selectedUuid}/queue`, { ...query, limit: PAGE });
      if (token.current === mine) {
        setList(data);
        setError(null);
      }
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  }, [base, selectedUuid, query]);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    void load();
  }, [load]);

  const loadMore = async () => {
    if (!list || list.next_offset === null || loading) return;
    const mine = token.current;
    try {
      const data = await post<TriageQueue>(`${base}/triage/criteria/${selectedUuid}/queue`, {
        ...query,
        limit: PAGE,
        offset: list.next_offset,
      });
      if (token.current === mine) setList({ ...data, items: [...list.items, ...data.items] });
    } catch (err) {
      if (token.current === mine) setError(err);
    }
  };

  const reloadAll = () => {
    void loadRef.current();
    void criteria.reload();
    void jobs.reload();
    setRefresh((n) => n + 1);
  };

  // The rating job of this criterion: shown while it runs, everything reloaded when it ends.
  const mine = (jobs.data?.jobs ?? []).filter((job) => job.kind === "triage" && job.params.criteria_uuid === selectedUuid);
  const active = mine.filter((job) => job.status === "queued" || job.status === "running");
  const lastJob = mine[0] ?? null;
  const wasActive = useRef(false);
  useInterval(() => void jobs.reload(), 1000, active.length > 0);
  useEffect(() => {
    if (wasActive.current && active.length === 0) reloadAll();
    else if (active.length > 0) void loadRef.current();
    wasActive.current = active.length > 0;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active.length, active[0]?.progress_current]);

  const limit = Number(maxRecords);
  const limitValid = Number.isInteger(limit) && limit >= 1 && limit <= 5000;
  const ask = async () => {
    try {
      const started = await post<{ model: string; warnings: string[] }>(`${base}/triage/criteria/${selectedUuid}/assess`, {
        scope,
        max_records: limit,
      });
      setAsking(false);
      for (const warning of started.warnings) notify(warning, "info");
      void jobs.reload();
    } catch (err) {
      notifyError(err);
    }
  };

  const counts: TriageCounts | null = list?.counts ?? null;
  const columns: Column<TriageItem>[] = [
    {
      key: "record",
      header: "Record",
      width: "92px",
      render: (r) => (
        <span className="mono nowrap">
          {r.flagged ? (
            <span className="tri-flag" title="Contains instruction-like text: listed first whatever its rating">
              <Icon name="warn" />{" "}
            </span>
          ) : null}
          ART-{r.artifact_id}
        </span>
      ),
    },
    { key: "priority", header: "Model's rating", width: "118px", render: (r) => <PriorityBadge item={r} /> },
    {
      key: "why",
      header: "Model's reason / beginning of the record",
      width: "minmax(220px, 3fr)",
      render: (r) => (r.priority === "not_assessed" ? <span className="muted">{r.snippet}</span> : r.reason || <span className="muted">{r.snippet}</span>),
    },
    { key: "decision", header: "Your decision", width: "172px", render: (r) => <DecisionBadge decision={r.decision} /> },
    { key: "type", header: "Type", width: "110px", render: (r) => r.artifact_type },
    { key: "time", header: "Time (UTC)", width: "128px", className: "mono", render: (r) => formatUtc(r.ts_utc) },
  ];

  const filtersPane = (
    <>
      <div className="pane-head">
        <h2>Criteria</h2>
        <span className="spacer" />
        <button className="btn small" disabled={readOnly} onClick={() => setEditor({ criterion: null })}>
          <Icon name="plus" /> New…
        </button>
      </div>
      <div className="pane-body">
        <ul className="tri-criteria" aria-label="Triage criteria">
          {(criteria.data?.items ?? []).map((criterion) => (
            <li key={criterion.item_uuid}>
              <button
                className={`tri-criterion${criterion.item_uuid === selectedUuid ? " selected" : ""}`}
                aria-current={criterion.item_uuid === selectedUuid ? "true" : undefined}
                onClick={() => navigate("/triage", { c: criterion.item_uuid })}
              >
                <span>{criterion.name}</span>
                {criterion.status === "removed" ? <span className="badge plain">Removed</span> : null}
                {criterion.counts ? (
                  <span className="count" title="Records in scope rated by a model, of all in scope">
                    {formatCount(criterion.counts.in_scope - criterion.counts.not_assessed)}/{formatCount(criterion.counts.in_scope)}
                  </span>
                ) : null}
              </button>
            </li>
          ))}
        </ul>
        <label className="check tri-removed">
          <input type="checkbox" checked={showRemoved} onChange={(e) => setShowRemoved(e.target.checked)} />
          <span>Show removed criteria</span>
        </label>
        {selected ? (
          <div className="filter-group">
            <h3>What you are looking for</h3>
            <div className="tri-description">{selected.description}</div>
            <div className="faint">
              Version {selected.version} · {selected.created_by_name} · {formatUtcSeconds(selected.created_at)}
              {selected.status === "removed" ? ` · removed: ${selected.reason}` : ""}
            </div>
            <button className="btn small" disabled={readOnly} onClick={() => setEditor({ criterion: selected })}>
              {selected.status === "removed" ? "Restore…" : "Change or remove…"}
            </button>
          </div>
        ) : null}
        {selected && counts ? (
          <>
            <div className="filter-group" role="group" aria-label="Rating by a model">
              <h3>Rating by a model</h3>
              <div className="filter-list">
                {PRIORITIES.map((priority) => (
                  <label className="check" key={priority}>
                    <input type="checkbox" checked={priorities.includes(priority)} onChange={() => setPriorities(toggle(priorities, priority))} />
                    <span>{PRIORITY_LABEL[priority]}</span>
                    <span className="count">{formatCount(counts[priority])}</span>
                  </label>
                ))}
              </div>
            </div>
            <div className="filter-group" role="group" aria-label="Your decision">
              <h3>Your decision</h3>
              <div className="filter-list">
                {DECISIONS.map((decision) => (
                  <label className="check" key={decision}>
                    <input type="checkbox" checked={decisions.includes(decision)} onChange={() => setDecisions(toggle(decisions, decision))} />
                    <span>{decision === "undecided" ? "Awaiting your decision" : DECISION_LABEL[decision]}</span>
                    <span className="count">{formatCount(counts[decision])}</span>
                  </label>
                ))}
              </div>
            </div>
          </>
        ) : null}
        <ScopeFilters facets={facets.data} value={filters} onChange={setFilters} idPrefix="triscope" />
      </div>
    </>
  );

  // Nothing is said of how many criteria or records there are before the server has said it.
  const criteriaAwaited = !criteria.data && !criteria.error;
  const waiting = useWaiting(criteriaAwaited || loading);
  const waitingNote = waiting ? (
    <div className="ent-job" role="status" data-testid="triage-waiting">
      <span>
        Still being worked out. The first time after the workbench was started, and after records were added, every
        record of the case is looked at once; in a large case that takes some seconds. After that it is quicker.
      </span>
    </div>
  ) : null;

  const listPane = selected ? (
    <>
      <div className="searchbar">
        <strong>
          Queue ({list ? formatCount(list.total) : "…"}
          {counts && list && list.total !== counts.in_scope ? ` of ${formatCount(counts.in_scope)}` : ""})
        </strong>
        <span className="spacer" />
        <button
          className="btn small"
          disabled={readOnly || active.length > 0 || selected.status !== "active" || !counts || counts.not_assessed === 0}
          title="Ask the configured local model to rate records that have no rating yet"
          onClick={() => setAsking(true)}
        >
          <Icon name="robot" /> Ask the model to rate…
        </button>
      </div>
      {active.length ? (
        <div className="ent-job" role="status">
          <span>
            The model is rating records: {formatCount(active[0].progress_current)} of {formatCount(active[0].progress_total)}
          </span>
          <ProgressBar current={active[0].progress_current} total={active[0].progress_total} />
          <button className="btn small" onClick={() => void post(`${base}/jobs/${active[0].id}/cancel`).then(() => jobs.reload())}>
            Stop
          </button>
        </div>
      ) : lastJob && lastJob.status !== "complete" ? (
        <div className="ent-job">
          <Note kind={lastJob.status === "failed" ? "error" : "warn"}>
            Last rating job {lastJob.status}: {lastJob.error || lastJob.message || "it can be started again and asks only about records not yet rated."}
          </Note>
        </div>
      ) : null}
      {list ? (
        <div className="ent-coverage">
          <Note kind={list.counts.not_assessed ? "warn" : "info"}>
            <span data-testid="triage-coverage">{list.coverage_statement}</span> <span className="faint">{list.order}</span>
          </Note>
        </div>
      ) : null}
      {waitingNote}
      <ErrorNote error={error} />
      <VirtualTable
        rows={list?.items ?? []}
        columns={columns}
        rowKey={(r) => r.artifact_id}
        ariaLabel="Triage queue"
        selectedKey={artifactId}
        onSelect={(r) => navigate("/triage", { c: selectedUuid, r: r.artifact_id })}
        keyboard
        minWidth={880}
        onEndReached={() => void loadMore()}
        empty={
          loading ? (
            <span className="muted">Loading…</span>
          ) : (
            <Empty title="No records to show">Nothing in scope matches the chosen ratings and decisions.</Empty>
          )
        }
      />
    </>
  ) : criteriaAwaited ? (
    <>
      {waitingNote}
      <Empty title="Loading…">The criteria of this case are being read.</Empty>
    </>
  ) : (
    <Empty title={criteria.data?.items.length ? "No criterion selected" : "No triage criterion yet"}>
      A criterion is your description of what you are looking for. A local model can then suggest in which order to read
      the records; every record stays listed, rated or not.
    </Empty>
  );

  const viewerPane =
    selected && artifactId ? (
      <TriageRecordView
        key={`${selectedUuid}:${artifactId}`}
        caseUuid={caseUuid}
        criterionUuid={selectedUuid}
        artifactId={artifactId}
        refreshKey={refresh}
        onChanged={() => {
          void loadRef.current();
          void criteria.reload();
        }}
        onOpenRun={setRunId}
        onOpenArtifact={(id) => navigate("/triage", { c: selectedUuid, r: id })}
      />
    ) : (
      <Empty title="No record selected">Select a record to see what a model said about it, decide, and read it.</Empty>
    );

  const compact = window.innerWidth < 1700;
  return (
    <>
      <Panes
        storageKey="triage"
        panes={[
          { id: "filters", label: "Criteria", width: compact ? 240 : 272, min: 200, max: 480, content: filtersPane },
          { id: "list", label: "Queue", content: listPane },
          { id: "viewer", label: "Record", width: compact ? 500 : 600, min: 340, max: 1100, content: viewerPane },
        ]}
      />
      {editor ? (
        <CriterionEditor
          caseUuid={caseUuid}
          criterion={editor.criterion}
          onClose={() => setEditor(null)}
          onSaved={(saved) => {
            setEditor(null);
            navigate("/triage", { c: saved.item_uuid });
            reloadAll();
          }}
        />
      ) : null}
      {asking && selected && counts ? (
        <Modal
          title="Ask the model to rate records"
          onClose={() => setAsking(false)}
          footer={
            <>
              <button className="btn" onClick={() => setAsking(false)}>
                Cancel
              </button>
              <button className="btn primary" disabled={!limitValid} onClick={() => void ask()}>
                Ask the model
              </button>
            </>
          }
        >
          <div className="stack">
            <p>
              The configured local model is given your description and the records in scope that have no rating yet,
              a few at a time in order of record number, and says for each how soon it should be read. Every request
              is recorded as an AI run. {formatCount(counts.not_assessed)} of {formatCount(counts.in_scope)} record(s)
              in scope have no rating.
            </p>
            <label htmlFor="tri-max">Ask about at most this many records now (1 to 5,000)</label>
            <input id="tri-max" type="number" min={1} max={5000} value={maxRecords} onChange={(e) => setMaxRecords(e.target.value)} />
            <div className="muted">
              A rating is a suggestion for the order of reading. A record the model does not answer for stays “not
              assessed”; no record leaves the queue, search or the timeline because of a rating.
            </div>
          </div>
        </Modal>
      ) : null}
      {runId !== null ? <RunRecord caseUuid={caseUuid} runId={runId} onClose={() => setRunId(null)} /> : null}
    </>
  );
}
