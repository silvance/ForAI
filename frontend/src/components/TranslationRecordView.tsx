// One field of one record beside its translation into one language. The original is the
// evidence and is always shown; a translation by a model is marked as one and stays a
// draft until the examiner writes or confirms a version of their own.

import { useEffect, useState } from "react";

import { get, post, put } from "../api/client";
import type { TranslationChecks, TranslationRecord, TranslationState, TranslationVersion } from "../api/types";
import { formatCount, formatUtcSeconds } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { useApp } from "../state/app";
import { Empty, ErrorNote, Note } from "./common";
import { Icon } from "./Icon";
import { SourceViewer } from "./SourceViewer";

export const STATE_LABEL: Record<TranslationState, string> = {
  none: "Not translated",
  model: "By a model, not reviewed",
  examiner: "Examiner's version",
  withdrawn: "Withdrawn",
};

export function StateBadge({ state }: { state: TranslationState }) {
  if (state === "none") return <span className="muted">not translated</span>;
  const kind = state === "model" ? "ai" : state === "examiner" ? "confirmed" : "plain";
  return (
    <span className={`badge ${kind}`}>
      {state === "model" ? <Icon name="robot" /> : null} {STATE_LABEL[state]}
    </span>
  );
}

export function checkNotes(checks: TranslationChecks): string[] {
  const notes: string[] = [];
  if (checks.in_part) notes.push("It covers only the beginning of the original: the text is longer than what the model was given.");
  if (checks.numbers_differ) {
    const parts = [];
    if (checks.numbers_missing.length) parts.push(`in the original only: ${checks.numbers_missing.join(", ")}`);
    if (checks.numbers_added.length) parts.push(`in the translation only: ${checks.numbers_added.join(", ")}`);
    notes.push(`The digits differ (${parts.join("; ")}). A number may be written out in words on one side - or it may be wrong.`);
  }
  if (checks.unchanged) notes.push("It is identical to the original.");
  return notes;
}

function origin(version: TranslationVersion): string {
  if (version.status === "withdrawn") return "withdrawn";
  return version.origin === "model" ? `model ${version.model || "(unknown)"}` : "examiner";
}

