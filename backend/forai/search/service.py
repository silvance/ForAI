"""Search over one case: full-text, exact keyword, regular expression, semantic, hybrid.

Every result carries a ``coverage`` object stating what was and was not examined.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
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
# A regular expression is limited before it is prepared, because the time limit above holds
# only while it matches. Two things grow without one, both measured with the ``regex`` module
# (figures in docs/KNOWN_LIMITATIONS.md): letters that have a third case form ("s", "k",
# "i"), ignoring case, take the cube of their number to prepare, and nothing else in the
# server runs meanwhile; and a repetition is written out as often as it must match, so that
# 22 characters - (?:s{60000}){60000} - asked for more memory than a machine has.
MAX_REGEX_CHARS = 500
MAX_REGEX_PARTS = 100_000
RRF_K = 60

SUMMARY_COLUMNS = ("id, dataset_id, evidence_item_id, source_file_id, source_locator, artifact_type,"
                   " original_id, original_path, title, actor, recipients, ts_utc, ts_original,"
                   " ts_status, ts_tz, ts_precision, duplicate_of, injection_flags,"
                   " parse_warnings IS NOT NULL AS has_warnings")

# Function words only. Dropping content words would make a search silently narrower.
_STOPWORDS = frozenset("""a an and are as at be been but by can could did do does for from had has
have how i if in into is it its me my no not of on or our she he so than that the their them then
there these they this to was we were what when where which who whom why will with would you your
about any all also please""".split())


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
@dataclass(frozen=True)
class EmbeddedQuery:
    vector: np.ndarray
    index: sqlite3.Row
    # None: the endpoint cannot say whether it shortened the query.
    shortened: bool | None = False


Embedder = Callable[[str], EmbeddedQuery | str]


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
    query = re.sub(r"[\x00-\x1f\x7f]", " ", query)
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


def scope_report(conn: sqlite3.Connection, scope: Scope) -> dict[str, Any]:
    """What the scope contains and what it leaves out, with the warnings an examiner needs
    before relying on a result: records excluded by the date filter, withdrawn datasets,
    datasets whose import did not finish, and timestamps whose zone is unknown."""
    total, undated = _scope_count(conn, scope)
    warnings: list[str] = []
    notes: list[str] = []
    restrict, params = "", []
    for column, values in (("id", scope.dataset_ids), ("evidence_item_id", scope.evidence_item_ids)):
        if values:
            restrict += f" AND {column} IN ({','.join('?' * len(values))})"
            params.extend(values)
    withdrawn = [] if scope.include_withdrawn else conn.execute(
        "SELECT id, record_count FROM datasets WHERE withdrawn = 1" + restrict, params).fetchall()
    if withdrawn:
        notes.append(f"{len(withdrawn)} withdrawn dataset(s) holding "
                     f"{sum(r['record_count'] for r in withdrawn)} record(s) are not part of the scope.")
    incomplete = conn.execute(
        "SELECT id, name, status, record_count FROM datasets WHERE status != 'complete'"
        + ("" if scope.include_withdrawn else " AND withdrawn = 0") + restrict + " ORDER BY id",
        params).fetchall()
    for row in incomplete:
        warnings.append(
            f"Dataset #{row['id']} \"{row['name']}\" was not imported completely (status: "
            f"{row['status']}). Only the {row['record_count']} record(s) read so far are in "
            "scope; the rest of that source has NOT been examined.")
    if undated:
        warnings.append(
            f"{undated} artifact(s) in the selected scope have no usable timestamp and are "
            "excluded by the date filter. Tick \"Include records with no usable timestamp\" "
            "to search them.")
    unknown_tz = 0
    if scope.has_date_range:
        cond, cond_params = where(scope, ignore_dates=True)
        unknown_tz = conn.execute(
            f"SELECT COUNT(*) FROM artifacts a WHERE {cond} AND a.ts_status = 'unknown_tz'",
            cond_params).fetchone()[0]
        if unknown_tz:
            warnings.append(
                f"{unknown_tz} artifact(s) in the selected scope have timestamps whose time zone "
                "is not known. The date filter compares them as written, as if they were UTC, so "
                "records up to 14 hours either side of the range may be wrongly included or "
                "left out.")
    return {"scope_artifacts": total, "undated_excluded_by_date_filter": undated,
            "withdrawn_datasets_excluded": len(withdrawn),
            "incomplete_datasets": [dict(r) for r in incomplete],
            "unknown_tz_in_date_filter": unknown_tz, "warnings": warnings, "notes": notes}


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


_COUNT = re.compile(r"\{\s*(\d+)[^}]*\}")


def _written_out(expression: str) -> int:
    """How many parts an expression has with its repetitions written out, or more; never
    fewer. It is counted along the brackets. Where that cannot be relied on (a mode in
    which brackets mean something else, comments), as if every repetition stood in every
    other one."""
    numbers = [min(int(m.group(1)[:7]), 10**6) for m in _COUNT.finditer(expression)]
    if not any(number > 1 for number in numbers):
        return len(expression)
    if re.search(r"\(\?[^)=!<>:]*[xV#]", expression):
        total = len(expression)
        for number in numbers:
            total *= max(1, number)
        return total
    open_groups: list[int] = [0]       # parts so far in each group that is open
    item = position = 0                # parts of what stands before, which a repetition repeats
    while position < len(expression):
        char = expression[position]
        if char == "{" and (count := _COUNT.match(expression, position)):
            open_groups[-1] += item * (max(1, min(int(count.group(1)[:7]), 10**6)) - 1)
            item *= max(1, min(int(count.group(1)[:7]), 10**6))
            position = count.end()
            continue
        step = 1
        if char == "(":
            open_groups.append(1)
            position += 1
            continue
        if char == ")" and len(open_groups) > 1:
            item = open_groups.pop()
        else:
            item = 1
            if char == "\\":
                step = 2
            elif char == "[":
                # A set is one part, however many characters it names.
                end = position + 1 + (expression[position + 1:position + 2] == "^")
                end = end + 1 if expression[end:end + 1] == "]" else end
                while end < len(expression) and expression[end] != "]":
                    if expression.startswith("[:", end) and (close := expression.find(":]", end + 2)) > 0:
                        end = close + 2
                    else:
                        end += 2 if expression[end] == "\\" else 1
                step = end + 1 - position
        open_groups[-1] += item
        position += step
    return sum(open_groups)


def _pattern(expression: str, case_sensitive: bool) -> Any:
    """The compiled expression, or a refusal in a sentence."""
    if len(expression) > MAX_REGEX_CHARS:
        raise Invalid(f"a regular expression can have at most {MAX_REGEX_CHARS} characters "
                      f"(this one has {len(expression)}): longer ones can keep the workbench busy for "
                      "minutes. Search for parts of it one after another, or for exact text.",
                      code="expression_too_long")
    if _written_out(expression) > MAX_REGEX_PARTS:
        raise Invalid("this regular expression repeats something too many times: a repetition is written "
                      f"out as often as it must match, and together that is more than {MAX_REGEX_PARTS} "
                      "parts. Ask for fewer repetitions.", code="expression_too_large")
    try:
        return regex.compile(expression, 0 if case_sensitive else regex.IGNORECASE)
    except regex.error as exc:
        raise Invalid(f"invalid regular expression: {exc}") from exc
    except (RecursionError, MemoryError, OverflowError, ValueError, TypeError, IndexError, KeyError,
            AttributeError) as exc:
        # What the module does with an expression it was not written for is not a defect of
        # the request alone, but it is this request that cannot be done.
        raise Invalid("this regular expression cannot be prepared (it is nested too deeply, or holds a "
                      f"combination that is not supported: {type(exc).__name__})") from exc


def _folded_span(text: str, folded: str) -> tuple[int, int] | None:
    """Where ``folded`` (already case-folded) stands in ``text``, ignoring case, as places in
    the text itself: a folded text can be longer than the one it is of ("ß" is "ss")."""
    whole = text.casefold()
    at = whole.find(folded)
    if at < 0:
        return None
    stop = at + len(folded)
    if len(whole) == len(text) and text.isascii():
        return at, stop
    start = end = None
    reached = 0
    for place, char in enumerate(text):
        reached += len(char.casefold())
        if start is None and reached > at:
            start = place
        if reached >= stop:
            end = place + 1
            break
    return start or 0, end if end is not None else len(text)


def _scan(conn: sqlite3.Connection, req: SearchRequest, result: dict[str, Any]) -> None:
    cond, params = where(req.scope)
    max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM artifacts").fetchone()[0]
    timeouts = 0
    matcher: Callable[[str], tuple[int, int] | None]
    sql_filter, sql_params = "", []
    if req.mode == "regex":
        pattern = _pattern(req.query, req.case_sensitive)

        def matcher(text: str) -> tuple[int, int] | None:
            nonlocal timeouts
            try:
                # "concurrent": other requests are served while it searches (as by default).
                m = pattern.search(text, timeout=REGEX_MATCH_TIMEOUT_S, concurrent=True)
            except (TimeoutError, MemoryError):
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

        def matcher(text: str) -> tuple[int, int] | None:
            return _folded_span(text, folded)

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
            if time.monotonic() > deadline:  # checked per record: one slow record cannot
                stopped_at = row["id"]       # hold the whole window past the time budget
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
        # With the number, as the full-text statement has it: a scope narrowed by a filter
        # that was forgotten is seen by its size.
        cov["statement"] = (f"Every artifact in scope was scanned"
                            f"{' from the continuation point' if req.after_id else ''}: "
                            f"the scope holds {cov['scope_artifacts']}.")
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
    vector, index = embedded.vector, embedded.index
    info["query_shortened"] = embedded.shortened
    store = embedding.store_for(case, index)
    on_disk = store.count()
    if on_disk < index["row_count"]:
        info["reason"] = (f"the vector file holds {on_disk} of the {index['row_count']} embeddings "
                          "the case database lists (it is missing or was cut short); run embedding "
                          "again to rebuild the missing part")
        return [], info
    rows = _scope_rows(conn, index["id"], scope)
    info["embedded_chunks_in_scope"] = int(index["row_count"] if rows is None else len(rows))
    info["shortened_chunks_in_scope"] = conn.execute(
        f"SELECT COUNT(*) FROM vector_truncations t JOIN chunks c ON c.id = t.chunk_id"
        f" JOIN artifacts a ON a.id = c.artifact_id WHERE t.index_id = ? AND {cond}",
        [index["id"], *params]).fetchone()[0]
    info["shortening_reported"] = bool(index["shortening_tracked"])
    info["shortening_unknown"] = "" if index["shortening_tracked"] else embedding.shortening_unknown(
        embedded.shortened is not None)
    info["available"] = True
    info["index_id"] = index["id"]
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
            "without embeddings were NOT examined by semantic search. " + shortening_note(info)
            + "Results are the closest matches by similarity, not all relevant records.")


def shortening_note(info: dict[str, Any]) -> str:
    """What is known about a query or passages the embedding model could not take whole."""
    note = ""
    if info.get("query_shortened"):
        note += ("The query is longer than the embedding model accepts: only its beginning was "
                 "compared with the passages. ")
    elif info.get("available") and info.get("query_shortened") is None:
        note += ("This type of endpoint does not say whether it shortened a query that is too long "
                 "for the embedding model. ")
    if info.get("shortened_chunks_in_scope"):
        note += (f"{info['shortened_chunks_in_scope']} of them are longer than the embedding model "
                 "accepts and are represented by their beginning only. ")
    if info.get("available") and not info.get("shortening_reported"):
        unknown = info.get("shortening_unknown") or embedding.shortening_unknown(False)
        note += unknown[0].upper() + unknown[1:] + ". "
    return note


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
                      embedder: Embedder | None, *, any_term: bool,
                      drop_stopwords: bool = False) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Reciprocal-rank fusion of full-text and semantic results, best first.

    ``drop_stopwords`` (used for questions put to the model, not for searches) leaves
    function words out of the full-text part unless nothing else would remain."""
    expression = plain_to_fts(query, any_term=any_term, drop_stopwords=drop_stopwords) \
        or plain_to_fts(query, any_term=any_term)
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
    expression = details["fulltext_expression"]
    result["interpreted_query"] = expression
    if not expression:
        result["warnings"].append("The query contains no searchable words, so the full-text "
                                  "index was NOT searched.")
    fulltext_part = ("full-text (any of the query's words) across all artifacts in scope"
                     if expression else "no full-text search (the query has no searchable words)")
    if info["available"]:
        result["coverage"]["statement"] = (
            f"Hybrid search: {fulltext_part}, fused with semantic similarity. "
            + _semantic_statement(info))
    else:
        result["warnings"].append(f"Semantic part unavailable ({info['reason']}); "
                                  "results are full-text only.")
        result["coverage"]["statement"] = (
            ("Full-text only (any of the query's words) across all artifacts in scope"
             if expression else "Nothing was searched: the query has no searchable words")
            + "; semantic search was not used.")


def search(conn: sqlite3.Connection, case: CaseRef, req: SearchRequest,
           embedder: Embedder | None = None) -> dict[str, Any]:
    report = scope_report(conn, req.scope)
    notes = report.pop("notes")
    result: dict[str, Any] = {
        "mode": req.mode, "query": req.query, "hits": [], "total": None,
        "warnings": report.pop("warnings"), "coverage": {**report, "statement": ""},
    }
    if req.mode == "fulltext":
        _fulltext(conn, req, result)
    elif req.mode in ("keyword", "regex"):
        _scan(conn, req, result)
    elif req.mode == "semantic":
        _semantic(conn, case, req, result, embedder)
    else:
        _hybrid(conn, case, req, result, embedder)
    if notes:
        result["coverage"]["statement"] += " " + " ".join(notes)
    return result
