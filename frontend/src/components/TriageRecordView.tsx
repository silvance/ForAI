// One record under one triage criterion: what a model said about it (marked as such),
// the examiner's own decision with its history, and the record itself.

import { useEffect, useState } from "react";

import { get, put } from "../api/client";
import type { TriageDecision, TriageItem, TriagePriority, TriageRecord } from "../api/types";
import { formatUtcSeconds } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { useApp } from "../state/app";
import { Empty, ErrorNote, Note } from "./common";
import { Icon } from "./Icon";
import { SourceViewer } from "./SourceViewer";

export const PRIORITY_LABEL: Record<TriagePriority, string> = {
  high: "High",
  medium: "Medium",
  low: "Low",
  not_assessed: "Not assessed",
};

export const DECISION_LABEL: Record<TriageDecision, string> = {
  relevant: "Relevant",
  follow_up: "Needs follow-up",
  not_relevant: "Not relevant",
  undecided: "No decision",
};

const CHOICES: { decision: TriageDecision; label: string; icon: string }[] = [
  { decision: "relevant", label: "Relevant", icon: "check" },
  { decision: "follow_up", label: "Needs follow-up", icon: "flag" },
  { decision: "not_relevant", label: "Not relevant", icon: "x" },
];

export function PriorityBadge({ item }: { item: Pick<TriageItem, "priority"> }) {
  if (item.priority === "not_assessed") {
    return (
      <span className="badge plain" title="No model has rated this record under the current wording. That is not a rating.">
        Not assessed
      </span>
    );
  }
  return (
    <span className={`badge ai tri-${item.priority}`} title="Suggested by a model. A suggestion for the order of reading, nothing more.">
      <Icon name="robot" /> {PRIORITY_LABEL[item.priority]}
    </span>
  );
}

export function DecisionBadge({ decision }: { decision: TriageDecision }) {
  if (decision === "undecided") return <span className="faint">—</span>;
  return (
    <span className={`badge ${decision === "relevant" ? "confirmed" : decision === "follow_up" ? "warn" : "plain"}`} title="Your decision">
      <Icon name="user" /> {DECISION_LABEL[decision]}
    </span>
  );
}

