// The timeline: every timestamp value of every record in scope, in order of placed time.
// Values that could not be placed are never given a position; they have their own list.

import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

import { get, post } from "../api/client";
import type { Facets, Scope, TimelineBucket, TimelineItem, TimelineSummary, UnplacedItem } from "../api/types";
import { FlagCell } from "../components/ArtifactCells";
import { Empty, ErrorNote, Note } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { ScopeFilters } from "../components/ScopeFilters";
import { SourceViewer } from "../components/SourceViewer";
import { VirtualTable, type Column } from "../components/VirtualTable";
import { formatCount, formatUtc } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { buildScope, emptyFilters, type FilterState } from "../lib/scope";
import { WINDOWS, boundToText, certaintyLabel, isCertain, parsePeriodBound, shiftUtc } from "../lib/timeline";

const PAGE = 200;
const STATUSES: { value: "explicit_offset" | "assumed_tz" | "unknown_tz"; label: string }[] = [
  { value: "explicit_offset", label: "Offset stated in the source" },
  { value: "assumed_tz", label: "Zone chosen at import" },
  { value: "unknown_tz", label: "No zone (placed as UTC)" },
];

// Short forms for the table; the server's full reason is the cell's title.
const UNPLACED_LABEL: Record<string, string> = {
  unparsed: "not recognised as a timestamp",
  ambiguous: "can be read in more than one way",
  absent: "no timestamp value in the record",
};

type Tab = "placed" | "unplaced";

function eventKey(item: TimelineItem): string {
  return `${item.id}|${item.event.source_field}`;
}

function Histogram({
  histogram,
  onPick,
}: {
  histogram: NonNullable<TimelineSummary["histogram"]>;
  onPick: (bucket: TimelineBucket) => void;
}) {
  const { buckets, unit } = histogram;
  const max = Math.max(1, ...buckets.map((b) => b.count));
  const filled = buckets.map((b, i) => (b.count > 0 ? i : -1)).filter((i) => i >= 0);
  const [focus, setFocus] = useState(filled[0] ?? 0);
  const current = filled.includes(focus) ? focus : (filled[0] ?? 0);
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const move = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const at = filled.indexOf(current);
    const next = filled[Math.max(0, Math.min(filled.length - 1, at + (event.key === "ArrowRight" ? 1 : -1)))];
    if (next === undefined) return;
    event.preventDefault();
    setFocus(next);
    refs.current[next]?.focus();
  };
  return (
    <div className="tl-hist-wrap">
      <div className="row muted tl-hist-caption">
        <span>
          Values per {unit} (UTC), {buckets[0].key} to {buckets[buckets.length - 1].key}
          {histogram.sparse ? ` — only ${unit}s that hold a value are drawn` : ""}. Select a bar to show that {unit}.
        </span>
      </div>
      <div
        className={`tl-hist${histogram.sparse ? " sparse" : ""}`}
        role="group"
        aria-label={`Timestamp values per ${unit}`}
        onKeyDown={move}
      >
        {buckets.map((bucket, index) => (
          <button
            key={bucket.key}
            ref={(el) => {
              refs.current[index] = el;
            }}
            type="button"
            className="tl-bar"
            disabled={bucket.count === 0}
            tabIndex={index === current ? 0 : -1}
            title={`${bucket.key}: ${formatCount(bucket.count)} value(s)`}
            aria-label={`${bucket.key}: ${bucket.count} value(s)`}
            onClick={() => onPick(bucket)}
          >
            <span style={{ height: bucket.count === 0 ? 0 : `${Math.max(6, (bucket.count / max) * 100)}%` }} />
          </button>
        ))}
      </div>
    </div>
  );
}

