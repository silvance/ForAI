"""Threat T6 (records changed unnoticed): tables that only grow. For each trigger that no
other test would miss: the statement it exists for is refused, on a connection of the
application and on one of somebody else's, and the row is still there.

The row names (T6.3 ...) are those of the security review's table of controls."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture()
def case(env, fake, tmp_path: Path) -> str:
    """A case with a source, an AI run with its sources, and a note linked to a record."""
    path = tmp_path / "x.csv"
    path.write_text("text\nThe pallets are at the gate\n", encoding="utf-8", newline="\n")
    env.use_models(fake)
    case = env.make_case()
    env.ingest(case, path)
    env.chat(case, "pallets", retrieval="fulltext")
    env.ok(env.client.post(f"/api/cases/{case}/annotations", json={
        "kind": "note", "title": "n", "body": "n", "links": [{"type": "artifact", "id": 1}]}), 201)
    return case


@pytest.fixture(params=["application", "somebody else"])
def conn(request, env, case: str) -> Iterator[sqlite3.Connection]:
    if request.param == "application":
        with env.state.store.open_db(env.state.store.get(case)) as opened:
            opened.execute("PRAGMA foreign_keys = OFF")     # the trigger's refusal, not a reference's
            yield opened
        return
    opened = sqlite3.connect(env.config.cases_dir / case / "case.db", isolation_level=None)
    try:
        yield opened
    finally:
        opened.close()


@pytest.mark.parametrize("table,statement", [
    pytest.param("source_files", "DELETE FROM source_files", id="T6.3-source_files_no_delete"),
    pytest.param("ai_run_sources", "DELETE FROM ai_run_sources", id="T6.3-ai_run_sources_no_delete"),
    pytest.param("annotation_links", "UPDATE annotation_links SET target_id = 2",
                 id="T6.3-annotation_links_no_update"),
    pytest.param("annotation_links", "DELETE FROM annotation_links", id="T6.3-annotation_links_no_delete"),
])
def test_t6_3_a_table_that_only_grows_refuses(conn: sqlite3.Connection, table: str, statement: str) -> None:
    """T6.3: removing a registered source, a passage a model was given, or what a note
    refers to; and pointing a note at another record."""
    before = [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")]
    assert before
    with pytest.raises(sqlite3.IntegrityError, match="append-only|immutable"):
        conn.execute(statement)
    assert [tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] == before
