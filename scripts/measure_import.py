#!/usr/bin/env python3
"""Measure how fast THIS machine imports records, and where the time goes.

    .venv\\Scripts\\python.exe scripts\\measure_import.py --data-dir E:\\ForAI\\measure
    backend/.venv/bin/python scripts/measure_import.py [--rows 50000] [--profile]

Synthetic chat messages (samples/synthetic/generate.py) are imported through the
application itself - upload, preview, import job, a search, case verification - and the
records per second are printed. Two things the import leans on are timed by themselves
first: flushing written data to the disk, plain SQLite inserts, and opening a database
that is being written to. The import itself is run twice, once left alone and once with
its progress asked for ten times a second. Together that shows whether a slow import is
the disk, the workbench, or the watching.

No model and no network are involved, and no existing case is touched: everything is
written to a new folder inside --data-dir (default: the system's temporary folder) and
removed afterwards unless --keep is given. Give --data-dir a folder on the volume that
will hold the cases, because that disk is what is measured.

The numbers describe one machine at one moment. They are not a statement about any
other machine, and nothing here measures a model.
"""

from __future__ import annotations

import argparse
import cProfile
import io
import os
import platform
import pstats
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "samples" / "synthetic")]

from generate import generate  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from forai.config import load_config  # noqa: E402
from forai.ingest.pipeline import run_ingest  # noqa: E402
from forai.main import create_app  # noqa: E402
from forai.util import force_rmtree  # noqa: E402

MAPPING = {"artifact_type": "chat message", "timestamp_field": "Timestamp", "title_field": None,
           "actor_field": "From", "recipients_field": "To", "original_id_field": "Message ID",
           "timestamps": {"timezone": "America/New_York"}}


def disk_flush_ms(folder: Path, repeats: int = 40) -> tuple[float, float]:
    """Median and slowest time, in milliseconds, to get 4 KiB onto the disk."""
    path = folder / "flush-test.bin"
    times: list[float] = []
    with open(path, "wb", buffering=0) as fh:
        for _ in range(repeats):
            fh.write(os.urandom(4096))
            started = time.perf_counter()
            os.fsync(fh.fileno())
            times.append((time.perf_counter() - started) * 1000)
    path.unlink()
    return statistics.median(times), max(times)


def sqlite_alone(folder: Path, rows: int = 20_000) -> float:
    """Seconds for ``rows`` plain inserts in transactions of 1,000, with the journal
    settings the import uses."""
    path = folder / "sqlite-test.db"
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b TEXT)")
    payload = [("routine entry number", "x" * 200)] * 1000
    started = time.perf_counter()
    for _ in range(0, rows, 1000):
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany("INSERT INTO t (a, b) VALUES (?, ?)", payload)
        conn.execute("COMMIT")
    elapsed = time.perf_counter() - started
    conn.close()
    for leftover in folder.glob("sqlite-test.db*"):
        leftover.unlink()
    return elapsed


def sqlite_opening(folder: Path, repeats: int = 40) -> tuple[float, float, float, float]:
    """Milliseconds to open a database, read one value and close it again: median and
    slowest while nothing else uses the file, then while another connection keeps writing
    to it. Every request of the workbench opens the case database this way."""
    path = folder / "sqlite-open.db"
    writer = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    writer.execute("PRAGMA journal_mode = WAL")
    writer.execute("PRAGMA synchronous = NORMAL")
    writer.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b TEXT)")
    payload = [("routine entry number", "x" * 200)] * 1000

    def write_once() -> None:
        writer.execute("BEGIN IMMEDIATE")
        writer.executemany("INSERT INTO t (a, b) VALUES (?, ?)", payload)
        writer.execute("COMMIT")

    def opens() -> list[float]:
        times = []
        for _ in range(repeats):
            started = time.perf_counter()
            conn = sqlite3.connect(str(path), isolation_level=None, timeout=30.0)
            conn.execute("SELECT id FROM t LIMIT 1").fetchone()
            conn.close()
            times.append((time.perf_counter() - started) * 1000)
            time.sleep(0.01)
        return times

    for _ in range(20):
        write_once()
    idle = opens()
    stop = threading.Event()

    def keep_writing() -> None:
        while not stop.is_set():
            write_once()

    thread = threading.Thread(target=keep_writing, daemon=True)
    thread.start()
    try:
        busy = opens()
    finally:
        stop.set()
        thread.join()
        writer.close()
    for leftover in folder.glob("sqlite-open.db*"):
        leftover.unlink()
    return statistics.median(idle), max(idle), statistics.median(busy), max(busy)


