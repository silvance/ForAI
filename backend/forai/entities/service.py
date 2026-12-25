"""Extraction job and read queries for identifiers found in records.

Everything here is derived data. The job walks the records in order of their number and
remembers how far it got, so "which records have been examined" is always one comparison
and every result can say how many records in scope have not been.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from forai import audit
from forai.db import reading, tx
from forai.entities.extract import ALL_KINDS, EXTRACTOR_VERSION, INFERRED_KINDS, extract
from forai.errors import Invalid, NotFound
from forai.jobs import JobContext
from forai.search import service as search
from forai.search.filters import Scope, admits_all, where
from forai.util import utc_now

_BATCH = 500
_CONTEXT = 80
_COOCCURRENCE_RECORDS = 5000

KIND_LABELS = {
    "email": "e-mail address", "phone": "telephone number", "url": "URL", "domain": "host name",
    "ipv4": "IPv4 address", "ipv6": "IPv6 address", "mac": "MAC address",
    "hex_digest": "digest-length hex value", "person_name": "person's name (suggested)",
    "organisation": "organisation (suggested)", "place": "place (suggested)",
}


def _state(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM entity_extractor_state WHERE id = 1").fetchone()


def examined_up_to(conn: sqlite3.Connection) -> int:
    """Records with a number up to this have been examined by the current patterns."""
    state = _state(conn)
    return state["last_artifact_id"] if state and state["version"] == EXTRACTOR_VERSION else 0


def _entity_id(conn: sqlite3.Connection, cache: dict[tuple[str, str], int], kind: str, value: str) -> int:
    key = (kind, value)
    if key not in cache:
        conn.execute("INSERT OR IGNORE INTO entities (kind, value) VALUES (?, ?)", key)
        cache[key] = conn.execute("SELECT id FROM entities WHERE kind = ? AND value = ?", key).fetchone()[0]
    return cache[key]


def run_extraction(ctx: JobContext) -> None:
    """Job handler: look for identifiers in every record not yet examined."""
    # Opened as an import's connection is, for the reason given in comms/derive.py: the
    # mentions of a batch go to places spread over the whole index of identifiers.
    with ctx.store.open_db(ctx.case, bulk=True) as conn:
        state = _state(conn)
        if state is None or state["version"] != EXTRACTOR_VERSION:
            # Found by other patterns than today's: discard, so that one case never mixes
            # the output of two versions. Model-suggested names are not touched.
            with tx(conn):
                dropped = conn.execute("DELETE FROM entity_mentions WHERE source = 'pattern'").rowcount
                conn.execute("DELETE FROM entities WHERE id NOT IN (SELECT entity_id FROM entity_mentions)")
                conn.execute(
                    "INSERT INTO entity_extractor_state (id, version, last_artifact_id, capped_records,"
                    " updated_at) VALUES (1, ?, 0, 0, ?) ON CONFLICT(id) DO UPDATE SET version ="
                    " excluded.version, last_artifact_id = 0, capped_records = 0, updated_at ="
                    " excluded.updated_at", (EXTRACTOR_VERSION, utc_now()))
                if state is not None:
                    audit.append(conn, ctx.case.case_uuid, ctx.actor, "entities.reset",
                                 object_type="entity_extractor", object_id=EXTRACTOR_VERSION,
                                 payload={"previous_version": state["version"],
                                          "version": EXTRACTOR_VERSION, "mentions_discarded": dropped})
        last = _state(conn)["last_artifact_id"]
        first = last
        total = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
        done = conn.execute("SELECT COUNT(*) FROM artifacts WHERE id <= ?", (last,)).fetchone()[0]
        ctx.set_progress(done, total, "looking for identifiers")
        cache: dict[tuple[str, str], int] = {}
        found = capped = 0
        while True:
            ctx.check()
            rows = conn.execute("SELECT id, search_text FROM artifacts WHERE id > ? ORDER BY id LIMIT ?",
                                (last, _BATCH)).fetchall()
            if not rows:
                break
            # The patterns run outside the transaction; only the writing holds the lock.
            extracted = []
            batch_capped = 0
            for row in rows:
                items, was_capped = extract(row["search_text"] or "")
                batch_capped += was_capped
                extracted.append((row["id"], items))
            with tx(conn):
                mentions = [(_entity_id(conn, cache, item.kind, item.value), artifact_id, item.start,
                             item.end, item.raw) for artifact_id, items in extracted for item in items]
                conn.executemany(
                    "INSERT OR IGNORE INTO entity_mentions (entity_id, artifact_id, char_start, char_end,"
                    " raw, source) VALUES (?,?,?,?,?, 'pattern')", mentions)
                last = rows[-1]["id"]
                conn.execute("UPDATE entity_extractor_state SET last_artifact_id = ?, capped_records ="
                             " capped_records + ?, updated_at = ? WHERE id = 1",
                             (last, batch_capped, utc_now()))
                done += len(rows)
                found += len(mentions)
                capped += batch_capped
                ctx.set_progress(done, total)
                ctx.save(conn, {"last_artifact_id": last})
            if len(cache) > 200_000:
                cache.clear()
        message = f"{done} of {total} records examined; {found} mention(s) found in this run"
        if capped:
            message += (f"; {capped} record(s) hold more identifiers than are kept per record "
                        "and are listed incompletely")
        ctx.set_progress(done, total, message)
        with tx(conn):
            audit.append(conn, ctx.case.case_uuid, ctx.actor, "entities.extracted",
                         object_type="entity_extractor", object_id=EXTRACTOR_VERSION,
                         payload={"version": EXTRACTOR_VERSION, "from_artifact_id": first,
                                  "to_artifact_id": last, "mentions_found": found,
                                  "records_capped": capped})


class EntityQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    kinds: list[str] = Field(default_factory=list, max_length=len(ALL_KINDS))
    text: str = Field(default="", max_length=500)
    source: Literal["any", "pattern", "model"] = "any"
    sort: Literal["records", "value", "kind"] = "records"
    limit: int = Field(default=200, ge=1, le=1000)
    offset: int = Field(default=0, ge=0, le=1_000_000)

    @field_validator("kinds")
    @classmethod
    def _kinds(cls, value: list[str]) -> list[str]:
        for kind in value:
            if kind not in ALL_KINDS:
                raise ValueError(f"unknown kind of identifier: {kind!r}")
        return value


def coverage(conn: sqlite3.Connection, scope: Scope) -> dict[str, Any]:
    """How much of the scope the patterns have looked at, as counts and as a sentence. Asked
    in the read transaction of what it is said of."""
    cond, params = where(scope)
    upto = examined_up_to(conn)
    in_scope = conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond}", params).fetchone()[0]
    # Usually none has a higher number, and only those are looked for.
    examined = in_scope - conn.execute(f"SELECT COUNT(*) FROM artifacts a WHERE {cond} AND a.id > ?",
                                       [*params, upto]).fetchone()[0]
    state = _state(conn)
    stale = state is not None and state["version"] != EXTRACTOR_VERSION
    capped = state["capped_records"] if state and not stale else 0
    statement = (f"Identifiers were looked for in {examined} of {in_scope} record(s) in scope, by fixed "
                 f"patterns (version {EXTRACTOR_VERSION}).")
    if examined < in_scope:
        statement += (f" {in_scope - examined} record(s) have NOT been examined; nothing listed here "
                      "says anything about them. Run the extraction to include them.")
    if stale:
        statement += (" What was found earlier was found by an older version of the patterns and is "
                      "discarded when the extraction is run again.")
    if capped:
        statement += (f" {capped} record(s) in the case hold more identifiers than are kept per record "
                      "and are listed incompletely.")
    statement += (" A pattern finds strings of a certain shape: absence from this list does not mean "
                  "absence from the records, and telephone numbers written without \"+\" or "
                  "separators are not recognised.")
    passes = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(p.chars_given < p.chars_total), 0) AS part"
        f" FROM entity_model_passes p CROSS JOIN artifacts a ON a.id = p.artifact_id WHERE {cond}",
        params).fetchone()
    names = ("Names of people, organisations and places are not found by patterns. "
             + (f"A model was asked for them and answered for {passes['n']} of {in_scope} record(s) in scope"
                + (f", {passes['part']} of which it was given in part only" if passes["part"] else "")
                + ". What it returned is a suggestion, marked as model-suggested: each name was checked "
                "to stand in the record, not to be a name, and names it missed are not listed."
                if passes["n"] else "No model has been asked for them in any record in scope."))
    return {"records_in_scope": in_scope, "records_examined": examined,
            "records_not_examined": in_scope - examined, "extractor_version": EXTRACTOR_VERSION,
            "stale": stale, "capped_records": capped, "statement": statement,
            "model_records": passes["n"], "model_records_in_part": passes["part"],
            "names_statement": names}


def holding(conn: sqlite3.Connection, text: str, kinds: list[str]) -> str:
    """The numbers of the identifiers that hold ``text``, letter case ignored, as a JSON list.

    Compared here because SQLite's own ``lower`` knows the letters A to Z only. Python's case
    folding is the same on every machine, and maps character by character, so that a part
    of a value is still a part of it afterwards. One pass over the identifiers."""
    marks = f" WHERE kind IN ({','.join('?' * len(kinds))})" if kinds else ""
    wanted = text.casefold()
    return json.dumps([row[0] for row in conn.execute(f"SELECT id, value FROM entities{marks}", kinds)
                       if wanted in row[1].casefold()])


def mentions_in(conn: sqlite3.Connection, scope: Scope, *,
                with_record: bool = False) -> tuple[str, list[Any]]:
    """``FROM ... WHERE`` of the mentions (``m``) in records of a scope, and its parameters.
    ``with_record``: the record (``a``) is needed too, not only its being in scope. The
    mentions are taken record by record: in the order of the identifiers, which SQLite
    chooses by itself, the record of each is looked up somewhere else in the file. In one
    read transaction with what is made of it (``admits_all``)."""
    if not with_record and admits_all(conn, scope):
        return "FROM entity_mentions m WHERE 1=1", []
    cond, params = where(scope)
    return f"FROM artifacts a CROSS JOIN entity_mentions m ON m.artifact_id = a.id WHERE {cond}", params


def _groups_of(conn: sqlite3.Connection) -> dict[tuple[str, str], list[dict[str, Any]]]:
    from forai.entities import identities  # circular at import time only

    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for group in identities.list_current(conn)["items"]:
        for member in group["members"]:
            out.setdefault((member["kind"], member["value"]), []).append(
                {"item_uuid": group["item_uuid"], "name": group["name"], "category": group["category"]})
    return out


def query(conn: sqlite3.Connection, request: EntityQuery) -> dict[str, Any]:
    """Identifiers with the number of records in scope that mention them."""
    with reading(conn):
        return _query(conn, request)


def _query(conn: sqlite3.Connection, request: EntityQuery) -> dict[str, Any]:
    found, params = mentions_in(conn, request.scope)
    # Counted once, by the number of the identifier; the page, the total and the kinds are
    # read from that. (The kinds are those of the scope, whatever else was chosen.)
    count = ("CREATE TEMP TABLE {name} AS SELECT m.entity_id AS id, COUNT(*) AS mentions,"
             " COUNT(DISTINCT m.artifact_id) AS records, MIN(m.source) AS first_source,"
             f" MAX(m.source) AS last_source {found}{{more}} GROUP BY m.entity_id")
    try:
        conn.execute(count.format(name="forai_counted", more=""), params)
        by_kind = {row[0]: row[1] for row in conn.execute(
            "SELECT e.kind, COUNT(*) FROM forai_counted c CROSS JOIN entities e ON e.id = c.id"
            " GROUP BY e.kind ORDER BY e.kind")}
        table = "forai_counted"
        if request.source != "any":
            table = "forai_of_source"
            conn.execute(count.format(name=table, more=" AND m.source = ?"), [*params, request.source])
        parts, chosen = ["1=1"], []
        if request.kinds:
            parts.append(f"e.kind IN ({','.join('?' * len(request.kinds))})")
            chosen.extend(request.kinds)
        if request.text.strip():
            parts.append("e.id IN (SELECT value FROM json_each(?))")
            chosen.append(holding(conn, request.text.strip(), request.kinds))
        listed = f"FROM {table} c CROSS JOIN entities e ON e.id = c.id WHERE {' AND '.join(parts)}"
        order = {"records": "records DESC, e.kind, e.value", "value": "e.value, e.kind",
                 "kind": "e.kind, records DESC, e.value"}[request.sort]
        rows = conn.execute(
            "SELECT e.id, e.kind, e.value, c.mentions, c.records AS records, c.first_source, c.last_source"
            f" {listed} ORDER BY {order} LIMIT ? OFFSET ?",
            [*chosen, request.limit + 1, request.offset]).fetchall()
        total = conn.execute(f"SELECT COUNT(*) {listed}", chosen).fetchone()[0]
    finally:
        for name in ("forai_counted", "forai_of_source"):
            conn.execute(f"DROP TABLE IF EXISTS temp.{name}")
    more = len(rows) > request.limit
    rows = rows[:request.limit]
    groups = _groups_of(conn)
    items = []
    for row in rows:
        item = dict(row)
        first, last = item.pop("first_source"), item.pop("last_source")
        item["source"] = first if first == last else "both"
        item["inferred"] = item["kind"] in INFERRED_KINDS
        item["kind_label"] = KIND_LABELS.get(item["kind"], item["kind"])
        item["groups"] = groups.get((item["kind"], item["value"]), [])
        items.append(item)
    return {"items": items, "total": total, "next_offset": request.offset + request.limit if more else None,
            "by_kind": by_kind, "coverage": coverage(conn, request.scope)}


def _entity(conn: sqlite3.Connection, entity_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM entities WHERE id = ?", (entity_id,)).fetchone()
    if row is None:
        raise NotFound("identifier not found; the list may have been rebuilt - load it again")
    return row


def find(conn: sqlite3.Connection, kind: str, value: str) -> dict[str, Any]:
    """An identifier by what it is rather than by its number, which a rebuild changes."""
    if kind not in ALL_KINDS:
        raise Invalid(f"unknown kind of identifier: {kind!r}")
    row = conn.execute("SELECT id FROM entities WHERE kind = ? AND value = ?", (kind, value)).fetchone()
    return {"id": row["id"] if row else None}


def detail(conn: sqlite3.Connection, entity_id: int, scope: Scope) -> dict[str, Any]:
    entity = _entity(conn, entity_id)
    cond, params = where(scope)
    joined = "FROM entity_mentions m JOIN artifacts a ON a.id = m.artifact_id"
    totals = conn.execute(
        f"SELECT COUNT(*) AS mentions, COUNT(DISTINCT m.artifact_id) AS records {joined}"
        f" WHERE m.entity_id = ? AND {cond}", [entity_id, *params]).fetchone()
    times = conn.execute(
        "SELECT MIN(ts_utc) AS first_utc, MAX(ts_utc) AS last_utc, SUM(ts_utc IS NULL) AS undated FROM"
        f" (SELECT DISTINCT a.id, a.ts_utc {joined} WHERE m.entity_id = ? AND {cond})",
        [entity_id, *params]).fetchone()
    datasets = [dict(row) for row in conn.execute(
        f"SELECT d.id, d.name, COUNT(DISTINCT m.artifact_id) AS records {joined}"
        f" JOIN datasets d ON d.id = a.dataset_id WHERE m.entity_id = ? AND {cond}"
        " GROUP BY d.id ORDER BY records DESC, d.id", [entity_id, *params])]
    spellings = [dict(row) for row in conn.execute(
        f"SELECT m.raw, COUNT(*) AS mentions {joined} WHERE m.entity_id = ? AND {cond}"
        " GROUP BY m.raw ORDER BY mentions DESC, m.raw LIMIT 50", [entity_id, *params])]
    written = len(spellings) if len(spellings) < 50 else conn.execute(
        f"SELECT COUNT(DISTINCT m.raw) {joined} WHERE m.entity_id = ? AND {cond}",
        [entity_id, *params]).fetchone()[0]
    # Which other identifiers stand in the same records. A fact about records, nothing more.
    together = [dict(row) for row in conn.execute(
        "SELECT e.id, e.kind, e.value, COUNT(DISTINCT m2.artifact_id) AS shared_records"
        " FROM (SELECT DISTINCT m.artifact_id " + joined + f" WHERE m.entity_id = ? AND {cond}"
        " ORDER BY m.artifact_id LIMIT ?) s"
        " JOIN entity_mentions m2 ON m2.artifact_id = s.artifact_id AND m2.entity_id != ?"
        " JOIN entities e ON e.id = m2.entity_id GROUP BY e.id"
        " ORDER BY shared_records DESC, e.kind, e.value LIMIT 25",
        [entity_id, *params, _COOCCURRENCE_RECORDS, entity_id])]
    for item in together:
        item["kind_label"] = KIND_LABELS.get(item["kind"], item["kind"])
    groups = _groups_of(conn).get((entity["kind"], entity["value"]), [])
    return {
        "entity": {"id": entity["id"], "kind": entity["kind"], "value": entity["value"],
                   "kind_label": KIND_LABELS.get(entity["kind"], entity["kind"]),
                   "inferred": entity["kind"] in INFERRED_KINDS},
        "mentions": totals["mentions"], "records": totals["records"],
        "first_utc": times["first_utc"], "last_utc": times["last_utc"],
        "records_without_time": times["undated"] or 0,
        "datasets": datasets, "spellings": spellings, "spellings_total": written,
        "found_together": together,
        "found_together_limited": totals["records"] > _COOCCURRENCE_RECORDS,
        "groups": groups, "coverage": coverage(conn, scope),
    }


class MentionQuery(BaseModel):
    scope: Scope = Field(default_factory=Scope)
    limit: int = Field(default=100, ge=1, le=500)
    after_id: int | None = Field(default=None, ge=0, lt=2 ** 63)


def _context(row: sqlite3.Row) -> dict[str, Any]:
    return {"mention_id": row["mention_id"], "raw": row["raw"], "source": row["source"],
            "ai_run_id": row["ai_run_id"], "char_start": row["char_start"], "char_end": row["char_end"],
            "before": row["before"], "after": row["after"],
            # The stored text at that position, to show if it ever differs from what was found.
            "text": row["at"]}


_CONTEXT_COLUMNS = (
    "m.id AS mention_id, m.raw, m.source, m.ai_run_id, m.char_start, m.char_end,"
    f" substr(a.search_text, max(1, m.char_start - {_CONTEXT} + 1),"
    f" min({_CONTEXT}, m.char_start)) AS before,"
    " substr(a.search_text, m.char_start + 1, m.char_end - m.char_start) AS at,"
    f" substr(a.search_text, m.char_end + 1, {_CONTEXT}) AS after")


def mentions(conn: sqlite3.Connection, entity_id: int, request: MentionQuery) -> dict[str, Any]:
    """Where an identifier stands: record by record, with the text around it."""
    _entity(conn, entity_id)
    cond, params = where(request.scope)
    page = " AND m.id > ?" if request.after_id is not None else ""
    rows = conn.execute(
        f"SELECT m.artifact_id, {_CONTEXT_COLUMNS} FROM entity_mentions m"
        f" JOIN artifacts a ON a.id = m.artifact_id WHERE m.entity_id = ? AND {cond}{page}"
        " ORDER BY m.id LIMIT ?",
        [entity_id, *params, *([request.after_id] if request.after_id is not None else []),
         request.limit + 1]).fetchall()
    more = len(rows) > request.limit
    rows = rows[:request.limit]
    summaries = search.fetch_summaries(conn, sorted({row["artifact_id"] for row in rows}))
    items = [{**summaries[row["artifact_id"]], "mention": _context(row)} for row in rows]
    return {"items": items, "next_after_id": rows[-1]["mention_id"] if more and rows else None}


def for_artifact(conn: sqlite3.Connection, artifact_id: int) -> dict[str, Any]:
    """The identifiers found in one record, and whether it has been examined at all."""
    if conn.execute("SELECT 1 FROM artifacts WHERE id = ?", (artifact_id,)).fetchone() is None:
        raise NotFound("record not found")
    rows = conn.execute(
        "SELECT e.id, e.kind, e.value, m.raw, m.source, m.char_start, m.char_end, m.ai_run_id"
        " FROM entity_mentions m JOIN entities e ON e.id = m.entity_id WHERE m.artifact_id = ?"
        " ORDER BY m.char_start, m.char_end, e.kind LIMIT 2000", (artifact_id,)).fetchall()
    groups = _groups_of(conn)
    items = []
    for row in rows:
        item = dict(row)
        item["kind_label"] = KIND_LABELS.get(item["kind"], item["kind"])
        item["inferred"] = item["kind"] in INFERRED_KINDS
        item["groups"] = groups.get((item["kind"], item["value"]), [])
        items.append(item)
    return {"items": items, "examined": artifact_id <= examined_up_to(conn),
            "extractor_version": EXTRACTOR_VERSION}


def status(conn: sqlite3.Connection) -> dict[str, Any]:
    state = _state(conn)
    counts = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    mention_count = conn.execute("SELECT COUNT(*) FROM entity_mentions").fetchone()[0]
    return {"entities": counts, "mentions": mention_count,
            "stored_version": state["version"] if state else None,
            "updated_at": state["updated_at"] if state else None,
            "kinds": [{"kind": kind, "label": KIND_LABELS[kind], "inferred": kind in INFERRED_KINDS}
                      for kind in ALL_KINDS],
            "coverage": coverage(conn, Scope(include_withdrawn=True))}
