// Documents: what a model wrote about the records of one or more datasets, read in the
// order of each file - what a stretch of one says, or what in them it reads as
// contradicting. Every result is a recorded AI run, says which records the model was and
// was not given, and shows beside each statement or quotation what the server could check.
// Nothing here says that two things contradict each other: a model listed them.

import { useRef, useState } from "react";

import { get, post } from "../api/client";
import type { DocumentDataset, DocumentRef, DocumentResult, DocumentResults, DocumentStatement, Job, ReviewStatus } from "../api/types";
import { ReviewLabel } from "../components/AnswerView";
import { Empty, ErrorNote, Note } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { ReviewControls } from "../components/ReviewControls";
import { RunRecord } from "../components/RunRecord";
import { SourceViewer } from "../components/SourceViewer";
import { formatCount, formatUtcSeconds } from "../lib/format";
import { useInterval, useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { useApp } from "../state/app";

// Entries of a reply that are not shown. (too_long: results of an earlier version, which
// left such entries out; now they are cut and shown.)
const LEFT_OUT: Record<string, string> = {
  empty: "with nothing in it",
  too_long: "longer than was kept",
  over_limit: "beyond the number kept",
};

const NOT_CHECKED: Record<string, string> = {
  quotes_too_short_to_check: "quotation(s) too short to check",
  quotes_without_record: "quotation(s) in a statement that names no supplied record",
  marks_without_partner: "quotation mark(s) without a partner",
};

// The wait for a request ends after this many answers in a row that did not come.
const MAX_FAILED_POLLS = 5;

const PAIR_STATUS: Record<string, { text: string; kind: string; title: string }> = {
  quotes_found: {
    text: "Both quotations stand in their records",
    kind: "plain",
    title: "Each quotation was found in the record it is said to be from. Whether the two contradict each other was not checked and cannot be.",
  },
  quote_not_found: {
    text: "A quotation was not found in its record",
    kind: "danger",
    title: "At least one of the two quotations does not stand in the record the model named for it, or the model gave none.",
  },
  quote_too_short: {
    text: "A quotation is too short to check",
    kind: "warn",
    title: "At least one of the two quotations has fewer than 8 characters. It was not looked for: so few would be found almost anywhere.",
  },
  same_record: {
    text: "Both from the same record",
    kind: "warn",
    title: "The model named one record for both sides.",
  },
  unreferenced: {
    text: "Names a record that was not supplied",
    kind: "warn",
    title: "The model gave a label that was never issued for this request.",
  },
};

const QUOTE_STATUS: Record<string, string> = {
  found: "found in the record",
  not_found: "not found in the record",
  too_short: "too short to check",
  no_quote: "no quotation given",
  unknown_label: "the record was not supplied",
};

export const KIND_LABEL: Record<string, string> = {
  document_summary: "Summary",
  document_contradictions: "List of contradictions",
};

function Ref({ doc, onOpen }: { doc: DocumentRef; onOpen: (id: number) => void }) {
  return (
    <button
      className="linklike mono com-ref"
      title={`${doc.dataset_name}${doc.position === null ? "" : `, record ${doc.position}`} (${doc.locator || "no place given"}): open the record`}
      onClick={() => onOpen(doc.artifact_id)}
    >
      ART-{doc.artifact_id}
    </button>
  );
}

function Side({ name, side, onOpen }: { name: string; side: DocumentResult["items"][number]["first"]; onOpen: (id: number) => void }) {
  return (
    <div className="doc-side">
      <div className="row wrap">
        <span className="muted">{name}</span>
        {side.ref ? (
          <>
            <Ref doc={side.ref} onOpen={onOpen} />
            <span className="faint">
              {side.ref.dataset_name}
              {side.ref.position === null ? "" : ` · record ${side.ref.position}`}
            </span>
          </>
        ) : (
          <span className="faint">{side.given_label ? `label “${side.given_label}” was not supplied` : "no label given"}</span>
        )}
        <span className={`badge ${side.quote_status === "found" ? "plain" : side.quote_status === "too_short" ? "warn" : "danger"}`}>{QUOTE_STATUS[side.quote_status] ?? side.quote_status}</span>
      </div>
      <blockquote className="doc-quote">{side.quote || <span className="faint">(no quotation)</span>}</blockquote>
    </div>
  );
}

/** What could not be found or not be checked of one statement. */
function StatementMarks({ statement }: { statement: DocumentStatement }) {
  const unchecked = [
    [statement.quotes_too_short, NOT_CHECKED.quotes_too_short_to_check],
    [statement.quotes_without_record, NOT_CHECKED.quotes_without_record],
    [statement.marks_without_partner, NOT_CHECKED.marks_without_partner],
  ].filter(([count]) => Number(count) > 0);
  return (
    <>
      {statement.status === "unreferenced" ? (
        <span className="badge warn" title="The model named no record for this statement, or only labels that were never issued.">
          No record cited
        </span>
      ) : null}
      {statement.status === "quote_not_found" ? (
        <span className="badge danger" title={`Not found in the cited records: ${statement.unverified_quotes.join(" | ")}`}>
          Quotation not in the cited records
        </span>
      ) : null}
      {statement.unknown_labels.length ? (
        <span className="badge warn" title="The model gave a label that was never issued for this request: nothing stands behind it.">
          Also names what was not supplied: {statement.unknown_labels.join(", ")}
        </span>
      ) : null}
      {unchecked.length ? <span className="faint">Not checked: {unchecked.map(([count, what]) => `${count} ${what}`).join("; ")}.</span> : null}
      {statement.cut ? <span className="faint">Cut: the whole statement is in the run’s record.</span> : null}
    </>
  );
}

function Result({
  result,
  readOnly,
  onOpen,
  onOpenRun,
  onReview,
}: {
  result: DocumentResult;
  readOnly: boolean;
  onOpen: (id: number) => void;
  onOpenRun: (id: number) => void;
  onReview: (status: ReviewStatus, note: string) => Promise<void>;
}) {
  const leftOut = Object.entries(LEFT_OUT).filter(([name]) => (result.dropped[name] ?? 0) > 0);
  const leftOutWords = leftOut.map(([name, words]) => `${formatCount(result.dropped[name])} ${words}`).join("; ");
  const notChecked = Object.entries(NOT_CHECKED).filter(([name]) => (result.summary[name] ?? 0) > 0);
  const unknown = result.dropped.unknown_label ?? 0;
  const usable = result.status === "completed" && !result.unusable;
  const kind = KIND_LABEL[result.kind] ?? result.kind;
  return (
    <section className="com-summary" aria-label={`${kind} from AI run ${result.run_id}`}>
      <div className="row wrap">
        <span className="badge ai">Written by a model</span>
        <ReviewLabel status={result.review.status} />
        <strong>{kind}</strong>
        <span className="muted">
          {result.parts.map((part) => part.dataset_name).join(", ")} · {result.model} · {formatUtcSeconds(result.started_at)}
        </span>
        <span className="spacer" />
        <button className="linklike" onClick={() => onOpenRun(result.run_id)}>
          AI run #{result.run_id}
        </button>
      </div>
      <div className="com-cover" data-testid="document-coverage">
        {result.coverage_statement}
      </div>
      {result.status !== "completed" ? <Note kind="error">The model could not be asked: {result.error}</Note> : null}
      {result.unusable ? <Note kind="error">The model’s reply could not be used ({result.unusable}). Nothing from it is shown.</Note> : null}
      {result.warnings.map((warning) => (
        <Note kind="warn" key={warning}>
          {warning}
        </Note>
      ))}
      {result.withdrawn_datasets.length ? (
        <Note kind="warn">Withdrawn since or meanwhile: {result.withdrawn_datasets.join(", ")}. This result rests on records of a withdrawn dataset.</Note>
      ) : null}
      {usable && result.kind === "document_summary" ? (
        result.statements.length ? (
          <ol className="com-statements">
            {result.statements.map((statement, index) => (
              <li key={index}>
                <span>{statement.text}</span>{" "}
                {statement.refs.map((doc) => (
                  <Ref key={doc.label} doc={doc} onOpen={onOpen} />
                ))}
                <StatementMarks statement={statement} />
              </li>
            ))}
          </ol>
        ) : (
          <div className="muted">
            {leftOut.length ? `Nothing of what the model returned is shown. Left out: entries ${leftOutWords}.` : "The model returned no statements."}
          </div>
        )
      ) : null}
      {usable && result.kind === "document_contradictions" ? (
        result.items.length ? (
          <ol className="doc-pairs">
            {result.items.map((item, index) => {
              const status = PAIR_STATUS[item.status] ?? { text: item.status, kind: "warn", title: "" };
              return (
                <li key={index}>
                  <div className="row wrap">
                    <span>
                      The model says these differ on: <strong>{item.about || "(not said)"}</strong>
                    </span>
                    <span className={`badge ${status.kind}`} title={status.title}>
                      {status.text}
                    </span>
                    {item.status !== "quote_not_found" && (item.first.quote_status === "not_found" || item.second.quote_status === "not_found") ? (
                      <span className="badge danger" title={PAIR_STATUS.quote_not_found.title}>
                        {PAIR_STATUS.quote_not_found.text}
                      </span>
                    ) : null}
                    {item.cut ? <span className="faint">Cut: the whole entry is in the run’s record.</span> : null}
                  </div>
                  <Side name="First" side={item.first} onOpen={onOpen} />
                  <Side name="Second" side={item.second} onOpen={onOpen} />
                </li>
              );
            })}
          </ol>
        ) : (
          <div className="muted">
            {leftOut.length ? `Nothing of what the model listed is shown. Left out: entries ${leftOutWords}.` : "The model listed nothing."} That is not a finding that
            nothing contradicts: it can miss what does.
          </div>
        )
      ) : null}
      {usable && leftOut.length && (result.statements.length || result.items.length) ? <div className="muted">Left out: entries {leftOutWords}.</div> : null}
      {usable && unknown > 0 ? <div className="muted">{formatCount(unknown)} reference(s) to a record that was not supplied.</div> : null}
      {usable && notChecked.length ? (
        <div className="muted">Not checked: {notChecked.map(([name, words]) => `${formatCount(result.summary[name])} ${words}`).join("; ")}.</div>
      ) : null}
      {usable ? <div className="faint">{result.method}</div> : null}
      <ReviewControls run={{ id: result.run_id, review: result.review }} disabled={readOnly} confirmable={usable} onReview={onReview} />
    </section>
  );
}

export function DocumentsPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const { readOnly, notify, notifyError } = useApp();
  const shownFor = Number(params.d) || 0;
  const record = Number(params.r) || null;
  const go = (changes: Record<string, string | number | undefined>) =>
    navigate("/documents", { d: shownFor || undefined, r: record ?? undefined, ...changes });

  const datasets = useLoad(() => get<{ items: DocumentDataset[]; max_parts: number }>(`${base}/documents`), [caseUuid]);
  const results = useLoad(
    () => post<DocumentResults>(`${base}/documents/results`, { dataset_id: shownFor || null, limit: 50 }),
    [caseUuid, shownFor],
  );
  const [chosen, setChosen] = useState<number[]>([]);
  const [from, setFrom] = useState<Record<number, string>>({});
  const [jobId, setJobId] = useState<number | null>(null);
  const [starting, setStarting] = useState(false);
  const [runId, setRunId] = useState<number | null>(null);

  // A request is a job: wait for it, then show what was recorded. One question at a time,
  // and an end to the wait when the answers stop coming or the job is not listed.
  const polling = useRef(false);
  const failedPolls = useRef(0);
  const endWait = () => {
    setJobId(null);
    failedPolls.current = 0;
    void results.reload();
    void datasets.reload();
  };
  const poll = async () => {
    if (polling.current) return;
    polling.current = true;
    try {
      const { jobs } = await get<{ jobs: Job[] }>(`${base}/jobs`);
      failedPolls.current = 0;
      const job = jobs.find((j) => j.id === jobId);
      if (job && (job.status === "queued" || job.status === "running")) return;
      endWait();
      if (!job) notify("The request is not in the list of jobs any more. If the model answered, its result is recorded and listed here.", "error");
      else if (job.status === "failed") notify(job.error, "error");
      else if (job.status !== "complete") notify(`The request was ${job.status}. What was recorded of it, if anything, is listed here.`, "error");
    } catch (err) {
      failedPolls.current += 1;
      if (failedPolls.current >= MAX_FAILED_POLLS) {
        endWait();
        notifyError(err);
      }
    } finally {
      polling.current = false;
    }
  };
  useInterval(() => void poll(), 1000, jobId !== null);

  const items = datasets.data?.items ?? [];
  const maxParts = datasets.data?.max_parts ?? 8;
  const picked = chosen.filter((id) => items.some((d) => d.dataset_id === id && !d.withdrawn && d.records > 0));
  const position = (id: number) => {
    const value = Number(from[id] ?? "1");
    return Number.isInteger(value) && value >= 1 ? value : null;
  };
  const positionsValid = picked.every((id) => {
    const at = position(id);
    return at !== null && at <= (items.find((d) => d.dataset_id === id)?.records ?? 0);
  });
  const busy = starting || jobId !== null;

  const ask = async (task: "summary" | "contradictions") => {
    setStarting(true);
    try {
      const started = await post<{ job_id: number; warnings: string[] }>(`${base}/documents/analyse`, {
        task,
        parts: picked.map((id) => ({ dataset_id: id, from_position: position(id) })),
      });
      setJobId(started.job_id);
      started.warnings.forEach((warning) => notify(warning, "info"));
    } catch (err) {
      notifyError(err);
    } finally {
      setStarting(false);
    }
  };
  const review = async (id: number, status: ReviewStatus, note: string) => {
    try {
      await post(`${base}/ai-runs/${id}/review`, { status, note });
      await results.reload();
    } catch (err) {
      notifyError(err);
    }
  };

  const left = (
    <>
      <div className="pane-head">
        <h2>Datasets</h2>
        <span className="spacer" />
        <span className="faint">
          {picked.length} of at most {maxParts} chosen
        </span>
      </div>
      <div className="pane-body">
        <div className="doc-ask">
          <button
            className="btn"
            disabled={readOnly || busy || picked.length !== 1 || !positionsValid}
            title="Ask the configured local model what the records of the one chosen dataset say"
            onClick={() => void ask("summary")}
          >
            <Icon name="analysis" /> Summarise
          </button>
          <button
            className="btn"
            disabled={readOnly || busy || picked.length < 1 || !positionsValid}
            title="Ask the configured local model what in the records of the chosen datasets cannot both be true as written"
            onClick={() => void ask("contradictions")}
          >
            <Icon name="analysis" /> List contradictions
          </button>
          {jobId !== null ? <span className="muted">The model is being asked…</span> : null}
          {!positionsValid ? <span className="faint">“From record” must be a record of the dataset.</span> : null}
          <div className="faint">
            The records are given in the order of the file, as many as fit the model’s context window; at most 200 of them; the room and that number are shared between the chosen datasets.
            Each result says which records were given. A summary is of one dataset.
          </div>
        </div>
        {datasets.error ? <ErrorNote error={datasets.error} /> : null}
        {items.length === 0 && !datasets.loading ? <Empty title="No datasets in this case yet." /> : null}
        <ul className="doc-datasets">
          {items.map((dataset) => {
            const usable = !dataset.withdrawn && dataset.records > 0;
            const on = picked.includes(dataset.dataset_id);
            return (
              <li key={dataset.dataset_id} aria-current={shownFor === dataset.dataset_id}>
                <label className="row">
                  <input
                    type="checkbox"
                    checked={on}
                    disabled={!usable || busy || (!on && picked.length >= maxParts)}
                    onChange={(event) =>
                      setChosen(event.target.checked ? [...picked, dataset.dataset_id] : picked.filter((id) => id !== dataset.dataset_id))
                    }
                  />
                  <span className="truncate" title={dataset.name}>
                    {dataset.name}
                  </span>
                </label>
                <div className="faint">
                  {formatCount(dataset.records)} record{dataset.records === 1 ? "" : "s"} · {dataset.importer}
                  {dataset.evidence_number ? ` · ${dataset.evidence_number}` : ""}
                  {dataset.withdrawn ? " · withdrawn: not given to a model" : ""}
                  {!dataset.withdrawn && dataset.import_status !== "complete" ? ` · import ${dataset.import_status}` : ""}
                </div>
                <div className="row wrap">
                  {dataset.summaries + dataset.contradiction_lists + dataset.without_result > 0 ? (
                    <button
                      className="linklike"
                      title="Show only the results that rest on records of this dataset"
                      onClick={() => go({ d: shownFor === dataset.dataset_id ? undefined : dataset.dataset_id })}
                    >
                      {dataset.summaries} summar{dataset.summaries === 1 ? "y" : "ies"}, {dataset.contradiction_lists} list
                      {dataset.contradiction_lists === 1 ? "" : "s"} of contradictions
                      {dataset.without_result ? `, ${dataset.without_result} without a result` : ""}
                    </button>
                  ) : null}
                  {on ? (
                    <label className="row faint">
                      from record
                      <input
                        className="doc-from"
                        inputMode="numeric"
                        aria-label={`First record of ${dataset.name} to give`}
                        value={from[dataset.dataset_id] ?? "1"}
                        onChange={(event) => setFrom({ ...from, [dataset.dataset_id]: event.target.value })}
                      />
                    </label>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </>
  );

  const shownName = items.find((d) => d.dataset_id === shownFor)?.name;
  const middle = (
    <>
      <div className="pane-head">
        <h2>Written by a model</h2>
        <span className="muted">{results.data?.statement ?? ""}</span>
        <span className="spacer" />
        {shownFor ? (
          <button className="linklike" onClick={() => go({ d: undefined })}>
            Show all (now: {shownName ?? `dataset ${shownFor}`})
          </button>
        ) : null}
      </div>
      <div className="pane-body doc-results">
        {results.error ? <ErrorNote error={results.error} /> : null}
        {results.data && results.data.items.length === 0 ? (
          shownFor ? (
            <Empty title="No recorded result rests on records of this dataset.">Other datasets may have some: “Show all” above lists every result of the case.</Empty>
          ) : (
            <Empty title="Nothing has been asked yet.">
              Choose one or more datasets on the left. What a model returns is recorded as an AI run and shown here with what could be checked.
            </Empty>
          )
        ) : null}
        {(results.data?.items ?? []).map((result) => (
          <Result
            key={result.run_id}
            result={result}
            readOnly={readOnly}
            onOpen={(id) => go({ r: id })}
            onOpenRun={setRunId}
            onReview={(status, note) => review(result.run_id, status, note)}
          />
        ))}
      </div>
    </>
  );

  const right = (
    <>
      <div className="pane-head">
        <h2>Record</h2>
      </div>
      <div className="pane-body flush">
        {record ? (
          <SourceViewer caseUuid={caseUuid} artifactId={record} onOpenArtifact={(id) => go({ r: id })} />
        ) : (
          <Empty title="No record chosen.">A reference in a result opens the record here.</Empty>
        )}
      </div>
    </>
  );

  const compact = window.innerWidth < 1500;
  return (
    <div className="page flush">
      <Panes
        storageKey="documents"
        panes={[
          { id: "datasets", label: "Datasets", width: compact ? 280 : 320, min: 220, max: 520, content: left },
          { id: "results", label: "Results", content: middle },
          { id: "record", label: "Record", width: compact ? 360 : 440, min: 300, max: 900, content: right },
        ]}
      />
      {runId !== null ? <RunRecord caseUuid={caseUuid} runId={runId} onClose={() => setRunId(null)} /> : null}
    </div>
  );
}
