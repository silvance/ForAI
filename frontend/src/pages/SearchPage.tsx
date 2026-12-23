import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { get, post } from "../api/client";
import type { ArtifactSummary, Facets, Scope, SearchHit, SearchMode, SearchResult } from "../api/types";
import { FlagCell, TimeCell } from "../components/ArtifactCells";
import { Empty, ErrorNote, Note, Snippet } from "../components/common";
import { Icon } from "../components/Icon";
import { Panes } from "../components/Panes";
import { ScopeFilters } from "../components/ScopeFilters";
import { SourceViewer } from "../components/SourceViewer";
import { VirtualTable, type Column, type SortState } from "../components/VirtualTable";
import { formatCount } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { navigate } from "../lib/router";
import { FOCUS_SEARCH_EVENT, consumeSearchFocus } from "../lib/shortcuts";
import { buildScope, emptyFilters, type FilterState } from "../lib/scope";

const MODES: { value: SearchMode; label: string; hint: string }[] = [
  { value: "fulltext", label: "Full-text", hint: "Indexed word search over every record in scope" },
  { value: "keyword", label: "Exact keyword", hint: "Literal text, scanned record by record" },
  { value: "regex", label: "Regular expression", hint: "Pattern scan, record by record" },
  { value: "semantic", label: "Semantic", hint: "Meaning-based; only covers embedded passages" },
  { value: "hybrid", label: "Hybrid", hint: "Full-text and semantic results combined" },
];

const PAGE = 200;

interface BrowseState {
  kind: "browse";
  rows: ArtifactSummary[];
  total: number | null;
  cursor: string | null;
}
interface SearchState {
  kind: "search";
  rows: SearchHit[];
  result: SearchResult;
}
type Results = BrowseState | SearchState;