export function TimelinePage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const facets = useLoad(() => get<Facets>(`${base}/facets`), [caseUuid]);
  const [filters, setFilters] = useState<FilterState>(emptyFilters);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [fields, setFields] = useState<string[]>([]);
  const [primaryOnly, setPrimaryOnly] = useState(false);
  const [statuses, setStatuses] = useState<string[]>([]);
  const [includePossible, setIncludePossible] = useState(false);
  const [direction, setDirection] = useState<"asc" | "desc">("asc");
  const [tab, setTab] = useState<Tab>("placed");

  const [summary, setSummary] = useState<TimelineSummary | null>(null);
  const [rows, setRows] = useState<TimelineItem[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [unplaced, setUnplaced] = useState<UnplacedItem[]>([]);
  const [unplacedCursor, setUnplacedCursor] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const token = useRef(0);

  const selectedId = params.a ? Number(params.a) || null : null;
  const selectedField = params.f ?? null;
  const select = useCallback(
    (id: number | null, field?: string) => navigate("/timeline", { a: id ?? undefined, f: id === null ? undefined : field }),
    [],
  );

  const fromBound = from.trim() ? parsePeriodBound(from, false) : "";
  const toBound = to.trim() ? parsePeriodBound(to, true) : "";
  const periodInvalid = fromBound === null || toBound === null;
  const hasPeriod = Boolean(fromBound || toBound);

  // One request body for the three calls, so that the list, the counts and the statement
  // can never describe different selections.
  const query = useMemo(() => {
    const scope: Scope = { ...buildScope({ ...filters, dateFrom: "", dateTo: "", includeUndated: false }) };
    if (fromBound) scope.date_from = fromBound;
    if (toBound) scope.date_to = toBound;
    return { scope, source_fields: fields, primary_only: primaryOnly, statuses };
  }, [filters, fromBound, toBound, fields, primaryOnly, statuses]);
  const possible = includePossible && hasPeriod;

  const load = useCallback(async () => {
    if (periodInvalid) return;
    token.current += 1;
    const mine = token.current;
    setLoading(true);
    setError(null);
    try {
      const [info, page, missing] = await Promise.all([
        post<TimelineSummary>(`${base}/timeline/summary`, query),
        post<{ items: TimelineItem[]; next_cursor: string | null }>(`${base}/timeline/events`, {
          ...query,
          include_possible: possible,
          direction,
          limit: PAGE,
        }),
        post<{ items: UnplacedItem[]; next_cursor: string | null }>(`${base}/timeline/unplaced`, {
          scope: query.scope,
          source_fields: query.source_fields,
          primary_only: query.primary_only,
          limit: PAGE,
        }),
      ]);
      if (token.current !== mine) return;
      setSummary(info);
      setRows(page.items);
      setCursor(page.next_cursor);
      setUnplaced(missing.items);
      setUnplacedCursor(missing.next_cursor);
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      if (token.current === mine) setLoading(false);
    }
  }, [base, query, possible, direction, periodInvalid]);

  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    const timer = window.setTimeout(() => void loadRef.current(), 250);
    return () => window.clearTimeout(timer);
  }, [query, possible, direction]);

  const loadMore = async () => {
    if (loadingMore || loading) return;
    const mine = token.current;
    setLoadingMore(true);
    try {
      if (tab === "placed") {
        if (!cursor) return;
        const page = await post<{ items: TimelineItem[]; next_cursor: string | null }>(`${base}/timeline/events`, {
          ...query,
          include_possible: possible,
          direction,
          limit: PAGE,
          cursor,
        });
        if (token.current !== mine) return;
        setRows((previous) => [...previous, ...page.items]);
        setCursor(page.next_cursor);
      } else {
        if (!unplacedCursor) return;
        const page = await post<{ items: UnplacedItem[]; next_cursor: string | null }>(`${base}/timeline/unplaced`, {
          scope: query.scope,
          source_fields: query.source_fields,
          primary_only: query.primary_only,
          limit: PAGE,
          cursor: unplacedCursor,
        });
        if (token.current !== mine) return;
        setUnplaced((previous) => [...previous, ...page.items]);
        setUnplacedCursor(page.next_cursor);
      }
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      setLoadingMore(false);
    }
  };

  const showBucket = (bucket: TimelineBucket) => {
    setFrom(boundToText(bucket.start));
    setTo(boundToText(bucket.end));
  };
  const showAround = (utc: string, seconds: number) => {
    const start = shiftUtc(utc, -seconds);
    const end = shiftUtc(utc, seconds);
    if (start && end) {
      setFrom(start);
      setTo(end);
      setTab("placed");
    }
  };

  const selected = rows.find((row) => row.id === selectedId && row.event.source_field === selectedField) ?? null;
  const notPlacedTotal = summary ? summary.unplaced_values_total + summary.records_without_timestamp : 0;

  const columns: Column<TimelineItem>[] = [
    {
      key: "time",
      header: "Time (UTC)",
      width: "178px",
      className: "mono",
      render: (r) => (
        <span className={r.event.in_period ? undefined : "tl-outside"} title={`As written: ${r.event.original}`}>
          {formatUtc(r.event.utc)}
          {isCertain(r.event) ? null : <span aria-hidden="true"> ~</span>}
        </span>
      ),
    },
    {
      key: "certainty",
      header: "Position",
      width: "118px",
      render: (r) => (
        <span
          className={isCertain(r.event) ? "muted" : "tl-uncertain"}
          title={
            (r.event.in_period ? "" : "Placed outside the selected period, but could lie inside it. ") +
            (r.event.uncertainty || "Offset stated in the source")
          }
        >
          {r.event.in_period ? certaintyLabel(r.event) : "may be in period"}
        </span>
      ),
    },
    {
      key: "field",
      header: "Field",
      width: "minmax(96px, 0.5fr)",
      render: (r) => (
        <span title={r.event.role === "primary" ? "The record's primary timestamp" : "Another timestamp field of the record"}>
          {r.event.source_field}
          {r.event.role === "primary" ? null : <span className="faint"> (other)</span>}
        </span>
      ),
    },
    { key: "ref", header: "Record", width: "72px", className: "mono", render: (r) => r.ref },
    {
      key: "content",
      header: "Type · actor — content",
      width: "minmax(220px, 2.4fr)",
      render: (r) => (
        <>
          <span>
            {r.artifact_type}
            {r.actor ? ` · ${r.actor}` : ""}
            {" — "}
          </span>
          {r.title ? <strong>{r.title} </strong> : null}
          <span className="muted">{r.preview}</span>
        </>
      ),
    },
    { key: "flags", header: "Flags", width: "52px", render: (r) => <FlagCell row={r} /> },
  ];
  const unplacedColumns: Column<UnplacedItem>[] = [
    { key: "ref", header: "Record", width: "72px", className: "mono", render: (r) => r.ref },
    {
      key: "value",
      header: "Value as written",
      width: "minmax(156px, 0.8fr)",
      className: "mono",
      render: (r) => (r.unplaced.original === null ? <span className="faint">—</span> : r.unplaced.original),
    },
    { key: "field", header: "Field", width: "minmax(80px, 0.4fr)", render: (r) => r.unplaced.source_field },
    {
      key: "why",
      header: "Why it has no position",
      width: "minmax(190px, 1fr)",
      render: (r) => <span title={r.unplaced.reason}>{UNPLACED_LABEL[r.unplaced.status] ?? r.unplaced.reason}</span>,
    },
    {
      key: "content",
      header: "Type · actor — content",
      width: "minmax(180px, 1.4fr)",
      render: (r) => (
        <>
          <span>
            {r.artifact_type}
            {r.actor ? ` · ${r.actor}` : ""}
            {" — "}
          </span>
          {r.title ? <strong>{r.title} </strong> : null}
          <span className="muted">{r.preview}</span>
        </>
      ),
    },
  ];

  const more = tab === "placed" ? cursor : unplacedCursor;
  const shown = tab === "placed" ? rows.length : unplaced.length;
  const footer =
    shown > 0 ? (
      <div className="row" style={{ padding: "8px 10px", position: "sticky", left: 0 }}>
        {more ? (
          <button className="btn small" disabled={loadingMore} onClick={() => void loadMore()}>
            {loadingMore ? "Loading…" : "Load more"}
          </button>
        ) : (
          <span className="faint">End of list.</span>
        )}
      </div>
    ) : null;

  const toggle = (list: string[], value: string) => (list.includes(value) ? list.filter((v) => v !== value) : [...list, value]);

  const filtersPane = (
    <>
      <div className="pane-head">
        <h2>Filters</h2>
      </div>
      <div className="pane-body">
        <div className="filter-group" role="group" aria-label="Period">
          <h3>Period (UTC)</h3>
          <div className="stack" style={{ gap: 6 }}>
            <div className="row tl-bound">
              <label htmlFor="tl-from">From</label>
              <input
                id="tl-from"
                type="text"
                className="mono"
                value={from}
                onChange={(e) => setFrom(e.target.value)}
                placeholder="YYYY-MM-DD HH:MM:SS"
                aria-invalid={fromBound === null}
                autoComplete="off"
                spellCheck={false}
              />
            </div>
            <div className="row tl-bound">
              <label htmlFor="tl-to">To</label>
              <input
                id="tl-to"
                type="text"
                className="mono"
                value={to}
                onChange={(e) => setTo(e.target.value)}
                placeholder="YYYY-MM-DD HH:MM:SS"
                aria-invalid={toBound === null}
                autoComplete="off"
                spellCheck={false}
              />
            </div>
            <span className="faint">A date alone means the whole day; the time is optional.</span>
            {periodInvalid ? (
              <span className="tl-invalid" role="alert">
                Write a date as YYYY-MM-DD, optionally followed by a time as HH:MM or HH:MM:SS. The list below still
                shows the previous period.
              </span>
            ) : null}
            <div className="row">
              <button
                className="btn small"
                disabled={!from && !to}
                onClick={() => {
                  setFrom("");
                  setTo("");
                }}
              >
                Whole range
              </button>
            </div>
            <label className="check" title="Values with no time zone, and dates without a time, can lie inside a period although they are placed outside it.">
              <input
                type="checkbox"
                checked={includePossible}
                disabled={!hasPeriod}
                onChange={(e) => setIncludePossible(e.target.checked)}
              />
              Also list values that might lie in the period
            </label>
          </div>
        </div>

        <div className="filter-group" role="group" aria-label="Timestamp fields">
          <h3>Timestamp fields</h3>
          <div className="filter-list">
            <label className="check">
              <input type="checkbox" checked={primaryOnly} onChange={(e) => setPrimaryOnly(e.target.checked)} />
              Primary timestamp only
            </label>
            {(summary?.fields ?? []).map((field) => (
              <label className="check" key={field.source_field}>
                <input
                  type="checkbox"
                  checked={fields.includes(field.source_field)}
                  onChange={() => setFields(toggle(fields, field.source_field))}
                />
                <span>{field.source_field}</span>
                <span className="count">{formatCount(field.primary + field.other)}</span>
              </label>
            ))}
          </div>
        </div>

        <div className="filter-group" role="group" aria-label="How the position is known">
          <h3>How the position is known</h3>
          <div className="filter-list">
            {STATUSES.map((status) => (
              <label className="check" key={status.value}>
                <input
                  type="checkbox"
                  checked={statuses.includes(status.value)}
                  onChange={() => setStatuses(toggle(statuses, status.value))}
                />
                <span>{status.label}</span>
                <span className="count">{formatCount(summary?.by_status[status.value] ?? 0)}</span>
              </label>
            ))}
          </div>
        </div>

        <ScopeFilters facets={facets.data} value={filters} onChange={setFilters} idPrefix="tl" hideDates />
      </div>
    </>
  );

  const listPane = (
    <>
      <div className="searchbar">
        <div className="seg-toggle" role="group" aria-label="Which list">
          <button className={`btn small${tab === "placed" ? " active" : ""}`} aria-pressed={tab === "placed"} onClick={() => setTab("placed")}>
            On the timeline ({formatCount(summary?.events ?? 0)})
          </button>
          <button className={`btn small${tab === "unplaced" ? " active" : ""}`} aria-pressed={tab === "unplaced"} onClick={() => setTab("unplaced")}>
            Not placed ({formatCount(notPlacedTotal)})
          </button>
        </div>
        <span className="spacer" />
        {tab === "placed" ? (
          <>
            <label htmlFor="tl-order" className="muted">
              Order
            </label>
            <select id="tl-order" value={direction} onChange={(e) => setDirection(e.target.value as "asc" | "desc")}>
              <option value="asc">Earliest first</option>
              <option value="desc">Latest first</option>
            </select>
          </>
        ) : null}
      </div>

      <div className="coverage" aria-live="polite">
        {error ? <ErrorNote error={error} /> : null}
        {summary ? (
          <Note kind="info">
            <strong>Coverage: </strong>
            <span data-testid="coverage-statement">{summary.coverage.statement}</span>
          </Note>
        ) : loading ? (
          <span className="muted">Loading…</span>
        ) : null}
        {tab === "unplaced" ? (
          <span className="muted">
            These have no position in time. They are listed by record number, whatever period is selected.
          </span>
        ) : null}
      </div>

      {tab === "placed" && summary?.histogram ? <Histogram histogram={summary.histogram} onPick={showBucket} /> : null}

      {tab === "placed" ? (
        <VirtualTable<TimelineItem>
          key="placed"
          ariaLabel="Timeline"
          rows={rows}
          columns={columns}
          rowKey={eventKey}
          selectedKey={selectedId !== null && selectedField !== null ? `${selectedId}|${selectedField}` : null}
          onSelect={(r) => select(r.id, r.event.source_field)}
          onEndReached={() => void loadMore()}
          keyboard
          minWidth={700}
          footer={footer}
          empty={
            <Empty title={loading ? "Loading…" : "Nothing on the timeline"}>
              {loading
                ? null
                : "No timestamp value in scope is placed in this period. See the coverage statement above for what has no position at all."}
            </Empty>
          }
        />
      ) : (
        <VirtualTable<UnplacedItem>
          key="unplaced"
          ariaLabel="Not placed"
          rows={unplaced}
          columns={unplacedColumns}
          rowKey={(r) => `${r.id}|${r.unplaced.source_field}`}
          selectedKey={selectedId !== null ? `${selectedId}|${selectedField ?? ""}` : null}
          onSelect={(r) => select(r.id, r.unplaced.source_field)}
          onEndReached={() => void loadMore()}
          keyboard
          minWidth={700}
          footer={footer}
          empty={<Empty title={loading ? "Loading…" : "Every timestamp value in scope has a position"} />}
        />
      )}
    </>
  );

  const viewerPane = (
    <>
      <div className="pane-head">
        <h2>Source record</h2>
        <span className="spacer" />
        {selectedId !== null ? (
          <button className="btn small ghost" onClick={() => select(null)} aria-label="Close record">
            <Icon name="x" />
          </button>
        ) : null}
      </div>
      <div className="pane-body">
        {selected ? (
          <div className="tl-event" role="group" aria-label="Selected timestamp value">
            <div>
              <strong>{selected.event.source_field}</strong>
              <span className="muted"> = </span>
              <span className="mono">{selected.event.original}</span>
            </div>
            <div className="muted">
              Placed at <span className="mono">{formatUtc(selected.event.utc)}</span>
              {selected.event.tz ? ` (${selected.event.tz})` : ""}
              {selected.event.uncertainty ? ` — ${selected.event.uncertainty}.` : "."}
            </div>
            <div className="row wrap" style={{ gap: 4 }}>
              <span className="muted">Show everything in scope within</span>
              {WINDOWS.map((window) => (
                <button key={window.seconds} className="btn small" onClick={() => showAround(selected.event.utc, window.seconds)}>
                  {window.label}
                </button>
              ))}
            </div>
          </div>
        ) : null}
        <SourceViewer caseUuid={caseUuid} artifactId={selectedId} onOpenArtifact={(id) => select(id)} />
      </div>
    </>
  );

  const compact = window.innerWidth < 1500;
  return (
    <div className="page flush">
      <Panes
        storageKey="timeline"
        panes={[
          { id: "filters", label: "Filters", width: compact ? 232 : 264, min: 200, max: 480, content: filtersPane },
          { id: "list", label: "Timeline", content: listPane },
          { id: "viewer", label: "Source record", width: compact ? 360 : 460, min: 300, max: 900, content: viewerPane },
        ]}
      />
    </div>
  );
}
