"""Translations as records: versions, the examiner's corrections, what the checks found.

A translation belongs to one field of one record and one target language. Every change -
a model's translation, the examiner's correction, a withdrawal - is a new version; nothing
is updated. The original text is never copied here: it is read from the stored record
whenever it is shown, and ``source_sha256`` ties each version to the text it translates.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, Field

from forai import audit
from forai.audit import Actor
from forai.db import tx
from forai.errors import Conflict, Invalid, NotFound
from forai.ingest.importers.json_generic import parse_record
from forai.util import canonical_json, sha256_hex, utc_now

KIND = "translation"   # the kind of the AI runs that carry translations; the id of the task
MAX_TRANSLATION = 60_000
_TARGET = re.compile(r"[A-Za-z][A-Za-z '()\-]{1,39}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]")
_HASHED = ("artifact_id", "field", "target_language", "version", "origin", "status", "text",
           "source_sha256", "source_chars", "chars_given", "source_language", "provider",
           "ai_run_id", "checks_json", "note", "created_at", "created_by_name", "created_by_id")
_MAX_NUMBERS = 20


class Correction(BaseModel):
    field: str = Field(min_length=1, max_length=300)
    target_language: str = Field(min_length=1, max_length=60)
    expected_version: int = Field(ge=0)
    status: Literal["active", "withdrawn"] = "active"
    text: str = Field(default="", max_length=MAX_TRANSLATION)
    source_language: str = Field(default="", max_length=60)
    note: str = Field(default="", max_length=2000)
    # Only where the version before it covered the beginning of a long text: whether this
    # one covers all of it. Otherwise it is taken to cover what that one covered.
    covers_whole_text: bool = False


def target_language(value: str) -> str:
    """The language as the examiner named it. It goes into a prompt and into every
    record made from it, so it is a name and nothing else."""
    name = " ".join(part for part in value.split(" ") if part)
    # A line break or a sentence is not a language's name; neither is made into one. Words
    # joined by hyphens or apostrophes or put in brackets are counted as the words they
    # are, and a "word" longer than any language's name is several written together.
    words = re.findall(r"[A-Za-z]+", name)
    if not _TARGET.fullmatch(name) or len(words) > 3 or max(map(len, words), default=0) > 20:
        raise Invalid("name the language in letters, for example \"English\" (at most three words)",
                      code="invalid_language")
    return name


def clean(text: str, limit: int = MAX_TRANSLATION) -> str:
    """Text from a model or a form as stored: line breaks kept, other control characters out."""
    return _CONTROL.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n")).strip()[:limit]


def stored_fields(original_json: str) -> dict[str, str]:
    """The flat ``name -> text`` view of a stored record, as the importer made it."""
    try:
        return parse_record(original_json, "").fields
    except (ValueError, RecursionError):
        return {}


def field_text(conn: sqlite3.Connection, artifact_id: int, field: str) -> str:
    """The text a translation is of: one field of the stored original record, unchanged."""
    row = conn.execute("SELECT original_json FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
    if row is None:
        raise NotFound("artifact not found")
    fields = stored_fields(row["original_json"])
    if field not in fields:
        raise Invalid("this record has no field of that name", code="no_such_field")
    if not fields[field].strip():
        raise Invalid("that field of this record is empty", code="empty_text")
    return fields[field]


def _numbers(text: str) -> list[str]:
    # Digits of any script are compared by value ("١٢" and "12" are the same number).
    plain = "".join(str(unicodedata.digit(ch)) if ch.isdigit() and not ch.isascii() else ch
                    for ch in unicodedata.normalize("NFKC", text) if not unicodedata.combining(ch))
    return re.findall(r"\d+", plain)


def checks(source: str, translation: str, chars_given: int | None = None) -> dict[str, Any]:
    """What can be compared without knowing either language. A difference in the digits
    is a reason to read closely, not proof of a mistake (a number may be written out in
    words on one side); no difference is no proof of a faithful translation."""
    given = source if chars_given is None else source[:chars_given]
    before, after = _numbers(given), _numbers(translation)
    left = Counter(before)
    added: list[str] = []
    for number in after:
        if left[number] > 0:
            left[number] -= 1
        else:
            added.append(number)
    missing: list[str] = []
    for number in reversed(before):     # the first of several equal numbers is the one matched
        if left[number] > 0:
            left[number] -= 1
            missing.append(number)
    missing.reverse()
    return {
        "numbers_missing": missing[:_MAX_NUMBERS], "numbers_added": added[:_MAX_NUMBERS],
        "numbers_differ": bool(missing or added),
        "unchanged": " ".join(given.split()).casefold() == " ".join(translation.split()).casefold(),
        "in_part": chars_given is not None and chars_given < len(source),
    }


def content_hash(row: dict[str, Any]) -> str:
    return sha256_hex(canonical_json({name: row[name] for name in _HASHED}))


def _key(artifact_id: int, field: str, target: str) -> tuple[Any, ...]:
    return (artifact_id, field, target)


def current(conn: sqlite3.Connection, artifact_id: int, field: str, target: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM translations_current WHERE artifact_id = ? AND field = ?"
                       " AND target_language = ?", _key(artifact_id, field, target)).fetchone()
    return shown(row) if row else None


def history(conn: sqlite3.Connection, artifact_id: int, field: str, target: str) -> list[dict[str, Any]]:
    return [shown(row) for row in conn.execute(
        "SELECT * FROM translations WHERE artifact_id = ? AND field = ? AND target_language = ?"
        " ORDER BY version DESC", _key(artifact_id, field, target))]


def checks_of(stored: Any) -> dict[str, Any]:
    """The stored result of the checks. In a database this software wrote it is always an
    object; anything else (an imported database is someone else's) is no result."""
    try:
        found = json.loads(stored) if isinstance(stored, str) else None
    except ValueError:
        found = None
    return found if isinstance(found, dict) else {}


def shown(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["checks"] = checks_of(item.pop("checks_json"))
    return item


def insert(conn: sqlite3.Connection, case_uuid: str, actor: Actor, values: dict[str, Any]) -> dict[str, Any]:
    """One new version, on the caller's transaction, with its audit entry."""
    latest = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM translations WHERE artifact_id = ? AND field = ?"
        " AND target_language = ?",
        _key(values["artifact_id"], values["field"], values["target_language"])).fetchone()[0]
    row = {"source_language": "", "provider": "", "ai_run_id": None, "note": "", **values,
           "version": latest + 1, "checks_json": canonical_json(values["checks"]),
           "created_at": utc_now(), "created_by_name": actor.name, "created_by_id": actor.id}
    row.pop("checks")
    row["content_sha256"] = content_hash(row)
    names = [*_HASHED, "content_sha256"]
    cur = conn.execute(f"INSERT INTO translations ({', '.join(names)})"
                       f" VALUES ({', '.join('?' * len(names))})", [row[name] for name in names])
    audit.append(conn, case_uuid, actor, "translation.saved", object_type="translation",
                 object_id=int(cur.lastrowid),
                 payload={"artifact_id": row["artifact_id"], "field": row["field"],
                          "target_language": row["target_language"], "version": row["version"],
                          "origin": row["origin"], "status": row["status"],
                          "source_sha256": row["source_sha256"], "text_sha256": sha256_hex(row["text"]),
                          "ai_run_id": row["ai_run_id"], "content_sha256": row["content_sha256"]})
    return {**row, "id": int(cur.lastrowid)}


def correct(conn: sqlite3.Connection, case_uuid: str, actor: Actor, artifact_id: int,
            body: Correction) -> dict[str, Any]:
    """The examiner's version: a corrected text, their own translation, a confirmation of
    a model's text as read (the same text under their name), or a withdrawal."""
    target = target_language(body.target_language)
    source = field_text(conn, artifact_id, body.field)
    text = clean(body.text)
    note = " ".join(body.note.split())
    with tx(conn):
        latest = current(conn, artifact_id, body.field, target)
        if (latest["version"] if latest else 0) != body.expected_version:
            raise Conflict("this translation was changed in the meantime; reload it", code="stale_version")
        if body.status == "withdrawn":
            if latest is None or latest["status"] != "active":
                raise Invalid("there is no translation to withdraw", code="no_change")
            if not note:
                raise Invalid("say why the translation is withdrawn", code="reason_required")
            text = latest["text"]
        elif not text:
            raise Invalid("the translation is empty", code="empty_text")
        language = " ".join(body.source_language.split())[:60]
        if not language:
            # Their own latest statement stands, also across a model's version in
            # between; a model's guess is never taken over as theirs.
            stated = conn.execute(
                "SELECT source_language FROM translations WHERE artifact_id = ? AND field = ? AND"
                " target_language = ? AND origin = 'examiner' ORDER BY version DESC LIMIT 1",
                _key(artifact_id, body.field, target)).fetchone()
            language = stated["source_language"] if stated else ""
        # A corrected or confirmed translation of the beginning of a long text is still a
        # translation of the beginning, until the examiner says it covers all of it. That
        # holds for a version made from the one in force (and for its withdrawal); what
        # is written after a withdrawal is a translation of its own.
        given = 0
        follows = latest is not None and (latest["status"] == "active" or body.status == "withdrawn")
        if follows and 0 < latest["chars_given"] < len(source) and not body.covers_whole_text:
            given = latest["chars_given"]
        if latest and latest["origin"] == "examiner" and (
                latest["status"], latest["text"], latest["note"], latest["source_language"],
                latest["chars_given"]) == (body.status, text, note, language, given):
            raise Invalid("nothing was changed", code="no_change")
        return shown_dict(insert(conn, case_uuid, actor, {
            "artifact_id": artifact_id, "field": body.field, "target_language": target,
            "origin": "examiner", "status": body.status, "text": text,
            "source_sha256": sha256_hex(source), "source_chars": len(source), "chars_given": given,
            "source_language": language, "checks": checks(source, text, given or None), "note": note}))


def shown_dict(row: dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    item["checks"] = checks_of(item.pop("checks_json"))
    return item


def verify(conn: sqlite3.Connection,
           audited: dict[tuple[Any, ...], tuple[str, str]]) -> tuple[list[dict[str, Any]], int]:
    """Every version against its own hash and the hash logged when it was saved; every
    version a model made against the AI run it names; no version missing in between.
    ``audited``: (record, field, language, version) -> (row number, hash) as logged."""
    problems: list[dict[str, Any]] = []
    in_runs: dict[tuple[int, int, str], str] = {}
    for run in conn.execute("SELECT id, validation_json FROM ai_runs WHERE kind = ? ORDER BY id", (KIND,)):
        try:
            for item in json.loads(run["validation_json"]).get("translations") or []:
                in_runs[(run["id"], int(item["artifact_id"]), str(item["field"]))] = str(item["text_sha256"])
        except (ValueError, KeyError, TypeError, AttributeError):
            problems.append({"ai_run_id": run["id"], "problem": "the translations of a run cannot be read"})
    checked = 0
    seen: set[tuple[int, int, str]] = set()
    stored: set[tuple[Any, ...]] = set()
    versions: dict[tuple[Any, ...], list[int]] = {}
    for row in conn.execute("SELECT * FROM translations ORDER BY id"):
        checked += 1
        item = dict(row)
        where = {"translation_id": item["id"], "artifact_id": item["artifact_id"], "field": item["field"]}
        versions.setdefault(_key(item["artifact_id"], item["field"], item["target_language"]),
                            []).append(item["version"])
        if content_hash(item) != item["content_sha256"]:
            problems.append({**where, "problem": "a translation does not match its own content hash"})
        named = (*_key(item["artifact_id"], item["field"], item["target_language"]), item["version"])
        stored.add(named)
        if audited.get(named) != (str(item["id"]), item["content_sha256"]):
            problems.append({**where, "problem": "a translation does not match the hash in the audit log"})
        if item["origin"] == "model":
            key = (item["ai_run_id"], item["artifact_id"], item["field"])
            seen.add(key)
            if in_runs.get(key) != sha256_hex(item["text"]):
                problems.append({**where, "problem": "a translation differs from the AI run it names"})
    for run_id, artifact_id, field in sorted(set(in_runs) - seen):
        problems.append({"ai_run_id": run_id, "artifact_id": artifact_id, "field": field,
                         "problem": "a translation recorded in an AI run is missing"})
    for key, found in versions.items():
        if sorted(found) != list(range(1, len(found) + 1)):
            problems.append({"artifact_id": key[0], "field": key[1],
                             "problem": "a version of a translation is missing"})
    for named in sorted(set(audited) - stored, key=repr):
        problems.append({"translation_id": audited[named][0], "artifact_id": named[0], "field": named[1],
                         "problem": "a translation named in the audit log is missing"})
    return problems, checked
