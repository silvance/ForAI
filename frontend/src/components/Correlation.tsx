// Correlation across evidence items or datasets: identifiers that stand in more than one,
// and values of other items near one record's in time. Both lists are the server's; this
// file shows them with the server's own statement of what was compared and left out.
// Nothing here says that two things belong together.

import { useEffect, useRef, useState } from "react";

import { post } from "../api/client";
import type { Across, NearInTimeResult, Scope, SharedIdentifier, SharedIdentifiers as SharedList } from "../api/types";
import { formatCount, formatUtcSeconds } from "../lib/format";
import { Empty, ErrorNote, Note } from "./common";

const PAGE = 100;

/** "+2 min 5 s", "-1 h 3 min": how far a value lies from the one it is compared with. */
export function formatDistance(seconds: number): string {
  const sign = seconds < 0 ? "−" : "+";
  let rest = Math.round(Math.abs(seconds));
  if (rest === 0) return "same second";
  const parts: string[] = [];
  for (const [size, name] of [
    [3600, "h"],
    [60, "min"],
    [1, "s"],
  ] as const) {
    const count = Math.floor(rest / size);
    if (count) parts.push(`${count} ${name}`);
    rest -= count * size;
  }
  return `${sign}${parts.join(" ")}`;
}

function AcrossSelect({ id, value, onChange }: { id: string; value: Across; onChange: (value: Across) => void }) {
  return (
    <>
      <label className="sr-only" htmlFor={id}>
        Compare across
      </label>
      <select id={id} value={value} onChange={(e) => onChange(e.target.value as Across)}>
        <option value="evidence_item">Across evidence items</option>
        <option value="dataset">Across datasets</option>
      </select>
    </>
  );
}