export function SearchPage({ caseUuid, params }: { caseUuid: string; params: Record<string, string> }) {
  const base = `/api/cases/${caseUuid}`;
  const facets = useLoad(() => get<Facets>(`${base}/facets`), [caseUuid]);
  const [filters, setFilters] = useState<FilterState>(emptyFilters);
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState<SearchMode>("fulltext");
  const [syntax, setSyntax] = useState<"plain" | "fts5">("plain");
  const [caseSensitive, setCaseSensitive] = useState(false);
  const [sort, setSort] = useState<SortState>({ key: "id", direction: "asc" });
  const [results, setResults] = useState<Results | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const token = useRef(0);
  const submitted = useRef({ query: "", mode, syntax, caseSensitive });

  const selectedId = params.a ? Number(params.a) || null : null;
  const select = useCallback((id: number | null) => navigate("/search", { a: id ?? undefined }), []);

  const scope: Scope = useMemo(() => buildScope(filters), [filters]);

  const run = useCallback(
    async (nextSort?: SortState) => {
      token.current += 1;
      const mine = token.current;
      const active = submitted.current;
      const order = nextSort ?? sort;
      setLoading(true);
      setError(null);
      try {
        if (!active.query.trim()) {
          const data = await post<{ items: ArtifactSummary[]; next_cursor: string | null; total: number | null }>(
            `${base}/artifacts/query`,
            { scope, sort: order.key, direction: order.direction, limit: PAGE, include_total: true },
          );
          if (token.current !== mine) return;
          setResults({ kind: "browse", rows: data.items, total: data.total, cursor: data.next_cursor });
        } else {
          const data = await post<SearchResult>(`${base}/search`, {
            query: active.query,
            mode: active.mode,
            syntax: active.syntax,
            case_sensitive: active.caseSensitive,
            scope,
            limit: PAGE,
          });
          if (token.current !== mine) return;
          setResults({ kind: "search", rows: data.hits, result: data });
        }
      } catch (err) {
        if (token.current === mine) {
          setError(err);
          setResults(null);
        }
      } finally {
        if (token.current === mine) setLoading(false);
      }
    },
    [base, scope, sort],
  );

  // Re-run when the filters change (debounced so typing a date does not fire per key).
  const runRef = useRef(run);
  runRef.current = run;
  useEffect(() => {
    const timer = window.setTimeout(() => void runRef.current(), 250);
    return () => window.clearTimeout(timer);
  }, [scope]);

  useEffect(() => {
    const focus = () => {
      if (!consumeSearchFocus()) return;
      inputRef.current?.focus();
      inputRef.current?.select();
    };
    focus();
    window.addEventListener(FOCUS_SEARCH_EVENT, focus);
    return () => window.removeEventListener(FOCUS_SEARCH_EVENT, focus);
  }, []);

  // A search handed over by another page ("Search for this text" on Entities).
  const handed = params.q ?? "";
  const handedMode = params.m === "keyword" ? "keyword" : null;
  useEffect(() => {
    if (!handed) return;
    const nextMode = handedMode ?? "fulltext";
    setQuery(handed);
    setMode(nextMode);
    submitted.current = { query: handed, mode: nextMode, syntax: "plain", caseSensitive: false };
    setSyntax("plain");
    setCaseSensitive(false);
    void runRef.current();
  }, [handed, handedMode]);

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    submitted.current = { query, mode, syntax, caseSensitive };
    void run();
  };

  const loadMore = async () => {
    if (!results || loadingMore || loading) return;
    const mine = token.current;
    const active = submitted.current;
    setLoadingMore(true);
    try {
      if (results.kind === "browse") {
        if (!results.cursor) return;
        const data = await post<{ items: ArtifactSummary[]; next_cursor: string | null }>(`${base}/artifacts/query`, {
          scope,
          sort: sort.key,
          direction: sort.direction,
          limit: PAGE,
          cursor: results.cursor,
        });
        if (token.current !== mine) return;
        setResults({ ...results, rows: [...results.rows, ...data.items], cursor: data.next_cursor });
      } else {
        const previous = results.result;
        const paging =
          previous.next_after_id !== undefined
            ? { after_id: previous.next_after_id }
            : previous.next_offset !== undefined
              ? { offset: previous.next_offset }
              : null;
        if (!paging) return;
        const data = await post<SearchResult>(`${base}/search`, {
          query: active.query,
          mode: active.mode,
          syntax: active.syntax,
          case_sensitive: active.caseSensitive,
          scope,
          limit: PAGE,
          ...paging,
        });
        if (token.current !== mine) return;
        setResults({ kind: "search", rows: [...results.rows, ...data.hits], result: data });
      }
    } catch (err) {
      if (token.current === mine) setError(err);
    } finally {
      setLoadingMore(false);
    }
  };

  const onSort = (key: string) => {
    const next: SortState = { key, direction: sort.key === key && sort.direction === "asc" ? "desc" : "asc" };
    setSort(next);
    if (results?.kind !== "search") void run(next);
  };

  const browseColumns: Column<ArtifactSummary>[] = [
    { key: "ref", header: "Record", width: "92px", sortKey: "id", className: "mono", render: (r) => r.ref },
    { key: "ts", header: "Time (UTC)", width: "178px", sortKey: "ts_utc", render: (r) => <TimeCell row={r} /> },
    { key: "type", header: "Type", width: "92px", sortKey: "artifact_type", render: (r) => r.artifact_type },
    { key: "actor", header: "Actor", width: "minmax(84px, 0.5fr)", render: (r) => r.actor ?? "" },
    {
      key: "content",
      header: "Content",
      width: "minmax(150px, 2fr)",
      render: (r) => (
        <>
          {r.title ? <strong>{r.title} </strong> : null}
          <span className="muted">{r.preview}</span>
        </>
      ),
    },
    { key: "flags", header: "Flags", width: "60px", render: (r) => <FlagCell row={r} /> },
  ];
  // Search hits are ranked, not columnar: record and time stay aligned, everything else
  // sits with the highlighted match so it remains readable in a narrow pane.
  const searchColumns: Column<SearchHit>[] = [
    { key: "ref", header: "Record", width: "92px", className: "mono", render: (r) => r.ref },
    { key: "ts", header: "Time (UTC)", width: "178px", render: (r) => <TimeCell row={r} /> },
    {
      key: "snippet",
      header: results?.kind === "search" && results.result.mode === "hybrid" ? "Match (and how it was found)" : "Match",
      width: "minmax(230px, 1fr)",
      className: "wrap2",
      render: (r) => (
        <>
          <span className="muted">
            {r.artifact_type}
            {r.actor ? ` · ${r.actor}` : ""}
            {results?.kind === "search" && results.result.mode === "hybrid" && r.matched_by?.length
              ? ` · ${r.matched_by.join(" + ")}`
              : ""}
            {" — "}
          </span>
          {r.title ? <strong>{r.title} · </strong> : null}
          <Snippet text={r.snippet} />
        </>
      ),
    },
    { key: "flags", header: "Flags", width: "60px", render: (r) => <FlagCell row={r} /> },
  ];

  const canContinue =
    results?.kind === "search"
      ? results.result.next_after_id !== undefined || results.result.next_offset !== undefined
      : Boolean(results?.cursor);
  const continueLabel =
    results?.kind === "search" && results.result.next_after_id !== undefined ? "Continue scan" : "Load more";
  const footer =
    results && results.rows.length > 0 ? (
      <div className="row" style={{ padding: "8px 10px", position: "sticky", left: 0 }}>
        {canContinue ? (
          <button className="btn small" disabled={loadingMore} onClick={() => void loadMore()}>
            {loadingMore ? "Loading…" : continueLabel}
          </button>
        ) : (
          <span className="faint">End of results.</span>
        )}
      </div>
    ) : null;

  const modeInfo = MODES.find((m) => m.value === mode);
  const activeQuery = submitted.current.query.trim();

  const filtersPane = (
    <>
      <div className="pane-head">
        <h2>Filters</h2>
      </div>
      <div className="pane-body">
        <ScopeFilters facets={facets.data} value={filters} onChange={setFilters} idPrefix="search" />
      </div>
    </>
  );

  const resultsPane = (
    <>
      <form className="searchbar" role="search" onSubmit={submit}>
        <label htmlFor="search-mode" className="sr-only">
          Search mode
        </label>
        <select id="search-mode" value={mode} onChange={(e) => setMode(e.target.value as SearchMode)} title={modeInfo?.hint}>
          {MODES.map((m) => (
            <option key={m.value} value={m.value}>
              {m.label}
            </option>
          ))}
        </select>
        <label htmlFor="search-box" className="sr-only">
          Search query
        </label>
        <input
          id="search-box"
          ref={inputRef}
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search this case — leave empty to browse all records in scope"
          autoComplete="off"
          spellCheck={false}
        />
        {mode === "fulltext" ? (
          <label className="check" title="Use FTS5 query syntax: AND, OR, NOT, NEAR(), prefix*, &quot;phrases&quot;">
            <input type="checkbox" checked={syntax === "fts5"} onChange={(e) => setSyntax(e.target.checked ? "fts5" : "plain")} />
            Query syntax
          </label>
        ) : null}
        {mode === "keyword" || mode === "regex" ? (
          <label className="check">
            <input type="checkbox" checked={caseSensitive} onChange={(e) => setCaseSensitive(e.target.checked)} />
            Case-sensitive
          </label>
        ) : null}
        <button type="submit" className="btn primary" disabled={loading}>
          <Icon name="search" /> {query.trim() ? "Search" : "Browse"}
        </button>
      </form>

      <div className="coverage" aria-live="polite">
        {error ? <ErrorNote error={error} /> : null}
        {results?.kind === "search" ? (
          <>
            <Note kind="info">
              <strong>Coverage: </strong>
              <span data-testid="coverage-statement">{results.result.coverage.statement}</span>
            </Note>
            {results.result.warnings.map((warning, index) => (
              <Note kind="warn" key={index}>
                {warning}
              </Note>
            ))}
            <div className="row wrap muted">
              <span>
                {formatCount(results.rows.length)} shown
                {results.result.total !== null ? ` of ${formatCount(results.result.total)} matching` : ""}
              </span>
              {results.result.interpreted_query ? (
                <span>
                  Query as run: <code>{results.result.interpreted_query}</code>
                </span>
              ) : null}
            </div>
          </>
        ) : results?.kind === "browse" ? (
          <Note kind="info">
            <strong>Coverage: </strong>
            <span data-testid="coverage-statement">
              Browsing without a query. {formatCount(results.total ?? results.rows.length)} record(s) match the
              current filters; {formatCount(results.rows.length)} loaded so far
              {results.cursor ? " — scroll to load more." : "."} Records in withdrawn datasets are not listed.
            </span>
          </Note>
        ) : loading ? (
          <span className="muted">Searching…</span>
        ) : null}
      </div>

      {results?.kind === "search" ? (
        <VirtualTable<SearchHit>
          key="search"
          ariaLabel="Search results"
          rows={results.rows}
          columns={searchColumns}
          rowKey={(r) => r.id}
          selectedKey={selectedId}
          onSelect={(r) => select(r.id)}
          keyboard
          twoLine
          rowHeight={46}
          minWidth={560}
          footer={footer}
          empty={
            <Empty title={`No records matched “${activeQuery}”`}>
              This means nothing matched within the coverage stated above — not that the case contains nothing
              relevant.
            </Empty>
          }
        />
      ) : (
        <VirtualTable<ArtifactSummary>
          key="browse"
          ariaLabel="Records"
          rows={results?.kind === "browse" ? results.rows : []}
          columns={browseColumns}
          rowKey={(r) => r.id}
          selectedKey={selectedId}
          onSelect={(r) => select(r.id)}
          sort={sort}
          onSort={onSort}
          onEndReached={() => void loadMore()}
          keyboard
          minWidth={660}
          footer={footer}
          empty={
            <Empty title={loading ? "Loading…" : "No records"}>
              {loading ? null : "No records match the current filters, or nothing has been imported yet."}
            </Empty>
          }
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
        <SourceViewer caseUuid={caseUuid} artifactId={selectedId} onOpenArtifact={(id) => select(id)} />
      </div>
    </>
  );

  const compact = window.innerWidth < 1500;
  return (
    <div className="page flush">
      <Panes
        storageKey="search"
        panes={[
          { id: "filters", label: "Filters", width: compact ? 232 : 264, min: 200, max: 480, content: filtersPane },
          { id: "results", label: "Results", content: resultsPane },
          { id: "viewer", label: "Source record", width: compact ? 360 : 460, min: 300, max: 900, content: viewerPane },
        ]}
      />
    </div>
  );
}
