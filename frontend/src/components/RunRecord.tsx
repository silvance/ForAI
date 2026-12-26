// The record of one batch run of a model (names in records, and tasks built like it):
// what was asked, of which records, what came back and what the checks dropped.

import { get } from "../api/client";
import type { RunDetail } from "../api/types";
import { formatUtcSeconds, shortHash } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { ErrorNote, Modal, Note } from "./common";

interface BatchValidation {
  dropped?: Record<string, number>;
  not_assessed?: string[];
  unusable?: string;
}

const DROPPED_LABEL: Record<string, string> = {
  unknown_label: "under a label that was never issued",
  repeated_label: "under a label used a second time",
  not_in_record: "not found in the record's text",
  not_a_name: "not a name (too short, too long, no letters, or with control characters)",
  unknown_kind: "of a kind that does not exist",
  unknown_priority: "with a priority that is not one of the three",
  over_limit: "beyond the number kept",
  empty: "empty",
  no_letter: "without a letter or a digit, for a text that holds one",
  too_long: "longer than is kept",
  prompt_echo: "that repeated the workbench's own header or line marks instead of translating",
};

export function RunRecord({ caseUuid, runId, onClose }: { caseUuid: string; runId: number; onClose: () => void }) {
  const run = useLoad(() => get<RunDetail>(`/api/cases/${caseUuid}/ai-runs/${runId}`), [caseUuid, runId]);
  const data = run.data;
  const validation = (data?.validation ?? {}) as unknown as BatchValidation;
  const dropped = Object.entries(validation.dropped ?? {}).filter(([, count]) => count > 0);
  return (
    <Modal title={`AI run #${runId}`} onClose={onClose} wide>
      <ErrorNote error={run.error} />
      {data ? (
        <div className="stack">
          <div className="kv">
            <div className="k">Task</div>
            <div className="v">
              {data.prompt_template} (template version {data.prompt_template_version})
            </div>
            <div className="k">Asked</div>
            <div className="v">{data.question}</div>
            <div className="k">Model</div>
            <div className="v mono">
              {data.model} · {shortHash(data.model_digest) || "no digest reported"}
            </div>
            <div className="k">Run</div>
            <div className="v">
              {data.status} · started {formatUtcSeconds(data.started_at)} UTC by {data.examiner_name} · audit entry{" "}
              {data.audit_seq}
            </div>
            <div className="k">Records given</div>
            <div className="v">
              {data.sources.map((s) => `${s.label} = ${s.ref}`).join(", ") || "none"}
              {data.retrieval.coverage_statement ? <div className="muted">{data.retrieval.coverage_statement}</div> : null}
            </div>
          </div>
          {data.error ? <Note kind="error">{data.error}</Note> : null}
          {(data.warnings ?? []).map((warning) => (
            <Note kind="warn" key={warning}>
              {warning}
            </Note>
          ))}
          {dropped.length ? (
            <Note kind="info">
              Dropped by the checks:{" "}
              {dropped.map(([key, count]) => `${count} ${DROPPED_LABEL[key] ?? key}`).join("; ")}.
            </Note>
          ) : null}
          <div>
            <h3>The model's reply, as received</h3>
            <pre className="run-raw">{data.response_text || "(empty)"}</pre>
          </div>
          <span className="faint">
            The complete prompt is in the audit log entry. Record hash {shortHash(data.record_sha256)}.
          </span>
        </div>
      ) : run.loading ? (
        <span className="muted">Loading…</span>
      ) : null}
    </Modal>
  );
}
