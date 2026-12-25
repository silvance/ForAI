#!/usr/bin/env python3
"""Measure how fast THIS machine imports records, and where the time goes.

    .venv\\Scripts\\python.exe scripts\\measure_import.py --data-dir E:\\ForAI\\measure
    backend/.venv/bin/python scripts/measure_import.py [--rows 50000] [--profile]

Synthetic chat messages (samples/synthetic/generate.py) are imported through the
application itself - upload, preview, import job, a search, case verification - and the
records per second are printed. Two things the import leans on are timed by themselves
first: flushing written data to the disk, plain SQLite inserts, and opening a database
that is being written to. The import itself is run twice, once left alone and once with
its progress asked for ten times a second, and for each the rate is given for every
quarter of the records, which shows whether it falls as the case grows. With --where
the first import is timed from the inside as well: looking for duplicates, inserting,
committing and the time between batches, for each quarter. With
--compare-cache it is run a third time with SQLite's own small page cache in place of
the configured one (import_cache_mb), with --compare-wal with SQLite's own small
write-ahead log in place of the configured one (import_wal_mb). Together that shows
whether a slow import is the disk, the workbench, the watching, or memory and disk
space it was not allowed to use.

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
sys.dont_write_bytecode = True      # no compiled files in the folders verify_bundle.py checks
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


def by_quarter(seen: list[tuple[float, float]], records: int) -> str:
    """Records a second in each quarter of the import, from the progress that was seen
    (the share of the source file read so far, at the moment it was asked for)."""
    marks: list[float] = []
    for quarter in (1, 2, 3, 4):
        wanted = quarter / 4
        before = (0.0, 0.0)
        for moment, count in seen:
            if count >= wanted:
                span = count - before[1]
                marks.append(before[0] + (moment - before[0]) * ((wanted - before[1]) / span if span else 1))
                break
            before = (moment, count)
    if len(marks) < 4 or len(seen) < 8:
        return ""
    rates = [rate(records // 4, end - start) for start, end in zip([0.0, *marks], marks, strict=False)]
    return "by quarter of the file: " + ", ".join(rates) + " records/s (the last includes finishing)"


class Where:
    """Times each batch of an import from the inside: looking up duplicates, inserting,
    committing (which includes moving the write-ahead log into the database when SQLite
    decides to), and how large the write-ahead log is afterwards."""

    def __init__(self) -> None:
        self.batches: list[dict[str, float]] = []
        self._now: dict[str, float] = {}

    def attach(self) -> None:
        import contextlib

        from forai.ingest import pipeline
        lookup, insert, tx = pipeline._existing_hashes, pipeline._insert_batch, pipeline.tx

        def timed_lookup(conn, hashes):  # noqa: ANN001, ANN202
            started = time.perf_counter()
            try:
                return lookup(conn, hashes)
            finally:
                self._now["lookup"] = self._now.get("lookup", 0.0) + time.perf_counter() - started

        def timed_insert(conn, dataset, batch, counters):  # noqa: ANN001, ANN202
            started = time.perf_counter()
            insert(conn, dataset, batch, counters)
            self._now.update(rows=len(batch), insert=time.perf_counter() - started)

        @contextlib.contextmanager
        def timed_tx(conn):  # noqa: ANN001, ANN202
            self._now = {"begin": time.perf_counter()}
            with tx(conn):
                yield
                body_done = time.perf_counter()
            if "rows" in self._now:
                name = conn.execute("PRAGMA database_list").fetchone()[2]
                try:
                    wal = Path(name + "-wal").stat().st_size
                except OSError:
                    wal = 0
                self.batches.append({**self._now, "commit": time.perf_counter() - body_done, "wal": wal,
                                     "end": time.perf_counter()})

        pipeline._existing_hashes, pipeline._insert_batch, pipeline.tx = timed_lookup, timed_insert, timed_tx
        self._undo = lambda: (setattr(pipeline, "_existing_hashes", lookup),
                              setattr(pipeline, "_insert_batch", insert), setattr(pipeline, "tx", tx))

    def detach(self) -> None:
        self._undo()

    def lines(self, elapsed: float) -> list[str]:
        if len(self.batches) < 4:
            return ["too few batches to say where the time went"]
        out = ["where the time of that import went, by quarter of its batches (ms per 1,000 records):"]
        size = len(self.batches) // 4
        for quarter in range(4):
            part = self.batches[quarter * size:(quarter + 1) * size if quarter < 3 else None]
            rows = sum(b["rows"] for b in part) / 1000
            lookup, insert, commit = (sum(b.get(key, 0.0) for b in part) * 1000 / rows
                                      for key in ("lookup", "insert", "commit"))
            first = quarter * size
            # Between two batches: reading the file, preparing the records, reporting progress.
            between = sum(b["begin"] - self.batches[first + i - 1]["end"]
                          for i, b in enumerate(part) if first + i > 0) * 1000 / rows
            slowest = max(b["commit"] for b in part) * 1000
            out.append(f"  {quarter + 1}: looking for duplicates {lookup:.0f},"
                       f" inserting {insert - lookup:.0f},"
                       f" committing {commit:.0f} (slowest commit {slowest:.0f} ms), between batches"
                       f" {between:.0f}; write-ahead log up to {max(b['wal'] for b in part) / 2**20:.0f} MiB")
        inside = sum(b.get("insert", 0.0) + b["commit"] for b in self.batches)
        out.append(f"  in the database {inside:.1f} s of {elapsed:.1f} s; the rest is reading the file, "
                   "preparing the records and waiting")
        return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--rows", type=int, default=50_000, help="synthetic records to import")
    parser.add_argument("--data-dir", type=Path, help="folder on the volume to measure")
    parser.add_argument("--profile", action="store_true",
                        help="also print where the import job spends its time")
    parser.add_argument("--where", action="store_true",
                        help="time the first import from the inside: duplicates, inserts, commits")
    parser.add_argument("--compare-wal", action="store_true",
                        help="import once more with SQLite's default size of the write-ahead log")
    parser.add_argument("--compare-cache", action="store_true",
                        help="import once more with SQLite's default page cache, for comparison")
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
        config = load_config(env={"FORAI_DATA_DIR": str(work / "data")})
        app = create_app(config)
        if profile is not None:
            app.state.forai.jobs.register("ingest", lambda ctx: profile.runcall(run_ingest, ctx))

        def ok(response):  # noqa: ANN001, ANN202
            if response.status_code >= 300:
                raise SystemExit(f"request failed ({response.status_code}): {response.text[:400]}")
            return response.json()

        def client(application):  # noqa: ANN001, ANN202
            return TestClient(application, base_url="http://127.0.0.1:8000",
                              headers={"X-ForAI-Request": "1"}, client=("127.0.0.1", 50000))

        def run_import(c, number: str, every: float):  # noqa: ANN001, ANN202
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
            seen: list[tuple[float, float]] = []
            while True:
                before = time.perf_counter()
                jobs = ok(c.get(f"{base}/jobs"))["jobs"]
                asked.append((time.perf_counter() - before) * 1000)
                ingest = next(job for job in jobs if job["kind"] == "ingest")
                share = (ingest["progress_current"] or 0) / max(1, ingest["progress_total"] or 1)
                seen.append((time.perf_counter() - started,
                             1.0 if ingest["status"] == "complete" else min(0.999, share)))
                if ingest["status"] not in ("queued", "running"):
                    break
                time.sleep(every)
            elapsed = time.perf_counter() - started
            if ingest["status"] != "complete":
                raise SystemExit(f"the import ended as {ingest['status']}: {ingest['error']}")
            return base, ok(c.get(f"{base}/facets"))["totals"]["artifacts"], elapsed, asked, seen

        def examiner(c) -> None:  # noqa: ANN001
            ok(c.put("/api/settings/examiner",
                     json={"name": "Measurement", "examiner_id": "MEASURE", "organization": ""}))

        where = Where() if args.where else None
        with client(app) as c:
            examiner(c)
            if where is not None:
                where.attach()
            try:
                base, records, elapsed, asked, seen = run_import(c, "MEASURE-1", 0.5)
            finally:
                if where is not None:
                    where.detach()
            print(f"  import:    {records:,} records in {elapsed:.1f} s ({rate(records, elapsed)} records/s),"
                  f" progress asked for twice a second; page cache {config.import_cache_mb} MiB,"
                  f" write-ahead log up to {config.import_wal_mb} MiB")
            if quarters := by_quarter(seen, records):
                print(f"             {quarters}")
            if where is not None:
                for line in where.lines(elapsed):
                    print(f"             {line}")
            if profile is not None:
                # From here on the profile would only blur: it is one import's.
                app.state.forai.jobs.register("ingest", run_ingest)
            _, records_b, elapsed_b, asked, seen = run_import(c, "MEASURE-2", 0.1)
            print(f"             {records_b:,} records in {elapsed_b:.1f} s ({rate(records_b, elapsed_b)}"
                  f" records/s), progress asked for 10 times a second:")
            print(f"             {len(asked)} answers, each after {statistics.median(asked):.0f} ms (median;"
                  f" slowest {max(asked):.0f} ms)")
            if quarters := by_quarter(seen, records_b):
                print(f"             {quarters}")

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

        compare = []
        if args.compare_wal:
            compare.append(("FORAI_IMPORT_WAL_MB", "SQLite's default size of the write-ahead log "
                                                   "(import_wal_mb = 0)"))
        if args.compare_cache:
            compare.append(("FORAI_IMPORT_CACHE_MB", "SQLite's default page cache (import_cache_mb = 0)"))
        for number, (variable, what) in enumerate(compare, start=3):
            plain = load_config(env={"FORAI_DATA_DIR": str(work / f"data-{number}"), variable: "0"})
            inside = Where() if args.where else None
            with client(create_app(plain)) as c:
                examiner(c)
                if inside is not None:
                    inside.attach()
                try:
                    _, records_c, elapsed_c, _, seen = run_import(c, f"MEASURE-{number}", 0.5)
                finally:
                    if inside is not None:
                        inside.detach()
            print(f"  compared:  {records_c:,} records in {elapsed_c:.1f} s ({rate(records_c, elapsed_c)}"
                  f" records/s) with {what}")
            if quarters := by_quarter(seen, records_c):
                print(f"             {quarters}")
            if inside is not None:
                for line in inside.lines(elapsed_c):
                    print(f"             {line}")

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