def rate(count: int, seconds: float) -> str:
    return f"{count / seconds:,.0f}" if seconds > 0 else "n/a"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rows", type=int, default=50_000, help="synthetic records to import")
    parser.add_argument("--data-dir", type=Path, help="folder on the volume to measure")
    parser.add_argument("--profile", action="store_true",
                        help="also print where the import job spends its time")
    parser.add_argument("--keep", action="store_true", help="do not remove what was written")
    args = parser.parse_args()
    if args.rows < 1:
        parser.error("--rows must be at least 1")

    parent = args.data_dir or Path(tempfile.gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="forai-measure-", dir=parent))
    print("ForAI Workbench - import measurement (synthetic data, no model)")
    print(f"  system:    {platform.platform()}, Python {platform.python_version()},"
          f" SQLite {sqlite3.sqlite_version}")
    print(f"  folder:    {work}")
    try:
        median, slowest = disk_flush_ms(work)
        print(f"  disk:      4 KiB flushed to the disk in {median:.1f} ms (median of 40;"
              f" slowest {slowest:.1f} ms)")
        alone = sqlite_alone(work)
        print(f"  SQLite:    20,000 plain rows in {alone:.2f} s ({rate(20_000, alone)} rows/s)")
        idle, idle_slowest, busy, busy_slowest = sqlite_opening(work)
        print(f"  opening:   a database opened, read and closed in {idle:.1f} ms (median of 40; slowest"
              f" {idle_slowest:.1f} ms);")
        print(f"             while another connection writes to it: {busy:.1f} ms (slowest"
              f" {busy_slowest:.1f} ms)")

        samples = work / "_synthetic"
        generate(samples, args.rows)
        source = samples / "messages.csv"
        content = source.read_bytes()

        profile = cProfile.Profile() if args.profile else None
        app = create_app(load_config(env={"FORAI_DATA_DIR": str(work / "data")}))
        if profile is not None:
            app.state.forai.jobs.register("ingest", lambda ctx: profile.runcall(run_ingest, ctx))
        with TestClient(app, base_url="http://127.0.0.1:8000",
                        headers={"X-ForAI-Request": "1"}) as c:
            def ok(response):  # noqa: ANN001, ANN202
                if response.status_code >= 300:
                    raise SystemExit(f"request failed ({response.status_code}): {response.text[:400]}")
                return response.json()

            ok(c.put("/api/settings/examiner",
                     json={"name": "Measurement", "examiner_id": "MEASURE", "organization": ""}))

            def run_import(number: str, every: float) -> tuple[str, int, float, list[float]]:
                """One case, one import; the job list is asked for every ``every`` seconds,
                as a page showing the progress does."""
                case = ok(c.post("/api/cases", json={"case_number": number,
                                                     "name": "Import measurement (synthetic)"}))["case_uuid"]
                base = f"/api/cases/{case}"
                stored = ok(c.post(f"{base}/sources/upload", params={"filename": "messages.csv"},
                                   content=content))
                preview = ok(c.post(f"{base}/sources/{stored['id']}/preview", json={"options": {}}))
                started = time.perf_counter()
                ok(c.post(f"{base}/sources/{stored['id']}/ingest", json={
                    "importer": preview["importer"]["name"], "options": preview["options"],
                    "mapping": {**preview["suggested_mapping"], **MAPPING}, "name": "messages.csv"}))
                asked: list[float] = []
                while True:
                    before = time.perf_counter()
                    jobs = ok(c.get(f"{base}/jobs"))["jobs"]
                    asked.append((time.perf_counter() - before) * 1000)
                    ingest = next(job for job in jobs if job["kind"] == "ingest")
                    if ingest["status"] not in ("queued", "running"):
                        break
                    time.sleep(every)
                elapsed = time.perf_counter() - started
                if ingest["status"] != "complete":
                    raise SystemExit(f"the import ended as {ingest['status']}: {ingest['error']}")
                return base, ok(c.get(f"{base}/facets"))["totals"]["artifacts"], elapsed, asked

            started = time.perf_counter()
            base, records, elapsed, asked = run_import("MEASURE-1", 2.0)
            print(f"  import:    {records:,} records in {elapsed:.1f} s ({rate(records, elapsed)} records/s),"
                  f" progress asked for every 2 s")
            if profile is not None:
                # From here on the profile would only blur: it is one import's.
                app.state.forai.jobs.register("ingest", run_ingest)
            _, records_b, elapsed_b, asked = run_import("MEASURE-2", 0.1)
            print(f"             {records_b:,} records in {elapsed_b:.1f} s ({rate(records_b, elapsed_b)}"
                  f" records/s), progress asked for 10 times a second:")
            print(f"             {len(asked)} answers, each after {statistics.median(asked):.0f} ms (median;"
                  f" slowest {max(asked):.0f} ms)")

            started = time.perf_counter()
            hits = ok(c.post(f"{base}/search", json={"query": "pallets"}))["hits"]
            print(f"  search:    full-text query answered in {time.perf_counter() - started:.2f} s"
                  f" ({len(hits)} hits on the first page)")
            started = time.perf_counter()
            verified = ok(c.get(f"{base}/audit/verify"))
            print(f"  verify:    whole case re-read and checked in {time.perf_counter() - started:.1f} s"
                  f" (ok: {verified['ok']})")
            if not verified["ok"]:
                raise SystemExit("the case written by this measurement did not pass verification")

        if profile is not None:
            for order, title in (("cumulative", "by time including calls"), ("tottime", "by own time")):
                out = io.StringIO()
                pstats.Stats(profile, stream=out).strip_dirs().sort_stats(order).print_stats(22)
                body = out.getvalue()
                print(f"\n  where the import job spent its time, {title}:")
                print(body[body.index("   ncalls"):].rstrip())
    finally:
        if args.keep:
            print(f"  kept:      {work}")
        else:
            force_rmtree(work)
    return 0


if __name__ == "__main__":
    sys.exit(main())
