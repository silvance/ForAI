import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { ApiError, get, post } from "../api/client";
import { streamChat } from "../api/sse";
import type {
  ChatRequest,
  Conversation,
  Facets,
  ReviewStatus,
  RunDetail,
  RunEvent,
  RunListItem,
  TsStatus,
} from "../api/types";
import { AnnotationEditor } from "../components/Annotations";
import { AnswerView, Legend, ReviewLabel } from "../components/AnswerView";
import { Empty, ErrorNote, Note, StatusBadge, TsBadge } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { ReviewControls } from "../components/ReviewControls";
import { ScopeFilters } from "../components/ScopeFilters";
import { SourceViewer } from "../components/SourceViewer";
import { findingDraftFromRun, type Draft } from "../lib/annotations";
import { formatCount, formatUtc, formatUtcSeconds, shortHash } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { buildHash } from "../lib/router";
import { buildScope, describeScope, emptyFilters, type FilterState } from "../lib/scope";
import { useApp } from "../state/app";

interface LiveRun {
  question: string;
  run: RunEvent | null;
  text: string;
  thinking: string;
  error: string | null;
  stopping: boolean;
}

/** An answer that was shown and could not be stored: it stays here until it is put away. */
interface UnrecordedAnswer {
  question: string;
  text: string;
  error: string;
}

/** A source as shown in the right pane, from either a stored run or the live stream. */
interface SourceView {
  label: string;
  artifactId: number;
  ref: string;
  artifactType: string;
  title: string | null;
  tsUtc: string | null;
  tsStatus: TsStatus;
  flags: string[];
  passage: string;
  charStart: number;
  charEnd: number;
  passageSha256?: string;
  pinned: boolean;
}

function sourcesOfRun(run: RunDetail): SourceView[] {
  return run.sources.map((s) => ({
    label: s.label,
    artifactId: s.artifact_id,
    ref: s.ref,
    artifactType: s.artifact_type,
    title: s.title,
    tsUtc: s.ts_utc,
    tsStatus: s.ts_status,
    flags: s.injection_flags ?? [],
    passage: s.passage_text,
    charStart: s.char_start,
    charEnd: s.char_end,
    passageSha256: s.passage_sha256,
    pinned: Boolean(s.scores && "pinned" in s.scores),
  }));
}

function sourcesOfLive(run: RunEvent): SourceView[] {
  return run.sources.map((s) => ({
    label: s.label,
    artifactId: s.artifact.id,
    ref: s.artifact.ref,
    artifactType: s.artifact.artifact_type,
    title: s.artifact.title,
    tsUtc: s.artifact.ts_utc,
    tsStatus: s.artifact.ts_status,
    flags: s.injection_flags ?? [],
    passage: s.passage_text,
    charStart: s.char_start,
    charEnd: s.char_end,
    pinned: Boolean(s.scores && "pinned" in s.scores),
  }));
}

/**
 * Warnings for a stored run. The server sends them with the live stream but does not
 * store them with the run, so for runs from earlier sessions the ones that follow
 * directly from stored fields are rebuilt here.
 */
export function runWarnings(run: RunDetail, fromStream?: string[]): string[] {
  if (fromStream) return fromStream;
  if (Array.isArray(run.warnings)) return run.warnings;
  const out: string[] = [];
  const dropped = Number(run.retrieval?.passages_dropped_for_context ?? 0);
  if (dropped > 0) {
    out.push(`${dropped} retrieved passage(s) did not fit in the context window and were not given to the model.`);
  }
  const flagged = run.sources.filter((s) => (s.injection_flags ?? []).length > 0).map((s) => s.label);
  if (flagged.length > 0) {
    out.push(
      `Passage(s) ${flagged.join(", ")} contain text that looks like instructions aimed at an AI system. ` +
        "The model was told to treat it as data; check the answer with care.",
    );
  }
  if (run.response_stats?.done_reason === "length") out.push("The answer was cut off at the maximum output length.");
  const unsupported = run.validation?.summary?.unsupported ?? 0;
  if (run.status === "completed" && unsupported > 0) {
    out.push(`${unsupported} statement(s) have no valid source reference.`);
  }
  return out;
}