export function TriageRecordView({
  caseUuid,
  criterionUuid,
  artifactId,
  refreshKey,
  onChanged,
  onOpenRun,
  onOpenArtifact,
}: {
  caseUuid: string;
  criterionUuid: string;
  artifactId: number;
  refreshKey: number;
  onChanged: () => void;
  onOpenRun: (id: number) => void;
  onOpenArtifact: (id: number) => void;
}) {
  const { readOnly } = useApp();
  const base = `/api/cases/${caseUuid}/triage/criteria/${criterionUuid}/records/${artifactId}`;
  const loaded = useLoad(() => get<TriageRecord>(base), [base, refreshKey]);
  const [note, setNote] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setNote("");
    setError(null);
  }, [base]);

  const data = loaded.data;
  if (loaded.error) {
    return (
      <div className="ent-detail">
        <ErrorNote error={loaded.error} />
      </div>
    );
  }
  if (!data || data.item.artifact_id !== artifactId) return <Empty title="Loading record…" />;
  const item = data.item;
  const removed = data.criterion.status !== "active";

  const decide = async (decision: TriageDecision) => {
    setBusy(true);
    setError(null);
    try {
      await put(`${base}/decision`, { expected_version: item.decision_version, decision, note: note.trim() });
      setNote("");
      await loaded.reload();
      onChanged();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <div className="pane-head">
        <h2>ART-{artifactId}</h2>
        <span className="muted">under “{data.criterion.name}”</span>
      </div>
      <div className="pane-body ent-detail">
        {item.flagged ? (
          <Note kind="warn">
            This record contains text that reads like an instruction to an AI system
            {item.flagged_in_header ? " in its header line (its type, its time or the name of its dataset)" : ""}. It is listed first whatever a
            model says about it: a rating of such a record cannot be relied on. Read it yourself.
          </Note>
        ) : null}

        <section className="tri-box tri-model" aria-label="Rating by a model">
          <div className="row wrap">
            <strong>Rating by a model</strong>
            <PriorityBadge item={item} />
            <span className="spacer" />
            {item.ai_run_id ? (
              <button className="linklike" onClick={() => onOpenRun(item.ai_run_id as number)}>
                AI run #{item.ai_run_id}
              </button>
            ) : null}
          </div>
          {item.priority === "not_assessed" ? (
            <div className="muted">
              No model has rated this record under the current wording of the criterion. That is not a rating: nothing
              is known about it from triage.
            </div>
          ) : (
            <>
              <div className="tri-reason">{item.reason || <span className="faint">The model gave no reason.</span>}</div>
              {item.quote_status === "found" ? (
                <div>
                  <span className="muted">Words it points to (they stand in the record): </span>
                  <q className="tri-quote">{item.quote}</q>
                </div>
              ) : null}
              {item.quote_status === "not_found" ? (
                <Note kind="warn">
                  The model quoted words that do not stand in this record. They are not shown; the run record has the
                  reply as received.
                </Note>
              ) : null}
              {item.in_part ? <div className="muted">Rated from the beginning of the record only: it is longer than what the model was given.</div> : null}
              {item.priority === "low" ? (
                <div className="faint">“Low” means the model found nothing. It does not say that the record is irrelevant.</div>
              ) : null}
            </>
          )}
          {data.earlier_ratings.length ? (
            <div className="muted">
              Under an earlier wording:{" "}
              {data.earlier_ratings
                .map((e) => `${PRIORITY_LABEL[e.priority].toLowerCase()} (version ${e.criteria_version ?? "?"}, run #${e.ai_run_id})`)
                .join("; ")}
              . Not used for the order.
            </div>
          ) : null}
        </section>

        <section className="tri-box" aria-label="Your decision">
          <div className="row wrap">
            <strong>Your decision</strong>
            <DecisionBadge decision={item.decision} />
            {item.decision !== "undecided" ? (
              <span className="muted">
                {item.decision_by} · {formatUtcSeconds(item.decision_at)}
                {item.decision_criteria_version !== data.criterion.version
                  ? ` · made under version ${item.decision_criteria_version} of the criterion`
                  : ""}
              </span>
            ) : null}
          </div>
          {item.decision_note ? <div className="tri-reason">{item.decision_note}</div> : null}
          <ErrorNote error={error} />
          <div className="row wrap" role="group" aria-label={`Decision on ART-${artifactId}`}>
            <label className="sr-only" htmlFor="tri-note">
              Note on the decision
            </label>
            <input
              id="tri-note"
              type="text"
              placeholder="Note (kept with the decision)"
              value={note}
              maxLength={20000}
              disabled={readOnly || removed}
              onChange={(e) => setNote(e.target.value)}
              style={{ flex: 1, minWidth: 160 }}
            />
            {CHOICES.map((choice) => (
              <button
                key={choice.decision}
                className="btn small"
                disabled={readOnly || removed || busy || (item.decision === choice.decision && !note.trim())}
                onClick={() => void decide(choice.decision)}
              >
                <Icon name={choice.icon} /> {choice.label}
              </button>
            ))}
            {item.decision !== "undecided" ? (
              <button className="btn small" disabled={readOnly || removed || busy} onClick={() => void decide("undecided")}>
                Withdraw
              </button>
            ) : null}
          </div>
          <div className="faint">
            A decision is yours and needs no rating. It removes the record from nothing: it stays in the queue, in
            search and on the timeline.
          </div>
          {data.decisions.length > 1 ? (
            <ul className="ent-history" aria-label="Earlier decisions">
              {data.decisions.map((version) => (
                <li key={version.version}>
                  <span>v{version.version}</span>
                  <span>
                    {DECISION_LABEL[version.decision]}
                    {version.note ? ` — ${version.note}` : ""}
                  </span>
                  <span className="muted">
                    {version.created_by_name} · {formatUtcSeconds(version.created_at)}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
        </section>

        <SourceViewer caseUuid={caseUuid} artifactId={artifactId} onOpenArtifact={onOpenArtifact} />
      </div>
    </>
  );
}
