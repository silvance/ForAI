"""Threat T8 (a hostile case archive): what an archive may hold and how large it may become,
what its database has to pass, and what is said of a case that came from one.

Every archive here has a manifest that matches its content: whoever makes a hostile one
writes that too. The row numbers (T8.1b ...) are those of the security review's table of
controls."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import warnings
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from forai import cases
from forai.db.core import connect

Change = Callable[[sqlite3.Connection], Any]
SYMLINK = 0o120777 << 16


def entries_of(archive: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def pack(entries: dict[str, bytes], *, manifest: dict[str, Any] | None = None,
         finish: Callable[[zipfile.ZipFile], None] | None = None) -> bytes:
    """An archive of these entries whose manifest describes them. ``finish`` is given the
    archive before its directory is written, so that it can add to it or lie in it."""
    told = json.loads(entries["manifest.json"])
    content = {name: data for name, data in entries.items() if name != "manifest.json"}
    told["files"] = [{"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                     for name, data in content.items()]
    told.update(manifest or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in content.items():
            zf.writestr(name, data)
        zf.writestr("manifest.json", json.dumps(told))
        if finish:
            finish(zf)
    return out.getvalue()


def changed(archive: bytes, tmp: Path, change: Change) -> bytes:
    """The archive with its database changed, and the triggers and indexes as they were."""
    entries = entries_of(archive)
    path = tmp / "changed.db"
    path.write_bytes(entries["case.db"])
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        triggers = conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall()
        for name, _ in triggers:
            conn.execute(f'DROP TRIGGER "{name}"')
        change(conn)
        for _, sql in triggers:
            conn.execute(sql)
    finally:
        conn.close()
    entries["case.db"] = path.read_bytes()
    path.unlink()
    return pack(entries)


@pytest.fixture()
def exported(env, tmp_path: Path) -> SimpleNamespace:
    """An archive of a case that is no longer here."""
    path = tmp_path / "x.csv"
    path.write_text("text\nThe van left at nine\n", encoding="utf-8", newline="\n")
    case = env.make_case("ARC-1", "Archived")
    env.ingest(case, path)
    made = env.ok(env.client.post(f"/api/cases/{case}/export"))
    data = env.client.get(made["download_url"]).content
    env.ok(env.client.request("DELETE", f"/api/cases/{case}", json={"confirm_case_number": "ARC-1"}))
    return SimpleNamespace(case=case, data=data)


def import_(env, data: bytes) -> Any:
    return env.client.post("/api/cases/import", content=data)


def refused(env, data: bytes, status: int = 422) -> str:
    """Refused, and nothing of it is left: no case, no folder, no working files."""
    before = (env.ok(env.client.get("/api/cases"))["cases"], sorted(env.config.cases_dir.iterdir()))
    response = import_(env, data)
    assert response.status_code == status, response.text
    assert (env.ok(env.client.get("/api/cases"))["cases"], sorted(env.config.cases_dir.iterdir())) == before
    assert list(env.config.tmp_dir.iterdir()) == []
    return response.json()["error"]["message"]


# ---- the archive itself -----------------------------------------------------------------


@pytest.mark.parametrize("which", ["case.db", "sources/", "manifest.json"])
def test_t8_1b_an_entry_that_is_a_link_is_refused(env, exported, which: str) -> None:
    """T8.1b: links are refused, under names this software writes as well."""
    def link(zf: zipfile.ZipFile) -> None:
        (entry,) = [zi for zi in zf.filelist if zi.filename.startswith(which)]
        entry.create_system = 3                 # as on Unix, where the mode is a file's kind
        entry.external_attr = SYMLINK

    message = refused(env, pack(entries_of(exported.data), finish=link))
    assert message.startswith("unexpected entry in archive")
    env.ok(import_(env, pack(entries_of(exported.data))), 201)      # the same without the link


@pytest.mark.parametrize("name", ["sources/", "vectors/", "vectors/index_1.f32/"])
def test_t8_1b_an_entry_that_is_a_folder_is_refused(env, exported, name: str) -> None:
    """T8.1b: folders are refused; this software writes none into an archive."""
    message = refused(env, pack(entries_of(exported.data), finish=lambda zf: zf.writestr(name, b"")))
    assert message.startswith("unexpected entry in archive")


@pytest.mark.parametrize("which", ["case.db", "sources/", "manifest.json"])
def test_t8_1c_an_entry_that_stands_there_twice_is_refused(env, exported, which: str) -> None:
    """T8.1c: which of two entries of one name counts differs from program to program, so
    what was looked at and what is used could be different files."""
    def again(zf: zipfile.ZipFile) -> None:
        (name,) = [n for n in zf.namelist() if n.startswith(which)]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")     # zipfile says that the name is there already
            zf.writestr(name, zf.read(name))

    assert "duplicate entries" in refused(env, pack(entries_of(exported.data), finish=again))


def declaring(archive: bytes, filler: int, total: int) -> bytes:
    """The archive with a file of ``filler`` bytes, stored as they are, and one whose size
    the directory gives so that all sizes add up to ``total``."""
    def lie(zf: zipfile.ZipFile) -> None:
        zf.writestr("vectors/index_1.f32", b"\x00" * filler, compress_type=zipfile.ZIP_STORED)
        zf.writestr("vectors/index_2.f32", b"\x00")
        last = zf.getinfo("vectors/index_2.f32")
        last.file_size = 0
        last.file_size = total - sum(zi.file_size for zi in zf.filelist)

    data = pack(entries_of(archive), finish=lie)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert sum(zi.file_size for zi in zf.infolist()) == total
    return data


def test_t8_1d_an_archive_does_not_expand_to_more_than_200_times_its_size(env, exported) -> None:
    """T8.1d: 200 times, checked above 64 MiB (THREAT_MODEL.md, T8). At the limit the archive
    is refused only later, for what it does not hold."""
    ratio, floor = cases._MAX_EXPANSION_RATIO, cases._MIN_RATIO_CHECK_BYTES
    assert (ratio, floor) == (200, 64 * 2**20)
    large = 512 * 1024                                      # 200 times this is above the floor
    size = len(declaring(exported.data, large, floor))
    assert size * ratio > floor
    at, over = (declaring(exported.data, large, size * ratio + more) for more in (0, 1))
    assert len(at) == len(over) == size
    assert "do not match the manifest" in refused(env, at)
    assert "implausible size" in refused(env, over)
    # A small archive may be more than 200 times smaller, up to the floor.
    assert len(declaring(exported.data, 0, floor)) * ratio < floor
    assert "do not match the manifest" in refused(env, declaring(exported.data, 0, floor))
    assert "implausible size" in refused(env, declaring(exported.data, 0, floor + 1))


def test_t8_1e_an_archive_that_does_not_fit_on_the_disk_is_refused(env, exported, monkeypatch) -> None:
    """T8.1e: a tenth of the free space is left free. The free space is the test's own."""
    with zipfile.ZipFile(io.BytesIO(exported.data)) as zf:
        total = sum(zi.file_size for zi in zf.infolist())
    asked: list[Path] = []

    def disk(free: int) -> Callable[[Any], Any]:
        def usage(path: Any) -> Any:
            asked.append(Path(path))
            return SimpleNamespace(total=2**40, used=2**40 - free, free=free)
        return usage

    monkeypatch.setattr(cases.shutil, "disk_usage", disk(total * 10 // 9 - 2))
    assert "not enough free disk space" in refused(env, exported.data)
    assert all(env.config.data_dir in path.parents for path in asked) and asked
    monkeypatch.setattr(cases.shutil, "disk_usage", disk(total * 10 // 9 + 2))
    env.ok(import_(env, exported.data), 201)


# ---- its database -----------------------------------------------------------------------


def test_t8_2b_a_database_that_fails_sqlites_own_check_is_refused(env, exported, tmp_path: Path) -> None:
    """T8.2b: the structure is as expected, the values are, and no reference is broken; two
    indexes stand on one page, so that what is written to one appears in the other."""
    def damage(conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA writable_schema = ON")
        conn.execute("UPDATE sqlite_master SET rootpage = (SELECT rootpage FROM sqlite_master"
                     " WHERE name = 'idx_annotations_kind') WHERE name = 'idx_ai_run_reviews_run'")
        conn.execute("PRAGMA writable_schema = OFF")

    damaged = changed(exported.data, tmp_path, damage)
    assert "fails SQLite's integrity check" in refused(env, damaged)


def test_t8_2c_a_database_with_a_broken_reference_is_refused(env, exported, tmp_path: Path) -> None:
    """T8.2c: a row that names another that does not exist."""
    broken = changed(exported.data, tmp_path, lambda conn: conn.execute(
        "UPDATE datasets SET evidence_item_id = 99"))
    assert "inconsistent references" in refused(env, broken)
    env.ok(import_(env, changed(exported.data, tmp_path, lambda conn: None)), 201)


# ---- the case it becomes ----------------------------------------------------------------


@pytest.mark.parametrize("here", ["the case itself", "the same number", "the case without its folder"])
def test_t8_5b_an_archive_of_a_case_that_is_here_is_a_conflict(env, exported, here: str) -> None:
    """T8.5b: by identifier or by number; what is here is not touched."""
    if here == "the same number":
        present = env.make_case("ARC-1", "Another case")
    else:
        present = exported.case
        env.ok(import_(env, exported.data), 201)
        if here == "the case without its folder":       # as an interrupted deletion leaves it
            cases.force_rmtree(env.config.cases_dir / present)
    assert "already exists here" in refused(env, exported.data, status=409)
    assert [c["case_uuid"] for c in env.ok(env.client.get("/api/cases"))["cases"]] == [present]


def imported_entry(env, case: str) -> dict[str, Any]:
    with env.state.store.open_db(env.state.store.get(case)) as conn:
        (row,) = conn.execute("SELECT payload_json FROM audit_log WHERE action = 'case.imported'").fetchall()
    return json.loads(row["payload_json"])


@pytest.mark.parametrize("tampered", [False, True])
def test_t8_6_the_log_of_an_imported_case_says_whether_it_verified(env, exported, tmp_path: Path,
                                                                   tampered: bool) -> None:
    """T8.6: the result of the verification is kept in the case's own audit log, beside the
    hash of the archive, for good - not only shown once."""
    def alter(conn: sqlite3.Connection) -> None:
        if tampered:
            conn.execute("UPDATE artifacts SET title = 'not what was read'")

    data = changed(exported.data, tmp_path, alter)
    answer = env.ok(import_(env, data), 201)
    assert answer["audit_verification"]["ok"] is not tampered
    logged = imported_entry(env, exported.case)
    assert logged["chain_ok_before_import"] is not tampered
    assert logged["archive_sha256"] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize("head,matches", [(None, True), ("0" * 64, False), ("", False)])
def test_t8_6b_an_import_says_whether_the_log_ends_where_the_manifest_says(
        env, exported, head: str | None, matches: bool) -> None:
    """T8.6b: a log cut short, or another one, ends elsewhere than the manifest names."""
    entries = entries_of(exported.data)
    told = json.loads(entries["manifest.json"])["audit_head"]
    data = pack(entries, manifest={"audit_head": told if head is None else {**told, "hash": head}})
    answer = env.ok(import_(env, data), 201)
    assert answer["audit_verification"]["matches_manifest_head"] is matches
    assert imported_entry(env, exported.case)["matches_manifest_head"] is matches


@pytest.mark.parametrize("readonly", [False, True])
def test_t8_7a_the_structure_of_a_case_database_runs_no_function_of_the_application(
        tmp_path: Path, readonly: bool) -> None:
    """T8.7a: a view (or a trigger) in a database file may not call what a program adds to
    SQLite, as this one does to check values; the program's own statements may."""
    path = tmp_path / "case.db"
    conn = sqlite3.connect(path)
    try:
        conn.executescript("CREATE TABLE t (x); INSERT INTO t VALUES (1);"
                           "CREATE VIEW planted AS SELECT helper(x) AS y FROM t;")
    finally:
        conn.close()
    called: list[Any] = []
    conn = connect(path, readonly=readonly)
    try:
        conn.create_function("helper", 1, lambda x: called.append(x) or x)
        with pytest.raises(sqlite3.Error, match="unsafe use of helper"):
            conn.execute("SELECT y FROM planted").fetchall()
        assert called == []
        assert conn.execute("SELECT helper(x) FROM t").fetchone()[0] == 1
    finally:
        conn.close()
