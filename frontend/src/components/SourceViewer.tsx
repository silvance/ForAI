// Source record viewer: the original record exactly as imported, next to the values the
// workbench derived from it, with provenance. Everything is rendered as plain text.

import { get } from "../api/client";
import type { ArtifactDetail } from "../api/types";
import { describeTsStatus, formatBytes, formatCount, formatUtc } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { useApp } from "../state/app";
import { RecordNotes, useRecordAnnotations } from "./Annotations";
import { NearInTime } from "./Correlation";
import { CopyButton, Empty, ErrorNote, Note, TsBadge } from "./common";
import { Icon } from "./Icon";
import { PictureView } from "./PictureView";

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  return JSON.stringify(value, null, 2);
}

export function originalEntries(original: unknown): [string, string][] {
  if (original && typeof original === "object" && !Array.isArray(original)) {
    return Object.entries(original as Record<string, unknown>).map(([k, v]) => [k, displayValue(v)]);
  }
  return [["(value)", displayValue(original)]];
}

export function SourceViewer({
  caseUuid,
  artifactId,
  onOpenArtifact,
  withoutTranslations = false,
  pictureRefresh = 0,
  onPictureChanged,
}: {
  caseUuid: string;
  artifactId: number | null;
  onOpenArtifact?: (id: number) => void;
  withoutTranslations?: boolean;
  /** Changes when a job has written descriptions; a picture record then loads them again. */
  pictureRefresh?: number;
  onPictureChanged?: () => void;
}) {
  const { pinned, togglePin, readOnly } = useApp();
  const annotations = useRecordAnnotations(caseUuid, artifactId);
  const { data, error, loading } = useLoad<ArtifactDetail>(
    artifactId === null ? null : () => get<ArtifactDetail>(`/api/cases/${caseUuid}/artifacts/${artifactId}`),
    [caseUuid, artifactId],
  );

  if (artifactId === null) {
    return <Empty title="No record selected">Select a row to see the original source record.</Empty>;
  }
  if (error) {
    return (
      <div style={{ padding: 10 }}>
        <ErrorNote error={error} />
      </div>
    );
  }
  if (!data || data.id !== artifactId) {
    return <Empty title={loading ? "Loading record…" : "No record"} />;
  }

  const isPinned = pinned.includes(data.id);
  const normalised: [string, string | null][] = [
    ["Artifact type", data.artifact_type],
    ["Title", data.title],
    ["Actor", data.actor],
    ["Recipients", data.recipients],
    ["Original ID", data.original_id],
    ["Original path", data.original_path],
  ];

  return (
    <div className="source-viewer" data-testid="source-viewer">
      <div className="section">
        <div className="row wrap">
          <strong className="mono" style={{ fontSize: 14 }}>
            {data.ref}
          </strong>
          <span className="badge evidence">
            <Icon name="doc" /> Evidence — source record
          </span>
          {data.duplicate_of ? (
            <span className="badge">
              <Icon name="dup" /> duplicate content
            </span>
          ) : null}
          {data.dataset.withdrawn ? <span className="badge warn">dataset withdrawn</span> : null}
          <span className="spacer" />
          <button
            className={`btn small${annotations.bookmark ? " active" : ""}`}
            aria-pressed={annotations.bookmark !== null}
            disabled={readOnly || annotations.busy}
            onClick={() => void annotations.toggleBookmark()}
            title="Bookmarks are listed under Notes and can be used as a search filter."
          >
            <Icon name="bookmark" /> {annotations.bookmark ? "Bookmarked" : "Bookmark"}
          </button>
          <button
            className={`btn small${isPinned ? " active" : ""}`}
            aria-pressed={isPinned}
            onClick={() => togglePin(data.id)}
            title="A pinned record is given to the model with every AI question until you unpin it."
          >
            <Icon name="pin" /> {isPinned ? "Pinned for AI question" : "Pin for AI question"}
          </button>
        </div>
        {data.injection_flags.length > 0 ? (
          <div style={{ marginTop: 8 }}>
            <Note kind="warn" role="alert">
              <strong>This record contains text that looks like instructions aimed at an AI system.</strong>{" "}
              It is shown here unchanged as evidence. The AI is told to treat it as data only; review any AI
              answer that relies on it with extra care.
              <div className="mono" style={{ marginTop: 4 }}>
                Matched patterns: {data.injection_flags.join(", ")}
              </div>
            </Note>
          </div>
        ) : null}
      </div>

      <RecordNotes caseUuid={caseUuid} artifactId={data.id} state={annotations} />

      <div className="section">
        <h3>Timestamps</h3>
        {data.timestamps.length === 0 ? (
          <span className="muted">This record has no timestamp field. None was invented.</span>
        ) : (
          data.timestamps.map((ts, index) => (
            <div className="ts-block" key={index}>
              <div className="row wrap">
                <strong>{ts.source_field}</strong>
                {ts.role === "primary" ? <span className="faint">primary</span> : null}
                <span className="spacer" />
                <TsBadge status={ts.status} />
              </div>
              <div className="ts-grid">
                <span className="muted">Original value</span>
                <span className="mono" style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
                  {ts.original}
                </span>
                <span className="muted">Normalised (UTC)</span>
                <span className="mono">
                  {ts.utc ? formatUtc(ts.utc) : <span className="muted">not normalised</span>}
                </span>
              </div>
              <div className="muted" style={{ fontSize: 12 }}>
                {describeTsStatus(ts.status, ts.tz)}
                {ts.precision ? ` · precision: ${ts.precision}` : ""}
              </div>
            </div>
          ))
        )}
      </div>

      <div className="section">
        <h3>
          <Icon name="doc" /> Original record (as imported)
        </h3>
        <div className="kv" aria-label="Original record fields">
          {originalEntries(data.original).flatMap(([key, value]) => [
            <div className="k" key={`k-${key}`}>
              {key}
            </div>,
            <div className="v orig" key={`v-${key}`}>
              {value === "" ? <span className="faint">(empty)</span> : value}
            </div>,
          ])}
        </div>
        <details style={{ marginTop: 6 }}>
          <summary>Stored text of the record, character for character</summary>
          <p className="hint">
            The table above is a reading aid. This is the record as stored: number spellings, repeated keys and
            escaped characters are exactly as they were in the source.{" "}
            <CopyButton text={data.original_json} label="Copy stored record text" />
          </p>
          <pre className="json" aria-label="Stored record text">
            {data.original_json}
          </pre>
        </details>
        <details style={{ marginTop: 6 }}>
          <summary>Text of the record as it is searched</summary>
          <p className="hint">
            The fields the importer read from the record above, under the importer&apos;s names, without those left out
            at the import: this is what a search looks at. Derived from the stored record, which stays the original.
          </p>
          <pre className="json" aria-label="Searched text of the record">
            {data.search_text}
          </pre>
        </details>
      </div>

      <div className="section">
        <h3>Normalised values (derived by the workbench)</h3>
        <div className="kv">
          {normalised.flatMap(([key, value]) => [
            <div className="k" key={`k-${key}`}>
              {key}
            </div>,
            <div className="v" key={`v-${key}`}>
              {value ? value : <span className="faint">not mapped</span>}
            </div>,
          ])}
        </div>
      </div>

      {data.parse_warnings.length > 0 ? (
        <div className="section">
          <h3>
            <Icon name="warn" /> Parse warnings
          </h3>
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {data.parse_warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="section">
        <h3>Provenance</h3>
        <div className="kv">
          <div className="k">Dataset</div>
          <div className="v">
            {data.dataset.name} <span className="faint">(#{data.dataset.id})</span>
          </div>
          <div className="k">Importer</div>
          <div className="v mono">
            {data.dataset.importer} {data.dataset.importer_version}
          </div>
          <div className="k">Source tool (declared by examiner, not verified)</div>
          <div className="v">
            {data.dataset.source_tool ? (
              `${data.dataset.source_tool} ${data.dataset.source_tool_version}`.trim()
            ) : (
              <span className="faint">not declared</span>
            )}
          </div>
          <div className="k">Source file</div>
          <div className="v">
            {data.source_file.original_filename}{" "}
            <span className="faint">
              ({formatBytes(data.source_file.size_bytes)}, {data.source_file.detected_format || "unknown format"})
            </span>
          </div>
          <div className="k">Source file SHA-256</div>
          <div className="v mono">
            {data.source_file.sha256} <CopyButton text={data.source_file.sha256} label="Copy SHA-256" />
          </div>
          <div className="k">Location in source</div>
          <div className="v mono">{data.source_locator}</div>
          <div className="k">Evidence item</div>
          <div className="v">
            {data.evidence_item ? (
              <>
                <span className="mono">{data.evidence_item.evidence_number}</span> {data.evidence_item.description}
              </>
            ) : (
              <span className="faint">not linked</span>
            )}
          </div>
          <div className="k">Record SHA-256</div>
          <div className="v mono">{data.record_sha256}</div>
        </div>
      </div>

      {data.dataset.importer === "image_files" && data.source_locator !== "archive" ? (
        <div className="section">
          <h3>Picture</h3>
          <PictureView caseUuid={caseUuid} artifactId={data.id} refreshKey={pictureRefresh} onChanged={onPictureChanged} />
        </div>
      ) : null}

      {withoutTranslations ? null : (
        <div className="section">
          <h3>Translations</h3>
          {(data.translations ?? []).length === 0 ? (
            <span className="muted">No field of this record has a translation. </span>
          ) : (
            <ul className="src-translations">
              {(data.translations ?? []).map((t) => (
                <li key={`${t.field}:${t.target_language}`}>
                  <button
                    className="linklike"
                    onClick={() => navigate("/translation", { d: data.dataset.id, f: t.field, t: t.target_language, r: data.id })}
                  >
                    field “{t.field}” into {t.target_language}
                  </button>{" "}
                  <span className="muted">
                    {t.status === "withdrawn" ? "withdrawn" : t.origin === "model" ? "by a model, not reviewed" : "an examiner's version"} ·
                    version {t.version}
                  </span>
                </li>
              ))}
            </ul>
          )}
          <button className="linklike" onClick={() => navigate("/translation", { d: data.dataset.id, r: data.id })}>
            Translate a field of this record…
          </button>
        </div>
      )}

      <NearInTime caseUuid={caseUuid} artifactId={data.id} onOpenArtifact={onOpenArtifact} />

      {data.same_content.length > 0 ? (
        <div className="section">
          <h3>
            <Icon name="dup" /> Records with identical content
          </h3>
          <p className="muted">
            Identical content does not establish that the records share an origin or author. All copies are kept.
          </p>
          <div className="row wrap">
            {data.same_content_total > data.same_content.length ? (
              <span className="muted">
                The first {data.same_content.length} of {formatCount(data.same_content_total)}:
              </span>
            ) : null}
            {data.same_content.map((id) =>
              onOpenArtifact ? (
                <button key={id} className="linklike mono" onClick={() => onOpenArtifact(id)}>
                  ART-{id}
                </button>
              ) : (
                <span key={id} className="mono">
                  ART-{id}
                </span>
              ),
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}
