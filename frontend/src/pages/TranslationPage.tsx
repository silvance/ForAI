// Translation: one field of one dataset into one language. The queue lists every record
// in scope - translated or not, whatever its writing system - and says how many have a
// translation and by whom. A model's translation is a draft beside the original.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { get, post } from "../api/client";
import type {
  Facets,
  Job,
  Scope,
  TranslationExport,
  TranslationFields,
  TranslationItem,
  TranslationOverview,
  TranslationQueue,
  TranslationState,
} from "../api/types";
import { CopyButton, Empty, ErrorNote, Modal, Note, ProgressBar } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { RunRecord } from "../components/RunRecord";
import { ScopeFilters } from "../components/ScopeFilters";
import { STATE_LABEL, StateBadge, TranslationRecordView } from "../components/TranslationRecordView";
import { VirtualTable, type Column } from "../components/VirtualTable";
import { formatBytes, formatCount, formatUtc } from "../lib/format";
import { useInterval, useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { buildScope, emptyFilters, type FilterState } from "../lib/scope";
import { useApp } from "../state/app";

const PAGE = 100;
const STATES: TranslationState[] = ["none", "model", "examiner", "withdrawn"];
const LANGUAGE = /^[A-Za-z][A-Za-z '()-]{1,39}$/;

function toggle<T>(list: T[], value: T): T[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

function running(job: Job): boolean {
  return job.status === "queued" || job.status === "running";
}

export function TranslationPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const { readOnly, notify, notifyError } = useApp();
  const facets = useLoad(() => get<Facets>(`${base}/facets`), [caseUuid]);
  const jobs = useLoad(() => get<{ jobs: Job[] }>(`${base}/jobs`), [caseUuid]);

  const [filters, setFilters] = useState<FilterState>(emptyFilters);
  const [states, setStates] = useState<TranslationState[]>([]);
  const [scripts, setScripts] = useState<string[]>([]);
  const [list, setList] = useState<TranslationQueue | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [asking, setAsking] = useState(false);
  const [maxRecords, setMaxRecords] = useState("50");
  const [exported, setExported] = useState<TranslationExport | null>(null);
  const [runId, setRunId] = useState<number | null>(null);
  const [refresh, setRefresh] = useState(0);
  const token = useRef(0);

  const datasetId = Number(params.d) || 0;
  const field = params.f ?? "";
  const target = params.t ?? "";
  const artifactId = params.r ? Number(params.r) || null : null;
  const [languageDraft, setLanguageDraft] = useState(target);
  useEffect(() => setLanguageDraft(target), [target]);
  const go = (changes: Record<string, string | number | undefined>) => {
    const next: Record<string, string | number> = {};
    const merged = { d: datasetId || undefined, f: field || undefined, t: target || undefined, r: artifactId ?? undefined, ...changes };
    for (const [key, value] of Object.entries(merged)) if (value !== undefined && value !== "") next[key] = value;
    navigate("/translation", next);
  };

  const scope: Scope = useMemo(() => buildScope(filters), [filters]);
  const scopeKey = JSON.stringify(scope);
  const overview = useLoad(() => post<TranslationOverview>(`${base}/translation/overview`, { scope }), [base, scopeKey]);
  const fields = useLoad(
    () => (datasetId ? get<TranslationFields>(`${base}/translation/datasets/${datasetId}/fields`) : Promise.resolve(null)),
    [base, datasetId],
  );
  const datasets = facets.data?.datasets ?? [];
  const ready = datasetId > 0 && field !== "" && LANGUAGE.test(target);

  const query = useMemo(
    () => ({ dataset_id: datasetId, field, target_language: target, scope, states, scripts }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [datasetId, field, target, scopeKey, states, scripts],
  );
  const load = useCallback(async () => {
    if (!ready) {
      setList(null);
      return;
    }
    token.current += 1;
    const mine = token.current;
    setLoading(true);
    try {
      const data = await post<TranslationQueue>(`${base}/translation/queue`, { ...query, limit: PAGE });
      if (token.current === mine) {
        setList(data);
        setError(null);
      }
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  }, [base, ready, query]);
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    void load();
  }, [load]);

  const loadMore = async () => {
    if (!list || list.next_offset === null || loading) return;
    const mine = token.current;
    try {
      const data = await post<TranslationQueue>(`${base}/translation/queue`, { ...query, limit: PAGE, offset: list.next_offset });
      if (token.current === mine) setList({ ...data, items: [...list.items, ...data.items] });
    } catch (err) {
      if (token.current === mine) setError(err);
    }
  };

  const reloadAll = () => {
    void loadRef.current();
    void overview.reload();
    void jobs.reload();
    setRefresh((n) => n + 1);
  };

  // Jobs of this page: counting letters, and translating this field into this language.
  const all = jobs.data?.jobs ?? [];
  const counting = all.filter((job) => job.kind === "scripts" && running(job));
  const mine = all.filter(
    (job) => job.kind === "translation" && job.params.dataset_id === datasetId && job.params.field === field && job.params.target_language === target,
  );
  const active = mine.filter(running);
  const lastJob = mine[0] ?? null;
  const busyCount = active.length + counting.length;
  const wasBusy = useRef(0);
  useInterval(() => void jobs.reload(), 1000, busyCount > 0);
  useEffect(() => {
    if (wasBusy.current > 0 && busyCount < wasBusy.current) reloadAll();
    else if (active.length > 0) void loadRef.current();
    wasBusy.current = busyCount;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busyCount, active[0]?.progress_current]);

  const detection = overview.data?.detection ?? null;
  const countLetters = async () => {
    try {
      await post(`${base}/translation/scripts/detect`);
      void jobs.reload();
    } catch (err) {
      notifyError(err);
    }
  };

  const limit = Number(maxRecords);
  const limitValid = Number.isInteger(limit) && limit >= 1 && limit <= 5000;
  const ask = async () => {
    try {
      const started = await post<{ warnings: string[] }>(`${base}/translation/translate`, {
        dataset_id: datasetId,
        field,
        target_language: target,
        scope,
        scripts,
        max_records: limit,
      });
      setAsking(false);
      for (const warning of started.warnings) notify(warning, "info");
      void jobs.reload();
    } catch (err) {
      notifyError(err);
    }
  };
  const writeFile = async () => {
    try {
      setExported(await post<TranslationExport>(`${base}/translation/export`, { dataset_id: datasetId, field, target_language: target, scope }));
    } catch (err) {
      notifyError(err);
    }
  };

  const counts = list?.counts ?? null;
  const columns: Column<TranslationItem>[] = [
    {
      key: "record",
      header: "Record",
      width: "92px",
      render: (r) => (
        <span className="mono nowrap">
          {r.injection_flags.length ? (
            <span className="tri-flag" title="Contains instruction-like text: read a translation of it with extra care">
              <Icon name="warn" />{" "}
            </span>
          ) : null}
          ART-{r.artifact_id}
        </span>
      ),
    },
    {
      key: "state",
      header: "Translation",
      width: "196px",
      render: (r) => (
        <span className="nowrap">
          <StateBadge state={r.state} />
          {r.state !== "none" && r.state !== "withdrawn" && (r.numbers_differ || r.in_part) ? (
            <span className="tri-flag" title={r.in_part ? "Covers only the beginning of the original" : "The digits differ from the original's"}>
              {" "}
              <Icon name="warn" />
            </span>
          ) : null}
        </span>
      ),
    },
    {
      key: "source",
      header: "Original (beginning)",
      width: "minmax(200px, 2fr)",
      render: (r) =>
        r.source ? <span dir="auto">{r.source}</span> : <span className="muted">{r.has_field ? "(empty)" : "(this record has no such field)"}</span>,
    },
    {
      key: "translation",
      header: "Translation (beginning)",
      width: "minmax(200px, 2fr)",
      render: (r) => (r.state === "none" ? "" : <span dir="auto" className={r.state === "withdrawn" ? "trn-withdrawn" : undefined}>{r.translation}</span>),
    },
    { key: "scripts", header: "Writing systems", width: "130px", render: (r) => r.scripts.join(", ") },
    { key: "time", header: "Time (UTC)", width: "128px", className: "mono", render: (r) => formatUtc(r.ts_utc) },
  ];

  const filtersPane = (
    <>
      <div className="pane-head">
        <h2>Translation</h2>
      </div>
      <div className="pane-body">
        <div className="filter-group trn-choose">
          <h3>What to translate</h3>
          <label htmlFor="trn-dataset">Dataset</label>
          <select id="trn-dataset" value={datasetId || ""} onChange={(e) => go({ d: Number(e.target.value) || undefined, f: undefined, r: undefined })}>
            <option value="">Choose…</option>
            {datasets.map((dataset) => (
              <option key={dataset.id} value={dataset.id}>
                {dataset.name} ({formatCount(dataset.record_count)})
              </option>
            ))}
          </select>
          <label htmlFor="trn-field">Field that holds the text</label>
          <select id="trn-field" value={field} disabled={!fields.data} onChange={(e) => go({ f: e.target.value || undefined, r: undefined })}>
            <option value="">Choose…</option>
            {field && fields.data && !fields.data.fields.some((f) => f.name === field) ? <option value={field}>{field}</option> : null}
            {(fields.data?.fields ?? []).map((f) => (
              <option key={f.name} value={f.name}>
                {f.name}
                {f.example ? ` — ${f.example.slice(0, 40)}` : ""}
              </option>
            ))}
          </select>
          {fields.data ? (
            <div className="faint">Field names as seen in the first {formatCount(fields.data.sampled)} record(s). Which one holds the text is your choice.</div>
          ) : null}
          <form
            className="row"
            onSubmit={(e) => {
              e.preventDefault();
              if (LANGUAGE.test(languageDraft.trim())) go({ t: languageDraft.trim(), r: undefined });
            }}
          >
            <label className="sr-only" htmlFor="trn-target">
              Translate into
            </label>
            <input
              id="trn-target"
              type="text"
              placeholder="Translate into (a language's name)"
              value={languageDraft}
              maxLength={40}
              onChange={(e) => setLanguageDraft(e.target.value)}
              style={{ flex: 1, minWidth: 0 }}
            />
            <button className="btn small" type="submit" disabled={!LANGUAGE.test(languageDraft.trim()) || languageDraft.trim() === target}>
              Set
            </button>
          </form>
          {(overview.data?.sets.length ?? 0) > 0 ? (
            <ul className="tri-criteria" aria-label="Translations that exist">
              {overview.data?.sets.map((set) => {
                const selected = set.dataset_id === datasetId && set.field === field && set.target_language === target;
                return (
                  <li key={`${set.dataset_id}:${set.field}:${set.target_language}`}>
                    <button
                      className={`tri-criterion${selected ? " selected" : ""}`}
                      aria-current={selected ? "true" : undefined}
                      onClick={() => go({ d: set.dataset_id, f: set.field, t: set.target_language, r: undefined })}
                    >
                      <span>
                        {set.dataset} · {set.field} → {set.target_language}
                      </span>
                      <span className="count" title="Translations by a model not reviewed / the examiner's">
                        {formatCount(set.model)}/{formatCount(set.examiner)}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : null}
        </div>

        <div className="filter-group" role="group" aria-label="Writing systems">
          <h3>Writing systems</h3>
          {detection ? (
            <>
              <div className={detection.complete ? "faint" : "trn-warn"} data-testid="script-coverage">
                {detection.statement}
              </div>
              {counting.length ? (
                <div className="ent-job" role="status">
                  <span>
                    Counting: {formatCount(counting[0].progress_current)} of {formatCount(counting[0].progress_total)}
                  </span>
                  <ProgressBar current={counting[0].progress_current} total={counting[0].progress_total} />
                </div>
              ) : !detection.complete ? (
                <button className="btn small" disabled={readOnly} onClick={() => void countLetters()}>
                  Count the letters of every record
                </button>
              ) : null}
              <div className="filter-list">
                {detection.scripts.map((s) => (
                  <label className="check" key={s.script}>
                    <input type="checkbox" checked={scripts.includes(s.script)} onChange={() => setScripts(toggle(scripts, s.script))} />
                    <span>{s.script}</span>
                    <span className="count" title="Records in scope with letters of this writing system">
                      {formatCount(s.records)}
                    </span>
                  </label>
                ))}
              </div>
              {detection.examined ? <div className="faint">{formatCount(detection.no_letters)} examined record(s) hold no letters at all.</div> : null}
            </>
          ) : null}
        </div>

        {counts ? (
          <div className="filter-group" role="group" aria-label="State of the translation">
            <h3>State of the translation</h3>
            <div className="filter-list">
              {STATES.map((state) => (
                <label className="check" key={state}>
                  <input type="checkbox" checked={states.includes(state)} onChange={() => setStates(toggle(states, state))} />
                  <span>{STATE_LABEL[state]}</span>
                  <span className="count">{formatCount(counts[state])}</span>
                </label>
              ))}
            </div>
          </div>
        ) : null}
        <ScopeFilters facets={facets.data} value={filters} onChange={setFilters} idPrefix="trnscope" />
      </div>
    </>
  );

  const listPane = ready ? (
    <>
      <div className="searchbar">
        <strong>
          Queue ({formatCount(list?.total ?? 0)}
          {counts && list && list.total !== counts.in_scope ? ` of ${formatCount(counts.in_scope)}` : ""})
        </strong>
        <span className="spacer" />
        <button
          className="btn small"
          disabled={readOnly || active.length > 0 || !counts || counts.none === 0}
          title="Ask the configured local model to translate texts that have no translation yet"
          onClick={() => setAsking(true)}
        >
          <Icon name="robot" /> Translate with the model…
        </button>
        <button
          className="btn small"
          disabled={!counts || counts.model + counts.examiner === 0}
          title="Write original and translation side by side as one HTML file in the exports folder"
          onClick={() => void writeFile()}
        >
          <Icon name="download" /> Side-by-side file…
        </button>
      </div>
      {active.length ? (
        <div className="ent-job" role="status">
          <span>
            Translating: {formatCount(active[0].progress_current)} of {formatCount(active[0].progress_total)}
          </span>
          <ProgressBar current={active[0].progress_current} total={active[0].progress_total} />
          <button className="btn small" onClick={() => void post(`${base}/jobs/${active[0].id}/cancel`).then(() => jobs.reload())}>
            Stop
          </button>
        </div>
      ) : lastJob && lastJob.status !== "complete" ? (
        <div className="ent-job">
          <Note kind={lastJob.status === "failed" ? "error" : "warn"}>
            Last translation job {lastJob.status}: {lastJob.error || lastJob.message || "it can be started again and asks only about texts without a translation."}
          </Note>
        </div>
      ) : lastJob && lastJob.message ? (
        Number(lastJob.checkpoint?.not_given) > 0 ? (
          <div className="ent-job" data-testid="translation-last-job">
            <Note kind="warn">
              Last job: not every record was given to the model. {lastJob.message}
            </Note>
          </div>
        ) : (
          <div className="ent-job faint" data-testid="translation-last-job">
            Last job: {lastJob.message}
          </div>
        )
      ) : null}
      {list ? (
        <div className="ent-coverage">
          <Note kind={list.counts.model || list.not_examined || list.choice_statement ? "warn" : "info"}>
            <span data-testid="translation-coverage">{list.coverage_statement}</span> <span className="faint">{list.order}</span>
          </Note>
        </div>
      ) : null}
      <ErrorNote error={error} />
      <VirtualTable
        rows={list?.items ?? []}
        columns={columns}
        rowKey={(r) => r.artifact_id}
        ariaLabel="Translation queue"
        selectedKey={artifactId}
        onSelect={(r) => go({ r: r.artifact_id })}
        keyboard
        minWidth={960}
        onEndReached={() => void loadMore()}
        empty={
          loading ? (
            <span className="muted">Loading…</span>
          ) : (
            <Empty title="No records to show">Nothing in scope matches the chosen states and writing systems.</Empty>
          )
        }
      />
    </>
  ) : (
    <Empty title="Choose what to translate">
      Choose a dataset, the field that holds its text, and the language to translate into. Every record of the dataset
      is then listed with its original text; a local model can draft translations, and you can write or correct them.
    </Empty>
  );

  const viewerPane =
    ready && artifactId ? (
      <TranslationRecordView
        key={`${datasetId}:${field}:${target}:${artifactId}`}
        caseUuid={caseUuid}
        artifactId={artifactId}
        datasetId={datasetId}
        field={field}
        target={target}
        refreshKey={refresh}
        jobActive={active.length > 0}
        onChanged={reloadAll}
        onOpenRun={setRunId}
        onOpenArtifact={(id) => go({ r: id })}
      />
    ) : (
      <Empty title="No record selected">Select a record to read its original beside the translation.</Empty>
    );

  const compact = window.innerWidth < 1700;
  return (
    <>
      <Panes
        storageKey="translation"
        panes={[
          { id: "filters", label: "Translation", width: compact ? 260 : 290, min: 220, max: 480, content: filtersPane },
          { id: "list", label: "Queue", content: listPane },
          { id: "viewer", label: "Record", width: compact ? 500 : 600, min: 340, max: 1100, content: viewerPane },
        ]}
      />
      {asking && counts ? (
        <Modal
          title="Translate with the model"
          onClose={() => setAsking(false)}
          footer={
            <>
              <button className="btn" onClick={() => setAsking(false)}>
                Cancel
              </button>
              <button className="btn primary" disabled={!limitValid} onClick={() => void ask()}>
                Start translating
              </button>
            </>
          }
        >
          <div className="stack">
            <p>
              The configured local model is given the field “{field}” of records in scope that have no translation into{" "}
              {target}, a few at a time in order of record number. Every request is recorded as an AI run.{" "}
              {formatCount(counts.none)} of {formatCount(counts.in_scope)} record(s) in scope have none.
            </p>
            {scripts.length ? (
              <Note kind={list?.choice_statement ? "warn" : "info"}>
                Only records with letters in: {scripts.join(", ")} (your choice under “Writing systems”).{" "}
                {list?.choice_statement}
              </Note>
            ) : (
              <div className="muted">
                No writing system is chosen, so every record is taken, including text that may already be in {target}.
              </div>
            )}
            <label htmlFor="trn-max">Translate at most this many texts now (1 to 5,000)</label>
            <input id="trn-max" type="number" min={1} max={5000} value={maxRecords} onChange={(e) => setMaxRecords(e.target.value)} />
            <div className="muted">
              A translation by a model is a draft: it may be wrong, incomplete or invented, and it is marked as not
              reviewed until you save a version of your own. A record that already has a translation is not asked about.
            </div>
          </div>
        </Modal>
      ) : null}
      {exported ? (
        <Modal
          title="Side-by-side file written"
          onClose={() => setExported(null)}
          footer={
            <>
              <a className="btn primary" href={exported.download_url} download={exported.file_name}>
                <Icon name="download" /> Download the file
              </a>
              <button className="btn" onClick={() => setExported(null)}>
                Close
              </button>
            </>
          }
        >
          <div className="kv">
            <div className="k">File name</div>
            <div className="v mono">{exported.file_name}</div>
            <div className="k">Holds</div>
            <div className="v">
              {formatCount(exported.records)} record(s): {formatCount(exported.by_model)} translated by a model and not
              reviewed, {formatCount(exported.by_examiner)} by an examiner ({formatBytes(exported.size_bytes)})
            </div>
            <div className="k">SHA-256</div>
            <div className="v mono">
              {exported.sha256} <CopyButton text={exported.sha256} label="Copy SHA-256" />
            </div>
            <div className="k">Saved on this workstation in</div>
            <div className="v mono">{exported.directory}</div>
          </div>
          <Note kind={exported.capped ? "warn" : "info"}>{exported.coverage_statement}</Note>
        </Modal>
      ) : null}
      {runId !== null ? <RunRecord caseUuid={caseUuid} runId={runId} onClose={() => setRunId(null)} /> : null}
    </>
  );
}
