"""Search over one case: full-text, exact keyword, regular expression, semantic, hybrid.

Every result carries a ``coverage`` object stating what was and was not examined.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable
from typing import Any, Literal

import numpy as np
import regex
from pydantic import BaseModel, Field

from forai.cases import CaseRef
from forai.errors import Invalid
from forai.search import embedding
from forai.search.filters import Scope, where

MARK_START, MARK_END = "\x02", "\x03"
SCAN_WINDOW = 20_000
SCAN_BUDGET_S = 8.0
REGEX_MATCH_TIMEOUT_S = 0.25
RRF_K = 60

SUMMARY_COLUMNS = ("id, dataset_id, evidence_item_id, source_file_id, source_locator, artifact_type,"
                   " original_id, original_path, title, actor, recipients, ts_utc, ts_original,"
                   " ts_status, ts_tz, ts_precision, duplicate_of, injection_flags,"
                   " parse_warnings IS NOT NULL AS has_warnings")

_STOPWORDS = frozenset("""a an and are as at be been but by can could did do does for from had has
have how i if in into is it its me my no not of on or our she he so than that the their them then
there these they this to was we were what when where which who whom why will with would you your
about any all also show tell find list give please summarize summarise describe explain
between during mention mentions mentioned records record evidence""".split())


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    mode: Literal["fulltext", "keyword", "regex", "semantic", "hybrid"] = "fulltext"
    syntax: Literal["plain", "fts5"] = "plain"  # full-text only
    case_sensitive: bool = False  # keyword and regex
    scope: Scope = Field(default_factory=Scope)
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=100_000)  # full-text paging
    after_id: int = Field(default=0, ge=0)  # keyword/regex continuation


# Returns the query vector and its index row, or a string saying why that is not possible.
Embedder = Callable[[str], tuple[np.ndarray, sqlite3.Row] | str]


def summary(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["ref"] = f"ART-{item['id']}"
    item["injection_flags"] = json.loads(item["injection_flags"]) if item.get("injection_flags") else []
    item["has_warnings"] = bool(item.get("has_warnings"))
    return item


def fetch_summaries(conn: sqlite3.Connection, ids: list[int]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for row in conn.execute(
                f"SELECT {SUMMARY_COLUMNS} FROM artifacts WHERE id IN ({','.join('?' * len(part))})",
                part):
            out[row["id"]] = summary(row)
    return out


def plain_to_fts(query: str, *, any_term: bool = False, drop_stopwords: bool = False) -> str:
    """Turn free text into a safe FTS5 expression: quoted terms and phrases."""
    terms: list[str] = []
    for phrase, word in re.findall(r'"([^"]+)"|(\S+)', query):
        if phrase.strip():
            terms.append('"' + phrase.replace('"', '""').strip() + '"')
            continue
        prefix = word.endswith("*")
        token = re.sub(r"^\W+|\W+$", "", word, flags=re.UNICODE)
        if not token or (drop_stopwords and token.lower() in _STOPWORDS):
            continue
        terms.append('"' + token.replace('"', '""') + '"' + ("*" if prefix else ""))
    return (" OR " if any_term else " ").join(terms)


def question_terms(question: str) -> list[str]:
    seen: list[str] = []
    for word in re.findall(r"[^\W_]+(?:['’@.\-][^\W_]+)*", question, flags=re.UNICODE):
        low = word.lower()
        if low not in _STOPWORDS and len(low) > 1 and low not in seen:
            seen.append(low)
    return seen


def _scope_count(conn: sqlite3.Connection, scope: Scope) -> tuple[int, int]:
    cond, params = where(scope)
    total = conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond}", params).fetchone()[0]
    undated = 0
    if scope.has_date_range and not scope.include_undated:
        cond2, params2 = where(scope, ignore_dates=True)
        undated = conn.execute(
            f"SELECT COUNT(*) FROM artifacts a WHERE {cond2} AND a.ts_utc IS NULL", params2
        ).fetchone()[0]
    return total, undated


def _snippet(text: str, start: int, end: int, radius: int = 90) -> str:
    lo, hi = max(0, start - radius), min(len(text), end + radius)
    return (("… " if lo else "") + text[lo:start] + MARK_START + text[start:end] + MARK_END
            + text[end:hi] + (" …" if hi < len(text) else ""))


# ---- full-text --------------------------------------------------------------------------


def _fts(conn: sqlite3.Connection, expression: str, scope: Scope, limit: int, offset: int,
         count: bool) -> tuple[list[sqlite3.Row], int | None]:
    cond, params = where(scope)
    rows = conn.execute(
        f"SELECT a.id AS id, bm25(artifacts_fts) AS score,"
        f" snippet(artifacts_fts, 0, char(2), char(3), ' … ', 40) AS snip"
        f" FROM artifacts_fts JOIN artifacts a ON a.id = artifacts_fts.rowid"
        f" WHERE artifacts_fts MATCH ? AND {cond} ORDER BY score, a.id LIMIT ? OFFSET ?",
        [expression, *params, limit, offset]).fetchall()
    total = None
    if count:
        total = conn.execute(
            f"SELECT COUNT(*) FROM artifacts_fts JOIN artifacts a ON a.id = artifacts_fts.rowid"
            f" WHERE artifacts_fts MATCH ? AND {cond}", [expression, *params]).fetchone()[0]
    return rows, total


def _fulltext(conn: sqlite3.Connection, req: SearchRequest, result: dict[str, Any]) -> None:
    expression = req.query if req.syntax == "fts5" else plain_to_fts(req.query)
    if not expression.strip():
        raise Invalid("the query contains no searchable terms")
    try:
        rows, total = _fts(conn, expression, req.scope, req.limit, req.offset, True)
    except sqlite3.OperationalError as exc:
        if req.syntax != "fts5":
            raise
        raise Invalid(f"full-text query syntax error: {exc}") from exc
    summaries = fetch_summaries(conn, [r["id"] for r in rows])
    result["hits"] = [{**summaries[r["id"]], "snippet": r["snip"], "score": -r["score"],
                       "matched_by": ["fulltext"]} for r in rows]
    result["total"] = total
    result["interpreted_query"] = expression
    if total is not None and req.offset + len(rows) < total:
        result["next_offset"] = req.offset + len(rows)
    result["coverage"]["statement"] = (
        f"Full-text index searched across all {result['coverage']['scope_artifacts']} artifacts "
        "in scope. Matching is by whole words after Unicode tokenisation; partial words and "
        "text in scripts written without spaces may not match.")


# ---- keyword and regex scans ------------------------------------------------------------


def _scan(conn: sqlite3.Connection, req: SearchRequest, result: dict[str, Any]) -> None:
    cond, params = where(req.scope)
    max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
    timeouts = 0
    matcher: Callable[[str], tuple[int, int] | None]
    sql_filter, sql_params = "", []
    if req.mode == "regex":
        try:
            pattern = regex.compile(req.query, 0 if req.case_sensitive else regex.IGNORECASE)
        except regex.error as exc:
            raise Invalid(f"invalid regular expression: {exc}") from exc

        def matcher(text: str) -> tuple[int, int] | None:
            nonlocal timeouts
            try:
                m = pattern.search(text, timeout=REGEX_MATCH_TIMEOUT_S)
            except TimeoutError:
                timeouts += 1
                return None
            return (m.start(), m.end()) if m else None
    elif req.case_sensitive:
        needle = req.query
        sql_filter, sql_params = " AND instr(a.search_text, ?) > 0", [needle]

        def matcher(text: str) -> tuple[int, int] | None:
            pos = text.find(needle)
            return (pos, pos + len(needle)) if pos >= 0 else None
    else:
        folded = req.query.casefold()
        simple = regex.compile(regex.escape(req.query), regex.IGNORECASE)

        def matcher(text: str) -> tuple[int, int] | None:
            if folded not in text.casefold():
                return None
            m = simple.search(text)
            return (m.start(), m.end()) if m else (0, 0)

    hits: list[tuple[int, str]] = []
    position = req.after_id
    deadline = time.monotonic() + SCAN_BUDGET_S
    complete = True
    while position < max_id:
        if time.monotonic() > deadline:
            complete = False
            break
        upper = position + SCAN_WINDOW
        stopped_at = None
        for row in conn.execute(
                f"SELECT a.id, a.search_text FROM artifacts a WHERE a.id > ? AND a.id <= ?"
                f" AND {cond}{sql_filter} ORDER BY a.id", [position, upper, *params, *sql_params]):
            span = matcher(row["search_text"])
            if span is not None:
                hits.append((row["id"], _snippet(row["search_text"], *span)))
                if len(hits) >= req.limit:
                    stopped_at = row["id"]
                    break
        if stopped_at is not None:
            position = stopped_at
            complete = position >= max_id
            break
        position = upper
    scanned_through = min(position, max_id)
    summaries = fetch_summaries(conn, [i for i, _ in hits])
    result["hits"] = [{**summaries[i], "snippet": snip, "score": None, "matched_by": [req.mode]}
                      for i, snip in hits]
    result["total"] = len(hits) if complete and req.after_id == 0 else None
    if not complete:
        result["next_after_id"] = scanned_through
    cov = result["coverage"]
    cov.update(scan_complete=complete, scanned_through_id=scanned_through, max_id=max_id)
    if complete:
        cov["statement"] = (f"Every artifact in scope was scanned"
                            f"{' from the continuation point' if req.after_id else ''}.")
    else:
        cov["statement"] = (f"Scan stopped at artifact ART-{scanned_through} of ART-{max_id} "
                            "(result limit or time budget reached). Artifacts after that point "
                            "have NOT been examined; continue the search to cover them.")
    if timeouts:
        result["warnings"].append(
            f"{timeouts} artifact(s) could not be evaluated because the expression took too "
            "long on them. They are not included and were not ruled out.")


# ---- semantic and hybrid ----------------------------------------------------------------


def _scope_rows(conn: sqlite3.Connection, index_id: int, scope: Scope) -> np.ndarray | None:
    """Vector rows allowed by ``scope``; None means every row."""
    if scope.is_unrestricted() and not conn.execute(
            "SELECT 1 FROM datasets WHERE withdrawn = 1 LIMIT 1").fetchone():
        return None
    cond, params = where(scope)
    cur = conn.execute(
        f"SELECT v.row FROM chunk_vectors v JOIN chunks c ON c.id = v.chunk_id"
        f" JOIN artifacts a ON a.id = c.artifact_id WHERE v.index_id = ? AND {cond}",
        [index_id, *params])
    return np.fromiter((r[0] for r in cur), dtype=np.int64)


def semantic_candidates(conn: sqlite3.Connection, case: CaseRef, query: str, scope: Scope, k: int,
                        embedder: Embedder | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Best passages by embedding similarity, one per artifact, best first."""
    info: dict[str, Any] = {"available": False, "reason": "", "embedded_chunks_in_scope": 0,
                            "total_chunks_in_scope": 0}
    cond, params = where(scope)
    info["total_chunks_in_scope"] = conn.execute(
        f"SELECT COUNT(*) FROM chunks c JOIN artifacts a ON a.id = c.artifact_id WHERE {cond}",
        params).fetchone()[0]
    if embedder is None:
        info["reason"] = "no embedding model is configured"
        return [], info
    embedded = embedder(query)
    if isinstance(embedded, str):
        info["reason"] = embedded
        return [], info
    vector, index = embedded
    rows = _scope_rows(conn, index["id"], scope)
    info["embedded_chunks_in_scope"] = int(index["row_count"] if rows is None else len(rows))
    info["available"] = True
    info["index_id"] = index["id"]
    store = embedding.store_for(case, index)
    found = store.search(vector, k * 4, rows=rows, limit_rows=index["row_count"])
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row, score in found:
        chunk = conn.execute(
            "SELECT c.id, c.artifact_id, c.char_start, c.char_end FROM chunk_vectors v"
            " JOIN chunks c ON c.id = v.chunk_id WHERE v.index_id = ? AND v.row = ?",
            (index["id"], row)).fetchone()
        if chunk is None or chunk["artifact_id"] in seen:
            continue
        seen.add(chunk["artifact_id"])
        out.append({"artifact_id": chunk["artifact_id"], "chunk_id": chunk["id"],
                    "char_start": chunk["char_start"], "char_end": chunk["char_end"],
                    "score": score})
        if len(out) >= k:
            break
    return out, info


