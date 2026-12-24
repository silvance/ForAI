// The picture behind a picture record, and what a model wrote about it. The picture is
// read from the stored source and is shown only when the examiner asks for it: showing a
// picture means that the browser decodes a file from evidence. A model's description is
// marked as a model's, is plain text, and stays unreviewed until the examiner decides.

import { useEffect, useRef, useState } from "react";

import { get, post } from "../api/client";
import type { Job, PictureRecord, ReviewStatus } from "../api/types";
import { formatBytes, formatCount, formatUtcSeconds, shortHash } from "../lib/format";
import { useInterval, useLoad } from "../lib/hooks";
import { useApp } from "../state/app";
import { CopyButton, ErrorNote, Note } from "./common";
import { Icon } from "./Icon";
import { ReviewControls } from "./ReviewControls";

export const NOT_A_TRANSCRIPTION =
  "A model's description is not a transcription. Compare it with the picture - figures and names above all.";

export function PictureView({
  caseUuid,
  artifactId,
  refreshKey = 0,
  onChanged,
  onOpenRun,
}: {
  caseUuid: string;
  artifactId: number;
  refreshKey?: number;
  onChanged?: () => void;
  onOpenRun?: (runId: number) => void;
}) {
  const base = `/api/cases/${caseUuid}`;
  const { readOnly, notifyError } = useApp();
  const record = useLoad(() => get<PictureRecord>(`${base}/pictures/${artifactId}`), [caseUuid, artifactId, refreshKey]);
  const [shown, setShown] = useState(false);
  const [failed, setFailed] = useState(false);
  const [jobId, setJobId] = useState<number | null>(null);
  const [jobNote, setJobNote] = useState<{ kind: "error" | "info"; text: string } | null>(null);
  const [older, setOlder] = useState(false);
  // A job is asked for one record and its answer arrives later: by then the section may
  // show another record, and that record has no job. What comes back is taken only if
  // the record it was asked for is still the one shown.
  const key = `${caseUuid}/${artifactId}`;
  const shownKey = useRef(key);
  shownKey.current = key;
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    setShown(false);
    setFailed(false);
    setJobId(null);
    setJobNote(null);
    setOlder(false);
  }, [caseUuid, artifactId]);

  // The job that asks the model about this one picture.
  useInterval(
    () => {
      const askedFor = key;
      void get<{ jobs: Job[] }>(`${base}/jobs`)
        .then(({ jobs }) => {
          const job = jobs.find((j) => j.id === jobId);
          if (!mounted.current || shownKey.current !== askedFor) return;
          if (!job || job.status === "queued" || job.status === "running") return;
          setJobId(null);
          if (job.status !== "complete") setJobNote({ kind: "error", text: job.error || `The job ended as ${job.status}.` });
          else setJobNote({ kind: "info", text: job.message });
          void record.reload();
          onChanged?.();
        })
        .catch(() => undefined);
    },
    1000,
    jobId !== null,
  );

  const data = record.data;
  if (record.error) return <ErrorNote error={record.error} />;
  if (!data || data.artifact_id !== artifactId) return <span className="muted">Loading…</span>;

  const ask = async () => {
    setJobNote(null);
    const askedFor = key;
    try {
      const started = await post<{ job_id: number }>(`${base}/pictures/describe`, { artifact_id: artifactId });
      if (mounted.current && shownKey.current === askedFor) setJobId(started.job_id);
    } catch (err) {
      notifyError(err);
    }
  };
  const review = async (runId: number, status: ReviewStatus, note: string) => {
    try {
      await post(`${base}/ai-runs/${runId}/review`, { status, note });
      await record.reload();
      onChanged?.();
    } catch (err) {
      notifyError(err);
    }
  };

  const usable = data.descriptions.filter((d) => d.usable);
  const latest = usable[0] ?? null;
  const rest = data.descriptions.filter((d) => d !== latest);
  const size = data.width !== null && data.height !== null ? `${formatCount(data.width)} × ${formatCount(data.height)}` : "size not read";

  return (
    <div className="stack picture-view" data-testid="picture-view">
      <div className="muted">
        {data.format.toUpperCase()} · {size} · {formatBytes(data.bytes)}
        {data.frames > 1 ? ` · ${formatCount(data.frames)} frames` : ""} · SHA-256{" "}
        <span className="mono">{shortHash(data.sha256)}</span> <CopyButton text={data.sha256} label="Copy SHA-256" />
      </div>
      {data.not_shown ? (
        <Note kind="info">Not shown here: {data.not_shown}. The record below holds what the file says about itself.</Note>
      ) : shown ? (
        <div className="picture-frame">
          {failed ? (
            <Note kind="warn">The browser could not show this picture. The file may be damaged or cut short.</Note>
          ) : (
            <img src={`${base}/pictures/${artifactId}/file`} alt={`Picture of record ART-${artifactId}`} onError={() => setFailed(true)} />
          )}
          <div className="row">
            <button className="btn small" onClick={() => setShown(false)}>
              Hide picture
            </button>
            <span className="faint">Read from the stored source and compared with the record's SHA-256 before it was shown.</span>
          </div>
        </div>
      ) : (
        <div className="row wrap">
          <button className="btn small" onClick={() => setShown(true)}>
            <Icon name="play" /> Show picture
          </button>
          <span className="faint">Not shown until you ask: the browser decodes the file to show it.</span>
        </div>
      )}

      <h4>What a model wrote about this picture</h4>
      {latest ? (
        <div className="stack picture-description">
          <div className="row wrap">
            <span className="badge ai">
              <Icon name="robot" /> Written by a model
            </span>
            <span className="muted">
              <span className="mono">{latest.model}</span> · {formatUtcSeconds(latest.finished_at)} UTC
            </span>
            {onOpenRun ? (
              <button className="linklike" onClick={() => onOpenRun(latest.run_id)}>
                run #{latest.run_id}
              </button>
            ) : (
              <span className="muted">run #{latest.run_id}</span>
            )}
          </div>
          <div className="trn-text">{latest.text}</div>
          {latest.warnings.map((warning) => (
            <div className="trn-warn" key={warning}>
              {warning}
            </div>
          ))}
          <ReviewControls run={{ id: latest.run_id, review: latest.review }} disabled={readOnly} onReview={(status, note) => review(latest.run_id, status, note)} />
        </div>
      ) : (
        <span className="muted">No model has described this picture.</span>
      )}
      {rest.length > 0 ? (
        <div>
          <button className="linklike" onClick={() => setOlder((v) => !v)} aria-expanded={older}>
            {older ? "Hide" : "Show"} the {formatCount(rest.length)} other time(s) a model was asked
          </button>
          {older ? (
            <ul className="picture-older">
              {rest.map((d) => (
                <li key={d.run_id}>
                  <span className="muted">
                    run #{d.run_id} · <span className="mono">{d.model}</span> · {formatUtcSeconds(d.finished_at)} UTC ·{" "}
                    {d.usable ? `review: ${d.review.status}` : d.status === "completed" ? `nothing usable: ${d.unusable}` : `failed: ${d.error}`}
                  </span>
                  {d.usable ? <div className="trn-text trn-old">{d.text}</div> : null}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {jobNote ? <Note kind={jobNote.kind}>{jobNote.text}</Note> : null}
      {data.not_given ? (
        <span className="muted">Not given to a model: {data.not_given}.</span>
      ) : (
        <div className="row wrap">
          <button className="btn small" disabled={readOnly || jobId !== null} onClick={() => void ask()}>
            <Icon name="robot" /> {jobId !== null ? "The model is looking at it…" : latest ? "Ask the model again" : "Ask the model to describe it"}
          </button>
          <span className="faint">
            The model for pictures is given this picture and nothing else of the case. {NOT_A_TRANSCRIPTION}
          </span>
        </div>
      )}
    </div>
  );
}