function RunCard({
  run,
  selected,
  selectedLabel,
  readOnly,
  streamWarnings,
  onSelect,
  onCite,
  onReview,
  onDraftFinding,
}: {
  run: RunDetail;
  selected: boolean;
  selectedLabel: string | null;
  readOnly: boolean;
  streamWarnings?: string[];
  onSelect: () => void;
  onCite: (label: string) => void;
  onReview: (status: ReviewStatus, note: string) => Promise<void>;
  onDraftFinding: () => void;
}) {
  const summary = run.validation?.summary;
  const warnings = runWarnings(run, streamWarnings);
  return (
    <article className={`run${selected ? " selected" : ""}`} aria-label={`AI run ${run.id}`} onClick={onSelect}>
      <div className="run-q">
        <Icon name="user" title="Examiner question" />
        <div>{run.question}</div>
      </div>
      <div className="run-meta">
        <ReviewLabel status={run.review.status} />
        {run.status !== "completed" ? <StatusBadge status={run.status} /> : null}
        {summary ? (
          <span className="muted">
            {summary.statements} statement{summary.statements === 1 ? "" : "s"}: {summary.supported} with valid
            references, {summary.unsupported} unsupported
            {summary.quotes_too_short_to_check
              ? `; ${summary.quotes_too_short_to_check} short quotation(s) not checked`
              : ""}
          </span>
        ) : null}
        <span className="spacer" />
        <span className="faint mono">{formatUtcSeconds(run.finished_at || run.started_at)}</span>
      </div>
      <div className="run-body">
        {run.retrieval?.coverage_statement ? (
          <Note kind="info">
            <strong>Retrieval coverage: </strong>
            {run.retrieval.coverage_statement}
          </Note>
        ) : null}
        {warnings.map((warning, index) => (
          <Note kind="warn" key={index}>
            {warning}
          </Note>
        ))}
        {run.thinking_text ? (
          <details>
            <summary>Model reasoning (not part of the answer, not validated)</summary>
            <div className="thinking">{run.thinking_text}</div>
          </details>
        ) : null}
        {run.error ? <Note kind="error">{run.error}</Note> : null}
        {run.response_text ? (
          <AnswerView validation={run.validation} selectedLabel={selected ? selectedLabel : null} onCite={onCite} />
        ) : (
          <span className="muted">
            {run.status === "cancelled" ? "Stopped before any answer text was produced." : "No answer text."}
          </span>
        )}
        {run.status === "cancelled" && run.response_text ? (
          <Note kind="warn">
            This answer is incomplete: generation was stopped{" "}
            {warnings.some((warning) => warning.startsWith("The workbench ended this answer")) ? "by the workbench." : "by the examiner."}
          </Note>
        ) : null}
        {run.validation?.method ? <div className="faint">{run.validation.method}</div> : null}
        <div className="provenance">
          model {run.model} · digest {shortHash(run.model_digest, 12)} · template {run.prompt_template} v
          {run.prompt_template_version} · run {run.run_uuid} · audit #{run.audit_seq}
        </div>
        <ReviewControls run={run} disabled={readOnly} onReview={onReview} />
        {run.response_text ? (
          <div className="row wrap">
            <button
              className="btn small"
              disabled={readOnly}
              onClick={(event) => {
                event.stopPropagation();
                onDraftFinding();
              }}
              title="Start a finding of your own that refers to this answer and the records it cited. It stays a draft until you confirm it."
            >
              <Icon name="note" /> Draft a finding from this answer
            </button>
          </div>
        ) : null}
      </div>
    </article>
  );
}

const RUNS_PAGE = 200;

interface RunPage {
  runs: RunListItem[];
  total: number;
}

interface ConversationPage {
  conversations: Conversation[];
  total: number;
}

