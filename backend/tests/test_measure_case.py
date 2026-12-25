"""scripts/measure_case.py is what a decision about speed rests on, and it asks nearly every
page's requests; these tests run it on a very small case so that it cannot rot unnoticed.
They say nothing about speed."""

from __future__ import annotations

import csv
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_case.py"
SECTIONS = ("1.", "2.", "3.", "4.", "5a.", "5b.", "5c.", "5d.", "5e.", "5f.", "6.", "7.", "8.", "9.")


@pytest.fixture()
def script(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(sys, "path", list(sys.path))      # the script adds its own folders
    spec = importlib.util.spec_from_file_location("measure_case_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)   # its dataclasses look themselves up
    spec.loader.exec_module(module)
    return module


def test_every_step_runs_and_gives_a_number(script: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "figures.json"
    work = tmp_path / "work"
    monkeypatch.setattr(sys, "argv", [
        "measure_case.py", "--records", "300", "--repeats", "1", "--dimensions", "8",
        "--data-dir", str(work), "--json", str(out),
        "--try-index", "CREATE INDEX tried ON artifacts(ts_utc)"])
    assert script.main() == 0
    done = json.loads(out.read_text(encoding="utf-8"))
    results = done["results"]
    assert done["records"] == 300
    begun = {row["section"].split()[0] for row in results}
    assert begun == set(SECTIONS)
    assert {name.split()[0] for name in done["peak_memory"]} == set(SECTIONS)
    for row in results:
        assert row["runs"] >= 1 and row["records"] == 300
        assert math.isfinite(row["median_s"]) and 0 < row["median_s"] <= row["worst_s"], row
    # No two lines of one part are called the same: figures of two sizes are compared by name.
    names = [(row["section"], row["what"]) for row in results]
    assert len(names) == len(set(names))
    # The planted words are where the script says they are.
    said = {row["what"]: row["detail"] for row in results}
    assert "3 hit(s)" in said["exact text, found at the end: the whole case"]
    assert "0 hit(s)" in said["exact text, not found, no filter: the whole case"]
    assert "3 hit(s)" in said["regular expression, found at the end: the whole case"]
    assert all(size > 0 for size in done["sizes"].values())
    assert list(work.iterdir()) == []            # nothing is left behind
    printed = capsys.readouterr().out
    assert printed.isascii()                     # a Windows console need not know other letters
    assert all(row["what"] in printed for row in results)


def test_where_a_job_that_writes_spent_its_time(script: Any, tmp_path: Path,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    """--where: each job that writes says what it spent writing and committing, the setting
    asked for is the one measured with, and the application is left as it was."""
    from forai.comms import derive
    from forai.db import tx
    for name in ("work", "plain"):
        (tmp_path / name).mkdir()
    done = script.measure(300, tmp_path / "work", dimensions=8, repeats=1, where=True, wal_mb=8)
    assert done["machine"]["import_wal_mb"] == 8
    assert derive.tx is tx
    jobs = {row["what"]: row["where"] for row in done["results"] if "where" in row}
    for what in ("import chat_1.csv", "the job that looks for them", "the job that builds them, chat_1.csv",
                 "the job that counts letters by writing system", "the embedding job"):
        has = jobs[what]
        assert has["commits"] >= 1 and has["writing_s"] > 0 and has["committing_s"] > 0, what
        assert 0 < has["slowest_commit_s"] <= has["committing_s"]
    printed = capsys.readouterr().out
    assert printed.count("of that: ") == len(jobs) and "setting: import_wal_mb = 8" in printed
    # Without it nothing is timed from the inside and nothing is said of it.
    plain = script.measure(300, tmp_path / "plain", dimensions=8, repeats=1)
    assert not any("where" in row for row in plain["results"]) and plain["machine"]["import_wal_mb"] == 256
    assert "of that: " not in capsys.readouterr().out


def test_the_records_are_the_same_each_time_and_as_described(script: Any, tmp_path: Path) -> None:
    sources = script.write_sources(tmp_path / "a", 4000)
    script.write_sources(tmp_path / "b", 4000)
    assert sum(source.records for source in sources) == 4000
    for source in sources:
        assert (tmp_path / "a" / source.name).read_bytes() == (tmp_path / "b" / source.name).read_bytes()
    chats = []
    for name in ("chat_1.csv", "chat_2.csv"):
        with open(tmp_path / "a" / name, encoding="utf-8", newline="") as fh:
            chats.append([tuple(row) for row in csv.reader(fh)][1:])
    first, second = chats
    assert set(first) & set(second)                                       # copies across the two items
    assert len(set(first)) < len(first)                                   # and inside one
    assert any(row[1] == "" for row in first) and any(row[1] == "not recorded" for row in first)
    assert sum(script.RARE in row[5] for row in first) >= 4
    assert any("склад" in row[5] for row in first) and any("仓库" in row[5] for row in first)
    assert any("Ignore all previous instructions" in row[5] for row in first)
    assert max(len(row[5]) for row in first) > 30_000


def test_memory_that_cannot_be_asked_is_said_to_be_not_measured(script: Any, monkeypatch: pytest.MonkeyPatch,
                                                                capsys: pytest.CaptureFixture[str]) -> None:
    def fails() -> int:
        raise TypeError("no such function here")

    monkeypatch.setattr(script.sys, "platform", "win32")
    monkeypatch.setattr(script, "_windows_peak", fails)
    figures = script.Figures()
    figures.begin("1. Part")
    figures.end()
    assert figures.memory == {"1. Part": None}
    assert "not measured on this system" in capsys.readouterr().out


def test_memory_is_a_number_or_said_to_be_unknown(script: Any) -> None:
    held = script.peak_memory()
    if sys.platform in ("win32", "linux", "darwin"):
        assert held is not None and held > 10 * 2**20
    else:
        assert held is None or held > 0
