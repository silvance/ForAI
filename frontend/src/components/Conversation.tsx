// One conversation: its messages in order of time, those without a usable time apart, and
// the summaries a model has written of it - each a recorded run, marked as generated,
// with the messages every statement says it rests on.

import { useCallback, useEffect, useRef, useState } from "react";

import { get, post } from "../api/client";
import type { CommMessage, CommMessagePage, CommSummary, CommThread, Job, ReviewStatus } from "../api/types";
import { formatCount, formatUtcSeconds } from "../lib/format";
import { useInterval, useLoad } from "../lib/hooks";
import { useApp } from "../state/app";
import { ReviewLabel } from "./AnswerView";
import { Empty, ErrorNote, Modal, Note, TsBadge } from "./common";
import { ReviewControls } from "./ReviewControls";

const PAGE = 100;
const UNDATED_PAGE = 200;

const DROPPED_LABEL: Record<string, string> = {
  unknown_label: "reference(s) to a message that was not supplied",
  empty: "empty statement(s) or topic(s)",
  too_long: "statement(s) or topic(s) longer than is kept",
  over_limit: "statement(s) or topic(s) beyond the number kept",
};

function Message({
  message,
  focused,
  undated,
  onOpenRecord,
}: {
  message: CommMessage;
  focused: boolean;
  undated?: boolean;
  onOpenRecord: (id: number) => void;
}) {
  const ref = useRef<HTMLLIElement>(null);
  useEffect(() => {
    // Scroll the pane, not the page: scrollIntoView would move every scrollable ancestor.
    const item = ref.current;
    const pane = item?.closest<HTMLElement>(".pane-body");
    if (!focused || !item || !pane) return;
    const offset = item.getBoundingClientRect().top - pane.getBoundingClientRect().top;
    pane.scrollTop += offset - pane.clientHeight / 3;
  }, [focused]);
  return (
    <li ref={ref} className={`com-message${focused ? " focused" : ""}`} data-position={undated ? undefined : message.position}>
      <div className="com-message-head">
        {undated ? null : <span className="com-pos" title="Position among the messages that have a usable time">#{message.position}</span>}
        <span className="com-from">
          <strong>{message.sender || <span className="faint">no sender given</span>}</strong>{" "}
          <span className="muted">→ {message.recipients.length ? message.recipients.join("; ") : "no recipient given"}</span>
        </span>
        <span className="com-meta">
          {message.ts_utc ? (
            <span className="mono nowrap" title={`UTC. As written in the source: ${message.ts_original ?? ""}`}>
              {formatUtcSeconds(message.ts_utc)}
            </span>
          ) : (
            <span className="mono" title="As written in the source">
              {message.ts_original ? `“${message.ts_original}”` : "no time in the source"}
            </span>
          )}
          <button className="linklike mono nowrap" onClick={() => onOpenRecord(message.artifact_id)} title="Open the source record">
            ART-{message.artifact_id}
          </button>
        </span>
      </div>
      <div className="com-text">{message.text || <span className="faint">(empty)</span>}</div>
      {message.text_truncated ? <div className="faint">Long message: the beginning is shown. Open the record for all of it.</div> : null}
      <div className="row wrap com-flags">
        {message.ts_status !== "explicit_offset" && !(undated && !message.ts_original) ? <TsBadge status={message.ts_status} /> : null}
        {message.attachment ? <span className="badge plain">Attachment noted: {message.attachment}</span> : null}
        {message.duplicate_of ? <span className="badge plain">Duplicate of ART-{message.duplicate_of}</span> : null}
        {message.injection_flags.length ? (
          <span className="badge warn" title="This record contains text that reads like an instruction to an AI system. It is kept and shown as data.">
            Instruction-like text
          </span>
        ) : null}
        {undated ? <span className="faint">{message.source_locator}</span> : null}
      </div>
    </li>
  );
}

function Refs({ refs, onJump }: { refs: CommSummary["statements"][number]["refs"]; onJump: (position: number) => void }) {
  return (
    <>
      {refs.map((ref) =>
        ref.position === null ? (
          <span className="mono" key={ref.label}>
            ART-{ref.artifact_id}
          </span>
        ) : (
          <button
            key={ref.label}
            className="linklike mono com-ref"
            title={`Message ${ref.position} (ART-${ref.artifact_id}): show it in the conversation`}
            onClick={() => onJump(ref.position as number)}
          >
            #{ref.position}
          </button>
        ),
      )}
    </>
  );
}

function Summary({
  summary,
  readOnly,
  onJump,
  onOpenRun,
  onReview,
}: {
  summary: CommSummary;
  readOnly: boolean;
  onJump: (position: number) => void;
  onOpenRun: (id: number) => void;
  onReview: (status: ReviewStatus, note: string) => Promise<void>;
}) {
  const dropped = Object.entries(summary.dropped ?? {}).filter(([, count]) => count > 0);
  const usable = summary.status === "completed" && !summary.unusable;
  return (
    <section className="com-summary" aria-label={`Summary from AI run ${summary.run_id}`}>
      <div className="row wrap">
        <ReviewLabel status={summary.review.status} />
        <span className="muted">
          Messages {summary.first_position}–{summary.last_position} of {summary.total_dated} · {summary.model} ·{" "}
          {formatUtcSeconds(summary.started_at)}
        </span>
        <span className="spacer" />
        <button className="linklike" onClick={() => onOpenRun(summary.run_id)}>
          AI run #{summary.run_id}
        </button>
      </div>
      <div className="com-cover" data-testid="summary-coverage">
        {summary.coverage_statement}
      </div>
      {summary.status !== "completed" ? <Note kind="error">The model could not be asked: {summary.error}</Note> : null}
      {summary.unusable ? (
        <Note kind="error">The model’s reply could not be used ({summary.unusable}). Nothing from it is shown.</Note>
      ) : null}
      {(summary.warnings ?? []).map((warning) => (
        <Note kind="warn" key={warning}>
          {warning}
        </Note>
      ))}
      {usable ? (
        <>
          {summary.statements.length ? (
            <ol className="com-statements">
              {summary.statements.map((statement, index) => (
                <li key={index}>
                  <span>{statement.text}</span>{" "}
                  <Refs refs={statement.refs} onJump={onJump} />
                  {statement.status === "unreferenced" ? (
                    <span className="badge warn" title="The model named no message for this statement, or only labels that were never issued.">
                      No message cited
                    </span>
                  ) : null}
                  {statement.status === "quote_not_found" ? (
                    <span className="badge danger" title={`Not found in the cited messages: ${(statement.unverified_quotes ?? []).join(" | ")}`}>
                      Quotation not in the cited messages
                    </span>
                  ) : null}
                </li>
              ))}
            </ol>
          ) : (
            <div className="muted">The model returned no statements.</div>
          )}
          {summary.topics.length ? (
            <div className="com-topics">
              <strong>Topics the model named</strong>
              <ul>
                {summary.topics.map((topic, index) => (
                  <li key={index}>
                    {topic.topic} <Refs refs={topic.refs} onJump={onJump} />
                    {topic.status === "unreferenced" ? <span className="badge warn">No message cited</span> : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {dropped.length ? (
            <div className="muted">
              Dropped by the checks: {dropped.map(([name, count]) => `${count} ${DROPPED_LABEL[name] ?? name}`).join("; ")}.
            </div>
          ) : null}
          <div className="faint">{summary.method}</div>
        </>
      ) : null}
      <ReviewControls run={{ id: summary.run_id, review: summary.review }} disabled={readOnly} confirmable={usable} onReview={onReview} />
    </section>
  );
}

export function Conversation({
  caseUuid,
  threadId,
  onOpenRecord,
  onOpenRun,
}: {
  caseUuid: string;
  threadId: number;
  onOpenRecord: (id: number) => void;
  onOpenRun: (id: number) => void;
}) {
  const base = `/api/cases/${caseUuid}/comms/threads/${threadId}`;
  const { readOnly, notify, notifyError } = useApp();
  const thread = useLoad(() => get<CommThread>(base), [base]);
  const [items, setItems] = useState<CommMessage[]>([]);
  const [next, setNext] = useState<number | null>(null);
  const [undated, setUndated] = useState<CommMessage[]>([]);
  const [undatedError, setUndatedError] = useState<unknown>(null);
  const [undatedLoading, setUndatedLoading] = useState(false);
  const [focus, setFocus] = useState<number | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [asking, setAsking] = useState(false);
  const [from, setFrom] = useState("1");
  const [jobId, setJobId] = useState<number | null>(null);
  const token = useRef(0);
  const undatedToken = useRef(0);

  const loadUndated = useCallback(
    async (keep: CommMessage[]) => {
      undatedToken.current += 1;
      const mine = undatedToken.current;
      setUndatedLoading(true);
      try {
        const page = await post<CommMessagePage>(`${base}/messages`, {
          undated: true,
          position: keep.length + 1,
          limit: UNDATED_PAGE,
        });
        if (undatedToken.current !== mine) return;
        setUndated([...keep, ...page.items]);
        setUndatedError(null);
      } catch (err) {
        if (undatedToken.current === mine) setUndatedError(err);
      } finally {
        if (undatedToken.current === mine) setUndatedLoading(false);
      }
    },
    [base],
  );

  const loadFrom = useCallback(
    async (position: number, keep: CommMessage[] = []) => {
      token.current += 1;
      const mine = token.current;
      try {
        const page = await post<CommMessagePage>(`${base}/messages`, { position, limit: PAGE });
        if (token.current !== mine) return;
        setItems([...keep, ...page.items]);
        setNext(page.next_position);
        setError(null);
      } catch (err) {
        if (token.current === mine) setError(err);
      }
    },
    [base],
  );
  useEffect(() => {
    setItems([]);
    setUndated([]);
    setFocus(null);
    void loadFrom(1);
    void loadUndated([]);
  }, [base, loadFrom, loadUndated]);

  const jump = (position: number) => {
    setFocus(position);
    if (!items.some((m) => m.position === position)) void loadFrom(Math.max(1, position - 3));
  };

  // A summary is a job: wait for it, then show what was recorded.
  useInterval(
    () => {
      void get<{ jobs: Job[] }>(`/api/cases/${caseUuid}/jobs`).then(({ jobs }) => {
        const job = jobs.find((j) => j.id === jobId);
        if (!job || job.status === "queued" || job.status === "running") return;
        setJobId(null);
        void thread.reload();
        if (job.status === "failed") notify(job.error, "error");
      });
    },
    1000,
    jobId !== null,
  );

  const data = thread.data;
  if (thread.error) {
    return (
      <div className="ent-detail">
        <ErrorNote error={thread.error} />
      </div>
    );
  }
  if (!data || data.id !== threadId) return <Empty title="Loading conversation…" />;

  const first = items[0]?.position ?? 1;
  const position = Number(from);
  const positionValid = Number.isInteger(position) && position >= 1 && position <= data.dated;
  const lastSummarised = data.summaries.find((s) => s.status === "completed" && !s.unusable)?.last_position ?? 0;
  const summarise = async () => {
    try {
      const started = await post<{ job_id: number }>(`${base}/summarise`, { from_position: position });
      setAsking(false);
      setJobId(started.job_id);
    } catch (err) {
      notifyError(err);
    }
  };
  const review = async (runId: number, status: ReviewStatus, note: string) => {
    try {
      await post(`/api/cases/${caseUuid}/ai-runs/${runId}/review`, { status, note });
      await thread.reload();
    } catch (err) {
      notifyError(err);
    }
  };

  return (
    <>
      <div className="pane-head">
        <h2>Conversation</h2>
        <span className="spacer" />
        <button
          className="btn small"
          disabled={readOnly || jobId !== null || data.dated === 0 || data.withdrawn}
          title={
            data.withdrawn
              ? "The dataset of this conversation is withdrawn: nothing of it is given to a model"
              : "Ask the configured local model to summarise a stretch of this conversation"
          }
          onClick={() => {
            setFrom(String(lastSummarised && lastSummarised < data.dated ? lastSummarised + 1 : 1));
            setAsking(true);
          }}
        >
          {jobId !== null ? "Asking the model…" : "Summarise with the model…"}
        </button>
      </div>
      <div className="pane-body ent-detail">
        <div className="row wrap">
          <strong className="ent-title">{data.label}</strong>
          {data.basis === "thread_field" ? (
            <span className="badge evidence" title="The source gives these messages the same thread identifier">
              Thread identifier
            </span>
          ) : (
            <span className="badge warn" title="The source gives no thread identifier; grouped because the participants are the same">
              Grouped by participants
            </span>
          )}
          <span className="muted">{data.dataset}</span>
        </div>
        <Note kind={data.undated || data.zone_unknown || data.basis === "participants" ? "warn" : "info"}>
          <span data-testid="thread-statement">{data.statement}</span>
        </Note>
        {data.stale ? (
          <Note kind="warn">The profile of this dataset has changed since these conversations were built. Rebuild them.</Note>
        ) : null}
        <div className="com-people">
          {data.participants.map((p) => (
            <span className="badge plain" key={p.name} title={`${p.sent} sent, ${p.received} received in this conversation`}>
              {p.name} · {formatCount(p.sent)}↑ {formatCount(p.received)}↓
            </span>
          ))}
          {data.participants_total > data.participants.length ? (
            <span className="muted">
              The {formatCount(data.participants.length)} of {formatCount(data.participants_total)} participants with the
              most messages.
            </span>
          ) : null}
        </div>

        {data.summaries.length ? (
          <div className="com-summaries">
            <h3>Summaries written by a model ({formatCount(data.summaries_total)})</h3>
            {data.summaries_total > data.summaries.length ? (
              <div className="muted">
                The newest {formatCount(data.summaries.length)} of {formatCount(data.summaries_total)} are shown. All are in
                the audit log.
              </div>
            ) : null}
            {data.summaries.map((summary) => (
              <Summary
                key={summary.run_id}
                summary={summary}
                readOnly={readOnly}
                onJump={jump}
                onOpenRun={onOpenRun}
                onReview={(status, note) => review(summary.run_id, status, note)}
              />
            ))}
          </div>
        ) : null}

        <h3>
          Messages in order of time ({formatCount(data.dated)})
        </h3>
        <ErrorNote error={error} />
        {first > 1 ? (
          <button className="btn small" onClick={() => void loadFrom(Math.max(1, first - PAGE))}>
            Show from message {Math.max(1, first - PAGE)}
          </button>
        ) : null}
        <ol className="com-messages" aria-label="Messages in order of time">
          {items.map((message) => (
            <Message key={message.artifact_id} message={message} focused={focus === message.position} onOpenRecord={onOpenRecord} />
          ))}
        </ol>
        {next !== null && next <= data.dated ? (
          <button className="btn small" onClick={() => void loadFrom(next, items)}>
            Show the next messages (from {next} of {formatCount(data.dated)})
          </button>
        ) : null}

        {data.undated ? (
          <>
            <h3>Without a usable time ({formatCount(data.undated)})</h3>
            <div className="muted">
              In the order of the source. Where these belong in the conversation is not known, and they are not given to
              the model for a summary.
            </div>
            {undated.length < data.undated ? (
              <div className="muted" role="status">
                {formatCount(undated.length)} of {formatCount(data.undated)} shown.
              </div>
            ) : null}
            <ErrorNote error={undatedError} />
            <ol className="com-messages" aria-label="Messages without a usable time">
              {undated.map((message) => (
                <Message key={message.artifact_id} message={message} focused={false} undated onOpenRecord={onOpenRecord} />
              ))}
            </ol>
            {undated.length < data.undated ? (
              <button className="btn small" disabled={undatedLoading} onClick={() => void loadUndated(undated)}>
                Show the next messages without a usable time (from {formatCount(undated.length + 1)} of{" "}
                {formatCount(data.undated)})
              </button>
            ) : null}
          </>
        ) : null}
      </div>
      {asking ? (
        <Modal
          title="Summarise with the model"
          onClose={() => setAsking(false)}
          footer={
            <>
              <button className="btn" onClick={() => setAsking(false)}>
                Cancel
              </button>
              <button className="btn primary" disabled={!positionValid} onClick={() => void summarise()}>
                Ask the model
              </button>
            </>
          }
        >
          <div className="stack">
            <p>
              The configured local model is given the messages of this conversation in order of time, starting at the
              position below, as many as fit its context window (at most 200). The request and the reply are recorded
              as an AI run. What comes back is a draft: it says which messages it rests on, and you review it.
            </p>
            <label htmlFor="com-from">Start at message (1 to {formatCount(data.dated)})</label>
            <input id="com-from" type="number" min={1} max={data.dated} value={from} onChange={(e) => setFrom(e.target.value)} />
            {data.undated ? (
              <div className="muted">{formatCount(data.undated)} message(s) without a usable time are not given to the model.</div>
            ) : null}
          </div>
        </Modal>
      ) : null}
    </>
  );
}