export function SharedIdentifiers({
  caseUuid,
  scope,
  kinds,
  text,
  source,
  selectedId,
  onOpen,
  onTotal,
}: {
  caseUuid: string;
  scope: Scope;
  kinds: string[];
  text: string;
  source: "any" | "pattern" | "model";
  selectedId: number | null;
  onOpen: (id: number) => void;
  onTotal?: (total: number) => void;
}) {
  const [across, setAcross] = useState<Across>("evidence_item");
  const [sort, setSort] = useState<"units" | "rarest" | "value">("units");
  const [minUnits, setMinUnits] = useState(2);
  const [list, setList] = useState<SharedList | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const token = useRef(0);
  const url = `/api/cases/${caseUuid}/correlation/identifiers`;
  const key = JSON.stringify([scope, kinds, text, source, across, sort, minUnits]);

  const load = async (offset: number) => {
    token.current += offset === 0 ? 1 : 0;
    const mine = token.current;
    setLoading(true);
    try {
      const data = await post<SharedList>(url, { scope, kinds, text, source, across, sort, min_units: minUnits, limit: PAGE, offset });
      if (token.current !== mine) return;
      setError(null);
      setList((current) => (offset && current ? { ...data, items: [...current.items, ...data.items] } : data));
      onTotal?.(data.total);
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  };
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    const timer = window.setTimeout(() => void loadRef.current(0), 250);
    return () => window.clearTimeout(timer);
  }, [url, key]);

  const noun = across === "evidence_item" ? "evidence items" : "datasets";
  const possible = Math.max(2, list?.units.length ?? 2);
  return (
    <>
      <div className="row ent-chosen" role="group" aria-label="What to compare">
        <AcrossSelect id="shared-across" value={across} onChange={setAcross} />
        <label htmlFor="shared-min">In at least</label>
        <select id="shared-min" value={Math.min(minUnits, possible)} onChange={(e) => setMinUnits(Number(e.target.value))}>
          {Array.from({ length: possible - 1 }, (_, index) => index + 2).map((n) => (
            <option key={n} value={n}>
              {n} {noun}
            </option>
          ))}
        </select>
        <label className="sr-only" htmlFor="shared-sort">
          Order
        </label>
        <select id="shared-sort" value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
          <option value="units">In most {noun} first</option>
          <option value="rarest">In fewest records first</option>
          <option value="value">By identifier</option>
        </select>
      </div>
      {list ? (
        <div className="ent-coverage">
          <Note kind={list.records_left_out > 0 || list.coverage.records_not_examined > 0 ? "warn" : "info"}>
            <div data-testid="shared-statement">{list.statement}</div>
            <div className="ent-names">{list.coverage.statement}</div>
          </Note>
        </div>
      ) : null}
      <ErrorNote error={error} />
      <div className="table-scroll">
        <table className="ent-table" aria-label={`Identifiers in more than one of the ${noun}`}>
          <thead>
            <tr>
              <th>Kind</th>
              <th>Identifier</th>
              <th className="num" title={`In how many of the ${noun} that have records in scope`}>
                In
              </th>
              <th className="num">Records</th>
              <th>Where, with records</th>
              <th>Your groups</th>
            </tr>
          </thead>
          <tbody>
            {(list?.items ?? []).map((row: SharedIdentifier) => (
              <tr key={row.id} className={row.id === selectedId ? "selected" : undefined}>
                <td className="muted">
                  {row.kind_label.replace(" (suggested)", "")}
                  {row.source !== "pattern" ? (
                    <>
                      {" "}
                      <span className="badge ai" title="Suggested by a model and found in the record text. A suggestion, not an observation by the workbench.">
                        Model-suggested
                      </span>
                    </>
                  ) : null}
                </td>
                <td className="mono">
                  <button className="linklike" onClick={() => onOpen(row.id)}>
                    {row.value}
                  </button>
                </td>
                <td className="num nowrap">
                  {row.units} of {list?.units.length ?? row.units}
                  {row.in_every_unit ? (
                    <>
                      {" "}
                      <span className="badge" title="It stands in every one of them: an identifier this common says little about any two">
                        all
                      </span>
                    </>
                  ) : null}
                </td>
                <td className="num nowrap">
                  {formatCount(row.records)}
                  {row.duplicates ? (
                    <>
                      {" "}
                      <span className="badge plain" title="Flagged as duplicates of another record counted here: the stored content is identical, so it may be one record imported more than once">
                        {formatCount(row.duplicates)} {row.duplicates === 1 ? "copy" : "copies"}
                      </span>
                    </>
                  ) : null}
                </td>
                <td>
                  {row.found_in.map((unit) => (
                    <span key={unit.id} className="shared-unit" title={unit.first_utc ? `${formatUtcSeconds(unit.first_utc)} to ${formatUtcSeconds(unit.last_utc)}` : "no record with a placed time"}>
                      {unit.name} <span className="muted">({formatCount(unit.records)})</span>
                    </span>
                  ))}
                </td>
                <td>{row.groups.length ? row.groups.map((g) => g.name).join(", ") : <span className="faint">—</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {list && list.items.length === 0 && !loading ? (
          <Empty title={`No identifier${list.filters.length ? " that passes the filters" : ""} stands in ${minUnits} or more of the ${noun}`}>
            That is a statement about what the patterns and filters found, not about the records: see the note above.
          </Empty>
        ) : null}
        {list && list.next_offset !== null ? (
          <div className="row ent-chosen">
            <button className="btn small" disabled={loading} onClick={() => void load(list.next_offset ?? 0)}>
              Show more ({formatCount(list.items.length)} of {formatCount(list.total)})
            </button>
          </div>
        ) : null}
      </div>
    </>
  );
}

const DISTANCES: [number, string][] = [
  [60, "1 minute"],
  [300, "5 minutes"],
  [3600, "1 hour"],
  [86400, "1 day"],
];

/** Asked for, not loaded with every record: it is a question, and it costs a query. */
export function NearInTime({
  caseUuid,
  artifactId,
  onOpenArtifact,
}: {
  caseUuid: string;
  artifactId: number;
  onOpenArtifact?: (id: number) => void;
}) {
  const [across, setAcross] = useState<Across>("evidence_item");
  const [seconds, setSeconds] = useState(300);
  const [field, setField] = useState("");
  const [result, setResult] = useState<NearInTimeResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const token = useRef(0);

  useEffect(() => {
    token.current += 1;
    setResult(null);
    setError(null);
    setField("");
  }, [caseUuid, artifactId]);

  const look = async (next: { across?: Across; seconds?: number; field?: string } = {}) => {
    const body = { artifact_id: artifactId, across: next.across ?? across, window_seconds: next.seconds ?? seconds, source_field: next.field ?? field };
    token.current += 1;
    const mine = token.current;
    setLoading(true);
    try {
      const data = await post<NearInTimeResult>(`/api/cases/${caseUuid}/correlation/near`, body);
      if (token.current !== mine) return;
      setResult(data);
      setError(null);
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  };
  const change = (next: { across?: Across; seconds?: number; field?: string }) => {
    if (next.across) setAcross(next.across);
    if (next.seconds) setSeconds(next.seconds);
    if (next.field !== undefined) setField(next.field);
    if (result) void look(next);
  };
  const placed = (result?.values ?? []).filter((value) => value.utc);

  return (
    <div className="section" role="region" aria-label="Near in time in other items">
      <h3>Near in time in other items</h3>
      <div className="row wrap near-controls">
        <label className="sr-only" htmlFor="near-distance">
          Distance
        </label>
        <select id="near-distance" value={seconds} onChange={(e) => change({ seconds: Number(e.target.value) })}>
          {DISTANCES.map(([value, label]) => (
            <option key={value} value={value}>
              Within {label}
            </option>
          ))}
        </select>
        <AcrossSelect id="near-across" value={across} onChange={(value) => change({ across: value })} />
        {placed.length > 1 ? (
          <>
            <label className="sr-only" htmlFor="near-field">
              Which value of this record
            </label>
            <select id="near-field" value={field || result?.anchor?.source_field || ""} onChange={(e) => change({ field: e.target.value })}>
              {placed.map((value) => (
                <option key={value.source_field} value={value.source_field}>
                  {value.source_field}
                </option>
              ))}
            </select>
          </>
        ) : null}
        <button className="btn small" disabled={loading} onClick={() => void look()}>
          {loading ? "Looking…" : result ? "Look again" : "Look"}
        </button>
      </div>
      <ErrorNote error={error} />
      {result ? (
        <>
          <Note kind={result.items.length ? "info" : "warn"}>
            <span data-testid="near-statement">{result.statement}</span>
          </Note>
          {result.items.length ? (
            <ul className="near-list">
              {result.items.map((item) => (
                <li key={`${item.id}:${item.event.source_field}`}>
                  <div className="row wrap">
                    <strong className="nowrap">{formatDistance(item.event.seconds_from_anchor)}</strong>
                    <span className="badge">{item.unit.name}</span>
                    {item.copy_of_record ? (
                      <span className="badge plain" title="The stored content is identical: the two may be one record imported twice">
                        Copy of this record
                      </span>
                    ) : item.duplicate_of ? (
                      <span className="badge plain">Duplicate of ART-{item.duplicate_of}</span>
                    ) : null}
                    {onOpenArtifact ? (
                      <button className="linklike mono" onClick={() => onOpenArtifact(item.id)}>
                        ART-{item.id}
                      </button>
                    ) : (
                      <span className="mono">ART-{item.id}</span>
                    )}
                    <span className="muted">
                      {item.artifact_type} · {item.event.source_field} · {formatUtcSeconds(item.event.utc)}
                    </span>
                  </div>
                  {item.event.uncertainty ? <div className="near-uncertain">{item.event.uncertainty}</div> : null}
                  <div className="muted near-preview" dir="auto">
                    {item.preview}
                  </div>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : (
        <span className="muted">Timestamp values in records of other evidence items close to this record's. Asked for, not shown by default.</span>
      )}
    </div>
  );
}