export function TranslationRecordView({
  caseUuid,
  artifactId,
  datasetId,
  field,
  target,
  refreshKey,
  jobActive,
  onChanged,
  onOpenRun,
  onOpenArtifact,
}: {
  caseUuid: string;
  artifactId: number;
  datasetId: number;
  field: string;
  target: string;
  refreshKey: number;
  jobActive: boolean;
  onChanged: () => void;
  onOpenRun: (id: number) => void;
  onOpenArtifact: (id: number) => void;
}) {
  const { readOnly, notify, notifyError } = useApp();
  const base = `/api/cases/${caseUuid}/translation`;
  const url = `${base}/records/${artifactId}?field=${encodeURIComponent(field)}&target_language=${encodeURIComponent(target)}`;
  const loaded = useLoad(() => get<TranslationRecord>(url), [url, refreshKey]);
  const [text, setText] = useState("");
  const [language, setLanguage] = useState("");
  const [note, setNote] = useState("");
  const [wholeText, setWholeText] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const current = loaded.data?.current ?? null;
  const currentKey = current ? `${current.id}` : "none";
  useEffect(() => {
    setText(current && current.status === "active" ? current.text : "");
    // Only what an examiner stated: a model's guess at the language is shown as a guess
    // above, and is not put into the examiner's own statement for them.
    setLanguage(current && current.origin === "examiner" ? current.source_language : "");
    setNote("");
    setWholeText(false);
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, currentKey]);

  const data = loaded.data;
  if (loaded.error) {
    return (
      <>
        <div className="pane-head">
          <h2>ART-{artifactId}</h2>
        </div>
        <div className="pane-body ent-detail">
          <ErrorNote error={loaded.error} />
          <SourceViewer caseUuid={caseUuid} artifactId={artifactId} onOpenArtifact={onOpenArtifact} />
        </div>
      </>
    );
  }
  if (!data || data.artifact_id !== artifactId || data.source === undefined) return <Empty title="Loading record…" />;
  const version = current?.version ?? 0;
  const inPart = !!current && current.status === "active" && current.checks.in_part;
  const detection = data.detection;

  const save = async (body: Record<string, unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await put(`${base}/records/${artifactId}`, { field, target_language: target, expected_version: version, ...body });
      await loaded.reload();
      onChanged();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  const askModel = async () => {
    try {
      const started = await post<{ warnings: string[] }>(`${base}/translate`, {
        dataset_id: datasetId,
        field,
        target_language: target,
        artifact_id: artifactId,
      });
      for (const warning of started.warnings) notify(warning, "info");
      onChanged();
    } catch (err) {
      notifyError(err);
    }
  };
  const unchangedModelText = current?.origin === "model" && current.status === "active" && text.trim() === current.text;

  return (
    <>
      <div className="pane-head">
        <h2>ART-{artifactId}</h2>
        <span className="muted">
          field “{field}” into {target}
        </span>
      </div>
      <div className="pane-body ent-detail">
        {data.injection_flags.length ? (
          <Note kind="warn">
            This record contains text that reads like an instruction to an AI system. A model may have followed it
            instead of translating it: read a translation of this record against the original with extra care.
          </Note>
        ) : null}

        <section className="tri-box" aria-label="Original text">
          <div className="row wrap">
            <strong>Original</strong>
            <span className="badge evidence">
              <Icon name="doc" /> Evidence — as stored
            </span>
            <span className="spacer" />
            <span className="muted">{formatCount(data.source_chars ?? 0)} characters</span>
          </div>
          <div className="trn-text" dir="auto" data-testid="translation-original">
            {data.source}
          </div>
          {detection ? (
            <div className="muted">
              Letters by writing system:{" "}
              {detection.scripts.length ? detection.scripts.map((s) => `${s.script} ${formatCount(s.letters)}`).join(", ") : "none"}
              . Language by writing system: {detection.language || "not determined"} ({detection.language_basis}).
            </div>
          ) : null}
        </section>

        <section className={`tri-box${current?.origin === "model" && current.status === "active" ? " tri-model" : ""}`} aria-label="Translation of this record">
          <div className="row wrap">
            <strong>Translation into {target}</strong>
            <StateBadge state={!current ? "none" : current.status === "withdrawn" ? "withdrawn" : current.origin} />
            <span className="spacer" />
            {current?.ai_run_id ? (
              <button className="linklike" onClick={() => onOpenRun(current.ai_run_id as number)}>
                AI run #{current.ai_run_id}
              </button>
            ) : null}
          </div>
          {current ? (
            <>
              <div className={`trn-text${current.status === "withdrawn" ? " trn-withdrawn" : ""}`} dir="auto" data-testid="translation-current">
                {current.text}
              </div>
              <div className="muted">
                Version {current.version} · {origin(current)} · {current.created_by_name} · {formatUtcSeconds(current.created_at)}
                {current.origin === "model" && current.source_language ? ` · language guessed by the model: ${current.source_language}` : ""}
                {current.origin === "examiner" && current.source_language ? ` · language stated by the examiner: ${current.source_language}` : ""}
                {current.note ? ` · ${current.note}` : ""}
              </div>
              {current.status === "active" && current.origin === "model" ? (
                <div className="faint">
                  Produced by a language model and not checked by a person. It may be wrong, incomplete or invented.
                </div>
              ) : null}
              {current.status === "active"
                ? checkNotes(current.checks).map((line) => (
                    <Note kind="warn" key={line}>
                      {line}
                    </Note>
                  ))
                : null}
            </>
          ) : (
            <div className="muted">There is no translation of this field into {target}.</div>
          )}
          <div className="row wrap">
            <button
              className="btn small"
              disabled={readOnly || jobActive}
              title="Ask the configured local model to translate this one text. A new version is added; nothing is replaced."
              onClick={() => void askModel()}
            >
              <Icon name="robot" /> {current ? "Ask the model again" : "Ask the model"}
            </button>
            {jobActive ? <span className="muted">A translation job is running.</span> : null}
          </div>
        </section>

        <section className="tri-box" aria-label="Your version">
          <strong>Your version</strong>
          <label className="sr-only" htmlFor="trn-text">
            Translation into {target}
          </label>
          <textarea id="trn-text" rows={6} dir="auto" value={text} maxLength={60000} disabled={readOnly} onChange={(e) => setText(e.target.value)} />
          <div className="row wrap">
            <label className="sr-only" htmlFor="trn-language">
              Language of the original
            </label>
            <input
              id="trn-language"
              type="text"
              placeholder="Language of the original, if you know it"
              value={language}
              maxLength={60}
              disabled={readOnly}
              onChange={(e) => setLanguage(e.target.value)}
              style={{ flex: 1, minWidth: 150 }}
            />
            <label className="sr-only" htmlFor="trn-note">
              Note
            </label>
            <input
              id="trn-note"
              type="text"
              placeholder="Note or reason (kept with the version)"
              value={note}
              maxLength={2000}
              disabled={readOnly}
              onChange={(e) => setNote(e.target.value)}
              style={{ flex: 2, minWidth: 180 }}
            />
          </div>
          {inPart ? (
            <label className="row">
              <input type="checkbox" checked={wholeText} disabled={readOnly} onChange={(e) => setWholeText(e.target.checked)} />
              <span>
                My version covers the whole original. The current version covers only its beginning; unless this is ticked, yours is recorded as covering the same part.
              </span>
            </label>
          ) : null}
          <ErrorNote error={error} />
          <div className="row wrap">
            <button
              className="btn small primary"
              disabled={readOnly || busy || !text.trim()}
              onClick={() => void save({ text, source_language: language, note, covers_whole_text: inPart && wholeText })}
            >
              {unchangedModelText ? "Confirm the model's text as my version" : "Save as my version"}
            </button>
            {current && current.status === "active" ? (
              <button
                className="btn small"
                disabled={readOnly || busy || !note.trim()}
                title="Needs a reason in the note field. The versions stay on record."
                onClick={() => void save({ status: "withdrawn", note })}
              >
                Withdraw the translation
              </button>
            ) : null}
          </div>
          <div className="faint">
            Saving adds a version under your name; earlier versions and the model's text stay on record. Confirming a
            model's text unchanged says that you have read it against the original.
          </div>
          {data.history && data.history.length > 1 ? (
            <ul className="ent-history trn-history" aria-label="All versions">
              {data.history.map((item) => (
                <li key={item.version}>
                  <span>v{item.version}</span>
                  <span dir="auto" className="trn-old">
                    {item.text}
                  </span>
                  <span className="muted">
                    {origin(item)} · {item.created_by_name} · {formatUtcSeconds(item.created_at)}
                    {item.note ? ` · ${item.note}` : ""}{" "}
                    {item.ai_run_id ? (
                      <button className="linklike" onClick={() => onOpenRun(item.ai_run_id as number)}>
                        run #{item.ai_run_id}
                      </button>
                    ) : null}
                  </span>
                </li>
              ))}
            </ul>
          ) : null}
        </section>

        <SourceViewer caseUuid={caseUuid} artifactId={artifactId} onOpenArtifact={onOpenArtifact} withoutTranslations />
      </div>
    </>
  );
}