export function AnalysisPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const app = useApp();
  const base = `/api/cases/${caseUuid}`;
  const facets = useLoad(() => get<Facets>(`${base}/facets`), [caseUuid]);
  const conversations = useLoad(() => get<ConversationPage>(`${base}/conversations`), [caseUuid]);
  // Conversations older than the first page, as far as they were asked for.
  const [older, setOlder] = useState<{ first: ConversationPage; items: Conversation[] } | null>(null);
  const [olderLoading, setOlderLoading] = useState(false);
  const olderAsked = useRef(false);
  const conversationList = conversations.data
    ? [...conversations.data.conversations, ...(older?.first === conversations.data ? older.items : [])]
    : [];

  const [filters, setFilters] = useState<FilterState>(emptyFilters);
  const [conversationId, setConversationId] = useState<number | null>(
    params.c ? Number(params.c) || null : null,
  );
  const [runs, setRuns] = useState<RunDetail[]>([]);
  const [runsError, setRunsError] = useState<unknown>(null);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsTotal, setRunsTotal] = useState(0);
  const [question, setQuestion] = useState("");
  const [retrieval, setRetrieval] = useState<"hybrid" | "fulltext" | "semantic">("hybrid");
  const [topK, setTopK] = useState("");
  const [live, setLive] = useState<LiveRun | null>(null);
  const [sendError, setSendError] = useState<unknown>(null);
  const [unrecorded, setUnrecorded] = useState<UnrecordedAnswer | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<number | "live" | null>(null);
  const [selectedLabel, setSelectedLabel] = useState<string | null>(null);
  const [streamWarnings, setStreamWarnings] = useState<Record<number, string[]>>({});
  const [findingDraft, setFindingDraft] = useState<Draft | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const runUuidRef = useRef<string | null>(null);
  const finalRef = useRef(false);
  const threadEnd = useRef<HTMLDivElement>(null);
  const loadToken = useRef(0);

  const loadRuns = useCallback(
    async (id: number | null) => {
      loadToken.current += 1;
      const mine = loadToken.current;
      if (id === null) {
        setRuns([]);
        setRunsTotal(0);
        setRunsError(null);
        return;
      }
      setRunsLoading(true);
      try {
        const list = await get<RunPage>(`${base}/ai-runs?conversation_id=${id}&limit=${RUNS_PAGE}`);
        const details = await Promise.all(list.runs.map((run) => get<RunDetail>(`${base}/ai-runs/${run.id}`)));
        if (loadToken.current !== mine) return;
        details.sort((a, b) => a.id - b.id);
        setRuns(details);
        setRunsTotal(list.total);
        setRunsError(null);
      } catch (err) {
        if (loadToken.current === mine) setRunsError(err);
      } finally {
        if (loadToken.current === mine) setRunsLoading(false);
      }
    },
    [base],
  );

  const loadOlderRuns = async () => {
    if (conversationId === null || !runs.length) return;
    const mine = loadToken.current;
    setRunsLoading(true);
    try {
      const list = await get<RunPage>(
        `${base}/ai-runs?conversation_id=${conversationId}&limit=${RUNS_PAGE}&before_id=${runs[0].id}`,
      );
      const details = await Promise.all(list.runs.map((run) => get<RunDetail>(`${base}/ai-runs/${run.id}`)));
      if (loadToken.current !== mine) return;
      details.sort((a, b) => a.id - b.id);
      setRuns((current) => [...details, ...current]);
      setRunsTotal(list.total);
    } catch (err) {
      if (loadToken.current === mine) app.notifyError(err);
    } finally {
      if (loadToken.current === mine) setRunsLoading(false);
    }
  };
  const loadOlderConversations = async () => {
    const first = conversations.data;
    const last = conversationList[conversationList.length - 1];
    // One request at a time: the same page put in twice counted as two more that are shown,
    // and the ones behind it were then neither shown nor offered.
    if (!first || !last || olderAsked.current) return;
    olderAsked.current = true;
    setOlderLoading(true);
    try {
      const page = await get<ConversationPage>(`${base}/conversations?before_id=${last.id}`);
      setOlder((current) => {
        const items = current?.first === first ? current.items : [];
        const shown = new Set([...first.conversations, ...items].map((conversation) => conversation.id));
        return { first, items: [...items, ...page.conversations.filter((conversation) => !shown.has(conversation.id))] };
      });
    } catch (err) {
      app.notifyError(err);
    } finally {
      olderAsked.current = false;
      setOlderLoading(false);
    }
  };

  useEffect(() => {
    void loadRuns(conversationId);
  }, [conversationId, loadRuns]);

  useEffect(() => {
    threadEnd.current?.scrollIntoView?.({ block: "end" });
    // To the newest one, not to where older ones were put in above.
  }, [runs[runs.length - 1]?.id, live?.text, live?.run]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const scope = useMemo(() => buildScope(filters), [filters]);
  const chatModel = app.status?.inference.chat_model ?? "";
  const streaming = live !== null;

  const send = async () => {
    const text = question.trim();
    if (!text || streaming) return;
    setSendError(null);
    const body: ChatRequest = {
      question: text,
      scope,
      conversation_id: conversationId,
      retrieval,
      top_k: topK ? Math.max(1, Math.min(50, Number(topK) || 0)) || null : null,
      pinned_artifact_ids: app.pinned,
    };
    const controller = new AbortController();
    abortRef.current = controller;
    runUuidRef.current = null;
    finalRef.current = false;
    let conversation = conversationId;
    let finalRunId: number | null = null;
    setUnrecorded(null);
    setLive({ question: text, run: null, text: "", thinking: "", error: null, stopping: false });
    setSelectedRunId("live");
    setSelectedLabel(null);
    try {
      await streamChat(
        caseUuid,
        body,
        {
          onRun: (event) => {
            runUuidRef.current = event.run_uuid;
            conversation = event.conversation_id;
            setLive((current) => (current ? { ...current, run: event } : current));
          },
          onToken: (content) => setLive((current) => (current ? { ...current, text: current.text + content } : current)),
          onThinking: (content) =>
            setLive((current) => (current ? { ...current, thinking: current.thinking + content } : current)),
          onError: (error) => setLive((current) => (current ? { ...current, error: error.message } : current)),
          onFinal: (event) => {
            finalRef.current = true;
            finalRunId = event.run_id;
            conversation = event.conversation_id;
            const id = event.run_id;
            if (id === null) setUnrecorded({ question: text, text: event.response_text, error: event.error });
            else setStreamWarnings((current) => ({ ...current, [id]: event.warnings ?? [] }));
          },
        },
        controller.signal,
      );
      setQuestion("");
    } catch (err) {
      const aborted = err instanceof DOMException && err.name === "AbortError";
      if (!aborted) setSendError(err);
      else setQuestion("");
    } finally {
      abortRef.current = null;
      runUuidRef.current = null;
      setLive(null);
      if (conversation !== null) {
        if (conversation !== conversationId) setConversationId(conversation);
        else await loadRuns(conversation);
        setSelectedRunId(finalRunId);
      } else {
        setSelectedRunId(null);
      }
      void conversations.reload();
      void app.refreshCase();
    }
  };

  const stop = async () => {
    const uuid = runUuidRef.current;
    setLive((current) => (current ? { ...current, stopping: true } : current));
    if (uuid) {
      try {
        await post(`${base}/chat/${uuid}/cancel`);
      } catch (err) {
        if (!(err instanceof ApiError && err.status === 404)) app.notifyError(err);
      }
      // Give the server a moment to record the cancelled run and send its final event.
      window.setTimeout(() => {
        if (!finalRef.current) abortRef.current?.abort();
      }, 4000);
    } else {
      abortRef.current?.abort();
    }
  };

  const review = async (run: RunDetail, status: ReviewStatus, note: string) => {
    try {
      await post(`${base}/ai-runs/${run.id}/review`, { status, note });
      const updated = await get<RunDetail>(`${base}/ai-runs/${run.id}`);
      setRuns((current) => current.map((item) => (item.id === run.id ? updated : item)));
    } catch (err) {
      app.notifyError(err);
    }
  };

  const onComposerKey = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  const selectedRun = typeof selectedRunId === "number" ? (runs.find((run) => run.id === selectedRunId) ?? null) : null;
  const shownSources: SourceView[] =
    selectedRunId === "live" && live?.run
      ? sourcesOfLive(live.run)
      : selectedRun
        ? sourcesOfRun(selectedRun)
        : [];
  const selectedSource = shownSources.find((source) => source.label === selectedLabel) ?? null;

  const leftPane = (
    <>
      <div className="pane-head">
        <h2>Conversations</h2>
        <span className="spacer" />
        <button
          className="btn small"
          disabled={streaming}
          onClick={() => {
            setConversationId(null);
            setSelectedRunId(null);
            setSelectedLabel(null);
          }}
        >
          <Icon name="plus" /> New
        </button>
      </div>
      <div className="pane-body">
        <div style={{ maxHeight: 220, overflow: "auto", borderBottom: "1px solid var(--border)" }}>
          {conversationList.length === 0 ? (
            <div className="faint" style={{ padding: 10 }}>
              No conversations yet.
            </div>
          ) : null}
          {conversationList.map((conversation) => (
            <button
              key={conversation.id}
              className="conv-item"
              aria-current={conversation.id === conversationId}
              disabled={streaming}
              onClick={() => {
                setConversationId(conversation.id);
                setSelectedRunId(null);
                setSelectedLabel(null);
              }}
            >
              <div className="truncate">{conversation.title || `Conversation ${conversation.id}`}</div>
              <div className="faint">
                {conversation.runs} run{conversation.runs === 1 ? "" : "s"} · {formatUtcSeconds(conversation.last_run_at ?? conversation.created_at)}
              </div>
            </button>
          ))}
          {conversations.data && conversationList.length < conversations.data.total ? (
            <div className="row wrap" style={{ padding: 10 }}>
              <span className="muted">
                {formatCount(conversationList.length)} of {formatCount(conversations.data.total)} conversations shown, the
                newest first.
              </span>
              <button className="btn small" disabled={olderLoading} onClick={() => void loadOlderConversations()}>
                Show older conversations
              </button>
            </div>
          ) : null}
        </div>

        <div className="filter-group">
          <h3>
            <Icon name="pin" /> Pinned records ({app.pinned.length})
            <span className="spacer" />
            {app.pinned.length > 0 ? (
              <button className="btn small" onClick={app.clearPins}>
                Clear
              </button>
            ) : null}
          </h3>
          {app.pinned.length === 0 ? (
            <span className="faint">
              Pin records from Search to have the model given them with every question until you unpin them.
            </span>
          ) : (
            <div className="row wrap">
              {app.pinned.map((id) => (
                <span key={id} className="badge plain evidence">
                  <a className="mono" href={buildHash("/search", { a: id })} style={{ color: "inherit" }}>
                    ART-{id}
                  </a>
                  <button
                    className="linklike"
                    style={{ color: "inherit", textDecoration: "none" }}
                    aria-label={`Unpin ART-${id}`}
                    onClick={() => app.togglePin(id)}
                  >
                    ×
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>

        <div className="pane-head" style={{ borderTop: 0 }}>
          <h2>Evidence scope for the next question</h2>
        </div>
        <ScopeFilters facets={facets.data} value={filters} onChange={setFilters} idPrefix="ai" />
      </div>
    </>
  );

  const threadPane = (
    <>
      <div className="pane-head">
        <h2>
          {conversationId === null
            ? "New conversation"
            : (conversationList.find((c) => c.id === conversationId)?.title ?? `Conversation ${conversationId}`)}
        </h2>
        <span className="spacer" />
        <details style={{ position: "relative" }}>
          <summary>Legend</summary>
          <div
            className="panel"
            style={{ position: "absolute", right: 0, top: 22, width: 430, padding: 10, zIndex: 5, boxShadow: "var(--shadow)" }}
          >
            <Legend />
          </div>
        </details>
      </div>
      <div className="pane-body">
        <div className="thread">
          <ErrorNote error={runsError} />
          {runs.length === 0 && !live && !runsLoading ? (
            <Empty title="Ask a question about the evidence in this case">
              <p>
                The model is given only passages retrieved from the scope you select, each with a source label.
                Every reference in its answer is checked against those passages, and statements without a valid
                source are marked as unsupported.
              </p>
              <p>AI answers are leads to verify, not findings. Nothing is confirmed until you review it.</p>
            </Empty>
          ) : null}
          {runsLoading && runs.length === 0 ? <span className="muted">Loading conversation…</span> : null}
          {runs.length > 0 && runs.length < runsTotal ? (
            <div className="row wrap">
              <span className="muted">
                The newest {formatCount(runs.length)} of the {formatCount(runsTotal)} questions of this conversation are
                shown.
              </span>
              <button className="btn small" disabled={runsLoading} onClick={() => void loadOlderRuns()}>
                Show earlier questions
              </button>
            </div>
          ) : null}
          {runs.map((run) => (
            <RunCard
              key={run.id}
              run={run}
              selected={selectedRunId === run.id}
              selectedLabel={selectedLabel}
              readOnly={app.readOnly}
              streamWarnings={streamWarnings[run.id]}
              onSelect={() => {
                if (selectedRunId !== run.id) {
                  setSelectedRunId(run.id);
                  setSelectedLabel(null);
                }
              }}
              onCite={(label) => {
                setSelectedRunId(run.id);
                setSelectedLabel(label);
              }}
              onReview={(status, note) => review(run, status, note)}
              onDraftFinding={() => setFindingDraft(findingDraftFromRun(run))}
            />
          ))}
          {live ? (
            <article className={`run${selectedRunId === "live" ? " selected" : ""}`} aria-label="AI run in progress" aria-busy="true">
              <div className="run-q">
                <Icon name="user" title="Examiner question" />
                <div>{live.question}</div>
              </div>
              <div className="run-meta">
                <ReviewLabel status="unreviewed" />
                <span className="badge">{live.stopping ? "stopping…" : live.run ? "generating…" : "retrieving evidence…"}</span>
                <span className="spacer" />
                <button className="btn small danger" disabled={live.stopping} onClick={() => void stop()}>
                  <Icon name="stop" /> Stop
                </button>
              </div>
              <div className="run-body">
                {live.run ? (
                  <Note kind="info">
                    <strong>Retrieval coverage: </strong>
                    {live.run.coverage_statement}
                  </Note>
                ) : null}
                {(live.run?.warnings ?? []).map((warning, index) => (
                  <Note kind="warn" key={index}>
                    {warning}
                  </Note>
                ))}
                {live.thinking ? (
                  <details>
                    <summary>Model reasoning (not part of the answer, not validated)</summary>
                    <div className="thinking">{live.thinking}</div>
                  </details>
                ) : null}
                {live.error ? <Note kind="error">{live.error}</Note> : null}
                <div className="answer" aria-live="off">
                  {live.text}
                  {live.text ? null : <span className="muted">Waiting for the model…</span>}
                </div>
                <div className="faint">
                  Streaming, not yet validated. References are checked when the answer is complete.
                </div>
              </div>
            </article>
          ) : null}
          {unrecorded ? (
            <article className="run" aria-label="Answer that was not recorded">
              <div className="run-q">
                <Icon name="user" title="Examiner question" />
                <div>{unrecorded.question}</div>
              </div>
              <div className="run-body">
                <Note kind="error">{unrecorded.error}</Note>
                <div className="answer">{unrecorded.text}</div>
                <button className="btn small" onClick={() => setUnrecorded(null)}>
                  Put away
                </button>
              </div>
            </article>
          ) : null}
          <div ref={threadEnd} />
        </div>
      </div>
      <div className="composer">
        <ErrorNote error={sendError} />
        {!chatModel ? (
          <Note kind="warn">
            No chat model is selected. <a href={buildHash("/settings")}>Choose one in Settings</a> to ask questions.
          </Note>
        ) : null}
        <label htmlFor="ai-question" className="sr-only">
          Question about the evidence
        </label>
        <textarea
          id="ai-question"
          rows={3}
          value={question}
          disabled={streaming || app.readOnly}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={onComposerKey}
          placeholder={
            app.readOnly
              ? "This case is archived (read-only)."
              : "Ask about the evidence in scope. Enter to send, Shift+Enter for a new line."
          }
        />
        <div className="row wrap">
          <label htmlFor="ai-retrieval" className="muted">
            Retrieval
          </label>
          <select id="ai-retrieval" value={retrieval} onChange={(e) => setRetrieval(e.target.value as typeof retrieval)}>
            <option value="hybrid">Hybrid</option>
            <option value="fulltext">Full-text only</option>
            <option value="semantic">Semantic only</option>
          </select>
          <label htmlFor="ai-topk" className="muted">
            Passages
          </label>
          <input
            id="ai-topk"
            type="number"
            min={1}
            max={50}
            value={topK}
            onChange={(e) => setTopK(e.target.value)}
            placeholder="default"
            style={{ width: 76 }}
          />
          <span className="faint truncate">
            {describeScope(filters)} · {app.pinned.length} pinned · model <span className="mono">{chatModel || "none"}</span>
          </span>
          <span className="spacer" />
          {streaming ? (
            <button className="btn danger" disabled={live?.stopping} onClick={() => void stop()}>
              <Icon name="stop" /> Stop
            </button>
          ) : (
            <button
              className="btn primary"
              disabled={!question.trim() || app.readOnly || !chatModel}
              onClick={() => void send()}
            >
              <Icon name="analysis" /> Ask
            </button>
          )}
        </div>
      </div>
    </>
  );

  const sourcesPane = (
    <>
      <div className="pane-head">
        <h2>Sources given to the model</h2>
        <span className="spacer" />
        <span className="badge evidence">
          <Icon name="doc" /> Evidence
        </span>
      </div>
      <div className="pane-body">
        {shownSources.length === 0 ? (
          <Empty title={selectedRunId === null ? "No run selected" : "No sources"}>
            {selectedRunId === null
              ? "Select an answer to see the records it was given."
              : "No passages were retrieved for this run."}
          </Empty>
        ) : (
          <div role="list" aria-label="Sources of the selected run">
            {shownSources.map((source) => (
              <button
                key={source.label}
                role="listitem"
                className="source-row"
                aria-pressed={selectedLabel === source.label}
                onClick={() => setSelectedLabel(source.label)}
              >
                <span className="cite" style={{ justifySelf: "start" }}>
                  {source.label}
                </span>
                <span className="row wrap" style={{ gap: 6 }}>
                  <span className="mono">{source.ref}</span>
                  <span className="muted">{source.artifactType}</span>
                  {source.tsUtc ? <span className="mono faint">{formatUtc(source.tsUtc)}</span> : null}
                  <TsBadge status={source.tsStatus} />
                  {source.pinned ? <span className="badge">pinned</span> : null}
                  {source.flags.length > 0 ? (
                    <span className="badge warn" title={source.flags.join(", ")}>
                      <Icon name="flag" /> instruction-like text
                    </span>
                  ) : null}
                </span>
                <span />
                <span className="truncate muted">{source.title || source.passage.slice(0, 120)}</span>
              </button>
            ))}
          </div>
        )}
        {selectedSource ? (
          <>
            <div className="section">
              <h3>
                <Icon name="doc" /> Exact passage given to the model as {selectedSource.label}
              </h3>
              <div className="passage">{selectedSource.passage}</div>
              <div className="faint mono" style={{ marginTop: 4 }}>
                {selectedSource.ref} · characters {selectedSource.charStart}–{selectedSource.charEnd}
                {selectedSource.passageSha256 ? ` · SHA-256 ${shortHash(selectedSource.passageSha256, 16)}` : ""}
              </div>
            </div>
            <SourceViewer caseUuid={caseUuid} artifactId={selectedSource.artifactId} />
          </>
        ) : shownSources.length > 0 ? (
          <div className="faint" style={{ padding: 10 }}>
            Select a source or a reference in the answer to see the passage and the full source record.
          </div>
        ) : null}
      </div>
    </>
  );

  const compact = window.innerWidth < 1500;
  return (
    <div className="page flush">
      <Panes
        storageKey="analysis"
        panes={[
          { id: "scope", label: "Scope and conversations", width: compact ? 240 : 272, min: 200, max: 480, content: leftPane },
          { id: "thread", label: "Conversation", content: threadPane },
          { id: "sources", label: "Sources", width: compact ? 360 : 440, min: 300, max: 900, content: sourcesPane },
        ]}
      />
      {findingDraft ? (
        <AnnotationEditor
          caseUuid={caseUuid}
          draft={findingDraft}
          onClose={() => setFindingDraft(null)}
          onSaved={(saved) => {
            setFindingDraft(null);
            app.notify(`Draft finding saved. It is under Notes (${saved.item.title}).`, "ok");
          }}
        />
      ) : null}
    </div>
  );
}