def _semantic_statement(info: dict[str, Any]) -> str:
    return (f"Semantic search compared the query with {info['embedded_chunks_in_scope']} of "
            f"{info['total_chunks_in_scope']} passages in scope that have embeddings. Passages "
            "without embeddings were NOT examined by semantic search. Results are the closest "
            "matches by similarity, not all relevant records.")


def _chunk_text(conn: sqlite3.Connection, artifact_id: int, start: int, end: int) -> str:
    row = conn.execute("SELECT search_text FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
    return row["search_text"][start:end] if row else ""


def _semantic(conn: sqlite3.Connection, case: CaseRef, req: SearchRequest, result: dict[str, Any],
              embedder: Embedder | None) -> None:
    found, info = semantic_candidates(conn, case, req.query, req.scope, req.limit, embedder)
    if not info["available"]:
        raise Invalid(f"semantic search is not available: {info['reason']}", code="semantic_unavailable")
    summaries = fetch_summaries(conn, [f["artifact_id"] for f in found])
    result["hits"] = [{**summaries[f["artifact_id"]],
                       "snippet": _chunk_text(conn, f["artifact_id"], f["char_start"],
                                              f["char_end"])[:320],
                       "score": f["score"], "matched_by": ["semantic"],
                       "chunk": {"id": f["chunk_id"], "char_start": f["char_start"],
                                 "char_end": f["char_end"]}} for f in found]
    result["total"] = None
    result["coverage"].update(semantic=info, statement=_semantic_statement(info))


def hybrid_candidates(conn: sqlite3.Connection, case: CaseRef, query: str, scope: Scope, k: int,
                      embedder: Embedder | None, *,
                      any_term: bool) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Reciprocal-rank fusion of full-text and semantic results, best first."""
    expression = plain_to_fts(query, any_term=any_term, drop_stopwords=any_term)
    fts_rows: list[sqlite3.Row] = []
    if expression:
        fts_rows, _ = _fts(conn, expression, scope, k * 3, 0, False)
    sem, info = semantic_candidates(conn, case, query, scope, k * 3, embedder)
    fused: dict[int, dict[str, Any]] = {}
    for rank, row in enumerate(fts_rows, start=1):
        entry = fused.setdefault(row["id"], {"artifact_id": row["id"], "rrf": 0.0, "scores": {}})
        entry["rrf"] += 1.0 / (RRF_K + rank)
        entry["scores"].update(fulltext_rank=rank, bm25=-row["score"])
        entry["snippet"] = row["snip"]
    for rank, cand in enumerate(sem, start=1):
        entry = fused.setdefault(cand["artifact_id"],
                                 {"artifact_id": cand["artifact_id"], "rrf": 0.0, "scores": {}})
        entry["rrf"] += 1.0 / (RRF_K + rank)
        entry["scores"].update(semantic_rank=rank, cosine=cand["score"])
        entry["chunk"] = {"id": cand["chunk_id"], "char_start": cand["char_start"],
                          "char_end": cand["char_end"]}
    ranked = sorted(fused.values(), key=lambda e: (-e["rrf"], e["artifact_id"]))[:k]
    details = {"fulltext_expression": expression, "fulltext_candidates": len(fts_rows),
               "semantic": info, "fusion": f"reciprocal rank fusion (k={RRF_K})"}
    return ranked, details


def _hybrid(conn: sqlite3.Connection, case: CaseRef, req: SearchRequest, result: dict[str, Any],
            embedder: Embedder | None) -> None:
    ranked, details = hybrid_candidates(conn, case, req.query, req.scope, req.limit, embedder,
                                        any_term=True)
    summaries = fetch_summaries(conn, [e["artifact_id"] for e in ranked])
    hits = []
    for entry in ranked:
        snippet = entry.get("snippet")
        if snippet is None and "chunk" in entry:
            snippet = _chunk_text(conn, entry["artifact_id"], entry["chunk"]["char_start"],
                                  entry["chunk"]["char_end"])[:320]
        hits.append({**summaries[entry["artifact_id"]], "snippet": snippet or "",
                     "score": entry["rrf"], "scores": entry["scores"], "chunk": entry.get("chunk"),
                     "matched_by": [m for m, key in (("fulltext", "fulltext_rank"),
                                                     ("semantic", "semantic_rank"))
                                    if key in entry["scores"]]})
    result["hits"] = hits
    result["total"] = None
    info = details["semantic"]
    result["coverage"].update(semantic=info)
    result["interpreted_query"] = details["fulltext_expression"]
    if info["available"]:
        result["coverage"]["statement"] = (
            "Hybrid search: full-text (any term) across all artifacts in scope, fused with "
            "semantic similarity. " + _semantic_statement(info))
    else:
        result["warnings"].append(f"Semantic part unavailable ({info['reason']}); "
                                  "results are full-text only.")
        result["coverage"]["statement"] = (
            "Full-text only (any term) across all artifacts in scope; semantic search was not "
            "used.")


def search(conn: sqlite3.Connection, case: CaseRef, req: SearchRequest,
           embedder: Embedder | None = None) -> dict[str, Any]:
    scope_total, undated = _scope_count(conn, req.scope)
    result: dict[str, Any] = {
        "mode": req.mode, "query": req.query, "hits": [], "total": None, "warnings": [],
        "coverage": {"scope_artifacts": scope_total, "undated_excluded_by_date_filter": undated,
                     "statement": ""},
    }
    if undated:
        result["warnings"].append(
            f"{undated} artifact(s) in the selected scope have no usable timestamp and are "
            "excluded by the date filter. Enable 'include undated' to search them.")
    if req.mode == "fulltext":
        _fulltext(conn, req, result)
    elif req.mode in ("keyword", "regex"):
        _scan(conn, req, result)
    elif req.mode == "semantic":
        _semantic(conn, case, req, result, embedder)
    else:
        _hybrid(conn, case, req, result, embedder)
    return result
